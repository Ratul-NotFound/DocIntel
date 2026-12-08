"""Deterministic synthetic evaluation dataset generator for DocIntel (>= 105 docs).

Generates labeled invoices across 5 categories with zero real PII:
- 40 digital PDFs (varied templates, currencies USD/EUR/GBP/JPY, with/without tax, multi-page)
- 20 scanned-style PDFs (rasterized with synthetic rotation, blur, and noise)
- 20 images (PNG, JPG, multi-page TIFF: clean, rotated 5-12 deg, Gaussian blur, salt-and-pepper)
- 15 spreadsheets (multi-sheet XLSX, CSV with comma/semicolon/tab delimiters, UTF-8/BOM/Latin-1)
- 12 edge/error-injected documents (missing fields, math errors, invalid dates/currency,
  duplicate invoice, PDF-vs-CSV cross-doc mismatch pair, plus corrupt & empty negative files)

Usage:
    python -m eval.scripts.generate_dataset
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import openpyxl
import pymupdf
from faker import Faker
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = REPO_ROOT / "eval" / "dataset"

SEED = 42

CURRENCY_SYMBOLS: dict[str, str] = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "JPY": "¥",
}

TAX_RATES: dict[str, Decimal] = {
    "USD": Decimal("0.08"),
    "EUR": Decimal("0.20"),
    "GBP": Decimal("0.20"),
    "JPY": Decimal("0.10"),
}

SERVICE_CATALOG: tuple[str, ...] = (
    "Cloud Compute Hosting",
    "Managed Database Cluster",
    "API Gateway Bandwidth",
    "Security Audit Retainer",
    "Data Pipeline Engineering",
    "Document OCR License",
    "Enterprise Support Tier",
    "Storage Archive Volume",
    "Analytics Dashboard Seat",
    "Compliance Consulting",
)


def _quantize_money(val: Decimal, currency: str) -> Decimal:
    if currency == "JPY":
        return val.quantize(Decimal(1))
    return val.quantize(Decimal("0.01"))


def _format_money(val: Decimal, currency: str, *, with_symbol: bool = True) -> str:
    q = _quantize_money(val, currency)
    formatted = f"{q:,.0f}" if currency == "JPY" else f"{q:,.2f}"
    if with_symbol:
        return f"{CURRENCY_SYMBOLS.get(currency, '')}{formatted}"
    return str(q)


def _format_plain_decimal(val: Decimal, currency: str) -> str:
    return str(_quantize_money(val, currency))


def _make_invoice_spec(
    rng: random.Random,
    fake: Faker,
    *,
    seq: int,
    currency: str = "USD",
    include_tax: bool = True,
    num_items: int = 2,
    invoice_date: date | None = None,
    supplier_override: str | None = None,
    invoice_number_override: str | None = None,
) -> dict[str, Any]:
    inv_num = invoice_number_override or f"INV-2026-{1000 + seq:04d}"
    inv_date = invoice_date or (date(2026, 1, 10) + timedelta(days=rng.randint(0, 300)))
    supplier = supplier_override or f"{fake.company()} {rng.choice(['LLC', 'Inc', 'Ltd', 'GmbH'])}"
    # Avoid commas inside supplier/customer names that look ambiguous in plain CSVs
    supplier = supplier.replace(",", "")
    customer = fake.company().replace(",", "")

    line_items: list[dict[str, str]] = []
    subtotal = Decimal(0)
    chosen_descs = rng.sample(SERVICE_CATALOG, k=min(num_items, len(SERVICE_CATALOG)))

    for desc in chosen_descs:
        qty = Decimal(str(rng.randint(1, 8)))
        if currency == "JPY":
            unit_price = Decimal(str(rng.randrange(2000, 25000, 500)))
        else:
            cents = rng.choice(["00", "25", "50", "75"])
            unit_price = Decimal(f"{rng.randint(45, 650)}.{cents}")
        line_total = _quantize_money(qty * unit_price, currency)
        subtotal += line_total
        line_items.append(
            {
                "description": desc,
                "quantity": str(qty),
                "unit_price": _format_plain_decimal(unit_price, currency),
                "line_total": _format_plain_decimal(line_total, currency),
            }
        )

    subtotal = _quantize_money(subtotal, currency)
    if include_tax:
        tax = _quantize_money(subtotal * TAX_RATES.get(currency, Decimal("0.10")), currency)
    else:
        tax = None
    total = _quantize_money(subtotal + (tax if tax is not None else Decimal(0)), currency)

    return {
        "invoice_number": inv_num,
        "invoice_date": inv_date.isoformat(),
        "supplier_name": supplier,
        "customer_name": customer,
        "subtotal": _format_plain_decimal(subtotal, currency),
        "tax": _format_plain_decimal(tax, currency) if tax is not None else None,
        "total": _format_plain_decimal(total, currency),
        "currency": currency,
        "line_items": line_items,
    }


def _format_display_date(iso_date: str, style: str) -> str:
    d = date.fromisoformat(iso_date)
    if style == "us":
        return d.strftime("%m/%d/%Y")
    if style == "slash_iso":
        return d.strftime("%Y/%m/%d")
    if style == "text":
        return d.strftime("%d %b %Y")
    return iso_date


def _build_invoice_page_lines(
    spec: dict[str, Any],
    *,
    template: str = "standard_table",
    date_style: str = "iso",
    omit_fields: set[str] | None = None,
) -> list[list[str]]:
    """Build 1 or 2 pages of deterministic invoice text lines."""
    omit = omit_fields or set()
    ccy = spec["currency"]
    disp_date = _format_display_date(spec["invoice_date"], date_style)

    p1_lines: list[str] = []
    if template == "unlabeled_supplier":
        p1_lines.append(spec["supplier_name"])
        p1_lines.append("TAX INVOICE")
    elif template == "modern_pipe":
        p1_lines.append("COMMERCIAL INVOICE")
        if "supplier_name" not in omit:
            p1_lines.append(f"Vendor: {spec['supplier_name']}")
    else:
        p1_lines.append("INVOICE")
        if "supplier_name" not in omit:
            p1_lines.append(f"Supplier: {spec['supplier_name']}")

    if "invoice_number" not in omit:
        label = "Inv No:" if template == "modern_pipe" else "INVOICE #"
        sep = " " if template == "modern_pipe" else ""
        p1_lines.append(f"{label}{sep}{spec['invoice_number']}")

    if "invoice_date" not in omit:
        lbl = "Date of Issue:" if template == "modern_pipe" else "Invoice Date:"
        p1_lines.append(f"{lbl} {disp_date}")

    if "customer_name" not in omit:
        lbl = "Client:" if template == "modern_pipe" else "Bill To:"
        p1_lines.append(f"{lbl} {spec['customer_name']}")

    if "currency" not in omit:
        lbl = "Curr:" if template == "modern_pipe" else "Currency:"
        p1_lines.append(f"{lbl} {ccy}")

    p1_lines.append("-" * 58)
    item_lines: list[str] = []
    for li in spec["line_items"]:
        u_str = _format_money(Decimal(li["unit_price"]), ccy)
        t_str = _format_money(Decimal(li["line_total"]), ccy)
        if template == "modern_pipe":
            item_lines.append(f"{li['description']} | {li['quantity']} | {u_str} | {t_str}")
        elif template == "qty_x":
            item_lines.append(f"{li['description']} - {li['quantity']} x {u_str} = {t_str}")
        else:
            item_lines.append(f"{li['description']} {li['quantity']} {u_str} {t_str}")

    summary_lines: list[str] = ["-" * 58]
    if "subtotal" not in omit and spec["subtotal"] is not None:
        sub_label = "Sub-Total:" if template == "modern_pipe" else "Subtotal:"
        summary_lines.append(f"{sub_label} {_format_money(Decimal(spec['subtotal']), ccy)}")
    if "tax" not in omit and spec["tax"] is not None:
        tax_label = "VAT (20%):" if ccy in {"EUR", "GBP"} else "Tax:"
        summary_lines.append(f"{tax_label} {_format_money(Decimal(spec['tax']), ccy)}")
    if "total" not in omit and spec["total"] is not None:
        tot_label = "Grand Total:" if template == "modern_pipe" else "Total:"
        summary_lines.append(f"{tot_label} {_format_money(Decimal(spec['total']), ccy)}")

    if template == "multipage_two_page" and len(item_lines) >= 2:
        split_at = max(1, len(item_lines) // 2)
        p1 = p1_lines + item_lines[:split_at] + ["Continued on page 2..."]
        p2 = (
            [f"INVOICE #{spec['invoice_number']} - Page 2", "-" * 58]
            + item_lines[split_at:]
            + summary_lines
        )
        return [p1, p2]

    return [p1_lines + item_lines + summary_lines]


def _render_lines_to_pdf_bytes(
    pages_lines: list[list[str]],
    *,
    font_size: int = 11,
    line_height: int = 18,
) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    _, height = A4
    for page_lines in pages_lines:
        c.setFont("Helvetica", font_size)
        y = height - 56
        for line in page_lines:
            if line.startswith(("INVOICE", "COMMERCIAL", "TAX")):
                c.setFont("Helvetica-Bold", font_size + 2)
            else:
                c.setFont("Helvetica", font_size)
            c.drawString(48, y, line)
            y -= line_height
        c.showPage()
    c.save()
    return buf.getvalue()


def _rasterize_pdf_pages(pdf_bytes: bytes, *, dpi: int = 160) -> list[Image.Image]:
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    zoom = dpi / 72.0
    mat = pymupdf.Matrix(zoom, zoom)
    images: list[Image.Image] = []
    try:
        for page in doc:
            pix = page.get_pixmap(matrix=mat, alpha=False)
            # Crop vertical whitespace slightly to keep compact files while preserving full content
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            crop_h = min(pix.height, max(520, int(pix.height * 0.52)))
            images.append(img.crop((0, 0, pix.width, crop_h)))
    finally:
        doc.close()
    return images


def _degrade_image(
    img: Image.Image,
    np_rng: np.random.Generator,
    mode: str,
    *,
    angle_deg: float = 0.0,
) -> Image.Image:
    out = img.copy()
    if mode == "clean":
        return out

    if angle_deg != 0.0:
        fill = 255 if out.mode == "L" else (255, 255, 255)
        out = out.rotate(angle_deg, expand=True, fillcolor=fill)

    arr = np.asarray(out).copy()

    if mode in {"mild_scan", "noisy_skew", "noisy"}:
        sigma = 6.0 if mode == "mild_scan" else 13.0
        noise = np_rng.normal(0.0, sigma, size=arr.shape)
        arr = np.clip(arr.astype(np.float32) + noise, 0, 255).astype(np.uint8)

    if mode in {"blur_scan", "noisy"}:
        # Salt-and-pepper noise (~0.5% to 1.0%)
        prob = 0.004 if mode == "blur_scan" else 0.008
        mask = np_rng.random(arr.shape[:2])
        arr[mask < (prob / 2.0)] = 0
        arr[mask > (1.0 - prob / 2.0)] = 255

    if mode in {"mild_scan", "blur_scan", "blurred"}:
        ksize = (5, 5) if mode == "blurred" else (3, 3)
        arr = cv2.GaussianBlur(arr, ksize, 0)

    return Image.fromarray(arr)


def _images_to_scanned_pdf(images: list[Image.Image], out_path: Path) -> None:
    pdf_doc = pymupdf.open()
    try:
        for img in images:
            gray = img.convert("L")
            buf = io.BytesIO()
            gray.save(buf, format="JPEG", quality=82, optimize=True)
            page = pdf_doc.new_page(width=595, height=450)
            page.insert_image(pymupdf.Rect(18, 18, 577, 432), stream=buf.getvalue())
        pdf_doc.save(str(out_path), deflate=True)
    finally:
        pdf_doc.close()


def _write_invoice_csv(
    path: Path,
    spec: dict[str, Any],
    *,
    delimiter: str = ",",
    encoding: str = "utf-8",
) -> None:
    headers = [
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "description",
        "quantity",
        "unit_price",
        "line_total",
        "subtotal",
        "tax",
        "total",
        "currency",
    ]
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter=delimiter)
    writer.writerow(headers)
    for li in spec["line_items"]:
        writer.writerow(
            [
                spec["invoice_number"],
                spec["invoice_date"],
                spec["supplier_name"],
                spec["customer_name"],
                li["description"],
                li["quantity"],
                li["unit_price"],
                li["line_total"],
                spec["subtotal"],
                spec["tax"] if spec["tax"] is not None else "0.00",
                spec["total"],
                spec["currency"],
            ]
        )
    path.write_bytes(buf.getvalue().encode(encoding))


def _write_summary_csv(path: Path, specs: list[dict[str, Any]], *, delimiter: str = ",") -> None:
    headers = [
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "total",
        "currency",
    ]
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter=delimiter)
    writer.writerow(headers)
    for spec in specs:
        writer.writerow(
            [
                spec["invoice_number"],
                spec["invoice_date"],
                spec["supplier_name"],
                spec["customer_name"],
                spec["total"],
                spec["currency"],
            ]
        )
    path.write_bytes(buf.getvalue().encode("utf-8"))


def _write_invoice_xlsx(
    path: Path,
    sheet_specs: list[tuple[str, dict[str, Any] | None]],
) -> None:
    wb = openpyxl.Workbook()
    first = True
    headers = [
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "description",
        "quantity",
        "unit_price",
        "line_total",
        "subtotal",
        "tax",
        "total",
        "currency",
    ]
    for sheet_name, spec in sheet_specs:
        ws = wb.active if first else wb.create_sheet(title=sheet_name)
        ws.title = sheet_name
        first = False
        if spec is None:
            continue
        ws.append(headers)
        for li in spec["line_items"]:
            ws.append(
                [
                    spec["invoice_number"],
                    spec["invoice_date"],
                    spec["supplier_name"],
                    spec["customer_name"],
                    li["description"],
                    li["quantity"],
                    li["unit_price"],
                    li["line_total"],
                    spec["subtotal"],
                    spec["tax"] if spec["tax"] is not None else "0.00",
                    spec["total"],
                    spec["currency"],
                ]
            )
    wb.save(path)


def generate_dataset(output_dir: Path = DEFAULT_OUTPUT_DIR, *, seed: int = SEED) -> dict[str, Any]:
    """Generate the deterministic >= 105-document synthetic dataset and manifest.json."""
    rng = random.Random(seed)
    np_rng = np.random.default_rng(seed)
    fake = Faker()
    fake.seed_instance(seed)

    for sub in ("digital_pdf", "scanned_pdf", "images", "spreadsheets", "edge_cases"):
        (output_dir / sub).mkdir(parents=True, exist_ok=True)

    docs_manifest: list[dict[str, Any]] = []
    seq = 1

    # ------------------------------------------------------------------
    # 1. Digital PDFs (40 docs)
    # ------------------------------------------------------------------
    digital_templates = (
        ["standard_table"] * 12
        + ["modern_pipe"] * 10
        + ["multipage_two_page"] * 8
        + ["qty_x"] * 6
        + ["unlabeled_supplier"] * 4
    )
    currencies = ["USD", "USD", "EUR", "GBP", "JPY"]
    date_styles = ["iso", "us", "text", "slash_iso"]

    first_digital_spec: dict[str, Any] | None = None

    for idx, tpl in enumerate(digital_templates, start=1):
        ccy = currencies[idx % len(currencies)]
        include_tax = (idx % 5) != 0
        num_items = 4 if tpl == "multipage_two_page" else rng.randint(1, 3)
        d_style = date_styles[idx % len(date_styles)]

        spec = _make_invoice_spec(
            rng,
            fake,
            seq=seq,
            currency=ccy,
            include_tax=include_tax,
            num_items=num_items,
        )
        if idx == 1:
            first_digital_spec = spec
        seq += 1

        pages_lines = _build_invoice_page_lines(spec, template=tpl, date_style=d_style)
        pdf_bytes = _render_lines_to_pdf_bytes(pages_lines)
        rel_path = f"digital_pdf/digital_pdf_{idx:03d}.pdf"
        (output_dir / rel_path).write_bytes(pdf_bytes)

        docs_manifest.append(
            {
                "doc_id": f"digital_pdf_{idx:03d}",
                "relative_path": rel_path,
                "doc_category": "digital_pdf",
                "template": tpl,
                "file_format": "pdf",
                "page_count": len(pages_lines),
                "should_fail_pipeline": False,
                "expected_error_code": None,
                "expected_validation_codes": [],
                "duplicate_of": None,
                "cross_doc_pair": None,
                "reference_ocr_text": None,
                "degradation": None,
                "ground_truth": spec,
                "ground_truth_invoices": [spec],
            }
        )

    # ------------------------------------------------------------------
    # 2. Scanned-style PDFs (20 docs)
    # ------------------------------------------------------------------
    scan_modes = ["mild_scan"] * 8 + ["noisy_skew"] * 7 + ["blur_scan"] * 5
    for idx, mode in enumerate(scan_modes, start=1):
        ccy = currencies[idx % 4]  # USD, EUR, GBP
        tpl = "modern_pipe" if idx % 2 == 0 else "standard_table"
        spec = _make_invoice_spec(rng, fake, seq=seq, currency=ccy, include_tax=True, num_items=2)
        seq += 1

        pages_lines = _build_invoice_page_lines(spec, template=tpl, date_style="iso")
        ref_pdf_bytes = _render_lines_to_pdf_bytes(pages_lines, font_size=12, line_height=20)
        raster_imgs = _rasterize_pdf_pages(ref_pdf_bytes, dpi=140)

        angle = (
            rng.choice([-2.2, -1.5, 1.5, 2.3])
            if mode == "mild_scan"
            else rng.choice([-4.5, -3.2, 3.5, 4.8])
            if mode == "noisy_skew"
            else 0.0
        )
        degraded_imgs = [
            _degrade_image(im.convert("L"), np_rng, mode, angle_deg=angle) for im in raster_imgs
        ]
        rel_path = f"scanned_pdf/scanned_pdf_{idx:03d}.pdf"
        _images_to_scanned_pdf(degraded_imgs, output_dir / rel_path)

        ref_text = "\n".join("\n".join(lines) for lines in pages_lines)
        docs_manifest.append(
            {
                "doc_id": f"scanned_pdf_{idx:03d}",
                "relative_path": rel_path,
                "doc_category": "scanned_pdf",
                "template": tpl,
                "file_format": "pdf",
                "page_count": len(degraded_imgs),
                "should_fail_pipeline": False,
                "expected_error_code": None,
                "expected_validation_codes": [],
                "duplicate_of": None,
                "cross_doc_pair": None,
                "reference_ocr_text": ref_text,
                "degradation": {"mode": mode, "angle_deg": angle},
                "ground_truth": spec,
                "ground_truth_invoices": [spec],
            }
        )

    # ------------------------------------------------------------------
    # 3. Images: PNG, JPG, Multi-page TIFF (20 docs)
    # ------------------------------------------------------------------
    image_specs = (
        [("png", "clean")] * 2
        + [("png", "rotated")] * 2
        + [("png", "blurred")] * 2
        + [("png", "noisy")] * 2
        + [("jpg", "clean")] * 2
        + [("jpg", "rotated")] * 2
        + [("jpg", "blurred")] * 2
        + [("jpg", "noisy")] * 2
        + [("tiff", "clean")] * 1
        + [("tiff", "rotated")] * 1
        + [("tiff", "blurred")] * 1
        + [("tiff", "noisy")] * 1
    )
    rot_angles = [5.5, -7.0, 8.5, -10.0, 11.5]

    for idx, (fmt, mode) in enumerate(image_specs, start=1):
        ccy = ["USD", "EUR", "GBP"][idx % 3]
        tpl = "multipage_two_page" if fmt == "tiff" else "standard_table"
        spec = _make_invoice_spec(
            rng,
            fake,
            seq=seq,
            currency=ccy,
            include_tax=True,
            num_items=3 if fmt == "tiff" else 2,
        )
        seq += 1

        pages_lines = _build_invoice_page_lines(spec, template=tpl, date_style="iso")
        ref_pdf_bytes = _render_lines_to_pdf_bytes(pages_lines, font_size=12, line_height=20)
        raster_imgs = _rasterize_pdf_pages(ref_pdf_bytes, dpi=140)

        angle = rot_angles[idx % len(rot_angles)] if mode == "rotated" else 0.0
        degraded_imgs = [
            _degrade_image(im.convert("L"), np_rng, mode, angle_deg=angle) for im in raster_imgs
        ]

        rel_path = f"images/image_{idx:03d}.{fmt}"
        out_path = output_dir / rel_path
        if fmt == "png":
            degraded_imgs[0].save(out_path, format="PNG", optimize=True)
        elif fmt == "jpg":
            degraded_imgs[0].save(out_path, format="JPEG", quality=85, optimize=True)
        else:
            degraded_imgs[0].save(
                out_path,
                format="TIFF",
                save_all=True,
                append_images=degraded_imgs[1:],
                compression="tiff_deflate",
            )

        ref_text = "\n".join("\n".join(lines) for lines in pages_lines)
        docs_manifest.append(
            {
                "doc_id": f"image_{idx:03d}",
                "relative_path": rel_path,
                "doc_category": "images",
                "template": tpl,
                "file_format": fmt,
                "page_count": len(degraded_imgs),
                "should_fail_pipeline": False,
                "expected_error_code": None,
                "expected_validation_codes": [],
                "duplicate_of": None,
                "cross_doc_pair": None,
                "reference_ocr_text": ref_text,
                "degradation": {"mode": mode, "angle_deg": angle},
                "ground_truth": spec,
                "ground_truth_invoices": [spec],
            }
        )

    # ------------------------------------------------------------------
    # 4. Spreadsheets: Multi-sheet XLSX (5) + CSV (10) = 15 docs
    # ------------------------------------------------------------------
    for idx in range(1, 6):
        spec1 = _make_invoice_spec(
            rng, fake, seq=seq, currency=["USD", "EUR", "GBP"][idx % 3], num_items=2
        )
        seq += 1
        rel_path = f"spreadsheets/sheet_{idx:03d}.xlsx"
        if idx <= 3:
            # Sheet 1 has invoice, Sheet 2 is empty (tests empty-sheet skip)
            _write_invoice_xlsx(output_dir / rel_path, [("Invoices", spec1), ("Notes", None)])
            gt_list = [spec1]
            page_cnt = 1
        else:
            # Multi-sheet with 2 active invoice sheets
            spec2 = _make_invoice_spec(rng, fake, seq=seq, currency="EUR", num_items=2)
            seq += 1
            _write_invoice_xlsx(
                output_dir / rel_path, [("US_Invoices", spec1), ("EU_Invoices", spec2)]
            )
            gt_list = [spec1, spec2]
            page_cnt = 2

        docs_manifest.append(
            {
                "doc_id": f"spreadsheet_xlsx_{idx:03d}",
                "relative_path": rel_path,
                "doc_category": "spreadsheets",
                "template": "xlsx_multisheet",
                "file_format": "xlsx",
                "page_count": page_cnt,
                "should_fail_pipeline": False,
                "expected_error_code": None,
                "expected_validation_codes": [],
                "duplicate_of": None,
                "cross_doc_pair": None,
                "reference_ocr_text": None,
                "degradation": None,
                "ground_truth": spec1,
                "ground_truth_invoices": gt_list,
            }
        )

    csv_configs = [
        (",", "utf-8", None),
        (",", "utf-8", None),
        (",", "utf-8", None),
        (",", "utf-8", None),
        (";", "utf-8-sig", None),
        (";", "utf-8-sig", None),
        (";", "utf-8-sig", None),
        (";", "latin-1", "Société Générale Tech"),
        (";", "latin-1", "Müller Logistik GmbH"),
        ("\t", "latin-1", "Café Nord Solutions"),
    ]
    for idx, (delim, enc, sup_override) in enumerate(csv_configs, start=1):
        spec = _make_invoice_spec(
            rng,
            fake,
            seq=seq,
            currency="EUR" if enc == "latin-1" else "USD",
            num_items=2,
            supplier_override=sup_override,
        )
        seq += 1
        rel_path = f"spreadsheets/ledger_{idx:03d}.csv"
        _write_invoice_csv(output_dir / rel_path, spec, delimiter=delim, encoding=enc)

        docs_manifest.append(
            {
                "doc_id": f"spreadsheet_csv_{idx:03d}",
                "relative_path": rel_path,
                "doc_category": "spreadsheets",
                "template": f"csv_{enc}",
                "file_format": "csv",
                "page_count": 1,
                "should_fail_pipeline": False,
                "expected_error_code": None,
                "expected_validation_codes": [],
                "duplicate_of": None,
                "cross_doc_pair": None,
                "reference_ocr_text": None,
                "degradation": {"delimiter": delim, "encoding": enc},
                "ground_truth": spec,
                "ground_truth_invoices": [spec],
            }
        )

    # ------------------------------------------------------------------
    # 5. Edge Cases & Injected Errors (12 docs)
    # ------------------------------------------------------------------
    def _save_edge_pdf(doc_id: str, pages_lines: list[list[str]]) -> str:
        rel = f"edge_cases/{doc_id}.pdf"
        (output_dir / rel).write_bytes(_render_lines_to_pdf_bytes(pages_lines))
        return rel

    # 5.1 Missing invoice_number
    s_miss_inv = _make_invoice_spec(rng, fake, seq=seq, currency="USD", num_items=2)
    seq += 1
    s_miss_inv_gt = {**s_miss_inv, "invoice_number": None}
    lines = _build_invoice_page_lines(s_miss_inv, omit_fields={"invoice_number"})
    docs_manifest.append(
        {
            "doc_id": "edge_missing_inv_num",
            "relative_path": _save_edge_pdf("edge_missing_inv_num", lines),
            "doc_category": "edge_cases",
            "template": "standard_table",
            "file_format": "pdf",
            "page_count": 1,
            "should_fail_pipeline": False,
            "expected_error_code": None,
            "expected_validation_codes": ["MISSING_FIELD"],
            "duplicate_of": None,
            "cross_doc_pair": None,
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": s_miss_inv_gt,
            "ground_truth_invoices": [s_miss_inv_gt],
        }
    )

    # 5.2 Missing currency and total
    s_miss_cur = _make_invoice_spec(rng, fake, seq=seq, currency="USD", num_items=2)
    seq += 1
    s_miss_cur_gt = {**s_miss_cur, "currency": None, "total": None}
    lines = _build_invoice_page_lines(s_miss_cur, omit_fields={"currency", "total"})
    # Remove '$' symbols from remaining amounts so currency is truly absent
    lines = [[ln.replace("$", "") for ln in pg] for pg in lines]
    docs_manifest.append(
        {
            "doc_id": "edge_missing_currency_total",
            "relative_path": _save_edge_pdf("edge_missing_currency_total", lines),
            "doc_category": "edge_cases",
            "template": "standard_table",
            "file_format": "pdf",
            "page_count": 1,
            "should_fail_pipeline": False,
            "expected_error_code": None,
            "expected_validation_codes": ["MISSING_FIELD"],
            "duplicate_of": None,
            "cross_doc_pair": None,
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": s_miss_cur_gt,
            "ground_truth_invoices": [s_miss_cur_gt],
        }
    )

    # 5.3 Line total & subtotal math error
    s_line_err = _make_invoice_spec(rng, fake, seq=seq, currency="USD", num_items=2)
    seq += 1
    bad_lt = _quantize_money(
        Decimal(s_line_err["line_items"][0]["line_total"]) + Decimal("25.00"), "USD"
    )
    s_line_err["line_items"][0]["line_total"] = str(bad_lt)
    lines = _build_invoice_page_lines(s_line_err)
    docs_manifest.append(
        {
            "doc_id": "edge_line_math_err",
            "relative_path": _save_edge_pdf("edge_line_math_err", lines),
            "doc_category": "edge_cases",
            "template": "standard_table",
            "file_format": "pdf",
            "page_count": 1,
            "should_fail_pipeline": False,
            "expected_error_code": None,
            "expected_validation_codes": ["LINE_TOTAL_MISMATCH", "SUBTOTAL_MISMATCH"],
            "duplicate_of": None,
            "cross_doc_pair": None,
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": s_line_err,
            "ground_truth_invoices": [s_line_err],
        }
    )

    # 5.4 Total mismatch (subtotal + tax != total)
    s_tot_err = _make_invoice_spec(rng, fake, seq=seq, currency="USD", num_items=2)
    seq += 1
    s_tot_err["total"] = str(
        _quantize_money(Decimal(s_tot_err["total"]) + Decimal("100.00"), "USD")
    )
    lines = _build_invoice_page_lines(s_tot_err)
    docs_manifest.append(
        {
            "doc_id": "edge_total_math_err",
            "relative_path": _save_edge_pdf("edge_total_math_err", lines),
            "doc_category": "edge_cases",
            "template": "standard_table",
            "file_format": "pdf",
            "page_count": 1,
            "should_fail_pipeline": False,
            "expected_error_code": None,
            "expected_validation_codes": ["TOTAL_MISMATCH"],
            "duplicate_of": None,
            "cross_doc_pair": None,
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": s_tot_err,
            "ground_truth_invoices": [s_tot_err],
        }
    )

    # 5.5 Old date (< 2000-01-01)
    s_old_date = _make_invoice_spec(
        rng, fake, seq=seq, currency="USD", num_items=1, invoice_date=date(1995, 4, 12)
    )
    seq += 1
    lines = _build_invoice_page_lines(s_old_date)
    docs_manifest.append(
        {
            "doc_id": "edge_old_date",
            "relative_path": _save_edge_pdf("edge_old_date", lines),
            "doc_category": "edge_cases",
            "template": "standard_table",
            "file_format": "pdf",
            "page_count": 1,
            "should_fail_pipeline": False,
            "expected_error_code": None,
            "expected_validation_codes": ["INVALID_DATE"],
            "duplicate_of": None,
            "cross_doc_pair": None,
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": s_old_date,
            "ground_truth_invoices": [s_old_date],
        }
    )

    # 5.6 Future date (> today + 7 days)
    s_future_date = _make_invoice_spec(
        rng, fake, seq=seq, currency="USD", num_items=1, invoice_date=date(2029, 9, 15)
    )
    seq += 1
    lines = _build_invoice_page_lines(s_future_date)
    docs_manifest.append(
        {
            "doc_id": "edge_future_date",
            "relative_path": _save_edge_pdf("edge_future_date", lines),
            "doc_category": "edge_cases",
            "template": "standard_table",
            "file_format": "pdf",
            "page_count": 1,
            "should_fail_pipeline": False,
            "expected_error_code": None,
            "expected_validation_codes": ["INVALID_DATE"],
            "duplicate_of": None,
            "cross_doc_pair": None,
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": s_future_date,
            "ground_truth_invoices": [s_future_date],
        }
    )

    # 5.7 Invalid currency
    s_bad_ccy = _make_invoice_spec(rng, fake, seq=seq, currency="USD", num_items=1)
    seq += 1
    s_bad_ccy["currency"] = "ZZZ"
    lines = _build_invoice_page_lines(s_bad_ccy)
    # Remove '$' symbols so currency fallback doesn't pick USD
    lines = [[ln.replace("$", "") for ln in pg] for pg in lines]
    docs_manifest.append(
        {
            "doc_id": "edge_invalid_currency",
            "relative_path": _save_edge_pdf("edge_invalid_currency", lines),
            "doc_category": "edge_cases",
            "template": "standard_table",
            "file_format": "pdf",
            "page_count": 1,
            "should_fail_pipeline": False,
            "expected_error_code": None,
            "expected_validation_codes": ["INVALID_CURRENCY"],
            "duplicate_of": None,
            "cross_doc_pair": None,
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": s_bad_ccy,
            "ground_truth_invoices": [s_bad_ccy],
        }
    )

    # 5.8 Duplicate invoice (matches digital_pdf_001)
    assert first_digital_spec is not None
    s_dup = _make_invoice_spec(
        rng,
        fake,
        seq=seq,
        currency=first_digital_spec["currency"],
        num_items=1,
        supplier_override=first_digital_spec["supplier_name"],
        invoice_number_override=first_digital_spec["invoice_number"],
        invoice_date=date.fromisoformat(first_digital_spec["invoice_date"]),
    )
    seq += 1
    lines = _build_invoice_page_lines(s_dup)
    docs_manifest.append(
        {
            "doc_id": "edge_duplicate",
            "relative_path": _save_edge_pdf("edge_duplicate", lines),
            "doc_category": "edge_cases",
            "template": "standard_table",
            "file_format": "pdf",
            "page_count": 1,
            "should_fail_pipeline": False,
            "expected_error_code": None,
            "expected_validation_codes": ["DUPLICATE_INVOICE"],
            "duplicate_of": "digital_pdf_001",
            "cross_doc_pair": None,
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": s_dup,
            "ground_truth_invoices": [s_dup],
        }
    )

    # 5.9 & 5.10 Cross-doc mismatch pair (PDF vs CSV with $50.00 discrepancy)
    s_cross_pdf = _make_invoice_spec(rng, fake, seq=seq, currency="USD", num_items=2)
    seq += 1
    lines = _build_invoice_page_lines(s_cross_pdf)
    docs_manifest.append(
        {
            "doc_id": "edge_cross_src_pdf",
            "relative_path": _save_edge_pdf("edge_cross_src_pdf", lines),
            "doc_category": "edge_cases",
            "template": "standard_table",
            "file_format": "pdf",
            "page_count": 1,
            "should_fail_pipeline": False,
            "expected_error_code": None,
            "expected_validation_codes": ["CROSS_DOC_MISMATCH"],
            "duplicate_of": None,
            "cross_doc_pair": "edge_cross_tgt_csv",
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": s_cross_pdf,
            "ground_truth_invoices": [s_cross_pdf],
        }
    )

    s_cross_csv = {
        "invoice_number": s_cross_pdf["invoice_number"],
        "invoice_date": s_cross_pdf["invoice_date"],
        "supplier_name": s_cross_pdf["supplier_name"],
        "customer_name": s_cross_pdf["customer_name"],
        "subtotal": None,
        "tax": None,
        "total": str(_quantize_money(Decimal(s_cross_pdf["total"]) - Decimal("50.00"), "USD")),
        "currency": s_cross_pdf["currency"],
        "line_items": [],
    }
    cross_csv_rel = "edge_cases/edge_cross_tgt_csv.csv"
    _write_summary_csv(output_dir / cross_csv_rel, [s_cross_csv], delimiter=",")
    docs_manifest.append(
        {
            "doc_id": "edge_cross_tgt_csv",
            "relative_path": cross_csv_rel,
            "doc_category": "edge_cases",
            "template": "csv_summary",
            "file_format": "csv",
            "page_count": 1,
            "should_fail_pipeline": False,
            "expected_error_code": None,
            "expected_validation_codes": [],
            "duplicate_of": None,
            "cross_doc_pair": "edge_cross_src_pdf",
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": s_cross_csv,
            "ground_truth_invoices": [s_cross_csv],
        }
    )

    # 5.11 Corrupted PDF negative test
    corrupt_rel = "edge_cases/edge_corrupt_pdf.pdf"
    (output_dir / corrupt_rel).write_bytes(b"%PDF-1.4\n%%corrupt-eval-fixture-garbled-bytes\n")
    docs_manifest.append(
        {
            "doc_id": "edge_corrupt_pdf",
            "relative_path": corrupt_rel,
            "doc_category": "edge_cases",
            "template": "negative_corrupt",
            "file_format": "pdf",
            "page_count": 0,
            "should_fail_pipeline": True,
            "expected_error_code": "CORRUPT_FILE",
            "expected_validation_codes": [],
            "duplicate_of": None,
            "cross_doc_pair": None,
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": None,
            "ground_truth_invoices": [],
        }
    )

    # 5.12 Empty 0-byte PDF negative test
    empty_rel = "edge_cases/edge_empty_pdf.pdf"
    (output_dir / empty_rel).write_bytes(b"")
    docs_manifest.append(
        {
            "doc_id": "edge_empty_pdf",
            "relative_path": empty_rel,
            "doc_category": "edge_cases",
            "template": "negative_empty",
            "file_format": "pdf",
            "page_count": 0,
            "should_fail_pipeline": True,
            "expected_error_code": "EMPTY_FILE",
            "expected_validation_codes": [],
            "duplicate_of": None,
            "cross_doc_pair": None,
            "reference_ocr_text": None,
            "degradation": None,
            "ground_truth": None,
            "ground_truth_invoices": [],
        }
    )

    category_counts: dict[str, int] = {}
    for item in docs_manifest:
        cat = item["doc_category"]
        category_counts[cat] = category_counts.get(cat, 0) + 1

    manifest = {
        "dataset_version": "1.0.0",
        "seed": seed,
        "generated_at": datetime.now(UTC).isoformat(),
        "total_documents": len(docs_manifest),
        "category_counts": category_counts,
        "documents": docs_manifest,
    }
    (output_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic DocIntel evaluation dataset.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Destination directory for generated dataset and manifest.json.",
    )
    parser.add_argument("--seed", type=int, default=SEED, help="Deterministic PRNG seed.")
    args = parser.parse_args()

    manifest = generate_dataset(args.output_dir, seed=args.seed)
    total_bytes = sum(p.stat().st_size for p in args.output_dir.rglob("*") if p.is_file())
    print(
        f"Generated {manifest['total_documents']} documents in {args.output_dir} "
        f"({total_bytes / (1024 * 1024):.2f} MB). Categories: {manifest['category_counts']}"
    )


if __name__ == "__main__":
    main()
