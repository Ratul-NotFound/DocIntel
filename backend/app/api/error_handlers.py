"""Global FastAPI exception handlers returning uniform ErrorEnvelope payloads."""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.exceptions import AppError
from app.core.logging import request_id_var
from app.core.schemas.common import ErrorDetail, ErrorEnvelope

logger = logging.getLogger("app.errors")


def _get_request_id(request: Request) -> str | None:
    return request_id_var.get() or getattr(request.state, "request_id", None)


def _with_request_id(request: Request, details: dict[str, Any] | None) -> dict[str, Any] | None:
    req_id = _get_request_id(request)
    if details is None and req_id is None:
        return None
    merged = dict(details) if details else {}
    if req_id is not None:
        merged.setdefault("request_id", req_id)
    return merged


def _envelope_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    req_id = _get_request_id(request)
    envelope = ErrorEnvelope(
        error=ErrorDetail(
            code=code,
            message=message,
            details=_with_request_id(request, details),
        )
    )
    headers = {"X-Request-ID": req_id} if req_id else None
    return JSONResponse(
        status_code=status_code, content=jsonable_encoder(envelope), headers=headers
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Attach uniform error handlers to the FastAPI application."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return _envelope_response(
            request,
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details=exc.details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code_map = {
            400: "VALIDATION_ERROR",
            401: "UNAUTHORIZED",
            404: "NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
            409: "CONFLICT",
            413: "FILE_TOO_LARGE",
            415: "UNSUPPORTED_TYPE",
            429: "RATE_LIMITED",
        }
        code = code_map.get(exc.status_code, f"HTTP_{exc.status_code}")
        message = str(exc.detail) if exc.detail else "Request failed."
        return _envelope_response(request, status_code=exc.status_code, code=code, message=message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        safe_errors = [
            {
                "loc": list(err.get("loc", ())),
                "msg": str(err.get("msg", "Invalid value")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        return _envelope_response(
            request,
            status_code=422,
            code="UNPROCESSABLE_ENTITY",
            message="Request validation failed.",
            details={"errors": safe_errors},
        )

    @app.exception_handler(Exception)
    async def handle_unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        req_id = _get_request_id(request)
        logger.exception(
            "Unhandled server exception",
            extra={"error_type": type(exc).__name__, "request_id": req_id},
        )
        return _envelope_response(
            request,
            status_code=500,
            code="INTERNAL_ERROR",
            message="An unexpected internal error occurred.",
        )
