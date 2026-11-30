# Call data: what is stored, and for how long

CareDeploy is a portfolio project that runs on **synthetic** patients, clinics and callers. It makes no
HIPAA, GDPR or other compliance claim, and it must not be used with real people's data. This page says
exactly what a call leaves in the database so nobody has to infer it from the code, and it states the
rule the project follows: **keep out of the record what is not needed, rather than store it and try to
clean it afterwards.**

## What is stored

| Data | Where | Stored? | Why / limits |
|---|---|---|---|
| Final transcript turns (caller and agent), as spoken | `call_events` (`kind = transcript`) | **Yes, verbatim** | The call detail page and the evaluation of the agent need the conversation. A caller who says their date of birth or phone number aloud during verification is stored saying it. For synthetic callers that is the intended demo; it is not private. |
| Interim (partial) caller speech | `call_sessions.live_state.interim_user` | Only while the call is live | Used for live captions in the playground. It is overwritten by every state push, never written as an event, and **cleared when the call ends** by any finisher (browser, worker or the stale-session sweep). |
| Tool calls: name, status, code, latency | `call_events` (`kind = tool`) | Yes | Debugging and the tool-failure metrics. |
| Tool call arguments | `call_events.payload.args` | Identifiers and enums as given; **free text reduced to its length** (`caller_words`, `reason`); sensitive keys dropped | The caller's words are already in the transcript, so the tool event does not keep a second copy. |
| Date of birth and phone digits passed to `verify_patient` | none | **No** | The arguments are dropped at the source (the voice service) and again by the API. Verification itself happens against the patient row in the scheduling API, which keeps `failed_verification_attempts`, `locked_until` and `last_verified_at`. |
| Authorization tokens, confirmation tokens, secrets | none in events or state | **No** | Dropped by key name at the source and again on ingest and on read. The scheduling API stores only a SHA-256 hash of an authorization token. |
| Verified patient name | `call_sessions.live_state.verified_patient` | Yes | Shown in the playground during the call. Synthetic names only. |
| Audio | nowhere | **No** | Never recorded by CareDeploy. |
| Summary, outcome, error, metrics, provider usage | `call_sessions` | Yes | Operational record of the call. |

Nothing is deleted automatically. There is no retention timer: this is a demo, and the database is
disposable (`python -m app.testdb`, or drop the volume). A deployment that held real data would need a
retention period and a deletion path; neither exists here.

## What the key screen does and does not do

`voice_agent/events.py` (before sending) and `app/ops/redact.py` (on ingest and on read) drop payload
keys whose **names** look like a credential or a patient identifier: `dateOfBirth`, `date-of-birth`,
`DOB`, `birthdate`, `phone_number`, `mobile`, `last4`, `*_token`, `authorization`, `api_key`, `secret`,
`password`, `ssn` and similar, ignoring case and separators. Token counts such as `input_tokens` are
kept, because they are usage figures.

It does **not** look at values or free text. A date of birth inside a transcript sentence, or under a
key with an unrelated name, is not found. The screen is a safety net under the real control, which is
to not put sensitive values into payloads in the first place. Both implementations are tested against
the same list of example keys; change both together.

## Reading it back

The call history, the call detail and the event list run the same key screen again on read, so a row
written before the screen was widened is still filtered when it is returned. These endpoints have no
user authentication (see `docs/security.md`); anyone who can reach the API can read every call.
