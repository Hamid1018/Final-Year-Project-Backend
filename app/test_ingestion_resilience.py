import tempfile
from pathlib import Path
from unittest.mock import MagicMock

from django.test import TestCase, override_settings

from app.services.ingestion_resilience import (
    PermanentRowError,
    TransientIngestionError,
    ingest_rows_resilient,
)


class IngestionResilienceTests(TestCase):
    @override_settings(INGEST_MAX_RETRIES=2, INGEST_RETRY_BACKOFF_SECONDS=0.1)
    def test_transient_error_recovers_within_retry_limit(self):
        attempts = {"count": 0}
        sleep_mock = MagicMock()

        def handler(row):
            attempts["count"] += 1
            if attempts["count"] < 2:
                raise TransientIngestionError("DB lock timeout")
            return {"id": row["id"], "status": "ok"}

        report = ingest_rows_resilient(
            file_name="batch_01.csv",
            rows=[{"id": "S-1"}],
            handler=handler,
            sleep_fn=sleep_mock,
        )

        self.assertEqual(report["accepted_count"], 1)
        self.assertEqual(report["quarantined_count"], 0)
        self.assertEqual(attempts["count"], 2)
        sleep_mock.assert_called_once_with(0.1)

    @override_settings(INGEST_MAX_RETRIES=2, INGEST_RETRY_BACKOFF_SECONDS=0.5)
    def test_quarantines_invalid_rows_and_writes_jsonl(self):
        sleep_mock = MagicMock()

        def handler(row):
            if row["id"] == "BAD-PERM":
                raise PermanentRowError("Missing sample_id")
            if row["id"] == "BAD-TRANS":
                raise TransientIngestionError("Upstream timeout")
            return row["id"]

        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.settings(INGEST_QUARANTINE_DIR=tmp_dir):
                rows = [
                    {"id": "OK-1"},
                    {"id": "BAD-PERM"},
                    {"id": "BAD-TRANS"},
                    {"id": "OK-2"},
                ]
                report = ingest_rows_resilient(
                    file_name="samples.csv",
                    rows=rows,
                    handler=handler,
                    sleep_fn=sleep_mock,
                    persist_quarantine=True,
                )

                self.assertEqual(report["accepted"], ["OK-1", "OK-2"])
                self.assertEqual(report["quarantined_count"], 2)
                self.assertIsNotNone(report["quarantine_path"])

                q_file = Path(report["quarantine_path"])
                self.assertTrue(q_file.exists())
                lines = q_file.read_text(encoding="utf-8").strip().splitlines()
                self.assertEqual(len(lines), 2)

                self.assertEqual(report["error_logs"][0]["row_number"], 2)
                self.assertEqual(report["error_logs"][0]["retry_count"], 0)
                self.assertEqual(report["error_logs"][1]["row_number"], 3)
                self.assertEqual(report["error_logs"][1]["retry_count"], 2)
                self.assertEqual(
                    [c.args[0] for c in sleep_mock.call_args_list],
                    [0.5, 1.0],
                )
