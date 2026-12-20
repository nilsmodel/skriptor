"""FastAPI application entrypoint (BFF).

Routers and middleware are wired up here. The app is built by a factory so tests
can construct isolated instances.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.config import UI_LOCALES, settings
from app.db import async_engine
from app.logging_config import configure_logging, get_logger
from app.redis_client import session_redis
from app.storage import minio_client
from app.version import VERSION

log = get_logger(__name__)

# Upper bound for the cleanup of cancelled requests at shutdown. Together with
# UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN (backend/Dockerfile) it must stay below the api's
# stop_grace_period in docker-compose.yml.
_CANCELLED_REQUEST_CLEANUP_SECONDS = 10


async def _await_cancelled_requests() -> None:
    """Let the requests uvicorn just cancelled finish their cleanup.

    On SIGTERM uvicorn cancels requests that outlive UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN
    (e.g. a stalled proxy upload), runs the lifespan shutdown and then re-raises the
    signal, which ends the process at once. Without this wait, a cancelled upload
    never reaches its ``finally`` and its staging file stays on the volume.
    """
    current = asyncio.current_task()
    cancelled = [t for t in asyncio.all_tasks() if t is not current and t.cancelling()]
    if cancelled:
        await asyncio.wait(cancelled, timeout=_CANCELLED_REQUEST_CLEANUP_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    log.info(
        "startup",
        environment=settings.environment,
        oidc_enabled=settings.oidc_enabled,
        local_login=settings.local_login_active,
    )
    if not settings.local_login_enabled and not settings.oidc_enabled:
        # LOCAL_LOGIN_ENABLED=false needs SSO; without it nobody could sign in.
        log.warning("local_login_kept_on", reason="oidc_disabled")
    if settings.default_locale != settings.ui_default_locale:
        # A language the interface lacks: /api/branding serves the fallback instead.
        log.warning(
            "default_locale_unsupported",
            value=settings.default_locale,
            using=settings.ui_default_locale,
            offered=list(UI_LOCALES),
        )
    # Proxy uploads a killed predecessor left behind (copies of recordings).
    from app.tempfiles import UPLOAD_TMP_MAX_AGE, UPLOAD_TMPDIR, sweep_stale

    sweep_stale(UPLOAD_TMPDIR, UPLOAD_TMP_MAX_AGE)
    try:
        from app.auth.bootstrap import bootstrap_admin

        await bootstrap_admin()
    except Exception as exc:  # noqa: BLE001 — never block startup on bootstrap
        log.warning("bootstrap_admin_skipped", error=str(exc))
    yield
    await _await_cancelled_requests()
    await async_engine.dispose()
    log.info("shutdown")


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.brand_name,  # branded API docs title (white-label)
        version=VERSION,
        lifespan=lifespan,
        docs_url="/api/docs" if not settings.is_prod else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if not settings.is_prod else None,
    )

    @app.get("/api/healthz", tags=["health"])
    async def healthz() -> dict[str, str]:
        """Liveness — process is up. No dependency checks."""
        return {"status": "ok"}

    @app.get("/api/metrics", include_in_schema=False)
    async def metrics():
        """Prometheus metrics. Blocked at the edge; scraped internally only."""
        from fastapi import Response as FastAPIResponse

        from app.metrics import render_metrics

        body, content_type = await render_metrics()
        return FastAPIResponse(content=body, media_type=content_type)

    @app.get("/api/readyz", tags=["health"])
    async def readyz() -> JSONResponse:
        """Readiness — required backing services reachable (Postgres, Redis, MinIO)."""
        checks: dict[str, str] = {}
        healthy = True

        try:
            async with async_engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            checks["postgres"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["postgres"] = f"error: {type(exc).__name__}"
            healthy = False

        try:
            await session_redis().ping()
            checks["redis"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["redis"] = f"error: {type(exc).__name__}"
            healthy = False

        try:
            # Both buckets via a fail-fast client (2 s, no retries), off the event loop.
            await minio_client.ping_async()
            checks["minio"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["minio"] = f"error: {type(exc).__name__}"
            healthy = False

        return JSONResponse(
            status_code=200 if healthy else 503,
            content={"status": "ok" if healthy else "degraded", "checks": checks},
        )

    _register_exception_handlers(app)
    _register_middleware(app)
    _register_routers(app)
    if settings.base_path:
        from app.root_path import RootPathMiddleware

        # External mount prefix (subpath deployments). Added last = outermost, so every
        # other middleware sees it, as with FastAPI's deprecated root_path argument.
        app.add_middleware(RootPathMiddleware, root_path=settings.base_path)
    return app


def _register_exception_handlers(app: FastAPI) -> None:
    from fastapi.exceptions import RequestValidationError

    from app.errors import validation_exception_handler

    # 422 without the submitted input; renders even for lone surrogates in JSON.
    app.add_exception_handler(RequestValidationError, validation_exception_handler)


def _register_routers(app: FastAPI) -> None:
    from app.admin.retention_routes import router as admin_retention_router
    from app.admin.routes import router as admin_router
    from app.admin.settings_routes import router as admin_settings_router
    from app.admin.system_routes import router as admin_system_router
    from app.auth.routes import router as auth_router
    from app.jobs.routes import router as jobs_router
    from app.meta import router as meta_router
    from app.privacy.account_routes import router as account_router
    from app.privacy.routes import router as privacy_router

    app.include_router(meta_router, prefix="/api")
    app.include_router(privacy_router, prefix="/api")
    app.include_router(auth_router, prefix="/api")
    app.include_router(account_router, prefix="/api")
    app.include_router(jobs_router, prefix="/api")
    app.include_router(admin_router, prefix="/api")
    app.include_router(admin_settings_router, prefix="/api")
    app.include_router(admin_retention_router, prefix="/api")
    app.include_router(admin_system_router, prefix="/api")

    if settings.oidc_enabled:
        from app.auth.oidc_routes import router as oidc_router

        app.include_router(oidc_router, prefix="/api")


def _register_middleware(app: FastAPI) -> None:
    from app.metrics import RequestMetricsMiddleware
    from app.request_log import RequestLogMiddleware
    from app.security.headers import SecurityHeadersMiddleware

    # CORS is normally a no-op (SPA + API share one origin) but is locked to the
    # app origin with credentials for any split-origin dev setups.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Reason"],
    )
    app.add_middleware(SecurityHeadersMiddleware)
    # Right inside the request log: the measured duration covers the app and every
    # other middleware.
    app.add_middleware(RequestMetricsMiddleware)
    # Outermost (only the subpath prefix wraps it, see create_app): logs every request
    # once, also the ones an inner layer refused.
    app.add_middleware(RequestLogMiddleware)


app = create_app()
