"""Ticketing stage: classification, ticket.md, customer reply, Zendesk / Incident.io / ElevenLabs payloads + HTTP.

    uv run python -m pytest tests/test_tickets.py     (if pytest is installed)
    uv run python tests/test_tickets.py               (plain script)

No network: every HTTP path goes through httpx.MockTransport.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent

from abp.pipeline import tickets  # noqa: E402
from abp.pipeline.models import (  # noqa: E402
    Keyframe, MinimiseOutcome, ReplayOutcome, ReproResult, ReproSteps, ServerError, Step, TicketOutcome,
)

CRED_VARS = ["ZENDESK_SUBDOMAIN", "ZENDESK_EMAIL", "ZENDESK_TOKEN", "ZENDESK_OAUTH_TOKEN", "ZENDESK_CLIENT_ID", "ZENDESK_CLIENT_SECRET", "INCIDENTIO_API_KEY",
             "INCIDENTIO_SEVERITY_ID", "INCIDENTIO_MODE", "INCIDENTIO_VISIBILITY", "ELEVENLABS_API_KEY",
             "ELEVENLABS_VOICE_ID", "ELEVENLABS_MODEL_ID"]


@contextmanager
def env(**values: str):
    """Clear all credential vars (so a local .env can't leak in), then set the given ones."""
    saved = {k: os.environ.get(k) for k in CRED_VARS + list(values)}
    for k in CRED_VARS:
        os.environ.pop(k, None)
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ---------------------------------------------------------------------------------------------
# fixtures modelled on shop/app.py
# ---------------------------------------------------------------------------------------------
TRACEBACK = '''Traceback (most recent call last):
  File "/app/shop/app.py", line 48, in log_requests
    response = await call_next(request)
  File "/app/shop/app.py", line 171, in checkout
    raise ValueError(f"payment amount must be positive, got {total:.2f}")  # BUG 1 surfaces
ValueError: payment amount must be positive, got -50.00'''

BUG1_STEPS = ReproSteps(
    summary="Checkout fails with an error after applying SAVE50 and lowering the blender quantity",
    start_path="/",
    steps=[
        Step(n=1, action="click", target="Add Pro Blender to cart", frame=1),
        Step(n=2, action="click", target="Shop", frame=2),
        Step(n=3, action="click", target="Add Smart Kettle to cart", frame=3),
        Step(n=4, action="type", target="Coupon code", value="SAVE50", frame=4),
        Step(n=5, action="click", target="Apply coupon", frame=4),
        Step(n=6, action="type", target="Pro Blender quantity", value="0", frame=5),
        Step(n=7, action="click", target="Update Pro Blender quantity", frame=5),
        Step(n=8, action="click", target="Checkout", frame=6),
    ],
    expected="Order is placed with 50% off the remaining items",
    actual="Total shows -£12.50 and checkout shows 'Something went wrong'",
    error_text="Internal server error. Error ID: a1b2c3d4",
)
BUG1_OUTCOME = ReplayOutcome(
    result=ReproResult(
        reproduced=True, expected_behavior=False,
        observed="After lowering the blender quantity the total stayed discounted by £47.50 and showed "
                 "Total: £-12.50; clicking Checkout showed 'Something went wrong. Error ID: 9f8e7d6c'.",
        error_text="Internal server error. Error ID: 9f8e7d6c",
        steps_taken=["Added Pro Blender", "Added Smart Kettle", "Applied SAVE50", "Set blender qty 0", "Checkout"],
        notes="Discount is not recalculated when quantity changes.",
    ),
    session_id="sess_42", agent="h/web-surfer-flash", status="completed", started_at=1764300000.0,
    duration_s=73.4,
    server_errors=[
        ServerError(ts=1764300050.0, method="POST", path="/cart/delivery", status=500,
                    error="ValueError: month must be in 1..12", error_id="00000000", traceback="unrelated tb"),
        ServerError(ts=1764300070.0, method="POST", path="/checkout", status=500,
                    error="ValueError: payment amount must be positive, got -12.50", error_id="9f8e7d6c",
                    traceback=TRACEBACK),
    ],
    screenshots=["screens/replay_01.png"],
)
BUG1_MIN = MinimiseOutcome(
    original_count=8,
    necessary=[BUG1_STEPS.steps[0], BUG1_STEPS.steps[3], BUG1_STEPS.steps[4], BUG1_STEPS.steps[5],
               BUG1_STEPS.steps[6], BUG1_STEPS.steps[7]],
    trials=[{"removed": 2, "reproduced": True}, {"removed": 3, "reproduced": True},
            {"removed": 4, "reproduced": False}],
)
KEYFRAMES = [Keyframe(i=1, t=0.0, path="keyframes/frame_01.png"),
             Keyframe(i=2, t=3.2, path="keyframes/frame_02.png", diff=0.4)]

TYPO_STEPS = ReproSteps(
    summary="Coupon code SAVE5O is rejected",
    steps=[Step(n=1, action="click", target="Add Smart Kettle to cart"),
           Step(n=2, action="type", target="Coupon code", value="SAVE5O"),
           Step(n=3, action="click", target="Apply coupon")],
    expected="50% discount applied", actual="Coupon not recognised",
    error_text="Coupon not recognised. Codes are case-sensitive — see Help for current codes.",
)
TYPO_OUTCOME = ReplayOutcome(
    result=ReproResult(
        reproduced=False, expected_behavior=True,
        observed="Entering SAVE5O shows 'Coupon not recognised'. Entering SAVE50 applies 50% off.",
        notes="The customer typed the letter O instead of zero; the Help page lists SAVE50.",
    ),
    session_id="sess_43", agent="h/web-surfer-flash", status="completed", duration_s=40.0,
)

NOREPRO_STEPS = ReproSteps(
    summary="Delivery date booking fails",
    steps=[Step(n=1, action="click", target="Add Ceramic Mug to cart"),
           Step(n=2, action="type", target="Delivery date", value="2026-11-12"),
           Step(n=3, action="click", target="Book delivery")],
    expected="Delivery booked", actual="An error page appeared",
)
NOREPRO_OUTCOME = ReplayOutcome(
    result=ReproResult(reproduced=False, expected_behavior=False,
                       observed="Delivery booked for 2026-11-12. Return by: 2026-12-12."),
    session_id="sess_44", agent="h/web-surfer-flash", status="completed", duration_s=30.0,
)

NORMAL_OUTCOME = ReplayOutcome(
    result=ReproResult(reproduced=True, expected_behavior=False,
                       observed="The quantity label reads 'Quantiy' instead of 'Quantity'."),
    agent="h/web-surfer-flash", status="completed",
)


# ---------------------------------------------------------------------------------------------
# classification
# ---------------------------------------------------------------------------------------------
def test_classify():
    assert tickets.classify(BUG1_OUTCOME) == ("reproduced", "high")
    assert tickets.classify(TYPO_OUTCOME) == ("not_a_bug", "low")
    assert tickets.classify(NOREPRO_OUTCOME) == ("not_reproduced", "low")
    assert tickets.classify(NORMAL_OUTCOME) == ("reproduced", "normal")
    # severe without server logs: negative total / error page in the observation alone
    neg = ReplayOutcome(result=ReproResult(reproduced=True, expected_behavior=False,
                                           observed="Discount: -£30.00. Total: -£12.50"))
    assert tickets.classify(neg) == ("reproduced", "high")
    neg2 = ReplayOutcome(result=ReproResult(reproduced=True, expected_behavior=False,
                                            observed="Discount: -£30.00 and Total: £-5.00"))
    assert tickets.classify(neg2)[1] == "high"
    # a normal discount line must NOT count as a negative total
    disc = ReplayOutcome(result=ReproResult(reproduced=True, expected_behavior=False,
                                            observed="Discount: -£30.00 shown twice. Total: £30.00"))
    assert tickets.classify(disc)[1] == "normal"
    pay = ReplayOutcome(result=ReproResult(reproduced=True, expected_behavior=False,
                                           observed="Checkout button does nothing; payment cannot be completed"))
    assert tickets.classify(pay)[1] == "high"
    # expected_behavior wins over reproduced
    both = ReplayOutcome(result=ReproResult(reproduced=True, expected_behavior=True, observed="x"))
    assert tickets.classify(both) == ("not_a_bug", "low")


def test_error_matching():
    errs, by_id = tickets.match_server_errors(BUG1_OUTCOME, BUG1_STEPS)
    assert by_id and [e.error_id for e in errs] == ["9f8e7d6c"]
    unmatched = BUG1_OUTCOME.model_copy(update={"result": BUG1_OUTCOME.result.model_copy(
        update={"error_text": None, "observed": "500 page"})})
    errs, by_id = tickets.match_server_errors(unmatched, None)
    assert not by_id and len(errs) == 2


def test_log_only_500_counts_as_evidence():
    """A hidden webhook 500 (no error page, no Error ID on screen) still reproduces and reaches the ticket."""
    from abp.pipeline.replay import _annotate_with_logs, _promote_log_evidence
    hidden = ServerError(ts=1.0, method="POST", path="/webhooks/payment", status=500, error_id="0a1b2c3d",
                         error="ChargeAmountMismatch: captured amount differs from order total, "
                               "captured 44.99 vs order 39.99", run="r1")
    looked_fine = ReproResult(reproduced=False, expected_behavior=False,
                              observed="Order placed. Total charged: £39.99. Nothing looked wrong.")
    r = _annotate_with_logs(_promote_log_evidence(looked_fine, [hidden]), [hidden])
    assert r.reproduced and not r.expected_behavior
    assert "Error ID: 0a1b2c3d" in r.error_text and "ChargeAmountMismatch" in r.error_text
    assert "Server log confirms Error ID 0a1b2c3d" in r.notes
    out = ReplayOutcome(result=r, session_id="s", agent="repro-qa", status="completed", server_errors=[hidden])
    assert tickets.is_severe(out)
    errs, by_id = tickets.match_server_errors(out, None)
    assert by_id and errs == [hidden]
    # the agent quoted the ID itself: untouched
    quoted = looked_fine.model_copy(update={"reproduced": True, "error_text": "Server log: ... (Error ID: 0a1b2c3d)"})
    assert _promote_log_evidence(quoted, [hidden]) == quoted
    # documented behaviour and no-error runs are never promoted
    nab = looked_fine.model_copy(update={"expected_behavior": True})
    assert _promote_log_evidence(nab, [hidden]) == nab
    assert _promote_log_evidence(looked_fine, []) == looked_fine


# ---------------------------------------------------------------------------------------------
# ticket.md + reply, no credentials
# ---------------------------------------------------------------------------------------------
def _never(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected HTTP call {request.method} {request.url}")


def test_file_ticket_bug1_offline():
    with env(), tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp) / "job123"
        client = httpx.Client(transport=httpx.MockTransport(_never))
        out = tickets.file_ticket(job, "Checkout is broken after I used my coupon!", BUG1_STEPS, BUG1_OUTCOME,
                                  BUG1_MIN, KEYFRAMES, public_base_url="https://demo.example.com/", client=client)
        assert isinstance(out, TicketOutcome)
        assert (out.verdict, out.severity) == ("reproduced", "high")
        assert out.ticket_path == "ticket.md" and out.ticket_url is None and out.incident_url is None
        assert out.reply_audio is None
        md = (job / "ticket.md").read_text()
        print(md)
        assert md.startswith("# [URGENT] [ABP] Bug: Checkout fails")
        assert "Checkout is broken after I used my coupon!" in md
        assert "4. Type `SAVE50` into **Coupon code**" in md
        assert "6. Type `0` into **Pro Blender quantity**" in md
        assert "Customer took **8** steps; the bug needs only **6**" in md
        assert "Total: £-12.50" in md
        assert "**Error ID (replay):** `9f8e7d6c`" in md
        assert "**Error ID (customer's recording):** `a1b2c3d4`" in md
        assert "```python\n" + TRACEBACK in md
        assert "unrelated tb" not in md  # only the traceback matched by Error ID
        assert "sess_42" in md and "h/web-surfer-flash" in md and "73.4s" in md
        assert "![Frame 1 @ 0.0s](https://demo.example.com/runs/job123/keyframes/frame_01.png)" in md
        assert "https://demo.example.com/runs/job123/screens/replay_01.png" in md
        assert "Zendesk not configured" in md
        assert "## Customer reply" in md
        # reply
        assert "reproduced" in out.reply and "engineering" in out.reply
        assert "job123" in out.reply  # reference = job id without Zendesk
        assert "in the meantime" not in out.reply  # no made-up workarounds
        assert "engineering team is on it: checkout fails with an error after applying SAVE50" in out.reply
        saved = TicketOutcome.model_validate_json((job / "ticket.json").read_text())
        assert saved == out


def test_relative_keyframes_and_no_minimal():
    with env(), tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp) / "j"
        out = tickets.file_ticket(job, "", BUG1_STEPS, BUG1_OUTCOME, None, KEYFRAMES,
                                  client=httpx.Client(transport=httpx.MockTransport(_never)))
        md = (job / "ticket.md").read_text()
        assert "](keyframes/frame_02.png)" in md
        assert "Shortest repro" not in md
        assert out.verdict == "reproduced"


def test_first_sentence():
    fs = tickets._first_sentence
    assert fs("Clicking Checkout showed 'Something went wrong. Error ID: x'. Then more.") == \
        "Clicking Checkout showed 'Something went wrong. Error ID: x'."
    assert fs("It doesn't work. At all.") == "It doesn't work."
    assert fs("Total was £12.50 then. Next.") == "Total was £12.50 then."


def test_not_a_bug_reply():
    reply = tickets.customer_reply("not_a_bug", "coupon broken", TYPO_STEPS, TYPO_OUTCOME, reference="#77")
    print(reply)
    assert "SAVE50 with a zero" in reply and "letter O" in reply and "Help page" in reply and "#77" in reply
    # without an identifiable code -> falls back to the agent's notes
    other = TYPO_OUTCOME.model_copy(update={"result": ReproResult(
        reproduced=False, expected_behavior=True, observed="Returns are accepted within one month.",
        notes="Return window is one month from delivery, as documented on /help.")})
    reply2 = tickets.customer_reply("not_a_bug", "", NOREPRO_STEPS, other)
    print(reply2)
    assert "designed to behave" in reply2 and "return window is one month" in reply2


def test_not_reproduced_reply_and_no_zendesk():
    calls: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(201, json={"ticket": {"id": 1}})

    with env(ZENDESK_SUBDOMAIN="acme", ZENDESK_EMAIL="a@b.c", ZENDESK_TOKEN="t"), \
            tempfile.TemporaryDirectory() as tmp:
        out = tickets.file_ticket(Path(tmp) / "nr1", "booking delivery crashes", NOREPRO_STEPS, NOREPRO_OUTCOME,
                                  client=httpx.Client(transport=httpx.MockTransport(handler)))
        print(out.reply)
        assert (out.verdict, out.severity) == ("not_reproduced", "low")
        assert not calls, "no Zendesk ticket for not_reproduced"
        assert "exact steps" in out.reply and "2026-11-12" in out.reply and out.reply.count("?") == 1


# ---------------------------------------------------------------------------------------------
# payload builders
# ---------------------------------------------------------------------------------------------
def test_zendesk_payload_shape():
    with env(ZENDESK_SUBDOMAIN="acme"):
        p = tickets.zendesk_ticket_payload("Subj", "# Hi\n\n1. `a` **b**\n\n```\n<x>\n```\n", "reproduced", "high",
                                           ["server_500"])
        t = p["ticket"]
        assert set(p) == {"ticket"}
        assert t["subject"] == "Subj" and t["priority"] == "urgent" and t["type"] == "problem"
        assert t["tags"] == ["repro-agent", "reproduced", "severity_high", "server_500"]
        assert set(t["comment"]) == {"html_body"}  # body and html_body are mutually exclusive
        h = t["comment"]["html_body"]
        assert "<h1>Hi</h1>" in h and "<ol>" in h and "<code>a</code>" in h and "<strong>b</strong>" in h
        assert "&lt;x&gt;" in h and "<pre><code>" in h
        assert "status" not in t
        p2 = tickets.zendesk_ticket_payload("S", "x", "not_a_bug", "low", html_body=False)["ticket"]
        assert p2["status"] == "solved" and p2["priority"] == "low" and p2["comment"] == {"body": "x"}
        assert tickets.zendesk_note_payload("n") == {"ticket": {"comment": {"body": "n", "public": False}}}
    for sub in ("acme", "acme.zendesk.com", "https://acme.zendesk.com/"):
        with env(ZENDESK_SUBDOMAIN=sub):
            assert tickets.zendesk_base() == "https://acme.zendesk.com"


def test_incident_payload_shape():
    p = tickets.incident_payload("job1", "Customer bug: x", "summary", "01SEV")
    assert p == {"idempotency_key": "repro-agent-job1", "visibility": "public", "mode": "standard",
                 "name": "Customer bug: x", "summary": "summary", "severity_id": "01SEV"}
    assert "severity_id" not in tickets.incident_payload("j", "n", "s", None, "test", "private")
    assert tickets.pick_highest_severity({"severities": [
        {"id": "minor", "rank": 1}, {"id": "critical", "rank": 3}, {"id": "major", "rank": 2}]}) == "critical"
    assert tickets.pick_highest_severity({"severities": []}) is None
    s = tickets.incident_summary(BUG1_STEPS, BUG1_OUTCOME, BUG1_MIN, "https://acme.zendesk.com/agent/tickets/9")
    assert "9f8e7d6c" in s and "https://acme.zendesk.com/agent/tickets/9" in s and "Shortest repro:" in s


def test_tts_payload():
    with env():
        assert tickets.tts_payload("hi") == {"text": "hi", "model_id": "eleven_v4"}


# ---------------------------------------------------------------------------------------------
# HTTP path (MockTransport)
# ---------------------------------------------------------------------------------------------
ALL_CREDS = dict(ZENDESK_SUBDOMAIN="acme", ZENDESK_EMAIL="bot@acme.io", ZENDESK_TOKEN="zt",
                 INCIDENTIO_API_KEY="ik", ELEVENLABS_API_KEY="ek")


def test_http_happy_path():
    seen: list[tuple[str, str, dict, httpx.Request]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        seen.append((req.method, str(req.url), body, req))
        u = str(req.url)
        if u == "https://acme.zendesk.com/api/v2/tickets.json":
            return httpx.Response(201, json={"ticket": {"id": 4242, "subject": body["ticket"]["subject"]}})
        if u == "https://acme.zendesk.com/api/v2/tickets/4242.json":
            return httpx.Response(200, json={"ticket": {"id": 4242}})
        if u == "https://api.incident.io/v1/severities":
            return httpx.Response(200, json={"severities": [{"id": "SEV_MINOR", "rank": 1},
                                                            {"id": "SEV_CRIT", "rank": 9}]})
        if u == "https://api.incident.io/v2/incidents":
            return httpx.Response(200, json={"incident": {"id": "01INC", "reference": "INC-7",
                                                          "permalink": "https://app.incident.io/acme/incidents/7"}})
        if u.startswith("https://api.elevenlabs.io/v1/text-to-speech/"):
            return httpx.Response(200, content=b"ID3fakeaudio", headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)

    with env(**ALL_CREDS), tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp) / "jobH"
        out = tickets.file_ticket(job, "broken checkout", BUG1_STEPS, BUG1_OUTCOME, BUG1_MIN, KEYFRAMES,
                                  client=httpx.Client(transport=httpx.MockTransport(handler)))
        order = [(m, u) for m, u, _, _ in seen]
        assert order[0] == ("POST", "https://acme.zendesk.com/api/v2/tickets.json")
        assert ("GET", "https://api.incident.io/v1/severities") in order
        assert order.index(("POST", "https://api.incident.io/v2/incidents")) < order.index(
            ("PUT", "https://acme.zendesk.com/api/v2/tickets/4242.json"))
        # Zendesk auth = basic "{email}/token:{token}"
        zreq = seen[0][3]
        assert zreq.headers["authorization"] == "Basic " + base64.b64encode(b"bot@acme.io/token:zt").decode()
        zt = seen[0][2]["ticket"]
        assert zt["priority"] == "urgent" and "repro-agent" in zt["tags"] and "server_500" in zt["tags"]
        assert "minimised" in zt["tags"]
        # Incident.io
        inc_req = next(r for m, u, _, r in seen if u.endswith("/v2/incidents"))
        assert inc_req.headers["authorization"] == "Bearer ik"
        inc = json.loads(inc_req.content)
        assert inc["severity_id"] == "SEV_CRIT" and inc["idempotency_key"] == "repro-agent-jobH"
        assert inc["visibility"] == "public" and "https://acme.zendesk.com/agent/tickets/4242" in inc["summary"]
        note = next(b for m, u, b, _ in seen if m == "PUT")
        assert "https://app.incident.io/acme/incidents/7" in note["ticket"]["comment"]["body"]
        assert note["ticket"]["comment"]["public"] is False
        # ElevenLabs
        tts_req = next(r for m, u, _, r in seen if "elevenlabs" in u)
        assert tts_req.url.path == f"/v1/text-to-speech/{tickets.DEFAULT_VOICE_ID}"
        assert tts_req.headers["xi-api-key"] == "ek"
        assert json.loads(tts_req.content)["text"] == out.reply
        # outcome
        assert out.ticket_url == "https://acme.zendesk.com/agent/tickets/4242"
        assert out.incident_url == "https://app.incident.io/acme/incidents/7"
        assert out.reply_audio == "reply.mp3" and (job / "reply.mp3").read_bytes() == b"ID3fakeaudio"
        assert "#4242" in out.reply
        md = (job / "ticket.md").read_text()
        assert "Zendesk ticket #4242" in md and "incidents/7" in md and "⚠️" not in md


def test_http_configured_severity_skips_lookup():
    urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        urls.append(str(req.url))
        if req.url.path == "/v2/incidents":
            assert json.loads(req.content)["severity_id"] == "SEV_ENV"
            return httpx.Response(200, json={"incident": {"id": "01X", "reference": "INC-1"}})
        return httpx.Response(404)

    with env(INCIDENTIO_API_KEY="ik", INCIDENTIO_SEVERITY_ID="SEV_ENV", INCIDENTIO_MODE="test"), \
            tempfile.TemporaryDirectory() as tmp:
        out = tickets.file_ticket(Path(tmp) / "j", "", BUG1_STEPS, BUG1_OUTCOME,
                                  client=httpx.Client(transport=httpx.MockTransport(handler)))
        assert urls == ["https://api.incident.io/v2/incidents"]
        assert out.incident_url == "https://app.incident.io/incidents/01X"  # fallback when no permalink


def test_incident_preview_without_key():
    """High severity + no INCIDENTIO_API_KEY -> incident_preview.json written, nothing sent to incident.io."""
    urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        urls.append(str(req.url))
        if req.url.path == "/api/v2/tickets.json":
            return httpx.Response(201, json={"ticket": {"id": 77}})
        return httpx.Response(404)

    with env(ZENDESK_SUBDOMAIN="acme", ZENDESK_EMAIL="e", ZENDESK_TOKEN="t"), tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp) / "jobP"
        out = tickets.file_ticket(job, "broken checkout", BUG1_STEPS, BUG1_OUTCOME,
                                  client=httpx.Client(transport=httpx.MockTransport(handler)))
        assert out.severity == "high" and out.incident_url is None
        assert not any("incident.io" in u for u in urls)
        assert urls == ["https://acme.zendesk.com/api/v2/tickets.json"]  # no incident-link note either
        assert out.incident_preview == "incident_preview.json"
        prev = json.loads((job / "incident_preview.json").read_text())
        assert prev["status"] == "preview — API key needed" and prev["sent"] is False
        assert prev["zendesk_ticket_url"] == "https://acme.zendesk.com/agent/tickets/77"
        p = prev["payload"]
        assert p["name"].startswith("Customer bug: Checkout fails")
        assert p["severity"] == {"name": "Critical"} and "severity_id" not in p
        assert p["mode"] == "standard" and p["visibility"] == "public"
        assert "https://acme.zendesk.com/agent/tickets/77" in p["summary"]
        md = (job / "ticket.md").read_text()
        assert "preview only, NOT sent" in md and "incident_preview.json" in md
        assert TicketOutcome.model_validate_json((job / "ticket.json").read_text()) == out


def test_http_failures_never_raise():
    def handler(req: httpx.Request) -> httpx.Response:
        if "zendesk" in req.url.host:
            return httpx.Response(401, json={"error": "Couldn't authenticate you"})
        if req.url.path == "/v1/severities":
            raise httpx.ConnectTimeout("timed out", request=req)
        if req.url.path == "/v2/incidents":
            return httpx.Response(422, json={"type": "validation_error",
                                             "errors": [{"message": "A severity is required to open an incident"}]})
        raise httpx.ConnectError("boom", request=req)  # ElevenLabs

    with env(**ALL_CREDS), tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp) / "jobF"
        out = tickets.file_ticket(job, "x", BUG1_STEPS, BUG1_OUTCOME,
                                  client=httpx.Client(transport=httpx.MockTransport(handler)))
        assert out.ticket_url is None and out.incident_url is None and out.reply_audio is None
        assert out.reply and "jobF" in out.reply
        md = (job / "ticket.md").read_text()
        assert "⚠️ Zendesk failed: HTTP 401" in md
        assert "⚠️ Incident.io severity lookup ConnectTimeout" in md
        assert "⚠️ Incident.io failed: HTTP 422" in md and "A severity is required" in md
        assert "⚠️ ElevenLabs failed: ConnectError" in md
        assert not (job / "reply.mp3").exists()
        assert (job / "ticket.json").exists()


def test_not_a_bug_files_solved_ticket_no_incident():
    seen: list[tuple[str, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((str(req.url), json.loads(req.content) if req.content else {}))
        if req.url.path == "/api/v2/tickets.json":
            return httpx.Response(201, json={"ticket": {"id": 5}})
        return httpx.Response(200, content=b"mp3")

    with env(ZENDESK_SUBDOMAIN="acme", ZENDESK_EMAIL="e", ZENDESK_TOKEN="t", INCIDENTIO_API_KEY="ik"), \
            tempfile.TemporaryDirectory() as tmp:
        out = tickets.file_ticket(Path(tmp) / "jt", "coupon doesn't work", TYPO_STEPS, TYPO_OUTCOME,
                                  client=httpx.Client(transport=httpx.MockTransport(handler)))
        assert [u for u, _ in seen] == ["https://acme.zendesk.com/api/v2/tickets.json"]
        t = seen[0][1]["ticket"]
        assert t["status"] == "solved" and t["priority"] == "low" and "not_a_bug" in t["tags"]
        assert out.incident_url is None and "#5" in out.reply


def test_cli_roundtrip():
    with env(), tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp) / "cli1"
        job.mkdir()
        (job / "steps.json").write_text(BUG1_STEPS.model_dump_json())
        (job / "result.json").write_text(BUG1_OUTCOME.model_dump_json())
        (job / "minimal.json").write_text(BUG1_MIN.model_dump_json())
        (job / "keyframes.json").write_text(json.dumps([k.model_dump() for k in KEYFRAMES]))
        assert tickets.main([str(job), "--complaint", "help"]) == 0
        out = TicketOutcome.model_validate_json((job / "ticket.json").read_text())
        assert out.verdict == "reproduced"
        # bare ReproResult in result.json also works
        (job / "result.json").write_text(TYPO_OUTCOME.result.model_dump_json())
        (job / "steps.json").write_text(TYPO_STEPS.model_dump_json())
        (job / "minimal.json").unlink()
        assert tickets.main([str(job)]) == 0
        assert TicketOutcome.model_validate_json((job / "ticket.json").read_text()).verdict == "not_a_bug"


def test_zendesk_oauth_bearer():
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(201, json={"ticket": {"id": 7}})

    with env(ZENDESK_SUBDOMAIN="acme", ZENDESK_OAUTH_TOKEN="oat"):
        assert tickets.zendesk_configured()
        got, err = tickets.create_zendesk_ticket(httpx.Client(transport=httpx.MockTransport(handler)), {"ticket": {}})
        assert err is None and got == (7, "https://acme.zendesk.com/agent/tickets/7")
        assert seen[0].headers["authorization"] == "Bearer oat"


def test_add_shortest_repro_appends_note():
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"ticket": {"id": 5}})

    minimal = MinimiseOutcome(original_count=len(BUG1_STEPS.steps), necessary=BUG1_STEPS.steps[:2])
    with env(ZENDESK_SUBDOMAIN="acme", ZENDESK_OAUTH_TOKEN="oat"), tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "ticket.md").write_text("# t\n")
        t = TicketOutcome(verdict="reproduced", severity="high", ticket_path="ticket.md",
                          ticket_url="https://acme.zendesk.com/agent/tickets/5")
        err = tickets.add_shortest_repro(Path(tmp), t, BUG1_STEPS, minimal,
                                         client=httpx.Client(transport=httpx.MockTransport(handler)))
        assert err is None, err
        assert "Shortest repro (added after filing)" in (Path(tmp) / "ticket.md").read_text()
        assert seen and seen[0].method == "PUT" and seen[0].url.path == "/api/v2/tickets/5.json"
        assert "needs only 2" in json.loads(seen[0].content)["ticket"]["comment"]["body"]


def test_inline_zendesk_images_uploads_local_files(tmp=None):
    import tempfile
    d = Path(tempfile.mkdtemp())
    (d / "keyframes").mkdir()
    (d / "keyframes" / "frame_01.png").write_bytes(b"\x89PNG fake")
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, req.url.params.get("filename"), req.headers.get("content-type")))
        return httpx.Response(201, json={"upload": {"token": "tok1", "attachment": {
            "content_url": "https://x.zendesk.com/attachments/token/abc/?name=frame_01.png"}}})

    payload = {"ticket": {"comment": {"html_body":
        '<p><img src="keyframes/frame_01.png" alt="f1" width="320"> <img src="screens/missing.png" alt="m">'
        ' <img src="https://cdn.example/a.png" alt="ext"></p>'}}}
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        n = tickets.inline_zendesk_images(c, payload, d)
    body = payload["ticket"]["comment"]["html_body"]
    assert n == 1 and payload["ticket"]["comment"]["uploads"] == ["tok1"]
    assert seen == [("/api/v2/uploads.json", "frame_01.png", "image/png")]
    assert 'src="https://x.zendesk.com/attachments/token/abc/?name=frame_01.png"' in body
    assert "keyframes/frame_01.png" not in body
    assert "image kept locally: screens/missing.png" in body
    assert 'src="https://cdn.example/a.png"' in body


if __name__ == "__main__":
    import traceback

    fns = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in fns:
        try:
            fn()
            print(f"PASS {name}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}")
            traceback.print_exc()
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
