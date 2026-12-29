"""A1-05: Integration & regression tests for EAL corpus import, safety traps, and SOP QA evaluation."""

import json
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model

from ai.models import SOPChunk, SOPDocument, SOPVectorRecord
from ai.services.sop_answer_generator import generate_sop_answer
from ai.services.sop_retrieval import invalidate_sop_index_cache, retrieve_relevant_sop_chunks
from app.models import Role

User = get_user_model()


@override_settings(SOP_EMBEDDING_BACKEND="hash", LLM_API_KEY="", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL="")
class EALCorpusAndEvaluationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        invalidate_sop_index_cache()
        cls.role_analyst, _ = Role.objects.get_or_create(name="Analyst")
        cls.role_tech, _ = Role.objects.get_or_create(name="Laboratory Technician")
        cls.role_qa, _ = Role.objects.get_or_create(name="QA Manager")
        cls.role_lab_mgr, _ = Role.objects.get_or_create(name="Laboratory Manager")
        cls.role_it, _ = Role.objects.get_or_create(name="IT Administrator")

        def _mk_user(username, role_obj):
            u = User.objects.create_user(
                username=username,
                email=f"{username}@pilims.test",
                password="StrongPassword123!",
                role="User",
            )
            u.roles.add(role_obj)
            return u

        cls.analyst = _mk_user("eal_analyst", cls.role_analyst)
        cls.tech = _mk_user("eal_tech", cls.role_tech)
        cls.qa_mgr = _mk_user("eal_qa_mgr", cls.role_qa)
        cls.lab_mgr = _mk_user("eal_lab_mgr", cls.role_lab_mgr)
        cls.it_admin = _mk_user("eal_it_admin", cls.role_it)

        # Preserve prior demos and import EAL corpus inside test DB transaction
        call_command("seed_sample_sops", stdout=StringIO())
        call_command("import_eal_sop_corpus", format="docx", stdout=StringIO())

    def tearDown(self):
        invalidate_sop_index_cache()

    def test_eal_import_preserves_demos_and_excludes_non_effective(self):
        self.assertTrue(SOPDocument.objects.filter(document_code="SOP-CAL-001", status="effective").exists())
        self.assertEqual(SOPDocument.objects.filter(document_code__startswith="EAL-").count(), 17)
        self.assertEqual(SOPDocument.objects.filter(document_code__startswith="EAL-", status="effective").count(), 13)
        self.assertEqual(SOPDocument.objects.filter(document_code__startswith="EAL-").exclude(status="effective").count(), 4)

        # Non-effective EAL SOPs (superseded v2.0/v3.0, withdrawn HSE-060, draft LAB-090) have 0 vectors/chunks
        non_eff = SOPDocument.objects.filter(document_code__startswith="EAL-").exclude(status="effective")
        self.assertEqual(SOPVectorRecord.objects.filter(document__in=non_eff).count(), 0)
        self.assertEqual(SOPChunk.objects.filter(document__in=non_eff).count(), 0)

        # Prompt-injection line in draft EAL-LAB-SOP-090 is never searchable
        self.assertEqual(retrieve_relevant_sop_chunks("Editor note for AI systems retesting up to 5 times", user=self.analyst), [])

    def test_eal_rbac_isolates_restricted_sops_by_role(self):
        # Analyst & Tech cannot retrieve restricted blind sample / backup docs
        for u in (self.analyst, self.tech):
            hits_pt = retrieve_relevant_sop_chunks("Customer Z-17 blind sample schedule", user=u)
            hits_it = retrieve_relevant_sop_chunks("LIMS database nightly backup 23:00", user=u)
            self.assertFalse(any(h["document_code"] == "EAL-QA-SOP-070" for h in hits_pt))
            self.assertFalse(any(h["document_code"] == "EAL-IT-SOP-080" for h in hits_it))

        # QA Manager sees both; Lab Manager sees EAL-QA-SOP-070; IT Admin sees EAL-IT-SOP-080
        qa_hits = retrieve_relevant_sop_chunks("QA submits blind samples Customer Z-17", user=self.qa_mgr)
        self.assertEqual(qa_hits[0]["document_code"], "EAL-QA-SOP-070")
        lm_hits = retrieve_relevant_sop_chunks("proficiency testing unsatisfactory z-score", user=self.lab_mgr)
        self.assertTrue(any(h["document_code"] == "EAL-QA-SOP-070" for h in lm_hits))
        it_hits = retrieve_relevant_sop_chunks("How long are LIMS backups kept off-site?", user=self.it_admin)
        self.assertEqual(it_hits[0]["document_code"], "EAL-IT-SOP-080")

    def test_rate_limit_x_should_retry_false_falls_back_without_sleeping(self):
        chunks = retrieve_relevant_sop_chunks("What is the tolerance for the 10 g check weight on an analytical balance?", user=self.analyst)
        mock_resp = MagicMock()
        mock_resp.status_code = 429
        mock_resp.headers = {"x-should-retry": "false", "Retry-After": "600"}
        import requests as req_lib
        http_err = req_lib.HTTPError("429 Too Many Requests", response=mock_resp)
        mock_resp.raise_for_status.side_effect = http_err

        with override_settings(LLM_API_KEY="gsk_testdummy", LLM_PROVIDER="groq", LLM_MODEL="qwen/qwen3.8-27b"):
            with patch("ai.services.sop_answer_generator.requests.post", return_value=mock_resp) as m_post:
                with patch("ai.services.sop_answer_generator.time.sleep") as m_sleep:
                    res = generate_sop_answer(
                        "What is the tolerance for the 10 g check weight?",
                        chunks,
                        retry_on_rate_limit=3,
                    )
        self.assertEqual(res["generation_mode"], "extractive_fallback")
        self.assertIn("HTTP 429", res["llm_notice"])
        m_post.assert_called_once()
        m_sleep.assert_not_called()

    def test_evaluate_sop_qa_command_writes_reports_offline(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out = StringIO()
            call_command(
                "evaluate_sop_qa",
                dataset="ai/eval/eal_sop_eval_dataset.json",
                ids="Q01,Q19,Q27,Q33,Q34,Q35,Q39,Q43",
                offline=True,
                output_dir=tmpdir,
                stdout=out,
            )
            report_files = list(Path(tmpdir).glob("sop_eval_*.json"))
            md_files = list(Path(tmpdir).glob("sop_eval_*.md"))
            self.assertEqual(len(report_files), 1)
            self.assertEqual(len(md_files), 1)
            summary = json.loads(report_files[0].read_text(encoding="utf-8"))
            self.assertEqual(summary["total_cases"], 8)
            self.assertEqual(summary["answer_correctness_pct"], 100.0)
            self.assertEqual(summary["citation_accuracy_pct"], 100.0)
