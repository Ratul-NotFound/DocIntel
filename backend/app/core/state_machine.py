"""Document lifecycle state machine with atomic processing_events audit logging."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import InvalidStateTransitionError
from app.core.schemas.common import ALLOWED_STATUS_TRANSITIONS, DocumentStatus
from app.db.models import Document, ProcessingEvent


class DocumentStateMachine:
    """Enforces allowed document status transitions and records processing events."""

    @staticmethod
    def can_transition(from_status: DocumentStatus, to_status: DocumentStatus) -> bool:
        """Return True if transitioning from from_status to to_status is valid."""
        return to_status in ALLOWED_STATUS_TRANSITIONS.get(from_status, set())

    @classmethod
    def transition(
        cls,
        db: Session,
        document: Document,
        to_status: DocumentStatus,
        *,
        stage: str,
        page_number: int | None = None,
        duration_ms: int | None = None,
        details: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> ProcessingEvent:
        """Validate transition, update document status, and insert a processing_events row."""
        current_status = DocumentStatus(document.status)
        if not cls.can_transition(current_status, to_status):
            raise InvalidStateTransitionError(
                f"Cannot transition document {document.id} from "
                f"'{current_status.value}' to '{to_status.value}'.",
                details={
                    "document_id": str(document.id),
                    "from_status": current_status.value,
                    "to_status": to_status.value,
                },
            )

        document.status = to_status.value
        document.updated_at = datetime.now(UTC)

        if to_status == DocumentStatus.FAILED:
            document.error_code = error_code or "PROCESSING_FAILED"
            document.error_message = error_message or "Document processing failed."
        elif to_status == DocumentStatus.QUEUED and current_status == DocumentStatus.FAILED:
            document.error_code = None
            document.error_message = None

        event = ProcessingEvent(
            document_id=document.id,
            stage=stage,
            from_status=current_status.value,
            to_status=to_status.value,
            page_number=page_number,
            duration_ms=duration_ms,
            details=details,
        )
        db.add(event)
        db.flush()
        return event

    @staticmethod
    def record_event(
        db: Session,
        document: Document,
        *,
        stage: str,
        page_number: int | None = None,
        duration_ms: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> ProcessingEvent:
        """Record a non-transition pipeline step event in processing_events."""
        event = ProcessingEvent(
            document_id=document.id,
            stage=stage,
            from_status=document.status,
            to_status=document.status,
            page_number=page_number,
            duration_ms=duration_ms,
            details=details,
        )
        db.add(event)
        db.flush()
        return event
