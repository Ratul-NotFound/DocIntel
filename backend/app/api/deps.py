"""FastAPI dependencies for database sessions, authentication, and rate limiting."""

from collections.abc import Generator
from functools import lru_cache

from fastapi import Depends, Header, Request
from redis import Redis
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import RedisRateLimiter, verify_api_key
from app.db.session import create_session
from app.services.document_service import DocumentService


def get_db() -> Generator[Session, None, None]:
    """Provide a scoped SQLAlchemy session per request."""
    db = create_session()
    try:
        yield db
    finally:
        db.close()


@lru_cache
def _cached_redis_client(redis_url: str) -> Redis:
    return Redis.from_url(
        redis_url, decode_responses=False, socket_connect_timeout=2, socket_timeout=2
    )


def get_redis_client(settings: Settings = Depends(get_settings)) -> Redis:
    """Return shared Redis client instance."""
    return _cached_redis_client(settings.redis_url)


def require_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    settings: Settings = Depends(get_settings),
) -> None:
    """Enforce X-API-Key authentication on protected routes."""
    verify_api_key(x_api_key, settings.api_key)


def _client_identifier(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def rate_limit_upload(
    request: Request,
    settings: Settings = Depends(get_settings),
    redis_client: Redis = Depends(get_redis_client),
) -> None:
    """Enforce upload rate limit per client."""
    limiter = RedisRateLimiter(redis_client)
    limiter.check("upload", _client_identifier(request), settings.rate_limit_upload_per_min)


def rate_limit_search(
    request: Request,
    settings: Settings = Depends(get_settings),
    redis_client: Redis = Depends(get_redis_client),
) -> None:
    """Enforce search rate limit per client."""
    limiter = RedisRateLimiter(redis_client)
    limiter.check("search", _client_identifier(request), settings.rate_limit_search_per_min)


def get_document_service(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DocumentService:
    """Construct DocumentService for route handlers."""
    return DocumentService(db=db, settings=settings)
