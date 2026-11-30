"""H6: what the worker puts into event payloads and live state.

Kind of test: unit. These tests state what is and is not sent for persistence; they do not show
that the data is private. Spoken transcript text is stored by design (see docs/data-retention.md),
and the key screen only matches key names. The same example keys are checked against the API's
screen in apps/api/tests/test_data_retention.py: keep the two lists identical."""

import pytest

from tests.helpers import make_ctx
from voice_agent.events import EventRecorder, is_sensitive_key, redact
from voice_agent.runtime import CallRuntime
from voice_agent.scheduling_client import ApiResult
from voice_agent.states import StateTracker, Transport
from voice_agent.tools import Toolbox, loggable_args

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


@pytest.mark.parametrize("key", SENSITIVE_KEYS)
def test_sensitive_key_variants_are_dropped(key: str) -> None:
    assert is_sensitive_key(key)
    assert redact({key: "x", "ok": 1, "nested": [{key: "y", "kept": 2}]}) == {
        "ok": 1,
        "nested": [{"kept": 2}],
    }


@pytest.mark.parametrize("key", KEPT_KEYS)
def test_ordinary_keys_and_token_counts_are_kept(key: str) -> None:
    """Negative control: the screen must not eat provider usage or ordinary fields."""
    assert not is_sensitive_key(key)
    assert redact({key: 1}) == {key: 1}


class Rep:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []
        self.states: list[dict[str, object]] = []

    async def send_events(self, events: list[dict[str, object]]) -> None:
        self.events += events

    async def send_state(self, state: dict[str, object]) -> None:
        self.states.append(state)


class Stub:
    async def propose(self, token: str, body: dict[str, object]) -> ApiResult:
        return ApiResult("unavailable", 503, code="x", message="x")


async def _call() -> tuple[Rep, CallRuntime, Toolbox]:
    ctx = make_ctx()
    rep = Rep()
    rec = EventRecorder(rep)
    tr = StateTracker()
    box = Toolbox(ctx, Stub(), rec, tr)  # type: ignore[arg-type]
    rt = CallRuntime(ctx, box, rec, tr)
    rt.on_transport(Transport.CONNECTED)
    rt.on_agent_state("listening")
    return rep, rt, box


def test_free_text_tool_arguments_are_recorded_as_a_length_only() -> None:
    got = loggable_args(
        {"caller_words": "yes my date of birth is 3 March 1980", "reason": "knee pain", "n": 3}
    )
    assert got == {"caller_words": {"chars": 36}, "reason": {"chars": 9}, "n": 3}


async def test_tool_event_does_not_repeat_the_callers_words_or_identifiers() -> None:
    rep, rt, box = await _call()
    await box.call(
        "verify_patient",
        {"date_of_birth": "1980-03-03", "phone_last4": "1234", "full_name": "Pat Synthetic"},
    )
    await box.call("withdraw_pending_proposal", {"reason": "my phone is 555 0100"})
    await rt.rec.flush()
    started = [e["payload"] for e in rep.events if e["kind"] == "tool"]
    blob = repr(started)
    assert all(isinstance(p, dict) for p in started)
    assert "1980" not in blob and "1234" not in blob and "555 0100" not in blob
    assert all(
        "args" in p for p in started if isinstance(p, dict) and p["phase"] == "started"
    )  # still debuggable


async def test_interim_speech_is_live_state_only_never_an_event() -> None:
    rep, rt, _ = await _call()
    rt.on_user_interim("my date of birth is march")
    await rt.sync()
    await rt.rec.flush()
    assert rep.states[-1]["interim_user"] == "my date of birth is march"  # live captions
    assert "march" not in repr(rep.events)  # but never an event


async def test_final_transcript_text_is_stored_verbatim_by_design() -> None:
    """Documented, not hidden: the transcript is the product's call record, for synthetic callers."""
    rep, rt, _ = await _call()
    rt.on_user_final("i1", "my date of birth is March third 1980")
    await rt.rec.flush()
    assert any("March third 1980" in repr(e["payload"]) for e in rep.events)


async def test_shutdown_telemetry_does_not_push_state_after_completion() -> None:
    """The API refuses live state for an ended call; the completion report ends the live state."""
    rep, rt, _ = await _call()
    rt.on_user_interim("half a sentence")
    await rt.drain()
    assert rep.states == []
