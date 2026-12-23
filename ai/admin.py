from django.contrib import admin
from ai.models import SOPChatMessage, SOPChatSession, SOPChunk, SOPDocument


@admin.register(SOPDocument)
class SOPDocumentAdmin(admin.ModelAdmin):
    list_display = ("document_code", "version", "title", "status", "iso17025_clause", "effective_date", "is_synthetic")
    list_filter = ("status", "category", "is_synthetic", "is_deleted")
    search_fields = ("document_code", "title", "iso17025_clause")


@admin.register(SOPChunk)
class SOPChunkAdmin(admin.ModelAdmin):
    list_display = ("document", "chunk_index", "section_number", "section_title", "page_number", "token_count")
    search_fields = ("section_title", "content", "document__document_code")


@admin.register(SOPChatSession)
class SOPChatSessionAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "created_at", "updated_at")
    search_fields = ("title", "user__email")


@admin.register(SOPChatMessage)
class SOPChatMessageAdmin(admin.ModelAdmin):
    list_display = ("session", "role", "generation_mode", "has_sufficient_evidence", "latency_ms", "created_at")
    list_filter = ("role", "generation_mode", "has_sufficient_evidence")
