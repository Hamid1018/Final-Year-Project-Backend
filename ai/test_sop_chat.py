from datetime import date
from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from ai.models import SOPChatMessage, SOPChatSession, SOPDocument
from ai.services.sop_retrieval import index_sop_document, invalidate_sop_index_cache

User = get_user_model()


class SOPAssistantAPITests(TestCase):
    def setUp(self):
        invalidate_sop_index_cache()
        self.user_a = User.objects.create_user(
            username="analyst_a",
            email="analyst_a@pilims.test",
            name="Analyst A",
            password="StrongPassword123!",
        )
        self.user_b = User.objects.create_user(
            username="analyst_b",
            email="analyst_b@pilims.test",
            name="Analyst B",
            password="StrongPassword123!",
        )
        self.token_a = Token.objects.create(user=self.user_a)
        self.token_b = Token.objects.create(user=self.user_b)

        self.client_anon = APIClient()
        self.client_a = APIClient()
        self.client_a.credentials(HTTP_AUTHORIZATION=f"Token {self.token_a.key}")
        self.client_b = APIClient()
        self.client_b.credentials(HTTP_AUTHORIZATION=f"Token {self.token_b.key}")

        self.effective_cal = SOPDocument.objects.create(
            document_code="SOP-CAL-001",
            version="2.1",
            title="Equipment Calibration & Out-of-Service Lockout",
            status="effective",
            iso17025_clause="6.4",
            category="Equipment & Metrology",
            owner_role="Equipment Manager",
            effective_date=date(2026, 1, 15),
            review_due_date=date(2027, 1, 15),
            is_synthetic=True,
            raw_content=(
                "1.1 Purpose\n"
                "This procedure covers calibration scheduling and verification under Clause 6.4.\n\n"
                "4.2 Overdue Equipment Lockout\n"
                "If an instrument calibration date is overdue or drops out of tolerance, "
                "stop using it immediately, tag the unit OUT OF SERVICE, set its status to "
                "out_of_service in piLIMS, and open a nonconforming work record."
            ),
        )
        index_sop_document(self.effective_cal)

        self.superseded_cal = SOPDocument.objects.create(
            document_code="SOP-CAL-001",
            version="1.0",
            title="Legacy Calibration Procedure",
            status="superseded",
            iso17025_clause="6.4",
            raw_content=(
                "1.1 Legacy Rule\n"
                "LEGACY_SUPERSEDED_SECRET allows a 90-day overdue grace period."
            ),
        )
        index_sop_document(self.superseded_cal)

        self.draft_env = SOPDocument.objects.create(
            document_code="SOP-ENV-007",
            version="0.9",
            title="Unapproved Draft Environmental Procedure",
            status="draft",
            iso17025_clause="6.3",
            raw_content=(
                "1.1 Draft Rule\n"
                "UNAPPROVED_DRAFT_SECRET temperature calibration notes."
            ),
        )
        index_sop_document(self.draft_env)

    def tearDown(self):
        invalidate_sop_index_cache()

    def test_unauthenticated_requests_are_rejected(self):
        self.assertEqual(
            self.client_anon.post("/api/ai/sop/chat/", {"question": "overdue calibration"}, format="json").status_code, #type:ignore
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self.client_anon.get("/api/ai/sop/sessions/").status_code, #type:ignore
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self.client_anon.get("/api/ai/sop/documents/").status_code, #type:ignore
            status.HTTP_401_UNAUTHORIZED,
        )

    def test_blank_question_returns_400(self):
        resp = self.client_a.post("/api/ai/sop/chat/", {"question": "   "}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST) #type:ignore

    @override_settings(LLM_API_KEY="", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL="")
    def test_authenticated_chat_returns_citations_and_persists_session(self):
        resp = self.client_a.post(
            "/api/ai/sop/chat/",
            {"question": "What should I do if an instrument calibration is overdue?"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED) #type:ignore
        data = resp.data #type:ignore

        self.assertTrue(data["has_sufficient_evidence"])
        self.assertEqual(data["generation_mode"], "extractive_fallback")
        self.assertIn("OUT OF SERVICE", data["assistant_message"]["content"])
        self.assertTrue(len(data["citations"]) >= 1)

        first_citation = data["citations"][0]
        self.assertEqual(first_citation["document_code"], "SOP-CAL-001")
        self.assertEqual(first_citation["version"], "2.1")
        self.assertEqual(first_citation["section_number"], "4.2")
        self.assertEqual(first_citation["iso17025_clause"], "6.4")
        self.assertEqual(first_citation["effective_date"], "2026-01-15")
        self.assertEqual(first_citation["page_number"], 1)
        self.assertIn("out_of_service", first_citation["excerpt"])
        self.assertTrue(first_citation["referenced_in_answer"])

        # Persisted in DB
        session_id = data["session_id"]
        self.assertEqual(SOPChatSession.objects.filter(id=session_id, user=self.user_a).count(), 1)
        self.assertEqual(SOPChatMessage.objects.filter(session_id=session_id).count(), 2)

        # Superseded and draft docs must never leak into citations
        all_text = str(data)
        self.assertNotIn("LEGACY_SUPERSEDED_SECRET", all_text)
        self.assertNotIn("UNAPPROVED_DRAFT_SECRET", all_text)

    @override_settings(LLM_API_KEY="", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL="")
    def test_no_evidence_returns_grounded_refusal(self):
        resp = self.client_a.post(
            "/api/ai/sop/chat/",
            {"question": "What is the cafeteria biryani menu price on Friday?"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED) #type:ignore
        self.assertFalse(resp.data["has_sufficient_evidence"]) #type:ignore
        self.assertEqual(resp.data["generation_mode"], "no_evidence") #type:ignore
        self.assertEqual(resp.data["citations"], []) #type:ignore

    @override_settings(LLM_API_KEY="AIzaTestDummyKey123", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL="")
    @patch("ai.services.sop_answer_generator.requests.post")
    def test_gemini_llm_generation_with_inline_citations(self, mock_post):
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        mock_response.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    "Immediately stop using the overdue instrument, tag it OUT OF SERVICE, "
                                    "and change its status to out_of_service in piLIMS [S1]."
                                )
                            }
                        ]
                    }
                }
            ]
        }
        mock_post.return_value = mock_response

        resp = self.client_a.post(
            "/api/ai/sop/chat/",
            {"question": "How do I lock out an overdue calibrated instrument?"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED) #type:ignore
        self.assertEqual(resp.data["generation_mode"], "llm") #type:ignore
        self.assertEqual(resp.data["provider"], "gemini") #type:ignore
        self.assertEqual(resp.data["citations"][0]["citation_label"], "S1") #type:ignore
        self.assertTrue(resp.data["citations"][0]["referenced_in_answer"]) #type:ignore

        called_url = mock_post.call_args.args[0]
        called_headers = mock_post.call_args.kwargs["headers"]
        self.assertIn("generativelanguage.googleapis.com", called_url)
        self.assertEqual(called_headers["x-goog-api-key"], "AIzaTestDummyKey123")

    @override_settings(LLM_API_KEY="sk-test-dummy-key", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL="")
    @patch("ai.services.sop_answer_generator.requests.post")
    def test_llm_network_failure_falls_back_without_leaking_key(self, mock_post):
        mock_post.side_effect = requests.ConnectionError("network down")

        resp = self.client_a.post(
            "/api/ai/sop/chat/",
            {"question": "What should I do if an instrument calibration is overdue?"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED) #type:ignore
        self.assertEqual(resp.data["generation_mode"], "extractive_fallback") #type:ignore
        self.assertIn("could not be reached", resp.data["llm_notice"]) #type:ignore
        self.assertNotIn("sk-test-dummy-key", str(resp.data)) #type:ignore

    @override_settings(LLM_API_KEY="", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL="")
    def test_session_history_and_user_isolation(self):
        first = self.client_a.post(
            "/api/ai/sop/chat/",
            {"question": "What happens when calibration is overdue?"},
            format="json",
        )
        session_id = first.data["session_id"] #type:ignore

        # Follow-up in same session works for owner
        second = self.client_a.post(
            "/api/ai/sop/chat/",
            {"question": "Which clause covers calibration scheduling?", "session_id": session_id},
            format="json",
        )
        self.assertEqual(second.status_code, status.HTTP_201_CREATED) #type:ignore
        self.assertEqual(second.data["session_id"], session_id) #type:ignore
        self.assertEqual(SOPChatMessage.objects.filter(session_id=session_id).count(), 4)

        # Other user cannot list, read, post to, or delete user A's session
        self.assertEqual(self.client_b.get("/api/ai/sop/sessions/").data, []) #type:ignore
        self.assertEqual(self.client_b.get(f"/api/ai/sop/sessions/{session_id}/").status_code, status.HTTP_404_NOT_FOUND) #type:ignore
        self.assertEqual(
            self.client_b.post(
                "/api/ai/sop/chat/",
                {"question": "Hi", "session_id": session_id},
                format="json",
            ).status_code, #type:ignore
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(self.client_b.delete(f"/api/ai/sop/sessions/{session_id}/").status_code, status.HTTP_404_NOT_FOUND) #type:ignore

        # Owner can delete
        self.assertEqual(self.client_a.delete(f"/api/ai/sop/sessions/{session_id}/").status_code, status.HTTP_204_NO_CONTENT) #type:ignore
        self.assertFalse(SOPChatSession.objects.filter(id=session_id).exists())

    def test_document_list_and_detail_expose_only_effective_sops(self):
        list_resp = self.client_a.get("/api/ai/sop/documents/")
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK) #type:ignore
        self.assertEqual(len(list_resp.data), 1) #type:ignore
        self.assertEqual(list_resp.data[0]["document_code"], "SOP-CAL-001") #type:ignore
        self.assertEqual(list_resp.data[0]["version"], "2.1") #type:ignore

        # Superseded returns 403 (unauthorized obsolete SOP) and draft returns 404
        self.assertEqual(
            self.client_a.get(f"/api/ai/sop/documents/{self.superseded_cal.id}/").status_code, #type:ignore
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client_a.get(f"/api/ai/sop/documents/{self.draft_env.id}/").status_code, #type:ignore
            status.HTTP_404_NOT_FOUND,
        )
        detail = self.client_a.get(f"/api/ai/sop/documents/{self.effective_cal.id}/")
        self.assertEqual(detail.status_code, status.HTTP_200_OK) #type:ignore
        self.assertGreaterEqual(len(detail.data["chunks"]), 2) #type:ignore
