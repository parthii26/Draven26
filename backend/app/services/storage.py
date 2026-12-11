"""Local artifact storage for mock call output.

Everything is written under ``settings.storage_path`` inside the project and is
git-ignored. Nothing is uploaded anywhere.

Path layout::

    storage/
      calls/
        call-000123/
          transcript.txt
          transcript.json
          recording.json      # only when recording permission was granted
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from app.config import settings

logger = logging.getLogger("draven.storage")


def call_directory(call_id: int) -> Path:
    """Directory for one call's artifacts."""
    path = settings.storage_path / "calls" / f"call-{call_id:06d}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _relative(path: Path) -> str:
    """Path relative to the backend dir, for storing in the database."""
    try:
        return str(path.relative_to(settings.storage_path.parent))
    except ValueError:
        return str(path)


def write_transcript(
    call_id: int,
    transcript_text: str,
    turns: list[dict[str, Any]],
    *,
    simulated: bool = True,
) -> tuple[str, str]:
    """Persist the transcript as text and JSON. Returns (txt_path, json_path).

    ``simulated`` records where the transcript came from. It defaulted to a
    hard-coded ``True``, which was accurate while the simulator was the only
    engine but would have stamped a **real** call's transcript as simulated —
    an artifact-level lie that survives long after the request that produced it.

    The default stays ``True`` on purpose: any caller that has not been taught to
    pass a provider is, in practice, the simulator. Callers that know better pass
    the adapter's ``is_simulated``.
    """
    directory = call_directory(call_id)

    text_path = directory / "transcript.txt"
    text_path.write_text(transcript_text, encoding="utf-8")

    json_path = directory / "transcript.json"
    json_path.write_text(
        json.dumps(
            {"call_id": call_id, "simulated": bool(simulated), "turns": turns},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    logger.info(
        "Wrote %s transcript for call %s",
        "simulated" if simulated else "provider",
        call_id,
    )
    return _relative(text_path), _relative(json_path)


def write_recording_placeholder(call_id: int, payload: dict[str, Any]) -> Optional[str]:
    """Write the simulated recording placeholder.

    Only called when recording permission was granted; the call service is
    responsible for that decision.
    """
    directory = call_directory(call_id)
    path = directory / "recording.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    logger.info("Wrote simulated recording placeholder for call %s", call_id)
    return _relative(path)


def delete_call_artifacts(call_id: int) -> None:
    """Remove a call's artifact directory, if present."""
    import shutil

    directory = settings.storage_path / "calls" / f"call-{call_id:06d}"
    if directory.exists():
        shutil.rmtree(directory, ignore_errors=True)


def resolve_stored_path(relative_path: Optional[str]) -> Optional[Path]:
    """Resolve a stored relative path to an absolute one inside backend/."""
    if not relative_path:
        return None
    candidate = Path(relative_path)
    if not candidate.is_absolute():
        from app.config import BACKEND_DIR

        candidate = BACKEND_DIR / candidate
    return candidate if candidate.exists() else None
