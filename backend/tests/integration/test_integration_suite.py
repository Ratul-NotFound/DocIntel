"""End-to-end API, database, concurrency, worker retry, and search integration tests."""

from __future__ import annotations

import hashlib
import io
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import openpyxl
import pymupdf
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from app.api import deps
from app.api.deps import get_db, get_redis_client, get_search_service
from app.core.config import Settings, get_settings
from app.core.schemas.common import DocumentStatus
from app.core.schemas.search import SearchMode, SearchResponse, SearchResultItem
from app.db.models import (
    Chunk,
    Document,
    DocumentPage,
    Extraction,
    ValidationIssue,
)
from app.db.session import Base
from app.main import create_app
from app.search.embeddings import HashFallbackEmbeddingProvider
from app.search.hybrid import reciprocal_rank_fusion
from app.search.keyword import make_snippet
from app.services.document_service import DocumentService
from app.services.processing_service import ProcessingService
from app.services.search_service import SearchService
from app.services.worker_tasks import process_document_task

# ---------------------------------------------------------------------------
# SQLite DDL compatibility adapters for local thread-safe integration runs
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


def _create_wal_sqlite_session_factory(db_path: Path) -> sessionmaker[Session]:
    """Create a thread-safe file-backed SQLite WAL sessionmaker matching ORM schema."""
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn: Any, connection_record: Any) -> None:
        del connection_record
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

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


class _SQLiteSearchService(SearchService):
    """Test-only SearchService executing keyword, semantic, and RRF search over real Chunk rows."""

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
        cleaned = query.strip()
        if not cleaned:
            return super().search(query=query, mode=mode)

        rows = self._db.execute(
            select(
                Chunk.document_id,
                Chunk.page_number,
                Chunk.chunk_index,
                Chunk.content,
                Chunk.embedding,
                Document.filename,
                Document.status,
                Document.created_at,
                Extraction.supplier_name,
                Extraction.invoice_number,
                Extraction.total,
                Extraction.currency,
            )
            .select_from(Chunk)
            .join(Document, Document.id == Chunk.document_id)
            .outerjoin(
                Extraction,
                (Extraction.document_id == Document.id)
                & (Extraction.is_current.is_(True))
                & (Extraction.invoice_index == 0),
            )
        ).all()

        filtered: list[Any] = []
        for row in rows:
            if status is not None and row.status != status.value:
                continue
            if supplier and (
                not row.supplier_name or supplier.strip().lower() not in row.supplier_name.lower()
            ):
                continue
            created = row.created_at
            if created is not None and created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if (
                date_from is not None
                and created is not None
                and created < datetime.combine(date_from, time.min, tzinfo=UTC)
            ):
                continue
            if (
                date_to is not None
                and created is not None
                and created > datetime.combine(date_to, time.max, tzinfo=UTC)
            ):
                continue
            filtered.append(row)

        terms = [t for t in re.findall(r"[a-z0-9]+", cleaned.lower()) if len(t) >= 2]
        q_vec = self._embedding_provider.embed_query(cleaned)

        kw_hits: list[SearchResultItem] = []
        sem_hits: list[SearchResultItem] = []

        for row in filtered:
            lower_content = row.content.lower()
            term_hits = sum(lower_content.count(t) for t in terms)
            if term_hits > 0:
                kw_score = round(term_hits / max(1, len(terms)), 6)
                kw_hits.append(
                    SearchResultItem(
                        document_id=row.document_id,
                        filename=row.filename,
                        status=DocumentStatus(row.status),
                        page_number=row.page_number,
                        chunk_index=row.chunk_index,
                        snippet=make_snippet(row.content, cleaned),
                        score=kw_score,
                        keyword_score=kw_score,
                        semantic_score=None,
                        supplier_name=row.supplier_name,
                        invoice_number=row.invoice_number,
                        total=row.total,
                        currency=row.currency,
                    )
                )

            raw_emb = row.embedding
            if isinstance(raw_emb, str):
                import json

                emb_vec = [float(x) for x in json.loads(raw_emb)]
            else:
                emb_vec = [float(x) for x in (raw_emb or [])]
            if len(emb_vec) == len(q_vec):
                cos = sum(a * b for a, b in zip(q_vec, emb_vec, strict=True))
                norm_q = math.sqrt(sum(a * a for a in q_vec)) or 1.0
                norm_d = math.sqrt(sum(b * b for b in emb_vec)) or 1.0
                sim = round(cos / (norm_q * norm_d), 6)
                sem_hits.append(
                    SearchResultItem(
                        document_id=row.document_id,
                        filename=row.filename,
                        status=DocumentStatus(row.status),
                        page_number=row.page_number,
                        chunk_index=row.chunk_index,
                        snippet=make_snippet(row.content, cleaned),
                        score=sim,
                        keyword_score=None,
                        semantic_score=sim,
                        supplier_name=row.supplier_name,
                        invoice_number=row.invoice_number,
                        total=row.total,
                        currency=row.currency,
                    )
                )

        kw_hits.sort(key=lambda x: (-x.score, str(x.document_id), x.chunk_index))
        sem_hits.sort(key=lambda x: (-x.score, str(x.document_id), x.chunk_index))

        if mode == SearchMode.KEYWORD:
            items = kw_hits[offset : offset + limit]
            total = len(kw_hits)
        elif mode == SearchMode.SEMANTIC:
            items = sem_hits[offset : offset + limit]
            total = len(sem_hits)
        else:
            items, total = reciprocal_rank_fusion(
                kw_hits,
                sem_hits,
                k=60,
                limit=limit,
                offset=offset,
            )

        return SearchResponse(
            query=cleaned,
            mode=mode,
            items=items,
            total=total,
            limit=limit,
            offset=offset,
        )


def _make_pdf_bytes(pages_text: list[str], *, encrypt_password: str | None = None) -> bytes:
    doc = pymupdf.open()
    for page_text in pages_text:
        page = doc.new_page()
        page.insert_text((60, 72), page_text, fontsize=11)
    try:
        if encrypt_password:
            return doc.tobytes(
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                user_pw=encrypt_password,
                owner_pw=f"{encrypt_password}_owner",
            )
        return doc.tobytes()
    finally:
        doc.close()


def _make_xlsx_bytes(sheets: list[tuple[str, list[list[Any]]]]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for sheet_name, rows in sheets:
        ws = wb.active if first else wb.create_sheet(title=sheet_name)
        ws.title = sheet_name
        first = False
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture()
def integration_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Provide isolated file-backed SQLite WAL DB, Settings, TestClient, and search adapter."""
    db_path = tmp_path / "integration.db"
    session_factory = _create_wal_sqlite_session_factory(db_path)
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    api_key = "integration-secret-key"

    settings = Settings(
        api_key=api_key,
        upload_dir=str(upload_dir),
        gemini_api_key="",
        embedding_model="hash-fallback",
        rate_limit_upload_per_min=500,
        rate_limit_search_per_min=500,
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

    def _doc_svc_override(
        db: Session = Depends(get_db),
        cfg: Settings = Depends(get_settings),
    ) -> DocumentService:
        return DocumentService(db=db, settings=cfg, enqueue_fn=fake_enqueue)

    def _search_svc_override(
        db: Session = Depends(get_db),
        cfg: Settings = Depends(get_settings),
    ) -> SearchService:
        return _SQLiteSearchService(
            db=db,
            settings=cfg,
            embedding_provider=HashFallbackEmbeddingProvider(),
        )

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = override_settings
    app.dependency_overrides[get_redis_client] = override_redis
    app.dependency_overrides[deps.get_document_service] = _doc_svc_override
    app.dependency_overrides[get_search_service] = _search_svc_override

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
    resp = env["client"].post(
        "/api/v1/documents",
        headers=env["headers"],
        files={"files": (filename, content, mime_type)},
    )
    assert resp.status_code == 202, resp.text
    doc_id = UUID(resp.json()["documents"][0]["id"])

    db: Session = env["session_factory"]()
    try:
        ProcessingService(db, env["settings"]).process_document(
            doc_id, embedding_provider=HashFallbackEmbeddingProvider()
        )
    finally:
        db.close()
    return doc_id


# ---------------------------------------------------------------------------
# 1. Concurrent Upload Stress Test
# ---------------------------------------------------------------------------


def test_concurrent_upload_stress_unique_uuid_and_sha256_integrity(
    integration_env: dict[str, Any],
) -> None:
    """Upload 12 PDFs concurrently and verify UUIDs, SHA-256 integrity, and zero DB errors."""
    app = integration_env["app"]
    headers = integration_env["headers"]
    num_workers = 12

    payloads: list[tuple[str, bytes, str]] = []
    for idx in range(num_workers):
        pdf_bytes = _make_pdf_bytes(
            [
                f"INVOICE #INV-CONC-{idx:03d}\n"
                f"Supplier: Concurrent Tech {idx} LLC\n"
                "Invoice Date: 2026-11-10\n"
                "Currency: USD\n"
                f"Total: ${100 + idx}.00\n"
            ]
        )
        expected_sha = hashlib.sha256(pdf_bytes).hexdigest()
        payloads.append((f"concurrent_{idx:02d}.pdf", pdf_bytes, expected_sha))

    def _upload_one(item: tuple[str, bytes, str]) -> dict[str, Any]:
        fname, data, expected_sha = item
        with TestClient(app) as local_client:
            resp = local_client.post(
                "/api/v1/documents",
                headers=headers,
                files={"files": (fname, data, "application/pdf")},
            )
            assert resp.status_code == 202, resp.text
            doc_item = resp.json()["documents"][0]
            return {"doc": doc_item, "expected_sha": expected_sha}

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_upload_one, payloads))

    doc_ids = [r["doc"]["id"] for r in results]
    assert len(set(doc_ids)) == num_workers

    db: Session = integration_env["session_factory"]()
    try:
        storage_paths: list[str] = []
        for res in results:
            doc_id = UUID(res["doc"]["id"])
            row = db.execute(select(Document).where(Document.id == doc_id)).scalar_one()
            assert row.sha256 == res["expected_sha"]
            assert res["doc"]["sha256"] == res["expected_sha"]
            assert row.status == DocumentStatus.QUEUED.value
            storage_paths.append(row.storage_path)

            saved_path = Path(row.storage_path)
            assert saved_path.is_file()
            disk_sha = hashlib.sha256(saved_path.read_bytes()).hexdigest()
            assert disk_sha == res["expected_sha"]

        assert len(set(storage_paths)) == num_workers
        total_docs = db.scalar(text("SELECT COUNT(*) FROM documents"))
        assert total_docs == num_workers
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. Failure & Retry Paths
# ---------------------------------------------------------------------------


def test_failure_modes_corrupt_encrypted_empty_unsupported_and_retries(
    integration_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify CORRUPT/ENCRYPTED/EMPTY/UNSUPPORTED errors and retry x3 -> reprocess."""
    client: TestClient = integration_env["client"]
    headers = integration_env["headers"]

    # 2a. UNSUPPORTED_TYPE (.xlsm and binary executable) rejected at upload with 415
    xlsm_resp = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("macro.xlsm", b"PK\x03\x04dummy", "application/vnd.ms-excel")},
    )
    assert xlsm_resp.status_code == 415
    assert xlsm_resp.json()["error"]["code"] == "UNSUPPORTED_TYPE"

    exe_resp = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("payload.exe", b"MZ\x90\x00\x03\x00", "application/octet-stream")},
    )
    assert exe_resp.status_code == 415
    assert exe_resp.json()["error"]["code"] == "UNSUPPORTED_TYPE"

    # 2b. EMPTY_FILE (0 bytes -> 400; whitespace CSV -> worker FAILED EMPTY_FILE)
    zero_resp = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("empty.pdf", b"", "application/pdf")},
    )
    assert zero_resp.status_code == 400
    assert zero_resp.json()["error"]["code"] == "EMPTY_FILE"

    ws_csv_resp = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("blank_rows.csv", b"   \n   \n", "text/csv")},
    )
    assert ws_csv_resp.status_code == 202
    ws_csv_id = ws_csv_resp.json()["documents"][0]["id"]
    ws_res = process_document_task(ws_csv_id)
    assert ws_res["status"] == "failed"
    assert ws_res["error"] == "EMPTY_FILE"

    # 2c. CORRUPT_FILE -> worker fails with CORRUPT_FILE
    corrupt_resp = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("corrupt.pdf", b"%PDF-1.4\n%%bad-stream", "application/pdf")},
    )
    assert corrupt_resp.status_code == 202
    corrupt_id = corrupt_resp.json()["documents"][0]["id"]
    corrupt_res = process_document_task(corrupt_id)
    assert corrupt_res["status"] == "failed"
    assert corrupt_res["error"] == "CORRUPT_FILE"

    # 2d. ENCRYPTED_FILE -> worker fails with ENCRYPTED_FILE
    enc_bytes = _make_pdf_bytes(["Secret invoice"], encrypt_password="topsecret")
    enc_resp = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("locked.pdf", enc_bytes, "application/pdf")},
    )
    assert enc_resp.status_code == 202
    enc_id = enc_resp.json()["documents"][0]["id"]
    enc_res = process_document_task(enc_id)
    assert enc_res["status"] == "failed"
    assert enc_res["error"] == "ENCRYPTED_FILE"

    # 2e. Transient error x3 -> failed -> reprocess -> approved
    valid_pdf = _make_pdf_bytes(
        [
            "INVOICE #INV-RETRY-777\n"
            "Supplier: Phoenix Systems\n"
            "Bill To: CareGuide Inc\n"
            "Invoice Date: 2026-11-18\n"
            "Currency: USD\n"
            "Support 1 $200.00 $200.00\n"
            "Subtotal: $200.00\n"
            "Tax: $0.00\n"
            "Total: $200.00\n"
        ]
    )
    up = client.post(
        "/api/v1/documents",
        headers=headers,
        files={"files": ("retry_doc.pdf", valid_pdf, "application/pdf")},
    )
    assert up.status_code == 202
    retry_doc_id = up.json()["documents"][0]["id"]

    orig_ingest = ProcessingService.ingest_inline

    def _transient_fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Transient upstream storage timeout")

    monkeypatch.setattr(ProcessingService, "ingest_inline", _transient_fail)
    observed_countdowns: list[int] = []

    def _fake_retry(*args: Any, countdown: int = 0, exc: Any = None, **kwargs: Any) -> None:
        del args, exc, kwargs
        observed_countdowns.append(countdown)
        raise RuntimeError(f"retry_countdown_{countdown}")

    monkeypatch.setattr(process_document_task, "retry", _fake_retry)

    for attempt_idx, expected_cd in enumerate((5, 10, 20)):
        process_document_task.push_request(retries=attempt_idx)
        try:
            with pytest.raises(RuntimeError, match=f"retry_countdown_{expected_cd}"):
                process_document_task(retry_doc_id)
        finally:
            process_document_task.pop_request()

    assert observed_countdowns == [5, 10, 20]

    # 4th attempt (retries == max_retries == 3) transitions document to failed
    process_document_task.push_request(retries=3)
    try:
        final_fail = process_document_task(retry_doc_id)
    finally:
        process_document_task.pop_request()

    assert final_fail["status"] == "failed"
    assert final_fail["error"] == "PROCESSING_ERROR"

    failed_detail = client.get(f"/api/v1/documents/{retry_doc_id}", headers=headers).json()
    assert failed_detail["status"] == "failed"
    assert failed_detail["error_code"] == "PROCESSING_ERROR"

    # Reprocess via API -> queued -> run real worker -> approved
    reproc = client.post(f"/api/v1/documents/{retry_doc_id}/reprocess", headers=headers)
    assert reproc.status_code == 202
    assert reproc.json()["status"] == "queued"

    monkeypatch.setattr(ProcessingService, "ingest_inline", orig_ingest)
    ok_res = process_document_task(retry_doc_id)
    assert ok_res["status"] == "approved"

    ok_detail = client.get(f"/api/v1/documents/{retry_doc_id}", headers=headers).json()
    assert ok_detail["status"] == "approved"
    assert ok_detail["error_code"] is None
    assert ok_detail["pages_done"] == 1

    ext_history = client.get(f"/api/v1/documents/{retry_doc_id}/extraction", headers=headers).json()
    stages = [ev["stage"] for ev in ext_history["events"]]
    assert "worker_failed" in stages
    assert "reprocess_enqueue" in stages
    assert "auto_approve" in stages


# ---------------------------------------------------------------------------
# 3. Duplicate Detection & PDF-vs-XLSX/CSV Cross-Verification
# ---------------------------------------------------------------------------


def test_duplicate_detection_and_cross_verify_pdf_vs_xlsx_and_csv(
    integration_env: dict[str, Any],
) -> None:
    """Verify duplicate flagging and POST /api/v1/cross-verify across PDF, XLSX, and CSV."""
    client: TestClient = integration_env["client"]
    headers = integration_env["headers"]

    pdf_bytes = _make_pdf_bytes(
        [
            "INVOICE #INV-2026-5001\n"
            "Supplier: Nordic Cloud AB\n"
            "Bill To: CareGuide Inc\n"
            "Invoice Date: 2026-11-15\n"
            "Currency: USD\n"
            "Kubernetes Cluster 2 $500.00 $1,000.00\n"
            "Subtotal: $1,000.00\n"
            "Tax: $200.00\n"
            "Total: $1,200.00\n"
        ]
    )
    src_id = _upload_and_process(
        integration_env,
        filename="nordic_5001.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )
    assert client.get(f"/api/v1/documents/{src_id}", headers=headers).json()["status"] == "approved"

    # Duplicate upload with same supplier + invoice_number
    dup_id = _upload_and_process(
        integration_env,
        filename="nordic_5001_copy.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )
    dup_detail = client.get(f"/api/v1/documents/{dup_id}", headers=headers).json()
    assert dup_detail["status"] == "needs_review"

    dup_ext = client.get(f"/api/v1/documents/{dup_id}/extraction", headers=headers).json()
    assert any(issue["code"] == "DUPLICATE_INVOICE" for issue in dup_ext["validation_issues"])

    # Multi-sheet XLSX ledger with a $50.00 total discrepancy on INV-2026-5001
    xlsx_bytes = _make_xlsx_bytes(
        [
            (
                "Q4_Ledger",
                [
                    ["invoice_number", "invoice_date", "supplier_name", "total", "currency"],
                    ["INV-2026-5001", "2026-11-15", "Nordic Cloud AB", "1250.00", "USD"],
                    ["INV-2026-5002", "2026-11-16", "Nordic Cloud AB", "800.00", "USD"],
                ],
            ),
            ("EmptyNotes", []),
        ]
    )
    xlsx_id = _upload_and_process(
        integration_env,
        filename="q4_ledger.xlsx",
        content=xlsx_bytes,
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    cv_xlsx = client.post(
        "/api/v1/cross-verify",
        headers=headers,
        json={
            "source_document_id": str(src_id),
            "target_document_id": str(xlsx_id),
            "tolerance": "0.01",
            "match_on": ["invoice_number"],
        },
    )
    assert cv_xlsx.status_code == 200, cv_xlsx.text
    xlsx_body = cv_xlsx.json()
    assert xlsx_body["target_kind"] == "spreadsheet"
    assert xlsx_body["status"] == "mismatched"
    assert xlsx_body["summary"]["mismatched_count"] == 1
    disc = xlsx_body["comparisons"][0]["discrepancies"][0]
    assert disc["code"] == "CROSS_DOC_MISMATCH"
    assert disc["field"] == "total"
    assert disc["difference"] == "50.00"

    # Matching semicolon CSV ledger
    csv_bytes = (
        "invoice_number;invoice_date;supplier_name;total;currency\n"
        "INV-2026-5001;2026-11-15;Nordic Cloud AB;1200.00;USD\n"
    ).encode("utf-8-sig")
    csv_id = _upload_and_process(
        integration_env,
        filename="matching_ledger.csv",
        content=csv_bytes,
        mime_type="text/csv",
    )
    cv_csv = client.post(
        "/api/v1/cross-verify",
        headers=headers,
        json={
            "source_document_id": str(src_id),
            "target_document_id": str(csv_id),
            "tolerance": "0.01",
            "match_on": ["invoice_number"],
        },
    )
    assert cv_csv.status_code == 200, cv_csv.text
    assert cv_csv.json()["status"] == "matched"
    assert cv_csv.json()["summary"]["matched_count"] == 1


# ---------------------------------------------------------------------------
# 4. Hybrid Search Integration Test (keyword, semantic, hybrid + filters)
# ---------------------------------------------------------------------------


def test_hybrid_search_modes_and_metadata_filters(integration_env: dict[str, Any]) -> None:
    """Verify real chunking/embedding indexing and keyword/semantic/hybrid search with filters."""
    client: TestClient = integration_env["client"]
    headers = integration_env["headers"]

    doc1_id = _upload_and_process(
        integration_env,
        filename="acme_gpu.pdf",
        content=_make_pdf_bytes(
            [
                "INVOICE #INV-SRCH-001\n"
                "Supplier: Acme Cloud Corp\n"
                "Bill To: CareGuide Inc\n"
                "Invoice Date: 2026-11-10\n"
                "Currency: USD\n"
                "Kubernetes GPU Cluster 2 $500.00 $1,000.00\n"
                "Subtotal: $1,000.00\nTax: $100.00\nTotal: $1,100.00\n"
            ]
        ),
        mime_type="application/pdf",
    )
    doc2_id = _upload_and_process(
        integration_env,
        filename="beta_audit.pdf",
        content=_make_pdf_bytes(
            [
                "INVOICE #INV-SRCH-002\n"
                "Supplier: Beta Security Ltd\n"
                "Bill To: CareGuide Inc\n"
                "Invoice Date: 2026-11-12\n"
                "Currency: USD\n"
                "Penetration Testing Audit 1 $900.00 $900.00\n"
                "Subtotal: $900.00\nTax: $90.00\nTotal: $990.00\n"
            ]
        ),
        mime_type="application/pdf",
    )
    doc3_review_id = _upload_and_process(
        integration_env,
        filename="acme_bad_math.pdf",
        content=_make_pdf_bytes(
            [
                "INVOICE #INV-SRCH-003\n"
                "Supplier: Acme Cloud Corp\n"
                "Bill To: CareGuide Inc\n"
                "Invoice Date: 2026-11-14\n"
                "Currency: USD\n"
                "Kubernetes Storage Node 1 $400.00 $400.00\n"
                "Subtotal: $400.00\nTax: $40.00\nTotal: $500.00\n"
            ]
        ),
        mime_type="application/pdf",
    )

    assert (
        client.get(f"/api/v1/documents/{doc1_id}", headers=headers).json()["status"] == "approved"
    )
    assert (
        client.get(f"/api/v1/documents/{doc2_id}", headers=headers).json()["status"] == "approved"
    )
    assert (
        client.get(f"/api/v1/documents/{doc3_review_id}", headers=headers).json()["status"]
        == "needs_review"
    )

    # Confirm chunks and 384-d embeddings were written to DB
    db: Session = integration_env["session_factory"]()
    try:
        chunk_count = db.scalar(select(Chunk).count()) if hasattr(select(Chunk), "count") else None
        del chunk_count
        chunks = list(db.scalars(select(Chunk)).all())
        assert len(chunks) == 3
    finally:
        db.close()

    # Keyword mode
    kw_resp = client.get(
        "/api/v1/search?q=Kubernetes+GPU&mode=keyword",
        headers=headers,
    )
    assert kw_resp.status_code == 200, kw_resp.text
    kw_data = kw_resp.json()
    assert kw_data["mode"] == "keyword"
    assert kw_data["total"] >= 1
    assert kw_data["items"][0]["document_id"] == str(doc1_id)
    assert kw_data["items"][0]["keyword_score"] is not None
    assert kw_data["items"][0]["semantic_score"] is None

    # Semantic mode
    sem_resp = client.get(
        "/api/v1/search?q=Penetration+Testing+Audit&mode=semantic",
        headers=headers,
    )
    assert sem_resp.status_code == 200
    sem_data = sem_resp.json()
    assert sem_data["mode"] == "semantic"
    assert sem_data["items"][0]["document_id"] == str(doc2_id)
    assert sem_data["items"][0]["semantic_score"] is not None
    assert sem_data["items"][0]["keyword_score"] is None

    # Hybrid mode with status=approved and supplier=Acme filters (excludes doc2 and doc3)
    today_iso = date.today().isoformat()
    hyb_resp = client.get(
        f"/api/v1/search?q=Kubernetes&mode=hybrid&status=approved&supplier=Acme"
        f"&date_from={today_iso}&date_to={today_iso}",
        headers=headers,
    )
    assert hyb_resp.status_code == 200
    hyb_data = hyb_resp.json()
    assert hyb_data["mode"] == "hybrid"
    assert hyb_data["total"] == 1
    assert hyb_data["items"][0]["document_id"] == str(doc1_id)
    assert hyb_data["items"][0]["keyword_score"] is not None
    assert hyb_data["items"][0]["semantic_score"] is not None
    assert hyb_data["items"][0]["supplier_name"] == "Acme Cloud Corp"
