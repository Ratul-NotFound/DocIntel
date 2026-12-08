"""Duplicate invoice detection against previously extracted documents."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from app.core.schemas.common import ValidationSeverity
from app.core.schemas.extractions import InvoiceExtractionSchema, ValidationIssueSchema

_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class ExistingInvoiceRecord:
    """Summary fingerprint of an existing invoice extraction in the repository."""

    document_id: UUID | None = None
    extraction_id: UUID | None = None
    supplier_name: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    total: Decimal | None = None


@dataclass(frozen=True)
class DuplicateMatch:
    """Detected duplicate invoice match."""

    matched_document_id: UUID | None
    matched_extraction_id: UUID | None
    reason: str
    field: str
    details: dict[str, Any]


def normalize_identifier(value: str | None) -> str | None:
    """Normalize supplier names and invoice numbers for exact comparison."""
    if value is None:
        return None
    cleaned = _WS_RE.sub(" ", value).strip().lower()
    return cleaned or None


def _is_same_record(invoice: InvoiceExtractionSchema, record: ExistingInvoiceRecord) -> bool:
    if invoice.id is not None and record.extraction_id is not None:
        return invoice.id == record.extraction_id
    if invoice.document_id is not None and record.document_id is not None:
        return invoice.document_id == record.document_id
    return False


def find_duplicate_invoices(
    invoice: InvoiceExtractionSchema,
    existing: Sequence[ExistingInvoiceRecord],
) -> list[DuplicateMatch]:
    """Detect duplicates by (supplier, invoice_number) or (supplier, invoice_date, total)."""
    norm_supplier = normalize_identifier(invoice.supplier_name.value)
    norm_inv_num = normalize_identifier(invoice.invoice_number.value)
    inv_date = invoice.invoice_date.value
    inv_total = invoice.total.value

    if norm_supplier is None:
        return []

    matches: list[DuplicateMatch] = []
    seen_targets: set[tuple[UUID | None, UUID | None, str]] = set()

    for record in existing:
        if _is_same_record(invoice, record):
            continue

        rec_supplier = normalize_identifier(record.supplier_name)
        if rec_supplier != norm_supplier:
            continue

        rec_inv_num = normalize_identifier(record.invoice_number)
        if norm_inv_num is not None and rec_inv_num is not None and norm_inv_num == rec_inv_num:
            key = (record.document_id, record.extraction_id, "supplier_invoice_number")
            if key not in seen_targets:
                seen_targets.add(key)
                matches.append(
                    DuplicateMatch(
                        matched_document_id=record.document_id,
                        matched_extraction_id=record.extraction_id,
                        reason="same_supplier_and_invoice_number",
                        field="invoice_number",
                        details={
                            "match_rule": "supplier_name+invoice_number",
                            "supplier_name": invoice.supplier_name.value,
                            "invoice_number": invoice.invoice_number.value,
                            "matched_document_id": (
                                str(record.document_id) if record.document_id else None
                            ),
                            "matched_extraction_id": (
                                str(record.extraction_id) if record.extraction_id else None
                            ),
                        },
                    )
                )
            continue

        if (
            inv_date is not None
            and record.invoice_date is not None
            and inv_total is not None
            and record.total is not None
            and inv_date == record.invoice_date
            and inv_total == record.total
        ):
            key = (record.document_id, record.extraction_id, "supplier_date_total")
            if key not in seen_targets:
                seen_targets.add(key)
                matches.append(
                    DuplicateMatch(
                        matched_document_id=record.document_id,
                        matched_extraction_id=record.extraction_id,
                        reason="same_supplier_date_and_total",
                        field="total",
                        details={
                            "match_rule": "supplier_name+invoice_date+total",
                            "supplier_name": invoice.supplier_name.value,
                            "invoice_date": inv_date.isoformat(),
                            "total": str(inv_total),
                            "matched_document_id": (
                                str(record.document_id) if record.document_id else None
                            ),
                            "matched_extraction_id": (
                                str(record.extraction_id) if record.extraction_id else None
                            ),
                        },
                    )
                )

    return matches


def check_duplicate_issues(
    invoice: InvoiceExtractionSchema,
    existing: Sequence[ExistingInvoiceRecord],
) -> list[ValidationIssueSchema]:
    """Convert duplicate matches into DUPLICATE_INVOICE validation issues."""
    now = datetime.now(UTC)
    issues: list[ValidationIssueSchema] = []
    for match in find_duplicate_invoices(invoice, existing):
        if match.reason == "same_supplier_and_invoice_number":
            msg = (
                f"Duplicate invoice detected for supplier '{invoice.supplier_name.value}' "
                f"and invoice number '{invoice.invoice_number.value}'."
            )
        else:
            msg = (
                f"Duplicate invoice detected for supplier '{invoice.supplier_name.value}', "
                f"date '{invoice.invoice_date.value}', and total '{invoice.total.value}'."
            )
        issues.append(
            ValidationIssueSchema(
                id=uuid4(),
                extraction_id=invoice.id,
                code="DUPLICATE_INVOICE",
                severity=ValidationSeverity.ERROR,
                field=match.field,
                message=msg,
                details=match.details,
                resolved=False,
                created_at=now,
            )
        )
    return issues
