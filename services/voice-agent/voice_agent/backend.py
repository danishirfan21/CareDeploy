"""Authenticated worker channel to the CareDeploy backend."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from voice_agent.contracts import CallContext

log = logging.getLogger("voice_agent.backend")

# Completion is the one report that must not be lost to a blip: bounded, no unbounded retry.
COMPLETE_ATTEMPTS = 4
COMPLETE_BACKOFF_SECONDS = (0.5, 1.0, 2.0)

# The claim happens before the caller hears anything, so it gets a small, bounded retry. The
# backend answers a repeated claim from the same dispatch job, so a lost response is recoverable.
CLAIM_ATTEMPTS = 4
CLAIM_BACKOFF_SECONDS = (0.5, 1.0, 2.0)


class BackendError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code = status, code

    @property
    def transient(self) -> bool:
        """Worth retrying: the server was busy or down. A 4xx (bad secret, bad body) will not
        change by asking again."""
        return self.status >= 500 or self.status == 429


class BackendClient:
    """Speaks only to ``/api/voice/worker/...``; the worker secret is attached to every call."""

    def __init__(self, http: httpx.AsyncClient, session_id: uuid.UUID, secret: str) -> None:
        self._http = http
        self._base = f"/api/voice/worker/sessions/{session_id}"
        self._headers = {"X-Voice-Worker-Secret": secret}

    async def _call(self, method: str, path: str, json: Any = None) -> Any:
        resp = await self._http.request(
            method, f"{self._base}{path}", json=json, headers=self._headers
        )
        if resp.is_success:
            return resp.json()
        detail: Any = {}
        try:
            detail = resp.json().get("detail", {})
        except ValueError:
            pass
        if isinstance(detail, dict):
            raise BackendError(
                resp.status_code, str(detail.get("code", "")), str(detail.get("message", ""))
            )
        raise BackendError(resp.status_code, "", str(detail))

    async def claim(self, room_name: str, job_id: str | None = None) -> CallContext:
        body: dict[str, Any] = {"room_name": room_name}
        if job_id:
            body["job_id"] = job_id
        return CallContext.model_validate(await self._call("POST", "/claim", body))

    async def claim_with_retry(
        self,
        room_name: str,
        job_id: str | None,
        *,
        attempts: int = CLAIM_ATTEMPTS,
        backoff: tuple[float, ...] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> CallContext:
        """Claim the call, retrying only what a retry can fix: a timeout, a connection error, a
        5xx or a 429. A definitive refusal (bad secret, wrong room, already claimed by another
        job, expired) is raised at once, and so is the last transient failure. Raises
        ``BackendError`` or ``httpx.HTTPError``."""
        delays = CLAIM_BACKOFF_SECONDS if backoff is None else backoff
        for attempt in range(attempts):
            try:
                return await self.claim(room_name, job_id)
            except BackendError as e:
                if not e.transient or attempt + 1 >= attempts:
                    raise
                log.warning("claim attempt %d failed: %s", attempt + 1, e)
            except httpx.HTTPError as e:
                if attempt + 1 >= attempts:
                    raise
                log.warning("claim attempt %d failed: %s", attempt + 1, type(e).__name__)
            await sleep(delays[min(attempt, len(delays) - 1)])
        raise AssertionError("unreachable")  # pragma: no cover

    async def send_events(self, events: list[dict[str, Any]]) -> None:
        await self._call("POST", "/events", {"events": events})

    async def send_state(self, state: dict[str, Any]) -> None:
        await self._call("PUT", "/state", {"state": state})

    async def complete(self, body: dict[str, Any]) -> dict[str, Any]:
        out = await self._call("POST", "/complete", body)
        return dict(out)

    async def complete_with_retry(
        self,
        body: dict[str, Any],
        *,
        attempts: int = COMPLETE_ATTEMPTS,
        backoff: tuple[float, ...] = COMPLETE_BACKOFF_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        budget: float | None = None,
        attempt_timeout: float | None = None,
    ) -> bool:
        """Report completion, retrying transient failures a bounded number of times. Returns
        whether the backend accepted it. A permanent refusal stops at once. The report is
        idempotent on the backend, so a retry after a lost response is safe. If every attempt
        fails the lifecycle sweep finalizes the call from the ledger.

        ``budget`` is a hard wall-clock limit for the whole call (attempts and waits), and
        ``attempt_timeout`` caps one attempt, so a hung backend cannot hold shutdown past the
        supervisor's deadline."""
        loop = asyncio.get_running_loop()
        deadline = None if budget is None else loop.time() + budget
        for attempt in range(attempts):
            remaining = None if deadline is None else deadline - loop.time()
            if remaining is not None and remaining <= 0:
                break
            limit = remaining
            if attempt_timeout is not None:
                limit = attempt_timeout if limit is None else min(limit, attempt_timeout)
            try:
                await asyncio.wait_for(self.complete(body), timeout=limit)
                return True
            except BackendError as e:
                if not e.transient:
                    log.error("completion refused permanently: %s", e)
                    return False
                log.warning("completion attempt %d failed: %s", attempt + 1, e)
            except (httpx.HTTPError, TimeoutError) as e:
                log.warning("completion attempt %d failed: %s", attempt + 1, type(e).__name__)
            if attempt + 1 < attempts:
                wait = backoff[min(attempt, len(backoff) - 1)]
                if deadline is not None:
                    wait = min(wait, max(deadline - loop.time(), 0.0))
                await sleep(wait)
        log.error("completion not delivered (%d attempts, budget %s)", attempts, budget)
        return False
