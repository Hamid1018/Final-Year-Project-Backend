import re
from datetime import datetime

CONFIDENCE_THRESHOLD = 0.80
UNREADABLE_CONFIDENCE_THRESHOLD = 0.45

DATE_FORMATS = (
    "%Y-%m-%d",   # 2025-06-19
    "%d/%m/%Y",   # 19/06/2025
    "%d-%b-%Y",   # 19-Jun-2025
    "%d-%B-%Y",   # 19-June-2025
    "%d.%m.%Y",   # 19.06.2025
    "%d-%m-%Y",   # 19-06-2025
    "%m/%d/%Y",   # 06/19/2025
)

DATE_FIELDS = {
    "calibration_date",
    "due_date",
    "manufacturing_date",
    "expiry_date",
    "date_sampled",
    "date_received",
    "print_date",
}

ID_FIELDS = {
    "certificate_number",
    "serial_number",
    "asset_id",
    "batch_number",
    "report_number",
    "sample_id",
}

INVALID_ID_VALUES = {
    "CERTIFICATE",
    "CALIBRATION",
    "INSTRUMENT",
    "MODEL",
    "MAKE",
    "SERIAL",
    "ASSET",
    "EQUIPMENT",
    "DATE",
    "NUMBER",
    "NO",
    "ID",
    "STANDARD",
    "REFERENCE",
    "CUSTOMER",
    "STATUS",
    "PASS",
    "FAIL",
    "REPORT",
    "BATCH",
    "LOT",
}


def normalize_iso_date(raw_value: str) -> str:
    if not raw_value:
        return ""
    cleaned = raw_value.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return cleaned


def _has_unreadable_chars(value: str) -> bool:
    if not value:
        return False
    if "\ufffd" in value or "??" in value:
        return True
    # High ratio of non-alphanumeric symbols relative to alphanumeric characters
    alnum_count = sum(1 for ch in value if ch.isalnum())
    punct_or_sym_count = sum(
        1 for ch in value if not ch.isalnum() and not ch.isspace() and ch not in "-/.:±%°()"
    )
    return alnum_count > 0 and punct_or_sym_count >= max(2, alnum_count // 2)


DOCUMENT_SCHEMAS = {
    "calibration_certificate": {
        "certificate_number": [
            r"(?:Cert[il1]f?[il1n]*c[ao]t[eo]|Cert\.?|Report)\s*(?:No\.?|Number|ID|#)\s*[:\-;!|]?\s*([A-Z0-9][A-Z0-9\-\/]{2,30})"
        ],
        "instrument_name": [
            r"Instrum[eo]nt\s*(?:Name|Description)?\s*[:\-;!|]\s*([^\n]+)"
        ],
        "make_model": [
            r"(?:Mak[eo]\s*[\/&|I1l]\s*Mod[eo]l|Mod[eo]l|Mak[eo])\s*[:\-;!|]\s*([^\n]+)"
        ],
        "serial_number": [
            r"Ser[il1a]*l\s*(?:No\.?|Number|#)\s*[:\-;!|]?\s*([A-Z0-9][A-Z0-9\-\/]{2,30})"
        ],
        "asset_id": [
            r"(?:Lab\s*)?(?:Ass[eo]t|Equ[il1]pm[eo]nt|Tag)\s*(?:ID|No\.?|#)\s*[:\-;!|]?\s*([A-Z0-9][A-Z0-9\-\/]{2,30})"
        ],
        "calibration_date": [
            r"(?:Cal[il1]brat[il1h][oa]n|Calibrated)\s*D[ao]t[eo]\s*[:\-;!|]?\s*(\d{1,4}[\-\/\.]\w{2,9}[\-\/\.]\d{2,4})",
            r"D[ao]t[eo]\s*[o0]f\s*(?:Cal[il1]brat[il1h][oa]n|Issue)\s*[:\-;!|]?\s*(\d{1,4}[\-\/\.]\w{2,9}[\-\/\.]\d{2,4})",
        ],
        "due_date": [
            r"(?:N[eo]xt\s*(?:Cal[il1]brat[il1h][oa]n\s*)?Due|Due)\s*(?:D[ao]t[eo])?\s*[:\-;!|]?\s*(\d{1,4}[\-\/\.]\w{2,9}[\-\/\.]\d{2,4})"
        ],
        "uncertainty": [
            r"(?:Measurement\s*)?Uncertainty\s*[:\-;!|]?\s*([±\+\-]?\s*\d+(?:\.\d+)?\s*(?:%|ppm|mg|g|kg|ml|l|°?[CF]|V|A|mm|cm|m)?)"
        ],
        "reference_standard": [
            r"Ref[eo]r[eo]nc[eo]\s*St[ao]nd[ao]rd\s*[:\-;!|]\s*([^\n]+)"
        ],
    },
    "supplier_certificate_of_analysis": {
        "product_name": [r"(?:Product|Material|Reagent)\s*(?:Name)?\s*[:\-;!|]\s*([^\n]+)"],
        "batch_number": [r"(?:Batch|Lot)\s*(?:No\.?|Number|#)?\s*[:\-;!|]?\s*([A-Z0-9][A-Z0-9\-\/]{2,30})"],
        "manufacturing_date": [r"(?:Manufacturing|Mfg\.?|Production)\s*Date\s*[:\-;!|]?\s*(\d{1,4}[\-\/\.]\w{2,9}[\-\/\.]\d{2,4})"],
        "expiry_date": [r"(?:Expiry|Expiration|Exp\.?|Valid\s*Until)\s*(?:Date)?\s*[:\-;!|]?\s*(\d{1,4}[\-\/\.]\w{2,9}[\-\/\.]\d{2,4})"],
        "specification_ref": [r"Specification\s*(?:Ref\.?|Reference|No\.?)?\s*[:\-;!|]\s*([^\n]+)"],
        "report_number": [r"(?:Report|CoA|Certificate)\s*(?:No\.?|Number|#)\s*[:\-;!|]?\s*([A-Z0-9][A-Z0-9\-\/]{2,30})"],
        "conclusion": [r"(?:Conclusion|Status|Disposition)\s*[:\-;!|]\s*(COMPLIES|DOES\s*NOT\s*COMPLY|PASS|FAIL|APPROVED|REJECTED)"],
    },
    "test_request_form": {
        "customer_name": [r"Customer\s*(?:Name)?\s*[:\-;!|]\s*([^\n]+)"],
        "contact_person": [r"Contact\s*(?:Person)?\s*[:\-;!|]\s*([^\n]+)"],
        "sample_matrix": [r"(?:Sample\s*)?Matrix\s*[:\-;!|]\s*([^\n]+)"],
        "sample_description": [r"Sample\s*Description\s*[:\-;!|]\s*([^\n]+)"],
        "customer_sample_ref": [r"Customer\s*(?:Sample\s*)?Ref(?:erence)?\s*[:\-;!|]\s*([^\n]+)"],
        "number_of_samples": [r"(?:Number\s*of\s*Samples|No\.?\s*of\s*Samples|Quantity)\s*[:\-;!|]?\s*(\d+)"],
        "date_sampled": [r"Date\s*Sampled\s*[:\-;!|]?\s*(\d{1,4}[\-\/\.]\w{2,9}[\-\/\.]\d{2,4})"],
        "date_received": [r"Date\s*Received\s*[:\-;!|]?\s*(\d{1,4}[\-\/\.]\w{2,9}[\-\/\.]\d{2,4})"],
        "storage_condition": [r"Storage\s*(?:Condition)?\s*[:\-;!|]\s*([^\n]+)"],
        "priority": [r"Priority\s*[:\-;!|]\s*(Routine|Urgent|Stat|Rush|Normal)"],
        "decision_rule": [r"Decision\s*Rule\s*[:\-;!|]\s*([^\n]+)"],
    },
    "instrument_printout": {
        "instrument_model": [r"(?:Instrument\s*)?Model\s*[:\-;!|]\s*([^\n]+)"],
        "serial_number": [r"Serial\s*(?:No\.?|Number|#)\s*[:\-;!|]?\s*([A-Z0-9][A-Z0-9\-\/]{2,30})"],
        "print_date": [r"(?:Print|Run|Analysis)\s*Date\s*[:\-;!|]?\s*(\d{1,4}[\-\/\.]\w{2,9}[\-\/\.]\d{2,4})"],
        "operator": [r"(?:Operator|Analyst)\s*[:\-;!|]\s*([^\n]+)"],
        "sample_id": [r"Sample\s*(?:ID|No\.?|#)\s*[:\-;!|]?\s*([A-Z0-9][A-Z0-9\-\/]{2,30})"],
        "result_value": [r"(?:Result|Value|Reading|Conc(?:entration)?)\s*[:\-;!|]?\s*([+-]?\d+(?:\.\d+)?\s*[a-zA-Z/%°]*)"],
    },
    "chain_of_custody": {
        "project_name": [r"Project\s*(?:Name)?\s*[:\-;!|]\s*([^\n]+)"],
        "customer_name": [r"(?:Customer|Client)\s*(?:Name)?\s*[:\-;!|]\s*([^\n]+)"],
        "sampler_name": [r"(?:Sampler|Sampled\s*By)\s*(?:Name)?\s*[:\-;!|]\s*([^\n]+)"],
        "gps_coordinates": [r"(?:GPS|Coordinates)\s*[:\-;!|]\s*([0-9\.\-\s,°NSEW]+)"],
        "receipt_temperature": [r"(?:Receipt\s*)?Temp(?:erature)?\s*[:\-;!|]?\s*([+-]?\d+(?:\.\d+)?\s*°?[CF])"],
    },
}

DOC_TYPE_ALIASES = {
    "calibration_cert": "calibration_certificate",
    "supplier_coa": "supplier_certificate_of_analysis",
}


def _is_standalone_label(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and stripped[-1] in {":", "!", ";"} and len(stripped) <= 40


def _build_search_corpora(lines: list[str], full_text: str) -> list[str]:
    if not lines:
        return [full_text]

    same_line_corpus = "\n".join(lines)
    forward_pairs = [f"{lines[i]} {lines[i + 1]}" for i in range(len(lines) - 1)]
    reverse_pairs = [f"{lines[i + 1]} {lines[i]}" for i in range(len(lines) - 1)]

    forward_hits = sum(
        1
        for i in range(len(lines) - 1)
        if _is_standalone_label(lines[i]) and not _is_standalone_label(lines[i + 1])
    )
    reverse_hits = sum(
        1
        for i in range(len(lines) - 1)
        if not _is_standalone_label(lines[i]) and _is_standalone_label(lines[i + 1])
    )

    if reverse_hits > forward_hits:
        return [same_line_corpus, "\n".join(reverse_pairs), "\n".join(forward_pairs)]
    return [same_line_corpus, "\n".join(forward_pairs), "\n".join(reverse_pairs)]


def _is_valid_candidate(field_name: str, candidate: str) -> bool:
    if not candidate:
        return False
    if candidate.endswith((":", "!", ";")):
        return False
    if field_name in ID_FIELDS and candidate.upper() in INVALID_ID_VALUES:
        return False
    return True


def extract_structured_fields(
    raw_ocr_blocks: list[dict],
    full_text: str,
    document_type: str = "calibration_certificate",
) -> dict:
    canonical_type = DOC_TYPE_ALIASES.get(document_type, document_type)
    schema = DOCUMENT_SCHEMAS.get(canonical_type, DOCUMENT_SCHEMAS["calibration_certificate"])

    lines = [b.get("text", "").strip() for b in raw_ocr_blocks if b.get("text", "").strip()]
    corpora = _build_search_corpora(lines, full_text)

    extracted_fields = {}
    field_confidences = {}
    low_confidence_flags = []
    validation_warnings = []

    for field_name, patterns in schema.items():
        matched_val = ""
        for corpus in corpora:
            for pattern in patterns:
                for match in re.finditer(pattern, corpus, re.IGNORECASE):
                    candidate = match.group(1).strip()
                    if _is_valid_candidate(field_name, candidate):
                        matched_val = candidate
                        break
                if matched_val:
                    break
            if matched_val:
                break

        if matched_val:
            matching_confs = [
                float(b["confidence"])
                for b in raw_ocr_blocks
                if matched_val.lower() in b.get("text", "").lower()
            ]
            conf = round(min(matching_confs), 4) if matching_confs else 0.75

            if field_name in DATE_FIELDS:
                matched_val = normalize_iso_date(matched_val)

            extracted_fields[field_name] = matched_val
            field_confidences[field_name] = conf

            if _has_unreadable_chars(matched_val) or conf < UNREADABLE_CONFIDENCE_THRESHOLD:
                low_confidence_flags.append({
                    "field": field_name,
                    "flag_type": "unreadable",
                    "confidence": conf,
                    "reason": (
                        f"Potentially unreadable/garbled value '{matched_val}' "
                        f"(confidence {conf:.2f}); manual verification required"
                    ),
                })
            elif conf < CONFIDENCE_THRESHOLD:
                low_confidence_flags.append({
                    "field": field_name,
                    "flag_type": "low_confidence",
                    "confidence": conf,
                    "reason": f"OCR confidence ({conf:.2f}) below {CONFIDENCE_THRESHOLD:.2f}",
                })
        else:
            extracted_fields[field_name] = ""
            field_confidences[field_name] = 0.0
            low_confidence_flags.append({
                "field": field_name,
                "flag_type": "missing",
                "confidence": 0.0,
                "reason": "Field not detected in OCR text; requires manual entry",
            })

    # Built-in domain validation rules
    upper_text = full_text.upper()
    if canonical_type == "calibration_certificate" and re.search(r"\bFAIL\b", upper_text):
        validation_warnings.append({
            "code": "FAILED_CALIBRATION_POINT",
            "severity": "critical",
            "message": "One or more calibration points marked FAIL; do not release equipment.",
        })

    if canonical_type == "supplier_certificate_of_analysis":
        has_oos = bool(re.search(r"\b(OUT OF SPEC|OOS|FAIL|NON[\-\s]?COMPLIANT)\b", upper_text))
        conclusion = extracted_fields.get("conclusion", "").upper()
        if has_oos:
            validation_warnings.append({
                "code": "OUT_OF_SPEC_RESULT",
                "severity": "critical",
                "message": "Out-of-spec parameter detected in Supplier CoA; flag before goods receipt.",
            })
        if has_oos and "COMPLIES" in conclusion and "NOT" not in conclusion:
            validation_warnings.append({
                "code": "CONTRADICTORY_COA_CONCLUSION",
                "severity": "critical",
                "message": "Contradictory CoA: conclusion states COMPLIES despite out-of-spec result(s).",
            })

    return {
        "document_type_schema": canonical_type,
        "extracted_fields": extracted_fields,
        "field_confidences": field_confidences,
        "low_confidence_flags": low_confidence_flags,
        "validation_warnings": validation_warnings,
    }