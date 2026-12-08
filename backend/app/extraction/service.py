"""Extraction orchestration combining provider selection, caching, and snippet verification."""

from collections.abc import Sequence
from typing import Any

from app.core.config import Settings, get_settings
from app.core.schemas.extractions import InvoiceExtractionSchema
from app.extraction.base import ExtractionPage, ExtractionResult, LLMExtractor
from app.extraction.cache import (
    ExtractionCache,
    InMemoryExtractionCache,
    compute_cache_key,
    compute_input_sha256,
)
from app.extraction.fallback import RulesFallbackExtractor
from app.extraction.gemini import GeminiExtractor, load_prompt
from app.extraction.snippet_verify import SnippetFailure, verify_invoice_snippets


class ExtractionOrchestrator:
    """Coordinates LLM/fallback extraction, content-hash caching, and snippet verification."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        extractor: LLMExtractor | None = None,
        cache: ExtractionCache | None = None,
        prompt_version: str = "invoice_v1",
        snippet_threshold: float = 80.0,
    ) -> None:
        self._settings = settings or get_settings()
        self._prompt_version = prompt_version
        self._snippet_threshold = snippet_threshold
        self._cache: ExtractionCache = cache if cache is not None else InMemoryExtractionCache()

        if extractor is not None:
            self._extractor = extractor
        elif self._settings.gemini_api_key.strip():
            self._extractor = GeminiExtractor(api_key=self._settings.gemini_api_key.strip())
        else:
            self._extractor = RulesFallbackExtractor()

    @property
    def extractor(self) -> LLMExtractor:
        """Active extraction provider."""
        return self._extractor

    def extract_document(self, pages: Sequence[ExtractionPage]) -> ExtractionResult:
        """Run extraction with cache lookup and snippet anti-hallucination verification."""
        prompt_text = load_prompt(self._prompt_version)
        input_sha256 = compute_input_sha256(self._prompt_version, pages)
        cache_key = compute_cache_key(
            provider=self._extractor.provider_name,
            model_name=self._extractor.model_name,
            prompt_version=self._prompt_version,
            input_sha256=input_sha256,
        )

        cached = self._cache.get(cache_key)
        events: list[dict[str, Any]] = []
        if cached is not None:
            cached_invoices = [
                InvoiceExtractionSchema.model_validate(item) for item in cached.get("invoices", [])
            ]
            verified, failures = self._verify_all(cached_invoices, pages)
            events.append(
                {
                    "stage": "extract",
                    "provider": self._extractor.provider_name,
                    "model": self._extractor.model_name,
                    "prompt_version": self._prompt_version,
                    "cache_hit": True,
                    "snippet_failures": len(failures),
                }
            )
            return ExtractionResult(
                invoices=verified,
                model=self._extractor.model_name,
                prompt_version=self._prompt_version,
                cache_hit=True,
                events=events,
                provider=self._extractor.provider_name,
            )

        raw_result = self._extractor.extract(
            pages,
            prompt_text=prompt_text,
            prompt_version=self._prompt_version,
        )
        verified, failures = self._verify_all(raw_result.invoices, pages)
        self._cache.set(
            cache_key,
            provider=self._extractor.provider_name,
            model_name=self._extractor.model_name,
            prompt_version=self._prompt_version,
            input_sha256=input_sha256,
            response_json={
                "invoices": [inv.model_dump(mode="json") for inv in verified],
            },
        )
        events.extend(raw_result.events)
        events.append(
            {
                "stage": "extract",
                "provider": self._extractor.provider_name,
                "model": self._extractor.model_name,
                "prompt_version": self._prompt_version,
                "cache_hit": False,
                "snippet_failures": len(failures),
            }
        )
        return ExtractionResult(
            invoices=verified,
            model=raw_result.model,
            prompt_version=self._prompt_version,
            cache_hit=False,
            events=events,
            provider=self._extractor.provider_name,
        )

    def _verify_all(
        self,
        invoices: Sequence[InvoiceExtractionSchema],
        pages: Sequence[ExtractionPage],
    ) -> tuple[list[InvoiceExtractionSchema], list[SnippetFailure]]:
        verified: list[InvoiceExtractionSchema] = []
        all_failures: list[SnippetFailure] = []
        for inv in invoices:
            v_inv, failures = verify_invoice_snippets(
                inv,
                pages,
                threshold=self._snippet_threshold,
            )
            verified.append(v_inv)
            all_failures.extend(failures)
        return verified, all_failures
