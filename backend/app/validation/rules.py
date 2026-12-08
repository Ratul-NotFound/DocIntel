"""Deterministic 10-rule invoice validation engine."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from app.core.schemas.common import FieldStatus, ValidationSeverity
from app.core.schemas.extractions import (
    ExtractedField,
    InvoiceExtractionSchema,
    ValidationIssueSchema,
)
from app.validation.cross_verify import CrossDocInvoiceRecord, check_cross_doc_mismatches
from app.validation.decimal_utils import (
    ISO_4217_CURRENCIES,
    InvalidDecimalError,
    get_currency_decimals,
    parse_strict_decimal,
)
from app.validation.duplicate import ExistingInvoiceRecord, check_duplicate_issues

REQUIRED_FIELDS: tuple[str, ...] = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "total",
    "currency",
)

MIN_INVOICE_DATE = date(2000, 1, 1)
DEFAULT_TOLERANCE = Decimal("0.01")


@dataclass(frozen=True)
class ValidationResult:
    """Outcome of running deterministic validation rules on an invoice."""

    issues: list[ValidationIssueSchema]
    needs_review: bool
    error_count: int
    warning_count: int


def _new_issue(
    *,
    extraction_id: Any,
    code: str,
    severity: ValidationSeverity,
    field: str | None,
    message: str,
    details: dict[str, Any] | None = None,
) -> ValidationIssueSchema:
    return ValidationIssueSchema(
        id=uuid4(),
        extraction_id=extraction_id,
        code=code,
        severity=severity,
        field=field,
        message=message,
        details=details,
        resolved=False,
        created_at=datetime.now(UTC),
    )


def _is_missing_value(val: Any) -> bool:
    if val is None:
        return True
    return isinstance(val, str) and not val.strip()


def validate_invoice(
    invoice: InvoiceExtractionSchema,
    *,
    existing_invoices: Sequence[ExistingInvoiceRecord] = (),
    cross_doc_peers: Sequence[CrossDocInvoiceRecord] = (),
    confidence_threshold: float = 0.75,
    tolerance: Decimal = DEFAULT_TOLERANCE,
    today: date | None = None,
) -> ValidationResult:
    """Execute all 10 validation rules and compute needs_review status."""
    issues: list[ValidationIssueSchema] = []
    ref_today = today or date.today()
    max_future_date = ref_today + timedelta(days=7)

    # Rule 1: MISSING_FIELD
    for req_field in REQUIRED_FIELDS:
        ef: ExtractedField = getattr(invoice, req_field)
        if _is_missing_value(ef.value):
            issues.append(
                _new_issue(
                    extraction_id=invoice.id,
                    code="MISSING_FIELD",
                    severity=ValidationSeverity.ERROR,
                    field=req_field,
                    message=f"Required field '{req_field}' is missing.",
                    details={"status": ef.status.value},
                )
            )

    # Rule 4: INVALID_CURRENCY (evaluated early so currency precision is known)
    currency_val = invoice.currency.value
    valid_currency_code: str | None = None
    if currency_val is not None and str(currency_val).strip():
        normalized_ccy = str(currency_val).strip().upper()
        if len(normalized_ccy) != 3 or normalized_ccy not in ISO_4217_CURRENCIES:
            issues.append(
                _new_issue(
                    extraction_id=invoice.id,
                    code="INVALID_CURRENCY",
                    severity=ValidationSeverity.ERROR,
                    field="currency",
                    message=f"Currency '{currency_val}' is not a valid ISO 4217 code.",
                    details={"value": str(currency_val)},
                )
            )
        else:
            valid_currency_code = normalized_ccy

    money_max_decimals = get_currency_decimals(valid_currency_code)

    # Rule 2: INVALID_NUMBER (monetary fields and line item quantities/amounts)
    parsed_money: dict[str, Decimal] = {}
    for money_field in ("subtotal", "tax", "total"):
        ef = getattr(invoice, money_field)
        if ef.value is None:
            continue
        try:
            parsed_money[money_field] = parse_strict_decimal(
                ef.value,
                allow_negative=False,
                max_decimals=money_max_decimals,
            )
        except InvalidDecimalError as exc:
            issues.append(
                _new_issue(
                    extraction_id=invoice.id,
                    code="INVALID_NUMBER",
                    severity=ValidationSeverity.ERROR,
                    field=money_field,
                    message=f"Invalid numeric value for '{money_field}': {exc}",
                    details={"value": str(ef.value), "max_decimals": money_max_decimals},
                )
            )

    parsed_line_items: list[tuple[int, Decimal | None, Decimal | None, Decimal | None]] = []
    for item in invoice.line_items:
        qty_dec: Decimal | None = None
        unit_dec: Decimal | None = None
        lt_dec: Decimal | None = None

        if item.quantity.value is not None:
            try:
                qty_dec = parse_strict_decimal(
                    item.quantity.value,
                    allow_negative=False,
                    max_decimals=4,
                )
            except InvalidDecimalError as exc:
                issues.append(
                    _new_issue(
                        extraction_id=invoice.id,
                        code="INVALID_NUMBER",
                        severity=ValidationSeverity.ERROR,
                        field=f"line_items[{item.line_index}].quantity",
                        message=f"Invalid quantity on line {item.line_index}: {exc}",
                        details={"value": str(item.quantity.value)},
                    )
                )

        if item.unit_price.value is not None:
            try:
                unit_dec = parse_strict_decimal(
                    item.unit_price.value,
                    allow_negative=False,
                    max_decimals=money_max_decimals,
                )
            except InvalidDecimalError as exc:
                issues.append(
                    _new_issue(
                        extraction_id=invoice.id,
                        code="INVALID_NUMBER",
                        severity=ValidationSeverity.ERROR,
                        field=f"line_items[{item.line_index}].unit_price",
                        message=f"Invalid unit_price on line {item.line_index}: {exc}",
                        details={"value": str(item.unit_price.value)},
                    )
                )

        if item.line_total.value is not None:
            try:
                lt_dec = parse_strict_decimal(
                    item.line_total.value,
                    allow_negative=False,
                    max_decimals=money_max_decimals,
                )
            except InvalidDecimalError as exc:
                issues.append(
                    _new_issue(
                        extraction_id=invoice.id,
                        code="INVALID_NUMBER",
                        severity=ValidationSeverity.ERROR,
                        field=f"line_items[{item.line_index}].line_total",
                        message=f"Invalid line_total on line {item.line_index}: {exc}",
                        details={"value": str(item.line_total.value)},
                    )
                )

        parsed_line_items.append((item.line_index, qty_dec, unit_dec, lt_dec))

    # Rule 3: INVALID_DATE
    raw_date = invoice.invoice_date.value
    if raw_date is not None:
        parsed_date: date | None = None
        if isinstance(raw_date, datetime):
            parsed_date = raw_date.date()
        elif isinstance(raw_date, date):
            parsed_date = raw_date
        elif isinstance(raw_date, str):
            try:
                parsed_date = date.fromisoformat(raw_date.strip())
            except ValueError:
                parsed_date = None

        if parsed_date is None:
            issues.append(
                _new_issue(
                    extraction_id=invoice.id,
                    code="INVALID_DATE",
                    severity=ValidationSeverity.ERROR,
                    field="invoice_date",
                    message=f"Invoice date '{raw_date}' is not a valid ISO 8601 date.",
                    details={"value": str(raw_date)},
                )
            )
        elif parsed_date < MIN_INVOICE_DATE or parsed_date > max_future_date:
            issues.append(
                _new_issue(
                    extraction_id=invoice.id,
                    code="INVALID_DATE",
                    severity=ValidationSeverity.ERROR,
                    field="invoice_date",
                    message=(
                        f"Invoice date '{parsed_date.isoformat()}' is outside allowed range "
                        f"[{MIN_INVOICE_DATE.isoformat()}, {max_future_date.isoformat()}]."
                    ),
                    details={
                        "value": parsed_date.isoformat(),
                        "min_date": MIN_INVOICE_DATE.isoformat(),
                        "max_date": max_future_date.isoformat(),
                    },
                )
            )

    # Rule 5: LINE_TOTAL_MISMATCH
    for line_idx, qty_dec, unit_dec, lt_dec in parsed_line_items:
        if qty_dec is not None and unit_dec is not None and lt_dec is not None:
            expected_lt = qty_dec * unit_dec
            if abs(expected_lt - lt_dec) > tolerance:
                issues.append(
                    _new_issue(
                        extraction_id=invoice.id,
                        code="LINE_TOTAL_MISMATCH",
                        severity=ValidationSeverity.ERROR,
                        field=f"line_items[{line_idx}].line_total",
                        message=(
                            f"Line {line_idx}: quantity ({qty_dec}) * unit_price ({unit_dec}) = "
                            f"{expected_lt} does not equal line_total ({lt_dec})."
                        ),
                        details={"expected": str(expected_lt), "actual": str(lt_dec)},
                    )
                )

    # Rule 6: SUBTOTAL_MISMATCH
    subtotal_dec = parsed_money.get("subtotal")
    if subtotal_dec is not None and parsed_line_items:
        line_totals = [lt for _, _, _, lt in parsed_line_items if lt is not None]
        if len(line_totals) == len(parsed_line_items):
            sum_lines = sum(line_totals, Decimal("0"))
            if abs(sum_lines - subtotal_dec) > tolerance:
                issues.append(
                    _new_issue(
                        extraction_id=invoice.id,
                        code="SUBTOTAL_MISMATCH",
                        severity=ValidationSeverity.ERROR,
                        field="subtotal",
                        message=(
                            f"Sum of line_items ({sum_lines}) does not equal "
                            f"subtotal ({subtotal_dec})."
                        ),
                        details={"expected": str(sum_lines), "actual": str(subtotal_dec)},
                    )
                )

    # Rule 7: TOTAL_MISMATCH
    total_dec = parsed_money.get("total")
    if subtotal_dec is not None and total_dec is not None:
        tax_dec = parsed_money.get("tax")
        tax_invalid = invoice.tax.value is not None and tax_dec is None
        if not tax_invalid:
            expected_total = subtotal_dec + (tax_dec if tax_dec is not None else Decimal("0"))
            if abs(expected_total - total_dec) > tolerance:
                issues.append(
                    _new_issue(
                        extraction_id=invoice.id,
                        code="TOTAL_MISMATCH",
                        severity=ValidationSeverity.ERROR,
                        field="total",
                        message=(
                            f"Subtotal ({subtotal_dec}) + Tax ({tax_dec or Decimal('0')}) "
                            f"does not equal Total ({total_dec})."
                        ),
                        details={"expected": str(expected_total), "actual": str(total_dec)},
                    )
                )

    # Rule 8: DUPLICATE_INVOICE
    if existing_invoices:
        issues.extend(check_duplicate_issues(invoice, existing_invoices))

    # Rule 9: LOW_CONFIDENCE (warning; required fields below confidence_threshold)
    for req_field in REQUIRED_FIELDS:
        ef = getattr(invoice, req_field)
        if ef.status != FieldStatus.MISSING and ef.confidence < confidence_threshold:
            issues.append(
                _new_issue(
                    extraction_id=invoice.id,
                    code="LOW_CONFIDENCE",
                    severity=ValidationSeverity.WARNING,
                    field=req_field,
                    message=(
                        f"Required field '{req_field}' confidence ({ef.confidence:.2f}) "
                        f"is below threshold ({confidence_threshold:.2f})."
                    ),
                    details={
                        "confidence": ef.confidence,
                        "threshold": confidence_threshold,
                    },
                )
            )

    # Rule 10: CROSS_DOC_MISMATCH
    if cross_doc_peers:
        issues.extend(check_cross_doc_mismatches(invoice, cross_doc_peers, tolerance=tolerance))

    error_count = sum(
        1 for i in issues if i.severity == ValidationSeverity.ERROR and not i.resolved
    )
    warning_count = sum(
        1 for i in issues if i.severity == ValidationSeverity.WARNING and not i.resolved
    )
    has_uncertain_required = any(
        getattr(invoice, req_field).status == FieldStatus.UNCERTAIN for req_field in REQUIRED_FIELDS
    )
    needs_review = error_count > 0 or has_uncertain_required

    return ValidationResult(
        issues=issues,
        needs_review=needs_review,
        error_count=error_count,
        warning_count=warning_count,
    )
