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
)
from app.config import settings
from app.errors import register_exception_handlers
from app.schema import init_db

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger("draven")

DESCRIPTION = """
Draven is an independent HR recruitment candidate-management and screening
application.

**M1 scope.** This build provides candidate management, job and screening-question
configuration, application tracking, Excel import/export, an audit trail, and an
**individual simulated screening call** engine.

**There is no real telephony in M1.** No calls are placed, no audio is captured,
and no external AI or telephony provider is contacted. Every call record is marked
`is_simulated: true` and every transcript carries a simulation banner.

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

register_exception_handlers(app)

API_PREFIX = "/api"

app.include_router(health.router, prefix=API_PREFIX)
app.include_router(dashboard.router, prefix=API_PREFIX)
app.include_router(candidates.router, prefix=API_PREFIX)
app.include_router(jobs.router, prefix=API_PREFIX)
app.include_router(applications.router, prefix=API_PREFIX)
app.include_router(calls.router, prefix=API_PREFIX)


@app.on_event("startup")
def on_startup() -> None:
    """Prepare runtime directories and apply pending schema migrations."""
    settings.ensure_directories()
    version = init_db(verbose=True)
    logger.info(
        "Draven %s started — env=%s schema_version=%s call_provider=%s "
        "(simulated calls only)",
        __version__,
        settings.app_env,
        version,
        settings.call_provider,
    )
    if settings.auth_enabled:
        logger.warning(
            "AUTH_ENABLED is true but authentication is not implemented in M1."
        )
    else:
        logger.warning(
            "Authentication is DISABLED. Use this API on localhost only."
        )


@app.get("/", include_in_schema=False)
def root() -> JSONResponse:
    return JSONResponse(
        {
            "app": settings.app_name,
            "version": __version__,
            "docs": "/docs",
            "health": f"{API_PREFIX}/health",
            "simulated_calls_only": True,
            "authentication": "disabled (local development only)",
        }
    )
