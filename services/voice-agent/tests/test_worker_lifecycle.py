"""H1/H2/H3 through the real ``entrypoint``. Kind of test: source-level integration.

The LiveKit SDK is replaced by a small model of what ``livekit-agents 1.8.13`` does around a job
(read from its source, not run): ``close`` fires with ``error=None`` *before* the shutdown callbacks,
callbacks run without a timeout of their own, and pending tasks are cancelled when the process ends.
The backend is an in-memory fake behind ``httpx.MockTransport``. No LiveKit server, no inference.
This does NOT prove behaviour of a real worker process; see docs for what remains unverified."""

import asyncio
import importlib
import json
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any, ClassVar

import httpx
import pytest

from tests.helpers import make_ctx
from voice_agent import finalizer as fz
from voice_agent import settings as settings_mod


class FakeApi:
    """Models the worker routes of apps/api voice.py: claim (idempotent for the same job id),
    state, events, complete."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.status = "created"
        self.job: str | None = None
        self.claim_mode = "ok"  # ok | before_commit | after_commit | 503 | 401
        self.claim_calls = 0
        self.complete_delay = 0.0
        self.completed: dict[str, Any] | None = None
        self.hang_all = False
        self.hang_telemetry = False
        self.order: list[str] = []
        self.events: list[Any] = []

    async def handle(self, req: httpx.Request) -> httpx.Response:
        p = req.url.path
        body: Any = json.loads(req.content) if req.content else {}
        if p.endswith("/claim"):
            self.claim_calls += 1
            if self.claim_mode == "before_commit" and self.claim_calls == 1:
                raise httpx.ConnectTimeout("lost before commit")
            if self.claim_mode == "503":
                return httpx.Response(503, json={"detail": {"code": "unavailable"}})
            if self.claim_mode == "401":
                return httpx.Response(401, json={"detail": {"code": "bad_secret"}})
            retry = self.status == "active" and body.get("job_id") == self.job
            if self.status != "created" and not retry:
                return httpx.Response(409, json={"detail": {"code": "session_not_claimable"}})
            self.status, self.job = "active", body.get("job_id")
            if self.claim_mode == "after_commit" and self.claim_calls == 1:
                raise httpx.ReadTimeout("response lost after commit")
            return httpx.Response(200, json=json.loads(self.ctx.model_dump_json()))
        if self.hang_all or (self.hang_telemetry and not p.endswith("/complete")):
            await asyncio.sleep(30)
        if p.endswith("/events"):
            self.order.append("events")
            self.events += body["events"]
            return httpx.Response(200, json={})
        if p.endswith("/state"):
            self.order.append("state")
            return httpx.Response(200, json={})
        if p.endswith("/complete"):
            self.order.append("complete")
            await asyncio.sleep(self.complete_delay)
            self.completed = body
            self.status = body["status"]
            return httpx.Response(200, json={})
        return httpx.Response(404, json={})


class FakeRoom:
    def __init__(self) -> None:
        self.h: dict[str, list[Any]] = {}

    def on(self, ev: str, cb: Any = None) -> Any:
        def reg(f: Any) -> Any:
            self.h.setdefault(ev, []).append(f)
            return f

        return reg(cb) if cb else reg


class FakeCtx:
    def __init__(self, session_id: Any, job_id: str = "job-1") -> None:
        room = type("R", (), {"name": "call-x"})()
        self.job = type("J", (), {"metadata": str(session_id), "room": room, "id": job_id})()
        self.room = FakeRoom()
        self.callbacks: list[Any] = []
        self.shutdown_reasons: list[str] = []

    def add_shutdown_callback(self, cb: Any) -> None:
        self.callbacks.append(cb)

    async def connect(self) -> None:
        return None

    def shutdown(self, reason: str = "") -> None:
        self.shutdown_reasons.append(reason)


class FakePipeline:
    stt = llm = tts = vad = object()
    description: ClassVar[dict[str, str]] = {"provider": "fake"}


class FakeSession:
    teardown = 0.05
    start_raises: BaseException | None = None
    say_raises: BaseException | None = None
    last: "FakeSession | None" = None

    def __init__(self, **kw: Any) -> None:
        self.h: dict[str, list[Any]] = {}
        self.started = False
        self.usage = None
        FakeSession.last = self

    def on(self, ev: str, cb: Any = None) -> Any:
        def reg(f: Any) -> Any:
            self.h.setdefault(ev, []).append(f)
            return f

        return reg(cb) if cb else reg

    async def start(self, agent: Any = None, room: Any = None) -> None:
        if FakeSession.start_raises:
            raise FakeSession.start_raises
        self.started = True

    async def say(self, text: str, **kw: Any) -> None:
        if FakeSession.say_raises:
            raise FakeSession.say_raises

    async def aclose(self) -> None:
        if not self.started:
            return
        await asyncio.sleep(self.teardown)
        ev = type("Close", (), {"error": None, "reason": "job_shutdown"})()
        for f in self.h.get("close", []):
            f(ev)
        self.started = False


async def sdk_after_entrypoint(ctx: FakeCtx, session: FakeSession | None, *, reason: str) -> int:
    """_shutdown_job (1.8.13): close event first, then callbacks (no timeout), then the process
    exits and cancels whatever is still pending. Returns how many tasks it had to cancel."""
    if session is not None and session.started:
        await session.aclose()
    await asyncio.sleep(0.05)
    await asyncio.gather(*[asyncio.create_task(cb(reason)) for cb in ctx.callbacks])
    me = asyncio.current_task()
    pending = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
    for t in pending:
        t.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    return len(pending)


class World:
    def __init__(self, worker: Any, api: FakeApi, ctx_c: Any) -> None:
        self.w, self.api, self.ctx_c = worker, api, ctx_c
        self.closed = 0
        self.fc: FakeCtx

    async def run(self, job_id: str = "job-1") -> FakeCtx:
        fc = self.fc = FakeCtx(self.ctx_c.call_session_id, job_id)
        await self.w.entrypoint(fc)
        return fc


@pytest.fixture
async def world(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[World]:
    monkeypatch.setattr(settings_mod, "_load_dotenv", lambda: None)
    w = importlib.import_module("voice_agent.worker")
    monkeypatch.setattr(
        w,
        "SETTINGS",
        replace(w.SETTINGS, worker_secret="synthetic-secret", api_base_url="http://fake-api"),
    )
    monkeypatch.setattr(w, "AgentSession", FakeSession)
    monkeypatch.setattr(w, "build_pipeline", lambda s: FakePipeline())
    monkeypatch.setattr(FakeSession, "start_raises", None)
    monkeypatch.setattr(FakeSession, "say_raises", None)
    # Claim backoff and the reason grace would only slow the tests down.
    monkeypatch.setattr("voice_agent.backend.CLAIM_BACKOFF_SECONDS", (0.0, 0.0, 0.0))
    monkeypatch.setattr(fz, "REASON_GRACE_SECONDS", 0.05)

    ctx_c = make_ctx()
    api = FakeApi(ctx_c)
    box = World(w, api, ctx_c)
    orig = httpx.AsyncClient

    class Patched(orig):  # type: ignore[valid-type, misc]
        def __init__(self, *a: Any, **kw: Any) -> None:
            kw["transport"] = httpx.MockTransport(api.handle)
            super().__init__(*a, **kw)

        async def aclose(self) -> None:
            box.closed += 1
            await super().aclose()

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    yield box
    await asyncio.sleep(0)


# ----------------------------------------------------------------------------- H3: claim ------
async def test_claim_committed_but_response_lost_is_recovered(world: World) -> None:
    """H3: the old worker saw a timeout, reported nothing and the session stayed 'active' forever."""
    world.api.claim_mode = "after_commit"
    fc = await world.run()
    assert world.api.claim_calls == 2 and len(fc.callbacks) == 1  # recovered, call proceeded


async def test_claim_lost_before_commit_is_retried(world: World) -> None:
    world.api.claim_mode = "before_commit"
    fc = await world.run()
    assert world.api.claim_calls == 2 and len(fc.callbacks) == 1


async def test_claim_unavailable_is_refused_visibly_and_closes_http(world: World) -> None:
    world.api.claim_mode = "503"
    fc = await world.run()
    assert fc.shutdown_reasons == ["claim refused: unavailable"] and fc.callbacks == []
    assert world.closed == 1 and world.api.claim_calls == 4


async def test_claim_bad_secret_is_not_retried(world: World) -> None:
    world.api.claim_mode = "401"
    fc = await world.run()
    assert world.api.claim_calls == 1 and fc.shutdown_reasons and world.closed == 1


async def test_duplicate_dispatch_with_another_job_cannot_take_the_claim(world: World) -> None:
    first = await world.run("job-1")
    assert len(first.callbacks) == 1
    second = await world.run("job-2")
    assert second.callbacks == [] and second.shutdown_reasons == [
        "claim refused: session_not_claimable"
    ]
    assert world.api.job == "job-1"


# --------------------------------------------------------------------------- H1: completion ---
async def test_slow_completion_is_delivered_before_the_process_exits(world: World) -> None:
    """H1a: with the detached task, a 0.5 s completion was cancelled at process exit."""
    world.api.complete_delay = 0.5
    fc = await world.run()
    cancelled = await sdk_after_entrypoint(fc, FakeSession.last, reason="room disconnected")
    assert world.api.completed is not None and world.api.completed["status"] == "completed"
    assert cancelled == 0 and world.closed == 1


async def test_crash_after_session_start_is_reported_failed(world: World) -> None:
    """H1b: the SDK emits close(error=None) first and 'job crashed' afterwards."""
    FakeSession.say_raises = RuntimeError("boom")
    with pytest.raises(RuntimeError):
        await world.run()
    await sdk_after_entrypoint(world.fc, FakeSession.last, reason="job crashed")
    done = world.api.completed
    assert done is not None and done["status"] == "failed" and done["error"] == "worker_crashed"


async def test_crash_after_start_stays_failed_even_if_sdk_reason_looks_normal(
    world: World,
) -> None:
    FakeSession.say_raises = RuntimeError("boom")
    with pytest.raises(RuntimeError):
        await world.run()
    await sdk_after_entrypoint(world.fc, FakeSession.last, reason="room disconnected")
    assert world.api.completed is not None and world.api.completed["status"] == "failed"


async def test_crash_before_session_start_is_reported_failed(world: World) -> None:
    FakeSession.start_raises = RuntimeError("boom-start")
    with pytest.raises(RuntimeError):
        await world.run()
    await sdk_after_entrypoint(world.fc, FakeSession.last, reason="job crashed")
    done = world.api.completed
    assert done is not None and done["status"] == "failed" and done["error"] == "worker_crashed"


async def test_normal_end_is_not_reported_as_a_failure(world: World) -> None:
    """Negative control for the two crash tests."""
    fc = await world.run()
    await sdk_after_entrypoint(fc, FakeSession.last, reason="room disconnected")
    done = world.api.completed
    assert done is not None and done["status"] == "completed" and not done.get("error")


async def test_runtime_finalization_failure_still_sends_a_minimal_report(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H1c: CallRuntime.finish_report raising used to mean no completion at all."""
    from voice_agent.runtime import CallRuntime

    def boom(self: Any, **kw: Any) -> Any:
        raise RuntimeError("serialisation bug")

    monkeypatch.setattr(CallRuntime, "finish_report", boom)
    fc = await world.run()
    await sdk_after_entrypoint(fc, FakeSession.last, reason="room disconnected")
    done = world.api.completed
    assert done is not None and done["status"] == "failed" and done["error"] == "finalization_error"


# ------------------------------------------------------------------------- H2: the budget -----
async def test_completion_is_sent_before_optional_telemetry(world: World) -> None:
    fc = await world.run()
    world.api.order.clear()
    await sdk_after_entrypoint(fc, FakeSession.last, reason="room disconnected")
    assert world.api.order.index("complete") < max(
        (i for i, k in enumerate(world.api.order) if k in ("state", "events")), default=99
    )


async def test_unresponsive_backend_cannot_hold_shutdown_past_the_budget(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H2: the old path took about 51 s. Budgets are scaled down 20x to keep the test fast; the
    assertion is that the whole path stays inside their sum and that the client is closed."""
    monkeypatch.setattr(fz, "REPORT_BUDGET_SECONDS", 0.05)
    monkeypatch.setattr(fz, "COMPLETE_BUDGET_SECONDS", 0.3)
    monkeypatch.setattr(fz, "COMPLETE_ATTEMPT_SECONDS", 0.15)
    monkeypatch.setattr(fz, "TELEMETRY_BUDGET_SECONDS", 0.08)
    fc = await world.run()
    world.api.hang_all = True
    t = time.monotonic()
    await sdk_after_entrypoint(fc, FakeSession.last, reason="room disconnected")
    assert time.monotonic() - t < 0.05 + 0.3 + 0.08 + 0.8  # budgets + scheduling slack
    assert world.api.completed is None and world.closed == 1
