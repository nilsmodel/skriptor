"""Config derivations — cookie scoping, CORS origin, URLs (deploy-mode critical)."""

from app.config import Settings


def test_default_multihost_cookies():
    s = Settings(base_path="")
    assert s.cookie_path == "/"
    assert s.effective_cookie_name == "__Host-sid"
    assert s.effective_csrf_cookie_name == "__Host-csrftoken"


def test_subpath_cookies_drop_host_prefix_and_scope():
    s = Settings(base_path="/whisperx")
    assert s.cookie_path == "/whisperx"
    # __Host- requires Path=/, so it must not be used under a subpath.
    assert s.effective_cookie_name == "wx_sid"
    assert s.effective_csrf_cookie_name == "wx_csrf"


def test_cors_origins_strips_subpath():
    # Origin headers never carry a path — cors_origins must be scheme+host only.
    s = Settings(app_public_url="https://host.example/skriptor")
    assert s.cors_origins == ["https://host.example"]


def test_database_and_redis_urls():
    s = Settings(
        postgres_user="u",
        postgres_password="p",
        postgres_host="h",
        postgres_port=5432,
        postgres_db="d",
        redis_host="r",
        redis_port=6379,
        redis_password="rp",
    )
    assert s.database_url_async == "postgresql+psycopg://u:p@h:5432/d"
    assert s.redis_url(2) == "redis://:rp@r:6379/2"


def test_list_helpers():
    s = Settings(oidc_admin_roles="a, b ,c", whisperx_allowed_models="tiny, base")
    assert s.oidc_admin_roles_list == ["a", "b", "c"]
    assert s.allowed_models_list == ["tiny", "base"]


def test_oidc_backchannel_defaults_to_issuer():
    s = Settings(oidc_issuer="https://iss/realms/x", oidc_internal_url="")
    assert s.oidc_backchannel_base == "https://iss/realms/x"
    s2 = Settings(oidc_issuer="https://iss/realms/x", oidc_internal_url="http://kc:8080/realms/x")
    assert s2.oidc_backchannel_base == "http://kc:8080/realms/x"
