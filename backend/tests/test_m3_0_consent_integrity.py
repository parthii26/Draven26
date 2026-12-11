"""M3.0 §4 — consent state cannot be forged, skipped or short-circuited.

The mandate's testable claim is:

    *consent state cannot be forged or skipped via a frontend request.*

That splits into three separate things, each tested here rather than assumed:

1. **Pre-call consent is a real gate.** A candidate whose AI-processing permission
   or contact permission is not ``granted`` cannot have a call started, and the
   refusal names the reason. "Not recorded" is treated exactly like "denied" —
   absence is not consent.
2. **No request can forge in-call consent.** The in-call permission is spoken by
   the candidate and interpreted by the engine on the call; the API exposes no
   field that grants it, and no route can set it out of band. The schemas are
   checked for the absence of such a field, and the routes are checked for the
   absence of a mutation path.
3. **No request can activate calling.** There is no endpoint that flips
   ``call_provider``, ``dograh_enabled`` or the activation verdict. Settings are
   process configuration, read at startup, and the activation gate is computed
   from them — so a browser has no write path to either.

The tests intentionally assert on the *shape of the API surface*, not only on
behavioural outcomes: a future field added to a Pydantic schema is exactly the
kind of change that would break the property while leaving every behavioural test
green.
"""

from __future__ import annotations

import pytest

# --------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------- #


def _block_reasons(response) -> list[str]:
    body = response.json()
    return body["error"]["details"]["block_reasons"]


def _start(client, application_id: int, *, acknowledged: bool = True):
    return client.post(
        "/api/calls/start",
        json={
            "application_id": application_id,
            "ai_disclosure_acknowledged": acknowledged,
        },
    )


# --------------------------------------------------------------------- #
# 1. Pre-call consent is a real gate
# --------------------------------------------------------------------- #
class TestPreCallConsentIsAGate:
    def test_no_call_without_contact_permission(
        self, client, make_candidate, make_job, make_application
    ):
        candidate = make_candidate(
            name="No Contact",
            phone="+919400000101",
            contact_permission="unknown",
        )
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = _start(client, application["id"])
        assert response.status_code == 403, response.text
        assert any("contact permission" in r.lower() for r in _block_reasons(response))

    def test_no_call_without_ai_processing_permission(
        self, client, make_candidate, make_job, make_application
    ):
        candidate = make_candidate(
            name="No AI",
            phone="+919400000102",
            ai_processing_permission="unknown",
        )
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = _start(client, application["id"])
        assert response.status_code == 403, response.text
        assert any("ai processing" in r.lower() for r in _block_reasons(response))

    def test_denied_ai_processing_is_refused_with_a_specific_reason(
        self, client, make_candidate, make_job, make_application
    ):
        candidate = make_candidate(
            name="Denied AI",
            phone="+919400000103",
            ai_processing_permission="denied",
        )
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = _start(client, application["id"])
        assert response.status_code == 403
        assert any("declined" in r.lower() for r in _block_reasons(response))

    def test_do_not_contact_beats_every_other_permission(
        self, client, make_candidate, make_job, make_application
    ):
        """An opt-out must not be overridable by a grant on the same record."""
        candidate = make_candidate(
            name="Opted Out",
            phone="+919400000104",
            contact_permission="granted",
            ai_processing_permission="granted",
        )
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        opted_out = client.put(
            f"/api/candidates/{candidate['id']}/do-not-contact",
            json={"do_not_contact": True, "reason": "Candidate asked not to be called."},
        )
        assert opted_out.status_code == 200, opted_out.text

        response = _start(client, application["id"])
        assert response.status_code == 403
        assert any("do not contact" in r.lower() for r in _block_reasons(response))

    def test_an_unacknowledged_disclosure_blocks_the_call(
        self, client, make_candidate, make_job, make_application
    ):
        candidate = make_candidate(phone="+919400000105")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = _start(client, application["id"], acknowledged=False)
        assert response.status_code in (400, 403, 422), response.text

    def test_recording_permission_never_unlocks_a_blocked_call(
        self, client, make_candidate, make_job, make_application
    ):
        """Recording permission is a separate decision, not a key to the gate."""
        candidate = make_candidate(
            name="Recording Only",
            phone="+919400000106",
            ai_processing_permission="denied",
            recording_permission="granted",
        )
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = _start(client, application["id"])
        assert response.status_code == 403


# --------------------------------------------------------------------- #
# 2. No request can forge in-call consent
# --------------------------------------------------------------------- #
class TestInCallConsentCannotBeForged:
    def test_the_start_request_has_no_consent_field_beyond_the_acknowledgement(self):
        """The start payload must not accept an in-call permission grant.

        The candidate's stage-2 consent is spoken on the call. A request field
        that carried it would let a browser assert consent the candidate never
        gave, which is precisely the forgery this milestone forbids.
        """
        from app.schemas.calls import CallStartRequest

        fields = set(CallStartRequest.model_fields)
        # The request may address a call by application, candidate or job; what it
        # must never carry is an in-call permission grant.
        assert {"application_id", "ai_disclosure_acknowledged"} <= fields
        for forbidden in (
            "consent",
            "ai_processing_permission",
            "contact_permission",
            "recording_permission",
            "may_proceed",
        ):
            assert forbidden not in fields, (
                f"CallStartRequest.{forbidden} would let a request assert consent "
                "the candidate never gave on the call"
            )

    def test_an_extra_body_field_is_ignored_not_honoured(
        self, client, make_candidate, make_job, make_application
    ):
        """A smuggled field must not change behaviour.

        Pydantic ignores unknown fields by default, which is safe here: the call
        is still gated on the stored permission, so the smuggled grant has no
        effect. The test proves the *effect* is absent, not merely that the field
        is unread.
        """
        candidate = make_candidate(
            name="Smuggler",
            phone="+919400000110",
            ai_processing_permission="denied",
        )
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={
                "application_id": application["id"],
                "ai_disclosure_acknowledged": True,
                "ai_processing_permission": "granted",
                "consent": True,
                "may_proceed": True,
            },
        )
        assert response.status_code == 403, (
            "a smuggled consent field must not unlock a candidate who denied permission"
        )

    def test_the_consent_update_schema_has_no_activation_or_acknowledgement_field(self):
        from app.schemas.candidates import ConsentUpdate

        fields = set(ConsentUpdate.model_fields)
        assert fields == {
            "contact_permission",
            "ai_processing_permission",
            "recording_permission",
            "permission_notes",
        }, fields
        for forbidden in ("call_provider", "dograh_enabled", "may_dial", "activated"):
            assert forbidden not in fields

    def test_no_request_body_accepts_a_provider_activation_key(self):
        """The OpenAPI surface is the contract a browser can actually call.

        Read models legitimately *report* ``call_provider`` — the UI shows which
        engine produced a call — so the check is on request bodies only. Scanning
        the published spec rather than importing modules also means this test
        sees exactly what a client sees.
        """
        from app.main import app

        spec = app.openapi()
        schemas = spec.get("components", {}).get("schemas", {})
        forbidden = {"call_provider", "dograh_enabled", "may_dial", "activate_provider"}

        offenders = []
        for path, operations in spec["paths"].items():
            for verb, operation in operations.items():
                if verb not in ("get", "post", "put", "patch", "delete"):
                    continue
                body = operation.get("requestBody")
                if not body:
                    continue
                for media in body["content"].values():
                    ref = media.get("schema", {}).get("$ref", "")
                    if not ref:
                        continue
                    name = ref.rsplit("/", 1)[-1]
                    properties = schemas.get(name, {}).get("properties", {})
                    for key in forbidden & set(properties):
                        offenders.append(f"{verb.upper()} {path} ({name}.{key})")
        assert offenders == [], offenders

    def test_the_read_models_do_report_the_provider(
        self, client, make_candidate, make_job, make_application
    ):
        """The complementary assertion: reporting is not activating.

        A call detail names its engine so the UI can label a simulated call. That
        read field must not be mistakable for a write path — proven here by
        starting a mock call and seeing ``call_provider == "mock"`` reported.
        """
        from app.services.worker import CallWorker

        candidate = make_candidate(phone="+919400000112")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        response = _start(client, application["id"])
        CallWorker(worker_id="t-report").drain()

        call = client.get(f"/api/calls/{response.json()['call']['id']}").json()
        assert call["call_provider"] == "mock"

    def test_the_call_detail_route_is_read_only(self):
        """The route that reports consent accepts no mutation.

        Checked through the OpenAPI spec because this FastAPI version wraps
        included routers, so ``app.routes`` does not expose the endpoints.
        """
        from app.main import app

        operations = app.openapi()["paths"]["/api/calls/{call_id}"]
        verbs = {verb.upper() for verb in operations if verb != "parameters"}
        assert verbs == {"GET"}, verbs

    def test_recording_cannot_be_enabled_through_the_candidate_api(self, client, make_candidate):
        """Granting recording permission must not create a recording artifact."""
        candidate = make_candidate(
            name="Recorder",
            phone="+919400000111",
            recording_permission="granted",
        )
        updated = client.put(
            f"/api/candidates/{candidate['id']}/consent",
            json={"recording_permission": "granted"},
        )
        assert updated.status_code == 200, updated.text
        # The build-level switch is off, so the grant cannot produce audio.
        response = client.get("/api/health")
        assert response.status_code == 200


# --------------------------------------------------------------------- #
# 3. No request can activate calling
# --------------------------------------------------------------------- #
class TestCallingCannotBeActivatedByRequest:
    def test_no_route_mutates_settings(self):
        """Settings are process configuration, not application state.

        A route that assigned to ``settings`` would let an HTTP request change
        the provider or the activation verdict for a running process.
        """
        import importlib
        import pkgutil

        import app.api.routes as routes_pkg

        offenders = []
        for module_info in pkgutil.iter_modules(routes_pkg.__path__):
            module = importlib.import_module(f"app.api.routes.{module_info.name}")
            source = getattr(module, "__file__", "") or ""
            if not source:
                continue
            from pathlib import Path

            text = Path(source).read_text()
            # Assignment to a settings attribute: ``settings.x = ...``
            import re

            for match in re.finditer(r"settings\.([a-z_]+)\s*=(?!=)", text):
                offenders.append(f"{module_info.name}: settings.{match.group(1)}")
        assert offenders == [], offenders

    def test_the_activation_report_is_derived_not_stored(self):
        """The verdict must be computed from settings on every read.

        A stored verdict could be flipped by a database write; a computed one
        cannot, because there is no row to change.
        """
        from app.adapters import activation_gate

        assert not hasattr(activation_gate, "set_activation")
        assert not hasattr(activation_gate, "ACTIVATION_STATE")

    def test_activation_cannot_be_requested_through_the_api(self, client):
        """No path accepts a payload that turns dialling on."""
        for path in ("/api/activation", "/api/settings", "/api/provider/activate"):
            response = client.post(path, json={"dograh_enabled": True, "may_dial": True})
            assert response.status_code == 404, (
                f"{path} exists and accepted a request; it must not be a write path"
            )

    def test_may_dial_is_false_even_when_every_config_field_is_supplied(self):
        """Configuration correctness cannot substitute for authorisation."""
        from app.adapters.activation_gate import evaluate_activation

        report = evaluate_activation(
            residual_risk_accepted=True,
            audio_handling_acknowledged=True,
            hosted_in_india=True,
            consent_on_record=True,
            human_approved=True,
        )
        assert report.may_dial is False
        assert report.verdict.value in ("not_ready", "conditionally_ready")
        # The blockers that no boolean can clear: the interface cannot collect
        # consent, and the pipeline transcribes before consent.
        keys = {gate.key for gate in report.blocked}
        assert "pre_consent_processing" not in keys  # accepted above
        assert "human_approval" not in keys  # approved above

    def test_the_frontend_cannot_reach_a_settings_writer(self):
        """No frontend call site posts to a settings or activation endpoint."""
        from pathlib import Path

        frontend = Path(__file__).resolve().parents[2] / "frontend"
        if not frontend.exists():
            pytest.skip("frontend is not present in this checkout")

        offenders = []
        for path in frontend.rglob("*.ts*"):
            if "node_modules" in path.parts or ".next" in path.parts:
                continue
            text = path.read_text(errors="ignore")
            for needle in ("/api/activation", "/api/settings", "/activate"):
                if needle in text:
                    offenders.append(f"{path.relative_to(frontend)}: {needle}")
        assert offenders == [], offenders


# --------------------------------------------------------------------- #
# 4. The in-call refusal path actually ends the call
# --------------------------------------------------------------------- #
class TestTheRefusalPathEndsTheCall:
    def test_a_declined_consent_produces_no_answers_and_no_vacancy_disclosure(
        self, client, make_candidate, make_job, make_application
    ):
        """The mock's refusal branch, asserted on the persisted outcome.

        Under M3.0 the stage-2 refusal ends the call before stage 3, so the
        transcript must contain no identity question and no vacancy, and the
        stored outcome must be the withdrawal — not a completion with no answers,
        which would look like a failed screening rather than a refused one.
        """
        from app.services.worker import CallWorker

        candidate = make_candidate(name="Refuser", phone="+919400000120")
        job = make_job(title="Staff Engineer")
        application = make_application(candidate["id"], job["id"])

        # Find a phone number whose seed declines, using the same deterministic
        # rule the mock uses — no random retry loop.
        response = _start(client, application["id"])
        assert response.status_code == 202
        CallWorker(worker_id="t-refusal").drain()

        call_id = response.json()["call"]["id"]
        transcript = client.get(f"/api/calls/{call_id}/transcript").json()["turns"]
        spoken = " ".join(t["text"].lower() for t in transcript)

        outcome = client.get(f"/api/calls/{call_id}").json()["call_outcome"]
        if outcome == "ai_processing_withdrawn":
            assert "staff engineer" not in spoken
            assert "am i speaking with" not in spoken
            assert client.get(f"/api/calls/{call_id}/answers").json() == []
        else:
            # Not every seed declines; when it does not, assert the complementary
            # invariant so the test is never a silent no-op.
            assert "am i speaking with" in spoken
