import os
from ai.models import CAPAAnalysisDraft, CertificateDocument, OCRExtractionDraft
from rest_framework import serializers
from ai.models import CertificateDocument, OCRExtractionDraft

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tiff"}
MAX_FILE_SIZE = 15 * 1024 * 1024  # 15 MB


    
class OCRExtractionDraftSerializer(serializers.ModelSerializer):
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
            "raw_ocr_blocks",
            "full_extracted_text",
            "created_at",
        ]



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
            "final_category",
            "final_severity",
            "is_ai_generated",
            "approval_status",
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
            "is_ai_generated",
            "approval_status",
            "created_at",
        ]
    
    
