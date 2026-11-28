"""[5] Ticketing: classify the replay, write ticket.md, file Zendesk + Incident.io, draft the customer reply.

Public API (called by the server):
    file_ticket(job_dir, complaint, steps, outcome, minimal=None, keyframes=None, public_base_url=None) -> TicketOutcome
    classify(outcome) -> (verdict, severity)
    customer_reply(verdict, complaint, steps, outcome, *, reference=None) -> str

Behaviour:
  * ticket.md, ticket.json (and the reply) are ALWAYS produced. Every external call is time-limited and
    wrapped: failures are logged and appended to ticket.md as a "⚠️ ... failed" line, never raised.
  * Zendesk (needs ZENDESK_SUBDOMAIN + ZENDESK_EMAIL + ZENDESK_TOKEN):
      - reproduced      -> ticket, priority urgent (severity high) / normal, tags repro-agent + verdict + ...
      - not_a_bug       -> a low-priority ticket created already "solved" (keeps a record + gives the customer
                           a reference number; nobody has to action it)
      - not_reproduced  -> no ticket (we're waiting on the customer's answer to our question)
  * Incident.io (needs INCIDENTIO_API_KEY, severity == high only). Created AFTER the Zendesk ticket so the
    incident summary links the ticket; then the incident link is added to the ticket as an internal note.
    Severity: INCIDENTIO_SEVERITY_ID, else the highest-rank entry from GET /v1/severities.
    Optional: INCIDENTIO_MODE (standard|test|retrospective|tutorial, default standard),
              INCIDENTIO_VISIBILITY (public|private, default public).
  * ElevenLabs (needs ELEVENLABS_API_KEY): reply -> job_dir/reply.mp3. ELEVENLABS_VOICE_ID defaults to the
    stock "George" voice used in the ElevenLabs docs; ELEVENLABS_MODEL_ID defaults to eleven_v4.

CLI:  uv run python -m pipeline.tickets runs/<job_id> [--complaint "..."] [--base-url https://...]
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import re
import sys
from pathlib import Path
from typing import Literal

import httpx

from pipeline.config import settings
from pipeline.models import (
    Keyframe,
    MinimiseOutcome,
    ReplayOutcome,
    ReproResult,
    ReproSteps,
    ServerError,
    Step,
    TicketOutcome,
)

log = logging.getLogger(__name__)

Verdict = Literal["reproduced", "not_a_bug", "not_reproduced"]
Severity = Literal["high", "normal", "low"]

TIMEOUT = 15.0
TTS_TIMEOUT = 30.0  # speech synthesis of a ~60-word reply can take a few seconds more than a JSON call
INCIDENTIO_API = "https://api.incident.io"
ELEVENLABS_API = "https://api.elevenlabs.io"
DEFAULT_VOICE_ID = "JBFqnCBsd6RMkjVDRZzb"  # "George" — stock premade voice used throughout the ElevenLabs docs
DEFAULT_TTS_MODEL = "eleven_v4"  # verified 200 on this account (v4 turbo also available, ~0.8s)

ZENDESK_PRIORITY: dict[str, str] = {"high": "urgent", "normal": "normal", "low": "low"}

_ERROR_ID_RE = re.compile(r"error\s*id\s*[:#]?\s*\**\s*([0-9a-zA-Z]{6,})", re.I)
_NEG_TOTAL_RE = re.compile(r"total[^\n.;]{0,30}?(?:-\s*[£$€]\s*\d|[£$€]\s*-\s*\d|negative)", re.I)


# =========================================================================================
# classification
# =========================================================================================
def _evidence_text(outcome: ReplayOutcome) -> str:
    r = outcome.result
    return " \n".join(x for x in (r.observed, r.error_text or "", r.notes) if x)


def is_severe(outcome: ReplayOutcome) -> bool:
    """Server 500 / error page / checkout-or-payment broken / negative total."""
    if any((e.status or 0) >= 500 or e.traceback or e.error_id for e in outcome.server_errors):
        return True
    text = _evidence_text(outcome)
    low = text.lower()
    if re.search(r"\b5\d\d\b", text) and ("error" in low or "server" in low):
        return True
    if any(k in low for k in ("internal server error", "something went wrong", "error id", "error page",
                               "stack trace", "traceback")):
        return True
    if _NEG_TOTAL_RE.search(text) or "negative total" in low:
        return True
    if re.search(r"(checkout|payment|pay\b|order)", low) and re.search(
            r"(fail|broken|error|crash|cannot|can't|unable|won't|doesn't work|not work)", low):
        return True
    return False


def classify(outcome: ReplayOutcome) -> tuple[Verdict, Severity]:
    r = outcome.result
    if r.expected_behavior:
        return "not_a_bug", "low"
    if r.reproduced:
        return "reproduced", ("high" if is_severe(outcome) else "normal")
    return "not_reproduced", "low"


# =========================================================================================
# helpers
# =========================================================================================
def _fmt_step(s: Step) -> str:
    verb = {"navigate": "Go to", "click": "Click", "type": "Type", "select": "Select",
            "scroll": "Scroll", "wait": "Wait"}[s.action]
    if s.action == "type" and s.value is not None:
        txt = f'Type `{s.value}` into **{s.target}**'
    elif s.action == "select" and s.value is not None:
        txt = f'Select `{s.value}` in **{s.target}**'
    elif s.action == "navigate":
        txt = f"Go to `{s.value or s.target}`" + (f" ({s.target})" if s.value and s.target else "")
    else:
        txt = f"{verb} **{s.target}**" + (f" (`{s.value}`)" if s.value else "")
    if s.frame is not None:
        txt += f" — frame {s.frame}"
    return txt


def _plain_step(s: Step) -> str:
    return re.sub(r"[`*]", "", _fmt_step(s)).split(" — frame")[0]


def find_error_ids(*texts: str | None) -> list[str]:
    ids: list[str] = []
    for t in texts:
        for m in _ERROR_ID_RE.finditer(t or ""):
            if m.group(1) not in ids:
                ids.append(m.group(1))
    return ids


def match_server_errors(outcome: ReplayOutcome, steps: ReproSteps | None = None) -> tuple[list[ServerError], bool]:
    """Server errors whose error_id appears in what the agent/customer saw. Returns (errors, matched_by_id).
    If nothing matches by id, all 5xx errors captured during the session are returned with matched=False."""
    r = outcome.result
    ids = find_error_ids(r.error_text, r.observed, r.notes, steps.error_text if steps else None)
    matched = [e for e in outcome.server_errors if e.error_id and e.error_id in ids]
    if matched:
        return matched, True
    return [e for e in outcome.server_errors if (e.status or 0) >= 500 or e.traceback], False


def _first_sentence(text: str, limit: int = 220) -> str:
    """First sentence, not splitting inside quotes (e.g. 'Something went wrong. Error ID: x')."""
    text = " ".join((text or "").split())
    out, quote = text, None
    for i, ch in enumerate(text):
        if ch in "'\"" and (quote is None or quote == ch):
            # an apostrophe inside a word (don't, it's) is not a quote
            if ch == "'" and 0 < i < len(text) - 1 and text[i - 1].isalnum() and text[i + 1].isalnum():
                continue
            quote = None if quote == ch else ch
        elif ch in ".!?" and quote is None and (i + 1 == len(text) or text[i + 1] == " "):
            out = text[: i + 1]
            break
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


def subject_for(verdict: Verdict, severity: Severity, steps: ReproSteps) -> str:
    tag = {"reproduced": "Bug", "not_a_bug": "Not a bug", "not_reproduced": "Not reproduced"}[verdict]
    pre = "[URGENT] " if severity == "high" else ""
    s = f"{pre}[ABP] {tag}: {steps.summary.strip()}"
    return s if len(s) <= 150 else s[:149] + "…"


def _kf_url(kf: Keyframe, job_id: str, public_base_url: str | None) -> str:
    if public_base_url:
        return f"{public_base_url.rstrip('/')}/runs/{job_id}/{kf.path.lstrip('/')}"
    return kf.path


# =========================================================================================
# ticket markdown
# =========================================================================================
def build_ticket_md(job_id: str, complaint: str, steps: ReproSteps, outcome: ReplayOutcome,
                    verdict: Verdict, severity: Severity, minimal: MinimiseOutcome | None = None,
                    keyframes: list[Keyframe] | None = None, public_base_url: str | None = None) -> str:
    r = outcome.result
    L: list[str] = []
    L.append(f"# {subject_for(verdict, severity, steps)}")
    L.append("")
    L.append(f"**Verdict:** {verdict} · **Severity:** {severity} · **Job:** `{job_id}`")
    L.append("")
    L.append("## Customer complaint")
    L.append("")
    L.extend("> " + ln for ln in (complaint.strip() or "(no text provided)").splitlines())
    L.append("")
    L.append(f"## Customer's steps (from the screen recording, start at `{steps.start_path}`)")
    L.append("")
    for i, s in enumerate(steps.steps, 1):
        L.append(f"{i}. {_fmt_step(s)}")
    if not steps.steps:
        L.append("_No steps could be extracted._")
    L.append("")
    if minimal is not None and minimal.necessary:
        n, m = minimal.original_count or len(steps.steps), len(minimal.necessary)
        L.append("## Shortest repro")
        L.append("")
        L.append(f"Customer took **{n}** steps; the bug needs only **{m}**:")
        L.append("")
        for i, s in enumerate(minimal.necessary, 1):
            L.append(f"{i}. {_fmt_step(s)}")
        if minimal.trials:
            dropped = [t.get("removed") for t in minimal.trials
                       if t.get("reproduced") and not t.get("verify")]
            L.append("")
            L.append(f"_{len(minimal.trials)} minimisation trials; still reproduced without step(s): "
                     f"{', '.join(str(d) for d in dropped) or 'none'}._")
        L.append("")
    L.append("## Observed vs expected")
    L.append("")
    L.append(f"- **Expected:** {steps.expected}")
    L.append(f"- **Customer saw:** {steps.actual}")
    L.append(f"- **Agent observed on replay:** {r.observed or '(nothing reported)'}")
    if r.notes:
        L.append(f"- **Agent notes:** {r.notes}")
    L.append("")
    err_text = r.error_text or steps.error_text
    errors, by_id = match_server_errors(outcome, steps)
    if err_text or errors:
        L.append("## Error")
        L.append("")
        if err_text:
            L.append(f"- **Error text:** `{err_text}`")
        replay_ids = find_error_ids(r.error_text, r.observed)
        cust_ids = [i for i in find_error_ids(steps.error_text) if i not in replay_ids]
        if replay_ids:
            L.append(f"- **Error ID (replay):** {', '.join(f'`{i}`' for i in replay_ids)}")
        if cust_ids:
            L.append(f"- **Error ID (customer's recording):** {', '.join(f'`{i}`' for i in cust_ids)}")
        L.append("")
        for e in errors:
            hdr = f"### Server traceback — `{e.method} {e.path}` → {e.status}"
            if e.error_id:
                hdr += f" (Error ID `{e.error_id}`{'' if by_id else ', captured during session'})"
            L.append(hdr)
            L.append("")
            if e.error:
                L.append(f"`{e.error}`")
                L.append("")
            if e.traceback:
                L.append("```python")
                L.append(e.traceback.rstrip())
                L.append("```")
                L.append("")
    L.append("## Replay agent")
    L.append("")
    L.append(f"- **Agent:** {outcome.agent or 'unknown'} · **Session:** `{outcome.session_id or 'n/a'}` · "
             f"**Status:** {outcome.status or 'n/a'} · **Duration:** {outcome.duration_s:.1f}s")
    if r.steps_taken:
        L.append("- **Steps the agent took:**")
        for i, st in enumerate(r.steps_taken, 1):
            L.append(f"  {i}. {st}")
    L.append("")
    if keyframes:
        L.append("## Keyframes from the customer's recording")
        L.append("")
        for kf in keyframes:
            L.append(f"![Frame {kf.i} @ {kf.t:.1f}s]({_kf_url(kf, job_id, public_base_url)})")
        L.append("")
    shots = [s for s in outcome.screenshots if s]
    if shots:
        L.append("## Agent screenshots")
        L.append("")
        for i, s in enumerate(shots, 1):
            url = s
            if public_base_url and not re.match(r"https?://", s):
                url = f"{public_base_url.rstrip('/')}/runs/{job_id}/{s.lstrip('/')}"
            L.append(f"![Agent screenshot {i}]({url})")
        L.append("")
    L.append("---")
    L.append("_Filed automatically by Agent Bug Protocol (ABP)._")
    return "\n".join(L) + "\n"


# --- minimal markdown -> HTML for Zendesk's comment.html_body -------------------------------
def _inline_md(s: str) -> str:
    s = html.escape(s, quote=False)
    s = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)",
               lambda m: f'<img src="{html.escape(m.group(2))}" alt="{m.group(1)}" width="320">', s)
    s = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", lambda m: f'<a href="{html.escape(m.group(2))}">{m.group(1)}</a>', s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![\w*])_([^_]+)_(?![\w*])", r"<em>\1</em>", s)
    return s


def md_to_html(md: str) -> str:
    out: list[str] = []
    lst: str | None = None
    in_code = False
    for line in md.splitlines():
        if line.startswith("```"):
            if lst:
                out.append(f"</{lst}>"); lst = None
            out.append("</code></pre>" if in_code else "<pre><code>")
            in_code = not in_code
            continue
        if in_code:
            out.append(html.escape(line, quote=False))
            continue
        m_ol, m_ul = re.match(r"^\s*\d+\.\s+(.*)", line), re.match(r"^\s*[-*]\s+(.*)", line)
        kind = "ol" if m_ol else "ul" if m_ul else None
        if lst and kind != lst:
            out.append(f"</{lst}>"); lst = None
        if kind:
            if not lst:
                out.append(f"<{kind}>"); lst = kind
            out.append(f"<li>{_inline_md((m_ol or m_ul).group(1))}</li>")
            continue
        if m := re.match(r"^(#{1,4})\s+(.*)", line):
            n = len(m.group(1))
            out.append(f"<h{n}>{_inline_md(m.group(2))}</h{n}>")
        elif line.startswith(">"):
            out.append(f"<blockquote>{_inline_md(line.lstrip('> '))}</blockquote>")
        elif line.strip() == "---":
            out.append("<hr>")
        elif line.strip():
            out.append(f"<p>{_inline_md(line)}</p>")
    if lst:
        out.append(f"</{lst}>")
    if in_code:
        out.append("</code></pre>")
    return "\n".join(out)


# =========================================================================================
# customer reply
# =========================================================================================
def _workaround(steps: ReproSteps, outcome: ReplayOutcome, minimal: MinimiseOutcome | None) -> str | None:
    pool = (minimal.necessary if minimal and minimal.necessary else []) + steps.steps
    blob = " ".join(f"{s.target} {s.value or ''}" for s in pool).lower()
    blob += " " + _evidence_text(outcome).lower() + " " + steps.summary.lower()
    evidence = _evidence_text(outcome).lower()  # what actually failed, not every word the customer clicked
    if "coupon" in blob and "quantity" in blob and any(w in evidence for w in ("coupon", "discount", "save50")):
        return ("in the meantime, if you change a quantity after adding a coupon, re-enter the coupon code "
                "afterwards and the discount will be recalculated correctly before you check out")
    if re.search(r"\bdelivery\b", blob) and re.search(r"\bdate\b", blob):  # not "update"
        return ("in the meantime, choosing a delivery date between the 1st and the 28th of a month "
                "(outside December) lets the order go through")
    return None


def _describe_problem(steps: ReproSteps, outcome: ReplayOutcome) -> str:
    """One plain-English clause: the extracted summary if there is one, else the agent's first observation."""
    desc = steps.summary.strip() or _first_sentence(outcome.result.observed) or _first_sentence(steps.actual)
    desc = desc.rstrip(".! ")
    return desc[0].lower() + desc[1:] if desc and not desc[:2].isupper() else desc


def _typo_hint(steps: ReproSteps, outcome: ReplayOutcome) -> tuple[str, str] | None:
    """Detect an O-vs-0 / I-vs-1 style typo: a typed value that matches a code mentioned in the agent's notes."""
    r = outcome.result
    mentioned = set(re.findall(r"\b[A-Z][A-Z0-9]{3,}\b", " ".join([r.notes, r.observed, r.error_text or ""])))
    norm = lambda v: v.upper().replace("O", "0").replace("I", "1").replace("L", "1")  # noqa: E731
    for s in steps.steps:
        if s.action != "type" or not s.value:
            continue
        typed = s.value.strip()
        for code in mentioned:
            if code != typed and norm(code) == norm(typed):
                return typed, code
    return None


def customer_reply(verdict: Verdict, complaint: str, steps: ReproSteps, outcome: ReplayOutcome, *,
                   reference: str | None = None, minimal: MinimiseOutcome | None = None) -> str:
    r = outcome.result
    ref = f" Your reference number is {reference}." if reference else ""
    if verdict == "reproduced":
        msg = (f"Hi there, thanks so much for sending the recording — it made this easy to pin down. "
               f"We've reproduced the problem and our engineering team is on it: {_describe_problem(steps, outcome)}.")
        wa = _workaround(steps, outcome, minimal)
        if wa:
            msg += f" Sorry for the hassle — {wa}."
        msg += f"{ref} We'll update you as soon as the fix is live."
        return msg
    if verdict == "not_a_bug":
        hint = _typo_hint(steps, outcome)
        if hint:
            typed, code = hint
            detail = ""
            if "0" in code and "O" in typed.upper():
                detail = f" — it's {code} with a zero; it looks like the letter O was typed instead ({typed})"
            elif "1" in code:
                detail = f" — it's {code} with the number one; it looks like {typed} was typed instead"
            msg = (f"Hi there, thanks for getting in touch and for the recording! We had a close look, and the "
                   f"code that was entered isn't quite right{detail}. Codes are case-sensitive and the current "
                   f"one is always listed on our Help page. If you enter {code}, the discount should apply straight away.")
        else:
            why = _first_sentence(r.notes, 300) or _first_sentence(r.observed, 300)
            msg = (f"Hi there, thanks for getting in touch and for the recording! We followed your steps and "
                   f"what you saw is actually how the shop is designed to behave"
                   + (f": {why[0].lower() + why[1:] if why and not why[:2].isupper() else why}" if why else ".")
                   ).rstrip()
            if not msg.endswith((".", "!", "?")):
                msg += "."
            msg += " You'll find more details on our Help page."
        msg += f"{ref} Let us know if anything else doesn't look right — happy to help."
        return msg
    # not_reproduced
    typed = [s for s in steps.steps if s.action in ("type", "select") and s.value]
    if typed:
        s = typed[-1]
        question = (f"Could you tell us exactly what you entered in the {s.target.lower()} field? "
                    f"From the recording it looked like \"{s.value}\" — if it was something different, that would really help.")
    elif steps.error_text:
        question = (f"Could you tell us roughly what time this happened and whether you still see "
                    f"\"{_first_sentence(steps.error_text, 120)}\" if you try again now?")
    else:
        question = "Could you let us know which browser and device you were using when this happened?"
    return (f"Hi there, thanks for the recording, and sorry for the trouble. We followed your exact steps "
            f"and on our side everything worked as expected, so we'd like to dig a little deeper. {question}"
            f"{ref} We'll take it from there.")


# =========================================================================================
# payload builders (pure)
# =========================================================================================
def zendesk_configured() -> bool:
    return bool(settings.ZENDESK_SUBDOMAIN and (
        (settings.ZENDESK_CLIENT_ID and settings.ZENDESK_CLIENT_SECRET) or settings.ZENDESK_OAUTH_TOKEN
        or (settings.ZENDESK_EMAIL and settings.ZENDESK_TOKEN)))


_ZD_TOKEN: dict = {"value": None, "exp": 0.0}


def _zendesk_cc_token() -> str | None:
    """OAuth client-credentials token (Zendesk issues ~30 min tokens); cached, refreshed 2 min early."""
    import time
    if _ZD_TOKEN["value"] and time.time() < _ZD_TOKEN["exp"] - 120:
        return _ZD_TOKEN["value"]
    try:
        r = httpx.post(f"{zendesk_base()}/oauth/tokens", timeout=TIMEOUT, json={
            "grant_type": "client_credentials", "client_id": settings.ZENDESK_CLIENT_ID,
            "client_secret": settings.ZENDESK_CLIENT_SECRET, "scope": "tickets:write read"})
        data = r.json() if r.status_code < 300 else {}
    except Exception:  # noqa: BLE001
        data = {}
    if not data.get("access_token"):
        return None
    _ZD_TOKEN.update(value=data["access_token"], exp=time.time() + float(data.get("expires_in") or 1800))
    return _ZD_TOKEN["value"]


def zendesk_auth() -> dict:
    """httpx kwargs. Prefers OAuth client credentials (auto-refreshed), then a static OAuth token,
    then legacy {email}/token basic auth (Zendesk is retiring API tokens)."""
    if settings.ZENDESK_CLIENT_ID and settings.ZENDESK_CLIENT_SECRET:
        tok = _zendesk_cc_token()
        if tok:
            return {"headers": {"Authorization": f"Bearer {tok}"}}
    if settings.ZENDESK_OAUTH_TOKEN:
        return {"headers": {"Authorization": f"Bearer {settings.ZENDESK_OAUTH_TOKEN}"}}
    return {"auth": (f"{settings.ZENDESK_EMAIL}/token", settings.ZENDESK_TOKEN)}


def zendesk_base() -> str:
    sub = settings.ZENDESK_SUBDOMAIN.strip()
    sub = re.sub(r"^https?://", "", sub).split(".zendesk.com")[0].strip("/")
    return f"https://{sub}.zendesk.com"


def zendesk_ticket_payload(subject: str, body_md: str, verdict: Verdict, severity: Severity,
                           extra_tags: list[str] | None = None, html_body: bool = True) -> dict:
    """POST /api/v2/tickets.json body. Docs: https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/
    `comment` is the only required property; body and html_body are mutually exclusive."""
    tags = ["repro-agent", verdict, f"severity_{severity}"] + list(extra_tags or [])
    ticket: dict = {
        "subject": subject,
        "comment": ({"html_body": md_to_html(body_md)} if html_body else {"body": body_md}),
        "priority": ZENDESK_PRIORITY[severity],
        "type": "problem" if verdict == "reproduced" else "question",
        "tags": list(dict.fromkeys(re.sub(r"[^a-z0-9_\-:/]", "_", t.lower()) for t in tags)),
    }
    if verdict == "not_a_bug":
        ticket["status"] = "solved"
    return {"ticket": ticket}


def zendesk_note_payload(text: str) -> dict:
    """PUT /api/v2/tickets/{id}.json — adds an internal note (public: false)."""
    return {"ticket": {"comment": {"body": text, "public": False}}}


def shortest_repro_note(steps: ReproSteps, minimal: MinimiseOutcome) -> str:
    n, m = minimal.original_count or len(steps.steps), len(minimal.necessary)
    lines = [f"Shortest repro found: the customer took {n} steps, the bug needs only {m}:"]
    lines += [f"{i}. {_fmt_step(s)}" for i, s in enumerate(minimal.necessary, 1)]
    return "\n".join(lines)


def add_shortest_repro(job_dir: Path, ticket: TicketOutcome, steps: ReproSteps, minimal: MinimiseOutcome,
                       *, client: httpx.Client | None = None) -> str | None:
    """Minimise finishes AFTER the ticket is filed: append it to ticket.md and as a note on the Zendesk
    ticket. Returns an error string (never raises)."""
    if not (minimal and minimal.necessary):
        return None
    note = shortest_repro_note(steps, minimal)
    try:
        md = Path(job_dir) / (ticket.ticket_path or "ticket.md")
        if md.exists():
            md.write_text(md.read_text().rstrip() + "\n\n## Shortest repro (added after filing)\n\n"
                          + note.split("\n", 1)[1] + "\n\n_" + note.split("\n", 1)[0] + "_\n")
    except Exception as exc:  # noqa: BLE001
        return f"ticket.md: {type(exc).__name__}: {exc}"
    m = re.search(r"/tickets/(\d+)", ticket.ticket_url or "")
    if not (m and zendesk_configured()):
        return None
    http = client or httpx.Client(timeout=TIMEOUT)
    try:
        return add_zendesk_note(http, int(m.group(1)), note)
    finally:
        if client is None:
            http.close()


def incident_payload(job_id: str, name: str, summary: str, severity_id: str | None,
                     mode: str | None = None, visibility: str | None = None) -> dict:
    """POST https://api.incident.io/v2/incidents body.
    Docs: https://docs.incident.io/api-reference/incidents-v2/create — schema-required: idempotency_key, visibility;
    severity_id is required in practice ("A severity is required to open an incident")."""
    body: dict = {
        "idempotency_key": f"repro-agent-{job_id}",
        "visibility": visibility or "public",
        "mode": mode or "standard",
        "name": name[:250],
        "summary": summary,
    }
    if severity_id:
        body["severity_id"] = severity_id
    return body


def pick_highest_severity(severities_response: dict) -> str | None:
    """GET /v1/severities -> {"severities": [{id, name, rank, ...}]}; higher rank = more severe."""
    sev = severities_response.get("severities") or []
    return max(sev, key=lambda s: s.get("rank", 0))["id"] if sev else None


def incident_summary(steps: ReproSteps, outcome: ReplayOutcome, minimal: MinimiseOutcome | None,
                     ticket_url: str | None) -> str:
    r = outcome.result
    repro = minimal.necessary if minimal and minimal.necessary else steps.steps
    errors, _ = match_server_errors(outcome, steps)
    parts = [f"Customer-reported bug reproduced automatically by Agent Bug Protocol (ABP): {steps.summary}",
             f"Observed: {r.observed}"]
    if errors:
        e = errors[0]
        parts.append(f"Server error: {e.method} {e.path} -> {e.status} {e.error or ''}"
                     + (f" (Error ID {e.error_id})" if e.error_id else ""))
    parts.append("Shortest repro: " + " → ".join(_plain_step(s) for s in repro))
    if ticket_url:
        parts.append(f"Zendesk ticket: {ticket_url}")
    return "\n\n".join(parts)


INCIDENT_PREVIEW_STATUS = "preview — API key needed"


def incident_severity_label(outcome: ReplayOutcome) -> str:
    """Human label used in the preview (no real severity ids without an API key)."""
    return "Critical" if any((e.status or 0) >= 500 for e in outcome.server_errors) else "Major"


def incident_preview(payload: dict, severity_label: str, ticket_url: str | None) -> dict:
    """incident_preview.json: the exact POST /v2/incidents body we WOULD send, plus the linked ticket.
    Written when severity is high but INCIDENTIO_API_KEY is unset. Nothing is sent to incident.io."""
    body = dict(payload)
    body.pop("severity_id", None)
    body["severity"] = {"name": severity_label}  # label only; a real call needs severity_id
    return {
        "status": INCIDENT_PREVIEW_STATUS,
        "sent": False,
        "endpoint": f"POST {INCIDENTIO_API}/v2/incidents",
        "payload": body,
        "zendesk_ticket_url": ticket_url,
    }


def tts_payload(text: str) -> dict:
    """POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id} body.
    Docs: https://elevenlabs.io/docs/api-reference/text-to-speech/convert"""
    return {"text": text, "model_id": settings.ELEVENLABS_MODEL_ID or DEFAULT_TTS_MODEL}


# =========================================================================================
# HTTP (each returns (result, error_message) and never raises)
# =========================================================================================
def _err(resp: httpx.Response) -> str:
    return f"HTTP {resp.status_code}: {resp.text[:300]}"


def create_zendesk_ticket(client: httpx.Client, payload: dict) -> tuple[tuple[int, str] | None, str | None]:
    try:
        resp = client.post(f"{zendesk_base()}/api/v2/tickets.json", json=payload,
                           **zendesk_auth(), timeout=TIMEOUT)
        if resp.status_code >= 300:
            return None, _err(resp)
        tid = resp.json()["ticket"]["id"]
        return (tid, f"{zendesk_base()}/agent/tickets/{tid}"), None
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


_IMG_SRC = re.compile(r'<img src="([^"]+)"')
_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def zendesk_upload(client: httpx.Client, path: Path) -> tuple[str, str] | None:
    """POST /api/v2/uploads?filename=… (raw bytes) -> (token, content_url), or None on any failure."""
    try:
        kw = zendesk_auth()
        headers = {**kw.pop("headers", {}), "Content-Type": _MIME.get(path.suffix.lower(), "application/octet-stream")}
        resp = client.post(f"{zendesk_base()}/api/v2/uploads.json", params={"filename": path.name},
                           content=path.read_bytes(), headers=headers, timeout=TIMEOUT, **kw)
        if resp.status_code >= 300:
            log.warning("Zendesk upload %s failed: %s", path.name, _err(resp))
            return None
        up = resp.json()["upload"]
        return up["token"], up["attachment"]["content_url"]
    except Exception as exc:  # noqa: BLE001
        log.warning("Zendesk upload %s failed: %s", path.name, exc)
        return None


def inline_zendesk_images(client: httpx.Client, payload: dict, job_dir: Path) -> int:
    """Zendesk can't reach images on this machine (keyframes/…, screens/…): upload each local image as an
    attachment and point the <img> at Zendesk's own copy. Images that fail to upload become a text note.
    Mutates payload['ticket']['comment']; returns the number of images inlined."""
    from concurrent.futures import ThreadPoolExecutor
    comment = payload.get("ticket", {}).get("comment", {})
    body = comment.get("html_body")
    if not body:
        return 0
    srcs = [s for s in dict.fromkeys(_IMG_SRC.findall(body)) if not re.match(r"https?://", html.unescape(s))]
    files = {s: (Path(job_dir) / html.unescape(s)) for s in srcs}
    todo = [s for s in srcs if files[s].is_file()]
    with ThreadPoolExecutor(max_workers=6) as pool:
        got = dict(zip(todo, pool.map(lambda s: zendesk_upload(client, files[s]), todo)))
    tokens = []
    for s in srcs:
        if got.get(s):
            token, url = got[s]
            tokens.append(token)
            body = body.replace(f'<img src="{s}"', f'<img src="{html.escape(url)}"')
        else:
            body = re.sub(rf'<img src="{re.escape(s)}"[^>]*>', f"<em>(image kept locally: {s})</em>", body)
    comment["html_body"] = body
    if tokens:
        comment["uploads"] = tokens
    return len(tokens)


def add_zendesk_note(client: httpx.Client, ticket_id: int, text: str) -> str | None:
    try:
        resp = client.put(f"{zendesk_base()}/api/v2/tickets/{ticket_id}.json", json=zendesk_note_payload(text),
                          **zendesk_auth(), timeout=TIMEOUT)
        return _err(resp) if resp.status_code >= 300 else None
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"


def _incident_headers() -> dict:
    return {"Authorization": f"Bearer {settings.INCIDENTIO_API_KEY}"}


def resolve_severity_id(client: httpx.Client) -> tuple[str | None, str | None]:
    if settings.INCIDENTIO_SEVERITY_ID:
        return settings.INCIDENTIO_SEVERITY_ID, None
    try:
        resp = client.get(f"{INCIDENTIO_API}/v1/severities", headers=_incident_headers(), timeout=TIMEOUT)
        if resp.status_code >= 300:
            return None, "severity lookup " + _err(resp)
        return pick_highest_severity(resp.json()), None
    except Exception as exc:  # noqa: BLE001
        return None, f"severity lookup {type(exc).__name__}: {exc}"


def create_incident(client: httpx.Client, payload: dict) -> tuple[str | None, str | None]:
    try:
        resp = client.post(f"{INCIDENTIO_API}/v2/incidents", json=payload, headers=_incident_headers(),
                           timeout=TIMEOUT)
        if resp.status_code >= 300:
            return None, _err(resp)
        inc = resp.json()["incident"]
        url = inc.get("permalink") or f"https://app.incident.io/incidents/{inc.get('id')}"
        return url, None
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def synthesize_reply(client: httpx.Client, text: str, out_path: Path) -> str | None:
    voice = settings.ELEVENLABS_VOICE_ID or DEFAULT_VOICE_ID
    try:
        resp = client.post(f"{ELEVENLABS_API}/v1/text-to-speech/{voice}",
                           params={"output_format": "mp3_44100_128"}, json=tts_payload(text),
                           headers={"xi-api-key": settings.ELEVENLABS_API_KEY, "Accept": "audio/mpeg"},
                           timeout=TTS_TIMEOUT)
        if resp.status_code >= 300:
            return _err(resp)
        if not resp.content:
            return "empty audio response"
        out_path.write_bytes(resp.content)
        return None
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"


# =========================================================================================
# orchestration
# =========================================================================================
def known_issue_note(job_id: str, complaint: str, steps: ReproSteps, outcome: ReplayOutcome, ki: dict) -> str:
    """Zendesk comment added to the existing ticket when a new report matches a known issue."""
    errs = ", ".join(sorted({f"{e.path} {e.error_id or ''}".strip() for e in outcome.server_errors})) or "none"
    return (f"Another customer reported this issue (report #{ki.get('count')}, ABP job {job_id}).\n\n"
            f"Complaint: {complaint.strip()}\n\n"
            f"Matched by: {ki.get('explanation')}\n"
            f"Replay verdict: reproduced — {outcome.result.observed}\n"
            f"Server errors: {errs}\n"
            f"H agent session: {outcome.session_id or '-'}")


def add_zendesk_screenshots_note(client: httpx.Client, ticket_id: int, job_dir: Path, outcome: ReplayOutcome,
                                 heading: str, max_shots: int = 10) -> str | None:
    """Internal note with the H agent's screenshots inlined (uploaded to Zendesk). Plain-text notes can't
    carry images, so known-issue reports (and backfills) add the evidence pictures with this."""
    shots = [s for s in outcome.screenshots if s]
    if not shots:
        return None
    if len(shots) > max_shots:  # keep the story: evenly spaced, always including the last (the symptom)
        step = (len(shots) - 1) / (max_shots - 1)
        shots = [shots[round(i * step)] for i in range(max_shots)]
    md = "\n".join([f"**{heading}**", ""] + [f"![Agent screenshot {i}]({s})" for i, s in enumerate(shots, 1)])
    payload = {"ticket": {"comment": {"html_body": md_to_html(md), "public": False}}}
    if not inline_zendesk_images(client, payload, Path(job_dir)):
        return "no screenshots could be uploaded"
    try:
        resp = client.put(f"{zendesk_base()}/api/v2/tickets/{ticket_id}.json", json=payload,
                          **zendesk_auth(), timeout=TIMEOUT)
        return _err(resp) if resp.status_code >= 300 else None
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"


def known_issue_reply(steps: ReproSteps, outcome: ReplayOutcome, ki: dict, reference: str | None,
                      minimal: MinimiseOutcome | None = None) -> str:
    msg = (f"Hi there, thanks for getting in touch, and sorry for the trouble. This is a known issue: "
           f"other customers have reported it too and our engineering team is already working on a fix "
           f"({_describe_problem(steps, outcome)}).")
    wa = _workaround(steps, outcome, minimal)
    if wa:
        msg += f" Sorry for the hassle — {wa}."
    ref = (f" Your report has been added to ticket {reference}." if (reference or "").startswith("#")
           else f" Your reference number is {reference}." if reference else "")
    return msg + ref + " We'll let you know as soon as the fix is live."


def file_ticket(job_dir: Path, complaint: str, steps: ReproSteps, outcome: ReplayOutcome,
                minimal: MinimiseOutcome | None = None, keyframes: list[Keyframe] | None = None,
                public_base_url: str | None = None, *, client: httpx.Client | None = None,
                known_issue: dict | None = None) -> TicketOutcome:
    job_dir = Path(job_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    job_id = job_dir.name
    verdict, severity = classify(outcome)
    md = build_ticket_md(job_id, complaint, steps, outcome, verdict, severity, minimal, keyframes, public_base_url)
    md_path = job_dir / "ticket.md"
    md_path.write_text(md)  # written before any network call so it always exists

    result = TicketOutcome(verdict=verdict, severity=severity, ticket_path="ticket.md")
    links: list[str] = []
    warnings: list[str] = []
    own_client = client is None
    http = client or httpx.Client(timeout=TIMEOUT)
    try:
        # --- Zendesk ------------------------------------------------------------------
        ticket_id: int | None = None
        # known issue (pipeline/memory.py): comment on the existing ticket instead of opening a new one
        dup_id = (known_issue or {}).get("ticket_id") if verdict == "reproduced" else None
        if dup_id and zendesk_configured() and (note_err := add_zendesk_note(
                http, int(dup_id), known_issue_note(job_id, complaint, steps, outcome, known_issue))) is None:
            ticket_id = int(dup_id)
            result.ticket_url = known_issue.get("ticket_url") or f"{zendesk_base()}/agent/tickets/{ticket_id}"
            links.append(f"- Known issue: added as report #{known_issue.get('count')} on existing Zendesk "
                         f"ticket #{ticket_id}: {result.ticket_url}")
            shot_err = add_zendesk_screenshots_note(
                http, ticket_id, job_dir, outcome,
                f"H agent screenshots from this replay (report #{known_issue.get('count')}, ABP job {job_id})")
            if shot_err:
                log.warning("Zendesk screenshots note failed: %s", shot_err)
        elif zendesk_configured() and verdict in ("reproduced", "not_a_bug"):
            if dup_id:
                warnings.append(f"⚠️ could not comment on known-issue ticket #{dup_id} ({note_err}); filed a new one")
            tags = []
            if any((e.status or 0) >= 500 for e in outcome.server_errors):
                tags.append("server_500")
            if minimal is not None:
                tags.append("minimised")
            payload = zendesk_ticket_payload(subject_for(verdict, severity, steps), md, verdict, severity, tags)
            inline_zendesk_images(http, payload, job_dir)
            got, err = create_zendesk_ticket(http, payload)
            if got:
                ticket_id, result.ticket_url = got
                links.append(f"- Zendesk ticket #{ticket_id}: {result.ticket_url}")
            else:
                log.warning("Zendesk failed: %s", err)
                warnings.append(f"⚠️ Zendesk failed: {err}")
        elif verdict in ("reproduced", "not_a_bug"):
            warnings.append("ℹ️ Zendesk not configured (ZENDESK_SUBDOMAIN + ZENDESK_OAUTH_TOKEN or EMAIL/TOKEN) — ticket kept locally.")

        # --- Incident.io --------------------------------------------------------------
        # a known issue that was added to its existing ticket already has its incident: don't open a second one
        known_dup = bool(dup_id) and ticket_id == int(dup_id)
        if known_dup and severity == "high":
            links.append("- Incident.io: none opened (known issue, already tracked on the existing ticket)")
        if severity == "high" and not known_dup and settings.INCIDENTIO_API_KEY:
            sev_id, err = resolve_severity_id(http)
            if err:
                log.warning("Incident.io %s", err)
                warnings.append(f"⚠️ Incident.io {err} (trying without severity_id)")
            payload = incident_payload(job_id, f"Customer bug: {steps.summary}",
                                       incident_summary(steps, outcome, minimal, result.ticket_url), sev_id,
                                       settings.INCIDENTIO_MODE or None, settings.INCIDENTIO_VISIBILITY or None)
            url, err = create_incident(http, payload)
            if url:
                result.incident_url = url
                links.append(f"- Incident.io incident: {url}")
                if ticket_id is not None:
                    note_err = add_zendesk_note(http, ticket_id, f"Incident opened in incident.io: {url}")
                    if note_err:
                        log.warning("Zendesk incident-link note failed: %s", note_err)
                        warnings.append(f"⚠️ Zendesk note (incident link) failed: {note_err}")
            else:
                log.warning("Incident.io failed: %s", err)
                warnings.append(f"⚠️ Incident.io failed: {err}")
        elif severity == "high" and not known_dup:
            # No API key: build the same payload and save it locally. Nothing is sent to incident.io.
            payload = incident_payload(job_id, f"Customer bug: {steps.summary}",
                                       incident_summary(steps, outcome, minimal, result.ticket_url), None,
                                       settings.INCIDENTIO_MODE or None, settings.INCIDENTIO_VISIBILITY or None)
            preview = incident_preview(payload, incident_severity_label(outcome), result.ticket_url)
            (job_dir / "incident_preview.json").write_text(json.dumps(preview, indent=2, ensure_ascii=False))
            result.incident_preview = "incident_preview.json"
            links.append("- Incident.io incident: preview only, NOT sent (INCIDENTIO_API_KEY not set). "
                         "Would-be payload: [incident_preview.json](incident_preview.json)")

        # --- customer reply (+ voice)---------------------------------------------------
        reference = f"#{ticket_id}" if ticket_id is not None else job_id
        try:
            result.reply = customer_reply(verdict, complaint, steps, outcome, reference=reference, minimal=minimal)
        except Exception as exc:  # noqa: BLE001 — never lose the reply
            log.exception("customer_reply failed")
            result.reply = (f"Hi there, thanks for your report and the recording. We're looking into it and "
                            f"will get back to you shortly. Your reference number is {reference}.")
            warnings.append(f"⚠️ reply template failed: {exc}")
        if known_issue and verdict == "reproduced":
            result.reply = known_issue_reply(steps, outcome, known_issue, reference, minimal)
        if settings.ELEVENLABS_API_KEY:
            err = synthesize_reply(http, result.reply, job_dir / "reply.mp3")
            if err:
                log.warning("ElevenLabs failed: %s", err)
                warnings.append(f"⚠️ ElevenLabs failed: {err}")
            else:
                result.reply_audio = "reply.mp3"
    except Exception as exc:  # noqa: BLE001 — belt and braces: the demo must always finish
        log.exception("ticketing failed")
        warnings.append(f"⚠️ ticketing error: {type(exc).__name__}: {exc}")
        if not result.reply:
            result.reply = customer_reply(verdict, complaint, steps, outcome, reference=job_id)
    finally:
        if own_client:
            http.close()

    extra = ["", "## Customer reply", ""] + ["> " + ln for ln in result.reply.splitlines()]
    if result.reply_audio:
        extra.append(f"\n[Voice note]({result.reply_audio})")
    if links:
        extra += ["", "## Links", ""] + links
    if warnings:
        extra += ["", "## Filing notes", ""] + [f"- {w}" for w in warnings]
    md_path.write_text(md + "\n".join(extra) + "\n")
    (job_dir / "ticket.json").write_text(result.model_dump_json(indent=2))
    return result


# =========================================================================================
# CLI
# =========================================================================================
def _load_outcome(job_dir: Path) -> ReplayOutcome:
    for name in ("result.json", "replay.json", "outcome.json"):
        p = job_dir / name
        if p.exists():
            data = json.loads(p.read_text())
            if "result" in data and isinstance(data["result"], dict):
                return ReplayOutcome.model_validate(data)
            return ReplayOutcome(result=ReproResult.model_validate(data))
    raise SystemExit(f"no result.json/replay.json in {job_dir}")


def _load_keyframes(job_dir: Path) -> list[Keyframe] | None:
    p = job_dir / "keyframes.json"
    if not p.exists():
        return None
    data = json.loads(p.read_text())
    data = data.get("keyframes", []) if isinstance(data, dict) else data
    return [Keyframe.model_validate(k) for k in data]


def _load_complaint(job_dir: Path) -> str:
    for name in ("complaint.txt",):
        if (job_dir / name).exists():
            return (job_dir / name).read_text().strip()
    for name in ("job.json", "meta.json"):
        p = job_dir / name
        if p.exists():
            c = json.loads(p.read_text()).get("complaint")
            if c:
                return c
    return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="File a ticket for a repro job directory.")
    ap.add_argument("job_dir", type=Path)
    ap.add_argument("--complaint", default=None)
    ap.add_argument("--base-url", default=None, help="public base URL for absolute keyframe links")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    jd: Path = a.job_dir
    steps = ReproSteps.model_validate_json((jd / "steps.json").read_text())
    outcome = _load_outcome(jd)
    minimal = (MinimiseOutcome.model_validate_json((jd / "minimal.json").read_text())
               if (jd / "minimal.json").exists() else None)
    complaint = a.complaint if a.complaint is not None else _load_complaint(jd)
    out = file_ticket(jd, complaint, steps, outcome, minimal, _load_keyframes(jd), a.base_url)
    print(out.model_dump_json(indent=2))
    print(f"\nwrote {jd / 'ticket.md'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
