import csv
import math
import os
import re
from collections import Counter
from django.conf import settings

REGISTER_CSV_PATH = os.path.join(
    settings.BASE_DIR, "ai", "data", "nonconformity_capa_register.csv"
)

_CACHED_INDEX = None


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", (text or "").lower())


def _load_register_index():
    global _CACHED_INDEX
    if _CACHED_INDEX is not None:
        return _CACHED_INDEX

    records = []
    if os.path.exists(REGISTER_CSV_PATH):
        with open(REGISTER_CSV_PATH, mode="r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                tokens = _tokenize(
                    f"{row.get('description', '')} {row.get('lab_section', '')} {row.get('clause_title', '')}"
                )
                records.append({
                    "nc_id": row.get("nc_id", ""),
                    "description": row.get("description", ""),
                    "scenario_code": row.get("scenario_code", ""),
                    "iso17025_clause": row.get("iso17025_clause", ""),
                    "clause_title": row.get("clause_title", ""),
                    "severity": row.get("severity", "Major"),
                    "root_cause_category": row.get("root_cause_category", "Method"),
                    "five_whys": row.get("five_whys", ""),
                    "corrective_action": row.get("corrective_action", ""),
                    "preventive_action": row.get("preventive_action", ""),
                    "tf": Counter(tokens),
                })

    doc_count = len(records) or 1
    df = Counter()
    for rec in records:
        for term in rec["tf"].keys():
            df[term] += 1

    idf = {
        term: math.log((doc_count + 1) / (freq + 1)) + 1.0
        for term, freq in df.items()
    }

    for rec in records:
        vec = {t: count * idf.get(t, 1.0) for t, count in rec["tf"].items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        rec["vec"] = vec
        rec["norm"] = norm

    _CACHED_INDEX = (records, idf)
    return _CACHED_INDEX


def classify_nonconformity(description: str, lab_section: str = "") -> dict:
    records, idf = _load_register_index()
    query_tokens = _tokenize(f"{description} {lab_section}")
    q_tf = Counter(query_tokens)
    q_vec = {t: c * idf.get(t, 1.0) for t, c in q_tf.items()}
    q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0

    scored = []
    for rec in records:
        dot = sum(q_vec[t] * rec["vec"].get(t, 0.0) for t in q_vec)
        sim = dot / (q_norm * rec["norm"])
        scored.append((sim, rec))

    scored.sort(key=lambda x: x[0], reverse=True)
    top_k = scored[:5]

    if top_k and top_k[0][0] > 0.05:
        best_sim, best_rec = top_k[0]

        # Weighted vote across top-5 neighbors for category and severity
        cat_votes = Counter()
        sev_votes = Counter()
        for sim, rec in top_k:
            weight = max(sim, 0.01)
            cat_votes[rec["root_cause_category"]] += weight
            sev_votes[rec["severity"]] += weight

        predicted_category = cat_votes.most_common(1)[0][0]
        predicted_severity = sev_votes.most_common(1)[0][0]

        # Escalate severity to Critical if high-risk impact keywords appear
        lower_desc = description.lower()
        if any(w in lower_desc for w in ["critical", "tamper", "recall", "falsif", "expired"]):
            if "calibration expired" in lower_desc or "out of service" in lower_desc:
                predicted_severity = "Critical"

        confidence = round(min(0.55 + (best_sim * 0.65), 0.96), 4)
        matched_terms = sorted(
            [t for t in q_vec if t in best_rec["vec"] and len(t) > 2],
            key=lambda t: q_vec[t],
            reverse=True,
        )[:6]

        explanation = (
            f"Classified under root-cause category '{predicted_category}' "
            f"(ISO/IEC 17025 Clause {best_rec['iso17025_clause']}: {best_rec['clause_title']}) "
            f"with '{predicted_severity}' severity based on similarity ({best_sim:.2f}) to "
            f"historical case {best_rec['nc_id']} and key indicators: {', '.join(matched_terms)}."
        )

        return {
            "predicted_category": predicted_category,
            "predicted_scenario_code": best_rec["scenario_code"],
            "iso17025_clause": best_rec["iso17025_clause"],
            "clause_title": best_rec["clause_title"],
            "predicted_severity": predicted_severity,
            "classification_confidence": confidence,
            "classification_explanation": explanation,
            "top_reference_cases": [
                {
                    "nc_id": r["nc_id"],
                    "scenario_code": r["scenario_code"],
                    "iso17025_clause": r["iso17025_clause"],
                    "severity": r["severity"],
                    "similarity": round(s, 4),
                }
                for s, r in top_k[:3]
            ],
        }

    # Fallback if CSV is absent or text has zero overlap
    return {
        "predicted_category": "Method",
        "predicted_scenario_code": "GENERAL_NC",
        "iso17025_clause": "7.10",
        "clause_title": "Nonconforming work",
        "predicted_severity": "Major",
        "classification_confidence": 0.60,
        "classification_explanation": (
            "Defaulted to 'Method' (ISO/IEC 17025 Clause 7.10: Nonconforming work) "
            "due to limited lexical overlap with historical register entries."
        ),
        "top_reference_cases": [],
    }