"""S2-09: Multi-format text extraction service for controlled SOP documents."""

import hashlib
import os
import re
import zipfile
import xml.etree.ElementTree as ET

from pypdf import PdfReader

SUPPORTED_SOP_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".png", ".jpg", ".jpeg", ".tiff"}
MAX_SOP_FILE_SIZE_BYTES = 15 * 1024 * 1024  # 15 MB

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def compute_text_sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def compute_file_sha256(file_obj) -> str:
    hasher = hashlib.sha256()
    for chunk in file_obj.chunks():
        hasher.update(chunk)
    file_obj.seek(0)
    return hasher.hexdigest()


def validate_sop_file(uploaded_file):
    ext = os.path.splitext(uploaded_file.name)[1].lower()
    if ext not in SUPPORTED_SOP_EXTENSIONS:
        allowed = ", ".join(sorted(SUPPORTED_SOP_EXTENSIONS))
        raise ValueError(f"Unsupported SOP file type '{ext}'. Allowed formats: {allowed}")
    if uploaded_file.size > MAX_SOP_FILE_SIZE_BYTES:
        raise ValueError("SOP file size must not exceed 15 MB.")
    return ext


def _extract_docx_paragraph_text(p_elem) -> str:
    """Extracts paragraph text while preserving Word <w:tab/> and line-break spacing."""
    parts = []
    for elem in p_elem.iter():
        if elem.tag == f"{_W_NS}t" and elem.text:
            parts.append(elem.text)
        elif elem.tag == f"{_W_NS}tab":
            parts.append(" ")
        elif elem.tag in (f"{_W_NS}br", f"{_W_NS}cr"):
            parts.append("\n")
    joined = "".join(parts)
    return re.sub(r"[ \t]+", " ", joined).strip()


def _extract_docx_pages(file_path: str) -> list[tuple[int, str]]:
    """Extracts paragraph and table text from DOCX using stdlib zipfile + XML (no extra deps)."""
    lines = []
    with zipfile.ZipFile(file_path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid DOCX archive: missing word/document.xml")
        xml_bytes = zf.read("word/document.xml")

    root = ET.fromstring(xml_bytes)
    body = root.find(f"{_W_NS}body")
    if body is None:
        return []

    for child in body:
        if child.tag == f"{_W_NS}p":
            text = _extract_docx_paragraph_text(child)
            if text:
                lines.append(text)
        elif child.tag == f"{_W_NS}tbl":
            for row in child.findall(f".//{_W_NS}tr"):
                cells = []
                for cell in row.findall(f"{_W_NS}tc"):
                    cell_text = " ".join(
                        filter(
                            None,
                            (_extract_docx_paragraph_text(p) for p in cell.findall(f"{_W_NS}p")),
                        )
                    ).strip()
                    if cell_text:
                        cells.append(cell_text)
                if cells:
                    lines.append(" | ".join(cells))

    joined = "\n\n".join(lines).strip()
    return [(1, joined)] if joined else []


def _extract_pdf_pages(file_path: str) -> tuple[list[tuple[int, str]], str]:
    reader = PdfReader(file_path)
    pages = []
    for idx, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append((idx, text))
    if pages:
        return pages, "pypdf-text-layer"

    # Fallback to OCR if the PDF appears to be scanned images
    try:
        from ai.services.ocr_engine import detect_and_recognize_text

        ocr_result = detect_and_recognize_text(file_path, ".pdf")
        raw_blocks = ocr_result.get("raw_ocr_blocks") or []
        by_page: dict[int, list[str]] = {}
        for block in raw_blocks:
            text = (block.get("text") or "").strip()
            if not text:
                continue
            page_num = int(block.get("page") or 1)
            by_page.setdefault(page_num, []).append(text)
        ocr_pages = [(p, "\n".join(lines)) for p, lines in sorted(by_page.items()) if lines]
        if ocr_pages:
            return ocr_pages, f"ocr:{ocr_result.get('engine_used', 'rapidocr')}"
    except Exception:
        pass
    return [], "pypdf-empty"


def _extract_image_pages(file_path: str, ext: str) -> tuple[list[tuple[int, str]], str]:
    from ai.services.ocr_engine import detect_and_recognize_text

    ocr_result = detect_and_recognize_text(file_path, ext)
    full_text = (ocr_result.get("full_extracted_text") or "").strip()
    if not full_text:
        return [], "ocr-empty"
    return [(1, full_text)], f"ocr:{ocr_result.get('engine_used', 'rapidocr')}"


def _extract_text_pages(file_path: str) -> list[tuple[int, str]]:
    try:
        with open(file_path, mode="r", encoding="utf-8") as handle:
            content = handle.read().strip()
    except UnicodeDecodeError:
        with open(file_path, mode="r", encoding="latin-1", errors="replace") as handle:
            content = handle.read().strip()
    return [(1, content)] if content else []


def extract_text_from_sop_file(file_path: str) -> list[tuple[int, str]]:
    """Backward-compatible wrapper returning [(page_number, page_text), ...]."""
    return extract_sop_content(file_path=file_path)["pages"]


def extract_sop_content(file_path: str | None = None, raw_content: str = "") -> dict:
    """
    Extracts normalized text pages and checksum from an SOP file (PDF/DOCX/TXT/MD/image)
    or falls back to `raw_content`.
    """
    pages: list[tuple[int, str]] = []
    method_used = "raw_content"

    if file_path and os.path.exists(file_path):
        ext = os.path.splitext(file_path)[1].lower()
        if ext == ".pdf":
            pages, method_used = _extract_pdf_pages(file_path)
        elif ext == ".docx":
            pages = _extract_docx_pages(file_path)
            method_used = "docx-xml"
        elif ext in {".png", ".jpg", ".jpeg", ".tiff"}:
            pages, method_used = _extract_image_pages(file_path, ext)
        else:
            pages = _extract_text_pages(file_path)
            method_used = f"text-{ext.lstrip('.') or 'plain'}"

    if not pages and (raw_content or "").strip():
        pages = [(1, raw_content.strip())]
        method_used = "raw_content"

    full_text = "\n\n".join(text for _, text in pages).strip()
    return {
        "pages": pages,
        "full_text": full_text,
        "method_used": method_used,
        "page_count": len(pages),
        "char_count": len(full_text),
        "sha256_checksum": compute_text_sha256(full_text) if full_text else "",
    }
