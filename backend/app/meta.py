"""Public meta / branding endpoint consumed by the SPA at startup.

Keeps all white-label branding server-side and env-driven, so the same build can
be rebranded without recompiling the frontend.
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.config import settings

router = APIRouter(tags=["meta"])


class Branding(BaseModel):
    name: str
    org: str
    org_short: str
    org_url: str
    logo_light: str
    logo_dark: str
    primary: str
    primary_dark: str
    support_email: str
    default_locale: str
    # The operator's privacy notice and imprint (empty = not configured).
    privacy_url: str = ""
    imprint_url: str = ""


@router.get("/branding", response_model=Branding)
async def branding() -> Branding:
    return Branding(
        name=settings.brand_name,
        org=settings.brand_org,
        org_short=settings.brand_org_short,
        org_url=settings.brand_org_url,
        logo_light=settings.brand_logo_light,
        logo_dark=settings.brand_logo_dark,
        primary=settings.brand_primary,
        primary_dark=settings.brand_primary_dark,
        support_email=settings.brand_support_email,
        default_locale=settings.ui_default_locale,
        privacy_url=settings.privacy_url,
        imprint_url=settings.imprint_url,
    )
