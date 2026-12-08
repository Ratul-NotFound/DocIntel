"""DocIntel document ingestion pipeline package."""

from app.pipeline.errors import (
    PIPELINE_ERROR_CODES,
    CorruptFileError,
    EmptyFileError,
    EncryptedFileError,
    OCRTimeoutError,
    PipelineError,
    UnsupportedTypeError,
)
from app.pipeline.image_ocr import OCRBackend, OCRRecognition, TesseractOCRBackend
from app.pipeline.models import (
    DocumentType,
    OverallMethod,
    PageMethod,
    ParsedDocument,
    ParsedPage,
    ParsedPageStatus,
    ParsedTable,
    ParsedTableRow,
    StepEvent,
)
from app.pipeline.pdf import get_pdf_page_count, process_pdf_page, render_page_png
from app.pipeline.router import parse_document
from app.pipeline.type_detect import DetectedFileType, detect_document_type

__all__ = [
    "CorruptFileError",
    "DetectedFileType",
    "DocumentType",
    "EmptyFileError",
    "EncryptedFileError",
    "OCRBackend",
    "OCRRecognition",
    "OCRTimeoutError",
    "OverallMethod",
    "PIPELINE_ERROR_CODES",
    "PageMethod",
    "ParsedDocument",
    "ParsedPage",
    "ParsedPageStatus",
    "ParsedTable",
    "ParsedTableRow",
    "PipelineError",
    "StepEvent",
    "TesseractOCRBackend",
    "UnsupportedTypeError",
    "detect_document_type",
    "get_pdf_page_count",
    "parse_document",
    "process_pdf_page",
    "render_page_png",
]
