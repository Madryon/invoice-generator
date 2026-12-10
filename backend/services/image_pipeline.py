"""OpenCV preprocessing pipeline for OCR (downscaling and grayscale normalization)."""

from __future__ import annotations

import logging

import cv2
import numpy as np

logger = logging.getLogger(__name__)


def configure_opencv_threads(num_threads: int) -> None:
    """Cap OpenCV internal thread pool to prevent oversubscription under concurrency."""
    try:
        cv2.setNumThreads(max(0, int(num_threads)))
    except Exception as exc:
        logger.warning("Failed to set OpenCV threads=%s: %s", num_threads, exc)


def preprocess_for_ocr(image_bytes: bytes, max_dim: int = 1600) -> tuple[np.ndarray, float]:
    """
    Decode image bytes, downscale long side to `max_dim`, and convert to grayscale
    with light contrast normalization for robust OCR detection.
    Returns `(preprocessed_gray_image, scale_factor)`.
    """
    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Unable to decode image bytes with OpenCV")

    height, width = img.shape[:2]
    long_side = max(height, width)
    scale = 1.0
    if long_side > max_dim and long_side > 0:
        scale = max_dim / float(long_side)
        new_w = max(1, int(round(width * scale)))
        new_h = max(1, int(round(height * scale)))
        img = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_AREA)

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    # Mild local contrast enhancement helps faint thermal receipts without hurting crisp scans
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    enhanced = clahe.apply(gray)
    return enhanced, scale
