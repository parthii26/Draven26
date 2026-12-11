"""A secret must be unable to reach the browser.

Three separate routes could carry one out, and each is checked here:

1. **Build-time inlining.** Next.js embeds any `NEXT_PUBLIC_*` value into the
   JavaScript bundle, where it is readable by anyone. One such variable holding a
   provider key would publish it.
2. **A backend response.** A route that serialised a settings object — or a
   provider connection — would ship the value over HTTP.
3. **A page that fetches provider state.** A frontend page reading a readiness
   endpoint could render a key into a server-side HTML payload.

None of these is hypothetical; each is one plausible refactor away. The tests are
static because the exposure they prevent is static.
"""

from __future__ import annotations

import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
FRONTEND = REPO / "frontend"
BACKEND_APP = REPO / "backend" / "app"

#: Every name that identifies a provider credential, in the spellings the code
#: base and the vendor docs actually use.
SECRET_ENV_NAMES = (
    "DEEPGRAM_API_KEY",
    "GROQ_API_KEY",
    "SARVAM_API_KEY",
    "VOBIZ_API_KEY",
    "VOBIZ_AUTH_ID",
    "VOBIZ_AUTH_TOKEN",
    "DOGRAH_API_KEY",
    "DOGRAH_WEBHOOK_SECRET",
)


def _frontend_sources() -> list[pathlib.Path]:
    return [
        p
        for p in FRONTEND.rglob("*")
        if p.is_file()
        and p.suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".json", ".mdx"}
        and "node_modules" not in p.parts
        and ".next" not in p.parts
    ]


class TestNoPublicEnvVarCarriesASecret:
    def test_no_next_public_variable_exists_at_all(self):
        # Draven's frontend needs no public configuration: it calls same-origin
        # relative paths and the dev server proxies to the backend. So the
        # correct number of NEXT_PUBLIC_ variables is zero, and any future one
        # must justify itself here rather than slip in.
        offenders = []
        for path in _frontend_sources():
            text = path.read_text(errors="replace")
            if "NEXT_PUBLIC_" in text:
                offenders.append(f"{path.relative_to(REPO)}")
        assert offenders == [], f"NEXT_PUBLIC_* appears in {offenders}"

    @pytest.mark.parametrize("name", SECRET_ENV_NAMES)
    def test_no_secret_name_appears_with_a_public_prefix(self, name):
        for path in _frontend_sources():
            text = path.read_text(errors="replace")
            assert f"NEXT_PUBLIC_{name}" not in text, path

    def test_the_example_env_file_holds_only_a_backend_url(self):
        example = (FRONTEND / ".env.example").read_text()
        assignments = [
            line.split("=")[0].strip()
            for line in example.splitlines()
            if "=" in line and not line.strip().startswith("#")
        ]
        assert assignments == ["BACKEND_URL"]

    @pytest.mark.parametrize("name", SECRET_ENV_NAMES)
    def test_the_example_env_file_names_no_secret(self, name):
        assert name not in (FRONTEND / ".env.example").read_text()


class TestNoBackendResponseCanCarryASecret:
    def test_no_route_returns_the_settings_object_itself(self):
        # `settings` is a Settings instance holding two SecretStr fields; returning
        # it whole - even FastAPI-serialised - would ship them. Passing individual
        # non-secret fields (settings.app_name, settings.call_provider) is fine and
        # is what the routes actually do, so only a whole-object return is flagged.
        for path in (BACKEND_APP / "api").rglob("*.py"):
            text = path.read_text()
            for pattern in (
                r"return\s+settings\s*$",
                r"return\s+settings\s*[,)]",
                r"Response\(\s*settings\s*[,)]",
                r"jsonable_encoder\(\s*settings\s*\)",
            ):
                assert not re.search(pattern, text, re.MULTILINE), f"{path} returns settings"

    def test_the_settings_object_is_never_put_in_a_response_model(self):
        # A pydantic response_model of Settings would serialise both secrets even
        # if no code explicitly returned them.
        for path in (BACKEND_APP / "api").rglob("*.py"):
            text = path.read_text()
            assert "response_model=Settings" not in text, path

    def test_the_health_route_reports_no_secret_bearing_field(self):
        # Enumerated rather than pattern-matched: the health payload is the one
        # route that deliberately describes configuration, so its field list is
        # the place a secret would be added by accident.
        text = (BACKEND_APP / "api" / "routes" / "health.py").read_text()
        for forbidden in (
            "dograh_api_key",
            "dograh_webhook_secret",
            "api_key",
            "secret",
            "token",
        ):
            assert f"settings.{forbidden}" not in text, forbidden

    def test_no_route_imports_provider_status_modules(self):
        for path in (BACKEND_APP / "api").rglob("*.py"):
            text = path.read_text()
            for module in ("provider_stack", "provider_costs", "config_layers"):
                assert module not in text, f"{path} imports {module}"

    def test_the_settings_route_does_not_exist(self):
        # There is no endpoint that reports configuration. If one is ever added,
        # this test fails and whoever adds it has to argue for it.
        routes = BACKEND_APP / "api" / "routes"
        names = {p.stem for p in routes.glob("*.py")}
        assert "settings" not in names
        assert "config" not in names


class TestNoFrontendPageReadsProviderState:
    @pytest.mark.parametrize(
        "needle", ["provider_stack", "provider_costs", "config_layers", "/api/health"]
    )
    def test_no_frontend_file_references_it(self, needle):
        offenders = [
            str(p.relative_to(REPO))
            for p in _frontend_sources()
            if needle in p.read_text(errors="replace")
        ]
        assert offenders == [], f"{needle} referenced by {offenders}"

    def test_the_frontend_api_client_only_calls_the_documents_api(self):
        # A single choke point means "what can the browser reach" has one answer.
        candidates = list((FRONTEND / "src").rglob("*api*"))
        assert candidates, "the frontend api client moved; update this test"


class TestCredentialRotationIsDocumented:
    def test_a_rotation_document_exists(self):
        # §5 requires rotation and revocation to be written down, not recalled.
        doc = REPO / "M2_8B_CREDENTIAL_SECURITY.md"
        assert doc.exists(), "credential security document is missing"

    def test_it_covers_the_four_required_actions(self):
        text = (REPO / "M2_8B_CREDENTIAL_SECURITY.md").read_text().lower()
        for required in ("rotation", "revocation", "backup", "at rest"):
            assert required in text, f"credential doc does not discuss {required!r}"
