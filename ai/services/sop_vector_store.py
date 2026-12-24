"""S2-12: Database-backed Vector Store repository (MySQL-compatible, pgvector-ready interface)."""

import numpy as np
from django.db import transaction
from django.db.models import Count, Max

from ai.models import SOPChunk, SOPDocument, SOPIndexLog, SOPVectorRecord


@transaction.atomic
def upsert_document_vectors(
    doc: SOPDocument,
    chunks: list[SOPChunk],
    vectors: list[list[float]],
    embedding_model: str,
    embedding_dim: int,
) -> int:
    """Replaces all vector entries for `doc` atomically with current version metadata."""
    if len(chunks) != len(vectors):
        raise ValueError("Chunk count and embedding vector count must match.")

    SOPVectorRecord.objects.filter(document=doc).delete()

    records = []
    for chunk, vec in zip(chunks, vectors):
        records.append(
            SOPVectorRecord(
                document=doc,
                chunk=chunk,
                document_code=doc.document_code,
                version=doc.version,
                status=doc.status,
                access_level=doc.access_level,
                effective_date=doc.effective_date,
                iso17025_clause=chunk.iso17025_clause or doc.iso17025_clause,
                section_number=chunk.section_number,
                section_title=chunk.section_title,
                page_number=chunk.page_number,
                chunk_index=chunk.chunk_index,
                chunk_hash=chunk.chunk_hash,
                embedding_model=embedding_model,
                embedding_dim=embedding_dim,
                embedding=vec,
            )
        )

    SOPVectorRecord.objects.bulk_create(records)
    return len(records)


@transaction.atomic
def delete_document_vectors(doc: SOPDocument) -> int:
    """Removes all vectors for a document from the vector store."""
    deleted_count, _ = SOPVectorRecord.objects.filter(document=doc).delete()
    return deleted_count


def load_active_vector_records(embedding_model: str | None = None, permitted_doc_ids=None):
    """Loads active vectors strictly belonging to permitted, effective, non-deleted SOP documents."""
    qs = (
        SOPVectorRecord.objects.filter(
            status="effective",
            document__status="effective",
            document__is_deleted=False,
        )
        .select_related("document", "chunk")
        .order_by("document_code", "chunk_index")
    )
    if permitted_doc_ids is not None:
        qs = qs.filter(document_id__in=permitted_doc_ids)
    if embedding_model:
        qs = qs.filter(embedding_model=embedding_model)
    return list(qs)


def cosine_similarity_scores(query_vector: list[float], matrix_vectors: list[list[float]]) -> np.ndarray:
    """Computes cosine similarity between one query vector and N stored vectors via NumPy."""
    if not query_vector or not matrix_vectors:
        return np.array([], dtype=np.float32)

    q = np.asarray(query_vector, dtype=np.float32)
    q_norm = float(np.linalg.norm(q))
    if q_norm == 0.0:
        return np.zeros(len(matrix_vectors), dtype=np.float32)
    q = q / q_norm

    mat = np.asarray(matrix_vectors, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms = np.where(norms == 0.0, 1.0, norms)
    mat_norm = mat / norms
    return mat_norm @ q


def identify_effective_sops() -> dict:
    """S2-08: Inventories effective SOPs, stale/pending effective SOPs, and excluded docs."""
    all_docs = list(SOPDocument.objects.annotate(
        chunk_count=Count("chunks", distinct=True),
        vector_count=Count("vector_records", distinct=True),
    ).order_by("document_code", "-version"))

    effective = []
    needs_indexing = []
    excluded = []

    for doc in all_docs:
        summary = {
            "id": str(doc.id),
            "document_code": doc.document_code,
            "version": doc.version,
            "title": doc.title,
            "status": doc.status,
            "is_deleted": doc.is_deleted,
            "iso17025_clause": doc.iso17025_clause,
            "effective_date": doc.effective_date.isoformat() if doc.effective_date else None,
            "index_status": doc.index_status,
            "indexed_version": doc.indexed_version,
            "chunk_count": doc.chunk_count,
            "vector_count": doc.vector_count,
            "last_indexed_at": doc.last_indexed_at.isoformat() if doc.last_indexed_at else None,
        }
        if doc.is_effective_for_indexing():
            effective.append(summary)
            if (
                doc.index_status != "indexed"
                or doc.indexed_version != doc.version
                or doc.vector_count == 0
                or doc.vector_count != doc.chunk_count
            ):
                needs_indexing.append(summary)
        else:
            excluded.append(summary)

    return {
        "effective_sops": effective,
        "needs_indexing": needs_indexing,
        "excluded_sops": excluded,
    }


def get_vector_store_stats(recent_log_limit: int = 15) -> dict:
    """Returns summary metrics for the SOP vector store and recent index audit logs."""
    inventory = identify_effective_sops()
    active_vectors = SOPVectorRecord.objects.filter(
        status="effective",
        document__status="effective",
        document__is_deleted=False,
    )
    vector_count = active_vectors.count()
    models_breakdown = list(
        active_vectors.values("embedding_model", "embedding_dim")
        .annotate(count=Count("id"))
        .order_by("-count")
    )
    last_indexed = active_vectors.aggregate(last=Max("indexed_at"))["last"]

    status_counts = dict(
        SOPDocument.objects.filter(is_deleted=False)
        .values_list("status")
        .annotate(c=Count("id"))
    )
    access_counts = dict(
        SOPDocument.objects.filter(is_deleted=False, status="effective")
        .values_list("access_level")
        .annotate(c=Count("id"))
    )
    deleted_count = SOPDocument.objects.filter(is_deleted=True).count()
    stale_non_effective_vectors = SOPVectorRecord.objects.exclude(
        document__status="effective",
        document__is_deleted=False,
    ).count()

    recent_logs = [
        {
            "id": str(log.id),
            "document_code": log.document_code,
            "version": log.version,
            "action": log.action,
            "chunks_count": log.chunks_count,
            "vectors_count": log.vectors_count,
            "embedding_model": log.embedding_model,
            "reason": log.reason,
            "created_at": log.created_at.isoformat(),
        }
        for log in SOPIndexLog.objects.all()[:recent_log_limit]
    ]

    return {
        "documents_by_status": {
            "effective": status_counts.get("effective", 0),
            "draft": status_counts.get("draft", 0),
            "superseded": status_counts.get("superseded", 0),
            "withdrawn": status_counts.get("withdrawn", 0),
            "deleted": deleted_count,
        },
        "effective_by_access_level": {
            "standard": access_counts.get("standard", 0),
            "restricted": access_counts.get("restricted", 0),
            "confidential": access_counts.get("confidential", 0),
        },
        "effective_count": len(inventory["effective_sops"]),
        "needs_indexing_count": len(inventory["needs_indexing"]),
        "excluded_count": len(inventory["excluded_sops"]),
        "active_vector_count": vector_count,
        "stale_non_effective_vector_count": stale_non_effective_vectors,
        "embedding_models": models_breakdown,
        "last_indexed_at": last_indexed.isoformat() if last_indexed else None,
        "recent_logs": recent_logs,
    }
