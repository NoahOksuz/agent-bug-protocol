"""[6] Propose fix -> GitHub PR -> verified by H.

    uv run python -m abp.pipeline.fixer <job_id> [--no-verify]

For a *reproduced* job: build a bug brief (complaint, minimal steps, what the H agent saw, the server
error + Error ID), locate the relevant code in the public demo repo's shop/app.py, ask H Holo4 (H Models
API, OpenAI-compatible; same endpoint/key as VLM_*) for strict-JSON edits, apply + compile + smoke-test
them (up to 2 retries with the error fed back), push branch `abp/fix-<job_id>`, open a PR, then run the
patched shop locally behind a cloudflared quick tunnel and re-run the same H agent replay against it.
Verified = the agent says not reproduced AND the patched shop logged no 5xx for that run tag.
The result is posted as a PR comment (+ Zendesk internal note) and recorded in job.json under "fix".

Nothing here hand-writes a fix: if Holo cannot produce a valid edit, status is "failed" and no PR is opened.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx

from abp.pipeline.config import ROOT, RUNS_DIR, settings

DEMO_DIR = ROOT / ".shopco-demo"
REPO = os.environ.get("FIX_REPO", "")  # opt-in, e.g. your fork of NoahOksuz/shopco-demo
APP_REL = "shop/app.py"
CLOUDFLARED = Path(shutil.which("cloudflared") or Path.home() / ".local" / "bin" / "cloudflared")
MAX_CTX_LINES = 250
WINDOW = 60
MAX_RETRIES = 2
DIFF_LIMIT = 8000
SMOKE_ROUTES = ("/", "/cart", "/help")

_git_lock = threading.RLock()        # one git operation sequence at a time on the shared clone

UpdateCb = Callable[[dict], None] | None


class FixError(RuntimeError):
    pass


# =====================================================================================
# job helpers
# =====================================================================================
def _load_job(job_dir: Path) -> dict:
    return json.loads((Path(job_dir) / "job.json").read_text())


def is_reproduced(job: dict) -> bool:
    t = job.get("ticket") or {}
    if t.get("verdict"):
        return t["verdict"] == "reproduced"
    r = ((job.get("replay") or {}).get("result")) or {}
    return bool(r.get("reproduced")) and not r.get("expected_behavior")


def _agent_view(session_id: str | None) -> str | None:
    if not session_id:
        return None
    from abp.pipeline.replay import _agent_view_url
    return _agent_view_url(session_id)


def repro_steps(job: dict) -> list[dict]:
    """The minimal steps when minimise found them, else the full extracted steps."""
    m = job.get("minimise") or {}
    if m.get("necessary"):
        return list(m["necessary"])
    return list(((job.get("steps") or {}).get("steps")) or [])


def _fmt_step(s: dict) -> str:
    v = s.get("value")
    return f"{s.get('action')} \"{s.get('target')}\"" + (f" = \"{v}\"" if v not in (None, "") else "")


def bug_brief(job: dict) -> dict:
    replay = job.get("replay") or {}
    r = replay.get("result") or {}
    errs = replay.get("server_errors") or []
    e = errs[-1] if errs else {}
    return {
        "job_id": job.get("id"),
        "complaint": job.get("complaint", ""),
        "steps": repro_steps(job),
        "minimal": bool((job.get("minimise") or {}).get("necessary")),
        "observed": r.get("observed", ""),
        "error_text": r.get("error_text"),
        "server_error": {"method": e.get("method"), "path": e.get("path"), "status": e.get("status"),
                         "error": e.get("error"), "error_id": e.get("error_id"),
                         "traceback": app_frames(e.get("traceback"))} if e else None,
        "ticket_url": (job.get("ticket") or {}).get("ticket_url"),
        "agent_view_url": _agent_view(replay.get("session_id")),
    }


def app_frames(tb: str | None) -> str | None:
    """Keep only the shop's own frames (+ the exception line) from a traceback."""
    if not tb:
        return None
    ls = tb.strip().splitlines()
    out = []
    for i, ln in enumerate(ls):
        if re.search(r'File "[^"]*app\.py", line \d+', ln):
            out.append(ln.strip())
            if i + 1 < len(ls) and not ls[i + 1].lstrip().startswith("File "):
                out.append("    " + ls[i + 1].strip())
    out.append(ls[-1].strip())
    return "\n".join(out)[-2000:]


def brief_text(b: dict) -> str:
    lines = [f"Customer complaint: {b['complaint']}",
             f"{'Minimal' if b['minimal'] else 'Full'} reproduction steps (an H agent replayed these in a real browser):"]
    lines += [f"  {i}. {_fmt_step(s)}" for i, s in enumerate(b["steps"], 1)]
    lines.append(f"What the agent observed: {b['observed']}")
    if b.get("error_text"):
        lines.append(f"Error shown / logged: {b['error_text']}")
    se = b.get("server_error")
    if se:
        lines.append(f"Server log: {se['method']} {se['path']} -> {se['status']}: {se['error']} "
                     f"(Error ID {se['error_id']})")
        if se.get("traceback"):
            lines.append("Traceback (tail):\n" + se["traceback"])
    else:
        lines.append("No server 500 was logged: the bug is a wrong result/symptom, not a crash.")
    return "\n".join(lines)


# =====================================================================================
# locate code
# =====================================================================================
_STEP_ROUTES = [  # click target keywords -> shop route (used when there is no 500)
    (("place order", "place your order"), "/order"),
    (("checkout", "check out"), "/checkout"),
    (("coupon",), "/cart/coupon"),
    (("update",), "/cart/update"),
    (("remove",), "/cart/remove"),
    (("standard", "express"), "/cart/delivery-method"),
    (("book", "delivery date"), "/cart/delivery"),
    (("search",), "/search"),
    (("gift card",), "/gift-card"),
    (("sign in", "signin"), "/signin"),
    (("ship to", "france"), "/region"),
    (("add",), "/cart/add"),
]


def route_of_step(step: dict) -> str | None:
    if step.get("action") == "navigate":
        p = step.get("value") or step.get("target") or ""
        m = re.search(r"(/[\w\-/]*)", p)
        return m.group(1) if m else None
    tgt = str(step.get("target") or "").lower()
    for keys, route in _STEP_ROUTES:
        if any(k in tgt for k in keys):
            return route
    return None


def _blocks(tree: ast.Module) -> list[tuple[str, int, int, ast.AST]]:
    out = []
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([d.lineno for d in getattr(n, "decorator_list", [])] + [n.lineno])
            out.append((n.name, start, n.end_lineno or n.lineno, n))
    return out


def _route_paths(node: ast.AST) -> list[str]:
    paths = []
    for d in getattr(node, "decorator_list", []):
        if isinstance(d, ast.Call) and d.args and isinstance(d.args[0], ast.Constant) \
                and isinstance(d.args[0].value, str):
            paths.append(d.args[0].value)
    return paths


_GENERIC_EXC = {"Exception", "ValueError", "KeyError", "TypeError", "RuntimeError", "AttributeError",
                "IndexError", "ZeroDivisionError", "AssertionError"}
_PLUMBING = {"log_requests", "page", "esc", "with_cookie", "cart_for", "flash", "money", "local_money", "account"}


def locate_code(src: str, server_errors: list[dict] | None, steps: list[dict] | None = None,
                max_lines: int = MAX_CTX_LINES) -> tuple[str, list[str]]:
    """-> (numbered code context, names of the functions included). Primary functions are the ones that
    raise / mention the error, the traceback frames and the route handler; then the module-level
    helpers they call; long functions are cut to +-WINDOW lines around the hit."""
    lines = src.splitlines()
    tree = ast.parse(src)
    blocks = _blocks(tree)
    by_name = {b[0]: b for b in blocks}

    def enclosing(lineno: int):
        return next((b for b in blocks if b[1] <= lineno <= b[2]), None)

    primary: list[tuple[tuple, int | None]] = []   # (block, hit line)

    def add(block, hit=None):
        if block and all(block[0] != p[0][0] for p in primary):
            primary.append((block, hit))

    errs = [e for e in (server_errors or []) if e]
    terms: list[str] = []
    for e in errs:
        text = str(e.get("error") or "")
        m = re.match(r"\s*([A-Za-z_]\w*)\s*:\s*(.*)", text)
        if m:
            if m.group(1) not in _GENERIC_EXC:
                terms.append(m.group(1))
            words = re.split(r"[,(]", m.group(2))[0].strip()
            if len(words) >= 12:
                terms.append(words[:40])
        for fn in re.findall(r'File "[^"]*app\.py", line \d+, in (\w+)', str(e.get("traceback") or "")):
            add(by_name.get(fn))
    for term in terms:
        for i, ln in enumerate(lines, 1):
            if term in ln and not ln.lstrip().startswith("#") and i > 1:
                b = enclosing(i)
                if b and not (isinstance(b[3], ast.ClassDef) and b[0] == term):
                    add(b, i)
        if term in by_name:   # the exception class itself
            add(by_name[term])
    routes = [e.get("path") for e in errs if e.get("path")]
    if not errs and steps:
        r = next((route_of_step(s) for s in reversed(steps) if route_of_step(s)), None)
        routes = [r] if r else []
    for route in routes:
        for b in blocks:
            if route in _route_paths(b[3]):
                add(b)

    seen = {p[0][0] for p in primary}

    def callees(bs: list) -> list:
        out = []
        for b in bs:
            for n in ast.walk(b[3]):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in by_name:
                    hb = by_name[n.func.id]
                    if hb[0] not in seen and hb[0] not in _PLUMBING and not isinstance(hb[3], ast.ClassDef):
                        seen.add(hb[0])
                        out.append(hb)
        return out

    level1 = callees([p[0] for p in primary])
    # handlers of the routes the repro steps went through (root cause is often upstream of the crash)
    step_handlers = []
    for st in reversed(steps or []):
        r = route_of_step(st)
        for b in blocks:
            if r and r in _route_paths(b[3]) and b[0] not in seen:
                seen.add(b[0])
                step_handlers.append(b)
    level2 = callees(level1 + step_handlers)
    helpers = level1 + step_handlers + level2

    chunks: list[tuple[int, int, str]] = []
    used = 0
    for b, hit in primary + [(h, None) for h in helpers]:
        start, end = b[1], b[2]
        if end - start + 1 > 2 * WINDOW:
            c = hit or start
            start, end = max(start, c - WINDOW), min(end, c + WINDOW)
        n = end - start + 1
        if used + n > max_lines:
            if used:
                continue
            end = start + max_lines - 1
            n = max_lines
        chunks.append((start, end, b[0]))
        used += n
    names = [c[2] for c in chunks]
    chunks.sort()
    out = []
    for start, end, name in chunks:
        out.append(f"# --- shop/app.py lines {start}-{end} ({name}) ---")
        out += [f"{i:4d}| {lines[i - 1]}" for i in range(start, end + 1)]
    return "\n".join(out), names


def help_rules(src: str) -> str:
    """The documented rules (the /help page body), as plain text."""
    m = re.search(r'def help_page\(.*?body = """(.*?)"""', src, re.S)
    if not m:
        return ""
    return " ".join(re.sub(r"<[^>]+>", " ", m.group(1)).split())


# =====================================================================================
# model I/O + edits
# =====================================================================================
_NUM_PREFIX = re.compile(r"^\s*\d+\| ?")


def extract_json(text: str) -> Any:
    s = (text or "").strip()
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S).strip()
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


def _strip_numbers(block: str) -> str:
    ls = block.split("\n")
    if ls and all(_NUM_PREFIX.match(x) for x in ls if x.strip()):
        return "\n".join(_NUM_PREFIX.sub("", x, count=1) for x in ls)
    return block


def parse_fix(text: str) -> dict:
    d = extract_json(text)
    if not isinstance(d, dict):
        raise FixError("reply was not a JSON object")
    edits = d.get("edits")
    if not isinstance(edits, list) or not edits:
        raise FixError("JSON has no non-empty 'edits' list")
    clean = []
    for i, e in enumerate(edits, 1):
        if not isinstance(e, dict) or not isinstance(e.get("old"), str) or not isinstance(e.get("new"), str):
            raise FixError(f"edit {i} must be an object with string 'old' and 'new'")
        clean.append({"old": _strip_numbers(e["old"]), "new": _strip_numbers(e["new"])})
    return {"explanation": str(d.get("explanation") or "").strip(), "edits": clean}


def apply_edits(src: str, edits: list[dict]) -> str:
    for i, e in enumerate(edits, 1):
        old, new = e["old"], e["new"]
        if not old.strip():
            raise FixError(f"edit {i}: 'old' is empty")
        n = src.count(old)
        if n != 1:
            raise FixError(f"edit {i}: 'old' snippet occurs {n} times in shop/app.py (must be exactly once): "
                           f"{old[:160]!r}")
        if old == new:
            raise FixError(f"edit {i}: 'new' is identical to 'old'")
        src = src.replace(old, new, 1)
    return src


_SMOKE = r"""
import importlib.util, sys
spec = importlib.util.spec_from_file_location("shop_app_under_test", sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
from fastapi.testclient import TestClient
c = TestClient(m.app)
for p in sys.argv[2:]:
    r = c.get(p)
    if r.status_code >= 500:
        err = [e.get("error") for e in getattr(m, "LOGS", []) if (e.get("status") or 0) >= 500]
        sys.exit(f"GET {p} -> {r.status_code}: {err[-1] if err else r.text[:300]}")
print("ok")
"""


def _clean_env() -> dict[str, str]:
    """Environment for running model-written code: no API keys or tokens. This is not a sandbox."""
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")
    return {k: os.environ[k] for k in keep if k in os.environ}


def check_app(path: Path) -> None:
    """py_compile + import + GET the smoke routes with FastAPI's TestClient. Raises FixError."""
    r = subprocess.run([sys.executable, "-m", "py_compile", str(path)], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise FixError("py_compile failed:\n" + (r.stderr or r.stdout)[-1500:])
    r = subprocess.run([sys.executable, "-c", _SMOKE, str(path), *SMOKE_ROUTES], capture_output=True,
                       text=True, timeout=90, cwd=str(path.parent), env=_clean_env())
    if r.returncode != 0:
        raise FixError("smoke test failed:\n" + (r.stderr or r.stdout)[-1500:])


SYSTEM = """You are a senior Python engineer. ShopCo is a small FastAPI server-rendered web shop in one file,
shop/app.py. An automated QA agent reproduced a customer's bug in a real browser. Fix the ROOT CAUSE of
that one bug with the smallest correct change to shop/app.py.

Rules:
- Reply with ONLY a JSON object, no prose and no markdown:
  {"explanation": "<2-4 sentences: root cause and what you changed>",
   "edits": [{"old": "<exact snippet copied from the code>", "new": "<replacement>"}]}
- Each "old" must be copied character for character from the code shown (indentation included) but
  WITHOUT the "1234| " line-number prefix, and must occur exactly once in the file: include 1-3 full
  lines, enough to be unique. Prefer a few small edits over rewriting whole functions.
- Fix the bug where it originates (wrong data/state), not by hiding the symptom: never delete the
  error check, catch-and-ignore the exception or remove logging.
- Keep the behaviour documented in the Help rules. Do not touch unrelated bugs or features.
- Keep valid Python with the file's existing imports."""


def _model_client():
    import openai
    key = settings.FIX_API_KEY or settings.VLM_API_KEY
    if not key:
        raise FixError("VLM_API_KEY (or FIX_API_KEY) is not set")
    return openai.OpenAI(base_url=settings.FIX_BASE_URL or settings.VLM_BASE_URL or None, api_key=key,
                         timeout=240, max_retries=2)


def fix_model() -> str:
    return settings.FIX_MODEL or "holo4-27b"


def ask_model(messages: list[dict], client=None) -> str:
    client = client or _model_client()
    opts: dict = {"temperature": 0.2, "max_tokens": 3000}
    resp = client.chat.completions.create(model=fix_model(), messages=messages, **opts)
    return resp.choices[0].message.content or ""


def write_fix(src: str, brief: dict, workdir: Path, client=None,
              on_attempt: Callable[[int, str], None] | None = None) -> tuple[str, dict, int]:
    """Ask the model, apply, check; retry with the error. -> (patched src, parsed fix, attempts)."""
    code, _names = locate_code(src, [brief["server_error"]] if brief.get("server_error") else [], brief["steps"])
    rules = help_rules(src)
    user = (brief_text(brief) + "\n\n" + (f"Help page rules (documented behaviour): {rules}\n\n" if rules else "")
            + "Relevant code from shop/app.py (line-numbered):\n" + code)
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    last_err = ""
    for attempt in range(1, MAX_RETRIES + 2):
        if on_attempt:
            on_attempt(attempt, last_err)
        reply = ask_model(messages, client)
        try:
            fix = parse_fix(reply)
            patched = apply_edits(src, fix["edits"])
            tmp = workdir / f".fix_check_{uuid.uuid4().hex[:6]}.py"
            tmp.write_text(patched)
            try:
                check_app(tmp)
            finally:
                tmp.unlink(missing_ok=True)
            return patched, fix, attempt
        except FixError as exc:
            last_err = str(exc)
            messages += [{"role": "assistant", "content": reply[:6000]},
                         {"role": "user", "content": f"That fix could not be applied: {last_err}\n"
                                                     "Reply again with the corrected JSON only."}]
    raise FixError(f"model did not produce a valid fix after {MAX_RETRIES + 1} attempts; last error: {last_err}")


# =====================================================================================
# git / GitHub
# =====================================================================================
def _run(cmd: list[str], cwd: Path | None = None, check: bool = True, inp: str | None = None,
         timeout: float = 120) -> str:
    r = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, input=inp,
                       timeout=timeout)
    if check and r.returncode != 0:
        raise FixError(f"{' '.join(cmd[:3])} failed: {(r.stderr or r.stdout).strip()[-600:]}")
    return r.stdout.strip()


def _git(*args: str, cwd: Path = DEMO_DIR, check: bool = True) -> str:
    return _run(["git", *args], cwd=cwd, check=check)


def ensure_repo() -> None:
    if not REPO:
        raise FixError("set FIX_REPO to your fork of NoahOksuz/shopco-demo to enable fixes")
    if not (DEMO_DIR / ".git").exists():
        _run(["gh", "repo", "clone", REPO, str(DEMO_DIR)], timeout=180)


def refresh_main() -> None:
    """Branch from what is on GitHub. We do NOT sync from shop/app.py here: after a fix PR is merged on
    stage, syncing would silently re-plant the bug. Re-planting is scripts/shop-reset-demo.sh's job."""
    _git("fetch", "-q", "origin")
    _git("checkout", "-q", "-B", "main", "origin/main")


def make_worktree(branch: str) -> Path:
    wt = DEMO_DIR / ".worktrees" / branch.replace("/", "_")
    excl = DEMO_DIR / ".git" / "info" / "exclude"
    if ".worktrees/" not in (excl.read_text() if excl.exists() else ""):
        excl.parent.mkdir(parents=True, exist_ok=True)
        with excl.open("a") as f:
            f.write("\n.worktrees/\n")
    if wt.exists():
        _git("worktree", "remove", "--force", str(wt), check=False)
        shutil.rmtree(wt, ignore_errors=True)
    _git("worktree", "prune", check=False)
    _git("worktree", "add", "-q", "-B", branch, str(wt), "origin/main")
    return wt


def pr_body(b: dict, explanation: str, model: str) -> str:
    se = b.get("server_error") or {}
    steps = "\n".join(f"{i}. {_fmt_step(s)}" for i, s in enumerate(b["steps"], 1))
    err = ""
    if se:
        err = f"**Error ID `{se.get('error_id')}`**: `{se.get('error')}` ({se.get('method')} {se.get('path')} -> {se.get('status')})"
    elif b.get("error_text"):
        err = f"`{b['error_text']}`"
    else:
        err = "_No server error logged (symptom-only bug)._"
    return f"""## Customer complaint
> {b['complaint']}

## {'Minimal' if b['minimal'] else 'Full'} repro steps (replayed by an H agent)
{steps}

## Error
{err}

**What the H agent observed:** {b.get('observed') or '-'}

## Links
- Zendesk ticket: {b.get('ticket_url') or '_none_'}
- H agent view of the reproducing replay: {b.get('agent_view_url') or '_n/a_'}

## Fix (written by H {model})
{explanation or '_no explanation given_'}

---
Fix written by H Holo4 · verification pending
"""


def open_pr(wt: Path, branch: str, title: str, body: str) -> str:
    _git("push", "-q", "-f", "-u", "origin", branch, cwd=wt)
    existing = _run(["gh", "pr", "list", "-R", REPO, "--head", branch, "--state", "open", "--json", "url",
                     "-q", ".[0].url"], check=False)
    if existing:
        _run(["gh", "pr", "edit", existing, "-R", REPO, "--title", title, "--body-file", "-"], inp=body)
        return existing
    out = _run(["gh", "pr", "create", "-R", REPO, "--base", "main", "--head", branch, "--title", title,
                "--body-file", "-"], inp=body)
    m = re.search(r"https://github\.com/\S+/pull/\d+", out)
    return m.group(0) if m else out.splitlines()[-1]


# =====================================================================================
# verification: patched shop on localhost -> cloudflared -> H agent replay
# =====================================================================================
def _free_port(start: int = 8010) -> int:
    for p in range(start, start + 40):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    raise FixError("no free port for the patched shop")


def _wait_http(url: str, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if httpx.get(url, timeout=8, follow_redirects=True).status_code < 500:
                return True
        except Exception:
            pass
        time.sleep(1.5)
    return False


def _stop(p: subprocess.Popen | None) -> None:
    if p is None or p.poll() is not None:
        return
    p.terminate()
    try:
        p.wait(10)
    except subprocess.TimeoutExpired:
        p.kill()


def verify_fix(wt: Path, job: dict, job_dir: Path, on_status: Callable[[str], None] | None = None) -> dict:
    from abp.pipeline.models import ReproSteps
    from abp.pipeline.replay import replay
    port = _free_port(8010)
    logdir = job_dir / "fix"
    logdir.mkdir(parents=True, exist_ok=True)
    srv = tun = None
    t0 = time.time()
    try:
        srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "shop.app:app", "--host", "127.0.0.1",
                                "--port", str(port)], cwd=str(wt), env=_clean_env(), stdout=subprocess.DEVNULL,
                               stderr=open(logdir / "shop.log", "w"))
        local = f"http://127.0.0.1:{port}"
        if not _wait_http(local + "/help", 30):
            raise FixError("patched shop did not start (see fix/shop.log)")
        tlog = logdir / "tunnel.log"
        tun = subprocess.Popen([str(CLOUDFLARED), "tunnel", "--no-autoupdate", "--url", local],
                               stdout=subprocess.DEVNULL, stderr=open(tlog, "w"))
        url = None
        end = time.time() + 60
        while time.time() < end and not url:
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", tlog.read_text(errors="ignore"))
            url = m.group(0) if m else None
            time.sleep(1)
        if not url:
            raise FixError("cloudflared did not print a tunnel URL within 60s")
        if not _wait_http(url + "/help", 90):
            raise FixError(f"tunnel {url} not reachable within 90s")
        if on_status:
            on_status(f"patched shop live at {url}; H agent replaying")
        steps = ReproSteps.model_validate(job["steps"])
        tag = f"fix{uuid.uuid4().hex[:8]}"
        agent = ((job.get("meta") or {}).get("opts") or {}).get("agent") or None
        outcome = replay(steps, job["complaint"], job_dir=logdir / "replay", shop_url=url, run_tag=tag,
                         agent=agent)
        try:
            rows = httpx.get(f"{local}/logs", params={"run": tag, "errors_only": "true"}, timeout=10).json()
        except Exception:
            rows = [e.model_dump() for e in outcome.server_errors]
        five = [e for e in rows if (e.get("status") or 0) >= 500]
        r = outcome.result
        reproduced = bool(r.reproduced and not r.expected_behavior)
        ran = outcome.status not in ("error",) and outcome.raw_answer is not None
        return {"verdict": "reproduced" if reproduced else ("not_reproduced" if ran else "replay_failed"),
                "agent_status": outcome.status, "observed": r.observed, "expected_behavior": r.expected_behavior,
                "agent_view_url": _agent_view(outcome.session_id), "session_id": outcome.session_id,
                "server_5xx": [{"path": e.get("path"), "error": e.get("error"), "error_id": e.get("error_id")}
                               for e in five],
                "tunnel_url": url, "run_tag": tag, "ok": ran and not reproduced and not five,
                "duration_s": round(time.time() - t0, 1)}
    finally:
        _stop(tun)
        _stop(srv)


def _zendesk_note(ticket_url: str | None, text: str) -> str | None:
    from abp.pipeline.tickets import add_zendesk_note, zendesk_configured
    m = re.search(r"/tickets/(\d+)", ticket_url or "")
    if not (m and zendesk_configured()):
        return "no Zendesk ticket" if not m else "Zendesk not configured"
    with httpx.Client() as http:
        return add_zendesk_note(http, int(m.group(1)), text)


# =====================================================================================
# entry point
# =====================================================================================
def _default_writer(job_dir: Path) -> Callable[[dict], None]:
    return lambda fix: _write_key(job_dir, "fix", fix)


def propose_fix(job_dir: Path | str, on_update: UpdateCb = None, verify: bool = True, client=None) -> dict:
    job_dir = Path(job_dir)
    record = on_update or _default_writer(job_dir)
    job = _load_job(job_dir)
    job_id = job.get("id") or job_dir.name
    branch = f"abp/fix-{job_id}"
    fix: dict = {"status": "writing", "model": fix_model(), "branch": None, "pr_url": None, "explanation": None,
                 "diff": None, "verify": None, "error": None, "message": "Holo is writing a fix",
                 "started_at": time.time()}

    def save(**kw):
        fix.update(kw)
        try:
            record(dict(fix))
        except Exception as exc:  # noqa: BLE001  never let bookkeeping kill the fix
            print(f"[fixer] could not record progress: {exc}", file=sys.stderr)

    save()
    wt: Path | None = None
    try:
        if not is_reproduced(job):
            raise FixError("job is not a reproduced bug; nothing to fix")
        brief = bug_brief(job)
        if not brief["steps"]:
            raise FixError("job has no repro steps")
        with _git_lock:
            ensure_repo()
            refresh_main()
            wt = make_worktree(branch)
        src = (wt / APP_REL).read_text()
        patched, parsed, attempts = write_fix(
            src, brief, wt, client=client,
            on_attempt=lambda n, err: save(message=f"Holo attempt {n}" + (f" (previous: {err[:160]})" if err else "")))
        (wt / APP_REL).write_text(patched)
        diff = _git("diff", "--", APP_REL, cwd=wt)
        save(status="pushing", branch=branch, explanation=parsed["explanation"], attempts=attempts,
             diff=diff[:DIFF_LIMIT] + ("\n... (truncated)" if len(diff) > DIFF_LIMIT else ""),
             message=f"Fix applied + smoke-tested (attempt {attempts}); opening PR")
        summary = (brief["complaint"].split(".")[0] or brief["complaint"])[:70].strip()
        if brief.get("server_error") and brief["server_error"].get("error"):
            summary = str(brief["server_error"]["error"]).split(":")[0] + " — " + summary[:50]
        with _git_lock:
            _git("add", APP_REL, cwd=wt)
            _git("commit", "-q", "-m", f"[ABP] Fix: {summary}\n\n{parsed['explanation']}\n\n"
                                       f"Fix written by H Holo4 for ABP job {job_id}.", cwd=wt)
            pr_url = open_pr(wt, branch, f"[ABP] Fix: {summary}", pr_body(brief, parsed["explanation"], fix_model()))
        save(pr_url=pr_url, message=f"PR opened: {pr_url}")
        if not verify:
            save(status="pushed", message="PR opened; verification skipped")
            return fix

        save(status="verifying", message="Starting patched shop + tunnel for the H agent")
        try:
            v = verify_fix(wt, job, job_dir, on_status=lambda m: save(message=m))
        except Exception as exc:  # noqa: BLE001
            v = {"verdict": "replay_failed", "ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if v.get("ok"):
            comment = ("✅ Fix verified by H agent: not reproduced on the patched shop\n\n"
                       f"- Agent view: {v.get('agent_view_url')}\n- Agent observed: {v.get('observed')}\n"
                       f"- No 5xx logged on the patched shop for run `{v.get('run_tag')}`.")
        else:
            why = v.get("error") or (f"agent verdict: {v.get('verdict')}" + (
                f"; 5xx logged: {v['server_5xx']}" if v.get("server_5xx") else ""))
            comment = ("❌ Fix NOT verified by H agent\n\n"
                       f"- {why}\n- Agent view: {v.get('agent_view_url') or 'n/a'}\n"
                       f"- Agent observed: {v.get('observed') or 'n/a'}")
        notes = []
        try:
            _run(["gh", "pr", "comment", pr_url, "-R", REPO, "--body-file", "-"], inp=comment)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"PR comment failed: {exc}")
        zd = _zendesk_note(brief.get("ticket_url"), f"ABP fix PR: {pr_url}\n\n{comment}")
        v["zendesk_note"] = "added" if zd is None else f"skipped: {zd}"
        save(status="verified" if v.get("ok") else "not_verified", verify=v,
             error="; ".join(notes) or None,
             message="Verified by H agent" if v.get("ok") else "Not verified (see verify)")
        return fix
    except Exception as exc:  # noqa: BLE001
        save(status="failed", error=f"{type(exc).__name__}: {exc}", message="Failed")
        return fix
    finally:
        fix_finished = time.time()
        fix["finished_at"] = fix_finished
        try:
            record(dict(fix))
        except Exception:
            pass
        if wt is not None:
            with _git_lock:
                _git("worktree", "remove", "--force", str(wt), check=False)


LIVE_DIR = ROOT / ".shopco-live"


def live_sha() -> str | None:
    """Short sha + subject the live shop (.shopco-live, served on :8001 by scripts/shop-restart.sh) runs."""
    if not (LIVE_DIR / ".git").exists():
        return None
    try:
        return _git("log", "-1", "--format=%h %s", cwd=LIVE_DIR)
    except Exception:  # noqa: BLE001
        return None


def recheck(job_dir: Path | str, on_update: UpdateCb = None) -> dict:
    """Re-run the job's replay against the live shop (SHOP_URL) to prove a merged fix: job.json "recheck"."""
    from abp.pipeline.models import ReproSteps
    from abp.pipeline.replay import replay
    job_dir = Path(job_dir)
    record = on_update or (lambda rc: _write_key(job_dir, "recheck", rc))
    job = _load_job(job_dir)
    sha_line = live_sha()
    rc: dict = {"status": "running", "verdict": None, "agent_view_url": None, "duration_s": None,
                "server_errors": [], "live_sha": sha_line.split(" ", 1)[0] if sha_line else None,
                "live_commit": sha_line, "shop_url": settings.SHOP_URL, "started_at": time.time(), "error": None}
    record(dict(rc))
    try:
        steps = ReproSteps.model_validate(job["steps"])
        agent = ((job.get("meta") or {}).get("opts") or {}).get("agent") or None
        out = replay(steps, job["complaint"], job_dir=job_dir / "recheck", shop_url=settings.SHOP_URL or None,
                     agent=agent, run_tag=f"chk{uuid.uuid4().hex[:8]}")
        r = out.result
        ran = out.status != "error" and out.raw_answer is not None
        reproduced = bool(r.reproduced and not r.expected_behavior)
        five = [e.model_dump(include={"path", "error", "error_id", "status"}) for e in out.server_errors
                if (e.status or 0) >= 500]
        verdict = "reproduced" if reproduced else ("not_reproduced" if ran else "replay_failed")
        gone = verdict == "not_reproduced" and not five
        rc.update(status="done", verdict=verdict, gone=gone, observed=r.observed,
                  agent_view_url=_agent_view(out.session_id), duration_s=out.duration_s, server_errors=five)
        if gone:
            pr = (job.get("fix") or {}).get("pr_url")
            err = _zendesk_note((job.get("ticket") or {}).get("ticket_url"),
                                f"Fix merged ({pr or 'PR'}) and verified on the live shop"
                                f"{' @ ' + rc['live_sha'] if rc['live_sha'] else ''}: an H agent replayed the "
                                f"customer's steps and the bug did not reproduce. Agent view: {rc['agent_view_url']}")
            rc["zendesk_note"] = "added" if err is None else f"skipped: {err}"
    except Exception as exc:  # noqa: BLE001
        rc.update(status="error", error=f"{type(exc).__name__}: {exc}")
    rc["finished_at"] = time.time()
    record(dict(rc))
    return rc


def _write_key(job_dir: Path, key: str, value: dict) -> None:
    path = job_dir / "job.json"
    data = json.loads(path.read_text())
    data[key] = value
    tmp = job_dir / f".job.json.{key}{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(data, indent=2, default=str))
    os.replace(tmp, path)


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m abp.pipeline.fixer <job_id> [--no-verify | --recheck]", file=sys.stderr)
        return 2
    job_dir = RUNS_DIR / argv[0]
    if "--recheck" in argv:
        rc = recheck(job_dir)
        print(json.dumps(rc, indent=2, default=str))
        return 0 if rc.get("gone") else 1
    out = propose_fix(job_dir, verify="--no-verify" not in argv)
    show = {k: v for k, v in out.items() if k != "diff"}
    print(json.dumps(show, indent=2, default=str))
    print(out.get("diff") or "")
    return 0 if out.get("status") in ("verified", "pushed", "not_verified") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
