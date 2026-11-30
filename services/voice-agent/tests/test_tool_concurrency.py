"""H4: tools of one LLM turn run concurrently in LiveKit Agents; stateful ones must not interleave.

Kind of test: unit, with a scripted scheduling backend that models only what
``scheduling/idempotency.py`` documents (same key, one effect; a rejected proposal cannot be
executed). Sequential runs of the same calls are the negative controls."""

import asyncio
import uuid
from collections.abc import Sequence
from typing import Any

from tests.helpers import make_ctx
from voice_agent.events import EventRecorder
from voice_agent.runtime import CallRuntime
from voice_agent.scheduling_client import ApiResult
from voice_agent.states import StateTracker, Transport
from voice_agent.tools import Toolbox, ToolResult

CONFIRM = {"caller_words": "yes, please book it"}


class _Reporter:
    async def send_events(self, events: Any) -> None:
        return None

    async def send_state(self, state: Any) -> None:
        return None


class StubClient:
    def __init__(self, confirm_delay: float = 0.05, exec_delay: float = 0.2) -> None:
        self.cd, self.ed = confirm_delay, exec_delay
        self.proposals: dict[str, str] = {}
        self.effects: dict[str, dict[str, Any]] = {}
        self.rejected: list[str] = []
        self.confirms = 0
        self.n = 0

    async def propose(self, token: str, body: dict[str, Any]) -> ApiResult:
        self.n += 1
        pid = str(uuid.UUID(int=self.n))
        self.proposals[pid] = "pending"
        return ApiResult(
            "ok",
            200,
            {
                "id": pid,
                "confirmation_token": f"ct{self.n}",
                "summary": f"Book Checkup #{self.n}",
                "expires_at": "x",
            },
        )

    async def confirm_proposal(self, token: str, pid: Any, ct: str) -> ApiResult:
        self.confirms += 1
        await asyncio.sleep(self.cd)
        if self.proposals.get(str(pid)) == "rejected":
            return ApiResult("rejected", 409, code="proposal_not_pending", message="gone")
        self.proposals[str(pid)] = "confirmed"
        return ApiResult("ok", 200, {})

    async def reject_proposal(self, token: str, pid: Any) -> ApiResult:
        self.rejected.append(str(pid))
        if self.proposals.get(str(pid)) == "pending":
            self.proposals[str(pid)] = "rejected"
        return ApiResult("ok", 200, {})

    async def execute(
        self, token: str, key: str, action: str, body: dict[str, Any], appt: Any
    ) -> ApiResult:
        await asyncio.sleep(self.ed)
        known = self.proposals.get(body["proposal_id"]) in ("confirmed", "consumed")
        if not known and key not in self.effects:
            return ApiResult(
                "rejected", 409, code="proposal_not_confirmed", message="not confirmed"
            )
        replay = key in self.effects
        self.effects.setdefault(
            key,
            {
                "appointment": {
                    "id": "ap-" + key[-4:],
                    "type_name": "Checkup",
                    "start_local": "2026-03-02T09:00:00",
                }
            },
        )
        self.proposals[body["proposal_id"]] = "consumed"
        return ApiResult("ok", 200, self.effects[key], operation_id="op-" + key[-4:], replay=replay)


async def fresh() -> tuple[StubClient, Toolbox, StateTracker]:
    ctx = make_ctx()
    cl = StubClient()
    rec = EventRecorder(_Reporter())
    tr = StateTracker()
    box = Toolbox(ctx, cl, rec, tr)  # type: ignore[arg-type]
    rt = CallRuntime(ctx, box, rec, tr)
    rt.on_transport(Transport.CONNECTED)
    rt.on_agent_state("listening")
    box._auth = "tok"
    box.patient_id = uuid.uuid4()
    box.patient_name = "Jane Synthetic"
    t = ctx.config.appointment_types[0]
    box.slots["S1"] = {
        "start_at": "2026-03-02T15:00:00+00:00",
        "start_local": "2026-03-02T09:00:00",
        "type_id": str(t.id),
        "type_name": t.name,
    }
    r = await box.call("propose_booking", {"appointment_type": "Checkup", "slot_ref": "S1"})
    assert r.ok, r
    box.note_user_turn("yes, please book it")
    return cl, box, tr


def codes(results: Sequence[ToolResult]) -> list[str]:
    return [r.code or r.status for r in results]


async def test_parallel_confirms_commit_once_and_neither_is_an_internal_error() -> None:
    """Was: the second confirm hit an invalid state transition and answered internal_error."""
    cl, box, _ = await fresh()
    res = await asyncio.gather(
        box.call("confirm_operation", CONFIRM), box.call("confirm_operation", CONFIRM)
    )
    assert len(cl.effects) == 1 and box.metrics.committed == 1 and cl.confirms == 1
    assert sorted(r.status for r in res) == ["committed", "ok"]
    assert "internal_error" not in codes(res)
    assert next(r for r in res if r.status == "ok").code == "already_committed"


async def test_sequential_confirms_negative_control() -> None:
    cl, box, _ = await fresh()
    first = await box.call("confirm_operation", CONFIRM)
    second = await box.call("confirm_operation", CONFIRM)
    assert first.status == "committed" and second.code == "nothing_to_confirm"
    assert len(cl.effects) == 1


async def test_proposal_created_while_another_executes_leaves_no_orphan() -> None:
    """Was: B was proposed, then A's commit cleared pending, leaving B unknown to the toolbox but
    pending in the backend, so a later 'yes' had nothing to confirm."""
    cl, box, _ = await fresh()
    c = asyncio.create_task(box.call("confirm_operation", CONFIRM))
    await asyncio.sleep(0.12)  # A is executing now
    b = await box.call("propose_booking", {"appointment_type": "Checkup", "slot_ref": "S1"})
    a = await c
    assert a.status == "committed" and b.ok
    assert box.pending is not None and box.pending.summary == "Book Checkup #2"
    box.note_user_turn("yes, book the second one too")
    after = await box.call("confirm_operation", {"caller_words": "yes, book the second one too"})
    assert after.status == "committed" and len(cl.effects) == 2


async def test_withdraw_during_execute_does_not_claim_nothing_changed() -> None:
    """Was: 'withdrawn; nothing was changed' while the booking committed a moment later."""
    cl, box, _ = await fresh()
    c = asyncio.create_task(box.call("confirm_operation", CONFIRM))
    await asyncio.sleep(0.12)
    w = await box.call("withdraw_pending_proposal", {"reason": "changed my mind"})
    a = await c
    assert a.status == "committed" and len(cl.effects) == 1
    assert w.code == "already_committed" and "nothing was changed" not in w.message.lower()


async def test_withdraw_before_confirm_still_withdraws() -> None:
    """Negative control: with no commit in between the old truthful answer is unchanged."""
    cl, box, _ = await fresh()
    w = await box.call("withdraw_pending_proposal", {"reason": "changed my mind"})
    assert w.ok and "withdrawn" in w.message and box.pending is None
    assert len(cl.effects) == 0 and cl.rejected


async def test_other_sessions_are_not_blocked_by_a_slow_confirm() -> None:
    slow_cl, slow_box, _ = await fresh()
    slow_cl.ed = 1.0
    _, other_box, _ = await fresh()
    c = asyncio.create_task(slow_box.call("confirm_operation", CONFIRM))
    await asyncio.sleep(0.1)
    t = asyncio.get_running_loop().time()
    r = await other_box.call("confirm_operation", CONFIRM)
    assert r.status == "committed" and asyncio.get_running_loop().time() - t < 0.6
    c.cancel()
    await asyncio.gather(c, return_exceptions=True)


async def test_read_only_lookup_is_not_queued_behind_a_confirm() -> None:
    cl, box, _ = await fresh()
    cl.ed = 0.5
    c = asyncio.create_task(box.call("confirm_operation", CONFIRM))
    await asyncio.sleep(0.1)
    t = asyncio.get_running_loop().time()
    r = await box.call("get_clinic_information", {"topic": "hours"})
    assert asyncio.get_running_loop().time() - t < 0.3 and r.status in (
        "ok",
        "error",
        "needs_input",
    )
    await c
