"""Audit trail writer.

Every material change records an ``AuditEvent``. Callers pass the fields that
changed, and the helper computes a compact before/after summary.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

from sqlalchemy.orm import Session

from app.models import AuditEvent
from app.utils.redaction import REDACTED, is_secret_key

#: Field names that must never be written into the audit log verbatim.
#:
#: The rule now lives in :mod:`app.utils.redaction`. This module previously
#: carried its own exact-name set, which missed ``authorization``,
#: ``credential`` and ``signature`` — so an audit summary could record a signed
#: URL that the provider boundary would have redacted. One predicate, one answer.
_REDACTED_FIELDS = None  # deprecated alias; prefer ``is_secret_key``


def _is_redacted(field: str) -> bool:
    return is_secret_key(field)


def diff_fields(
    before: Mapping[str, Any], after: Mapping[str, Any], fields: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """Return ``{field: {"from": old, "to": new}}`` for fields that changed."""
    summary: dict[str, dict[str, Any]] = {}
    for field in fields:
        old = before.get(field)
        new = after.get(field)
        if old == new:
            continue
        if _is_redacted(field):
            summary[field] = {"from": REDACTED, "to": REDACTED}
        else:
            summary[field] = {"from": old, "to": new}
    return summary


def record_audit(
    db: Session,
    *,
    entity_type: str,
    entity_id: int,
    action: str,
    change_summary: Optional[Mapping[str, Any]] = None,
    entity_label: Optional[str] = None,
    actor: str = "local-hr-user",
) -> AuditEvent:
    """Append an audit event. Never raises for a missing summary."""
    event = AuditEvent(
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        change_summary=dict(change_summary or {}),
        entity_label=(entity_label or "")[:200] or None,
        actor=actor,
    )
    db.add(event)
    db.flush()
    return event


def record_audit_from_models(
    db: Session,
    *,
    entity_type: str,
    entity_id: int,
    action: str,
    before: Any,
    after: Any,
    fields: Iterable[str],
    entity_label: Optional[str] = None,
    actor: str = "local-hr-user",
) -> Optional[AuditEvent]:
    """Diff two object-like structures and record the result if non-empty."""
    before_map = {f: getattr(before, f, None) for f in fields}
    after_map = {f: getattr(after, f, None) for f in fields}
    summary = diff_fields(before_map, after_map, fields)
    if not summary:
        return None
    return record_audit(
        db,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        change_summary=summary,
        entity_label=entity_label,
        actor=actor,
    )
