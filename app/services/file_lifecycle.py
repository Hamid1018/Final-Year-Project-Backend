from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from django.conf import settings


def get_archive_dir() -> Path:
    configured = getattr(settings, "INGEST_ARCHIVE_DIR", None)
    if configured:
        return Path(configured)
    base_dir = Path(getattr(settings, "BASE_DIR", Path.cwd()))
    return base_dir / "media" / "archive"


def get_quarantine_base_dir() -> Path:
    configured = getattr(settings, "INGEST_QUARANTINE_DIR", None)
    if configured:
        return Path(configured)
    base_dir = Path(getattr(settings, "BASE_DIR", Path.cwd()))
    return base_dir / "media" / "quarantine"


def build_dated_target_path(base_dir: Path, file_name: str, when: datetime | None = None) -> Path:
    stamp = when or datetime.now(timezone.utc)
    dated_dir = base_dir / f"{stamp:%Y}" / f"{stamp:%m}" / f"{stamp:%d}"
    dated_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file_name).name or "uploaded_file"
    target = dated_dir / safe_name
    if target.exists():
        stem = target.stem
        suffix = target.suffix
        target = dated_dir / f"{stem}_{stamp:%H%M%S%f}{suffix}"
    return target


def route_processed_file(
    source_path: str | Path,
    *,
    quarantined_count: int = 0,
    accepted_count: int = 0,
    move_file: bool = True,
) -> dict[str, Any]:
    src = Path(source_path)
    if not src.exists():
        return {
            "disposition": "missing_source",
            "source_path": str(src),
            "destination_path": None,
            "moved": False,
        }

    if quarantined_count > 0 and accepted_count == 0:
        disposition = "quarantined"
        dest = build_dated_target_path(get_quarantine_base_dir(), src.name)
    elif quarantined_count > 0:
        disposition = "partial_quarantine"
        dest = build_dated_target_path(get_quarantine_base_dir(), src.name)
    else:
        disposition = "archived"
        dest = build_dated_target_path(get_archive_dir(), src.name)

    if move_file:
        shutil.move(str(src), str(dest))
    else:
        shutil.copy2(str(src), str(dest))

    return {
        "disposition": disposition,
        "source_path": str(src),
        "destination_path": str(dest),
        "moved": move_file,
    }
