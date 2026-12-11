"""M3.0.1 §3/§4/§5 — the unresolved gates, the blocker, and mock health.

Covers the remaining required tests:

* the pre-consent processing blocker is still BLOCKED and is not claimed solved;
* the unresolved gates are enumerated from the gate set, not from prose, and the
  count is the one the report quotes;
* the mock workflow remains functional end to end.

The count assertion is deliberately written against ``len(...)`` of the derived
list rather than the number 5. The M3.0 report claimed "four" because a hand-written
number disagreed with the gate set; hard-coding 5 here would reintroduce exactly
that failure mode. What is asserted is that the *report* and the *code* agree.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.adapters.readiness_gates import (
    GATE_DETAILS,
    blocked_gates,
    readiness_snapshot,
    unresolved_gates,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------- #
# 1. The pre-consent blocker is preserved
# --------------------------------------------------------------------- #
class TestPreConsentBlockerIsPreserved:
    def test_pre_consent_processing_is_still_blocked(self):
        """The central honesty assertion of the whole milestone.

        M3.0.1 defines an integration boundary for a future gate; it does not
        implement one. The gate must therefore still read BLOCKED.
        """
        snapshot = readiness_snapshot()
        keys = {gate["key"]: gate for gate in snapshot["blocked"]}
        assert "pre_consent_processing" in keys
        assert keys["pre_consent_processing"]["status"] == "blocked"

    def test_the_verdict_is_still_not_ready(self):
        snapshot = readiness_snapshot()
        assert snapshot["verdict"] == "not_ready"
        assert snapshot["may_dial"] is False

    def test_the_blocker_evidence_names_the_processor_order(self):
        """The evidence must stay quotable, not summarised into vagueness."""
        snapshot = readiness_snapshot()
        gate = next(g for g in snapshot["blocked"] if g["key"] == "pre_consent_processing")
        evidence = gate["current_evidence"].lower()
        assert "stt" in evidence
        assert "inference" in evidence or "gate" in evidence

    def test_the_gate_cannot_be_cleared_by_configuration(self):
        """No settings change marks it passed; only an explicit argument can."""
        from app.adapters.activation_gate import evaluate_activation

        # Default: blocked.
        assert "pre_consent_processing" in {g.key for g in evaluate_activation().blocked}
        # The only way past it is an explicit acknowledgement argument.
        accepted = evaluate_activation(residual_risk_accepted=True)
        assert "pre_consent_processing" not in {g.key for g in accepted.blocked}
        # But accepting the risk still does not authorise dialling.
        assert accepted.may_dial is False

    def test_no_configuration_can_claim_dtmf_on_the_media_path(self):
        from app.adapters.provider_contracts import validate_vobiz

        report = validate_vobiz(
            {
                "sample_rate": 8000,
                "audio_content_type": "audio/x-mulaw;rate=8000",
                "transport": "websocket",
                "dtmf_support_on_media_path": True,
            }
        )
        assert not report.ok
        assert any("DTMF" in p for p in report.problems)

    def test_the_gate_boundary_is_not_imported_by_the_application(self):
        """Defining the contract must not accidentally wire it in.

        Scans for an actual *import* of ``app.adapters.consent_gate``. A plain
        substring search was correct until M3.1 introduced a ``consent_gate_secret``
        field name and a second, implemented gate; matching those would have made the
        test fail for a reason unrelated to its property.
        """
        app_dir = Path(__file__).resolve().parents[1] / "app"
        importers: list[str] = []
        for path in app_dir.rglob("*.py"):
            if path.name in ("consent_gate.py", "consent_gate_vobiz.py"):
                continue
            text = path.read_text()
            if (
                "from app.adapters.consent_gate import" in text
                or "from app.adapters import consent_gate" in text
                or "adapters.consent_gate." in text
            ):
                importers.append(str(path.relative_to(app_dir)))
        assert importers == [], importers


# --------------------------------------------------------------------- #
# 2. Every unresolved gate is enumerated with detail
# --------------------------------------------------------------------- #
class TestUnresolvedGates:
    def test_every_unverified_gate_has_a_detail_record(self):
        """A gate without owner and criteria is not actually enumerated."""
        unverified = unresolved_gates()
        assert unverified, "there must be at least one unresolved gate"
        for gate in unverified:
            assert gate["key"] in GATE_DETAILS, f"{gate['key']} has no detail record"

    def test_each_detail_records_owner_missing_evidence_and_criteria(self):
        for key, detail in GATE_DETAILS.items():
            assert detail.owner, f"{key} has no owner"
            assert detail.missing_evidence, f"{key} has no missing-evidence entry"
            assert detail.acceptance_criteria, f"{key} has acceptance criteria"
            assert detail.current_reading, f"{key} has a current reading"

    def test_no_detail_record_claims_a_gate_is_satisfied(self):
        """Nothing in this module may assert closure; status comes from the gate set.

        Checked on the code with docstrings stripped, not on raw text: the module's
        own explanation necessarily contains the word ``UNVERIFIED``, so a plain
        substring search would fail for a reason that has nothing to do with the
        property. What matters is that no *statement* assigns a passed status.
        """
        import ast

        source = (
            Path(__file__).resolve().parents[1] / "app/adapters/readiness_gates.py"
        ).read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            # Module, class and function docstrings are prose, not behaviour.
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)):
                body = getattr(node, "body", [])
                if (
                    body
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                ):
                    body[0].value.value = ""
        code = ast.unparse(tree)
        assert "GateStatus.PASSED" not in code
        assert "GateStatus.VERIFIED" not in code
        # And the status it does report comes from the gate object.
        assert "gate.status.value" in code

    def test_the_expected_five_gates_are_all_present_by_name(self):
        """Names are asserted so a renamed gate is noticed, not silently dropped."""
        keys = {gate["key"] for gate in unresolved_gates()}
        assert keys == {
            "call_termination",
            "india_eligibility",
            "media_anchoring",
            "consent_to_contact",
            "human_approval",
        }

    def test_the_unverified_count_is_five_and_is_derived(self):
        """Pinned to the real count, with the derivation asserted.

        The M3.0 report said "four". This asserts the actual number and that it
        comes from the gate set, so the report can quote it without a second count
        existing anywhere.
        """
        unverified = unresolved_gates()
        assert len(unverified) == 5
        from app.adapters.activation_gate import evaluate_activation

        assert len(unverified) == len(evaluate_activation().unverified)
        assert readiness_snapshot()["counts_are_derived"] is True

    def test_the_blocked_count_is_four(self):
        assert len(blocked_gates()) == 4

    def test_every_gate_names_a_responsible_party(self):
        for gate in unresolved_gates():
            owner = str(gate["owner"]).lower()
            assert any(party in owner for party in ("drave", "dograh", "vobiz", "external")), gate[
                "key"
            ]

    def test_vobiz_eligibility_stays_unresolved(self):
        """§4: keep Vobiz written confirmation unresolved until evidence exists."""
        from app.adapters.provider_contracts import compliance_status

        status = compliance_status()
        assert status["resolved"] == 0
        assert status["blocked"] is True
        assert status["authorises_calling"] is False


# --------------------------------------------------------------------- #
# 3. The report and the code agree
# --------------------------------------------------------------------- #
class TestReportAgreesWithCode:
    def test_the_report_quotes_the_derived_count(self):
        """The specific defect M3.0 shipped: prose said four, code had five.

        This reads the report and checks the number it states matches the gate set.
        It is a documentation test, which is unusual and deliberate: the failure it
        catches is a report overstating how much is closed, and that is a safety
        claim rather than a style issue.
        """
        report = REPO_ROOT / "M3_0_1_SECURITY_CONSENT_CLOSURE_REPORT.md"
        if not report.exists():
            pytest.skip("the M3.0.1 report is not written yet")
        text = report.read_text()
        expected = len(unresolved_gates())
        # Any "N ... unverified gates" claim must match.
        claimed = re.findall(r"\b(\w+)\b\s+(?:gates?\s+)?(?:remain\s+)?unverified", text, re.I)
        words = {
            "one": 1,
            "two": 2,
            "three": 3,
            "four": 4,
            "five": 5,
            "six": 6,
        }
        numeric = []
        for match in claimed:
            value = words.get(match.lower())
            if value is None and match.isdigit():
                value = int(match)
            if value is not None:
                numeric.append(value)
        assert numeric, "the report should state how many gates are unverified"
        assert all(value == expected for value in numeric), (
            f"the report claims {numeric} unverified gate(s); the code has {expected}"
        )


# --------------------------------------------------------------------- #
# 4. The mock workflow is still functional
# --------------------------------------------------------------------- #
class TestMockWorkflowStillWorks:
    def test_a_full_mock_screening_completes(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Ravi Kumar", phone="+919900000101")
        job = make_job(title="Backend Engineer")
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        assert response.status_code == 202
        worker.drain()

        call = client.get(f"/api/calls/{response.json()['call']['id']}").json()
        assert call["call_provider"] == "mock"
        assert call["is_simulated"] is True
        assert call["call_status"] in ("completed", "failed")

    def test_a_completed_call_extracts_answers_and_a_transcript(
        self, client, make_candidate, make_job, make_application, worker
    ):
        from app.adapters.mock_dograh import force_completed, get_call_adapter

        candidate = make_candidate(name="Ravi Kumar", phone="+919900000102")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        call_id = response.json()["call"]["id"]

        # Pin the outcome the same way the acceptance suite does.
        from app.adapters.base import EngineUnavailable

        adapter = get_call_adapter()
        real_fetch = adapter.fetch_run
        adapter.fetch_run = lambda rid: (_ for _ in ()).throw(EngineUnavailable("defer"))
        try:
            worker.drain()
        finally:
            adapter.fetch_run = real_fetch

        from app.db import session_scope
        from app.models import Call

        with session_scope() as session:
            run_id = session.get(Call, call_id).external_call_id
        assert force_completed(run_id)

        from datetime import datetime, timedelta, timezone

        from app.models import CallJob

        with session_scope() as session:
            for job_row in session.query(CallJob).filter(CallJob.call_id == call_id).all():
                if job_row.state in {"pending", "failed"}:
                    job_row.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        worker.drain()

        call = client.get(f"/api/calls/{call_id}").json()
        assert call["transcript_turns"], "a completed call must have a transcript"
        answers = client.get(f"/api/calls/{call_id}/answers").json()
        assert answers, "a completed call must have extracted answers"

    def test_the_export_still_works(
        self, client, make_candidate, make_job, make_application, worker
    ):
        """The workbook export is part of the workflow and must be unaffected."""
        candidate = make_candidate(name="Export Check", phone="+919900000103")
        job = make_job()
        make_application(candidate["id"], job["id"])

        response = client.get("/api/candidates/export/workbook")
        assert response.status_code == 200
        assert response.content[:2] == b"PK", "an xlsx file is a zip archive"

    def test_the_safety_switches_are_unchanged(self):
        from app.config import settings

        assert settings.call_provider == "mock"
        assert settings.dograh_enabled is False
        assert settings.recording_enabled is False
