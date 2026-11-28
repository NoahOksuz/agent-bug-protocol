"""pipeline/fixer.py: edit application, JSON extraction, code locating, model retry loop, and the
/reports/{id}/fix + /recheck endpoints' 409s. No network: the model is a fake client.

    uv run python tests/test_fixer.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from pipeline import fixer  # noqa: E402
from pipeline.models import Job, ReplayOutcome, ReproResult, ReproSteps, Step, TicketOutcome  # noqa: E402
import server  # noqa: E402

SRC = '''from fastapi import FastAPI

app = FastAPI()


class OrderTotalMismatch(Exception):
    pass


def fee(cart):
    return cart["frozen_fee"]


def basket_total(cart):
    return cart["sub"] + fee(cart)


@app.post("/checkout")
def checkout():
    cart = {"sub": 53.0, "frozen_fee": 4.99}
    if basket_total(cart) != 53.0:
        raise OrderTotalMismatch("basket total does not match repriced order")
    return {"ok": True}


@app.post("/cart/coupon")
def coupon():
    return {"ok": True}
'''


class FakeClient:
    """openai-like client returning canned replies in order."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, model, messages, **kw):
        self.calls.append(messages)
        text = self.replies.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class EditTests(unittest.TestCase):
    def test_apply_unique(self):
        out = fixer.apply_edits("a = 1\nb = 2\n", [{"old": "b = 2", "new": "b = 3"}])
        self.assertEqual(out, "a = 1\nb = 3\n")

    def test_apply_rejects_missing_and_duplicate(self):
        with self.assertRaisesRegex(fixer.FixError, "occurs 0 times"):
            fixer.apply_edits("x = 1\n", [{"old": "y = 1", "new": "y = 2"}])
        with self.assertRaisesRegex(fixer.FixError, "occurs 2 times"):
            fixer.apply_edits("x = 1\nx = 1\n", [{"old": "x = 1", "new": "x = 2"}])
        with self.assertRaises(fixer.FixError):
            fixer.apply_edits("x = 1\n", [{"old": "x = 1", "new": "x = 1"}])

    def test_parse_fix_json_variants(self):
        body = {"explanation": "why", "edits": [{"old": "a", "new": "b"}]}
        for text in (json.dumps(body), "```json\n" + json.dumps(body) + "\n```",
                     "Sure! Here it is:\n" + json.dumps(body) + "\nThanks", "<think>hm</think>" + json.dumps(body)):
            self.assertEqual(fixer.parse_fix(text)["edits"], [{"old": "a", "new": "b"}])
        with self.assertRaises(fixer.FixError):
            fixer.parse_fix("no json here")
        with self.assertRaises(fixer.FixError):
            fixer.parse_fix('{"explanation": "x", "edits": []}')

    def test_parse_fix_strips_line_numbers(self):
        text = json.dumps({"explanation": "", "edits": [{"old": "  12| def f():\n  13|     return 1",
                                                         "new": "  12| def f():\n  13|     return 2"}]})
        e = fixer.parse_fix(text)["edits"][0]
        self.assertEqual(e["old"], "def f():\n    return 1")


class LocateTests(unittest.TestCase):
    def test_locates_raiser_route_and_helpers(self):
        err = {"path": "/checkout", "error": "OrderTotalMismatch: basket total does not match repriced order",
               "traceback": 'File "/x/shop/app.py", line 22, in checkout\n    raise OrderTotalMismatch(..)'}
        code, names = fixer.locate_code(SRC, [err], [])
        self.assertIn("checkout", names)
        self.assertIn("basket_total", names)       # helper called by checkout
        self.assertIn("fee", names)                # helper of the helper
        self.assertRegex(code, r"\n\s+\d+\| def checkout\(\):")
        self.assertNotIn("def coupon", code)

    def test_no_500_uses_last_step_route(self):
        steps = [{"action": "click", "target": "Apply coupon button"}]
        code, names = fixer.locate_code(SRC, [], steps)
        self.assertEqual(names[0], "coupon")

    def test_line_cap(self):
        code, _ = fixer.locate_code(SRC, [{"path": "/checkout", "error": "OrderTotalMismatch: x"}], [], max_lines=5)
        self.assertLessEqual(len([ln for ln in code.splitlines() if "|" in ln]), 5)


class WriteFixTests(unittest.TestCase):
    BRIEF = {"complaint": "crash at checkout", "steps": [{"action": "click", "target": "Checkout button"}],
             "minimal": True, "observed": "500", "error_text": "Error ID: abc123",
             "server_error": {"method": "POST", "path": "/checkout", "status": 500,
                              "error": "OrderTotalMismatch: basket total does not match repriced order",
                              "error_id": "abc123", "traceback": None}}

    def test_retry_then_success(self):
        bad = json.dumps({"explanation": "x", "edits": [{"old": "not in file", "new": "y"}]})
        good = json.dumps({"explanation": "price live", "edits": [
            {"old": '    return cart["frozen_fee"]', "new": "    return 0.0"}]})
        client = FakeClient([bad, good])
        with tempfile.TemporaryDirectory() as d:
            patched, fix, attempts = fixer.write_fix(SRC, self.BRIEF, Path(d), client=client)
        self.assertEqual(attempts, 2)
        self.assertIn("return 0.0", patched)
        self.assertIn("occurs 0 times", client.calls[1][-1]["content"])   # error fed back

    def test_gives_up_and_rejects_broken_python(self):
        broken = json.dumps({"explanation": "x", "edits": [{"old": "def fee(cart):", "new": "def fee(cart)"}]})
        client = FakeClient([broken] * 3)
        with tempfile.TemporaryDirectory() as d, self.assertRaisesRegex(fixer.FixError, "3 attempts"):
            fixer.write_fix(SRC, self.BRIEF, Path(d), client=client)

    def test_propose_fix_refuses_unreproduced(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "job.json").write_text(json.dumps({"id": "j1", "complaint": "x", "created_at": 0,
                                                          "ticket": {"verdict": "not_a_bug", "severity": "low"}}))
            out = fixer.propose_fix(Path(d))
            self.assertEqual(out["status"], "failed")
            self.assertEqual(json.loads((Path(d) / "job.json").read_text())["fix"]["status"], "failed")


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        runs = Path(self.tmp.name)
        steps = ReproSteps(summary="s", steps=[Step(n=1, action="click", target="Checkout button")],
                           expected="e", actual="a")
        for jid, verdict in (("rep", "reproduced"), ("nab", "not_a_bug")):
            job = Job(id=jid, complaint="c", created_at=time.time(), stage="done", steps=steps,
                      replay=ReplayOutcome(result=ReproResult(reproduced=True, expected_behavior=verdict != "reproduced",
                                                              observed="o")),
                      ticket=TicketOutcome(verdict=verdict, severity="normal"))
            (runs / jid).mkdir()
            (runs / jid / "job.json").write_text(job.model_dump_json())
        self.client = TestClient(server.create_app(runs))

    def tearDown(self):
        self.tmp.cleanup()

    def test_fix_409_when_not_reproduced(self):
        self.assertEqual(self.client.post("/reports/nab/fix").status_code, 409)
        self.assertEqual(self.client.post("/reports/nab/recheck").status_code, 409)
        self.assertEqual(self.client.post("/reports/nope/fix").status_code, 404)

    def test_fix_202_then_409_while_running(self):
        import threading
        gate = threading.Event()

        def fake(job_dir, on_update=None, **kw):
            on_update({"status": "writing"})
            gate.wait(5)
            on_update({"status": "failed", "error": "test"})

        with mock.patch.object(fixer, "propose_fix", fake):
            self.assertEqual(self.client.post("/reports/rep/fix").status_code, 202)
            self.assertEqual(self.client.post("/reports/rep/fix").status_code, 409)
            gate.set()
        for _ in range(50):
            if (self.client.get("/reports/rep").json().get("fix") or {}).get("status") == "failed":
                break
            time.sleep(0.05)
        self.assertEqual(self.client.get("/reports/rep").json()["fix"]["status"], "failed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
