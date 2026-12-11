"""[3] Replay: an H Company computer-use agent replays the extracted steps on the demo shop.

Public API (called by the server from a background thread):

    replay(steps, complaint, job_dir=None, on_status=None, agent=None, shop_url=None, fallback=True)
        -> ReplayOutcome
    build_instruction(steps, complaint, shop_url) -> str
    coerce_result(answer) -> ReproResult

How the live run works (hai-agents SDK 1.7.x):
  * `Client(api_key=..., base_url=...)` -- base_url is the *host* (the SDK appends `api/v2/...`
    itself); default region here is US (https://agp.hcompany.ai). `H_BASE_URL` may be given with or
    without the `/api/v2` suffix.
  * `client.start_session(agent=..., messages=..., answer_schema=ReproResult, overrides=...,
    max_time_s=...)` creates the session without blocking and returns a `SessionHandle`.
  * `handle.stream(wait_for_seconds=20, timeout_seconds=...)` long-polls `/changes` and yields
    events (AgentEvent policy/observation/tool_result/answer/error, LiveViewUrlEvent, ...). We turn
    those into `on_status` updates; observation screenshots (`image.type == "url"`, needs the API
    key) are downloaded to `job_dir/screens/NNN.png`.
  * `handle.wait_for_completion()` then reads the final answer (parsed into ReproResult; on
    `AnswerValidationError` we coerce the raw payload ourselves).

`REPLAY_MOCK=1` simulates a run (~8 s, `REPLAY_MOCK_SECONDS`) by driving the shop over HTTP with
httpx, so /logs evidence is real and the dashboard can be demoed without credits.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx

from urllib.parse import urlsplit

from abp.pipeline.config import settings
from abp.pipeline.models import ReplayOutcome, ReproResult, ReproSteps, ServerError, Step

log = logging.getLogger(__name__)

StatusCb = Callable[[dict], None] | None

TERMINAL = {"completed", "failed", "timed_out", "interrupted"}
LOG_SLACK_S = 3.0          # look this far back before started_at when reading /logs
_ERROR_ID_RE = re.compile(r"error\s*id\W{0,3}([0-9a-f]{6,32})", re.I)


# =====================================================================================
# helpers
# =====================================================================================
def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def _is_mock() -> bool:
    return str(settings.REPLAY_MOCK).strip().lower() in {"1", "true", "yes", "on"}


def _safe_emit(cb: StatusCb, payload: dict) -> None:
    if cb is None:
        return
    try:
        cb(payload)
    except Exception:  # a broken dashboard callback must never kill the replay
        log.exception("on_status callback raised")


def _short(text: Any, n: int = 220) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """Attribute-or-key access: SDK events are typed models *or* loose dicts (TrajectoryEvent)."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    val = getattr(obj, key, None)
    if val is None:
        extra = getattr(obj, "model_extra", None) or {}
        val = extra.get(key)
    return default if val is None else val


def _shop(shop_url: str | None) -> str:
    return (shop_url or settings.SHOP_URL or "http://localhost:8001").rstrip("/")


def _join(shop_url: str, path: str | None) -> str:
    path = (path or "/").strip()
    if path.lower().startswith(("http://", "https://")):
        # Steps come from customer input: keep the path, but never leave the site under test.
        u = urlsplit(path)
        path = (u.path or "/") + (f"?{u.query}" if u.query else "") + (f"#{u.fragment}" if u.fragment else "")
    path = "/" + path.lstrip("/")
    return shop_url + path


# =====================================================================================
# instruction
# =====================================================================================
def _describe_step(s: Step, shop_url: str) -> str:
    v = s.value
    a = s.action
    if a == "navigate":
        return f'Go to {_join(shop_url, v or s.target)}' if (v or "").strip() or s.target.startswith("/") \
            else f'Go to the "{s.target}" page'
    if a == "click":
        return f'Click "{s.target}"'
    if a == "type":
        return f'Type exactly "{v or ""}" into the "{s.target}" field'
    if a == "select":
        return f'Select "{v or ""}" in "{s.target}"'
    if a == "scroll":
        return f'Scroll {v or "down"} to {s.target}' if s.target else f'Scroll {v or "down"}'
    if a == "wait":
        return f'Wait and look at: {s.target}' + (f' (value seen by the customer: "{v}")' if v else "")
    return f"{a} {s.target}" + (f' "{v}"' if v else "")


def build_instruction(steps: ReproSteps, complaint: str, shop_url: str, strict: bool = False) -> str:
    shop_url = _shop(shop_url)
    numbered = "\n".join(f"{i}. {_describe_step(s, shop_url)}" for i, s in enumerate(steps.steps, 1))
    if strict:
        symptom = " ".join(filter(None, [steps.actual, steps.error_text])) or steps.summary
        return f"""You are a QA test runner on {shop_url}. Perform EXACTLY the numbered steps below, in order,
and nothing else. This is a controlled experiment: some steps were removed on purpose.
- Do NOT add, repeat, reorder or "complete" steps, even if the flow looks unfinished or pointless:
  never click, type, apply or submit anything that is not one of the listed steps.
- You MAY move between the shop's pages (its Shop / Cart / Help links, or the back button) when
  that is needed to reach the element a listed step names. That is the only extra thing allowed.
- If a step's element cannot be found anywhere, skip it and say so.
- Type values character for character.

Steps:
{numbered}

Start at {_join(shop_url, steps.start_path)}. After the last step, report exactly what the page shows:
quote totals, messages, error text and any Error ID verbatim.
Set reproduced=true only if you observed this specific problem: "{symptom}". Otherwise false.
Set expected_behavior=false. In steps_taken list what you actually did, including skipped steps."""
    context = []
    if steps.expected:
        context.append(f"The customer expected: {steps.expected}")
    if steps.actual:
        context.append(f"What the customer saw instead: {steps.actual}")
    if steps.error_text:
        context.append(f'Error text visible in their recording: "{steps.error_text}"')
    ctx = ("\n" + "\n".join(context)) if context else ""
    return f"""You are a QA engineer reproducing a customer bug report on {shop_url}.
Customer says: "{complaint.strip()}"{ctx}

Steps extracted from their screen recording:
{numbered}

Start from a fresh visit to {_join(shop_url, steps.start_path)}. Follow the steps exactly, in order,
using the same values (type them character for character, even if they look like typos).
Do not try workarounds, do not fix the customer's input, and do not stop early: if a page shows an
error, that is evidence — read it. After the last step, observe the page carefully and report whether
the customer's problem occurred, quoting any error message, Error ID or wrong value exactly as shown.
If the behaviour looks intentional (check the site's Help page if relevant), set
expected_behavior=true and explain why. If the Help page documents an exception or condition (items
that don't count, codes that are case-sensitive, limits), check whether it applies to THIS case before
calling it a bug: look at every item and value involved for labels or badges (e.g. "SALE", gift card,
excluded) on the product list and the cart, and quote what you found for each item.
If the complaint is about something not visible on screen (a card charge, a bank statement, an email),
call fetch_server_logs() after the last step and judge from the log: a server error logged during your
steps counts as reproduced even if every page looked fine; quote its error text and Error ID in error_text.

Answer fields:
- reproduced: true if the customer's problem happened for you
- expected_behavior: true if the site is working as designed/documented (e.g. the customer mistyped)
- observed: what actually happened, with values quoted exactly (totals, messages)
- error_text: the exact error message / Error ID shown, or null
- steps_taken: short list of what you actually did
- notes: anything else useful for the developer"""


# =====================================================================================
# answer coercion
# =====================================================================================
_TRUE = {"true", "yes", "y", "1", "reproduced", "on"}
_FALSE = {"false", "no", "n", "0", "not reproduced", "off", "", "none", "null"}


def _as_bool(v: Any) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in _TRUE:
            return True
        if s in _FALSE:
            return False
    return None


def _extract_json(text: str) -> Any:
    s = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.S | re.I)
    if fence:
        s = fence.group(1).strip()
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        pass
    start, end = s.find("{"), s.rfind("}")
    if 0 <= start < end:
        try:
            return json.loads(s[start: end + 1])
        except (ValueError, TypeError):
            return None
    return None


def _from_dict(d: dict, raw: str) -> ReproResult:
    try:
        return ReproResult.model_validate(d)
    except Exception:
        pass
    # unwrap {"answer": {...}} / {"result": {...}}
    for k in ("answer", "result", "output", "data"):
        if isinstance(d.get(k), dict):
            return _from_dict(d[k], raw)
    rep = _as_bool(d.get("reproduced", d.get("reproducible", d.get("bug_reproduced"))))
    exp = _as_bool(d.get("expected_behavior", d.get("expected_behaviour", d.get("expected"))))
    steps_taken = d.get("steps_taken") or []
    if isinstance(steps_taken, str):
        steps_taken = [steps_taken]
    elif not isinstance(steps_taken, list):
        steps_taken = [str(steps_taken)]
    observed = d.get("observed") or d.get("observation") or d.get("summary") or raw
    err = d.get("error_text") or d.get("error")
    notes = str(d.get("notes") or "")
    if rep is None:
        notes = (notes + " " if notes else "") + "[answer had no usable 'reproduced' field; assumed false]"
    return ReproResult(
        reproduced=bool(rep), expected_behavior=bool(exp), observed=str(observed),
        error_text=None if err in (None, "") else str(err),
        steps_taken=[str(x) for x in steps_taken], notes=notes,
    )


def _not_a_bug_needs_repro(r: ReproResult) -> ReproResult:
    """'Not a bug' means: we saw what the customer saw, and it's documented. If the agent could NOT make the
    customer's problem happen, that's 'not reproduced' (our steps may differ from theirs), never 'not a bug'."""
    if r.expected_behavior and not r.reproduced:
        note = "[ABP: the customer's problem did not happen on replay, so this is 'not reproduced', not 'not a bug']"
        return r.model_copy(update={"expected_behavior": False, "notes": (r.notes + " " if r.notes else "") + note})
    return r


def coerce_result(answer: Any) -> ReproResult:
    return _not_a_bug_needs_repro(_coerce_result(answer))


def _coerce_result(answer: Any) -> ReproResult:
    """Turn whatever the agent returned (model / dict / JSON string / free text / None) into ReproResult."""
    if isinstance(answer, ReproResult):
        return answer
    if answer is None:
        return ReproResult(reproduced=False, expected_behavior=False,
                           observed="The agent returned no answer.", notes="no answer")
    if hasattr(answer, "model_dump"):
        try:
            answer = answer.model_dump()
        except Exception:
            answer = str(answer)
    if isinstance(answer, dict):
        return _from_dict(answer, json.dumps(answer, default=str))
    text = str(answer)
    parsed = _extract_json(text)
    if isinstance(parsed, dict):
        return _from_dict(parsed, text)
    m = _ERROR_ID_RE.search(text)
    return ReproResult(
        reproduced=False, expected_behavior=False, observed=text.strip() or "(empty answer)",
        error_text=m.group(0) if m else None,
        notes="Agent answer was free text, not structured; reproduction could not be determined "
              "automatically — read 'observed'.",
    )


def _raw(answer: Any) -> str | None:
    if answer is None:
        return None
    if hasattr(answer, "model_dump_json"):
        try:
            return answer.model_dump_json()
        except Exception:
            pass
    if isinstance(answer, (dict, list)):
        return json.dumps(answer, default=str)
    return str(answer)


# =====================================================================================
# server-side evidence
# =====================================================================================
def fetch_server_errors(shop_url: str, since: float, ua_contains: str | None = None,
                        run: str | None = None) -> list[ServerError]:
    """GET {shop}/logs?since=..&errors_only=true -> ServerError list. Never raises."""
    try:
        params = {"since": since, "errors_only": "true", **({"run": run} if run else {})}
        r = httpx.get(f"{_shop(shop_url)}/logs", params=params,
                      timeout=10, headers={"ngrok-skip-browser-warning": "1"})
        r.raise_for_status()
        rows = r.json()
    except Exception as exc:
        log.warning("could not fetch shop logs: %s", exc)
        return []
    out: list[ServerError] = []
    for e in rows if isinstance(rows, list) else []:
        if not isinstance(e, dict):
            continue
        if ua_contains and ua_contains not in str(e.get("ua", "")):
            continue
        try:
            out.append(ServerError(
                ts=float(e.get("ts") or 0), method=str(e.get("method") or ""), path=str(e.get("path") or ""),
                status=e.get("status"), error=e.get("error"), error_id=e.get("error_id"),
                traceback=e.get("traceback"), run=e.get("run")))
        except Exception:
            continue
    return out


def _annotate_with_logs(result: ReproResult, errors: list[ServerError]) -> ReproResult:
    """Cross-check the agent's reported Error ID against server 500s; append a note."""
    text = " ".join(filter(None, [result.error_text, result.observed, result.notes]))
    ids = {m.group(1).lower() for m in _ERROR_ID_RE.finditer(text)}
    by_id = {(e.error_id or "").lower(): e for e in errors if e.error_id}
    matched = [by_id[i] for i in ids if i in by_id]
    note = ""
    if matched:
        e = matched[0]
        note = f"Server log confirms Error ID {e.error_id}: {e.error} ({e.method} {e.path})."
    elif ids and errors:
        note = (f"Agent reported Error ID {', '.join(sorted(ids))} but it was not among the "
                f"{len(errors)} server 500(s) logged in the replay window.")
    elif ids:
        note = f"Agent reported Error ID {', '.join(sorted(ids))}; no server 500 found in the shop logs."
    elif errors and result.reproduced and not result.expected_behavior:
        e = errors[-1]
        note = (f"Shop logged {len(errors)} server 500(s) during the replay window, latest "
                f"{e.method} {e.path}: {e.error} (Error ID {e.error_id}; may include concurrent runs).")
    if note:
        result = result.model_copy(update={"notes": (result.notes + " " if result.notes else "") + note})
    return result


def _attributable(result: ReproResult, errors: list[ServerError]) -> list[ServerError]:
    """/logs is shared by concurrent runs, so attach only the 500s this replay can claim:
    the ones whose Error ID the agent quoted; failing that, all of them only if the agent
    says it reproduced a real bug (labelled 'may include concurrent runs' in the notes)."""
    text = " ".join(filter(None, [result.error_text, result.observed]))
    ids = {m.group(1).lower() for m in _ERROR_ID_RE.finditer(text)}
    matched = [e for e in errors if (e.error_id or "").lower() in ids]
    if matched:
        return matched
    return errors if (result.reproduced and not result.expected_behavior and not ids) else []


def _promote_log_evidence(result: ReproResult, errors: list[ServerError]) -> ReproResult:
    """Run-tagged 500s are this replay's by construction. A hidden one (payment webhook, worker) never
    shows an Error ID on screen, so: if the agent didn't quote any of their IDs, put the latest in
    error_text (ticket / dashboard Error-ID line), and if it judged 'not reproduced' only because the
    page looked fine, the log wins. Documented behaviour (expected_behavior) is left alone."""
    if not errors or result.expected_behavior:
        return result
    text = " ".join(filter(None, [result.error_text, result.observed]))
    ids = {m.group(1).lower() for m in _ERROR_ID_RE.finditer(text)}
    if any((e.error_id or "").lower() in ids for e in errors):
        return result
    e = errors[-1]
    line = f"Server log: {e.method} {e.path} -> {e.status}: {e.error} (Error ID: {e.error_id})"
    update: dict = {"error_text": f"{result.error_text} | {line}" if result.error_text else line}
    if not result.reproduced:
        update["reproduced"] = True
        update["notes"] = ((result.notes + " ") if result.notes else "") + \
            f"[reproduced on server-log evidence: a 500 tagged with this replay's browser was logged at {e.path}]"
    return result.model_copy(update=update)


# =====================================================================================
# live run (H Agents API)
# =====================================================================================
def _tagged(url: str, run_tag: str | None) -> str:
    """Append ?run=<tag>: the shop stores it in a cookie and stamps every log entry with it."""
    if not run_tag:
        return url
    return f"{url}{'&' if '?' in url else '?'}run={run_tag}"


def _agent_view_url(session_id: str) -> str:
    """Deterministic replay/live link for a session (region must match the API host)."""
    eu = ".eu." in (settings.H_BASE_URL or "")
    return f"https://platform{'.eu' if eu else ''}.hcompany.ai/agent-view/{session_id}"


def _make_client():
    key = settings.HAI_API_KEY
    if not key:
        raise RuntimeError("HAI_API_KEY is not set: put it in .env (see .env.example) or export it. "
                           "Set REPLAY_MOCK=1 to simulate replays without the H Agents API.")
    from hai_agents import Client
    from hai_agents.environment import HaiAgentsEnvironment

    base = (settings.H_BASE_URL or "").strip().rstrip("/")
    base = re.sub(r"/api/v2$", "", base) or HaiAgentsEnvironment.US.value
    return Client(api_key=key, base_url=base, timeout=60)


class _Screens:
    """Saves screenshots to job_dir/screens/NNN.png and remembers the latest one."""

    def __init__(self, job_dir: Path | None, api_key: str):
        self.job_dir, self.api_key = job_dir, api_key
        self.paths: list[str] = []
        self.latest: str | None = None
        self._http: httpx.Client | None = None

    def save(self, image: Any) -> str | None:
        src, typ = _get(image, "source"), str(_get(image, "type", "") or "")
        if not src:
            return None
        try:
            if self.job_dir is None:
                ref = src if typ == "url" else None   # can't embed base64 in a status dict sensibly
            else:
                if typ == "url":
                    if self._http is None:
                        self._http = httpx.Client(follow_redirects=True, timeout=20)
                    r = self._http.get(src, headers={"Authorization": f"Bearer {self.api_key}"})
                    r.raise_for_status()
                    data = r.content
                else:
                    data = base64.b64decode(src.split(",", 1)[-1])
                d = self.job_dir / "screens"
                d.mkdir(parents=True, exist_ok=True)
                name = f"screens/{len(list(d.glob('*.png'))) + 1:03d}.png"   # survives fallback reruns
                (self.job_dir / name).write_bytes(data)
                ref = name
        except Exception as exc:
            log.warning("screenshot fetch failed: %s", exc)
            ref = src if typ == "url" else None
        if ref:
            self.paths.append(ref)
            self.latest = ref
        return ref

    def close(self):
        if self._http is not None:
            self._http.close()


def _fmt_tool(req: Any) -> str:
    name = str(_get(req, "tool_name", "") or "")
    args = _get(req, "args") or {}
    if isinstance(args, dict):
        bits = []
        for k, v in args.items():
            if isinstance(v, (str, int, float, bool)) and k not in {"id"}:
                bits.append(f"{k}={_short(v, 40)!r}" if isinstance(v, str) else f"{k}={v}")
        return f"{name}({', '.join(bits[:4])})"
    return name


def _event_update(ev: Any, screens: _Screens) -> dict | None:
    """Map one SDK event to a partial on_status payload (or None if not worth showing)."""
    etype = str(_get(ev, "type", "") or "")
    data = _get(ev, "data")
    if etype == "AgentEvent":
        kind = _get(data, "kind")
        if kind == "policy_event":
            thought = _get(data, "content") or _get(data, "reasoning_content")
            tools = [_fmt_tool(t) for t in (_get(data, "tool_reqs") or [])]
            msg = " ".join(filter(None, [_short(thought, 200), ("→ " + "; ".join(tools)) if tools else ""]))
            return {"message": msg} if msg else None
        if kind == "observation_event":
            img = _get(data, "image")
            shot = screens.save(img) if img is not None else None
            meta = _get(data, "metadata") or {}
            title, url = _get(meta, "title"), _get(meta, "url")
            msg = f"Viewing {title or ''} {('(' + url + ')') if url else ''}".strip()
            return {"message": msg if msg != "Viewing" else "", "screenshot": shot} if (shot or url) else None
        if kind == "error_event":
            return {"message": "Agent step error: " + _short(_get(data, "error"), 160)}
        if kind == "answer_event":
            return {"message": f"Agent answered (outcome: {_get(data, 'outcome') or 'n/a'})"}
        if kind == "flow_event":
            return {"message": f"Flow: {_get(data, 'flow')}"}
        return None
    if etype == "LiveViewUrlEvent":
        url = _get(data, "live_view_url")
        return {"message": "Live view available", "live_view_url": url} if url else None
    if etype == "AgentStartedEvent":
        return {"message": "Agent started in a cloud browser"}
    if etype == "AgentCompletionEvent":
        return {"message": f"Agent finished ({_get(data, 'reason') or 'done'})"}
    if etype == "AgentErrorEvent":
        return {"message": "Agent error: " + _short(_get(data, "error") or data, 160)}
    return None


def _tool_dispatcher(tools: list | None):
    """One shared dispatcher for stream() and wait_for_completion() so a call is never run twice."""
    if not tools:
        return None
    try:
        from hai_agents.polling import _ToolDispatch  # private, but avoids double execution
        return _ToolDispatch(tools)
    except Exception:
        return tools


def default_tools(shop_url: str, started_at: float, emit: Callable[..., None],
                  run_tag: str | None = None) -> list:
    """Client-executed tools for a custom agent (e.g. `repro-qa`): report_step, fetch_server_logs."""
    from hai_agents.tools import Tool

    def report_step(n: int, observation: str) -> str:
        emit("running", f"Step {n}: {_short(observation, 200)}")
        return "ok"

    def fetch_server_logs(since: float | None = None) -> list[dict]:
        rows = fetch_server_errors(shop_url, float(since) if since else started_at, run=run_tag)
        out = []
        for e in rows:
            d = e.model_dump()
            d["traceback"] = (d.get("traceback") or "")[-1500:] or None
            out.append(d)
        return out

    return [
        Tool(name="report_step",
             description="Report progress after finishing a reproduction step: the step number and what you "
                         "observed on the page (quote values and messages exactly).",
             input_schema={"type": "object", "required": ["n", "observation"],
                           "properties": {"n": {"type": "integer"}, "observation": {"type": "string"}}},
             fn=report_step),
        Tool(name="fetch_server_logs",
             description="Return the shop's server-side 500 errors (method, path, error, error_id, traceback) "
                         "logged since a unix timestamp (default: the start of this replay).",
             input_schema={"type": "object", "properties": {"since": {"type": ["number", "null"]}}},
             fn=fetch_server_logs),
    ]


def _run_live(steps: ReproSteps, complaint: str, shop_url: str, agent: str,
              job_dir: Path | None, on_status: StatusCb, timeout_s: float,
              tools: Any = None, run_tag: str | None = None, strict: bool = False) -> ReplayOutcome:
    client = _make_client()          # raises RuntimeError without a key
    from hai_agents.polling import AnswerValidationError, SessionTimeoutError

    instruction = build_instruction(steps, complaint, shop_url, strict=strict)
    started_at = time.time() - LOG_SLACK_S
    t0 = time.monotonic()
    base_status: dict[str, Any] = {"agent": agent, "session_id": None, "view_url": None}
    live_view: str | None = None

    def emit(status: str, message: str, **extra):
        payload = {"status": status, "message": message, "screenshot": screens.latest,
                   "ts": time.time(), **base_status}
        if live_view:
            payload["live_view_url"] = live_view
        payload.update(extra)
        _safe_emit(on_status, payload)

    screens = _Screens(job_dir, settings.HAI_API_KEY)
    emit("starting", f"Starting {agent} on {shop_url}")

    # tools: None -> custom (non h/) agents get default handlers for dispatch only (their catalog spec
    # declares the tools); "default" -> attach + dispatch the defaults; list -> attach + dispatch those.
    attach, dispatch_list = None, None
    if tools == "default":
        attach = dispatch_list = default_tools(shop_url, started_at, emit, run_tag)
    elif tools:
        attach = dispatch_list = list(tools)
    elif not agent.startswith("h/"):
        dispatch_list = default_tools(shop_url, started_at, emit, run_tag)
    dispatch = _tool_dispatcher(dispatch_list)

    max_time_s = max(60.0, timeout_s - 75.0)   # agent is asked to answer at the cap; +60s grace server-side
    create: dict[str, Any] = dict(agent=agent, messages=instruction, answer_schema=ReproResult,
                                  max_time_s=max_time_s,
                                  overrides={"agent.environments[kind=web].start_url":
                                             _tagged(_join(shop_url, steps.start_path), run_tag)})
    if attach:
        create["tools"] = attach
    stop_watch = threading.Event()
    try:
        try:
            handle = client.start_session(**create)
        except Exception as exc:  # some agents may reject the start_url override -> retry without it
            code = getattr(exc, "status_code", None)
            if code in (400, 422):
                log.warning("start_session rejected (%s), retrying without start_url override: %s", code, exc)
                create.pop("overrides", None)
                handle = client.start_session(**create)
            else:
                raise
        sid = handle.id
        base_status["session_id"] = sid
        base_status["view_url"] = _agent_view_url(sid)
        emit("running", f"Session {sid} created — watch live: {base_status['view_url']}")
        if job_dir is not None:
            (job_dir / "instruction.txt").write_text(instruction)

        status, answer, err_msg = "running", None, None
        # Side thread: surface platform status transitions (queued -> pending -> running) that
        # produce no events, so the dashboard doesn't look frozen while waiting for a browser.
        timing: dict[str, float] = {}

        def _watch_status():
            last = None
            while not stop_watch.wait(4.0):
                try:
                    st = client.sessions.get_session_status(sid)
                except Exception:
                    continue
                cur = str(getattr(st, "status", "") or "")
                if cur and cur not in ("queued", "pending") and "left_queue" not in timing:
                    timing["left_queue"] = time.monotonic()
                if cur and cur != last:
                    last = cur
                    if cur in TERMINAL:
                        return
                    hint = {"queued": "waiting for a free agent slot / cloud browser",
                            "pending": "launching cloud browser",
                            "running": f"agent working (step {getattr(st, 'steps', 0) or 0})"}.get(cur, cur)
                    emit(cur, f"Session {cur}: {hint}")

        threading.Thread(target=_watch_status, daemon=True, name=f"replay-status-{sid[:8]}").start()
        # The run budget (timeout_s) starts when the platform actually starts the agent; time spent
        # queued for a cloud browser is allowed on top, up to REPLAY_QUEUE_TIMEOUT_S.
        queue_budget = _env_float("REPLAY_QUEUE_TIMEOUT_S", 300.0)
        try:
            while True:
                deadline = min(timing.get("left_queue", t0) + timeout_s, t0 + timeout_s + queue_budget)
                try:
                    for ev in handle.stream(wait_for_seconds=20,
                                            timeout_seconds=max(5.0, deadline - time.monotonic()),
                                            tools=dispatch):
                        if str(_get(ev, "type", "")) in ("AgentStartedEvent", "AgentEvent", "LiveViewUrlEvent"):
                            timing.setdefault("left_queue", time.monotonic())
                        upd = _event_update(ev, screens)
                        if not upd:
                            continue
                        live_view = upd.pop("live_view_url", None) or live_view
                        upd.pop("screenshot", None)          # screens.latest already updated
                        msg = upd.pop("message", "") or ""
                        if msg:
                            emit("running", msg, **upd)
                    break
                except SessionTimeoutError:
                    new_deadline = min(timing.get("left_queue", t0) + timeout_s,
                                       t0 + timeout_s + queue_budget)
                    if new_deadline > deadline + 1 and new_deadline - time.monotonic() > 5:
                        continue          # agent started late (queued): its budget runs from then
                    raise
        except SessionTimeoutError:
            err_msg = (f"Replay exceeded {timeout_s:.0f}s"
                       + ("" if "left_queue" in timing else " (session never left the platform queue)")
                       + "; session cancelled.")
            emit("timed_out", err_msg)
            try:
                handle.cancel()
            except Exception:
                pass
            status = "timed_out"
        except Exception as exc:  # network hiccup while streaming: fall through to wait_for_completion
            log.warning("stream interrupted: %s", exc)

        stop_watch.set()
        result_obj = None
        try:
            remaining = max(20.0, timeout_s - (time.monotonic() - t0))
            res = handle.wait_for_completion(timeout_seconds=remaining if status != "timed_out" else 30,
                                             tools=dispatch)
            result_obj = res
            answer = res.answer
            if status != "timed_out":
                status = str(res.status)
            if res.error:
                err_msg = f"{res.error_code or 'error'}: {res.error}"
        except AnswerValidationError as exc:
            answer = exc.raw
            status = "completed" if status != "timed_out" else status
        except SessionTimeoutError:
            status = "timed_out"
            err_msg = err_msg or f"Session did not settle within {timeout_s:.0f}s."
            try:
                handle.cancel()
            except Exception:
                pass

        if status == "idle":
            # Agent answered and the session is waiting for a follow-up message: that IS completion.
            # Close it so it doesn't hold a concurrent-session slot / cloud browser.
            try:
                handle.cancel()
            except Exception:
                pass
            if answer is not None:
                status = "completed"
        if status not in TERMINAL:
            status = status or "error"
        if answer is not None and status in ("completed", "interrupted", "timed_out", "failed"):
            result = coerce_result(answer)
        else:
            result = ReproResult(
                reproduced=False, expected_behavior=False,
                observed=f"Replay did not finish: session {status}"
                         + (f" ({err_msg})" if err_msg else "") + ".",
                notes=f"H agent session {sid} ended with status {status}.")
        if result_obj is not None and getattr(result_obj, "outcome", None):
            result = result.model_copy(update={"notes": (result.notes + " " if result.notes else "")
                                               + f"[agent outcome: {result_obj.outcome}]"})
        result = result.model_copy(update={"notes": (result.notes + " " if result.notes else "")
                                           + f"[agent view: {base_status['view_url']}]"})
        emit(status, f"Session {status}: reproduced={result.reproduced}, "
                     f"expected_behavior={result.expected_behavior}")
        return ReplayOutcome(result=result, session_id=sid, agent=agent, status=status,
                             started_at=started_at, duration_s=round(time.monotonic() - t0, 2),
                             screenshots=list(screens.paths), raw_answer=_raw(answer))
    except Exception as exc:
        log.exception("live replay failed")
        emit("error", f"Replay error: {type(exc).__name__}: {_short(exc, 200)}")
        return ReplayOutcome(
            result=ReproResult(reproduced=False, expected_behavior=False,
                               observed=f"Replay could not run: {type(exc).__name__}: {_short(exc, 400)}",
                               notes="H Agents API call failed."),
            session_id=base_status["session_id"], agent=agent, status="error",
            started_at=started_at, duration_s=round(time.monotonic() - t0, 2),
            screenshots=list(screens.paths))
    finally:
        stop_watch.set()
        screens.close()
        try:
            client.close()
        except Exception:
            pass


# =====================================================================================
# mock run (drives the shop over HTTP)
# =====================================================================================
_PRODUCTS = {"blender": "Pro Blender", "kettle": "Smart Kettle", "mug": "Ceramic Mug",
             "beans": "Coffee Beans", "toaster": "Retro Toaster"}
_REMOVED_RE = re.compile(r"((?:%s)(?: 1kg)?) removed from your basket\." % "|".join(map(re.escape, _PRODUCTS.values())))
_CONFUSABLE = str.maketrans({"o": "0", "l": "1", "i": "1", "s": "5"})


def _pid_in(text: str) -> str | None:
    t = text.lower()
    for pid, name in _PRODUCTS.items():
        if pid in t or name.lower() in t:
            return pid
    return None


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _looks_like_typo(code: str, valid: list[str]) -> str | None:
    c = code.strip()
    for v in valid:
        if c == v:
            continue
        if c.lower() == v.lower() or c.lower().translate(_CONFUSABLE) == v.lower().translate(_CONFUSABLE) \
                or _lev(c.lower(), v.lower()) <= 1:
            return v
    return None


def _text(html: str) -> str:
    html = re.sub(r"<(style|script|title|nav)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _canned(steps: ReproSteps, complaint: str) -> ReproResult:
    """Used when the shop is unreachable in mock mode."""
    values = [s.value or "" for s in steps.steps]
    blob = (complaint + " " + steps.actual + " " + " ".join(values)).lower()
    if any(v.strip() == "SAVE5O" for v in values):
        return ReproResult(reproduced=True, expected_behavior=True,
                           observed='The shop shows "Coupon not recognised. Codes are case-sensitive".',
                           notes="[mock/canned] Help page lists SAVE50 (zero); customer typed SAVE5O (letter O).")
    for v in values:
        m = re.match(r"\s*(\d{4})-(\d{2})-(\d{2})\s*$", v)
        if m and (int(m.group(3)) >= 29 or m.group(2) == "12"):
            return ReproResult(reproduced=True, expected_behavior=False,
                               observed="Booking delivery showed 'Something went wrong' (500).",
                               error_text="Internal server error. Error ID: mock0000",
                               notes="[mock/canned]")
    if any(k in blob for k in ("coupon", "quantity", "qty", "save50", "negative", "checkout")):
        return ReproResult(reproduced=True, expected_behavior=False,
                           observed="Total went negative after lowering quantity; checkout failed (500).",
                           error_text="Internal server error. Error ID: mock0000", notes="[mock/canned]")
    return ReproResult(reproduced=False, expected_behavior=False, observed="Nothing unusual observed.",
                       notes="[mock/canned]")


def _run_mock(steps: ReproSteps, complaint: str, shop_url: str, agent: str,
              job_dir: Path | None, on_status: StatusCb) -> ReplayOutcome:
    total_s = _env_float("REPLAY_MOCK_SECONDS", 8.0)
    sid = "mock-" + uuid.uuid4().hex[:10]
    ua = f"Mozilla/5.0 (ReproAgentMock; {sid})"
    started_at = time.time() - LOG_SLACK_S
    t0 = time.monotonic()
    tick = total_s / (len(steps.steps) + 2)

    def emit(status: str, message: str):
        _safe_emit(on_status, {"status": status, "message": message, "screenshot": None,
                               "ts": time.time(), "session_id": sid, "agent": f"{agent} (mock)",
                               "view_url": None})

    emit("starting", f"[mock] Starting {agent} on {shop_url}")
    time.sleep(tick)
    emit("running", f"[mock] Opening {_join(shop_url, steps.start_path)}")

    taken: list[str] = []
    pending: dict[str, str] = {}      # field -> typed value
    saw_500: list[str] = []           # error ids
    totals: list[float] = []
    msgs: list[str] = []
    rejected_codes: list[str] = []
    booked_dates: list[str] = []
    unmapped: list[str] = []
    removed: list[str] = []           # product names the shop said were "removed from your basket"
    resurrected: list[tuple[str, str]] = []   # (name, review line) listed again on "Review your order"
    contradiction: list[str] = []     # "unlocked free delivery" shown next to a non-zero delivery fee
    gift_lines: list[str] = []        # "ShopCo Gift Card for X <amount>" lines seen in the cart
    sale_in_basket = False
    charged_delivery: list[str] = []  # delivery fee lines on review / order pages
    order_placed = ""
    last_text = ""
    last_html = ""
    cur_path = "/"
    wrong_item: list[tuple[str, str, str]] = []   # (clicked name, added name, cart line) from search results

    def note_page(r: httpx.Response, what: str):
        nonlocal last_text, last_html, cur_path, sale_in_basket, order_placed
        last_html = r.text
        last_text = _text(r.text)
        cur_path = r.url.path or "/"
        if r.status_code >= 500:
            m = _ERROR_ID_RE.search(last_text)
            saw_500.append(m.group(1) if m else "?")
            shown = re.sub(r"\s*Back to cart\s*$", "", last_text)
            shown = re.sub(r"^(Something went wrong)\s+", r"\1 — ", shown)
            emit("running", f"[mock] {what} → HTTP {r.status_code}: {_short(shown, 120)}")
        m = re.search(r"Total:\s*£(-?[\d.,]+)", last_text)
        if m:
            try:
                totals.append(float(m.group(1).replace(",", "")))
            except ValueError:
                pass
        m = re.search(r"(Coupon not recognised[^.]*\.|Coupon \S+ applied[^.]*\.|Delivery booked[^.]*\."
                      r"|Please enter the date[^.]*\.|Please enter an amount between .+? and \S+|Cart updated\."
                      r"|Added [^.]*\.|Gift card removed from your basket\."
                      r"|(?:Standard|Express) delivery selected\.|Gift card added to cart\.|Now shipping to [^.]*\."
                      r"|Welcome back, Alex\.[^.]*\.?|Your cart is empty\.)", last_text)
        if m:
            msgs.append(m.group(1))
        rm = _REMOVED_RE.search(last_text)
        if rm:
            msgs.append(rm.group(0))
            removed.append(rm.group(1))
        if cur_path == "/cart" and r.status_code < 400:
            if "SALE" in last_text.split("Popular add-ons")[0]:
                sale_in_basket = True
            fee = re.search(r"Delivery \((?:Standard|Express)\):\s*(£[\d.,]+|[\d ,]+ €)", last_text)
            if "unlocked free standard delivery" in last_text and fee:
                contradiction.append(f"The cart says \"You've unlocked free standard delivery!\" but still shows "
                                     f"\"Delivery (Standard): {fee.group(1)}\".")
            for g in re.findall(r"(ShopCo Gift Card for \S+ (?:£[\d.,]+|[\d ,]+ €))", last_text):
                gift_lines.append(g)
        if "Review your order" in last_text and r.status_code < 400:
            items = last_text.split("Review your order", 2)[-1].split("Subtotal", 1)[0]
            for name in removed:
                if name in items and name not in [n for n, _ in resurrected]:
                    m2 = re.search(rf"{re.escape(name)} × \d+ \S+", items)
                    resurrected.append((name, m2.group(0) if m2 else name))
        if "Order placed" in last_text or "Review your order" in last_text:
            fee = re.search(r"Delivery \((?:Standard|Express) delivery\)\s*(£[\d.,]+|[\d ,]+ €|FREE)", last_text)
            if fee:
                charged_delivery.append(fee.group(1))
        if "Order placed" in last_text:
            m3 = re.search(r"Total charged:\s*(\S+)", last_text)
            order_placed = m3.group(1) if m3 else "yes"

    def qty_from_cart(pid: str) -> str:   # untouched field: browser resubmits the current value
        cart = http.get("/cart").text
        mv = re.search(rf"name='pid' value='{pid}'>.*?name='qty'[^>]*?value='(\d+)'", cart, re.S)
        return mv.group(1) if mv else "1"

    try:
        with httpx.Client(base_url=shop_url, follow_redirects=True, timeout=15,
                          headers={"User-Agent": ua, "ngrok-skip-browser-warning": "1"}) as http:
            note_page(http.get(_join("", steps.start_path) or "/"), "open start page")
            for s in steps.steps:
                time.sleep(tick)
                desc = _describe_step(s, shop_url)
                tgt = s.target.lower()
                emit("running", f"[mock] Step {s.n}: {desc}")
                taken.append(desc)
                if s.action == "navigate":
                    path = s.value or (s.target if s.target.startswith("/") else None)
                    if not path:
                        path = ("/help" if "help" in tgt else "/gift-card" if "gift" in tgt
                                else "/cart" if "cart" in tgt else "/")
                    note_page(http.get(path.replace(shop_url, "") or "/"), desc)
                elif s.action in ("type", "select"):
                    field = ("search" if "search" in tgt else "coupon" if "coupon" in tgt else "amount" if "amount" in tgt
                             else "recipient" if "recipient" in tgt else "message" if "message" in tgt
                             else "date" if ("date" in tgt or "deliver" in tgt)
                             else "qty" if ("quantity" in tgt or "qty" in tgt) else tgt)
                    pending[field] = s.value or ""
                    if field == "qty":
                        pending["qty_pid"] = _pid_in(tgt) or pending.get("qty_pid", "")
                elif s.action == "click":
                    if "search" in tgt and "add" not in tgt:      # top-bar search box (GET /search?q=)
                        note_page(http.get("/search", params={"q": pending.pop("search", "")}), desc)
                    elif "sign in" in tgt or "signin" in tgt or "log in" in tgt:
                        note_page(http.post("/signin"), desc)
                    elif "sign out" in tgt or "signout" in tgt:
                        note_page(http.post("/signout"), desc)
                    elif "ship to" in tgt or "france" in tgt or "united kingdom" in tgt:
                        region = "FR" if ("france" in tgt or "eur" in tgt or "€" in tgt) else "GB"
                        note_page(http.post("/region", data={"region": region}), desc)
                    elif "delivery information" in tgt or "delivery info" in tgt:
                        pass                                   # <details> toggle: no request
                    elif ("standard" in tgt or "express" in tgt) and ("deliver" in tgt or "choose" in tgt):
                        method = "express" if "express" in tgt else "standard"
                        note_page(http.post("/cart/delivery-method", data={"method": method}), desc)
                    elif "gift card" in tgt and ("add" in tgt or "cart" in tgt) and "remove" not in tgt:
                        if cur_path != "/gift-card":           # the form only exists on the gift card page
                            unmapped.append(f"{desc} (not on this page)")
                        else:
                            note_page(http.post("/gift-card", data={
                                "amount": pending.pop("amount", ""), "recipient": pending.pop("recipient", ""),
                                "message": pending.pop("message", "")}), desc)
                    elif "remove" in tgt and "gift" in tgt:
                        note_page(http.post("/cart/remove-gift", data={"idx": "0"}), desc)
                    elif "remove" in tgt and _pid_in(tgt):
                        note_page(http.post("/cart/remove", data={"pid": _pid_in(tgt)}), desc)
                    elif "add" in tgt and "cart" in tgt and _pid_in(tgt) and cur_path == "/search":
                        # search-result rows: post exactly what the clicked row's form carries
                        name = _PRODUCTS[_pid_in(tgt)]
                        fm = re.search(r"<form[^>]*action='/cart/add'[^>]*>((?:(?!</form>).)*?)<button>Add "
                                       + re.escape(name) + r"[^<]* to cart</button>", last_html, re.S)
                        if not fm:
                            unmapped.append(f"{desc} (not on this page)")
                        else:
                            data = dict(re.findall(r"name='(\w+)' value='([^']*)'", fm.group(1)))
                            note_page(http.post("/cart/add", data=data), desc)
                            ma = re.search(r"Added (.+?) to cart\.", last_text)
                            if ma and name not in ma.group(1):
                                ml = re.search(re.escape(ma.group(1)) + r" (?:SALE )?(£[\d.,]+|[\d ,]+ €)", last_text)
                                wrong_item.append((name, ma.group(1),
                                                   f"{ma.group(1)} {ml.group(1)}" if ml else ma.group(1)))
                    elif "add" in tgt and "cart" in tgt and _pid_in(tgt):
                        note_page(http.post("/cart/add", data={"pid": _pid_in(tgt)}), desc)
                    elif "coupon" in tgt and ("apply" in tgt or "button" in tgt):
                        code = pending.pop("coupon", "")
                        note_page(http.post("/cart/coupon", data={"code": code}), desc)
                        if "not recognised" in last_text:
                            rejected_codes.append(code)
                    elif "update" in tgt or ("quantity" in tgt and "button" in tgt):
                        pid = _pid_in(tgt) or pending.get("qty_pid") or ""
                        qty = pending.pop("qty") if "qty" in pending else qty_from_cart(pid)
                        note_page(http.post("/cart/update", data={"pid": pid, "qty": qty}), desc)
                    elif "place order" in tgt or "place your order" in tgt:
                        if "Review your order" not in last_text:   # button only exists on the review page
                            unmapped.append(f"{desc} (not on this page)")
                        else:
                            note_page(http.post("/order"), desc)
                    elif "book" in tgt or ("deliver" in tgt and "date" in tgt):
                        when = pending.pop("date", "")
                        note_page(http.post("/cart/delivery", data={"when": when}), desc)
                        booked_dates.append(when)
                    elif "checkout" in tgt or "check out" in tgt:
                        note_page(http.post("/checkout"), desc)
                    elif "help" in tgt:
                        note_page(http.get("/help"), desc)
                    elif "gift card" in tgt:
                        note_page(http.get("/gift-card"), desc)
                    elif "cart" in tgt:
                        note_page(http.get("/cart"), desc)
                    elif "shop" in tgt or "home" in tgt:
                        note_page(http.get("/"), desc)
                    elif "deliver" in tgt:
                        when = pending.pop("date", "")
                        note_page(http.post("/cart/delivery", data={"when": when}), desc)
                        booked_dates.append(when)
                    else:
                        unmapped.append(desc)
                # scroll / wait: nothing to do over HTTP
            # "agent" checks the help page when a coupon was rejected, or a delivery charge is disputed
            help_codes: list[str] = []
            help_text = ""
            if rejected_codes:
                emit("running", "[mock] Checking the Help page for valid promo codes")
                help_codes = re.findall(r"<b>([A-Z0-9]{4,})</b>", http.get("/help").text)
            complaint_l = complaint.lower()
            if not saw_500 and sale_in_basket and ("deliver" in complaint_l or "£4.99" in complaint_l):
                emit("running", "[mock] Checking the Help page for the free-delivery rules")
                help_text = _text(http.get("/help").text)
    except httpx.HTTPError as exc:
        emit("running", f"[mock] Shop unreachable ({type(exc).__name__}); using canned result")
        result = _canned(steps, complaint)
        emit("completed", f"[mock] Finished: reproduced={result.reproduced}")
        return ReplayOutcome(result=result, session_id=sid, agent=f"{agent} (mock)", status="completed",
                             started_at=started_at, duration_s=round(time.monotonic() - t0, 2),
                             raw_answer=result.model_dump_json())

    time.sleep(tick)
    # off-screen complaint (bank / card charge) and the pages looked fine: the "agent" reads the server log
    hidden: list[ServerError] = []
    if order_placed and not saw_500 and re.search(r"bank|charg|statement|took|taken", complaint.lower()):
        emit("running", "[mock] Nothing wrong on screen; calling fetch_server_logs() for the payment")
        hidden = [e for e in fetch_server_errors(shop_url, started_at, ua_contains=sid) if e.error_id]
    # ---- judge, like a QA agent would, from what the pages actually showed -------------
    blob = f"{complaint} {steps.actual} {steps.error_text or ''}".lower()
    wants_error = bool(steps.error_text) or bool(
        re.search(r"error|went wrong|crash|500|checkout|can.?t pay|cannot pay|fail|broken", blob))
    negative = [t for t in totals if t < 0]
    typo_of = next((v for c in rejected_codes if (v := _looks_like_typo(c, help_codes))), None)
    if typo_of is None and any((s.value or "").strip() == "SAVE5O" for s in steps.steps) and rejected_codes:
        typo_of = "SAVE50"
    sale_rule = next((m.group(0) for m in [re.search(r"Sale items[^.]*don.t count[^.]*\.", help_text)] if m), None)
    obs: list[str] = []
    if negative:
        obs.append(f"The cart Total showed £{negative[0]:.2f} (negative) after the quantity change.")
    if contradiction:
        obs.append(contradiction[-1])
    big_gift = [g for g in gift_lines if re.search(r"\d \d{3},\d\d €|£\d{1,3},\d{3}", g)]
    if big_gift:
        obs.append(f"The cart line reads \"{big_gift[-1]}\".")
    if wrong_item:
        clicked, added, line = wrong_item[0]
        obs.append(f"On the search results I clicked \"Add {clicked} to cart\", but the shop said "
                   f"\"Added {added} to cart.\" and the cart line reads \"{line}\" instead of {clicked}.")
    if resurrected:
        obs.append(f"After the cart said \"{resurrected[0][0]} removed from your basket.\", the Review your order "
                   f"page lists {resurrected[0][1]} again.")
    if saw_500:
        obs.append(f"The next action returned 'Something went wrong — Internal server error. "
                   f"Error ID: {saw_500[-1]}'.")
    if hidden:
        he = hidden[-1]
        obs.append(f"The order page said \"Thanks! Order placed.\" with \"Total charged: {order_placed}\" and looked "
                   f"correct, but the server log shows {he.method} {he.path} -> {he.status}: {he.error} "
                   f"(Error ID: {he.error_id}).")
    if rejected_codes:
        obs.append(f'Applying coupon "{rejected_codes[-1]}" showed "Coupon not recognised. Codes are '
                   f'case-sensitive — see Help for current codes."')
    if sale_rule and not saw_500:
        fee = charged_delivery[-1] if charged_delivery else "£4.99"
        obs.append(f"The basket contains a SALE item; delivery was charged at {fee}"
                   + (f" and the order went through (Total charged: {order_placed})." if order_placed else "."))
    if not obs:
        last_msg = msgs[-1] if msgs else "no message"
        obs.append(f"Everything worked normally (last message: {last_msg!r}; "
                   f"final total £{totals[-1]:.2f})." if totals else f"Everything worked normally ({last_msg}).")

    if typo_of:
        result = ReproResult(
            reproduced=True, expected_behavior=True, observed=" ".join(obs),
            error_text="Coupon not recognised. Codes are case-sensitive — see Help for current codes.",
            steps_taken=taken + ["Opened Help page"],
            notes=f"Help page lists the valid code {typo_of}; the customer typed {rejected_codes[-1]!r}, "
                  f"which is a typo. The shop is behaving as designed. [mock]")
    elif sale_rule and not saw_500:
        result = ReproResult(
            reproduced=True, expected_behavior=True, observed=" ".join(obs),
            error_text=None, steps_taken=taken + ["Opened Help page"],
            notes=f"Help page says: \"{sale_rule}\" The sale item does not count towards the free-delivery "
                  f"threshold, so eligible spend stayed under the limit and the delivery charge is correct. "
                  f"The shop is behaving as documented. [mock]")
    else:
        symptom = bool(resurrected or hidden or wrong_item)
        reproduced = bool(saw_500 or symptom) if wants_error else bool(saw_500 or negative or symptom)
        result = ReproResult(
            reproduced=reproduced, expected_behavior=False, observed=" ".join(obs),
            error_text=(f"Internal server error. Error ID: {saw_500[-1]}" if saw_500
                        else f"Server log: {hidden[-1].error} (Error ID: {hidden[-1].error_id})" if hidden else None),
            steps_taken=taken + (["Called fetch_server_logs()"] if hidden else []),
            notes="[mock]" + (f" Could not map: {unmapped}" if unmapped else ""))

    errors = fetch_server_errors(shop_url, started_at, ua_contains=sid)
    result = _annotate_with_logs(result, errors)
    emit("completed", f"[mock] Finished: reproduced={result.reproduced}, "
                      f"expected_behavior={result.expected_behavior}")
    return ReplayOutcome(result=result, session_id=sid, agent=f"{agent} (mock)", status="completed",
                         started_at=started_at, duration_s=round(time.monotonic() - t0, 2),
                         server_errors=errors, raw_answer=result.model_dump_json())


# =====================================================================================
# public entry point
# =====================================================================================
def _needs_fallback(o: ReplayOutcome) -> bool:
    if o.status in ("failed", "timed_out", "interrupted", "error"):
        txt = (o.result.observed + " " + o.result.notes).lower()
        return not any(k in txt for k in ("insufficient_credit", "401", "403", "unauthor", "forbidden"))
    return o.raw_answer is None


def replay(steps: ReproSteps, complaint: str, job_dir: Path | None = None,
           on_status: Callable[[dict], None] | None = None, agent: str | None = None,
           shop_url: str | None = None, fallback: bool = True, tools: Any = None,
           run_tag: str | None = None, strict: bool = False) -> ReplayOutcome:
    """Replay `steps` with an H agent on the shop and report whether the complaint reproduced.

    on_status gets {"status", "message", "screenshot", "ts", "session_id", "agent", "view_url"}
    (+ "live_view_url" once the platform publishes one). `screenshot` is a job-relative path
    ("screens/003.png") when job_dir is given, else the platform URL (needs the API key).
    tools: None (custom non-h/ agents get report_step/fetch_server_logs handlers), "default"
    (attach those two tools to the session), or a list of hai_agents Tools / callables.
    run_tag: tags the agent's browser (?run=) so /logs?run= returns only this replay's errors.
    strict: minimisation trial mode: no complaint, do only the listed steps, judge a fixed symptom.
    """
    run_tag = run_tag or f"r{uuid.uuid4().hex[:10]}"
    shop_url = _shop(shop_url)
    agent = agent or settings.H_AGENT or "h/web-surfer-flash"
    job_dir = Path(job_dir) if job_dir is not None else None
    if job_dir is not None:
        job_dir.mkdir(parents=True, exist_ok=True)
    timeout_s = _env_float("REPLAY_TIMEOUT_S", 360.0)

    if _is_mock():
        outcome = _run_mock(steps, complaint, shop_url, agent, job_dir, on_status)
    else:
        outcome = _run_live(steps, complaint, shop_url, agent, job_dir, on_status, timeout_s, tools,
                            run_tag=run_tag, strict=strict)
        fb = settings.H_AGENT_FALLBACK
        if fallback and fb and fb != agent and _needs_fallback(outcome):
            _safe_emit(on_status, {"status": "retrying", "message": f"{agent} ended '{outcome.status}' "
                                   f"without an answer; retrying with {fb}", "screenshot": None,
                                   "ts": time.time(), "session_id": outcome.session_id, "agent": fb,
                                   "view_url": None})
            first = outcome
            outcome = _run_live(steps, complaint, shop_url, fb, job_dir, on_status, timeout_s,
                                tools if tools is not None else None, run_tag=run_tag, strict=strict)
            outcome.result.notes = (outcome.result.notes + " " if outcome.result.notes else "") + \
                f"[fallback: {agent} session {first.session_id} ended {first.status}]"
            outcome.screenshots = first.screenshots + outcome.screenshots
            outcome.started_at = first.started_at
        errors = fetch_server_errors(shop_url, outcome.started_at, run=run_tag)
        tagged = bool(errors) and all(e.run == run_tag for e in errors)
        if tagged:                     # a log-only 500 (no error page) still counts as evidence
            outcome.result = _promote_log_evidence(outcome.result, errors)
        outcome.result = _annotate_with_logs(outcome.result, errors)
        # run-tagged rows are ours by construction; an older shop ignores ?run= -> fall back to heuristics
        outcome.server_errors = errors if tagged else _attributable(outcome.result, errors)

    if job_dir is not None:
        try:
            (job_dir / "result.json").write_text(outcome.model_dump_json(indent=2))
        except Exception:
            log.exception("could not write result.json")
    return outcome
