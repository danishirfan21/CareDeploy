"""Redaction of stored call data. Defence in depth: the worker drops sensitive keys before sending,
the API drops them again on ingest, and every read model does once more.

What this is and is not: a screen on key *names*. A key named like a credential or a patient
identifier is dropped, whatever its case or separators (``dateOfBirth``, ``phone-number``,
``Authorization``). It does not look at values or free text, so it is not a privacy control by
itself; what is stored, and why, is set out in ``docs/data-retention.md``. The same rule and the
same example keys are in the voice service (``voice_agent/events.py``)."""

import re
from typing import Any

_EXACT = {"dob", "ssn", "pin", "last4"}
_CONTAINS = (
    "dateofbirth",
    "birthdate",
    "birthday",
    "phone",
    "mobile",
    "password",
    "passwd",
    "secret",
    "apikey",
    "authorization",
    "credential",
    "bearer",
    "cookie",
)
_NOT_A_PHONE_NUMBER = ("microphone", "headphone", "earphone", "speakerphone")

MAX_TEXT = 500


def is_sensitive_key(key: object) -> bool:
    """True if a payload key is named like a credential or a patient identifier. Token *counts*
    (``input_tokens``) are not tokens and are kept."""
    n = re.sub(r"[^a-z0-9]", "", str(key).lower())
    for word in _NOT_A_PHONE_NUMBER:
        n = n.replace(word, "")
    return n in _EXACT or n.endswith("token") or any(part in n for part in _CONTAINS)


def scrub(value: Any) -> Any:
    """Drop sensitive keys recursively."""
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if not is_sensitive_key(k)}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


def safe(value: Any) -> Any:
    """Scrub and bound the size of what a read model returns."""
    cleaned = scrub(value)
    if isinstance(cleaned, str):
        return cleaned[:MAX_TEXT]
    if isinstance(cleaned, dict):
        return {k: safe(v) for k, v in list(cleaned.items())[:40]}
    if isinstance(cleaned, list):
        return [safe(v) for v in cleaned[:40]]
    return cleaned
