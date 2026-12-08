"""Parameterized SQLAlchemy repository for documents, pages, and processing events."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import and_, asc, case, delete, desc, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.schemas.common import DocumentStatus, PageStatus, ValidationSeverity
from app.core.schemas.documents import DocumentSortField
from app.db.models import (
    Chunk,
    Correction,
    Document,
    DocumentPage,
    Extraction,
    ProcessingEvent,
    ValidationIssue,
)

SPREADSHEET_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
        "text/csv",
    }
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


@dataclass(frozen=True)
class ReviewQueueRow:
    """Aggregated needs_review document row with top unresolved issues."""

    document: Document
    supplier_name: str | None
    invoice_number: str | None
    invoice_date: date | None
    total: Decimal | None
    currency: str | None
    error_issue_count: int
    warning_issue_count: int
    top_issues: list[ValidationIssue]


def _percentile(sorted_values: list[int], pct: float) -> float:
    """Compute linear-interpolated percentile from a non-empty sorted integer list."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = (len(sorted_values) - 1) * pct
    low = int(pos)
    high = min(low + 1, len(sorted_values) - 1)
    frac = pos - low
    return round(sorted_values[low] + (sorted_values[high] - sorted_values[low]) * frac, 2)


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

    def clear_processing_artifacts(
        self,
        document_id: UUID,
        *,
        clear_pages: bool = True,
    ) -> None:
        """Delete derived validation issues, chunks, and optionally pages for idempotency."""
        self._db.execute(delete(ValidationIssue).where(ValidationIssue.document_id == document_id))
        self._db.execute(delete(Chunk).where(Chunk.document_id == document_id))
        if clear_pages:
            self._db.execute(delete(DocumentPage).where(DocumentPage.document_id == document_id))
        self._db.flush()

    def init_pending_pages(self, document_id: UUID, total_pages: int) -> None:
        """Pre-create pending document_pages rows and set pages_total/pages_done."""
        self._db.execute(delete(DocumentPage).where(DocumentPage.document_id == document_id))
        if total_pages > 0:
            rows = [
                DocumentPage(
                    document_id=document_id,
                    page_number=page_no,
                    status=PageStatus.PENDING.value,
                    low_quality=False,
                )
                for page_no in range(1, total_pages + 1)
            ]
            self._db.add_all(rows)
        self._db.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(
                pages_total=total_pages,
                pages_done=0,
                updated_at=datetime.now(UTC),
            )
        )
        self._db.flush()

    def upsert_page(
        self,
        *,
        document_id: UUID,
        page_number: int,
        status: PageStatus,
        method: str | None,
        ocr_confidence: Decimal | None,
        low_quality: bool,
        text_content: str | None,
        image_path: str | None = None,
        sheet_name: str | None = None,
        metadata_json: dict[str, Any] | None = None,
        error_code: str | None = None,
        duration_ms: int | None = None,
    ) -> DocumentPage:
        """Idempotently insert or update a single document_pages row."""
        bind = self._db.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            stmt = (
                pg_insert(DocumentPage)
                .values(
                    document_id=document_id,
                    page_number=page_number,
                    status=status.value,
                    method=method,
                    ocr_confidence=ocr_confidence,
                    low_quality=low_quality,
                    text_content=text_content,
                    image_path=image_path,
                    sheet_name=sheet_name,
                    metadata_json=metadata_json,
                    error_code=error_code,
                    duration_ms=duration_ms,
                )
                .on_conflict_do_update(
                    index_elements=["document_id", "page_number"],
                    set_={
                        "status": status.value,
                        "method": method,
                        "ocr_confidence": ocr_confidence,
                        "low_quality": low_quality,
                        "text_content": text_content,
                        "image_path": image_path,
                        "sheet_name": sheet_name,
                        "metadata_json": metadata_json,
                        "error_code": error_code,
                        "duration_ms": duration_ms,
                    },
                )
            )
            self._db.execute(stmt)
            self._db.flush()
            page = self.get_page(document_id, page_number)
            assert page is not None
            return page

        existing = self.get_page(document_id, page_number)
        if existing is not None:
            existing.status = status.value
            existing.method = method
            existing.ocr_confidence = ocr_confidence
            existing.low_quality = low_quality
            existing.text_content = text_content
            existing.image_path = image_path
            existing.sheet_name = sheet_name
            existing.metadata_json = metadata_json
            existing.error_code = error_code
            existing.duration_ms = duration_ms
            self._db.flush()
            return existing

        page = DocumentPage(
            document_id=document_id,
            page_number=page_number,
            status=status.value,
            method=method,
            ocr_confidence=ocr_confidence,
            low_quality=low_quality,
            text_content=text_content,
            image_path=image_path,
            sheet_name=sheet_name,
            metadata_json=metadata_json,
            error_code=error_code,
            duration_ms=duration_ms,
        )
        self._db.add(page)
        self._db.flush()
        return page

    def sync_pages_done(self, document_id: UUID) -> int:
        """Atomically recompute and persist documents.pages_done from finished pages."""
        terminal_statuses = (
            PageStatus.COMPLETED.value,
            PageStatus.LOW_QUALITY.value,
            PageStatus.FAILED.value,
        )
        done_count_subq = (
            select(func.count(DocumentPage.id))
            .where(
                DocumentPage.document_id == document_id,
                DocumentPage.status.in_(terminal_statuses),
            )
            .scalar_subquery()
        )
        self._db.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(pages_done=done_count_subq, updated_at=datetime.now(UTC))
        )
        self._db.flush()
        done_val = self._db.scalar(select(Document.pages_done).where(Document.id == document_id))
        return int(done_val or 0)

    def get_pages_batch(
        self,
        document_id: UUID,
        *,
        after_page: int = 0,
        limit: int = 20,
    ) -> list[DocumentPage]:
        """Fetch pages using keyset pagination so large PDFs stay memory-bounded."""
        stmt = (
            select(DocumentPage)
            .where(
                DocumentPage.document_id == document_id,
                DocumentPage.page_number > after_page,
            )
            .order_by(asc(DocumentPage.page_number))
            .limit(limit)
        )
        return list(self._db.scalars(stmt).all())

    def list_spreadsheet_documents(
        self,
        *,
        exclude_document_id: UUID | None = None,
    ) -> list[Document]:
        """Fetch non-failed spreadsheet documents for cross-document validation."""
        stmt = select(Document).where(
            Document.status != DocumentStatus.FAILED.value,
            Document.mime_type.in_(SPREADSHEET_MIME_TYPES),
        )
        if exclude_document_id is not None:
            stmt = stmt.where(Document.id != exclude_document_id)
        return list(self._db.scalars(stmt).all())

    def list_review_queue(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        sort: str = "created_at:asc",
        issues_per_doc: int = 5,
    ) -> tuple[list[ReviewQueueRow], int]:
        """Return paginated needs_review documents with unresolved top issues."""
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

        total = int(
            self._db.scalar(
                select(func.count(Document.id)).where(
                    Document.status == DocumentStatus.NEEDS_REVIEW.value
                )
            )
            or 0
        )

        order_expr = (
            desc(Document.created_at) if sort == "created_at:desc" else asc(Document.created_at)
        )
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
            .where(Document.status == DocumentStatus.NEEDS_REVIEW.value)
            .order_by(order_expr)
            .limit(limit)
            .offset(offset)
        )
        raw_rows = self._db.execute(stmt).all()
        doc_ids = [row[0].id for row in raw_rows]

        issues_by_doc: dict[UUID, list[ValidationIssue]] = defaultdict(list)
        if doc_ids:
            severity_rank = case(
                (ValidationIssue.severity == ValidationSeverity.ERROR.value, 0),
                else_=1,
            )
            issue_stmt = (
                select(ValidationIssue)
                .where(
                    ValidationIssue.document_id.in_(doc_ids),
                    ValidationIssue.resolved.is_(False),
                )
                .order_by(severity_rank, asc(ValidationIssue.created_at))
            )
            for issue in self._db.scalars(issue_stmt).all():
                bucket = issues_by_doc[issue.document_id]
                if len(bucket) < issues_per_doc:
                    bucket.append(issue)

        rows = [
            ReviewQueueRow(
                document=row[0],
                supplier_name=row.supplier_name,
                invoice_number=row.invoice_number,
                invoice_date=row.invoice_date,
                total=row.total,
                currency=row.currency,
                error_issue_count=int(row.error_issue_count or 0),
                warning_issue_count=int(row.warning_issue_count or 0),
                top_issues=issues_by_doc.get(row[0].id, []),
            )
            for row in raw_rows
        ]
        return rows, total

    def get_metrics_snapshot(self) -> dict[str, Any]:
        """Aggregate document, page, queue, latency, cache, and error metrics for /metrics."""
        doc_rows = self._db.execute(
            select(Document.status, func.count(Document.id)).group_by(Document.status)
        ).all()
        docs_by_status = {row[0]: int(row[1]) for row in doc_rows}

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
        issues_by_code: dict[str, int] = defaultdict(int)
        issues_by_code_severity: dict[str, int] = {}
        for code, severity, cnt in issue_rows:
            issues_by_code[code] += int(cnt)
            issues_by_code_severity[f"{code}|{severity}"] = int(cnt)

        error_rows = self._db.execute(
            select(Document.error_code, func.count(Document.id))
            .where(Document.error_code.is_not(None))
            .group_by(Document.error_code)
        ).all()
        error_codes = {row[0]: int(row[1]) for row in error_rows if row[0]}

        duration_rows = self._db.execute(
            select(ProcessingEvent.stage, ProcessingEvent.duration_ms).where(
                ProcessingEvent.duration_ms.is_not(None)
            )
        ).all()
        stage_buckets: dict[str, list[int]] = defaultdict(list)
        for stage, dur in duration_rows:
            if stage and dur is not None:
                stage_buckets[stage].append(int(dur))

        stage_durations_ms: dict[str, dict[str, float | int]] = {}
        for stage, vals in sorted(stage_buckets.items()):
            sorted_vals = sorted(vals)
            stage_durations_ms[stage] = {
                "count": len(sorted_vals),
                "sum_ms": sum(sorted_vals),
                "p50_ms": _percentile(sorted_vals, 0.50),
                "p95_ms": _percentile(sorted_vals, 0.95),
            }

        extract_details_rows = self._db.scalars(
            select(ProcessingEvent.details).where(
                ProcessingEvent.stage == "extract",
                ProcessingEvent.details.is_not(None),
            )
        ).all()
        cache_hits = 0
        cache_misses = 0
        for details in extract_details_rows:
            if isinstance(details, dict) and "cache_hit" in details:
                if details["cache_hit"]:
                    cache_hits += 1
                else:
                    cache_misses += 1

        queue_stats = {
            "queued": docs_by_status.get(DocumentStatus.QUEUED.value, 0),
            "processing": docs_by_status.get(DocumentStatus.PROCESSING.value, 0),
            "needs_review": docs_by_status.get(DocumentStatus.NEEDS_REVIEW.value, 0),
            "failed": docs_by_status.get(DocumentStatus.FAILED.value, 0),
        }

        return {
            "documents_by_status": docs_by_status,
            "pages_processed_by_method": {row[0]: int(row[1]) for row in page_rows if row[0]},
            "validation_issues_by_code": dict(issues_by_code),
            "validation_issues_by_code_severity": issues_by_code_severity,
            "error_codes": error_codes,
            "queue_stats": queue_stats,
            "stage_durations_ms": stage_durations_ms,
            "llm_cache_hits": cache_hits,
            "llm_cache_misses": cache_misses,
        }
