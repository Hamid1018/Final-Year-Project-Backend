import csv
import json
import io
from datetime import datetime
from decimal import Decimal, InvalidOperation
import openpyxl

# S2-45: Field-mapping rules (unified field -> possible column aliases)
FIELD_ALIASES = {
    'record_key': ['record_key', 'sample_id', 'id', 'batch_no', 'code'],
    'record_name': ['record_name', 'name', 'sample_name', 'product_name', 'title'],
    'measured_value': ['measured_value', 'value', 'result', 'reading', 'amount'],
    'record_date': ['record_date', 'date', 'test_date', 'created_date', 'timestamp'],
}

REQUIRED_FIELDS = {'record_key', 'record_name'}


# S2-46: CSV Parser Adapter
def parse_csv(file_path: str) -> list[dict]:
    with open(file_path, mode='r', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        return [dict(row) for row in reader]


# S2-47: Excel (.xlsx) Parser Adapter
def parse_excel(file_path: str) -> list[dict]:
    wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [str(h).strip() if h is not None else '' for h in rows[0]]
    result = []
    for row in rows[1:]:
        if all(cell is None for cell in row):
            continue
        result.append(dict(zip(headers, row)))
    return result


# S2-48: JSON Parser Adapter
def parse_json(file_path: str) -> list[dict]:
    with open(file_path, mode='r', encoding='utf-8-sig') as f:
        data = json.load(f)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return [data]
    raise ValueError("JSON root must be an object or a list of objects.")


def parse_file(file_path: str, ext: str) -> list[dict]:
    ext = ext.lower()
    if ext == '.csv':
        return parse_csv(file_path)
    elif ext == '.xlsx':
        return parse_excel(file_path)
    elif ext == '.json':
        return parse_json(file_path)
    raise ValueError(f"Unsupported format for parsing: {ext}")


# S2-49: Data-type normalization helpers
def normalize_string(val) -> str:
    if val is None:
        return ''
    return str(val).strip()


def normalize_number(val):
    if val is None or str(val).strip() == '':
        return None
    cleaned = str(val).strip().replace(',', '')
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        raise ValueError(f"Invalid numeric value: '{val}'")


def normalize_date(val):
    if val is None or str(val).strip() == '':
        return None
    if isinstance(val, datetime):
        return val.date()
    text = str(val).strip()
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%m/%d/%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date format: '{val}'")


def map_and_normalize_row(raw_row: dict) -> dict:
    """Maps raw columns using FIELD_ALIASES and normalizes types."""
    lowered = {str(k).strip().lower(): v for k, v in raw_row.items() if k is not None}
    mapped = {}

    for target_field, aliases in FIELD_ALIASES.items():
        val = None
        for alias in aliases:
            if alias in lowered:
                val = lowered[alias]
                break
        mapped[target_field] = val

    # S2-50: Required columns check
    missing = [f for f in REQUIRED_FIELDS if not normalize_string(mapped.get(f))]
    if missing:
        raise ValueError(f"Missing required field(s): {', '.join(missing)}")

    return {
        'record_key': normalize_string(mapped['record_key']),
        'record_name': normalize_string(mapped['record_name']),
        'measured_value': normalize_number(mapped['measured_value']),
        'record_date': normalize_date(mapped['record_date']),
        'raw_row': {str(k): (str(v) if v is not None else None) for k, v in raw_row.items()},
    }