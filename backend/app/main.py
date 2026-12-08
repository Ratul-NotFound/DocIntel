"""FastAPI application factory for DocIntel."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.error_handlers import register_exception_handlers
from app.api.middleware import RequestContextMiddleware
from app.api.routes_cross_verify import router as cross_verify_router
from app.api.routes_documents import router as documents_router
from app.api.routes_extractions import router as extractions_router
from app.api.routes_health import router as health_router
from app.api.routes_review import router as review_router
from app.api.routes_search import router as search_router
from app.core.config import get_settings
from app.core.logging import configure_logging


def create_app() -> FastAPI:
    """Build and configure the FastAPI application instance."""
    settings = get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["X-API-Key", "X-Request-ID", "Content-Type"],
    )
    app.add_middleware(RequestContextMiddleware)

    register_exception_handlers(app)

    app.include_router(health_router)
    app.include_router(documents_router)
    app.include_router(extractions_router)
    app.include_router(review_router)
    app.include_router(search_router)
    app.include_router(cross_verify_router)

    return app


app = create_app()
