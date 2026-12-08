"""Unit tests for the DocIntel ingestion pipeline (backend/app/pipeline)."""

import io
import json
import zipfile
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
import openpyxl
import pymupdf
import pytest
import xlrd
from PIL import Image, ImageDraw

from app.core.config import Settings
from app.pipeline import (
    CorruptFileError,
    EmptyFileError,
    EncryptedFileError,
    OCRRecognition,
    OCRTimeoutError,
    ParsedDocument,
    UnsupportedTypeError,
    get_pdf_page_count,
    parse_document,
    process_pdf_page,
    render_page_png,
)
from app.pipeline.cli import main as cli_main
from app.pipeline.image_ocr import TesseractOCRBackend, preprocess_image_for_ocr
from app.pipeline.pdf import process_pdf
from app.pipeline.type_detect import inspect_xlsx_zip


class FakeOCRBackend:
    """Deterministic in-memory OCR backend for testing without Tesseract binary."""

    def __init__(
        self,
        *,
        text: str = "INVOICE #INV-1001\nAcme Corp\nTotal: $250.00",
        confidence: float = 0.92,
        word_count: int = 6,
        osd_rotate_deg: int = 0,
        raise_timeout: bool = False,
    ) -> None:
        self.text = text
        self.confidence = confidence
        self.word_count = word_count
        self.osd_rotate_deg = osd_rotate_deg
        self.raise_timeout = raise_timeout
        self.calls: int = 0

    def detect_orientation(self, image: np.ndarray, timeout_seconds: int) -> int:
        return self.osd_rotate_deg

    def recognize(self, image: np.ndarray, timeout_seconds: int) -> OCRRecognition:
        self.calls += 1
        if self.raise_timeout:
            raise OCRTimeoutError("Simulated OCR timeout.")
        return OCRRecognition(
            text=self.text,
            confidence=self.confidence,
            word_count=self.word_count,
        )


def _make_text_image(
    text_lines: list[str],
    *,
    size: tuple[int, int] = (700, 260),
    rotate_deg: float = 0.0,
    add_noise: bool = False,
) -> Image.Image:
    """Create a synthetic crisp or degraded invoice image."""
    img = Image.new("RGB", size, color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    y = 30
    for line in text_lines:
        draw.text((40, y), line, fill=(0, 0, 0))
        y += 45

    if rotate_deg != 0.0:
        img = img.rotate(rotate_deg, expand=True, fillcolor=(255, 255, 255))

    if add_noise:
        arr = np.asarray(img).astype(np.int16)
        rng = np.random.default_rng(42)
        noise = rng.normal(0, 14, size=arr.shape).astype(np.int16)
        arr = np.clip(arr + noise, 0, 255).astype(np.uint8)
        arr = cv2.GaussianBlur(arr, (3, 3), 0)
        img = Image.fromarray(arr)
    return img


def _make_digital_pdf(path: Path, page_texts: list[str]) -> Path:
    """Generate a multi-page digital text PDF using PyMuPDF."""
    doc = pymupdf.open()
    for text in page_texts:
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 72), text, fontsize=11)
    doc.save(str(path))
    doc.close()
    return path


def _make_mixed_pdf(path: Path) -> Path:
    """Generate a PDF with page 1 digital text and page 2 scanned image-only."""
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text(
        (50, 72),
        "INVOICE #INV-2026-001\nSupplier: Acme Corp\nTotal: $1250.00\nCurrency: USD",
        fontsize=12,
    )

    img = _make_text_image(["SCANNED PAGE 2", "Amount Due: $400.00"])
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    p2 = doc.new_page(width=595, height=842)
    p2.insert_image(pymupdf.Rect(40, 40, 555, 400), stream=buf.getvalue())

    doc.save(str(path))
    doc.close()
    return path


def test_digital_pdf_and_preview_png(tmp_path: Path) -> None:
    pdf_path = _make_digital_pdf(
        tmp_path / "digital_invoice.pdf",
        [
            "INVOICE #INV-001\nAcme Supplies LLC\nSubtotal: 100.00\nTotal: 110.00",
            "Page 2 Appendix\nTerms: Net 30\nThank you for your business.",
        ],
    )

    doc = parse_document(pdf_path)

    assert doc.document_type == "pdf"
    assert doc.mime_type == "application/pdf"
    assert doc.page_count == 2
    assert doc.overall_method == "text"
    assert doc.mean_confidence == 1.0
    assert doc.warnings == []
    assert [p.page_no for p in doc.pages] == [1, 2]
    assert all(p.method == "text" and p.status == "ok" for p in doc.pages)
    assert "INV-001" in doc.pages[0].text
    assert "Net 30" in doc.pages[1].text

    stages = [ev.stage for ev in doc.step_events]
    assert stages[0] == "type_detect"
    assert stages.count("pdf_page_text") == 2
    assert stages[-1] == "pipeline_complete"

    png_bytes = render_page_png(pdf_path, 1, dpi=120)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")


def test_mixed_digital_and_scanned_pdf(tmp_path: Path) -> None:
    pdf_path = _make_mixed_pdf(tmp_path / "mixed.pdf")
    ocr = FakeOCRBackend(text="SCANNED PAGE 2\nAmount Due: $400.00", confidence=0.88)

    doc = parse_document(pdf_path, ocr_backend=ocr)

    assert doc.document_type == "pdf"
    assert doc.page_count == 2
    assert doc.overall_method == "mixed"
    assert doc.pages[0].method == "text"
    assert doc.pages[0].confidence == 1.0
    assert doc.pages[1].method == "ocr"
    assert doc.pages[1].confidence == 0.88
    assert doc.pages[1].metadata["dpi"] == 300
    assert doc.mean_confidence == 0.94
    assert ocr.calls == 1


def test_streaming_100_page_pdf_and_single_page_isolation(tmp_path: Path) -> None:
    pdf_path = _make_digital_pdf(
        tmp_path / "large_100.pdf",
        [f"Invoice Batch Page {i}\nReference: REF-{i:04d}\nAmount: 10.00" for i in range(1, 101)],
    )

    assert get_pdf_page_count(pdf_path) == 100

    single = process_pdf_page(pdf_path, 57)
    assert single.page_no == 57
    assert single.method == "text"
    assert "REF-0057" in single.text

    seen_pages: list[int] = []
    pages, _ = process_pdf(
        pdf_path, max_workers=4, page_callback=lambda p: seen_pages.append(p.page_no)
    )
    assert len(pages) == 100
    assert seen_pages == list(range(1, 101))
    assert pages[99].page_no == 100
    assert "REF-0100" in pages[99].text


def test_image_preprocessing_deskew_osd_and_low_quality_flag(tmp_path: Path) -> None:
    # Create an image with crisp horizontal lines tilted by ~5 degrees and Gaussian noise
    canvas = np.full((300, 700, 3), 255, dtype=np.uint8)
    cv2.putText(canvas, "INVOICE #9921", (60, 110), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (0, 0, 0), 3)
    cv2.putText(
        canvas, "TOTAL DUE: $980.00", (60, 190), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 3
    )
    rot_m = cv2.getRotationMatrix2D((350, 150), -5.0, 1.0)
    skewed = cv2.warpAffine(canvas, rot_m, (700, 300), borderValue=(255, 255, 255))

    osd_backend = FakeOCRBackend(osd_rotate_deg=90)
    preprocessed, meta = preprocess_image_for_ocr(skewed, ocr_backend=osd_backend)

    assert meta["osd_rotate_deg"] == 90
    assert preprocessed.ndim == 2
    assert set(np.unique(preprocessed)).issubset({0, 255})

    # Verify deskew detects ~5 degree tilt when OSD does not rotate 90 deg
    _, skew_meta = preprocess_image_for_ocr(skewed, ocr_backend=FakeOCRBackend(osd_rotate_deg=0))
    assert abs(skew_meta["deskew_angle_deg"]) >= 2.0

    # Degraded JPG saved to disk with low OCR confidence -> status="low_quality", text retained
    degraded_path = tmp_path / "degraded_scan.jpg"
    _make_text_image(["BLURRY INVOICE", "Total: $50.00"], rotate_deg=3.0, add_noise=True).save(
        degraded_path, format="JPEG"
    )
    low_conf_backend = FakeOCRBackend(
        text="BLURRY INVOICE\nTotal: $50.00",
        confidence=0.42,
        word_count=4,
    )
    settings = Settings(ocr_low_quality_threshold=60)
    doc = parse_document(degraded_path, settings=settings, ocr_backend=low_conf_backend)

    assert doc.document_type == "image"
    assert doc.mime_type == "image/jpeg"
    assert doc.overall_method == "ocr"
    assert doc.pages[0].status == "low_quality"
    assert doc.pages[0].confidence == 0.42
    assert "BLURRY INVOICE" in doc.pages[0].text
    assert any("below threshold" in w for w in doc.warnings)


def test_tesseract_backend_data_parsing_and_timeout() -> None:
    backend = TesseractOCRBackend()
    fake_data = {
        "text": ["", "INVOICE", "#101", "Total", "$50.00"],
        "conf": ["-1", "95", "85", "90", "80"],
        "block_num": [1, 1, 1, 1, 1],
        "par_num": [1, 1, 1, 1, 1],
        "line_num": [1, 1, 1, 2, 2],
    }
    dummy_img = np.full((64, 64), 255, dtype=np.uint8)

    with patch("app.pipeline.image_ocr.pytesseract.image_to_data", return_value=fake_data):
        rec = backend.recognize(dummy_img, timeout_seconds=10)
        assert rec.text == "INVOICE #101\nTotal $50.00"
        assert rec.confidence == 0.875
        assert rec.word_count == 4

    with (
        patch(
            "app.pipeline.image_ocr.pytesseract.image_to_data",
            side_effect=RuntimeError("Tesseract process timeout"),
        ),
        pytest.raises(OCRTimeoutError) as exc_info,
    ):
        backend.recognize(dummy_img, timeout_seconds=1)
    assert exc_info.value.error_code == "OCR_TIMEOUT"


def test_multipage_tiff_and_preview(tmp_path: Path) -> None:
    tiff_path = tmp_path / "scan_bundle.tiff"
    frames = [_make_text_image([f"TIFF FRAME {idx}", f"Invoice #{idx}"]) for idx in range(1, 4)]
    frames[0].save(tiff_path, format="TIFF", save_all=True, append_images=frames[1:])

    ocr = FakeOCRBackend(text="TIFF FRAME OK", confidence=0.91)
    doc = parse_document(tiff_path, ocr_backend=ocr)

    assert doc.document_type == "tiff"
    assert doc.mime_type == "image/tiff"
    assert doc.page_count == 3
    assert [p.page_no for p in doc.pages] == [1, 2, 3]
    assert ocr.calls == 3

    png_bytes = render_page_png(tiff_path, 2)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")


def test_image_decompression_bomb_guard(tmp_path: Path) -> None:
    png_path = tmp_path / "bomb.png"
    Image.new("RGB", (60, 60), color=(255, 255, 255)).save(png_path, format="PNG")

    from app.pipeline.image_ocr import process_image_file

    with pytest.raises(CorruptFileError) as exc_info:
        process_image_file(png_path, max_image_pixels=500, ocr_backend=FakeOCRBackend())
    assert exc_info.value.error_code == "CORRUPT_FILE"


def test_xlsx_multisheet_normalization_and_traceability(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "invoices.xlsx"
    wb = openpyxl.Workbook()

    ws1 = wb.active
    ws1.title = "Summary"
    ws1.append([None, None, None, None, None])  # row 1: empty
    ws1.append([None, "Acme Quarterly Export", None, None, None])  # row 2: preamble
    ws1.append([None, "Invoice No", None, "Supplier", "Total"])  # row 3: header (col 3 empty)
    ws1.append([None, "INV-100", None, "Acme Corp", 125.5])  # row 4
    ws1.append([None, None, None, None, None])  # row 5: empty
    ws1.append([None, "INV-101", None, "Beta LLC", 300])  # row 6

    ws_empty = wb.create_sheet("BlankSheet")
    ws_empty.append([None, "   ", None])

    ws2 = wb.create_sheet("LineItems")
    ws2.append(["Description", "Quantity", "Unit Price", "Line Total"])
    ws2.append(["Widget A", 2, 50.0, 100.0])

    wb.save(xlsx_path)
    wb.close()

    doc = parse_document(xlsx_path)

    assert doc.document_type == "xlsx"
    assert doc.overall_method == "table"
    assert doc.mean_confidence == 1.0
    assert doc.page_count == 2
    assert len(doc.tables) == 2
    assert any("BlankSheet" in w for w in doc.warnings)

    t1 = doc.tables[0]
    assert t1.sheet_name == "Summary"
    assert t1.header_row_index == 3
    assert t1.headers == ["Invoice No", "Supplier", "Total"]
    assert [r.row_index for r in t1.rows] == [4, 6]
    assert t1.rows[0].values == {"Invoice No": "INV-100", "Supplier": "Acme Corp", "Total": 125.5}
    assert "Sheet: Summary" in doc.pages[0].text
    assert "[row 4]" in doc.pages[0].text
    assert "Acme Quarterly Export" in doc.pages[0].text

    t2 = doc.tables[1]
    assert t2.sheet_name == "LineItems"
    assert t2.page_no == 2
    assert t2.rows[0].values["Description"] == "Widget A"


def test_xls_parsing_and_encrypted_xls(tmp_path: Path) -> None:
    # Minimal OLE2 magic header for type_detect to route as XLS
    xls_path = tmp_path / "legacy.xls"
    xls_path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512)

    class FakeSheet:
        name = "Invoices"
        nrows = 2
        ncols = 3

        def __init__(self) -> None:
            self._cells = [
                [
                    SimpleNamespace(ctype=xlrd.XL_CELL_TEXT, value="Invoice No"),
                    SimpleNamespace(ctype=xlrd.XL_CELL_TEXT, value="Date"),
                    SimpleNamespace(ctype=xlrd.XL_CELL_TEXT, value="Total"),
                ],
                [
                    SimpleNamespace(ctype=xlrd.XL_CELL_TEXT, value="INV-55"),
                    SimpleNamespace(ctype=xlrd.XL_CELL_DATE, value=46000.0),
                    SimpleNamespace(ctype=xlrd.XL_CELL_NUMBER, value=199.95),
                ],
            ]

        def cell(self, r: int, c: int) -> SimpleNamespace:
            return self._cells[r][c]

    fake_wb = SimpleNamespace(nsheets=1, datemode=0, sheet_by_index=lambda _: FakeSheet())

    with (
        patch("app.pipeline.spreadsheet.xlrd.open_workbook", return_value=fake_wb),
        patch(
            "app.pipeline.spreadsheet.xlrd.xldate_as_datetime",
            return_value=datetime(2026, 1, 15, 0, 0),
        ),
    ):
        doc = parse_document(xls_path)

    assert doc.document_type == "xls"
    assert doc.tables[0].sheet_name == "Invoices"
    assert doc.tables[0].rows[0].values == {
        "Invoice No": "INV-55",
        "Date": date(2026, 1, 15).isoformat(),
        "Total": 199.95,
    }

    with (
        patch(
            "app.pipeline.spreadsheet.xlrd.open_workbook",
            side_effect=xlrd.biffh.XLRDError("Workbook is encrypted"),
        ),
        pytest.raises(EncryptedFileError) as exc_info,
    ):
        parse_document(xls_path)
    assert exc_info.value.error_code == "ENCRYPTED_FILE"


def test_csv_utf8_bom_semicolon_and_latin1(tmp_path: Path) -> None:
    bom_csv = tmp_path / "semicolon_bom.csv"
    content = "\ufeffInvoice;Supplier;;Amount\n; ;\nINV-1;Acme;;45.50\n"
    bom_csv.write_bytes(content.encode("utf-8"))

    doc_bom = parse_document(bom_csv)
    assert doc_bom.document_type == "csv"
    assert doc_bom.overall_method == "table"
    assert doc_bom.tables[0].headers == ["Invoice", "Supplier", "Amount"]
    assert doc_bom.tables[0].rows[0].row_index == 3
    assert doc_bom.tables[0].rows[0].values == {
        "Invoice": "INV-1",
        "Supplier": "Acme",
        "Amount": "45.50",
    }
    assert doc_bom.pages[0].metadata["encoding"] == "utf-8-sig"
    assert doc_bom.pages[0].metadata["delimiter"] == ";"

    latin_csv = tmp_path / "latin1.csv"
    latin_csv.write_bytes("Invoice,Supplier,Total\nINV-2,Café Supplies,89.00\n".encode("latin-1"))

    doc_latin = parse_document(latin_csv)
    assert doc_latin.pages[0].metadata["encoding"] == "latin-1"
    assert doc_latin.pages[0].metadata["delimiter"] == ","
    assert doc_latin.tables[0].rows[0].values["Supplier"] == "Café Supplies"


def test_error_cases_empty_corrupt_encrypted_xlsm_and_zipbomb(tmp_path: Path) -> None:
    # 1. Empty 0-byte file
    empty_file = tmp_path / "empty.pdf"
    empty_file.write_bytes(b"")
    with pytest.raises(EmptyFileError) as e_empty:
        parse_document(empty_file)
    assert e_empty.value.error_code == "EMPTY_FILE"

    # 2. Corrupted PDF & corrupted PNG
    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"%PDF-1.4\nnot-actually-valid-pdf-xref-broken")
    with pytest.raises(CorruptFileError) as e_cpdf:
        parse_document(corrupt_pdf)
    assert e_cpdf.value.error_code == "CORRUPT_FILE"

    corrupt_png = tmp_path / "corrupt.png"
    corrupt_png.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDRbroken")
    with pytest.raises(CorruptFileError) as e_cpng:
        parse_document(corrupt_png, ocr_backend=FakeOCRBackend())
    assert e_cpng.value.error_code == "CORRUPT_FILE"

    # 3. Encrypted PDF
    encrypted_pdf = tmp_path / "encrypted.pdf"
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_text((50, 72), "Confidential Invoice")
    pdf_doc.save(
        str(encrypted_pdf),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw="user123",
        owner_pw="owner123",
    )
    pdf_doc.close()
    with pytest.raises(EncryptedFileError) as e_enc:
        parse_document(encrypted_pdf)
    assert e_enc.value.error_code == "ENCRYPTED_FILE"

    # 4. Macro-enabled .xlsm extension AND .xlsx disguised with vbaProject.bin
    xlsm_file = tmp_path / "macros.xlsm"
    xlsm_file.write_bytes(b"PK\x03\x04dummy")
    with pytest.raises(UnsupportedTypeError) as e_xlsm:
        parse_document(xlsm_file)
    assert e_xlsm.value.error_code == "UNSUPPORTED_TYPE"

    disguised_xlsm = tmp_path / "disguised.xlsx"
    with zipfile.ZipFile(disguised_xlsm, "w") as zf:
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("xl/vbaProject.bin", b"macro-payload")
    with pytest.raises(UnsupportedTypeError) as e_vba:
        parse_document(disguised_xlsm)
    assert e_vba.value.error_code == "UNSUPPORTED_TYPE"

    # 5. Zip-bomb guard on XLSX
    normal_xlsx = tmp_path / "bomb_check.xlsx"
    wb = openpyxl.Workbook()
    wb.active.append(["A", "B"])
    wb.active.append(["1", "2"])
    wb.save(normal_xlsx)
    wb.close()
    with pytest.raises(UnsupportedTypeError) as e_bomb:
        inspect_xlsx_zip(normal_xlsx, max_uncompressed_bytes=100, is_xlsx_hint=True)
    assert e_bomb.value.error_code == "UNSUPPORTED_TYPE"


def test_cli_outputs_valid_parsed_document_json_and_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    csv_path = tmp_path / "sample.csv"
    csv_path.write_text("Invoice,Total\nINV-9,150.00\n", encoding="utf-8")

    exit_code = cli_main([str(csv_path), "--compact"])
    captured = capsys.readouterr()
    assert exit_code == 0
    parsed = ParsedDocument.model_validate_json(captured.out)
    assert parsed.document_type == "csv"
    assert parsed.tables[0].rows[0].values["Invoice"] == "INV-9"

    empty_path = tmp_path / "zero.csv"
    empty_path.write_bytes(b"")
    err_code = cli_main([str(empty_path)])
    err_captured = capsys.readouterr()
    assert err_code == 1
    err_json = json.loads(err_captured.err)
    assert err_json["error"]["code"] == "EMPTY_FILE"
