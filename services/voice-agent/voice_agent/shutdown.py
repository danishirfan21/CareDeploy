"""Interpreting the reason LiveKit gives a job shutdown callback.

``JobContext.add_shutdown_callback`` calls a callback that declares a parameter as
``await callback(reason)``. The reason is a plain string chosen by the SDK or by our own
``ctx.shutdown(...)`` calls. Most reasons are how a healthy call ends (the caller left, the
operator hung up, the process was asked to stop); treating them as crashes made every normal call
look failed. Only a reason that says the job itself failed is an error.
"""

from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass

# Reasons that are an ordinary end of a call. "operator left" and the "claim refused"/"invalid
# job metadata"/"provider not configured" ones are our own ctx.shutdown() reasons: the code that
# raised them has already reported the real cause, so the callback must not add a second error.
NORMAL_REASONS = frozenset(
    {
        "room disconnected",
        "user requested",
        "operator left",
        "parent process shutdown",
        "simulation completed",
        "provider not configured",
        "invalid job metadata",
    }
)
CRASH_REASONS = frozenset({"job crashed"})
WORKER_CRASHED = "worker_crashed"


@dataclass(frozen=True)
class ShutdownVerdict:
    reason: str
    error: str | None  # None for a normal end
    lost: bool  # the transport was lost rather than closed by someone


def classify_shutdown_reason(reason: str | None) -> ShutdownVerdict:
    text = (reason or "").strip()
    key = text.lower()
    if key in CRASH_REASONS:
        return ShutdownVerdict(text, WORKER_CRASHED, lost=True)
    # Anything not recognised is recorded (it is passed along as the reason) but is not claimed to
    # be a failure: guessing "crash" is exactly the false report this module exists to prevent.
    return ShutdownVerdict(text or "unspecified", None, lost=False)


FinishFn = Callable[..., Awaitable[None]]
RecordFn = Callable[[str, dict[str, object]], None]


def make_shutdown_handler(
    finish: FinishFn, record: RecordFn | None = None
) -> Callable[[str], Coroutine[None, None, None]]:
    """The callback to register with ``ctx.add_shutdown_callback``. It takes the reason (one
    parameter, so the SDK passes it through instead of wrapping it and dropping it)."""

    async def on_shutdown(reason: str) -> None:
        verdict = classify_shutdown_reason(reason)
        if record is not None:
            record("system", {"event": "job_shutdown", "reason": verdict.reason})
        await finish(error=verdict.error, lost=verdict.lost)

    return on_shutdown
