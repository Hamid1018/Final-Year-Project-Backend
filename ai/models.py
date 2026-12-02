import hashlib
import uuid
from django.conf import settings
from django.db import models
from app.models import BaseModel, IncomingMaterialSampleInspection, Instrument
from app.models import (
    BaseModel,
    IncomingMaterialSampleInspection,
    Instrument,
    Investigation,
)

class CertificateDocument(BaseModel):
    DOC_TYPE_CHOICES = [
        ("calibration_certificate", "Calibration Certificate"),
        ("supplier_certificate_of_analysis", "Supplier Certificate of Analysis (CoA)"),
        ("test_request_form", "Test Request Form"),
        ("instrument_printout", "Instrument Printout"),
        ("chain_of_custody", "Chain of Custody"),
        # Backward-compatible aliases
        ("calibration_cert", "Calibration Certificate (Legacy)"),
        ("supplier_coa", "Supplier CoA (Legacy)"),
    ]
    STATUS_CHOICES = [
        ("uploaded", "Uploaded"),
        ("processing", "Processing OCR"),
        ("ready_for_review", "Ready for Review"),
        ("confirmed", "Confirmed"),
        ("failed", "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document_type = models.CharField(
        max_length=50, choices=DOC_TYPE_CHOICES, default="calibration_certificate"
    )
    file = models.FileField(upload_to="ai_certificates/%Y/%m/")
    original_filename = models.CharField(max_length=255)
    file_extension = models.CharField(max_length=20)
    file_size_bytes = models.PositiveBigIntegerField(default=0)
    sha256_checksum = models.CharField(max_length=64, db_index=True)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default="uploaded")

    instrument = models.ForeignKey(
        Instrument,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="certificate_documents",
    )
    inspection = models.ForeignKey(
        IncomingMaterialSampleInspection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="certificate_documents",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="uploaded_certificates",
    )

    class Meta:
        db_table = "ai_certificatedocument"
        ordering = ["-created_at"]

    @staticmethod
    def compute_sha256(file_obj) -> str:
        hasher = hashlib.sha256()
        for chunk in file_obj.chunks():
            hasher.update(chunk)
        file_obj.seek(0)
        return hasher.hexdigest()
    
class OCRExtractionDraft(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.OneToOneField(
        CertificateDocument, on_delete=models.CASCADE, related_name="ocr_draft"
    )
    engine_used = models.CharField(max_length=80, default="PaddleOCR-PP-OCRv4")
    raw_ocr_blocks = models.JSONField(default=list)
    full_extracted_text = models.TextField(blank=True, default="")
    extracted_fields = models.JSONField(default=dict)
    field_confidences = models.JSONField(default=dict)
    low_confidence_flags = models.JSONField(default=list)
    validation_warnings = models.JSONField(default=list)
    overall_confidence = models.FloatField(default=0.0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_ocrextractiondraft"
        
class CAPAAnalysisDraft(models.Model):
    STATUS_CHOICES = [
        ("draft", "AI-Generated Draft"),
        ("approved", "Approved by Quality Manager"),
    ]
    FIVE_WHYS_STATE_CHOICES = [
        ("pending", "Pending Workflow Initialization"),
        ("ready", "Context Validated - Ready for Generation"),
        ("draft_generated", "5-Whys AI Draft Generated"),
        ("reviewed", "Reviewed & Edited by User"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    investigation = models.ForeignKey(
        Investigation,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="ai_capa_drafts",
    )
    incident_description = models.TextField()
    lab_section = models.CharField(max_length=120, blank=True, default="")

    # A4-01: Classification & Severity fields
    predicted_category = models.CharField(max_length=100)
    predicted_scenario_code = models.CharField(max_length=80, blank=True, default="")
    iso17025_clause = models.CharField(max_length=30, blank=True, default="")
    clause_title = models.CharField(max_length=150, blank=True, default="")
    predicted_severity = models.CharField(max_length=30)
    classification_confidence = models.FloatField(default=0.0)
    classification_explanation = models.TextField(blank=True, default="")

    # A4-02: 5-Whys Workflow & Structured Causal Chain
    five_whys_workflow_state = models.CharField(
        max_length=30, choices=FIVE_WHYS_STATE_CHOICES, default="pending"
    )
    five_whys_chain = models.JSONField(default=list)

    # A4-03: 6M Fishbone Root-Cause Categorization & Advisory Suggestions
    fishbone_6m = models.JSONField(default=dict)
    fishbone_suggestions = models.JSONField(default=dict)

    # Editable overrides & Quality Manager approval audit trail
    final_category = models.CharField(max_length=100, blank=True, default="")
    final_severity = models.CharField(max_length=30, blank=True, default="")
    reviewer_notes = models.TextField(blank=True, default="")
    is_ai_generated = models.BooleanField(default=True)
    approval_status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default="draft"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_capa_drafts",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_capa_drafts",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_capaanalysisdraft"
        ordering = ["-created_at"]