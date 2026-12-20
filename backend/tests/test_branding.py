"""Public branding endpoint reflects the env-driven white-label config and the
operator's links from the runtime settings."""

from __future__ import annotations

import pytest
from sqlalchemy import update

from app.config import settings
from app.db import SyncSessionLocal
from app.models import RuntimeSettings

pytestmark = pytest.mark.asyncio


async def test_branding_returns_configured_fields(client):
    # No auth required — consumed by the SPA at startup.
    r = await client.get("/api/branding")
    assert r.status_code == 200
    body = r.json()
    # Values set via environment in the test harness.
    assert body["name"] == "Skriptor Test"
    assert body["org_short"] == "TST"
    # Full shape matches Settings (config-driven, not hard-coded in the route).
    assert body["name"] == settings.brand_name
    assert body["org"] == settings.brand_org
    assert body["org_url"] == settings.brand_org_url
    assert body["logo_light"] == settings.brand_logo_light
    assert body["logo_dark"] == settings.brand_logo_dark
    assert body["primary"] == settings.brand_primary
    assert body["primary_dark"] == settings.brand_primary_dark
    assert body["default_locale"] == settings.ui_default_locale == "de"
    # Transparency links (decision D15): empty = not configured.
    assert body["privacy_url"] == settings.privacy_url == ""
    assert body["imprint_url"] == settings.imprint_url == ""


@pytest.mark.parametrize(("configured", "served"), [("en", "en"), ("fr", "fr"), ("es", "de")])
async def test_branding_serves_a_default_locale_the_interface_offers(
    client, monkeypatch, configured, served
):
    # DEFAULT_LOCALE as Settings normalised it ("en-US" -> "en"); a language the web
    # interface lacks is served as German, the interface's own fallback.
    monkeypatch.setattr(settings, "default_locale", configured)
    assert (await client.get("/api/branding")).json()["default_locale"] == served


async def test_branding_needs_no_authentication(client):
    r = await client.get("/api/branding")
    assert r.status_code == 200


async def test_branding_carries_the_privacy_and_imprint_links(client, monkeypatch):
    # The links of the runtime settings (admin area); PRIVACY_URL / IMPRINT_URL only
    # seeded them, unless LEGAL_LINKS_LOCKED=true (tests/test_legal_links.py).
    with SyncSessionLocal() as db:
        db.execute(
            update(RuntimeSettings).values(
                privacy_url="https://example.com/datenschutz", imprint_url="/impressum.html"
            )
        )
        db.commit()
    body = (await client.get("/api/branding")).json()
    assert body["privacy_url"] == "https://example.com/datenschutz"
    assert body["imprint_url"] == "/impressum.html"

    monkeypatch.setattr(settings, "legal_links_locked", True)
    monkeypatch.setattr(settings, "imprint_url", "/impressum-env.html")
    body = (await client.get("/api/branding")).json()
    assert (body["privacy_url"], body["imprint_url"]) == ("", "/impressum-env.html")
