"""H3: a claim whose response was lost can be repeated by the same dispatch job, and only by it.

The worker retries ``/claim`` after a timeout. If the first attempt had already committed, the
retry must succeed for that job and must not move ``started_at``; any other job (duplicate
dispatch), or a caller without a job id, still gets 409; another room still gets 403."""

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db.session import get_sessionmaker
from app.models.voice import CallSession
from tests.test_voice_sessions import WORKER, _settings, create
from tests.world import World


@pytest.fixture
def voice() -> Iterator[None]:
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: _settings()
    yield
    app.dependency_overrides.pop(get_settings, None)


async def _claim(world: World, s: dict[str, Any], **body: Any) -> Any:
    payload = {"room_name": s["room_name"], **body}
    return await world.client.post(
        f"/api/voice/worker/sessions/{s['call_session_id']}/claim", json=payload, headers=WORKER
    )


async def _row(world: World, s: dict[str, Any]) -> CallSession:
    async with get_sessionmaker()() as db:
        row = await db.scalar(select(CallSession).where(CallSession.id == s["call_session_id"]))
        assert row is not None
        db.expunge(row)
        return row


async def test_same_job_may_repeat_its_claim_without_moving_the_session(
    voice: None, world: World
) -> None:
    s = await create(world.client, world.north.id)
    first = await _claim(world, s, job_id="job-A")
    assert first.status_code == 200, first.text
    before = await _row(world, s)
    world.clock.advance(seconds=5)
    again = await _claim(world, s, job_id="job-A")
    assert again.status_code == 200, again.text
    after = await _row(world, s)
    assert (after.status, after.started_at, after.worker_job_id) == (
        "active",
        before.started_at,
        "job-A",
    )
    assert again.json()["config_version"] == first.json()["config_version"]


async def test_another_job_cannot_steal_an_existing_claim(voice: None, world: World) -> None:
    s = await create(world.client, world.north.id)
    assert (await _claim(world, s, job_id="job-A")).status_code == 200
    stolen = await _claim(world, s, job_id="job-B")
    assert stolen.status_code == 409
    assert (await _row(world, s)).worker_job_id == "job-A"


async def test_claim_without_a_job_id_is_never_a_retry(voice: None, world: World) -> None:
    """Negative control: this is the pre-existing behaviour and stays 409."""
    s = await create(world.client, world.north.id)
    assert (await _claim(world, s)).status_code == 200
    assert (await _claim(world, s)).status_code == 409
    assert (await _claim(world, s, job_id="job-A")).status_code == 409


async def test_room_mismatch_is_refused_even_for_the_claiming_job(
    voice: None, world: World
) -> None:
    s = await create(world.client, world.north.id)
    assert (await _claim(world, s, job_id="job-A")).status_code == 200
    r = await world.client.post(
        f"/api/voice/worker/sessions/{s['call_session_id']}/claim",
        json={"room_name": "call-other", "job_id": "job-A"},
        headers=WORKER,
    )
    assert r.status_code == 403


async def test_a_finished_call_cannot_be_reclaimed_by_its_job(voice: None, world: World) -> None:
    s = await create(world.client, world.north.id)
    assert (await _claim(world, s, job_id="job-A")).status_code == 200
    done = await world.client.post(
        f"/api/voice/worker/sessions/{s['call_session_id']}/complete",
        json={"status": "completed", "metrics": {}, "provider_usage": {}},
        headers=WORKER,
    )
    assert done.status_code == 200, done.text
    assert (await _claim(world, s, job_id="job-A")).status_code == 409
