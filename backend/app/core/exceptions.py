"""Typed domain exceptions mapped to the uniform API ErrorEnvelope."""

from typing import Any


class AppError(Exception):
    """Base application error carrying HTTP status and structured error metadata."""

    status_code: int = 500
    code: str = "INTERNAL_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.message = message
        self.details = details


class ValidationError(AppError):
    status_code = 400
    code = "VALIDATION_ERROR"


class EmptyFileError(AppError):
    status_code = 400
    code = "EMPTY_FILE"


class InvalidQueryError(AppError):
    status_code = 400
    code = "INVALID_QUERY"


class UnauthorizedError(AppError):
    status_code = 401
    code = "UNAUTHORIZED"


class DocumentNotFoundError(AppError):
    status_code = 404
    code = "DOCUMENT_NOT_FOUND"


class PageNotFoundError(AppError):
    status_code = 404
    code = "PAGE_NOT_FOUND"


class ExtractionNotFoundError(AppError):
    status_code = 404
    code = "EXTRACTION_NOT_FOUND"


class InvalidStateTransitionError(AppError):
    status_code = 409
    code = "INVALID_STATE_TRANSITION"


class ValidationErrorsPresentError(AppError):
    status_code = 409
    code = "VALIDATION_ERRORS_PRESENT"


class FileTooLargeError(AppError):
    status_code = 413
    code = "FILE_TOO_LARGE"


class UnsupportedTypeError(AppError):
    status_code = 415
    code = "UNSUPPORTED_TYPE"


class RateLimitedError(AppError):
    status_code = 429
    code = "RATE_LIMITED"


class ServiceUnavailableError(AppError):
    status_code = 503
    code = "SERVICE_UNAVAILABLE"
