from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from django.conf import settings


class TransientIngestionError(Exception):
    """Raised for retryable errors (timeouts, DB locks, temporary IO faults)."""


class PermanentRowError(Exception):
    """Raised for non-retryable validation or schema errors."""


@dataclass
class IngestionErrorRecord:
    file_name: str
    row_number: int
    reason: str
    timestamp: str
    retry_count: int
    quarantined: bool = False
    raw_row: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def get_retry_config() -> tuple[int, float]:
    max_retries = int(getattr(settings, "INGEST_MAX_RETRIES", 3))
    backoff_sec = float(getattr(settings, "INGEST_RETRY_BACKOFF_SECONDS", 0.25))
    return max(0, max_retries), max(0.0, backoff_sec)


def get_quarantine_dir() -> Path:
    configured = getattr(settings, "INGEST_QUARANTINE_DIR", None)
    if configured:
        return Path(configured)
    base_dir = Path(getattr(settings, "BASE_DIR", Path.cwd()))
    return base_dir / "media" / "quarantine"


def write_quarantine_jsonl(file_name: str, records: list[dict[str, Any]]) -> Path | None:
    if not records:
        return None
    q_dir = get_quarantine_dir()
    q_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file_name).name or "ingestion_batch"
    out_path = q_dir / f"{safe_name}.quarantine.jsonl"
    with out_path.open("a", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return out_path


def process_row_with_retry(
    file_name: str,
    row_number: int,
    row: dict[str, Any],
    handler: Callable[[dict[str, Any]], Any],
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[bool, Any, IngestionErrorRecord | None]:
    max_retries, base_backoff = get_retry_config()
    attempt = 0

    while True:
        try:
            result = handler(row)
            return True, result, None
        except TransientIngestionError as exc:
            if attempt < max_retries:
                attempt += 1
                sleep_fn(base_backoff * (2 ** (attempt - 1)))
                continue
            record = IngestionErrorRecord(
                file_name=file_name,
                row_number=row_number,
                reason=f"Transient error after {attempt} retries: {exc}",
                timestamp=datetime.now(timezone.utc).isoformat(),
                retry_count=attempt,
                quarantined=True,
                raw_row=row,
            )
            return False, None, record
        except PermanentRowError as exc:
            record = IngestionErrorRecord(
                file_name=file_name,
                row_number=row_number,
                reason=str(exc),
                timestamp=datetime.now(timezone.utc).isoformat(),
                retry_count=attempt,
                quarantined=True,
                raw_row=row,
            )
            return False, None, record
        except Exception as exc:
            record = IngestionErrorRecord(
                file_name=file_name,
                row_number=row_number,
                reason=f"Unexpected error: {exc}",
                timestamp=datetime.now(timezone.utc).isoformat(),
                retry_count=attempt,
                quarantined=True,
                raw_row=row,
            )
            return False, None, record


def ingest_rows_resilient(
    file_name: str,
    rows: list[dict[str, Any]],
    handler: Callable[[dict[str, Any]], Any],
    sleep_fn: Callable[[float], None] = time.sleep,
    persist_quarantine: bool = False,
) -> dict[str, Any]:
    accepted: list[Any] = []
    quarantined: list[dict[str, Any]] = []
    error_logs: list[dict[str, Any]] = []

    for idx, row in enumerate(rows, start=1):
        ok, result, err = process_row_with_retry(
            file_name=file_name,
            row_number=idx,
            row=row,
            handler=handler,
            sleep_fn=sleep_fn,
        )
        if ok:
            accepted.append(result)
        elif err is not None:
            err_dict = err.to_dict()
            error_logs.append(err_dict)
            quarantined.append(err_dict)

    quarantine_path = (
        write_quarantine_jsonl(file_name, quarantined)
        if (persist_quarantine and quarantined)
        else None
    )

    return {
        "file_name": file_name,
        "total_rows": len(rows),
        "accepted_count": len(accepted),
        "quarantined_count": len(quarantined),
        "accepted": accepted,
        "quarantined": quarantined,
        "error_logs": error_logs,
        "quarantine_path": str(quarantine_path) if quarantine_path else None,
    }
