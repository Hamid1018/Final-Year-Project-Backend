from django.contrib import admin
from ai.models import (
    SOPChatMessage,
    SOPChatSession,
    SOPChunk,
    SOPDocument,
    SOPIndexLog,
    SOPVectorRecord,
)


@admin.register(SOPDocument)
class SOPDocumentAdmin(admin.ModelAdmin):
    list_display = (
        "document_code",
        "version",
        "title",
        "status",
        "access_level",
        "index_status",
        "indexed_version",
        "iso17025_clause",
        "effective_date",
        "last_indexed_at",
        "is_synthetic",
    )
    list_filter = ("status", "access_level", "index_status", "category", "is_synthetic", "is_deleted")
    search_fields = ("document_code", "title", "iso17025_clause")


@admin.register(SOPChunk)
class SOPChunkAdmin(admin.ModelAdmin):
    list_display = ("document", "chunk_index", "section_number", "section_title", "page_number", "token_count")
    search_fields = ("section_title", "content", "document__document_code")


@admin.register(SOPVectorRecord)
class SOPVectorRecordAdmin(admin.ModelAdmin):
    list_display = (
        "document_code",
        "version",
        "status",
        "access_level",
        "section_number",
        "iso17025_clause",
        "embedding_model",
        "embedding_dim",
        "indexed_at",
    )
    list_filter = ("status", "access_level", "embedding_model")
    search_fields = ("document_code", "section_title", "iso17025_clause")


@admin.register(SOPIndexLog)
class SOPIndexLogAdmin(admin.ModelAdmin):
    list_display = (
        "document_code",
        "version",
        "action",
        "chunks_count",
        "vectors_count",
        "embedding_model",
        "created_at",
    )
    list_filter = ("action", "embedding_model")
    search_fields = ("document_code", "reason")


@admin.register(SOPChatSession)
class SOPChatSessionAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "created_at", "updated_at")
    search_fields = ("title", "user__email")


@admin.register(SOPChatMessage)
class SOPChatMessageAdmin(admin.ModelAdmin):
    list_display = ("session", "role", "generation_mode", "has_sufficient_evidence", "latency_ms", "created_at")
    list_filter = ("role", "generation_mode", "has_sufficient_evidence")
