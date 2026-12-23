"""S2-13 & S2-14: Keep SOP vector index synchronized when SOPDocuments change."""

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from ai.models import SOPDocument, SOPIndexLog
from ai.services.sop_retrieval import (
    index_sop_document,
    invalidate_sop_index_cache,
    is_indexing_in_progress,
    remove_document_from_index,
)

INDEX_ONLY_FIELDS = {
    "index_status",
    "indexed_version",
    "indexed_checksum",
    "last_indexed_at",
    "sha256_checksum",
    "updated_at",
}


@receiver(post_save, sender=SOPDocument)
def sync_sop_vector_index_on_save(sender, instance: SOPDocument, created: bool, update_fields=None, **kwargs):
    if is_indexing_in_progress():
        return

    # Ignore internal index metadata bookkeeping saves
    if update_fields is not None and set(update_fields).issubset(INDEX_ONLY_FIELDS):
        return

    try:
        if instance.is_effective_for_indexing():
            reason = "Auto-indexed on creation" if created else "Auto-reindexed on document update"
            index_sop_document(instance, reason=reason)
        else:
            remove_document_from_index(
                instance,
                reason=f"Auto-excluded on save (status={instance.status}, is_deleted={instance.is_deleted})",
            )
    except Exception:
        # Failure is already recorded on instance.index_status and SOPIndexLog
        pass


@receiver(post_delete, sender=SOPDocument)
def log_sop_vector_removal_on_delete(sender, instance: SOPDocument, **kwargs):
    invalidate_sop_index_cache()
    try:
        SOPIndexLog.objects.create(
            document=None,
            document_code=instance.document_code,
            version=instance.version,
            action="deleted",
            chunks_count=0,
            vectors_count=0,
            reason="SOPDocument permanently deleted; cascaded chunks and vectors removed.",
        )
    except Exception:
        pass
