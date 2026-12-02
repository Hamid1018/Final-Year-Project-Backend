import re
from ai.models import CAPAAnalysisDraft
from ai.services.five_whys_workflow import (
    REQUIRED_STEPS,
    initialize_five_whys_workflow,
)


def _extract_incident_entities(description: str) -> dict:
    eq_match = re.search(r"\b([A-Z]{2,4}-\d{2,5})\b", description)
    sample_count_match = re.search(r"\b(\d+)\s+samples?\b", description, re.IGNORECASE)
    date_match = re.search(
        r"\b(\d{1,2}[-/][A-Za-z0-9]{2,9}[-/]\d{2,4}|\d{4}-\d{2}-\d{2})\b",
        description,
    )
    return {
        "asset_or_ref": eq_match.group(1) if eq_match else "",
        "sample_count": sample_count_match.group(1) if sample_count_match else "",
        "date_ref": date_match.group(1) if date_match else "",
    }


def _contextualize_cause(step_num: int, raw_cause: str, description: str, entities: dict, category: str) -> str:
    asset = entities.get("asset_or_ref")
    sample_count = entities.get("sample_count")
    date_ref = entities.get("date_ref")

    if step_num == 1:
        detail_suffix = []
        if asset:
            detail_suffix.append(f"asset/reference {asset}")
        if date_ref:
            detail_suffix.append(f"date {date_ref}")
        if sample_count:
            detail_suffix.append(f"{sample_count} affected samples")
        context_note = f" ({', '.join(detail_suffix)})" if detail_suffix else ""
        return f"{raw_cause}{context_note}: {description.strip()}"

    if step_num == 2 and asset:
        return f"{raw_cause} for {asset} prior to test execution."

    if step_num == REQUIRED_STEPS:
        return (
            f"{raw_cause} — systemic gap under '{category}' controls requiring "
            f"enforced piLIMS workflow validation."
        )

    return raw_cause


def generate_five_whys_draft(draft: CAPAAnalysisDraft) -> dict:
    # Ensure workflow context and reference causal chains are initialized
    workflow_data = initialize_five_whys_workflow(draft)
    reference_chains = workflow_data.get("reference_causal_chains", [])
    active_category = draft.final_category or draft.predicted_category
    entities = _extract_incident_entities(draft.incident_description)

    if reference_chains:
        best_ref = reference_chains[0]
        base_causes = best_ref["steps"]
        source_nc_id = best_ref["nc_id"]
    else:
        source_nc_id = "ISO17025-DEFAULT"
        base_causes = [
            "Nonconforming activity occurred during laboratory execution",
            "Pre-execution verification check did not detect the nonconforming condition",
            f"Control limits or readiness prerequisites for {active_category} were not enforced",
            "Workflow relied on manual visual checks instead of automated system validation",
            f"Lack of standardized preventive control in piLIMS for {active_category}",
        ]

    generated_chain = []
    previous_cause = draft.incident_description.strip()

    for idx in range(1, REQUIRED_STEPS + 1):
        raw_cause = base_causes[idx - 1]
        tailored_cause = _contextualize_cause(
            step_num=idx,
            raw_cause=raw_cause,
            description=draft.incident_description,
            entities=entities,
            category=active_category,
        )

        if idx == 1:
            question = "Why #1: Why did the reported nonconformity occur?"
        else:
            short_prev = previous_cause[:110].rstrip(".")
            question = f"Why #{idx}: Why did '{short_prev}' happen?"

        generated_chain.append({
            "step": idx,
            "why_question": question,
            "cause": tailored_cause,
            "is_ai_generated": True,
            "is_edited_by_user": False,
        })
        previous_cause = tailored_cause

    draft.five_whys_chain = generated_chain
    draft.five_whys_workflow_state = "draft_generated"
    draft.is_ai_generated = True
    draft.save(
        update_fields=[
            "five_whys_chain",
            "five_whys_workflow_state",
            "is_ai_generated",
            "updated_at",
        ]
    )

    return {
        "analysis_id": str(draft.id),
        "workflow_state": draft.five_whys_workflow_state,
        "is_ai_generated": draft.is_ai_generated,
        "source_reference_nc_id": source_nc_id,
        "root_cause_summary": generated_chain[-1]["cause"],
        "five_whys_chain": generated_chain,
    }