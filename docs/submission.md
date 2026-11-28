# ABP submission: H Company Computer Use Agents Hackathon, London, 28 Nov 2026

## Name and tagline

**Agent Bug Protocol (ABP)**

> **"It's broken" in, verified repro out.**

Alternates if the lead prefers:
- "Your customer's bug, replayed live by an agent, before anyone files a ticket."
- "Same complaint, opposite verdicts: an agent that knows a bug from a policy."

## Description (150 words)

Support teams drown in "it's broken" tickets that nobody can reproduce. ABP closes that loop with an H computer-use agent. Customers report bugs three ways: the ABP Recorder (a tray app keeping the last 120 seconds of screen in memory, sending only what the user trims and approves), a voice hotline, or web upload. H's Holo4 model turns the video or call into structured steps. Our custom H agent replays the bug live in a clean cloud browser and returns a verdict: reproduced, not a bug (documented behaviour), or not reproduced. Server-side bugs are confirmed against the server log by Error ID. Within about 90 seconds ABP files a Zendesk ticket, opens an Incident.io incident and sends an ElevenLabs voice reply; Cognee memory folds repeat reports into the existing ticket. Then 12 parallel agents cut the repro from 13 steps to 5. On our benchmark: 24/24 correct verdicts.

## Description (50 words)

ABP turns a customer's "it's broken" recording or phone call into a verified bug report. An H computer-use agent replays it live in the cloud, tells real bugs from documented behaviour, confirms them by server Error ID, files Zendesk and Incident.io tickets, replies by voice and finds the shortest repro.

## How we used H's Agents API

All replay work runs on the H Agents API (EU, `hai-agents` SDK 1.7). The vision step and the voice hotline's conversation use H's Models API.

- **Custom agent `repro-qa`** (`scripts/create_agent.py`, idempotent create or update). It runs on `holo4-35b-a3b` in the `h/browser` environment with skills `h/planning`, `h/answering` and `h/user-collaboration`. Its instructions are QA guardrails: follow the steps literally, never "fix" the customer's typo, no workarounds, check the Help page before calling something a bug, and quote every value and Error ID exactly. `h/web-surfer-flash` is the comparison agent in ABP-Bench, and `h/web-surfer-pro` is the product fallback.
- **Answer schema.** Every session is started with `answer_schema=ReproResult`, a Pydantic model with `reproduced`, `expected_behavior`, `observed`, `error_text`, `steps_taken` and `notes`. The verdict is therefore structured data, not prose we have to parse. If validation fails, we coerce the raw payload ourselves.
- **Client tools**, declared on the agent and executed by our pipeline while the session streams:
  - `report_step(n, observation)`: the agent reports what the page shows after each step. This drives the live step-by-step view on the dashboard.
  - `fetch_server_logs()`: the agent pulls the shop's server-side 500s for *its own run only*, so it can say whether the Error ID on screen is in the log and with which exception.
- **`start_url` override.** Each session overrides `agent.environments[kind=web].start_url` to the shop URL plus `?run=<tag>`, so every agent browser starts on the right page and is tagged from its first request. If an agent rejects the override, we retry without it.
- **Run tags.** Every replay gets a unique run tag (`r<hex>` in the product, `abp<hex>-NNN` in the bench). The shop stamps that run's log rows, and both `fetch_server_logs` and our post-run cross-check query `/logs?run=<tag>`. Under concurrency, a run can't claim another run's Error ID.
- **12 parallel sessions.** Leave-one-out minimisation runs its trials in parallel, capped by `MINIMISE_WORKERS` and the account's free session slots (the limit was raised to 12 for the event). The 13-step hero needs 11 trials (step 1 and the last, symptom step are always kept) plus 1 re-check, so one wave: 13 → 5 in 3.4 min, versus 7.2 min at 3. ABP-Bench verdict runs use a hard cap of 3.
- **Streaming and evidence.** `start_session` plus `handle.stream()` long-polls events. We download observation screenshots into the job folder, surface the live-view URL, and attach an agent-view link (`platform.eu.hcompany.ai/agent-view/<session>`) to every run and ticket. An idle session after the answer is treated as complete and closed.
- **Strict mode** for minimisation trials: the complaint is withheld and the agent is told to do only the listed steps. Without it, the agent re-did dropped steps from context, and a wrong 12 → 3 reduction "passed". A later real run gave 13 → 13 because, with the last (symptom) step removed, the agent still "completed" the flow by clicking Checkout; we now always keep the last step, and the next 2 real runs found exactly the expected 5 steps.
- **Pipeline order.** Tickets, incident and voice reply are filed right after the verdict (about 80–100 s); the shortest repro runs afterwards and is appended to the same Zendesk ticket as a note, so nobody waits for it.

## Per-sponsor

### H Company
The core of the product: the custom computer-use agent that replays bugs live, plus Holo4 for video-to-steps and the hotline (details above). Our repro agent runs on Holo4-35B-A3B, which H reports at 80.8% on OSWorld and 77.6% on AndroidWorld. ABP-Bench (4 scenarios × 3 runs, live): `repro-qa` and `h/web-surfer-flash` each gave 12/12 correct verdicts (24/24), 0 of 3 false positives each, Error ID matched 6/6 each, median (p90) 78 s (96 s) and 81 s (96 s). The two agents tie. Earlier, across ~30 real replays on our demo shop, median time to verdict was 77 s and every run that completed gave the correct verdict.

It has been wrong once that we know of: in the dress rehearsal the agent called the not-a-bug twin a bug because it missed the SALE badge. We added an instruction to check documented exceptions per item, and the twin has been correct 4/4 since.

### ElevenLabs
- **Voice reply:** every verdict produces a customer reply, and ElevenLabs renders it as a voice note (`reply.mp3`, `eleven_v4`) attached to the job.
- **Voice hotline** (`/hotline`): the customer calls "Ava", push-to-talk. ElevenLabs speech-to-text (`scribe_v2`) transcribes each turn, H's Models API writes Ava's next line, and ElevenLabs speaks it (`eleven_v4_turbo`). At the end, the transcript becomes repro steps and a normal ABP report. Tested end to end with a real microphone.
- A real-time ElevenLabs Conversational AI version of Ava is built but not enabled or tested.

### Zendesk
- A **reproduced** bug becomes a ticket, urgent for high severity and normal otherwise. The ticket carries the minimal steps, the Error ID, the agent's observation and the agent-view link.
- **Not a bug** becomes a low-priority ticket created already solved. That keeps a record and gives the customer a reference number, and nobody has to action it.
- **Not reproduced** files no ticket yet; we wait for the customer's answer to our question.
- A **repeat report** of a known bug (see Cognee) becomes a comment on the existing ticket, not a duplicate.
- The **shortest repro** arrives a few minutes after the ticket and is appended to it as a note.
- Live via OAuth (client credentials, auto-refreshing tokens), because new accounts can't create API tokens. Example: ticket #3 holds a hotline report, with the hero upload added as a second report: https://student-99661.zendesk.com/agent/tickets/3

### Incident.io
High-severity reproduced bugs open a real incident at the account's highest severity (Critical, picked automatically), created in **test mode** and **private**. It is created after the Zendesk ticket so the incident links the ticket, and the incident link is added back to the ticket as an internal note. A repeat report of a known bug opens no second incident. Without an API key, ABP shows a preview card instead. Example: https://app.incident.io/granulavision/incidents/01M8H5BPGF5SPY9QPTMTCJY18R

### Cognee
Live on Cognee Cloud: a memory of past reproduced bugs (complaint, steps, verdict, error signature, ticket). Before the replay, a new report is searched against it. A match means the report becomes a comment on the existing Zendesk ticket, and no second incident is opened. After the replay, the match must agree with the server-error signature: a semantic match that the replay contradicts is dropped. That rule came from a real false match we saw today.

### AWS
Not used.

## What's next

- **Real products, not our shop.** A small log adapter (Sentry, Datadog, CloudWatch) that answers "errors for run tag X" replaces our `/logs` endpoint.
- **Real-time voice.** Switch the hotline to the ElevenLabs Conversational agent (built, not yet enabled), and have Ava ask the one question that disambiguates ("did you choose delivery before or after adding the coffee?").
- **Bugs only the log can prove**, such as "my bank took £44.99 but your site said £39.99", where nothing on screen is wrong. ready: 5/5 real H runs reproduced, Error ID found in the server log only
- **More not-a-bug twins**, and ABP-Bench condition (ii): end to end from video, with extraction accuracy.
- **Fix verification.** Re-run the minimal repro against a staging deploy and close the ticket automatically when it stops reproducing.
- **Logged-in and mobile flows**, using H vaults for test credentials and H's Android environment.

## Links

- Repo: https://github.com/NoahOksuz/agent-bug-protocol
- Demo video: https://github.com/NoahOksuz/agent-bug-protocol/blob/main/demo/backup/abp-demo.mp4 (local copy: `demo/backup/abp-demo.mp4`)
- ABP-Bench results: `docs/abp-bench-results.md` (raw: `bench/results/20261128-123221/summary.md`)
- Customer recordings: `demo/recordings/`
- Example Zendesk ticket: https://student-99661.zendesk.com/agent/tickets/3
- Example Incident.io incident (test mode): https://app.incident.io/granulavision/incidents/01M8H5BPGF5SPY9QPTMTCJY18R

## Team and credits

- Team: NoahOksuz
- Built with the H Agents API and Models API, ElevenLabs, Zendesk, Incident.io and Cognee.
