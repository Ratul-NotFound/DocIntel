"""Streaming, memory-bounded PDF parser and page PNG renderer using PyMuPDF."""

import re
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pymupdf

from app.core.config import Settings, get_settings
from app.pipeline.errors import (
    CorruptFileError,
    EmptyFileError,
    EncryptedFileError,
    UnsupportedTypeError,
)
from app.pipeline.image_ocr import (
    OCRBackend,
    TesseractOCRBackend,
    ocr_numpy_image,
    render_image_frame_png,
)
from app.pipeline.models import ParsedPage, StepEvent
from app.pipeline.type_detect import detect_document_type

DEFAULT_OCR_DPI = 300
DEFAULT_PREVIEW_DPI = 150
DEFAULT_MAX_PDF_PAGES = 2000
DEFAULT_MAX_RENDER_PIXELS = 40_000_000  # ~160 MB RGBA cap per page
MIN_MEANINGFUL_CHARS = 20
IMAGE_DOMINATED_RATIO = 0.65
IMAGE_DOMINATED_SPARSE_CHARS = 50

_NON_MEANINGFUL_RE = re.compile(r"[\W_]+", re.UNICODE)


def _count_meaningful_chars(text: str) -> int:
    """Count alphanumeric characters after stripping whitespace and punctuation."""
    if not text:
        return 0
    return len(_NON_MEANINGFUL_RE.sub("", text))


def _compute_image_area_ratio(page: pymupdf.Page) -> float:
    """Estimate fraction of page area covered by embedded raster images."""
    page_area = float(abs(page.rect.get_area()))
    if page_area <= 0.0:
        return 0.0
    try:
        infos = page.get_image_info(xrefs=False)
    except Exception:
        return 0.0
    if not infos:
        return 0.0

    total_img_area = 0.0
    for info in infos:
        bbox = info.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        rect = pymupdf.Rect(bbox).intersect(page.rect)
        if not rect.is_empty:
            total_img_area += float(abs(rect.get_area()))
    return min(1.0, total_img_area / page_area)


def _open_pdf_guarded(
    file_path: str | Path,
    *,
    max_pages: int = DEFAULT_MAX_PDF_PAGES,
) -> pymupdf.Document:
    """Open a PDF with encryption, corruption, empty-doc, and page-limit checks."""
    path = Path(file_path)
    try:
        doc = pymupdf.open(str(path))
    except (pymupdf.FileDataError, RuntimeError, ValueError, OSError) as exc:
        raise CorruptFileError(f"Unable to open PDF '{path.name}': {exc}") from exc

    try:
        if doc.needs_pass and not doc.authenticate(""):
            raise EncryptedFileError(f"PDF '{path.name}' is password-protected.")
        if doc.is_encrypted and doc.needs_pass:
            raise EncryptedFileError(f"PDF '{path.name}' is password-protected.")

        page_count = len(doc)
        if page_count == 0:
            raise EmptyFileError(f"PDF '{path.name}' contains 0 pages.")
        if page_count > max_pages:
            raise CorruptFileError(
                f"PDF '{path.name}' exceeds maximum supported page count ({max_pages}).",
                details={"page_count": page_count, "max_pages": max_pages},
            )
    except Exception:
        doc.close()
        raise

    return doc


def get_pdf_page_count(
    file_path: str | Path,
    *,
    max_pages: int = DEFAULT_MAX_PDF_PAGES,
) -> int:
    """Validate PDF readability/encryption and return page count without loading pages."""
    doc = _open_pdf_guarded(file_path, max_pages=max_pages)
    try:
        return len(doc)
    finally:
        doc.close()


def _bounded_dpi_matrix(
    page: pymupdf.Page,
    target_dpi: int,
    max_render_pixels: int,
) -> tuple[pymupdf.Matrix, int]:
    """Compute a PyMuPDF zoom matrix clamped to max_render_pixels."""
    zoom = target_dpi / 72.0
    width_px = max(1.0, float(page.rect.width) * zoom)
    height_px = max(1.0, float(page.rect.height) * zoom)
    total_px = width_px * height_px

    effective_dpi = target_dpi
    if total_px > max_render_pixels:
        scale = (max_render_pixels / total_px) ** 0.5
        zoom *= scale
        effective_dpi = max(36, int(round(target_dpi * scale)))
    return pymupdf.Matrix(zoom, zoom), effective_dpi


def _rasterize_page_rgb(
    page: pymupdf.Page,
    *,
    dpi: int = DEFAULT_OCR_DPI,
    max_render_pixels: int = DEFAULT_MAX_RENDER_PIXELS,
) -> tuple[np.ndarray, int]:
    """Render a single PDF page to an RGB numpy array and immediately release the pixmap."""
    matrix, effective_dpi = _bounded_dpi_matrix(page, dpi, max_render_pixels)
    pix = page.get_pixmap(matrix=matrix, alpha=False)
    try:
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        if pix.n == 1:
            arr = np.repeat(arr, 3, axis=2)
        elif pix.n > 3:
            arr = arr[:, :, :3]
        return arr.copy(), effective_dpi
    finally:
        pix = None


def _process_open_pdf_page(
    page: pymupdf.Page,
    page_no: int,
    *,
    settings: Settings,
    ocr_backend: OCRBackend,
    ocr_dpi: int = DEFAULT_OCR_DPI,
    max_render_pixels: int = DEFAULT_MAX_RENDER_PIXELS,
) -> ParsedPage:
    """Process one already-opened PyMuPDF page via digital text or 300-DPI OCR."""
    started = time.perf_counter()
    raw_text = page.get_text("text") or ""
    meaningful_chars = _count_meaningful_chars(raw_text)
    image_ratio = _compute_image_area_ratio(page)

    needs_ocr = meaningful_chars < MIN_MEANINGFUL_CHARS or (
        image_ratio >= IMAGE_DOMINATED_RATIO and meaningful_chars < IMAGE_DOMINATED_SPARSE_CHARS
    )

    if not needs_ocr:
        duration_ms = max(0, int((time.perf_counter() - started) * 1000))
        return ParsedPage(
            page_no=page_no,
            method="text",
            text=raw_text.strip(),
            confidence=1.0,
            status="ok",
            warnings=[],
            duration_ms=duration_ms,
            metadata={
                "meaningful_chars": meaningful_chars,
                "image_area_ratio": round(image_ratio, 4),
            },
        )

    rgb_array, effective_dpi = _rasterize_page_rgb(
        page,
        dpi=ocr_dpi,
        max_render_pixels=max_render_pixels,
    )
    ocr_page = ocr_numpy_image(
        rgb_array,
        page_no=page_no,
        settings=settings,
        ocr_backend=ocr_backend,
        extra_metadata={
            "dpi": effective_dpi,
            "digital_meaningful_chars": meaningful_chars,
            "image_area_ratio": round(image_ratio, 4),
        },
    )
    total_ms = max(0, int((time.perf_counter() - started) * 1000))
    ocr_page.duration_ms = total_ms
    return ocr_page


def process_pdf_page(
    file_path: str | Path,
    page_no: int,
    settings: Settings | None = None,
    *,
    ocr_backend: OCRBackend | None = None,
    ocr_dpi: int = DEFAULT_OCR_DPI,
    max_render_pixels: int = DEFAULT_MAX_RENDER_PIXELS,
    max_pages: int = DEFAULT_MAX_PDF_PAGES,
) -> ParsedPage:
    """Process a single 1-based PDF page in isolation (safe for Celery per-page tasks)."""
    if page_no < 1:
        raise ValueError("page_no must be >= 1.")

    cfg = settings or get_settings()
    backend = ocr_backend or TesseractOCRBackend()
    doc = _open_pdf_guarded(file_path, max_pages=max_pages)
    try:
        if page_no > len(doc):
            raise IndexError(f"Page {page_no} out of range (total pages: {len(doc)}).")
        page = doc[page_no - 1]
        return _process_open_pdf_page(
            page,
            page_no,
            settings=cfg,
            ocr_backend=backend,
            ocr_dpi=ocr_dpi,
            max_render_pixels=max_render_pixels,
        )
    except (EncryptedFileError, CorruptFileError, EmptyFileError, IndexError, ValueError):
        raise
    except Exception as exc:
        if isinstance(exc, RuntimeError):
            raise CorruptFileError(f"Failed to parse PDF page {page_no}: {exc}") from exc
        raise
    finally:
        doc.close()


def process_pdf(
    file_path: str | Path,
    *,
    settings: Settings | None = None,
    ocr_backend: OCRBackend | None = None,
    max_workers: int = 1,
    ocr_dpi: int = DEFAULT_OCR_DPI,
    max_render_pixels: int = DEFAULT_MAX_RENDER_PIXELS,
    max_pages: int = DEFAULT_MAX_PDF_PAGES,
    page_callback: Callable[[ParsedPage], None] | None = None,
) -> tuple[list[ParsedPage], list[StepEvent]]:
    """Stream all PDF pages with bounded memory and optional bounded thread parallelism."""
    cfg = settings or get_settings()
    backend = ocr_backend or TesseractOCRBackend()
    path = Path(file_path)

    pages: list[ParsedPage] = []
    events: list[StepEvent] = []

    if max_workers <= 1:
        doc = _open_pdf_guarded(path, max_pages=max_pages)
        try:
            total_pages = len(doc)
            for page_no in range(1, total_pages + 1):
                parsed_page = _process_open_pdf_page(
                    doc[page_no - 1],
                    page_no,
                    settings=cfg,
                    ocr_backend=backend,
                    ocr_dpi=ocr_dpi,
                    max_render_pixels=max_render_pixels,
                )
                if page_callback is not None:
                    page_callback(parsed_page)
                pages.append(parsed_page)
                events.append(
                    StepEvent(
                        stage=f"pdf_page_{parsed_page.method}",
                        page_number=page_no,
                        duration_ms=parsed_page.duration_ms,
                        status=parsed_page.status,
                        details={
                            "method": parsed_page.method,
                            "confidence": parsed_page.confidence,
                            **parsed_page.metadata,
                        },
                    )
                )
        finally:
            doc.close()
        return pages, events

    total_pages = get_pdf_page_count(path, max_pages=max_pages)
    batch_size = max(max_workers * 2, 4)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for start in range(1, total_pages + 1, batch_size):
            end = min(total_pages, start + batch_size - 1)
            futures: list[tuple[int, Future[ParsedPage]]] = [
                (
                    page_no,
                    pool.submit(
                        process_pdf_page,
                        path,
                        page_no,
                        cfg,
                        ocr_backend=backend,
                        ocr_dpi=ocr_dpi,
                        max_render_pixels=max_render_pixels,
                        max_pages=max_pages,
                    ),
                )
                for page_no in range(start, end + 1)
            ]
            for page_no, future in futures:
                parsed_page = future.result()
                if page_callback is not None:
                    page_callback(parsed_page)
                pages.append(parsed_page)
                events.append(
                    StepEvent(
                        stage=f"pdf_page_{parsed_page.method}",
                        page_number=page_no,
                        duration_ms=parsed_page.duration_ms,
                        status=parsed_page.status,
                        details={
                            "method": parsed_page.method,
                            "confidence": parsed_page.confidence,
                            **parsed_page.metadata,
                        },
                    )
                )

    return pages, events


def render_page_png(
    file_path: str | Path,
    page_no: int,
    dpi: int = DEFAULT_PREVIEW_DPI,
    *,
    max_render_pixels: int = DEFAULT_MAX_RENDER_PIXELS,
) -> bytes:
    """Render a 1-based PDF page or image/TIFF frame to PNG bytes for API previews."""
    if page_no < 1:
        raise ValueError("page_no must be >= 1.")

    detected = detect_document_type(file_path)
    if detected.document_type == "pdf":
        doc = _open_pdf_guarded(file_path)
        try:
            if page_no > len(doc):
                raise IndexError(f"Page {page_no} out of range (total pages: {len(doc)}).")
            page = doc[page_no - 1]
            matrix, _ = _bounded_dpi_matrix(page, dpi, max_render_pixels)
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            try:
                return pix.tobytes("png")
            finally:
                pix = None
        finally:
            doc.close()

    if detected.document_type in {"image", "tiff"}:
        return render_image_frame_png(file_path, page_no=page_no)

    raise UnsupportedTypeError(
        f"Page image rendering is not supported for '{detected.document_type}' documents."
    )
