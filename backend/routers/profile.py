"""Business profile endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session

from backend.db.session import get_session
from backend.repositories import profile_repo
from backend.schemas.profile import BusinessProfileResponse, BusinessProfileUpdate

router = APIRouter(prefix="/api/business-profile", tags=["business-profile"])


@router.get("", response_model=BusinessProfileResponse)
def get_business_profile(
    request: Request,
    session: Session = Depends(get_session),
) -> BusinessProfileResponse:
    settings = request.app.state.settings
    return profile_repo.get_or_create_profile(session, default_prefix=settings.default_invoice_prefix)


@router.put("", response_model=BusinessProfileResponse)
def update_business_profile(
    payload: BusinessProfileUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> BusinessProfileResponse:
    settings = request.app.state.settings
    return profile_repo.update_profile(
        session,
        payload,
        default_prefix=settings.default_invoice_prefix,
    )
