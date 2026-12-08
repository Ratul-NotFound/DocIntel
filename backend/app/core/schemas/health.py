"""Pydantic v2 schemas for /health and /metrics endpoints."""

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class HealthStatus(str, Enum):
    """Overall or per-component health status."""

    OK = "ok"
    DEGRADED = "degraded"
    DOWN = "down"


class ComponentHealth(BaseModel):
    """Health status for a single backend dependency."""

    model_config = ConfigDict(extra="forbid")

    status: HealthStatus
    latency_ms: float | None = Field(default=None, ge=0.0)
    detail: str | None = None


class HealthChecks(BaseModel):
    """Dependency checks reported by GET /health."""

    model_config = ConfigDict(extra="forbid")

    database: ComponentHealth
    redis: ComponentHealth
    worker: ComponentHealth


class HealthResponse(BaseModel):
    """Response payload for GET /health."""

    model_config = ConfigDict(extra="forbid")

    status: HealthStatus
    version: str
    checks: HealthChecks


class MetricsResponse(BaseModel):
    """Optional JSON snapshot returned by GET /metrics?format=json."""

    model_config = ConfigDict(extra="forbid")

    documents_by_status: dict[str, int] = Field(default_factory=dict)
    pages_processed_by_method: dict[str, int] = Field(default_factory=dict)
    validation_issues_by_code: dict[str, int] = Field(default_factory=dict)
    llm_cache_hits: int = Field(default=0, ge=0)
    llm_cache_misses: int = Field(default=0, ge=0)
