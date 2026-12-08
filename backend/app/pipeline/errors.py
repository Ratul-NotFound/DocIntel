"""Typed pipeline exceptions mapping deterministically to error_code values."""

from typing import Any

from app.core.exceptions import (
    AppError,
)
from app.core.exceptions import (
    EmptyFileError as CoreEmptyFileError,
)
from app.core.exceptions import (
    UnsupportedTypeError as CoreUnsupportedTypeError,
)

PIPELINE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "CORRUPT_FILE",
        "ENCRYPTED_FILE",
        "UNSUPPORTED_TYPE",
        "EMPTY_FILE",
        "OCR_TIMEOUT",
    }
)


class PipelineError(AppError):
    """Base exception raised by the ingestion pipeline."""

    status_code: int = 422
    code: str = "CORRUPT_FILE"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code, details=details)

    @property
    def error_code(self) -> str:
        """Canonical machine-readable error_code for worker/API persistence."""
        return self.code


class CorruptFileError(PipelineError):
    """Raised when a document is truncated, malformed, or unreadable."""

    status_code: int = 422
    code: str = "CORRUPT_FILE"


class EncryptedFileError(PipelineError):
    """Raised when a PDF or spreadsheet is password-protected or encrypted."""

    status_code: int = 422
    code: str = "ENCRYPTED_FILE"


class UnsupportedTypeError(PipelineError, CoreUnsupportedTypeError):
    """Raised when magic bytes or archive contents are not an allowed type."""

    status_code: int = 415
    code: str = "UNSUPPORTED_TYPE"


class EmptyFileError(PipelineError, CoreEmptyFileError):
    """Raised when an input file is 0 bytes or contains no extractable pages/rows."""

    status_code: int = 400
    code: str = "EMPTY_FILE"


class OCRTimeoutError(PipelineError):
    """Raised when Tesseract OCR exceeds the configured per-page timeout."""

    status_code: int = 504
    code: str = "OCR_TIMEOUT"
