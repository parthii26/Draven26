"""Typed application errors and FastAPI exception handlers.

Every error response carries a stable machine-readable ``code`` plus a human
``message`` and optional ``details``. The frontend renders ``message`` and can
branch on ``code``.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("draven.errors")


class DravenError(Exception):
    """Base class for all expected application errors."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    code: str = "draven_error"

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        details: Optional[Any] = None,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            }
        }


class NotFoundError(DravenError):
    status_code = status.HTTP_404_NOT_FOUND
    code = "not_found"


class ConflictError(DravenError):
    """Raised when an operation would violate uniqueness or a state guard."""

    status_code = status.HTTP_409_CONFLICT
    code = "conflict"


class DuplicateCandidateError(ConflictError):
    code = "duplicate_candidate"

    def __init__(self, message: str, *, existing: dict[str, Any]) -> None:
        super().__init__(
            message,
            details={
                "existing_candidate": existing,
                "resolution": (
                    "Open the existing candidate record instead of creating a "
                    "second one. Use the candidate detail page to update details."
                ),
            },
        )


class ValidationError(DravenError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "validation_error"


class ConsentError(DravenError):
    """A consent or contact permission gate refused the action."""

    status_code = status.HTTP_403_FORBIDDEN
    code = "consent_required"


class DoNotContactError(DravenError):
    """The candidate has opted out; the action is absolutely blocked."""

    status_code = status.HTTP_403_FORBIDDEN
    code = "do_not_contact"


class StateError(ConflictError):
    """The requested transition is not legal from the current state."""

    code = "invalid_state_transition"


class ProviderError(DravenError):
    """The (simulated) call provider failed."""

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "provider_error"


class ImportError_(DravenError):
    """Excel import could not be processed at all."""

    status_code = status.HTTP_400_BAD_REQUEST
    code = "import_failed"


# --------------------------------------------------------------------- #
# Handlers
# --------------------------------------------------------------------- #
def register_exception_handlers(app: FastAPI) -> None:
    """Attach consistent JSON error handlers to the app."""

    @app.exception_handler(DravenError)
    async def _handle_draven_error(_: Request, exc: DravenError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error("Application error: %s", exc.message, exc_info=True)
        else:
            logger.info("Application error (%s): %s", exc.code, exc.message)
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation(
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Shape Pydantic validation failures into the standard envelope."""
        fields = []
        for error in exc.errors():
            location = ".".join(
                str(part) for part in error.get("loc", ()) if part != "body"
            )
            fields.append(
                {
                    "field": location or "request",
                    "message": error.get("msg", "Invalid value."),
                    "type": error.get("type", "value_error"),
                }
            )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "Some fields are invalid. Please review and retry.",
                    "details": {"fields": fields},
                }
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(
        _: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"http_{exc.status_code}",
                    "message": str(exc.detail),
                    "details": None,
                }
            },
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception", exc_info=exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": {
                    "code": "internal_error",
                    "message": (
                        "An unexpected error occurred. Check the backend logs "
                        "for the stack trace."
                    ),
                    "details": None,
                }
            },
        )
