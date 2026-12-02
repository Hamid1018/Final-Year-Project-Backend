from datetime import datetime
from django.apps import apps
from django.utils import timezone

from ai.models import CertificateDocument, OCRExtractionDraft

DATE_FIELD_KEYS = {
    "calibration_date",
    "next_calibration_due",
    "due_date",
    "issue_date",
    "expiry_date",
    "manufacture_date",
    "sample_date",
    "received_date",
    "test_date",
}


def _normalize_date_if_possible(value: str) -> str:
    if not isinstance(value, str):
        return value
    cleaned = value.strip()
    if not cleaned:
        return cleaned
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return cleaned


def review_ocr_extraction_draft(
    doc: CertificateDocument,
    user,
    corrected_fields: dict | None = None,
    reviewer_notes: str | None = None,
    dismissed_warnings: list[str] | None = None,
) -> CertificateDocument:
    if doc.status == "approved":
        raise ValueError("Cannot edit an approved certificate document.")

    draft, _ = OCRExtractionDraft.objects.get_or_create(document=doc)
    fields = dict(draft.extracted_fields or {})
    confidences = dict(draft.field_confidences or {})
    existing_flags = list(draft.low_confidence_flags or [])
    edited_set = set(draft.edited_fields or [])
    corrected_keys = set()

    if isinstance(corrected_fields, dict):
        for key, raw_val in corrected_fields.items():
            normalized_val = (
                _normalize_date_if_possible(raw_val)
                if key in DATE_FIELD_KEYS
                else raw_val
            )
            if fields.get(key) != normalized_val:
                edited_set.add(key)
            corrected_keys.add(key)
            fields[key] = normalized_val
            confidences[key] = 1.0

    # Remove low-confidence flag objects/strings for any field reviewed by the analyst
    remaining_flags = [
        item
        for item in existing_flags
        if not (
            (isinstance(item, dict) and item.get("field") in corrected_keys)
            or (isinstance(item, str) and item in corrected_keys)
        )
    ]

    if isinstance(dismissed_warnings, list) and draft.validation_warnings:
        dismissed_set = {w.strip() for w in dismissed_warnings if isinstance(w, str)}
        draft.validation_warnings = [
            w
            for w in draft.validation_warnings
            if not (
                (isinstance(w, dict) and (w.get("code") in dismissed_set or w.get("message") in dismissed_set))
                or (isinstance(w, str) and w in dismissed_set)
            )
        ]

    if reviewer_notes is not None:
        draft.reviewer_notes = str(reviewer_notes).strip()

    draft.extracted_fields = fields
    draft.field_confidences = confidences
    draft.low_confidence_flags = remaining_flags
    draft.edited_fields = sorted(edited_set)
    draft.reviewed_by = user
    draft.reviewed_at = timezone.now()

    if confidences:
        numeric_scores = [float(v) for v in confidences.values() if isinstance(v, (int, float))]
        if numeric_scores:
            draft.overall_confidence = round(sum(numeric_scores) / len(numeric_scores), 4)

    draft.save()

    doc.status = "reviewed"
    doc.save(update_fields=["status", "updated_at"])
    doc.refresh_from_db()
    return doc


def _sync_to_linked_lims_models(doc: CertificateDocument, fields: dict) -> dict:
    synced_targets = []

    # 1. Sync calibration metadata to linked Instrument record if present
    if doc.instrument:
        inst = doc.instrument
        updated_inst_fields = []
        cal_date = fields.get("calibration_date") or fields.get("issue_date")
        due_date = fields.get("next_calibration_due") or fields.get("due_date")
        cert_no = fields.get("certificate_number") or fields.get("report_number")

        for attr_name in ("last_calibration_date", "calibration_date"):
            if cal_date and hasattr(inst, attr_name):
                setattr(inst, attr_name, cal_date)
                updated_inst_fields.append(attr_name)

        for attr_name in ("next_calibration_date", "calibration_due_date", "due_date"):
            if due_date and hasattr(inst, attr_name):
                setattr(inst, attr_name, due_date)
                updated_inst_fields.append(attr_name)

        for attr_name in ("calibration_certificate_no", "certificate_number"):
            if cert_no and hasattr(inst, attr_name):
                setattr(inst, attr_name, cert_no)
                updated_inst_fields.append(attr_name)

        if updated_inst_fields:
            inst.save(update_fields=updated_inst_fields)
        synced_targets.append({
            "model": "app.Instrument",
            "record_id": inst.pk,
            "updated_fields": updated_inst_fields,
        })

    # 2. Sync CoA / inspection metadata to linked IncomingMaterialSampleInspection if present
    if doc.inspection:
        insp = doc.inspection
        updated_insp_fields = []
        lot_no = fields.get("lot_number") or fields.get("batch_number")
        coa_no = fields.get("coa_number") or fields.get("certificate_number")
        expiry = fields.get("expiry_date")

        for attr_name in ("lot_number", "batch_number"):
            if lot_no and hasattr(insp, attr_name):
                setattr(insp, attr_name, lot_no)
                updated_insp_fields.append(attr_name)

        for attr_name in ("coa_number", "certificate_number"):
            if coa_no and hasattr(insp, attr_name):
                setattr(insp, attr_name, coa_no)
                updated_insp_fields.append(attr_name)

        if expiry and hasattr(insp, "expiry_date"):
            setattr(insp, "expiry_date", expiry)
            updated_insp_fields.append("expiry_date")

        if updated_insp_fields:
            insp.save(update_fields=updated_insp_fields)
        synced_targets.append({
            "model": "app.IncomingMaterialSampleInspection",
            "record_id": insp.pk,
            "updated_fields": updated_insp_fields,
        })

    return {
        "document_id": str(doc.id),
        "document_type": doc.document_type,
        "sha256_checksum": doc.sha256_checksum,
        "verified_fields": fields,
        "synced_lims_targets": synced_targets,
    }


def approve_and_commit_ocr_draft(
    doc: CertificateDocument,
    user,
    instrument_id: int | None = None,
    inspection_id: int | None = None,
    reviewer_notes: str = "",
    acknowledge_warnings: bool = False,
) -> CertificateDocument:
    if doc.status == "failed":
        raise ValueError("Cannot approve a document whose OCR extraction failed.")

    try:
        draft = doc.ocr_draft
    except OCRExtractionDraft.DoesNotExist:
        raise ValueError("Cannot approve document before running OCR extraction.")

    if draft.validation_warnings and not acknowledge_warnings:
        raise ValueError(
            "Unresolved validation warnings exist. Set 'acknowledge_warnings': true or resolve warnings during review before approving."
        )

    doc_update_fields = ["status", "updated_at"]
    if instrument_id is not None:
        Instrument = apps.get_model("app", "Instrument")
        doc.instrument = Instrument.objects.get(pk=instrument_id)
        doc_update_fields.append("instrument")

    if inspection_id is not None:
        Inspection = apps.get_model("app", "IncomingMaterialSampleInspection")
        doc.inspection = Inspection.objects.get(pk=inspection_id)
        doc_update_fields.append("inspection")

    commit_payload = _sync_to_linked_lims_models(doc, draft.extracted_fields or {})
    commit_payload["approved_by"] = getattr(user, "email", str(user.pk))
    commit_payload["committed_at"] = timezone.now().isoformat()

    if reviewer_notes:
        draft.reviewer_notes = reviewer_notes.strip()
    if not draft.reviewed_by:
        draft.reviewed_by = user
        draft.reviewed_at = timezone.now()

    draft.approved_by = user
    draft.approved_at = timezone.now()
    draft.committed_lims_payload = commit_payload
    draft.save()

    doc.status = "approved"
    doc.save(update_fields=doc_update_fields)
    doc.refresh_from_db()
    return doc