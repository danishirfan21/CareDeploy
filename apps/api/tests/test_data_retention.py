"""H6: what the API stores from a call, and what it hands back.

Kind of test: unit for the key screen, backend integration for storage. These tests record what is
and is not persisted. They do not show that call data is private: transcript text is stored as
spoken (synthetic callers only) and the screen only looks at key names. See docs/data-retention.md.
The example keys are the same list as in services/voice-agent/tests/test_data_minimization.py."""

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db.session import get_sessionmaker
from app.models import CallEvent
from app.ops.redact import is_sensitive_key, safe, scrub
from tests.test_voice_lifecycle import Call
from tests.test_voice_sessions import WORKER, _settings, ev
from tests.world import World

SENSITIVE_KEYS = [
    "date_of_birth", "dateOfBirth", "DateOfBirth", "Date-Of-Birth", "dob", "DOB", "birthdate",
    "birth_date", "birthday", "phone", "Phone", "phone_number", "phoneNumber", "mobile",
    "Mobile", "phone_last4", "phoneLast4", "last4", "token", "access_token", "accessToken",
    "confirmation_token", "authorization_token", "authorizationToken", "bearer_token",
    "authorization", "Authorization", "api_key", "apiKey", "x-api-key", "secret", "client_secret",
    "password", "ssn",
]  # fmt: skip
KEPT_KEYS = [
    "input_tokens", "output_tokens", "max_tokens", "token_count", "microphone",
    "microphone_denied", "patient_id", "call_id", "name", "summary", "latency_ms", "speaker",
]  # fmt: skip


@pytest.fixture(autouse=True)
def _voice() -> Iterator[None]:
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: _settings()
    yield
    app.dependency_overrides.pop(get_settings, None)


@pytest.mark.parametrize("key", SENSITIVE_KEYS)
def test_sensitive_key_variants_are_dropped(key: str) -> None:
    assert is_sensitive_key(key)
    assert scrub({key: "x", "ok": 1, "nested": [{key: "y", "kept": 2}]}) == {
        "ok": 1,
        "nested": [{"kept": 2}],
    }


@pytest.mark.parametrize("key", KEPT_KEYS)
def test_ordinary_keys_and_token_counts_are_kept(key: str) -> None:
    assert not is_sensitive_key(key)
    assert safe({key: 1}) == {key: 1}


async def _stored(call: Call) -> list[CallEvent]:
    async with get_sessionmaker()() as s:
        rows = await s.scalars(
            select(CallEvent).where(CallEvent.call_session_id == call.id).order_by(CallEvent.seq)
        )
        return list(rows)


async def test_events_are_scrubbed_on_ingest_whatever_the_key_spelling(world: World) -> None:
    call = await Call.start(world)
    payload: dict[str, Any] = {
        "name": "verify_patient",
        "args": {"patient_id": "p", "dateOfBirth": "1990-01-01", "phone_number": "5550100"},
        "authorization_token": "t0k3n",
        "Mobile": "5550100",
    }
    r = await call.client.post(
        f"{call.base}/events", json={"events": [ev(0, "tool", **payload)]}, headers=WORKER
    )
    assert r.status_code == 200
    stored = (await _stored(call))[0].payload
    assert stored == {"name": "verify_patient", "args": {"patient_id": "p"}}


async def test_state_is_scrubbed_on_ingest(world: World) -> None:
    call = await Call.start(world)
    await call.state(activity="listening", authorization_token="x", dateOfBirth="1990-01-01")
    live = (await call.row()).live_state
    assert live == {"activity": "listening"}


async def test_transcript_text_is_stored_as_spoken_by_design(world: World) -> None:
    """The policy, stated as a test: the call record keeps what was said (synthetic callers)."""
    call = await Call.start(world)
    spoken = "my date of birth is March third nineteen eighty"
    await call.client.post(
        f"{call.base}/events",
        json={"events": [ev(0, speaker="caller", text=spoken, final=True)]},
        headers=WORKER,
    )
    assert (await _stored(call))[0].payload["text"] == spoken


async def test_interim_speech_is_cleared_when_the_call_ends_by_any_finisher(
    world: World, clock: Any
) -> None:
    """Interim text is partial and unconfirmed. It is live-only: gone once the call is over, whether
    the browser, the worker or the sweep ended it."""
    ended_by_browser = await Call.start(world)
    await ended_by_browser.state(interim_user="my date of birth is")
    assert (await ended_by_browser.row()).live_state["interim_user"] == "my date of birth is"
    await ended_by_browser.end()
    assert (await ended_by_browser.row()).live_state["interim_user"] == ""

    by_worker = await Call.start(world)
    await by_worker.state(interim_user="my phone is five five")
    await by_worker.complete(outcome="information_provided")
    assert (await by_worker.row()).live_state["interim_user"] == ""

    swept = await Call.start(world)
    await swept.state(interim_user="my phone ends in")
    clock.advance(hours=1)
    await swept.read()
    row = await swept.row()
    assert row.live_state["interim_user"] == "" and row.live_state["ended"] is True

    late = await Call.start(world)
    await late.state(interim_user="partial words")
    clock.advance(hours=1)
    await late.read()
    await late.complete(outcome="information_provided")  # supersedes the sweep
    assert (await late.row()).live_state["interim_user"] == ""


async def test_read_models_do_not_return_sensitive_keys_even_if_present_in_old_rows(
    world: World,
) -> None:
    """A row stored before the key screen was widened is still screened when it is read."""
    call = await Call.start(world)
    async with get_sessionmaker()() as s:
        s.add(
            CallEvent(
                call_session_id=call.id,
                clinic_id=world.north.id,
                event_id="legacy",
                seq=0,
                kind="tool",
                occurred_at=(await call.row()).created_at,
                payload={"name": "x", "phase": "started", "args": {"dateOfBirth": "1990-01-01"}},
            )
        )
        await s.commit()
    got = (await call.client.get(f"/api/voice/sessions/{call.id}/events")).json()["events"]
    assert "dateOfBirth" not in repr(got)
