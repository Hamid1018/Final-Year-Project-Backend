from django.test import TestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework.test import APITestCase
from django.contrib.auth import get_user_model
from .file_utility import MAX_FILE_SIZE_BYTES

User = get_user_model()


class FileUploadTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='password123')
        self.client.force_authenticate(user=self.user)
        self.url = reverse('file-upload')

    def test_valid_csv_upload(self):
        file = SimpleUploadedFile("sample.csv", b"name,value\nA,10\nB,20", content_type="text/csv")
        res = self.client.post(self.url, {'file': file}, format='multipart')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['status'], 'Pending')

    def test_unsupported_extension_rejected(self):
        file = SimpleUploadedFile("notes.txt", b"hello", content_type="text/plain")
        res = self.client.post(self.url, {'file': file}, format='multipart')
        self.assertEqual(res.status_code, 400)

    def test_oversized_file_rejected(self):
        big_data = b"a" * (MAX_FILE_SIZE_BYTES + 1)
        file = SimpleUploadedFile("big.csv", big_data, content_type="text/csv")
        res = self.client.post(self.url, {'file': file}, format='multipart')
        self.assertEqual(res.status_code, 400)

    def test_corrupted_json_rejected(self):
        file = SimpleUploadedFile("bad.json", b"{invalid json", content_type="application/json")
        res = self.client.post(self.url, {'file': file}, format='multipart')
        self.assertEqual(res.status_code, 400)

# Create your tests here.
from unittest.mock import patch
from django.test import override_settings
from .models import UploadedFile
from .tasks import claim_and_process_pending_files


class ScheduledProcessingTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='scheduser', password='password123')

    def _create_pending(self, name="data.csv"):
        f = SimpleUploadedFile(name, b"a,b\n1,2", content_type="text/csv")
        return UploadedFile.objects.create(
            original_filename=name,
            file_extension='.csv',
            file_size_bytes=f.size,
            stored_file=f,
            status=UploadedFile.Status.PENDING,
            uploaded_by=self.user,
        )

    def test_pending_transitions_to_processed(self):
        rec = self._create_pending("ok.csv")
        results = claim_and_process_pending_files()
        rec.refresh_from_db()
        self.assertEqual(len(results), 1)
        self.assertEqual(rec.status, UploadedFile.Status.PROCESSED)
        self.assertIsNotNone(rec.processed_at)

    def test_failure_transitions_to_failed(self):
        rec = self._create_pending("fail.csv")
        with patch('app.tasks.parse_file', side_effect=RuntimeError("boom")):
            claim_and_process_pending_files()
        rec.refresh_from_db()
        self.assertEqual(rec.status, UploadedFile.Status.FAILED)

    @override_settings(FILE_PROCESSING_BATCH_SIZE=1)
    def test_batch_size_config_is_respected(self):
        self._create_pending("one.csv")
        self._create_pending("two.csv")
        results = claim_and_process_pending_files()
        self.assertEqual(len(results), 1)
        self.assertEqual(UploadedFile.objects.filter(status=UploadedFile.Status.PENDING).count(), 1)

# ---------------
import json
import openpyxl
import io
from .models import NormalizedRecord, SchemaErrorLog


class SchemaMappingAndParserTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='parseruser', password='password123')

    def _create_and_process(self, name, content, ext, ctype):
        f = SimpleUploadedFile(name, content, content_type=ctype)
        rec = UploadedFile.objects.create(
            original_filename=name,
            file_extension=ext,
            file_size_bytes=f.size,
            stored_file=f,
            status=UploadedFile.Status.PENDING,
            uploaded_by=self.user,
        )
        claim_and_process_pending_files()
        rec.refresh_from_db()
        return rec

    def test_csv_parsing_and_normalization(self):
        csv_data = b"sample_id,sample_name,value,date\nS-01, Water Test ,12.50,25/12/2026\n"
        rec = self._create_and_process("test.csv", csv_data, ".csv", "text/csv")
        self.assertEqual(rec.status, UploadedFile.Status.PROCESSED)
        nr = NormalizedRecord.objects.get(uploaded_file=rec)
        self.assertEqual(nr.record_key, "S-01")
        self.assertEqual(nr.record_name, "Water Test")
        self.assertEqual(str(nr.measured_value), "12.5000")
        self.assertEqual(str(nr.record_date), "2026-12-25")

    def test_json_parsing(self):
        payload = json.dumps([
            {"id": "J-01", "name": "Oil Sample", "result": "99.1", "test_date": "2026-12-20"}
        ]).encode('utf-8')
        rec = self._create_and_process("test.json", payload, ".json", "application/json")
        self.assertEqual(rec.status, UploadedFile.Status.PROCESSED)
        self.assertEqual(NormalizedRecord.objects.filter(uploaded_file=rec).count(), 1)

    def test_excel_parsing(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["code", "title", "amount", "date"])
        ws.append(["E-01", "Milk Test", 45.2, "2026-12-21"])
        buf = io.BytesIO()
        wb.save(buf)
        rec = self._create_and_process(
            "test.xlsx", buf.getvalue(), ".xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        self.assertEqual(rec.status, UploadedFile.Status.PROCESSED)
        self.assertEqual(NormalizedRecord.objects.filter(uploaded_file=rec).count(), 1)

    def test_invalid_row_is_logged(self):
        csv_data = b"sample_id,sample_name,value\nS-02,Good,10\n,MissingKey,20\n"
        rec = self._create_and_process("mixed.csv", csv_data, ".csv", "text/csv")
        self.assertEqual(rec.status, UploadedFile.Status.PROCESSED)
        self.assertEqual(NormalizedRecord.objects.filter(uploaded_file=rec).count(), 1)
        self.assertEqual(SchemaErrorLog.objects.filter(uploaded_file=rec).count(), 1)


class DuplicateDetectionTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='dupuser', password='password123')

    def _upload(self, name, content):
        f = SimpleUploadedFile(name, content, content_type="text/csv")
        return UploadedFile.objects.create(
            original_filename=name,
            file_extension='.csv',
            file_size_bytes=f.size,
            stored_file=f,
            status=UploadedFile.Status.PENDING,
            uploaded_by=self.user,
        )

    def test_duplicate_file_is_marked_and_skipped(self):
        data = b"sample_id,sample_name,value\nD-01,Unique Sample,10.5\n"
        first = self._upload("first.csv", data)
        claim_and_process_pending_files()
        first.refresh_from_db()
        self.assertEqual(first.status, UploadedFile.Status.PROCESSED)
        self.assertIsNotNone(first.checksum_sha256)

        # Same content uploaded again with a different filename
        second = self._upload("second_copy.csv", data)
        claim_and_process_pending_files()
        second.refresh_from_db()
        self.assertEqual(second.status, UploadedFile.Status.DUPLICATE)
        self.assertEqual(second.checksum_sha256, first.checksum_sha256)
        self.assertEqual(NormalizedRecord.objects.filter(uploaded_file=second).count(), 0)
        self.assertEqual(SchemaErrorLog.objects.filter(uploaded_file=second).count(), 1)

    def test_different_content_is_not_duplicate(self):
        f1 = self._upload("a.csv", b"sample_id,sample_name\nX-1,One\n")
        f2 = self._upload("b.csv", b"sample_id,sample_name\nX-2,Two\n")
        claim_and_process_pending_files()
        f1.refresh_from_db()
        f2.refresh_from_db()
        self.assertEqual(f1.status, UploadedFile.Status.PROCESSED)
        self.assertEqual(f2.status, UploadedFile.Status.PROCESSED)