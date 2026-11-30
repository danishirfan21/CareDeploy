"""H5: failed-verification accounting must hold under concurrent guesses.

Before the row lock the counter was a read-modify-write: concurrent wrong guesses each read the
same count, so a burst got 11 to 46 failed attempts before lockout instead of the configured 5.
Serial guessing locked at exactly 5 and is kept as the negative control."""

import asyncio
import uuid
from collections import Counter

from httpx import AsyncClient
from sqlalchemy import select, update

from app.config import get_settings
from app.db.session import get_sessionmaker
from app.models import Patient
from tests.world import PatientInfo, World


def _wrong(p: PatientInfo, i: int) -> str:
    return next(
        f"{(i * 37 + k) % 10000:04d}"
        for k in range(1, 50)
        if f"{(i * 37 + k) % 10000:04d}" != p.last4
    )


async def _guess(client: AsyncClient, p: PatientInfo, last4: str) -> str:
    r = await client.post(
        f"/api/clinics/{p.clinic.id}/patients/{p.id}/verify",
        json={"date_of_birth": p.dob.isoformat(), "phone_last4": last4},
    )
    return {200: "ok", 403: "verification_failed", 429: "verification_locked"}.get(
        r.status_code, str(r.status_code)
    )


async def _counter(patient_id: uuid.UUID) -> tuple[int, bool]:
    async with get_sessionmaker()() as s:
        row = await s.scalar(select(Patient).where(Patient.id == patient_id))
        assert row is not None
        return row.failed_verification_attempts, row.locked_until is not None


async def test_serial_wrong_guesses_lock_after_exactly_the_limit(world: World) -> None:
    """Negative control: the intended behaviour, unchanged."""
    p = world.p("Jane") if "Jane" in world.patients else next(iter(world.patients.values()))
    limit = get_settings().verification_max_attempts
    got = [await _guess(world.client, p, _wrong(p, i)) for i in range(limit + 3)]
    assert got[:limit] == ["verification_failed"] * limit
    assert got[limit:] == ["verification_locked"] * 3


async def test_concurrent_wrong_guesses_cannot_exceed_the_limit(world: World) -> None:
    p = next(iter(world.patients.values()))
    limit = get_settings().verification_max_attempts
    burst = 30
    for _round in range(4):  # the unlocked version only fails some rounds
        async with get_sessionmaker()() as s:
            await s.execute(
                update(Patient)
                .where(Patient.id == p.id)
                .values(failed_verification_attempts=0, locked_until=None)
            )
            await s.commit()
        got = Counter(
            await asyncio.gather(*[_guess(world.client, p, _wrong(p, i)) for i in range(burst)])
        )
        assert got["verification_failed"] == limit, dict(got)
        assert got["verification_locked"] == burst - limit, dict(got)
        assert await _counter(p.id) == (0, True)  # lockout set, counter reset as before


async def test_a_correct_guess_inside_a_locking_burst_is_refused(world: World) -> None:
    p = next(iter(world.patients.values()))
    guesses = [_wrong(p, i) for i in range(20)] + [p.last4]
    got = await asyncio.gather(*[_guess(world.client, p, g) for g in guesses])
    # Whichever order the requests were served in, no success may follow the lockout; and the
    # lockout is in force afterwards.
    assert (await _counter(p.id))[1] is True
    assert got.count("verification_failed") <= get_settings().verification_max_attempts
    assert await _guess(world.client, p, p.last4) == "verification_locked"


async def test_other_patients_are_not_locked_by_a_burst(world: World) -> None:
    """Clinic and patient isolation: the row lock is per patient."""
    ps = list(world.patients.values())
    a, b = ps[0], ps[1]
    await asyncio.gather(*[_guess(world.client, a, _wrong(a, i)) for i in range(15)])
    assert await _guess(world.client, b, b.last4) == "ok"
