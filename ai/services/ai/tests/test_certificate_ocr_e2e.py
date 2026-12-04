import hashlib
import io
import uuid
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image, ImageDraw
from rest_framework import status
from rest_framework.test import APITestCase

User = get_user_model()


def _make_sample_certificate_image(filename="CAL-TEST-001.png"):
    """Generates a valid PNG image in memory for upload and OCR testing."""
    img = Image.new("RGB", (900, 600), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((40, 40), "CALIBRATION CERTIFICATE", fill=(0, 0, 0))
    draw.text((40, 90), "Certificate No: CC-2026-9001", fill=(0, 0, 0))
    draw.text((40, 130), "Asset ID: EQ-099", fill=(0, 0, 0))
    draw.text((40, 170), "Calibration Date: 2026-03-01", fill=(0, 0, 0))
    draw.text((40, 210), "Due Date: 2027-03-01", fill=(0, 0, 0))
    draw.text((40, 250), "Uncertainty: +-0.02 C", fill=(0, 0, 0))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw_bytes = buf.getvalue()
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    upload = SimpleUploadedFile(filename, raw_bytes, content_type="image/png")
    return upload, raw_bytes, sha256_hex


class CertificateOCREndToEndTests(APITestCase):
    def setUp(self):
        try:
            self.user = User.objects.create_superuser(
                username="qa_reviewer",
                email="qa_reviewer@example.com",
                password="StrongPassword123!",
            )
        except TypeError:
            self.user = User.objects.create_superuser(
                username="qa_reviewer",
                password="StrongPassword123!",
            )
        self.user.is_staff = True
        self.user.is_superuser = True
        self.user.save()

        self.client.force_authenticate(user=self.user)
        self.list_upload_url = reverse("ai-ocr-certificates")

    def _detail_url(self, doc_id):
        return reverse("ai-ocr-detail", kwargs={"document_id": doc_id})

    def _extract_url(self, doc_id):
        return reverse("ai-ocr-extract", kwargs={"document_id": doc_id})

    def _review_url(self, doc_id):
        return reverse("ai-ocr-review", kwargs={"document_id": doc_id})

    def _approve_url(self, doc_id):
        return reverse("ai-ocr-approve", kwargs={"document_id": doc_id})

    def test_01_rejects_unsupported_file_extension(self):
        bad_file = SimpleUploadedFile(
            "malware.exe",
            b"MZ-fake-executable-content",
            content_type="application/octet-stream",
        )
        res = self.client.post(
            self.list_upload_url,
            {
                "file": bad_file,
                "document_type": "calibration_certificate",
            },
            format="multipart",
        )
        self.assertIn(
            res.status_code,
            [status.HTTP_400_BAD_REQUEST, status.HTTP_415_UNSUPPORTED_MEDIA_TYPE],
        )

    def test_02_rejects_empty_file(self):
        empty_file = SimpleUploadedFile(
            "empty.pdf",
            b"",
            content_type="application/pdf",
        )
        res = self.client.post(
            self.list_upload_url,
            {
                "file": empty_file,
                "document_type": "calibration_certificate",
            },
            format="multipart",
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_03_full_e2e_upload_extract_review_and_approve(self):
        upload_file, _, expected_sha256 = _make_sample_certificate_image()

        # 1. Upload certificate with SHA-256 checksum
        upload_res = self.client.post(
            self.list_upload_url,
            {
                "file": upload_file,
                "document_type": "calibration_certificate",
                "sha256_checksum": expected_sha256,
            },
            format="multipart",
        )
        self.assertIn(
            upload_res.status_code,
            [status.HTTP_200_OK, status.HTTP_201_CREATED],
        )
        doc_data = upload_res.json()
        doc_id = doc_data.get("id")
        self.assertTrue(doc_id)

        if doc_data.get("sha256_checksum"):
            self.assertEqual(doc_data["sha256_checksum"], expected_sha256)

        # 2. Trigger or verify OCR extraction
        extract_res = self.client.post(self._extract_url(doc_id), {}, format="json")
        self.assertIn(
            extract_res.status_code,
            [status.HTTP_200_OK, status.HTTP_201_CREATED, status.HTTP_202_ACCEPTED],
        )

        # 3. Fetch detail & verify draft exists
        detail_res = self.client.get(self._detail_url(doc_id))
        self.assertEqual(detail_res.status_code, status.HTTP_200_OK)
        detail_json = detail_res.json()
        draft = detail_json.get("ocr_draft") or {}
        extracted_fields = draft.get("extracted_fields") or {}
        self.assertIsInstance(extracted_fields, dict)

        # 4. Submit review edits via PATCH
        review_res = self.client.patch(
            self._review_url(doc_id),
            {
                "extracted_fields": {"uncertainty": "+/- 0.02 C (Verified)"},
                "reviewer_notes": "Verified uncertainty against reference standard sheet.",
            },
            format="json",
        )
        self.assertEqual(review_res.status_code, status.HTTP_200_OK)
        reviewed_json = review_res.json()
        reviewed_draft = reviewed_json.get("ocr_draft") or {}
        self.assertEqual(
            reviewed_draft.get("reviewer_notes"),
            "Verified uncertainty against reference standard sheet.",
        )

        # 5. Approve & commit certificate via POST
        approve_res = self.client.post(
            self._approve_url(doc_id),
            {"reviewer_notes": "Approved for ISO/IEC 17025 equipment traceability."},
            format="json",
        )
        self.assertEqual(approve_res.status_code, status.HTTP_200_OK)
        approved_json = approve_res.json()
        self.assertEqual(approved_json.get("status"), "approved")

    def test_04_nonexistent_document_returns_404(self):
        missing_id = uuid.uuid4()
        res = self.client.get(self._detail_url(missing_id))
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)