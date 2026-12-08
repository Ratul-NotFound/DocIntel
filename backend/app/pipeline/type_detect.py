"""Magic-byte, ZIP container, and text-heuristic document type detection."""

import zipfile
from dataclasses import dataclass
from pathlib import Path

import filetype

from app.pipeline.errors import (
    CorruptFileError,
    EmptyFileError,
    EncryptedFileError,
    UnsupportedTypeError,
)
from app.pipeline.models import DocumentType

_HEADER_SNIFF_BYTES = 8192
_MAX_ZIP_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # 200 MB
_MAX_ZIP_ENTRIES = 10_000
_MAX_ZIP_RATIO = 100.0
_MIN_RATIO_CHECK_BYTES = 10 * 1024 * 1024  # 10 MB

_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_XLS_MIME = "application/vnd.ms-excel"

_EXT_TO_EXPECTED_TYPE: dict[str, str] = {
    ".pdf": "pdf",
    ".jpg": "image",
    ".jpeg": "image",
    ".png": "image",
    ".tif": "tiff",
    ".tiff": "tiff",
    ".xlsx": "xlsx",
    ".xls": "xls",
    ".csv": "csv",
}

_MIME_HINT_MAP: dict[str, DocumentType] = {
    "application/pdf": "pdf",
    "image/jpeg": "image",
    "image/jpg": "image",
    "image/png": "image",
    "image/tiff": "tiff",
    _XLSX_MIME: "xlsx",
    _XLS_MIME: "xls",
    "text/csv": "csv",
    "application/csv": "csv",
}

_ALLOWED_BINARY_MIME_MAP: dict[str, tuple[DocumentType, str]] = {
    "application/pdf": ("pdf", "application/pdf"),
    "image/jpeg": ("image", "image/jpeg"),
    "image/png": ("image", "image/png"),
    "image/tiff": ("tiff", "image/tiff"),
}


@dataclass(frozen=True)
class DetectedFileType:
    """Resolved internal document type and canonical MIME type."""

    document_type: DocumentType
    mime_type: str


def inspect_xlsx_zip(
    file_path: Path,
    *,
    max_uncompressed_bytes: int = _MAX_ZIP_UNCOMPRESSED_BYTES,
    is_xlsx_hint: bool = False,
) -> DetectedFileType:
    """Validate a ZIP archive is a safe, macro-free XLSX workbook."""
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                raise UnsupportedTypeError(
                    "Spreadsheet archive exceeds maximum allowed entry count.",
                    details={"entry_count": len(infos), "max_entries": _MAX_ZIP_ENTRIES},
                )

            total_uncompressed = sum(max(0, info.file_size) for info in infos)
            total_compressed = sum(max(0, info.compress_size) for info in infos)
            if total_uncompressed > max_uncompressed_bytes:
                raise UnsupportedTypeError(
                    "Spreadsheet archive exceeds safe uncompressed size limit.",
                    details={
                        "uncompressed_bytes": total_uncompressed,
                        "max_bytes": max_uncompressed_bytes,
                    },
                )
            if (
                total_uncompressed > _MIN_RATIO_CHECK_BYTES
                and total_compressed > 0
                and (total_uncompressed / total_compressed) > _MAX_ZIP_RATIO
            ):
                raise UnsupportedTypeError(
                    "Spreadsheet archive compression ratio exceeds safe limit.",
                    details={"uncompressed_bytes": total_uncompressed},
                )

            lower_names = {info.filename.lower() for info in infos}
            if any(name.endswith("vbaproject.bin") for name in lower_names):
                raise UnsupportedTypeError("Macro-enabled spreadsheets (.xlsm) are not permitted.")

            if "[content_types].xml" in lower_names:
                content_types = zf.read("[Content_Types].xml").decode("utf-8", errors="ignore")
                if "macroenabled" in content_types.lower():
                    raise UnsupportedTypeError(
                        "Macro-enabled spreadsheets (.xlsm) are not permitted."
                    )

            if "xl/workbook.xml" in lower_names:
                return DetectedFileType(document_type="xlsx", mime_type=_XLSX_MIME)
    except zipfile.BadZipFile as exc:
        if is_xlsx_hint:
            raise CorruptFileError("XLSX file has a corrupted ZIP container.") from exc
        raise UnsupportedTypeError("Corrupt or unsupported ZIP archive.") from exc

    raise UnsupportedTypeError("ZIP archive is not a valid XLSX workbook.")


def _has_suspicious_control_chars(text: str) -> bool:
    """Return True if decoded text contains binary C0 control characters."""
    for ch in text:
        code = ord(ch)
        if code < 32 and ch not in ("\t", "\n", "\r"):
            return True
    return False


def _looks_like_csv(
    head: bytes,
    *,
    ext: str,
    mime_hint: str | None,
) -> bool:
    """Heuristic check for plain-text CSV without magic bytes."""
    if b"\x00" in head:
        return False

    normalized_hint = (mime_hint or "").split(";")[0].strip().lower()
    explicit_csv_hint = ext == ".csv" or normalized_hint in {"text/csv", "application/csv"}

    decoded: str | None = None
    decoded_utf8 = False
    for encoding in ("utf-8-sig", "utf-8"):
        try:
            decoded = head.decode(encoding)
            decoded_utf8 = True
            break
        except UnicodeDecodeError:
            continue

    if decoded is None:
        if not explicit_csv_hint:
            return False
        decoded = head.decode("latin-1")

    if _has_suspicious_control_chars(decoded):
        return False

    stripped = decoded.lstrip().lower()
    if stripped.startswith(("<!doctype html", "<html", "<script", "<?xml", "{", "[")):
        return False

    if explicit_csv_hint:
        return True

    if not decoded_utf8:
        return False

    lines = [line for line in decoded.splitlines() if line.strip()]
    if len(lines) < 2:
        return False
    return any(all(delim in line for line in lines[:2]) for delim in (",", ";", "\t", "|"))


def detect_document_type(
    file_path: str | Path,
    mime_hint: str | None = None,
    *,
    max_zip_uncompressed_bytes: int = _MAX_ZIP_UNCOMPRESSED_BYTES,
) -> DetectedFileType:
    """Detect and validate document type from magic bytes, ZIP inspection, and text heuristics.

    Raises:
        FileNotFoundError: If ``file_path`` does not exist.
        EmptyFileError: If the file is 0 bytes.
        EncryptedFileError: If an encrypted OLE2-wrapped ``.xlsx`` is detected.
        UnsupportedTypeError: If the file type is disallowed (e.g. ``.xlsm``, executables).
        CorruptFileError: If bytes are malformed/unreadable for an expected document extension.
    """
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Document not found: {path}")

    size = path.stat().st_size
    if size == 0:
        raise EmptyFileError(f"File '{path.name}' is empty (0 bytes).")

    ext = path.suffix.lower()
    normalized_hint = (mime_hint or "").split(";")[0].strip().lower()

    if ext == ".xlsm" or "macroenabled" in normalized_hint:
        raise UnsupportedTypeError("Macro-enabled spreadsheets (.xlsm) are not permitted.")

    with path.open("rb") as fh:
        head = fh.read(_HEADER_SNIFF_BYTES)

    if head.startswith(b"%PDF-"):
        return DetectedFileType(document_type="pdf", mime_type="application/pdf")

    kind = filetype.guess(head)
    if kind is not None:
        if kind.mime in _ALLOWED_BINARY_MIME_MAP:
            doc_type, canonical_mime = _ALLOWED_BINARY_MIME_MAP[kind.mime]
            return DetectedFileType(document_type=doc_type, mime_type=canonical_mime)

        if kind.mime in {"application/zip", _XLSX_MIME}:
            is_xlsx_hint = ext == ".xlsx" or normalized_hint == _XLSX_MIME
            return inspect_xlsx_zip(
                path,
                max_uncompressed_bytes=max_zip_uncompressed_bytes,
                is_xlsx_hint=is_xlsx_hint,
            )

        if kind.mime in {"application/x-msi", "application/msword", _XLS_MIME}:
            if ext == ".xlsx" or normalized_hint == _XLSX_MIME:
                raise EncryptedFileError(
                    "Spreadsheet appears to be password-protected/encrypted (OLE2 container)."
                )
            if ext == ".xls" or normalized_hint == _XLS_MIME:
                return DetectedFileType(document_type="xls", mime_type=_XLS_MIME)

        raise UnsupportedTypeError(
            f"File type '{kind.mime}' is not allowed.",
            details={"detected_mime": kind.mime},
        )

    if head.startswith(_OLE2_MAGIC):
        if ext == ".xlsx" or normalized_hint == _XLSX_MIME:
            raise EncryptedFileError(
                "Spreadsheet appears to be password-protected/encrypted (OLE2 container)."
            )
        if ext in ("", ".xls") or normalized_hint == _XLS_MIME:
            return DetectedFileType(document_type="xls", mime_type=_XLS_MIME)
        raise UnsupportedTypeError("Unsupported OLE2 compound document.")

    if _looks_like_csv(head, ext=ext, mime_hint=mime_hint):
        return DetectedFileType(document_type="csv", mime_type="text/csv")

    if ext in _EXT_TO_EXPECTED_TYPE or normalized_hint in _MIME_HINT_MAP:
        raise CorruptFileError(
            f"File '{path.name}' does not match a valid header for its declared type.",
            details={"filename": path.name, "extension": ext or None},
        )

    raise UnsupportedTypeError(
        f"Unable to determine an allowed document type for '{path.name}'.",
        details={"filename": path.name},
    )
