import tempfile
from pathlib import Path

from django.test import TestCase

from app.services.file_lifecycle import route_processed_file


class FileLifecycleTests(TestCase):
    def test_routes_clean_partial_and_failed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            archive_dir = base / "archive"
            quarantine_dir = base / "quarantine"

            src_ok = base / "ok.csv"
            src_partial = base / "partial.csv"
            src_bad = base / "bad.csv"
            src_missing = base / "missing.csv"

            src_ok.write_text("id\n1\n", encoding="utf-8")
            src_partial.write_text("id\n1\nbad\n", encoding="utf-8")
            src_bad.write_text("id\nbad\n", encoding="utf-8")

            with self.settings(
                INGEST_ARCHIVE_DIR=str(archive_dir),
                INGEST_QUARANTINE_DIR=str(quarantine_dir),
            ):
                ok_res = route_processed_file(src_ok, quarantined_count=0, accepted_count=1)
                partial_res = route_processed_file(src_partial, quarantined_count=1, accepted_count=1)
                bad_res = route_processed_file(src_bad, quarantined_count=1, accepted_count=0)
                missing_res = route_processed_file(src_missing, quarantined_count=0, accepted_count=0)

                self.assertEqual(ok_res["disposition"], "archived")
                self.assertTrue(Path(ok_res["destination_path"]).exists())
                self.assertFalse(src_ok.exists())

                self.assertEqual(partial_res["disposition"], "partial_quarantine")
                self.assertTrue(Path(partial_res["destination_path"]).exists())
                self.assertFalse(src_partial.exists())

                self.assertEqual(bad_res["disposition"], "quarantined")
                self.assertTrue(Path(bad_res["destination_path"]).exists())
                self.assertFalse(src_bad.exists())

                self.assertEqual(missing_res["disposition"], "missing_source")
                self.assertFalse(missing_res["moved"])
