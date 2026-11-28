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

    async def claim(self, room_name: str) -> CallContext:
        return CallContext.model_validate(
            await self._call("POST", "/claim", {"room_name": room_name})
        )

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
    ) -> bool:
        """Report completion, retrying transient failures a bounded number of times. Returns
        whether the backend accepted it. A permanent refusal stops at once. The report is
        idempotent on the backend, so a retry after a lost response is safe. If every attempt
        fails the lifecycle sweep finalizes the call from the ledger."""
        for attempt in range(attempts):
            try:
                await self.complete(body)
                return True
            except BackendError as e:
                if not e.transient:
                    log.error("completion refused permanently: %s", e)
                    return False
                log.warning("completion attempt %d failed: %s", attempt + 1, e)
            except httpx.HTTPError as e:
                log.warning("completion attempt %d failed: %s", attempt + 1, type(e).__name__)
            if attempt + 1 < attempts:
                await sleep(backoff[min(attempt, len(backoff) - 1)])
        log.error("completion not delivered after %d attempts", attempts)
        return False
