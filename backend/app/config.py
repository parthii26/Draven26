"""Application configuration.

Settings are read from environment variables and/or a local ``.env`` file
(never committed). Defaults are tuned for single-user local development.

All filesystem paths are resolved relative to the ``backend/`` directory so the
application behaves identically regardless of the shell's working directory.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, List, Optional

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.utils.redaction import secret_value

# backend/app/config.py -> backend/
BACKEND_DIR: Path = Path(__file__).resolve().parent.parent

#: Every call-engine name ``CALL_PROVIDER`` may take.
#:
#: Adding a name here does **not** activate it: the adapter factory and
#: ``Settings.dograh_is_activated`` decide separately, and ``dograh`` additionally
#: requires ``DOGRAH_ENABLED=true`` plus complete configuration. The allow-list
#: exists so an unknown or misspelled provider is refused at startup rather than
#: silently falling back to the simulator.
#:
#: ``vobiz`` is the M3.1 real path: Draven owns the telephony leg (Vobiz) and the
#: pre-consent consent gate, then hands the call to Dograh for the conversation.
#: It is *stricter* than ``dograh``: it additionally requires a public callback
#: base URL, because the consent gate is driven by Vobiz webhooks. Like every other
#: real provider it is refused unless explicitly enabled and fully configured.
ALLOWED_CALL_PROVIDERS: frozenset[str] = frozenset({"mock", "dograh", "vobiz"})

#: The frozen M3.1 provider choices. Recorded in code so a report, the settings
#: endpoint and a runtime check all cite one value rather than three that drift.
#: Changing any of these is a product decision, not a configuration choice.
FROZEN_STT_MODEL = "nova-3-general"
FROZEN_STT_LANGUAGE = "en-IN"
FROZEN_LLM_MODEL = "openai/gpt-oss-120b"
FROZEN_LLM_TEMPERATURE = 0.1
FROZEN_TTS_MODEL = "bulbul:v4-flash"
FROZEN_TTS_VOICE = "simran_en_conversation"
FROZEN_TTS_LANGUAGE = "en-IN"

#: Shape check for the workflow Agent UUID. Deliberately not digits-only: the
#: trigger UUID is an opaque identifier and an integer format would reject it.
_UUID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


class Settings(BaseSettings):
    """Runtime settings for the Draven backend."""

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---------- Application ----------
    app_name: str = "Draven"
    app_env: str = "development"
    log_level: str = "INFO"

    # M1 known limitation: no authentication. Documented, not presented as secure.
    auth_enabled: bool = False

    # ---------- Database ----------
    database_url: str = "sqlite:///./data/draven.db"
    sql_echo: bool = False

    # ---------- CORS ----------
    #: ``NoDecode`` for the same reason as ``transcript_allowed_hosts`` below:
    #: ``pydantic-settings`` JSON-decodes list fields before validators run, so the
    #: comma-separated value this project's own ``.env.example`` documents
    #: (``http://localhost:3000,http://127.0.0.1:3000``) raised ``SettingsError`` at
    #: import time. That made a clean checkout fail to start when the example file
    #: was copied verbatim — the one configuration everyone follows.
    cors_origins: Annotated[List[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )

    # ---------- Storage ----------
    storage_root: str = "./storage"
    export_root: str = "./exports"

    # ---------- Call engine ----------
    #: Which call engine to use. Only ``mock`` is permitted in M2. A real engine
    #: is a later, separately-approved milestone.
    call_provider: str = "mock"
    mock_call_step_delay_seconds: float = 0.0
    mock_turns_per_question: int = 2

    # ---------- Asynchronous call execution (M2) ----------
    #: Run the durable worker in-process. Disable for tests that drive the
    #: queue manually, or when a dedicated worker process is introduced.
    call_worker_enabled: bool = True
    #: How often the worker polls for claimable jobs.
    call_worker_poll_seconds: float = 1.0
    #: How many times a dial job is retried before it is dead-lettered.
    call_job_max_attempts: int = 3
    #: A claim older than this is considered abandoned by a crashed worker and
    #: is eligible to be reclaimed.
    call_job_stale_claim_seconds: int = 120
    #: An active call older than this with no terminal event is failed by the
    #: reconciler. Must exceed the longest plausible screening call.
    call_stall_timeout_seconds: int = 900

    #: Simulated duration of a mock conversation. The mock runs the whole
    #: transcript in one step, so a short pause makes the async lifecycle
    #: observable (queued -> initiating -> ringing -> answered -> in_progress)
    #: without making tests slow.
    mock_call_segment_seconds: float = 0.0

    # ---------- Provider boundary (M2.4+; NOT ACTIVE) ----------
    #: Base URL of a Dograh instance. Used only to build the fixed endpoint the
    #: reconciler would call. No request is ever made in M2 — the mock provider
    #: resolves everything locally. Never taken from a webhook body.
    dograh_base_url: str = ""
    #: Shared secret a future Dograh webhook must present. Empty disables the
    #: receiver's authentication check, which is only safe because the receiver
    #: never trusts payload content (see the webhook module).
    #:
    #: ``SecretStr`` so that ``repr(settings)``, ``str(settings)`` and
    #: ``model_dump()`` render ``**********`` instead of the value. Before this
    #: change a stray ``print(settings)`` in a debug session wrote the secret to
    #: stdout, and this project's own test suite constructs ``Settings()``
    #: frequently. Read the value with ``.get_secret_value()`` at the single
    #: point of use; nothing else should unwrap it.
    dograh_webhook_secret: SecretStr = SecretStr("")
    #: API key for the authenticated provider pull. Deliberately unset.
    #: ``SecretStr`` for the same reason as the webhook secret.
    dograh_api_key: SecretStr = SecretStr("")

    # ---- Dograh activation (M2.6) ------------------------------------
    #: Master switch. **False by default.** Setting ``CALL_PROVIDER=dograh`` is
    #: not sufficient: without this flag the provider is refused rather than
    #: attempted, so a typo or an inherited environment variable can never start
    #: dialling real numbers.
    dograh_enabled: bool = False
    #: The workflow's **Agent UUID**, used to build the trigger URL. This is not
    #: the API Trigger node's ``trigger_path``; the two routes are different.
    dograh_workflow_uuid: str = ""
    #: The integer workflow id used in the run-details route. The trigger
    #: response does not carry it, so it must be configured — it is never
    #: inferred from a payload.
    dograh_workflow_id: str = ""
    #: Telephony configuration id for the outbound call. Optional: Dograh falls
    #: back to the organisation default, which silently changes the caller ID, so
    #: it is better to set it.
    dograh_telephony_configuration_id: Optional[int] = None
    #: Caller-ID number id within that configuration. Optional for the same reason.
    dograh_from_phone_number_id: Optional[int] = None
    #: Per-request timeout for the provider API, in seconds.
    dograh_timeout_seconds: float = 15.0
    #: Attempts for a *transient* provider failure. Security and validation
    #: failures are never retried.
    dograh_max_attempts: int = 3

    # ---- Transcript retrieval (M2.5.1, wired) ------------------------
    #: Exact hostnames a provider-supplied transcript URL may point at.
    #:
    #: Comparison is exact and case-insensitive: suffix matching is deliberately
    #: not used, because ``allowed.example.com.attacker.test`` ends with a
    #: permitted host and would pass a naive ``endswith`` check. Wildcards are
    #: not supported and an entry containing ``*`` is dropped at validation time.
    #:
    #: The default is the RFC 2606 reserved host ``files.example.invalid``, which
    #: can never resolve. That makes the mock workflow exercisable end to end
    #: without opening the door to any real destination: a live deployment must
    #: set this explicitly to its own storage hostname.
    #:
    #: ``NoDecode`` is what makes a comma-separated environment value work.
    #: ``pydantic-settings`` JSON-decodes any list field *before* validators run,
    #: so ``TRANSCRIPT_ALLOWED_HOSTS=a.test,b.test`` would fail to parse. With
    #: ``NoDecode`` the raw string reaches the validator below, which splits and
    #: sanitises it. ``cors_origins`` above had the same defect and was fixed with
    #: the same annotation.
    transcript_allowed_hosts: Annotated[List[str], NoDecode] = Field(
        default_factory=lambda: ["files.example.invalid"]
    )
    #: Whether the reconciler should retrieve a transcript over HTTP when the
    #: canonical run result carries ``transcript_url``. Off by default because the
    #: mock resolves documents in-process; on, the request goes through the full
    #: SSRF guard. Turning this on with an empty allow-list retrieves nothing.
    transcript_fetch_enabled: bool = False
    #: Base URL the *fixture* transcript server listens on, used only by tests and
    #: by a local mock run. Never derived from a webhook body.
    mock_transcript_base_url: str = ""

    # ---------- Remote-media / recording boundary (M2.4+) ----------
    #: Master switch for accepting *provider-supplied* recordings. M2 is
    #: record-disabled end to end, so this is False and the service refuses to
    #: fetch an artifact even if a provider offers one.
    recording_enabled: bool = False
    #: Whether the configured provider can suppress recording at source. M2 has
    #: no verified answer for this, so it is recorded as unverified and surfaced
    #: to the UI. Live activation must stay blocked until both layers are proven.
    provider_recording_suppression_verified: bool = False

    # ---- Provider-side recording controls (M2.7) ---------------------
    #: Mirrors Dograh's own ``ENABLE_CALL_RECORDING_UPLOAD``. Set this on the
    #: **Dograh** deployment, not here — it is recorded in Draven only so the
    #: activation gate and the health endpoint can report what the operator
    #: claims. Draven cannot read Dograh's environment.
    dograh_recording_upload_disabled: bool = False
    #: Whether carrier-side recording has been confirmed off at Vobiz (no trunk
    #: or integration with Call Recording enabled, no ``<Record>`` verb).
    #: Confirmed by inspection of the account, which Draven cannot do.
    carrier_recording_disabled: bool = False
    #: Acknowledges a limitation that cannot be configured away: with Dograh
    #: v1.53.0 the audio buffer processor is in the pipeline regardless of the
    #: upload flag, so call audio is held in process memory for the duration of
    #: the call. Setting this does not change the behaviour; it records that the
    #: operator has understood it.
    in_memory_audio_acknowledged: bool = False

    # ---------- Vobiz telephony + pre-consent gate (M3.1) ----------
    #: Public HTTPS origin Vobiz can reach, e.g. ``https://draven.example.com``.
    #: **Required** for the ``vobiz`` provider: every consent decision arrives as a
    #: webhook to this base, and ``answer_url`` in the outbound call must be
    #: reachable from Vobiz's cloud. Empty means the gate cannot be verified and the
    #: provider is refused.
    #:
    #: Deliberately *not* derived from the request ``Host`` header: a forged Host
    #: would let an attacker point the consent prompt at their own server.
    public_base_url: str = ""
    #: Vobiz API origin. Fixed in practice; overridable so a test double can run a
    #: local server without patching code.
    vobiz_api_base_url: str = "https://api.vobiz.ai"
    #: Account Auth ID (``MA_...``). Not a secret — it appears in the URL path — but
    #: kept out of responses and logs anyway, since it plus the token is the account.
    vobiz_auth_id: str = ""
    #: Account Auth Token. ``SecretStr`` so ``repr``/``model_dump`` render ``****``.
    #: The environment value is preferred; an encrypted-store value may override it.
    vobiz_auth_token: SecretStr = SecretStr("")
    #: The owned Indian caller ID, E.164 **without** ``+`` (Vobiz's documented
    #: format). Must be a number on this account; Vobiz rejects anything else with
    #: "From number not owned by account".
    vobiz_from_number: str = ""
    #: DTMF digit that grants AI-processing permission.
    consent_grant_digit: str = "1"
    #: DTMF digit that declines.
    consent_decline_digit: str = "2"
    #: How long the candidate has to press a key, in seconds. On expiry the call is
    #: terminated safely — no consent, no conversation.
    consent_gather_timeout_seconds: int = 10
    #: Shared secret Vobiz must present on every consent webhook. Vobiz cannot sign
    #: requests, so the secret is carried in the URL path; the endpoint is
    #: additionally restricted to the configured public origin. Empty disables the
    #: gate entirely (see ``vobiz_is_activated``).
    consent_webhook_secret: SecretStr = SecretStr("")
    #: The fixed, non-generative disclosure played **before** any audio may reach
    #: STT. Not generated by an LLM: the words a candidate is asked to consent to
    #: must be identical on every call and auditable. ``{app_name}`` is substituted.
    consent_prompt_text: str = (
        "Hello. This is {app_name}, an artificial intelligence recruitment "
        "assistant. This call is from an AI system, not a person. "
        "To allow the AI to process your answers for this recruitment "
        "conversation, press 1. To decline and end this call, press 2."
    )
    #: Spoken confirmation after a valid grant, before the handoff.
    consent_granted_message: str = (
        "Thank you. Your permission has been recorded. Connecting you to the "
        "assistant now."
    )
    #: Spoken message after a decline. Polite, and the call ends.
    consent_declined_message: str = (
        "Thank you for your time. No further processing will take place. Goodbye."
    )
    #: Spoken message on timeout or an unrecognised digit.
    consent_timeout_message: str = (
        "We did not receive a response. No processing will take place. Goodbye."
    )

    # ---- Provider credentials (M3.1) --------------------------------- #
    #: Deepgram (STT). Only used to seed a Dograh provider configuration; Draven
    #: itself never opens an STT socket. ``SecretStr`` throughout.
    deepgram_api_key: SecretStr = SecretStr("")
    #: Groq (LLM).
    groq_api_key: SecretStr = SecretStr("")
    #: Sarvam (TTS).
    sarvam_api_key: SecretStr = SecretStr("")

    # ---------- Uploads ----------
    max_upload_mb: int = 10

    # ------------------------------------------------------------------ #
    # Provider activation
    # ------------------------------------------------------------------ #
    @property
    def dograh_is_activated(self) -> bool:
        """True only when Dograh is the selected provider **and** fully configured.

        Four independent conditions, all required. Each one exists because the
        failure mode without it is a real call to a real number:

        1. ``CALL_PROVIDER=dograh`` — the operator asked for it.
        2. ``DOGRAH_ENABLED=true`` — a second, deliberate switch, so copying an
           env file from another machine cannot start dialling.
        3. A workflow UUID and an integer workflow id — without both, the trigger
           URL or the run-details URL cannot be built, and building one from a
           guessed value is worse than refusing.
        4. An HTTPS base URL and an API key — without them every request 401s,
           and a plaintext base URL would leak the key.

        This is a property, not a stored flag, so it cannot drift from the
        configuration it describes.
        """
        return not self.dograh_configuration_problems()

    # ---- Vobiz telephony + consent gate (M3.1) ----------------------- #
    def vobiz_configuration_problems(self) -> list[str]:
        """Everything missing for a **real** call through the consent gate.

        Returns an empty list only when a call could actually be placed and its
        consent verified. Every condition is present because omitting it produces a
        call to a real person that either cannot be consented or cannot be handed
        off — both worse than refusing to dial.

        Deliberately silent about whether the *account* is eligible to dial India.
        Draven cannot verify KYC, DLT or route; that remains an external gate, and
        claiming it here would be exactly the false assurance this project refuses.
        """
        problems: list[str] = []
        if (self.call_provider or "").strip().lower() != "vobiz":
            problems.append("CALL_PROVIDER is not 'vobiz'.")
            return problems

        base = (self.public_base_url or "").strip()
        if not base:
            problems.append(
                "PUBLIC_BASE_URL is empty. Vobiz fetches the consent prompt and posts "
                "the DTMF decision to it, so a call would connect to nothing."
            )
        elif not base.lower().startswith("https://"):
            problems.append(
                "PUBLIC_BASE_URL must be https://; DTMF digits and the call UUID "
                "would otherwise travel in plaintext."
            )

        if not (self.vobiz_auth_id or "").strip():
            problems.append("VOBIZ_AUTH_ID is empty.")
        if not secret_value(self.vobiz_auth_token).strip():
            problems.append("VOBIZ_AUTH_TOKEN is empty.")
        if not (self.vobiz_from_number or "").strip():
            problems.append("VOBIZ_FROM_NUMBER is empty; an outbound call needs a caller ID.")
        elif not self.vobiz_from_number.strip().isdigit():
            problems.append(
                "VOBIZ_FROM_NUMBER must be digits only, E.164 without '+', which is "
                "the format Vobiz documents for the 'from' field."
            )
        if not secret_value(self.consent_webhook_secret).strip():
            problems.append(
                "CONSENT_WEBHOOK_SECRET is empty; the consent gate would accept an "
                "unauthenticated DTMF decision, which anyone could forge."
            )
        if not self.dograh_enabled:
            problems.append(
                "DOGRAH_ENABLED is false; after consent is recorded there is nothing "
                "to hand the call to."
            )
        if not (self.dograh_base_url or "").strip():
            problems.append("DOGRAH_BASE_URL is empty; the post-consent handoff has no target.")
        for name, value in (
            ("DEEPGRAM_API_KEY", self.deepgram_api_key),
            ("GROQ_API_KEY", self.groq_api_key),
            ("SARVAM_API_KEY", self.sarvam_api_key),
        ):
            if not secret_value(value).strip():
                problems.append(f"{name} is empty; the conversation cannot run.")
        return problems

    @property
    def vobiz_is_activated(self) -> bool:
        """True only when a real, consented, handed-off call is possible.

        A property, not a stored flag, so it cannot drift from the configuration it
        describes. Independent of ``may_dial`` in the activation gate: this says the
        *wiring* is complete, not that dialling is authorised.
        """
        return not self.vobiz_configuration_problems()

    def dograh_configuration_problems(self) -> list[str]:
        """Everything missing or malformed for a Dograh call, in plain language.

        Returns an empty list when the provider is fully configured. Callers
        surface these to the operator instead of a bare "provider unavailable".
        """
        problems: list[str] = []
        if self.call_provider != "dograh":
            problems.append("CALL_PROVIDER is not 'dograh'.")
            return problems
        if not self.dograh_enabled:
            problems.append("DOGRAH_ENABLED is false; live provider is disabled.")

        base = (self.dograh_base_url or "").strip()
        if not base:
            problems.append("DOGRAH_BASE_URL is empty.")
        elif not base.lower().startswith("https://"):
            problems.append(
                "DOGRAH_BASE_URL must be an https:// URL; the API key would "
                "otherwise travel in plaintext."
            )

        if not secret_value(self.dograh_api_key).strip():
            problems.append("DOGRAH_API_KEY is empty.")

        uuid = (self.dograh_workflow_uuid or "").strip()
        if not uuid:
            problems.append("DOGRAH_WORKFLOW_UUID is empty.")
        elif not _UUID_PATTERN.match(uuid):
            problems.append("DOGRAH_WORKFLOW_UUID is not a valid UUID-shaped value.")

        wf_id = str(self.dograh_workflow_id or "").strip()
        if not wf_id:
            problems.append("DOGRAH_WORKFLOW_ID is empty.")
        elif not wf_id.isdigit():
            problems.append("DOGRAH_WORKFLOW_ID must be an integer.")

        return problems

    # ------------------------------------------------------------------ #
    # Validators
    # ------------------------------------------------------------------ #
    @field_validator("transcript_allowed_hosts", mode="before")
    @classmethod
    def _clean_allowed_hosts(cls, value: object) -> object:
        """Normalise the allow-list and refuse anything that is not a bare host.

        Wildcards are rejected outright rather than expanded: a settings value
        like ``*.example.com`` is almost always a mistake that silently widens
        the SSRF surface, and an entry with a scheme or a path would never match
        a hostname anyway.
        """
        if isinstance(value, str):
            value = value.split(",")
        if not isinstance(value, (list, tuple)):
            return []
        cleaned: list[str] = []
        for item in value:
            host = str(item).strip().lower().strip(".")
            if not host or "*" in host or "/" in host or ":" in host:
                continue
            cleaned.append(host)
        return cleaned

    @field_validator(
        "dograh_telephony_configuration_id",
        "dograh_from_phone_number_id",
        mode="before",
    )
    @classmethod
    def _empty_int_means_unset(cls, value: object) -> object:
        """Treat an empty or whitespace value as "not configured".

        ``.env.example`` ships these as ``""`` because the operator must choose
        whether to set them. Without this, copying the example file verbatim made
        the application fail to start with an int-parsing error — a trap that only
        appears on a fresh checkout.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Accept a comma-separated string, a JSON array, or a list.

        Three shapes, because all three reach this validator now that the field is
        ``NoDecode``: the documented comma-separated form, a JSON array from a
        deployment tool that emits one, and a real list from a code caller.
        """
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("[") and text.endswith("]"):
                # A JSON array arrives as one string under NoDecode. Parsing it
                # here keeps the previous behaviour working rather than turning it
                # into a single origin containing brackets.
                import json

                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = None
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in text.split(",") if item.strip()]
        return value

    @field_validator("call_provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        """Allow only a known engine name.

        M2 ships a simulated call engine only. A positive allow-list replaces
        the M1 check so unknown values are still refused at startup, while the
        placeholder for the next milestone is already named.
        """
        normalised = value.strip().lower()
        if normalised not in ALLOWED_CALL_PROVIDERS:
            raise ValueError(
                f"CALL_PROVIDER={value!r} is not permitted. Allowed values: "
                f"{sorted(ALLOWED_CALL_PROVIDERS)}. 'dograh' additionally "
                "requires DOGRAH_ENABLED=true; it never activates implicitly."
            )
        return normalised

    @field_validator("call_job_max_attempts")
    @classmethod
    def _sane_attempts(cls, value: int) -> int:
        if value < 1:
            raise ValueError("CALL_JOB_MAX_ATTEMPTS must be at least 1.")
        return value

    @field_validator("call_worker_poll_seconds")
    @classmethod
    def _sane_poll(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("CALL_WORKER_POLL_SECONDS must be positive.")
        return value

    # ------------------------------------------------------------------ #
    # Resolved paths
    # ------------------------------------------------------------------ #
    def _resolve(self, raw: str) -> Path:
        path = Path(raw)
        if not path.is_absolute():
            # Strip a leading "./" so joins stay predictable.
            path = BACKEND_DIR / str(raw).replace("./", "", 1)
        return path

    @property
    def database_path(self) -> Path | None:
        """Filesystem path of the SQLite database, or None for non-SQLite URLs."""
        if not self.database_url.startswith("sqlite"):
            return None
        # sqlite:///./data/draven.db  ->  ./data/draven.db
        raw = self.database_url.split("sqlite:///", 1)[-1]
        if raw in ("", ":memory:"):
            return None
        return self._resolve(raw)

    @property
    def storage_path(self) -> Path:
        return self._resolve(self.storage_root)

    @property
    def export_path(self) -> Path:
        return self._resolve(self.export_root)

    def ensure_directories(self) -> None:
        """Create runtime directories. Safe to call repeatedly."""
        db_path = self.database_path
        if db_path is not None:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self.storage_path.mkdir(parents=True, exist_ok=True)
        self.export_path.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings accessor."""
    return Settings()


settings = get_settings()
