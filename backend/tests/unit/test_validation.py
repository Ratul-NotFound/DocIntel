"""Unit tests for all 10 deterministic validation rules and cross-document verification."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app.core.schemas.common import FieldStatus, ValidationSeverity
from app.core.schemas.cross_verify import CrossVerifyStatus, TargetDocumentKind
from app.core.schemas.extractions import (
    ExtractedField,
    FieldSource,
    InvoiceExtractionSchema,
    LineItemSchema,
)
from app.extraction.base import ExtractionPage
from app.validation.cross_verify import CrossDocInvoiceRecord, cross_verify_documents
from app.validation.decimal_utils import InvalidDecimalError, parse_strict_decimal
from app.validation.duplicate import ExistingInvoiceRecord
from app.validation.rules import validate_invoice


def _field(
    val: object, *, confidence: float = 0.95, status: FieldStatus = FieldStatus.FOUND
) -> ExtractedField:
    return ExtractedField(
        value=val,
        confidence=confidence,
        source=FieldSource(page=1, snippet=f"snippet:{val}") if val is not None else None,
        status=status,
    )


def _valid_invoice() -> InvoiceExtractionSchema:
    return InvoiceExtractionSchema(
        id=uuid4(),
        document_id=uuid4(),
        invoice_index=0,
        invoice_number=_field("INV-2026-0042"),
        invoice_date=_field(date(2026, 11, 15)),
        supplier_name=_field("Acme Corp"),
        customer_name=_field("CareGuide Inc"),
        subtotal=_field(Decimal("1000.00")),
        tax=_field(Decimal("250.00")),
        total=_field(Decimal("1250.00")),
        currency=_field("USD"),
        line_items=[
            LineItemSchema(
                line_index=0,
                description=_field("Cloud Hosting"),
                quantity=_field(Decimal("2")),
                unit_price=_field(Decimal("500.00")),
                line_total=_field(Decimal("1000.00")),
            )
        ],
    )


def test_valid_invoice_passes_with_zero_issues() -> None:
    inv = _valid_invoice()
    res = validate_invoice(inv, today=date(2026, 12, 8))
    assert res.issues == []
    assert res.error_count == 0
    assert res.warning_count == 0
    assert res.needs_review is False


# Rule 1: MISSING_FIELD
def test_rule_1_missing_field() -> None:
    inv = _valid_invoice()
    inv.invoice_number = ExtractedField(
        value=None, confidence=0.0, source=None, status=FieldStatus.MISSING
    )
    inv.currency = ExtractedField(
        value=None, confidence=0.0, source=None, status=FieldStatus.MISSING
    )

    res = validate_invoice(inv, today=date(2026, 12, 8))
    missing_fields = {i.field for i in res.issues if i.code == "MISSING_FIELD"}
    assert missing_fields == {"invoice_number", "currency"}
    assert all(
        i.severity == ValidationSeverity.ERROR for i in res.issues if i.code == "MISSING_FIELD"
    )
    assert res.needs_review is True


# Rule 2: INVALID_NUMBER
def test_rule_2_invalid_number_and_strict_decimal_parser() -> None:
    inv = _valid_invoice()
    # 3 decimal places is invalid for USD (max 2) and negative total is disallowed
    inv.subtotal = _field(Decimal("1000.125"))
    inv.total = _field(Decimal("-1250.00"))

    res = validate_invoice(inv, today=date(2026, 12, 8))
    invalid_num_fields = {i.field for i in res.issues if i.code == "INVALID_NUMBER"}
    assert invalid_num_fields == {"subtotal", "total"}
    assert res.needs_review is True

    # Strict parser rejects floats, NaN, Inf, and ambiguous comma formats
    assert parse_strict_decimal("$1,250.00", max_decimals=2) == Decimal("1250.00")
    assert parse_strict_decimal("1000", max_decimals=0) == Decimal("1000")
    for bad in (12.5, "NaN", "Infinity", "1,23.45", "12,34", "abc", True):
        with pytest.raises(InvalidDecimalError):
            parse_strict_decimal(bad)


# Rule 3: INVALID_DATE
def test_rule_3_invalid_date() -> None:
    ref_today = date(2026, 12, 8)

    inv_old = _valid_invoice()
    inv_old.invoice_date = _field(date(1999, 12, 31))
    res_old = validate_invoice(inv_old, today=ref_today)
    assert any(
        i.code == "INVALID_DATE" and i.severity == ValidationSeverity.ERROR for i in res_old.issues
    )

    inv_future = _valid_invoice()
    inv_future.invoice_date = _field(ref_today + timedelta(days=8))
    res_future = validate_invoice(inv_future, today=ref_today)
    assert any(
        i.code == "INVALID_DATE" and i.severity == ValidationSeverity.ERROR
        for i in res_future.issues
    )

    inv_unparsable = _valid_invoice().model_copy(
        update={
            "invoice_date": ExtractedField.model_construct(
                value="not-a-date", confidence=0.9, source=None, status=FieldStatus.FOUND
            )
        }
    )
    res_bad = validate_invoice(inv_unparsable, today=ref_today)
    assert any(i.code == "INVALID_DATE" for i in res_bad.issues)


# Rule 4: INVALID_CURRENCY
def test_rule_4_invalid_currency() -> None:
    inv = _valid_invoice()
    inv.currency = _field("XYZ")

    res = validate_invoice(inv, today=date(2026, 12, 8))
    issues = [i for i in res.issues if i.code == "INVALID_CURRENCY"]
    assert len(issues) == 1
    assert issues[0].field == "currency"
    assert issues[0].severity == ValidationSeverity.ERROR
    assert res.needs_review is True


# Rule 5: LINE_TOTAL_MISMATCH
def test_rule_5_line_total_mismatch() -> None:
    inv = _valid_invoice()
    # 2 * 500.00 = 1000.00, inject 950.00
    inv.line_items[0].line_total = _field(Decimal("950.00"))
    inv.subtotal = _field(Decimal("950.00"))
    inv.total = _field(Decimal("1200.00"))

    res = validate_invoice(inv, today=date(2026, 12, 8))
    issues = [i for i in res.issues if i.code == "LINE_TOTAL_MISMATCH"]
    assert len(issues) == 1
    assert issues[0].field == "line_items[0].line_total"
    assert res.needs_review is True


# Rule 6: SUBTOTAL_MISMATCH
def test_rule_6_subtotal_mismatch() -> None:
    inv = _valid_invoice()
    # Line total is 1000.00; inject subtotal 900.00 and keep total=1150.00 to isolate rule 6.
    inv.subtotal = _field(Decimal("900.00"))
    inv.total = _field(Decimal("1150.00"))

    res = validate_invoice(inv, today=date(2026, 12, 8))
    codes = [i.code for i in res.issues]
    assert "SUBTOTAL_MISMATCH" in codes
    assert "TOTAL_MISMATCH" not in codes
    assert res.needs_review is True


# Rule 7: TOTAL_MISMATCH
def test_rule_7_total_mismatch() -> None:
    inv = _valid_invoice()
    inv.total = _field(Decimal("1200.00"))

    res = validate_invoice(inv, today=date(2026, 12, 8))
    issues = [i for i in res.issues if i.code == "TOTAL_MISMATCH"]
    assert len(issues) == 1
    assert issues[0].field == "total"
    assert issues[0].details == {"expected": "1250.00", "actual": "1200.00"}
    assert res.needs_review is True


# Rule 8: DUPLICATE_INVOICE
def test_rule_8_duplicate_invoice_by_number_and_by_date_total() -> None:
    inv = _valid_invoice()

    dup_by_num = ExistingInvoiceRecord(
        document_id=uuid4(),
        extraction_id=uuid4(),
        supplier_name="  acme corp ",
        invoice_number="inv-2026-0042",
        invoice_date=date(2026, 10, 1),
        total=Decimal("999.00"),
    )
    res_num = validate_invoice(inv, existing_invoices=[dup_by_num], today=date(2026, 12, 8))
    assert any(
        i.code == "DUPLICATE_INVOICE" and i.field == "invoice_number" for i in res_num.issues
    )

    dup_by_date_total = ExistingInvoiceRecord(
        document_id=uuid4(),
        extraction_id=uuid4(),
        supplier_name="Acme Corp",
        invoice_number="INV-DIFFERENT-99",
        invoice_date=date(2026, 11, 15),
        total=Decimal("1250.00"),
    )
    res_dt = validate_invoice(inv, existing_invoices=[dup_by_date_total], today=date(2026, 12, 8))
    assert any(i.code == "DUPLICATE_INVOICE" and i.field == "total" for i in res_dt.issues)


# Rule 9: LOW_CONFIDENCE (and warning-only non-blocking approval)
def test_rule_9_low_confidence_warning_does_not_block_approval() -> None:
    inv = _valid_invoice()
    inv.supplier_name = _field("Acme Corp", confidence=0.60)

    res = validate_invoice(inv, confidence_threshold=0.75, today=date(2026, 12, 8))
    assert res.warning_count == 1
    assert res.error_count == 0
    assert res.issues[0].code == "LOW_CONFIDENCE"
    assert res.issues[0].severity == ValidationSeverity.WARNING
    # Warnings alone must NOT force needs_review
    assert res.needs_review is False


# Rule 10: CROSS_DOC_MISMATCH + CrossVerifyResponse engine
def test_rule_10_cross_doc_mismatch_and_cross_verify_engine() -> None:
    inv = _valid_invoice()
    peer = CrossDocInvoiceRecord(
        document_id=uuid4(),
        location="sheet:Ledger,row:4",
        invoice_number="INV-2026-0042",
        invoice_date=date(2026, 11, 16),
        supplier_name="Acme Corp",
        total=Decimal("1200.00"),
        currency="USD",
    )

    res = validate_invoice(inv, cross_doc_peers=[peer], today=date(2026, 12, 8))
    cross_issues = [i for i in res.issues if i.code == "CROSS_DOC_MISMATCH"]
    assert {i.field for i in cross_issues} == {"total", "invoice_date"}
    assert res.needs_review is True

    # Explicit cross_verify_documents PDF vs Spreadsheet
    src_doc_id = uuid4()
    tgt_doc_id = uuid4()
    csv_pages = [
        ExtractionPage(
            page_no=1,
            method="spreadsheet",
            sheet_name="Invoices",
            text=(
                "Sheet: Invoices\n"
                "invoice_number,invoice_date,supplier_name,total,currency\n"
                "INV-2026-0042,2026-11-15,Acme Corp,1200.00,USD\n"
            ),
        )
    ]
    cv_resp = cross_verify_documents(
        source_document_id=src_doc_id,
        target_document_id=tgt_doc_id,
        source_invoices=[inv],
        target_kind=TargetDocumentKind.SPREADSHEET,
        target_pages=csv_pages,
        tolerance=Decimal("0.01"),
    )
    assert cv_resp.status == CrossVerifyStatus.MISMATCHED
    assert cv_resp.summary.total_checked == 1
    assert cv_resp.summary.mismatched_count == 1
    assert cv_resp.comparisons[0].target_location == "sheet:Invoices,row:2"
    assert cv_resp.comparisons[0].discrepancies[0].difference == Decimal("50.00")

    # PDF vs PDF matched
    matching_pdf_inv = _valid_invoice()
    cv_matched = cross_verify_documents(
        source_document_id=src_doc_id,
        target_document_id=tgt_doc_id,
        source_invoices=[inv],
        target_kind=TargetDocumentKind.PDF,
        target_invoices=[matching_pdf_inv],
    )
    assert cv_matched.status == CrossVerifyStatus.MATCHED
    assert cv_matched.summary.matched_count == 1


def test_uncertain_required_field_triggers_needs_review_without_errors() -> None:
    inv = _valid_invoice()
    inv.invoice_number = _field("INV-2026-0042", confidence=0.90, status=FieldStatus.UNCERTAIN)

    res = validate_invoice(inv, confidence_threshold=0.75, today=date(2026, 12, 8))
    assert res.error_count == 0
    assert res.warning_count == 0
    assert res.needs_review is True
