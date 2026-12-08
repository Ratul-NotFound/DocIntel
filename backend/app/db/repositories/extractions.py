"""Parameterized SQLAlchemy repository for extractions, line items, validation, and corrections."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import asc, delete, desc, func, select
from sqlalchemy.orm import Session, selectinload

from app.core.schemas.common import DocumentStatus, ValidationSeverity
from app.core.schemas.extractions import (
    InvoiceExtractionSchema,
    LineItemSchema,
    ValidationIssueSchema,
)
from app.db.models import Correction, Document, Extraction, LineItem, ValidationIssue
from app.db.repositories.documents import SPREADSHEET_MIME_TYPES
from app.validation.cross_verify import CrossDocInvoiceRecord
from app.validation.duplicate import ExistingInvoiceRecord

_INVOICE_FIELD_NAMES = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)

_LINE_ITEM_FIELD_NAMES = (
    "description",
    "quantity",
    "unit_price",
    "line_total",
)


def _safe_decimal(value: Any) -> Decimal | None:
    """Convert numeric/string values to finite Decimal, or None if invalid/overflowing."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite():
        return None
    if abs(dec) >= Decimal("100000000000000"):  # fits NUMERIC(18,4)
        return None
    return dec


def _safe_date(value: Any) -> date | None:
    """Convert date/datetime/ISO string to date, or None if invalid."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _safe_currency_col(value: Any) -> str | None:
    """Return normalized 3-char currency code for CHAR(3) column, else None."""
    if value is None:
        return None
    cleaned = str(value).strip().upper()
    if len(cleaned) == 3 and cleaned.isalpha():
        return cleaned
    return None


def schema_to_fields_json(inv: InvoiceExtractionSchema) -> dict[str, Any]:
    """Serialize wrapped ExtractedField payloads for extractions.fields_json."""
    return {
        field_name: getattr(inv, field_name).model_dump(mode="json")
        for field_name in _INVOICE_FIELD_NAMES
    }


def line_item_to_fields_json(item: LineItemSchema) -> dict[str, Any]:
    """Serialize wrapped ExtractedField payloads for line_items.fields_json."""
    return {
        field_name: getattr(item, field_name).model_dump(mode="json")
        for field_name in _LINE_ITEM_FIELD_NAMES
    }


def extraction_to_schema(ext: Extraction) -> InvoiceExtractionSchema:
    """Convert an Extraction ORM model (with line_items) to InvoiceExtractionSchema."""
    fields = ext.fields_json or {}
    sorted_items = sorted(ext.line_items, key=lambda li: li.line_index)
    line_items_payload = []
    for li in sorted_items:
        li_fields = li.fields_json or {}
        line_items_payload.append(
            {
                "line_index": li.line_index,
                "description": li_fields.get("description") or {},
                "quantity": li_fields.get("quantity") or {},
                "unit_price": li_fields.get("unit_price") or {},
                "line_total": li_fields.get("line_total") or {},
            }
        )

    payload: dict[str, Any] = {
        "id": ext.id,
        "document_id": ext.document_id,
        "invoice_index": ext.invoice_index,
        "provider": ext.provider,
        "model_name": ext.model_name,
        "overall_confidence": (
            float(ext.overall_confidence) if ext.overall_confidence is not None else None
        ),
        "line_items": line_items_payload,
        "created_at": ext.created_at,
        "updated_at": ext.updated_at,
    }
    for field_name in _INVOICE_FIELD_NAMES:
        payload[field_name] = fields.get(field_name) or {}

    return InvoiceExtractionSchema.model_validate(payload)


class ExtractionRepository:
    """Data-access layer for extractions, line_items, validation_issues, and corrections."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_id(
        self,
        extraction_id: UUID,
        *,
        document_id: UUID | None = None,
    ) -> Extraction | None:
        """Fetch a single extraction with line items loaded."""
        stmt = (
            select(Extraction)
            .options(selectinload(Extraction.line_items))
            .where(Extraction.id == extraction_id)
        )
        if document_id is not None:
            stmt = stmt.where(Extraction.document_id == document_id)
        return self._db.scalar(stmt)

    def get_by_document(
        self,
        document_id: UUID,
        *,
        current_only: bool = True,
    ) -> list[Extraction]:
        """Fetch extractions for a document ordered by invoice_index."""
        stmt = (
            select(Extraction)
            .options(selectinload(Extraction.line_items))
            .where(Extraction.document_id == document_id)
            .order_by(asc(Extraction.invoice_index))
        )
        if current_only:
            stmt = stmt.where(Extraction.is_current.is_(True))
        return list(self._db.scalars(stmt).all())

    def get_by_document_and_index(
        self,
        document_id: UUID,
        invoice_index: int,
        *,
        current_only: bool = True,
    ) -> Extraction | None:
        """Fetch a document extraction by invoice_index."""
        stmt = (
            select(Extraction)
            .options(selectinload(Extraction.line_items))
            .where(
                Extraction.document_id == document_id,
                Extraction.invoice_index == invoice_index,
            )
        )
        if current_only:
            stmt = stmt.where(Extraction.is_current.is_(True))
        return self._db.scalar(stmt)

    def upsert_document_extractions(
        self,
        document_id: UUID,
        invoices: Sequence[InvoiceExtractionSchema],
    ) -> list[Extraction]:
        """Idempotently replace document extractions while preserving correction history."""
        existing_rows = list(
            self._db.scalars(
                select(Extraction)
                .options(selectinload(Extraction.line_items))
                .where(Extraction.document_id == document_id)
                .order_by(asc(Extraction.invoice_index))
            ).all()
        )
        existing_by_idx = {row.invoice_index: row for row in existing_rows}

        kept_indices: set[int] = set()
        persisted: list[Extraction] = []
        now = datetime.now(UTC)

        for idx, inv in enumerate(invoices):
            inv_idx = inv.invoice_index if inv.invoice_index >= 0 else idx
            kept_indices.add(inv_idx)
            fields_json = schema_to_fields_json(inv)
            conf_dec = (
                Decimal(str(round(inv.overall_confidence, 4)))
                if inv.overall_confidence is not None
                else None
            )

            row = existing_by_idx.get(inv_idx)
            if row is None:
                row = Extraction(
                    document_id=document_id,
                    invoice_index=inv_idx,
                    invoice_number=inv.invoice_number.value,
                    invoice_date=_safe_date(inv.invoice_date.value),
                    supplier_name=inv.supplier_name.value,
                    customer_name=inv.customer_name.value,
                    subtotal=_safe_decimal(inv.subtotal.value),
                    tax=_safe_decimal(inv.tax.value),
                    total=_safe_decimal(inv.total.value),
                    currency=_safe_currency_col(inv.currency.value),
                    fields_json=fields_json,
                    provider=inv.provider,
                    model_name=inv.model_name,
                    overall_confidence=conf_dec,
                    is_current=True,
                )
                self._db.add(row)
                self._db.flush()
            else:
                row.invoice_number = inv.invoice_number.value
                row.invoice_date = _safe_date(inv.invoice_date.value)
                row.supplier_name = inv.supplier_name.value
                row.customer_name = inv.customer_name.value
                row.subtotal = _safe_decimal(inv.subtotal.value)
                row.tax = _safe_decimal(inv.tax.value)
                row.total = _safe_decimal(inv.total.value)
                row.currency = _safe_currency_col(inv.currency.value)
                row.fields_json = fields_json
                row.provider = inv.provider
                row.model_name = inv.model_name
                row.overall_confidence = conf_dec
                row.is_current = True
                row.updated_at = now
                self._db.execute(delete(LineItem).where(LineItem.extraction_id == row.id))
                self._db.flush()

            new_items: list[LineItem] = []
            for li_pos, li in enumerate(inv.line_items):
                li_row = LineItem(
                    extraction_id=row.id,
                    line_index=li.line_index if li.line_index >= 0 else li_pos,
                    description=li.description.value,
                    quantity=_safe_decimal(li.quantity.value),
                    unit_price=_safe_decimal(li.unit_price.value),
                    line_total=_safe_decimal(li.line_total.value),
                    fields_json=line_item_to_fields_json(li),
                )
                self._db.add(li_row)
                new_items.append(li_row)

            self._db.flush()
            self._db.refresh(row)
            persisted.append(row)

        # Handle surplus extractions from an earlier run without cascading-deleting corrections
        for inv_idx, old_row in existing_by_idx.items():
            if inv_idx in kept_indices:
                continue
            corr_count = (
                self._db.scalar(
                    select(func.count(Correction.id)).where(Correction.extraction_id == old_row.id)
                )
                or 0
            )
            if corr_count == 0:
                self._db.delete(old_row)
            else:
                old_row.is_current = False
                old_row.updated_at = now
        self._db.flush()

        return self.get_by_document(document_id, current_only=True)

    def replace_validation_issues(
        self,
        document_id: UUID,
        issues: Sequence[ValidationIssueSchema],
    ) -> list[ValidationIssue]:
        """Replace all validation_issues for a document."""
        self._db.execute(delete(ValidationIssue).where(ValidationIssue.document_id == document_id))
        created: list[ValidationIssue] = []
        for issue in issues:
            row = ValidationIssue(
                id=issue.id,
                document_id=document_id,
                extraction_id=issue.extraction_id,
                code=issue.code,
                severity=issue.severity.value,
                field=issue.field,
                message=issue.message,
                details=issue.details,
                resolved=issue.resolved,
                created_at=issue.created_at,
            )
            self._db.add(row)
            created.append(row)
        self._db.flush()
        return self.get_validation_issues(document_id)

    def get_validation_issues(
        self,
        document_id: UUID,
        *,
        unresolved_only: bool = False,
    ) -> list[ValidationIssue]:
        """Fetch validation issues for a document ordered chronologically."""
        stmt = (
            select(ValidationIssue)
            .where(ValidationIssue.document_id == document_id)
            .order_by(asc(ValidationIssue.created_at))
        )
        if unresolved_only:
            stmt = stmt.where(ValidationIssue.resolved.is_(False))
        return list(self._db.scalars(stmt).all())

    def count_unresolved_errors(self, document_id: UUID) -> int:
        """Count unresolved error-severity validation issues for a document."""
        count = self._db.scalar(
            select(func.count(ValidationIssue.id)).where(
                ValidationIssue.document_id == document_id,
                ValidationIssue.severity == ValidationSeverity.ERROR.value,
                ValidationIssue.resolved.is_(False),
            )
        )
        return int(count or 0)

    def get_corrections(self, document_id: UUID) -> list[Correction]:
        """Fetch immutable correction audit rows for a document newest first."""
        stmt = (
            select(Correction)
            .where(Correction.document_id == document_id)
            .order_by(desc(Correction.created_at))
        )
        return list(self._db.scalars(stmt).all())

    def add_corrections(self, corrections: Sequence[Correction]) -> list[Correction]:
        """Persist new immutable correction audit entries."""
        self._db.add_all(list(corrections))
        self._db.flush()
        for item in corrections:
            self._db.refresh(item)
        return list(corrections)

    def list_existing_invoice_records(
        self,
        *,
        exclude_document_id: UUID | None = None,
    ) -> list[ExistingInvoiceRecord]:
        """Fetch existing non-failed extractions for DUPLICATE_INVOICE checking."""
        stmt = (
            select(
                Extraction.document_id,
                Extraction.id,
                Extraction.supplier_name,
                Extraction.invoice_number,
                Extraction.invoice_date,
                Extraction.total,
            )
            .join(Document, Document.id == Extraction.document_id)
            .where(
                Document.status != DocumentStatus.FAILED.value,
                Extraction.is_current.is_(True),
            )
        )
        if exclude_document_id is not None:
            stmt = stmt.where(Extraction.document_id != exclude_document_id)

        rows = self._db.execute(stmt).all()
        return [
            ExistingInvoiceRecord(
                document_id=row.document_id,
                extraction_id=row.id,
                supplier_name=row.supplier_name,
                invoice_number=row.invoice_number,
                invoice_date=row.invoice_date,
                total=row.total,
            )
            for row in rows
        ]

    def list_cross_doc_invoice_records(
        self,
        *,
        exclude_document_id: UUID | None = None,
    ) -> list[CrossDocInvoiceRecord]:
        """Fetch existing non-failed PDF/image extractions for CROSS_DOC_MISMATCH checking."""
        stmt = (
            select(
                Extraction.document_id,
                Extraction.invoice_index,
                Extraction.invoice_number,
                Extraction.invoice_date,
                Extraction.supplier_name,
                Extraction.total,
                Extraction.currency,
            )
            .join(Document, Document.id == Extraction.document_id)
            .where(
                Document.status != DocumentStatus.FAILED.value,
                Extraction.is_current.is_(True),
                Document.mime_type.notin_(SPREADSHEET_MIME_TYPES),
            )
        )
        if exclude_document_id is not None:
            stmt = stmt.where(Extraction.document_id != exclude_document_id)

        rows = self._db.execute(stmt).all()
        return [
            CrossDocInvoiceRecord(
                location=f"invoice[{row.invoice_index}]",
                document_id=row.document_id,
                invoice_number=row.invoice_number,
                invoice_date=row.invoice_date,
                supplier_name=row.supplier_name,
                total=row.total,
                currency=row.currency.strip().upper() if row.currency else None,
            )
            for row in rows
        ]
