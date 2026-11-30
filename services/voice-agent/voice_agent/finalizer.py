"""One owner for ending a call: it builds the completion report, delivers it within a deadline and
closes the HTTP client, exactly once.

Why this exists (see ``docs`` on the voice lifecycle). In LiveKit Agents 1.8.13 a started session is
closed *before* the job's shutdown callbacks run, and the ``close`` event carries no error. If the
close handler finalized the call on its own, the shutdown reason ("job crashed" and the like) would
arrive too late to matter, and a detached task would be cancelled at process exit before it could
report. So:

* the ``close`` event only *notes* that the session ended and starts a single finalization task;
* that task waits briefly for the shutdown reason, so an abnormal reason is not lost;
* the shutdown callback (and any crash handler) merges its verdict and **awaits** the same task,
  so the SDK keeps the job alive until the report was delivered or its budget ran out;
* the authoritative completion report is sent before optional telemetry, and every stage has a
  deadline so the whole thing fits inside the supervisor's 10 s ``close_timeout`` (the deadline
  that applies when the supervisor, not the job, ends the process).
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from voice_agent.shutdown import WORKER_CRASHED

log = logging.getLogger("voice_agent.finalizer")

# Sum of the stages below is 8.5 s; the supervisor's close_timeout is 10 s (LiveKit Agents 1.8.13,
# ``WorkerOptions.shutdown_process_timeout``). A full-backend outage therefore ends in "completion
# not delivered" (the stale-session sweep then finalizes from the ledger) and not in a killed
# process mid-report.
REPORT_BUDGET_SECONDS = 1.0  # building the report (no network)
COMPLETE_BUDGET_SECONDS = 6.0  # authoritative report, all attempts and waits
COMPLETE_ATTEMPT_SECONDS = 3.0  # one attempt: allows a retry inside the budget
TELEMETRY_BUDGET_SECONDS = 1.5  # final state push and event flush (optional)
# How long a closed session waits for the SDK to say why the job is ending.
REASON_GRACE_SECONDS = 3.0

BuildReport = Callable[[str | None, bool], Awaitable[dict[str, Any]]]
FallbackReport = Callable[[str | None, bool], dict[str, Any]]
Complete = Callable[[dict[str, Any], float, float], Awaitable[bool]]


class Finalizer:
    def __init__(
        self,
        *,
        build_report: BuildReport,
        fallback_report: FallbackReport,
        complete: Complete,
        drain: Callable[[], Awaitable[None]],
        close: Callable[[], Awaitable[None]],
        reason_grace: float = REASON_GRACE_SECONDS,
    ) -> None:
        self._build, self._fallback = build_report, fallback_report
        self._complete, self._drain, self._close = complete, drain, close
        self._grace = reason_grace
        self._error: str | None = None
        self._lost = False
        self._decided = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.delivered: bool | None = None

    # ------------------------------------------------------------------ verdicts -----------
    def _merge(self, error: str | None, lost: bool) -> None:
        """An abnormal verdict is never overwritten by a later normal one: the SDK's close event
        (no error) arrives before its "job crashed" reason, and the reverse must not hide a crash."""
        if error and (self._error is None or error == WORKER_CRASHED):
            self._error = error
        self._lost = self._lost or lost

    def _start(self) -> asyncio.Task[None]:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="call-finalizer")
            self._task.add_done_callback(_retrieve)
        return self._task

    def note_close(self, error: str | None) -> None:
        """The session closed (``close`` event). Does not decide the call is over: waits for the
        shutdown reason for a short grace, then finalizes."""
        self._merge(error, False)
        self._start()

    def crash(self, error: str = WORKER_CRASHED) -> None:
        """The worker's own code failed after the session started. Recorded now so no later
        normal-looking event can turn it into a successful call."""
        self._merge(error, True)

    async def finish(self, error: str | None = None, lost: bool = False) -> None:
        """Merge a verdict, finalize now, and wait until delivery was attempted. Safe to call from
        any number of places: the work runs once."""
        self._merge(error, lost)
        self._decided.set()
        await asyncio.shield(self._start())

    # ------------------------------------------------------------------ the work -----------
    async def _run(self) -> None:
        try:
            if not self._decided.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._decided.wait(), self._grace)
            await self._deliver()
        finally:
            with contextlib.suppress(Exception):
                await self._close()

    async def _deliver(self) -> None:
        error, lost = self._error, self._lost
        try:
            report = await asyncio.wait_for(self._build(error, lost), REPORT_BUDGET_SECONDS)
        except Exception:
            log.exception("building the completion report failed; sending a minimal one")
            report = self._fallback(error or "finalization_error", lost)
        try:
            self.delivered = await self._complete(
                report, COMPLETE_BUDGET_SECONDS, COMPLETE_ATTEMPT_SECONDS
            )
        except Exception:
            log.exception("completion delivery raised")
            self.delivered = False
        try:
            await asyncio.wait_for(self._drain(), TELEMETRY_BUDGET_SECONDS)
        except Exception as e:  # noqa: BLE001 - telemetry is optional
            log.warning("final telemetry skipped (%s)", type(e).__name__)


def _retrieve(task: "asyncio.Task[None]") -> None:
    """Mark the task's exception as seen so it is never reported as 'never retrieved'."""
    if not task.cancelled() and (exc := task.exception()) is not None:
        log.error("finalization task failed: %r", exc)
