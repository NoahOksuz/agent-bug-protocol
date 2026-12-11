# ABP-Bench results (20261128-123221)

Design and scenario definitions: `docs/abp-bench.md`.

Scenarios: delivery_threshold, delivery_threshold_twin, giftcard_locale, kettle_resurrect · repeats: 3 · concurrency: 3 · fallback agent: off · sessions: 37 · wall: 20.6 min

## Headline: hand-written gold steps (agent only)

| Agent | Real bugs reproduced | False positives on not-a-bugs | Correct verdict (all) | Error ID matched to server log | Median / p90 time to verdict | Runs |
|---|---|---|---|---|---|---|
| `repro-qa` | 9/9 (100%) | 0/3 (0%) | 12/12 (100%) | 6/6 (100%) | 78s / 96s | 12 |
| `h/web-surfer-flash` | 9/9 (100%) | 0/3 (0%) | 12/12 (100%) | 6/6 (100%) | 81s / 96s | 12 |

## Summary

ABP-Bench: 4 scenarios (3 planted bugs + 1 not-a-bug twin), 3 runs each, live cloud browser

| | `repro-qa` | `h/web-surfer-flash` |
|---|---|---|
| Real bugs reproduced | 9/9 | 9/9 |
| Not-a-bug called a bug (false positive) | 0/3 | 0/3 |
| Error ID matched to server log | 6/6 | 6/6 |
| Median (p90) time to verdict | 78s (96s) | 81s (96s) |
| Shortest repro, delivery_threshold | 13 → 13 steps, 13 sessions, 9 min (`repro-qa`) | |

## Per scenario

| Scenario | Kind | Condition | Agent | Correct | Verdicts | Median time | Incomplete |
|---|---|---|---|---|---|---|---|
| delivery_threshold | bug | gold | `repro-qa` | 3/3 (100%) | reproduced×3 | 96s | 0 |
| delivery_threshold | bug | gold | `h/web-surfer-flash` | 3/3 (100%) | reproduced×3 | 96s | 0 |
| delivery_threshold_twin | not_a_bug | gold | `repro-qa` | 3/3 (100%) | not_a_bug×3 | 57s | 0 |
| delivery_threshold_twin | not_a_bug | gold | `h/web-surfer-flash` | 3/3 (100%) | not_a_bug×3 | 68s | 0 |
| giftcard_locale | bug | gold | `repro-qa` | 3/3 (100%) | reproduced×3 | 93s | 0 |
| giftcard_locale | bug | gold | `h/web-surfer-flash` | 3/3 (100%) | reproduced×3 | 80s | 0 |
| kettle_resurrect | bug | gold | `repro-qa` | 3/3 (100%) | reproduced×3 | 76s | 0 |
| kettle_resurrect | bug | gold | `h/web-surfer-flash` | 3/3 (100%) | reproduced×3 | 88s | 0 |

## Minimisation (leave-one-out)

| Scenario | Agent | Steps in → out | Step reduction | Matches expected minimal set | Sessions | Wall time |
|---|---|---|---|---|---|---|
| delivery_threshold | `repro-qa` | 13 → 13 | 0% | no (kept [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13], expected [1, 3, 6, 12, 13]) | 13 | 9.4 min |

## Definitions

- **Real bugs reproduced**: runs on `kind=bug` whose verdict is `reproduced`. Runs that did not complete (failed, timed out, errored) count as misses.
- **False positives**: runs on `kind=not_a_bug` whose verdict is `reproduced`, i.e. documented behaviour called a bug. (`not_reproduced` on a not-a-bug is not a false positive, but it is not a correct verdict either.)
- **Correct verdict**: verdict equals the scenario's expected verdict (`reproduced` / `not_a_bug`).
- **Error ID matched**: among reproduced runs on bugs that raise a server 500, the agent quoted an Error ID that the shop's run-tagged log holds for that run, and the log row has the expected exception signature.
- **Time to verdict**: wall time of the `replay()` call (cloud browser start + agent + log cross-check), completed runs only. p90 is nearest rank; with n < 10 it is close to the max.
- Percentages on n ≤ 12 are coarse: one run is 8–33 points. Report k/n.

## Shortest-repro rerun after the keep-last-step fix (20261128-125548)

## Minimisation (leave-one-out)

| Scenario | Agent | Steps in → out | Step reduction | Matches expected minimal set | Sessions | Wall time |
|---|---|---|---|---|---|---|
| delivery_threshold | `repro-qa` | 13 → 5 | 62% | yes | 12 | 7.2 min |


## Shortest repro with a raised H session limit (12 parallel sessions, 20261128-135111)

## Minimisation (leave-one-out)

| Scenario | Agent | Steps in → out | Step reduction | Matches expected minimal set | Sessions | Wall time |
|---|---|---|---|---|---|---|
| delivery_threshold | `repro-qa` | 13 → 5 | 62% | yes | 12 | 3.4 min |

