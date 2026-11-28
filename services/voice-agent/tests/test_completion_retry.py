"""F3: bounded retry of the worker's completion report, and the state heartbeat.

Kind of test: transport unit with a scripted HTTP layer. These do not exercise a real API process.
"""

import uuid
from typing import Any

import httpx

from tests.helpers import make_ctx
from tests.test_runtime import FakeBox, FakeReporter
from voice_agent.backend import BackendClient
from voice_agent.events import EventRecorder
from voice_agent.runtime import HEARTBEAT_SECONDS, CallRuntime
from voice_agent.states import StateTracker

BODY: dict[str, Any] = {"status": "completed", "outcome": "appointment_booked"}


def client(handler: Any) -> tuple[BackendClient, list[float]]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://api")
    return BackendClient(http, uuid.uuid4(), "secret"), []


async def run(handler: Any, attempts: int = 4) -> tuple[bool, list[float], int]:
    calls = {"n": 0}

    def counting(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        response: httpx.Response = handler(calls["n"], request)
        return response

    be, _ = client(counting)
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    ok = await be.complete_with_retry(BODY, attempts=attempts, sleep=sleep)
    return ok, slept, calls["n"]


async def test_first_attempt_success_does_not_sleep() -> None:
    ok, slept, n = await run(lambda i, r: httpx.Response(200, json={}))
    assert (ok, slept, n) == (True, [], 1)


async def test_transient_5xx_is_retried_with_backoff_then_succeeds() -> None:
    def handler(i: int, r: httpx.Request) -> httpx.Response:
        return httpx.Response(503 if i < 3 else 200, json={"detail": {}})

    ok, slept, n = await run(handler)
    assert ok is True and n == 3
    assert slept == [0.5, 1.0]


async def test_connection_errors_are_retried() -> None:
    def handler(i: int, r: httpx.Request) -> httpx.Response:
        if i < 2:
            raise httpx.ConnectError("api restarting")
        return httpx.Response(200, json={})

    ok, _, n = await run(handler)
    assert ok is True and n == 2


async def test_retries_are_bounded() -> None:
    ok, slept, n = await run(lambda i, r: httpx.Response(503, json={}), attempts=4)
    assert ok is False and n == 4
    assert slept == [0.5, 1.0, 2.0]


async def test_permanent_refusal_is_not_retried() -> None:
    ok, slept, n = await run(lambda i, r: httpx.Response(401, json={"detail": "no"}))
    assert (ok, slept, n) == (False, [], 1)


async def test_heartbeat_pushes_state_even_when_nothing_changed() -> None:
    now = {"t": 0.0}
    rep = FakeReporter()
    rec = EventRecorder(rep)
    runtime = CallRuntime(
        make_ctx(),
        FakeBox(),  # type: ignore[arg-type]
        rec,
        StateTracker(),
        monotonic=lambda: now["t"],
    )
    await runtime.sync()  # initial dirty push
    base = len(rep.states)
    now["t"] = HEARTBEAT_SECONDS - 1
    await runtime.sync()
    assert len(rep.states) == base  # quiet and recent: no push
    now["t"] = HEARTBEAT_SECONDS + 1
    await runtime.sync()
    assert len(rep.states) == base + 1  # heartbeat
