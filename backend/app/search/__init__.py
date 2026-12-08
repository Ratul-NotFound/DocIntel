"""Search indexing, embedding, and keyword/semantic/hybrid retrieval package."""

from app.search.chunker import TextChunk, chunk_pages
from app.search.embeddings import (
    DEFAULT_EMBEDDING_MODEL,
    EMBEDDING_DIMENSION,
    EmbeddingProvider,
    HashFallbackEmbeddingProvider,
    SentenceTransformerEmbeddingProvider,
    get_embedding_provider,
)
from app.search.hybrid import execute_hybrid_search, reciprocal_rank_fusion, search_documents
from app.search.keyword import (
    SearchFilters,
    build_keyword_search_queries,
    execute_keyword_search,
    make_snippet,
)
from app.search.semantic import build_semantic_search_queries, execute_semantic_search

__all__ = [
    "DEFAULT_EMBEDDING_MODEL",
    "EMBEDDING_DIMENSION",
    "EmbeddingProvider",
    "HashFallbackEmbeddingProvider",
    "SearchFilters",
    "SentenceTransformerEmbeddingProvider",
    "TextChunk",
    "build_keyword_search_queries",
    "build_semantic_search_queries",
    "chunk_pages",
    "execute_hybrid_search",
    "execute_keyword_search",
    "execute_semantic_search",
    "get_embedding_provider",
    "make_snippet",
    "reciprocal_rank_fusion",
    "search_documents",
]
