"""Voice call lifecycle reliability (F2, F3): browser end, worker complete and the stale-session
sweep can arrive in any order, concurrently, or not at all, and the final record still matches the
scheduling ledger.

Kind of test: backend integration over a real PostgreSQL database and the real ASGI app. Workers
and browsers are played by HTTP calls; no LiveKit server, audio or model is involved, so these
prove the API's lifecycle logic and say nothing about real audio behavior.
"""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.config import get_settings
from app.db.session import get_sessionmaker
from app.models import CallSession, Operation
from app.ops.lifecycle import finalize_stale
from tests.test_voice_sessions import WORKER, _settings, create, ev
from tests.world import World

pytestmark = pytest.mark.usefixtures("voice")


@pytest.fixture
def voice() -> Iterator[None]:
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: _settings()
    yield
    app.dependency_overrides.pop(get_settings, None)


class Call:
    """One call session driven through the public HTTP routes."""

    def __init__(self, world: World, body: dict[str, Any]) -> None:
        self.world = world
        self.id = uuid.UUID(body["call_session_id"])
        self.room = body["room_name"]
        self.client = world.client
        self.base = f"/api/voice/worker/sessions/{self.id}"

    @classmethod
    async def start(cls, world: World, claim: bool = True) -> "Call":
        call = cls(world, await create(world.client, world.north.id))
        if claim:
            r = await call.client.post(
                f"{call.base}/claim", json={"room_name": call.room}, headers=WORKER
            )
            assert r.status_code == 200, r.text
        return call

    async def end(self, reason: str = "user_ended") -> dict[str, Any]:
        r = await self.client.post(f"/api/voice/sessions/{self.id}/end", json={"reason": reason})
        assert r.status_code == 200, r.text
        return dict(r.json())

    async def complete(self, **body: Any) -> dict[str, Any]:
        payload = {"status": "completed", "metrics": {}, "provider_usage": {}, **body}
        r = await self.client.post(f"{self.base}/complete", json=payload, headers=WORKER)
        assert r.status_code == 200, r.text
        return dict(r.json())

    async def read(self) -> dict[str, Any]:
        r = await self.client.get(f"/api/voice/sessions/{self.id}")
        assert r.status_code == 200, r.text
        return dict(r.json())

    async def state(self, **live: Any) -> None:
        r = await self.client.put(f"{self.base}/state", json={"state": live}, headers=WORKER)
        assert r.status_code == 200, r.text

    async def row(self) -> CallSession:
        async with get_sessionmaker()() as s:
            cs = await s.get(CallSession, self.id)
            assert cs is not None
            s.expunge(cs)
            return cs

    async def book(self, status: str = "succeeded", linked: bool = False) -> uuid.UUID:
        """A scheduling operation this call made, keyed the way the voice tools key them."""
        patient = next(
            p for p in self.world.patients.values() if p.clinic.id == self.world.north.id
        )
        async with get_sessionmaker()() as s:
            op = Operation(
                clinic_id=self.world.north.id,
                patient_id=patient.id,
                operation_type="book",
                idempotency_key=f"voice-{str(self.id)[:8]}-{uuid.uuid4()}",
                request_fingerprint="f" * 64,
                status=status,
            )
            s.add(op)
            await s.commit()
            op_id = op.id
        return op_id


async def outcome_class(call: Call) -> str | None:
    return (await call.row()).outcome_class


# ----------------------------------------------------------------------- F2: ordering --------
async def test_worker_complete_then_browser_end_keeps_the_worker_outcome(world: World) -> None:
    call = await Call.start(world)
    op = await call.book()
    await call.complete(outcome="appointment_booked", operation_ids=[str(op)])
    assert await outcome_class(call) == "completed"
    ended = await call.end()
    row = await call.row()
    assert ended["status"] == "completed"
    assert row.outcome == "appointment_booked"
    assert row.outcome_class == "completed"
    assert row.ended_by == "worker"  # the browser's late end changed nothing
    assert row.operation_ids == [str(op)]


async def test_browser_end_then_worker_complete_applies_the_worker_outcome(world: World) -> None:
    call = await Call.start(world)
    op = await call.book()
    await call.end()
    first = await call.row()
    assert first.ended_by == "browser"
    await call.complete(outcome="appointment_booked", operation_ids=[str(op)])
    row = await call.row()
    assert (row.status, row.outcome, row.outcome_class) == (
        "completed",
        "appointment_booked",
        "completed",
    )
    assert row.worker_completed_at is not None


async def test_end_does_not_overwrite_a_completion_committed_while_it_waited(
    world: World,
) -> None:
    """The observed interleaving: the browser's end request starts after the worker's completion
    is in flight. With a row lock the end waits for the commit and then sees the final record;
    before the fix it classified from the row it had read earlier and clobbered the outcome."""
    call = await Call.start(world)
    op = await call.book()
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as tx:
        locked = await tx.scalar(
            select(CallSession).where(CallSession.id == call.id).with_for_update()
        )
        assert locked is not None
        end_task = asyncio.create_task(call.end())  # the browser's request
        await asyncio.sleep(0.4)
        assert not end_task.done(), "end must wait for the row lock"
        # The worker's completion, applied inside the lock exactly as /complete does.
        locked.status = "completed"
        locked.ended_by = "worker"
        locked.outcome = "appointment_booked"
        locked.outcome_class = "completed"
        locked.operation_ids = [str(op)]
        locked.worker_completed_at = locked.created_at
        await tx.commit()
    await asyncio.wait_for(end_task, 10)
    row = await call.row()
    assert row.outcome == "appointment_booked"
    assert row.outcome_class == "completed"
    assert row.ended_by == "worker"
    assert row.operation_ids == [str(op)]


async def test_concurrent_end_and_complete_converge(world: World) -> None:
    call = await Call.start(world)
    op = await call.book()
    results = await asyncio.gather(
        call.end(),
        call.complete(outcome="appointment_booked", operation_ids=[str(op)]),
        call.end(),
    )
    assert len(results) == 3
    row = await call.row()
    assert row.status == "completed"
    assert row.outcome == "appointment_booked"
    assert row.outcome_class == "completed"
    assert row.operation_ids == [str(op)]
    assert row.worker_completed_at is not None


async def test_duplicate_completion_is_idempotent(world: World) -> None:
    call = await Call.start(world)
    op = await call.book()
    await call.complete(outcome="appointment_booked", summary="Booked.", operation_ids=[str(op)])
    first = await call.row()
    # A retry carrying different (stale or conflicting) content changes nothing but adds links.
    extra = await call.book()
    await call.complete(
        status="failed", outcome="failed", error="late noise", operation_ids=[str(extra)]
    )
    second = await call.row()
    assert second.status == first.status == "completed"
    assert second.outcome == "appointment_booked"
    assert second.summary == "Booked."
    assert second.error is None
    assert second.worker_completed_at == first.worker_completed_at
    assert set(second.operation_ids) == {str(op), str(extra)}
    await call.complete(outcome="appointment_booked", operation_ids=[str(op)])
    assert (await call.row()).outcome_class == "completed"


async def test_worker_failure_report_does_not_erase_a_committed_booking(world: World) -> None:
    call = await Call.start(world)
    op = await call.book()
    await call.complete(status="failed", error="worker_crashed", operation_ids=[str(op)])
    row = await call.row()
    assert row.status == "completed"
    assert row.outcome_class == "completed"
    assert row.error is None
    assert row.metrics["worker_error"] == "worker_crashed"


# --------------------------------------------------------------- F3: stale and missing --------
async def test_worker_crash_after_booking_is_finalized_from_the_ledger(
    world: World, clock: Any
) -> None:
    """The worker booked, then died: no complete, no operation_ids reported. The ledger entry is
    tied to the call by its idempotency key, so the sweep still reports the booking."""
    call = await Call.start(world)
    op = await call.book()
    await call.state(activity="speaking")
    clock.advance(seconds=200)
    body = await call.read()  # the read is what notices the silence
    row = await call.row()
    assert body["status"] == "completed"
    assert row.outcome_class == "completed"
    assert row.ended_by == "system"
    assert row.error is None
    assert row.operation_ids == [str(op)]
    assert row.metrics["finalized_by"] == "lifecycle_sweep"


async def test_silent_worker_with_no_ledger_evidence_is_marked_lost(
    world: World, clock: Any
) -> None:
    call = await Call.start(world)
    clock.advance(seconds=200)
    await call.read()
    row = await call.row()
    assert (row.status, row.error, row.outcome_class) == ("failed", "worker_lost", "failed")
    assert row.ended_by == "system"


async def test_unresolved_processing_operation_stays_unknown(world: World, clock: Any) -> None:
    call = await Call.start(world)
    await call.book(status="processing")
    clock.advance(seconds=200)
    await call.read()
    assert await outcome_class(call) == "unknown"


async def test_late_worker_report_supersedes_the_sweep_finalization(
    world: World, clock: Any
) -> None:
    call = await Call.start(world)
    clock.advance(seconds=200)
    await call.read()
    assert (await call.row()).error == "worker_lost"
    await call.complete(outcome="information_provided", summary="Hours given.")
    row = await call.row()
    assert (row.status, row.error, row.ended_by) == ("completed", None, "worker")
    assert row.outcome_class == "completed"


async def test_heartbeat_keeps_a_live_call_from_being_swept(world: World, clock: Any) -> None:
    call = await Call.start(world)
    for _ in range(4):
        clock.advance(seconds=60)
        await call.state(activity="listening")  # the worker's heartbeat
        assert (await call.read())["status"] == "active"


async def test_browser_disconnect_before_worker_completion(world: World, clock: Any) -> None:
    call = await Call.start(world)
    op = await call.book()
    await call.end()  # browser gone, worker has not reported
    assert (await call.row()).outcome_class == "completed"  # ledger already shows the booking
    clock.advance(seconds=200)
    await call.read()  # sweep reconciles; nothing is overwritten
    row = await call.row()
    assert (row.status, row.ended_by, row.outcome_class) == ("completed", "browser", "completed")
    assert row.operation_ids == [str(op)]


async def test_unclaimed_session_is_abandoned_after_its_window(world: World, clock: Any) -> None:
    call = await Call.start(world, claim=False)
    clock.advance(minutes=20)
    await call.read()
    row = await call.row()
    assert (row.status, row.ended_by) == ("abandoned", "system")


async def test_sweep_skips_rows_another_process_holds(world: World, clock: Any) -> None:
    """Database coordination: a session another API process is already finalizing is skipped, not
    waited on and not finalized twice."""
    call = await Call.start(world)
    clock.advance(seconds=200)
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as holder, sessionmaker() as sweeper:
        await holder.scalar(select(CallSession).where(CallSession.id == call.id).with_for_update())
        changed = await asyncio.wait_for(
            finalize_stale(sweeper, clock(), stale_seconds=90, session_id=call.id), 5
        )
        assert changed == 0
        await holder.rollback()
    async with sessionmaker() as s:
        assert await finalize_stale(s, clock(), stale_seconds=90, session_id=call.id) == 1
        assert await finalize_stale(s, clock(), stale_seconds=90, session_id=call.id) == 0


async def test_operation_references_are_persisted_from_events(world: World) -> None:
    call = await Call.start(world)
    op = await call.book()
    foreign = uuid.uuid4()
    events = [
        ev(1, "tool", phase="finished", operation_id=str(op), name="confirm_operation"),
        ev(2, "tool", phase="finished", operation_id=str(foreign), name="confirm_operation"),
    ]
    r = await call.client.post(f"{call.base}/events", json={"events": events}, headers=WORKER)
    assert r.status_code == 200
    assert (await call.row()).operation_ids == [str(op)]  # unknown id is not linked


async def test_complete_endpoint_temporarily_unavailable_then_recovers(world: World) -> None:
    """Worker client against the real app with the first two completion attempts failing at the
    transport. The retry delivers; the backend ends up with the worker's own report."""
    from voice_agent.backend import BackendClient

    from app.main import app

    call = await Call.start(world)
    op = await call.book()
    failures = {"left": 2}
    inner = ASGITransport(app=app)

    class Flaky(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/complete") and failures["left"] > 0:
                failures["left"] -= 1
                return httpx.Response(503, json={"detail": "unavailable"})
            return await inner.handle_async_request(request)

    http = AsyncClient(transport=Flaky(), base_url="http://test")
    backend = BackendClient(http, call.id, WORKER["X-Voice-Worker-Secret"])
    slept: list[float] = []

    async def nosleep(s: float) -> None:
        slept.append(s)

    ok = await backend.complete_with_retry(
        {
            "status": "completed",
            "outcome": "appointment_booked",
            "operation_ids": [str(op)],
            "metrics": {},
            "provider_usage": {},
        },
        sleep=nosleep,
    )
    assert ok is True and slept == [0.5, 1.0]
    row = await call.row()
    assert (row.outcome_class, row.ended_by) == ("completed", "worker")


async def test_completion_endpoint_down_for_good_leaves_a_ledger_based_result(
    world: World, clock: Any
) -> None:
    from voice_agent.backend import BackendClient

    call = await Call.start(world)
    await call.book()

    class Down(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("api unreachable")

    backend = BackendClient(AsyncClient(transport=Down(), base_url="http://test"), call.id, "x")

    async def nosleep(s: float) -> None:
        return None

    assert await backend.complete_with_retry({"status": "failed"}, sleep=nosleep) is False
    clock.advance(seconds=200)
    await call.read()
    assert (await call.row()).outcome_class == "completed"  # the ledger, not the lost report
