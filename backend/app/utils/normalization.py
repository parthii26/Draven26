"""Normalisation helpers for duplicate detection and clean storage."""

from __future__ import annotations

import re
from typing import Optional

_NON_DIGIT = re.compile(r"\D+")
_WHITESPACE = re.compile(r"\s+")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalise_phone(raw: Optional[str]) -> str:
    """Reduce a phone number to a comparable digit string.

    Handles the common Indian input shapes so that
    ``+91 90000 00001``, ``0091-9000000001`` and ``9000000001`` all collapse to
    the same key.

    Rules
    -----
    1. Strip everything that is not a digit.
    2. Drop an international ``00`` prefix.
    3. Strip a leading ``91`` country code when the remainder is a valid
       10-digit Indian mobile number, so bare local numbers match.
    4. Return the resulting digit string.

    Raises ``ValueError`` when fewer than 7 digits remain — too short to be a
    real number and almost certainly a data-entry error.
    """
    if raw is None:
        raise ValueError("Phone number is required.")

    digits = _NON_DIGIT.sub("", str(raw))
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) > 10 and digits.startswith("91") and len(digits) - 2 == 10:
        digits = digits[2:]

    if len(digits) < 7:
        raise ValueError(
            "Phone number must contain at least 7 digits "
            f"(received {len(digits)})."
        )
    if len(digits) > 15:
        raise ValueError(
            "Phone number must not exceed 15 digits (E.164 maximum)."
        )
    return digits


def normalise_email(raw: Optional[str]) -> Optional[str]:
    """Lower-case and trim an email, or return ``None`` when blank.

    Raises ``ValueError`` for a clearly malformed address.
    """
    if raw is None:
        return None
    candidate = str(raw).strip().lower()
    if not candidate:
        return None
    if not _EMAIL_RE.match(candidate):
        raise ValueError(f"'{raw}' is not a valid email address.")
    if len(candidate) > 254:
        raise ValueError("Email address must not exceed 254 characters.")
    return candidate


def clean_text(raw: Optional[str]) -> Optional[str]:
    """Collapse whitespace and return ``None`` for an empty result."""
    if raw is None:
        return None
    text = _WHITESPACE.sub(" ", str(raw)).strip()
    return text or None


def clean_name(raw: Optional[str]) -> str:
    """Validate and tidy a person's name."""
    text = clean_text(raw)
    if not text:
        raise ValueError("Full name is required.")
    if len(text) > 200:
        raise ValueError("Full name must not exceed 200 characters.")
    return text


def slugify_field_key(raw: Optional[str]) -> str:
    """Convert free text into a stable snake_case field key."""
    text = clean_text(raw) or ""
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    if not slug:
        raise ValueError("A field key could not be derived from the input.")
    return slug[:80]


def split_skills(raw: object) -> list[str]:
    """Accept a comma/semicolon/newline-separated string or a list; return a list."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        items = [str(item) for item in raw]
    else:
        items = re.split(r"[,;\n|]", str(raw))
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        cleaned = clean_text(item)
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


def parse_float(raw: object, field_label: str) -> Optional[float]:
    """Parse an optional non-negative float from loosely typed input."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
    else:
        text = str(raw).strip().replace(",", "")
        if not text:
            return None
        # Tolerate "5 years", "5y", "5.5 yrs".
        match = re.match(r"^-?\d+(\.\d+)?", text)
        if not match:
            raise ValueError(f"{field_label} must be a number (received '{raw}').")
        value = float(match.group(0))
    if value < 0:
        raise ValueError(f"{field_label} cannot be negative.")
    if value > 80:
        raise ValueError(f"{field_label} looks implausible (over 80).")
    return value
