from ai.models import CAPAAnalysisDraft
from ai.services.five_whys_generator import _extract_incident_entities
from ai.services.nc_classifier import _load_register_index

FISHBONE_CATEGORIES = [
    "Man",
    "Machine",
    "Method",
    "Material",
    "Measurement",
    "Environment",
]

# Maps CSV root_cause_category values (including 'Management system') to primary 6M branches
CATEGORY_TO_PRIMARY_6M = {
    "Man": "Man",
    "Machine": "Machine",
    "Method": "Method",
    "Material": "Material",
    "Measurement": "Measurement",
    "Environment": "Environment",
    "Management system": "Machine",
}


def _get_register_root_causes(scenario_code: str, iso17025_clause: str) -> dict[str, list[str]]:
    records, _ = _load_register_index()
    grouped: dict[str, list[str]] = {cat: [] for cat in FISHBONE_CATEGORIES}

    for rec in records:
        if (scenario_code and rec.get("scenario_code") == scenario_code) or (
            iso17025_clause and rec.get("iso17025_clause") == iso17025_clause
        ):
            raw_cat = rec.get("root_cause_category", "Method")
            target_m = CATEGORY_TO_PRIMARY_6M.get(raw_cat, "Method")
            statement = (rec.get("root_cause_statement") or "").strip()
            if statement and statement not in grouped[target_m]:
                grouped[target_m].append(statement)
    return grouped


def generate_fishbone_6m(draft: CAPAAnalysisDraft) -> dict:
    active_category = draft.final_category or draft.predicted_category
    primary_branch = CATEGORY_TO_PRIMARY_6M.get(active_category, "Method")
    entities = _extract_incident_entities(draft.incident_description)

    asset_label = f" ({entities['asset_or_ref']})" if entities.get("asset_or_ref") else ""
    section_label = f" in {draft.lab_section}" if draft.lab_section else ""
    clause_label = (
        f"ISO/IEC 17025 Clause {draft.iso17025_clause} ({draft.clause_title})"
        if draft.iso17025_clause
        else "applicable ISO/IEC 17025 requirements"
    )

    # Pull terminal root cause from 5-Whys if already generated
    five_whys_root = ""
    if draft.five_whys_chain and isinstance(draft.five_whys_chain, list):
        five_whys_root = (draft.five_whys_chain[-1].get("cause") or "").strip()

    historical_causes = _get_register_root_causes(
        scenario_code=draft.predicted_scenario_code,
        iso17025_clause=draft.iso17025_clause,
    )

    baseline_6m = {
        "Man": [
            f"Pre-execution verification check{asset_label} not performed by analyst{section_label}.",
            "Reliance on manual visual inspection rather than mandatory system readiness confirmation.",
        ],
        "Machine": [
            f"Instrument/equipment status{asset_label} not locked or flagged when overdue/out-of-tolerance.",
            f"Calibration/maintenance schedule tracked outside automated system controls under {clause_label}.",
        ],
        "Method": [
            f"Standard operating procedure lacks a mandatory pre-run gate enforcing {clause_label}.",
            "Exception handling workflow for nonconforming conditions is not enforced prior to sample testing.",
        ],
        "Material": [
            "Reference standards, reagents, or consumables lot validity and expiry status require verification.",
            "Sample/material handling prerequisites not cross-checked against test method specifications.",
        ],
        "Measurement": [
            f"Potential measurement bias or invalid test results across affected samples{asset_label}.",
            "Intermediate quality control checks and uncertainty tolerances did not trigger an immediate hold.",
        ],
        "Environment": [
            f"Laboratory ambient conditions (temperature, humidity, storage){section_label} require audit for drift.",
            "Environmental monitoring logs lack automated out-of-limit alerting during active runs.",
        ],
    }

    # Enrich primary branch with historical register statements & 5-Whys terminal cause
    for hist_stmt in historical_causes.get(primary_branch, [])[:2]:
        if hist_stmt not in baseline_6m[primary_branch]:
            baseline_6m[primary_branch].insert(0, hist_stmt)

    if five_whys_root and five_whys_root not in baseline_6m[primary_branch]:
        baseline_6m[primary_branch].insert(0, five_whys_root)

    structured_fishbone = {}
    for m_category in FISHBONE_CATEGORIES:
        is_primary = m_category == primary_branch
        structured_fishbone[m_category] = {
            "is_primary_category": is_primary,
            "causes": [
                {
                    "id": f"{m_category.lower()}-{idx}",
                    "cause": text,
                    "is_ai_generated": True,
                    "is_edited_by_user": False,
                }
                for idx, text in enumerate(baseline_6m[m_category], start=1)
            ],
        }

    draft.fishbone_6m = structured_fishbone
    draft.is_ai_generated = True
    draft.save(update_fields=["fishbone_6m", "is_ai_generated", "updated_at"])

    return {
        "analysis_id": str(draft.id),
        "primary_fishbone_category": primary_branch,
        "iso17025_clause": draft.iso17025_clause,
        "clause_title": draft.clause_title,
        "is_ai_generated": draft.is_ai_generated,
        "fishbone_6m": structured_fishbone,
    }