"""Operational health and metrics endpoints."""

import time

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from redis import Redis
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_redis_client, require_api_key
from app.core.config import Settings, get_settings
from app.core.schemas.health import (
    ComponentHealth,
    HealthChecks,
    HealthResponse,
    HealthStatus,
    MetricsResponse,
)
from app.db.repositories.documents import DocumentRepository
from app.services.celery_app import celery_app

router = APIRouter(tags=["health"])


def _check_database(db: Session) -> ComponentHealth:
    start = time.perf_counter()
    try:
        db.execute(text("SELECT 1"))
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return ComponentHealth(status=HealthStatus.OK, latency_ms=latency_ms, detail=None)
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return ComponentHealth(
            status=HealthStatus.DOWN,
            latency_ms=latency_ms,
            detail=f"Database check failed: {type(exc).__name__}",
        )


def _check_redis(redis_client: Redis) -> ComponentHealth:
    start = time.perf_counter()
    try:
        redis_client.ping()
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return ComponentHealth(status=HealthStatus.OK, latency_ms=latency_ms, detail=None)
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return ComponentHealth(
            status=HealthStatus.DOWN,
            latency_ms=latency_ms,
            detail=f"Redis check failed: {type(exc).__name__}",
        )


def _check_worker() -> ComponentHealth:
    start = time.perf_counter()
    try:
        replies = celery_app.control.ping(timeout=1.0)
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        if replies:
            count = len(replies)
            suffix = "worker" if count == 1 else "workers"
            return ComponentHealth(
                status=HealthStatus.OK,
                latency_ms=latency_ms,
                detail=f"{count} {suffix} online",
            )
        return ComponentHealth(
            status=HealthStatus.DEGRADED,
            latency_ms=latency_ms,
            detail="No Celery workers responded",
        )
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return ComponentHealth(
            status=HealthStatus.DEGRADED,
            latency_ms=latency_ms,
            detail=f"Worker ping failed: {type(exc).__name__}",
        )


@router.get("/health", response_model=HealthResponse)
def health_check(
    db: Session = Depends(get_db),
    redis_client: Redis = Depends(get_redis_client),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Unauthenticated dependency health probe for PostgreSQL, Redis, and Celery workers."""
    db_health = _check_database(db)
    redis_health = _check_redis(redis_client)
    worker_health = _check_worker()

    if db_health.status == HealthStatus.DOWN or redis_health.status == HealthStatus.DOWN:
        overall = HealthStatus.DOWN
        http_status = 503
    elif worker_health.status != HealthStatus.OK:
        overall = HealthStatus.DEGRADED
        http_status = 503
    else:
        overall = HealthStatus.OK
        http_status = 200

    payload = HealthResponse(
        status=overall,
        version=settings.app_version,
        checks=HealthChecks(
            database=db_health,
            redis=redis_health,
            worker=worker_health,
        ),
    )
    return JSONResponse(status_code=http_status, content=payload.model_dump(mode="json"))


@router.get(
    "/metrics",
    dependencies=[Depends(require_api_key)],
    response_model=MetricsResponse,
)
def metrics_endpoint(
    format: str = Query(default="prometheus", pattern="^(prometheus|json)$"),
    db: Session = Depends(get_db),
) -> Response:
    """Return operational metrics in Prometheus text exposition or JSON format."""
    repo = DocumentRepository(db)
    snapshot = repo.get_metrics_snapshot()

    if format == "json":
        payload = MetricsResponse(
            documents_by_status=snapshot["documents_by_status"],
            pages_processed_by_method=snapshot["pages_processed_by_method"],
            validation_issues_by_code=snapshot["validation_issues_by_code"],
            llm_cache_hits=snapshot["llm_cache_hits"],
            llm_cache_misses=snapshot["llm_cache_misses"],
        )
        return JSONResponse(status_code=200, content=payload.model_dump(mode="json"))

    lines = [
        "# HELP docintel_documents_total Total documents grouped by status.",
        "# TYPE docintel_documents_total gauge",
    ]
    for doc_status, count in sorted(snapshot["documents_by_status"].items()):
        lines.append(f'docintel_documents_total{{status="{doc_status}"}} {count}')

    lines.extend(
        [
            "# HELP docintel_queue_documents Current document counts in queue/review/error states.",
            "# TYPE docintel_queue_documents gauge",
        ]
    )
    for queue_state, count in sorted(snapshot["queue_stats"].items()):
        lines.append(f'docintel_queue_documents{{state="{queue_state}"}} {count}')

    lines.extend(
        [
            "# HELP docintel_processing_duration_seconds Processing duration summary by stage.",
            "# TYPE docintel_processing_duration_seconds summary",
        ]
    )
    for stage, stats in sorted(snapshot["stage_durations_ms"].items()):
        p50_sec = round(float(stats["p50_ms"]) / 1000.0, 6)
        p95_sec = round(float(stats["p95_ms"]) / 1000.0, 6)
        sum_sec = round(float(stats["sum_ms"]) / 1000.0, 6)
        lines.append(
            f'docintel_processing_duration_seconds{{stage="{stage}",quantile="0.5"}} {p50_sec}'
        )
        lines.append(
            f'docintel_processing_duration_seconds{{stage="{stage}",quantile="0.95"}} {p95_sec}'
        )
        lines.append(f'docintel_processing_duration_seconds_sum{{stage="{stage}"}} {sum_sec}')
        lines.append(
            f'docintel_processing_duration_seconds_count{{stage="{stage}"}} {stats["count"]}'
        )

    lines.extend(
        [
            "# HELP docintel_processing_duration_ms Processing duration percentiles (ms) by stage.",
            "# TYPE docintel_processing_duration_ms gauge",
        ]
    )
    for stage, stats in sorted(snapshot["stage_durations_ms"].items()):
        lines.append(
            f'docintel_processing_duration_ms{{stage="{stage}",quantile="0.5"}} {stats["p50_ms"]}'
        )
        lines.append(
            f'docintel_processing_duration_ms{{stage="{stage}",quantile="0.95"}} {stats["p95_ms"]}'
        )

    lines.extend(
        [
            "# HELP docintel_pages_processed_total Total processed pages grouped by method.",
            "# TYPE docintel_pages_processed_total counter",
        ]
    )
    for method, count in sorted(snapshot["pages_processed_by_method"].items()):
        lines.append(f'docintel_pages_processed_total{{method="{method}"}} {count}')

    lines.extend(
        [
            "# HELP docintel_validation_issues_total Total validation issues by code and severity.",
            "# TYPE docintel_validation_issues_total gauge",
        ]
    )
    for key, count in sorted(snapshot["validation_issues_by_code_severity"].items()):
        code, severity = key.split("|", 1)
        lines.append(
            f'docintel_validation_issues_total{{code="{code}",severity="{severity}"}} {count}'
        )

    lines.extend(
        [
            "# HELP docintel_document_errors_total Failed documents grouped by error_code.",
            "# TYPE docintel_document_errors_total gauge",
        ]
    )
    for err_code, count in sorted(snapshot["error_codes"].items()):
        lines.append(f'docintel_document_errors_total{{error_code="{err_code}"}} {count}')

    lines.extend(
        [
            "# HELP docintel_llm_cache_hits_total Total LLM cache hits.",
            "# TYPE docintel_llm_cache_hits_total counter",
            f"docintel_llm_cache_hits_total {snapshot['llm_cache_hits']}",
            "# HELP docintel_llm_cache_misses_total Total LLM cache misses.",
            "# TYPE docintel_llm_cache_misses_total counter",
            f"docintel_llm_cache_misses_total {snapshot['llm_cache_misses']}",
        ]
    )
    return PlainTextResponse(
        content="\n".join(lines) + "\n",
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
