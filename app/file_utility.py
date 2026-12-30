import os
import json
import csv
from django.core.exceptions import ValidationError

ALLOWED_EXTENSIONS = {'.csv', '.xlsx', '.json'}
MAX_FILE_SIZE_MB = 10
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024  # 10 MB


def validate_extension(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValidationError(
            f"Unsupported file format '{ext}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )
    return ext


def validate_file_size(uploaded_file) -> None:
    if uploaded_file.size == 0:
        raise ValidationError("Uploaded file is empty (0 bytes).")
    if uploaded_file.size > MAX_FILE_SIZE_BYTES:
        raise ValidationError(f"File exceeds the maximum limit of {MAX_FILE_SIZE_MB} MB.")


def validate_file_integrity(uploaded_file, ext: str) -> None:
    uploaded_file.seek(0)
    try:
        if ext == '.json':
            json.load(uploaded_file)
        elif ext == '.csv':
            sample = uploaded_file.read(4096).decode('utf-8-sig')
            if not sample.strip():
                raise ValidationError("CSV file contains no readable data.")
            csv.Sniffer().sniff(sample)
        elif ext == '.xlsx':
            import openpyxl
            openpyxl.load_workbook(uploaded_file, read_only=True)
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError(f"File appears corrupted or invalid for '{ext}': {exc}")
    finally:
        uploaded_file.seek(0)
import hashlib

def calculate_sha256(file_path: str) -> str:
    sha256 = hashlib.sha256()
    with open(file_path, 'rb') as f:
        for chunk in iter(lambda: f.read(8192), b''):
            sha256.update(chunk)
    return sha256.hexdigest()

