"""Audit trail."""

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.core.models import ActivityLog

logger = logging.getLogger("bankrecon")


def record(
    db: Session,
    user_id: int | None,
    action: str,
    subject: str,
    subject_id: int | None,
    description: str,
    properties: dict[str, Any] | None = None,
) -> None:
    """Add an activity log row to the current transaction. The caller commits."""
    db.add(
        ActivityLog(
            causer_id=user_id,
            action=action,
            subject=subject,
            subject_id=subject_id,
            description=description[:500],
            properties=properties,
        )
    )
    logger.info("user=%s action=%s subject=%s id=%s", user_id, action, subject, subject_id)
