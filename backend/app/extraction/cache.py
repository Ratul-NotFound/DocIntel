"""Content-hash caching abstractions for LLM extraction responses."""

import hashlib
import json
from collections.abc import Sequence
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.db.models import LLMCache
from app.extraction.base import ExtractionPage


def normalize_page_text(text: str) -> str:
    """Normalize line endings and trailing spaces for deterministic hashing."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).strip()


def compute_input_sha256(prompt_version: str, pages: Sequence[ExtractionPage]) -> str:
    """Compute SHA-256 over normalized prompt_version and page texts."""
    hasher = hashlib.sha256()
    hasher.update(prompt_version.strip().encode("utf-8"))
    hasher.update(b"\x00")
    for page in sorted(pages, key=lambda p: p.page_no):
        hasher.update(f"{page.page_no}:{page.method}:".encode())
        hasher.update(normalize_page_text(page.text).encode("utf-8"))
        hasher.update(b"\x00")
    return hasher.hexdigest()


def compute_cache_key(
    *,
    provider: str,
    model_name: str,
    prompt_version: str,
    input_sha256: str,
) -> str:
    """Compute the 64-char hex cache primary key for an extraction request."""
    payload = f"{provider}:{model_name}:{prompt_version}:{input_sha256}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ExtractionCache(Protocol):
    """Cache protocol decoupled from storage backend (memory, Postgres, Redis)."""

    def get(self, cache_key: str) -> dict[str, Any] | None:
        """Retrieve cached extraction payload by cache_key, or None if missing."""

    def set(
        self,
        cache_key: str,
        *,
        provider: str,
        model_name: str,
        prompt_version: str,
        input_sha256: str,
        response_json: dict[str, Any],
    ) -> None:
        """Store an extraction payload under cache_key."""


class InMemoryExtractionCache:
    """Thread-unsafe in-process cache suitable for unit tests and local runs."""

    def __init__(self) -> None:
        self._store: dict[str, dict[str, Any]] = {}

    def get(self, cache_key: str) -> dict[str, Any] | None:
        payload = self._store.get(cache_key)
        return dict(payload) if payload is not None else None

    def set(
        self,
        cache_key: str,
        *,
        provider: str,
        model_name: str,
        prompt_version: str,
        input_sha256: str,
        response_json: dict[str, Any],
    ) -> None:
        self._store[cache_key] = dict(response_json)

    def __len__(self) -> int:
        return len(self._store)


class SQLExtractionCache:
    """PostgreSQL `llm_cache` adapter using an injected SQLAlchemy Session."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get(self, cache_key: str) -> dict[str, Any] | None:
        record = self._db.get(LLMCache, cache_key)
        if record is None:
            return None
        return dict(record.response_json)

    def set(
        self,
        cache_key: str,
        *,
        provider: str,
        model_name: str,
        prompt_version: str,
        input_sha256: str,
        response_json: dict[str, Any],
    ) -> None:
        existing = self._db.get(LLMCache, cache_key)
        if existing is not None:
            existing.response_json = response_json
            self._db.flush()
            return
        self._db.add(
            LLMCache(
                cache_key=cache_key,
                provider=provider,
                model_name=model_name,
                prompt_version=prompt_version,
                input_sha256=input_sha256,
                response_json=response_json,
            )
        )
        self._db.flush()


class RedisExtractionCache:
    """Optional Redis-backed cache adapter using any redis-py compatible client."""

    def __init__(self, redis_client: Any, *, ttl_seconds: int = 86400) -> None:
        self._redis = redis_client
        self._ttl_seconds = ttl_seconds

    def get(self, cache_key: str) -> dict[str, Any] | None:
        raw = self._redis.get(f"docintel:llm_cache:{cache_key}")
        if raw is None:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return json.loads(raw)

    def set(
        self,
        cache_key: str,
        *,
        provider: str,
        model_name: str,
        prompt_version: str,
        input_sha256: str,
        response_json: dict[str, Any],
    ) -> None:
        key = f"docintel:llm_cache:{cache_key}"
        serialized = json.dumps(response_json)
        self._redis.setex(key, self._ttl_seconds, serialized)
