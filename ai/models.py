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

class CertificateDocument(models.Model):
    DOCUMENT_TYPE_CHOICES = [
        ("calibration_certificate", "Calibration Certificate"),
        ("supplier_certificate_of_analysis", "Supplier Certificate of Analysis"),
        ("test_request_form", "Test Request Form"),
        ("instrument_printout", "Instrument Printout"),
        ("chain_of_custody", "Chain of Custody"),
    ]
    STATUS_CHOICES = [
        ("uploaded", "Uploaded"),
        ("processing", "Processing OCR"),
        ("ready_for_review", "Ready for Review"),
        ("reviewed", "Reviewed & Corrected by Analyst"),
        ("approved", "Approved & Committed to LIMS"),
        ("failed", "OCR Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document_type = models.CharField(max_length=50, choices=DOCUMENT_TYPE_CHOICES)
    file = models.FileField(upload_to="ai_certificates/%Y/%m/")
    original_filename = models.CharField(max_length=255)
    file_extension = models.CharField(max_length=15)
    file_size_bytes = models.BigIntegerField(default=0)
    sha256_checksum = models.CharField(max_length=64, blank=True, default="")
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default="uploaded")
    instrument = models.ForeignKey(
        "app.Instrument",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ai_certificate_documents",
    )
    inspection = models.ForeignKey(
        "app.IncomingMaterialSampleInspection",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ai_certificate_documents",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_certificate_documents",
    )
    is_deleted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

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
        CertificateDocument,
        on_delete=models.CASCADE,
        related_name="ocr_draft",
    )
    engine_used = models.CharField(max_length=60, default="rapidocr-ppocrv4")
    extracted_fields = models.JSONField(default=dict)
    field_confidences = models.JSONField(default=dict)
    low_confidence_flags = models.JSONField(default=list)
    validation_warnings = models.JSONField(default=list)
    overall_confidence = models.FloatField(default=0.0)
    raw_ocr_blocks = models.JSONField(default=list)
    full_extracted_text = models.TextField(blank=True, default="")

    # S1-12 & S1-13: Human Review, Field Corrections & Approval Audit Trail
    edited_fields = models.JSONField(default=list)
    reviewer_notes = models.TextField(blank=True, default="")
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_ocr_drafts",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_ocr_drafts",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    committed_lims_payload = models.JSONField(default=dict)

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


class SOPDocument(models.Model):
    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("effective", "Effective (Approved)"),
        ("superseded", "Superseded"),
        ("withdrawn", "Withdrawn"),
    ]
    INDEX_STATUS_CHOICES = [
        ("pending", "Pending Indexing"),
        ("indexed", "Indexed in Vector Store"),
        ("excluded", "Excluded (Non-Effective)"),
        ("failed", "Indexing Failed"),
    ]
    ACCESS_LEVEL_CHOICES = [
        ("standard", "Standard (All Authenticated Staff)"),
        ("restricted", "Restricted (Authorized Roles Only)"),
        ("confidential", "Confidential (QA / Management / Document Control)"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document_code = models.CharField(max_length=60)
    title = models.CharField(max_length=255)
    version = models.CharField(max_length=30, default="1.0")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="draft")
    iso17025_clause = models.CharField(max_length=40, blank=True, default="")
    category = models.CharField(max_length=120, blank=True, default="")
    owner_role = models.CharField(max_length=120, blank=True, default="")
    effective_date = models.DateField(null=True, blank=True)
    review_due_date = models.DateField(null=True, blank=True)
    file = models.FileField(upload_to="ai_sops/%Y/%m/", null=True, blank=True)
    raw_content = models.TextField(blank=True, default="")
    sha256_checksum = models.CharField(max_length=64, blank=True, default="")
    is_synthetic = models.BooleanField(default=False)
    is_deleted = models.BooleanField(default=False)

    # A1-03: Document access control & role-based retrieval restrictions
    access_level = models.CharField(
        max_length=20,
        choices=ACCESS_LEVEL_CHOICES,
        default="standard",
        db_index=True,
    )
    allowed_roles = models.ManyToManyField(
        "app.Role",
        blank=True,
        related_name="accessible_sop_documents",
    )
    allowed_role_names = models.JSONField(default=list, blank=True)

    # A1-02: Approval, withdrawal, and vector index lifecycle metadata
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_sop_documents",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawal_reason = models.TextField(blank=True, default="")
    index_status = models.CharField(
        max_length=25, choices=INDEX_STATUS_CHOICES, default="pending"
    )
    indexed_version = models.CharField(max_length=30, blank=True, default="")
    indexed_checksum = models.CharField(max_length=64, blank=True, default="")
    last_indexed_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_sop_documents",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_sopdocument"
        ordering = ["document_code", "-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["document_code", "version"],
                name="unique_sop_code_version",
            )
        ]

    def is_effective_for_indexing(self) -> bool:
        return self.status == "effective" and not self.is_deleted

    def __str__(self):
        return f"{self.document_code} v{self.version} — {self.title}"


class SOPChunk(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(
        SOPDocument,
        on_delete=models.CASCADE,
        related_name="chunks",
    )
    chunk_index = models.PositiveIntegerField()
    section_number = models.CharField(max_length=40, blank=True, default="")
    section_title = models.CharField(max_length=255, blank=True, default="")
    iso17025_clause = models.CharField(max_length=40, blank=True, default="")
    clauses_referenced = models.JSONField(default=list)
    page_number = models.PositiveIntegerField(default=1)
    content = models.TextField()
    chunk_hash = models.CharField(max_length=64, blank=True, default="")
    token_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ai_sopchunk"
        ordering = ["document", "chunk_index"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "chunk_index"],
                name="unique_sop_document_chunk_index",
            )
        ]

    def __str__(self):
        section = f"Sec {self.section_number}" if self.section_number else f"Chunk {self.chunk_index}"
        return f"{self.document.document_code} v{self.document.version} ({section})"


class SOPVectorRecord(models.Model):
    """Stores dense embeddings and denormalized version metadata for effective SOP chunks."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(
        SOPDocument,
        on_delete=models.CASCADE,
        related_name="vector_records",
    )
    chunk = models.OneToOneField(
        SOPChunk,
        on_delete=models.CASCADE,
        related_name="vector_record",
    )
    document_code = models.CharField(max_length=60, db_index=True)
    version = models.CharField(max_length=30, db_index=True)
    status = models.CharField(max_length=20, db_index=True, default="effective")
    access_level = models.CharField(max_length=20, db_index=True, default="standard")
    effective_date = models.DateField(null=True, blank=True)
    iso17025_clause = models.CharField(max_length=40, blank=True, default="", db_index=True)
    section_number = models.CharField(max_length=40, blank=True, default="")
    section_title = models.CharField(max_length=255, blank=True, default="")
    page_number = models.PositiveIntegerField(default=1)
    chunk_index = models.PositiveIntegerField()
    chunk_hash = models.CharField(max_length=64, blank=True, default="")
    embedding_model = models.CharField(max_length=120, db_index=True)
    embedding_dim = models.PositiveIntegerField(default=384)
    embedding = models.JSONField(default=list)
    indexed_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_sopvectorrecord"
        ordering = ["document_code", "chunk_index"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "chunk_index"],
                name="unique_sop_vector_doc_chunk",
            )
        ]

    def __str__(self):
        return f"Vector {self.document_code} v{self.version} #{self.chunk_index} ({self.embedding_model})"


class SOPIndexLog(models.Model):
    """Audit trail of SOP vector indexing, reindexing, and withdrawal/exclusion events."""

    ACTION_CHOICES = [
        ("indexed", "Indexed"),
        ("reindexed", "Reindexed"),
        ("excluded", "Excluded (Non-Effective)"),
        ("withdrawn", "Removed (Withdrawn)"),
        ("superseded", "Removed (Superseded)"),
        ("deleted", "Removed (Deleted)"),
        ("failed", "Indexing Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(
        SOPDocument,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="index_logs",
    )
    document_code = models.CharField(max_length=60, db_index=True)
    version = models.CharField(max_length=30)
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    chunks_count = models.PositiveIntegerField(default=0)
    vectors_count = models.PositiveIntegerField(default=0)
    embedding_model = models.CharField(max_length=120, blank=True, default="")
    reason = models.CharField(max_length=255, blank=True, default="")
    details = models.JSONField(default=dict)
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sop_index_logs",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ai_sopindexlog"
        ordering = ["-created_at"]

    def __str__(self):
        return f"[{self.action}] {self.document_code} v{self.version}"


class SOPChatSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sop_chat_sessions",
    )
    title = models.CharField(max_length=200, default="New SOP Chat")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_sopchatsession"
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.title} ({self.user_id})" #type:ignore


class SOPChatMessage(models.Model):
    ROLE_CHOICES = [
        ("user", "User"),
        ("assistant", "Assistant"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        SOPChatSession,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=15, choices=ROLE_CHOICES)
    content = models.TextField()
    citations = models.JSONField(default=list)
    has_sufficient_evidence = models.BooleanField(default=True)
    generation_mode = models.CharField(max_length=30, blank=True, default="")
    model_used = models.CharField(max_length=120, blank=True, default="")
    latency_ms = models.PositiveIntegerField(null=True, blank=True)
    retrieved_chunk_ids = models.JSONField(default=list)
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ai_sopchatmessage"
        ordering = ["created_at"]

    def __str__(self):
        return f"[{self.role}] {self.content[:50]}"