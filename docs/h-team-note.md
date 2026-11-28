# Agent Bug Protocol (ABP): summary for the H team

**ABP turns a customer's "it's broken" into a verified bug report, using an H computer-use agent.**

A customer reports a bug as a screen recording, a voice call or an upload. Holo4 (H Models API) turns it into a list of steps. Our custom H agent, `repro-qa` (holo4-35b-a3b with two client tools, `report_step` and `fetch_server_logs`), replays those steps live in an H cloud browser. It returns one of three verdicts:

- **reproduced**
- **not a bug**: the site is behaving as documented
- **not reproduced**

Server-side bugs are confirmed by matching the Error ID against the server log. ABP then:

- files a Zendesk ticket;
- opens an Incident.io incident for severe bugs;
- sends the customer a voice reply;
- runs 12 H sessions in parallel to cut the repro to its shortest form (13 → 5 steps in 3.4 min).

## Benchmark: base model vs ABP

Both sides got the same 4 scenarios on our demo shop (3 planted bugs, plus 1 look-alike complaint that the shop's Help page documents as intended behaviour), the same customer steps, and 3 runs each.

| | Qwen3.8-27B, no pipeline | ABP + `repro-qa` | ABP + `h/web-surfer-flash` |
|---|---|---|---|
| Real bugs reproduced | 9/9 | 9/9 | 9/9 |
| Documented behaviour called a bug | **3/3** | **0/3** | **0/3** |
| Correct verdicts overall | 9/12 | **12/12** | **12/12** |
| Error ID matched to server log | 6/6 | 6/6 | 6/6 |
| Median time to verdict | 38 s\* | 78 s | 81 s |

\* Times are not like for like. The baseline drives a local headless Chrome; the ABP times include starting an H cloud browser.

**Baseline setup:** Qwen3.8-27B (4-bit, served locally with llama.cpp) gets the complaint and the steps in a plain prompt and drives the browser from screenshots. It gets none of ABP's extras: no replay rules, no rule to check documented exceptions, no server-log tool.

## Base model with no browser at all

The same Qwen3.8-27B judging from what support receives, with no replay: the complaint and steps (text only), the customer's screen recording as keyframes, or the text plus the shop's Help page. Same 4 scenarios × 3 runs, temperature 0.7.

| | ABP + `repro-qa` | Qwen, text only | Qwen + customer video | Qwen, text + Help page |
|---|---|---|---|---|
| Real bugs called a bug | 9/9 | 3/9 | 9/9 | 5/9 |
| Documented behaviour called a bug | 0/3 | 0/3 | **3/3** | 0/3 |
| Correct verdicts overall | **12/12** | 4/12 | 9/12 | 5/12 |
| Error ID matched to server log | 6/6 | n/a | n/a | n/a |

- **Text only** mostly answers "can't tell".
- **With the video** it calls every recording a bug, the sale-item look-alike included.
- **With the Help page** it finds the right rule but can't check it. On the real free-delivery bug it blamed the customer's irrelevant steps in all 3 runs.
- **Without a replay there is no server-log evidence.** The only Error IDs it gave were read off the customer's own video. It didn't invent any.

Details: `docs/baseline-nobrowser.md`.

**Takeaway**

- A strong open model reproduces obvious bugs just fine.
- It fails on the judgement call. In all 3 runs it called the documented sale-item delivery rule a bug.
- With ABP's instructions and server-log cross-check, both H agents got every verdict right. That's what makes a verdict something a support team can act on.

**Caveats:** this is our own demo shop with planted bugs, with 12 runs per agent. Raw results are in `bench/results/`.
