"""Celery application configuration backed by Redis."""

from celery import Celery

from app.core.config import get_settings


def create_celery_app() -> Celery:
    """Build and configure the Celery instance."""
    settings = get_settings()
    app = Celery(
        "docintel",
        broker=settings.celery_broker_url,
        backend=settings.celery_result_backend,
        include=["app.services.worker_tasks"],
    )
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        task_track_started=True,
        broker_connection_retry_on_startup=True,
        result_expires=86400,
    )
    return app


celery_app = create_celery_app()
