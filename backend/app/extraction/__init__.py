"""Structured extraction package."""

from app.extraction.base import (
    ExtractionPage,
    ExtractionResult,
    LLMExtractor,
    LLMInvalidOutputError,
)
from app.extraction.cache import (
    ExtractionCache,
    InMemoryExtractionCache,
    RedisExtractionCache,
    SQLExtractionCache,
    compute_cache_key,
    compute_input_sha256,
)
from app.extraction.fallback import RulesFallbackExtractor
from app.extraction.gemini import GeminiExtractor, chunk_pages_for_llm, load_prompt
from app.extraction.service import ExtractionOrchestrator
from app.extraction.snippet_verify import SnippetFailure, verify_invoice_snippets

__all__ = [
    "ExtractionCache",
    "ExtractionOrchestrator",
    "ExtractionPage",
    "ExtractionResult",
    "GeminiExtractor",
    "InMemoryExtractionCache",
    "LLMExtractor",
    "LLMInvalidOutputError",
    "RedisExtractionCache",
    "RulesFallbackExtractor",
    "SQLExtractionCache",
    "SnippetFailure",
    "chunk_pages_for_llm",
    "compute_cache_key",
    "compute_input_sha256",
    "load_prompt",
    "verify_invoice_snippets",
]
