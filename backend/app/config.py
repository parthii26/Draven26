"""Application configuration.

Settings are read from environment variables and/or a local ``.env`` file
(never committed). Defaults are tuned for single-user local development.

All filesystem paths are resolved relative to the ``backend/`` directory so the
application behaves identically regardless of the shell's working directory.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# backend/app/config.py -> backend/
BACKEND_DIR: Path = Path(__file__).resolve().parent.parent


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
    cors_origins: List[str] = Field(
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
    dograh_webhook_secret: str = ""
    #: API key for the authenticated provider pull. Deliberately unset in M2.
    dograh_api_key: str = ""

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
    #: sanitises it. (``cors_origins`` has the same latent issue; it is left alone
    #: because changing it is outside this task's scope.)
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

    # ---------- Uploads ----------
    max_upload_mb: int = 10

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

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Accept either a comma-separated string or a list."""
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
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
        if normalised != "mock":
            raise ValueError(
                f"CALL_PROVIDER={value!r} is not permitted. M2 supports only "
                "'mock' (simulated calls). Real providers are out of scope "
                "until a later milestone is explicitly approved."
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
