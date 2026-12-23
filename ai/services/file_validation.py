# ai/services/file_validation.py
import os
from pathlib import Path
from django.conf import settings
from django.core.exceptions import ValidationError

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB


def validate_uploaded_certificate_file(uploaded_file) -> tuple[str, int]:
    if not uploaded_file:
        raise ValidationError("No certificate file was provided.")

    ext = os.path.splitext(uploaded_file.name or "")[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValidationError(
            f"Unsupported file format '{ext or 'none'}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}."
        )

    size = int(getattr(uploaded_file, "size", 0) or 0)
    if size <= 0:
        raise ValidationError("Uploaded file is empty (0 bytes).")

    if size > MAX_UPLOAD_BYTES:
        raise ValidationError(
            f"File size ({size} bytes) exceeds maximum allowed limit of {MAX_UPLOAD_BYTES} bytes (15 MB)."
        )

    # Verify media storage root exists and is writable
    media_root = Path(getattr(settings, "MEDIA_ROOT", "media"))
    target_dir = media_root / "ai_certificates"
    target_dir.mkdir(parents=True, exist_ok=True)
    if not os.access(target_dir, os.W_OK):
        raise ValidationError("Storage directory is not writable. Check server storage permissions.")

    return ext, size