"""Call lifecycle: the single place that finishes a call session and reconciles it with the ledger.

Three actors can end a call, in any order: the browser (``/end``), the worker (``/complete``) and
the stale-session sweep below. Callers hold a row lock on the session (``SELECT ... FOR UPDATE``)
for the whole read-modify-commit, so the actors serialize and none can overwrite another's
accurate result with stale data.

The sweep is the backstop for a worker that died without reporting. It is not a background loop:
it runs on demand (reads of a session, creating a session, listing calls), is bounded by a row
limit, and coordinates through the database (``FOR UPDATE SKIP LOCKED``), so it is safe with many
API processes and needs no browser to stay connected.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CallSession, Operation
from app.ops import classify as cl

TERMINAL = {"completed", "failed", "abandoned"}
CREATED_GRACE = timedelta(minutes=5)  # same grace the worker claim allows after token expiry
RECONCILE_WINDOW = timedelta(days=1)
WORKER_LOST = "worker_lost"


def idempotency_prefix(session_id: uuid.UUID) -> str:
    """Scheduling proposals made on a call carry ``voice-{session[:8]}-{proposal}`` keys. That ties
    an operation to its call even if the worker died before reporting it."""
    return f"voice-{str(session_id)[:8]}-"


async def ledger_for(db: AsyncSession, cs: CallSession) -> list[Operation]:
    """Operations this call made: the ones the worker reported plus any in the same clinic whose
    idempotency key names this call. The second set is what survives a worker crash."""
    ids: list[uuid.UUID] = []
    for raw in cs.operation_ids or []:
        try:
            ids.append(uuid.UUID(str(raw)))
        except ValueError:
            continue
    by_key = Operation.idempotency_key.startswith(idempotency_prefix(cs.id), autoescape=True)
    cond = or_(Operation.id.in_(ids), by_key) if ids else by_key
    rows = (
        await db.scalars(
            select(Operation)
            .where(Operation.clinic_id == cs.clinic_id, cond)
            .order_by(Operation.created_at)
        )
    ).all()
    return list(rows)


def ended_live_state(live: dict[str, Any] | None) -> dict[str, Any]:
    """Live state of a call that is over. Interim caller speech is held only while the call is live
    (it is partial, unconfirmed text and may be a date of birth or phone number mid-sentence), so it
    is cleared the moment the call ends by any finisher."""
    return {**(live or {}), "interim_user": "", "ended": True}


def finish(
    cs: CallSession,
    status: str,
    now: datetime,
    ended_by: str,
    outcome: str | None = None,
    *,
    ended_at: datetime | None = None,
    estimated: bool = False,
) -> bool:
    """Move a live call to a terminal status once. Returns False (and changes nothing) if it has
    already ended, which is what makes every finisher idempotent.

    ``now`` is when this finisher ran. ``ended_at`` is when the call actually ended, if that is
    known to differ (the sweep passes the last time the worker was heard from, with
    ``estimated=True``): the duration is measured to it, never to the moment of detection."""
    if cs.status in TERMINAL:
        return False
    begin = cs.started_at or cs.created_at
    end = ended_at or now
    cs.status = status
    cs.ended_at = end
    cs.end_estimated = estimated
    cs.live_state = ended_live_state(cs.live_state)
    cs.ended_by = ended_by
    # A call nobody ever started has no duration to report; it was abandoned, not held.
    cs.duration_seconds = (
        None
        if estimated and cs.started_at is None
        else round(max((end - begin).total_seconds(), 0.0), 3)
    )
    if outcome and not cs.outcome:
        cs.outcome = outcome
    return True


def link_operation_ids(cs: CallSession, ids: list[str]) -> bool:
    merged = list(dict.fromkeys([*(cs.operation_ids or []), *ids]))
    if merged == list(cs.operation_ids or []):
        return False
    cs.operation_ids = merged
    return True


async def classify_session(db: AsyncSession, cs: CallSession, now: datetime | None = None) -> None:
    """Set the verified classification from the call record and the ledger. Does not commit.
    Safe to repeat: a finished call is reclassified from the same evidence. It also records the
    ledger operations it found, so the call keeps its link to them."""
    ops = await ledger_for(db, cs)
    link_operation_ids(cs, [str(o.id) for o in ops])
    result = cl.classify(
        status=cs.status,
        outcome=cs.outcome,
        escalation_reason=cs.escalation_reason,
        error=cs.error,
        transport_lost=bool((cs.metrics or {}).get("transport_lost")),
        ops=[cl.LedgerOp(str(o.id), o.operation_type, o.status) for o in ops],
    )
    cs.outcome_class = result.outcome_class
    cs.task_type = result.task_type
    cs.classified_at = now or datetime.now(UTC)


def _last_seen(cs: CallSession, now: datetime) -> datetime:
    """Last time the worker was known to be alive, kept within [start of call, now]."""
    start = cs.started_at or cs.created_at
    seen = cs.live_state_at or start
    return min(max(seen, start), now)


async def finalize_stale(
    db: AsyncSession,
    now: datetime,
    *,
    stale_seconds: int,
    clinic_id: uuid.UUID | None = None,
    session_id: uuid.UUID | None = None,
    limit: int = 25,
) -> int:
    """Finalize calls whose worker went silent, and reconcile browser-ended calls with the ledger.
    Commits. Returns how many sessions changed.

    * active and silent past ``stale_seconds``: the worker died (or never reached its first state
      push). Outcome comes from the ledger: a succeeded operation means the call completed, a
      processing one is left ``unknown``, no evidence is a ``failed`` call with ``worker_lost``.
    * created and past its token window: nobody ever claimed it; ``abandoned``.
    * ended by the browser or the sweep without a worker report: reclassified from the ledger, so
      an operation committed after the browser hung up is not lost.
    """
    stale_before = now - timedelta(seconds=stale_seconds)
    stmt = select(CallSession).where(
        or_(
            and_(
                CallSession.status == "active",
                func.coalesce(CallSession.live_state_at, CallSession.started_at) < stale_before,
            ),
            and_(
                CallSession.status == "created",
                CallSession.token_expires_at + CREATED_GRACE < now,
            ),
            and_(
                CallSession.status.in_(TERMINAL),
                CallSession.worker_completed_at.is_(None),
                CallSession.ended_at > now - RECONCILE_WINDOW,
                CallSession.ended_at < stale_before,
            ),
        )
    )
    if clinic_id is not None:
        stmt = stmt.where(CallSession.clinic_id == clinic_id)
    if session_id is not None:
        stmt = stmt.where(CallSession.id == session_id)
    rows = (
        await db.scalars(
            stmt.order_by(CallSession.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
    ).all()
    changed = 0
    for cs in rows:
        before = (cs.status, cs.outcome_class, cs.error, len(cs.operation_ids or []))
        if cs.status == "created":
            finish(cs, "abandoned", now, "system", estimated=True)
        elif cs.status == "active":
            ops = await ledger_for(db, cs)
            # The sweep did not see the call end. The last sign of life is the best evidence of
            # when it did, and it is flagged as an estimate; "now" would count the whole silent
            # gap as call time.
            last_seen = _last_seen(cs, now)
            if any(o.status == "succeeded" for o in ops):
                finish(cs, "completed", now, "system", ended_at=last_seen, estimated=True)
            else:
                finish(cs, "failed", now, "system", ended_at=last_seen, estimated=True)
                cs.error = cs.error or WORKER_LOST
            cs.metrics = {**(cs.metrics or {}), "finalized_by": "lifecycle_sweep"}
            cs.live_state = ended_live_state(cs.live_state)
        await classify_session(db, cs, now)
        if before != (cs.status, cs.outcome_class, cs.error, len(cs.operation_ids or [])):
            changed += 1
    await db.commit()
    return changed
