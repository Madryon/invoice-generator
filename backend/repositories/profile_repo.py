"""BusinessProfile repository."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlmodel import Session, select

from backend.models.tables import BusinessProfile
from backend.schemas.profile import BusinessProfileResponse, BusinessProfileUpdate


def _to_response(row: BusinessProfile) -> BusinessProfileResponse:
    return BusinessProfileResponse(
        id=row.id or 1,
        business_name=row.business_name,
        legal_name=row.legal_name,
        tax_id=row.tax_id,
        email=row.email,
        phone=row.phone,
        address_line1=row.address_line1,
        address_line2=row.address_line2,
        city=row.city,
        state=row.state,
        postal_code=row.postal_code,
        country=row.country,
        default_currency=row.default_currency,  # type: ignore[arg-type]
        default_tax_rate=row.default_tax_rate_str,
        invoice_prefix=row.invoice_prefix,
        upi_id=row.upi_id,
        bank_details=row.bank_details,
        terms_and_conditions=row.terms_and_conditions,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def get_or_create_profile(session: Session, default_prefix: str = "INV") -> BusinessProfileResponse:
    row = session.exec(select(BusinessProfile).where(BusinessProfile.id == 1)).first()
    if row is None:
        now = datetime.now(timezone.utc)
        row = BusinessProfile(
            id=1,
            business_name="My Business",
            default_currency="INR",
            default_tax_rate_str="0.00",
            invoice_prefix=default_prefix,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        session.flush()
    return _to_response(row)


def update_profile(
    session: Session,
    payload: BusinessProfileUpdate,
    default_prefix: str = "INV",
) -> BusinessProfileResponse:
    row = session.exec(select(BusinessProfile).where(BusinessProfile.id == 1)).first()
    now = datetime.now(timezone.utc)
    if row is None:
        row = BusinessProfile(
            id=1,
            business_name=payload.business_name,
            invoice_prefix=default_prefix,
            created_at=now,
            updated_at=now,
        )
        session.add(row)

    row.business_name = payload.business_name
    row.legal_name = payload.legal_name
    row.tax_id = payload.tax_id
    row.email = payload.email
    row.phone = payload.phone
    row.address_line1 = payload.address_line1
    row.address_line2 = payload.address_line2
    row.city = payload.city
    row.state = payload.state
    row.postal_code = payload.postal_code
    row.country = payload.country
    row.default_currency = payload.default_currency
    row.default_tax_rate_str = f"{payload.default_tax_rate:.2f}"
    row.invoice_prefix = payload.invoice_prefix.upper()
    row.upi_id = payload.upi_id
    row.bank_details = payload.bank_details
    row.terms_and_conditions = payload.terms_and_conditions
    row.updated_at = now
    session.add(row)
    session.flush()
    return _to_response(row)
