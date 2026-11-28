# Verification matrix

What has actually been verified, by what, and what has not. Statuses are **Passed**, **Failed**, **Blocked** (cannot run here) and **Not Run**. A blocked or unrun item is never upgraded by inference: passing simulated tests does not verify live speech.

Date of last update: 2026-11-29. Evidence references are test files or documents in this repository.

| Category | Status | Evidence | Notes |
| --- | --- | --- | --- |
| Backend logic (scheduling, policy, idempotency, tenancy) | Passed | `apps/api/tests/` (full suite recorded in `implementation-status.md`) | Includes contention test for the VD-09 deadlock fix. |
| Database (migrations, constraints, append-only history) | Passed | `tests/test_migrations.py`, `tests/test_lifecycle.py` | Local PostgreSQL 17 only; hosted databases not tested. |
| Frontend (lint, types, format, build, component behavior) | Passed | `npm run lint/typecheck/format:check/build` | Results in `implementation-status.md`. |
| Browser end to end (Playwright) | Passed | `apps/web/e2e/` | Chromium on one machine; also runs in CI. |
| Scheduling under concurrency | Passed | `tests/test_scheduling_reliability.py` | A regression guard, not a proof of no other rare failure. |
| Evaluations (21 scenarios, mutation tests) | Passed | `tests/test_evals_runner.py`, `evals/scenarios/` | Workflow simulation only. No model-driven (Mode B) run. Cancellation window covered by EVAL-021 (mutation-tested). |
| Deployment controls (readiness, promote, rollback, history) | Passed | `tests/test_deployments.py`, `tests/test_lifecycle.py` | Promotion moves an internal pointer; nothing is deployed externally. |
| Voice transport (token, session, worker channel, events) | Passed | `tests/test_voice_sessions.py`, `services/voice-agent/tests/` | No audio, no LiveKit server. |
| Speech recognition | Not Run | `live-voice-test-plan.md` TEST-02 | Needs credentials. |
| Speech synthesis | Not Run | `live-voice-test-plan.md` TEST-03 | Needs credentials. |
| Agent reasoning (real LLM) | Not Run | `live-voice-test-plan.md` TEST-04..06 | Instructions are unit-tested for content only. |
| Interruption (barge-in) | Not Run | `live-voice-test-plan.md` TEST-07 | Synthetic playback would not verify acoustic barge-in. |
| Multi-clinic voice | Not Run | `live-voice-test-plan.md` TEST-08 | Multi-clinic scheduling and config isolation are tested without voice. |
| Emergency guidance (VD-12) | Partial | `services/voice-agent/tests/test_instructions.py`, EVAL-020 | Instruction content and tool restrictions verified; the model's behavior is not. |
| CI | Passed | `.github/workflows/ci.yml`; GitHub Actions run on commit 8111064 | The first run (f50b880) failed in the frontend job: `LayoutProps` was missing on a clean checkout because typecheck ran before Next generated route types. Fixed with `next typegen` in the typecheck script; all six jobs then passed. Earlier M2.5 to M5 runs also failed, under the old workflow. Live voice tests are not part of CI. |
| Docker Compose | Not Run | `docker-compose.yml` | Statically reviewed; Docker is unavailable on the development machine. |
| Clean setup on a fresh machine | Not Run | `README.md` | Commands follow the same steps used locally; not replayed on a clean host. |
| Voice lifecycle reliability (F1-F4, F6, F12) | Passed (local) | `apps/api/tests/test_voice_lifecycle.py`, `services/voice-agent/tests/test_shutdown.py`, `test_completion_retry.py`, `apps/web/e2e/voice.spec.ts`, `livekit-transport.spec.ts`, `scheduling-dev.spec.ts` | Simulated workers and a test transport only. Does not prove real audio, real SDK crash behavior or real autoplay handling (VD-21 to VD-23). |
