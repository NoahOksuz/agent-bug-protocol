# Customer screen recordings (demo scenarios)

One "customer" recording per demo scenario. Each one follows the §6 recording script in `docs/demo-bugs.md`, noise steps included.

| file | scenario | length | complaint |
|---|---|---|---|
| `delivery_threshold.mp4` | hero bug (stale £4.99 fee, 500 at checkout) | 48.4 s | `bench/scenarios.json` |
| `delivery_threshold_twin.mp4` | not a bug (sale toaster doesn't count) | 28.8 s | 〃 |
| `giftcard_locale.mp4` | 50,00 → 5 000,00 €, 500 at checkout | 48.4 s | 〃 |
| `kettle_resurrect.mp4` | qty-0 kettle comes back on the review page | 47.9 s | 〃 |

## How they were made

With the shop running (`uv run abp shop`), regenerate with `uv run python scripts/record_demos.py [scenario ...]` (use `--list` to see the ids).

- **Browser:** Playwright for Python (dev dependency) with `record_video`, driving an installed Chromium-family browser headless (`--browser`, `$ABP_CHROME`, or the first one found on PATH). The committed recordings used `/usr/bin/google-chrome-stable` (Chrome 153).
  - Playwright's video encoder needs its own ffmpeg build. The script points a private `PLAYWRIGHT_BROWSERS_PATH` shim at the system `ffmpeg` instead of running `playwright install ffmpeg`.
- **Setup per recording:**
  - a fresh browser context, so each recording has its own `sid` cart cookie;
  - a 1280×720 viewport at 100% zoom;
  - the local shop at `http://localhost:8001/?run=rec-<scenario>`, plus a `run=rec-<scenario>` cookie, so every request (including POSTs) is tagged in `/logs`;
  - `/reset` is never called.
- **On-screen cues, injected with `add_init_script`.** These change only the recording, never the shop.
  - A large arrow cursor with a yellow halo that glides to each target.
  - A red click ripple, an orange outline on the hovered button or link, and a red outline while it is pressed.
  - An orange focus ring on inputs.
  - A bottom-right "Typed …" keystroke badge that appears about 0.35 s after typing stops, like a screencast key overlay. It gives the keyframe extractor a large, settled frame that contains the full typed value.
- **Pacing:**
  - about 0.65 s cursor glide and 0.4 s hover before each click;
  - 1.0–1.3 s hold after each action;
  - longer "reading" hovers on the cues that prove each bug ("Selected: Standard delivery", "unlocked free delivery" + £4.99, "5 000,00 €", "Smart Kettle removed…", "Smart Kettle × 1").
- **Pointer placement:** after a click, the pointer is moved off rows that slide up underneath it. Before any scroll, the pointer is moved to the middle of the page, so no frame shows it resting on a button it never clicked.
- **Endings:** every recording stops after the first error or review page. Nothing is retried.

## Vision-path check (keyframes + steps only, no replay)

For each scenario:

```
uv run python -m abp.pipeline.keyframes demo/recordings/<s>.mp4 <out> 15
uv run python -m abp.pipeline.steps <out> "<complaint>"
```

Keyframes were run once and the VLM step extraction 3 times on the same keyframes. Step 1 (`navigate /`) counts as matched when `start_path == "/"`, since `abp.pipeline.steps` encodes it there. A step matches when its action, target and value all match.

| scenario | keyframes | steps matched / gold | essential steps (3 runs) | misses / extras |
|---|---|---|---|---|
| delivery_threshold | 15 | **11/13**, plus 1 with the right action and target but the wrong value | 5/5 in 3/3 runs. Standard is chosen *before* the coffee in every run | **Miss:** `scroll Product list` (at 1280×720 the home page fits, so there is nothing to scroll). **Value:** coupon read as `FREEDelivery` / `FREEDLIVERY`. The frame clearly shows `FREEDELIVERY`, so this is a VLM reading error on a noise step. **Extras:** `scroll Cart page` (down to the coupon box), and in 2/3 runs `click Coupon code field` / `click Quantity field` before the type steps |
| delivery_threshold_twin | 15 | **7/7** | n/a (not a bug). All 7 in 3/3 runs | none |
| giftcard_locale | 15 | **12/13** | 6/6 in 3/3 runs. `50,00` exact in 3/3 runs | **Miss:** `scroll Product list` (same reason). **Extras:** a `click … field` before each of the 4 type steps |
| kettle_resurrect | 15 | **11/12** | 5/5 in 3/3 runs: qty `0` + **Update Smart Kettle quantity**, never "Remove Smart Kettle" | **Miss:** `scroll Product list`. **Extra:** `scroll Help page` (scrolling down to "Returns") |

Fixes made between takes:

- **Typed values cut off.** The coupon was extracted as `FREEDELIVE`. The keyframe settle window (1 s) caught the field mid-typing. Fixed with the debounced keystroke badge and by moving the pointer off the field while typing.
- **Phantom "Remove Smart Kettle".** It appeared in an earlier take. After "Remove Ceramic Mug", the kettle row slid up under the resting pointer. Fixed by moving the pointer to the status message.
- **Phantom second Checkout.** In one earlier take the model added "Back to cart → Checkout", prompted by "Tried three times" in the complaint. The final hover now rests on the heading, away from the "Back to cart" link.

## Remaining caveats

- **Home-page scroll noise is unobservable.** The gold "scroll Product list" step can't be seen at 1280×720, 100% zoom. To capture it, re-record at 125% zoom (`--zoom 1.25`) or on a shorter window. That forces more scrolling on the cart, which costs keyframes from the 15-frame budget.
- **Focus clicks.** The extra `click … field` steps are harmless for replay. They add noise steps that minimise drops.
- **Length.** The recordings are 48 s, a little over the ~40 s target. Use `--slow 0.7` for shorter takes, then re-check extraction.
- **VLM variability.** Extraction varies a little between calls even at temperature 0, so re-run the steps check if the model changes.
