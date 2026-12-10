"""Invoice PDF & PNG photo rendering and FileResponse streaming endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlmodel import Session

from backend.core.errors import ValidationAppError
from backend.core.logging import StageTimer
from backend.db.session import get_session
from backend.repositories import invoice_repo, profile_repo
from backend.schemas.invoice import (
    InvoiceItemResponse,
    InvoicePdfPreviewRequest,
    InvoiceResponse,
)
from backend.services.calc import (
    LineCalculationInput,
    calculate_invoice_totals,
    format_minor,
)
from backend.services.pdf import PDFService

router = APIRouter(prefix="/api/invoices", tags=["pdf"])


def _unlink_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _build_preview_invoice_response(payload: InvoicePdfPreviewRequest) -> InvoiceResponse:
    try:
        computed = calculate_invoice_totals(
            [
                LineCalculationInput(qty=it.qty, rate=it.rate, tax_rate=it.tax_rate)
                for it in payload.items
            ],
            discount_amount=payload.discount_amount,
            invoice_tax_rate=payload.tax_rate,
        )
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc

    now = datetime.now(timezone.utc)
    return InvoiceResponse(
        id=0,
        invoice_number=payload.invoice_number,
        client_id=payload.client_id,
        client_name=payload.client_name,
        client_email=payload.client_email,
        client_phone=payload.client_phone,
        client_tax_id=payload.client_tax_id,
        client_address=payload.client_address,
        status=payload.status,
        currency=payload.currency,
        issue_date=payload.issue_date,
        due_date=payload.due_date,
        tax_rate=f"{payload.tax_rate:.2f}",
        subtotal=format_minor(computed.subtotal_minor),
        subtotal_minor=computed.subtotal_minor,
        discount_amount=format_minor(computed.discount_minor),
        discount_minor=computed.discount_minor,
        tax_amount=format_minor(computed.tax_amount_minor),
        tax_amount_minor=computed.tax_amount_minor,
        total=format_minor(computed.total_minor),
        total_minor=computed.total_minor,
        notes=payload.notes,
        terms=payload.terms,
        source_scan_hash=payload.source_scan_hash,
        items=[
            InvoiceItemResponse(
                id=pos + 1,
                position=pos,
                description=raw_it.description,
                qty=calc_it.qty_str,
                unit=raw_it.unit,
                rate=format_minor(calc_it.rate_minor),
                rate_minor=calc_it.rate_minor,
                tax_rate=calc_it.tax_rate_str,
                line_subtotal=format_minor(calc_it.line_subtotal_minor),
                line_subtotal_minor=calc_it.line_subtotal_minor,
                line_tax=format_minor(calc_it.line_tax_minor),
                line_tax_minor=calc_it.line_tax_minor,
                line_total=format_minor(calc_it.line_total_minor),
                line_total_minor=calc_it.line_total_minor,
                confidence=raw_it.confidence,
                needs_review=raw_it.needs_review,
            )
            for pos, (raw_it, calc_it) in enumerate(zip(payload.items, computed.items))
        ],
        created_at=now,
        updated_at=now,
    )


@router.get("/{invoice_id}/pdf")
async def get_invoice_pdf(
    invoice_id: int,
    request: Request,
    download: bool = Query(default=False),
    session: Session = Depends(get_session),
) -> FileResponse:
    settings = request.app.state.settings
    pdf_service: PDFService = request.app.state.pdf_service

    invoice = invoice_repo.get_invoice(session, invoice_id)
    profile = profile_repo.get_or_create_profile(
        session, default_prefix=settings.default_invoice_prefix
    )

    with StageTimer("pdf_ms"):
        pdf_path, cache_hit = await run_in_threadpool(
            pdf_service.get_or_render_invoice_pdf, invoice, profile
        )

    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=f"{invoice.invoice_number}.pdf",
        content_disposition_type="attachment" if download else "inline",
        headers={"X-PDF-Cache": "hit" if cache_hit else "miss"},
    )


@router.get("/{invoice_id}/png")
async def get_invoice_png(
    invoice_id: int,
    request: Request,
    dpi: int = Query(default=200, ge=72, le=300),
    download: bool = Query(default=False),
    session: Session = Depends(get_session),
) -> FileResponse:
    settings = request.app.state.settings
    pdf_service: PDFService = request.app.state.pdf_service

    invoice = invoice_repo.get_invoice(session, invoice_id)
    profile = profile_repo.get_or_create_profile(
        session, default_prefix=settings.default_invoice_prefix
    )

    with StageTimer("png_ms"):
        png_path, cache_hit = await run_in_threadpool(
            pdf_service.get_or_render_invoice_png, invoice, profile, dpi
        )

    return FileResponse(
        path=png_path,
        media_type="image/png",
        filename=f"{invoice.invoice_number}.png",
        content_disposition_type="attachment" if download else "inline",
        headers={"X-PNG-Cache": "hit" if cache_hit else "miss"},
    )


@router.post("/generate-pdf")
async def generate_invoice_pdf_preview(
    payload: InvoicePdfPreviewRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
) -> FileResponse:
    settings = request.app.state.settings
    pdf_service: PDFService = request.app.state.pdf_service
    profile = profile_repo.get_or_create_profile(
        session, default_prefix=settings.default_invoice_prefix
    )
    preview_invoice = _build_preview_invoice_response(payload)

    with StageTimer("pdf_ms"):
        pdf_path = await run_in_threadpool(
            pdf_service.generate_preview_pdf, preview_invoice, profile
        )

    background_tasks.add_task(_unlink_file, pdf_path)
    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=f"{payload.invoice_number}.pdf",
    )


@router.post("/generate-png")
async def generate_invoice_png_preview(
    payload: InvoicePdfPreviewRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    dpi: int = Query(default=200, ge=72, le=300),
    session: Session = Depends(get_session),
) -> FileResponse:
    settings = request.app.state.settings
    pdf_service: PDFService = request.app.state.pdf_service
    profile = profile_repo.get_or_create_profile(
        session, default_prefix=settings.default_invoice_prefix
    )
    preview_invoice = _build_preview_invoice_response(payload)

    with StageTimer("png_ms"):
        png_path = await run_in_threadpool(
            pdf_service.generate_preview_png, preview_invoice, profile, dpi
        )

    background_tasks.add_task(_unlink_file, png_path)
    return FileResponse(
        path=png_path,
        media_type="image/png",
        filename=f"{payload.invoice_number}.png",
    )
