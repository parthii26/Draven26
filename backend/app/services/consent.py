"""Consent and contact-eligibility rules.

This module is the **single authority** on whether a candidate may be called.
It is deliberately pure (no database access) so it can be unit-tested and so
the rule cannot drift between the API, the mock engine and the UI.

Rules
-----
1. ``do_not_contact`` set → call blocked, unconditionally, forever.
2. Contact permission is not ``GRANTED`` → call blocked. ``UNKNOWN`` is not
   consent; it is "not recorded" and must never be treated as permission.
3. AI processing permission is not ``GRANTED`` → call blocked. Screening
   responses are AI-processed, so this is a genuine requirement, not a nicety.
4. Recording permission is independent: its absence does **not** block the
   call, but it **must** prevent any recording artifact from being created.
5. Application status ``DO_NOT_CONTACT`` → call blocked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from app.domain_enums import PermissionStatus, RecruitmentStatus


@dataclass(frozen=True)
class CallEligibility:
    """Outcome of the consent gate."""

    allowed: bool
    block_reasons: List[str] = field(default_factory=list)
    contact_permission: PermissionStatus = PermissionStatus.UNKNOWN
    ai_processing_permission: PermissionStatus = PermissionStatus.UNKNOWN
    recording_permission: PermissionStatus = PermissionStatus.UNKNOWN

    @property
    def recording_allowed(self) -> bool:
        """Recording is permitted only when explicitly granted."""
        return self.recording_permission is PermissionStatus.GRANTED


def _as_permission(value: object) -> PermissionStatus:
    """Coerce a stored string (or enum) into a PermissionStatus safely."""
    if isinstance(value, PermissionStatus):
        return value
    try:
        return PermissionStatus(str(value))
    except ValueError:
        # Unknown/absent/garbage values must fail closed.
        return PermissionStatus.UNKNOWN


def _as_status(value: object) -> Optional[RecruitmentStatus]:
    if isinstance(value, RecruitmentStatus):
        return value
    if value is None:
        return None
    try:
        return RecruitmentStatus(str(value))
    except ValueError:
        return None


def evaluate_call_eligibility(
    *,
    do_not_contact: bool,
    contact_permission: object,
    ai_processing_permission: object,
    recording_permission: object,
    application_status: object = None,
) -> CallEligibility:
    """Decide whether a screening call may start.

    Returns a :class:`CallEligibility`; ``allowed`` is True only when every
    mandatory gate passes.
    """
    contact = _as_permission(contact_permission)
    ai_perm = _as_permission(ai_processing_permission)
    recording = _as_permission(recording_permission)
    status = _as_status(application_status)

    blocks: List[str] = []

    # 1. Absolute opt-out.
    if do_not_contact:
        blocks.append(
            "This candidate is marked Do Not Contact. Calling is blocked "
            "until the flag is explicitly removed."
        )

    # 5. Application-level opt-out.
    if status is not None and status.blocks_calling:
        blocks.append(
            "The application status is 'Do not contact'. Change the status "
            "before starting a call."
        )

    # 2. Contact permission.
    if contact is not PermissionStatus.GRANTED:
        if contact is PermissionStatus.DENIED:
            blocks.append(
                "The candidate has declined permission to be contacted. A "
                "screening call cannot be started."
            )
        else:
            blocks.append(
                "Contact permission has not been recorded. Record the "
                "candidate's permission to be contacted first — 'not recorded' "
                "is not consent."
            )

    # 3. AI processing permission.
    if ai_perm is not PermissionStatus.GRANTED:
        if ai_perm is PermissionStatus.DENIED:
            blocks.append(
                "The candidate has declined AI processing of their screening "
                "responses. A screening call cannot be started."
            )
        else:
            blocks.append(
                "AI processing permission has not been recorded. Record the "
                "candidate's permission for AI processing first."
            )

    return CallEligibility(
        allowed=not blocks,
        block_reasons=blocks,
        contact_permission=contact,
        ai_processing_permission=ai_perm,
        recording_permission=recording,
    )


def recording_message(recording_permission: object, artifact_exists: bool) -> str:
    """Human-readable explanation of recording availability for a call."""
    permission = _as_permission(recording_permission)
    if permission is PermissionStatus.GRANTED and artifact_exists:
        return (
            "A simulated recording artifact was created because the candidate "
            "granted recording permission. It is a placeholder file — no real "
            "audio exists in M1."
        )
    if permission is PermissionStatus.GRANTED and not artifact_exists:
        return (
            "Recording permission was granted, but no artifact was produced. "
            "Check the call log for a recording error."
        )
    if permission is PermissionStatus.DENIED:
        return (
            "No recording was created: the candidate declined recording "
            "permission. The call proceeded without any recording artifact."
        )
    return (
        "No recording was created: recording permission was not recorded. "
        "'Not recorded' is never treated as permission."
    )
