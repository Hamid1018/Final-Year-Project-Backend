import os
import re
import time
import requests
from django.conf import settings

from ai.services.sop_retrieval import _tokenize

SYSTEM_PROMPT = (
    "You are the piLIMS ISO/IEC 17025 SOP Assistant helping laboratory analysts find "
    "procedures from approved, effective Standard Operating Procedures (SOPs).\n\n"
    "Strict rules:\n"
    "1. Answer ONLY using facts explicitly stated in the provided SOP excerpts.\n"
    "2. Cite supporting excerpts inline using square brackets matching their labels, e.g. [S1], [S2].\n"
    "3. Do NOT invent steps, tolerances, deadlines, document numbers, versions, or clauses.\n"
    "4. If the excerpts only partially answer the question, state clearly what is covered and what is missing.\n"
    "5. Write concisely in plain laboratory language using short paragraphs or bullet points.\n"
    "6. Keep in mind your answer is advisory only — the analyst must follow the official controlled SOP."
)

NO_EVIDENCE_MESSAGE = (
    "I could not find sufficient information in the currently indexed effective SOP documents "
    "to answer that question reliably. Please verify directly against the official controlled "
    "SOP register or rephrase your question with a relevant topic, SOP code (for example, "
    "SOP-CAL-001), or ISO/IEC 17025 clause number."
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
        header = (
            f"[{chunk['citation_label']}] {chunk['document_code']} v{chunk['version']} — "
            f"{chunk['title']} | Section {chunk['section_number'] or '-'} "
            f"({chunk['section_title']}) | Clause {chunk['iso17025_clause'] or '-'} | "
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
        "generationConfig": {"temperature": 0.15, "maxOutputTokens": 700},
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
        "temperature": 0.15,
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
        "temperature": 0.15,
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


def _build_extractive_fallback(question: str, chunks: list[dict]) -> str:
    q_tokens = set(_tokenize(question))
    bullets = []
    for chunk in chunks[:3]:
        lines = [
            re.sub(r"^[-*•]\s*", "", ln.strip())
            for ln in (chunk.get("content") or "").splitlines()
            if ln.strip()
        ]
        # Score lines by query term overlap while keeping source wording intact
        ranked = sorted(
            enumerate(lines),
            key=lambda item: (len(set(_tokenize(item[1])) & q_tokens), -item[0]),
            reverse=True,
        )
        selected_lines = [ln for _, ln in sorted(ranked[:2], key=lambda x: x[0])]
        summary = " ".join(selected_lines).strip()
        if len(summary) > 360:
            summary = summary[:357].rstrip() + "..."
        sec_label = (
            f"Section {chunk['section_number']} ({chunk['section_title']})"
            if chunk["section_number"]
            else chunk["section_title"]
        )
        bullets.append(
            f"- **{chunk['document_code']} v{chunk['version']} — {sec_label}**: "
            f"{summary} [{chunk['citation_label']}]"
        )

    return "Relevant requirements found in effective SOP documents:\n\n" + "\n".join(bullets)


def generate_sop_answer(
    question: str,
    retrieved_chunks: list[dict],
    history: list[dict] | None = None,
) -> dict:
    start_ts = time.perf_counter()

    if not retrieved_chunks:
        return {
            "answer": NO_EVIDENCE_MESSAGE,
            "citations": [],
            "has_sufficient_evidence": False,
            "generation_mode": "no_evidence",
            "model_used": "",
            "provider": "",
            "llm_notice": "",
            "retrieved_chunk_ids": [],
            "latency_ms": int((time.perf_counter() - start_ts) * 1000),
        }

    cfg = _get_llm_config()
    retrieved_ids = [chunk["chunk_id"] for chunk in retrieved_chunks]
    llm_notice = ""
    answer_text = ""
    generation_mode = "extractive_fallback"
    model_used = "extractive-local"
    provider_used = "local"

    if cfg["api_key"]:
        user_prompt = _build_user_prompt(question, retrieved_chunks, history=history)
        try:
            answer_text = _invoke_llm(cfg, user_prompt)
            generation_mode = "llm"
            model_used = cfg["model"]
            provider_used = cfg["provider"]
        except requests.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else "unknown"
            llm_notice = (
                f"Configured LLM provider ({cfg['provider']}) returned HTTP {status_code}; "
                "showing a grounded extractive summary from matching SOPs instead."
            )
        except Exception:
            llm_notice = (
                f"Configured LLM provider ({cfg['provider']}) could not be reached; "
                "showing a grounded extractive summary from matching SOPs instead."
            )
    else:
        llm_notice = (
            "LLM_API_KEY is not configured in .env; showing a grounded extractive summary "
            "from matching effective SOPs."
        )

    if not answer_text:
        answer_text = _build_extractive_fallback(question, retrieved_chunks)

    citations = _format_citations(retrieved_chunks, answer_text)
    return {
        "answer": answer_text,
        "citations": citations,
        "has_sufficient_evidence": True,
        "generation_mode": generation_mode,
        "model_used": model_used,
        "provider": provider_used,
        "llm_notice": llm_notice,
        "retrieved_chunk_ids": retrieved_ids,
        "latency_ms": int((time.perf_counter() - start_ts) * 1000),
    }
