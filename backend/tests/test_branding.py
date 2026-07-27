"""Public branding endpoint reflects the env-driven white-label config."""

from __future__ import annotations

import pytest

from app.config import settings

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
    assert body["default_locale"] == settings.default_locale


async def test_branding_needs_no_authentication(client):
    r = await client.get("/api/branding")
    assert r.status_code == 200
