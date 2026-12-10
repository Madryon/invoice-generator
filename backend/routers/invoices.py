"""Invoice CRUD and CSV export endpoints."""

from __future__ import annotations

import csv
import io
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlmodel import Session

from backend.db.session import get_session
from backend.repositories import invoice_repo
from backend.schemas.common import DeleteResponse, InvoiceStatus
from backend.schemas.invoice import (
    InvoiceCreate,
    InvoiceListResponse,
    InvoiceResponse,
    InvoiceStatsResponse,
    InvoiceStatusUpdate,
    InvoiceUpdate,
)
from backend.services.pdf import PDFService

router = APIRouter(prefix="/api/invoices", tags=["invoices"])


def _safe_csv_cell(value: str | None) -> str:
    """Neutralize spreadsheet formula injection while keeping regular text intact."""
    if value is None:
        return ""
    s = str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


@router.post("", response_model=InvoiceResponse, status_code=status.HTTP_201_CREATED)
def create_invoice(
    payload: InvoiceCreate,
    request: Request,
) -> InvoiceResponse:
    return invoice_repo.create_invoice(
        request.app.state.engine,
        request.app.state.settings,
        payload,
    )


@router.get("", response_model=InvoiceListResponse)
def list_invoices(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    status_filter: Optional[InvoiceStatus] = Query(default=None, alias="status"),
    client_id: Optional[int] = Query(default=None, ge=1),
    q: Optional[str] = Query(default=None, max_length=120),
    sort: Literal["created_at_desc", "created_at_asc", "issue_date_desc"] = Query(
        default="created_at_desc"
    ),
    session: Session = Depends(get_session),
) -> InvoiceListResponse:
    return invoice_repo.list_invoices(
        session,
        limit=limit,
        offset=offset,
        status=status_filter,
        client_id=client_id,
        q=q,
        sort=sort,
    )


# Registered before `/{invoice_id}` so FastAPI matches static paths explicitly.
@router.get("/stats", response_model=InvoiceStatsResponse)
def get_invoice_stats(session: Session = Depends(get_session)) -> InvoiceStatsResponse:
    return invoice_repo.get_invoice_stats(session)


@router.get("/export.csv")
def export_invoices_csv(
    status_filter: Optional[InvoiceStatus] = Query(default=None, alias="status"),
    client_id: Optional[int] = Query(default=None, ge=1),
    q: Optional[str] = Query(default=None, max_length=120),
    session: Session = Depends(get_session),
) -> StreamingResponse:
    invoices = invoice_repo.list_all_invoices_for_export(
        session,
        status=status_filter,
        client_id=client_id,
        q=q,
    )

    def _iter_csv():
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "invoice_number",
                "status",
                "issue_date",
                "due_date",
                "client_name",
                "client_tax_id",
                "currency",
                "subtotal",
                "discount_amount",
                "tax_amount",
                "total",
                "item_count",
                "created_at",
            ]
        )
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate(0)

        for inv in invoices:
            writer.writerow(
                [
                    inv.id,
                    _safe_csv_cell(inv.invoice_number),
                    inv.status,
                    inv.issue_date.isoformat(),
                    inv.due_date.isoformat() if inv.due_date else "",
                    _safe_csv_cell(inv.client_name),
                    _safe_csv_cell(inv.client_tax_id),
                    inv.currency,
                    inv.subtotal,
                    inv.discount_amount,
                    inv.tax_amount,
                    inv.total,
                    len(inv.items),
                    inv.created_at.isoformat(),
                ]
            )
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate(0)

    return StreamingResponse(
        _iter_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="invoices.csv"'},
    )


@router.get("/{invoice_id}", response_model=InvoiceResponse)
def get_invoice(
    invoice_id: int,
    session: Session = Depends(get_session),
) -> InvoiceResponse:
    return invoice_repo.get_invoice(session, invoice_id)


@router.put("/{invoice_id}", response_model=InvoiceResponse)
def update_invoice(
    invoice_id: int,
    payload: InvoiceUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> InvoiceResponse:
    updated = invoice_repo.update_invoice(session, invoice_id, payload)
    pdf_service: PDFService = request.app.state.pdf_service
    pdf_service.invalidate_invoice_pdf(invoice_id)
    return updated


@router.patch("/{invoice_id}/status", response_model=InvoiceResponse)
def patch_invoice_status(
    invoice_id: int,
    payload: InvoiceStatusUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> InvoiceResponse:
    updated = invoice_repo.update_invoice_status(session, invoice_id, payload.status)
    pdf_service: PDFService = request.app.state.pdf_service
    pdf_service.invalidate_invoice_pdf(invoice_id)
    return updated


@router.delete("/{invoice_id}", response_model=DeleteResponse)
def delete_invoice(
    invoice_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> DeleteResponse:
    invoice_repo.delete_invoice(session, invoice_id)
    pdf_service: PDFService = request.app.state.pdf_service
    pdf_service.invalidate_invoice_pdf(invoice_id)
    return DeleteResponse(deleted=True, id=invoice_id)
