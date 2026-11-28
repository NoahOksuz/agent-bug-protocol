# Agent Bug Protocol (ABP)

**"It's broken" in, verified repro out.**

Support teams drown in "it's broken" tickets they can't reproduce. ABP turns the customer's report (a screen recording from a tray app, a call to a voice hotline, or a web upload) into structured reproduction steps with H's Holo4 models. A **custom H computer-use agent** then **replays the bug live in a clean cloud browser** and returns a verdict: *reproduced*, *not a bug (documented behaviour)*, or *not reproduced*. For server-side bugs, the verdict is checked against the server log by Error ID. Straight after the verdict ABP files a Zendesk ticket, opens an Incident.io incident when severity is high, and replies to the customer in text and as an ElevenLabs voice note. A repeat report of a known bug (Cognee memory) becomes a comment on the existing ticket instead of a duplicate. Then 12 H agents in parallel shrink the repro to the steps that matter (13 → 5 on our hero bug in 3.4 min) and add it to the same ticket. On ABP-Bench, both our custom agent and H's `web-surfer-flash` gave the correct verdict 24 of 24 times between them, with a median time to verdict of 78–81 s.

Built in a day at the H Company Computer Use Agents Hackathon, London, 28 Nov 2026.

---

## How it works

```mermaid
flowchart LR
    subgraph Intake
        R["ABP Recorder<br/>KDE tray app<br/>120 s in-memory buffer"]
        V["Voice hotline<br/>Ava, push-to-talk<br/>(ElevenLabs STT + TTS)"]
        W["Web upload<br/>dashboard"]
    end
    R & W -->|"POST /reports<br/>video + complaint"| S["server.py<br/>FastAPI + job runner"]
    V -->|"transcript"| S
    S --> K["1. Keyframes<br/>OpenCV"]
    K --> ST["2. Steps<br/>Holo4 (H Models API)"]
    ST --> CG["3. Known bug?<br/>Cognee memory"]
    CG --> RP["4. Live replay<br/>H Agents API<br/>custom agent repro-qa<br/>cloud browser"]
    RP <-->|"client tools<br/>report_step / fetch_server_logs"| SHOP[("Shop under test<br/>/logs by run tag")]
    RP --> VD{"5. Verdict<br/>+ Error ID check"}
    VD --> T["6. Tickets"]
    T --> ZD["Zendesk ticket<br/>(or comment on the<br/>known bug's ticket)"]
    T --> IO["Incident.io incident<br/>(Critical; none for a repeat)"]
    T --> EL["Customer reply<br/>+ ElevenLabs voice note"]
    T -->|reproduced| MIN["7. Shortest repro<br/>leave-one-out<br/>(12 parallel)"]
    MIN -->|"note on the same ticket"| ZD
```

1. **Keyframes** (`pipeline/keyframes.py`): OpenCV samples the video at ~4 fps and keeps frames where the screen changed. (Hotline calls skip this: `pipeline/hotline.py` turns the call transcript into steps with the H Models API.)
2. **Steps** (`pipeline/steps.py`): keyframes are stacked into at most 5 labelled composites and sent with the complaint to Holo4. The output is a typed `ReproSteps` list (navigate, click, type, select…).
3. **Known bug?** (`pipeline/memory.py`): Cognee Cloud is searched for a matching past bug. After the replay, the match is kept only if the server-error signature agrees; a contradicting signature drops it (this caught a real false match).
4. **Replay** (`pipeline/replay.py`): the custom H agent `repro-qa` (Holo4-35B-A3B on `h/browser`) replays the steps in a cloud browser. It reports each step through a client tool and pulls the shop's server errors through another. The answer comes back in a fixed JSON schema (`ReproResult`).
5. **Verdict** (`pipeline/tickets.py: classify`): reproduced / not a bug: documented behaviour / not reproduced. When the error page shows an Error ID, it is matched against the server log rows stamped with *this* replay's run tag, so concurrent runs can't steal each other's evidence.
6. **Tickets** (`pipeline/tickets.py`), filed right after the verdict (about 80–100 s after upload): Zendesk ticket, Incident.io incident for high severity, customer reply and voice note. A known bug becomes a comment on its existing ticket, with no second incident. `ticket.md` is always written; every external call is time-limited and never fails the job.
7. **Shortest repro** (`pipeline/minimise.py`), reproduced bugs only: one round of leave-one-out, up to `MINIMISE_WORKERS` trials in parallel (12 at the event). Step 1 (`navigate /`) and the last (symptom) step are always kept. Each trial drops one step and runs in strict mode ("do only these steps"). The oracle is the server-error signature where there is one, and the agent's verdict otherwise. The minimal set is re-verified once, then appended to the same Zendesk ticket as a note.

The dashboard (`static/index.html`, served by `server.py`) shows every stage live, including the agent's screenshots and an agent-view link for each H session.

## Sponsor tech

| Sponsor | How ABP uses it | Status |
|---|---|---|
| **H Company** | Agents API (EU): custom agent `repro-qa` (Holo4-35B-A3B, `h/browser`), answer schema, client tools `report_step` / `fetch_server_logs`, start-URL override, run tags, 12 parallel sessions for the shortest repro. Models API: Holo4 turns keyframes into steps and drives the hotline's conversation. | Live |
| **ElevenLabs** | Customer reply as a voice note (`reply.mp3`, `eleven_v4`). Voice hotline: "Ava", push-to-talk, speech-to-text `scribe_v2`, speech `eleven_v4_turbo`. A real-time Conversational AI agent version exists but is not enabled or tested. | Live (hotline tested end to end with a real mic) |
| **Zendesk** | Ticket per verdict: urgent/normal for bugs, auto-solved low priority for not-a-bug. Repeat reports become comments; the shortest repro is added as a note. OAuth with auto-refreshing client-credentials tokens. | Live |
| **Incident.io** | Incident for high-severity reproduced bugs, at the highest severity (Critical), linked both ways with the Zendesk ticket. Created in test mode and private. Without a key, a preview card is shown instead. | Live (test mode) |
| **Cognee** | Cognee Cloud known-bug memory: a repeat report becomes a comment on the existing ticket, with no duplicate ticket or incident. Matches that contradict the replay's server error are dropped. | Live |

AWS is not used.

## Quickstart

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), an H API key, and a public tunnel (for example `cloudflared`) so the H cloud browser can reach your local shop.

```bash
uv sync
cp .env.example .env        # then fill in your own keys; never commit .env
```

Minimum `.env` for a live replay: `HAI_API_KEY`, `H_BASE_URL`, `SHOP_URL` (the public tunnel URL), `H_AGENT=repro-qa`. Add `VLM_*` for step extraction from video, the Zendesk / Incident.io / ElevenLabs keys for ticketing and the hotline, and `COGNEE_*` for known-bug memory. `MINIMISE_WORKERS` sets how many shortest-repro trials run in parallel (default 4; we used 12). Every integration is optional and is skipped cleanly when unset.

**1. Run the demo shop and expose it**

```bash
uv run uvicorn shop.app:app --port 8001
cloudflared tunnel --url http://localhost:8001     # copy the https URL into SHOP_URL in .env
```

**2. Run the dashboard**

```bash
uv run uvicorn server:app --port 8000              # open http://localhost:8000
```

The voice hotline is at `http://localhost:8000/hotline`. Sample customer recordings for the four demo scenarios are in `demo/recordings/` (see its README).

Set `PUBLIC_BASE_URL` if ticket links should point at a public dashboard URL. With `REPLAY_MOCK=1`, a rule-based simulator drives the shop over HTTP, which costs no H credits (it is not an agent).

**3. Create the custom H agent (idempotent)**

```bash
uv run python scripts/create_agent.py --show       # print the spec
uv run python scripts/create_agent.py              # create or update repro-qa
```

**4. Replay one scenario**

```bash
uv run python scripts/try_replay.py delivery_threshold            # hero bug
uv run python scripts/try_replay.py delivery_threshold_twin       # its not-a-bug twin
uv run python scripts/try_replay.py delivery_threshold --minimise # plus leave-one-out
uv run python scripts/try_replay.py giftcard_locale --mock        # no credits
```

**5. Run ABP-Bench**

```bash
uv run python scripts/abp_bench.py --dry-run --include-pending \
  --scenarios delivery_threshold,delivery_threshold_twin,giftcard_locale,kettle_resurrect \
  --minimise delivery_threshold                                  # plan only
uv run python scripts/abp_bench.py \
  --scenarios delivery_threshold,delivery_threshold_twin,giftcard_locale,kettle_resurrect \
  --agents repro-qa,h/web-surfer-flash --repeats 3 --minimise delivery_threshold   # 37 sessions, ~20 min
```

Results land in `bench/results/<timestamp>/` (`summary.md`, `results.jsonl`, per-run screenshots). Never hit the shop's `/reset` during a bench run or a minimise, because it clears every cart and all logs.

**6. Build the ABP Recorder (KDE Plasma, Wayland)**

```bash
cd desktop/abp-recorder
cmake -S . -B build && cmake --build build -j
ABP_SERVER=http://localhost:8000 ./build/abp-recorder
```

This needs Qt 6, KPipeWire and the `ffmpeg` CLI. The tray menu has Stop (wipes the buffer) and "Choose screen or window…" (the portal offers single windows), and the report dialog shows exactly what will be sent. See `desktop/abp-recorder/README.md` for the privacy model and the test flags.

**Tests:** `uv run pytest`

## The demo bugs

The bugs are planted in ShopCo (`shop/app.py`). Each is a real-world class that support "can't reproduce", because the step that matters is one the customer never mentions. Full designs are in `docs/demo-bugs.md`.

| Scenario | Customer says | What's actually happening | Evidence | Steps → minimal |
|---|---|---|---|---|
| `delivery_threshold` (hero) | "It says I've unlocked free delivery, then charges £4.99, then checkout crashes." | The delivery fee is frozen when Standard is chosen under £50 and never re-priced after an item takes the basket over £50. | 500 `OrderTotalMismatch` at `/checkout` + Error ID | 13 → 5 |
| `delivery_threshold_twin` (not a bug) | Almost the same sentence, same £53 basket. | One item is on sale; the Help page says sale items don't count towards the £50. | Help-page policy; checkout succeeds | 7 (no minimise) |
| `giftcard_locale` | "My €50 gift card shows as 5 000,00 €." | Ship to France + "50,00": the validator reads it as 50 €, but the legacy cart parser strips the comma. | 500 `GiftCardIssueError` at `/checkout` | 13 → 6 |
| `kettle_resurrect` | "I removed the kettle and it came back at checkout." | When signed in, quantity 0 removes the item from the session basket only; checkout re-syncs the saved basket. | Visible on "Review your order"; no 500 | 12 → 5 |

Each scenario has run 3 times per agent on ABP-Bench, all correct (below). Holo4 vision extraction recovers every essential step from all four recordings in `demo/recordings/`.

## ABP-Bench

ABP-Bench asks three questions: does the agent reproduce real bugs from a customer's report, does it avoid calling documented behaviour a bug, and how fast is it. Design: `docs/abp-bench.md`. Runner: `scripts/abp_bench.py`.

- 4 scenarios (3 planted bugs + 1 not-a-bug twin), hand-written gold steps, 3 repeats, 2 agents, live H cloud browser, max 3 concurrent sessions for the verdict runs.
- Fallback agent off, so a crashed session counts as a miss.
- Every replay is run-tagged; Error IDs are matched against that run's server log rows only.

| | `repro-qa` (Holo4-35B-A3B) | `h/web-surfer-flash` |
|---|---|---|
| Real bugs reproduced | 9/9 | 9/9 |
| Not-a-bug called a bug | 0 of 3 | 0 of 3 |
| Error ID matched to server log | 6/6 | 6/6 |
| Median (p90) time to verdict | 78 s (96 s) | 81 s (96 s) |
| Correct verdict (all runs) | 12/12 | 12/12 |
| Shortest repro, hero bug | 13 → 5 steps (exactly the expected set), 12 H sessions: 3.4 min with 12 in parallel (7.2 min at 3) | |

The two agents tie: 24/24 correct verdicts between them. The shortest repro found exactly the expected 5 steps on 2 consecutive real runs. An earlier run returned 13 → 13: with the last (symptom) step removed, the agent still "completed" the flow by clicking Checkout. We now always keep the last step.

*Planted bugs on our own demo shop, small n (9 bug runs and 3 not-a-bug runs per agent), run at 20261128-123221. Full table: `docs/abp-bench-results.md`; raw runs in `bench/results/<timestamp>/`. Counts, not percentages.*

## Related work

- Replaying bug videos has been studied for Android (V2S 2020, GIFdroid 2022, ViBR at FSE 2026), and LLM agents have reproduced web bugs from *text* reports. ABP has a computer-use agent reproduce a **web** bug from the customer's **screen recording or voice call**.
- Existing bug-reproduction benchmarks score whether a replay succeeds. ABP-Bench also measures the **false-positive rate**: how often the agent wrongly calls documented behaviour a bug.
- Session-replay tools (Jam, Sentry, LogRocket) capture the recording and write steps for a developer or coding agent. ABP **re-runs** the report live in a clean cloud browser and returns a verdict, confirmed against the server log by Error ID.

The full survey, including the closest open-source project, is in `docs/related-work.md`.

## Limitations

- **We wrote the bugs.** All scenarios are planted in our own shop, which was built so the agent can reach every element. This is a capability demo, not a field study.
- **Small n.** About 30 earlier replays, plus a bench of 9 bug runs and 3 not-a-bug runs per agent. We report counts.
- **It has been wrong.** In the dress rehearsal the agent called the not-a-bug twin a bug once, because it missed the SALE badge. We added an instruction to check documented exceptions per item; the twin has been correct 4/4 since.
- **The vision model can miss steps.** A subtle click, or a value like `50,00` versus `50.00`, can be lost or altered in extraction. The bench headline uses hand-written gold steps, so it measures the agent, not the end-to-end pipeline.
- **One kind of not-a-bug.** Every "documented behaviour" case is a Help-page policy.
- **Symptom-only bugs** (no 500, such as `kettle_resurrect`) rely on the agent's judgement, with no server-side cross-check.
- **Incident.io runs in test mode** (private incidents). The voice hotline is push-to-talk and was tested by us only; the real-time ElevenLabs Conversational agent is built but not enabled or tested.
- **The shop must be reachable** from H's cloud browser (a tunnel), and its logs must accept a run tag. Integrating a real product means exposing a log endpoint the agent can query.

## Repo map

```
server.py              FastAPI dashboard + /reports API + Zendesk OAuth callback
pipeline/              keyframes, steps, replay, minimise, tickets, memory (Cognee), hotline, runner, models, config
shop/app.py            ShopCo demo shop with planted bugs, /help, /logs, /reset
scripts/               create_agent.py, try_replay.py, abp_bench.py, record_demos.py, make_test_video.py
bench/                 scenarios.json + results/
demo/recordings/       scripted customer recordings for the 4 demo scenarios
desktop/abp-recorder/  KDE tray recorder (C++/Qt 6)
static/                index.html (dashboard UI), hotline.html (voice hotline)
docs/                  demo-bugs, related-work, abp-bench, submission, pitch, slides
```

Built by NoahOksuz.

## License

Agent Bug Protocol is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE.md).
You may use, study and modify it for any **non-commercial** purpose: personal projects, research, education,
and evaluation by non-profits and public institutions.
**Commercial use needs a separate licence.** Please contact the author first, by
[opening an issue](https://github.com/NoahOksuz/agent-bug-protocol/issues) or via [github.com/NoahOksuz](https://github.com/NoahOksuz).

Required Notice: Copyright 2026 NoahOksuz (https://github.com/NoahOksuz)
