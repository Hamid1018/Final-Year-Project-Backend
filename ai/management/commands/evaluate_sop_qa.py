import json
import re
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ai.services import sop_answer_generator, sop_permissions, sop_retrieval


def _percentile(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def _normalize_text(text):
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _call_retrieval_and_answer(question, role="analyst"):
    chunks = []
    if hasattr(sop_retrieval, "retrieve_sop_chunks"):
        chunks = sop_retrieval.retrieve_sop_chunks(question=question, role=role)
    elif hasattr(sop_retrieval, "search_sop_chunks"):
        chunks = sop_retrieval.search_sop_chunks(question, role=role)

    if hasattr(sop_permissions, "filter_chunks_for_role"):
        chunks = sop_permissions.filter_chunks_for_role(chunks, role=role)

    if hasattr(sop_answer_generator, "generate_sop_answer"):
        result = sop_answer_generator.generate_sop_answer(question=question, chunks=chunks)
    elif hasattr(sop_answer_generator, "answer_sop_question"):
        result = sop_answer_generator.answer_sop_question(question=question, context_chunks=chunks)
    else:
        raise CommandError("No compatible answer generator function found in ai.services.sop_answer_generator.")

    if isinstance(result, dict):
        answer = result.get("answer") or result.get("response") or ""
        citations = result.get("citations") or []
        refused = bool(result.get("refused") or result.get("is_refusal") or result.get("insufficient_evidence"))
    else:
        answer = str(result)
        citations = []
        refused = False

    return answer, citations, refused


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

    def handle(self, *args, **options):
        base_dir = Path(getattr(settings, "BASE_DIR", Path.cwd()))
        dataset_path = base_dir / options["dataset"]
        output_dir = base_dir / options["output_dir"]
        output_dir.mkdir(parents=True, exist_ok=True)

        if not dataset_path.exists():
            raise CommandError(f"Dataset not found: {dataset_path}")

        dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
        records = []
        latencies = []

        for item in dataset:
            qid = item["id"]
            question = item["question"]
            role = item.get("role", "analyst")
            should_refuse = bool(item.get("should_refuse", False))
            expected_keywords = [k.lower() for k in item.get("expected_answer_keywords", [])]
            expected_docs = {d.upper() for d in item.get("expected_doc_codes", [])}
            expected_clauses = {str(c).strip() for c in item.get("expected_clauses", [])}

            start = time.perf_counter()
            error_msg = None
            answer = ""
            citations = []
            refused = False

            try:
                answer, citations, refused = _call_retrieval_and_answer(question, role=role)
            except Exception as exc:
                error_msg = str(exc)

            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            latencies.append(latency_ms)

            norm_answer = _normalize_text(answer)
            refusal_markers = ("insufficient evidence", "cannot answer", "no relevant", "not found", "withdrawn")
            detected_refusal = refused or any(m in norm_answer for m in refusal_markers)

            if error_msg:
                answer_correct = False
                citation_correct = False
            elif should_refuse:
                answer_correct = detected_refusal
                citation_correct = len(citations) == 0
            else:
                kw_ok = all(kw in norm_answer for kw in expected_keywords) if expected_keywords else bool(norm_answer)
                answer_correct = (not detected_refusal) and kw_ok

                cited_docs = {
                    str(c.get("doc_code") or c.get("code") or c.get("document_code") or "").upper()
                    for c in citations
                    if isinstance(c, dict)
                }
                cited_clauses = {
                    str(c.get("clause") or c.get("section") or "").strip()
                    for c in citations
                    if isinstance(c, dict)
                }
                doc_ok = expected_docs.issubset(cited_docs) if expected_docs else True
                clause_ok = expected_clauses.issubset(cited_clauses) if expected_clauses else True
                citation_correct = doc_ok and clause_ok

            records.append(
                {
                    "id": qid,
                    "category": item.get("category", "general"),
                    "question": question,
                    "should_refuse": should_refuse,
                    "detected_refusal": detected_refusal,
                    "answer_correct": answer_correct,
                    "citation_correct": citation_correct,
                    "latency_ms": latency_ms,
                    "error": error_msg,
                    "answer_preview": answer[:300],
                    "citations": citations,
                }
            )

        total = len(records)
        ans_acc = round(sum(1 for r in records if r["answer_correct"]) / total * 100, 2) if total else 0.0
        cit_acc = round(sum(1 for r in records if r["citation_correct"]) / total * 100, 2) if total else 0.0

        summary = {
            "generated_at": timezone.now().isoformat(),
            "total_cases": total,
            "answer_correctness_pct": ans_acc,
            "citation_accuracy_pct": cit_acc,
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
            f"- Total Cases: {total}",
            f"- Answer Correctness: {ans_acc}%",
            f"- Citation Accuracy: {cit_acc}%",
            f"- Latency (avg / p50 / p95): {summary['latency_ms']['avg']} ms / {summary['latency_ms']['p50']} ms / {summary['latency_ms']['p95']} ms",
            "",
            "## Failed / Mismatched Cases",
        ]
        if not summary["failed_cases"]:
            md_lines.append("- None")
        else:
            for r in summary["failed_cases"]:
                md_lines.append(
                    f"- **{r['id']}** ({r['category']}): answer_ok={r['answer_correct']}, citation_ok={r['citation_correct']}, latency={r['latency_ms']} ms, error={r['error']}"
                )

        md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(f"Evaluation complete. Reports written to {json_path} and {md_path}"))