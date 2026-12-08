"""Unit tests for text chunker, 384-d embeddings, SQL builders, and RRF hybrid search."""

import math
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.core.schemas.common import DocumentStatus
from app.core.schemas.search import SearchResultItem
from app.extraction.base import ExtractionPage
from app.search.chunker import chunk_pages
from app.search.embeddings import (
    EMBEDDING_DIMENSION,
    HashFallbackEmbeddingProvider,
    SentenceTransformerEmbeddingProvider,
)
from app.search.hybrid import reciprocal_rank_fusion
from app.search.keyword import SearchFilters, build_keyword_search_queries, make_snippet
from app.search.semantic import build_semantic_search_queries


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_chunker_preserves_pages_indices_and_overlap() -> None:
    page1_text = " ".join(f"word{i}" for i in range(250))
    page2_text = "Second page invoice summary total 1250 USD."
    pages = [
        ExtractionPage(page_no=1, text=page1_text, method="text"),
        ExtractionPage(page_no=2, text="   \n  ", method="text"),
        ExtractionPage(page_no=3, text=page2_text, method="ocr"),
    ]

    chunks = chunk_pages(pages, chunk_size=800, overlap=120)
    assert len(chunks) >= 3
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert all(c.page_no == 1 for c in chunks[:-1])
    assert chunks[-1].page_no == 3
    assert chunks[-1].content == page2_text

    # Verify overlap between first two chunks on page 1
    tail_of_first = chunks[0].content[-60:]
    assert tail_of_first.split()[0] in chunks[1].content

    with pytest.raises(ValueError):
        chunk_pages(pages, chunk_size=0, overlap=0)
    with pytest.raises(ValueError):
        chunk_pages(pages, chunk_size=100, overlap=100)


def test_hash_fallback_embeddings_are_384d_unit_vectors_and_semantic() -> None:
    provider = HashFallbackEmbeddingProvider()
    assert provider.dimension == EMBEDDING_DIMENSION == 384

    vecs = provider.embed_texts(
        [
            "Acme Corp Cloud Hosting Invoice 1250 USD",
            "Cloud Hosting services from Acme Corp",
            "Fresh bananas and dairy groceries receipt",
            "   ",
        ]
    )
    assert len(vecs) == 4
    for v in vecs:
        assert len(v) == 384
        norm = math.sqrt(sum(x * x for x in v))
        assert math.isclose(norm, 1.0, rel_tol=1e-6)

    sim_related = _cosine_similarity(vecs[0], vecs[1])
    sim_unrelated = _cosine_similarity(vecs[0], vecs[2])
    assert sim_related > sim_unrelated


def test_sentence_transformer_provider_dimension_and_lazy_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    import numpy as np

    class _FakeST:
        def __init__(self, model_name: str) -> None:
            self.model_name = model_name

        def encode(self, texts: list[str], **kwargs: object) -> np.ndarray:
            del kwargs
            return np.ones((len(texts), 384), dtype=np.float32) / math.sqrt(384)

    fake_mod = types.ModuleType("sentence_transformers")
    fake_mod.SentenceTransformer = _FakeST  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_mod)

    provider = SentenceTransformerEmbeddingProvider("sentence-transformers/all-MiniLM-L6-v2")
    assert provider.dimension == 384
    q_vec = provider.embed_query("Acme Cloud Hosting")
    assert len(q_vec) == 384
    assert math.isclose(math.sqrt(sum(x * x for x in q_vec)), 1.0, rel_tol=1e-5)


def test_reciprocal_rank_fusion_combines_and_ranks_correctly() -> None:
    doc_a = uuid4()
    doc_b = uuid4()
    doc_c = uuid4()

    item_a_kw = SearchResultItem(
        document_id=doc_a,
        filename="a.pdf",
        status=DocumentStatus.APPROVED,
        page_number=1,
        chunk_index=0,
        snippet="Acme Cloud Hosting",
        score=0.90,
        keyword_score=0.90,
        supplier_name="Acme Corp",
        invoice_number="INV-1",
        total=Decimal("1250.00"),
        currency="USD",
    )
    item_b_kw = SearchResultItem(
        document_id=doc_b,
        filename="b.pdf",
        status=DocumentStatus.VALIDATED,
        page_number=1,
        chunk_index=0,
        snippet="Acme Hosting",
        score=0.80,
        keyword_score=0.80,
    )
    item_b_sem = item_b_kw.model_copy(
        update={"score": 0.95, "keyword_score": None, "semantic_score": 0.95}
    )
    item_c_sem = SearchResultItem(
        document_id=doc_c,
        filename="c.pdf",
        status=DocumentStatus.NEEDS_REVIEW,
        page_number=2,
        chunk_index=1,
        snippet="Server infrastructure",
        score=0.85,
        semantic_score=0.85,
    )

    # doc_b appears at kw rank 2 and sem rank 1 -> highest combined RRF score!
    fused, total = reciprocal_rank_fusion(
        [item_a_kw, item_b_kw],
        [item_b_sem, item_c_sem],
        k=60,
        limit=10,
        offset=0,
    )
    assert total == 3
    assert [hit.document_id for hit in fused] == [doc_b, doc_a, doc_c]
    expected_b_score = round((1.0 / 62) + (1.0 / 61), 6)
    assert fused[0].score == expected_b_score
    assert fused[0].keyword_score == 0.80
    assert fused[0].semantic_score == 0.95

    # Pagination
    paged, paged_total = reciprocal_rank_fusion(
        [item_a_kw, item_b_kw],
        [item_b_sem, item_c_sem],
        k=60,
        limit=1,
        offset=1,
    )
    assert paged_total == 3
    assert len(paged) == 1
    assert paged[0].document_id == doc_a


def test_keyword_and_semantic_sql_builders_compile_with_postgres_dialect() -> None:
    filters = SearchFilters(status=DocumentStatus.APPROVED, supplier="Acme")
    kw_count, kw_stmt = build_keyword_search_queries(
        "Cloud Hosting", filters=filters, limit=10, offset=0
    )
    kw_sql = str(kw_stmt.compile(dialect=postgresql.dialect()))
    assert "websearch_to_tsquery" in kw_sql
    assert "ts_rank_cd" in kw_sql
    assert "chunks" in kw_sql
    assert str(kw_count.compile(dialect=postgresql.dialect()))

    sem_count, sem_stmt = build_semantic_search_queries(
        [0.0] * 384, filters=filters, limit=10, offset=0
    )
    sem_sql = str(sem_stmt.compile(dialect=postgresql.dialect()))
    assert "<=>" in sem_sql
    assert "chunks" in sem_sql
    assert str(sem_count.compile(dialect=postgresql.dialect()))

    snippet = make_snippet(
        "Header " * 30 + "Acme Cloud Hosting Invoice " + "Footer " * 30, "Cloud Hosting", max_len=80
    )
    assert "Cloud Hosting" in snippet
