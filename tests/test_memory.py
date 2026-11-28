"""Known-bug memory (pipeline/memory.py) + the known-issue ticket path. No network: httpx.MockTransport.

    uv run python tests/test_memory.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import memory, tickets  # noqa: E402
from pipeline.models import ReplayOutcome, ReproResult, ReproSteps, ServerError, Step  # noqa: E402

OFF = {k: "" for k in ("COGNEE_API_KEY", "COGNEE_BASE_URL", "COGNEE_DATASET", "BUG_MEMORY",
                       "ZENDESK_SUBDOMAIN", "ZENDESK_EMAIL", "ZENDESK_TOKEN", "ZENDESK_OAUTH_TOKEN",
                       "ZENDESK_CLIENT_ID", "ZENDESK_CLIENT_SECRET", "INCIDENTIO_API_KEY", "ELEVENLABS_API_KEY")}
COGNEE = {**OFF, "COGNEE_API_KEY": "k", "COGNEE_BASE_URL": "https://tenant-x.gcp.cognee.ai/",
          "COGNEE_DATASET": "abp_test"}

FREE_DELIVERY = ("I had £55 of stuff in my basket and the banner said free delivery over £50, "
                 "but at checkout I was still charged £3.99 for standard delivery.")
COUPON = "I used the SAVE50 coupon on three blenders, then lowered the quantity and checkout crashed."


def steps(summary: str, actual: str) -> ReproSteps:
    return ReproSteps(summary=summary, steps=[Step(n=1, action="navigate", target="Shop", value="/"),
                                              Step(n=2, action="click", target="Checkout button")],
                      expected="ok", actual=actual)


def outcome(errors: list[tuple[str, str]] = ()) -> ReplayOutcome:
    return ReplayOutcome(result=ReproResult(reproduced=True, expected_behavior=False, observed="fee charged"),
                         session_id="sess-1", server_errors=[ServerError(ts=1, method="POST", path=p, status=500,
                                                                         error=e, error_id="abc123")
                                                             for p, e in errors])


def write_job(runs: Path, jid: str, complaint: str, st: ReproSteps, errors=(), ticket_url=None, known=None,
              verdict="reproduced", created=1.0):
    d = runs / jid
    d.mkdir(parents=True)
    job = {"id": jid, "complaint": complaint, "created_at": created, "stage": "done",
           "steps": st.model_dump(), "replay": outcome(errors).model_dump(),
           "ticket": {"verdict": verdict, "severity": "normal", "ticket_url": ticket_url}, "known_issue": known}
    (d / "job.json").write_text(json.dumps(job))


def seeded(tmp: str) -> Path:
    runs = Path(tmp)
    write_job(runs, "job-free", FREE_DELIVERY, steps("Delivery fee charged above the free-delivery threshold",
                                                     "£3.99 delivery charged"),
              ticket_url="https://acme.zendesk.com/agent/tickets/2", created=1)
    write_job(runs, "job-coupon", COUPON, steps("Coupon then quantity change gives negative total",
                                                "500 at checkout"),
              errors=[("/checkout", "ValueError: payment amount must be positive, got -12.5")], created=2)
    return runs


def test_fallback_matches_free_delivery():
    with mock.patch.dict(os.environ, OFF), tempfile.TemporaryDirectory() as tmp:
        runs = seeded(tmp)
        ki, msg = memory.lookup("new", "I was charged delivery even though it said free delivery",
                                steps("Charged delivery despite free delivery", "delivery fee charged"), runs)
        assert ki and ki["matched_job_id"] == "job-free", (ki, msg)
        assert ki["ticket_id"] == 2 and ki["count"] == 2 and ki["source"] == "fallback"
        assert "Cognee not configured" in msg and "Cognee not configured" in ki["explanation"]
        assert memory.headline(ki) == "Known issue: matches ZD #2 — 2nd report"


def test_fallback_no_match_for_unrelated():
    with mock.patch.dict(os.environ, OFF), tempfile.TemporaryDirectory() as tmp:
        runs = seeded(tmp)
        ki, msg = memory.lookup("new", "The product photos on the lamp page don't load on my phone",
                                steps("Lamp product images broken", "images missing"), runs)
        assert ki is None, ki


def test_count_follows_duplicate_chain():
    with mock.patch.dict(os.environ, OFF), tempfile.TemporaryDirectory() as tmp:
        runs = seeded(tmp)
        write_job(runs, "job-free2", "Charged delivery although free delivery was shown",
                  steps("Delivery charged above threshold", "fee"), ticket_url="https://acme.zendesk.com/agent/tickets/2",
                  known={"matched_job_id": "job-free"}, created=3)
        ki, _ = memory.lookup("new", "I was charged delivery even though it said free delivery",
                              steps("Charged delivery despite free delivery", "delivery fee charged"), runs)
        assert ki["matched_job_id"] == "job-free" and ki["count"] == 3, ki
        assert memory.headline(ki).endswith("3rd report")


def test_signature_confirm_and_create():
    with mock.patch.dict(os.environ, OFF), tempfile.TemporaryDirectory() as tmp:
        runs = seeded(tmp)
        o = outcome([("/checkout", "ValueError: payment amount must be positive, got -99")])
        ki, msg = memory.confirm("new", o, None, runs)
        assert ki and ki["matched_job_id"] == "job-coupon" and ki["source"] == "signature" and ki["confirmed"]
        ki2, msg2 = memory.confirm("new", o, {**ki, "confirmed": False}, runs)
        assert ki2["confirmed"] and "confirmed" in msg2
        assert memory.confirm("new", outcome(), None, runs) == (None, None)


def test_signature_contradiction_rejects_semantic_match():
    """Real case: a free-delivery crash (OrderTotalMismatch) semantically matched the SAVE50 report (ValueError)."""
    with mock.patch.dict(os.environ, OFF), tempfile.TemporaryDirectory() as tmp:
        runs = seeded(tmp)
        wrong = {"matched_job_id": "job-coupon", "source": "cognee", "confirmed": False, "count": 2}
        o = outcome([("/checkout", "OrderTotalMismatch: basket total does not match repriced order, basket 57.99")])
        ki, msg = memory.confirm("new", o, wrong, runs)
        assert ki is None and "Not the same bug" in msg
        # a matched report with no server error to compare keeps the semantic match
        keep = {"matched_job_id": "job-free", "source": "cognee", "confirmed": False, "count": 2}
        assert memory.confirm("new", o, keep, runs) == (keep, None)


def test_cognee_gate_for_scratch_runs_dir():
    env = {**COGNEE, "COGNEE_DATASET": ""}
    with mock.patch.dict(os.environ, env), tempfile.TemporaryDirectory() as tmp:
        assert memory.cognee_configured() and not memory.use_cognee(Path(tmp))
        assert memory.use_cognee(memory.RUNS_DIR)


def test_cognee_lookup_parses_chunks():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["key"], seen["body"] = str(req.url), req.headers.get("X-Api-Key"), json.loads(req.content)
        text = memory.record_text({"id": "job-free", "complaint": FREE_DELIVERY, "steps": {"summary": "s"},
                                   "ticket": {"verdict": "reproduced",
                                              "ticket_url": "https://acme.zendesk.com/agent/tickets/2"}})
        return httpx.Response(200, json=[{"dataset_name": "abp_test", "search_result": [
            {"text": "[ABP bug memory] job_id=job-coupon root_job_id=job-coupon ticket_url=-", "score": 0.7},
            {"text": text, "score": 0.42, "document_name": "abp_job-free"}]}])

    with mock.patch.dict(os.environ, COGNEE), tempfile.TemporaryDirectory() as tmp:
        runs = seeded(tmp)
        client = httpx.Client(transport=httpx.MockTransport(handler))
        ki, msg = memory.lookup("new", "I was charged delivery even though it said free delivery",
                                steps("x", "y"), runs, client=client)
        assert seen["url"] == "https://tenant-x.gcp.cognee.ai/api/v1/search" and seen["key"] == "k"
        assert seen["body"]["search_type"] == "CHUNKS" and seen["body"]["datasets"] == ["abp_test"]
        assert ki["matched_job_id"] == "job-free" and ki["source"] == "cognee" and ki["ticket_id"] == 2, ki
        assert abs(ki["similarity"] - 0.58) < 1e-6 and "Cognee" in msg


def test_cognee_far_hit_and_empty_dataset():
    far = lambda req: httpx.Response(200, json=[{"search_result": [  # noqa: E731
        {"text": "[ABP bug memory] job_id=job-free root_job_id=job-free ticket_url=-", "score": 0.8}]}])
    empty = lambda req: httpx.Response(404, json={"detail": "No searchable memory [NoDataError]"})  # noqa: E731
    with mock.patch.dict(os.environ, COGNEE), tempfile.TemporaryDirectory() as tmp:
        runs = seeded(tmp)
        for h in (far, empty):
            ki, msg = memory.lookup("new", "q", None, runs, client=httpx.Client(transport=httpx.MockTransport(h)))
            assert ki is None and "Cognee" in msg, msg


def test_cognee_add_then_cognify():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.url.path, req.headers.get("content-type", "").split(";")[0]))
        return httpx.Response(200, json={"status": "PipelineRunCompleted"})

    with mock.patch.dict(os.environ, COGNEE):
        memory.cognee_add({"j1": "record"}, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert calls == [("/api/v1/add", "multipart/form-data"), ("/api/v1/cognify", "application/json")], calls


def test_file_ticket_comments_on_known_ticket():
    reqs = []

    def handler(req: httpx.Request) -> httpx.Response:
        reqs.append((req.method, req.url.path, json.loads(req.content or b"{}")))
        return httpx.Response(200, json={"ticket": {"id": 2}})

    ki = {"matched_job_id": "job-free", "ticket_id": 2, "ticket_url": "https://acme.zendesk.com/agent/tickets/2",
          "count": 2, "explanation": "similar", "source": "fallback"}
    env = {**OFF, "ZENDESK_SUBDOMAIN": "acme", "ZENDESK_EMAIL": "e", "ZENDESK_TOKEN": "t"}
    with mock.patch.dict(os.environ, env), tempfile.TemporaryDirectory() as tmp:
        res = tickets.file_ticket(Path(tmp) / "job-new", "charged delivery", steps("Delivery fee charged", "fee"),
                                  outcome(), client=httpx.Client(transport=httpx.MockTransport(handler)),
                                  known_issue=ki)
    assert [(m, p) for m, p, _ in reqs] == [("PUT", "/api/v2/tickets/2.json")], reqs
    assert res.ticket_url == ki["ticket_url"]
    assert "known issue" in res.reply and "#2" in res.reply, res.reply


def test_file_ticket_without_zendesk_still_known_reply():
    ki = {"matched_job_id": "job-free", "ticket_id": 2, "count": 2, "explanation": "x"}
    with mock.patch.dict(os.environ, OFF), tempfile.TemporaryDirectory() as tmp:
        res = tickets.file_ticket(Path(tmp) / "job-new", "c", steps("Delivery fee charged", "fee"), outcome(),
                                  client=httpx.Client(transport=httpx.MockTransport(lambda r: 1 / 0)),
                                  known_issue=ki)
    assert res.ticket_url is None and "known issue" in res.reply


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    bad = 0
    for fn in fns:
        try:
            fn()
            print("PASS", fn.__name__)
        except Exception as exc:  # noqa: BLE001
            bad += 1
            print("FAIL", fn.__name__, type(exc).__name__, exc)
    print(f"\n{len(fns) - bad}/{len(fns)} passed")
    raise SystemExit(1 if bad else 0)
