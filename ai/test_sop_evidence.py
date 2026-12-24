"""S2-27: Tests for insufficient evidence, clarification prompts, and provenance-rich SOP answers."""

from datetime import date
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from ai.models import SOPDocument
from ai.services.sop_evidence import assess_evidence_sufficiency
from ai.services.sop_retrieval import invalidate_sop_index_cache

User = get_user_model()


class SOPEvidenceAssessmentUnitTests(TestCase):
    def test_empty_chunks_returns_insufficient(self):
        res = assess_evidence_sufficiency("What is the pipette tolerance?", [])
        self.assertEqual(res["status"], "insufficient")
        self.assertFalse(res["has_sufficient_evidence"])
        self.assertFalse(res["needs_clarification"])
        self.assertEqual(res["filtered_chunks"], [])

    def test_borderline_score_requests_clarification(self):
        chunks = [
            {
                "document_id": "doc-1",
                "document_code": "SOP-CAL-001",
                "title": "Equipment Calibration",
                "version": "2.1",
                "section_number": "4.2",
                "section_title": "Overdue Lockout",
                "iso17025_clause": "6.4",
                "content": "Overdue calibration lockout procedure.",
                "relevance_score": 0.19,
                "semantic_score": 0.25,
                "lexical_score": 0.10,
                "retrieval_mode": "hybrid_vector",
            }
        ]
        res = assess_evidence_sufficiency("calibration check", chunks)
        self.assertEqual(res["status"], "clarification_needed")
        self.assertFalse(res["has_sufficient_evidence"])
        self.assertTrue(res["needs_clarification"])
        self.assertEqual(len(res["clarification_options"]), 1)
        self.assertIn("SOP-CAL-001 v2.1", res["clarification_options"][0]["label"])

    def test_ambiguous_short_query_across_multiple_sops_requests_clarification(self):
        chunks = [
            {
                "document_id": "doc-1",
                "document_code": "SOP-CAL-001",
                "title": "Equipment Calibration",
                "version": "2.1",
                "section_number": "2.1",
                "section_title": "Calibration Schedule",
                "iso17025_clause": "6.4",
                "content": "Calibration schedule and verification checks.",
                "relevance_score": 0.32,
                "semantic_score": 0.35,
                "lexical_score": 0.25,
                "retrieval_mode": "hybrid_vector",
            },
            {
                "document_id": "doc-2",
                "document_code": "SOP-QC-005",
                "title": "Quality Control",
                "version": "1.2",
                "section_number": "1.1",
                "section_title": "Control Sample Schedule",
                "iso17025_clause": "7.7",
                "content": "Control sample schedule and verification.",
                "relevance_score": 0.30,
                "semantic_score": 0.33,
                "lexical_score": 0.23,
                "retrieval_mode": "hybrid_vector",
            },
        ]
        res = assess_evidence_sufficiency("schedule", chunks)
        self.assertEqual(res["status"], "clarification_needed")
        self.assertTrue(res["needs_clarification"])
        self.assertEqual(len(res["clarification_options"]), 2)


@override_settings(SOP_EMBEDDING_BACKEND="hash", LLM_API_KEY="", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL="")
class SOPEvidenceAPITests(TestCase):
    def setUp(self):
        invalidate_sop_index_cache()
        self.user = User.objects.create_user(
            username="tech_user",
            email="tech@pilims.test",
            name="Lab Tech",
            password="StrongPassword123!",
        )
        self.client = APIClient()
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.user).key}"
        )

        self.doc_cal = SOPDocument.objects.create(
            document_code="SOP-CAL-001",
            version="2.1",
            title="Equipment Calibration & Lockout",
            status="effective",
            access_level="standard",
            iso17025_clause="6.4",
            effective_date=date(2026, 1, 15),
            raw_content=(
                "4.2 Overdue Equipment Lockout\n"
                "If an instrument calibration date is overdue, stop testing immediately, "
                "tag the equipment OUT OF SERVICE, and set its status to out_of_service in piLIMS."
            ),
        )

    def tearDown(self):
        invalidate_sop_index_cache()

    def test_insufficient_evidence_returns_grounded_refusal_with_no_citations(self):
        resp = self.client.post(
            "/api/ai/sop/chat/",
            {"question": "What is the microwave wattage for heating lunch?"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertFalse(resp.data["has_sufficient_evidence"])
        self.assertFalse(resp.data["needs_clarification"])
        self.assertEqual(resp.data["generation_mode"], "no_evidence")
        self.assertEqual(resp.data["citations"], [])
        self.assertIn("insufficient evidence", resp.data["assistant_message"]["content"].lower())

    def test_valid_sop_answer_includes_document_version_section_and_clause(self):
        resp = self.client.post(
            "/api/ai/sop/chat/",
            {"question": "What should I do if an instrument calibration is overdue?"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertTrue(resp.data["has_sufficient_evidence"])
        self.assertFalse(resp.data["needs_clarification"])
        self.assertEqual(resp.data["evidence_assessment"]["status"], "sufficient")

        answer = resp.data["assistant_message"]["content"]
        self.assertIn("SOP-CAL-001", answer)
        self.assertIn("v2.1", answer)
        self.assertIn("Section 4.2", answer)
        self.assertIn("Clause 6.4", answer)
        self.assertGreaterEqual(len(resp.data["citations"]), 1)

    @override_settings(LLM_API_KEY="AIzaTestDummyKey123", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL="")
    @patch("ai.services.sop_answer_generator.requests.post")
    def test_llm_insufficient_tag_converts_to_refusal_without_citations(self, mock_post):
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        mock_response.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    "[INSUFFICIENT_EVIDENCE] The indexed SOPs do not specify "
                                    "recalibration fees or external vendor billing rates."
                                )
                            }
                        ]
                    }
                }
            ]
        }
        mock_post.return_value = mock_response

        resp = self.client.post(
            "/api/ai/sop/chat/",
            {"question": "What does SOP-CAL-001 say about external vendor billing rates for overdue calibration?"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertFalse(resp.data["has_sufficient_evidence"])
        self.assertFalse(resp.data["needs_clarification"])
        self.assertEqual(resp.data["generation_mode"], "no_evidence")
        self.assertEqual(resp.data["citations"], [])
        self.assertNotIn("[INSUFFICIENT_EVIDENCE]", resp.data["assistant_message"]["content"])
        self.assertIn("billing rates", resp.data["assistant_message"]["content"])

    @override_settings(LLM_API_KEY="AIzaTestDummyKey123", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL="")
    @patch("ai.services.sop_answer_generator.requests.post")
    def test_llm_clarification_tag_converts_to_clarification_response(self, mock_post):
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        mock_response.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    "[CLARIFICATION_NEEDED] Do you mean overdue instrument "
                                    "calibration lockout under SOP-CAL-001 v2.1 Section 4.2?"
                                )
                            }
                        ]
                    }
                }
            ]
        }
        mock_post.return_value = mock_response

        resp = self.client.post(
            "/api/ai/sop/chat/",
            {"question": "What should I do for overdue calibration status?"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertFalse(resp.data["has_sufficient_evidence"])
        self.assertTrue(resp.data["needs_clarification"])
        self.assertEqual(resp.data["generation_mode"], "clarification")
        self.assertNotIn("[CLARIFICATION_NEEDED]", resp.data["assistant_message"]["content"])
        self.assertGreaterEqual(len(resp.data["clarification_options"]), 1)
