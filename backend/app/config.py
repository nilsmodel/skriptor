"""Central application configuration.

Secrets are read from Docker secret files under ``/run/secrets/<field_name>``
(pydantic-settings ``secrets_dir``); non-sensitive configuration comes from the
process environment. A non-empty environment variable takes precedence over a
secret file of the same name; an empty one counts as unset (``env_ignore_empty``),
because Compose renders an unset optional variable as "" (``${HF_TOKEN:-}``).
``HF_TOKEN`` and ``SMTP_PASSWORD`` may therefore come from ``.env`` or from
``secrets/hf_token`` / ``secrets/smtp_password``; Compose passes the token to the
workers only and the SMTP password to the workers and the API (see
docs/SECURITY.md). Nothing sensitive is baked into an image.
"""

from __future__ import annotations

import math
import re
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from app.privacy.policy import ENV_NAMES, env_values, normalize_mode, rule_violations

# Publicly known value that must never run in prod: the dev OIDC client secret
# formerly shipped in keycloak/realm-skriptor.json (now a placeholder). If
# secrets/oidc_client_secret still holds it, scripts/gen-secrets.sh warns and
# scripts/patch-keycloak-realm.py writes a new random secret there; an already
# imported realm keeps the old one until it is changed at the client in Keycloak
# (admin console or kcadm.sh).
_DEV_OIDC_CLIENT_SECRET = "dev-whisperx-oidc-secret-please-change"  # nosec B105  # denylist entry, never a credential  # noqa: S105
_MIN_SECRET_KEY_LEN = 32
# The erasure journal outlives the last backup that predates an entry by this much.
_JOURNAL_MARGIN_DAYS = 7
# Languages the web interface offers (frontend/src/i18n/<code>.yaml, LOCALES in
# frontend/src/i18n/index.tsx), and the one it falls back to.
UI_LOCALES = ("de", "en", "fr")
UI_FALLBACK_LOCALE = "de"
# UPDATE_CHECK_REPO: a GitHub repository as owner/name, and nothing else, because the
# value goes into URLs of api.github.com and github.com. The owner as GitHub allows it
# (letters, digits, inner hyphens, at most 39); the name at most 100 of [A-Za-z0-9._-].
_GITHUB_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_GITHUB_REPO_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
# The longest privacy notice or imprint link: the width of its column in
# runtime_settings (migration 0008), checked for the environment and the admin API.
LEGAL_LINK_MAX_LENGTH = 2048


def is_safe_link(value: str) -> bool:
    """An absolute http(s) URL with a host, or a path on this host ("/…", not
    "//host"). No whitespace, control characters or backslashes (browsers read
    a backslash as a slash)."""
    from urllib.parse import urlsplit

    if (
        not value
        or "\\" in value
        or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        return False
    if value.startswith("/"):
        return not value.startswith("//")
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.hostname)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,
        secrets_dir="/run/secrets",
        extra="ignore",
        case_sensitive=False,
        # Never echo the merged input (it holds the secret values) in validation errors.
        hide_input_in_errors=True,
        # Compose renders unset optional vars as "" (HF_TOKEN: ${HF_TOKEN:-}); treat
        # them as absent so the secret file in /run/secrets (or the default) applies.
        env_ignore_empty=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Outside a container (a local alembic or app.manage run, the tests) there is
        # no /run/secrets, and pydantic-settings warns about the missing directory on
        # every Settings(). Without the directory there is no secret file to read, so
        # the source is left out instead. A path that exists but is no directory
        # still fails there.
        secrets_dir = getattr(file_secret_settings, "secrets_dir", None)
        if secrets_dir is not None and not Path(secrets_dir).exists():
            return init_settings, env_settings, dotenv_settings
        return init_settings, env_settings, dotenv_settings, file_secret_settings

    # ---- General ---------------------------------------------------------
    environment: str = "dev"  # dev | prod
    app_public_url: str = "https://app.localhost"
    log_level: str = "INFO"

    # ---- Branding (white-label via env) ---------------------------------
    brand_name: str = "Skriptor"
    brand_org: str = ""  # optional operator/organization name (shown in the footer)
    brand_org_short: str = "Skriptor"
    brand_org_url: str = ""
    brand_logo_light: str = "logo.svg"  # file in frontend/public/, served under BASE_URL
    brand_logo_dark: str = "logo-dark.svg"
    brand_primary: str = "#2563eb"  # accent (light theme)
    brand_primary_dark: str = "#5b7cfa"  # accent (dark theme)
    brand_support_email: str = ""
    # The interface language of visitors without one of their own (UI_LOCALES; any
    # other value: German, and the API warns at startup).
    default_locale: str = "de"
    # The operator's privacy notice and imprint (decision D15): linked on the login
    # page and in the footer when set. The app writes no legal text itself. An
    # absolute http(s) URL or a path on this host ("/datenschutz.html").
    # They seed the runtime settings row once (the upgrade that adds the columns, or
    # a missing row); after that admins change the links at runtime, unless
    # LEGAL_LINKS_LOCKED=true keeps these authoritative (app/runtime_settings.py).
    privacy_url: str = ""
    imprint_url: str = ""
    legal_links_locked: bool = False

    # Subpath deployment: when the app is mounted under a path behind an external
    # proxy (e.g. "/skriptor" behind a shared reverse proxy). Empty = root/multihost.
    base_path: str = ""
    # Route uploads/downloads through the API (MinIO stays fully internal). Required
    # in single-origin subpath mode where MinIO can't get its own presign host.
    storage_proxy_mode: bool = False

    # Master secret: the CSRF HMAC key and the Fernet key for TOTP secrets are
    # separate HKDF subkeys of it (app.security.keys).
    # REQUIRED (secret file). Changing it makes stored TOTP secrets unreadable.
    app_secret_key: str = "change-me-in-secrets"  # noqa: S105 — dev placeholder, refused in prod

    # ---- PostgreSQL ------------------------------------------------------
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "whisperx"
    postgres_user: str = "whisperx"
    postgres_password: str = "postgres"  # noqa: S105 — dev placeholder, refused in prod
    # Optional least-privilege role for api, maintenance and worker (app/db_roles.py).
    # Only the migrate service acts on these (and only it has the password): it
    # connects as the owner above and (re)creates this role after every upgrade; the
    # other services get the role's name and password as POSTGRES_USER and
    # postgres_password (docker-compose.yml).
    postgres_app_user: str = ""
    postgres_app_password: str = ""

    # ---- Redis -----------------------------------------------------------
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_password: str = ""
    redis_db_sessions: int = 0
    redis_db_broker: int = 1
    redis_db_backend: int = 2
    redis_db_ratelimit: int = 3
    redis_db_pubsub: int = 4

    # ---- MinIO / object storage -----------------------------------------
    minio_endpoint_internal: str = "minio:9000"  # backend <-> minio (in-cluster)
    minio_public_endpoint: str = "https://s3.localhost"  # browser-facing (presigned)
    minio_secure_internal: bool = False
    minio_access_key: str = "whisperx"
    minio_secret_key: str = "minio-secret"  # noqa: S105 — dev placeholder, refused in prod
    minio_region: str = "us-east-1"
    minio_bucket_uploads: str = "uploads"
    minio_bucket_transcripts: str = "transcripts"

    # ---- OIDC / Keycloak -------------------------------------------------
    oidc_enabled: bool = False
    oidc_issuer: str = ""  # public issuer as it appears in tokens
    oidc_internal_url: str = ""  # backchannel base (token/jwks); defaults to issuer
    oidc_client_id: str = "skriptor"
    oidc_client_secret: str = ""
    oidc_scopes: str = "openid profile email"
    # Comma-separated roles -> app admin. Only realm roles and roles of OIDC_CLIENT_ID
    # count; same-named roles of other clients are ignored.
    oidc_admin_roles: str = "skriptor-admin"
    # Comma-separated roles, counted like OIDC_ADMIN_ROLES (realm roles and roles of
    # OIDC_CLIENT_ID): an SSO sign-in needs one of them or an admin role, otherwise
    # it is refused (/login?error=role). Empty = off, every account of the realm
    # may sign in.
    oidc_required_roles: str = ""
    oidc_display_name: str = "Single Sign-On"
    # false = SSO only: the login page hides the password form, POST /auth/login is
    # refused and existing password sessions end. Ignored while OIDC is disabled
    # (see local_login_active), so the switch can never lock everybody out.
    local_login_enabled: bool = True

    # ---- Sessions & cookies ---------------------------------------------
    cookie_name: str = "__Host-sid"
    csrf_cookie_name: str = "__Host-csrftoken"
    cookie_secure: bool = True
    session_ttl_seconds: int = 8 * 3600  # sliding idle timeout
    session_absolute_ttl_seconds: int = 24 * 3600  # hard cap

    # ---- Rate limiting / lockout ----------------------------------------
    # Per-IP budget for FAILED local logins (a proven password is refunded, so
    # many users behind one NAT/proxy don't lock each other out).
    login_rate_per_minute: int = 10
    login_rate_per_hour: int = 100
    oidc_login_rate_per_minute: int = 60  # per-IP cap on unauthenticated SSO starts; 0 = off
    account_lockout_threshold: int = 10
    account_lockout_window_seconds: int = 900
    # Screen new passwords against Have-I-Been-Pwned (k-anonymity; sends only a
    # SHA-1 prefix). Off by default (outbound dependency + privacy consideration).
    hibp_check_enabled: bool = False

    # ---- Uploads / jobs --------------------------------------------------
    max_upload_bytes: int = 5 * 1024**3  # 5 GiB
    max_audio_seconds: int = 6 * 3600
    upload_url_ttl: int = 3600
    download_url_ttl: int = 900
    # Per-user quotas (admins are exempt; 0 disables a limit).
    max_active_jobs_per_user: int = 5  # pending + queued + running
    upload_rate_per_hour: int = 30  # POST /uploads
    job_rate_per_hour: int = 30  # POST /jobs
    user_max_batch_size: int = 16  # cap for an explicitly requested batch_size

    # ---- WhisperX --------------------------------------------------------
    whisperx_device: str = "cpu"  # cpu | cuda
    whisperx_compute_type: str = "int8"  # int8 (cpu) | float16 (cuda)
    whisperx_default_model: str = "base"
    whisperx_allowed_models: str = "tiny,base,small,medium,large-v3"
    whisperx_batch_size: int = 8  # worker: for jobs without an explicit batch_size
    whisperx_model_cache_dir: str = "/models"
    hf_token: str = ""  # HuggingFace token; required only for diarization
    # The token reaches only the workers, so the API learns from this switch whether
    # to offer diarization. Compose derives it from HF_TOKEN in .env; set it to true
    # when the token is in secrets/hf_token instead (or false to hide the option).
    diarization_enabled: bool = False
    # Diarization pipeline. Empty => WhisperX default (pyannote/speaker-diarization-community-1,
    # the best open-source model as of 2026). Override to pin/upgrade without code changes.
    whisperx_diarization_model: str = ""

    # ---- First-run admin bootstrap --------------------------------------
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: str = ""

    # ---- E-Mail notifications (optional) --------------------------------
    # When smtp_host + smtp_from are set, the worker emails the job owner once a
    # transcription that ran at least `notify_min_seconds` finishes.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""  # SMTP_PASSWORD in .env or secrets/smtp_password
    smtp_from: str = ""
    smtp_starttls: bool = True
    smtp_ssl: bool = False
    notify_min_seconds: int = 120
    # The original filename in subject and body. Off: the mail says only that a
    # transcription finished, with the link (the name of a recording can itself be
    # personal data, and mailboxes keep it outside the retention periods).
    notify_include_filename: bool = False

    # ---- Audit log --------------------------------------------------------
    # Store only the network of client IPs in audit rows (IPv4 /24, IPv6 /48)
    # instead of the full address. Off by default: the full address helps to tell
    # brute-force sources apart and is removed after RETENTION_AUDIT_NETWORK_DAYS.
    audit_truncate_ip: bool = False

    # ---- Retention (app/privacy/policy.py) -------------------------------
    # The environment seeds the runtime settings row once (fresh install, or the
    # upgrade that adds it); after that admins change the values at runtime,
    # unless RETENTION_LOCKED=true keeps these authoritative. Days: 0 = no limit.
    # RETENTION_MODE: off | dry_run (alias: preview) | on. Unset means dry_run:
    # count only, delete nothing. Deleting needs an explicit "on", and on an
    # installation that already had accounts also an admin's activation.
    retention_mode: str | None = None
    retention_locked: bool = False
    retention_media_delete_on_completion: bool = True
    retention_media_max_days: int = 3
    retention_transcript_days: int = 30
    retention_job_days: int = 30
    retention_failed_job_days: int = 7
    retention_audit_days: int = 90
    retention_audit_network_days: int = 30
    retention_inactive_account_days: int = 0
    # Maintenance service (app/maintenance.py): seconds between scheduled runs,
    # and rows/objects per batch of a run.
    retention_interval_seconds: int = Field(default=3600, ge=60, le=7 * 86400)
    retention_batch_size: int = Field(default=200, ge=1, le=5000)

    # ---- Backups and the erasure journal (app/privacy/journal.py) ---------
    # The backup service pg-backup (profile "backup") writes a backup set every
    # BACKUP_INTERVAL_SECONDS and keeps BACKUP_KEEP of each kind. The app reads both
    # to tell how long a backup keeps deleted data (admin area) and how long the
    # erasure journal must remember a deletion: until no set from before it is left
    # (as a rule; restore-probe warns about an older set).
    backup_keep: int = Field(default=14, ge=1, le=1000)
    backup_interval_seconds: int = Field(default=86400, ge=60)
    # Days the erasure journal keeps an entry; 0 = the backup window plus 7 days.
    # Set it higher when backup sets are kept longer (copies elsewhere, a part failing).
    erasure_journal_days: int = Field(default=0, ge=0, le=3650)
    # Directory of the journal file outside the database (compose: the volume
    # "erasurejournal" of the maintenance service). Empty = no file.
    erasure_journal_dir: str = ""

    # ---- Pilot mode --------------------------------------------------------
    # Seeds the pilot-mode switch of the runtime settings row (changed at runtime
    # in the admin area afterwards). While on, new SSO accounts wait for an admin's
    # approval (app/auth/approval.py).
    pilot_mode: bool = False

    # ---- Version and update check (docs/OPERATIONS.md, "Version and update check") --
    # Off by default: the API then contacts nobody about updates. On: when an admin
    # opens the admin area, the API asks api.github.com for the release tags of
    # UPDATE_CHECK_REPO, at most once a day (an hour after a failure); GitHub sees
    # the server's IP address, no user data and nothing that identifies the
    # installation. The link to the releases page is shown either way.
    update_check: bool = False
    update_check_repo: str = "nilsmodel/skriptor"

    @field_validator("retention_mode", mode="before")
    @classmethod
    def _normalize_retention_mode(cls, value: object) -> str | None:
        return normalize_mode(value)

    @field_validator("default_locale")
    @classmethod
    def _locale_language(cls, value: str) -> str:
        # The interface offers languages, not regions: "EN", "en-US" and "en_GB" are "en".
        return value.strip().replace("_", "-").split("-", 1)[0].lower()

    @field_validator("privacy_url", "imprint_url")
    @classmethod
    def _link_target(cls, value: str) -> str:
        # Rendered as href on the login page: never javascript:, data: and the like.
        value = value.strip()
        if value and not is_safe_link(value):
            raise ValueError("must be an absolute http(s) URL or a path starting with /")
        # Longer would not fit the column the value seeds (or, locked, stands in for).
        if len(value) > LEGAL_LINK_MAX_LENGTH:
            raise ValueError(f"must be at most {LEGAL_LINK_MAX_LENGTH} characters long")
        return value

    @field_validator("update_check_repo")
    @classmethod
    def _github_repo(cls, value: str) -> str:
        value = value.strip()
        owner, slash, name = value.partition("/")
        if not (
            slash
            and _GITHUB_OWNER.fullmatch(owner)
            and _GITHUB_REPO_NAME.fullmatch(name)
            and name not in (".", "..")  # would change the path of the URL
        ):
            raise ValueError("must be a GitHub repository as owner/name")
        return value

    @model_validator(mode="after")
    def _retention_consistent(self) -> Settings:
        # Every process refuses contradictory periods (they would be seeded or,
        # with RETENTION_LOCKED, applied as they are).
        problems = rule_violations(env_values(self))
        if problems:
            raise ValueError(
                "inconsistent retention settings: "
                + "; ".join(
                    f"{p.code} ({', '.join(ENV_NAMES[f] for f in p.fields)})" for p in problems
                )
            )
        return self

    # ------------------------------------------------------------------ #
    # Prod fail-fast: every process (api, migrate, worker, manage.py) builds
    # Settings at import, so placeholder secrets stop the stack before it serves.
    # ------------------------------------------------------------------ #
    @model_validator(mode="after")
    def _refuse_insecure_prod(self) -> Settings:
        if not self.is_prod:
            return self
        problems = []
        if len(self.app_secret_key) < _MIN_SECRET_KEY_LEN:  # incl. "change-me-in-secrets"
            problems.append(f"app_secret_key (placeholder or < {_MIN_SECRET_KEY_LEN} chars)")
        if self.postgres_password in ("", "postgres"):
            problems.append("postgres_password (empty or placeholder)")
        if not self.redis_password:
            problems.append("redis_password (empty)")
        if self.minio_access_key == "whisperx" or self.minio_secret_key in ("", "minio-secret"):
            problems.append("minio_access_key/minio_secret_key (placeholder)")
        # The workers don't mount oidc_client_secret (it is "" there) and pass.
        if self.oidc_enabled and self.oidc_client_secret == _DEV_OIDC_CLIENT_SECRET:
            problems.append("oidc_client_secret (public dev value, rotate it)")
        if not self.cookie_secure:
            problems.append("cookie_secure (must be true)")
        if problems:
            raise ValueError(
                "ENVIRONMENT=prod refuses insecure settings: "
                + "; ".join(problems)
                + " (fix ./secrets/* or .env, see docs/OPERATIONS.md)"
            )
        return self

    # ------------------------------------------------------------------ #
    # Derived helpers
    # ------------------------------------------------------------------ #
    @property
    def is_prod(self) -> bool:
        return self.environment.lower() == "prod"

    @property
    def ui_default_locale(self) -> str:
        """DEFAULT_LOCALE if the web interface offers it, else German (/api/branding)."""
        return self.default_locale if self.default_locale in UI_LOCALES else UI_FALLBACK_LOCALE

    @property
    def cookie_path(self) -> str:
        # Scope cookies to the subpath on a shared origin; root otherwise.
        return self.base_path or "/"

    @property
    def effective_cookie_name(self) -> str:
        # __Host- prefix requires Path=/, so it can't be used under a subpath.
        return self.cookie_name if self.cookie_path == "/" else "wx_sid"

    @property
    def effective_csrf_cookie_name(self) -> str:
        return self.csrf_cookie_name if self.cookie_path == "/" else "wx_csrf"

    @property
    def database_url_async(self) -> str:
        return (
            f"postgresql+psycopg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def database_url_sync(self) -> str:
        # SQLAlchemy uses the same psycopg3 driver for sync engines.
        return self.database_url_async

    def redis_url(self, db: int) -> str:
        auth = f":{self.redis_password}@" if self.redis_password else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}/{db}"

    @property
    def celery_broker_url(self) -> str:
        return self.redis_url(self.redis_db_broker)

    @property
    def celery_result_backend(self) -> str:
        return self.redis_url(self.redis_db_backend)

    @property
    def oidc_backchannel_base(self) -> str:
        return (self.oidc_internal_url or self.oidc_issuer).rstrip("/")

    @property
    def oidc_public_base(self) -> str:
        return self.oidc_issuer.rstrip("/")

    @property
    def oidc_admin_roles_list(self) -> list[str]:
        return [r.strip() for r in self.oidc_admin_roles.split(",") if r.strip()]

    @property
    def oidc_required_roles_list(self) -> list[str]:
        return [r.strip() for r in self.oidc_required_roles.split(",") if r.strip()]

    @property
    def local_login_active(self) -> bool:
        # Fail-safe: without OIDC the password login is the only way in and stays on.
        return self.local_login_enabled or not self.oidc_enabled

    @property
    def task_soft_time_limit_seconds(self) -> int:
        return self.max_audio_seconds + 1800

    @property
    def task_time_limit_seconds(self) -> int:
        """Hard limit of one transcription task: Celery kills the worker process
        after it, so no worker holds a job longer (app/privacy/erasure.py)."""
        return self.max_audio_seconds + 2400

    @property
    def backup_window_days(self) -> int:
        """Days the oldest kept backup set reaches back (BACKUP_KEEP x interval)."""
        return math.ceil(self.backup_keep * self.backup_interval_seconds / 86400)

    @property
    def erasure_journal_keep_days(self) -> int:
        """How long the erasure journal keeps an entry."""
        return self.erasure_journal_days or self.backup_window_days + _JOURNAL_MARGIN_DAYS

    @property
    def allowed_models_list(self) -> list[str]:
        return [m.strip() for m in self.whisperx_allowed_models.split(",") if m.strip()]

    @property
    def diarization_available(self) -> bool:
        # hf_token is only set where the process sees the token (workers, or a
        # local run outside Compose); the API container relies on the switch.
        return self.diarization_enabled or bool(self.hf_token)

    @property
    def notifications_enabled(self) -> bool:
        return bool(self.smtp_host and self.smtp_from)

    @property
    def releases_url(self) -> str:
        """The releases page of UPDATE_CHECK_REPO (linked in the admin area)."""
        return f"https://github.com/{self.update_check_repo}/releases"

    @property
    def cors_origins(self) -> list[str]:
        # Origin = scheme://host[:port], never a path — strip any subpath from
        # app_public_url (e.g. https://host.example/skriptor -> https://host.example).
        from urllib.parse import urlparse

        u = urlparse(self.app_public_url)
        return [f"{u.scheme}://{u.netloc}"]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
