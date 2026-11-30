# Voice session lifecycle

## Call session status

`created` -> `active` -> `completed` | `failed`, or `created` -> `abandoned` | `failed`.

| Event | Result |
| --- | --- |
| Browser `POST /api/clinics/{id}/voice/sessions` | `created`. 503 `voice_not_configured` (lists the missing variables) if LiveKit settings are absent; 409 `clinic_not_configured` if the clinic has no published version; 409 `no_active_deployment` if a version is published but none has been evaluated and promoted (M5); 404 for an unknown clinic. |
| Worker claim | `active`, `started_at` set. One claim per session. |
| Browser end before the worker claimed | `abandoned`, or `failed` with `error=connection_failed`. `microphone_denied` records `abandoned` with that error. |
| Browser end while active | `completed`, `ended_by=browser`. The worker may still add its outcome. |
| Worker complete | Outcome, summary, operation ids, metrics and usage stored; secrets scrubbed. |
| Session not claimed within the token lifetime | `abandoned` on the next claim attempt (`session_expired`). |

## Three separate state models

These are deliberately independent, so a lost audio connection never silently cancels or commits a scheduling change.

- **Transport:** `connecting`, `connected`, `reconnecting`, `disconnected`, `failed`.
- **Conversation:** `connecting`, `ready`, `listening`, `thinking`, `speaking`, `waiting_for_clarification`, `waiting_for_verification`, `awaiting_confirmation`, `executing_tool`, `recovering`, `escalated`, `completed`, `disconnected`. The overlay phases (verification, confirmation, executing, escalated, recovering) are not overwritten by listening/thinking/speaking flips.
- **Operation:** `none`, `availability_shown`, `verified`, `proposed`, `confirmed`, `executing`, `committed`, `rejected`, `unknown`, `invalidated`.

Illegal transitions raise `InvalidTransition` (see `voice_agent/states.py`). A transport disconnect does not touch the operation state: an operation that was executing stays `executing` or becomes `unknown` and is reconciled by its idempotency key.

## Event flow

1. The worker records events locally with a monotonically increasing `seq` and a stable `event_id`, and flushes them in batches with retry.
2. The backend stores them with `UNIQUE(call_session_id, event_id)` and `ON CONFLICT DO NOTHING`, so retries are harmless. Order is by `seq`.
3. Only finalized speech becomes a transcript event. Interim caller text travels in `live_state.interim_user` and is never stored as an event. An interrupted agent turn is stored with the text actually spoken and `interrupted=true`.
4. The browser polls `GET /api/voice/sessions/{id}` (state) and `.../events?after_seq=` (log).

## Failure handling

| Failure | Behavior |
| --- | --- |
| Microphone denied | Call ends, clear message, session `abandoned` (`microphone_denied`). |
| Cannot connect to LiveKit | Session `failed` (`connection_failed`), retry available. |
| No worker picks up within 30 s | Browser ends the call and says the agent did not join. |
| Browser connection lost mid-call | Call is ended and the message says so. Confirmed changes remain in the call details. |
| Worker loses the browser | Worker records `operator_disconnected` and finishes the call. |
| Provider error | Recorded as an `error` event; the conversation moves to `recovering` if recoverable, otherwise the call fails with a reason. |
| Backend unreachable for events | Events stay queued and are retried; the call outcome records `event_flush_failures`. |
| Scheduling timeout or 5xx during a change | Treated as unknown, reconciled with the same idempotency key. See [voice-tools.md](voice-tools.md). |

## Deployment pinning and classification (M5)

- A new session uses the clinic's **active deployment**, not the latest published version, and stores `config_version` and `deployment_id`. The worker claim returns the stored version, so promotions and rollbacks never change a call already in progress.
- When a session reaches a terminal state, its outcome is classified from persisted evidence (the scheduling ledger, status and events) into `completed`, `escalated`, `failed`, `abandoned`, `interrupted` or `unknown`. Sessions that have not ended have no class. See [operations.md](operations.md).

## Lifecycle reliability repair (F1, F2, F3, F4, F6, F12)

Local, deterministic evidence only. None of this was exercised against a real LiveKit server, a real worker crash or real browser audio; see VD-21 to VD-23 in [verification-debt.md](verification-debt.md).

### Readiness stages (F4)

A worker claim says nothing about audio. The Playground derives, in the frontend (`apps/web/src/lib/voice/readiness.ts`), from the backend status, transport events and worker live state: `session_created` -> `worker_claimed` -> `agent_joined` -> `media_ready` -> `conversation_active` -> `completed` | `failed`. The call goes live only when the agent participant has joined the room; the 30 s agent-join timeout stays armed after a claim until then (with different wording if claimed but never joined). The stages are not stored by the backend.

- **Reproduction:** claim the session and never join the agent: the old UI showed an active call and cancelled the join timeout.
- **Root cause:** the UI treated backend `active` (a worker claim) as "agent ready" and disarmed the timeout.
- **Fix:** `deriveReadiness`, `agentJoined` tracked from the transport, timeout kept armed.
- **Evidence:** Playwright "a worker claim alone does not make the call live" (the test transport holds the agent back).
- **Uncertainty:** the join signal comes from the SDK participant kind; media actually flowing is not measured.

### Shutdown reasons (F1)

`JobContext.add_shutdown_callback` (livekit-agents 1.8.13) passes the reason only to a callback that declares a parameter; a zero-argument callback is wrapped and the reason is dropped. The worker now registers `async def on_shutdown(reason)` (`voice_agent/shutdown.py`) directly after the claim.

- **Reproduction:** the previous callback reported every shutdown, including "room disconnected", as a crash.
- **Root cause:** the reason was discarded and a fixed error recorded.
- **Fix:** normal reasons (room disconnected, user requested, operator left, parent process shutdown, simulation completed, our own claim and config refusals) record no error. Only `"job crashed"` is a failure (`worker_crashed`, transport lost). An unrecognised reason is recorded but not claimed to be a failure. A failure before registration goes through a fallback failed report; post-claim setup errors report `worker_setup_failed`.
- **Evidence:** `services/voice-agent/tests/test_shutdown.py` registers through the real `JobContext.add_shutdown_callback` and checks the reason arrives.
- **Uncertainty:** the "job crashed" string and the kill path come from the installed SDK source; a real crash was not triggered.

### Completion race, missing completion and stale sessions (F2, F3)

- **Reproduction:** browser end and worker complete concurrently: the later write overwrote the other's status, so a booking that succeeded could be recorded as failed. A worker killed after booking left the session `active` forever.
- **Root cause:** an unlocked read-modify-write on `call_sessions`, no completion bookkeeping, no stale-session handling.
- **Fix:** end, claim, event ingest, state push and complete lock the row (`SELECT ... FOR UPDATE`). `worker_completed_at` (migration 0007) makes completion idempotent: a duplicate only merges operation ids. A ledger success overrides a failed or generic-error outcome (the error is kept in `metrics.worker_error`). Operations link to a call by recorded ids, by tool "finished" events and by the idempotency-key prefix `voice-<first 8 of session id>-`, so the ledger is found even if the worker died. The worker retries completion a bounded 4 times (0.5, 1, 2 s backoff) and re-pushes live state every 15 s as a heartbeat.
- **Stale sweep:** `finalize_stale` (`app/ops/lifecycle.py`) runs lazily on session read, session create and call list/detail, under `FOR UPDATE SKIP LOCKED` so concurrent sweeps do not collide. An active session silent for `VOICE_STALE_SECONDS` (default 90) becomes `completed` if the ledger shows a success, else `failed` (`worker_lost`, `ended_by=system`). Unclaimed sessions past the token window plus 5 minutes become `abandoned`. A late worker completion supersedes a system finalization. There is no background loop: if nobody reads, nothing is swept until someone does.
- **Evidence:** `apps/api/tests/test_voice_lifecycle.py` (17 tests: both orders, a locked interleaving, concurrent calls, duplicates, crash after booking, disconnect before and after worker completion, stale cases, SKIP LOCKED, flaky and down completion endpoint), `services/voice-agent/tests/test_completion_retry.py`, the 0007 migration test.
- **Uncertainty:** timing is tested with a controllable clock and PostgreSQL row locks, not real worker deaths. The new regression tests were reasoned to fail against the old code; each was not re-run against it.

### Phase 4/5 reliability repairs (H1-H6, H9)

Source-level verification only: every item below is tested with fakes, a controllable clock and PostgreSQL, not with a real LiveKit server or worker.

- **H1/H2 finalization and shutdown.** The `close` event fires before shutdown callbacks and the callbacks have no timeout, so a hung report could exceed the supervisor's 10 s `close_timeout`. One finalizer task now owns the final report: it waits up to 3 s for the shutdown reason, a crash dominates a later normal verdict, and the budgets are report 1.0 s, completion 6.0 s (3.0 s per attempt), telemetry 1.5 s, 8.5 s in total. Completion is sent before telemetry. Tests: `test_finalizer.py`, `test_worker_lifecycle.py`.
- **H3 claim retry.** The worker sends `ctx.job.id`; the API stores `worker_job_id` (migration 0008). A repeated claim from the same job on an `active`, not-completed session returns the same answer; a different room is 403, anything else 409. Only 5xx, 429 and transport errors are retried. Tests: `test_voice_claim.py`, `test_claim_retry.py`.
- **H4 tool concurrency.** Tools in one LLM turn run concurrently. One lock per `Toolbox` serializes the stateful tools; the read-only clinic and availability tools are not queued. A confirm or withdraw that waited while a commit landed answers `already_committed`. Tests: `test_tool_concurrency.py`.
- **H5 lockout accounting.** `verify_patient` reads the patient row `FOR UPDATE`, so concurrent wrong attempts cannot all pass the counter check. Tests: `test_verification_concurrency.py`.
- **H6 data handling.** See [data-retention.md](data-retention.md).
- **H9 end time.** When the sweep ends a silent call it uses the last heartbeat as `ended_at`, sets `end_estimated=true` (migration 0009) and the duration is measured to that time, so a sweep an hour late no longer reports an hour of call. A late worker completion replaces status, outcome and error but keeps the estimated end. `PUT /state` on an ended call is rejected (409 `session_ended`); `POST /events` on an ended call is accepted for audit (append-only, deduplicated, scrubbed) and changes nothing else. An unclaimed session that is abandoned has no duration. Booking outcomes from the ledger stay authoritative. Tests: `test_call_end_time.py`.

### Patient lookup (F6)

- **Reproduction:** `GET /patients?name=%` returned every patient, and the route needed no credentials.
- **Root cause:** user input went into a LIKE pattern unescaped, and there was no caller check.
- **Fix:** `autoescape=True` on name and phone matching; blank searches rejected; the route requires the worker secret (`X-Voice-Worker-Secret`: 401 wrong or missing, 503 if the server has none configured). The browser never holds the secret: the dev console calls `/dev-api/patients`, a Next route handler that reads the server-only `CAREDEPLOY_DEV_WORKER_SECRET`, and answers 404 in a production build unless dev pages are enabled.
- **Evidence:** `test_scheduling_api.py` (anonymous, wrong secret, no secret, `%` and `_` probes, cross-clinic, valid lookup), and the Playwright proxy test (no secret in browser requests, API anonymous 401).
- **Uncertainty:** a shared static secret is a development mechanism, not production-grade access control, and no such claim is made.

### Browser audio (F12)

- **Reproduction:** a browser that blocks autoplay gave a silent agent with no indication.
- **Root cause:** the adapter ignored the SDK's playback-status event and offered no gesture to unblock.
- **Fix:** `RoomEvent.AudioPlaybackStatusChanged` drives `audio_playback`; an Enable audio button calls `room.startAudio()` from a click and reports success or failure; listeners and audio elements are removed on disconnect, with one element per track sid.
- **Evidence:** `apps/web/e2e/livekit-transport.spec.ts` (a stand-in Room emitting the SDK's real event names), and Playwright blocked, enable and failed-retry tests with the test transport.
- **Uncertainty:** no real autoplay block was triggered and no audio was heard.
