"""Deterministic rules-based fallback extractor for keyless tests and demos."""

import csv
import io
import re
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from app.core.schemas.common import FieldStatus
from app.core.schemas.extractions import (
    ExtractedField,
    FieldSource,
    InvoiceExtractionSchema,
    LineItemSchema,
)
from app.extraction.base import ExtractionPage, ExtractionResult, LLMExtractor

_SYMBOL_TO_CURRENCY = {
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "¥": "JPY",
}

_KNOWN_CURRENCIES = {
    "USD",
    "EUR",
    "GBP",
    "JPY",
    "CAD",
    "AUD",
    "CHF",
    "CNY",
    "INR",
    "SGD",
    "HKD",
    "NZD",
    "SEK",
    "NOK",
    "DKK",
    "MXN",
    "BRL",
    "ZAR",
    "KRW",
    "AED",
    "SAR",
    "KWD",
    "BHD",
    "OMR",
}

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%m-%d-%Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%d %b %Y",
    "%d %B %Y",
)

_INV_NUM_RE = re.compile(
    r"(?i)\b(?:"
    r"(?:invoice|inv)\s*(?:#|no(?:\.|\b)|number\b|id\b)\s*[:#\-]?\s*"
    r"|(?:invoice|inv)\b\s*[:#]\s*"
    r"|(?:invoice|inv)\b\s+(?:-\s*)?(?=[A-Z0-9\-_/]*\d)"
    r")([A-Z0-9][A-Z0-9\-_/]{2,})"
)
_INV_NUM_STOPWORDS = frozenset(
    {
        "amount",
        "bill",
        "currency",
        "date",
        "details",
        "due",
        "for",
        "from",
        "id",
        "n/a",
        "net",
        "no",
        "none",
        "null",
        "num",
        "number",
        "oice",
        "page",
        "paid",
        "status",
        "subtotal",
        "summary",
        "tax",
        "total",
    }
)
_INV_DATE_RE = re.compile(
    r"(?i)(?:invoice\s*date|date\s*of\s*issue|issue\s*date|date)\s*[:\-]\s*(.+)$"
)
_SUPPLIER_RE = re.compile(r"(?i)^(?:supplier|vendor|from|seller)\s*[:\-]\s*(.+)$")
_CUSTOMER_RE = re.compile(
    r"(?i)^(?:bill\s*to|billed\s*to|customer|client|sold\s*to)\s*[:\-]\s*(.*)$"
)
_SUBTOTAL_RE = re.compile(r"(?i)\bsub[\s\-]?total\b\s*[:\-]?\s*([$€£¥]?\s*-?\d[\d,]*(?:\.\d+)?)")
_TAX_RE = re.compile(
    r"(?i)\b(?:sales\s*)?(?:tax|vat|gst)\b(?:\s*\([^)]*\))?\s*[:\-]?\s*"
    r"([$€£¥]?\s*-?\d[\d,]*(?:\.\d+)?)"
)
_TOTAL_RE = re.compile(
    r"(?i)(?<!sub)(?<!sub-)(?<!sub\s)(?<!line-)(?<!line\s)\b(?:grand\s*total|amount\s*due|"
    r"balance\s*due|total\s*due|invoice\s*total|total)\b\s*[:\-]?\s*"
    r"([$€£¥]?\s*-?\d[\d,]*(?:\.\d+)?)"
)
_CURRENCY_LABEL_RE = re.compile(r"(?i)\b(?:currency|curr|ccy)\b\s*[:\-]\s*([A-Z]{3})\b")
_CURRENCY_TOKEN_RE = re.compile(r"\b([A-Z]{3})\b")

_LINE_ITEM_TABULAR_RE = re.compile(
    r"^(?P<desc>.+?)\s+"
    r"(?P<qty>\d+(?:\.\d+)?)\s+"
    r"(?P<unit>(?:[$€£¥]\s*\d[\d,]*(?:\.\d+)?|\d[\d,]*\.\d+))\s+"
    r"(?P<total>(?:[$€£¥]\s*\d[\d,]*(?:\.\d+)?|\d[\d,]*\.\d+))$"
)
_LINE_ITEM_PIPE_RE = re.compile(
    r"^(?P<desc>[^|]+?)\s*\|\s*"
    r"(?P<qty>\d+(?:\.\d+)?)\s*\|\s*"
    r"(?P<unit>[$€£¥]?\d[\d,]*(?:\.\d+)?)\s*\|\s*"
    r"(?P<total>[$€£¥]?\d[\d,]*(?:\.\d+)?)$"
)
_LINE_ITEM_QTY_X_RE = re.compile(
    r"^(?P<desc>.+?)\s*[-:]\s*"
    r"(?P<qty>\d+(?:\.\d+)?)\s*[xX×]\s*"
    r"(?P<unit>[$€£¥]?\d[\d,]*(?:\.\d+)?)\s*=\s*"
    r"(?P<total>[$€£¥]?\d[\d,]*(?:\.\d+)?)$"
)

_HEADER_ALIASES: dict[str, str] = {
    "invoice_number": "invoice_number",
    "invoice_no": "invoice_number",
    "inv_no": "invoice_number",
    "invoice_id": "invoice_number",
    "invoice": "invoice_number",
    "invoice_#": "invoice_number",
    "inv_#": "invoice_number",
    "invoice_date": "invoice_date",
    "date": "invoice_date",
    "inv_date": "invoice_date",
    "issue_date": "invoice_date",
    "supplier_name": "supplier_name",
    "supplier": "supplier_name",
    "vendor_name": "supplier_name",
    "vendor": "supplier_name",
    "customer_name": "customer_name",
    "customer": "customer_name",
    "client": "customer_name",
    "bill_to": "customer_name",
    "subtotal": "subtotal",
    "sub_total": "subtotal",
    "net_amount": "subtotal",
    "tax": "tax",
    "vat": "tax",
    "gst": "tax",
    "tax_amount": "tax",
    "total": "total",
    "grand_total": "total",
    "amount_due": "total",
    "invoice_total": "total",
    "amount": "total",
    "currency": "currency",
    "curr": "currency",
    "ccy": "currency",
    "description": "description",
    "item": "description",
    "item_description": "description",
    "service": "description",
    "quantity": "quantity",
    "qty": "quantity",
    "unit_price": "unit_price",
    "price": "unit_price",
    "rate": "unit_price",
    "line_total": "line_total",
    "line_amount": "line_total",
    "ext_price": "line_total",
}


def _clean_decimal(raw: str) -> Decimal | None:
    cleaned = raw.strip()
    for sym in _SYMBOL_TO_CURRENCY:
        cleaned = cleaned.replace(sym, "")
    cleaned = cleaned.replace(",", "").strip()
    if not cleaned:
        return None
    try:
        val = Decimal(cleaned)
    except InvalidOperation:
        return None
    return val if val.is_finite() else None


def _parse_date_str(raw: str) -> date | None:
    candidate = raw.strip().rstrip(".,;")
    # Strip trailing time or extra notes if ISO date prefix exists
    iso_prefix = re.match(r"^(\d{4}-\d{2}-\d{2})\b", candidate)
    if iso_prefix:
        try:
            return date.fromisoformat(iso_prefix.group(1))
        except ValueError:
            return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(candidate, fmt).date()
        except ValueError:
            continue
    return None


def _page_conf(page: ExtractionPage, base: float = 0.92) -> float:
    if page.confidence is None:
        return base
    return round(min(base, max(0.1, float(page.confidence))), 4)


def _make_field(
    value: object,
    *,
    page: int,
    snippet: str,
    confidence: float,
    sheet_name: str | None = None,
    row_index: int | None = None,
) -> ExtractedField:
    return ExtractedField(
        value=value,
        confidence=confidence,
        source=FieldSource(
            page=page,
            snippet=snippet.strip(),
            sheet_name=sheet_name,
            row_index=row_index,
        ),
        status=FieldStatus.FOUND,
    )


def _normalize_header(col: str) -> str:
    return re.sub(r"[\s\-]+", "_", col.strip().lower())


def _detect_table_rows(
    text: str,
) -> tuple[list[str], list[tuple[int, str, list[str]]]] | None:
    """Detect CSV, TSV, or pipe-delimited table blocks inside a page."""
    raw_lines = [line for line in text.splitlines() if line.strip()]
    if len(raw_lines) < 2:
        return None

    # Skip optional "Sheet: <name>" banner line
    start_idx = 0
    if raw_lines[0].strip().lower().startswith("sheet:"):
        start_idx = 1
    if len(raw_lines) - start_idx < 2:
        return None

    header_line = raw_lines[start_idx]
    delimiter: str | None = None
    for candidate in ("|", "\t", ","):
        if candidate in header_line:
            delimiter = candidate
            break
    if delimiter is None:
        return None

    if delimiter == "|":

        def split_row(line: str) -> list[str]:
            stripped = line.strip().strip("|")
            return [cell.strip() for cell in stripped.split("|")]
    else:

        def split_row(line: str) -> list[str]:
            return [
                cell.strip() for cell in next(csv.reader(io.StringIO(line), delimiter=delimiter))
            ]

    headers = [
        _HEADER_ALIASES.get(_normalize_header(h), _normalize_header(h))
        for h in split_row(header_line)
    ]
    recognized = sum(1 for h in headers if h in _HEADER_ALIASES.values())
    if recognized < 2:
        return None

    data_rows: list[tuple[int, str, list[str]]] = []
    for offset, raw_line in enumerate(raw_lines[start_idx + 1 :], start=2):
        # Skip markdown separator rows like |---|---|
        if set(raw_line.strip()) <= {"|", "-", ":", " ", "+"}:
            continue
        cells = split_row(raw_line)
        if not any(cells):
            continue
        data_rows.append((offset, raw_line.strip(), cells))

    if not data_rows:
        return None
    return headers, data_rows


def _extract_from_table(page: ExtractionPage) -> list[InvoiceExtractionSchema] | None:
    parsed_table = _detect_table_rows(page.text)
    if parsed_table is None:
        return None
    headers, data_rows = parsed_table
    conf = _page_conf(page, 0.95)
    has_line_cols = any(
        h in headers for h in ("description", "quantity", "unit_price", "line_total")
    )
    has_inv_num_col = "invoice_number" in headers

    grouped: dict[str, InvoiceExtractionSchema] = {}
    ordered: list[InvoiceExtractionSchema] = []

    for row_idx, raw_line, cells in data_rows:
        row_map: dict[str, str] = {}
        for idx, header in enumerate(headers):
            if idx < len(cells) and cells[idx]:
                row_map[header] = cells[idx]

        inv_num_val = row_map.get("invoice_number")
        group_key = (
            inv_num_val.strip().lower()
            if (has_line_cols and has_inv_num_col and inv_num_val)
            else f"row:{row_idx}"
        )

        if group_key not in grouped:
            inv = InvoiceExtractionSchema(
                invoice_index=len(ordered),
                provider=RulesFallbackExtractor.provider_name,
                model_name=RulesFallbackExtractor.model_name,
            )
            if inv_num_val:
                inv.invoice_number = _make_field(
                    inv_num_val,
                    page=page.page_no,
                    snippet=raw_line,
                    confidence=conf,
                    sheet_name=page.sheet_name,
                    row_index=row_idx,
                )
            if "invoice_date" in row_map:
                parsed_d = _parse_date_str(row_map["invoice_date"])
                if parsed_d is not None:
                    inv.invoice_date = _make_field(
                        parsed_d,
                        page=page.page_no,
                        snippet=raw_line,
                        confidence=conf,
                        sheet_name=page.sheet_name,
                        row_index=row_idx,
                    )
            if "supplier_name" in row_map:
                inv.supplier_name = _make_field(
                    row_map["supplier_name"],
                    page=page.page_no,
                    snippet=raw_line,
                    confidence=conf,
                    sheet_name=page.sheet_name,
                    row_index=row_idx,
                )
            if "customer_name" in row_map:
                inv.customer_name = _make_field(
                    row_map["customer_name"],
                    page=page.page_no,
                    snippet=raw_line,
                    confidence=conf,
                    sheet_name=page.sheet_name,
                    row_index=row_idx,
                )
            for num_col in ("subtotal", "tax", "total"):
                if num_col in row_map:
                    dec_val = _clean_decimal(row_map[num_col])
                    if dec_val is not None:
                        setattr(
                            inv,
                            num_col,
                            _make_field(
                                dec_val,
                                page=page.page_no,
                                snippet=raw_line,
                                confidence=conf,
                                sheet_name=page.sheet_name,
                                row_index=row_idx,
                            ),
                        )
            if "currency" in row_map:
                curr = row_map["currency"].strip().upper()
                if len(curr) == 3 and curr.isalpha():
                    inv.currency = _make_field(
                        curr,
                        page=page.page_no,
                        snippet=raw_line,
                        confidence=conf,
                        sheet_name=page.sheet_name,
                        row_index=row_idx,
                    )
            grouped[group_key] = inv
            ordered.append(inv)

        inv_target = grouped[group_key]
        if has_line_cols and any(
            k in row_map for k in ("description", "quantity", "unit_price", "line_total")
        ):
            li = LineItemSchema(line_index=len(inv_target.line_items))
            if "description" in row_map:
                li.description = _make_field(
                    row_map["description"],
                    page=page.page_no,
                    snippet=raw_line,
                    confidence=conf,
                    sheet_name=page.sheet_name,
                    row_index=row_idx,
                )
            for li_num in ("quantity", "unit_price", "line_total"):
                if li_num in row_map:
                    dec_val = _clean_decimal(row_map[li_num])
                    if dec_val is not None:
                        setattr(
                            li,
                            li_num,
                            _make_field(
                                dec_val,
                                page=page.page_no,
                                snippet=raw_line,
                                confidence=conf,
                                sheet_name=page.sheet_name,
                                row_index=row_idx,
                            ),
                        )
            inv_target.line_items.append(li)

    for inv in ordered:
        _recompute_overall_confidence(inv)
    return ordered


def _recompute_overall_confidence(inv: InvoiceExtractionSchema) -> None:
    confs = [
        getattr(inv, f).confidence
        for f in (
            "invoice_number",
            "invoice_date",
            "supplier_name",
            "customer_name",
            "subtotal",
            "tax",
            "total",
            "currency",
        )
        if getattr(inv, f).value is not None
    ]
    inv.overall_confidence = round(sum(confs) / len(confs), 4) if confs else 0.0


def _match_invoice_number(line: str) -> str | None:
    """Extract an invoice number from a labeled line, rejecting header/generic words."""
    m = _INV_NUM_RE.search(line)
    if not m:
        return None
    candidate = m.group(1).strip()
    if candidate.lower() in _INV_NUM_STOPWORDS:
        return None
    return candidate


def _split_pages_by_invoice(pages: Sequence[ExtractionPage]) -> list[list[ExtractionPage]]:
    groups: list[list[ExtractionPage]] = []
    current_group: list[ExtractionPage] = []
    current_inv_num: str | None = None

    for page in pages:
        found_num: str | None = None
        for line in page.text.splitlines():
            candidate = _match_invoice_number(line)
            if candidate is not None:
                found_num = candidate.lower()
                break
        if (
            current_group
            and found_num is not None
            and current_inv_num is not None
            and found_num != current_inv_num
        ):
            groups.append(current_group)
            current_group = [page]
            current_inv_num = found_num
        else:
            current_group.append(page)
            if current_inv_num is None and found_num is not None:
                current_inv_num = found_num

    if current_group:
        groups.append(current_group)
    return groups


def _extract_from_text_group(
    pages: Sequence[ExtractionPage],
    *,
    invoice_index: int,
) -> InvoiceExtractionSchema:
    inv = InvoiceExtractionSchema(
        invoice_index=invoice_index,
        provider=RulesFallbackExtractor.provider_name,
        model_name=RulesFallbackExtractor.model_name,
    )
    first_non_header_line: tuple[int, str, float] | None = None
    currency_from_symbol: tuple[int, str, str, float] | None = None

    for page in pages:
        conf_labeled = _page_conf(page, 0.92)
        conf_heuristic = _page_conf(page, 0.80)
        lines = page.text.splitlines()

        for idx, raw_line in enumerate(lines):
            line = raw_line.strip()
            if not line:
                continue

            if (
                first_non_header_line is None
                and not re.match(r"(?i)^(invoice|bill|tax\s*invoice|page\s+\d+)\b", line)
                and ":" not in line
                and len(line) >= 3
            ):
                first_non_header_line = (page.page_no, line, conf_heuristic)

            if inv.invoice_number.value is None:
                candidate = _match_invoice_number(line)
                if candidate is not None:
                    inv.invoice_number = _make_field(
                        candidate,
                        page=page.page_no,
                        snippet=line,
                        confidence=conf_labeled,
                    )

            if inv.invoice_date.value is None:
                m = _INV_DATE_RE.search(line)
                if m:
                    parsed_d = _parse_date_str(m.group(1))
                    if parsed_d is not None:
                        inv.invoice_date = _make_field(
                            parsed_d,
                            page=page.page_no,
                            snippet=line,
                            confidence=conf_labeled,
                        )

            if inv.supplier_name.value is None:
                m = _SUPPLIER_RE.match(line)
                if m and m.group(1).strip():
                    inv.supplier_name = _make_field(
                        m.group(1).strip(),
                        page=page.page_no,
                        snippet=line,
                        confidence=conf_labeled,
                    )

            if inv.customer_name.value is None:
                m = _CUSTOMER_RE.match(line)
                if m:
                    cust_val = m.group(1).strip()
                    snippet_text = line
                    if not cust_val and idx + 1 < len(lines) and lines[idx + 1].strip():
                        cust_val = lines[idx + 1].strip()
                        snippet_text = cust_val
                    if cust_val:
                        inv.customer_name = _make_field(
                            cust_val,
                            page=page.page_no,
                            snippet=snippet_text,
                            confidence=conf_labeled,
                        )

            if inv.subtotal.value is None:
                m = _SUBTOTAL_RE.search(line)
                if m:
                    dec_val = _clean_decimal(m.group(1))
                    if dec_val is not None:
                        inv.subtotal = _make_field(
                            dec_val,
                            page=page.page_no,
                            snippet=line,
                            confidence=conf_labeled,
                        )

            if inv.tax.value is None:
                m = _TAX_RE.search(line)
                if m:
                    dec_val = _clean_decimal(m.group(1))
                    if dec_val is not None:
                        inv.tax = _make_field(
                            dec_val,
                            page=page.page_no,
                            snippet=line,
                            confidence=conf_labeled,
                        )

            if inv.total.value is None:
                m = _TOTAL_RE.search(line)
                if m:
                    raw_amt = m.group(1)
                    dec_val = _clean_decimal(raw_amt)
                    if dec_val is not None:
                        inv.total = _make_field(
                            dec_val,
                            page=page.page_no,
                            snippet=line,
                            confidence=conf_labeled,
                        )
                        for sym, ccy in _SYMBOL_TO_CURRENCY.items():
                            if sym in raw_amt:
                                currency_from_symbol = (page.page_no, ccy, line, conf_heuristic)
                                break

            if inv.currency.value is None:
                m_lbl = _CURRENCY_LABEL_RE.search(line)
                if m_lbl:
                    inv.currency = _make_field(
                        m_lbl.group(1).upper(),
                        page=page.page_no,
                        snippet=line,
                        confidence=conf_labeled,
                    )
                else:
                    for tok in _CURRENCY_TOKEN_RE.findall(line):
                        if tok in _KNOWN_CURRENCIES:
                            inv.currency = _make_field(
                                tok,
                                page=page.page_no,
                                snippet=line,
                                confidence=conf_labeled,
                            )
                            break

            # Line item matching (skip header/summary lines)
            if not re.match(
                r"(?i)^(?:invoice|date|bill\s*to|supplier|vendor|"
                r"sub[\s\-]?total|tax|vat|gst|total|currency)\b",
                line,
            ):
                for li_re in (_LINE_ITEM_PIPE_RE, _LINE_ITEM_QTY_X_RE, _LINE_ITEM_TABULAR_RE):
                    m_li = li_re.match(line)
                    if m_li:
                        desc = m_li.group("desc").strip()
                        qty = _clean_decimal(m_li.group("qty"))
                        unit = _clean_decimal(m_li.group("unit"))
                        ltot = _clean_decimal(m_li.group("total"))
                        if desc and qty is not None and unit is not None and ltot is not None:
                            inv.line_items.append(
                                LineItemSchema(
                                    line_index=len(inv.line_items),
                                    description=_make_field(
                                        desc,
                                        page=page.page_no,
                                        snippet=line,
                                        confidence=conf_labeled,
                                    ),
                                    quantity=_make_field(
                                        qty,
                                        page=page.page_no,
                                        snippet=line,
                                        confidence=conf_labeled,
                                    ),
                                    unit_price=_make_field(
                                        unit,
                                        page=page.page_no,
                                        snippet=line,
                                        confidence=conf_labeled,
                                    ),
                                    line_total=_make_field(
                                        ltot,
                                        page=page.page_no,
                                        snippet=line,
                                        confidence=conf_labeled,
                                    ),
                                )
                            )
                        break

    if inv.supplier_name.value is None and first_non_header_line is not None:
        pg, snippet_line, conf_h = first_non_header_line
        inv.supplier_name = _make_field(
            snippet_line,
            page=pg,
            snippet=snippet_line,
            confidence=conf_h,
        )

    if inv.currency.value is None and currency_from_symbol is not None:
        pg, ccy, snippet_line, conf_h = currency_from_symbol
        inv.currency = _make_field(
            ccy,
            page=pg,
            snippet=snippet_line,
            confidence=conf_h,
        )

    _recompute_overall_confidence(inv)
    return inv


class RulesFallbackExtractor(LLMExtractor):
    """Deterministic regex + layout + spreadsheet-table invoice extractor."""

    provider_name = "rules_fallback"
    model_name = "deterministic-rules-v1"

    def extract(
        self,
        pages: Sequence[ExtractionPage],
        *,
        prompt_text: str | None = None,
        prompt_version: str = "invoice_v1",
    ) -> ExtractionResult:
        """Extract invoices from text or spreadsheet pages without calling an LLM."""
        del prompt_text  # Unused by deterministic rules extractor
        if not pages:
            return ExtractionResult(
                invoices=[],
                model=self.model_name,
                prompt_version=prompt_version,
                cache_hit=False,
                events=[{"stage": "rules_fallback_extract", "invoice_count": 0}],
                provider=self.provider_name,
            )

        invoices: list[InvoiceExtractionSchema] = []
        remaining_text_pages: list[ExtractionPage] = []

        for page in pages:
            table_invoices = (
                _extract_from_table(page)
                if page.method == "spreadsheet" or _detect_table_rows(page.text) is not None
                else None
            )
            if table_invoices is not None:
                for inv in table_invoices:
                    inv.invoice_index = len(invoices)
                    invoices.append(inv)
            else:
                remaining_text_pages.append(page)

        if remaining_text_pages:
            for group in _split_pages_by_invoice(remaining_text_pages):
                invoices.append(_extract_from_text_group(group, invoice_index=len(invoices)))

        return ExtractionResult(
            invoices=invoices,
            model=self.model_name,
            prompt_version=prompt_version,
            cache_hit=False,
            events=[
                {
                    "stage": "rules_fallback_extract",
                    "page_count": len(pages),
                    "invoice_count": len(invoices),
                }
            ],
            provider=self.provider_name,
        )
