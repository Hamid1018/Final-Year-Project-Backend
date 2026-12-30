# import os
# import shutil
# from celery import shared_task
# from app.utility import parse_blend_report
# from django.conf import settings

# WATCH_FOLDER = os.path.join(settings.BASE_DIR, "blend_report_in")
# PROCESSED_FOLDER = os.path.join(settings.BASE_DIR, "blend_report_processed")

# os.makedirs(WATCH_FOLDER, exist_ok=True)
# os.makedirs(PROCESSED_FOLDER, exist_ok=True)


# @shared_task
# def process_blend_reports():
#     print("🔥 TASK STARTED")

#     BASE_DIR = settings.BASE_DIR

#     WATCH_FOLDER = os.path.join(BASE_DIR, "blend_report_in")
#     PROCESSED_FOLDER = os.path.join(BASE_DIR, "blend_report_processed")

#     os.makedirs(WATCH_FOLDER, exist_ok=True)
#     os.makedirs(PROCESSED_FOLDER, exist_ok=True)

#     for file_name in os.listdir(WATCH_FOLDER):

#         if not file_name.endswith(".txt"):
#             continue

#         file_path = os.path.join(WATCH_FOLDER, file_name)

#         try:
#             parse_blend_report(file_path)

#             shutil.move(
#                 file_path,
#                 os.path.join(PROCESSED_FOLDER, file_name)
#             )

#         except Exception as e:
#             print("Error:", e)

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from .models import UploadedFile, NormalizedRecord, SchemaErrorLog
from .parsers import parse_file, map_and_normalize_row
from .file_utility import calculate_sha256


def process_single_file(file_record: UploadedFile) -> UploadedFile:
    """
    S2-43, S2-51 & GF-4: Checks SHA-256 duplicate, parses CSV/Excel/JSON,
    normalizes rows into NormalizedRecord, and logs schema mismatches.
    """
    try:
        # S2-52 & S2-53: Compute SHA-256 checksum and check for existing Processed file
        checksum = calculate_sha256(file_record.stored_file.path)
        file_record.checksum_sha256 = checksum

        is_duplicate = (
            UploadedFile.objects
            .filter(checksum_sha256=checksum, status=UploadedFile.Status.PROCESSED)
            .exclude(id=file_record.id)
            .exists()
        )

        if is_duplicate:
            file_record.status = UploadedFile.Status.DUPLICATE
            file_record.processed_at = timezone.now()
            file_record.save(update_fields=['checksum_sha256', 'status', 'processed_at'])
            SchemaErrorLog.objects.create(
                uploaded_file=file_record,
                row_number=None,
                reason=f"Duplicate file skipped (SHA-256: {checksum}).",
            )
            return file_record

        file_record.save(update_fields=['checksum_sha256'])

        # GF-3: Parse & Normalize
        rows = parse_file(file_record.stored_file.path, file_record.file_extension)
        to_create = []
        errors = []

        for idx, raw_row in enumerate(rows, start=1):
            try:
                clean = map_and_normalize_row(raw_row)
                to_create.append(NormalizedRecord(uploaded_file=file_record, **clean))
            except ValueError as err:
                errors.append(SchemaErrorLog(
                    uploaded_file=file_record,
                    row_number=idx,
                    reason=str(err),
                ))

        if to_create:
            NormalizedRecord.objects.bulk_create(to_create)
        if errors:
            SchemaErrorLog.objects.bulk_create(errors)

        file_record.status = UploadedFile.Status.PROCESSED
        file_record.processed_at = timezone.now()
        file_record.save(update_fields=['status', 'processed_at'])
    except Exception as exc:
        SchemaErrorLog.objects.create(
            uploaded_file=file_record,
            row_number=None,
            reason=f"File-level processing error: {exc}",
        )
        file_record.status = UploadedFile.Status.FAILED
        file_record.save(update_fields=['status'])
    return file_record


def claim_and_process_pending_files(batch_size: int | None = None) -> list[UploadedFile]:
    """
    S2-41 & S2-42: Safely selects Pending files using transaction.atomic()
    and select_for_update(skip_locked=True) so two workers never pick the same file.
    """
    limit = batch_size or getattr(settings, 'FILE_PROCESSING_BATCH_SIZE', 10)
    claimed_files = []

    with transaction.atomic():
        pending_qs = (
            UploadedFile.objects
            .select_for_update(skip_locked=True)
            .filter(status=UploadedFile.Status.PENDING)
            .order_by('uploaded_at')[:limit]
        )

        for record in pending_qs:
            record.status = UploadedFile.Status.PROCESSING
            record.save(update_fields=['status'])
            claimed_files.append(record)

    processed_results = []
    for record in claimed_files:
        processed_results.append(process_single_file(record))

    return processed_results