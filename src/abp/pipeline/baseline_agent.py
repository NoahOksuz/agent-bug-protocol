"""Baseline browser agent for ABP-Bench: a plain vision-language model driving local Chrome, no pipeline.

What the baseline gets (and does not get), so the comparison with `repro-qa` stays honest:
  * the customer's complaint and the same gold steps the pipeline gets, in a plain prompt;
  * one screenshot per turn (the latest only), the current URL and its last few actions as text;
  * a tiny action space: click / type / press / scroll / goto / done.
  NOT: the strict-replay rules, the documented-exception rule, the fetch_server_logs tool or the
  server-log cross-check / promotion. The run-tagged shop log is read after the run only so that
  ABP-Bench can score the Error-ID match exactly as it does for replay().

    run(steps, complaint, job_dir=None, shop_url=None, run_tag=None, model=None) -> ReplayOutcome

Config (env / .env, read through pipeline.config.settings):
  BASELINE_BASE_URL   OpenAI-compatible base URL, e.g. http://localhost:8100/v1
  BASELINE_API_KEY    bearer token (may be empty for a local vLLM; empty + api.hcompany.ai -> VLM_API_KEY)
  BASELINE_MODEL      model name as served, e.g. Qwen/Qwen2.5-VL-7B-Instruct
  BASELINE_COORDS     pixels  : x,y in pixels of the screenshot the model saw (Qwen2.5-VL)
                      norm1000: x,y on a 0-1000 grid (Qwen3-VL, Holo)
  BASELINE_MAX_STEPS  default 25
  BASELINE_EXTRA_BODY JSON merged into each request, e.g. {"chat_template_kwargs":{"enable_thinking":false}}
  BASELINE_TIMEOUT_S  whole-run wall clock cap, default 600
  BASELINE_CHROME     browser binary, default /usr/bin/google-chrome-stable
Artifacts in job_dir: prompt.txt, screens/NNN.jpg, actions.jsonl, result.json.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx

from abp.pipeline.config import settings
from abp.pipeline.models import ReplayOutcome, ReproResult, ReproSteps
from abp.pipeline.replay import _as_bool, _describe_step, _join, _shop, _tagged, fetch_server_errors

log = logging.getLogger(__name__)

VIEW_W, VIEW_H = 1280, 800
HISTORY = 6                       # last N actions shown to the model as text
CHROME = "/usr/bin/google-chrome-stable"
ACTIONS = {"click", "type", "press", "scroll", "goto", "done"}

ChatFn = Callable[[list[dict]], str]


# ----------------------------------------------------------------------------- config
def _int(name: str, default: int) -> int:
    try:
        return int(str(getattr(settings, name) or default))
    except ValueError:
        return default


def config(model: str | None = None) -> dict:
    coords = (settings.BASELINE_COORDS or "pixels").strip().lower()
    if coords not in ("pixels", "norm1000"):
        raise ValueError(f"BASELINE_COORDS must be pixels or norm1000, got {coords!r}")
    base_url = (settings.BASELINE_BASE_URL or "").rstrip("/")
    api_key = settings.BASELINE_API_KEY or ""
    if not api_key and "api.hcompany.ai" in base_url:   # stand-in: H Models API reuses the VLM key
        api_key = settings.VLM_API_KEY or ""
    return {
        "base_url": base_url,
        "api_key": api_key,
        "model": model or settings.BASELINE_MODEL or "",
        "coords": coords,
        "max_steps": _int("BASELINE_MAX_STEPS", 25),
        "timeout_s": _int("BASELINE_TIMEOUT_S", 600),
        "chrome": settings.BASELINE_CHROME or CHROME,
        "extra_body": _extra_body(),
    }


def _extra_body() -> dict:
    """BASELINE_EXTRA_BODY: JSON merged into every request, e.g. for llama.cpp / vLLM Qwen3 without
    thinking: {"chat_template_kwargs": {"enable_thinking": false}}. Opt-in: the H API rejects unknown keys."""
    raw = (settings.BASELINE_EXTRA_BODY or "").strip()
    if not raw:
        return {}
    val = json.loads(raw)
    if not isinstance(val, dict):
        raise ValueError("BASELINE_EXTRA_BODY must be a JSON object")
    return val


# ----------------------------------------------------------------------------- prompt
def build_task(steps: ReproSteps, complaint: str, shop_url: str, coords: str,
               img_w: int = VIEW_W, img_h: int = VIEW_H) -> str:
    """The baseline condition's prompt: complaint + gold steps + action schema. Nothing else."""
    numbered = "\n".join(f"{i}. {_describe_step(s, shop_url)}" for i, s in enumerate(steps.steps, 1))
    where = (f"x and y are pixel coordinates in the screenshot ({img_w}x{img_h}, origin top-left)"
             if coords == "pixels" else
             "x and y are on a 0-1000 grid over the screenshot (0,0 = top-left, 1000,1000 = bottom-right)")
    return f"""You are testing a website ({shop_url}). A customer reported: "{complaint.strip()}"
Steps they took:
{numbered}

Reproduce it and decide whether it is a real bug, the site working as documented, or not reproducible.
Answer with done when finished.

Each turn you get a screenshot of the browser. Reply with exactly ONE JSON object, one of:
{{"action": "click", "x": <x>, "y": <y>}}
{{"action": "type", "text": "<text>"}}            (replaces the focused field's text; click the field first)
{{"action": "press", "key": "Enter"}}             (any key or combo, e.g. "Tab", "Control+a", "Backspace")
{{"action": "scroll", "dy": <pixels, positive = down>}}
{{"action": "goto", "path": "/cart"}}              (a path on this site)
{{"action": "done", "reproduced": <true|false>, "expected_behavior": <true|false>, "observed": "<what happened, values quoted exactly>", "error_text": "<exact error message / Error ID shown, or null>"}}
{where}.
In done: reproduced = the customer's problem happened for you; expected_behavior = the site is working
as designed/documented (not a bug)."""


# ----------------------------------------------------------------------------- parsing
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)


def _json_objects(text: str):
    """Yield every top-level {...} in text that parses as JSON (brace matching, strings respected)."""
    i = 0
    while (start := text.find("{", i)) != -1:
        depth, in_str, esc = 0, False, False
        for j in range(start, len(text)):
            ch = text[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        yield json.loads(text[start: j + 1])
                    except ValueError:
                        pass
                    i = j + 1
                    break
        else:
            return


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = re.search(r"-?\d+(?:\.\d+)?", v)
        return float(m.group(0)) if m else None
    return None


def normalise_action(d: Any) -> dict | None:
    """Validate/repair one action dict; None if unusable."""
    if not isinstance(d, dict):
        return None
    if "action" not in d:
        for k in ("type", "name", "action_type"):     # {"type":"click",...} style
            if isinstance(d.get(k), str) and d[k].lower() in ACTIONS:
                d = {**d, "action": d[k]}
                break
    a = str(d.get("action", "")).strip().lower()
    if a in ("left_click", "tap"):
        a = "click"
    if a in ("navigate", "open", "visit"):
        a = "goto"
    if a in ("key", "keypress", "hotkey"):
        a = "press"
    if a in ("finish", "answer", "terminate", "stop"):
        a = "done"
    if a not in ACTIONS:
        return None
    if a == "click":
        x, y = _num(d.get("x")), _num(d.get("y"))
        pt = d.get("coordinate") or d.get("point") or d.get("position")
        if (x is None or y is None) and isinstance(pt, (list, tuple)) and len(pt) >= 2:
            x, y = _num(pt[0]), _num(pt[1])
        if (x is None or y is None) and isinstance(d.get("bbox"), (list, tuple)) and len(d["bbox"]) == 4:
            b = [_num(v) for v in d["bbox"]]
            if None not in b:
                x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        if x is None or y is None:
            return None
        return {"action": "click", "x": x, "y": y}
    if a == "type":
        t = d.get("text", d.get("value", d.get("content")))
        return None if t is None else {"action": "type", "text": str(t)}
    if a == "press":
        k = d.get("key", d.get("keys", d.get("text")))
        if isinstance(k, list):
            k = "+".join(map(str, k))
        return None if not k else {"action": "press", "key": str(k)}
    if a == "scroll":
        dy = _num(d.get("dy", d.get("delta_y", d.get("amount"))))
        if dy is None:
            dy = {"up": -600.0, "down": 600.0}.get(str(d.get("direction", "down")).lower(), 600.0)
        return {"action": "scroll", "dy": dy}
    if a == "goto":
        p = d.get("path", d.get("url"))
        return None if not p else {"action": "goto", "path": str(p)}
    rep = _as_bool(d.get("reproduced"))
    exp = _as_bool(d.get("expected_behavior", d.get("expected_behaviour")))
    err = d.get("error_text")
    return {"action": "done", "reproduced": bool(rep), "expected_behavior": bool(exp),
            "observed": str(d.get("observed") or d.get("summary") or ""),
            "error_text": None if err in (None, "", "null") else str(err),
            **({"_missing_reproduced": True} if rep is None else {})}


def parse_action(text: str | None) -> dict | None:
    """Extract one action from a model reply: bare JSON, a ```json fence, or JSON buried in prose.
    The first object that validates wins (fenced blocks are tried first)."""
    if not text:
        return None
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    candidates = [m.group(1) for m in _FENCE.finditer(text)] + [text]
    for chunk in candidates:
        for obj in _json_objects(chunk):
            items = obj if isinstance(obj, list) else [obj]
            for it in items:
                act = normalise_action(it)
                if act:
                    return act
    return None


# ----------------------------------------------------------------------------- coordinates
def to_viewport(x: float, y: float, coords: str, img_w: int = VIEW_W, img_h: int = VIEW_H,
                view_w: int = VIEW_W, view_h: int = VIEW_H) -> tuple[int, int]:
    """Model coordinates -> CSS pixels in the viewport, clamped on-screen.
    pixels: (x, y) in the image the model was sent (img_w x img_h); norm1000: 0-1000 grid.
    A 0-1 float pair is accepted in either mode (some models answer in fractions)."""
    if 0 <= x <= 1 and 0 <= y <= 1 and (isinstance(x, float) and not x.is_integer()
                                         or isinstance(y, float) and not y.is_integer()):
        fx, fy = x, y
    elif coords == "norm1000":
        fx, fy = x / 1000.0, y / 1000.0
    else:
        fx, fy = x / img_w, y / img_h
    px = min(view_w - 1, max(0, round(fx * view_w)))
    py = min(view_h - 1, max(0, round(fy * view_h)))
    return px, py


# ----------------------------------------------------------------------------- model call
def make_chat(cfg: dict) -> ChatFn:
    if not cfg["base_url"] or not cfg["model"]:
        raise RuntimeError("BASELINE_BASE_URL and BASELINE_MODEL must be set (see docs/baseline.md)")
    headers = {"Content-Type": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    client = httpx.Client(timeout=httpx.Timeout(180.0, connect=15.0), headers=headers)

    def chat(messages: list[dict]) -> str:
        body = {"model": cfg["model"], "messages": messages, "temperature": 0.0, "max_tokens": 700,
                **cfg["extra_body"]}
        last: Exception | None = None
        for attempt in range(6):
            try:
                r = client.post(f"{cfg['base_url']}/chat/completions", json=body)
                if r.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(f"HTTP {r.status_code}: {r.text[:200]}", request=r.request, response=r)
                r.raise_for_status()
                msg = r.json()["choices"][0]["message"]
                content = msg.get("content")
                if isinstance(content, list):   # some servers return content parts
                    content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
                return content or ""
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                last = exc
                if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None \
                        and exc.response.status_code in (400, 401, 403, 404, 422):
                    break
                if attempt == 5:
                    break
                wait = 2.0 * (attempt + 1)
                resp = getattr(exc, "response", None)
                if resp is not None and resp.status_code == 429:   # rate limit (H API: 30 RPM)
                    wait = max(_num(resp.headers.get("retry-after")) or 0.0, 10.0 * (attempt + 1))
                time.sleep(wait)
        raise RuntimeError(f"model call failed: {type(last).__name__}: {str(last)[:300]}")

    return chat


def _user_turn(step: int, max_steps: int, url: str, history: list[str], jpeg: bytes, note: str = "") -> dict:
    hist = "\n".join(history[-HISTORY:]) or "(none yet)"
    text = (f"Step {step}/{max_steps}. Current URL: {url}\nYour last actions:\n{hist}\n"
            + (f"{note}\n" if note else "")
            + "Here is the current screenshot. Reply with one JSON action.")
    return {"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
        {"type": "text", "text": text}]}


# ----------------------------------------------------------------------------- browser actions
def _same_site(shop_url: str, path: str) -> str:
    if path.startswith(("http://", "https://")):
        return path if path.startswith(shop_url) else _join(shop_url, re.sub(r"^https?://[^/]+", "", path))
    return _join(shop_url, path)


def _perform(page, act: dict, cfg: dict, shop_url: str) -> str:
    a = act["action"]
    if a == "click":
        px, py = to_viewport(act["x"], act["y"], cfg["coords"])
        act["px"], act["py"] = px, py
        page.mouse.click(px, py)
        return f"click ({act['x']:g},{act['y']:g}) -> viewport ({px},{py})"
    if a == "type":  # fill semantics (replace the field's content), like typical agent form-fill tools
        page.keyboard.press("Control+a")
        page.keyboard.type(act["text"], delay=15)
        return f'type "{act["text"]}"'
    if a == "press":
        key = act["key"].strip()
        key = {"enter": "Enter", "return": "Enter", "tab": "Tab", "backspace": "Backspace",
               "escape": "Escape", "esc": "Escape", "ctrl+a": "Control+a"}.get(key.lower(), key)
        page.keyboard.press(key)
        return f"press {key}"
    if a == "scroll":
        page.mouse.move(VIEW_W / 2, VIEW_H / 2)
        page.mouse.wheel(0, act["dy"])
        return f"scroll dy={act['dy']:g}"
    if a == "goto":
        url = _same_site(shop_url, act["path"])
        page.goto(url, wait_until="domcontentloaded", timeout=20000)
        return f"goto {act['path']}"
    return a


def _settle(page) -> None:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=5000)
    except Exception:
        pass
    page.wait_for_timeout(400)


# ----------------------------------------------------------------------------- run
def run(steps: ReproSteps, complaint: str, job_dir: Path | None = None, shop_url: str | None = None,
        run_tag: str | None = None, model: str | None = None,
        on_status: Callable[[dict], None] | None = None, chat: ChatFn | None = None) -> ReplayOutcome:
    """One baseline attempt. Never raises for model/browser trouble: returns status error/failed."""
    from playwright.sync_api import sync_playwright

    cfg = config(model)
    shop_url = _shop(shop_url)
    run_tag = run_tag or f"b{uuid.uuid4().hex[:10]}"
    agent = f"baseline:{cfg['model'] or 'unset'}"
    job_dir = Path(job_dir) if job_dir is not None else None
    if job_dir is not None:
        (job_dir / "screens").mkdir(parents=True, exist_ok=True)
    task = build_task(steps, complaint, shop_url, cfg["coords"])
    if job_dir is not None:
        (job_dir / "prompt.txt").write_text(task)

    def emit(status: str, message: str, shot: str | None = None) -> None:
        if on_status:
            try:
                on_status({"status": status, "message": message, "screenshot": shot, "ts": time.time(),
                           "session_id": run_tag, "agent": agent, "view_url": None})
            except Exception:
                pass

    def logline(row: dict) -> None:
        if job_dir is not None:
            with (job_dir / "actions.jsonl").open("a") as f:
                f.write(json.dumps(row, default=str) + "\n")

    started = time.time()
    status, result, raw = "failed", None, None
    shots: list[str] = []
    history: list[str] = []
    n_steps, parse_failures = 0, 0
    try:
        chat = chat or make_chat(cfg)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=cfg["chrome"], headless=True,
                                         args=["--no-first-run", "--disable-extensions"])
            try:
                ctx = browser.new_context(viewport={"width": VIEW_W, "height": VIEW_H}, locale="en-GB")
                page = ctx.new_page()
                page.goto(_tagged(_join(shop_url, steps.start_path), run_tag), wait_until="domcontentloaded",
                          timeout=30000)
                emit("running", f"{agent} started on {shop_url}")
                for step in range(1, cfg["max_steps"] + 1):
                    if time.time() - started > cfg["timeout_s"]:
                        status = "timed_out"
                        break
                    n_steps = step
                    _settle(page)
                    jpeg = page.screenshot(type="jpeg", quality=75)
                    shot_rel = f"screens/{step:03d}.jpg"
                    if job_dir is not None:
                        (job_dir / shot_rel).write_bytes(jpeg)
                        shots.append(shot_rel)
                    messages = [{"role": "system", "content": task},
                                _user_turn(step, cfg["max_steps"], page.url, history, jpeg)]
                    t0 = time.time()
                    reply = chat(messages)
                    act = parse_action(reply)
                    retried = False
                    if act is None:                       # one retry with a nudge
                        retried = True
                        messages = [{"role": "system", "content": task},
                                    _user_turn(step, cfg["max_steps"], page.url, history, jpeg),
                                    {"role": "assistant", "content": reply or ""},
                                    {"role": "user", "content": "That was not a valid action. Reply with exactly "
                                     "one JSON object from the schema, nothing else."}]
                        reply2 = chat(messages)
                        act = parse_action(reply2)
                        reply = f"{reply}\n--- retry ---\n{reply2}"
                    row = {"step": step, "url": page.url, "screenshot": shot_rel, "reply": reply,
                           "action": act, "retried": retried, "model_s": round(time.time() - t0, 2)}
                    if act is None:
                        parse_failures += 1
                        history.append(f"{step}. (unparseable reply)")
                        row["result"] = "unparseable"
                        logline(row)
                        if parse_failures >= 3:
                            status = "failed"
                            raw = reply
                            break
                        continue
                    if act["action"] == "done":
                        raw = reply
                        notes = "[done answer had no usable 'reproduced' field; assumed false]" \
                            if act.pop("_missing_reproduced", False) else ""
                        result = ReproResult(reproduced=act["reproduced"], expected_behavior=act["expected_behavior"],
                                             observed=act["observed"] or "(no observation given)",
                                             error_text=act["error_text"], steps_taken=history[:], notes=notes)
                        status = "completed"
                        row["result"] = "done"
                        logline(row)
                        emit("completed", f"done after {step} steps", shot_rel)
                        break
                    try:
                        desc = _perform(page, act, cfg, shop_url)
                    except Exception as exc:
                        desc = f"{act['action']} failed: {type(exc).__name__}: {str(exc)[:120]}"
                    history.append(f"{step}. {desc}")
                    row["result"] = desc
                    logline(row)
                    emit("running", desc, shot_rel)
                else:
                    status = "timed_out"
            finally:
                browser.close()
    except Exception as exc:
        log.exception("baseline run failed")
        status = "error"
        result = ReproResult(reproduced=False, expected_behavior=False,
                             observed=f"Baseline run error: {type(exc).__name__}: {exc}", notes="error")
    if result is None:
        why = {"timed_out": f"ran out of steps/time ({n_steps} steps) without a done answer",
               "failed": f"stopped after {parse_failures} unparseable replies"}.get(status, status)
        result = ReproResult(reproduced=False, expected_behavior=False, observed=f"No verdict: {why}.",
                             steps_taken=history[:], notes=why)

    # scoring evidence only: the baseline never saw the log, and its verdict is not changed by it
    errors = fetch_server_errors(shop_url, started - 3.0, run=run_tag)
    errors = [e for e in errors if e.run == run_tag]
    if errors:
        result.notes = (result.notes + " " if result.notes else "") + \
            f"[scoring only: shop logged {len(errors)} server error(s) for this run]"
    outcome = ReplayOutcome(session_id=run_tag, agent=agent, status=status, started_at=started,
                            duration_s=round(time.time() - started, 2), result=result,
                            server_errors=errors, screenshots=shots, raw_answer=raw)
    if job_dir is not None:
        try:
            (job_dir / "result.json").write_text(outcome.model_dump_json(indent=2))
            (job_dir / "summary.json").write_text(json.dumps(
                {"agent": agent, "status": status, "steps_used": n_steps, "parse_failures": parse_failures,
                 "coords": cfg["coords"], "duration_s": outcome.duration_s, "run_tag": run_tag}, indent=2))
        except Exception:
            log.exception("could not write baseline result")
    return outcome
