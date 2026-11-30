"""H3 and H2 at the transport layer. Kind of test: scripted HTTP (httpx.MockTransport)."""

import asyncio
import json
import time
import uuid
from typing import Any

import httpx
import pytest

from tests.helpers import make_ctx
from voice_agent.backend import BackendClient, BackendError


def backend(handler: Any) -> BackendClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://api")
    return BackendClient(http, uuid.uuid4(), "secret")


async def _no_sleep(_: float) -> None:
    return None


def _ctx_json() -> dict[str, Any]:
    out: dict[str, Any] = json.loads(make_ctx().model_dump_json())
    return out


async def test_claim_sends_the_job_id() -> None:
    seen: list[dict[str, Any]] = []

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(200, json=_ctx_json())

    await backend(h).claim_with_retry("call-x", "job-1", sleep=_no_sleep)
    assert seen == [{"room_name": "call-x", "job_id": "job-1"}]


async def test_timeout_before_commit_is_retried() -> None:
    n = {"i": 0}

    def h(req: httpx.Request) -> httpx.Response:
        n["i"] += 1
        if n["i"] < 3:
            raise httpx.ConnectTimeout("lost")
        return httpx.Response(200, json=_ctx_json())

    await backend(h).claim_with_retry("call-x", "job-1", sleep=_no_sleep)
    assert n["i"] == 3


async def test_response_lost_after_commit_is_recovered_by_the_same_job_retry() -> None:
    claimed: dict[str, str] = {}

    def h(req: httpx.Request) -> httpx.Response:
        job = json.loads(req.content)["job_id"]
        if claimed and claimed["job"] != job:
            return httpx.Response(409, json={"detail": {"code": "session_not_claimable"}})
        first = not claimed
        claimed["job"] = job
        if first:
            raise httpx.ReadTimeout("response lost after the commit")
        return httpx.Response(200, json=_ctx_json())

    ctx = await backend(h).claim_with_retry("call-x", "job-1", sleep=_no_sleep)
    assert ctx is not None and claimed["job"] == "job-1"


async def test_503_is_retried_then_gives_up_with_the_backend_error() -> None:
    n = {"i": 0}

    def h(req: httpx.Request) -> httpx.Response:
        n["i"] += 1
        return httpx.Response(503, json={"detail": {"code": "unavailable"}})

    with pytest.raises(BackendError) as e:
        await backend(h).claim_with_retry("call-x", "j", attempts=3, sleep=_no_sleep)
    assert e.value.status == 503 and n["i"] == 3


@pytest.mark.parametrize(
    "status,code", [(401, "x"), (403, "room_mismatch"), (409, "session_not_claimable")]
)
async def test_definitive_refusals_are_not_retried(status: int, code: str) -> None:
    """Duplicate dispatch (409), wrong room (403) and a bad secret (401) cannot be fixed by asking
    again; retrying them would only hide the refusal."""
    n = {"i": 0}

    def h(req: httpx.Request) -> httpx.Response:
        n["i"] += 1
        return httpx.Response(status, json={"detail": {"code": code}})

    with pytest.raises(BackendError):
        await backend(h).claim_with_retry("call-x", "j", sleep=_no_sleep)
    assert n["i"] == 1


async def test_exhausted_transport_failures_raise_the_http_error() -> None:
    def h(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(httpx.ConnectError):
        await backend(h).claim_with_retry("call-x", "j", attempts=2, sleep=_no_sleep)


async def test_completion_stays_inside_its_budget_against_a_hung_backend() -> None:
    """H2: the old path took about 51 s against a backend that never answered."""

    async def h(req: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200, json={})

    t = time.monotonic()
    ok = await backend(h).complete_with_retry(
        {"status": "completed"}, budget=0.4, attempt_timeout=0.15
    )
    assert ok is False and time.monotonic() - t < 1.0


async def test_budgeted_completion_still_retries_a_transient_failure() -> None:
    n = {"i": 0}

    def h(req: httpx.Request) -> httpx.Response:
        n["i"] += 1
        return httpx.Response(503 if n["i"] == 1 else 200, json={"detail": {}})

    ok = await backend(h).complete_with_retry(
        {"status": "completed"}, budget=2.0, attempt_timeout=1.0, backoff=(0.01,)
    )
    assert ok is True and n["i"] == 2
