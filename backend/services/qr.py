"""Offline QR code generator for invoice verification and UPI payment links."""

from __future__ import annotations

import base64
import io
from urllib.parse import urlencode

import qrcode


def build_invoice_qr_payload(
    *,
    invoice_number: str,
    currency: str,
    total_str: str,
    issue_date: str,
    business_name: str,
    due_date: str | None = None,
    upi_id: str | None = None,
) -> str:
    """Build UPI payment URI when INR + UPI ID are set, else offline verification payload."""
    clean_name = " ".join(business_name.split())[:60]
    if currency == "INR" and upi_id and upi_id.strip():
        params = urlencode(
            {
                "pa": upi_id.strip(),
                "pn": clean_name,
                "tn": f"Invoice {invoice_number}",
                "am": total_str,
                "cu": "INR",
            }
        )
        return f"upi://pay?{params}"
    parts = [f"INV:{invoice_number}", f"DATE:{issue_date}"]
    if due_date:
        parts.append(f"DUE:{due_date}")
    parts.append(f"TOTAL:{currency} {total_str}")
    parts.append(f"ISSUER:{clean_name[:50]}")
    return "|".join(parts)


def generate_qr_png_bytes(payload: str, box_size: int = 4, border: int = 2) -> bytes:
    """Render QR code payload to PNG bytes completely in memory."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=border,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def generate_qr_data_uri(payload: str) -> str:
    png_bytes = generate_qr_png_bytes(payload)
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{b64}"
