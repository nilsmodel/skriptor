"""Admin API: which version runs and, with UPDATE_CHECK=true, whether a newer
release exists (app/admin/update_check.py).

Admins only, on purpose: neither /api/branding nor the footer names the version,
so the app does not tell anonymous visitors which version (and its known flaws) runs.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.admin import update_check
from app.admin.update_check import UpdateStatus
from app.auth.deps import require_admin
from app.config import settings
from app.models import User
from app.version import REVISION, VERSION

router = APIRouter(tags=["admin"], prefix="/admin")


class SystemResponse(BaseModel):
    version: str
    # The full commit SHA of a release archive (git archive); None in a git checkout.
    revision: str | None
    # The releases page of UPDATE_CHECK_REPO; the browser opens it only on a click.
    releases_url: str
    update_check: bool  # UPDATE_CHECK
    # Only with UPDATE_CHECK=true: the result of the (cached) lookup.
    update: UpdateStatus | None


@router.get("/system", response_model=SystemResponse)
async def read_system(_admin: User = Depends(require_admin)) -> SystemResponse:
    update = None
    if settings.update_check:
        update = await update_check.latest_release(settings.update_check_repo)
    return SystemResponse(
        version=VERSION,
        revision=REVISION,
        releases_url=settings.releases_url,
        update_check=settings.update_check,
        update=update,
    )
