"""Security helpers: API key verification, magic-byte upload handling, and rate limiting."""

import hashlib
import hmac
import logging
import os
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from uuid import uuid4

import filetype
from redis import Redis
from redis.exceptions import RedisError

from app.core.exceptions import (
    EmptyFileError,
    FileTooLargeError,
    RateLimitedError,
    UnauthorizedError,
    UnsupportedTypeError,
)

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 65536
_HEADER_SNIFF_BYTES = 8192
_MAX_ZIP_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # 200 MB zip-bomb guard for XLSX
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/tiff",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
        "text/csv",
    }
)

MIME_TO_EXTENSION: dict[str, str] = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/tiff": ".tiff",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-excel": ".xls",
    "text/csv": ".csv",
}


@dataclass(frozen=True)
class StoredUpload:
    """Metadata produced after validating and persisting an uploaded file."""

    storage_path: str
    mime_type: str
    file_size_bytes: int
    sha256: str


def verify_api_key(provided_key: str | None, expected_key: str) -> None:
    """Validate X-API-Key using constant-time comparison."""
    if not expected_key or not provided_key:
        raise UnauthorizedError("Missing or invalid X-API-Key header.")
    if not hmac.compare_digest(provided_key.encode("utf-8"), expected_key.encode("utf-8")):
        raise UnauthorizedError("Missing or invalid X-API-Key header.")


def _inspect_zip_for_xlsx(file_path: Path) -> str:
    """Verify a ZIP container is a macro-free XLSX workbook and not a zip bomb."""
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            infos = zf.infolist()
            total_uncompressed = sum(info.file_size for info in infos)
            if total_uncompressed > _MAX_ZIP_UNCOMPRESSED_BYTES:
                raise UnsupportedTypeError(
                    "Spreadsheet archive exceeds safe uncompressed size limit."
                )
            names = {info.filename for info in infos}
            if "xl/vbaProject.bin" in names:
                raise UnsupportedTypeError("Macro-enabled spreadsheets (.xlsm) are not permitted.")
            if "xl/workbook.xml" in names:
                return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    except zipfile.BadZipFile as exc:
        raise UnsupportedTypeError("Corrupt or invalid archive file.") from exc
    raise UnsupportedTypeError("Unsupported ZIP archive content.")


def _looks_like_csv(head: bytes, filename: str, declared_content_type: str | None) -> bool:
    """Validate plain-text CSV without binary magic bytes."""
    if b"\x00" in head:
        return False
    ext = Path(filename).suffix.lower()
    is_csv_hint = ext == ".csv" or (declared_content_type or "").lower().startswith("text/csv")
    if not is_csv_hint:
        return False
    decoded: str | None = None
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            decoded = head.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if decoded is None:
        return False
    stripped = decoded.lstrip().lower()
    return not stripped.startswith(("<!doctype html", "<html", "<script", "<?xml"))


def detect_mime_type(
    head: bytes,
    filename: str,
    file_path: Path,
    declared_content_type: str | None = None,
) -> str:
    """Determine and allowlist-check the file MIME type from magic bytes."""
    ext = Path(filename).suffix.lower()
    if ext == ".xlsm":
        raise UnsupportedTypeError("Macro-enabled spreadsheets (.xlsm) are not permitted.")

    kind = filetype.guess(head)
    if kind is not None:
        if kind.mime in ALLOWED_MIME_TYPES:
            return kind.mime
        if kind.mime == "application/zip":
            return _inspect_zip_for_xlsx(file_path)
        if kind.mime in {"application/x-msi", "application/msword"} and ext == ".xls":
            return "application/vnd.ms-excel"
        raise UnsupportedTypeError(f"File type {kind.mime} is not allowed.")

    if head.startswith(_OLE2_MAGIC) and ext == ".xls":
        return "application/vnd.ms-excel"

    if _looks_like_csv(head, filename, declared_content_type):
        return "text/csv"

    raise UnsupportedTypeError("Unable to verify allowed file type from file content.")


def save_upload_stream(
    stream: IO[bytes],
    *,
    original_filename: str,
    upload_dir: Path,
    max_upload_bytes: int,
    declared_content_type: str | None = None,
) -> StoredUpload:
    """Stream an upload to disk under a UUID path while enforcing size and MIME checks."""
    raw_dir = upload_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(prefix="upload_", dir=str(raw_dir))
    tmp_path = Path(tmp_name)
    hasher = hashlib.sha256()
    total_bytes = 0
    head_buffer = bytearray()

    try:
        with os.fdopen(fd, "wb") as tmp_file:
            while True:
                chunk = stream.read(_CHUNK_SIZE)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_upload_bytes:
                    raise FileTooLargeError(
                        f"File '{original_filename}' exceeds maximum allowed size."
                    )
                if len(head_buffer) < _HEADER_SNIFF_BYTES:
                    needed = _HEADER_SNIFF_BYTES - len(head_buffer)
                    head_buffer.extend(chunk[:needed])
                hasher.update(chunk)
                tmp_file.write(chunk)

        if total_bytes == 0:
            raise EmptyFileError(f"File '{original_filename}' is empty.")

        mime_type = detect_mime_type(
            bytes(head_buffer),
            original_filename,
            tmp_path,
            declared_content_type=declared_content_type,
        )
        safe_ext = MIME_TO_EXTENSION[mime_type]
        final_name = f"{uuid4()}{safe_ext}"
        final_path = raw_dir / final_name
        shutil.move(str(tmp_path), str(final_path))

        return StoredUpload(
            storage_path=str(final_path),
            mime_type=mime_type,
            file_size_bytes=total_bytes,
            sha256=hasher.hexdigest(),
        )
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


class RedisRateLimiter:
    """Sliding-window rate limiter backed by Redis sorted sets."""

    def __init__(self, redis_client: Redis | None, window_seconds: int = 60) -> None:
        self._redis = redis_client
        self._window_seconds = window_seconds

    def check(self, scope: str, client_key: str, limit: int) -> None:
        """Raise RateLimitedError if client exceeds limit within the sliding window."""
        if self._redis is None:
            return
        now = time.time()
        window_start = now - self._window_seconds
        redis_key = f"ratelimit:{scope}:{client_key}"
        member = f"{now:.6f}:{uuid4().hex[:8]}"

        try:
            pipe = self._redis.pipeline()
            pipe.zremrangebyscore(redis_key, 0, window_start)
            pipe.zadd(redis_key, {member: now})
            pipe.zcard(redis_key)
            pipe.expire(redis_key, self._window_seconds + 1)
            _, _, count, _ = pipe.execute()
        except RedisError as exc:
            logger.warning(
                "Rate limiter bypassed due to Redis error",
                extra={"scope": scope, "error_type": type(exc).__name__},
            )
            return

        if int(count) > limit:
            raise RateLimitedError(
                f"Rate limit exceeded for {scope}. Max {limit} requests per minute.",
                details={"scope": scope, "limit": limit, "window_seconds": self._window_seconds},
            )
