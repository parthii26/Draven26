"""Dashboard and audit endpoints."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import AuditEvent
from app.schemas.common import AuditEventOut, Page
from app.services.dashboard import dashboard_summary

router = APIRouter(tags=["dashboard"])


@router.get("/dashboard", summary="Dashboard overview metrics")
def get_dashboard(db: Session = Depends(get_db)) -> dict[str, Any]:
    """All headline counts, the status breakdown and recent simulated calls.

    Every value is computed from the database at request time.
    """
    return dashboard_summary(db)


@router.get(
    "/audit", response_model=Page[AuditEventOut], summary="Audit history"
)
def list_audit_events(
    db: Session = Depends(get_db),
    entity_type: Optional[str] = Query(default=None),
    entity_id: Optional[int] = Query(default=None),
    action: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> Page[AuditEventOut]:
    """Append-only audit history, newest first."""
    stmt = select(AuditEvent)
    count_stmt = select(func.count()).select_from(AuditEvent)

    conditions = []
    if entity_type:
        conditions.append(AuditEvent.entity_type == entity_type)
    if entity_id is not None:
        conditions.append(AuditEvent.entity_id == entity_id)
    if action:
        conditions.append(AuditEvent.action == action)

    for condition in conditions:
        stmt = stmt.where(condition)
        count_stmt = count_stmt.where(condition)

    total = db.scalar(count_stmt) or 0
    stmt = (
        stmt.order_by(AuditEvent.timestamp.desc(), AuditEvent.id.desc())
        .limit(limit)
        .offset(offset)
    )
    items = db.scalars(stmt).all()
    return Page[AuditEventOut](
        items=[AuditEventOut.model_validate(item) for item in items],
        total=int(total),
        limit=limit,
        offset=offset,
    )
