"""
SOP indexing, withdrawal exclusion, and hybrid semantic + lexical retrieval service.
Covers A1-01 retrieval integration and A1-02 (S2-08..S2-14) vector store lifecycle.
"""

import math
import re
import threading
from collections import Counter

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from ai.models import SOPChunk, SOPDocument, SOPIndexLog, SOPVectorRecord
from ai.services.sop_chunking import (
    SOP_DOC_CODE_RE,
    STOPWORDS,
    chunk_sop_content,
    stem_token,
    tokenize_text,
)
from ai.services.sop_embeddings import (
    embed_query,
    embed_texts,
    format_chunk_for_embedding,
    get_embedding_backend_info,
)
from ai.services.sop_extraction import (
    compute_text_sha256,
    extract_sop_content,
    extract_text_from_sop_file,
)
from ai.services.sop_permissions import get_permitted_sop_document_ids
from ai.services.sop_vector_store import (
    cosine_similarity_scores,
    delete_document_vectors,
    get_vector_store_stats,
    identify_effective_sops,
    upsert_document_vectors,
)

DEFAULT_TOP_K = 5
MIN_LEXICAL_SCORE = 0.14
MIN_HYBRID_SCORE = 0.30
MIN_SEMANTIC_ONLY_SCORE = 0.48
MIN_EXACT_MATCH_SCORE = 0.10
MAX_CHUNK_CHARS = 1000

_DOC_CODE_RE = SOP_DOC_CODE_RE
_CLAUSE_RE = re.compile(
    r"\bclause\s+(\d+(?:\.\d+){1,2})\b|\b([4-8]\.\d{1,2}(?:\.\d{1,2})?)\b",
    re.IGNORECASE,
)

_INDEX_GUARD = threading.local()
_INDEX_CACHE = {
    "signature": None,
    "records": [],
    "idf": {},
}

# Re-exported aliases for backward compatibility with A1-01 callers
_stem_token = stem_token
_tokenize = tokenize_text


def is_indexing_in_progress() -> bool:
    return bool(getattr(_INDEX_GUARD, "active", False))


def invalidate_sop_index_cache():
    _INDEX_CACHE["signature"] = None
    _INDEX_CACHE["records"] = []
    _INDEX_CACHE["idf"] = {}


def _exclusion_action_for_doc(doc: SOPDocument) -> str:
    if doc.is_deleted:
        return "deleted"
    if doc.status == "withdrawn":
        return "withdrawn"
    if doc.status == "superseded":
        return "superseded"
    return "excluded"


@transaction.atomic
def remove_document_from_index(
    doc: SOPDocument,
    user=None,
    reason: str = "",
) -> dict:
    """
    S2-14: Purges chunks and vector embeddings for withdrawn, superseded, draft,
    or soft-deleted SOP documents and logs the exclusion event.
    """
    had_vectors = SOPVectorRecord.objects.filter(document=doc).count()
    had_chunks = SOPChunk.objects.filter(document=doc).count()

    deleted_vectors = delete_document_vectors(doc)
    deleted_chunks, _ = SOPChunk.objects.filter(document=doc).delete()

    action = _exclusion_action_for_doc(doc)
    update_fields = ["index_status", "indexed_version", "indexed_checksum", "last_indexed_at", "updated_at"]
    doc.index_status = "excluded"
    doc.indexed_version = ""
    doc.indexed_checksum = ""
    doc.last_indexed_at = None

    if doc.status == "withdrawn" and not doc.withdrawn_at:
        doc.withdrawn_at = timezone.now()
        update_fields.append("withdrawn_at")
    if doc.status == "withdrawn" and reason and not doc.withdrawal_reason:
        doc.withdrawal_reason = reason
        update_fields.append("withdrawal_reason")

    prev_guard = is_indexing_in_progress()
    _INDEX_GUARD.active = True
    try:
        doc.save(update_fields=update_fields)
    finally:
        _INDEX_GUARD.active = prev_guard

    if had_vectors or had_chunks or doc.status in ("withdrawn", "superseded") or doc.is_deleted:
        SOPIndexLog.objects.create(
            document=doc,
            document_code=doc.document_code,
            version=doc.version,
            action=action,
            chunks_count=deleted_chunks,
            vectors_count=deleted_vectors,
            reason=(reason or f"Document excluded from vector index (status={doc.status}, is_deleted={doc.is_deleted}).")[:255],
            triggered_by=user if getattr(user, "is_authenticated", False) else None,
        )

    invalidate_sop_index_cache()
    return {
        "document_id": str(doc.id),
        "document_code": doc.document_code,
        "version": doc.version,
        "action": action,
        "removed_chunks": deleted_chunks,
        "removed_vectors": deleted_vectors,
    }


def index_sop_document(
    doc: SOPDocument,
    user=None,
    force: bool = False,
    reason: str = "",
) -> int:
    """
    S2-12, S2-13, S2-14:
    - Effective, non-deleted SOPs are extracted, chunked with section/clause metadata,
      embedded, and stored in SOPVectorRecord.
    - Non-effective (draft/superseded/withdrawn) or soft-deleted SOPs are immediately
      purged from SOPChunk and SOPVectorRecord.
    Returns the number of active indexed chunks/vectors (0 if excluded).
    """
    if not doc.is_effective_for_indexing():
        remove_document_from_index(doc, user=user, reason=reason)
        return 0

    try:
        file_path = doc.file.path if doc.file else None
    except Exception:
        file_path = None

    try:
        extracted = extract_sop_content(file_path=file_path, raw_content=doc.raw_content)
        pages = extracted["pages"]
        checksum = extracted["sha256_checksum"]
        if not pages or not checksum:
            remove_document_from_index(
                doc,
                user=user,
                reason=reason or "No extractable text found in SOP document.",
            )
            return 0

        backend_info = get_embedding_backend_info()
        existing_vectors_qs = SOPVectorRecord.objects.filter(document=doc)
        existing_vector_count = existing_vectors_qs.count()
        existing_models = set(existing_vectors_qs.values_list("embedding_model", flat=True).distinct())

        # Skip redundant re-embedding if content, version, and encoder are unchanged
        if (
            not force
            and doc.index_status == "indexed"
            and doc.indexed_checksum == checksum
            and doc.indexed_version == doc.version
            and existing_vector_count > 0
            and existing_models == {backend_info["model_name"]}
        ):
            existing_vectors_qs.update(
                document_code=doc.document_code,
                version=doc.version,
                status=doc.status,
                access_level=doc.access_level,
                effective_date=doc.effective_date,
            )
            return existing_vector_count

        had_prior_index = doc.last_indexed_at is not None or existing_vector_count > 0
        chunk_dicts = chunk_sop_content(pages, default_clause=doc.iso17025_clause)
        if not chunk_dicts:
            remove_document_from_index(
                doc,
                user=user,
                reason=reason or "Document produced zero chunks.",
            )
            return 0

        texts_to_embed = [
            format_chunk_for_embedding(
                document_code=doc.document_code,
                version=doc.version,
                title=doc.title,
                section_number=c["section_number"],
                section_title=c["section_title"],
                iso17025_clause=c["iso17025_clause"],
                content=c["content"],
            )
            for c in chunk_dicts
        ]
        vectors, emb_meta = embed_texts(texts_to_embed)

        with transaction.atomic():
            delete_document_vectors(doc)
            SOPChunk.objects.filter(document=doc).delete()

            created_chunks = SOPChunk.objects.bulk_create([
                SOPChunk(document=doc, **c) for c in chunk_dicts
            ])
            vector_count = upsert_document_vectors(
                doc=doc,
                chunks=created_chunks,
                vectors=vectors,
                embedding_model=emb_meta["model_name"],
                embedding_dim=emb_meta["embedding_dim"],
            )

            doc.sha256_checksum = checksum
            doc.index_status = "indexed"
            doc.indexed_version = doc.version
            doc.indexed_checksum = checksum
            doc.last_indexed_at = timezone.now()

            prev_guard = is_indexing_in_progress()
            _INDEX_GUARD.active = True
            try:
                doc.save(
                    update_fields=[
                        "sha256_checksum",
                        "index_status",
                        "indexed_version",
                        "indexed_checksum",
                        "last_indexed_at",
                        "updated_at",
                    ]
                )
            finally:
                _INDEX_GUARD.active = prev_guard

            action = "reindexed" if had_prior_index else "indexed"
            SOPIndexLog.objects.create(
                document=doc,
                document_code=doc.document_code,
                version=doc.version,
                action=action,
                chunks_count=len(created_chunks),
                vectors_count=vector_count,
                embedding_model=emb_meta["model_name"],
                reason=(reason or f"Document {action} via {extracted['method_used']} ({emb_meta['backend']}).")[:255],
                details={
                    "extraction_method": extracted["method_used"],
                    "page_count": extracted["page_count"],
                    "char_count": extracted["char_count"],
                    "embedding_backend": emb_meta["backend"],
                    "embedding_dim": emb_meta["embedding_dim"],
                    "sha256_checksum": checksum,
                },
                triggered_by=user if getattr(user, "is_authenticated", False) else None,
            )

        invalidate_sop_index_cache()
        return vector_count

    except Exception as exc:
        prev_guard = is_indexing_in_progress()
        _INDEX_GUARD.active = True
        try:
            doc.index_status = "failed"
            doc.save(update_fields=["index_status", "updated_at"])
        finally:
            _INDEX_GUARD.active = prev_guard

        SOPIndexLog.objects.create(
            document=doc,
            document_code=doc.document_code,
            version=doc.version,
            action="failed",
            reason=str(exc)[:255],
            triggered_by=user if getattr(user, "is_authenticated", False) else None,
        )
        invalidate_sop_index_cache()
        raise


def reindex_all_sops(user=None, force: bool = False, document_code: str = "") -> dict:
    """S2-13 & S2-14: Reindexes all effective SOPs and purges any non-effective vectors."""
    qs = SOPDocument.objects.all().order_by("document_code", "-version")
    if document_code:
        qs = qs.filter(document_code__iexact=document_code.strip())

    indexed_docs = 0
    excluded_docs = 0
    total_vectors = 0
    errors = []

    for doc in qs:
        try:
            if doc.is_effective_for_indexing():
                count = index_sop_document(
                    doc,
                    user=user,
                    force=force,
                    reason="Bulk reindex requested" if force else "Scheduled/incremental index sync",
                )
                indexed_docs += 1
                total_vectors += count
            else:
                remove_document_from_index(
                    doc,
                    user=user,
                    reason="Excluded during bulk index sync",
                )
                excluded_docs += 1
        except Exception as exc:
            errors.append({
                "document_code": doc.document_code,
                "version": doc.version,
                "error": str(exc),
            })

    return {
        "indexed_documents": indexed_docs,
        "excluded_documents": excluded_docs,
        "total_active_vectors": total_vectors,
        "errors": errors,
        "embedding_backend": get_embedding_backend_info(),
        "stats": get_vector_store_stats(),
    }


def _get_index_signature():
    chunk_qs = SOPChunk.objects.filter(
        document__status="effective",
        document__is_deleted=False,
    )
    vec_qs = SOPVectorRecord.objects.filter(
        status="effective",
        document__status="effective",
        document__is_deleted=False,
    )
    c_agg = chunk_qs.aggregate(max_doc_updated=Max("document__updated_at"))
    v_agg = vec_qs.aggregate(max_vec_indexed=Max("indexed_at"))
    return (
        chunk_qs.count(),
        c_agg["max_doc_updated"],
        vec_qs.count(),
        v_agg["max_vec_indexed"],
    )


def build_sop_index(force_rebuild: bool = False):
    signature = _get_index_signature()
    if (
        not force_rebuild
        and _INDEX_CACHE["signature"] == signature
        and _INDEX_CACHE["records"] is not None
    ):
        return _INDEX_CACHE["records"], _INDEX_CACHE["idf"]

    chunks = (
        SOPChunk.objects.filter(
            document__status="effective",
            document__is_deleted=False,
        )
        .select_related("document", "vector_record")
        .order_by("document__document_code", "chunk_index")
    )

    records = []
    for chunk in chunks:
        doc = chunk.document
        vec_rec = getattr(chunk, "vector_record", None)
        searchable = (
            f"{doc.document_code} {doc.title} {doc.category} "
            f"{doc.iso17025_clause} {chunk.iso17025_clause} "
            f"{chunk.section_number} {chunk.section_title} {chunk.section_title} "
            f"{chunk.content}"
        )
        tokens = tokenize_text(searchable)
        body_tokens = set(tokenize_text(f"{chunk.section_title} {chunk.content}"))
        line_token_sets = [
            set(tokenize_text(ln))
            for ln in (chunk.content or "").splitlines()
            if ln.strip()
        ]
        records.append({
            "chunk_id": str(chunk.id),
            "document_id": str(doc.id),
            "document_code": doc.document_code,
            "title": doc.title,
            "version": doc.version,
            "status": doc.status,
            "access_level": doc.access_level,
            "category": doc.category,
            "owner_role": doc.owner_role,
            "iso17025_clause": chunk.iso17025_clause or doc.iso17025_clause,
            "clauses_referenced": chunk.clauses_referenced or [],
            "effective_date": doc.effective_date.isoformat() if doc.effective_date else "",
            "review_due_date": doc.review_due_date.isoformat() if doc.review_due_date else "",
            "is_synthetic": doc.is_synthetic,
            "section_number": chunk.section_number,
            "section_title": chunk.section_title,
            "page_number": chunk.page_number,
            "chunk_index": chunk.chunk_index,
            "content": chunk.content,
            "embedding": vec_rec.embedding if vec_rec else None,
            "embedding_model": vec_rec.embedding_model if vec_rec else "",
            "body_tokens": body_tokens,
            "line_token_sets": line_token_sets,
            "tf": Counter(tokens),
        })

    doc_count = len(records) or 1
    df = Counter()
    for rec in records:
        for term in rec["tf"].keys():
            df[term] += 1

    idf = {
        term: math.log((doc_count + 1) / (freq + 1)) + 1.0
        for term, freq in df.items()
    }

    for rec in records:
        # Sublinear TF prevents repeated generic terms from drowning rare section-specific terms
        vec = {
            term: (1.0 + math.log(count)) * idf.get(term, 1.0)
            for term, count in rec["tf"].items()
        }
        norm = math.sqrt(sum(val * val for val in vec.values())) or 1.0
        rec["vec"] = {term: val / norm for term, val in vec.items()}

    _INDEX_CACHE["signature"] = signature
    _INDEX_CACHE["records"] = records
    _INDEX_CACHE["idf"] = idf
    return records, idf


def _build_excerpt(content: str, query_tokens: set[str], max_len: int = 340) -> str:
    cleaned = re.sub(r"\s+", " ", (content or "")).strip()
    if len(cleaned) <= max_len:
        return cleaned

    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    best_idx = 0
    best_hits = -1
    for idx, sent in enumerate(sentences):
        sent_tokens = set(tokenize_text(sent))
        hits = len(sent_tokens & query_tokens)
        if hits > best_hits:
            best_hits = hits
            best_idx = idx

    snippet = " ".join(sentences[best_idx : best_idx + 2]).strip()
    if not snippet:
        snippet = cleaned[:max_len]
    if len(snippet) > max_len:
        snippet = snippet[: max_len - 3].rstrip() + "..."
    return snippet


def retrieve_relevant_sop_chunks(
    question: str,
    user=None,
    active_role_id=None,
    include_obsolete: bool = False,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = MIN_LEXICAL_SCORE,
) -> list[dict]:
    """
    Hybrid dense vector (SOPVectorRecord) + lexical TF-IDF retrieval over permitted SOPs.
    S2-18..S2-20: Enforces role-based document permissions BEFORE vector search so
    restricted, confidential, and obsolete records are excluded prior to scoring.
    """
    records, idf = build_sop_index()
    if not records:
        return []

    if user is not None:
        permitted_ids = {
            str(doc_id)
            for doc_id in get_permitted_sop_document_ids(
                user,
                active_role_id=active_role_id,
                include_obsolete=include_obsolete,
            )
        }
        records = [rec for rec in records if rec["document_id"] in permitted_ids]
    else:
        # Safe default when called without a user context: standard effective SOPs only
        records = [
            rec
            for rec in records
            if rec.get("status") == "effective" and rec.get("access_level", "standard") == "standard"
        ]

    if not records:
        return []

    query_tokens = tokenize_text(question)
    if not query_tokens:
        return []

    q_tf = Counter(query_tokens)
    q_raw = {term: count * idf.get(term, 1.0) for term, count in q_tf.items()}
    q_norm = math.sqrt(sum(val * val for val in q_raw.values())) or 1.0
    q_vec = {term: val / q_norm for term, val in q_raw.items()}
    q_token_set = set(query_tokens)

    # Permitted-only DF/IDF prevents restricted documents from influencing coverage weights
    perm_doc_count = len(records) or 1
    perm_df = Counter()
    for rec in records:
        for term in rec["tf"].keys():
            perm_df[term] += 1
    perm_q_weights = {
        term: math.log((perm_doc_count + 1) / (perm_df.get(term, 0) + 1)) + 1.0
        for term in q_token_set
    }
    perm_q_weight_total = sum(perm_q_weights.values()) or 1.0
    unmatched_oov_terms = sorted(
        t for t in q_token_set if perm_df.get(t, 0) == 0 and not t.isdigit()
    )

    explicit_codes = {m.upper() for m in _DOC_CODE_RE.findall(question or "")}
    explicit_clauses = {
        (m.group(1) or m.group(2))
        for m in _CLAUSE_RE.finditer(question or "")
        if (m.group(1) or m.group(2))
    }

    # Compute vectorized dense cosine similarity over stored vectors matching current model
    backend_info = get_embedding_backend_info()
    active_model = backend_info["model_name"]
    dense_scores = [0.0] * len(records)
    vec_indices = [
        idx for idx, rec in enumerate(records)
        if rec["embedding"] and rec["embedding_model"] == active_model
    ]
    if vec_indices:
        query_emb, _ = embed_query(question)
        mat = [records[idx]["embedding"] for idx in vec_indices]
        sims = cosine_similarity_scores(query_emb, mat)
        for pos, rec_idx in enumerate(vec_indices):
            dense_scores[rec_idx] = max(0.0, float(sims[pos]))

    vec_index_set = set(vec_indices)
    scored = []
    for idx, rec in enumerate(records):
        matched_tokens = [term for term in q_vec if term in rec["vec"]]
        code_hit = rec["document_code"].upper() in explicit_codes
        clause_hit = bool(
            explicit_clauses
            and (
                (rec["iso17025_clause"] and any(rec["iso17025_clause"].startswith(cl) for cl in explicit_clauses))
                or any(ref in explicit_clauses for ref in (rec.get("clauses_referenced") or []))
            )
        )

        lex_sim = sum(q_vec[term] * rec["vec"].get(term, 0.0) for term in q_vec)
        sem_sim = dense_scores[idx]
        has_vector = idx in vec_index_set

        if has_vector:
            # Hybrid fusion: semantic understanding + exact lab terms + IDF body & clause-line overlap
            body_hits = q_token_set & rec.get("body_tokens", set())
            body_idf_ratio = sum(perm_q_weights.get(t, 0.0) for t in body_hits) / perm_q_weight_total
            best_line_idf = 0.0
            for ln_toks in rec.get("line_token_sets") or ():
                ln_hits = q_token_set & ln_toks
                if ln_hits:
                    score_ln = sum(perm_q_weights.get(t, 0.0) for t in ln_hits) / perm_q_weight_total
                    if score_ln > best_line_idf:
                        best_line_idf = score_ln
            combined = (
                (0.46 * sem_sim)
                + (0.30 * min(lex_sim * 1.8, 1.0))
                + (0.14 * body_idf_ratio)
                + (0.10 * best_line_idf)
            )
            boost = (0.28 if code_hit else 0.0) + (0.16 if clause_hit else 0.0)
            final_score = min(combined + boost, 0.99)

            passes_lexical = (
                (len(q_token_set) >= 2 and len(matched_tokens) >= 2 and lex_sim >= min_score)
                or (len(q_token_set) == 1 and len(matched_tokens) >= 1 and lex_sim >= min_score)
            )
            passes_semantic = sem_sim >= MIN_SEMANTIC_ONLY_SCORE
            passes_hybrid = len(matched_tokens) >= 1 and final_score >= MIN_HYBRID_SCORE and lex_sim >= 0.06
            if not (code_hit or clause_hit or passes_lexical or passes_semantic or passes_hybrid):
                continue
            retrieval_mode = "hybrid_vector"
        else:
            if not code_hit and not clause_hit:
                if len(q_token_set) >= 2 and len(matched_tokens) < 2:
                    continue
                if len(q_token_set) == 1 and len(matched_tokens) < 1:
                    continue
            boost = (0.35 if code_hit else 0.0) + (0.18 if clause_hit else 0.0)
            final_score = min(lex_sim + boost, 0.99)
            effective_min = MIN_EXACT_MATCH_SCORE if (code_hit or clause_hit) else min_score
            if final_score < effective_min:
                continue
            retrieval_mode = "lexical_tfidf"

        scored.append((final_score, sem_sim, lex_sim, retrieval_mode, rec))

    scored.sort(key=lambda item: item[0], reverse=True)

    results = []
    for rank, (score, sem_sim, lex_sim, retrieval_mode, rec) in enumerate(scored[:top_k], start=1):
        rec_toks = set(
            tokenize_text(
                f"{rec['document_code']} {rec['title']} {rec['section_title']} {rec['content']}"
            )
        )
        matched_q = q_token_set & rec_toks
        idf_query_coverage = round(
            sum(perm_q_weights[t] for t in matched_q) / perm_q_weight_total,
            3,
        )
        results.append({
            "citation_label": f"S{rank}",
            "chunk_id": rec["chunk_id"],
            "document_id": rec["document_id"],
            "document_code": rec["document_code"],
            "title": rec["title"],
            "version": rec["version"],
            "status": rec["status"],
            "access_level": rec.get("access_level", "standard"),
            "category": rec["category"],
            "owner_role": rec["owner_role"],
            "iso17025_clause": rec["iso17025_clause"],
            "clauses_referenced": rec.get("clauses_referenced", []),
            "effective_date": rec["effective_date"],
            "review_due_date": rec["review_due_date"],
            "section_number": rec["section_number"],
            "section_title": rec["section_title"],
            "page_number": rec["page_number"],
            "chunk_index": rec["chunk_index"],
            "excerpt": _build_excerpt(rec["content"], q_token_set),
            "content": rec["content"],
            "relevance_score": round(score, 4),
            "relevance_percentage": round(score * 100, 1),
            "semantic_score": round(sem_sim, 4),
            "lexical_score": round(lex_sim, 4),
            "idf_query_coverage": idf_query_coverage,
            "unmatched_oov_terms": unmatched_oov_terms,
            "retrieval_mode": retrieval_mode,
            "embedding_model": rec["embedding_model"],
            "is_synthetic": rec["is_synthetic"],
        })
    return results


__all__ = [
    "DEFAULT_TOP_K",
    "build_sop_index",
    "chunk_sop_content",
    "compute_text_sha256",
    "extract_text_from_sop_file",
    "get_vector_store_stats",
    "identify_effective_sops",
    "index_sop_document",
    "invalidate_sop_index_cache",
    "is_indexing_in_progress",
    "reindex_all_sops",
    "remove_document_from_index",
    "retrieve_relevant_sop_chunks",
]
