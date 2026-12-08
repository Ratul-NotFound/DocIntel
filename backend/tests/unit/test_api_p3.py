"""Comprehensive unit & integration tests for Phase P3 API routes, services, and worker."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db, get_redis_client, get_search_service
from app.core.config import Settings, get_settings
from app.core.exceptions import RateLimitedError
from app.core.schemas.common import DocumentStatus
from app.core.schemas.search import SearchMode, SearchResponse, SearchResultItem
from app.db.models import (
    Chunk,
    Document,
    DocumentPage,
    Extraction,
    ProcessingEvent,
    ValidationIssue,
)
from app.db.session import Base
from app.extraction.base import LLMInvalidOutputError
from app.main import create_app
from app.search.embeddings import HashFallbackEmbeddingProvider
from app.services.document_service import DocumentService
from app.services.processing_service import ProcessingService
from app.services.search_service import SearchService
from app.services.worker_tasks import (
    finalize_document_task,
    process_document_task,
    process_pdf_page_task,
)

# ---------------------------------------------------------------------------
# SQLite DDL & type compatibility adapters (test-only)
# ---------------------------------------------------------------------------


@compiles(PG_UUID, "sqlite")
def _compile_uuid_sqlite(type_: Any, compiler: Any, **kw: Any) -> str:
    del type_, compiler, kw
    return "CHAR(36)"


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(type_: Any, compiler: Any, **kw: Any) -> str:
    del type_, compiler, kw
    return "JSON"


@compiles(TSVECTOR, "sqlite")
def _compile_tsvector_sqlite(type_: Any, compiler: Any, **kw: Any) -> str:
    del type_, compiler, kw
    return "TEXT"


@compiles(Vector, "sqlite")
def _compile_vector_sqlite(type_: Any, compiler: Any, **kw: Any) -> str:
    del type_, compiler, kw
    return "TEXT"


def _create_sqlite_session_factory() -> sessionmaker[Session]:
    """Build an in-memory SQLite engine & sessionmaker compatible with ORM models."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    # Temporarily adapt Postgres-only Computed / server_defaults / partial index for SQLite DDL
    tsv_col = Chunk.__table__.c.tsv
    orig_tsv_computed = tsv_col.computed
    orig_tsv_server_default = tsv_col.server_default
    tsv_col.computed = None
    tsv_col.server_default = None

    saved_defaults: list[tuple[Any, Any]] = []
    for table in Base.metadata.tables.values():
        for col in table.columns:
            if col.server_default is not None:
                arg_text = str(getattr(col.server_default, "arg", ""))
                if "gen_random_uuid" in arg_text or "now()" in arg_text:
                    saved_defaults.append((col, col.server_default))
                    col.server_default = None

    orig_ext_indexes = set(Extraction.__table__.indexes)
    for idx in list(Extraction.__table__.indexes):
        if idx.name == "idx_extractions_invoice_number":
            Extraction.__table__.indexes.discard(idx)

    try:
        Base.metadata.create_all(bind=engine)
    finally:
        tsv_col.computed = orig_tsv_computed
        tsv_col.server_default = orig_tsv_server_default
        for col, srv_default in saved_defaults:
            col.server_default = srv_default
        Extraction.__table__.indexes.update(orig_ext_indexes)

    @event.listens_for(Session, "before_flush")
    def _populate_sqlite_defaults(session: Session, flush_context: Any, instances: Any) -> None:
        del flush_context, instances
        now = datetime.now(UTC)
        for obj in session.new:
            if hasattr(obj, "id") and getattr(obj, "id", None) is None:
                obj.id = uuid4()
            if hasattr(obj, "created_at") and getattr(obj, "created_at", None) is None:
                obj.created_at = now
            if hasattr(obj, "updated_at") and getattr(obj, "updated_at", None) is None:
                obj.updated_at = now
            if isinstance(obj, Document):
                if obj.pages_total is None:
                    obj.pages_total = 0
                if obj.pages_done is None:
                    obj.pages_done = 0
            if isinstance(obj, DocumentPage) and obj.low_quality is None:
                obj.low_quality = False
            if isinstance(obj, Extraction) and obj.is_current is None:
                obj.is_current = True
            if isinstance(obj, ValidationIssue) and obj.resolved is None:
                obj.resolved = False

    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


# ---------------------------------------------------------------------------
# Helpers & Test Fixtures
# ---------------------------------------------------------------------------


def _make_pdf_bytes(pages_text: list[str]) -> bytes:
    """Create a valid multi-page digital PDF in memory using PyMuPDF."""
    doc = pymupdf.open()
    for text in pages_text:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=11)
    try:
        return doc.tobytes()
    finally:
        doc.close()


class _FakeRedis:
    def ping(self) -> bool:
        return True

    def pipeline(self) -> Any:
        class _Pipe:
            def zremrangebyscore(self, *args: Any, **kwargs: Any) -> None:
                pass

            def zadd(self, *args: Any, **kwargs: Any) -> None:
                pass

            def zcard(self, *args: Any, **kwargs: Any) -> None:
                pass

            def expire(self, *args: Any, **kwargs: Any) -> None:
                pass

            def execute(self) -> list[int]:
                return [0, 1, 1, 1]

        return _Pipe()


@pytest.fixture()
def p3_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Provide isolated SQLite DB, Settings, FastAPI TestClient, and enqueue spy."""
    session_factory = _create_sqlite_session_factory()
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    api_key = "test-p3-secret-key"

    settings = Settings(
        api_key=api_key,
        upload_dir=str(upload_dir),
        gemini_api_key="",
        embedding_model="hash-fallback",
        rate_limit_upload_per_min=100,
        rate_limit_search_per_min=100,
    )
    enqueued_ids: list[UUID] = []

    def fake_enqueue(doc_id: UUID) -> str:
        enqueued_ids.append(doc_id)
        return f"task-{len(enqueued_ids)}"

    app = create_app()

    def override_db() -> Any:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    def override_settings() -> Settings:
        return settings

    def override_redis() -> Any:
        return _FakeRedis()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = override_settings
    app.dependency_overrides[get_redis_client] = override_redis

    # Inject fake_enqueue into DocumentService via deps
    from app.api import deps

    def override_doc_service(
        db: Session = next(iter([None])),  # placeholder replaced below
    ) -> DocumentService:
        raise NotImplementedError

    del override_doc_service

    from fastapi import Depends

    def _doc_svc_override(
        db: Session = Depends(get_db),
        cfg: Settings = Depends(get_settings),
    ) -> DocumentService:
        return DocumentService(db=db, settings=cfg, enqueue_fn=fake_enqueue)

    app.dependency_overrides[deps.get_document_service] = _doc_svc_override

    monkeypatch.setattr("app.services.worker_tasks.create_session", session_factory)
    monkeypatch.setattr("app.services.worker_tasks.get_settings", lambda: settings)

    client = TestClient(app)
    return {
        "app": app,
        "client": client,
        "headers": {"X-API-Key": api_key},
        "settings": settings,
        "session_factory": session_factory,
        "enqueued_ids": enqueued_ids,
        "upload_dir": upload_dir,
    }


def _upload_and_process(
    env: dict[str, Any],
    *,
    filename: str,
    content: bytes,
    mime_type: str,
) -> UUID:
    client: TestClient = env["client"]
    resp = client.post(
        "/api/v1/documents",
        headers=env["headers"],
        files={"files": (filename, content, mime_type)},
    )
    assert resp.status_code == 202, resp.text
    doc_id = UUID(resp.json()["documents"][0]["id"])

    db: Session = env["session_factory"]()
    try:
        proc = ProcessingService(db, env["settings"])
        proc.process_document(doc_id, embedding_provider=HashFallbackEmbeddingProvider())
    finally:
        db.close()
    return doc_id


# ---------------------------------------------------------------------------
# 1. Auth, Health & Validation Error Envelope Tests
# ---------------------------------------------------------------------------


def test_auth_required_on_all_protected_endpoints(p3_env: dict[str, Any]) -> None:
    client: TestClient = p3_env["client"]
    doc_id = uuid4()

    protected_calls = [
        ("GET", "/api/v1/documents"),
        ("GET", f"/api/v1/documents/{doc_id}"),
        ("GET", f"/api/v1/documents/{doc_id}/status"),
        ("GET", f"/api/v1/documents/{doc_id}/pages/1"),
        ("GET", f"/api/v1/documents/{doc_id}/pages/1/image"),
        ("GET", f"/api/v1/documents/{doc_id}/extraction"),
        (
            "PATCH",
            f"/api/v1/documents/{doc_id}/extraction",
            {"corrected_by": "rev", "corrections": [{"field_path": "total", "value": "10.00"}]},
        ),
        ("POST", f"/api/v1/documents/{doc_id}/approve"),
        ("POST", f"/api/v1/documents/{doc_id}/reprocess"),
        ("POST", "/api/v1/documents/reprocess-failed"),
        ("GET", "/api/v1/search?q=acme"),
        ("GET", "/api/v1/review-queue"),
        (
            "POST",
            "/api/v1/cross-verify",
            {"source_document_id": str(doc_id), "target_document_id": str(uuid4())},
        ),
        ("GET", "/metrics"),
    ]
    for item in protected_calls:
        method, path = item[0], item[1]
        kwargs = {"json": item[2]} if len(item) > 2 else {}
        resp = client.request(method, path, **kwargs)
        assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"
        body = resp.json()
        assert body["error"]["code"] == "UNAUTHORIZED"
        assert "X-Request-ID" in resp.headers

        wrong = client.request(method, path, headers={"X-API-Key": "wrong"}, **kwargs)
        assert wrong.status_code == 401

    # /health is unauthenticated
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "app.api.routes_health.celery_app.control.ping", lambda timeout=1.0: [{"w1": "ok"}]
        )
        health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"


def test_not_found_and_422_errors(p3_env: dict[str, Any]) -> None:
    client: TestClient = p3_env["client"]
    headers = p3_env["headers"]
    missing_id = uuid4()

    for method, path in [
        ("GET", f"/api/v1/documents/{missing_id}"),
        ("GET", f"/api/v1/documents/{missing_id}/status"),
        ("GET", f"/api/v1/documents/{missing_id}/pages/1"),
        ("GET", f"/api/v1/documents/{missing_id}/pages/1/image"),
        ("GET", f"/api/v1/documents/{missing_id}/extraction"),
        ("POST", f"/api/v1/documents/{missing_id}/approve"),
        ("POST", f"/api/v1/documents/{missing_id}/reprocess"),
    ]:
        r = client.request(method, path, headers=headers)
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "DOCUMENT_NOT_FOUND"

    # 422 on invalid pagination & query
    assert client.get("/api/v1/documents?limit=200", headers=headers).status_code == 422
    assert client.get("/api/v1/search?q=", headers=headers).status_code == 422
    assert client.get(f"/api/v1/documents/{missing_id}/pages/0", headers=headers).status_code == 422


# ---------------------------------------------------------------------------
# 2. Full Pipeline Processing, Pages, Image, Idempotency & Worker Retries
# ---------------------------------------------------------------------------


def test_pipeline_end_to_end_pages_image_and_idempotency(p3_env: dict[str, Any]) -> None:
    client: TestClient = p3_env["client"]
    headers = p3_env["headers"]

    pdf_bytes = _make_pdf_bytes(
        [
            "INVOICE #INV-2026-0042\n"
            "Supplier: Acme Corp\n"
            "Bill To: CareGuide Inc\n"
            "Invoice Date: 2026-11-15\n"
            "Currency: USD\n"
            "Cloud Hosting 2 $500.00 $1,000.00\n",
            "Subtotal: $1,000.00\nTax: $250.00\nTotal: $1,250.00\n",
        ]
    )
    doc_id = _upload_and_process(
        p3_env, filename="acme_multi.pdf", content=pdf_bytes, mime_type="application/pdf"
    )

    # Detail & status
    detail = client.get(f"/api/v1/documents/{doc_id}", headers=headers)
    assert detail.status_code == 200
    d_json = detail.json()
    assert d_json["status"] == "approved"
    assert d_json["pages_total"] == 2
    assert d_json["pages_done"] == 2
    assert d_json["extraction_count"] == 1
    assert d_json["error_issue_count"] == 0

    status_resp = client.get(f"/api/v1/documents/{doc_id}/status", headers=headers)
    assert status_resp.status_code == 200
    assert status_resp.json()["progress_pct"] == 100.0

    # Page 1 metadata & PNG image
    page1 = client.get(f"/api/v1/documents/{doc_id}/pages/1", headers=headers)
    assert page1.status_code == 200
    p1 = page1.json()
    assert p1["page_number"] == 1
    assert p1["method"] == "text"
    assert p1["status"] == "completed"
    assert p1["image_url"] == f"/api/v1/documents/{doc_id}/pages/1/image"
    assert "INV-2026-0042" in p1["text_content"]

    img_resp = client.get(f"/api/v1/documents/{doc_id}/pages/1/image", headers=headers)
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"] == "image/png"
    assert img_resp.content.startswith(b"\x89PNG")

    # Nonexistent page -> 404 PAGE_NOT_FOUND
    missing_page = client.get(f"/api/v1/documents/{doc_id}/pages/99", headers=headers)
    assert missing_page.status_code == 404
    assert missing_page.json()["error"]["code"] == "PAGE_NOT_FOUND"

    # Extraction GET & Decimal strings
    ext_resp = client.get(f"/api/v1/documents/{doc_id}/extraction", headers=headers)
    assert ext_resp.status_code == 200
    ext_data = ext_resp.json()
    assert len(ext_data["extractions"]) == 1
    inv = ext_data["extractions"][0]
    assert inv["total"]["value"] == "1250.00"
    assert inv["subtotal"]["value"] == "1000.00"
    assert inv["tax"]["value"] == "250.00"
    assert len(inv["line_items"]) == 1
    assert inv["line_items"][0]["unit_price"]["value"] == "500.00"
    stages = [ev["stage"] for ev in ext_data["events"]]
    assert {
        "upload_enqueue",
        "worker_claim",
        "ingest",
        "extract",
        "validate",
        "index",
        "auto_approve",
    } <= set(stages)
    for ev in ext_data["events"]:
        if ev["stage"] in {"ingest", "extract", "validate", "index"}:
            assert ev["duration_ms"] is not None and ev["duration_ms"] >= 0

    # Idempotency check: re-running finalize/process preserves counts cleanly
    db: Session = p3_env["session_factory"]()
    try:
        doc = db.get(Document, doc_id)
        assert doc is not None
        doc.status = DocumentStatus.QUEUED.value
        db.commit()
        ProcessingService(db, p3_env["settings"]).process_document(
            doc_id, embedding_provider=HashFallbackEmbeddingProvider()
        )
        assert db.query(DocumentPage).filter(DocumentPage.document_id == doc_id).count() == 2
        assert db.query(Extraction).filter(Extraction.document_id == doc_id).count() == 1
        assert db.query(Chunk).filter(Chunk.document_id == doc_id).count() >= 1
        assert db.query(ProcessingEvent).filter(
            ProcessingEvent.document_id == doc_id
        ).count() > len(stages)
    finally:
        db.close()


def test_spreadsheet_page_has_no_image(p3_env: dict[str, Any]) -> None:
    client: TestClient = p3_env["client"]
    headers = p3_env["headers"]

    csv_bytes = (
        b"invoice_number,invoice_date,supplier_name,total,currency\n"
        b"INV-2026-0042,2026-11-15,Acme Corp,1250.00,USD\n"
    )
    doc_id = _upload_and_process(
        p3_env, filename="ledger.csv", content=csv_bytes, mime_type="text/csv"
    )

    p1 = client.get(f"/api/v1/documents/{doc_id}/pages/1", headers=headers)
    assert p1.status_code == 200
    assert p1.json()["method"] == "spreadsheet"
    assert p1.json()["image_url"] is None

    img = client.get(f"/api/v1/documents/{doc_id}/pages/1/image", headers=headers)
    assert img.status_code in (400, 422)


def test_worker_task_failures_and_retries(
    p3_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client: TestClient = p3_env["client"]
    headers = p3_env["headers"]

    # 1. Corrupt PDF -> immediate fail without retry
    resp = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("bad.pdf", b"%PDF-1.4 corrupt-garbled-bytes", "application/pdf")},
    )
    assert resp.status_code == 202
    bad_id = resp.json()["documents"][0]["id"]

    result = process_document_task(bad_id)
    assert result["status"] == "failed"
    assert result["error"] == "CORRUPT_FILE"

    bad_detail = client.get(f"/api/v1/documents/{bad_id}", headers=headers).json()
    assert bad_detail["status"] == "failed"
    assert bad_detail["error_code"] == "CORRUPT_FILE"

    # 2. LLMInvalidOutputError -> immediate fail without retry
    pdf_bytes = _make_pdf_bytes(["INVOICE #INV-999\nTotal: $10.00"])
    resp2 = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("llm_fail.pdf", pdf_bytes, "application/pdf")},
    )
    llm_fail_id = resp2.json()["documents"][0]["id"]

    def _raise_llm_invalid(*args: Any, **kwargs: Any) -> Any:
        raise LLMInvalidOutputError("Malformed JSON after repair retry.")

    monkeypatch.setattr(ProcessingService, "finalize_document_processing", _raise_llm_invalid)
    res2 = process_document_task(llm_fail_id)
    assert res2["status"] == "failed"
    assert res2["error"] == "LLM_INVALID_OUTPUT"

    # 3. Transient error -> retries with exponential backoff, then marks failed on max_retries
    monkeypatch.undo()
    monkeypatch.setattr("app.services.worker_tasks.create_session", p3_env["session_factory"])
    monkeypatch.setattr("app.services.worker_tasks.get_settings", lambda: p3_env["settings"])

    resp3 = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("transient.pdf", pdf_bytes, "application/pdf")},
    )
    transient_id = resp3.json()["documents"][0]["id"]

    def _raise_transient(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Temporary network glitch")

    monkeypatch.setattr(ProcessingService, "ingest_inline", _raise_transient)
    retry_calls: list[int] = []

    def _fake_retry(*args: Any, countdown: int = 0, exc: Any = None, **kwargs: Any) -> None:
        retry_calls.append(countdown)
        raise RuntimeError(f"retry_scheduled_{countdown}")

    monkeypatch.setattr(process_document_task, "retry", _fake_retry)
    with pytest.raises(RuntimeError, match="retry_scheduled_5"):
        process_document_task(transient_id)
    assert retry_calls == [5]


def test_worker_task_dispatches_chord_when_non_eager(
    p3_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf_bytes = _make_pdf_bytes([f"Page {i} text content" for i in range(1, 6)])
    resp = p3_env["client"].post(
        "/api/v1/documents",
        headers=p3_env["headers"],
        files={"files": ("five_pages.pdf", pdf_bytes, "application/pdf")},
    )
    doc_id = resp.json()["documents"][0]["id"]

    chord_invoked: dict[str, Any] = {}

    class _FakeSig:
        def on_error(self, err: Any) -> "_FakeSig":
            chord_invoked["errback"] = err
            return self

    def _fake_group(tasks: Any) -> list[Any]:
        items = list(tasks)
        chord_invoked["group_len"] = len(items)
        return items

    class _FakeChordResult:
        id = "chord-uuid-999"

    class _FakeChordRunner:
        def apply_async(self) -> _FakeChordResult:
            chord_invoked["applied"] = True
            return _FakeChordResult()

    def _fake_chord(header: Any, body: Any) -> _FakeChordRunner:
        chord_invoked["header"] = header
        chord_invoked["body"] = body
        return _FakeChordRunner()

    monkeypatch.setattr("app.services.worker_tasks._should_use_chord", lambda *a: True)
    monkeypatch.setattr("app.services.worker_tasks.group", _fake_group)
    monkeypatch.setattr("app.services.worker_tasks.chord", _fake_chord)
    monkeypatch.setattr(
        "app.services.worker_tasks.finalize_document_task.s",
        lambda *a: _FakeSig(),
    )

    out = process_document_task(doc_id)
    assert out["dispatched"] == "chord"
    assert out["pages_total"] == 5
    assert chord_invoked["group_len"] == 5
    assert chord_invoked["applied"] is True


# ---------------------------------------------------------------------------
# 3. Review Queue, PATCH Corrections + Re-Validation, and Approve
# ---------------------------------------------------------------------------


def test_review_queue_patch_correction_revalidation_and_approve(p3_env: dict[str, Any]) -> None:
    client: TestClient = p3_env["client"]
    headers = p3_env["headers"]

    # Intentional TOTAL_MISMATCH: 1000 + 250 != 1200
    bad_math_pdf = _make_pdf_bytes(
        [
            "INVOICE #INV-2026-0099\n"
            "Supplier: Beta Logistics\n"
            "Bill To: CareGuide Inc\n"
            "Invoice Date: 2026-11-20\n"
            "Currency: USD\n"
            "Consulting 2 $500.00 $1,000.00\n"
            "Subtotal: $1,000.00\n"
            "Tax: $250.00\n"
            "Total: $1,200.00\n"
        ]
    )
    doc_id = _upload_and_process(
        p3_env, filename="beta_mismatch.pdf", content=bad_math_pdf, mime_type="application/pdf"
    )

    # Lands in needs_review
    detail = client.get(f"/api/v1/documents/{doc_id}", headers=headers).json()
    assert detail["status"] == "needs_review"
    assert detail["error_issue_count"] >= 1

    # Review queue surfaces it
    rq = client.get("/api/v1/review-queue", headers=headers)
    assert rq.status_code == 200
    rq_data = rq.json()
    assert rq_data["total"] == 1
    assert rq_data["items"][0]["id"] == str(doc_id)
    codes = {issue["code"] for issue in rq_data["items"][0]["top_issues"]}
    assert "TOTAL_MISMATCH" in codes

    # Approve fails with 409 VALIDATION_ERRORS_PRESENT without force
    approve_blocked = client.post(
        f"/api/v1/documents/{doc_id}/approve",
        headers=headers,
        json={"approved_by": "alice@example.com", "force": False},
    )
    assert approve_blocked.status_code == 409
    assert approve_blocked.json()["error"]["code"] == "VALIDATION_ERRORS_PRESENT"

    # PATCH invalid field_path -> 422
    bad_patch = client.patch(
        f"/api/v1/documents/{doc_id}/extraction",
        headers=headers,
        json={
            "corrected_by": "alice@example.com",
            "corrections": [{"field_path": "nonexistent_field", "value": "x"}],
        },
    )
    assert bad_patch.status_code == 422

    # PATCH valid correction fixing total and line item unit_price
    patch_resp = client.patch(
        f"/api/v1/documents/{doc_id}/extraction",
        headers=headers,
        json={
            "corrected_by": "alice@example.com",
            "reason": "Fixed OCR misread total",
            "corrections": [
                {"field_path": "total", "value": "1250.00"},
                {"field_path": "line_items[0].unit_price", "value": "500.00"},
            ],
        },
    )
    assert patch_resp.status_code == 200, patch_resp.text
    p_data = patch_resp.json()
    assert p_data["extraction"]["total"]["value"] == "1250.00"
    assert p_data["validation_issues"] == []
    assert len(p_data["applied_corrections"]) == 2
    assert p_data["applied_corrections"][0]["old_value"] == "1200.00"
    assert p_data["applied_corrections"][0]["new_value"] == "1250.00"

    # Approve now succeeds!
    approve_ok = client.post(
        f"/api/v1/documents/{doc_id}/approve",
        headers=headers,
        json={"approved_by": "alice@example.com", "notes": "Verified"},
    )
    assert approve_ok.status_code == 200
    assert approve_ok.json()["status"] == "approved"
    assert approve_ok.json()["approved_by"] == "alice@example.com"

    # Approving again -> 409 INVALID_STATE_TRANSITION
    approve_again = client.post(f"/api/v1/documents/{doc_id}/approve", headers=headers)
    assert approve_again.status_code == 409
    assert approve_again.json()["error"]["code"] == "INVALID_STATE_TRANSITION"


# ---------------------------------------------------------------------------
# 4. Reprocess & Bulk Reprocess
# ---------------------------------------------------------------------------


def test_reprocess_and_bulk_reprocess(p3_env: dict[str, Any]) -> None:
    client: TestClient = p3_env["client"]
    headers = p3_env["headers"]

    good_pdf = _make_pdf_bytes(
        [
            "INVOICE #INV-2026-0111\nSupplier: Gamma Co\nInvoice Date: 2026-11-10\n"
            "Currency: USD\nTotal: $50.00\n"
        ]
    )
    good_id = _upload_and_process(
        p3_env, filename="good.pdf", content=good_pdf, mime_type="application/pdf"
    )

    # Non-failed doc cannot be reprocessed -> 409
    conflict = client.post(f"/api/v1/documents/{good_id}/reprocess", headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

    # Create two failed docs
    r1 = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("bad1.pdf", b"%PDF-1.4 bad", "application/pdf")},
    )
    r2 = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("bad2.pdf", b"%PDF-1.4 bad", "application/pdf")},
    )
    id1 = r1.json()["documents"][0]["id"]
    id2 = r2.json()["documents"][0]["id"]
    process_document_task(id1)
    process_document_task(id2)

    # Single reprocess
    rep1 = client.post(f"/api/v1/documents/{id1}/reprocess", headers=headers)
    assert rep1.status_code == 202
    assert rep1.json()["status"] == "queued"
    assert rep1.json()["task_id"].startswith("task-")

    # Bulk reprocess remaining failed
    bulk = client.post("/api/v1/documents/reprocess-failed", headers=headers, json={})
    assert bulk.status_code == 202
    assert bulk.json()["enqueued_count"] == 1
    assert bulk.json()["document_ids"] == [id2]


# ---------------------------------------------------------------------------
# 5. Cross-Verify (PDF vs CSV Ledger & PDF vs PDF)
# ---------------------------------------------------------------------------


def test_cross_verify_pdf_vs_spreadsheet_and_pdf_vs_pdf(p3_env: dict[str, Any]) -> None:
    client: TestClient = p3_env["client"]
    headers = p3_env["headers"]

    pdf_bytes = _make_pdf_bytes(
        [
            "INVOICE #INV-2026-0500\n"
            "Supplier: Delta Systems\n"
            "Invoice Date: 2026-11-18\n"
            "Currency: USD\n"
            "Total: $1,250.00\n"
        ]
    )
    src_id = _upload_and_process(
        p3_env, filename="delta.pdf", content=pdf_bytes, mime_type="application/pdf"
    )

    csv_ledger = (
        b"invoice_number,invoice_date,supplier_name,total,currency\n"
        b"INV-2026-0500,2026-11-18,Delta Systems,1200.00,USD\n"
    )
    csv_id = _upload_and_process(
        p3_env, filename="ledger.csv", content=csv_ledger, mime_type="text/csv"
    )

    cv_resp = client.post(
        "/api/v1/cross-verify",
        headers=headers,
        json={
            "source_document_id": str(src_id),
            "target_document_id": str(csv_id),
            "tolerance": "0.01",
            "match_on": ["invoice_number"],
        },
    )
    assert cv_resp.status_code == 200, cv_resp.text
    cv_data = cv_resp.json()
    assert cv_data["target_kind"] == "spreadsheet"
    assert cv_data["status"] == "mismatched"
    assert cv_data["summary"]["mismatched_count"] == 1
    assert cv_data["comparisons"][0]["discrepancies"][0]["field"] == "total"
    assert cv_data["comparisons"][0]["discrepancies"][0]["difference"] == "50.00"

    # PDF vs matching PDF
    pdf2_id = _upload_and_process(
        p3_env, filename="delta_copy.pdf", content=pdf_bytes, mime_type="application/pdf"
    )
    cv_match = client.post(
        "/api/v1/cross-verify",
        headers=headers,
        json={
            "source_document_id": str(src_id),
            "target_document_id": str(pdf2_id),
            "tolerance": "0.01",
            "match_on": ["invoice_number"],
        },
    )
    assert cv_match.status_code == 200
    assert cv_match.json()["target_kind"] == "pdf"
    assert cv_match.json()["status"] == "matched"

    # Unprocessed document -> 409 INVALID_STATE_TRANSITION
    unprocessed = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("queued.pdf", pdf_bytes, "application/pdf")},
    )
    q_id = unprocessed.json()["documents"][0]["id"]
    cv_conflict = client.post(
        "/api/v1/cross-verify",
        headers=headers,
        json={"source_document_id": str(q_id), "target_document_id": str(csv_id)},
    )
    assert cv_conflict.status_code == 409
    assert cv_conflict.json()["error"]["code"] == "INVALID_STATE_TRANSITION"


# ---------------------------------------------------------------------------
# 6. Search (Keyword, Semantic, Hybrid & Rate Limiting) and Metrics
# ---------------------------------------------------------------------------


def test_search_modes_and_rate_limit(p3_env: dict[str, Any]) -> None:
    app = p3_env["app"]
    client: TestClient = p3_env["client"]
    headers = p3_env["headers"]
    captured_calls: list[dict[str, Any]] = []

    class _FakeSearchService(SearchService):
        def search(
            self,
            *,
            query: str,
            mode: SearchMode = SearchMode.HYBRID,
            status: DocumentStatus | None = None,
            supplier: str | None = None,
            date_from: date | None = None,
            date_to: date | None = None,
            limit: int = 20,
            offset: int = 0,
        ) -> SearchResponse:
            captured_calls.append(
                {
                    "query": query,
                    "mode": mode,
                    "status": status,
                    "supplier": supplier,
                    "date_from": date_from,
                    "date_to": date_to,
                    "limit": limit,
                    "offset": offset,
                }
            )
            return SearchResponse(
                query=query,
                mode=mode,
                items=[
                    SearchResultItem(
                        document_id=uuid4(),
                        filename="acme.pdf",
                        status=DocumentStatus.APPROVED,
                        page_number=1,
                        chunk_index=0,
                        snippet="Acme Cloud Hosting 1250.00",
                        score=0.91,
                        keyword_score=0.85 if mode != SearchMode.SEMANTIC else None,
                        semantic_score=0.88 if mode != SearchMode.KEYWORD else None,
                        supplier_name="Acme Corp",
                        invoice_number="INV-1",
                        total=Decimal("1250.00"),
                        currency="USD",
                    )
                ],
                total=1,
                limit=limit,
                offset=offset,
            )

    app.dependency_overrides[get_search_service] = lambda: _FakeSearchService(
        p3_env["session_factory"](), p3_env["settings"]
    )

    for mode_val in ("keyword", "semantic", "hybrid"):
        r = client.get(
            f"/api/v1/search?q=Acme+Cloud&mode={mode_val}&status=approved&supplier=Acme&limit=10&offset=0",
            headers=headers,
        )
        assert r.status_code == 200
        body = r.json()
        assert body["mode"] == mode_val
        assert body["items"][0]["total"] == "1250.00"

    assert [c["mode"] for c in captured_calls] == [
        SearchMode.KEYWORD,
        SearchMode.SEMANTIC,
        SearchMode.HYBRID,
    ]

    # Rate limit enforcement
    from app.api.deps import rate_limit_search

    def _always_rate_limited() -> None:
        raise RateLimitedError("Rate limit exceeded for search.")

    app.dependency_overrides[rate_limit_search] = _always_rate_limited
    limited = client.get("/api/v1/search?q=Acme", headers=headers)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "RATE_LIMITED"


def test_metrics_prometheus_and_json_real_db_counts(p3_env: dict[str, Any]) -> None:
    client: TestClient = p3_env["client"]
    headers = p3_env["headers"]

    good_pdf = _make_pdf_bytes(
        [
            "INVOICE #INV-2026-0777\nSupplier: Epsilon Inc\nInvoice Date: 2026-11-12\n"
            "Currency: USD\nTotal: $100.00\n"
        ]
    )
    _upload_and_process(
        p3_env, filename="epsilon.pdf", content=good_pdf, mime_type="application/pdf"
    )

    # Also trigger one failed doc for error_code breakdown
    r_fail = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("bad.pdf", b"%PDF-1.4 broken", "application/pdf")},
    )
    process_document_task(r_fail.json()["documents"][0]["id"])

    prom = client.get("/metrics", headers=headers)
    assert prom.status_code == 200
    assert prom.headers["content-type"].startswith("text/plain")
    text = prom.text
    assert 'docintel_documents_total{status="approved"} 1' in text
    assert 'docintel_documents_total{status="failed"} 1' in text
    assert "docintel_queue_documents" in text
    assert 'docintel_processing_duration_seconds{stage="extract",quantile="0.5"}' in text
    assert 'docintel_processing_duration_ms{stage="extract",quantile="0.95"}' in text
    assert 'docintel_document_errors_total{error_code="CORRUPT_FILE"} 1' in text
    assert "docintel_llm_cache_misses_total 1" in text

    json_metrics = client.get("/metrics?format=json", headers=headers)
    assert json_metrics.status_code == 200
    jm = json_metrics.json()
    assert jm["documents_by_status"]["approved"] == 1
    assert jm["documents_by_status"]["failed"] == 1
    assert jm["pages_processed_by_method"]["text"] == 1
    assert jm["llm_cache_misses"] == 1


def test_duplicate_detection_cache_hit_and_celery_subtasks(p3_env: dict[str, Any]) -> None:
    client: TestClient = p3_env["client"]
    headers = p3_env["headers"]

    pdf_bytes = _make_pdf_bytes(
        [
            "INVOICE #INV-2026-0888\n"
            "Supplier: Zeta Corp\n"
            "Invoice Date: 2026-11-22\n"
            "Currency: USD\n"
            "Total: $300.00\n"
        ]
    )
    first_id = _upload_and_process(
        p3_env, filename="zeta1.pdf", content=pdf_bytes, mime_type="application/pdf"
    )
    second_id = _upload_and_process(
        p3_env, filename="zeta2.pdf", content=pdf_bytes, mime_type="application/pdf"
    )

    # First doc approved, second doc flagged for duplicate invoice + cache hit recorded
    d1 = client.get(f"/api/v1/documents/{first_id}", headers=headers).json()
    d2 = client.get(f"/api/v1/documents/{second_id}", headers=headers).json()
    assert d1["status"] == "approved"
    assert d2["status"] == "needs_review"

    ext2 = client.get(f"/api/v1/documents/{second_id}/extraction", headers=headers).json()
    assert any(i["code"] == "DUPLICATE_INVOICE" for i in ext2["validation_issues"])
    extract_events = [ev for ev in ext2["events"] if ev["stage"] == "extract"]
    assert extract_events[0]["details"]["cache_hit"] is True

    # Metrics reflect 1 cache hit and 1 cache miss
    jm = client.get("/metrics?format=json", headers=headers).json()
    assert jm["llm_cache_hits"] == 1
    assert jm["llm_cache_misses"] == 1

    # List filter by supplier & needs_review
    listed = client.get(
        "/api/v1/documents?supplier=Zeta&needs_review=true&sort=total:desc",
        headers=headers,
    )
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["id"] == str(second_id)

    # Direct Celery page subtask + finalize subtask flow
    up3 = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("zeta3.pdf", pdf_bytes, "application/pdf")},
    )
    third_id = UUID(up3.json()["documents"][0]["id"])
    db: Session = p3_env["session_factory"]()
    try:
        ProcessingService(db, p3_env["settings"]).prepare_document_for_processing(third_id)
    finally:
        db.close()

    page_res = process_pdf_page_task(str(third_id), 1)
    assert page_res["pages_done"] == 1
    fin_res = finalize_document_task([page_res], str(third_id))
    assert fin_res["status"] == "needs_review"

    # On-the-fly image rendering fallback when image_path is cleared
    db2: Session = p3_env["session_factory"]()
    try:
        page_row = (
            db2.query(DocumentPage)
            .filter(DocumentPage.document_id == first_id, DocumentPage.page_number == 1)
            .one()
        )
        page_row.image_path = None
        db2.commit()
    finally:
        db2.close()

    fallback_img = client.get(f"/api/v1/documents/{first_id}/pages/1/image", headers=headers)
    assert fallback_img.status_code == 200
    assert fallback_img.content.startswith(b"\x89PNG")
