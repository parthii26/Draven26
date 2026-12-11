"""M3.0.1 §3/§5 — the external consent-gate boundary.

The boundary is defined but not implemented and not wired in. What is tested here
is that it behaves correctly *as a verifier*, because the value of defining it is
that a future gate has a contract to satisfy rather than a paragraph to read.

Two properties deserve emphasis, because both are easy to get wrong in ways that
look fine:

**Replay is distinct from forgery.** A validly signed event replayed against
another call, or replayed against the same call twice, is not caught by signature
verification. The call id, candidate id and event id are therefore bound into the
signed material, and each is tested.

**A signature is not authority.** A perfectly signed grant from a gate that has not
been independently verified must *not* release the call. This is the check that
stays closed until the external gate exists, and it is the reason the boundary can
be built now without pretending the blocker is solved.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.adapters.consent_gate import (
    GATE_REQUIREMENTS,
    SIGNATURE_SCHEME,
    ConsentDecision,
    ConsentEvent,
    ConsentGateBoundary,
    GateAssurance,
    gate_status,
)

SECRET = "test-shared-secret-not-a-real-credential"
OTHER_SECRET = "a-different-secret"
NOW = datetime(2026, 12, 11, 10, 0, 0, tzinfo=timezone.utc)

CALL_ID = 42
CANDIDATE_ID = 7


def _event(
    *,
    decision: ConsentDecision = ConsentDecision.GRANTED,
    assurance: GateAssurance = GateAssurance.GATE_SIGNED,
    call_id: int = CALL_ID,
    candidate_id: int = CANDIDATE_ID,
    event_id: str = "evt-1",
    nonce: str = "nonce-1",
    issued_at: datetime = NOW,
    signature: str | None = None,
    secret: str = SECRET,
) -> ConsentEvent:
    boundary = ConsentGateBoundary(SECRET, now=NOW)
    unsigned = ConsentEvent(
        event_id=event_id,
        call_id=call_id,
        candidate_id=candidate_id,
        decision=decision,
        assurance=assurance,
        issued_at=issued_at,
        nonce=nonce,
        prompt_text="Press 1 to continue with the AI assistant, or 2 to end the call.",
        signature="",
    )
    signed = boundary.sign(unsigned, secret)
    return ConsentEvent(
        event_id=unsigned.event_id,
        call_id=unsigned.call_id,
        candidate_id=unsigned.candidate_id,
        decision=unsigned.decision,
        assurance=unsigned.assurance,
        issued_at=unsigned.issued_at,
        nonce=unsigned.nonce,
        prompt_text=unsigned.prompt_text,
        signature=signature if signature is not None else signed,
    )


@pytest.fixture
def boundary() -> ConsentGateBoundary:
    return ConsentGateBoundary(SECRET, now=NOW)


# --------------------------------------------------------------------- #
# 1. An unconfigured gate verifies nothing
# --------------------------------------------------------------------- #
class TestUnconfiguredGateIsInert:
    def test_an_unconfigured_gate_is_not_available(self):
        assert ConsentGateBoundary("").available is False
        assert ConsentGateBoundary().available is False

    def test_an_unconfigured_gate_rejects_a_validly_signed_event(self):
        """The dangerous alternative is an unconfigured gate that waves events through."""
        unconfigured = ConsentGateBoundary("", now=NOW)
        event = _event()
        result = unconfigured.verify(
            event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is False
        assert result.releases_call is False

    def test_signing_without_a_secret_raises(self):
        from app.adapters.consent_gate import ConsentGateError

        with pytest.raises(ConsentGateError):
            ConsentGateBoundary("").sign(_event())

    def test_the_status_report_is_not_ready_and_says_so(self):
        status = gate_status()
        assert status["configured"] is False
        assert status["ready"] is False
        # The field that stops a reader concluding the blocker is closed.
        assert status["pre_consent_blocker_closed"] is False

    def test_the_status_names_every_unresolved_requirement(self):
        status = gate_status()
        assert status["unresolved_requirements"] == [r.key for r in GATE_REQUIREMENTS]
        assert len(GATE_REQUIREMENTS) >= 6


# --------------------------------------------------------------------- #
# 2. Forgery is rejected
# --------------------------------------------------------------------- #
class TestForgeryIsRejected:
    def test_a_bad_signature_is_rejected(self, boundary):
        event = _event(signature="0" * 64)
        result = boundary.verify(
            event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is False
        assert "signature" in result.reason

    def test_a_missing_signature_is_rejected(self, boundary):
        event = _event(signature="")
        result = boundary.verify(
            event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is False

    def test_an_event_signed_with_a_different_secret_is_rejected(self, boundary):
        event = _event(secret=OTHER_SECRET)
        result = boundary.verify(
            event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is False

    def test_altering_the_decision_after_signing_is_rejected(self, boundary):
        """The signature covers the decision, so a refused call cannot become granted."""
        signed_refusal = _event(decision=ConsentDecision.REFUSED)
        tampered = ConsentEvent(
            event_id=signed_refusal.event_id,
            call_id=signed_refusal.call_id,
            candidate_id=signed_refusal.candidate_id,
            decision=ConsentDecision.GRANTED,  # changed after signing
            assurance=signed_refusal.assurance,
            issued_at=signed_refusal.issued_at,
            nonce=signed_refusal.nonce,
            prompt_text=signed_refusal.prompt_text,
            signature=signed_refusal.signature,
        )
        result = boundary.verify(
            tampered, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is False
        assert result.releases_call is False


# --------------------------------------------------------------------- #
# 3. Replay is rejected
# --------------------------------------------------------------------- #
class TestReplayIsRejected:
    def test_the_same_event_cannot_be_applied_twice(self, boundary):
        event = _event()
        first = boundary.verify(event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID)
        second = boundary.verify(
            event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert first.accepted is True
        assert second.accepted is False
        assert "already been applied" in second.reason

    def test_an_event_for_another_call_is_rejected(self, boundary):
        """A valid signature does not make an event about *this* call.

        This is the replay that signature verification alone cannot catch: the
        event is genuine, it is simply about somebody else's call.
        """
        event = _event(call_id=CALL_ID + 1)
        result = boundary.verify(
            event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is False
        assert "different call" in result.reason

    def test_an_event_for_another_candidate_is_rejected(self, boundary):
        event = _event(candidate_id=CANDIDATE_ID + 1)
        result = boundary.verify(
            event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is False
        assert "different candidate" in result.reason

    def test_a_replayed_event_cannot_be_relabelled_for_another_call(self, boundary):
        """Changing the call id invalidates the signature as well."""
        genuine = _event()
        relabelled = ConsentEvent(
            event_id="evt-relabelled",
            call_id=CALL_ID + 5,
            candidate_id=genuine.candidate_id,
            decision=genuine.decision,
            assurance=genuine.assurance,
            issued_at=genuine.issued_at,
            nonce=genuine.nonce,
            prompt_text=genuine.prompt_text,
            signature=genuine.signature,
        )
        result = boundary.verify(
            relabelled, expected_call_id=CALL_ID + 5, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is False

    def test_a_fresh_event_id_is_accepted(self, boundary):
        first = boundary.verify(
            _event(event_id="evt-a", nonce="n-a"),
            expected_call_id=CALL_ID,
            expected_candidate_id=CANDIDATE_ID,
        )
        second = boundary.verify(
            _event(event_id="evt-b", nonce="n-b"),
            expected_call_id=CALL_ID,
            expected_candidate_id=CANDIDATE_ID,
        )
        assert first.accepted is True
        assert second.accepted is True


# --------------------------------------------------------------------- #
# 4. Freshness
# --------------------------------------------------------------------- #
class TestFreshness:
    def test_a_stale_event_is_rejected(self, boundary):
        stale = _event(issued_at=NOW - timedelta(hours=1))
        # Signed over its own (old) timestamp, so the signature is valid; only the
        # age check rejects it. That separation is the point of the test.
        result = boundary.verify(
            stale, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is False
        assert "old" in result.reason

    def test_an_event_timestamped_in_the_future_is_rejected(self, boundary):
        future = _event(issued_at=NOW + timedelta(hours=1))
        result = boundary.verify(
            future, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is False
        assert "future" in result.reason

    def test_a_just_issued_event_is_accepted(self, boundary):
        result = boundary.verify(
            _event(issued_at=NOW - timedelta(seconds=5)),
            expected_call_id=CALL_ID,
            expected_candidate_id=CANDIDATE_ID,
        )
        assert result.accepted is True


# --------------------------------------------------------------------- #
# 5. Non-grants never release the call
# --------------------------------------------------------------------- #
class TestNonGrantsNeverRelease:
    @pytest.mark.parametrize(
        "decision",
        [
            ConsentDecision.REFUSED,
            ConsentDecision.TIMED_OUT,
            ConsentDecision.INVALID_INPUT,
        ],
    )
    def test_a_non_grant_is_recorded_but_never_releases(self, boundary, decision):
        """A timeout is genuine information and is accepted as such.

        It is accepted — it really happened — and it must still never release the
        call. Treating a timeout as a grant because it is the easiest path through
        a demo is exactly the failure this asserts against.
        """
        event = _event(decision=decision)
        result = boundary.verify(
            event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is True
        assert result.releases_call is False
        assert "terminated" in result.reason

    def test_only_a_grant_has_is_grant_true(self):
        assert ConsentDecision.GRANTED.is_grant is True
        for decision in (
            ConsentDecision.REFUSED,
            ConsentDecision.TIMED_OUT,
            ConsentDecision.INVALID_INPUT,
        ):
            assert decision.is_grant is False
            assert decision.requires_termination is True


# --------------------------------------------------------------------- #
# 6. A signature is not authority
# --------------------------------------------------------------------- #
class TestSignatureIsNotAuthority:
    def test_a_signed_grant_from_an_unverified_gate_does_not_release(self, boundary):
        """The check that stays closed until the external gate is verified.

        The event is genuine: correctly signed, for the right call and candidate,
        fresh, not replayed. It must still not release the call, because the gate
        that produced it has not been independently verified. Without this rule the
        boundary could be used to claim the pre-consent blocker was solved by
        building a signing endpoint.
        """
        event = _event(assurance=GateAssurance.GATE_SIGNED)
        result = boundary.verify(
            event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.accepted is True
        assert result.releases_call is False
        assert "independently verified" in result.reason

    def test_an_unverified_assurance_does_not_release(self, boundary):
        event = _event(assurance=GateAssurance.UNVERIFIED)
        result = boundary.verify(
            event, expected_call_id=CALL_ID, expected_candidate_id=CANDIDATE_ID
        )
        assert result.releases_call is False

    def test_only_externally_verified_assurance_may_release(self):
        assert GateAssurance.EXTERNALLY_VERIFIED.may_release_call is True
        assert GateAssurance.GATE_SIGNED.may_release_call is False
        assert GateAssurance.UNVERIFIED.may_release_call is False

    def test_the_release_path_exists_but_is_unreachable_in_this_build(self, boundary):
        """The verdict is implemented and exercised only by constructing the
        strongest assurance by hand. No production code path produces it.

        Asserted by scanning the package: nothing outside this test constructs
        ``EXTERNALLY_VERIFIED``, so no call can be released today.
        """
        from pathlib import Path

        app_dir = Path(__file__).resolve().parents[1] / "app"
        offenders = []
        for path in app_dir.rglob("*.py"):
            text = path.read_text()
            # M3.0.2 added a *separate* ``ConsentEventSource.EXTERNALLY_VERIFIED``
            # for the durable event log, which is a different concept with the same
            # member name. Matching the bare string would flag it for no reason, so
            # the scan looks for the gate's qualified name. Narrowed, not loosened:
            # constructing ``GateAssurance.EXTERNALLY_VERIFIED`` anywhere is still a
            # failure.
            if "GateAssurance.EXTERNALLY_VERIFIED" in text:
                offenders.append(str(path.relative_to(app_dir)))
        # Only ``consent_gate`` itself may name the member, and it defines rather
        # than constructs it.
        assert all("consent_gate" in name for name in offenders), offenders


# --------------------------------------------------------------------- #
# 7. The boundary is inert in the application
# --------------------------------------------------------------------- #
class TestBoundaryIsInert:
    def test_no_application_module_imports_the_gate(self):
        """It is a contract, not a wiring.

        If a route imported it, a future edit could start accepting consent events
        before the gate itself has been verified.
        """
        from pathlib import Path

        app_dir = Path(__file__).resolve().parents[1] / "app"
        importers = []
        for path in app_dir.rglob("*.py"):
            text = path.read_text()
            imports_contract = (
                "from app.adapters.consent_gate import" in text
                or "from app.adapters import consent_gate" in text
                or "adapters.consent_gate." in text
            )
            if path.name in ("consent_gate.py", "consent_gate_vobiz.py"):
                # ``consent_gate.py`` is the contract itself; ``consent_gate_vobiz.py``
                # is M3.1's real DTMF gate, a different boundary with a real
                # counterparty. Neither imports the contract.
                continue
            if imports_contract:
                importers.append(str(path.relative_to(app_dir)))
        assert importers == [], importers

    def test_the_signature_scheme_is_versioned(self):
        """A future protocol change must not be replayable against this build."""
        assert SIGNATURE_SCHEME.endswith("-v1")
        assert "hmac-sha256" in SIGNATURE_SCHEME

    def test_the_canonical_material_covers_identity_and_decision(self):
        event = _event()
        material = event.canonical_material().decode()
        for required in (
            str(event.call_id),
            str(event.candidate_id),
            event.event_id,
            event.nonce,
            event.decision.value,
            event.assurance.value,
        ):
            assert required in material

    def test_the_canonical_material_is_deterministic(self):
        event = _event()
        assert event.canonical_material() == event.canonical_material()

    def test_every_gate_requirement_names_an_external_owner(self):
        """Draven cannot verify a system it does not operate."""
        for requirement in GATE_REQUIREMENTS:
            assert requirement.owner
            assert "drave" not in requirement.owner.lower() or "external" in (
                requirement.owner.lower()
            )
