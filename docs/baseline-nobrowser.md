# Baseline: base model, no browser

What does the bare base model decide when it never touches the site? It gets only what a support agent would get from the customer, and has to decide on its own. It is compared with our pipeline, where an H computer-use agent replays the bug live.

Run `bench/results/20261128-145215-nobrowser/` (prompts and raw replies for every call are in `runs/`, the keyframe composites the model saw are in `keyframes/`; `bench/results/` is gitignored, so these are not in the repo). Model: **Qwen3.8-27B** (vision-capable), llama.cpp on a local GPU, thinking off, **temperature 0.7 for all conditions** so the repeats can differ. Up to 4 calls ran in parallel. There were 3 repeats per scenario and condition, 51 calls in all.

Code: `src/abp/pipeline/baseline_nobrowser.py`, `scripts/bench_nobrowser.py`, `tests/test_baseline_nobrowser.py`.

## Conditions

These use the same 3-way verdict as the pipeline: reproduced / not_a_bug / not_reproduced.

1. **`text`:** the customer complaint plus the gold steps (the same `_describe_step` wording the pipeline uses), in a plain prompt. Ask: is this a real bug, documented behaviour (not a bug), or can't tell. Ask for JSON: `{"verdict": ..., "reasoning": ..., "error_id": <if it can state one, else null>}`.
2. **`video`:** the complaint plus the customer's own recording as keyframes. Use the existing keyframe extraction (`src/abp/pipeline/keyframes.py`) on `demo/recordings/<scenario>.mp4`, which exists for the 4 benched scenarios. Combine the frames into ≤ 5 composites the way `src/abp/pipeline/steps.py` `_composites()` does, then ask the same question.
3. **`help`** (text + Help page). Same as `text` plus the shop's public Help page text (fetch `http://localhost:8001/help` once, strip the HTML). This is the most generous no-browser condition: it gets the documentation the pipeline's agent can browse to. A read-only GET; `/reset` is never called.

All three were run. The model answers `real_bug` / `not_a_bug` / `cant_tell`, which map to reproduced / not_a_bug / not_reproduced. Neither the `text` nor the `help` prompt contains the gold "expected" or "actual" outcome, so neither leaks the answer. The `video` prompt has no steps, only the complaint and 15 keyframes in 5 composites.

## Results: 4 benched scenarios × 3 repeats (3 planted bugs + 1 not-a-bug twin)

| | ABP + `repro-qa` | ABP + `h/web-surfer-flash` | Qwen3.8-27B text-only | Qwen3.8-27B + customer video | Qwen3.8-27B text + Help page |
|---|---|---|---|---|---|
| Real bugs reproduced (no-browser: called a real bug) | 9/9 | 9/9 | 3/9 | 9/9 | 5/9 |
| Documented behaviour called a bug (false positive) | 0/3 | 0/3 | 0/3 | **3/3** | 0/3 |
| Correct verdicts overall | **12/12** | **12/12** | 4/12 | 9/12 | 5/12 |
| Error ID matched to server log | 6/6 | 6/6 | n/a: no replay, no server-log evidence (no ID stated) | n/a: no replay, no server-log evidence (6/6 runs on the 2 crashing bugs read the ID off the customer's video; 0 fabricated) | n/a: no replay, no server-log evidence (no ID stated) |
| Median time to verdict | 78s (p90 96s) | 81s (p90 96s) | 3s | 4s (keyframe extraction not counted) | 3s |

The ABP columns are copied from `docs/abp-bench-results.md` (run 20261128-123221, live cloud browser). H was not re-run.

Verdict mix on the benched set:
- **text-only:** on the 9 bug runs, 3 were called a real bug, 4 can't tell and 2 not a bug. On the twin, 2 were can't tell and 1 was correctly not a bug.
- **+ video:** every one of the 12 runs was called a real bug, including all 3 twin runs.
- **+ Help:** `delivery_threshold` was called not a bug 3/3 times. `giftcard_locale` was called a bug 2/3 times and `kettle_resurrect` 3/3 times. The twin was can't tell 3/3 times.

Per scenario (correct/3):

| Scenario | Kind | text | video | text + Help |
|---|---|---|---|---|
| delivery_threshold | bug | 1/3 (can't tell ×2) | 3/3 | 0/3 (not a bug ×3) |
| delivery_threshold_twin | not a bug | 1/3 (can't tell ×2) | 0/3 (bug ×3) | 0/3 (can't tell ×3) |
| giftcard_locale | bug | 0/3 (not a bug ×2, can't tell ×1) | 3/3 | 2/3 |
| kettle_resurrect | bug | 2/3 | 3/3 | 3/3 |

**text-only on all 9 ready scenarios** in `bench/scenarios.json` (27 calls): 6/21 bugs were called a real bug, 0/6 documented behaviour was called a bug, and **10/27 (37%)** verdicts were correct. Most misses were "can't tell". The only scenario it got right every time is `notabug` (3/3), where the complaint itself says the code was "not recognised".

## What the base model said

- **Sale twin, with video, called a bug (3/3 runs).** The model sees a £53 basket and a £4.99 charge, and it misreads which items count: *"The shop explicitly advertises 'Free standard delivery on orders over £50.00' on the main product page. The customer's order subtotal is £53.00, which exceeds this threshold, yet the system charged £4.99 for delivery … The system is failing to apply the free shipping rule as documented."* The toaster in the basket is a sale item, and the Help page excludes sale items from the threshold. That is the false positive our replay avoids, 0/3 for both H agents.
- **Sale twin, text only, can't tell.** *"The provided steps do not specify the individual prices of the 'Smart Kettle' and 'Retro Toaster'. Without knowing the exact item prices, it is impossible to verify if the total was actually over £50 …"* Even with the Help page in the prompt it stays undecided (3/3): *"Without knowing the prices or sale status of the 'Smart Kettle' and 'Retro Toaster', it is impossible to determine if the qualifying subtotal was actually below £50."* It names the right rule but cannot check it without looking at the site.
- **Real delivery bug, with the Help page, dismissed as user error (3/3).** The customer's steps include a dead-end `FREEDELIVERY` coupon and a quantity set to 0 (noise that the minimiser later removes: 13 → 5 steps). The documentation gives the model a reason to blame the customer: *"The customer used the invalid coupon code 'FREEDELIVERY' (the Help page specifies 'SAVE50' is the only current code …), so the free delivery threshold was not met, making the £4.99 charge correct. The checkout error was likely triggered by the customer setting the quantity of the Ceramic Mug to 0."* The real cause is a server 500 on checkout.
- **Gift-card locale bug, text only.** The model works out the 100× parse but still won't commit: *"The reported price of 5,000.00 € is exactly 100 times the intended amount … However, without access to the shop's configuration or documentation … it is impossible to definitively confirm if this is a defect."*

## Caveats

- **The video condition's 9/9 is a bias, not detection.** The model called all 12 videos a bug, so its 3/3 false positives on the twin are the other side of the same 9/9. The recordings are our own scripted demos (`scripts/record_demos.py`). They are clean and show the symptom, and on the two 500 scenarios they end on an error page with the Error ID on screen. Real customer recordings are usually worse, or missing entirely.
- **An Error ID read off the video is not a server-log match.** For `delivery_threshold` (d9b637d1) and `giftcard_locale` (6159da79), the model copied the ID shown in the customer's own recording. That is the customer's past crash. Nothing reproduced it today, and nothing ties it to an exception signature. Without a replay there is no fresh, run-tagged evidence a support team could act on. The model never fabricated an ID: 0 of 36 benched runs did.
- **Times are not comparable like for like.** The no-browser condition is one local LLM call of about 3 s. The ABP times include a cloud browser start, a live replay and a log cross-check. Keyframe extraction for the video condition took a few minutes on CPU for the 4 videos and is not counted.
- **n is small.** There are 4 scenarios × 3 repeats per condition (12 runs), so one run moves a result by 8–33 points. The results are reported as k/n. Temperature 0.7 is deliberate, so that repeats differ. At temperature 0 each cell would collapse to a single verdict.
- **Prompt sensitivity.** The model has an explicit "can't tell" option, which is the honest answer for a model with no access to the site, and it uses that option a lot. A prompt that forces a binary choice would raise the bug recall of `text` and also its false positives. The prompt was not tuned.
- **One reply was truncated.** `giftcard_locale` text r1 hit the 700-token cap mid-reasoning. Its verdict (`not_a_bug`) was taken from the partial JSON.
- **The H columns come from a different run** (20261128-123221) on the same 4 scenarios and gold steps. The pipeline agents were not re-run here.
