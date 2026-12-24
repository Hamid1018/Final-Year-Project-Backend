"""S2-21: Tests for role-based SOP access permissions, pre-search filtering, and citation isolation."""

from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from ai.models import SOPDocument
from ai.services.sop_permissions import (
    can_user_access_sop,
    get_permitted_sop_document_ids,
)
from ai.services.sop_retrieval import invalidate_sop_index_cache, retrieve_relevant_sop_chunks
from app.models import Role

User = get_user_model()


@override_settings(SOP_EMBEDDING_BACKEND="hash", LLM_API_KEY="", LLM_PROVIDER="", LLM_MODEL="", LLM_BASE_URL="")
class SOPRoleBasedAccessControlTests(TestCase):
    def setUp(self):
        invalidate_sop_index_cache()

        # Roles
        self.role_analyst = Role.objects.create(name="Lab Analyst")
        self.role_reviewer = Role.objects.create(name="Technical Reviewer")
        self.role_qm = Role.objects.create(name="Quality Manager")

        # Users
        self.analyst = User.objects.create_user(
            username="sop_analyst",
            email="sop_analyst@pilims.test",
            name="Lab Analyst",
            password="StrongPassword123!",
            role="User",
        )
        self.analyst.roles.add(self.role_analyst)

        self.reviewer = User.objects.create_user(
            username="sop_reviewer",
            email="sop_reviewer@pilims.test",
            name="Tech Reviewer",
            password="StrongPassword123!",
            role="User",
        )
        self.reviewer.roles.add(self.role_reviewer)

        self.qm = User.objects.create_user(
            username="sop_qm",
            email="sop_qm@pilims.test",
            name="Quality Manager",
            password="StrongPassword123!",
            role="User",
        )
        self.qm.roles.add(self.role_qm)

        # Multi-role user to verify X-ROLE-ID switching
        self.dual_user = User.objects.create_user(
            username="sop_dual",
            email="sop_dual@pilims.test",
            name="Dual Role User",
            password="StrongPassword123!",
            role="User",
        )
        self.dual_user.roles.add(self.role_analyst, self.role_qm)

        self.client_analyst = APIClient()
        self.client_analyst.credentials(
            HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.analyst).key}"
        )
        self.client_reviewer = APIClient()
        self.client_reviewer.credentials(
            HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.reviewer).key}"
        )
        self.client_qm = APIClient()
        self.client_qm.credentials(
            HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.qm).key}"
        )
        self.client_dual = APIClient()
        self.dual_token = Token.objects.create(user=self.dual_user).key
        self.client_dual.credentials(HTTP_AUTHORIZATION=f"Token {self.dual_token}")

        # Documents across access levels & lifecycle statuses
        self.doc_standard = SOPDocument.objects.create(
            document_code="SOP-CAL-001",
            version="2.1",
            title="Standard Calibration Procedure",
            status="effective",
            access_level="standard",
            iso17025_clause="6.4",
            effective_date=date(2026, 1, 15),
            raw_content="1.1 Routine Calibration\nVerify instrument calibration schedule before testing.",
        )
        self.doc_restricted = SOPDocument.objects.create(
            document_code="SOP-SEC-009",
            version="1.0",
            title="Restricted Sample Tampering & Data Integrity",
            status="effective",
            access_level="restricted",
            iso17025_clause="4.2",
            effective_date=date(2026, 3, 20),
            raw_content="1.1 Escalation\nRESTRICTED_TAMPER_TOKEN freeze write access and export forensic audit logs.",
        )
        self.doc_confidential = SOPDocument.objects.create(
            document_code="SOP-AUD-008",
            version="1.0",
            title="Confidential Internal Audit & Impartiality",
            status="effective",
            access_level="confidential",
            iso17025_clause="8.8",
            effective_date=date(2026, 3, 15),
            raw_content="1.1 Audit Findings\nCONFIDENTIAL_IMPARTIALITY_TOKEN escalate commercial pressure to Quality Manager.",
        )
        self.doc_explicit_role = SOPDocument.objects.create(
            document_code="SOP-REV-010",
            version="1.0",
            title="Reviewer-Only Whitelisted SOP",
            status="effective",
            access_level="restricted",
            iso17025_clause="7.8",
            effective_date=date(2026, 3, 25),
            raw_content="1.1 Whitelist\nREVIEWER_WHITELIST_TOKEN only Technical Reviewer role may read this.",
        )
        self.doc_explicit_role.allowed_roles.add(self.role_reviewer)

        self.doc_superseded = SOPDocument.objects.create(
            document_code="SOP-CAL-001",
            version="1.0",
            title="Legacy Superseded Calibration",
            status="superseded",
            access_level="standard",
            raw_content="1.1 Legacy\nOBSOLETE_GRACE_PERIOD_TOKEN 90-day grace period.",
        )
        self.doc_draft = SOPDocument.objects.create(
            document_code="SOP-ENV-007",
            version="0.9",
            title="Unapproved Draft",
            status="draft",
            access_level="standard",
            raw_content="1.1 Draft\nUNAPPROVED_DRAFT_TOKEN draft notes.",
        )

    def tearDown(self):
        invalidate_sop_index_cache()

    def test_pre_search_permitted_document_ids_by_role(self):
        analyst_ids = get_permitted_sop_document_ids(self.analyst)
        self.assertEqual(analyst_ids, {self.doc_standard.id})

        reviewer_ids = get_permitted_sop_document_ids(self.reviewer)
        self.assertEqual(reviewer_ids, {self.doc_standard.id, self.doc_restricted.id, self.doc_explicit_role.id})

        qm_ids = get_permitted_sop_document_ids(self.qm)
        # QM has standard, restricted, and confidential, but NOT doc_explicit_role (whitelisted to reviewer only)
        self.assertEqual(qm_ids, {self.doc_standard.id, self.doc_restricted.id, self.doc_confidential.id})

        # Obsolete docs stay excluded unless authorized AND explicitly requested
        self.assertNotIn(self.doc_superseded.id, get_permitted_sop_document_ids(self.analyst, include_obsolete=True))
        self.assertIn(self.doc_superseded.id, get_permitted_sop_document_ids(self.qm, include_obsolete=True))
        self.assertNotIn(self.doc_draft.id, get_permitted_sop_document_ids(self.qm, include_obsolete=True))

    def test_analyst_cannot_retrieve_restricted_confidential_or_obsolete_via_chat(self):
        for query in (
            "RESTRICTED_TAMPER_TOKEN forensic audit logs",
            "CONFIDENTIAL_IMPARTIALITY_TOKEN commercial pressure",
            "REVIEWER_WHITELIST_TOKEN",
            "OBSOLETE_GRACE_PERIOD_TOKEN",
            "UNAPPROVED_DRAFT_TOKEN",
        ):
            resp = self.client_analyst.post(
                "/api/ai/sop/chat/",
                {"question": query, "include_obsolete": True},
                format="json",
            )
            self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
            self.assertFalse(resp.data["has_sufficient_evidence"])
            self.assertEqual(resp.data["generation_mode"], "no_evidence")
            self.assertEqual(resp.data["citations"], [])

        # Standard SOP still works for analyst
        std_resp = self.client_analyst.post(
            "/api/ai/sop/chat/",
            {"question": "routine calibration schedule"},
            format="json",
        )
        self.assertTrue(std_resp.data["has_sufficient_evidence"])
        self.assertEqual(std_resp.data["citations"][0]["document_code"], "SOP-CAL-001")

    def test_qm_and_reviewer_retrieve_only_their_permitted_citations(self):
        # QM retrieves confidential audit SOP
        qm_resp = self.client_qm.post(
            "/api/ai/sop/chat/",
            {"question": "CONFIDENTIAL_IMPARTIALITY_TOKEN commercial pressure"},
            format="json",
        )
        self.assertTrue(qm_resp.data["has_sufficient_evidence"])
        self.assertEqual(qm_resp.data["citations"][0]["document_code"], "SOP-AUD-008")
        self.assertEqual(qm_resp.data["citations"][0]["access_level"], "confidential")

        # QM cannot retrieve reviewer-whitelisted SOP
        qm_wl = self.client_qm.post(
            "/api/ai/sop/chat/",
            {"question": "REVIEWER_WHITELIST_TOKEN"},
            format="json",
        )
        self.assertFalse(qm_wl.data["has_sufficient_evidence"])

        # Technical Reviewer retrieves reviewer-whitelisted SOP & restricted SOP, but NOT confidential SOP
        rev_wl = self.client_reviewer.post(
            "/api/ai/sop/chat/",
            {"question": "REVIEWER_WHITELIST_TOKEN"},
            format="json",
        )
        self.assertTrue(rev_wl.data["has_sufficient_evidence"])
        self.assertEqual(rev_wl.data["citations"][0]["document_code"], "SOP-REV-010")

        rev_conf = self.client_reviewer.post(
            "/api/ai/sop/chat/",
            {"question": "CONFIDENTIAL_IMPARTIALITY_TOKEN"},
            format="json",
        )
        self.assertFalse(rev_conf.data["has_sufficient_evidence"])

    def test_x_role_id_header_switches_active_sop_permissions(self):
        # Acting as Lab Analyst role -> confidential SOP blocked
        resp_as_analyst = self.client_dual.post(
            "/api/ai/sop/chat/",
            {"question": "CONFIDENTIAL_IMPARTIALITY_TOKEN"},
            format="json",
            HTTP_X_ROLE_ID=str(self.role_analyst.id),
        )
        self.assertFalse(resp_as_analyst.data["has_sufficient_evidence"])

        # Acting as Quality Manager role -> confidential SOP allowed
        resp_as_qm = self.client_dual.post(
            "/api/ai/sop/chat/",
            {"question": "CONFIDENTIAL_IMPARTIALITY_TOKEN"},
            format="json",
            HTTP_X_ROLE_ID=str(self.role_qm.id),
        )
        self.assertTrue(resp_as_qm.data["has_sufficient_evidence"])
        self.assertEqual(resp_as_qm.data["citations"][0]["document_code"], "SOP-AUD-008")

    def test_document_list_and_detail_endpoints_enforce_permissions(self):
        analyst_docs = self.client_analyst.get("/api/ai/sop/documents/").data
        self.assertEqual([d["document_code"] for d in analyst_docs], ["SOP-CAL-001"])

        qm_docs = self.client_qm.get("/api/ai/sop/documents/").data
        self.assertEqual(
            sorted(d["document_code"] for d in qm_docs),
            ["SOP-AUD-008", "SOP-CAL-001", "SOP-SEC-009"],
        )

        # Direct detail access to confidential/restricted SOP returns 403 for analyst
        self.assertEqual(
            self.client_analyst.get(f"/api/ai/sop/documents/{self.doc_confidential.id}/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client_analyst.get(f"/api/ai/sop/documents/{self.doc_restricted.id}/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client_analyst.get(f"/api/ai/sop/documents/{self.doc_draft.id}/").status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client_qm.get(f"/api/ai/sop/documents/{self.doc_confidential.id}/").status_code,
            status.HTTP_200_OK,
        )

        # Unauthenticated helper call defaults to standard effective SOPs only
        self.assertEqual(retrieve_relevant_sop_chunks("CONFIDENTIAL_IMPARTIALITY_TOKEN", user=None), [])
        self.assertTrue(can_user_access_sop(self.qm, self.doc_confidential))
        self.assertFalse(can_user_access_sop(self.analyst, self.doc_confidential))
