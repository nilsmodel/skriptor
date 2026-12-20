"""Config derivations — cookie scoping, CORS origin, URLs (deploy-mode critical)."""

import pathlib
import warnings

import pytest
import yaml
from pydantic import ValidationError
from pydantic_settings import SettingsError

from app.config import LEGAL_LINK_MAX_LENGTH, UI_LOCALES, Settings

pytestmark = pytest.mark.unit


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
    password = "p"  # nosec B105  # dummy value for the URL assembly
    redis_password = "rp"  # nosec B105  # dummy value for the URL assembly
    s = Settings(
        postgres_user="u",
        postgres_password=password,
        postgres_host="h",
        postgres_port=5432,
        postgres_db="d",
        redis_host="r",
        redis_port=6379,
        redis_password=redis_password,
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


# ---- Prod fail-fast ------------------------------------------------------
# Strong values shaped like scripts/gen-secrets.sh output (+ a rotated OIDC secret).
# The published dev OIDC client secret, which production refuses.
_DEV_OIDC_SECRET = "dev-whisperx-oidc-secret-please-change"  # nosec B105  # value under test
_PROD_OK = {
    "environment": "prod",
    "app_secret_key": "k" * 64,
    "postgres_password": "p" * 64,
    "redis_password": "r" * 64,
    "minio_access_key": "a" * 16,
    "minio_secret_key": "m" * 48,
    "oidc_enabled": True,
    "oidc_client_secret": "o" * 48,
    "cookie_secure": True,
}


def test_prod_accepts_generated_secrets():
    assert Settings(**_PROD_OK).is_prod


def test_prod_worker_without_oidc_secret_file_passes():
    # worker/worker-gpu don't mount oidc_client_secret -> it is "" there.
    assert Settings(**{**_PROD_OK, "oidc_client_secret": ""}).is_prod  # nosec B105  # empty value under test


def test_prod_ignores_dev_oidc_secret_when_oidc_disabled():
    s = Settings(
        **{
            **_PROD_OK,
            "oidc_enabled": False,
            "oidc_client_secret": _DEV_OIDC_SECRET,
        }
    )
    assert s.is_prod


def test_dev_keeps_placeholders():
    s = Settings(environment="dev", app_secret_key="change-me-in-secrets", cookie_secure=False)  # nosec B106  # placeholder under test
    assert not s.is_prod


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"app_secret_key": "change-me-in-secrets"}, "app_secret_key"),  # nosec B105  # rejected value (validator test)
        ({"app_secret_key": "too-short"}, "app_secret_key"),  # nosec B105  # rejected value (validator test)
        ({"postgres_password": "postgres"}, "postgres_password"),  # nosec B105  # rejected value (validator test)
        ({"postgres_password": ""}, "postgres_password"),  # nosec B105  # rejected value (validator test)
        ({"redis_password": ""}, "redis_password"),  # nosec B105  # rejected value (validator test)
        ({"minio_access_key": "whisperx"}, "minio_access_key"),
        ({"minio_secret_key": "minio-secret"}, "minio_secret_key"),  # nosec B105  # rejected value (validator test)
        ({"oidc_client_secret": _DEV_OIDC_SECRET}, "oidc_client_secret"),
        ({"cookie_secure": False}, "cookie_secure"),
        ({"environment": "PROD", "cookie_secure": False}, "cookie_secure"),
    ],
)
def test_prod_refuses_insecure_settings(override, field):
    with pytest.raises(ValidationError) as exc:
        Settings(**{**_PROD_OK, **override})
    msg = str(exc.value)
    assert field in msg
    # The error must name the field but never echo secret values.
    assert "input_value" not in msg
    assert _PROD_OK["postgres_password"] not in msg


# ---- Transparency links (decision D15) -----------------------------------------
@pytest.mark.parametrize(
    "value",
    [
        "https://example.com/datenschutz",
        "http://intranet.example/impressum.html#kontakt",
        "/datenschutz.html",
        "/skriptor/legal/privacy",
    ],
)
def test_privacy_and_imprint_links_accept_http_urls_and_local_paths(value):
    s = Settings(privacy_url=value, imprint_url=f"  {value}  ")
    assert s.privacy_url == value
    assert s.imprint_url == value  # trimmed


@pytest.mark.parametrize(
    "value",
    [
        "javascript:alert(1)",
        "data:text/html,hi",
        "//evil.example/x",
        "/\\evil.example",
        "ftp://example.com/x",
        "https://",
        "example.com/datenschutz",
        "https://example.com/a b",
        "https://example.com/\nx",
    ],
)
def test_privacy_and_imprint_links_refuse_other_targets(value):
    with pytest.raises(ValidationError):
        Settings(privacy_url=value)
    with pytest.raises(ValidationError):
        Settings(imprint_url=value)


def test_links_are_empty_by_default():
    s = Settings()
    assert s.privacy_url == "" and s.imprint_url == ""


def test_links_refuse_backslashes_anywhere():
    with pytest.raises(ValidationError):
        Settings(privacy_url="https://example.com\\@evil.example/")


def test_links_fit_their_runtime_settings_column():
    # They seed runtime_settings.privacy_url / imprint_url (VARCHAR(2048)).
    longest = "/" + "a" * (LEGAL_LINK_MAX_LENGTH - 1)
    assert Settings(privacy_url=longest).privacy_url == longest
    for field in ("privacy_url", "imprint_url"):
        with pytest.raises(ValidationError, match="at most 2048"):
            Settings(**{field: longest + "a"})


def test_legal_links_are_unlocked_by_default(monkeypatch):
    assert Settings().legal_links_locked is False
    monkeypatch.setenv("LEGAL_LINKS_LOCKED", "true")
    assert Settings().legal_links_locked is True


# ---- Update check ----------------------------------------------------------------
def test_update_check_is_off_by_default():
    s = Settings()
    assert s.update_check is False
    assert s.update_check_repo == "nilsmodel/skriptor"
    assert s.releases_url == "https://github.com/nilsmodel/skriptor/releases"


@pytest.mark.parametrize(
    "value",
    [
        "nilsmodel/skriptor",
        "Example-Org/skriptor.fork",
        "a/b",
        "o1/_x-y.z",
        "a23456789012345678901234567890123456789/n",  # an owner of 39 characters
        "o/" + "n" * 100,
        "o/...",
        "o/.github",
    ],
)
def test_update_check_repo_accepts_github_repositories(value):
    s = Settings(update_check_repo=f" {value} ")
    assert s.update_check_repo == value  # trimmed
    assert s.releases_url == f"https://github.com/{value}/releases"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "skriptor",
        "o/",
        "/n",
        "o/n/x",
        "o/.",
        "o/..",
        "-o/n",
        "o-/n",
        "o_x/n",
        "o.x/n",
        "a234567890123456789012345678901234567890/n",  # 40 characters
        "o/" + "n" * 101,
        "o/n?x=1",
        "o/n#x",
        "o/n x",
        "o/n\nx",
        "o/n%2F..",
        "ö/n",
        "o/ñ",
        "https://github.com/o/n",
    ],
)
def test_update_check_repo_refuses_anything_else(value):
    with pytest.raises(ValidationError, match="owner/name"):
        Settings(update_check_repo=value)


def test_invalid_update_check_repo_from_the_environment_fails_startup(monkeypatch):
    monkeypatch.setenv("UPDATE_CHECK", "true")
    monkeypatch.setenv("UPDATE_CHECK_REPO", "../../evil")
    with pytest.raises(ValidationError, match="update_check_repo"):
        Settings()
    monkeypatch.setenv("UPDATE_CHECK_REPO", "someone/fork")
    s = Settings()
    assert (s.update_check, s.update_check_repo) == (True, "someone/fork")


def test_compose_passes_the_update_check_to_the_api_only():
    compose = pathlib.Path(__file__).resolve().parents[2] / "docker-compose.yml"
    services = yaml.safe_load(compose.read_text())["services"]
    env = services["api"]["environment"]
    assert env["UPDATE_CHECK"] == "${UPDATE_CHECK:-false}"
    assert env["UPDATE_CHECK_REPO"] == "${UPDATE_CHECK_REPO:-nilsmodel/skriptor}"
    others = {name: set(svc.get("environment") or {}) for name, svc in services.items()}
    del others["api"]
    assert {name for name, keys in others.items() if "UPDATE_CHECK" in keys} == set()
    assert {name for name, keys in others.items() if "UPDATE_CHECK_REPO" in keys} == set()


# ---- DEFAULT_LOCALE ------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "language"),
    [
        ("de", "de"),
        ("EN", "en"),
        ("en-US", "en"),
        ("en_GB", "en"),
        (" fr-CH ", "fr"),
        ("De-AT", "de"),
    ],
)
def test_default_locale_is_a_language_whatever_its_case_and_region(raw, language):
    s = Settings(default_locale=raw)
    assert s.default_locale == s.ui_default_locale == language


@pytest.mark.parametrize("raw", ["es", "pt_BR", "Deutsch", " "])
def test_default_locale_the_interface_lacks_falls_back_to_german(raw):
    s = Settings(default_locale=raw)  # no error: the start must not fail over a language
    assert s.default_locale != "de"  # kept for the startup warning (app/main.py)
    assert s.ui_default_locale == "de"


def test_default_locale_from_the_environment_is_normalised(monkeypatch):
    monkeypatch.setenv("DEFAULT_LOCALE", "en_GB")
    assert Settings().ui_default_locale == "en"


def test_ui_locales_are_the_languages_of_the_web_interface():
    # A new frontend/src/i18n/<code>.yaml needs its code in UI_LOCALES too, or the
    # API would serve German in its place (and warn) when it is DEFAULT_LOCALE.
    i18n = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "i18n"
    assert sorted(p.stem for p in i18n.glob("*.yaml")) == sorted(UI_LOCALES)


# ---- Empty env vars vs. secret files ---------------------------------------
@pytest.mark.parametrize(
    ("var", "field"), [("HF_TOKEN", "hf_token"), ("SMTP_PASSWORD", "smtp_password")]
)
def test_empty_env_var_does_not_shadow_secret_file(tmp_path, monkeypatch, var, field):
    # Compose renders an unset optional var as "" (${HF_TOKEN:-}); the file must apply.
    (tmp_path / field).write_text("from-file\n")
    monkeypatch.setenv(var, "")
    assert getattr(Settings(_secrets_dir=tmp_path), field) == "from-file"
    # A non-empty .env value keeps precedence over the file.
    monkeypatch.setenv(var, "from-env")
    assert getattr(Settings(_secrets_dir=tmp_path), field) == "from-env"


def test_missing_secrets_directory_is_left_out_without_a_warning(tmp_path, monkeypatch):
    # Outside a container (a local run, these tests) /run/secrets does not exist:
    # no secret files then, and no warning about it on every Settings().
    monkeypatch.setenv("BRAND_NAME", "From Env")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        s = Settings(_secrets_dir=tmp_path / "missing")
        Settings()  # /run/secrets, missing on a developer's machine and in CI
    assert s.brand_name == "From Env"  # the other sources still apply
    assert Settings.model_config["secrets_dir"] == "/run/secrets"


def test_secrets_path_that_is_no_directory_still_fails(tmp_path):
    (tmp_path / "secrets").write_text("")
    with pytest.raises(SettingsError, match="must reference a directory"):
        Settings(_secrets_dir=tmp_path / "secrets")


def test_empty_env_var_without_secret_file_keeps_default(tmp_path, monkeypatch):
    # DIARIZATION_ENABLED: ${DIARIZATION_ENABLED:-${HF_TOKEN:+true}} renders "" without
    # a token; a bool/int field must fall back to its default instead of failing.
    monkeypatch.setenv("DIARIZATION_ENABLED", "")
    monkeypatch.setenv("SMTP_PORT", "")
    s = Settings(_secrets_dir=tmp_path)
    assert s.diarization_enabled is False
    assert s.smtp_port == 587


@pytest.mark.parametrize(
    ("hf_token", "enabled", "expected"),
    [("", False, False), ("", True, True), ("hf_x", False, True), ("hf_x", True, True)],
)
def test_diarization_available(hf_token, enabled, expected):
    # The API container has no token; DIARIZATION_ENABLED alone decides there.
    s = Settings(hf_token=hf_token, diarization_enabled=enabled)
    assert s.diarization_available is expected


def test_compose_hands_hf_token_and_smtp_password_only_to_their_users():
    compose = pathlib.Path(__file__).resolve().parents[2] / "docker-compose.yml"
    services = yaml.safe_load(compose.read_text())["services"]

    def env(name: str) -> dict:
        return services[name]["environment"]

    def secrets(name: str) -> set:
        # Long syntax ({source, target}, e.g. postgres_app_password) by its source.
        return {x if isinstance(x, str) else x["source"] for x in services[name].get("secrets", [])}

    for name in ("migrate", "maintenance"):
        assert not {"HF_TOKEN", "SMTP_PASSWORD"} & env(name).keys(), name
        assert not {"hf_token", "smtp_password"} & secrets(name), name
    # The API mails the admins in pilot mode, but never sees the HF token.
    assert "HF_TOKEN" not in env("api") and "hf_token" not in secrets("api")
    assert env("api")["SMTP_PASSWORD"] == "${SMTP_PASSWORD:-}"
    assert "smtp_password" in secrets("api")
    assert env("api")["DIARIZATION_ENABLED"] == "${DIARIZATION_ENABLED:-${HF_TOKEN:+true}}"
    for name in ("worker", "worker-gpu"):
        assert env(name)["HF_TOKEN"] == "${HF_TOKEN:-}", name
        assert env(name)["SMTP_PASSWORD"] == "${SMTP_PASSWORD:-}", name
        assert {"hf_token", "smtp_password"} <= secrets(name), name
