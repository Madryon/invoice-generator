"""Offline PDF renderer with Jinja2 template caching, embedded fonts, WeasyPrint/ReportLab fallback, and disk cache."""

from __future__ import annotations

import base64
import html
import io
import logging
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from backend.config import Settings
from backend.schemas.common import CURRENCY_SYMBOLS
from backend.schemas.invoice import InvoiceResponse
from backend.schemas.profile import BusinessProfileResponse
from backend.services.qr import build_invoice_qr_payload, generate_qr_data_uri, generate_qr_png_bytes

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PdfRenderContext:
    invoice_number: str
    status: str
    currency: str
    currency_symbol: str
    issue_date: str
    due_date: str | None
    client_name: str
    client_email: str | None
    client_phone: str | None
    client_tax_id: str | None
    client_address: str | None
    tax_rate: str
    subtotal: str
    discount_amount: str
    tax_amount: str
    total: str
    notes: str | None
    terms: str | None
    items: list[dict[str, Any]]
    business: dict[str, Any]
    qr_payload: str
    qr_data_uri: str
    qr_png_bytes: bytes


class PDFService:
    """
    PDF rendering service initialized once at app startup:
    - Compiles and caches Jinja2 templates.
    - Preloads/embeds local TTF fonts (DejaVuSans) for offline Unicode currency glyphs.
    - Detects WeasyPrint native libs or cleanly falls back to ReportLab.
    - Caches generated PDFs by `(invoice_id, updated_at)`.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.pdf_cache_dir = settings.pdf_cache_dir
        self.pdf_cache_dir.mkdir(parents=True, exist_ok=True)

        self.weasyprint_available = False
        self.active_engine = "reportlab"
        self._weasyprint_mod: Any = None
        self._font_regular_name = "Helvetica"
        self._font_bold_name = "Helvetica-Bold"
        self._font_css = ""

        # Compile Jinja2 environment once
        self._jinja_env = Environment(
            loader=FileSystemLoader(str(settings.templates_dir)),
            autoescape=select_autoescape(["html", "xml"]),
            auto_reload=False,
            cache_size=64,
        )
        self._template = self._jinja_env.get_template("invoice.html")

    def initialize(self) -> None:
        self._preload_fonts()
        self._detect_pdf_engine()

    def _preload_fonts(self) -> None:
        reg_path = self.settings.fonts_dir / "DejaVuSans.ttf"
        bold_path = self.settings.fonts_dir / "DejaVuSans-Bold.ttf"

        if reg_path.exists():
            try:
                pdfmetrics.registerFont(TTFont("DejaVuSans", str(reg_path)))
                self._font_regular_name = "DejaVuSans"
                reg_b64 = base64.b64encode(reg_path.read_bytes()).decode("ascii")
                bold_css = ""
                if bold_path.exists():
                    pdfmetrics.registerFont(TTFont("DejaVuSans-Bold", str(bold_path)))
                    self._font_bold_name = "DejaVuSans-Bold"
                    bold_b64 = base64.b64encode(bold_path.read_bytes()).decode("ascii")
                    bold_css = (
                        "@font-face { font-family: 'InvoiceFont'; font-weight: 700; "
                        f"src: url('data:font/ttf;base64,{bold_b64}') format('truetype'); }}"
                    )
                else:
                    self._font_bold_name = "DejaVuSans"

                self._font_css = (
                    "@font-face { font-family: 'InvoiceFont'; font-weight: 400; "
                    f"src: url('data:font/ttf;base64,{reg_b64}') format('truetype'); }} {bold_css}"
                )
                logger.info("Preloaded embedded PDF fonts from %s", self.settings.fonts_dir)
            except Exception as exc:
                logger.warning("Failed to preload custom TTF fonts (%s); falling back to Helvetica", exc)

    def _detect_pdf_engine(self) -> None:
        mode = self.settings.pdf_engine
        if mode == "reportlab":
            self.weasyprint_available = False
            self.active_engine = "reportlab"
            return

        try:
            import weasyprint  # noqa: PLC0415

            # Smoke test basic HTML class creation to verify native Pango/Cairo libraries
            weasyprint.HTML(string="<html><body>ok</body></html>")
            self._weasyprint_mod = weasyprint
            self.weasyprint_available = True
            self.active_engine = "weasyprint"
            logger.info("PDF engine initialized: weasyprint")
        except Exception as exc:
            self.weasyprint_available = False
            self.active_engine = "reportlab"
            if mode == "weasyprint":
                logger.warning("WeasyPrint requested but unavailable (%s); falling back to reportlab", exc)
            else:
                logger.info("WeasyPrint native libraries unavailable (%s); using ReportLab fallback", exc)

    @staticmethod
    def _build_context(
        invoice: InvoiceResponse, profile: BusinessProfileResponse
    ) -> PdfRenderContext:
        symbol = CURRENCY_SYMBOLS.get(invoice.currency, invoice.currency)
        qr_payload = build_invoice_qr_payload(
            invoice_number=invoice.invoice_number,
            currency=invoice.currency,
            total_str=invoice.total,
            issue_date=invoice.issue_date.isoformat(),
            due_date=invoice.due_date.isoformat() if invoice.due_date else None,
            business_name=profile.business_name,
            upi_id=profile.upi_id,
        )
        qr_png = generate_qr_png_bytes(qr_payload)
        qr_uri = generate_qr_data_uri(qr_payload)

        addr_parts = [
            p
            for p in (
                profile.address_line1,
                profile.address_line2,
                ", ".join(x for x in (profile.city, profile.state, profile.postal_code) if x),
                profile.country,
            )
            if p
        ]

        return PdfRenderContext(
            invoice_number=invoice.invoice_number,
            status=invoice.status.upper(),
            currency=invoice.currency,
            currency_symbol=symbol,
            issue_date=invoice.issue_date.isoformat(),
            due_date=invoice.due_date.isoformat() if invoice.due_date else None,
            client_name=invoice.client_name,
            client_email=invoice.client_email,
            client_phone=invoice.client_phone,
            client_tax_id=invoice.client_tax_id,
            client_address=invoice.client_address,
            tax_rate=invoice.tax_rate,
            subtotal=invoice.subtotal,
            discount_amount=invoice.discount_amount,
            tax_amount=invoice.tax_amount,
            total=invoice.total,
            notes=invoice.notes,
            terms=invoice.terms or profile.terms_and_conditions,
            items=[
                {
                    "position": item.position + 1,
                    "description": item.description,
                    "qty": item.qty,
                    "unit": item.unit or "",
                    "rate": item.rate,
                    "tax_rate": item.tax_rate,
                    "line_subtotal": item.line_subtotal,
                    "line_tax": item.line_tax,
                    "line_total": item.line_total,
                }
                for item in invoice.items
            ],
            business={
                "name": profile.business_name,
                "legal_name": profile.legal_name,
                "tax_id": profile.tax_id,
                "email": profile.email,
                "phone": profile.phone,
                "address": "\n".join(addr_parts),
                "bank_details": profile.bank_details,
            },
            qr_payload=qr_payload,
            qr_data_uri=qr_uri,
            qr_png_bytes=qr_png,
        )

    def _render_bytes(self, ctx: PdfRenderContext) -> bytes:
        if self.active_engine == "weasyprint" and self._weasyprint_mod is not None:
            html_str = self._template.render(ctx=ctx, font_css=self._font_css)
            return self._weasyprint_mod.HTML(string=html_str).write_pdf()
        return self._render_reportlab(ctx)

    def _render_reportlab(self, ctx: PdfRenderContext) -> bytes:
        buf = io.BytesIO()
        doc = SimpleDocTemplate(
            buf,
            pagesize=A4,
            leftMargin=16 * mm,
            rightMargin=16 * mm,
            topMargin=14 * mm,
            bottomMargin=14 * mm,
            title=f"Invoice {ctx.invoice_number}",
        )

        styles = getSampleStyleSheet()
        reg_font = self._font_regular_name
        bold_font = self._font_bold_name

        h1_style = ParagraphStyle(
            "InvH1", parent=styles["Normal"], fontName=bold_font, fontSize=18, leading=22, textColor=colors.HexColor("#0f172a")
        )
        title_right = ParagraphStyle(
            "InvRight", parent=styles["Normal"], fontName=bold_font, fontSize=16, leading=20, alignment=2, textColor=colors.HexColor("#1e293b")
        )
        body_style = ParagraphStyle(
            "InvBody", parent=styles["Normal"], fontName=reg_font, fontSize=9.5, leading=13, textColor=colors.HexColor("#334155")
        )
        bold_style = ParagraphStyle(
            "InvBold", parent=styles["Normal"], fontName=bold_font, fontSize=9.5, leading=13, textColor=colors.HexColor("#0f172a")
        )
        small_style = ParagraphStyle(
            "InvSmall", parent=styles["Normal"], fontName=reg_font, fontSize=8.5, leading=11, textColor=colors.HexColor("#64748b")
        )

        elements: list[Any] = []

        # Header row: Business info + Invoice Meta + QR code
        esc = html.escape
        biz_lines = [f"<b>{esc(ctx.business['name'])}</b>"]
        if ctx.business.get("tax_id"):
            biz_lines.append(f"Tax ID: {esc(ctx.business['tax_id'])}")
        if ctx.business.get("address"):
            biz_lines.extend(esc(ln) for ln in ctx.business["address"].splitlines())
        if ctx.business.get("email") or ctx.business.get("phone"):
            contact = " | ".join(
                esc(x) for x in (ctx.business.get("email"), ctx.business.get("phone")) if x
            )
            biz_lines.append(contact)

        meta_lines = [
            "<b>INVOICE</b>",
            f"No: {esc(ctx.invoice_number)}",
            f"Status: {esc(ctx.status)}",
            f"Issue Date: {esc(ctx.issue_date)}",
        ]
        if ctx.due_date:
            meta_lines.append(f"Due Date: {esc(ctx.due_date)}")

        header_tbl = Table(
            [
                [
                    Paragraph("<br/>".join(biz_lines), body_style),
                    Paragraph("<br/>".join(meta_lines), title_right),
                ]
            ],
            colWidths=[105 * mm, 73 * mm],
        )
        header_tbl.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
                    ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#cbd5e1")),
                ]
            )
        )
        elements.append(header_tbl)
        elements.append(Spacer(1, 6 * mm))

        # Bill To + QR code
        bill_lines = ["<b>Bill To:</b>", esc(ctx.client_name)]
        if ctx.client_tax_id:
            bill_lines.append(f"Tax ID: {esc(ctx.client_tax_id)}")
        if ctx.client_address:
            bill_lines.extend(esc(ln) for ln in ctx.client_address.splitlines())
        if ctx.client_email or ctx.client_phone:
            bill_lines.append(
                " | ".join(esc(x) for x in (ctx.client_email, ctx.client_phone) if x)
            )

        qr_img = RLImage(io.BytesIO(ctx.qr_png_bytes), width=24 * mm, height=24 * mm)
        bill_tbl = Table(
            [[Paragraph("<br/>".join(bill_lines), body_style), qr_img]],
            colWidths=[148 * mm, 30 * mm],
        )
        bill_tbl.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                ]
            )
        )
        elements.append(bill_tbl)
        elements.append(Spacer(1, 6 * mm))

        # Line items table
        sym = esc(ctx.currency_symbol)
        table_data: list[list[Any]] = [
            [
                Paragraph("<b>#</b>", bold_style),
                Paragraph("<b>Description</b>", bold_style),
                Paragraph("<b>Qty</b>", bold_style),
                Paragraph("<b>Rate</b>", bold_style),
                Paragraph("<b>Tax %</b>", bold_style),
                Paragraph("<b>Amount</b>", bold_style),
            ]
        ]
        for row in ctx.items:
            qty_label = f"{row['qty']} {row['unit']}".strip()
            table_data.append(
                [
                    Paragraph(str(row["position"]), body_style),
                    Paragraph(esc(row["description"]), body_style),
                    Paragraph(esc(qty_label), body_style),
                    Paragraph(f"{sym}{esc(row['rate'])}", body_style),
                    Paragraph(f"{esc(row['tax_rate'])}%", body_style),
                    Paragraph(f"{sym}{esc(row['line_total'])}", body_style),
                ]
            )

        items_tbl = Table(
            table_data,
            colWidths=[10 * mm, 76 * mm, 22 * mm, 24 * mm, 18 * mm, 28 * mm],
            repeatRows=1,
        )
        tbl_cmds = [
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]
        for r_idx in range(2, len(table_data), 2):
            tbl_cmds.append(("BACKGROUND", (0, r_idx), (-1, r_idx), colors.HexColor("#f8fafc")))
        items_tbl.setStyle(TableStyle(tbl_cmds))
        elements.append(items_tbl)
        elements.append(Spacer(1, 6 * mm))

        # Totals block
        totals_rows = [
            ["Subtotal:", f"{sym}{ctx.subtotal}"],
            ["Discount:", f"-{sym}{ctx.discount_amount}"],
            ["Tax:", f"{sym}{ctx.tax_amount}"],
            ["Total (" + ctx.currency + "):", f"{sym}{ctx.total}"],
        ]
        totals_tbl = Table(
            [[Paragraph(k, bold_style if idx == 3 else body_style), Paragraph(v, bold_style if idx == 3 else body_style)] for idx, (k, v) in enumerate(totals_rows)],
            colWidths=[42 * mm, 36 * mm],
            hAlign="RIGHT",
        )
        totals_tbl.setStyle(
            TableStyle(
                [
                    ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                    ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#0f172a")),
                    ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f8fafc")),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        elements.append(totals_tbl)

        if ctx.notes or ctx.terms or ctx.business.get("bank_details"):
            elements.append(Spacer(1, 8 * mm))
            if ctx.business.get("bank_details"):
                elements.append(Paragraph(f"<b>Bank Details:</b> {esc(ctx.business['bank_details'])}", small_style))
                elements.append(Spacer(1, 2 * mm))
            if ctx.notes:
                elements.append(Paragraph(f"<b>Notes:</b> {esc(ctx.notes)}", small_style))
                elements.append(Spacer(1, 2 * mm))
            if ctx.terms:
                elements.append(Paragraph(f"<b>Terms:</b> {esc(ctx.terms)}", small_style))

        _ = h1_style
        doc.build(elements)
        return buf.getvalue()

    @staticmethod
    def _cache_filename(invoice_id: int, updated_at_iso: str, ext: str = "pdf") -> str:
        safe_stamp = re.sub(r"[^A-Za-z0-9_-]", "", updated_at_iso)
        return f"invoice_{invoice_id}_{safe_stamp}.{ext}"

    def invalidate_invoice_pdf(self, invoice_id: int) -> None:
        """Delete all cached PDF and PNG files belonging to `invoice_id`."""
        prefix = f"invoice_{invoice_id}_"
        for ext in ("pdf", "png"):
            for p in self.pdf_cache_dir.glob(f"{prefix}*.{ext}"):
                try:
                    p.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("Could not delete cached artifact %s: %s", p, exc)

    @staticmethod
    def render_pdf_bytes_to_png_bytes(pdf_bytes: bytes, dpi: int = 200) -> bytes:
        """Render a PDF buffer into a crisp PNG photo using PyMuPDF (stitches pages vertically)."""
        import pymupdf  # noqa: PLC0415

        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            if len(doc) == 0:
                raise ValueError("Rendered PDF contains no pages")
            if len(doc) == 1:
                pix = doc[0].get_pixmap(dpi=dpi, alpha=False)
                return pix.tobytes("png")

            page_images: list[PILImage.Image] = []
            for page in doc:
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                img = PILImage.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                page_images.append(img)

            gap = 16
            max_w = max(im.width for im in page_images)
            total_h = sum(im.height for im in page_images) + gap * (len(page_images) - 1)
            canvas = PILImage.new("RGB", (max_w, total_h), color=(248, 246, 240))
            y_cursor = 0
            for im in page_images:
                canvas.paste(im, (0, y_cursor))
                y_cursor += im.height + gap

            out = io.BytesIO()
            canvas.save(out, format="PNG")
            return out.getvalue()

    def get_or_render_invoice_pdf(
        self,
        invoice: InvoiceResponse,
        profile: BusinessProfileResponse,
    ) -> tuple[Path, bool]:
        """
        Return cached PDF path for `(invoice.id, invoice.updated_at)` or render and store atomically.
        Must be executed in a worker thread when cache miss occurs.
        """
        cache_file = self.pdf_cache_dir / self._cache_filename(
            invoice.id, invoice.updated_at.isoformat(), "pdf"
        )
        if cache_file.exists() and cache_file.stat().st_size > 0:
            return cache_file, True

        # Clean stale versions before writing new one
        self.invalidate_invoice_pdf(invoice.id)

        ctx = self._build_context(invoice, profile)
        pdf_bytes = self._render_bytes(ctx)

        tmp_file = self.pdf_cache_dir / f".tmp_{uuid.uuid4().hex}.pdf"
        tmp_file.write_bytes(pdf_bytes)
        os.replace(tmp_file, cache_file)
        return cache_file, False

    def get_or_render_invoice_png(
        self,
        invoice: InvoiceResponse,
        profile: BusinessProfileResponse,
        dpi: int = 200,
    ) -> tuple[Path, bool]:
        """Return cached PNG photo path for `(invoice.id, invoice.updated_at)` or render from PDF."""
        png_cache = self.pdf_cache_dir / self._cache_filename(
            invoice.id, invoice.updated_at.isoformat(), "png"
        )
        if png_cache.exists() and png_cache.stat().st_size > 0:
            return png_cache, True

        pdf_path, _ = self.get_or_render_invoice_pdf(invoice, profile)
        png_bytes = self.render_pdf_bytes_to_png_bytes(pdf_path.read_bytes(), dpi=dpi)

        tmp_file = self.pdf_cache_dir / f".tmp_{uuid.uuid4().hex}.png"
        tmp_file.write_bytes(png_bytes)
        os.replace(tmp_file, png_cache)
        return png_cache, False

    def generate_preview_pdf(
        self,
        invoice: InvoiceResponse,
        profile: BusinessProfileResponse,
    ) -> Path:
        """Render an ad-hoc preview PDF to a temporary file inside `pdf_cache_dir`."""
        ctx = self._build_context(invoice, profile)
        pdf_bytes = self._render_bytes(ctx)
        preview_file = self.pdf_cache_dir / f"preview_{uuid.uuid4().hex}.pdf"
        preview_file.write_bytes(pdf_bytes)
        return preview_file

    def generate_preview_png(
        self,
        invoice: InvoiceResponse,
        profile: BusinessProfileResponse,
        dpi: int = 200,
    ) -> Path:
        """Render an ad-hoc preview PNG photo to a temporary file inside `pdf_cache_dir`."""
        ctx = self._build_context(invoice, profile)
        pdf_bytes = self._render_bytes(ctx)
        png_bytes = self.render_pdf_bytes_to_png_bytes(pdf_bytes, dpi=dpi)
        preview_file = self.pdf_cache_dir / f"preview_{uuid.uuid4().hex}.png"
        preview_file.write_bytes(png_bytes)
        return preview_file
