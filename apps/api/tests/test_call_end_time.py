"""H9: when did the call end? A sweep that notices a dead worker an hour later must not report the
hour as call time, and a late worker or heartbeat must not rewrite or reopen an ended call.

Kind of test: backend integration over PostgreSQL and the real ASGI app (workers are HTTP calls)."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from app.config import get_settings
from app.db.session import get_sessionmaker
from app.ops.lifecycle import finalize_stale
from tests.test_voice_lifecycle import Call
from tests.test_voice_sessions import WORKER, _settings, ev
from tests.world import World

RANGE = {"date_from": "2026-03-02", "date_to": "2026-03-02"}


@pytest.fixture(autouse=True)
def _voice() -> Iterator[None]:
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: _settings()
    yield
    app.dependency_overrides.pop(get_settings, None)


async def _silent_hour(world: World, clock: Any) -> Call:
    """A call that was active for 10 s (last heartbeat), then the worker died; the sweep ran one
    hour later."""
    call = await Call.start(world)
    clock.advance(seconds=10)
    await call.state(activity="listening")
    clock.advance(hours=1)
    await call.read()  # the read is what notices the silence
    return call


async def test_sweep_ends_the_call_at_the_last_heartbeat_not_at_detection(
    world: World, clock: Any
) -> None:
    """Was: ended_at = sweep time and duration_seconds = 3610 for a call with 10 s of activity."""
    call = await _silent_hour(world, clock)
    row = await call.row()
    assert row.status == "failed" and row.error == "worker_lost" and row.ended_by == "system"
    assert row.duration_seconds == 10.0
    assert row.started_at is not None
    assert row.ended_at == row.started_at + timedelta(seconds=10)
    assert row.end_estimated is True


async def test_read_model_says_the_end_is_an_estimate(world: World, clock: Any) -> None:
    call = await _silent_hour(world, clock)
    assert (await call.read())["end_estimated"] is True


async def test_observed_ends_are_not_marked_estimated(world: World, clock: Any) -> None:
    """Negative control: a browser hang-up and a worker report are observations."""
    a = await Call.start(world)
    clock.advance(seconds=30)
    await a.end()
    ra = await a.row()
    assert (ra.end_estimated, ra.duration_seconds) == (False, 30.0)
    b = await Call.start(world)
    clock.advance(seconds=20)
    await b.complete(outcome="information_provided")
    rb = await b.row()
    assert (rb.end_estimated, rb.duration_seconds) == (False, 20.0)


async def test_late_worker_report_keeps_the_estimated_end_and_replaces_the_verdict(
    world: World, clock: Any
) -> None:
    call = await _silent_hour(world, clock)
    swept = await call.row()
    await call.complete(outcome="information_provided", summary="Hours given.")
    row = await call.row()
    assert (row.status, row.error, row.ended_by) == ("completed", None, "worker")
    # Consistent with the sweep: still the last sign of life, still flagged, duration unchanged.
    assert (row.ended_at, row.duration_seconds, row.end_estimated) == (
        swept.ended_at,
        10.0,
        True,
    )
    assert row.outcome_class == "completed"


async def test_late_worker_report_keeps_a_booking_the_ledger_shows(
    world: World, clock: Any
) -> None:
    """Authoritative booking outcomes survive a failed report that arrives after the sweep."""
    call = await Call.start(world)
    await call.book()
    clock.advance(seconds=10)
    await call.state(activity="speaking")
    clock.advance(hours=1)
    await call.read()
    await call.complete(status="failed", error="worker_crashed")
    row = await call.row()
    assert row.status == "completed" and row.outcome_class == "completed"


async def test_late_heartbeat_is_rejected_and_does_not_reopen_the_call(
    world: World, clock: Any
) -> None:
    call = await _silent_hour(world, clock)
    before = await call.row()
    r = await call.client.put(
        f"{call.base}/state", json={"state": {"activity": "speaking"}}, headers=WORKER
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "session_ended"
    after = await call.row()
    assert (after.status, after.ended_at, after.live_state_at, after.live_state) == (
        before.status,
        before.ended_at,
        before.live_state_at,
        before.live_state,
    )
    assert (await call.read())["status"] == "failed"


async def test_heartbeat_on_a_live_call_is_still_accepted(world: World, clock: Any) -> None:
    """Negative control for the rejection above."""
    call = await Call.start(world)
    clock.advance(seconds=5)
    await call.state(activity="listening")
    assert (await call.row()).status == "active"


async def test_late_events_are_kept_for_audit_without_changing_the_ended_call(
    world: World, clock: Any
) -> None:
    call = await _silent_hour(world, clock)
    before = await call.row()
    r = await call.client.post(
        f"{call.base}/events", json={"events": [ev(1, text="late line")]}, headers=WORKER
    )
    assert r.status_code == 200 and r.json()["accepted"] == 1
    again = await call.client.post(
        f"{call.base}/events", json={"events": [ev(1, text="late line")]}, headers=WORKER
    )
    assert again.json() == {"accepted": 0, "duplicates": 1}
    after = await call.row()
    assert (after.status, after.ended_at, after.duration_seconds, after.outcome_class) == (
        before.status,
        before.ended_at,
        before.duration_seconds,
        before.outcome_class,
    )


async def test_finalization_is_idempotent_and_does_not_move_the_end(
    world: World, clock: Any
) -> None:
    call = await _silent_hour(world, clock)
    first = await call.row()
    clock.advance(hours=3)
    async with get_sessionmaker()() as s:
        await finalize_stale(s, clock(), stale_seconds=90, session_id=call.id)
    second = await call.row()
    assert (second.ended_at, second.duration_seconds) == (first.ended_at, first.duration_seconds)


async def test_delayed_sweep_does_not_inflate_the_average_duration(
    world: World, clock: Any
) -> None:
    await _silent_hour(world, clock)
    m = (
        await world.client.get(
            f"/api/clinics/{world.north.id}/call-metrics",
            params=RANGE,
        )
    ).json()
    assert m["calls_with_duration"] == 1
    assert m["average_duration_seconds"] == 10.0  # was 3610.0


async def test_unclaimed_session_has_no_duration(world: World, clock: Any) -> None:
    call = await Call.start(world, claim=False)
    clock.advance(minutes=20)
    await call.read()
    row = await call.row()
    assert (row.status, row.duration_seconds, row.end_estimated) == ("abandoned", None, True)
