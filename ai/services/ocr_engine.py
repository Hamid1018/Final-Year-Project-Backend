import cv2
from pypdf import PdfReader
from rapidocr_onnxruntime import RapidOCR

_OCR_ENGINE = None


def get_ocr_engine() -> RapidOCR:
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def preprocess_image(image_path: str):
    img = cv2.imread(image_path)
    if img is None:
        raise ValueError(f"Could not decode image at path: {image_path}")
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    denoised = cv2.fastNlMeansDenoising(gray, h=10)
    _, binary = cv2.threshold(denoised, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return cv2.cvtColor(binary, cv2.COLOR_GRAY2BGR)


def detect_and_recognize_text(file_path: str, extension: str) -> dict:
    blocks = []
    engine_name = "PaddleOCR-PP-OCRv4"

    # 1. Digital PDF text extraction
    if extension.lower() == ".pdf":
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

    # 2. Image / Scanned document OCR via PaddleOCR PP-OCRv4 models
    if not blocks:
        engine = get_ocr_engine()
        processed_img = preprocess_image(file_path)
        result, _ = engine(processed_img)
        for item in result or []:
            # RapidOCR item format: [bbox_coords, detected_text, confidence_score]
            text = str(item[1]).strip()
            conf = round(float(item[2]), 4)
            if text:
                blocks.append({
                    "text": text,
                    "confidence": conf,
                    "page": 1,
                })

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