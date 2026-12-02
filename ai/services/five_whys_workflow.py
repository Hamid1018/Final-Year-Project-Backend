from ai.models import CAPAAnalysisDraft
from ai.services.nc_classifier import _load_register_index

REQUIRED_STEPS = 5


def parse_register_five_whys(raw_pipe_string: str) -> list[str]:
    if not raw_pipe_string:
        return []
    return [part.strip() for part in raw_pipe_string.split("|") if part.strip()]


def get_reference_causal_chains(
    scenario_code: str, iso17025_clause: str, limit: int = 3
) -> list[dict]:
    records, _ = _load_register_index()
    matches = []
    seen_chains = set()

    for rec in records:
        if scenario_code and rec.get("scenario_code") == scenario_code:
            steps = parse_register_five_whys(rec.get("five_whys", ""))
            signature = tuple(steps)
            if len(steps) == REQUIRED_STEPS and signature not in seen_chains:
                seen_chains.add(signature)
                matches.append({
                    "nc_id": rec.get("nc_id", ""),
                    "scenario_code": rec.get("scenario_code", ""),
                    "iso17025_clause": rec.get("iso17025_clause", ""),
                    "root_cause_category": rec.get("root_cause_category", ""),
                    "steps": steps,
                })
        if len(matches) >= limit:
            break

    # Fallback by ISO clause if scenario_code had fewer than `limit` unique chains
    if len(matches) < limit and iso17025_clause:
        for rec in records:
            if rec.get("iso17025_clause") == iso17025_clause:
                steps = parse_register_five_whys(rec.get("five_whys", ""))
                signature = tuple(steps)
                if len(steps) == REQUIRED_STEPS and signature not in seen_chains:
                    seen_chains.add(signature)
                    matches.append({
                        "nc_id": rec.get("nc_id", ""),
                        "scenario_code": rec.get("scenario_code", ""),
                        "iso17025_clause": rec.get("iso17025_clause", ""),
                        "root_cause_category": rec.get("root_cause_category", ""),
                        "steps": steps,
                    })
            if len(matches) >= limit:
                break

    return matches


def initialize_five_whys_workflow(draft: CAPAAnalysisDraft) -> dict:
    if not draft.incident_description:
        raise ValueError("Cannot initialize 5-Whys workflow without an incident description.")

    active_category = draft.final_category or draft.predicted_category
    active_severity = draft.final_severity or draft.predicted_severity

    reference_chains = get_reference_causal_chains(
        scenario_code=draft.predicted_scenario_code,
        iso17025_clause=draft.iso17025_clause,
    )

    # Build the structured 5-step workflow skeleton
    skeleton_steps = [
        {
            "step": idx,
            "why_question": f"Why #{idx}: Why did the preceding condition occur?",
            "cause": "",
            "is_ai_generated": True,
            "is_edited_by_user": False,
        }
        for idx in range(1, REQUIRED_STEPS + 1)
    ]

    if draft.five_whys_workflow_state == "pending":
        draft.five_whys_workflow_state = "ready"
        if not draft.five_whys_chain:
            draft.five_whys_chain = skeleton_steps
        draft.save(update_fields=["five_whys_workflow_state", "five_whys_chain", "updated_at"])

    return {
        "analysis_id": str(draft.id),
        "workflow_state": draft.five_whys_workflow_state,
        "context": {
            "incident_description": draft.incident_description,
            "lab_section": draft.lab_section,
            "category": active_category,
            "severity": active_severity,
            "scenario_code": draft.predicted_scenario_code,
            "iso17025_clause": draft.iso17025_clause,
            "clause_title": draft.clause_title,
        },
        "required_steps": REQUIRED_STEPS,
        "reference_causal_chains": reference_chains,
        "five_whys_chain": draft.five_whys_chain,
    }