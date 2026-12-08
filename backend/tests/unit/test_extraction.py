"""Unit tests for extraction: Gemini mocks, snippet verification, chunking, caching, fallback."""

import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import Settings
from app.core.schemas.common import FieldStatus
from app.extraction.base import ExtractionPage, LLMInvalidOutputError
from app.extraction.cache import InMemoryExtractionCache
from app.extraction.fallback import RulesFallbackExtractor
from app.extraction.gemini import GeminiExtractor, chunk_pages_for_llm, load_prompt
from app.extraction.service import ExtractionOrchestrator
from app.extraction.snippet_verify import verify_invoice_snippets
from app.validation.rules import validate_invoice


class _FakeModelsAPI:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if not self._responses:
            raise AssertionError("No more fake Gemini responses configured.")
        return SimpleNamespace(text=self._responses.pop(0))


class _FakeGenAIClient:
    def __init__(self, responses: list[str]) -> None:
        self.models = _FakeModelsAPI(responses)


def _sample_invoice_payload(
    *,
    inv_num: str = "INV-2026-0042",
    page: int = 1,
    supplier_snippet: str = "Acme Corp",
    line_snippet: str = "Cloud Hosting 2 $500.00 $1,000.00",
) -> str:
    return json.dumps(
        {
            "invoices": [
                {
                    "invoice_number": {
                        "value": inv_num,
                        "confidence": 0.99,
                        "source": {"page": page, "snippet": f"INVOICE #{inv_num}"},
                        "status": "found",
                    },
                    "invoice_date": {
                        "value": "2026-11-15",
                        "confidence": 0.97,
                        "source": {"page": page, "snippet": "Date: 2026-11-15"},
                        "status": "found",
                    },
                    "supplier_name": {
                        "value": "Acme Corp",
                        "confidence": 0.98,
                        "source": {"page": page, "snippet": supplier_snippet},
                        "status": "found",
                    },
                    "customer_name": {
                        "value": "CareGuide Inc",
                        "confidence": 0.95,
                        "source": {"page": page, "snippet": "Bill To: CareGuide Inc"},
                        "status": "found",
                    },
                    "subtotal": {
                        "value": "1000.00",
                        "confidence": 0.96,
                        "source": {"page": page, "snippet": "Subtotal: $1,000.00"},
                        "status": "found",
                    },
                    "tax": {
                        "value": "250.00",
                        "confidence": 0.93,
                        "source": {"page": page, "snippet": "Tax: $250.00"},
                        "status": "found",
                    },
                    "total": {
                        "value": "1250.00",
                        "confidence": 0.99,
                        "source": {"page": page, "snippet": "Total: $1,250.00"},
                        "status": "found",
                    },
                    "currency": {
                        "value": "USD",
                        "confidence": 0.99,
                        "source": {"page": page, "snippet": "Currency: USD"},
                        "status": "found",
                    },
                    "line_items": [
                        {
                            "line_index": 0,
                            "description": {
                                "value": "Cloud Hosting",
                                "confidence": 0.95,
                                "source": {"page": page, "snippet": line_snippet},
                                "status": "found",
                            },
                            "quantity": {
                                "value": "2",
                                "confidence": 0.95,
                                "source": {"page": page, "snippet": line_snippet},
                                "status": "found",
                            },
                            "unit_price": {
                                "value": "500.00",
                                "confidence": 0.95,
                                "source": {"page": page, "snippet": line_snippet},
                                "status": "found",
                            },
                            "line_total": {
                                "value": "1000.00",
                                "confidence": 0.95,
                                "source": {"page": page, "snippet": line_snippet},
                                "status": "found",
                            },
                        }
                    ],
                }
            ]
        }
    )


def _sample_pages() -> list[ExtractionPage]:
    return [
        ExtractionPage(
            page_no=1,
            method="text",
            confidence=None,
            text=(
                "INVOICE #INV-2026-0042\n"
                "Supplier: Acme Corp\n"
                "Bill To: CareGuide Inc\n"
                "Date: 2026-11-15\n"
                "Currency: USD\n"
                "Cloud Hosting 2 $500.00 $1,000.00\n"
                "Subtotal: $1,000.00\n"
                "Tax: $250.00\n"
                "Total: $1,250.00\n"
            ),
        )
    ]


def test_prompt_contains_required_anti_hallucination_directive() -> None:
    prompt = load_prompt("invoice_v1")
    expected = (
        "Use only text present in the document. If a field is not present or is ambiguous, "
        "return null with status 'missing' or 'uncertain'. Never guess, calculate, or infer "
        "a value that is not written."
    )
    assert expected in prompt


def test_gemini_valid_response_and_orchestrator_verification() -> None:
    pages = _sample_pages()
    fake_client = _FakeGenAIClient([_sample_invoice_payload()])
    extractor = GeminiExtractor(api_key="test-key", client=fake_client)
    orchestrator = ExtractionOrchestrator(
        settings=Settings(gemini_api_key=""),
        extractor=extractor,
        cache=InMemoryExtractionCache(),
    )

    result = orchestrator.extract_document(pages)
    assert result.cache_hit is False
    assert result.provider == "gemini"
    assert len(result.invoices) == 1

    inv = result.invoices[0]
    assert inv.invoice_number.value == "INV-2026-0042"
    assert inv.invoice_date.value == date(2026, 11, 15)
    assert inv.total.value == Decimal("1250.00")
    assert inv.line_items[0].unit_price.value == Decimal("500.00")
    assert inv.supplier_name.status == FieldStatus.FOUND
    assert len(fake_client.models.calls) == 1


def test_hallucinated_snippet_is_nulled_and_marked_uncertain() -> None:
    pages = _sample_pages()
    payload = _sample_invoice_payload(
        supplier_snippet="Totally Fabricated Vendor LLC",
        line_snippet="Nonexistent Line Item 99 $999.00",
    )
    fake_client = _FakeGenAIClient([payload])
    extractor = GeminiExtractor(api_key="test-key", client=fake_client)
    raw_result = extractor.extract(pages)

    verified, failures = verify_invoice_snippets(raw_result.invoices[0], pages)
    failed_paths = {f.field_path for f in failures}

    assert "supplier_name" in failed_paths
    assert verified.supplier_name.value is None
    assert verified.supplier_name.status == FieldStatus.UNCERTAIN
    assert verified.supplier_name.confidence <= 0.35

    assert "line_items[0].description" in failed_paths
    assert "line_items[0].line_total" in failed_paths
    assert verified.line_items[0].description.value is None
    assert verified.line_items[0].description.status == FieldStatus.UNCERTAIN

    # Verified fields remain intact
    assert verified.invoice_number.value == "INV-2026-0042"
    assert verified.total.value == Decimal("1250.00")


def test_gemini_invalid_json_retries_once_and_succeeds() -> None:
    pages = _sample_pages()
    fake_client = _FakeGenAIClient(
        [
            "{not valid json",
            _sample_invoice_payload(),
        ]
    )
    extractor = GeminiExtractor(api_key="test-key", client=fake_client)
    result = extractor.extract(pages)

    assert len(fake_client.models.calls) == 2
    assert any(ev.get("stage") == "extract_retry" for ev in result.events)
    assert result.invoices[0].invoice_number.value == "INV-2026-0042"


def test_gemini_double_invalid_json_raises_llm_invalid_output() -> None:
    pages = _sample_pages()
    fake_client = _FakeGenAIClient(
        [
            "{broken json 1",
            '{"invoices": [{"invoice_number": {"status": "not_a_valid_status"}}]}',
        ]
    )
    extractor = GeminiExtractor(api_key="test-key", client=fake_client)

    with pytest.raises(LLMInvalidOutputError) as exc_info:
        extractor.extract(pages)

    assert exc_info.value.code == "LLM_INVALID_OUTPUT"
    assert len(fake_client.models.calls) == 2


def test_chunking_over_10_pages_and_invoice_merging() -> None:
    pages = [
        ExtractionPage(
            page_no=i,
            method="text",
            text=f"INVOICE #INV-MULTI-01\nPage {i} detail line\nTotal: $500.00"
            if i == 1
            else (
                "INVOICE #INV-MULTI-01\nDate: 2026-11-20\nSubtotal: $500.00\nTotal: $500.00"
                if i == 11
                else f"Continuation page {i}"
            ),
        )
        for i in range(1, 26)
    ]

    chunks = chunk_pages_for_llm(pages, max_pages_per_chunk=10, max_chars_per_chunk=12000)
    assert len(chunks) == 3
    assert [len(c) for c in chunks] == [10, 10, 5]

    chunk1_resp = json.dumps(
        {
            "invoices": [
                {
                    "invoice_number": {
                        "value": "INV-MULTI-01",
                        "confidence": 0.99,
                        "source": {"page": 1, "snippet": "INVOICE #INV-MULTI-01"},
                        "status": "found",
                    },
                    "total": {
                        "value": "500.00",
                        "confidence": 0.98,
                        "source": {"page": 1, "snippet": "Total: $500.00"},
                        "status": "found",
                    },
                }
            ]
        }
    )
    chunk2_resp = json.dumps(
        {
            "invoices": [
                {
                    "invoice_number": {
                        "value": "INV-MULTI-01",
                        "confidence": 0.99,
                        "source": {"page": 11, "snippet": "INVOICE #INV-MULTI-01"},
                        "status": "found",
                    },
                    "invoice_date": {
                        "value": "2026-11-20",
                        "confidence": 0.97,
                        "source": {"page": 11, "snippet": "Date: 2026-11-20"},
                        "status": "found",
                    },
                    "subtotal": {
                        "value": "500.00",
                        "confidence": 0.95,
                        "source": {"page": 11, "snippet": "Subtotal: $500.00"},
                        "status": "found",
                    },
                }
            ]
        }
    )
    chunk3_resp = json.dumps({"invoices": []})

    fake_client = _FakeGenAIClient([chunk1_resp, chunk2_resp, chunk3_resp])
    extractor = GeminiExtractor(api_key="test-key", client=fake_client)
    result = extractor.extract(pages)

    assert len(fake_client.models.calls) == 3
    assert len(result.invoices) == 1
    assert result.invoices[0].invoice_number.value == "INV-MULTI-01"
    assert result.invoices[0].invoice_date.value == date(2026, 11, 20)
    assert result.invoices[0].total.value == Decimal("500.00")


def test_orchestrator_cache_hit_skips_second_llm_call() -> None:
    pages = _sample_pages()
    fake_client = _FakeGenAIClient([_sample_invoice_payload()])
    extractor = GeminiExtractor(api_key="test-key", client=fake_client)
    cache = InMemoryExtractionCache()
    orchestrator = ExtractionOrchestrator(
        settings=Settings(gemini_api_key=""),
        extractor=extractor,
        cache=cache,
    )

    first = orchestrator.extract_document(pages)
    assert first.cache_hit is False
    assert len(fake_client.models.calls) == 1

    # Same content with trailing whitespace / CRLF normalization should still hit cache
    normalized_pages = [
        ExtractionPage(
            page_no=1,
            method="text",
            text=pages[0].text.replace("\n", "\r\n") + "   \n",
        )
    ]
    second = orchestrator.extract_document(normalized_pages)
    assert second.cache_hit is True
    assert len(fake_client.models.calls) == 1
    assert second.invoices[0].invoice_number.value == "INV-2026-0042"


def test_rules_fallback_text_invoice_and_snippet_verification() -> None:
    pages = _sample_pages()
    orchestrator = ExtractionOrchestrator(
        settings=Settings(gemini_api_key=""),
        cache=InMemoryExtractionCache(),
    )
    assert isinstance(orchestrator.extractor, RulesFallbackExtractor)

    result = orchestrator.extract_document(pages)
    assert len(result.invoices) == 1
    inv = result.invoices[0]

    assert inv.invoice_number.value == "INV-2026-0042"
    assert inv.invoice_date.value == date(2026, 11, 15)
    assert inv.supplier_name.value == "Acme Corp"
    assert inv.customer_name.value == "CareGuide Inc"
    assert inv.subtotal.value == Decimal("1000.00")
    assert inv.tax.value == Decimal("250.00")
    assert inv.total.value == Decimal("1250.00")
    assert inv.currency.value == "USD"
    assert len(inv.line_items) == 1
    assert inv.line_items[0].description.value == "Cloud Hosting"
    assert inv.line_items[0].quantity.value == Decimal("2")
    assert inv.line_items[0].unit_price.value == Decimal("500.00")
    assert inv.line_items[0].line_total.value == Decimal("1000.00")

    _, failures = verify_invoice_snippets(inv, pages)
    assert failures == []


def test_rules_fallback_spreadsheet_rows() -> None:
    csv_pages = [
        ExtractionPage(
            page_no=1,
            method="spreadsheet",
            sheet_name="Invoices",
            text=(
                "Sheet: Invoices\n"
                "invoice_number,invoice_date,supplier_name,customer_name,"
                "subtotal,tax,total,currency,description,quantity,unit_price,line_total\n"
                "INV-2026-100,2026-11-10,Northwind Co,CareGuide Inc,"
                "200.00,20.00,220.00,USD,API Seats,2,100.00,200.00\n"
                "INV-2026-101,2026-11-12,Contoso Ltd,CareGuide Inc,"
                "300.00,0.00,300.00,EUR,Support Plan,1,300.00,300.00\n"
            ),
        )
    ]
    extractor = RulesFallbackExtractor()
    result = extractor.extract(csv_pages)
    assert len(result.invoices) == 2

    inv0 = result.invoices[0]
    assert inv0.invoice_number.value == "INV-2026-100"
    assert inv0.invoice_number.source is not None
    assert inv0.invoice_number.source.sheet_name == "Invoices"
    assert inv0.invoice_number.source.row_index == 2
    assert inv0.total.value == Decimal("220.00")
    assert inv0.line_items[0].description.value == "API Seats"

    inv1 = result.invoices[1]
    assert inv1.invoice_number.value == "INV-2026-101"
    assert inv1.currency.value == "EUR"

    for inv in result.invoices:
        _, failures = verify_invoice_snippets(inv, csv_pages)
        assert failures == []


@pytest.mark.parametrize(
    ("header_line", "inv_line", "expected_inv"),
    [
        ("INVOICE", "INVOICE #INV-2026-1001", "INV-2026-1001"),
        ("TAX INVOICE", "Invoice No: INV-2026-1002", "INV-2026-1002"),
        ("COMMERCIAL INVOICE", "Inv No: INV-2026-1003", "INV-2026-1003"),
        ("INVOICE NUMBER", "Invoice: ABC-2026", "ABC-2026"),
    ],
)
def test_rules_fallback_ignores_standalone_headers_and_generic_words(
    header_line: str,
    inv_line: str,
    expected_inv: str,
) -> None:
    pages = [
        ExtractionPage(
            page_no=1,
            method="text",
            text=(
                f"{header_line}\n"
                "INVOICE DATE: 2026-11-15\n"
                "INVOICE TAX: $10.00\n"
                "INVOICE TOTAL: $110.00\n"
                f"{inv_line}\n"
                "Supplier: Acme Corp\n"
                "Total: $110.00\n"
                "Currency: USD\n"
            ),
        )
    ]
    result = RulesFallbackExtractor().extract(pages)
    assert len(result.invoices) == 1
    assert result.invoices[0].invoice_number.value == expected_inv


def test_rules_fallback_two_page_invoice_with_standalone_header_not_split() -> None:
    pages = [
        ExtractionPage(
            page_no=1,
            method="text",
            text=(
                "INVOICE\n"
                "Supplier: Acme Corp\n"
                "INVOICE #INV-2026-1005\n"
                "Invoice Date: 2026-11-15\n"
                "Currency: USD\n"
                "Cloud Compute Hosting 2 $500.00 $1,000.00\n"
                "Continued on page 2...\n"
            ),
        ),
        ExtractionPage(
            page_no=2,
            method="text",
            text=(
                "INVOICE #INV-2026-1005 - Page 2\n"
                "Security Audit Retainer 1 $250.00 $250.00\n"
                "Subtotal: $1,250.00\n"
                "Tax: $100.00\n"
                "Total: $1,350.00\n"
            ),
        ),
    ]
    result = RulesFallbackExtractor().extract(pages)
    assert len(result.invoices) == 1
    inv = result.invoices[0]
    assert inv.invoice_number.value == "INV-2026-1005"
    assert len(inv.line_items) == 2
    assert inv.subtotal.value == Decimal("1250.00")
    assert inv.total.value == Decimal("1350.00")


def test_rules_fallback_sub_total_hyphenated_does_not_overwrite_grand_total() -> None:
    pages = [
        ExtractionPage(
            page_no=1,
            method="text",
            text=(
                "COMMERCIAL INVOICE\n"
                "Vendor: Modern Pipe LLC\n"
                "Inv No: INV-2026-2001\n"
                "Date of Issue: 2026-11-18\n"
                "Curr: USD\n"
                "Cloud Compute Hosting | 2 | $500.00 | $1,000.00\n"
                "Sub-Total: $1,000.00\n"
                "Tax: $80.00\n"
                "Grand Total: $1,080.00\n"
            ),
        )
    ]
    result = RulesFallbackExtractor().extract(pages)
    assert len(result.invoices) == 1
    inv = result.invoices[0]
    assert inv.invoice_number.value == "INV-2026-2001"
    assert inv.subtotal.value == Decimal("1000.00")
    assert inv.tax.value == Decimal("80.00")
    assert inv.total.value == Decimal("1080.00")


def test_rules_fallback_explicit_invalid_currency_triggers_invalid_currency_rule() -> None:
    pages = [
        ExtractionPage(
            page_no=1,
            method="text",
            text=(
                "INVOICE\n"
                "Supplier: Acme Corp\n"
                "INVOICE #INV-2026-3001\n"
                "Invoice Date: 2026-11-15\n"
                "Currency: ZZZ\n"
                "Service Item 1 100.00 100.00\n"
                "Subtotal: 100.00\n"
                "Total: 100.00\n"
            ),
        )
    ]
    result = RulesFallbackExtractor().extract(pages)
    assert len(result.invoices) == 1
    inv = result.invoices[0]
    assert inv.currency.value == "ZZZ"
    assert inv.currency.status == FieldStatus.FOUND

    validation = validate_invoice(inv, today=date(2026, 11, 20))
    codes = {issue.code for issue in validation.issues}
    assert "INVALID_CURRENCY" in codes
    assert "MISSING_FIELD" not in codes


def test_rules_fallback_unlabeled_unknown_token_not_extracted_as_currency() -> None:
    pages = [
        ExtractionPage(
            page_no=1,
            method="text",
            text=(
                "INVOICE\n"
                "Supplier: Acme Corp\n"
                "INVOICE #INV-2026-3002\n"
                "Invoice Date: 2026-11-15\n"
                "Reference ZZZ ABC\n"
                "Total: 100.00\n"
            ),
        )
    ]
    result = RulesFallbackExtractor().extract(pages)
    assert len(result.invoices) == 1
    assert result.invoices[0].currency.value is None
