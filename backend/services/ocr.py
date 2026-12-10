"""Offline OCR engine singleton (EasyOCR primary + optional PaddleOCR ONNX speed mode)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from backend.config import Settings
from backend.core.errors import ServiceUnavailableError
from backend.core.security import enforce_offline_env

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RawOcrDetection:
    bbox: list[list[float]]
    text: str
    confidence: float


class OnnxPaddleEngine:
    """
    Lightweight optional ONNX Runtime speed engine for PaddleOCR mobile det+rec models.
    Falls back cleanly if onnxruntime or exported model files are absent.
    """

    def __init__(self, model_dir: Path) -> None:
        import onnxruntime as ort  # noqa: PLC0415

        det_path = model_dir / "det.onnx"
        rec_path = model_dir / "rec.onnx"
        dict_path = model_dir / "dict.txt"
        if not (det_path.exists() and rec_path.exists() and dict_path.exists()):
            raise FileNotFoundError(
                f"ONNX PaddleOCR files not found in {model_dir} (need det.onnx, rec.onnx, dict.txt)"
            )

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        providers = ["CPUExecutionProvider"]
        self.det_session = ort.InferenceSession(str(det_path), sess_options=opts, providers=providers)
        self.rec_session = ort.InferenceSession(str(rec_path), sess_options=opts, providers=providers)
        with dict_path.open("r", encoding="utf-8") as fh:
            self.chars = ["blank"] + [line.rstrip("\r\n") for line in fh] + [" "]

    def readtext(self, image: np.ndarray) -> list[RawOcrDetection]:
        import cv2  # noqa: PLC0415

        if image.ndim == 2:
            bgr = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        else:
            bgr = image
        h, w = bgr.shape[:2]
        # Pad dimensions to multiples of 32 for PP-OCR DBNet detector
        pad_h = ((h + 31) // 32) * 32
        pad_w = ((w + 31) // 32) * 32
        padded = np.zeros((pad_h, pad_w, 3), dtype=np.float32)
        padded[:h, :w, :] = bgr.astype(np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        norm = ((padded - mean) / std).transpose(2, 0, 1)[None, ...]

        det_in_name = self.det_session.get_inputs()[0].name
        prob_map = self.det_session.run(None, {det_in_name: norm})[0][0, 0, :h, :w]
        mask = (prob_map > 0.3).astype(np.uint8) * 255
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        detections: list[RawOcrDetection] = []
        rec_in_name = self.rec_session.get_inputs()[0].name
        for cnt in contours:
            x, y, bw, bh = cv2.boundingRect(cnt)
            if bw < 6 or bh < 6:
                continue
            pad_x = min(4, x)
            pad_y = min(2, y)
            crop = bgr[max(0, y - pad_y) : min(h, y + bh + pad_y), max(0, x - pad_x) : min(w, x + bw + pad_x)]
            ch, cw = crop.shape[:2]
            if ch == 0 or cw == 0:
                continue
            target_h = 48
            target_w = max(16, int(round(cw * (target_h / float(ch)))))
            resized = cv2.resize(crop, (target_w, target_h)).astype(np.float32) / 255.0
            rec_in = ((resized - 0.5) / 0.5).transpose(2, 0, 1)[None, ...]
            preds = self.rec_session.run(None, {rec_in_name: rec_in})[0][0]
            indices = preds.argmax(axis=-1)
            probs = preds.max(axis=-1)
            chars: list[str] = []
            confs: list[float] = []
            prev = 0
            for idx, prob in zip(indices, probs):
                idx_int = int(idx)
                if idx_int != 0 and idx_int != prev and idx_int < len(self.chars):
                    chars.append(self.chars[idx_int])
                    confs.append(float(prob))
                prev = idx_int
            text = "".join(chars).strip()
            if text:
                conf = sum(confs) / len(confs) if confs else 0.5
                bbox = [[float(x), float(y)], [float(x + bw), float(y)], [float(x + bw), float(y + bh)], [float(x), float(y + bh)]]
                detections.append(RawOcrDetection(bbox=bbox, text=text, confidence=min(1.0, max(0.0, conf))))
        return detections


class OCRService:
    """Singleton OCR manager initialized once during application lifespan."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.engine_name: str = "none"
        self.model_loaded: bool = False
        self.model_error: str | None = None
        self.onnx_available: bool = False
        self.warmup_ms: float | None = None
        self._reader: Any = None
        self._onnx_engine: OnnxPaddleEngine | None = None

    def initialize(self) -> None:
        """Load OCR model(s) strictly offline from local `./models/` and warm up."""
        enforce_offline_env()
        self.onnx_available = self._check_onnx_installed()

        # Optional speed mode: PaddleOCR ONNX models if enabled and present
        if self.settings.ocr_prefer_onnx and self.onnx_available:
            try:
                self._onnx_engine = OnnxPaddleEngine(self.settings.onnx_model_dir)
                self.engine_name = "paddleocr_onnx"
                self.model_loaded = True
                self.model_error = None
                self._warmup()
                logger.info("Initialized PaddleOCR ONNX engine from %s", self.settings.onnx_model_dir)
                return
            except Exception as exc:
                logger.warning("ONNX speed mode unavailable (%s); falling back to EasyOCR", exc)
                self._onnx_engine = None

        # Primary local engine: EasyOCR with download_enabled=False
        easyocr_dir = self.settings.easyocr_model_dir
        user_net_dir = self.settings.easyocr_user_network_dir
        easyocr_dir.mkdir(parents=True, exist_ok=True)
        user_net_dir.mkdir(parents=True, exist_ok=True)

        try:
            import easyocr  # noqa: PLC0415

            self._reader = easyocr.Reader(
                self.settings.ocr_languages,
                gpu=False,
                model_storage_directory=str(easyocr_dir),
                user_network_directory=str(user_net_dir),
                download_enabled=False,
                verbose=False,
            )
            self.engine_name = "easyocr"
            self.model_loaded = True
            self.model_error = None
            if self.settings.enable_scan_warmup:
                self._warmup()
            logger.info("Initialized EasyOCR singleton offline from %s", easyocr_dir)
        except Exception as exc:
            self._reader = None
            self.engine_name = "none"
            self.model_loaded = False
            self.model_error = f"OCR model not loaded ({exc}). Run `python scripts/download_models.py`."
            logger.warning("%s", self.model_error)

    @staticmethod
    def _check_onnx_installed() -> bool:
        try:
            import onnxruntime  # noqa: F401, PLC0415
            return True
        except ImportError:
            return False

    def _warmup(self) -> None:
        if not self.model_loaded:
            return
        start = time.perf_counter()
        dummy = np.full((64, 160), 255, dtype=np.uint8)
        dummy[20:44, 20:140] = 0
        self.extract_boxes(dummy)
        self.warmup_ms = round((time.perf_counter() - start) * 1000.0, 2)
        logger.info("OCR warmup complete in %.2f ms (engine=%s)", self.warmup_ms, self.engine_name)

    def extract_boxes(self, image: np.ndarray) -> list[RawOcrDetection]:
        """Run synchronous OCR inference on a preprocessed numpy image."""
        if not self.model_loaded:
            raise ServiceUnavailableError(
                self.model_error or "OCR models are not loaded. Run `python scripts/download_models.py`."
            )

        if self._onnx_engine is not None:
            return self._onnx_engine.readtext(image)

        results = self._reader.readtext(image, detail=1, paragraph=False)
        detections: list[RawOcrDetection] = []
        for bbox, text, conf in results:
            cleaned = str(text).strip()
            if not cleaned:
                continue
            norm_bbox = [[float(pt[0]), float(pt[1])] for pt in bbox]
            detections.append(
                RawOcrDetection(
                    bbox=norm_bbox,
                    text=cleaned,
                    confidence=min(1.0, max(0.0, float(conf))),
                )
            )
        return detections
