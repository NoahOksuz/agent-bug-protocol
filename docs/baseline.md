# Baseline agent: bare VLM vs the ABP pipeline

`src/abp/pipeline/baseline_agent.py` is a minimal computer-use loop. ABP-Bench uses it to compare a **plain
vision-language model** with our pipeline (`repro-qa` + strict replay prompt + `fetch_server_logs` +
documented-exception rules + server-log cross-check), on the same scenarios and gold steps.

## What the baseline gets

- **Browser:** local headless Chrome (`/usr/bin/google-chrome-stable` unless `BASELINE_CHROME` is set, 1280×800). It opens
  `<shop><start_path>?run=<tag>`, so the shop's log tags every request with this run, as `replay()` does.
- **Each turn** (max `BASELINE_MAX_STEPS`, default 25), the model receives:
  - the task prompt;
  - the current URL;
  - its last 6 actions as text;
  - only the **latest** screenshot (JPEG, one image per request).
- **Action format:** the model answers with one JSON action: `click {x,y}`, `type {text}`,
  `press {key}`, `scroll {dy}`, `goto {path}` or `done {reproduced, expected_behavior, observed, error_text}`.
- **Parsing:** JSON is pulled out of prose or code fences. One retry on a parse failure; the run
  stops after 3 unparseable turns.
- **Prompt:** plain. It contains the complaint, the numbered gold steps (same wording as the
  pipeline's step list) and the action schema. No strict-replay rules, no documented-exception
  rule, no log tool.
- **Scoring:** after the run, the run-tagged log (`GET <shop>/logs?run=<tag>`) is read **for scoring
  only**. It never changes the baseline's verdict or error text; the pipeline's log promotion is
  not applied.
- **Result:** a `ReplayOutcome` with `agent="baseline:<model>"`, scored by the bench exactly like
  `replay()` results.
- **Artifacts** (in each run's folder `bench/results/<stamp>/runs/<cell>/`):
  - `prompt.txt`
  - `screens/NNN.jpg`
  - `actions.jsonl` (raw reply, parsed action, mapped viewport pixels, model latency)
  - `summary.json` (steps used, parse failures)
  - `result.json`

## Config (`.env` or exported)

| Key | Meaning |
|---|---|
| `BASELINE_BASE_URL` | OpenAI-compatible base, e.g. `http://localhost:8100/v1` |
| `BASELINE_API_KEY` | Bearer token. Leave empty for llama.cpp/vLLM without auth. If empty and the base URL is `api.hcompany.ai`, `VLM_API_KEY` is used. |
| `BASELINE_MODEL` | Model string sent in each request; it is also the bench label |
| `BASELINE_COORDS` | `pixels` = x,y in pixels of the screenshot sent (1280×800); `norm1000` = 0–1000 grid |
| `BASELINE_MAX_STEPS` | Default 25 |
| `BASELINE_EXTRA_BODY` | JSON merged into each request, e.g. `{"chat_template_kwargs":{"enable_thinking":false}}` |
| `BASELINE_CONCURRENCY` | Parallel baseline runs. Default 4. This pool is separate from `H_MAX_CONCURRENCY`. |
| `BASELINE_LABEL` | Optional override for the summary column label |

### Which coordinate mode?

Always calibrate. Send a screenshot with a known button position and compare (the tests show how).

| Model | Mode | Notes |
|---|---|---|
| **Qwen2.5-VL** | `pixels` | Absolute pixels of the image it saw. Our 1280×800 JPEG goes through the default processor (`smart_resize`, ×28 grid), so the model sees about 1288×812. The resulting error is under 1%, about 8 px. If the server sets a smaller `max_pixels`, the model sees a smaller image. Then either raise `max_pixels`, or expect a scale offset in clicks. |
| **Qwen3-VL** | `norm1000` | |
| **Qwen3.8-27B** (llama.cpp) | `norm1000` | **Measured:** Cart link at (264,26) px came back as (207,31); a button at (838,576) px came back as (654,718). |
| **holo4-27b** (H Models API) | `norm1000` | **Measured:** Help link at (438,26) px came back as (340,33). |

The mapper also accepts 0–1 fractions in either mode, and clamps every point to the viewport.

## Running against a self-hosted Qwen (GPU box)

1. **Open the tunnel** (llama-server on the box; replace `<port>` with its port, often 8080):
   ```bash
   ssh -N -L 8100:localhost:<port> <user>@<your-gpu-host>
   curl -s http://localhost:8100/v1/models | head -c 200   # should list the GGUF
   ```
2. **Point the harness at it** (`.env` or export). llama-server accepts any model string, so the
   model name you set becomes the label:
   ```bash
   export BASELINE_BASE_URL=http://localhost:8100/v1
   export BASELINE_MODEL=Qwen3.8-27B            # Qwen2.5-VL: e.g. Qwen2.5-VL-7B-Instruct
   export BASELINE_COORDS=norm1000              # Qwen2.5-VL: pixels
   export BASELINE_EXTRA_BODY='{"chat_template_kwargs":{"enable_thinking":false}}'   # Qwen3.x: fast turns
   export BASELINE_CONCURRENCY=4                # <= llama-server --parallel
   ```
3. **Smoke test.** One scenario, baseline only, against your own shop copy. The browser is local,
   so no tunnel to the shop is needed:
   ```bash
   uv run abp shop --port 8005 &
   uv run python scripts/abp_bench.py --agents "" --baseline --repeats 1 --scenarios notabug \
       --shop http://localhost:8005
   ```
   Expected: `ok notabug ... verdict=not_a_bug` in about 15 s.
4. **Pipeline vs baseline on the same scenarios.** The `repro-qa` rows use H sessions:
   ```bash
   uv run python scripts/abp_bench.py --agents repro-qa --baseline --repeats 3 \
       --scenarios notabug,bug1,delivery_threshold,delivery_threshold_twin
   ```
   `--dry-run` prints the matrix, baseline rows included, without running anything. The summary
   table gets a `Qwen3.8-27B (no pipeline)` column.

**Shop URL.** Both agents must hit a shop whose `/logs` the bench can read. The `repro-qa` rows run
in H's cloud browser, so for a mixed run `SHOP_URL` must be the public tunnel URL. The baseline's
local Chrome can use either URL.

## Measured so far (gold steps, 1 run each, own shop on :8005)

| Scenario | Kind | Qwen3.8-27B (no pipeline) | holo4-27b stand-in (no pipeline) |
|---|---|---|---|
| notabug | not-a-bug | not_a_bug ✔ (16 s) | not_a_bug ✔ (8–10 steps, 15 s) |
| bug1 | bug | not_a_bug ✘ (13 steps, 33 s). Typed "1" into the qty box without selecting it, so 3 became 31 and the bug never fired. | reproduced ✔, Error ID matched (15 steps, 27 s) |
| delivery_threshold | bug | reproduced ✔, Error ID matched (34 s) | reproduced ✔, Error ID matched (19 steps, 44 s) |
| delivery_threshold_twin | not-a-bug | reproduced ✘ (7 steps, 21 s). False positive: called the documented SALE exclusion a bug. | not run |

Qwen results: `bench/results/20261128-143250/` (gitignored, so not in the repo). The Holo stand-in runs were written to a scratch folder and are not in the repo. The first Holo attempt on the two bug scenarios failed with HTTP 429 (the API's 30 RPM limit); the backoff now handles that.

## Limitations

- **Different browsers.** The baseline uses local headless Chrome; `repro-qa` uses H's cloud
  browser. Times are not like for like: the baseline has no cloud browser start-up, but it pays
  per-turn model latency.
- **No memory of earlier screens.** The model sees only the latest screenshot plus its last 6
  actions as text.
- **Raw actions.** `type` types into whatever has focus; it does not clear the field. That is
  realistic for computer use, but it caused the bug1 miss (the model could have sent
  `press Control+a` first, as holo4-27b did).
- **Rate limits.** The H Models API stand-in is limited to 30 RPM per account. 429s back off and
  honour Retry-After; run the stand-in at `--baseline-concurrency 1`.
- **Mock mode.** `--mock` affects only H rows. Baseline rows always call the real model.
