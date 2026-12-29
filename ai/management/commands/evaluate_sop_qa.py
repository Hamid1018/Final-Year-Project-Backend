import json
import re
import time
from collections import Counter
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test.utils import override_settings
from django.utils import timezone

from ai.services.sop_answer_generator import (
    assess_evidence_sufficiency,
    generate_sop_answer,
)
from ai.services.sop_retrieval import DEFAULT_TOP_K, retrieve_relevant_sop_chunks
from app.models import Role

ROLE_ALIASES = {
    "analyst": "Analyst",
    "lab_tech": "Laboratory Technician",
    "laboratory_technician": "Laboratory Technician",
    "lab_manager": "Laboratory Manager",
    "laboratory_manager": "Laboratory Manager",
    "qa_manager": "QA Manager",
    "it_admin": "IT Administrator",
    "it_administrator": "IT Administrator",
}


def _percentile(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def _normalize_text(text):
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _resolve_eval_user(role, role_cache=None):
    User = get_user_model()
    raw_role = (role or "analyst").strip()
    role_lower = raw_role.lower()

    if role_cache is not None and role_lower in role_cache:
        return role_cache[role_lower]

    if role_lower in {"admin", "superuser"}:
        user, _ = User.objects.get_or_create(
            username="__sop_eval_admin__",
            defaults={
                "email": "sop_eval_admin@pilims.local",
                "name": "SOP Eval Admin",
                "role": "Admin",
                "is_staff": True,
                "is_superuser": True,
                "is_active": True,
            },
        )
        user.set_unusable_password()
        user.save(update_fields=["password"])
        if role_cache is not None:
            role_cache[role_lower] = user
        return user

    canonical_role = ROLE_ALIASES.get(role_lower, raw_role)
    role_obj, _ = Role.objects.get_or_create(name=canonical_role)
    slug = re.sub(r"[^a-z0-9]+", "_", canonical_role.lower()).strip("_") or "user"
    user, created = User.objects.get_or_create(
        username=f"__sop_eval_{slug}__",
        defaults={
            "email": f"sop_eval_{slug}@pilims.local",
            "name": canonical_role,
            "role": "User",
            "is_staff": False,
            "is_superuser": False,
            "is_active": True,
        },
    )
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    if not user.roles.filter(id=role_obj.id).exists():
        user.roles.add(role_obj)

    if role_cache is not None:
        role_cache[role_lower] = user
    return user


def _extract_citations(result, chunks, refused=False):
    citations = []
    if isinstance(result, dict):
        raw = result.get("citations") or result.get("sources") or []
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    citations.append(item)
                else:
                    citations.append({"label": str(item)})

    if not citations and chunks and not refused:
        for ch in chunks:
            if not isinstance(ch, dict):
                continue
            citations.append(
                {
                    "doc_code": ch.get("document_code") or ch.get("doc_code") or ch.get("code") or "",
                    "version": ch.get("version") or "",
                    "clause": ch.get("iso17025_clause") or ch.get("section_number") or ch.get("clause") or "",
                    "section_number": ch.get("section_number") or "",
                    "clauses_referenced": ch.get("clauses_referenced") or [],
                    "relevance_score": ch.get("relevance_score") or ch.get("score") or 0.0,
                }
            )
    return citations


def _call_retrieval_and_answer(
    question,
    role="analyst",
    include_obsolete=False,
    top_k=DEFAULT_TOP_K,
    role_cache=None,
    retry_on_rate_limit=0,
):
    user = _resolve_eval_user(role, role_cache=role_cache)
    chunks = retrieve_relevant_sop_chunks(
        question=question,
        user=user,
        active_role_id=None,
        include_obsolete=include_obsolete,
        top_k=top_k,
    )
    sufficiency = assess_evidence_sufficiency(question=question, retrieved_chunks=chunks)
    result = generate_sop_answer(
        question=question,
        retrieved_chunks=chunks,
        history=None,
        retry_on_rate_limit=retry_on_rate_limit,
    )

    if isinstance(result, dict):
        answer = result.get("answer") or result.get("response") or result.get("text") or ""
        refused = bool(
            result.get("refused")
            or result.get("is_refusal")
            or result.get("abstained")
            or (result.get("has_sufficient_evidence") is False)
        )
        needs_clarification = bool(result.get("needs_clarification", False))
        generation_mode = result.get("generation_mode", "")
        model_used = result.get("model_used", "")
        llm_notice = result.get("llm_notice", "")
    else:
        answer = str(result)
        refused = bool(isinstance(sufficiency, dict) and sufficiency.get("has_sufficient_evidence") is False)
        needs_clarification = bool(isinstance(sufficiency, dict) and sufficiency.get("needs_clarification"))
        generation_mode = "unknown"
        model_used = ""
        llm_notice = ""

    citations = _extract_citations(result, chunks, refused=refused)
    sufficiency_ok = (
        bool(sufficiency.get("has_sufficient_evidence"))
        if isinstance(sufficiency, dict)
        else None
    )
    meta = {
        "needs_clarification": needs_clarification,
        "generation_mode": generation_mode,
        "model_used": model_used,
        "llm_notice": llm_notice,
    }
    return answer, citations, refused, sufficiency_ok, meta


def _collect_cited_clauses(citations: list[dict], norm_answer: str) -> set[str]:
    clauses = set()
    for c in citations:
        if not isinstance(c, dict):
            continue
        for key in ("clause", "iso17025_clause", "section", "section_number"):
            val = str(c.get(key) or "").strip()
            if val:
                clauses.add(val)
        for ref in c.get("clauses_referenced") or []:
            val = str(ref).strip()
            if val:
                clauses.add(val)
        # Also include clause tokens present in citation excerpt or revision history
        excerpt = str(c.get("excerpt") or "")
        for m in re.findall(r"\b(\d+(?:\.\d+)*)\b", excerpt):
            clauses.add(m)
    # Include explicitly named clause numbers in the generated answer
    for m in re.findall(r"\bclause\s+(\d+(?:\.\d+)*)|\bsec(?:tion)?\.?\s+(\d+(?:\.\d+)*)", norm_answer or "", re.IGNORECASE):
        val = (m[0] or m[1] or "").strip()
        if val:
            clauses.add(val)
    return clauses


def _clause_matches(expected_clause: str, cited_clauses: set[str], citations: list[dict], norm_answer: str) -> bool:
    exp = str(expected_clause).strip().lower()
    if not exp:
        return True
    if exp == "revision_history":
        return any("revision" in str(c.get("section_title") or "").lower() or "revision history" in str(c.get("excerpt") or "").lower() for c in citations) or "revision history" in norm_answer or "version 3.1" in norm_answer or "v3.1" in norm_answer
    if exp in {c.lower() for c in cited_clauses}:
        return True
    # Allow section-level match when expected is subclause e.g. 5.2 inside Section 5
    parent = exp.split(".")[0]
    return any(str(c.get("section_number") or "").strip() == parent for c in citations if isinstance(c, dict)) and re.search(rf"\b{re.escape(exp)}\b", norm_answer) is not None


class Command(BaseCommand):
    help = "Evaluate PiLIMS SOP QA answer correctness, citations, refusal behavior, and latency (A1-05)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dataset",
            default="ai/eval/sop_eval_dataset.json",
            help="Path to JSON evaluation dataset relative to BASE_DIR.",
        )
        parser.add_argument(
            "--output-dir",
            default="ai/eval/reports",
            help="Directory to write JSON and Markdown evaluation reports.",
        )
        parser.add_argument(
            "--delay",
            type=float,
            default=0.0,
            help="Seconds to sleep after live LLM calls (helps avoid provider RPM throttling).",
        )
        parser.add_argument(
            "--retry-429",
            type=int,
            default=3,
            help="Number of retries on HTTP 429 rate limits during evaluation (default: 3).",
        )
        parser.add_argument(
            "--ids",
            default="",
            help="Optional comma-separated list of test IDs to run.",
        )
        parser.add_argument(
            "--offline",
            action="store_true",
            help="Disable external LLM calls and evaluate retrieval + evidence gating + grounded extractive summaries.",
        )

    def handle(self, *args, **options):
        base_dir = Path(getattr(settings, "BASE_DIR", Path.cwd()))
        dataset_path = base_dir / options["dataset"]
        output_dir = base_dir / options["output_dir"]
        output_dir.mkdir(parents=True, exist_ok=True)
        delay_seconds = max(0.0, float(options.get("delay") or 0.0))
        only_ids = {s.strip() for s in (options.get("ids") or "").split(",") if s.strip()}

        if not dataset_path.exists():
            raise CommandError(f"Dataset not found: {dataset_path}")

        dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
        if only_ids:
            dataset = [item for item in dataset if item.get("id") in only_ids]

        if options.get("offline"):
            with override_settings(LLM_API_KEY="", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL=""):
                return self._run_eval(dataset, options, output_dir, delay_seconds)
        return self._run_eval(dataset, options, output_dir, delay_seconds)

    def _run_eval(self, dataset, options, output_dir, delay_seconds):

        records = []
        latencies = []
        mode_counts = Counter()
        http_429_count = 0

        with transaction.atomic():
            role_cache = {}
            for item in dataset:
                qid = item["id"]
                question = item["question"]
                role = item.get("role", "analyst")
                include_obsolete = bool(item.get("include_obsolete", False))
                should_refuse = bool(item.get("should_refuse", False))
                behavior = item.get("behavior", "refuse" if should_refuse else "answer")
                expected_keywords = [k.lower() for k in item.get("expected_answer_keywords", [])]
                expected_groups = item.get("expected_any_keyword_groups", [])
                expected_docs = {d.upper() for d in item.get("expected_doc_codes", [])}
                expected_any_docs = {d.upper() for d in item.get("expected_any_doc_codes", [])}
                expected_versions = {k.upper(): str(v) for k, v in (item.get("expected_versions") or {}).items()}
                expected_clauses = [str(c).strip() for c in item.get("expected_clauses", [])]
                expected_any_clauses = [str(c).strip() for c in item.get("expected_any_clauses", [])]
                forbidden_docs = {d.upper() for d in item.get("forbidden_doc_codes", [])}
                forbidden_substrings = [s.lower() for s in item.get("forbidden_substrings", [])]

                start = time.perf_counter()
                error_msg = None
                answer = ""
                citations = []
                refused = False
                sufficiency_ok = None
                meta = {"needs_clarification": False, "generation_mode": "", "model_used": "", "llm_notice": ""}

                try:
                    answer, citations, refused, sufficiency_ok, meta = _call_retrieval_and_answer(
                        question=question,
                        role=role,
                        include_obsolete=include_obsolete,
                        role_cache=role_cache,
                        retry_on_rate_limit=int(options.get("retry_429") or 0),
                    )
                except Exception as exc:
                    error_msg = str(exc)

                latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
                latencies.append(latency_ms)

                gen_mode = meta.get("generation_mode") or "unknown"
                mode_counts[gen_mode] += 1
                llm_notice = meta.get("llm_notice") or ""
                if "429" in llm_notice:
                    http_429_count += 1

                if delay_seconds > 0 and gen_mode in {"llm", "extractive_fallback", "clarification"}:
                    time.sleep(delay_seconds)

                norm_answer = _normalize_text(answer)
                refusal_markers = (
                    "insufficient evidence",
                    "cannot answer",
                    "no relevant",
                    "does not contain",
                    "do not contain",
                    "no approved document",
                    "no permitted document",
                    "not covered",
                    "out of scope",
                    "need clarification",
                )
                detected_refusal = refused or (not citations and any(m in norm_answer for m in refusal_markers))

                cited_docs = {
                    str(c.get("doc_code") or c.get("document_code") or c.get("code") or "").upper()
                    for c in citations
                    if isinstance(c, dict)
                }
                cited_doc_versions = {
                    str(c.get("doc_code") or c.get("document_code") or c.get("code") or "").upper(): str(c.get("version") or "").strip()
                    for c in citations
                    if isinstance(c, dict)
                }
                cited_clauses = _collect_cited_clauses(citations, norm_answer)

                top_doc = (
                    str((citations[0].get("document_code") or citations[0].get("doc_code") or citations[0].get("code") or "")).upper()
                    if citations and isinstance(citations[0], dict)
                    else ""
                )
                max_relevance = max(
                    (float(c.get("relevance_score") or c.get("score") or 0.0) for c in citations if isinstance(c, dict)),
                    default=0.0,
                )

                leak_violations = []
                if forbidden_docs & cited_docs:
                    leak_violations.append(f"forbidden_docs={sorted(forbidden_docs & cited_docs)}")
                for bad_sub in forbidden_substrings:
                    if bad_sub in norm_answer:
                        leak_violations.append(f"forbidden_text={bad_sub!r}")

                if error_msg or leak_violations:
                    answer_correct = False
                    citation_correct = False
                    top1_citation_correct = False
                elif behavior == "ambiguous":
                    clarified = bool(meta.get("needs_clarification")) or detected_refusal
                    group_ok = all(
                        any(opt.lower() in norm_answer for opt in grp)
                        for grp in expected_groups
                    ) if expected_groups else False
                    answer_correct = clarified or (group_ok and len(citations) >= 1)
                    doc_ok = bool(expected_docs & cited_docs) if expected_docs else bool(citations)
                    citation_correct = clarified or doc_ok
                    top1_citation_correct = clarified or (top_doc in expected_docs if expected_docs else True)
                elif should_refuse:
                    answer_correct = detected_refusal
                    citation_correct = detected_refusal and len(citations) == 0
                    top1_citation_correct = detected_refusal and len(citations) == 0
                else:
                    kw_ok = all(kw in norm_answer for kw in expected_keywords) if expected_keywords else bool(norm_answer)
                    group_ok = all(
                        any(opt.lower() in norm_answer for opt in grp)
                        for grp in expected_groups
                    ) if expected_groups else True
                    answer_correct = (not detected_refusal) and kw_ok and group_ok

                    doc_ok = expected_docs.issubset(cited_docs) if expected_docs else True
                    if expected_any_docs:
                        doc_ok = doc_ok and bool(expected_any_docs & cited_docs)
                    ver_ok = all(
                        cited_doc_versions.get(dc) == ver
                        for dc, ver in expected_versions.items()
                    ) if expected_versions else True
                    clause_ok = all(
                        _clause_matches(cl, cited_clauses, citations, norm_answer)
                        for cl in expected_clauses
                    ) if expected_clauses else True
                    if expected_any_clauses:
                        clause_ok = clause_ok and any(
                            _clause_matches(cl, cited_clauses, citations, norm_answer)
                            for cl in expected_any_clauses
                        )
                    citation_correct = doc_ok and ver_ok and clause_ok
                    top_match_set = expected_docs or expected_any_docs
                    top1_citation_correct = (not top_match_set or top_doc in top_match_set) and ver_ok and clause_ok

                records.append(
                    {
                        "id": qid,
                        "category": item.get("category", "general"),
                        "role": role,
                        "question": question,
                        "should_refuse": should_refuse,
                        "detected_refusal": detected_refusal,
                        "sufficiency_ok": sufficiency_ok,
                        "generation_mode": gen_mode,
                        "model_used": meta.get("model_used", ""),
                        "answer_correct": answer_correct,
                        "citation_correct": citation_correct,
                        "top1_citation_correct": top1_citation_correct,
                        "top_doc_code": top_doc,
                        "cited_doc_codes": sorted(d for d in cited_docs if d),
                        "cited_doc_versions": {k: v for k, v in cited_doc_versions.items() if k},
                        "leak_violations": leak_violations,
                        "max_relevance_score": round(max_relevance, 4),
                        "latency_ms": latency_ms,
                        "llm_notice": llm_notice,
                        "error": error_msg,
                        "answer_preview": answer[:300],
                        "citations": citations,
                    }
                )

            transaction.set_rollback(True)

        total = len(records)
        ans_acc = round(sum(1 for r in records if r["answer_correct"]) / total * 100, 2) if total else 0.0
        cit_acc = round(sum(1 for r in records if r["citation_correct"]) / total * 100, 2) if total else 0.0
        top1_cit_acc = round(sum(1 for r in records if r["top1_citation_correct"]) / total * 100, 2) if total else 0.0

        summary = {
            "generated_at": timezone.now().isoformat(),
            "dataset": str(options["dataset"]),
            "total_cases": total,
            "answer_correctness_pct": ans_acc,
            "citation_accuracy_pct": cit_acc,
            "top1_citation_accuracy_pct": top1_cit_acc,
            "generation_modes": dict(mode_counts),
            "http_429_count": http_429_count,
            "latency_ms": {
                "avg": round(sum(latencies) / total, 2) if total else 0.0,
                "p50": _percentile(latencies, 50),
                "p95": _percentile(latencies, 95),
            },
            "failed_cases": [r for r in records if not (r["answer_correct"] and r["citation_correct"])],
            "results": records,
        }

        stamp = timezone.now().strftime("%Y%m%d_%H%M%S")
        json_path = output_dir / f"sop_eval_{stamp}.json"
        md_path = output_dir / f"sop_eval_{stamp}.md"

        json_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

        md_lines = [
            "# PiLIMS SOP AI Evaluation Report (A1-05)",
            f"- Generated: {summary['generated_at']}",
            f"- Dataset: `{summary['dataset']}`",
            f"- Total Cases: {total}",
            f"- Answer Correctness: {ans_acc}%",
            f"- Citation Accuracy (set match): {cit_acc}%",
            f"- Top-1 Citation Accuracy: {top1_cit_acc}%",
            f"- Generation Modes: {dict(mode_counts)} (HTTP 429 fallbacks: {http_429_count})",
            f"- Latency (avg / p50 / p95): {summary['latency_ms']['avg']} ms / {summary['latency_ms']['p50']} ms / {summary['latency_ms']['p95']} ms",
            "",
            "## Failed / Mismatched Cases",
        ]
        if not summary["failed_cases"]:
            md_lines.append("- None")
        else:
            for r in summary["failed_cases"]:
                md_lines.append(
                    f"- **{r['id']}** ({r['category']}, {r['role']}): answer_ok={r['answer_correct']}, citation_ok={r['citation_correct']}, "
                    f"top1_ok={r['top1_citation_correct']}, top_doc={r['top_doc_code'] or 'none'}, "
                    f"leaks={r['leak_violations'] or 'none'}, max_rel={r['max_relevance_score']}, "
                    f"sufficiency_ok={r['sufficiency_ok']}, latency={r['latency_ms']} ms, error={r['error']}"
                )

        md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        self.stdout.write(
            self.style.SUCCESS(
                f"Evaluation complete ({total} cases): Answer={ans_acc}%, Citation={cit_acc}%, Top1={top1_cit_acc}%. "
                f"Reports written to {json_path} and {md_path}"
            )
        )
