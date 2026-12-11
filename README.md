# Agent Bug Protocol (ABP)

**"It's broken" in, verified repro out.**

[![CI](https://github.com/NoahOksuz/agent-bug-protocol/actions/workflows/ci.yml/badge.svg)](https://github.com/NoahOksuz/agent-bug-protocol/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)

🏆 Winner at the H Company Computer Use Agents Hackathon, London, November 2026.

Support teams get "it's broken" tickets they can't reproduce. ABP takes the customer's screen
recording, phone call or description, turns it into steps, and has a computer-use agent **replay them
in a clean cloud browser**. You get a verdict (*reproduced*, *not a bug*, or *not reproduced*), a
ticket with evidence, and the shortest sequence of steps that still triggers the bug.

![An agent replaying a customer's steps and confirming the error in the server log](docs/assets/agent-replay.png)

▶ [Watch the 2-minute demo](docs/assets/demo.mp4)

## Try it without any API keys

You need [uv](https://docs.astral.sh/uv/).

```bash
uvx --from git+https://github.com/NoahOksuz/agent-bug-protocol abp demo
```

Open the dashboard link it prints. Two sample reports run against ShopCo, a small shop with planted bugs
(<http://localhost:8001>): one real bug, and a near-identical complaint that is documented behaviour.

With Docker instead:

```bash
git clone https://github.com/NoahOksuz/agent-bug-protocol && cd agent-bug-protocol
docker build -t abp .
docker run --rm -p 127.0.0.1:8000:8000 -p 127.0.0.1:8001:8001 abp
```

> The offline demo replaces the agent with a rule-based simulator. It shows the pipeline and the
> dashboard, not agent performance.

## How it works

```mermaid
flowchart LR
    R["Screen recorder<br/>(KDE tray app)"] & W["Web upload or<br/>description"] & V["Voice hotline"] --> ST["Steps<br/>vision / language model"]
    ST --> KB["Seen before?"]
    KB --> RP["Replay<br/>H agent in a<br/>cloud browser"]
    RP <-->|"step reports<br/>server logs"| APP[("Site under test")]
    RP --> VD{"Verdict"}
    VD --> T["Zendesk · Incident.io<br/>customer reply"]
    VD -->|reproduced| MIN["Shortest repro"]
    MIN --> T
    VD -.->|"optional"| FIX["Fix PR, then<br/>replay again"]
```

1. **Steps.** OpenCV keeps the frames where the screen changed, and a vision model (Holo4 by default)
   turns them and the complaint into typed steps: navigate, click, type, select.
2. **Known bug.** Past reports are searched, so a repeat becomes a comment instead of a duplicate ticket.
3. **Replay.** An H Company agent follows the steps literally and reports what each page shows.
4. **Verdict.** If the error page shows an Error ID, it is matched against the server log rows from
   *this* replay. "Not a bug" means the problem was seen and the site documents it as intended.
5. **Tickets.** A Zendesk ticket, an Incident.io incident for severe bugs, and a reply to the customer
   (optionally as a voice note).
6. **Shortest repro.** Parallel replays each leave one step out, so engineers see only what matters.
7. **Fix** (experimental, demo shop only). A model writes a patch, opens a GitHub PR, and an agent
   replays the bug on the patched shop.

| Shortest repro, from a real run | The look-alike that isn't a bug |
|---|---|
| ![12 steps reduced to 4](docs/assets/shortest-repro.png) | ![A not-a-bug verdict](docs/assets/not-a-bug.png) |

## Run it with a real agent

You need Python 3.12+, uv, an [H Company API key](https://platform.hcompany.ai), and a way for H's
cloud browser to reach the site under test, for example `cloudflared`.

```bash
git clone https://github.com/NoahOksuz/agent-bug-protocol && cd agent-bug-protocol
uv sync
cp .env.example .env                              # set HAI_API_KEY and VLM_API_KEY

uv run abp shop                                   # terminal 1: the demo shop
cloudflared tunnel --url http://localhost:8001    # terminal 2: put the https URL in SHOP_URL
uv run abp agent                                  # once: creates the repro-qa agent
uv run abp serve                                  # terminal 3: http://localhost:8000
```

Then upload one of the sample recordings in [`demo/recordings/`](demo/recordings/README.md).
Replays and shortest-repro trials consume H credits.

| Command | What it does |
|---|---|
| `abp demo` | Offline tour with a simulated agent |
| `abp serve` | Dashboard and API (`/`), customer page (`/report`), voice hotline (`/hotline`) |
| `abp user` | Add, remove and list dashboard users |
| `abp shop` | ShopCo, the demo shop with planted bugs |
| `abp agent` | Create or update the `repro-qa` agent (`--show` prints its spec) |

`abp serve` reads `.env` and writes `runs/` in the directory you start it from (override with `ABP_HOME`).

## Require a login

The dashboard is open by default. To put it behind a login page, create a user and turn login on:

```bash
uv run abp user add alice        # prompts for a password
uv run abp serve --login         # or set ABP_LOGIN=1 in .env
```

Users are managed only from the command line (`abp user add | passwd | remove | list`) and stored, hashed,
in `users.json` next to your `.env`.

With login on, the dashboard, its API and all report files need a session. **`/report` and `/hotline` stay
open,** because your customers have no accounts: anyone who can reach them can submit a report, which uses
your model and agent credits. Customers follow their own report through a private link that shows only
progress and the reply. Set `ABP_CUSTOMER_PAGES=0` to require a login for those pages too. That also blocks
uploads from the desktop recorder.

## Integrations

Each one is skipped when its keys are unset. All settings are documented in [`.env.example`](.env.example).

| Service | Used for | Settings |
|---|---|---|
| H Company | Agent replay, step extraction (Holo4) | `HAI_API_KEY`, `VLM_*` |
| Zendesk | One ticket per verdict; repeats become comments | `ZENDESK_*` |
| Incident.io | Incidents for high-severity bugs | `INCIDENTIO_*` |
| ElevenLabs | Voice-note replies and the push-to-talk hotline | `ELEVENLABS_*` |
| Cognee Cloud | Known-bug memory (a local matcher is used otherwise) | `COGNEE_*` |
| GitHub | Experimental fix PRs | `FIX_REPO` |

## Use it on your own app

**Experimental: ABP has only been tested on the bundled ShopCo shop.**

**With no changes to your app,** point `SHOP_URL` at a publicly reachable, disposable staging copy,
set `H_AGENT=h/web-surfer-flash`, and upload a screen recording or paste steps JSON. You get a replay,
a verdict and a ticket. The verdict is the agent's reading of the page, with no server-side check.

**Not there yet:**

- No login support. Passwords written into steps would end up in tickets.
- Text-only reports and the hotline assume ShopCo's buttons and labels. So do the mock simulator and
  auto-fix, and some customer-reply wording talks about a "shop".
- Replays perform real actions, and the shortest repro repeats them in parallel. Turn it off where
  that matters.

**For server-log verification,** your staging app needs to:

1. Read `?run=<tag>` from the first page, keep it for the session, and stamp it on every error it logs.
2. Show `Error ID: <6–32 hex characters>` on error pages.
3. Serve `GET /logs?since=<unix time>&errors_only=true&run=<tag>` returning a JSON array of
   `{ts, method, path, status, error, error_id, traceback, run}`.

ShopCo ([`src/abp/shop/app.py`](src/abp/shop/app.py)) is a working reference. Removing the ShopCo
assumptions above is the most useful thing to contribute.

## ABP-Bench

Does the agent reproduce real bugs, avoid calling documented behaviour a bug, and how fast is it?

| | `repro-qa` (Holo4-35B-A3B) | `h/web-surfer-flash` |
|---|---|---|
| Real bugs reproduced | 9/9 | 9/9 |
| Not-a-bug called a bug | 0 of 3 | 0 of 3 |
| Error ID matched to server log | 6/6 | 6/6 |
| Median (p90) time to verdict | 78 s (96 s) | 81 s (96 s) |
| Correct verdict (all runs) | 12/12 | 12/12 |

On the main demo bug the shortest repro went from 13 steps to 5, in 3.4 minutes with 12 parallel
sessions.

Read these as a capability demo, not a field study: **we planted the bugs ourselves**, the sample is
small (4 scenarios, 3 repeats, run on 28 November 2026), and the bench uses hand-written steps, so it
measures the agent rather than video-to-steps extraction. More in
[method](docs/abp-bench.md), [full results](docs/abp-bench-results.md),
[the planted bugs](docs/demo-bugs.md) and [related work](docs/related-work.md).

```bash
uv run python scripts/abp_bench.py --dry-run     # show the plan without running it
```

## Desktop recorder (KDE Plasma, Wayland)

A tray app that keeps the last 120 seconds of your screen in memory and sends them only when you
report a problem. It needs Qt 6, KPipeWire and `ffmpeg`.

```bash
cmake -S desktop/abp-recorder -B desktop/abp-recorder/build
cmake --build desktop/abp-recorder/build -j
cmake --install desktop/abp-recorder/build --prefix ~/.local
ABP_SERVER=http://localhost:8000 ~/.local/bin/abp-recorder
```

See [its README](desktop/abp-recorder/README.md) for the privacy model.

## Limitations

- **It can be wrong.** In rehearsal the agent once called the not-a-bug case a bug because it missed
  a SALE badge. We added an instruction to check documented exceptions per item.
- **The vision model can miss steps,** such as a subtle click, or `50,00` read as `50.00`.
- **"Not a bug" relies on the site documenting the behaviour,** for example on a Help page.
- **Bugs without a server error** rest on the agent's judgement alone.
- **Login is off by default.** Read [SECURITY.md](SECURITY.md) before running it anywhere but your own machine.

## Development

```bash
uv sync && uv run pytest     # offline, no keys needed
```

```
src/abp/            server, login, CLI, agent spec
src/abp/pipeline/   keyframes, steps, replay, minimise, tickets, memory, hotline, fixer, runner
src/abp/shop/       ShopCo, with its planted bugs
src/abp/static/     dashboard, login, customer page, hotline
desktop/            KDE tray recorder (C++/Qt 6)
scripts/            bench, scenario replay, sample-recording generators
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache License 2.0](LICENSE). Copyright 2026 NoahOksuz.

The product names above belong to their owners. This project is not endorsed by or affiliated with them.
