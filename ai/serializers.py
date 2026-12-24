import os
from rest_framework import serializers
from ai.models import (
    CAPAAnalysisDraft,
    CertificateDocument,
    OCRExtractionDraft,
    SOPChatMessage,
    SOPChatSession,
    SOPChunk,
    SOPDocument,
)

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tiff"}
MAX_FILE_SIZE = 15 * 1024 * 1024  # 15 MB


class OCRExtractionDraftSerializer(serializers.ModelSerializer):
    reviewed_by_email = serializers.SerializerMethodField()
    approved_by_email = serializers.SerializerMethodField()

    class Meta:
        model = OCRExtractionDraft
        fields = [
            "id",
            "engine_used",
            "extracted_fields",
            "field_confidences",
            "low_confidence_flags",
            "validation_warnings",
            "overall_confidence",
            "edited_fields",
            "reviewer_notes",
            "reviewed_by",
            "reviewed_by_email",
            "reviewed_at",
            "approved_by",
            "approved_by_email",
            "approved_at",
            "committed_lims_payload",
            "raw_ocr_blocks",
            "full_extracted_text",
            "created_at",
            "updated_at",
        ]

    def get_reviewed_by_email(self, obj):
        return obj.reviewed_by.email if obj.reviewed_by else None

    def get_approved_by_email(self, obj):
        return obj.approved_by.email if obj.approved_by else None


class CertificateDocumentSerializer(serializers.ModelSerializer):
    file_url = serializers.SerializerMethodField()
    ocr_draft = OCRExtractionDraftSerializer(read_only=True)

    class Meta:
        model = CertificateDocument
        fields = [
            "id",
            "document_type",
            "file",
            "file_url",
            "original_filename",
            "file_extension",
            "file_size_bytes",
            "sha256_checksum",
            "status",
            "instrument",
            "inspection",
            "created_at",
            "updated_at",
            "ocr_draft",
        ]
        read_only_fields = [
            "id",
            "file_url",
            "original_filename",
            "file_extension",
            "file_size_bytes",
            "sha256_checksum",
            "status",
            "created_at",
            "updated_at",
            "ocr_draft",
        ]

    def get_file_url(self, obj):
        request = self.context.get("request")
        if obj.file and request:
            return request.build_absolute_uri(obj.file.url)
        return obj.file.url if obj.file else None

    def validate_file(self, uploaded_file):
        ext = os.path.splitext(uploaded_file.name)[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise serializers.ValidationError(
                f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            )
        if uploaded_file.size > MAX_FILE_SIZE:
            raise serializers.ValidationError("File size must not exceed 15 MB.")
        return uploaded_file


class CAPAAnalysisDraftSerializer(serializers.ModelSerializer):
    approved_by_email = serializers.SerializerMethodField()

    class Meta:
        model = CAPAAnalysisDraft
        fields = [
            "id",
            "investigation",
            "incident_description",
            "lab_section",
            "predicted_category",
            "predicted_scenario_code",
            "iso17025_clause",
            "clause_title",
            "predicted_severity",
            "classification_confidence",
            "classification_explanation",
            "five_whys_workflow_state",
            "five_whys_chain",
            "fishbone_6m",
            "fishbone_suggestions",
            "final_category",
            "final_severity",
            "reviewer_notes",
            "is_ai_generated",
            "approval_status",
            "approved_by",
            "approved_by_email",
            "approved_at",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "predicted_category",
            "predicted_scenario_code",
            "iso17025_clause",
            "clause_title",
            "predicted_severity",
            "classification_confidence",
            "classification_explanation",
            "five_whys_workflow_state",
            "five_whys_chain",
            "fishbone_6m",
            "fishbone_suggestions",
            "is_ai_generated",
            "approval_status",
            "approved_by",
            "approved_by_email",
            "approved_at",
            "created_at",
        ]

    def get_approved_by_email(self, obj):
        return obj.approved_by.email if obj.approved_by else None


class SOPChatQuestionSerializer(serializers.Serializer):
    question = serializers.CharField(
        min_length=2,
        max_length=1500,
        trim_whitespace=True,
        error_messages={
            "blank": "Please enter an SOP question.",
            "min_length": "Please enter a slightly longer SOP question (at least 2 characters).",
            "max_length": "Question must not exceed 1500 characters.",
        },
    )
    session_id = serializers.UUIDField(required=False, allow_null=True)
    top_k = serializers.IntegerField(required=False, min_value=1, max_value=8, default=4)
    include_obsolete = serializers.BooleanField(required=False, default=False)


class SOPChatMessageSerializer(serializers.ModelSerializer):
    created_at_iso = serializers.DateTimeField(source="created_at", format="%Y-%m-%dT%H:%M:%SZ", read_only=True) #type:ignore
    llm_notice = serializers.SerializerMethodField()
    provider = serializers.SerializerMethodField()
    needs_clarification = serializers.SerializerMethodField()
    clarification_options = serializers.SerializerMethodField()
    evidence_assessment = serializers.SerializerMethodField()

    class Meta:
        model = SOPChatMessage
        fields = [
            "id",
            "role",
            "content",
            "citations",
            "has_sufficient_evidence",
            "needs_clarification",
            "clarification_options",
            "evidence_assessment",
            "generation_mode",
            "model_used",
            "provider",
            "llm_notice",
            "latency_ms",
            "created_at",
            "created_at_iso",
        ]

    def get_llm_notice(self, obj):
        return (obj.metadata or {}).get("llm_notice", "")

    def get_provider(self, obj):
        return (obj.metadata or {}).get("provider", "")

    def get_needs_clarification(self, obj):
        return bool((obj.metadata or {}).get("needs_clarification", False))

    def get_clarification_options(self, obj):
        return (obj.metadata or {}).get("clarification_options", [])

    def get_evidence_assessment(self, obj):
        return (obj.metadata or {}).get("evidence_assessment", {})


class SOPChatSessionSerializer(serializers.ModelSerializer):
    message_count = serializers.IntegerField(read_only=True)
    last_message_preview = serializers.SerializerMethodField()
    updated_at_iso = serializers.DateTimeField(source="updated_at", format="%Y-%m-%dT%H:%M:%SZ", read_only=True) #type:ignore

    class Meta:
        model = SOPChatSession
        fields = [
            "id",
            "title",
            "message_count",
            "last_message_preview",
            "created_at",
            "updated_at",
            "updated_at_iso",
        ]

    def get_last_message_preview(self, obj):
        if hasattr(obj, "_last_msg_content"):
            return (obj._last_msg_content or "")[:90]
        last = obj.messages.order_by("-created_at").values_list("content", flat=True).first()
        return (last or "")[:90]


class SOPChunkSerializer(serializers.ModelSerializer):
    embedding_model = serializers.SerializerMethodField()
    embedding_dim = serializers.SerializerMethodField()

    class Meta:
        model = SOPChunk
        fields = [
            "id",
            "chunk_index",
            "section_number",
            "section_title",
            "iso17025_clause",
            "clauses_referenced",
            "page_number",
            "chunk_hash",
            "token_count",
            "embedding_model",
            "embedding_dim",
            "content",
        ]

    def get_embedding_model(self, obj):
        vec = getattr(obj, "vector_record", None)
        return vec.embedding_model if vec else ""

    def get_embedding_dim(self, obj):
        vec = getattr(obj, "vector_record", None)
        return vec.embedding_dim if vec else None


class SOPDocumentListSerializer(serializers.ModelSerializer):
    chunk_count = serializers.IntegerField(read_only=True)
    vector_count = serializers.IntegerField(read_only=True)
    embedding_model = serializers.SerializerMethodField()

    class Meta:
        model = SOPDocument
        fields = [
            "id",
            "document_code",
            "title",
            "version",
            "status",
            "access_level",
            "allowed_role_names",
            "iso17025_clause",
            "category",
            "owner_role",
            "effective_date",
            "review_due_date",
            "is_synthetic",
            "index_status",
            "indexed_version",
            "last_indexed_at",
            "chunk_count",
            "vector_count",
            "embedding_model",
        ]

    def get_embedding_model(self, obj):
        first_vec = obj.vector_records.values_list("embedding_model", flat=True).first()
        return first_vec or ""


class SOPDocumentDetailSerializer(serializers.ModelSerializer):
    chunks = SOPChunkSerializer(many=True, read_only=True)
    vector_count = serializers.SerializerMethodField()
    embedding_model = serializers.SerializerMethodField()

    class Meta:
        model = SOPDocument
        fields = [
            "id",
            "document_code",
            "title",
            "version",
            "status",
            "access_level",
            "allowed_roles",
            "allowed_role_names",
            "iso17025_clause",
            "category",
            "owner_role",
            "effective_date",
            "review_due_date",
            "sha256_checksum",
            "is_synthetic",
            "index_status",
            "indexed_version",
            "indexed_checksum",
            "last_indexed_at",
            "withdrawn_at",
            "withdrawal_reason",
            "vector_count",
            "embedding_model",
            "chunks",
        ]

    def get_vector_count(self, obj):
        return obj.vector_records.count()

    def get_embedding_model(self, obj):
        return obj.vector_records.values_list("embedding_model", flat=True).first() or ""


class SOPDocumentWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = SOPDocument
        fields = [
            "id",
            "document_code",
            "title",
            "version",
            "status",
            "access_level",
            "allowed_roles",
            "allowed_role_names",
            "iso17025_clause",
            "category",
            "owner_role",
            "effective_date",
            "review_due_date",
            "file",
            "raw_content",
            "withdrawal_reason",
            "is_synthetic",
        ]
        read_only_fields = ["id"]

    def validate_file(self, uploaded_file):
        from ai.services.sop_extraction import validate_sop_file

        try:
            validate_sop_file(uploaded_file)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))
        return uploaded_file