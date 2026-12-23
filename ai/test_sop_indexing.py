"""S2-15: Tests for SOP text extraction, chunking, embeddings, vector store, reindexing, and withdrawal."""

import io
import os
import tempfile
import zipfile
from datetime import date

import numpy as np
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from ai.models import SOPChunk, SOPDocument, SOPIndexLog, SOPVectorRecord
from ai.services.sop_chunking import chunk_sop_content
from ai.services.sop_embeddings import embed_query, embed_texts, get_embedding_backend_info
from ai.services.sop_extraction import extract_sop_content, validate_sop_file
from ai.services.sop_retrieval import (
    identify_effective_sops,
    index_sop_document,
    invalidate_sop_index_cache,
    reindex_all_sops,
    retrieve_relevant_sop_chunks,
)
from ai.services.sop_vector_store import cosine_similarity_scores, get_vector_store_stats

User = get_user_model()


def _create_minimal_docx_bytes(paragraphs: list[str], table_rows: list[list[str]] | None = None) -> bytes:
    body_xml = ""
    for para in paragraphs:
        body_xml += f"<w:p><w:r><w:t>{para}</w:t></w:r></w:p>"
    if table_rows:
        body_xml += "<w:tbl>"
        for row in table_rows:
            body_xml += "<w:tr>"
            for cell in row:
                body_xml += f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>"
            body_xml += "</w:tr>"
        body_xml += "</w:tbl>"

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()


class SOPExtractionAndChunkingTests(TestCase):
    def test_extract_txt_and_docx_including_tables(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            txt_path = os.path.join(tmpdir, "sample.txt")
            with open(txt_path, "w", encoding="utf-8") as handle:
                handle.write("1.1 Scope\nCalibration checks under Clause 6.4.")
            txt_res = extract_sop_content(file_path=txt_path)
            self.assertEqual(txt_res["method_used"], "text-txt")
            self.assertIn("Calibration checks", txt_res["full_text"])
            self.assertTrue(len(txt_res["sha256_checksum"]) == 64)

            docx_path = os.path.join(tmpdir, "sample.docx")
            with open(docx_path, "wb") as handle:
                handle.write(
                    _create_minimal_docx_bytes(
                        ["1.1 Purpose", "Controls equipment verification under Clause 6.4."],
                        table_rows=[["Parameter", "Limit"], ["Balance drift", "0.001 g"]],
                    )
                )
            docx_res = extract_sop_content(file_path=docx_path)
            self.assertEqual(docx_res["method_used"], "docx-xml")
            self.assertIn("Controls equipment verification", docx_res["full_text"])
            self.assertIn("Balance drift | 0.001 g", docx_res["full_text"])

    def test_file_validation_rejects_bad_extension(self):
        bad = SimpleUploadedFile("malware.exe", b"mz", content_type="application/octet-stream")
        with self.assertRaises(ValueError):
            validate_sop_file(bad)

    def test_chunking_preserves_sections_clauses_and_overlap(self):
        long_sentence = (
            "Analysts must record balance temperature, humidity, and calibration check weights "
            "before executing gravimetric sample preparation under ISO/IEC 17025 Clause 6.4. "
        )
        text = (
            "1.1 Purpose\nIntro paragraph.\n\n"
            "2.1 Procedure Details\n" + (long_sentence * 12)
        )
        chunks = chunk_sop_content([(1, text)], default_clause="6.4", max_chars=450, overlap_chars=80)
        self.assertGreaterEqual(len(chunks), 3)
        self.assertEqual(chunks[0]["section_number"], "1.1")
        self.assertEqual(chunks[0]["section_title"], "Purpose")
        self.assertEqual(chunks[1]["section_number"], "2.1")
        self.assertIn("6.4", chunks[1]["clauses_referenced"])
        self.assertTrue(len(chunks[1]["chunk_hash"]) == 64)
        # Adjacent chunks from same long section should share overlapping words
        self.assertTrue(len(set(chunks[1]["content"].split()) & set(chunks[2]["content"].split())) >= 3)


@override_settings(SOP_EMBEDDING_BACKEND="hash")
class SOPVectorStoreLifecycleTests(TestCase):
    def setUp(self):
        invalidate_sop_index_cache()
        self.admin_user = User.objects.create_user(
            username="ai_engineer",
            email="ai@pilims.test",
            name="AI Engineer",
            password="StrongPassword123!",
            is_staff=True,
            role="admin",
        )
        self.analyst_user = User.objects.create_user(
            username="lab_analyst",
            email="analyst@pilims.test",
            name="Lab Analyst",
            password="StrongPassword123!",
            role="user",
        )
        self.admin_client = APIClient()
        self.admin_client.credentials(
            HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.admin_user).key}"
        )
        self.analyst_client = APIClient()
        self.analyst_client.credentials(
            HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.analyst_user).key}"
        )

    def tearDown(self):
        invalidate_sop_index_cache()

    def test_auto_indexing_version_metadata_and_audit_log(self):
        doc = SOPDocument.objects.create(
            document_code="SOP-MET-101",
            version="2.0",
            title="Analytical Balance Verification",
            status="effective",
            iso17025_clause="6.4",
            effective_date=date(2026, 2, 10),
            raw_content=(
                "1.1 Daily Check\n"
                "Verify analytical balance using Class E2 check weights before weighing.\n\n"
                "2.1 Out of Tolerance\n"
                "Tag the balance OUT OF SERVICE if drift exceeds 0.2 mg."
            ),
        )
        doc.refresh_from_db()
        self.assertEqual(doc.index_status, "indexed")
        self.assertEqual(doc.indexed_version, "2.0")
        self.assertIsNotNone(doc.last_indexed_at)

        vectors = SOPVectorRecord.objects.filter(document=doc)
        self.assertEqual(vectors.count(), 2)
        first_vec = vectors.first()
        self.assertEqual(first_vec.document_code, "SOP-MET-101")
        self.assertEqual(first_vec.version, "2.0")
        self.assertEqual(first_vec.status, "effective")
        self.assertEqual(first_vec.effective_date, date(2026, 2, 10))
        self.assertEqual(first_vec.iso17025_clause, "6.4")
        self.assertEqual(first_vec.embedding_dim, 384)
        self.assertEqual(len(first_vec.embedding), 384)
        self.assertTrue(SOPIndexLog.objects.filter(document=doc, action="indexed").exists())

        # Inventory classifies effective properly
        inv = identify_effective_sops()
        self.assertEqual(len(inv["effective_sops"]), 1)
        self.assertEqual(len(inv["needs_indexing"]), 0)

    def test_reindex_on_update_replaces_old_vectors_and_version(self):
        doc = SOPDocument.objects.create(
            document_code="SOP-MET-102",
            version="1.0",
            title="pH Meter Verification",
            status="effective",
            iso17025_clause="6.4",
            raw_content="1.1 Calibration\nOLD_TOKEN_V1 use two-point buffer calibration.",
        )
        self.assertEqual(SOPVectorRecord.objects.filter(document=doc, version="1.0").count(), 1)

        # Update via API -> bumps version and replaces content
        resp = self.admin_client.patch(
            f"/api/ai/sop/documents/{doc.id}/",
            {
                "version": "2.0",
                "raw_content": "1.1 Calibration\nNEW_TOKEN_V2 use three-point buffer calibration (pH 4, 7, 10).",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["indexed_version"], "2.0")
        self.assertEqual(resp.data["vector_count"], 1)

        self.assertEqual(SOPVectorRecord.objects.filter(document=doc, version="1.0").count(), 0)
        self.assertEqual(SOPVectorRecord.objects.filter(document=doc, version="2.0").count(), 1)
        self.assertTrue(SOPIndexLog.objects.filter(document=doc, action="reindexed").exists())

        hits_old = retrieve_relevant_sop_chunks("OLD_TOKEN_V1")
        hits_new = retrieve_relevant_sop_chunks("NEW_TOKEN_V2 three-point buffer calibration")
        self.assertEqual(hits_old, [])
        self.assertGreaterEqual(len(hits_new), 1)
        self.assertEqual(hits_new[0]["version"], "2.0")

    def test_withdrawal_supersession_and_soft_delete_exclude_from_vector_store(self):
        doc_w = SOPDocument.objects.create(
            document_code="SOP-WDR-201",
            version="1.0",
            title="Withdrawn Procedure",
            status="effective",
            raw_content="1.1 Rule\nWITHDRAWN_SECRET_PROCEDURE do not use this anymore.",
        )
        doc_s = SOPDocument.objects.create(
            document_code="SOP-SUP-202",
            version="1.0",
            title="Superseded Procedure",
            status="effective",
            raw_content="1.1 Rule\nSUPERSEDED_SECRET_PROCEDURE legacy workflow.",
        )
        doc_d = SOPDocument.objects.create(
            document_code="SOP-DEL-203",
            version="1.0",
            title="Deleted Procedure",
            status="effective",
            raw_content="1.1 Rule\nDELETED_SECRET_PROCEDURE removed record.",
        )
        self.assertEqual(SOPVectorRecord.objects.count(), 3)

        # Withdraw via API
        r_w = self.admin_client.patch(
            f"/api/ai/sop/documents/{doc_w.id}/",
            {"status": "withdrawn", "withdrawal_reason": "Replaced by automated method"},
            format="json",
        )
        self.assertEqual(r_w.status_code, status.HTTP_200_OK)
        doc_w.refresh_from_db()
        self.assertEqual(doc_w.index_status, "excluded")
        self.assertIsNotNone(doc_w.withdrawn_at)
        self.assertEqual(SOPVectorRecord.objects.filter(document=doc_w).count(), 0)
        self.assertEqual(SOPChunk.objects.filter(document=doc_w).count(), 0)
        self.assertTrue(SOPIndexLog.objects.filter(document=doc_w, action="withdrawn").exists())

        # Supersede via ORM save (tests automatic Django signal)
        doc_s.status = "superseded"
        doc_s.save()
        doc_s.refresh_from_db()
        self.assertEqual(doc_s.index_status, "excluded")
        self.assertEqual(SOPVectorRecord.objects.filter(document=doc_s).count(), 0)
        self.assertTrue(SOPIndexLog.objects.filter(document=doc_s, action="superseded").exists())

        # Soft-delete via API
        r_d = self.admin_client.delete(f"/api/ai/sop/documents/{doc_d.id}/")
        self.assertEqual(r_d.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(SOPVectorRecord.objects.filter(document=doc_d).count(), 0)
        self.assertTrue(SOPIndexLog.objects.filter(document=doc_d, action="deleted").exists())

        # None can be retrieved
        self.assertEqual(retrieve_relevant_sop_chunks("WITHDRAWN_SECRET_PROCEDURE"), [])
        self.assertEqual(retrieve_relevant_sop_chunks("SUPERSEDED_SECRET_PROCEDURE"), [])
        self.assertEqual(retrieve_relevant_sop_chunks("DELETED_SECRET_PROCEDURE"), [])

        stats = get_vector_store_stats()
        self.assertEqual(stats["active_vector_count"], 0)
        self.assertEqual(stats["stale_non_effective_vector_count"], 0)

    def test_upload_permissions_and_bulk_reindex_api(self):
        # Analyst cannot create/modify/reindex SOPs
        self.assertEqual(
            self.analyst_client.post(
                "/api/ai/sop/documents/",
                {"document_code": "SOP-TST-301", "version": "1.0", "title": "Test", "status": "effective", "raw_content": "1.1 A\nHello"},
                format="json",
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.analyst_client.post("/api/ai/sop/index/reindex/", {"force": True}, format="json").status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Admin uploads a real TXT file via multipart form-data
        uploaded = SimpleUploadedFile(
            "sop_sample.txt",
            b"1.1 Sample Handling\nSeal every container tightly before storage under Clause 7.4.",
            content_type="text/plain",
        )
        create_resp = self.admin_client.post(
            "/api/ai/sop/documents/",
            {
                "document_code": "SOP-SMP-301",
                "version": "1.0",
                "title": "Sample Sealing Procedure",
                "status": "effective",
                "iso17025_clause": "7.4",
                "file": uploaded,
            },
            format="multipart",
        )
        self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(create_resp.data["index_status"], "indexed")
        self.assertEqual(create_resp.data["vector_count"], 1)

        # Status & bulk reindex endpoints
        status_resp = self.admin_client.get("/api/ai/sop/index/status/")
        self.assertEqual(status_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(status_resp.data["active_vector_count"], 1)
        self.assertTrue(status_resp.data["can_manage_index"])

        reindex_resp = self.admin_client.post(
            "/api/ai/sop/index/reindex/", {"force": True}, format="json"
        )
        self.assertEqual(reindex_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(reindex_resp.data["indexed_documents"], 1)
        self.assertEqual(reindex_resp.data["total_active_vectors"], 1)

        # CLI command dry-run & stats work without errors
        out = io.StringIO()
        call_command("index_sops", "--dry-run", stdout=out)
        self.assertIn("effective_count", out.getvalue())

        # Clean up uploaded test file
        doc = SOPDocument.objects.get(id=create_resp.data["id"])
        if doc.file and os.path.exists(doc.file.path):
            os.remove(doc.file.path)


@override_settings(
    SOP_EMBEDDING_BACKEND="transformers",
    SOP_EMBEDDING_MODEL="sentence-transformers/all-MiniLM-L6-v2",
)
class SOPDenseEmbeddingSmokeTests(TestCase):
    def test_cached_minilm_semantic_embeddings_rank_paraphrase_correctly(self):
        info = get_embedding_backend_info()
        self.assertEqual(info["backend"], "transformers")
        self.assertEqual(info["embedding_dim"], 384)

        passages = [
            "If an instrument calibration certificate is expired, stop testing and lock it out of service.",
            "Store refrigerated biological samples between 2 and 8 degrees Celsius with custody logging.",
        ]
        vecs, meta = embed_texts(passages)
        self.assertEqual(meta["model_name"], "sentence-transformers/all-MiniLM-L6-v2")
        self.assertEqual(len(vecs), 2)
        self.assertAlmostEqual(float(np.linalg.norm(vecs[0])), 1.0, places=4)

        q_vec, _ = embed_query("What should we do when a device's calibration date has passed?")
        sims = cosine_similarity_scores(q_vec, vecs)
        self.assertGreater(float(sims[0]), float(sims[1]))
