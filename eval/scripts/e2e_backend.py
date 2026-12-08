"""Self-contained local FastAPI + SQLite WAL backend for Playwright E2E tests.

Used ONLY when Docker/PostgreSQL is absent (when E2E_USE_EXTERNAL_SERVERS is unset).
Uses SQLite WAL mode, synchronous eager ProcessingService execution, in-process
keyword/semantic/RRF search over real Chunk rows, and a ReportLab synthetic PDF
fixture generator with a deliberate TOTAL_MISMATCH for review/correction E2E testing.

Usage:
    python eval/scripts/e2e_backend.py --host 127.0.0.1 --port 8000
    python eval/scripts/e2e_backend.py --write-fixture path/to/invoice.pdf
"""

from __future__ import annotations

import argparse
import atexit
import io
import json
import math
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Generator
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import uvicorn
from fastapi import Depends, FastAPI
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if BACKEND_DIR.is_dir() and str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from pgvector.sqlalchemy import Vector  # noqa: E402
from sqlalchemy import create_engine, event, select  # noqa: E402
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR  # noqa: E402
from sqlalchemy.dialects.postgresql import UUID as PG_UUID  # noqa: E402
from sqlalchemy.ext.compiler import compiles  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.api import deps, routes_health  # noqa: E402
from app.api.deps import get_db, get_redis_client, get_search_service  # noqa: E402
from app.core.config import Settings, get_settings  # noqa: E402
from app.core.schemas.common import DocumentStatus  # noqa: E402
from app.core.schemas.health import ComponentHealth, HealthStatus  # noqa: E402
from app.core.schemas.search import SearchMode, SearchResponse, SearchResultItem  # noqa: E402
from app.db.models import (  # noqa: E402
    Chunk,
    Document,
    DocumentPage,
    Extraction,
    ValidationIssue,
)
from app.db.session import Base  # noqa: E402
from app.main import create_app  # noqa: E402
from app.search.embeddings import HashFallbackEmbeddingProvider  # noqa: E402
from app.search.hybrid import reciprocal_rank_fusion  # noqa: E402
from app.search.keyword import make_snippet  # noqa: E402
from app.services import worker_tasks  # noqa: E402
from app.services.document_service import DocumentService  # noqa: E402
from app.services.processing_service import ProcessingService  # noqa: E402
from app.services.search_service import SearchService  # noqa: E402

# ---------------------------------------------------------------------------
# SQLite DDL compatibility adapters (matching backend integration harness)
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


def create_wal_sqlite_session_factory(db_path: Path) -> sessionmaker[Session]:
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
    """In-memory Redis stub for /health and rate-limit dependencies."""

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


class SQLiteSearchService(SearchService):
    """SearchService adapter executing keyword, semantic, and RRF search over SQLite chunks."""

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


def generate_e2e_invoice_pdf(
    *,
    invoice_number: str = "INV-E2E-9042",
    supplier_name: str = "Meridian Robotics Corp",
    subtotal: str = "500.00",
    tax: str = "50.00",
    total: str = "599.00",
) -> bytes:
    """Generate a synthetic ReportLab invoice PDF with a deliberate TOTAL_MISMATCH."""
    lines = [
        "INVOICE",
        f"Supplier: {supplier_name}",
        f"INVOICE #{invoice_number}",
        "Invoice Date: 2026-11-20",
        "Bill To: CareGuide Operations",
        "Currency: USD",
        "-" * 58,
        "Cloud Compute Hosting 2 $250.00 $500.00",
        "-" * 58,
        f"Subtotal: ${subtotal}",
        f"Tax: ${tax}",
        f"Total: ${total}",
    ]
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    _, height = A4
    y = height - 60
    for idx, line in enumerate(lines):
        if idx == 0:
            c.setFont("Helvetica-Bold", 14)
        else:
            c.setFont("Helvetica", 11)
        c.drawString(52, y, line)
        y -= 20
    c.showPage()
    c.save()
    return buf.getvalue()


def create_e2e_app(data_dir: Path, *, api_key: str) -> FastAPI:
    """Build a FastAPI app wired to SQLite WAL, eager pipeline, and local search."""
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "e2e.db"
    upload_dir = data_dir / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    session_factory = create_wal_sqlite_session_factory(db_path)
    settings = Settings(
        api_key=api_key,
        upload_dir=str(upload_dir),
        gemini_api_key="",
        embedding_model="hash-fallback",
        rate_limit_upload_per_min=500,
        rate_limit_search_per_min=500,
    )
    embedding_provider = HashFallbackEmbeddingProvider()

    def eager_enqueue(doc_id: UUID) -> str:
        worker_db = session_factory()
        try:
            ProcessingService(worker_db, settings).process_document(
                doc_id,
                embedding_provider=embedding_provider,
            )
        finally:
            worker_db.close()
        return f"eager-{doc_id}"

    app = create_app()

    def override_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    def override_settings() -> Settings:
        return settings

    def override_redis() -> Any:
        return _FakeRedis()

    def override_doc_service(
        db: Session = Depends(get_db),
        cfg: Settings = Depends(get_settings),
    ) -> DocumentService:
        return DocumentService(db=db, settings=cfg, enqueue_fn=eager_enqueue)

    def override_search_service(
        db: Session = Depends(get_db),
        cfg: Settings = Depends(get_settings),
    ) -> SearchService:
        return SQLiteSearchService(
            db=db,
            settings=cfg,
            embedding_provider=embedding_provider,
        )

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = override_settings
    app.dependency_overrides[get_redis_client] = override_redis
    app.dependency_overrides[deps.get_document_service] = override_doc_service
    app.dependency_overrides[get_search_service] = override_search_service

    worker_tasks.create_session = session_factory  # type: ignore[assignment]
    worker_tasks.get_settings = lambda: settings
    routes_health._check_worker = lambda: ComponentHealth(
        status=HealthStatus.OK,
        latency_ms=0.1,
        detail="1 eager e2e worker online",
    )

    return app


def main() -> None:
    parser = argparse.ArgumentParser(
        description="DocIntel local SQLite E2E server and fixture CLI."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--write-fixture", type=Path, default=None)
    parser.add_argument("--invoice-number", default="INV-E2E-9042")
    parser.add_argument("--supplier-name", default="Meridian Robotics Corp")
    args = parser.parse_args()

    if args.write_fixture is not None:
        args.write_fixture.parent.mkdir(parents=True, exist_ok=True)
        pdf_bytes = generate_e2e_invoice_pdf(
            invoice_number=args.invoice_number,
            supplier_name=args.supplier_name,
        )
        args.write_fixture.write_bytes(pdf_bytes)
        print(f"Wrote E2E invoice fixture ({len(pdf_bytes)} bytes) to {args.write_fixture}")
        return

    if args.data_dir is not None:
        data_dir = args.data_dir
    else:
        tmp_dir = Path(tempfile.mkdtemp(prefix="docintel-e2e-"))
        atexit.register(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        data_dir = tmp_dir

    api_key = os.getenv("API_KEY", "change-me-in-local-env")
    app = create_e2e_app(data_dir, api_key=api_key)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
