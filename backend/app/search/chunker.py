"""Page-aware overlapping text chunker for search indexing."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.extraction.base import ExtractionPage


@dataclass(frozen=True)
class TextChunk:
    """Single overlapping chunk tied to a 1-based page number."""

    page_no: int
    chunk_index: int
    content: str
    start_char: int
    end_char: int
    metadata: dict[str, Any] | None = None


def _extract_page_tuple(
    item: ExtractionPage | tuple[int, str],
) -> tuple[int, str, dict[str, Any] | None]:
    if isinstance(item, ExtractionPage):
        meta: dict[str, Any] = {"method": item.method}
        if item.sheet_name:
            meta["sheet_name"] = item.sheet_name
        return item.page_no, item.text, meta
    page_no, text = item
    return page_no, text, None


def chunk_pages(
    pages: Sequence[ExtractionPage] | Sequence[tuple[int, str]],
    *,
    chunk_size: int = 800,
    overlap: int = 120,
) -> list[TextChunk]:
    """Split page texts into overlapping chunks while preserving page_no and chunk_index."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive.")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must satisfy 0 <= overlap < chunk_size.")

    chunks: list[TextChunk] = []
    chunk_index = 0

    for item in pages:
        page_no, raw_text, meta = _extract_page_tuple(item)
        text = raw_text.strip()
        if not text:
            continue

        text_len = len(text)
        start = 0
        while start < text_len:
            end = min(start + chunk_size, text_len)
            if end < text_len:
                # Snap end backward to nearest whitespace in the second half of the window
                search_floor = start + (chunk_size // 2)
                ws_pos = max(
                    text.rfind(" ", search_floor, end), text.rfind("\n", search_floor, end)
                )
                if ws_pos > search_floor:
                    end = ws_pos

            piece = text[start:end].strip()
            if piece:
                chunks.append(
                    TextChunk(
                        page_no=page_no,
                        chunk_index=chunk_index,
                        content=piece,
                        start_char=start,
                        end_char=end,
                        metadata=meta,
                    )
                )
                chunk_index += 1

            if end >= text_len:
                break

            next_start = end - overlap
            if next_start <= start:
                next_start = start + max(1, chunk_size - overlap)
            start = next_start

    return chunks
