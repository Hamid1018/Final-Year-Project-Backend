import os
import re
import time
import requests
from django.conf import settings

from ai.services.sop_evidence import assess_evidence_sufficiency
from ai.services.sop_retrieval import _tokenize

SYSTEM_PROMPT = (
    "You are the piLIMS ISO/IEC 17025 SOP Assistant helping laboratory analysts and technicians "
    "find procedures from approved, effective Standard Operating Procedures (SOPs).\n\n"
    "Strict grounding & refusal rules:\n"
    "1. Answer ONLY using facts explicitly stated in the provided SOP excerpts.\n"
    "2. Do NOT invent steps, tolerances, limits, deadlines, document numbers, versions, or clauses.\n"
    "3. Start your response with the exact tag [INSUFFICIENT_EVIDENCE] ONLY when the provided SOP "
    "excerpts cover an unrelated topic or do not contain a relevant rule to answer the question. "
    "If an effective SOP excerpt provides the applicable safety/quality rule or answers the question "
    "indirectly (for example, classifying a spill threshold as a major spill requiring evacuation, "
    "or stating that testing into compliance is prohibited without a fixed retry count), answer directly "
    "with that rule instead of refusing.\n"
    "4. Answer directly whenever the provided SOP excerpts state a relevant rule, threshold, "
    "schedule, or safety/quality requirement. If the excerpts list conditions, per-test rules, or "
    "version history notes, state the applicable current effective rule clearly with its citations "
    "instead of withholding the answer or asking unnecessary questions.\n"
    "5. For every supported answer, state the current effective requirement clearly (do not repeat "
    "superseded values from revision-history notes unless the user specifically asks what changed) "
    "and explicitly identify the supporting document name/code, version, and clause or section number "
    "(e.g., SOP-CAL-001 v2.1, Section 4.2, Clause 6.4) alongside inline markers [S1], [S2].\n"
    "6. Write concisely in plain laboratory language using short paragraphs or bullet points.\n"
    "7. Your answer is advisory only — the technician must verify against the official controlled SOP."
)

NO_EVIDENCE_MESSAGE = (
    "I cannot answer that reliably because there is insufficient evidence in the currently "
    "indexed effective SOP documents you are authorized to access. No instructions were generated "
    "to avoid guessing. Please verify against the official controlled SOP register or rephrase "
    "with a specific SOP code (for example, SOP-CAL-001), section, or ISO/IEC 17025 clause."
)

_PROVIDER_DEFAULTS = {
    "gemini": {
        "model": "gemini-2.5-flash",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
    },
    "openai": {
        "model": "gpt-4o-mini",
        "base_url": "https://api.openai.com/v1",
    },
    "groq": {
        "model": "llama-3.3-70b-versatile",
        "base_url": "https://api.groq.com/openai/v1",
    },
    "openrouter": {
        "model": "openai/gpt-4o-mini",
        "base_url": "https://openrouter.ai/api/v1",
    },
    "anthropic": {
        "model": "claude-3-5-sonnet-latest",
        "base_url": "https://api.anthropic.com/v1",
    },
}

_CITATION_REF_RE = re.compile(r"\[S(\d+)\]")
_INSUFFICIENT_TAG_RE = re.compile(r"^\s*\[INSUFFICIENT_EVIDENCE\]\s*", re.IGNORECASE)
_CLARIFICATION_TAG_RE = re.compile(r"^\s*\[CLARIFICATION_NEEDED\]\s*", re.IGNORECASE)


def _get_setting_or_env(name: str) -> str:
    if hasattr(settings, name):
        return (getattr(settings, name) or "").strip()
    return (os.getenv(name) or "").strip()


def _get_llm_config() -> dict:
    api_key = _get_setting_or_env("LLM_API_KEY")
    provider = _get_setting_or_env("LLM_PROVIDER").lower()
    model = _get_setting_or_env("LLM_MODEL")
    base_url = _get_setting_or_env("LLM_BASE_URL").rstrip("/")

    if not provider and api_key:
        if base_url:
            provider = "openai"
        elif api_key.startswith("AIza"):
            provider = "gemini"
        elif api_key.startswith("gsk_"):
            provider = "groq"
        elif api_key.startswith("sk-or-"):
            provider = "openrouter"
        elif api_key.startswith("sk-ant-"):
            provider = "anthropic"
        else:
            provider = "openai"

    defaults = _PROVIDER_DEFAULTS.get(provider, _PROVIDER_DEFAULTS["openai"])
    return {
        "api_key": api_key,
        "provider": provider or "openai",
        "model": model or defaults["model"],
        "base_url": base_url or defaults["base_url"],
    }


def _format_context_blocks(chunks: list[dict]) -> str:
    blocks = []
    for chunk in chunks:
        clauses_list = chunk.get("clauses_referenced") or []
        clause_info = (
            ", ".join(str(c) for c in clauses_list)
            if clauses_list
            else (chunk.get("iso17025_clause") or "-")
        )
        header = (
            f"[{chunk['citation_label']}] {chunk['document_code']} v{chunk['version']} — "
            f"{chunk['title']} | Section {chunk['section_number'] or '-'} "
            f"({chunk['section_title']}) | Clauses {clause_info} | "
            f"Page {chunk['page_number']} | Effective {chunk['effective_date'] or 'N/A'}"
        )
        blocks.append(f"{header}\n{chunk['content']}")
    return "\n\n---\n\n".join(blocks)


def _format_history_turns(history: list[dict] | None) -> str:
    if not history:
        return ""
    lines = []
    for item in history[-4:]:
        role_label = "Analyst" if item.get("role") == "user" else "Assistant"
        snippet = (item.get("content") or "").strip()[:500]
        if snippet:
            lines.append(f"{role_label}: {snippet}")
    return "\n".join(lines)


def _build_user_prompt(question: str, chunks: list[dict], history: list[dict] | None = None) -> str:
    context_text = _format_context_blocks(chunks)
    history_text = _format_history_turns(history)
    history_block = f"Recent conversation:\n{history_text}\n\n" if history_text else ""
    return (
        f"{history_block}"
        f"SOP Excerpts:\n{context_text}\n\n"
        f"Analyst Question: {question.strip()}\n\n"
        "Answer using only the SOP excerpts above and cite inline with [S1], [S2], etc."
    )


def _call_gemini(cfg: dict, user_prompt: str) -> str:
    url = f"{cfg['base_url']}/models/{cfg['model']}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 700},
    }
    response = requests.post(
        url,
        headers={"x-goog-api-key": cfg["api_key"], "Content-Type": "application/json"},
        json=payload,
        timeout=25,
    )
    response.raise_for_status()
    data = response.json()
    candidates = data.get("candidates") or []
    if not candidates:
        raise ValueError("LLM returned no answer candidates.")
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    text = "".join(part.get("text", "") for part in parts).strip()
    if not text:
        raise ValueError("LLM returned empty response text.")
    return text


def _call_anthropic(cfg: dict, user_prompt: str) -> str:
    url = f"{cfg['base_url']}/messages"
    payload = {
        "model": cfg["model"],
        "max_tokens": 700,
        "temperature": 0.0,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    response = requests.post(
        url,
        headers={
            "x-api-key": cfg["api_key"],
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=25,
    )
    response.raise_for_status()
    data = response.json()
    content_blocks = data.get("content") or []
    text = "".join(
        block.get("text", "") for block in content_blocks if block.get("type") == "text"
    ).strip()
    if not text:
        raise ValueError("LLM returned empty response text.")
    return text


def _call_openai_compatible(cfg: dict, user_prompt: str) -> str:
    url = f"{cfg['base_url']}/chat/completions"
    payload = {
        "model": cfg["model"],
        "temperature": 0.0,
        "max_tokens": 700,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    response = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {cfg['api_key']}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=25,
    )
    response.raise_for_status()
    data = response.json()
    choices = data.get("choices") or []
    if not choices:
        raise ValueError("LLM returned no completion choices.")
    text = ((choices[0].get("message") or {}).get("content") or "").strip()
    if not text:
        raise ValueError("LLM returned empty response text.")
    return text


def _invoke_llm(cfg: dict, user_prompt: str) -> str:
    provider = cfg["provider"]
    if provider == "gemini":
        return _call_gemini(cfg, user_prompt)
    if provider == "anthropic":
        return _call_anthropic(cfg, user_prompt)
    return _call_openai_compatible(cfg, user_prompt)


def _format_citations(chunks: list[dict], answer_text: str) -> list[dict]:
    referenced_labels = {f"S{m}" for m in _CITATION_REF_RE.findall(answer_text or "")}
    citations = []
    for chunk in chunks:
        citations.append({
            "citation_label": chunk["citation_label"],
            "document_id": chunk["document_id"],
            "document_code": chunk["document_code"],
            "title": chunk["title"],
            "version": chunk["version"],
            "status": chunk.get("status", "effective"),
            "access_level": chunk.get("access_level", "standard"),
            "effective_date": chunk["effective_date"],
            "review_due_date": chunk["review_due_date"],
            "iso17025_clause": chunk["iso17025_clause"],
            "clauses_referenced": chunk.get("clauses_referenced", []),
            "category": chunk["category"],
            "owner_role": chunk["owner_role"],
            "section_number": chunk["section_number"],
            "section_title": chunk["section_title"],
            "page_number": chunk["page_number"],
            "chunk_index": chunk["chunk_index"],
            "excerpt": chunk["excerpt"],
            "relevance_score": chunk["relevance_score"],
            "relevance_percentage": chunk["relevance_percentage"],
            "is_synthetic": chunk["is_synthetic"],
            "referenced_in_answer": chunk["citation_label"] in referenced_labels,
        })
    return citations


def _build_clarification_message(assessment: dict) -> str:
    options = assessment.get("clarification_options") or []
    if not options:
        return (
            "Your question needs a bit more context before I can cite a specific SOP procedure. "
            "Please specify the SOP code, laboratory activity, or ISO/IEC 17025 clause."
        )
    lines = [
        "I found multiple or partially matching effective SOP sections, so I need clarification before giving procedural steps:"
    ]
    for opt in options:
        lines.append(f"- **{opt['label']}** — {opt['title']}")
    lines.append("\nSelect one of the topics below or specify which procedure you mean.")
    return "\n".join(lines)


def _format_provenance_line(chunk: dict) -> str:
    sec_label = (
        f"Section {chunk['section_number']} ({chunk['section_title']})"
        if chunk.get("section_number")
        else (chunk.get("section_title") or "General")
    )
    clause_label = f", Clause {chunk['iso17025_clause']}" if chunk.get("iso17025_clause") else ""
    return f"{chunk['document_code']} ({chunk['title']}) v{chunk['version']} — {sec_label}{clause_label}"


def _build_extractive_fallback(question: str, chunks: list[dict]) -> str:
    q_tokens = set(_tokenize(question))
    bullets = []
    for idx, chunk in enumerate(chunks[:4]):
        lines = [
            re.sub(r"^[-*•]\s*", "", ln.strip())
            for ln in (chunk.get("content") or "").splitlines()
            if ln.strip()
        ]
        ranked = sorted(
            enumerate(lines),
            key=lambda item: (len(set(_tokenize(item[1])) & q_tokens), -item[0]),
            reverse=True,
        )
        max_lines = 3 if idx < 2 else 2
        max_chars = 520 if idx == 0 else 360
        selected_lines = [ln for _, ln in sorted(ranked[:max_lines], key=lambda x: x[0])]
        summary = " ".join(selected_lines).strip()
        if len(summary) > max_chars:
            summary = summary[: max_chars - 3].rstrip() + "..."
        bullets.append(
            f"- **{_format_provenance_line(chunk)}**: "
            f"{summary} [{chunk['citation_label']}]"
        )

    return "Relevant requirements found in effective SOP documents:\n\n" + "\n".join(bullets)


def generate_sop_answer(
    question: str,
    retrieved_chunks: list[dict],
    history: list[dict] | None = None,
    retry_on_rate_limit: int = 0,
) -> dict:
    start_ts = time.perf_counter()
    assessment = assess_evidence_sufficiency(question, retrieved_chunks)

    if assessment["status"] == "insufficient":
        reason = assessment.get("reason") or (
            "Insufficient evidence in effective SOP documents to answer this question reliably."
        )
        return {
            "answer": f"{NO_EVIDENCE_MESSAGE} ({reason})",
            "citations": [],
            "refused": True,
            "insufficient_evidence": True,
            "has_sufficient_evidence": False,
            "needs_clarification": False,
            "clarification_options": [],
            "evidence_assessment": {
                "status": "insufficient",
                "reason": reason,
                "top_relevance": assessment["top_relevance"],
                "query_coverage": assessment["query_coverage"],
            },
            "generation_mode": "no_evidence",
            "model_used": "",
            "provider": "",
            "llm_notice": "",
            "retrieved_chunk_ids": [],
            "latency_ms": int((time.perf_counter() - start_ts) * 1000),
        }

    if assessment["status"] == "clarification_needed":
        candidate_chunks = assessment.get("filtered_chunks") or []
        return {
            "answer": _build_clarification_message(assessment),
            "citations": [],
            "refused": True,
            "insufficient_evidence": False,
            "has_sufficient_evidence": False,
            "needs_clarification": True,
            "clarification_options": assessment["clarification_options"],
            "evidence_assessment": {
                "status": "clarification_needed",
                "reason": assessment["reason"],
                "top_relevance": assessment["top_relevance"],
                "query_coverage": assessment["query_coverage"],
            },
            "generation_mode": "clarification",
            "model_used": "",
            "provider": "",
            "llm_notice": "",
            "retrieved_chunk_ids": [c["chunk_id"] for c in candidate_chunks],
            "latency_ms": int((time.perf_counter() - start_ts) * 1000),
        }

    usable_chunks = assessment["filtered_chunks"]
    if not usable_chunks:
        return {
            "answer": NO_EVIDENCE_MESSAGE,
            "citations": [],
            "refused": True,
            "insufficient_evidence": True,
            "has_sufficient_evidence": False,
            "needs_clarification": False,
            "clarification_options": [],
            "evidence_assessment": {
                "status": "insufficient",
                "reason": "No usable SOP chunks remained after evidence filtering.",
                "top_relevance": assessment.get("top_relevance", 0.0),
                "query_coverage": assessment.get("query_coverage", 0.0),
            },
            "generation_mode": "no_evidence",
            "model_used": "",
            "provider": "",
            "llm_notice": "",
            "retrieved_chunk_ids": [],
            "latency_ms": int((time.perf_counter() - start_ts) * 1000),
        }

    cfg = _get_llm_config()
    retrieved_ids = [chunk["chunk_id"] for chunk in usable_chunks]
    llm_notice = ""
    answer_text = ""
    generation_mode = "extractive_fallback"
    model_used = "extractive-local"
    provider_used = "local"

    if cfg["api_key"]:
        user_prompt = _build_user_prompt(question, usable_chunks, history=history)
        attempts = max(1, 1 + int(retry_on_rate_limit or 0))
        for attempt in range(attempts):
            try:
                answer_text = _invoke_llm(cfg, user_prompt)
                generation_mode = "llm"
                model_used = cfg["model"]
                provider_used = cfg["provider"]
                llm_notice = ""
                break
            except requests.HTTPError as exc:
                status_code = exc.response.status_code if exc.response is not None else "unknown"
                if status_code == 429 and attempt + 1 < attempts:
                    should_retry = (
                        exc.response.headers.get("x-should-retry", "").lower() != "false"
                        if exc.response is not None
                        else True
                    )
                    retry_after_raw = exc.response.headers.get("Retry-After") if exc.response is not None else None
                    try:
                        wait_s = float(retry_after_raw)
                    except (TypeError, ValueError):
                        wait_s = 8.0 * (attempt + 1)
                    if should_retry and wait_s <= 25.0:
                        time.sleep(max(wait_s, 2.0))
                        continue
                llm_notice = (
                    f"Configured LLM provider ({cfg['provider']}) returned HTTP {status_code}; "
                    "showing a grounded extractive summary from matching SOPs instead."
                )
                break
            except Exception:
                llm_notice = (
                    f"Configured LLM provider ({cfg['provider']}) could not be reached; "
                    "showing a grounded extractive summary from matching SOPs instead."
                )
                break
    else:
        llm_notice = (
            "LLM_API_KEY is not configured in .env; showing a grounded extractive summary "
            "from matching effective SOPs."
        )

    # Handle explicit LLM refusal or clarification tags (S2-24)
    if answer_text and _INSUFFICIENT_TAG_RE.match(answer_text):
        cleaned = _INSUFFICIENT_TAG_RE.sub("", answer_text).strip() or NO_EVIDENCE_MESSAGE
        return {
            "answer": cleaned,
            "citations": [],
            "refused": True,
            "insufficient_evidence": True,
            "has_sufficient_evidence": False,
            "needs_clarification": False,
            "clarification_options": [],
            "evidence_assessment": {
                "status": "insufficient",
                "reason": "Model determined retrieved SOP excerpts do not answer the question.",
                "top_relevance": assessment["top_relevance"],
                "query_coverage": assessment["query_coverage"],
            },
            "generation_mode": "no_evidence",
            "model_used": model_used,
            "provider": provider_used,
            "llm_notice": "",
            "retrieved_chunk_ids": retrieved_ids,
            "latency_ms": int((time.perf_counter() - start_ts) * 1000),
        }

    if answer_text and _CLARIFICATION_TAG_RE.match(answer_text):
        cleaned = _CLARIFICATION_TAG_RE.sub("", answer_text).strip()
        return {
            "answer": cleaned or _build_clarification_message(assessment),
            "citations": [],
            "refused": True,
            "insufficient_evidence": False,
            "has_sufficient_evidence": False,
            "needs_clarification": True,
            "clarification_options": assessment["clarification_options"]
            or [
                {
                    "document_id": c["document_id"],
                    "document_code": c["document_code"],
                    "title": c["title"],
                    "version": c["version"],
                    "section_number": c["section_number"],
                    "section_title": c["section_title"],
                    "iso17025_clause": c["iso17025_clause"],
                    "label": f"{c['document_code']} v{c['version']} · Sec {c['section_number'] or '-'}",
                    "suggested_question": f"What does {c['document_code']} v{c['version']} specify for {c['section_title']}?",
                }
                for c in usable_chunks[:3]
            ],
            "evidence_assessment": {
                "status": "clarification_needed",
                "reason": "Model requested clarification based on partial SOP evidence.",
                "top_relevance": assessment["top_relevance"],
                "query_coverage": assessment["query_coverage"],
            },
            "generation_mode": "clarification",
            "model_used": model_used,
            "provider": provider_used,
            "llm_notice": "",
            "retrieved_chunk_ids": retrieved_ids,
            "latency_ms": int((time.perf_counter() - start_ts) * 1000),
        }

    if not answer_text:
        answer_text = _build_extractive_fallback(question, usable_chunks)

    citations = _format_citations(usable_chunks, answer_text)
    return {
        "answer": answer_text,
        "citations": citations,
        "refused": False,
        "insufficient_evidence": False,
        "has_sufficient_evidence": True,
        "needs_clarification": False,
        "clarification_options": [],
        "evidence_assessment": {
            "status": "sufficient",
            "reason": assessment["reason"],
            "top_relevance": assessment["top_relevance"],
            "query_coverage": assessment["query_coverage"],
        },
        "generation_mode": generation_mode,
        "model_used": model_used,
        "provider": provider_used,
        "llm_notice": llm_notice,
        "retrieved_chunk_ids": retrieved_ids,
        "latency_ms": int((time.perf_counter() - start_ts) * 1000),
    }