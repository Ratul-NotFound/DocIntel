"""Cross-document verification engine for PDF-vs-PDF and PDF-vs-Spreadsheet checks."""

import csv
import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from app.core.schemas.common import ValidationSeverity
from app.core.schemas.cross_verify import (
    CrossVerifyDiscrepancy,
    CrossVerifyPairResult,
    CrossVerifyResponse,
    CrossVerifyStatus,
    CrossVerifySummary,
    TargetDocumentKind,
)
from app.core.schemas.extractions import InvoiceExtractionSchema, ValidationIssueSchema
from app.extraction.base import ExtractionPage
from app.extraction.fallback import _HEADER_ALIASES, _normalize_header, _parse_date_str
from app.validation.decimal_utils import InvalidDecimalError, parse_strict_decimal
from app.validation.duplicate import normalize_identifier


@dataclass(frozen=True)
class CrossDocInvoiceRecord:
    """Normalized invoice or spreadsheet row representation for cross-document checks."""

    location: str
    document_id: UUID | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    supplier_name: str | None = None
    total: Decimal | None = None
    currency: str | None = None


def invoices_to_cross_records(
    invoices: Sequence[InvoiceExtractionSchema],
    *,
    document_id: UUID | None = None,
) -> list[CrossDocInvoiceRecord]:
    """Convert extracted invoices into normalized cross-verification records."""
    records: list[CrossDocInvoiceRecord] = []
    for inv in invoices:
        total_val: Decimal | None = None
        if inv.total.value is not None:
            try:
                total_val = parse_strict_decimal(inv.total.value, allow_negative=True)
            except InvalidDecimalError:
                total_val = None
        records.append(
            CrossDocInvoiceRecord(
                location=f"invoice[{inv.invoice_index}]",
                document_id=document_id or inv.document_id,
                invoice_number=inv.invoice_number.value,
                invoice_date=inv.invoice_date.value,
                supplier_name=inv.supplier_name.value,
                total=total_val,
                currency=inv.currency.value.upper() if inv.currency.value else None,
            )
        )
    return records


def parse_spreadsheet_records(
    pages: Sequence[ExtractionPage],
    *,
    document_id: UUID | None = None,
) -> list[CrossDocInvoiceRecord]:
    """Parse tabular spreadsheet pages (CSV/TSV/pipe-delimited) into cross-doc records."""
    records: list[CrossDocInvoiceRecord] = []

    for page in pages:
        raw_lines = [line for line in page.text.splitlines() if line.strip()]
        if len(raw_lines) < 2:
            continue

        sheet_label = page.sheet_name or f"Sheet{page.page_no}"
        start_idx = 0
        if raw_lines[0].strip().lower().startswith("sheet:"):
            banner_name = raw_lines[0].split(":", 1)[1].strip()
            if banner_name:
                sheet_label = banner_name
            start_idx = 1

        if len(raw_lines) - start_idx < 2:
            continue

        header_line = raw_lines[start_idx]
        delimiter: str | None = None
        for candidate in ("|", "\t", ","):
            if candidate in header_line:
                delimiter = candidate
                break
        if delimiter is None:
            continue

        def split_cells(line: str, delim: str = delimiter) -> list[str]:
            if delim == "|":
                return [c.strip() for c in line.strip().strip("|").split("|")]
            return [c.strip() for c in next(csv.reader(io.StringIO(line), delimiter=delim))]

        headers = [
            _HEADER_ALIASES.get(_normalize_header(h), _normalize_header(h))
            for h in split_cells(header_line)
        ]

        for row_num, raw_line in enumerate(raw_lines[start_idx + 1 :], start=2):
            if set(raw_line.strip()) <= {"|", "-", ":", " ", "+"}:
                continue
            cells = split_cells(raw_line)
            if not any(cells):
                continue
            row_map = {
                headers[i]: cells[i] for i in range(min(len(headers), len(cells))) if cells[i]
            }
            total_val: Decimal | None = None
            if "total" in row_map:
                try:
                    total_val = parse_strict_decimal(row_map["total"], allow_negative=True)
                except InvalidDecimalError:
                    total_val = None
            inv_date = (
                _parse_date_str(row_map["invoice_date"]) if "invoice_date" in row_map else None
            )
            currency_val = row_map.get("currency")
            if currency_val:
                currency_val = re.sub(r"\s+", "", currency_val).upper()
            records.append(
                CrossDocInvoiceRecord(
                    location=f"sheet:{sheet_label},row:{row_num}",
                    document_id=document_id,
                    invoice_number=row_map.get("invoice_number"),
                    invoice_date=inv_date,
                    supplier_name=row_map.get("supplier_name"),
                    total=total_val,
                    currency=currency_val or None,
                )
            )
    return records


def _build_match_key(
    *,
    invoice_number: str | None,
    supplier_name: str | None,
    match_on: Sequence[str],
) -> tuple[str | None, ...] | None:
    parts: list[str] = []
    for field in match_on:
        if field == "invoice_number":
            norm = normalize_identifier(invoice_number)
        elif field == "supplier_name":
            norm = normalize_identifier(supplier_name)
        else:
            norm = None
        if norm is None:
            return None
        parts.append(norm)
    return tuple(parts)


def _compare_record_pair(
    *,
    src_num: str | None,
    src_date: date | None,
    src_supplier: str | None,
    src_total: Decimal | None,
    src_currency: str | None,
    tgt: CrossDocInvoiceRecord,
    tolerance: Decimal,
) -> list[CrossVerifyDiscrepancy]:
    discrepancies: list[CrossVerifyDiscrepancy] = []

    if src_total is not None and tgt.total is not None:
        diff = abs(src_total - tgt.total)
        if diff > tolerance:
            discrepancies.append(
                CrossVerifyDiscrepancy(
                    code="CROSS_DOC_MISMATCH",
                    severity=ValidationSeverity.ERROR,
                    field="total",
                    source_value=str(src_total),
                    target_value=str(tgt.total),
                    difference=diff,
                    message=(
                        f"Total differs by {diff} between source invoice "
                        f"({src_total}) and target ({tgt.total}) for {src_num}."
                    ),
                )
            )

    if src_date is not None and tgt.invoice_date is not None and src_date != tgt.invoice_date:
        discrepancies.append(
            CrossVerifyDiscrepancy(
                code="CROSS_DOC_MISMATCH",
                severity=ValidationSeverity.ERROR,
                field="invoice_date",
                source_value=src_date.isoformat(),
                target_value=tgt.invoice_date.isoformat(),
                difference=None,
                message=(
                    f"Invoice date differs: source '{src_date.isoformat()}' vs "
                    f"target '{tgt.invoice_date.isoformat()}' for {src_num}."
                ),
            )
        )

    if (
        src_currency is not None
        and tgt.currency is not None
        and src_currency.strip().upper() != tgt.currency.strip().upper()
    ):
        discrepancies.append(
            CrossVerifyDiscrepancy(
                code="CROSS_DOC_MISMATCH",
                severity=ValidationSeverity.ERROR,
                field="currency",
                source_value=src_currency.strip().upper(),
                target_value=tgt.currency.strip().upper(),
                difference=None,
                message=(
                    f"Currency differs: source '{src_currency.strip().upper()}' vs "
                    f"target '{tgt.currency.strip().upper()}' for {src_num}."
                ),
            )
        )

    norm_src_sup = normalize_identifier(src_supplier)
    norm_tgt_sup = normalize_identifier(tgt.supplier_name)
    if norm_src_sup is not None and norm_tgt_sup is not None and norm_src_sup != norm_tgt_sup:
        discrepancies.append(
            CrossVerifyDiscrepancy(
                code="CROSS_DOC_MISMATCH",
                severity=ValidationSeverity.WARNING,
                field="supplier_name",
                source_value=src_supplier,
                target_value=tgt.supplier_name,
                difference=None,
                message=(
                    f"Supplier name differs: source '{src_supplier}' vs "
                    f"target '{tgt.supplier_name}' for {src_num}."
                ),
            )
        )

    return discrepancies


def cross_verify_documents(
    *,
    source_document_id: UUID,
    target_document_id: UUID,
    source_invoices: Sequence[InvoiceExtractionSchema],
    target_kind: TargetDocumentKind,
    target_invoices: Sequence[InvoiceExtractionSchema] | None = None,
    target_records: Sequence[CrossDocInvoiceRecord] | None = None,
    target_pages: Sequence[ExtractionPage] | None = None,
    tolerance: Decimal = Decimal("0.01"),
    match_on: Sequence[str] = ("invoice_number",),
) -> CrossVerifyResponse:
    """Compare source invoices against a target PDF/image extraction or spreadsheet ledger."""
    if target_records is not None:
        resolved_targets = list(target_records)
    elif target_invoices is not None:
        resolved_targets = invoices_to_cross_records(
            target_invoices, document_id=target_document_id
        )
    elif target_pages is not None:
        resolved_targets = parse_spreadsheet_records(target_pages, document_id=target_document_id)
    else:
        resolved_targets = []

    target_index: dict[tuple[str | None, ...], list[CrossDocInvoiceRecord]] = {}
    for rec in resolved_targets:
        key = _build_match_key(
            invoice_number=rec.invoice_number,
            supplier_name=rec.supplier_name,
            match_on=match_on,
        )
        if key is not None:
            target_index.setdefault(key, []).append(rec)

    comparisons: list[CrossVerifyPairResult] = []
    matched_count = 0
    mismatched_count = 0
    missing_in_target_count = 0

    for inv in source_invoices:
        src_key = _build_match_key(
            invoice_number=inv.invoice_number.value,
            supplier_name=inv.supplier_name.value,
            match_on=match_on,
        )
        src_total: Decimal | None = None
        if inv.total.value is not None:
            try:
                src_total = parse_strict_decimal(inv.total.value, allow_negative=True)
            except InvalidDecimalError:
                src_total = None

        candidates = target_index.get(src_key, []) if src_key is not None else []
        if not candidates:
            missing_in_target_count += 1
            comparisons.append(
                CrossVerifyPairResult(
                    invoice_number=inv.invoice_number.value,
                    source_invoice_index=inv.invoice_index,
                    target_location=None,
                    matched=False,
                    discrepancies=[],
                )
            )
            continue

        # Prefer the candidate with zero discrepancies if multiple rows share an invoice number
        best_target = candidates[0]
        best_discrepancies = _compare_record_pair(
            src_num=inv.invoice_number.value,
            src_date=inv.invoice_date.value,
            src_supplier=inv.supplier_name.value,
            src_total=src_total,
            src_currency=inv.currency.value,
            tgt=best_target,
            tolerance=tolerance,
        )
        for candidate in candidates[1:]:
            cand_disc = _compare_record_pair(
                src_num=inv.invoice_number.value,
                src_date=inv.invoice_date.value,
                src_supplier=inv.supplier_name.value,
                src_total=src_total,
                src_currency=inv.currency.value,
                tgt=candidate,
                tolerance=tolerance,
            )
            if len(cand_disc) < len(best_discrepancies):
                best_target = candidate
                best_discrepancies = cand_disc

        is_matched = len(best_discrepancies) == 0
        if is_matched:
            matched_count += 1
        else:
            mismatched_count += 1

        comparisons.append(
            CrossVerifyPairResult(
                invoice_number=inv.invoice_number.value,
                source_invoice_index=inv.invoice_index,
                target_location=best_target.location,
                matched=is_matched,
                discrepancies=best_discrepancies,
            )
        )

    total_checked = len(source_invoices)
    if mismatched_count > 0:
        status = CrossVerifyStatus.MISMATCHED
    elif total_checked > 0 and matched_count == total_checked:
        status = CrossVerifyStatus.MATCHED
    else:
        status = CrossVerifyStatus.INCONCLUSIVE

    return CrossVerifyResponse(
        source_document_id=source_document_id,
        target_document_id=target_document_id,
        target_kind=target_kind,
        status=status,
        comparisons=comparisons,
        summary=CrossVerifySummary(
            total_checked=total_checked,
            matched_count=matched_count,
            mismatched_count=mismatched_count,
            missing_in_target_count=missing_in_target_count,
        ),
    )


def check_cross_doc_mismatches(
    invoice: InvoiceExtractionSchema,
    peers: Sequence[CrossDocInvoiceRecord],
    *,
    tolerance: Decimal = Decimal("0.01"),
) -> list[ValidationIssueSchema]:
    """Emit CROSS_DOC_MISMATCH ValidationIssueSchema items when peer docs disagree."""
    norm_inv_num = normalize_identifier(invoice.invoice_number.value)
    if norm_inv_num is None:
        return []

    src_total: Decimal | None = None
    if invoice.total.value is not None:
        try:
            src_total = parse_strict_decimal(invoice.total.value, allow_negative=True)
        except InvalidDecimalError:
            src_total = None

    now = datetime.now(UTC)
    issues: list[ValidationIssueSchema] = []

    for peer in peers:
        if (
            invoice.document_id is not None
            and peer.document_id is not None
            and invoice.document_id == peer.document_id
        ):
            continue
        if normalize_identifier(peer.invoice_number) != norm_inv_num:
            continue

        discrepancies = _compare_record_pair(
            src_num=invoice.invoice_number.value,
            src_date=invoice.invoice_date.value,
            src_supplier=invoice.supplier_name.value,
            src_total=src_total,
            src_currency=invoice.currency.value,
            tgt=peer,
            tolerance=tolerance,
        )
        for disc in discrepancies:
            if disc.severity != ValidationSeverity.ERROR:
                continue
            issues.append(
                ValidationIssueSchema(
                    id=uuid4(),
                    extraction_id=invoice.id,
                    code="CROSS_DOC_MISMATCH",
                    severity=ValidationSeverity.ERROR,
                    field=disc.field,
                    message=disc.message,
                    details={
                        "target_document_id": str(peer.document_id) if peer.document_id else None,
                        "target_location": peer.location,
                        "source_value": disc.source_value,
                        "target_value": disc.target_value,
                        "difference": str(disc.difference) if disc.difference is not None else None,
                    },
                    resolved=False,
                    created_at=now,
                )
            )
    return issues
