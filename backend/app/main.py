"""Draven backend — FastAPI application.

Run locally:
    uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.api.routes import (
    applications,
    calls,
    candidates,
    dashboard,
    health,
    jobs,
    provider_status,
    telephony,
    webhooks,
)
from app.config import settings
from app.errors import register_exception_handlers
from app.middleware.consent_redaction import ConsentSecretRedactionMiddleware
from app.schema import init_db
from app.utils.redaction import secret_value

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger("draven")

DESCRIPTION = """
Draven is an independent HR recruitment candidate-management and screening
application.

**M2 scope.** Candidates, jobs, screening questions, applications, imports, an
audit trail, and an **asynchronous screening-call engine**. Starting a call
returns ``202`` immediately; a durable worker places the call and reconciles the
result from the provider's canonical API.

**There is still no real telephony in M2.** No calls are placed, no audio is
captured, and no external provider is contacted. Every call is marked
``is_simulated: true``. Recording is disabled for the whole milestone: no audio
is captured, stored or claimed to exist, whatever permission the candidate gave.

Webhook deliveries are treated as **notifications only**. A payload can never
fabricate a screening answer, a call status or an outcome.

**Authentication is not implemented.** This API is intended for single-user local
development only. Do not expose it beyond localhost.
""".strip()

app = FastAPI(
    title="Draven API",
    version=__version__,
    description=DESCRIPTION,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

# Narrow CORS: local frontend origins only, no wildcard.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Accept"],
)

# Strip the consent-gate secret out of the request line before anything can log it.
# Must be added before the app starts serving; order with CORSMiddleware is
# irrelevant because it touches only telephony callback paths, which are not CORS.
app.add_middleware(ConsentSecretRedactionMiddleware)

register_exception_handlers(app)

API_PREFIX = "/api"

app.include_router(health.router, prefix=API_PREFIX)
app.include_router(dashboard.router, prefix=API_PREFIX)
app.include_router(candidates.router, prefix=API_PREFIX)
app.include_router(jobs.router, prefix=API_PREFIX)
app.include_router(applications.router, prefix=API_PREFIX)
app.include_router(calls.router, prefix=API_PREFIX)
# The webhook receiver is a machine-facing endpoint: no CORS, no JSON envelope.
# Vobiz callbacks are machine-to-machine XML, not JSON, so they are mounted
# with the same prefix but must never pass through the JSON error envelope
# (see app/api/routes/telephony.py).
app.include_router(provider_status.router, prefix=API_PREFIX)
app.include_router(telephony.router, prefix=API_PREFIX)
app.include_router(webhooks.router, prefix=API_PREFIX)


@app.on_event("startup")
def on_startup() -> None:
    """Migrate the schema, recover stranded calls, then start the worker."""
    settings.ensure_directories()
    version = init_db(verbose=True)

    # Recovery must run *before* the worker starts, so a call left mid-flight by
    # the previous process is queued again rather than silently abandoned.
    from app.db import session_scope
    from app.services.worker import get_worker, recover_after_restart

    with session_scope() as db:
        recovery = recover_after_restart(db)

    if settings.call_worker_enabled:
        get_worker().start()
    else:
        logger.warning("CALL_WORKER_ENABLED is false: queued calls will not run.")

    logger.info(
        "Draven %s started — env=%s schema_version=%s call_provider=%s "
        "worker=%s recovered=%s recording_enabled=%s",
        __version__,
        settings.app_env,
        version,
        settings.call_provider,
        settings.call_worker_enabled,
        recovery["requeued"],
        settings.recording_enabled,
    )

    if settings.recording_enabled:  # pragma: no cover - guard
        logger.error(
            "RECORDING_ENABLED is true. Recording is disabled for all of M2; "
            "see M2_VOICE_ENGINE_AUDIT.md §9 before enabling it."
        )
    if not secret_value(settings.dograh_webhook_secret):
        logger.warning(
            "DOGRAH_WEBHOOK_SECRET is empty: the webhook receiver accepts "
            "unauthenticated deliveries. Payloads are still never trusted, but "
            "set a secret before exposing this API."
        )
    if settings.auth_enabled:
        logger.warning(
            "AUTH_ENABLED is true but authentication is not implemented in M2."
        )
    else:
        logger.warning(
            "Authentication is DISABLED. Use this API on localhost only."
        )


@app.on_event("shutdown")
def on_shutdown() -> None:
    """Stop the worker thread so shutdown is clean."""
    from app.services.worker import reset_worker

    reset_worker()


@app.get("/", include_in_schema=False)
def root() -> JSONResponse:
    return JSONResponse(
        {
            "app": settings.app_name,
            "version": __version__,
            "docs": "/docs",
            "health": f"{API_PREFIX}/health",
            "simulated_calls_only": True,
            "recording_enabled": settings.recording_enabled,
            "call_worker_enabled": settings.call_worker_enabled,
            "authentication": "disabled (local development only)",
        }
    )
