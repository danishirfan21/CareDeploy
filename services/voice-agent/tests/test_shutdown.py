"""F1: shutdown reasons from the real LiveKit callback contract.

Kind of test: contract + unit. ``JobContext.add_shutdown_callback`` is the SDK's real method (not a
reimplementation); it runs against a minimal stand-in ``self`` because a full ``JobContext`` needs a
media server. The SDK then calls each stored callback as ``await callback(reason)`` (see
``ipc/job_proc_lazy_main.py``), which these tests replay. They do not prove a live worker crash.
"""

from types import SimpleNamespace
from typing import Any

import pytest
from livekit.agents import JobContext

from voice_agent.shutdown import classify_shutdown_reason, make_shutdown_handler


class Finisher:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, error: str | None = None, lost: bool = False) -> None:
        self.calls.append({"error": error, "lost": lost})


def register(callback: Any) -> list[Any]:
    """Use the SDK's real registration logic."""
    fake = SimpleNamespace(_shutdown_callbacks=[])
    JobContext.add_shutdown_callback(fake, callback)  # type: ignore[arg-type]
    return list(fake._shutdown_callbacks)


@pytest.mark.parametrize(
    "reason",
    [
        "room disconnected",
        "user requested",
        "operator left",
        "parent process shutdown",
        "simulation completed",
        "provider not configured",
    ],
)
async def test_normal_reasons_are_not_errors(reason: str) -> None:
    finish = Finisher()
    [registered] = register(make_shutdown_handler(finish))
    await registered(reason)  # exactly how the SDK invokes it
    assert finish.calls == [{"error": None, "lost": False}]


async def test_job_crash_is_recorded_as_an_error() -> None:
    finish = Finisher()
    [registered] = register(make_shutdown_handler(finish))
    await registered("job crashed")
    assert finish.calls == [{"error": "worker_crashed", "lost": True}]


async def test_registered_callback_receives_the_reason_not_a_dropping_wrapper() -> None:
    """A zero-argument callback would be wrapped by the SDK and the reason discarded. The handler
    must be stored as-is so the reason reaches it."""
    handler = make_shutdown_handler(Finisher())
    [registered] = register(handler)
    assert registered is handler


async def test_zero_arg_wrapper_would_lose_the_reason() -> None:
    """Documents the failure mode being guarded against: the SDK wraps zero-arg callbacks."""
    seen: list[str] = []

    async def zero_arg() -> None:
        seen.append("called")

    [registered] = register(zero_arg)
    assert registered is not zero_arg
    await registered("job crashed")
    assert seen == ["called"]  # the reason never reached the callback


async def test_reason_is_recorded_as_a_system_event() -> None:
    events: list[tuple[str, dict[str, object]]] = []
    finish = Finisher()
    handler = make_shutdown_handler(finish, lambda kind, payload: events.append((kind, payload)))
    await handler("room disconnected")
    assert events == [("system", {"event": "job_shutdown", "reason": "room disconnected"})]


def test_unknown_reason_is_kept_but_not_claimed_as_failure() -> None:
    verdict = classify_shutdown_reason("some new sdk reason")
    assert verdict.error is None
    assert verdict.reason == "some new sdk reason"
    assert classify_shutdown_reason(None).reason == "unspecified"
