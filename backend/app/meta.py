"""Public meta / branding endpoint consumed by the SPA at startup.

Keeps all white-label branding server-side and env-driven, so the same build can
be rebranded without recompiling the frontend. The links to the operator's
privacy notice and imprint come from the runtime settings (set in the admin
area), or from the environment while LEGAL_LINKS_LOCKED=true.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.logging_config import get_logger
from app.runtime_settings import env_legal_links, get_effective_legal_links

router = APIRouter(tags=["meta"])
log = get_logger(__name__)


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
async def branding(db: AsyncSession = Depends(get_db)) -> Branding:
    # Every SPA start asks for this, the login page included: without the database
    # the links fall back to the environment's instead of failing the request.
    try:
        links = await get_effective_legal_links(db)
    except Exception as exc:  # noqa: BLE001 — the login page must load without the database
        # Type only: the text of a database error may carry the row's values.
        log.warning("legal_links_unavailable", error=type(exc).__name__)
        links = env_legal_links()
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
        privacy_url=links.privacy_url,
        imprint_url=links.imprint_url,
    )
