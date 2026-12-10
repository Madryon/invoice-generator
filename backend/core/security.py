"""Security helpers: offline environment locks, upload sanitization, and path safety."""

from __future__ import annotations

import hashlib
import io
import os
import uuid
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from backend.core.errors import PayloadTooLargeError, ValidationAppError


ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "BMP", "TIFF"}
FORMAT_TO_EXT = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
    "BMP": ".bmp",
    "TIFF": ".tiff",
}


def enforce_offline_env() -> None:
    """Force HuggingFace/Transformers offline mode before any model imports."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["DO_NOT_TRACK"] = "1"


def safe_join(base_dir: Path, filename: str) -> Path:
    """Resolve `filename` inside `base_dir`, preventing path traversal."""
    base_resolved = base_dir.resolve()
    # Reject path separators or parent references explicitly
    clean_name = Path(filename).name
    if clean_name != filename or filename in ("", ".", ".."):
        raise ValidationAppError("Invalid filename")
    target = (base_resolved / clean_name).resolve()
    if target.parent != base_resolved:
        raise ValidationAppError("Invalid path traversal attempt")
    return target


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_and_strip_image(
    raw_bytes: bytes,
    max_upload_bytes: int,
    max_image_pixels: int,
) -> tuple[bytes, str, tuple[int, int]]:
    """
    Validate an uploaded image in memory:
    - enforce byte size limit
    - enforce Pillow decompression-bomb guard
    - verify actual image format (not spoofed extension/MIME)
    - apply EXIF orientation and strip all EXIF/metadata
    Returns `(sanitized_png_or_jpeg_bytes, canonical_ext, (width, height))`.
    """
    if not raw_bytes:
        raise ValidationAppError("Uploaded file is empty")
    if len(raw_bytes) > max_upload_bytes:
        raise PayloadTooLargeError(
            f"File size {len(raw_bytes)} bytes exceeds maximum allowed {max_upload_bytes} bytes"
        )

    previous_max_pixels = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max_image_pixels
    try:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                img.verify()
        except Image.DecompressionBombError as exc:
            raise ValidationAppError("Image dimensions exceed safety limit (decompression bomb check)") from exc
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise ValidationAppError("Uploaded file is not a valid supported image") from exc

        try:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                fmt = (img.format or "").upper()
                if fmt not in ALLOWED_IMAGE_FORMATS:
                    raise ValidationAppError(f"Unsupported image format: {fmt or 'unknown'}")

                # Respect EXIF orientation before stripping EXIF tags
                img = ImageOps.exif_transpose(img)
                width, height = img.size
                if width * height > max_image_pixels:
                    raise ValidationAppError("Image pixel count exceeds maximum allowed")

                # Re-encode without EXIF/ICC/comment metadata into clean RGB/L image
                clean = Image.new(
                    "RGB" if img.mode not in ("RGB", "L") else img.mode,
                    img.size,
                )
                if img.mode == clean.mode:
                    clean.paste(img)
                else:
                    clean.paste(img.convert("RGB"))

                out_buf = io.BytesIO()
                if fmt == "JPEG":
                    clean.save(out_buf, format="JPEG", quality=95)
                    ext = ".jpg"
                else:
                    clean.save(out_buf, format="PNG")
                    ext = ".png"
                return out_buf.getvalue(), ext, (width, height)
        except Image.DecompressionBombError as exc:
            raise ValidationAppError("Image dimensions exceed safety limit") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_max_pixels


def generate_uuid_filename(ext: str) -> str:
    safe_ext = ext if ext.startswith(".") else f".{ext}"
    return f"{uuid.uuid4().hex}{safe_ext.lower()}"


def validate_pdf_upload(
    raw_bytes: bytes,
    max_upload_bytes: int,
    max_pages: int = 20,
) -> tuple[int, int, int]:
    """
    Validate an uploaded PDF safely in memory:
    - enforce byte size limit and `%PDF-` signature
    - parse via PyMuPDF and verify 1..max_pages non-encrypted readable pages
    Returns `(page_count, first_page_width_px, first_page_height_px)`.
    """
    if not raw_bytes:
        raise ValidationAppError("Uploaded PDF is empty")
    if len(raw_bytes) > max_upload_bytes:
        raise PayloadTooLargeError(
            f"File size {len(raw_bytes)} bytes exceeds maximum allowed {max_upload_bytes} bytes"
        )
    if not raw_bytes.lstrip().startswith(b"%PDF-"):
        raise ValidationAppError("Uploaded file is not a valid PDF document")

    import pymupdf  # noqa: PLC0415

    try:
        with pymupdf.open(stream=raw_bytes, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ValidationAppError("Encrypted password-protected PDFs are not supported")
            page_count = len(doc)
            if page_count < 1:
                raise ValidationAppError("Uploaded PDF contains no pages")
            if page_count > max_pages:
                raise ValidationAppError(f"PDF page count {page_count} exceeds limit of {max_pages} pages")
            rect = doc[0].rect
            return page_count, max(1, int(round(rect.width))), max(1, int(round(rect.height)))
    except ValidationAppError:
        raise
    except Exception as exc:
        raise ValidationAppError(f"Invalid or corrupted PDF file: {exc}") from exc
