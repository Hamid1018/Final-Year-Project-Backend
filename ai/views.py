import os
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from ai.services.file_validation import validate_uploaded_certificate_file
from django.core.exceptions import ObjectDoesNotExist
from ai.services.ocr_review import (
    approve_and_commit_ocr_draft,
    review_ocr_extraction_draft,
)
from django.db.models import Count
from ai.models import (
    CAPAAnalysisDraft,
    CertificateDocument,
    OCRExtractionDraft,
    SOPChatMessage,
    SOPChatSession,
    SOPDocument,
)
from django.utils import timezone
from ai.serializers import (
    CAPAAnalysisDraftSerializer,
    CertificateDocumentSerializer,
    SOPChatMessageSerializer,
    SOPChatQuestionSerializer,
    SOPChatSessionSerializer,
    SOPDocumentDetailSerializer,
    SOPDocumentListSerializer,
    SOPDocumentWriteSerializer,
)
from ai.services.sop_answer_generator import generate_sop_answer
from ai.services.sop_embeddings import get_embedding_backend_info
from ai.services.sop_extraction import compute_file_sha256
from ai.services.sop_permissions import (
    can_user_access_obsolete_sops,
    can_user_access_sop,
    get_user_sop_access_summary,
)
from ai.services.sop_retrieval import (
    get_vector_store_stats,
    index_sop_document,
    reindex_all_sops,
    remove_document_from_index,
    retrieve_relevant_sop_chunks,
)
from ai.services.capa_suggestions import (
    apply_fishbone_review,
    approve_capa_draft,
    generate_advisory_suggestions,
)
from ai.services.field_parser import extract_structured_fields
from ai.services.fishbone_analyzer import generate_fishbone_6m
from ai.services.five_whys_generator import generate_five_whys_draft
from ai.services.five_whys_workflow import initialize_five_whys_workflow
from ai.services.nc_classifier import classify_nonconformity
from ai.services.ocr_engine import detect_and_recognize_text
from app.models import Investigation
from app.permissions import HasModulePermission


class CertificateUploadView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    parser_classes = [MultiPartParser, FormParser]
    required_permission_module = "ai_certificatedocument"
    required_permission_action = "create"

    def get(self, request):
        queryset = CertificateDocument.objects.filter(is_deleted=False).select_related("ocr_draft")
        serializer = CertificateDocumentSerializer(
            queryset, many=True, context={"request": request}
        )
        return Response(serializer.data)

    def post(self, request):
        serializer = CertificateDocumentSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)

        uploaded_file = serializer.validated_data["file"] #type:ignore
        ext = os.path.splitext(uploaded_file.name)[1].lower() #type:ignore
        checksum = CertificateDocument.compute_sha256(uploaded_file) #type:ignore

        doc = serializer.save(
            original_filename=uploaded_file.name, #type:ignore
            file_extension=ext,
            file_size_bytes=uploaded_file.size, #type:ignore
            sha256_checksum=checksum,
            uploaded_by=request.user,
            status="processing",
        )

        try:
            ocr_result = detect_and_recognize_text(doc.file.path, doc.file_extension) #type:ignore
            parsed = extract_structured_fields(
                ocr_result["raw_ocr_blocks"],
                ocr_result["full_extracted_text"],
                document_type=doc.document_type, #type:ignore
            ) 
            OCRExtractionDraft.objects.update_or_create(
                document=doc,
                defaults={
                    "engine_used": ocr_result["engine_used"],
                    "raw_ocr_blocks": ocr_result["raw_ocr_blocks"],
                    "full_extracted_text": ocr_result["full_extracted_text"],
                    "extracted_fields": parsed["extracted_fields"],
                    "field_confidences": parsed["field_confidences"],
                    "low_confidence_flags": parsed["low_confidence_flags"],
                    "validation_warnings": parsed["validation_warnings"],
                    "overall_confidence": ocr_result["overall_confidence"],
                },
            )
            doc.status = "ready_for_review"  #type:ignore
            doc.save(update_fields=["status", "updated_at"]) #type:ignore
        except Exception as exc:
            doc.status = "failed"  #type:ignore
            doc.save(update_fields=["status", "updated_at"]) #type:ignore
            return Response(
                {"detail": f"OCR processing failed: {str(exc)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        doc.refresh_from_db()  #type:ignore
        return Response(
            CertificateDocumentSerializer(doc, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class CertificateOCRExtractView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    required_permission_module = "ai_certificatedocument"
    required_permission_action = "view"

    def post(self, request, document_id):
        doc = get_object_or_404(CertificateDocument, id=document_id, is_deleted=False)
        ocr_result = detect_and_recognize_text(doc.file.path, doc.file_extension)
        parsed = extract_structured_fields(
            ocr_result["raw_ocr_blocks"],
            ocr_result["full_extracted_text"],
            document_type=doc.document_type,
        )
        OCRExtractionDraft.objects.update_or_create(
            document=doc,
            defaults={
                "engine_used": ocr_result["engine_used"],
                "raw_ocr_blocks": ocr_result["raw_ocr_blocks"],
                "full_extracted_text": ocr_result["full_extracted_text"],
                "extracted_fields": parsed["extracted_fields"],
                "field_confidences": parsed["field_confidences"],
                "low_confidence_flags": parsed["low_confidence_flags"],
                "validation_warnings": parsed["validation_warnings"],
                "overall_confidence": ocr_result["overall_confidence"],
            },
        )
        doc.status = "ready_for_review"
        doc.save(update_fields=["status", "updated_at"])
        return Response(CertificateDocumentSerializer(doc, context={"request": request}).data)


class CAPAClassifyView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    parser_classes = [JSONParser]
    required_permission_module = "ai_capaanalysisdraft"
    required_permission_action = "create"

    def post(self, request):
        investigation_id = request.data.get("investigation_id")
        description = (request.data.get("incident_description") or "").strip()
        lab_section = (request.data.get("lab_section") or "").strip()

        investigation = None
        if investigation_id:
            investigation = get_object_or_404(Investigation, id=investigation_id)
            if not description:
                description = investigation.rejection_reason

        if not description:
            return Response(
                {"detail": "Provide 'incident_description' or a valid 'investigation_id'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        prediction = classify_nonconformity(description, lab_section=lab_section)

        draft = CAPAAnalysisDraft.objects.create(
            investigation=investigation,
            incident_description=description,
            lab_section=lab_section,
            predicted_category=prediction["predicted_category"],
            predicted_scenario_code=prediction["predicted_scenario_code"],
            iso17025_clause=prediction["iso17025_clause"],
            clause_title=prediction["clause_title"],
            predicted_severity=prediction["predicted_severity"],
            classification_confidence=prediction["classification_confidence"],
            classification_explanation=prediction["classification_explanation"],
            final_category=prediction["predicted_category"],
            final_severity=prediction["predicted_severity"],
            is_ai_generated=True,
            created_by=request.user,
        )

        payload = CAPAAnalysisDraftSerializer(draft).data
        payload["top_reference_cases"] = prediction["top_reference_cases"]  #type:ignore
        return Response(payload, status=status.HTTP_201_CREATED)


class CAPADraftDetailView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    required_permission_module = "ai_capaanalysisdraft"
    required_permission_action = "view"

    def get(self, request, analysis_id):
        draft = get_object_or_404(CAPAAnalysisDraft, id=analysis_id)
        return Response(CAPAAnalysisDraftSerializer(draft).data, status=status.HTTP_200_OK)


class CAPAFiveWhysWorkflowView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    required_permission_module = "ai_capaanalysisdraft"
    required_permission_action = "view"

    def get(self, request, analysis_id):
        draft = get_object_or_404(CAPAAnalysisDraft, id=analysis_id)
        workflow_payload = initialize_five_whys_workflow(draft)
        return Response(workflow_payload, status=status.HTTP_200_OK)


class CAPAFiveWhysGenerateView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    parser_classes = [JSONParser]
    required_permission_module = "ai_capaanalysisdraft"
    required_permission_action = "update"

    def post(self, request, analysis_id):
        draft = get_object_or_404(CAPAAnalysisDraft, id=analysis_id)
        result = generate_five_whys_draft(draft)
        return Response(result, status=status.HTTP_200_OK)

    def patch(self, request, analysis_id):
        draft = get_object_or_404(CAPAAnalysisDraft, id=analysis_id)
        updated_steps = request.data.get("five_whys_chain")
        if not isinstance(updated_steps, list) or len(updated_steps) != 5:
            return Response(
                {"detail": "Provide 'five_whys_chain' as a list of exactly 5 step objects."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        existing_by_step = {
            item.get("step"): item.get("cause", "") for item in (draft.five_whys_chain or [])
        }
        normalized_chain = []
        for idx, item in enumerate(updated_steps, start=1):
            new_cause = (item.get("cause") or "").strip()
            was_edited = new_cause != existing_by_step.get(idx, "")
            normalized_chain.append({
                "step": idx,
                "why_question": item.get("why_question") or f"Why #{idx}",
                "cause": new_cause,
                "is_ai_generated": item.get("is_ai_generated", True),
                "is_edited_by_user": bool(item.get("is_edited_by_user") or was_edited),
            })

        draft.five_whys_chain = normalized_chain
        draft.five_whys_workflow_state = "reviewed"
        draft.save(update_fields=["five_whys_chain", "five_whys_workflow_state", "updated_at"])

        return Response(
            {
                "analysis_id": str(draft.id),
                "workflow_state": draft.five_whys_workflow_state,
                "root_cause_summary": normalized_chain[-1]["cause"],
                "five_whys_chain": normalized_chain,
            },
            status=status.HTTP_200_OK,
        )


class CAPAFishboneGenerateView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    parser_classes = [JSONParser]
    required_permission_module = "ai_capaanalysisdraft"
    required_permission_action = "update"

    def post(self, request, analysis_id):
        draft = get_object_or_404(CAPAAnalysisDraft, id=analysis_id)
        result = generate_fishbone_6m(draft)
        return Response(result, status=status.HTTP_200_OK)


class CAPAFishboneReviewView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    parser_classes = [JSONParser]
    required_permission_module = "ai_capaanalysisdraft"
    required_permission_action = "update"

    def patch(self, request, analysis_id):
        draft = get_object_or_404(CAPAAnalysisDraft, id=analysis_id)
        try:
            updated_draft = apply_fishbone_review(draft, request.data)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(CAPAAnalysisDraftSerializer(updated_draft).data, status=status.HTTP_200_OK)


class CAPASuggestionsView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    parser_classes = [JSONParser]
    required_permission_module = "ai_capaanalysisdraft"
    required_permission_action = "update"

    def post(self, request, analysis_id):
        draft = get_object_or_404(CAPAAnalysisDraft, id=analysis_id)
        suggestions = generate_advisory_suggestions(draft)
        return Response(
            {
                "analysis_id": str(draft.id),
                "approval_status": draft.approval_status,
                "fishbone_suggestions": suggestions,
            },
            status=status.HTTP_200_OK,
        )

    def patch(self, request, analysis_id):
        draft = get_object_or_404(CAPAAnalysisDraft, id=analysis_id)
        if draft.approval_status == "approved":
            return Response(
                {"detail": "Cannot modify suggestions on an already approved CAPA draft."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        suggestions = draft.fishbone_suggestions or generate_advisory_suggestions(draft)
        incoming_plan = request.data.get("capa_action_plan")
        if isinstance(incoming_plan, dict):
            plan = suggestions.get("capa_action_plan", {})
            for key in ("immediate_correction", "corrective_action", "preventive_action", "effectiveness_check"):
                if key in incoming_plan and incoming_plan[key] is not None:
                    plan[key] = str(incoming_plan[key]).strip()
            plan["is_edited_by_user"] = True
            suggestions["capa_action_plan"] = plan

        if "recommended_owner_role" in request.data and request.data["recommended_owner_role"]:
            suggestions["recommended_owner_role"] = str(request.data["recommended_owner_role"]).strip()

        draft.fishbone_suggestions = suggestions
        draft.save(update_fields=["fishbone_suggestions", "updated_at"])
        return Response(
            {
                "analysis_id": str(draft.id),
                "approval_status": draft.approval_status,
                "fishbone_suggestions": draft.fishbone_suggestions,
            },
            status=status.HTTP_200_OK,
        )


class CAPADraftApproveView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    parser_classes = [JSONParser]
    required_permission_module = "ai_capaanalysisdraft"
    required_permission_action = "update"

    def post(self, request, analysis_id):
        draft = get_object_or_404(CAPAAnalysisDraft, id=analysis_id)
        reviewer_notes = request.data.get("reviewer_notes", "")
        try:
            approved_draft = approve_capa_draft(
                draft=draft,
                user=request.user,
                reviewer_notes=reviewer_notes,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(CAPAAnalysisDraftSerializer(approved_draft).data, status=status.HTTP_200_OK)
    
    
    
    
class CertificateDetailView(APIView):
    permission_classes = [IsAuthenticated, HasModulePermission]
    required_permission_module = "ai_certificatedocument"
    required_permission_action = "view"

    def get(self, request, document_id):
        doc = get_object_or_404(
            CertificateDocument.objects.select_related("ocr_draft"),
            id=document_id,
            is_deleted=False,
        )
        return Response(
            CertificateDocumentSerializer(doc, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )


class CertificateOCRReviewView(APIView):
    """S1-12: Human-in-the-loop review and correction of extracted OCR fields."""

    permission_classes = [IsAuthenticated, HasModulePermission]
    parser_classes = [JSONParser]
    required_permission_module = "ai_certificatedocument"
    required_permission_action = "update"

    def patch(self, request, document_id):
        doc = get_object_or_404(CertificateDocument, id=document_id, is_deleted=False)
        corrected_fields = request.data.get("extracted_fields")
        reviewer_notes = request.data.get("reviewer_notes")
        dismissed_warnings = request.data.get("dismissed_warnings")

        try:
            updated_doc = review_ocr_extraction_draft(
                doc=doc,
                user=request.user,
                corrected_fields=corrected_fields,
                reviewer_notes=reviewer_notes,
                dismissed_warnings=dismissed_warnings,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            CertificateDocumentSerializer(updated_doc, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )


class CertificateOCRApproveView(APIView):
    """S1-13: Approve verified OCR draft and commit data into piLIMS records."""

    permission_classes = [IsAuthenticated, HasModulePermission]
    parser_classes = [JSONParser]
    required_permission_module = "ai_certificatedocument"
    required_permission_action = "update"

    def post(self, request, document_id):
        doc = get_object_or_404(CertificateDocument, id=document_id, is_deleted=False)
        try:
            approved_doc = approve_and_commit_ocr_draft(
                doc=doc,
                user=request.user,
                instrument_id=request.data.get("instrument_id"),
                inspection_id=request.data.get("inspection_id"),
                reviewer_notes=request.data.get("reviewer_notes", ""),
                acknowledge_warnings=bool(request.data.get("acknowledge_warnings", False)),
            )
        except ObjectDoesNotExist as exc:
            return Response(
                {"detail": f"Linked LIMS record not found: {str(exc)}"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            CertificateDocumentSerializer(approved_doc, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )


SOP_ADVISORY_NOTICE = (
    "Advisory AI guidance generated from indexed effective SOPs. "
    "Always verify procedures against the official controlled document before execution."
)


class SOPChatView(APIView):
    """A1-01 (S2-03, S2-04, S2-05, S2-06): Authenticated SOP Q&A endpoint with citations."""

    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]

    def post(self, request):
        serializer = SOPChatQuestionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        question = serializer.validated_data["question"] #type:ignore
        session_id = serializer.validated_data.get("session_id")  #type:ignore
        top_k = serializer.validated_data["top_k"]  #type:ignore
        include_obsolete = serializer.validated_data.get("include_obsolete", False)  #type:ignore
        active_role_id = request.headers.get("X-ROLE-ID")

        if session_id:
            session = get_object_or_404(SOPChatSession, id=session_id, user=request.user)
        else:
            short_title = question[:72].rstrip() + ("..." if len(question) > 72 else "")  #type:ignore
            session = SOPChatSession.objects.create(user=request.user, title=short_title)

        history = list(
            session.messages.order_by("-created_at").values("role", "content")[:4]  #type:ignore
        )
        history.reverse()

        user_message = SOPChatMessage.objects.create(
            session=session,
            role="user",
            content=question,
        )

        retrieved_chunks = retrieve_relevant_sop_chunks(
            question=question,  #type:ignore
            user=request.user,
            active_role_id=active_role_id,
            include_obsolete=include_obsolete,
            top_k=top_k,  #type:ignore
        )
        generated = generate_sop_answer(
            question=question,  #type:ignore
            retrieved_chunks=retrieved_chunks,
            history=history,
        )

        assistant_message = SOPChatMessage.objects.create(
            session=session,
            role="assistant",
            content=generated["answer"],
            citations=generated["citations"],
            has_sufficient_evidence=generated["has_sufficient_evidence"],
            generation_mode=generated["generation_mode"],
            model_used=generated["model_used"],
            latency_ms=generated["latency_ms"],
            retrieved_chunk_ids=generated["retrieved_chunk_ids"],
            metadata={
                "provider": generated["provider"],
                "llm_notice": generated["llm_notice"],
                "needs_clarification": generated["needs_clarification"],
                "clarification_options": generated["clarification_options"],
                "evidence_assessment": generated["evidence_assessment"],
            },
        )
        session.save(update_fields=["updated_at"])

        return Response(
            {
                "session_id": str(session.id),
                "session_title": session.title,
                "user_message": SOPChatMessageSerializer(user_message).data,
                "assistant_message": SOPChatMessageSerializer(assistant_message).data,
                "citations": generated["citations"],
                "has_sufficient_evidence": generated["has_sufficient_evidence"],
                "needs_clarification": generated["needs_clarification"],
                "clarification_options": generated["clarification_options"],
                "evidence_assessment": generated["evidence_assessment"],
                "generation_mode": generated["generation_mode"],
                "model_used": generated["model_used"],
                "provider": generated["provider"],
                "llm_notice": generated["llm_notice"],
                "advisory_notice": SOP_ADVISORY_NOTICE,
            },
            status=status.HTTP_201_CREATED,
        )


class SOPChatSessionListView(APIView):
    """List chat sessions belonging to the authenticated user."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        sessions = (
            SOPChatSession.objects.filter(user=request.user)
            .annotate(message_count=Count("messages"))
            .order_by("-updated_at")[:30]
        )
        return Response(SOPChatSessionSerializer(sessions, many=True).data, status=status.HTTP_200_OK)


class SOPChatSessionDetailView(APIView):
    """Retrieve or delete a single SOP chat session owned by the authenticated user."""

    permission_classes = [IsAuthenticated]

    def get(self, request, session_id):
        session = get_object_or_404(SOPChatSession, id=session_id, user=request.user)
        messages = session.messages.order_by("created_at")  #type:ignore
        return Response(
            {
                "id": str(session.id),
                "title": session.title,
                "messages": SOPChatMessageSerializer(messages, many=True).data,
            },
            status=status.HTTP_200_OK,
        )

    def delete(self, request, session_id):
        session = get_object_or_404(SOPChatSession, id=session_id, user=request.user)
        session.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def _user_can_manage_sop_index(user) -> bool:
    """Checks whether user is allowed to register, update, withdraw, or reindex SOPs."""
    if not user or not user.is_authenticated:
        return False
    if getattr(user, "is_superuser", False) or getattr(user, "is_staff", False):
        return True
    role_val = str(getattr(user, "role", "") or "").lower()
    allowed_role_keywords = ("admin", "quality", "document", "manager", "engineer")
    if any(kw in role_val for kw in allowed_role_keywords):
        return True
    return user.roles.filter(
        name__iregex=r"(admin|quality|document|manager|engineer)"
    ).exists()


class SOPDocumentListView(APIView):
    """
    GET: List indexed effective SOP documents (all authenticated users).
    POST: Register/upload a controlled SOP document and sync it with the vector store (managers/admins).
    """

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request):
        active_role_id = request.headers.get("X-ROLE-ID")
        include_all = request.query_params.get("include_all") in ("1", "true", "yes")
        include_obsolete = request.query_params.get("include_obsolete") in ("1", "true", "yes")
        can_manage = _user_can_manage_sop_index(request.user)
        allow_obsolete = bool(
            (include_all and can_manage)
            or (include_obsolete and can_user_access_obsolete_sops(request.user, active_role_id=active_role_id))
        )

        qs = SOPDocument.objects.filter(is_deleted=False)
        if not (include_all and can_manage):
            allowed_statuses = ["effective", "superseded", "withdrawn"] if allow_obsolete else ["effective"]
            qs = qs.filter(status__in=allowed_statuses)

        docs = list(
            qs.annotate(
                chunk_count=Count("chunks", distinct=True),
                vector_count=Count("vector_records", distinct=True),
            )
            .prefetch_related("vector_records", "allowed_roles")
            .order_by("document_code", "-version")
        )
        if not (include_all and can_manage):
            docs = [
                doc
                for doc in docs
                if can_user_access_sop(
                    request.user,
                    doc,
                    active_role_id=active_role_id,
                    allow_obsolete=allow_obsolete,
                )
            ]
        return Response(SOPDocumentListSerializer(docs, many=True).data, status=status.HTTP_200_OK)

    def post(self, request):
        if not _user_can_manage_sop_index(request.user):
            return Response(
                {"detail": "Only administrators, quality managers, or document controllers can manage SOP documents."},
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = SOPDocumentWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        uploaded_file = serializer.validated_data.get("file") #type:ignore
        extra_kwargs = {"created_by": request.user}
        if uploaded_file:
            extra_kwargs["sha256_checksum"] = compute_file_sha256(uploaded_file)
        if serializer.validated_data.get("status") == "effective": #type:ignore
            extra_kwargs["approved_by"] = request.user
            extra_kwargs["approved_at"] = timezone.now()

        doc = serializer.save(**extra_kwargs)
        # Signal auto-indexes/excludes; call explicitly to guarantee fresh status/counts
        index_sop_document(doc, user=request.user, reason="Registered via SOP Index API") #type:ignore
        doc.refresh_from_db() #type:ignore
        return Response(SOPDocumentDetailSerializer(doc).data, status=status.HTTP_201_CREATED)


class SOPDocumentDetailView(APIView):
    """
    GET: Retrieve metadata and indexed sections of an effective SOP document.
    PATCH: Update metadata/content/version/status and automatically reindex or exclude vectors.
    DELETE: Soft-delete SOP and purge its vectors from the vector store.
    """

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request, document_id):
        active_role_id = request.headers.get("X-ROLE-ID")
        doc = get_object_or_404(
            SOPDocument.objects.prefetch_related("chunks__vector_record", "vector_records", "allowed_roles"),
            id=document_id,
            is_deleted=False,
        )
        if doc.status == "draft" and not _user_can_manage_sop_index(request.user):
            return Response({"detail": "No SOPDocument matches the given query."}, status=status.HTTP_404_NOT_FOUND)

        allow_obsolete = doc.status in ("superseded", "withdrawn") and can_user_access_obsolete_sops(
            request.user, active_role_id=active_role_id
        )
        if not can_user_access_sop(
            request.user,
            doc,
            active_role_id=active_role_id,
            allow_obsolete=allow_obsolete,
        ) and not _user_can_manage_sop_index(request.user):
            return Response(
                {"detail": "You do not have permission to view this restricted or obsolete SOP document."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return Response(SOPDocumentDetailSerializer(doc).data, status=status.HTTP_200_OK)

    def patch(self, request, document_id):
        if not _user_can_manage_sop_index(request.user):
            return Response(
                {"detail": "Only administrators, quality managers, or document controllers can modify SOP documents."},
                status=status.HTTP_403_FORBIDDEN,
            )

        doc = get_object_or_404(SOPDocument, id=document_id, is_deleted=False)
        old_status = doc.status
        serializer = SOPDocumentWriteSerializer(doc, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        extra_kwargs = {}
        new_status = serializer.validated_data.get("status", doc.status) #type:ignore
        if new_status == "effective" and old_status != "effective":
            extra_kwargs["approved_by"] = request.user
            extra_kwargs["approved_at"] = timezone.now()
        if new_status == "withdrawn" and old_status != "withdrawn":
            extra_kwargs["withdrawn_at"] = timezone.now()
        uploaded_file = serializer.validated_data.get("file") #type:ignore
        if uploaded_file:
            extra_kwargs["sha256_checksum"] = compute_file_sha256(uploaded_file)

        doc = serializer.save(**extra_kwargs)
        if doc.is_effective_for_indexing(): #type:ignore
            index_sop_document(
                doc, #type:ignore
                user=request.user,
                force=True,
                reason="Updated via SOP Index API",
            )
        else:
            remove_document_from_index(
                doc, #type:ignore
                user=request.user,
                reason=doc.withdrawal_reason or f"Status changed from {old_status} to {doc.status}", #type:ignore
            )
        doc.refresh_from_db() #type:ignore
        return Response(SOPDocumentDetailSerializer(doc).data, status=status.HTTP_200_OK)

    def delete(self, request, document_id):
        if not _user_can_manage_sop_index(request.user):
            return Response(
                {"detail": "Only administrators, quality managers, or document controllers can delete SOP documents."},
                status=status.HTTP_403_FORBIDDEN,
            )

        doc = get_object_or_404(SOPDocument, id=document_id, is_deleted=False)
        doc.is_deleted = True
        doc.save(update_fields=["is_deleted", "updated_at"])
        remove_document_from_index(doc, user=request.user, reason="Soft-deleted via SOP Index API")
        return Response(status=status.HTTP_204_NO_CONTENT)


class SOPDocumentReindexView(APIView):
    """S2-13 / S2-14: Reindex a single SOP document (or purge if non-effective)."""

    permission_classes = [IsAuthenticated]

    def post(self, request, document_id):
        if not _user_can_manage_sop_index(request.user):
            return Response(
                {"detail": "Permission denied: SOP index management role required."},
                status=status.HTTP_403_FORBIDDEN,
            )

        doc = get_object_or_404(SOPDocument, id=document_id)
        if doc.is_effective_for_indexing():
            vector_count = index_sop_document(
                doc,
                user=request.user,
                force=True,
                reason="Manual document reindex requested via API",
            )
            doc.refresh_from_db()
            return Response(
                {
                    "document_id": str(doc.id),
                    "document_code": doc.document_code,
                    "version": doc.version,
                    "index_status": doc.index_status,
                    "vector_count": vector_count,
                },
                status=status.HTTP_200_OK,
            )

        result = remove_document_from_index(
            doc,
            user=request.user,
            reason="Manual purge of non-effective SOP requested via API",
        )
        return Response(result, status=status.HTTP_200_OK)


class SOPIndexStatusView(APIView):
    """A1-02: Vector store status, embedding model info, and recent indexing audit logs."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        active_role_id = request.headers.get("X-ROLE-ID")
        stats = get_vector_store_stats()
        stats["embedding_backend"] = get_embedding_backend_info()
        stats["can_manage_index"] = _user_can_manage_sop_index(request.user)
        stats["access_summary"] = get_user_sop_access_summary(
            request.user, active_role_id=active_role_id
        )
        return Response(stats, status=status.HTTP_200_OK)


class SOPBulkReindexView(APIView):
    """S2-13 / S2-14: Rebuild the entire SOP vector store and purge non-effective documents."""

    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]

    def post(self, request):
        if not _user_can_manage_sop_index(request.user):
            return Response(
                {"detail": "Permission denied: SOP index management role required."},
                status=status.HTTP_403_FORBIDDEN,
            )

        force = bool(request.data.get("force", True))
        document_code = str(request.data.get("document_code", "") or "").strip()
        result = reindex_all_sops(
            user=request.user,
            force=force,
            document_code=document_code,
        )
        return Response(result, status=status.HTTP_200_OK)