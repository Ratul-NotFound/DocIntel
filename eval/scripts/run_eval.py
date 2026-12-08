"""Real pipeline evaluation runner for DocIntel.

Executes the actual DocIntel ingestion, extraction, validation, cross-verification,
and chunking/embedding pipeline over eval/dataset/manifest.json and writes measured
metrics to eval/reports/eval_latest.json.

Usage:
    python -m eval.scripts.run_eval
    python -m eval.scripts.run_eval --dataset-dir eval/dataset
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4

from rapidfuzz import fuzz

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if BACKEND_DIR.is_dir() and str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import Settings  # noqa: E402
from app.core.schemas.cross_verify import TargetDocumentKind  # noqa: E402
from app.core.schemas.extractions import InvoiceExtractionSchema  # noqa: E402
from app.extraction import (  # noqa: E402
    ExtractionOrchestrator,
    ExtractionPage,
    GeminiExtractor,
    InMemoryExtractionCache,
    RulesFallbackExtractor,
)
from app.pipeline import PipelineError, parse_document  # noqa: E402
from app.search import HashFallbackEmbeddingProvider, chunk_pages  # noqa: E402
from app.services.extraction_service import normalize_spreadsheet_page_text  # noqa: E402
from app.services.search_service import resolve_embedding_provider  # noqa: E402
from app.validation import (  # noqa: E402
    CrossDocInvoiceRecord,
    ExistingInvoiceRecord,
    cross_verify_documents,
    parse_spreadsheet_records,
    validate_invoice,
)

DEFAULT_DATASET_DIR = REPO_ROOT / "eval" / "dataset"
DEFAULT_REPORT_PATH = REPO_ROOT / "eval" / "reports" / "eval_latest.json"

HEADER_FIELDS: tuple[str, ...] = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)
MONEY_FIELDS: frozenset[str] = frozenset({"subtotal", "tax", "total"})
_WS_RE = re.compile(r"\s+")


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return round(ordered[lo], 3)
    frac = rank - lo
    return round(ordered[lo] + frac * (ordered[hi] - ordered[lo]), 3)


def _git_commit_info() -> dict[str, str]:
    try:
        full = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        short = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(REPO_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return {"commit_hash": full, "commit_short": short}
    except Exception:
        return {"commit_hash": "unknown", "commit_short": "unknown"}


def _tesseract_info() -> tuple[bool, str | None, str | None]:
    tess_path = shutil.which("tesseract")
    if not tess_path:
        return False, None, None
    try:
        out = subprocess.check_output(
            [tess_path, "--version"],
            stderr=subprocess.STDOUT,
            text=True,
            timeout=5,
        )
        first_line = out.splitlines()[0].strip() if out.splitlines() else None
        return True, tess_path, first_line
    except Exception:
        return True, tess_path, None


def _norm_text(val: Any) -> str | None:
    if val is None:
        return None
    cleaned = _WS_RE.sub(" ", str(val)).strip()
    return cleaned if cleaned else None


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        d = val if isinstance(val, Decimal) else Decimal(str(val).strip())
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _field_matches(
    field_name: str,
    pred_val: Any,
    gt_val: Any,
    *,
    tolerance: Decimal = Decimal("0.01"),
) -> tuple[bool, bool]:
    """Return (exact_match, tol_match) for a single invoice header field."""
    if pred_val is None and gt_val is None:
        return True, True
    if pred_val is None or gt_val is None:
        return False, False

    if field_name in MONEY_FIELDS:
        p_dec = _to_decimal(pred_val)
        g_dec = _to_decimal(gt_val)
        if p_dec is None or g_dec is None:
            return False, False
        exact = p_dec == g_dec
        tol = abs(p_dec - g_dec) <= tolerance
        return exact, tol

    if field_name == "invoice_date":
        p_str = pred_val.isoformat() if isinstance(pred_val, date) else _norm_text(pred_val)
        g_str = _norm_text(gt_val)
        matched = p_str == g_str
        return matched, matched

    p_str = (_norm_text(pred_val) or "").lower()
    g_str = (_norm_text(gt_val) or "").lower()
    matched = p_str == g_str
    return matched, matched


def _line_item_matches(
    pred_li: Any, gt_li: dict[str, Any], tolerance: Decimal = Decimal("0.01")
) -> bool:
    pred_desc = (_norm_text(pred_li.description.value) or "").lower()
    gt_desc = (_norm_text(gt_li.get("description")) or "").lower()
    if not pred_desc or not gt_desc:
        return False
    desc_ok = pred_desc == gt_desc or fuzz.ratio(pred_desc, gt_desc) >= 85.0
    if not desc_ok:
        return False

    for num_f in ("quantity", "unit_price", "line_total"):
        p_dec = _to_decimal(getattr(pred_li, num_f).value)
        g_dec = _to_decimal(gt_li.get(num_f))
        if p_dec is None or g_dec is None or abs(p_dec - g_dec) > tolerance:
            return False
    return True


def _word_error_rate(ref_text: str, hyp_text: str) -> tuple[int, int]:
    """Compute (edit_distance, ref_word_count) at word level via DP."""
    ref_words = _WS_RE.sub(" ", ref_text).strip().lower().split()
    hyp_words = _WS_RE.sub(" ", hyp_text).strip().lower().split()
    if not ref_words:
        return len(hyp_words), 0

    prev = list(range(len(hyp_words) + 1))
    for i, r_w in enumerate(ref_words, start=1):
        curr = [i] + [0] * len(hyp_words)
        for j, h_w in enumerate(hyp_words, start=1):
            cost = 0 if r_w == h_w else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[-1], len(ref_words)


def _compute_prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    prec = round(tp / (tp + fp), 4) if (tp + fp) > 0 else 0.0
    rec = round(tp / (tp + fn), 4) if (tp + fn) > 0 else 0.0
    f1 = round((2 * prec * rec) / (prec + rec), 4) if (prec + rec) > 0 else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": prec,
        "recall": rec,
        "f1": f1,
    }


def _to_extraction_pages(parsed_doc: Any) -> list[ExtractionPage]:
    ext_pages: list[ExtractionPage] = []
    for p in parsed_doc.pages:
        raw_text = p.text or ""
        if p.method == "table":
            raw_text = normalize_spreadsheet_page_text(raw_text, p.metadata)
        ext_pages.append(
            ExtractionPage(
                page_no=p.page_no,
                text=raw_text,
                method="spreadsheet" if p.method == "table" else p.method,
                confidence=p.confidence,
                sheet_name=p.sheet_name,
            )
        )
    return ext_pages


def run_evaluation(
    *,
    dataset_dir: Path = DEFAULT_DATASET_DIR,
    output_path: Path = DEFAULT_REPORT_PATH,
    use_hash_embeddings: bool = False,
) -> dict[str, Any]:
    """Run full DocIntel evaluation over dataset_dir and save JSON report to output_path."""
    manifest_path = dataset_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Dataset manifest not found: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = manifest["documents"]

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    settings = Settings(
        gemini_api_key=gemini_key,
        embedding_model="hash-fallback"
        if use_hash_embeddings
        else "sentence-transformers/all-MiniLM-L6-v2",
    )
    extractor = GeminiExtractor(api_key=gemini_key) if gemini_key else RulesFallbackExtractor()
    extractor_mode = type(extractor).__name__
    orchestrator = ExtractionOrchestrator(
        settings,
        extractor=extractor,
        cache=InMemoryExtractionCache(),
    )
    if use_hash_embeddings:
        embedding_provider = HashFallbackEmbeddingProvider()
    else:
        embedding_provider = resolve_embedding_provider(settings)

    tess_avail, tess_path, tess_ver = _tesseract_info()

    # Tracking structures
    doc_results: list[dict[str, Any]] = []
    parsed_cache: dict[str, dict[str, Any]] = {}
    existing_invoices: list[ExistingInvoiceRecord] = []

    field_stats: dict[str, dict[str, int]] = {
        f: {"exact_ok": 0, "tol_ok": 0, "total": 0, "tp": 0, "fp": 0, "fn": 0, "tn": 0}
        for f in HEADER_FIELDS
    }
    li_tp = 0
    li_fp = 0
    li_fn = 0

    doc_latencies_ms: list[float] = []
    page_latencies_ms: list[float] = []
    stage_latencies: dict[str, list[float]] = {
        "ingest_ms": [],
        "extract_ms": [],
        "validate_ms": [],
        "index_ms": [],
    }

    error_code_counts: dict[str, int] = {}
    negative_expected = 0
    negative_matched = 0

    processable_total = 0
    processable_succeeded = 0
    processable_failed = 0

    val_expected_codes_total = 0
    val_detected_codes_total = 0
    val_docs_expected = 0
    val_docs_exact_matched = 0
    clean_docs_total = 0
    clean_docs_false_positive_errors = 0

    dup_expected = 0
    dup_caught = 0

    ocr_edits_total = 0
    ocr_ref_words_total = 0
    ocr_by_mode: dict[str, dict[str, int]] = {}

    weakness_examples: list[dict[str, Any]] = []
    ref_today = date.today()

    # First pass: parse, extract, index, and store cross-doc peers
    for entry in entries:
        doc_id = entry["doc_id"]
        file_path = dataset_dir / entry["relative_path"]
        should_fail = bool(entry.get("should_fail_pipeline", False))
        expected_err = entry.get("expected_error_code")

        if should_fail:
            negative_expected += 1
        else:
            processable_total += 1

        doc_uuid = uuid4()
        t_doc_start = time.perf_counter()

        # 1. Ingest
        t0 = time.perf_counter()
        try:
            parsed_doc = parse_document(file_path, settings=settings)
        except PipelineError as exc:
            elapsed_ms = (time.perf_counter() - t_doc_start) * 1000.0
            error_code_counts[exc.code] = error_code_counts.get(exc.code, 0) + 1
            if should_fail:
                if exc.code == expected_err:
                    negative_matched += 1
            else:
                processable_failed += 1
            doc_results.append(
                {
                    "doc_id": doc_id,
                    "category": entry["doc_category"],
                    "status": "failed",
                    "error_code": exc.code,
                    "expected_failure": should_fail,
                    "duration_ms": round(elapsed_ms, 2),
                }
            )
            continue
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t_doc_start) * 1000.0
            code = type(exc).__name__
            error_code_counts[code] = error_code_counts.get(code, 0) + 1
            if not should_fail:
                processable_failed += 1
            doc_results.append(
                {
                    "doc_id": doc_id,
                    "category": entry["doc_category"],
                    "status": "failed",
                    "error_code": code,
                    "expected_failure": should_fail,
                    "duration_ms": round(elapsed_ms, 2),
                }
            )
            continue

        ingest_ms = (time.perf_counter() - t0) * 1000.0
        if should_fail:
            # Negative test unexpectedly succeeded
            doc_results.append(
                {
                    "doc_id": doc_id,
                    "category": entry["doc_category"],
                    "status": "unexpected_success",
                    "error_code": None,
                    "expected_failure": True,
                }
            )
            continue

        processable_succeeded += 1
        stage_latencies["ingest_ms"].append(ingest_ms)

        # OCR WER check if reference_ocr_text exists
        ref_ocr = entry.get("reference_ocr_text")
        if ref_ocr and parsed_doc.pages:
            hyp_ocr = "\n".join(p.text for p in parsed_doc.pages)
            edits, ref_words = _word_error_rate(ref_ocr, hyp_ocr)
            ocr_edits_total += edits
            ocr_ref_words_total += ref_words
            deg_mode = (entry.get("degradation") or {}).get("mode", "unknown")
            bucket = ocr_by_mode.setdefault(deg_mode, {"edits": 0, "ref_words": 0, "docs": 0})
            bucket["edits"] += edits
            bucket["ref_words"] += ref_words
            bucket["docs"] += 1

        ext_pages = _to_extraction_pages(parsed_doc)

        # 2. Extract
        t1 = time.perf_counter()
        ext_result = orchestrator.extract_document(ext_pages)
        extract_ms = (time.perf_counter() - t1) * 1000.0
        stage_latencies["extract_ms"].append(extract_ms)

        for inv in ext_result.invoices:
            inv.document_id = doc_uuid

        # 3. Validate (10 rules + duplicate; cross-doc pair resolved below as well)
        t2 = time.perf_counter()
        cross_peers_for_doc: list[CrossDocInvoiceRecord] = []
        pair_id = entry.get("cross_doc_pair")
        if pair_id and pair_id in parsed_cache:
            peer_info = parsed_cache[pair_id]
            if peer_info["file_format"] in {"csv", "xlsx", "xls"}:
                cross_peers_for_doc = parse_spreadsheet_records(
                    peer_info["ext_pages"], document_id=peer_info["doc_uuid"]
                )

        actual_val_codes: set[str] = set()
        actual_error_codes: set[str] = set()
        for inv in ext_result.invoices:
            v_res = validate_invoice(
                inv,
                existing_invoices=existing_invoices,
                cross_doc_peers=cross_peers_for_doc,
                confidence_threshold=settings.confidence_threshold,
                today=ref_today,
            )
            for issue in v_res.issues:
                actual_val_codes.add(issue.code)
                if issue.severity.value == "error":
                    actual_error_codes.add(issue.code)

        # Add current extracted invoices to existing_invoices for duplicate detection
        for inv in ext_result.invoices:
            existing_invoices.append(
                ExistingInvoiceRecord(
                    document_id=doc_uuid,
                    extraction_id=uuid4(),
                    supplier_name=inv.supplier_name.value,
                    invoice_number=inv.invoice_number.value,
                    invoice_date=inv.invoice_date.value,
                    total=_to_decimal(inv.total.value),
                )
            )
        validate_ms = (time.perf_counter() - t2) * 1000.0
        stage_latencies["validate_ms"].append(validate_ms)

        # 4. Chunk + Embed
        t3 = time.perf_counter()
        chunks = chunk_pages(ext_pages)
        if chunks:
            _ = embedding_provider.embed_texts([c.content for c in chunks])
        index_ms = (time.perf_counter() - t3) * 1000.0
        stage_latencies["index_ms"].append(index_ms)

        total_doc_ms = (time.perf_counter() - t_doc_start) * 1000.0
        doc_latencies_ms.append(total_doc_ms)
        page_count = max(1, parsed_doc.page_count)
        per_page_ms = total_doc_ms / page_count
        for _ in range(page_count):
            page_latencies_ms.append(per_page_ms)

        parsed_cache[doc_id] = {
            "doc_uuid": doc_uuid,
            "entry": entry,
            "file_format": entry["file_format"],
            "ext_pages": ext_pages,
            "invoices": ext_result.invoices,
            "actual_val_codes": actual_val_codes,
            "actual_error_codes": actual_error_codes,
        }

        # Score extraction accuracy against ground_truth_invoices
        gt_invoices: list[dict[str, Any]] = entry.get("ground_truth_invoices") or []
        pred_invoices: list[InvoiceExtractionSchema] = ext_result.invoices
        for idx_inv, gt_inv in enumerate(gt_invoices):
            pred_inv = pred_invoices[idx_inv] if idx_inv < len(pred_invoices) else None
            doc_misses: list[str] = []
            for fname in HEADER_FIELDS:
                gt_val = gt_inv.get(fname)
                pred_val = getattr(pred_inv, fname).value if pred_inv is not None else None
                exact_ok, tol_ok = _field_matches(fname, pred_val, gt_val)
                st = field_stats[fname]
                st["total"] += 1
                if exact_ok:
                    st["exact_ok"] += 1
                if tol_ok:
                    st["tol_ok"] += 1

                if gt_val is None and pred_val is None:
                    st["tn"] += 1
                elif pred_val is not None and gt_val is not None and tol_ok:
                    st["tp"] += 1
                elif pred_val is not None and (gt_val is None or not tol_ok):
                    st["fp"] += 1
                    if gt_val is not None:
                        st["fn"] += 1
                    doc_misses.append(f"{fname}: pred={pred_val!r} gt={gt_val!r}")
                elif gt_val is not None and pred_val is None:
                    st["fn"] += 1
                    doc_misses.append(f"{fname}: pred=None gt={gt_val!r}")

            gt_items = gt_inv.get("line_items") or []
            pred_items = pred_inv.line_items if pred_inv is not None else []
            matched_gt: set[int] = set()
            for p_li in pred_items:
                found_idx: int | None = None
                for g_idx, g_li in enumerate(gt_items):
                    if g_idx in matched_gt:
                        continue
                    if _line_item_matches(p_li, g_li):
                        found_idx = g_idx
                        break
                if found_idx is not None:
                    matched_gt.add(found_idx)
                    li_tp += 1
                else:
                    li_fp += 1
            li_fn += len(gt_items) - len(matched_gt)

            if doc_misses and len(weakness_examples) < 12:
                weakness_examples.append(
                    {
                        "doc_id": doc_id,
                        "template": entry.get("template"),
                        "file_format": entry.get("file_format"),
                        "misses": doc_misses,
                    }
                )

        doc_results.append(
            {
                "doc_id": doc_id,
                "category": entry["doc_category"],
                "status": "ok",
                "page_count": parsed_doc.page_count,
                "invoice_count": len(pred_invoices),
                "validation_codes": sorted(actual_val_codes),
                "duration_ms": round(total_doc_ms, 2),
            }
        )

    # Second pass: evaluate cross-doc mismatch pairs (order-independent) & validation recall
    cross_pairs_checked = 0
    cross_pairs_caught = 0
    seen_cross_pairs: set[tuple[str, str]] = set()

    for entry in entries:
        doc_id = entry["doc_id"]
        if doc_id not in parsed_cache:
            continue
        info = parsed_cache[doc_id]
        expected_codes = set(entry.get("expected_validation_codes") or [])
        actual_codes = set(info["actual_val_codes"])

        # Handle cross_doc_pair via cross_verify_documents if expected CROSS_DOC_MISMATCH
        pair_id = entry.get("cross_doc_pair")
        if pair_id and pair_id in parsed_cache and "CROSS_DOC_MISMATCH" in expected_codes:
            pair_key = tuple(sorted((doc_id, pair_id)))
            if pair_key not in seen_cross_pairs:
                seen_cross_pairs.add(pair_key)
                cross_pairs_checked += 1
                tgt = parsed_cache[pair_id]
                tgt_kind = (
                    TargetDocumentKind.SPREADSHEET
                    if tgt["file_format"] in {"csv", "xlsx", "xls"}
                    else TargetDocumentKind.PDF
                )
                cv_res = cross_verify_documents(
                    source_document_id=info["doc_uuid"],
                    target_document_id=tgt["doc_uuid"],
                    source_invoices=info["invoices"],
                    target_kind=tgt_kind,
                    target_pages=tgt["ext_pages"]
                    if tgt_kind == TargetDocumentKind.SPREADSHEET
                    else None,
                    target_invoices=tgt["invoices"]
                    if tgt_kind != TargetDocumentKind.SPREADSHEET
                    else None,
                )
                if cv_res.status.value == "mismatched":
                    cross_pairs_caught += 1
                    actual_codes.add("CROSS_DOC_MISMATCH")

        if expected_codes:
            val_docs_expected += 1
            val_expected_codes_total += len(expected_codes)
            matched = expected_codes & actual_codes
            val_detected_codes_total += len(matched)
            if expected_codes <= actual_codes:
                val_docs_exact_matched += 1
        elif not entry.get("should_fail_pipeline", False):
            clean_docs_total += 1
            if info["actual_error_codes"]:
                clean_docs_false_positive_errors += 1

        if entry.get("duplicate_of"):
            dup_expected += 1
            if "DUPLICATE_INVOICE" in actual_codes:
                dup_caught += 1

    # Aggregate per-field metrics
    per_field_metrics: dict[str, dict[str, Any]] = {}
    all_exact_ok = 0
    all_tol_ok = 0
    all_total = 0
    all_tp = 0
    all_fp = 0
    all_fn = 0

    for fname in HEADER_FIELDS:
        st = field_stats[fname]
        tot = st["total"]
        all_exact_ok += st["exact_ok"]
        all_tol_ok += st["tol_ok"]
        all_total += tot
        all_tp += st["tp"]
        all_fp += st["fp"]
        all_fn += st["fn"]
        prf = _compute_prf(st["tp"], st["fp"], st["fn"])
        per_field_metrics[fname] = {
            "exact_accuracy": round(st["exact_ok"] / tot, 4) if tot > 0 else None,
            "tolerance_accuracy": round(st["tol_ok"] / tot, 4) if tot > 0 else None,
            "support": tot,
            **prf,
        }

    overall_prf = _compute_prf(all_tp, all_fp, all_fn)
    line_item_prf = _compute_prf(li_tp, li_fp, li_fn)

    ocr_metrics: dict[str, Any]
    if not tess_avail:
        ocr_metrics = {
            "tesseract_available": False,
            "ocr_word_accuracy": None,
            "ocr_wer": None,
            "ocr_skipped_reason": "Tesseract OCR binary not found on PATH in local environment.",
            "by_degradation": {},
        }
    elif ocr_ref_words_total == 0:
        ocr_metrics = {
            "tesseract_available": True,
            "ocr_word_accuracy": None,
            "ocr_wer": None,
            "ocr_skipped_reason": "No OCR pages succeeded to compare against reference text.",
            "by_degradation": {},
        }
    else:
        wer = round(ocr_edits_total / ocr_ref_words_total, 4)
        by_deg = {}
        for mode, b in ocr_by_mode.items():
            m_wer = round(b["edits"] / b["ref_words"], 4) if b["ref_words"] > 0 else None
            by_deg[mode] = {
                "docs": b["docs"],
                "ref_words": b["ref_words"],
                "wer": m_wer,
                "word_accuracy": round(max(0.0, 1.0 - m_wer), 4) if m_wer is not None else None,
            }
        ocr_metrics = {
            "tesseract_available": True,
            "ref_words_total": ocr_ref_words_total,
            "word_edits_total": ocr_edits_total,
            "ocr_wer": wer,
            "ocr_word_accuracy": round(max(0.0, 1.0 - wer), 4),
            "by_degradation": by_deg,
        }

    git_info = _git_commit_info()
    report: dict[str, Any] = {
        "metadata": {
            "run_timestamp_utc": datetime.now(UTC).isoformat(),
            **git_info,
            "dataset_version": manifest.get("dataset_version"),
            "dataset_seed": manifest.get("seed"),
            "dataset_total_documents": manifest.get("total_documents"),
            "dataset_by_category": manifest.get("category_counts"),
            "os": platform.platform(),
            "python_version": platform.python_version(),
            "cpu": platform.processor() or platform.machine(),
            "cpu_count": os.cpu_count(),
            "extractor_mode": extractor_mode,
            "extractor_provider": extractor.provider_name,
            "extractor_model": extractor.model_name,
            "embedding_model": embedding_provider.model_name,
            "tesseract_available": tess_avail,
            "tesseract_path": tess_path,
            "tesseract_version": tess_ver,
        },
        "pipeline_outcomes": {
            "total_documents": len(entries),
            "processable_documents": processable_total,
            "processable_succeeded": processable_succeeded,
            "processable_failed": processable_failed,
            "document_success_rate": (
                round(processable_succeeded / processable_total, 4) if processable_total else 0.0
            ),
            "document_failure_rate": (
                round(processable_failed / processable_total, 4) if processable_total else 0.0
            ),
            "negative_test_expected_failures": negative_expected,
            "negative_test_matched_error_codes": negative_matched,
            "failure_reasons_by_error_code": error_code_counts,
        },
        "extraction_metrics": {
            "evaluated_invoice_count": field_stats["invoice_number"]["total"],
            "overall_exact_accuracy": (
                round(all_exact_ok / all_total, 4) if all_total > 0 else None
            ),
            "overall_tolerance_accuracy": (
                round(all_tol_ok / all_total, 4) if all_total > 0 else None
            ),
            "overall_micro_prf": overall_prf,
            "per_field": per_field_metrics,
            "line_items": line_item_prf,
        },
        "validation_metrics": {
            "injected_error_docs": val_docs_expected,
            "injected_error_docs_all_expected_detected": val_docs_exact_matched,
            "injected_error_codes_expected": val_expected_codes_total,
            "injected_error_codes_detected": val_detected_codes_total,
            "validation_detection_rate": (
                round(val_detected_codes_total / val_expected_codes_total, 4)
                if val_expected_codes_total > 0
                else None
            ),
            "clean_docs_evaluated": clean_docs_total,
            "clean_docs_with_false_positive_errors": clean_docs_false_positive_errors,
            "duplicates_expected": dup_expected,
            "duplicates_caught": dup_caught,
            "duplicate_detection_rate": (
                round(dup_caught / dup_expected, 4) if dup_expected > 0 else None
            ),
            "cross_doc_pairs_checked": cross_pairs_checked,
            "cross_doc_pairs_caught": cross_pairs_caught,
            "cross_doc_detection_rate": (
                round(cross_pairs_caught / cross_pairs_checked, 4)
                if cross_pairs_checked > 0
                else None
            ),
        },
        "latency_metrics": {
            "evaluated_docs": len(doc_latencies_ms),
            "evaluated_pages": len(page_latencies_ms),
            "p50_ms_per_doc": _percentile(doc_latencies_ms, 50),
            "p95_ms_per_doc": _percentile(doc_latencies_ms, 95),
            "p50_ms_per_page": _percentile(page_latencies_ms, 50),
            "p95_ms_per_page": _percentile(page_latencies_ms, 95),
            "stage_p50_ms": {k: _percentile(v, 50) for k, v in stage_latencies.items()},
            "stage_p95_ms": {k: _percentile(v, 95) for k, v in stage_latencies.items()},
        },
        "ocr_metrics": ocr_metrics,
        "weakness_examples": weakness_examples,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run DocIntel evaluation pipeline.")
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT_PATH)
    parser.add_argument(
        "--hash-embeddings",
        action="store_true",
        help="Use HashFallbackEmbeddingProvider instead of sentence-transformers.",
    )
    args = parser.parse_args()

    report = run_evaluation(
        dataset_dir=args.dataset_dir,
        output_path=args.output,
        use_hash_embeddings=args.hash_embeddings,
    )
    po = report["pipeline_outcomes"]
    em = report["extraction_metrics"]
    vm = report["validation_metrics"]
    lm = report["latency_metrics"]
    print(
        f"Eval complete | extractor={report['metadata']['extractor_mode']} "
        f"| embedding={report['metadata']['embedding_model']} "
        f"| tesseract={report['metadata']['tesseract_available']}"
    )
    print(
        f"Docs: {po['processable_succeeded']}/{po['processable_documents']} succeeded "
        f"({po['document_success_rate']:.2%}), "
        f"negative={po['negative_test_matched_error_codes']}/"
        f"{po['negative_test_expected_failures']}"
    )
    print(
        f"Extraction: exact={em['overall_exact_accuracy']}, "
        f"tol={em['overall_tolerance_accuracy']}, "
        f"line_item_f1={em['line_items']['f1']}"
    )
    print(
        f"Validation recall={vm['validation_detection_rate']}, "
        f"dups={vm['duplicates_caught']}/{vm['duplicates_expected']}, "
        f"cross_doc={vm['cross_doc_pairs_caught']}/{vm['cross_doc_pairs_checked']}"
    )
    print(
        f"Latency: doc p50={lm['p50_ms_per_doc']}ms p95={lm['p95_ms_per_doc']}ms | "
        f"page p50={lm['p50_ms_per_page']}ms p95={lm['p95_ms_per_page']}ms"
    )
    print(f"Report written to {args.output}")


if __name__ == "__main__":
    main()
