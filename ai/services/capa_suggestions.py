import csv
import os
from django.utils import timezone

from ai.models import CAPAAnalysisDraft
from ai.services.fishbone_analyzer import (
    CATEGORY_TO_PRIMARY_6M,
    FISHBONE_CATEGORIES,
    generate_fishbone_6m,
)
from ai.services.five_whys_generator import _extract_incident_entities
from ai.services.nc_classifier import REGISTER_CSV_PATH


def _lookup_register_capa_template(scenario_code: str, iso17025_clause: str) -> dict:
    if not os.path.exists(REGISTER_CSV_PATH):
        return {}

    fallback_row = {}
    with open(REGISTER_CSV_PATH, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if scenario_code and row.get("scenario_code") == scenario_code:
                return row
            if not fallback_row and iso17025_clause and row.get("iso17025_clause") == iso17025_clause:
                fallback_row = row
    return fallback_row


def _contextualize_action(text: str, entities: dict) -> str:
    if not text:
        return ""
    asset = entities.get("asset_or_ref")
    sample_count = entities.get("sample_count")
    updated = text
    if asset:
        updated = updated.replace("EQ-928", asset).replace("EQ-633", asset).replace("EQ-692", asset)
    if sample_count:
        for count_token in ("29 results", "36 results", "46 results", "29 samples", "36 samples", "46 samples"):
            if count_token in updated:
                unit = "results" if "results" in count_token else "samples"
                updated = updated.replace(count_token, f"{sample_count} {unit}")
    return updated


def generate_advisory_suggestions(draft: CAPAAnalysisDraft) -> dict:
    # Ensure 6M Fishbone exists before generating branch-specific suggestions
    if not draft.fishbone_6m:
        generate_fishbone_6m(draft)

    active_category = draft.final_category or draft.predicted_category
    active_severity = draft.final_severity or draft.predicted_severity
    primary_branch = CATEGORY_TO_PRIMARY_6M.get(active_category, "Method")
    entities = _extract_incident_entities(draft.incident_description)

    asset_label = entities.get("asset_or_ref") or "affected equipment/item"
    sample_label = f"{entities['sample_count']} affected samples" if entities.get("sample_count") else "affected test records"
    section_label = draft.lab_section or "laboratory section"

    reg_row = _lookup_register_capa_template(
        scenario_code=draft.predicted_scenario_code,
        iso17025_clause=draft.iso17025_clause,
    )

    branch_recommendations = {
        "Man": [
            {
                "id": "sug-man-1",
                "recommendation": f"Conduct targeted ISO/IEC 17025 refresher briefing for analysts in {section_label} on mandatory pre-use verification checks.",
                "target_system": "Training & Competence Matrix",
                "is_advisory": True,
                "is_accepted": False,
            },
            {
                "id": "sug-man-2",
                "recommendation": "Enforce second-person technical review sign-off prior to releasing test reports linked to the incident.",
                "target_system": "piLIMS Result Review Workflow",
                "is_advisory": True,
                "is_accepted": False,
            },
        ],
        "Machine": [
            {
                "id": "sug-machine-1",
                "recommendation": f"Immediately tag {asset_label} OUT OF SERVICE in piLIMS and schedule accredited external calibration/verification.",
                "target_system": "piLIMS Equipment & Calibration Module",
                "is_advisory": True,
                "is_accepted": False,
            },
            {
                "id": "sug-machine-2",
                "recommendation": "Enable automated piLIMS hard-stop lockouts when calibration due dates expire and configure 30-day and 7-day advance alerts.",
                "target_system": "piLIMS Automated Alerts & Locks",
                "is_advisory": True,
                "is_accepted": False,
            },
        ],
        "Method": [
            {
                "id": "sug-method-1",
                "recommendation": f"Revise section SOP in {section_label} to include a mandatory pre-execution readiness checklist step.",
                "target_system": "Document Control / SOP Register",
                "is_advisory": True,
                "is_accepted": False,
            },
            {
                "id": "sug-method-2",
                "recommendation": "Define explicit stop-work and Clause 7.10 nonconforming work escalation rules within the test method procedure.",
                "target_system": "Quality Management System (QMS)",
                "is_advisory": True,
                "is_accepted": False,
            },
        ],
        "Material": [
            {
                "id": "sug-material-1",
                "recommendation": "Quarantine and verify Certificates of Analysis (CoA), lot numbers, and expiry dates for associated reagents and reference standards.",
                "target_system": "piLIMS Inventory & Goods Receipt",
                "is_advisory": True,
                "is_accepted": False,
            },
        ],
        "Measurement": [
            {
                "id": "sug-measurement-1",
                "recommendation": f"Perform retrospective impact assessment across {sample_label} using reference check standards; issue amended reports if bias exceeds tolerance.",
                "target_system": "ISO/IEC 17025 Clause 7.10 Impact Review",
                "is_advisory": True,
                "is_accepted": False,
            },
        ],
        "Environment": [
            {
                "id": "sug-environment-1",
                "recommendation": f"Audit continuous temperature/humidity logger records in {section_label} during the incident window and configure threshold alarms.",
                "target_system": "piLIMS Environmental Monitoring",
                "is_advisory": True,
                "is_accepted": False,
            },
        ],
    }

    immediate_correction = _contextualize_action(
        reg_row.get("immediate_correction", ""),
        entities,
    ) or (
        f"Halt testing on {asset_label}; segregate/quarantine {sample_label} and evaluate measurement validity under ISO/IEC 17025 Clause 7.10."
    )

    corrective_action = _contextualize_action(
        reg_row.get("corrective_action", ""),
        entities,
    ) or (
        f"Resolve root cause in {section_label}, restore {asset_label} to compliant status, and issue amended test reports with customer notification where required."
    )

    preventive_action = _contextualize_action(
        reg_row.get("preventive_action", ""),
        entities,
    ) or (
        f"Configure automated piLIMS validation rules and scheduled QA audits to prevent recurrence across all laboratory sections."
    )

    effectiveness_check = reg_row.get("effectiveness_check") or (
        "Audit 20 random test and equipment records after 3 months; verify 100% compliance and zero recurrence."
    )
    owner_role = reg_row.get("action_owner_role") or "Quality Manager"

    affects_results = str(reg_row.get("affects_reported_results", "")).lower() == "true" or active_severity == "Critical"
    notify_customer = str(reg_row.get("customer_notification_required", "")).lower() == "true" or active_severity == "Critical"
    stop_work = str(reg_row.get("work_stopped", "")).lower() == "true" or active_severity == "Critical"

    suggestions_payload = {
        "is_advisory": True,
        "requires_human_approval": True,
        "source_reference_nc_id": reg_row.get("nc_id", "ISO17025-BASELINE"),
        "primary_fishbone_category": primary_branch,
        "recommended_owner_role": owner_role,
        "iso17025_risk_flags": {
            "affects_reported_results": affects_results,
            "customer_notification_required": notify_customer,
            "work_stopped": stop_work,
        },
        "capa_action_plan": {
            "immediate_correction": immediate_correction,
            "corrective_action": corrective_action,
            "preventive_action": preventive_action,
            "effectiveness_check": effectiveness_check,
            "is_edited_by_user": False,
        },
        "fishbone_branch_suggestions": branch_recommendations,
    }

    draft.fishbone_suggestions = suggestions_payload
    draft.save(update_fields=["fishbone_suggestions", "updated_at"])
    return suggestions_payload


def apply_fishbone_review(draft: CAPAAnalysisDraft, payload: dict) -> CAPAAnalysisDraft:
    if draft.approval_status == "approved":
        raise ValueError("Cannot edit an approved CAPA draft. Re-open draft before modifying.")

    current_fishbone = draft.fishbone_6m or {}
    incoming_fishbone = payload.get("fishbone_6m")

    if isinstance(incoming_fishbone, dict):
        updated_fishbone = {}
        for m_cat in FISHBONE_CATEGORIES:
            existing_branch = current_fishbone.get(m_cat, {"is_primary_category": False, "causes": []})
            incoming_branch = incoming_fishbone.get(m_cat)
            if not isinstance(incoming_branch, dict):
                updated_fishbone[m_cat] = existing_branch
                continue

            existing_by_id = {
                c.get("id"): c.get("cause", "")
                for c in existing_branch.get("causes", [])
                if isinstance(c, dict)
            }
            new_causes = []
            for idx, item in enumerate(incoming_branch.get("causes", []), start=1):
                cause_text = (item.get("cause") or "").strip()
                if not cause_text:
                    continue
                cause_id = item.get("id") or f"{m_cat.lower()}-user-{idx}"
                is_existing = cause_id in existing_by_id
                was_modified = is_existing and (cause_text != existing_by_id[cause_id])
                new_causes.append({
                    "id": cause_id,
                    "cause": cause_text,
                    "is_ai_generated": item.get("is_ai_generated", is_existing),
                    "is_edited_by_user": bool(
                        item.get("is_edited_by_user") or was_modified or not is_existing
                    ),
                })

            updated_fishbone[m_cat] = {
                "is_primary_category": bool(
                    incoming_branch.get("is_primary_category", existing_branch.get("is_primary_category", False))
                ),
                "causes": new_causes,
            }
        draft.fishbone_6m = updated_fishbone

    if "final_category" in payload and payload["final_category"]:
        draft.final_category = str(payload["final_category"]).strip()
        primary_6m = CATEGORY_TO_PRIMARY_6M.get(draft.final_category)
        if primary_6m and draft.fishbone_6m:
            for m_cat in FISHBONE_CATEGORIES:
                if m_cat in draft.fishbone_6m:
                    draft.fishbone_6m[m_cat]["is_primary_category"] = (m_cat == primary_6m)

    if "final_severity" in payload and payload["final_severity"]:
        draft.final_severity = str(payload["final_severity"]).strip()

    if "reviewer_notes" in payload:
        draft.reviewer_notes = str(payload["reviewer_notes"] or "").strip()

    draft.save(
        update_fields=[
            "fishbone_6m",
            "final_category",
            "final_severity",
            "reviewer_notes",
            "updated_at",
        ]
    )
    return draft


def approve_capa_draft(draft: CAPAAnalysisDraft, user, reviewer_notes: str = "") -> CAPAAnalysisDraft:
    if not draft.five_whys_chain:
        raise ValueError("Cannot approve CAPA draft before generating or completing the 5-Whys analysis.")
    if not draft.fishbone_6m:
        raise ValueError("Cannot approve CAPA draft before generating or completing the 6M Fishbone analysis.")

    if not draft.fishbone_suggestions:
        generate_advisory_suggestions(draft)

    if reviewer_notes:
        draft.reviewer_notes = reviewer_notes.strip()

    draft.approval_status = "approved"
    draft.approved_by = user
    draft.approved_at = timezone.now()
    draft.save(
        update_fields=[
            "approval_status",
            "approved_by",
            "approved_at",
            "reviewer_notes",
            "updated_at",
        ]
    )

    # Sync concise audit note to linked Investigation record if present
    if draft.investigation:
        root_cause_text = draft.five_whys_chain[-1].get("cause", "")
        action_plan = draft.fishbone_suggestions.get("capa_action_plan", {})
        audit_summary = (
            f"[AI-Assisted CAPA Approved | ISO 17025 Clause {draft.iso17025_clause} | "
            f"Category: {draft.final_category or draft.predicted_category} | "
            f"Severity: {draft.final_severity or draft.predicted_severity}] "
            f"Root Cause: {root_cause_text} | Corrective Action: {action_plan.get('corrective_action', '')}"
        )
        existing_findings = (draft.investigation.findings or "").strip()
        draft.investigation.findings = (
            f"{existing_findings}\n\n{audit_summary}" if existing_findings else audit_summary
        )
        draft.investigation.save(update_fields=["findings"])

    return draft