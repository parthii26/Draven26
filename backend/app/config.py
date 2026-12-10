"""Application configuration.

Settings are read from environment variables and/or a local ``.env`` file
(never committed). Defaults are tuned for single-user local development.

All filesystem paths are resolved relative to the ``backend/`` directory so the
application behaves identically regardless of the shell's working directory.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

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

    # ---------- Mock call engine ----------
    call_provider: str = "mock"
    mock_call_step_delay_seconds: float = 0.0
    mock_turns_per_question: int = 2

    # ---------- Uploads ----------
    max_upload_mb: int = 10

    # ------------------------------------------------------------------ #
    # Validators
    # ------------------------------------------------------------------ #
    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Accept either a comma-separated string or a list."""
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("call_provider")
    @classmethod
    def _only_mock_in_m1(cls, value: str) -> str:
        """M1 ships a simulated call engine only.

        Refuse to start with a real provider configured: no real PSTN calling,
        Dograh, Vobiz, Deepgram, Groq or TTS provider may be activated in M1.
        """
        normalised = value.strip().lower()
        if normalised != "mock":
            raise ValueError(
                f"CALL_PROVIDER={value!r} is not permitted. M1 supports only "
                "'mock' (simulated calls). Real providers are out of scope "
                "until a later milestone is explicitly approved."
            )
        return normalised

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
