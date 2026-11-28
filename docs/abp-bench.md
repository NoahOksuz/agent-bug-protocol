# ABP-Bench: plan

**Purpose:** one honest results table for the pitch. It answers three questions: does the H agent reproduce real bugs from a customer's report, does it avoid calling documented behaviour a bug, and how fast is it.

**Budget:** 37 H sessions, about 20 minutes of wall time, never more than 3 sessions at once.

- **Runner:** `scripts/abp_bench.py`
- **Scenarios:** `bench/scenarios.json`
- **Output:** `bench/results/<timestamp>/` (gitignored)

---

## 1. Scenarios

The scenarios come from the recommended demo set in `docs/demo-bugs.md`. Each bug is chosen so that support "can't reproduce" it. The twin sends the same complaint about the same £53 basket but expects the opposite verdict.

| id | Kind | Status | Gold steps → expected minimal | Evidence the oracle uses |
|---|---|---|---|---|
| `delivery_threshold` | bug | **pending** | 13 → 5 (kept 1, 3, 6, 12, 13) | 500 at `/checkout`, `OrderTotalMismatch: basket total does not match repriced order` |
| `delivery_threshold_twin` | not_a_bug | **pending** | 7 | `/help`: sale items don't count toward £50. Checkout succeeds. |
| `giftcard_locale` | bug | **pending** | 13 → 6 (kept 1, 2, 6, 8, 10, 13) | 500 at `/checkout`, `GiftCardIssueError: gift card amount outside allowed range` |
| `kettle_resurrect` | bug | **pending** | 12 → 5 (kept 1, 7, 9, 10, 12) | Symptom only: the kettle is back on "Review your order". No 500. |
| `bug1` | bug | ready (legacy) | 12 | 500 at `/checkout`, `ValueError: payment amount must be positive` |
| `bug2` | bug | ready (legacy) | 3 | 500 at `/cart/delivery`, `ValueError: month must be in` |
| `notabug` | not_a_bug | ready (legacy) | 3 | `/help` lists SAVE50, but the customer typed SAVE5O |

**Status:**
- `pending` means the bug is designed but not yet in `shop/app.py`. The runner skips pending scenarios unless you pass `--include-pending`. Flip a scenario to `"ready"` once the shop implements it and a single rehearsal replay passes.
- The legacy three stay runnable for `--mock` and regression checks. They are not on the slide unless the shop still serves them on the day.

**What is in a scenario:**
- `gold_steps` is the full, noisy customer recording written as a `ReproSteps`. It is what a perfect vision model would extract.
- `essential_steps` and `expected.minimal_steps` give the original step numbers that the minimiser should keep.
- `error_signature` uses the same normalisation as `pipeline.minimise._sig`: the path plus the exception text up to the first comma or digit.

## 2. Input conditions

| Condition | What is replayed | Measures | In the default plan? |
|---|---|---|---|
| **(i) gold** | Hand-written `gold_steps` | Agent ability alone (replay + judgement) | **Yes**: headline |
| **(ii) vision** | Steps extracted by Holo4 from the scenario's `recording` (keyframes → `extract_steps`) | End to end, plus extraction accuracy | Optional: +4 sessions |
| **(iii) noisy** | Not a separate condition | The demo recordings already carry 7–8 noise steps out of 12–13, so minimising the gold steps *is* the noisy-recording test | Covered by the minimise phase |

**How (ii) works:**
- It needs `recording` (a video path) or `vision_steps` (a cached `steps.json`) in the scenario.
- Extraction runs once per scenario before the matrix. These are VLM calls, not H sessions.
- In `--mock` and `--dry-run` the VLM is never called. Vision cells run only from cached `vision_steps`.

## 3. Matrix and repeats

| Phase | Cells | Sessions | Est. wall time (3 concurrent) |
|---|---|---|---|
| 1. Matrix, gold | 4 demo scenarios × {`repro-qa`, `h/web-surfer-flash`} × 3 repeats | **24** | ~12.5 min |
| 2. Minimise | `delivery_threshold` (hero) with `repro-qa`: 12 leave-one-out trials + 1 verify. The baseline is reused from phase 1. | **13** | ~7.3 min |
| **Total** | | **37** | **~20 min** |
| Optional (ii) | 4 scenarios × `repro-qa` × 1 run on vision-extracted steps | +4 | +2 min |
| Optional pro | `h/web-surfer-pro` on hero + twin × 1 run | +2 | +2 min |

**How the time is estimated:**
- The runner fits the 30 measured replays: per-session time ≈ 32 s + 3.6 s × steps (3 steps ≈ 43 s, 12 steps ≈ 75 s).
- Sessions are scheduled greedily onto 3 slots.
- A ×1.25 tail factor is applied, because each parallel wave finishes at its slowest run. Without it, the measured 7-minute minimise predicts at about 5.6 minutes.
- `--dry-run` prints the figure for any configuration.

**Concurrency plan:**
- The matrix uses a `ThreadPoolExecutor` capped at 3. The hard cap is in code: `--concurrency` can only lower it.
- The minimise phase starts only after the matrix has drained. It then uses `minimise(max_workers=3)`, which also caps itself at the account's free session slots.
- **Don't run the bench during a live demo segment**, because the demo needs 2 of the 3 slots.

**Ordering:** cells are interleaved (rep → scenario → agent). This way both agents see the same platform conditions, and a run stopped halfway still leaves balanced partial data.

**Fallback is off by default** (`fallback=False`). Each row is then one agent, and a crashed session counts as a miss rather than being rescued by `h/web-surfer-pro`. Use `--fallback` to measure product behaviour instead.

**Isolation:**
- Every replay gets an explicit run tag, `abp<hex>-NNN`, passed to `replay(run_tag=...)`. The shop then stamps that run's `/logs` rows, so concurrent runs can't steal each other's Error IDs.
- Shop state is per browser `sid`.
- **Never hit `/reset` during a bench run.** It clears every cart and all logs.

## 4. Metrics

| Metric | Definition | Where |
|---|---|---|
| **Reproduction rate** | Bug runs with verdict `reproduced` ÷ all bug runs. Incomplete runs count as misses. | Headline |
| **False-positive rate** | Not-a-bug runs with verdict `reproduced` ÷ all not-a-bug runs. The verdict follows `runner.verdict_of`: `expected_behavior` wins. | Headline |
| **Correct verdict** | Verdict equals the expected verdict, across all runs | Headline |
| **Error-ID match** | Among reproduced runs on 500-raising bugs: the Error ID the agent quoted is in this run's tagged server log, *and* that log row has the expected signature | Headline |
| **Median / p90 time to verdict** | Wall time of the `replay()` call (browser start + agent + log cross-check), completed runs only. p90 is nearest rank. | Headline |
| **Step reduction** | 1 − minimal ÷ original, from `minimise()`. Also whether the kept set **equals** `expected.minimal_steps`. | Minimise table |
| **Extraction accuracy** (ii) | Extracted steps are aligned to gold in order (DP alignment). Per-step exact match requires: same action, same value (case- and character-exact, so `SAVE5O`≠`SAVE50` and `50,00`≠`50.00`), and the same target after normalisation (token Jaccard ≥ 0.5, since targets are free text). Reports recall, precision and "trigger steps preserved" (every essential step matched exactly). | Extraction table |

**Why the minimise check matters:** "matches the expected minimal set" is a correctness check, not just a ratio. An early minimise on `bug1`, in `runs/20261128-110511-9991`, ran before strict mode existed. It kept only steps [1, 7, 9]: go to the shop home page, type SAVE50, type 1. Its verification replay passed anyway, because the agent re-did the dropped "add 3 blenders / apply / checkout" steps from the complaint text. A 12 → 3 reduction would have looked great and been wrong. Strict mode has since been added to `build_instruction(strict=True)`. The bench verifies that the minimiser keeps exactly the steps the bug needs.

**Small-n honesty:**
- Every cell reports k/n.
- With 3 repeats × 3 bugs = 9 bug runs per agent, one run is 11 points.
- The twin gives 3 false-positive trials per agent. "0/3 false positives" is a demo fact, not a rate. Say "0 of 3" on stage, never "0%".

## 5. Commands

```bash
# Plan only (no sessions):
uv run python scripts/abp_bench.py --dry-run --include-pending \
  --scenarios delivery_threshold,delivery_threshold_twin,giftcard_locale,kettle_resurrect \
  --minimise delivery_threshold

# Harness check against the shop (simulator, 0 H sessions):
uv run python scripts/abp_bench.py --mock --shop http://localhost:8001 --minimise bug1

# THE REAL RUN (37 sessions, ~20 min). Run it only once the four demo scenarios are status=ready:
uv run python scripts/abp_bench.py \
  --scenarios delivery_threshold,delivery_threshold_twin,giftcard_locale,kettle_resurrect \
  --agents repro-qa,h/web-surfer-flash --repeats 3 --minimise delivery_threshold

# Optional end to end (+4 sessions): first add "recording" or "vision_steps" to the scenarios
uv run python scripts/abp_bench.py --conditions vision --agents repro-qa --repeats 1 \
  --scenarios delivery_threshold,delivery_threshold_twin,giftcard_locale,kettle_resurrect
```

**Output files:**
- `results.jsonl` has one row per replay: verdict, expected verdict, Error IDs reported and logged, signature hit, wall time, session id, run tag. It also has one row per minimise and one per extraction.
- `summary.md` contains the slide table, the per-agent headline, a per-scenario breakdown, the minimise and extraction tables, and the definitions.
- `runs/<cell>/` holds each replay's `result.json` and screenshots, for agent-view links.

## 6. What goes on the slide

The runner writes this as the `## Slide` section of `summary.md`. Copy the numbers from there; the cells below are placeholders.

> **ABP-Bench**: 4 scenarios (3 planted bugs + 1 not-a-bug twin), 3 runs each, live H cloud browser
>
> | | `repro-qa` (Holo4-35B-A3B) | `h/web-surfer-flash` |
> |---|---|---|
> | Real bugs reproduced | k/9 | k/9 |
> | Not-a-bug called a bug | k/3 | k/3 |
> | Error ID matched to server log | k/k | k/k |
> | Median (p90) time to verdict | NN s (NN s) | NN s (NN s) |
> | Shortest repro, hero bug | 13 → N steps · 13 sessions · N min | |
>
> *Footnote: planted bugs on our own demo shop, small n, run on <date/time>; raw runs in `bench/results/<ts>/`.*

**Talk track:**
- "Same sentence, opposite verdicts: k of 3 times it said 'bug' to the real one and 'documented policy' to the twin."
- "Every bug verdict is checked against the server log by Error ID; it isn't just the agent's word."

## 7. Threats to validity (say them before a judge does)

- **We wrote the bugs.** All scenarios are planted in our own shop, and that shop is designed so the agent can reach every element. This is a capability demo, not a field study.
- **Small n.** There are 9 bug runs and 3 not-a-bug runs per agent. Report counts.
- **One kind of not-a-bug.** Each "documented behaviour" case is a Help-page policy. A wider false-positive set would need more twins, such as the optional twins in `docs/demo-bugs.md` (#2: UK site rejects "50,00"; #3: saved basket merges on sign-in).
- **The symptom-only bug (`kettle_resurrect`) uses the agent's own judgement as the oracle.** There is no 500 to cross-check, so its Error-ID column is n/a by design.
- **Mock is not an agent.** `REPLAY_MOCK=1` is a rule-based simulator that ignores `--agents`. It only proves the harness and the shop wiring. Its summary is stamped "MOCK, not for the slide", and the simulator doesn't know the new demo endpoints.
- **The gold condition skips the vision step.** The end-to-end claim needs condition (ii). Without it, say "given the steps" on stage.
