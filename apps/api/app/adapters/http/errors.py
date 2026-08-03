"""Domain / pydantic error → uniform JSON error envelope (contracts/README §2)."""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.domain.shared.errors import DomainError

logger = logging.getLogger(__name__)


class DomainErrorHandler:
    """Dumb callable-based exception handler for DomainError."""

    async def __call__(
        self,
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        return self._render(exc)

    @staticmethod
    def _render(exc: Exception) -> JSONResponse:
        if isinstance(exc, DomainError):
            payload: dict[str, Any] = {
                "code": getattr(exc, "code", "DOMAIN_ERROR"),
                "message": str(exc),
            }
            details = getattr(exc, "details", None) or {}
            if details:
                payload["details"] = details
            return JSONResponse(
                status_code=getattr(exc, "http_status", status.HTTP_400_BAD_REQUEST),
                content={"error": payload},
            )
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "INTERNAL", "message": str(exc)}},
        )


class ValidationErrorHandler:
    async def __call__(
        self,
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        if isinstance(exc, RequestValidationError):
            errors = exc.errors()
            # ``errors()`` may carry the raw body as ``input`` (bytes when the
            # client omits Content-Type: application/json, so FastAPI can't
            # parse it as JSON). bytes aren't JSON serializable — decode them
            # so the real 422 surfaces instead of a TypeError→500 masking it.
            for e in errors:
                inp = e.get("input")
                if isinstance(inp, (bytes, bytearray)):
                    try:
                        e["input"] = inp.decode("utf-8")
                    except UnicodeDecodeError:
                        e["input"] = str(inp)
            return JSONResponse(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                content={
                    "error": {
                        "code": "VALIDATION_ERROR",
                        "message": "请求参数无效",
                        "details": errors,
                    }
                },
            )
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "VALIDATION_ERROR", "message": str(exc)}},
        )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, DomainErrorHandler())
    app.add_exception_handler(RequestValidationError, ValidationErrorHandler())
