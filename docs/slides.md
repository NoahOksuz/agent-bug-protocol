# ABP slides outline (7 slides)

One line per bullet, ready to paste into a deck tool. Speaker cues are in *italics*; don't paste those.

---

## Slide 1: Title

- Agent Bug Protocol (ABP)
- "It's broken" in, verified repro out.
- An H computer-use agent replays your customer's bug live, then tells you if it's real.
- NoahOksuz · H Company Computer Use Agents Hackathon · London · 28 Nov 2026

## Slide 2: The problem

- "Your site says free delivery, then charges me £4.99, and checkout crashes."
- Support tries it. Works fine. "Have you cleared your cookies?"
- The step that matters is one the customer never mentions.
- Result: days of back-and-forth, lost customers, bugs left in production.

## Slide 3: How it works

- Report: desktop recorder (last 120 s, in memory) · voice hotline (ElevenLabs speech) · web upload
- Keyframes: OpenCV picks the frames where the screen changed
- Steps: H Holo4 vision turns keyframes (or the call transcript) into structured repro steps
- Known bug? Cognee memory: a repeat report becomes a comment on the existing ticket, no duplicate
- Replay: custom H agent `repro-qa` (Holo4-35B-A3B) re-runs the bug live in a cloud browser
- Verdict: reproduced · not a bug (documented behaviour) · not reproduced
- Proof: Error ID on screen matched to the server log for that run
- Action, right after the verdict: Zendesk ticket · Incident.io incident (Critical) · customer reply + ElevenLabs voice note
- Then shortest repro: leave-one-out on 12 parallel H agents, 13 → 5 steps in 3.4 min, added to the same ticket

*Diagram suggestion: the mermaid flow from README.md.*

## Slide 4: Live demo

- Two customers, same complaint, same £53 basket
- Left: real bug, reproduced, Error ID matched
- Right: not a bug, sale items don't count (it's on the Help page)
- Same sentence, opposite verdicts
- Verdict, Zendesk ticket, incident and voice reply in about 80–100 s
- Shortest repro lands on the ticket about 3.4 min later

*Switch to the dashboard. This slide is the fallback if the projector switch fails.*

## Slide 5: ABP-Bench

- 4 scenarios (3 planted bugs + 1 not-a-bug twin), 3 runs each, live H cloud browser
- Correct verdict: 24/24 across both agents (12/12 each)
- Real bugs reproduced: `repro-qa` 9/9 · `web-surfer-flash` 9/9
- Not-a-bug called a bug: `repro-qa` 0 of 3 · `web-surfer-flash` 0 of 3
- Error ID matched to server log: `repro-qa` 6/6 · `web-surfer-flash` 6/6
- Median (p90) time to verdict: `repro-qa` 78 s (96 s) · `web-surfer-flash` 81 s (96 s)
- Shortest repro, hero bug: 13 → 5 steps (exactly the expected set, 2 real runs in a row), 12 H sessions: 3.4 min with 12 in parallel (7.2 min at 3)
- The two agents tie: our custom agent and H's stock agent both get every verdict right
- Footnote: planted bugs on our own demo shop, small n, counts not percentages, run at 20261128-123221

*Say "they tie". Don't claim `repro-qa` beats flash. If asked "does it ever get it wrong?": the rehearsal false positive on the twin (missed SALE badge), fixed, 4/4 since.*

*If the deck tool supports tables, use this layout:*

| | `repro-qa` (Holo4-35B-A3B) | `h/web-surfer-flash` |
|---|---|---|
| Correct verdict | 12/12 | 12/12 |
| Real bugs reproduced | 9/9 | 9/9 |
| Not-a-bug called a bug | 0 of 3 | 0 of 3 |
| Error ID matched to server log | 6/6 | 6/6 |
| Median (p90) time to verdict | 78 s (96 s) | 81 s (96 s) |
| Shortest repro, hero bug | 13 → 5 steps (exactly the expected set), 12 H sessions: 3.4 min with 12 in parallel (7.2 min at 3) | |

## Slide 6: Related work and why now

- Bug-video replay is studied for Android: V2S (2020), GIFdroid (2022), ViBR (FSE 2026)
- LLM agents have reproduced web bugs from text reports
- ABP: a computer-use agent reproduces a web bug from a screen recording or voice call
- Benchmarks score replay success; ABP-Bench also scores false positives on documented behaviour
- Session-replay tools record and write steps; ABP re-runs live and returns a verdict confirmed by Error ID
- Why now: computer-use agents are strong enough to follow a customer's steps (Holo4-35B-A3B: 80.8% OSWorld, H-reported)

*Never say "first ever".*

## Slide 7: The ask

- Try it on your staging site: all it needs is a tunnel and an error-log endpoint keyed by run tag
- Next: log adapters for real products (Sentry, Datadog), real-time voice agent, fix verification, regression tests from the minimal repro
- Looking for: design partners with a support queue full of "can't reproduce"
- "It's broken" in, verified repro out.
- https://github.com/NoahOksuz/agent-bug-protocol · NoahOksuz
