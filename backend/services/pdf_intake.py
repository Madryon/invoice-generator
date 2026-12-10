"""Offline PDF document extraction using PyMuPDF digital text + EasyOCR fallback for scanned PDFs."""

from __future__ import annotations

from typing import Callable

import pymupdf
import numpy as np

from backend.services.image_pipeline import preprocess_for_ocr
from backend.services.ocr import OCRService, RawOcrDetection


def extract_boxes_from_pdf(
    pdf_bytes: bytes,
    *,
    ocr_service: OCRService,
    max_dim: int = 1600,
    max_pages: int = 10,
    dpi: int = 180,
) -> tuple[list[RawOcrDetection], str, int, int]:
    """
    Extract bounding-boxed detections from a PDF document:
    - Uses embedded PDF word coordinates when text layer exists.
    - Falls back to rendering scanned pages at `dpi` and running offline OCR.
    Returns `(detections, engine_label, width, height)`.
    """
    all_detections: list[RawOcrDetection] = []
    used_digital = False
    used_ocr = False
    y_offset = 0.0
    doc_width = 595
    doc_height = 842

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        pages_to_scan = min(len(doc), max_pages)
        for page_idx in range(pages_to_scan):
            page = doc[page_idx]
            rect = page.rect
            page_w = max(1.0, float(rect.width))
            page_h = max(1.0, float(rect.height))
            if page_idx == 0:
                doc_width = int(round(page_w))
                doc_height = int(round(page_h))

            words = page.get_text("words")
            if words and len(words) >= 4:
                used_digital = True
                for w in words:
                    x0, y0, x1, y1, word_text = float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4]).strip()
                    if not word_text:
                        continue
                    all_detections.append(
                        RawOcrDetection(
                            bbox=[
                                [x0, y0 + y_offset],
                                [x1, y0 + y_offset],
                                [x1, y1 + y_offset],
                                [x0, y1 + y_offset],
                            ],
                            text=word_text,
                            confidence=0.99,
                        )
                    )
                y_offset += page_h + 24.0
            else:
                used_ocr = True
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                png_bytes = pix.tobytes("png")
                preprocessed, _ = preprocess_for_ocr(png_bytes, max_dim=max_dim)
                page_dets = ocr_service.extract_boxes(preprocessed)
                img_h = float(preprocessed.shape[0]) if preprocessed.ndim >= 2 else float(pix.height)
                for det in page_dets:
                    shifted_bbox = [[pt[0], pt[1] + y_offset] for pt in det.bbox]
                    all_detections.append(
                        RawOcrDetection(
                            bbox=shifted_bbox,
                            text=det.text,
                            confidence=det.confidence,
                        )
                    )
                y_offset += img_h + 24.0

    if used_digital and used_ocr:
        engine_label = f"pymupdf+{ocr_service.engine_name}"
    elif used_digital:
        engine_label = "pymupdf_text"
    else:
        engine_label = f"pymupdf+{ocr_service.engine_name}"

    return all_detections, engine_label, doc_width, doc_height
