from django.urls import path
from ai.views import (
    CAPAClassifyView,
    CertificateOCRExtractView,
    CertificateUploadView,
)
from ai.views import CertificateOCRExtractView, CertificateUploadView

urlpatterns = [
    path("ocr/certificates/", CertificateUploadView.as_view(), name="ai-ocr-certificates"),
    path("ocr/certificates/<uuid:document_id>/extract/", CertificateOCRExtractView.as_view(), name="ai-ocr-extract"),
    path("capa/classify/", CAPAClassifyView.as_view(), name="ai-capa-classify"),
]