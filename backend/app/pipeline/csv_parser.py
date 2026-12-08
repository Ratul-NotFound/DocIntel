"""CSV parser with encoding sniffing (utf-8, utf-8-sig, latin-1) and delimiter detection."""

import codecs
import csv
import io
import time
from pathlib import Path

from app.pipeline.errors import CorruptFileError, EmptyFileError
from app.pipeline.models import ParsedPage, ParsedTable, StepEvent
from app.pipeline.spreadsheet import build_parsed_sheet

_CANDIDATE_DELIMITERS = (",", ";", "\t", "|")
_SNIFF_SAMPLE_CHARS = 8192


def decode_csv_bytes(raw_bytes: bytes) -> tuple[str, str]:
    """Decode CSV bytes trying UTF-8-SIG, UTF-8, and Latin-1 fallback."""
    if not raw_bytes:
        raise EmptyFileError("CSV file is empty.")

    if raw_bytes.startswith(codecs.BOM_UTF8):
        try:
            return raw_bytes.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError:
            pass

    try:
        return raw_bytes.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw_bytes.decode("latin-1"), "latin-1"


def sniff_csv_delimiter(text: str) -> str:
    """Detect CSV field delimiter via csv.Sniffer with consistent frequency fallback."""
    non_empty_lines = [line for line in text[:_SNIFF_SAMPLE_CHARS].splitlines() if line.strip()]
    sample = "\n".join(non_empty_lines[:20])
    if not sample:
        return ","

    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(_CANDIDATE_DELIMITERS))
        if dialect.delimiter in _CANDIDATE_DELIMITERS:
            return dialect.delimiter
    except csv.Error:
        pass

    best_delim = ","
    best_score = 0
    for delim in _CANDIDATE_DELIMITERS:
        counts = [line.count(delim) for line in non_empty_lines[:10]]
        if all(c > 0 for c in counts):
            score = sum(counts)
            if score > best_score:
                best_score = score
                best_delim = delim
    return best_delim


def process_csv(
    file_path: str | Path,
) -> tuple[list[ParsedPage], list[ParsedTable], list[str], list[StepEvent]]:
    """Parse a CSV file into a normalized ParsedPage and ParsedTable."""
    path = Path(file_path)
    started = time.perf_counter()

    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise CorruptFileError(f"Unable to read CSV file '{path.name}': {exc}") from exc

    if not raw_bytes:
        raise EmptyFileError(f"CSV file '{path.name}' is empty (0 bytes).")
    if b"\x00" in raw_bytes[:8192]:
        raise CorruptFileError(f"CSV file '{path.name}' contains binary null bytes.")

    text, encoding = decode_csv_bytes(raw_bytes)
    delimiter = sniff_csv_delimiter(text)

    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        raw_rows = [list(row) for row in reader]
    except csv.Error as exc:
        raise CorruptFileError(f"Malformed CSV syntax in '{path.name}': {exc}") from exc

    duration_ms = max(0, int((time.perf_counter() - started) * 1000))
    built = build_parsed_sheet(
        raw_rows,
        page_no=1,
        sheet_name=None,
        extra_metadata={
            "source_format": "csv",
            "encoding": encoding,
            "delimiter": delimiter,
        },
        duration_ms=duration_ms,
    )
    if built is None:
        raise EmptyFileError(f"CSV file '{path.name}' contains no non-empty rows.")

    parsed_page, parsed_table = built
    event = StepEvent(
        stage="csv_parse",
        page_number=1,
        duration_ms=duration_ms,
        status="ok",
        details={
            "encoding": encoding,
            "delimiter": delimiter,
            "row_count": parsed_table.row_count,
            "column_count": parsed_table.column_count,
            "header_row_index": parsed_table.header_row_index,
        },
    )
    return [parsed_page], [parsed_table], [], [event]
