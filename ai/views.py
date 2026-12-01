import os
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser,JSONParser
from ai.models import CAPAAnalysisDraft, CertificateDocument, OCRExtractionDraft
from ai.serializers import CAPAAnalysisDraftSerializer, CertificateDocumentSerializer
from ai.services.nc_classifier import classify_nonconformity
from app.models import Investigation
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from ai.services.field_parser import extract_structured_fields
from ai.models import CertificateDocument, OCRExtractionDraft
from ai.serializers import CertificateDocumentSerializer
from ai.services.ocr_engine import detect_and_recognize_text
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

        uploaded_file = serializer.validated_data["file"]
        ext = os.path.splitext(uploaded_file.name)[1].lower()
        checksum = CertificateDocument.compute_sha256(uploaded_file)

        doc = serializer.save(
            original_filename=uploaded_file.name,
            file_extension=ext,
            file_size_bytes=uploaded_file.size,
            sha256_checksum=checksum,
            uploaded_by=request.user,
            status="processing",
        )
        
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
    

        try:
            ocr_result = detect_and_recognize_text(doc.file.path, doc.file_extension)
            OCRExtractionDraft.objects.update_or_create(
                document=doc,
                defaults={
                    "engine_used": ocr_result["engine_used"],
                    "raw_ocr_blocks": ocr_result["raw_ocr_blocks"],
                    "full_extracted_text": ocr_result["full_extracted_text"],
                    "overall_confidence": ocr_result["overall_confidence"],
                },
            )
            doc.status = "ready_for_review"
            doc.save(update_fields=["status", "updated_at"])
        except Exception as exc:
            doc.status = "failed"
            doc.save(update_fields=["status", "updated_at"])
            return Response(
                {"detail": f"OCR processing failed: {str(exc)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        doc.refresh_from_db()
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
        
        OCRExtractionDraft.objects.update_or_create(
            document=doc,
            defaults={
                "engine_used": ocr_result["engine_used"],
                "raw_ocr_blocks": ocr_result["raw_ocr_blocks"],
                "full_extracted_text": ocr_result["full_extracted_text"],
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
        payload["top_reference_cases"] = prediction["top_reference_cases"]
        return Response(payload, status=status.HTTP_201_CREATED)