import tempfile
from pathlib import Path

from django.test import TestCase

from app.services.ingestion_job_tracker import run_tracked_ingestion


class IngestionJobTrackerTests(TestCase):
    def test_tracks_partial_quarantine_and_saves_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "batch.csv"
            src.write_text("id\n1\nbad\n", encoding="utf-8")

            with self.settings(
                INGEST_ARCHIVE_DIR=str(base / "archive"),
                INGEST_QUARANTINE_DIR=str(base / "quarantine"),
            ):
                job = run_tracked_ingestion(
                    source_path=src,
                    checksum="abc123",
                    total_rows=2,
                    processor_fn=lambda: {
                        "accepted_count": 1,
                        "quarantined_count": 1,
                        "retry_count": 1,
                        "errors": [{"row": 2, "reason": "bad value"}],
                    },
                )

                self.assertEqual(job.status, "partial")
                self.assertEqual(job.accepted_count, 1)
                self.assertEqual(job.quarantined_count, 1)
                self.assertEqual(job.retry_count, 1)
                self.assertTrue(Path(job.quarantine_path).exists())
                self.assertIsNotNone(job.finished_at)
