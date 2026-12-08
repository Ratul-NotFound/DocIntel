"""API router and middleware package."""

from app.api.routes_cross_verify import router as cross_verify_router
from app.api.routes_documents import router as documents_router
from app.api.routes_extractions import router as extractions_router
from app.api.routes_health import router as health_router
from app.api.routes_review import router as review_router
from app.api.routes_search import router as search_router

__all__ = [
    "cross_verify_router",
    "documents_router",
    "extractions_router",
    "health_router",
    "review_router",
    "search_router",
]
