from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from django.utils import timezone

from app.models import IngestionJobLog
from app.services.file_lifecycle import route_processed_file


def start_ingestion_job(
    *,
    file_name: str,
    checksum: str = "",
    uploaded_by: Any = None,
    total_rows: int = 0,
) -> IngestionJobLog:
    return IngestionJobLog.objects.create(
        file_name=Path(file_name).name,
        checksum=checksum or "",
        uploaded_by=uploaded_by,
        status="processing",
        total_rows=max(0, int(total_rows)),
        started_at=timezone.now(),
    )


def finalize_ingestion_job(
    job: IngestionJobLog,
    *,
    source_path: str | Path | None = None,
    accepted_count: int = 0,
    quarantined_count: int = 0,
    retry_count: int = 0,
    errors: list[dict[str, Any]] | None = None,
    move_file: bool = True,
    duplicate: bool = False,
) -> IngestionJobLog:
    error_list = list(errors or [])
    job.accepted_count = max(0, int(accepted_count))
    job.quarantined_count = max(0, int(quarantined_count))
    job.retry_count = max(0, int(retry_count))
    job.error_summary = error_list[:50]

    if duplicate:
        job.status = "duplicate"
    elif source_path:
        route_res = route_processed_file(
            source_path,
            quarantined_count=job.quarantined_count,
            accepted_count=job.accepted_count,
            move_file=move_file,
        )
        disposition = route_res.get("disposition")
        dest = route_res.get("destination_path") or ""
        if disposition == "archived":
            job.archive_path = dest
            job.status = "processed"
        elif disposition == "partial_quarantine":
            job.quarantine_path = dest
            job.status = "partial"
        elif disposition == "quarantined":
            job.quarantine_path = dest
            job.status = "failed"
        else:
            job.status = "failed" if job.quarantined_count > 0 and job.accepted_count == 0 else "processed"
    else:
        if job.quarantined_count > 0 and job.accepted_count == 0:
            job.status = "failed"
        elif job.quarantined_count > 0:
            job.status = "partial"
        else:
            job.status = "processed"

    job.finished_at = timezone.now()
    job.save(
        update_fields=[
            "status",
            "accepted_count",
            "quarantined_count",
            "retry_count",
            "archive_path",
            "quarantine_path",
            "error_summary",
            "finished_at",
        ]
    )
    return job


def run_tracked_ingestion(
    *,
    source_path: str | Path,
    checksum: str = "",
    uploaded_by: Any = None,
    total_rows: int = 0,
    processor_fn: Callable[[], dict[str, Any]],
    move_file: bool = True,
) -> IngestionJobLog:
    src = Path(source_path)
    job = start_ingestion_job(
        file_name=src.name,
        checksum=checksum,
        uploaded_by=uploaded_by,
        total_rows=total_rows,
    )
    try:
        result = processor_fn() or {}
    except Exception as exc:
        return finalize_ingestion_job(
            job,
            source_path=src,
            accepted_count=0,
            quarantined_count=max(1, int(total_rows)),
            retry_count=int(getattr(exc, "retry_count", 0) or 0),
            errors=[{"reason": str(exc)}],
            move_file=move_file,
        )

    return finalize_ingestion_job(
        job,
        source_path=src,
        accepted_count=int(result.get("accepted_count", 0)),
        quarantined_count=int(result.get("quarantined_count", 0)),
        retry_count=int(result.get("retry_count", 0)),
        errors=result.get("errors") or [],
        move_file=move_file,
        duplicate=bool(result.get("duplicate", False)),
    )
