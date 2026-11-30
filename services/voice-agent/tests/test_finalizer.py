"""H1/H2: one owner for finalization. Kind of test: unit, with scripted collaborators (no network).

Each test names the Phase 3 reproduction it keeps."""

import asyncio
import gc
from typing import Any

import pytest

from voice_agent import finalizer as fz
from voice_agent.finalizer import Finalizer
from voice_agent.shutdown import make_shutdown_handler


class Harness:
    def __init__(
        self,
        *,
        complete_delay: float = 0.0,
        build_raises: bool = False,
        complete_raises: bool = False,
        drain_delay: float = 0.0,
        grace: float = 0.05,
    ) -> None:
        self.reports: list[dict[str, Any]] = []
        self.order: list[str] = []
        self.closed = 0

        async def build(error: str | None, lost: bool) -> dict[str, Any]:
            if build_raises:
                raise RuntimeError("serialisation bug")
            return {"status": "failed" if error else "completed", "error": error, "lost": lost}

        def fallback(error: str | None, lost: bool) -> dict[str, Any]:
            return {"status": "failed", "error": error, "lost": lost, "minimal": True}

        async def complete(report: dict[str, Any], budget: float, attempt: float) -> bool:
            self.order.append("complete")
            await asyncio.sleep(complete_delay)
            if complete_raises:
                raise RuntimeError("boom")
            self.reports.append(report)
            return True

        async def drain() -> None:
            self.order.append("drain")
            await asyncio.sleep(drain_delay)

        async def close() -> None:
            self.closed += 1

        self.fin = Finalizer(
            build_report=build,
            fallback_report=fallback,
            complete=complete,
            drain=drain,
            close=close,
            reason_grace=grace,
        )


async def test_slow_completion_is_awaited_not_cancelled_at_exit() -> None:
    """H1a: the old detached task was cancelled at process exit while the API was still working."""
    h = Harness(complete_delay=0.3)
    h.fin.note_close(None)  # SDK closes the session first
    await h.fin.finish()  # then the shutdown callback awaits the same work
    assert h.fin.delivered is True and h.reports[0]["status"] == "completed"
    assert h.closed == 1


async def test_crash_reason_after_a_clean_close_event_is_not_lost() -> None:
    """H1b: close(error=None) arrives before reason 'job crashed'; it must not win."""
    h = Harness()
    h.fin.note_close(None)
    await make_shutdown_handler(h.fin.finish)("job crashed")
    assert h.reports[0]["status"] == "failed" and h.reports[0]["error"] == "worker_crashed"
    assert h.reports[0]["lost"] is True


async def test_noted_crash_survives_a_later_normal_shutdown_reason() -> None:
    h = Harness()
    h.fin.crash()
    h.fin.note_close(None)
    await make_shutdown_handler(h.fin.finish)("room disconnected")
    assert h.reports[0]["error"] == "worker_crashed"


async def test_normal_end_stays_a_successful_call() -> None:
    """Negative control: a healthy call is not turned into a failure."""
    h = Harness()
    h.fin.note_close(None)
    await make_shutdown_handler(h.fin.finish)("room disconnected")
    assert h.reports[0]["status"] == "completed" and h.reports[0]["error"] is None


async def test_close_without_any_reason_still_finalizes_after_the_grace() -> None:
    h = Harness(grace=0.05)
    h.fin.note_close(None)
    await asyncio.sleep(0.3)
    assert h.fin.delivered is True and h.closed == 1


async def test_finalization_runs_once_however_often_it_is_requested() -> None:
    h = Harness()
    h.fin.note_close(None)
    await asyncio.gather(h.fin.finish(), h.fin.finish(error="x"), h.fin.finish())
    assert len(h.reports) == 1 and h.closed == 1


async def test_report_builder_failure_still_sends_a_minimal_report() -> None:
    """H1c: runtime.finish raising used to mean no report at all."""
    h = Harness(build_raises=True)
    h.fin.note_close(None)
    await h.fin.finish()
    assert h.reports[0]["minimal"] is True and h.reports[0]["error"] == "finalization_error"


async def test_delivery_failure_does_not_raise_and_still_closes() -> None:
    h = Harness(complete_raises=True)
    await h.fin.finish()
    assert h.fin.delivered is False and h.closed == 1


async def test_no_unretrieved_task_exception() -> None:
    loop = asyncio.get_running_loop()
    seen: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _l, c: seen.append(c))
    h = Harness(build_raises=True, complete_raises=True)
    h.fin.note_close(None)
    await h.fin.finish()
    gc.collect()
    await asyncio.sleep(0)
    assert seen == []


async def test_authoritative_report_is_sent_before_optional_telemetry() -> None:
    h = Harness()
    await h.fin.finish()
    assert h.order == ["complete", "drain"]


async def test_hung_telemetry_cannot_delay_shutdown_past_its_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H2: telemetry is optional and bounded; the report was already delivered."""
    monkeypatch.setattr(fz, "TELEMETRY_BUDGET_SECONDS", 0.1)
    h = Harness(drain_delay=30)
    t = asyncio.get_running_loop().time()
    await h.fin.finish()
    assert asyncio.get_running_loop().time() - t < 1.0
    assert h.fin.delivered is True


def test_stage_budgets_fit_inside_the_supervisor_close_timeout() -> None:
    """H2: LiveKit Agents 1.8.13 kills the process 10 s after a supervisor-initiated shutdown."""
    total = fz.REPORT_BUDGET_SECONDS + fz.COMPLETE_BUDGET_SECONDS + fz.TELEMETRY_BUDGET_SECONDS
    assert total < 10.0
    assert fz.COMPLETE_ATTEMPT_SECONDS * 2 <= fz.COMPLETE_BUDGET_SECONDS  # room for one retry
