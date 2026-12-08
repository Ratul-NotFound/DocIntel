"""Parameterized SQLAlchemy repository for documents, pages, and processing events."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from uuid import UUID

from sqlalchemy import and_, asc, case, desc, func, select
from sqlalchemy.orm import Session

from app.core.schemas.common import DocumentStatus, ValidationSeverity
from app.core.schemas.documents import DocumentSortField
from app.db.models import (
    Correction,
    Document,
    DocumentPage,
    Extraction,
    ProcessingEvent,
    ValidationIssue,
)


@dataclass(frozen=True)
class DocumentListRow:
    """Aggregated document row returned by list_documents."""

    document: Document
    supplier_name: str | None
    invoice_number: str | None
    invoice_date: date | None
    total: Decimal | None
    currency: str | None
    error_issue_count: int
    warning_issue_count: int


@dataclass(frozen=True)
class DocumentDetailCounts:
    """Aggregated counts for a single document detail view."""

    extraction_count: int
    error_issue_count: int
    warning_issue_count: int
    correction_count: int


class DocumentRepository:
    """Data-access layer for documents and related records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def create_document(
        self,
        *,
        filename: str,
        storage_path: str,
        mime_type: str,
        file_size_bytes: int,
        sha256: str,
        status: DocumentStatus = DocumentStatus.UPLOADED,
    ) -> Document:
        """Insert a new document row and flush to populate server defaults."""
        doc = Document(
            filename=filename,
            storage_path=storage_path,
            mime_type=mime_type,
            file_size_bytes=file_size_bytes,
            sha256=sha256,
            status=status.value,
        )
        self._db.add(doc)
        self._db.flush()
        self._db.refresh(doc)
        return doc

    def get_by_id(self, document_id: UUID) -> Document | None:
        """Fetch a document by UUID."""
        return self._db.get(Document, document_id)

    def get_detail_counts(self, document_id: UUID) -> DocumentDetailCounts:
        """Return extraction, unresolved issue, and correction counts for a document."""
        extraction_count = (
            self._db.scalar(
                select(func.count(Extraction.id)).where(
                    Extraction.document_id == document_id,
                    Extraction.is_current.is_(True),
                )
            )
            or 0
        )
        issue_row = self._db.execute(
            select(
                func.coalesce(
                    func.sum(
                        case(
                            (ValidationIssue.severity == ValidationSeverity.ERROR.value, 1),
                            else_=0,
                        )
                    ),
                    0,
                ).label("error_count"),
                func.coalesce(
                    func.sum(
                        case(
                            (ValidationIssue.severity == ValidationSeverity.WARNING.value, 1),
                            else_=0,
                        )
                    ),
                    0,
                ).label("warning_count"),
            ).where(
                ValidationIssue.document_id == document_id,
                ValidationIssue.resolved.is_(False),
            )
        ).one()
        correction_count = (
            self._db.scalar(
                select(func.count(Correction.id)).where(Correction.document_id == document_id)
            )
            or 0
        )
        return DocumentDetailCounts(
            extraction_count=int(extraction_count),
            error_issue_count=int(issue_row.error_count or 0),
            warning_issue_count=int(issue_row.warning_count or 0),
            correction_count=int(correction_count),
        )

    def list_documents(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        status: DocumentStatus | None = None,
        mime: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        supplier: str | None = None,
        needs_review: bool | None = None,
        sort: DocumentSortField = DocumentSortField.CREATED_AT_DESC,
    ) -> tuple[list[DocumentListRow], int]:
        """Return paginated, filtered, sorted documents and total match count."""
        primary_ext = (
            select(
                Extraction.document_id.label("document_id"),
                Extraction.supplier_name.label("supplier_name"),
                Extraction.invoice_number.label("invoice_number"),
                Extraction.invoice_date.label("invoice_date"),
                Extraction.total.label("total"),
                Extraction.currency.label("currency"),
            )
            .where(Extraction.is_current.is_(True), Extraction.invoice_index == 0)
            .subquery("primary_ext")
        )

        issue_counts = (
            select(
                ValidationIssue.document_id.label("document_id"),
                func.sum(
                    case(
                        (ValidationIssue.severity == ValidationSeverity.ERROR.value, 1),
                        else_=0,
                    )
                ).label("error_issue_count"),
                func.sum(
                    case(
                        (ValidationIssue.severity == ValidationSeverity.WARNING.value, 1),
                        else_=0,
                    )
                ).label("warning_issue_count"),
            )
            .where(ValidationIssue.resolved.is_(False))
            .group_by(ValidationIssue.document_id)
            .subquery("issue_counts")
        )

        filters = []
        if status is not None:
            filters.append(Document.status == status.value)
        if needs_review is True:
            filters.append(Document.status == DocumentStatus.NEEDS_REVIEW.value)
        elif needs_review is False:
            filters.append(Document.status != DocumentStatus.NEEDS_REVIEW.value)
        if mime:
            if mime.endswith("/"):
                filters.append(Document.mime_type.startswith(mime))
            else:
                filters.append(Document.mime_type == mime)
        if date_from is not None:
            filters.append(Document.created_at >= datetime.combine(date_from, time.min, tzinfo=UTC))
        if date_to is not None:
            filters.append(Document.created_at <= datetime.combine(date_to, time.max, tzinfo=UTC))
        if supplier:
            filters.append(primary_ext.c.supplier_name.ilike(f"%{supplier}%"))

        where_clause = and_(*filters) if filters else True

        count_stmt = (
            select(func.count(Document.id))
            .select_from(Document)
            .outerjoin(primary_ext, primary_ext.c.document_id == Document.id)
            .where(where_clause)
        )
        total = int(self._db.scalar(count_stmt) or 0)

        order_map = {
            DocumentSortField.CREATED_AT_DESC: desc(Document.created_at),
            DocumentSortField.CREATED_AT_ASC: asc(Document.created_at),
            DocumentSortField.TOTAL_DESC: desc(primary_ext.c.total).nulls_last(),
            DocumentSortField.TOTAL_ASC: asc(primary_ext.c.total).nulls_last(),
            DocumentSortField.INVOICE_DATE_DESC: desc(primary_ext.c.invoice_date).nulls_last(),
            DocumentSortField.INVOICE_DATE_ASC: asc(primary_ext.c.invoice_date).nulls_last(),
            DocumentSortField.FILENAME_ASC: asc(Document.filename),
            DocumentSortField.FILENAME_DESC: desc(Document.filename),
        }
        order_expr = order_map.get(sort, desc(Document.created_at))

        stmt = (
            select(
                Document,
                primary_ext.c.supplier_name,
                primary_ext.c.invoice_number,
                primary_ext.c.invoice_date,
                primary_ext.c.total,
                primary_ext.c.currency,
                func.coalesce(issue_counts.c.error_issue_count, 0).label("error_issue_count"),
                func.coalesce(issue_counts.c.warning_issue_count, 0).label("warning_issue_count"),
            )
            .outerjoin(primary_ext, primary_ext.c.document_id == Document.id)
            .outerjoin(issue_counts, issue_counts.c.document_id == Document.id)
            .where(where_clause)
            .order_by(order_expr, desc(Document.created_at))
            .limit(limit)
            .offset(offset)
        )

        rows = [
            DocumentListRow(
                document=row[0],
                supplier_name=row.supplier_name,
                invoice_number=row.invoice_number,
                invoice_date=row.invoice_date,
                total=row.total,
                currency=row.currency,
                error_issue_count=int(row.error_issue_count or 0),
                warning_issue_count=int(row.warning_issue_count or 0),
            )
            for row in self._db.execute(stmt).all()
        ]
        return rows, total

    def get_pages(self, document_id: UUID) -> list[DocumentPage]:
        """Fetch all pages for a document ordered by page_number."""
        stmt = (
            select(DocumentPage)
            .where(DocumentPage.document_id == document_id)
            .order_by(asc(DocumentPage.page_number))
        )
        return list(self._db.scalars(stmt).all())

    def get_page(self, document_id: UUID, page_number: int) -> DocumentPage | None:
        """Fetch a single 1-based page for a document."""
        stmt = select(DocumentPage).where(
            DocumentPage.document_id == document_id,
            DocumentPage.page_number == page_number,
        )
        return self._db.scalar(stmt)

    def get_events(self, document_id: UUID) -> list[ProcessingEvent]:
        """Fetch processing events for a document ordered chronologically."""
        stmt = (
            select(ProcessingEvent)
            .where(ProcessingEvent.document_id == document_id)
            .order_by(asc(ProcessingEvent.created_at))
        )
        return list(self._db.scalars(stmt).all())

    def list_failed(self, document_ids: list[UUID] | None = None) -> list[Document]:
        """Fetch failed documents, optionally restricted to specific UUIDs."""
        stmt = select(Document).where(Document.status == DocumentStatus.FAILED.value)
        if document_ids is not None:
            stmt = stmt.where(Document.id.in_(document_ids))
        return list(self._db.scalars(stmt).all())

    def get_metrics_snapshot(self) -> dict[str, dict[str, int]]:
        """Aggregate document, page, and validation issue counts for /metrics."""
        doc_rows = self._db.execute(
            select(Document.status, func.count(Document.id)).group_by(Document.status)
        ).all()
        page_rows = self._db.execute(
            select(DocumentPage.method, func.count(DocumentPage.id))
            .where(DocumentPage.method.is_not(None))
            .group_by(DocumentPage.method)
        ).all()
        issue_rows = self._db.execute(
            select(
                ValidationIssue.code, ValidationIssue.severity, func.count(ValidationIssue.id)
            ).group_by(ValidationIssue.code, ValidationIssue.severity)
        ).all()
        return {
            "documents_by_status": {row[0]: int(row[1]) for row in doc_rows},
            "pages_processed_by_method": {row[0]: int(row[1]) for row in page_rows if row[0]},
            "validation_issues_by_code": {row[0]: int(row[2]) for row in issue_rows},
            "validation_issues_by_code_severity": {
                f"{row[0]}|{row[1]}": int(row[2]) for row in issue_rows
            },
        }
