import os
import tempfile
import cv2
import numpy as np
from pypdf import PdfReader
from rapidocr_onnxruntime import RapidOCR

_OCR_ENGINE = None


def get_ocr_engine() -> RapidOCR:
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def deskew_grayscale(gray: np.ndarray) -> np.ndarray:
    """Straighten slightly tilted scanned certificate text if needed."""
    inverted = cv2.bitwise_not(gray)
    coords = np.column_stack(np.where(inverted > 0))
    if coords.size == 0:
        return gray
    angle = cv2.minAreaRect(coords)[-1]
    if angle < -45:
        angle = -(90 + angle)
    else:
        angle = -angle
    if abs(angle) < 0.25 or abs(angle) > 15.0:
        return gray
    h, w = gray.shape[:2]
    center = (w // 2, h // 2)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    return cv2.warpAffine(
        gray,
        matrix,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )


def preprocess_image(image_path: str) -> np.ndarray:
    img = cv2.imread(image_path)
    if img is None:
        raise ValueError(f"Could not decode image at path: {image_path}")

    # Upscale low-resolution scans so small certificate labels/numbers remain legible
    h, w = img.shape[:2]
    if max(h, w) < 1200:
        scale = 1200.0 / float(max(h, w))
        img = cv2.resize(
            img,
            (int(w * scale), int(h * scale)),
            interpolation=cv2.INTER_CUBIC,
        )

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = deskew_grayscale(gray)
    denoised = cv2.fastNlMeansDenoising(gray, h=10)
    _, binary = cv2.threshold(denoised, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return cv2.cvtColor(binary, cv2.COLOR_GRAY2BGR)


def _render_pdf_pages_to_images(pdf_path: str) -> list[str]:
    """Render PDF pages to temporary PNGs if pypdfium2 or fitz is installed."""
    temp_paths = []
    try:
        import pypdfium2 as pdfium  # type: ignore

        pdf = pdfium.PdfDocument(pdf_path)
        for index in range(len(pdf)):
            page = pdf[index]
            bitmap = page.render(scale=2.0)
            pil_image = bitmap.to_pil()
            tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
            pil_image.save(tmp.name, format="PNG")
            tmp.close()
            temp_paths.append(tmp.name)
    except Exception:
        pass
    return temp_paths


def _run_ocr_on_image_path(image_path: str, page_num: int = 1) -> list[dict]:
    engine = get_ocr_engine()
    processed_img = preprocess_image(image_path)
    result, _ = engine(processed_img)
    page_blocks = []
    for item in result or []:
        text = str(item[1]).strip()
        conf = round(float(item[2]), 4)
        if text:
            page_blocks.append({
                "text": text,
                "confidence": conf,
                "page": page_num,
            })
    return page_blocks


def detect_and_recognize_text(file_path: str, extension: str) -> dict:
    blocks = []
    engine_name = "RapidOCR-PP-OCRv4"
    ext = (extension or os.path.splitext(file_path)[1]).lower()

    # 1. Digital PDF text extraction first
    if ext == ".pdf":
        reader = PdfReader(file_path)
        for page_num, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            for line in text.splitlines():
                if line.strip():
                    blocks.append({
                        "text": line.strip(),
                        "confidence": 0.98,
                        "page": page_num,
                    })
        if blocks:
            engine_name = "PyPDF-TextLayer"
        else:
            # Scanned PDF fallback: render pages and run preprocessed OCR
            rendered_pages = _render_pdf_pages_to_images(file_path)
            try:
                for idx, page_img_path in enumerate(rendered_pages, start=1):
                    blocks.extend(_run_ocr_on_image_path(page_img_path, page_num=idx))
                if blocks:
                    engine_name = "PDFium+RapidOCR-PP-OCRv4"
            finally:
                for p in rendered_pages:
                    if os.path.exists(p):
                        os.remove(p)

    # 2. Image / Scanned document OCR via preprocessing + RapidOCR
    if not blocks and ext != ".pdf":
        blocks = _run_ocr_on_image_path(file_path, page_num=1)

    full_text = "\n".join(b["text"] for b in blocks)
    overall_conf = (
        round(sum(b["confidence"] for b in blocks) / len(blocks), 4)
        if blocks
        else 0.0
    )

    return {
        "engine_used": engine_name,
        "raw_ocr_blocks": blocks,
        "full_extracted_text": full_text,
        "overall_confidence": overall_conf,
    }