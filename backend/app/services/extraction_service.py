"""Service for extraction retrieval, manual corrections, approval, and cross-verification."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import (
    AppError,
    DocumentNotFoundError,
    ExtractionNotFoundError,
    InvalidStateTransitionError,
    ValidationErrorsPresentError,
)
from app.core.schemas.common import DocumentStatus, FieldStatus, ProcessingEventSchema
from app.core.schemas.cross_verify import (
    CrossVerifyRequest,
    CrossVerifyResponse,
    TargetDocumentKind,
)
from app.core.schemas.documents import ApproveDocumentRequest, ApproveDocumentResponse
from app.core.schemas.extractions import (
    CorrectionRequest,
    CorrectionResponse,
    CorrectionSchema,
    DocumentExtractionResponse,
    InvoiceExtractionSchema,
    ValidationIssueSchema,
)
from app.core.state_machine import DocumentStateMachine
from app.db.models import Correction, Extraction, LineItem
from app.db.repositories.documents import SPREADSHEET_MIME_TYPES, DocumentRepository
from app.db.repositories.extractions import (
    ExtractionRepository,
    _safe_currency_col,
    _safe_decimal,
    extraction_to_schema,
)
from app.extraction.base import ExtractionPage
from app.validation.cross_verify import (
    CrossDocInvoiceRecord,
    cross_verify_documents,
    parse_spreadsheet_records,
)
from app.validation.duplicate import ExistingInvoiceRecord
from app.validation.rules import validate_invoice

_TOP_LEVEL_INVOICE_FIELDS = frozenset(
    {
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "subtotal",
        "tax",
        "total",
        "currency",
    }
)
_DECIMAL_INVOICE_FIELDS = frozenset({"subtotal", "tax", "total"})
_DECIMAL_LINE_FIELDS = frozenset({"quantity", "unit_price", "line_total"})
_LINE_PATH_RE = re.compile(r"^line_items\[(\d+)\]\.(description|quantity|unit_price|line_total)$")
_ROW_PREFIX_RE = re.compile(r"^\[row\s+(\d+)\]\s*(.*)$")


def normalize_spreadsheet_page_text(
    text: str,
    metadata_json: dict[str, Any] | None = None,
) -> str:
    """Convert A2 '[row N] col: val' spreadsheet text into clean pipe-delimited rows."""
    raw_lines = [line for line in text.splitlines() if line.strip()]
    if not raw_lines:
        return text

    sheet_banner: str | None = None
    idx = 0
    if raw_lines[0].strip().lower().startswith("sheet:"):
        sheet_banner = raw_lines[0].strip()
        idx = 1

    row_lines: list[tuple[int, str]] = []
    for line in raw_lines[idx:]:
        m = _ROW_PREFIX_RE.match(line.strip())
        if m is None:
            return text
        row_lines.append((int(m.group(1)), m.group(2)))

    if len(row_lines) < 2:
        return text

    header_row_idx = (metadata_json or {}).get("header_row_index")
    header_pos = 0
    if isinstance(header_row_idx, int):
        for pos, (r_num, _) in enumerate(row_lines):
            if r_num == header_row_idx:
                header_pos = pos
                break

    headers = [h.strip() for h in row_lines[header_pos][1].split(" | ")]
    header_set = set(headers)
    out_lines: list[str] = []
    if sheet_banner:
        out_lines.append(sheet_banner)
    out_lines.append(" | ".join(headers))

    for _, body in row_lines[header_pos + 1 :]:
        parts = body.split(" | ")
        row_map: dict[str, str] = {}
        last_key: str | None = None
        for part in parts:
            if ": " in part:
                candidate_key, candidate_val = part.split(": ", 1)
                if candidate_key.strip() in header_set:
                    last_key = candidate_key.strip()
                    row_map[last_key] = candidate_val.strip()
                    continue
            if last_key is not None:
                row_map[last_key] = f"{row_map[last_key]} | {part.strip()}"
        out_lines.append(" | ".join(row_map.get(h, "") for h in headers))

    return "\n".join(out_lines)


def gather_validation_peers(
    db: Session,
    *,
    exclude_document_id: UUID | None = None,
) -> tuple[list[ExistingInvoiceRecord], list[CrossDocInvoiceRecord]]:
    """Load existing invoice and spreadsheet peer records for validation rules."""
    doc_repo = DocumentRepository(db)
    ext_repo = ExtractionRepository(db)

    existing_invoices = ext_repo.list_existing_invoice_records(
        exclude_document_id=exclude_document_id
    )
    cross_peers = ext_repo.list_cross_doc_invoice_records(exclude_document_id=exclude_document_id)

    for sheet_doc in doc_repo.list_spreadsheet_documents(exclude_document_id=exclude_document_id):
        pages = doc_repo.get_pages(sheet_doc.id)
        if not pages:
            continue
        ext_pages = [
            ExtractionPage(
                page_no=page.page_number,
                text=normalize_spreadsheet_page_text(page.text_content or "", page.metadata_json),
                method=page.method or "spreadsheet",
                confidence=float(page.ocr_confidence) if page.ocr_confidence is not None else None,
                sheet_name=page.sheet_name,
            )
            for page in pages
        ]
        cross_peers.extend(parse_spreadsheet_records(ext_pages, document_id=sheet_doc.id))

    return existing_invoices, cross_peers


def _unprocessable(message: str, *, field_path: str) -> AppError:
    return AppError(
        message,
        status_code=422,
        code="UNPROCESSABLE_ENTITY",
        details={"field_path": field_path},
    )


def _parse_correction_value(
    field_name: str,
    raw_value: str | int | Decimal | None,
    *,
    field_path: str,
    is_decimal: bool,
    is_date: bool,
    is_currency: bool,
) -> tuple[Any, Any]:
    """Validate and convert a correction value into (typed_db_value, json_value)."""
    if raw_value is None:
        return None, None

    if is_decimal:
        if isinstance(raw_value, bool):
            raise _unprocessable(
                f"Invalid decimal value for '{field_path}'.", field_path=field_path
            )
        if isinstance(raw_value, str):
            stripped = raw_value.strip()
            if not stripped:
                return None, None
            raw_str = stripped
        else:
            raw_str = str(raw_value)
        try:
            dec = Decimal(raw_str)
        except (InvalidOperation, ValueError) as exc:
            raise _unprocessable(
                f"Invalid decimal value '{raw_value}' for '{field_path}'.",
                field_path=field_path,
            ) from exc
        if not dec.is_finite():
            raise _unprocessable(
                f"Non-finite decimal value for '{field_path}'.",
                field_path=field_path,
            )
        return dec, str(dec)

    if is_date:
        if isinstance(raw_value, date) and not isinstance(raw_value, datetime):
            return raw_value, raw_value.isoformat()
        if isinstance(raw_value, str):
            stripped = raw_value.strip()
            if not stripped:
                return None, None
            try:
                parsed = date.fromisoformat(stripped)
            except ValueError as exc:
                raise _unprocessable(
                    f"Invalid ISO-8601 date '{raw_value}' for '{field_path}'.",
                    field_path=field_path,
                ) from exc
            return parsed, parsed.isoformat()
        raise _unprocessable(f"Invalid date value for '{field_path}'.", field_path=field_path)

    text = str(raw_value).strip()
    if not text:
        return None, None
    if is_currency:
        text = text.upper()
    return text, text


def _target_kind_from_mime(mime_type: str) -> TargetDocumentKind:
    if mime_type == "application/pdf":
        return TargetDocumentKind.PDF
    if mime_type.startswith("image/"):
        return TargetDocumentKind.IMAGE
    if mime_type in SPREADSHEET_MIME_TYPES:
        return TargetDocumentKind.SPREADSHEET
    return TargetDocumentKind.PDF


class ExtractionService:
    """Business service for extractions, manual corrections, approval, and cross-verification."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._doc_repo = DocumentRepository(db)
        self._ext_repo = ExtractionRepository(db)

    def get_document_extraction(self, document_id: UUID) -> DocumentExtractionResponse:
        """Return all extracted invoices, validation issues, events, and corrections."""
        doc = self._doc_repo.get_by_id(document_id)
        if doc is None:
            raise DocumentNotFoundError(
                f"Document {document_id} was not found.",
                details={"document_id": str(document_id)},
            )

        extractions = [
            extraction_to_schema(ext) for ext in self._ext_repo.get_by_document(document_id)
        ]
        issues = [
            ValidationIssueSchema.model_validate(issue)
            for issue in self._ext_repo.get_validation_issues(document_id)
        ]
        events = [
            ProcessingEventSchema.model_validate(ev)
            for ev in self._doc_repo.get_events(document_id)
        ]
        corrections = [
            CorrectionSchema.model_validate(corr)
            for corr in self._ext_repo.get_corrections(document_id)
        ]

        return DocumentExtractionResponse(
            document_id=doc.id,
            status=DocumentStatus(doc.status),
            extractions=extractions,
            validation_issues=issues,
            events=events,
            corrections=corrections,
        )

    def _apply_single_correction(
        self,
        ext: Extraction,
        *,
        field_path: str,
        raw_value: str | int | Decimal | None,
        corrected_by: str,
        reason: str | None,
    ) -> Correction:
        if field_path in _TOP_LEVEL_INVOICE_FIELDS:
            typed_val, json_val = _parse_correction_value(
                field_path,
                raw_value,
                field_path=field_path,
                is_decimal=field_path in _DECIMAL_INVOICE_FIELDS,
                is_date=field_path == "invoice_date",
                is_currency=field_path == "currency",
            )
            fields_copy = dict(ext.fields_json or {})
            field_entry = dict(fields_copy.get(field_path) or {})
            old_val = field_entry.get("value")

            field_entry["value"] = json_val
            field_entry["confidence"] = 1.0 if typed_val is not None else 0.0
            field_entry["status"] = (
                FieldStatus.FOUND.value if typed_val is not None else FieldStatus.MISSING.value
            )
            fields_copy[field_path] = field_entry
            ext.fields_json = fields_copy

            if field_path == "currency":
                ext.currency = _safe_currency_col(typed_val)
            elif field_path in _DECIMAL_INVOICE_FIELDS:
                setattr(ext, field_path, _safe_decimal(typed_val))
            else:
                setattr(ext, field_path, typed_val)

            return Correction(
                document_id=ext.document_id,
                extraction_id=ext.id,
                field_path=field_path,
                old_value=old_val,
                new_value=json_val,
                corrected_by=corrected_by,
                reason=reason,
            )

        match = _LINE_PATH_RE.match(field_path)
        if match is None:
            raise _unprocessable(
                f"Unsupported correction field_path '{field_path}'.",
                field_path=field_path,
            )

        line_index = int(match.group(1))
        li_field = match.group(2)
        target_li: LineItem | None = next(
            (li for li in ext.line_items if li.line_index == line_index),
            None,
        )
        if target_li is None:
            raise _unprocessable(
                f"Line item index {line_index} does not exist on extraction {ext.id}.",
                field_path=field_path,
            )

        typed_val, json_val = _parse_correction_value(
            li_field,
            raw_value,
            field_path=field_path,
            is_decimal=li_field in _DECIMAL_LINE_FIELDS,
            is_date=False,
            is_currency=False,
        )
        li_fields_copy = dict(target_li.fields_json or {})
        field_entry = dict(li_fields_copy.get(li_field) or {})
        old_val = field_entry.get("value")

        field_entry["value"] = json_val
        field_entry["confidence"] = 1.0 if typed_val is not None else 0.0
        field_entry["status"] = (
            FieldStatus.FOUND.value if typed_val is not None else FieldStatus.MISSING.value
        )
        li_fields_copy[li_field] = field_entry
        target_li.fields_json = li_fields_copy

        if li_field in _DECIMAL_LINE_FIELDS:
            setattr(target_li, li_field, _safe_decimal(typed_val))
        else:
            setattr(target_li, li_field, typed_val)

        return Correction(
            document_id=ext.document_id,
            extraction_id=ext.id,
            field_path=field_path,
            old_value=old_val,
            new_value=json_val,
            corrected_by=corrected_by,
            reason=reason,
        )

    def apply_corrections(
        self,
        document_id: UUID,
        request: CorrectionRequest,
    ) -> CorrectionResponse:
        """Apply manual edits to an extraction, log audit rows, and re-run validation."""
        doc = self._doc_repo.get_by_id(document_id)
        if doc is None:
            raise DocumentNotFoundError(
                f"Document {document_id} was not found.",
                details={"document_id": str(document_id)},
            )

        if request.extraction_id is not None:
            ext = self._ext_repo.get_by_id(request.extraction_id, document_id=document_id)
        else:
            ext = self._ext_repo.get_by_document_and_index(document_id, request.invoice_index)

        if ext is None:
            raise ExtractionNotFoundError(
                f"Extraction for document {document_id} was not found.",
                details={
                    "document_id": str(document_id),
                    "extraction_id": (
                        str(request.extraction_id) if request.extraction_id else None
                    ),
                    "invoice_index": request.invoice_index,
                },
            )

        applied_rows: list[Correction] = []
        for item in request.corrections:
            corr_row = self._apply_single_correction(
                ext,
                field_path=item.field_path,
                raw_value=item.value,
                corrected_by=request.corrected_by,
                reason=request.reason,
            )
            applied_rows.append(corr_row)

        # Recompute overall_confidence across present top-level fields
        confs = [
            float((ext.fields_json.get(name) or {}).get("confidence", 0.0))
            for name in _TOP_LEVEL_INVOICE_FIELDS
            if (ext.fields_json.get(name) or {}).get("value") is not None
        ]
        ext.overall_confidence = Decimal(str(round(sum(confs) / len(confs), 4))) if confs else None
        ext.updated_at = datetime.now(UTC)
        self._db.flush()

        saved_corrections = self._ext_repo.add_corrections(applied_rows)

        # Re-run validation across all current extractions of this document
        existing_invoices, cross_peers = gather_validation_peers(
            self._db, exclude_document_id=document_id
        )
        all_extractions = self._ext_repo.get_by_document(document_id)
        all_issues: list[ValidationIssueSchema] = []
        any_needs_review = False
        total_errors = 0
        total_warnings = 0

        for ext_row in all_extractions:
            schema_inv = extraction_to_schema(ext_row)
            val_res = validate_invoice(
                schema_inv,
                existing_invoices=existing_invoices,
                cross_doc_peers=cross_peers,
                confidence_threshold=self._settings.confidence_threshold,
            )
            all_issues.extend(val_res.issues)
            any_needs_review = any_needs_review or val_res.needs_review
            total_errors += val_res.error_count
            total_warnings += val_res.warning_count

        persisted_issues = self._ext_repo.replace_validation_issues(document_id, all_issues)

        current_status = DocumentStatus(doc.status)
        if current_status == DocumentStatus.EXTRACTED:
            DocumentStateMachine.transition(
                self._db,
                doc,
                DocumentStatus.VALIDATED,
                stage="manual_correction_validate",
                details={"error_count": total_errors, "warning_count": total_warnings},
            )
            if any_needs_review:
                DocumentStateMachine.transition(
                    self._db,
                    doc,
                    DocumentStatus.NEEDS_REVIEW,
                    stage="review_flag",
                    details={"error_count": total_errors},
                )
        elif current_status == DocumentStatus.VALIDATED and any_needs_review:
            DocumentStateMachine.transition(
                self._db,
                doc,
                DocumentStatus.NEEDS_REVIEW,
                stage="manual_correction",
                details={
                    "correction_count": len(saved_corrections),
                    "corrected_by": request.corrected_by,
                    "error_count": total_errors,
                    "warning_count": total_warnings,
                },
            )
        else:
            DocumentStateMachine.record_event(
                self._db,
                doc,
                stage="manual_correction",
                details={
                    "correction_count": len(saved_corrections),
                    "corrected_by": request.corrected_by,
                    "error_count": total_errors,
                    "warning_count": total_warnings,
                },
            )

        doc.updated_at = datetime.now(UTC)
        self._db.commit()

        refreshed_ext = self._ext_repo.get_by_id(ext.id)
        assert refreshed_ext is not None

        return CorrectionResponse(
            document_id=doc.id,
            status=DocumentStatus(doc.status),
            extraction=extraction_to_schema(refreshed_ext),
            validation_issues=[
                ValidationIssueSchema.model_validate(issue) for issue in persisted_issues
            ],
            applied_corrections=[
                CorrectionSchema.model_validate(corr) for corr in saved_corrections
            ],
        )

    def approve_document(
        self,
        document_id: UUID,
        request: ApproveDocumentRequest,
    ) -> ApproveDocumentResponse:
        """Transition a validated or needs_review document to approved."""
        doc = self._doc_repo.get_by_id(document_id)
        if doc is None:
            raise DocumentNotFoundError(
                f"Document {document_id} was not found.",
                details={"document_id": str(document_id)},
            )

        current_status = DocumentStatus(doc.status)
        if current_status not in {DocumentStatus.VALIDATED, DocumentStatus.NEEDS_REVIEW}:
            raise InvalidStateTransitionError(
                f"Document {document_id} cannot be approved from status '{current_status.value}'.",
                details={
                    "document_id": str(document_id),
                    "current_status": current_status.value,
                },
            )

        unresolved_errors = self._ext_repo.count_unresolved_errors(document_id)
        if unresolved_errors > 0 and not request.force:
            raise ValidationErrorsPresentError(
                f"Cannot approve document {document_id}: {unresolved_errors} unresolved "
                "error-severity validation issue(s) remain.",
                details={
                    "document_id": str(document_id),
                    "error_issue_count": unresolved_errors,
                },
            )

        approved_at = datetime.now(UTC)
        doc.approved_by = request.approved_by
        doc.approved_at = approved_at
        DocumentStateMachine.transition(
            self._db,
            doc,
            DocumentStatus.APPROVED,
            stage="manual_approve",
            details={
                "approved_by": request.approved_by,
                "force": request.force,
                "notes": request.notes,
            },
        )
        self._db.commit()
        self._db.refresh(doc)

        return ApproveDocumentResponse(
            id=doc.id,
            status=DocumentStatus(doc.status),
            approved_by=doc.approved_by or request.approved_by,
            approved_at=doc.approved_at or approved_at,
        )

    def cross_verify(self, request: CrossVerifyRequest) -> CrossVerifyResponse:
        """Cross-verify source document extractions against a target PDF, image, or spreadsheet."""
        source_doc = self._doc_repo.get_by_id(request.source_document_id)
        if source_doc is None:
            raise DocumentNotFoundError(
                f"Source document {request.source_document_id} was not found.",
                details={"document_id": str(request.source_document_id)},
            )

        target_doc = self._doc_repo.get_by_id(request.target_document_id)
        if target_doc is None:
            raise DocumentNotFoundError(
                f"Target document {request.target_document_id} was not found.",
                details={"document_id": str(request.target_document_id)},
            )

        source_exts = self._ext_repo.get_by_document(source_doc.id)
        if not source_exts:
            raise InvalidStateTransitionError(
                f"Source document {source_doc.id} has no extracted invoices yet.",
                details={
                    "document_id": str(source_doc.id),
                    "status": source_doc.status,
                },
            )
        source_invoices: list[InvoiceExtractionSchema] = [
            extraction_to_schema(ext) for ext in source_exts
        ]

        target_kind = _target_kind_from_mime(target_doc.mime_type)
        if target_kind == TargetDocumentKind.SPREADSHEET:
            target_db_pages = self._doc_repo.get_pages(target_doc.id)
            if not target_db_pages:
                raise InvalidStateTransitionError(
                    f"Target spreadsheet {target_doc.id} has not been parsed yet.",
                    details={
                        "document_id": str(target_doc.id),
                        "status": target_doc.status,
                    },
                )
            target_ext_pages = [
                ExtractionPage(
                    page_no=page.page_number,
                    text=normalize_spreadsheet_page_text(
                        page.text_content or "", page.metadata_json
                    ),
                    method=page.method or "spreadsheet",
                    confidence=(
                        float(page.ocr_confidence) if page.ocr_confidence is not None else None
                    ),
                    sheet_name=page.sheet_name,
                )
                for page in target_db_pages
            ]
            return cross_verify_documents(
                source_document_id=source_doc.id,
                target_document_id=target_doc.id,
                source_invoices=source_invoices,
                target_kind=target_kind,
                target_pages=target_ext_pages,
                tolerance=request.tolerance,
                match_on=request.match_on,
            )

        target_exts = self._ext_repo.get_by_document(target_doc.id)
        if not target_exts:
            raise InvalidStateTransitionError(
                f"Target document {target_doc.id} has no extracted invoices yet.",
                details={
                    "document_id": str(target_doc.id),
                    "status": target_doc.status,
                },
            )
        target_invoices = [extraction_to_schema(ext) for ext in target_exts]
        return cross_verify_documents(
            source_document_id=source_doc.id,
            target_document_id=target_doc.id,
            source_invoices=source_invoices,
            target_kind=target_kind,
            target_invoices=target_invoices,
            tolerance=request.tolerance,
            match_on=request.match_on,
        )
