import os
from rest_framework import serializers
from ai.models import CAPAAnalysisDraft, CertificateDocument, OCRExtractionDraft

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
MAX_FILE_SIZE = 15 * 1024 * 1024  # 15 MB


class OCRExtractionDraftSerializer(serializers.ModelSerializer):
    reviewed_by_email = serializers.SerializerMethodField()
    approved_by_email = serializers.SerializerMethodField()
    review_decision = serializers.SerializerMethodField()
    low_confidence_count = serializers.SerializerMethodField()

    class Meta:
        model = OCRExtractionDraft
        fields = [
            "id",
            "engine_used",
            "extracted_fields",
            "field_confidences",
            "low_confidence_flags",
            "low_confidence_count",
            "validation_warnings",
            "overall_confidence",
            "edited_fields",
            "review_decision",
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
        read_only_fields = [
            "id",
            "reviewed_by",
            "reviewed_by_email",
            "reviewed_at",
            "approved_by",
            "approved_by_email",
            "approved_at",
            "committed_lims_payload",
            "created_at",
            "updated_at",
        ]

    def get_reviewed_by_email(self, obj):
        return obj.reviewed_by.email if obj.reviewed_by else None

    def get_approved_by_email(self, obj):
        return obj.approved_by.email if obj.approved_by else None

    def get_review_decision(self, obj):
        if obj.approved_at:
            return "approved_with_edits" if obj.edited_fields else "approved"
        if obj.reviewed_at:
            return "reviewed_with_edits" if obj.edited_fields else "reviewed"
        return "pending_review"

    def get_low_confidence_count(self, obj):
        return len(obj.low_confidence_flags or [])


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
        if not uploaded_file:
            raise serializers.ValidationError("A certificate file is required.")

        ext = os.path.splitext(uploaded_file.name or "")[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise serializers.ValidationError(
                f"Unsupported file type '{ext or 'none'}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            )

        file_size = int(getattr(uploaded_file, "size", 0) or 0)
        if file_size <= 0:
            raise serializers.ValidationError("Uploaded file is empty (0 bytes).")

        if file_size > MAX_FILE_SIZE:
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