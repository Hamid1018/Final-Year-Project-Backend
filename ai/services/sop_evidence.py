"""S2-22 & S2-23: Evidence sufficiency & relevance checking for retrieved SOP passages."""

import re

from ai.services.sop_chunking import SOP_DOC_CODE_RE, tokenize_text

MIN_SUFFICIENT_HYBRID = 0.25
MIN_SUFFICIENT_LEXICAL = 0.16
MIN_BORDERLINE_HYBRID = 0.14
MIN_BORDERLINE_LEXICAL = 0.10
MIN_QUERY_COVERAGE = 0.30
AMBIGUOUS_SCORE_GAP = 0.06
AMBIGUOUS_TOP_CEILING = 0.48

_EXPLICIT_REF_RE = re.compile(
    rf"(?:{SOP_DOC_CODE_RE.pattern})|\bclause\s*\d+(?:\.\d+)*\b",
    re.IGNORECASE,
)
_WITHDRAWN_QUERY_RE = re.compile(
    r"\b(withdrawn|obsolete|superseded|legacy|retired)\b",
    re.IGNORECASE,
)


def _build_clarification_options(chunks: list[dict], limit: int = 3) -> list[dict]:
    options = []
    seen = set()
    for chunk in chunks:
        key = (chunk.get("document_code"), chunk.get("section_number"))
        if key in seen:
            continue
        seen.add(key)
        sec_part = (
            f"Sec {chunk['section_number']}"
            if chunk.get("section_number")
            else (chunk.get("section_title") or "General")
        )
        clause_part = (
            f"Clause {chunk['iso17025_clause']}"
            if chunk.get("iso17025_clause")
            else ""
        )
        label_parts = [f"{chunk['document_code']} v{chunk['version']}", sec_part]
        if clause_part:
            label_parts.append(clause_part)
        suggested_q = (
            f"What does {chunk['document_code']} v{chunk['version']} ({sec_part}) "
            f"require regarding {chunk.get('section_title') or 'this procedure'}?"
        )
        options.append({
            "document_id": chunk.get("document_id"),
            "document_code": chunk.get("document_code"),
            "title": chunk.get("title"),
            "version": chunk.get("version"),
            "section_number": chunk.get("section_number", ""),
            "section_title": chunk.get("section_title", ""),
            "iso17025_clause": chunk.get("iso17025_clause", ""),
            "label": " · ".join(label_parts),
            "suggested_question": suggested_q,
        })
        if len(options) >= limit:
            break
    return options


def _filter_low_relevance_tail(chunks: list[dict]) -> list[dict]:
    if not chunks:
        return []
    top_score = float(chunks[0].get("relevance_score", 0.0))
    cutoff = max(0.0, top_score * 0.5)
    filtered = [c for c in chunks if float(c.get("relevance_score", 0.0)) >= cutoff]
    return filtered or chunks[:1]


def assess_evidence_sufficiency(question: str, retrieved_chunks: list[dict]) -> dict:
    """
    Evaluates whether `retrieved_chunks` provide sufficient, unambiguous SOP evidence
    to answer `question` without inventing instructions.
    """
    if not retrieved_chunks:
        return {
            "status": "insufficient",
            "has_sufficient_evidence": False,
            "needs_clarification": False,
            "reason": "No permitted effective SOP passages matched the question.",
            "top_relevance": 0.0,
            "query_coverage": 0.0,
            "clarification_options": [],
            "filtered_chunks": [],
        }

    q_tokens = set(tokenize_text(question))
    top_chunk = retrieved_chunks[0]
    top_score = float(top_chunk.get("relevance_score", 0.0))
    sem_score = float(top_chunk.get("semantic_score", 0.0))
    lex_score = float(top_chunk.get("lexical_score", 0.0))
    retrieval_mode = top_chunk.get("retrieval_mode", "hybrid_vector")

    top_doc_tokens = set(
        tokenize_text(
            f"{top_chunk.get('document_code', '')} {top_chunk.get('title', '')} "
            f"{top_chunk.get('section_title', '')} {top_chunk.get('content', '')}"
        )
    )
    matched_q_tokens = q_tokens & top_doc_tokens
    raw_query_coverage = round(len(matched_q_tokens) / max(len(q_tokens), 1), 3)
    idf_cov = top_chunk.get("idf_query_coverage")
    if idf_cov is None:
        query_coverage = raw_query_coverage
    elif top_score >= 0.43:
        query_coverage = max(raw_query_coverage, round(float(idf_cov), 3))
    else:
        query_coverage = round(float(idf_cov), 3)
    has_explicit_ref = bool(_EXPLICIT_REF_RE.search(question or ""))
    asks_withdrawn = bool(_WITHDRAWN_QUERY_RE.search(question or ""))

    is_hybrid = retrieval_mode == "hybrid_vector"
    emb_model = str(top_chunk.get("embedding_model") or "").lower()
    is_dense_vector = is_hybrid and bool(emb_model) and not emb_model.startswith("hashed")
    unmatched_oov_terms = list(top_chunk.get("unmatched_oov_terms") or [])
    top_mentions_withdrawn = bool(
        _WITHDRAWN_QUERY_RE.search(
            f"{top_chunk.get('title', '')} {top_chunk.get('section_title', '')} {top_chunk.get('content', '')}"
        )
    )
    sufficient_floor = MIN_SUFFICIENT_HYBRID if is_hybrid else MIN_SUFFICIENT_LEXICAL
    borderline_floor = MIN_BORDERLINE_HYBRID if is_hybrid else MIN_BORDERLINE_LEXICAL

    # 1. Below minimum floor -> strict insufficient refusal
    if top_score < borderline_floor:
        return {
            "status": "insufficient",
            "has_sufficient_evidence": False,
            "needs_clarification": False,
            "reason": f"Top passage relevance ({top_score:.2f}) is below minimum evidence threshold ({borderline_floor:.2f}).",
            "top_relevance": round(top_score, 4),
            "query_coverage": query_coverage,
            "clarification_options": [],
            "filtered_chunks": [],
        }

    # 2. Borderline relevance -> request clarification rather than guessing
    if top_score < sufficient_floor:
        return {
            "status": "clarification_needed",
            "has_sufficient_evidence": False,
            "needs_clarification": True,
            "reason": (
                f"Retrieved SOP passages have only partial relevance ({top_score:.2f}); "
                "clarification is required before giving procedural guidance."
            ),
            "top_relevance": round(top_score, 4),
            "query_coverage": query_coverage,
            "clarification_options": _build_clarification_options(retrieved_chunks),
            "filtered_chunks": retrieved_chunks[:3],
        }

    # 3. Very short/generic query matching multiple distinct SOPs closely -> ask for clarification
    if len(q_tokens) <= 2 and len(retrieved_chunks) >= 2 and top_score < AMBIGUOUS_TOP_CEILING:
        distinct_docs = []
        for c in retrieved_chunks:
            code = c.get("document_code")
            if code and code not in distinct_docs:
                distinct_docs.append(code)
        second_score = float(retrieved_chunks[1].get("relevance_score", 0.0))
        if len(distinct_docs) >= 2 and (top_score - second_score) <= AMBIGUOUS_SCORE_GAP:
            return {
                "status": "clarification_needed",
                "has_sufficient_evidence": False,
                "needs_clarification": True,
                "reason": (
                    "Your query is broad and matches multiple effective SOPs closely; "
                    "please clarify which procedure or section you need."
                ),
                "top_relevance": round(top_score, 4),
                "query_coverage": query_coverage,
                "clarification_options": _build_clarification_options(retrieved_chunks),
                "filtered_chunks": retrieved_chunks[:3],
            }

    # 4. Guard against weak semantic-only hallucination bait
    if len(matched_q_tokens) == 0 and sem_score < 0.55 and lex_score < 0.08:
        return {
            "status": "insufficient",
            "has_sufficient_evidence": False,
            "needs_clarification": False,
            "reason": "Retrieved passages lack both lexical overlap and strong semantic alignment.",
            "top_relevance": round(top_score, 4),
            "query_coverage": query_coverage,
            "clarification_options": [],
            "filtered_chunks": [],
        }

    filtered = _filter_low_relevance_tail(retrieved_chunks)

    # 5. Grounding gate: block low-coverage out-of-scope queries, unseen-term false matches,
    # and requests to follow withdrawn/legacy procedures not covered by effective SOPs
    single_weak_hit = (
        is_hybrid
        and len(q_tokens) >= 3
        and len(matched_q_tokens) <= 1
        and sem_score < 0.30
        and not has_explicit_ref
    )
    weak_oov_hit = (
        is_dense_vector
        and bool(unmatched_oov_terms)
        and top_score < 0.43
        and not has_explicit_ref
    )
    withdrawn_mismatch = (
        asks_withdrawn
        and not has_explicit_ref
        and (top_score < 0.22 or not top_mentions_withdrawn)
    )
    if (
        single_weak_hit
        or weak_oov_hit
        or withdrawn_mismatch
        or (query_coverage < MIN_QUERY_COVERAGE and not has_explicit_ref)
    ):
        return {
            "status": "insufficient",
            "has_sufficient_evidence": False,
            "needs_clarification": False,
            "reason": (
                f"Insufficient grounded evidence for query (top_relevance={top_score:.4f}, "
                f"query_coverage={query_coverage:.3f})."
            ),
            "top_relevance": round(top_score, 4),
            "query_coverage": query_coverage,
            "clarification_options": [],
            "filtered_chunks": [],
        }

    return {
        "status": "sufficient",
        "has_sufficient_evidence": True,
        "needs_clarification": False,
        "reason": "Retrieved effective SOP passages meet evidence sufficiency criteria.",
        "top_relevance": round(top_score, 4),
        "query_coverage": query_coverage,
        "clarification_options": [],
        "filtered_chunks": filtered,
    }