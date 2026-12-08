"""Spreadsheet (XLSX/XLS) ingestion and shared tabular normalization."""

import time
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Any

import openpyxl
import xlrd
from openpyxl.utils.exceptions import InvalidFileException

from app.pipeline.errors import (
    CorruptFileError,
    EmptyFileError,
    EncryptedFileError,
)
from app.pipeline.models import ParsedPage, ParsedTable, ParsedTableRow, StepEvent
from app.pipeline.type_detect import inspect_xlsx_zip


def _is_empty_cell(value: Any) -> bool:
    """Return True if a spreadsheet/CSV cell is None or whitespace-only text."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    return False


def _normalize_cell_value(value: Any) -> Any:
    """Preserve original cell type while stripping whitespace-only strings to None."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped != "" else None
    if isinstance(value, datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0 and value.microsecond == 0:
            return value.date().isoformat()
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _format_cell(value: Any) -> str:
    """Format a cell value deterministically for readable page text."""
    if value is None:
        return ""
    return str(value)


def _detect_header_position(non_empty_rows: list[tuple[int, list[Any]]]) -> int:
    """Return 0-based index into non_empty_rows for the detected header row."""
    max_cols = max(len(cells) for _, cells in non_empty_rows)
    scan_limit = min(len(non_empty_rows), 10)
    min_populated = max(1, (max_cols + 1) // 2)

    for idx in range(scan_limit):
        _, cells = non_empty_rows[idx]
        populated = [cell for cell in cells if not _is_empty_cell(cell)]
        if len(populated) < min_populated:
            continue
        str_cells = sum(1 for cell in populated if isinstance(cell, str))
        if (str_cells / len(populated)) >= 0.5:
            return idx

    return 0


def _deduplicate_headers(raw_header_cells: list[Any]) -> list[str]:
    """Build unique, non-empty column header names from the detected header row."""
    seen: dict[str, int] = {}
    headers: list[str] = []
    for col_idx, cell in enumerate(raw_header_cells, start=1):
        base = str(cell).strip() if not _is_empty_cell(cell) else f"col_{col_idx}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        headers.append(base if count == 1 else f"{base}_{count}")
    return headers


def build_parsed_sheet(
    raw_rows: list[list[Any]],
    *,
    page_no: int,
    sheet_name: str | None,
    extra_metadata: dict[str, Any] | None = None,
    duration_ms: int = 0,
) -> tuple[ParsedPage, ParsedTable] | None:
    """Normalize raw 2D rows into a traceable ParsedPage and ParsedTable.

    Drops fully empty rows and fully empty columns while preserving each row's
    original 1-based ``row_index`` and original cell values. Returns ``None`` if
    the sheet/table contains no non-empty cells.
    """
    non_empty_rows: list[tuple[int, list[Any]]] = []
    for orig_row_idx, row in enumerate(raw_rows, start=1):
        normalized = [_normalize_cell_value(cell) for cell in row]
        if any(not _is_empty_cell(cell) for cell in normalized):
            non_empty_rows.append((orig_row_idx, normalized))

    if not non_empty_rows:
        return None

    max_len = max(len(cells) for _, cells in non_empty_rows)
    padded_rows: list[tuple[int, list[Any]]] = [
        (orig_idx, cells + [None] * (max_len - len(cells))) for orig_idx, cells in non_empty_rows
    ]

    keep_cols = [
        col_idx
        for col_idx in range(max_len)
        if any(not _is_empty_cell(cells[col_idx]) for _, cells in padded_rows)
    ]
    if not keep_cols:
        return None

    trimmed_rows: list[tuple[int, list[Any]]] = [
        (orig_idx, [cells[col_idx] for col_idx in keep_cols]) for orig_idx, cells in padded_rows
    ]

    header_pos = _detect_header_position(trimmed_rows)
    header_row_index, header_cells = trimmed_rows[header_pos]
    headers = _deduplicate_headers(header_cells)

    preamble_rows = [
        {"row_index": orig_idx, "cells": cells} for orig_idx, cells in trimmed_rows[:header_pos]
    ]
    data_tuples = trimmed_rows[header_pos + 1 :]

    table_rows: list[ParsedTableRow] = []
    text_lines: list[str] = []
    if sheet_name:
        text_lines.append(f"Sheet: {sheet_name}")

    for pre in preamble_rows:
        joined = " | ".join(_format_cell(c) for c in pre["cells"] if not _is_empty_cell(c))
        if joined:
            text_lines.append(f"[row {pre['row_index']}] {joined}")

    text_lines.append(f"[row {header_row_index}] " + " | ".join(headers))

    for orig_row_idx, cells in data_tuples:
        row_dict = dict(zip(headers, cells, strict=True))
        table_rows.append(
            ParsedTableRow(
                row_index=orig_row_idx,
                values=row_dict,
                cells=cells,
            )
        )
        pairs = [
            f"{hdr}: {_format_cell(val)}"
            for hdr, val in zip(headers, cells, strict=True)
            if not _is_empty_cell(val)
        ]
        if pairs:
            text_lines.append(f"[row {orig_row_idx}] " + " | ".join(pairs))

    meta: dict[str, Any] = {
        "sheet_name": sheet_name,
        "header_row_index": header_row_index,
        "row_count": len(table_rows),
        "column_count": len(headers),
    }
    if preamble_rows:
        meta["preamble_rows"] = preamble_rows
    if extra_metadata:
        meta.update(extra_metadata)

    parsed_table = ParsedTable(
        page_no=page_no,
        sheet_name=sheet_name,
        header_row_index=header_row_index,
        headers=headers,
        rows=table_rows,
        row_count=len(table_rows),
        column_count=len(headers),
        metadata=meta,
    )
    parsed_page = ParsedPage(
        page_no=page_no,
        method="table",
        text="\n".join(text_lines),
        confidence=1.0,
        status="ok",
        warnings=[],
        duration_ms=duration_ms,
        sheet_name=sheet_name,
        metadata=meta,
    )
    return parsed_page, parsed_table


def process_xlsx(
    file_path: str | Path,
) -> tuple[list[ParsedPage], list[ParsedTable], list[str], list[StepEvent]]:
    """Parse all sheets of an XLSX workbook in read-only/data-only mode."""
    path = Path(file_path)
    inspect_xlsx_zip(path, is_xlsx_hint=True)

    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except (
        zipfile.BadZipFile,
        InvalidFileException,
        KeyError,
        ValueError,
        EOFError,
        OSError,
    ) as exc:
        raise CorruptFileError(f"Unable to read XLSX workbook '{path.name}': {exc}") from exc

    pages: list[ParsedPage] = []
    tables: list[ParsedTable] = []
    warnings_list: list[str] = []
    events: list[StepEvent] = []

    try:
        sheet_names = list(wb.sheetnames)
        if not sheet_names:
            raise EmptyFileError(f"XLSX workbook '{path.name}' contains no sheets.")

        active_page_no = 0
        for sheet_name in sheet_names:
            started = time.perf_counter()
            ws = wb[sheet_name]
            try:
                raw_rows = [list(row) for row in ws.iter_rows(values_only=True)]
            except (KeyError, ValueError, EOFError, OSError, zipfile.BadZipFile) as exc:
                raise CorruptFileError(
                    f"Corrupted sheet '{sheet_name}' in '{path.name}': {exc}"
                ) from exc

            duration_ms = max(0, int((time.perf_counter() - started) * 1000))
            built = build_parsed_sheet(
                raw_rows,
                page_no=active_page_no + 1,
                sheet_name=sheet_name,
                extra_metadata={"source_format": "xlsx"},
                duration_ms=duration_ms,
            )
            if built is None:
                warnings_list.append(f"Skipped empty sheet '{sheet_name}'.")
                events.append(
                    StepEvent(
                        stage="xlsx_sheet_skipped",
                        duration_ms=duration_ms,
                        status="ok",
                        details={"sheet_name": sheet_name, "reason": "empty"},
                    )
                )
                continue

            active_page_no += 1
            parsed_page, parsed_table = built
            pages.append(parsed_page)
            tables.append(parsed_table)
            events.append(
                StepEvent(
                    stage="xlsx_sheet",
                    page_number=active_page_no,
                    duration_ms=duration_ms,
                    status="ok",
                    details={
                        "sheet_name": sheet_name,
                        "row_count": parsed_table.row_count,
                        "column_count": parsed_table.column_count,
                        "header_row_index": parsed_table.header_row_index,
                    },
                )
            )
    finally:
        wb.close()

    if not pages:
        raise EmptyFileError(f"XLSX workbook '{path.name}' contains no non-empty sheets.")

    return pages, tables, warnings_list, events


def _extract_xlrd_cell_value(cell: xlrd.sheet.Cell, datemode: int) -> Any:
    """Convert an xlrd cell into a clean Python value preserving dates and booleans."""
    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return None
    if cell.ctype == xlrd.XL_CELL_DATE:
        dt = xlrd.xldate_as_datetime(cell.value, datemode)
        return _normalize_cell_value(dt)
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return bool(cell.value)
    if cell.ctype == xlrd.XL_CELL_NUMBER:
        val = float(cell.value)
        return int(val) if val.is_integer() else val
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return None
    return cell.value


def process_xls(
    file_path: str | Path,
) -> tuple[list[ParsedPage], list[ParsedTable], list[str], list[StepEvent]]:
    """Parse all sheets of a legacy binary XLS workbook via xlrd."""
    path = Path(file_path)
    try:
        wb = xlrd.open_workbook(str(path))
    except xlrd.biffh.XLRDError as exc:
        if "encrypt" in str(exc).lower() or "password" in str(exc).lower():
            raise EncryptedFileError(f"XLS workbook '{path.name}' is encrypted.") from exc
        raise CorruptFileError(f"Unable to read XLS workbook '{path.name}': {exc}") from exc
    except (OSError, ValueError, IndexError, EOFError) as exc:
        raise CorruptFileError(f"Unable to read XLS workbook '{path.name}': {exc}") from exc

    pages: list[ParsedPage] = []
    tables: list[ParsedTable] = []
    warnings_list: list[str] = []
    events: list[StepEvent] = []

    if wb.nsheets == 0:
        raise EmptyFileError(f"XLS workbook '{path.name}' contains no sheets.")

    active_page_no = 0
    for sheet_idx in range(wb.nsheets):
        started = time.perf_counter()
        sheet = wb.sheet_by_index(sheet_idx)
        raw_rows = [
            [_extract_xlrd_cell_value(sheet.cell(r, c), wb.datemode) for c in range(sheet.ncols)]
            for r in range(sheet.nrows)
        ]
        duration_ms = max(0, int((time.perf_counter() - started) * 1000))
        built = build_parsed_sheet(
            raw_rows,
            page_no=active_page_no + 1,
            sheet_name=sheet.name,
            extra_metadata={"source_format": "xls"},
            duration_ms=duration_ms,
        )
        if built is None:
            warnings_list.append(f"Skipped empty sheet '{sheet.name}'.")
            events.append(
                StepEvent(
                    stage="xls_sheet_skipped",
                    duration_ms=duration_ms,
                    status="ok",
                    details={"sheet_name": sheet.name, "reason": "empty"},
                )
            )
            continue

        active_page_no += 1
        parsed_page, parsed_table = built
        pages.append(parsed_page)
        tables.append(parsed_table)
        events.append(
            StepEvent(
                stage="xls_sheet",
                page_number=active_page_no,
                duration_ms=duration_ms,
                status="ok",
                details={
                    "sheet_name": sheet.name,
                    "row_count": parsed_table.row_count,
                    "column_count": parsed_table.column_count,
                    "header_row_index": parsed_table.header_row_index,
                },
            )
        )

    if not pages:
        raise EmptyFileError(f"XLS workbook '{path.name}' contains no non-empty sheets.")

    return pages, tables, warnings_list, events
