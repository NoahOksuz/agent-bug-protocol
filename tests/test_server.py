"""Server + runner: full job lifecycle with every stage module replaced by a fast fake.

    uv run python -m pytest tests/test_server.py     (if pytest is installed)
    uv run python tests/test_server.py               (plain script)

The real stage modules are never imported: fakes are injected into sys.modules, which is exactly
where pipeline.runner's lazy `importlib.import_module` looks first.
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

from fastapi.testclient import TestClient  # noqa: E402

from abp.pipeline.models import (  # noqa: E402
    Keyframe, MinimiseOutcome, ReplayOutcome, ReproResult, ReproSteps, ServerError, Step, TicketOutcome,
)
from abp import server  # noqa: E402

# 1x1 transparent PNG
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")

STEPS = ReproSteps(
    summary="Coupon then quantity -> negative total -> 500",
    steps=[Step(n=1, action="navigate", target="Shop", value="/"),
           Step(n=2, action="click", target="Help link"),
           Step(n=3, action="type", target="Coupon code field", value="SAVE50"),
           Step(n=4, action="click", target="Checkout button")],
    expected="checkout succeeds", actual="500", error_text="Error ID")


class Fakes:
    """Fake stage modules + call recording. `gate` lets a test hold the replay mid-flight."""

    def __init__(self, reproduced=True, expected_behavior=False):
        self.calls: dict[str, list] = {k: [] for k in ("keyframes", "steps", "replay", "minimise", "tickets")}
        self.reproduced, self.expected_behavior = reproduced, expected_behavior
        self.gate: threading.Event | None = None
        self.in_replay = threading.Event()

    def extract_keyframes(self, video_path: Path, job_dir: Path, max_frames: int = 15):
        self.calls["keyframes"].append(Path(video_path))
        assert Path(video_path).exists(), "video not saved before keyframes"
        (job_dir / "keyframes").mkdir(parents=True, exist_ok=True)
        out = []
        for i in (1, 2):
            (job_dir / "keyframes" / f"frame_{i:02d}.png").write_bytes(PNG)
            out.append(Keyframe(i=i, t=i * 1.5, path=f"keyframes/frame_{i:02d}.png", diff=0.3))
        return out

    def extract_steps(self, job_dir: Path, keyframes, complaint: str):
        self.calls["steps"].append((len(keyframes), complaint))
        (job_dir / "steps.json").write_text(STEPS.model_dump_json())
        return STEPS

    def replay(self, steps, complaint, job_dir=None, on_status=None, agent=None, shop_url=None):
        self.calls["replay"].append({"n_steps": len(steps.steps), "agent": agent, "shop_url": shop_url})
        for i, msg in enumerate(["Opening the shop", "Applying coupon SAVE50", "Clicking Checkout"]):
            on_status({"status": "running", "message": msg, "screenshot": None, "ts": time.time(),
                       "session_id": "sess-123"})
            if i == 0:
                self.in_replay.set()
                if self.gate:
                    assert self.gate.wait(5), "test never released the replay gate"
        on_status({"status": "running", "message": "Clicking Checkout", "screenshot": None,
                   "ts": time.time(), "session_id": "sess-123"})  # duplicate -> deduped in events
        return ReplayOutcome(
            result=ReproResult(reproduced=self.reproduced, expected_behavior=self.expected_behavior,
                               observed="Total £-30.00; checkout shows Error ID: abc12345",
                               error_text="Internal server error. Error ID: abc12345"),
            session_id="sess-123", agent=agent or "h/web-surfer-flash", status="completed",
            started_at=time.time(), duration_s=1.2,
            server_errors=[ServerError(ts=time.time(), method="POST", path="/checkout", status=500,
                                       error="ValueError: payment amount must be positive",
                                       error_id="abc12345", traceback="Traceback...\nValueError")])

    def minimise(self, steps, complaint, job_dir=None, on_progress=None, max_workers=None, baseline=None, **kw):
        self.calls["minimise"].append(len(steps.steps))
        n = len(steps.steps)
        for k, s in enumerate(steps.steps, 1):
            on_progress({"done": k, "total": n, "removed": s.n, "reproduced": s.n == 2})
        return MinimiseOutcome(original_count=n, necessary=[s for s in steps.steps if s.n != 2],
                               trials=[{"removed": s.n, "reproduced": s.n == 2} for s in steps.steps])

    def file_ticket(self, job_dir, complaint, steps, outcome, minimal=None, keyframes=None,
                    public_base_url=None):
        self.calls["tickets"].append({"minimal": minimal, "keyframes": len(keyframes or [])})
        (job_dir / "ticket.md").write_text("# Ticket\n")
        r = outcome.result
        verdict = "not_a_bug" if r.expected_behavior else ("reproduced" if r.reproduced else "not_reproduced")
        return TicketOutcome(verdict=verdict, severity="high" if verdict == "reproduced" else "low",
                             ticket_path=str(job_dir / "ticket.md"), reply="Thanks — we reproduced it.")

    def modules(self) -> dict[str, types.ModuleType]:
        mods = {}
        for name, attr in (("keyframes", "extract_keyframes"), ("steps", "extract_steps"),
                           ("replay", "replay"), ("minimise", "minimise"), ("tickets", "file_ticket")):
            m = types.ModuleType(f"abp.pipeline.{name}")
            setattr(m, attr, getattr(self, attr))
            mods[f"abp.pipeline.{name}"] = m
        return mods


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.runs = Path(self.tmp.name)
        self.fakes = Fakes()
        self.patch = mock.patch.dict(sys.modules, self.fakes.modules())
        self.patch.start()
        self.app = server.create_app(self.runs)
        self.client = TestClient(self.app)

    def tearDown(self):
        for t in list(self.app.state.store._threads.values()):
            t.join(5)
        self.patch.stop()
        self.tmp.cleanup()

    # ---- helpers -----------------------------------------------------------------------------
    def wait_terminal(self, job_id: str, timeout: float = 10) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            d = self.client.get(f"/reports/{job_id}").json()
            if d["stage"] in ("done", "error") and not d["meta"]["running"]:
                return d
            time.sleep(0.02)
        self.fail(f"job {job_id} did not finish: {d['stage']}")

    def post_video(self, **extra) -> str:
        r = self.client.post("/reports", data={"complaint": "Checkout broke after coupon", **extra},
                             files={"video": ("clip.webm", b"\x1aE\xdf\xa3fakevideo", "video/webm")})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["job_id"]

    # ---- tests -------------------------------------------------------------------------------
    def test_video_pipeline_end_to_end(self):
        self.fakes.gate = threading.Event()
        jid = self.post_video(agent="h/web-surfer-pro")
        self.assertTrue((self.runs / jid / "input.webm").exists())

        # hold the replay mid-flight and observe live status
        self.assertTrue(self.fakes.in_replay.wait(5))
        live = self.client.get(f"/reports/{jid}").json()
        self.assertEqual(live["stage"], "replay")
        self.assertEqual(live["replay_status"]["message"], "Opening the shop")
        self.assertEqual(live["replay_status"]["session_id"], "sess-123")
        self.assertEqual(len(live["keyframes"]), 2)
        self.assertEqual(len(live["steps"]["steps"]), 4)
        self.assertTrue(live["meta"]["running"])
        self.assertIn("start", live["meta"]["stage_times"]["replay"])
        self.fakes.gate.set()

        d = self.wait_terminal(jid)
        self.assertEqual(d["stage"], "done", d.get("error"))
        self.assertIsNone(d["error"])
        # payload shape
        for key in ("id", "complaint", "created_at", "stage", "keyframes", "steps", "replay_status",
                    "replay", "minimise", "ticket", "error", "events", "meta"):
            self.assertIn(key, d)
        self.assertEqual(d["keyframes"][0]["path"], "keyframes/frame_01.png")
        self.assertTrue(d["replay"]["result"]["reproduced"])
        self.assertEqual(d["replay"]["server_errors"][0]["error_id"], "abc12345")
        self.assertEqual(d["minimise"]["original_count"], 4)
        self.assertEqual([s["n"] for s in d["minimise"]["necessary"]], [1, 3, 4])
        self.assertEqual(d["ticket"]["verdict"], "reproduced")
        self.assertEqual(d["meta"]["minimise_progress"]["done"], 4)
        self.assertEqual(d["meta"]["source"], "video")

        # stage transitions in order, replay messages deduped
        stages = [e["stage"] for e in d["events"] if e["kind"] == "stage"]
        self.assertEqual(stages, ["queued", "keyframes", "steps", "replay", "tickets", "minimise", "done"])
        replay_msgs = [e["message"] for e in d["events"] if e["kind"] == "replay"]
        self.assertEqual(replay_msgs, ["Opening the shop", "Applying coupon SAVE50", "Clicking Checkout"])
        self.assertTrue(all(e["ts"] > 0 for e in d["events"]))
        self.assertEqual(self.fakes.calls["replay"][0]["agent"], "h/web-surfer-pro")
        # ticket is filed right after the verdict (no waiting for minimise); minimise is appended later
        self.assertIsNone(self.fakes.calls["tickets"][0]["minimal"])
        self.assertIsNotNone(d["minimise"])
        self.assertEqual(self.fakes.calls["tickets"][0]["keyframes"], 2)

        # artefacts are served
        self.assertEqual(self.client.get(f"/runs/{jid}/keyframes/frame_01.png").content, PNG)
        md = self.client.get(f"/runs/{jid}/ticket.md")
        self.assertEqual(md.status_code, 200)
        self.assertTrue(md.headers["content-type"].startswith("text/plain"))

        # persisted to job.json (valid Job doc + extras)
        saved = json.loads((self.runs / jid / "job.json").read_text())
        self.assertEqual(saved["stage"], "done")
        self.assertIn("events", saved)

        # list
        rows = self.client.get("/reports").json()
        self.assertEqual(rows[0]["id"], jid)
        self.assertEqual(rows[0]["verdict"], "reproduced")
        self.assertEqual(set(rows[0]) >= {"id", "complaint", "stage", "created_at", "verdict"}, True)

    def test_steps_json_path_skips_vision(self):
        r = self.client.post("/reports", data={"complaint": "coupon bug", "steps_json": STEPS.model_dump_json(),
                                               "minimise": "false"})
        self.assertEqual(r.status_code, 200, r.text)
        d = self.wait_terminal(r.json()["job_id"])
        self.assertEqual(d["stage"], "done", d.get("error"))
        self.assertEqual(self.fakes.calls["keyframes"], [])
        self.assertEqual(self.fakes.calls["steps"], [])
        self.assertEqual(self.fakes.calls["minimise"], [])  # minimise=false
        self.assertEqual(d["meta"]["stage_times"]["keyframes"], {"skipped": "steps were provided"})
        self.assertEqual(d["meta"]["stage_times"]["minimise"], {"skipped": "disabled for this report"})
        self.assertEqual(d["meta"]["source"], "steps_json")
        self.assertIsNone(d["minimise"])
        self.assertEqual(d["ticket"]["verdict"], "reproduced")

    def test_not_a_bug_skips_minimise(self):
        self.fakes.reproduced, self.fakes.expected_behavior = False, True
        r = self.client.post("/reports", data={"complaint": "SAVE5O rejected", "steps_json": STEPS.model_dump_json()})
        d = self.wait_terminal(r.json()["job_id"])
        self.assertEqual(d["stage"], "done")
        self.assertEqual(self.fakes.calls["minimise"], [])
        self.assertEqual(d["ticket"]["verdict"], "not_a_bug")
        self.assertEqual(self.client.get("/reports").json()[0]["verdict"], "not_a_bug")

    def test_edit_steps_and_rerun(self):
        r = self.client.post("/reports", data={"complaint": "c", "steps_json": STEPS.model_dump_json()})
        jid = r.json()["job_id"]
        self.wait_terminal(jid)
        edited = STEPS.model_copy(update={"steps": STEPS.steps[:2]}).model_dump()
        put = self.client.put(f"/reports/{jid}/steps", json=edited)
        self.assertEqual(put.status_code, 200, put.text)
        self.assertEqual(len(put.json()["steps"]["steps"]), 2)
        self.assertEqual(self.client.put(f"/reports/{jid}/steps", json={"nope": 1}).status_code, 422)

        rr = self.client.post(f"/reports/{jid}/rerun")
        self.assertEqual(rr.status_code, 200, rr.text)
        d = self.wait_terminal(jid)
        self.assertEqual(d["stage"], "done", d.get("error"))
        self.assertEqual(self.fakes.calls["replay"][-1]["n_steps"], 2)
        self.assertEqual(len(self.fakes.calls["replay"]), 2)
        self.assertEqual(d["meta"]["runs"], 2)
        self.assertEqual(d["minimise"]["original_count"], 2)

    def test_running_job_rejects_edit(self):
        self.fakes.gate = threading.Event()
        r = self.client.post("/reports", data={"complaint": "c", "steps_json": STEPS.model_dump_json()})
        jid = r.json()["job_id"]
        self.assertTrue(self.fakes.in_replay.wait(5))
        self.assertEqual(self.client.post(f"/reports/{jid}/rerun").status_code, 409)
        self.assertEqual(self.client.put(f"/reports/{jid}/steps", json=STEPS.model_dump()).status_code, 409)
        self.fakes.gate.set()
        self.wait_terminal(jid)

    def test_broken_stage_module_errors_cleanly(self):
        with mock.patch.dict(sys.modules, {"abp.pipeline.replay": None}):  # import -> ImportError
            r = self.client.post("/reports", data={"complaint": "c", "steps_json": STEPS.model_dump_json()})
            d = self.wait_terminal(r.json()["job_id"])
        self.assertEqual(d["stage"], "error")
        self.assertIn("abp.pipeline.replay", d["error"])
        self.assertEqual(d["meta"]["failed_stage"], "replay")
        err = [e for e in d["events"] if e["kind"] == "error"][-1]
        self.assertIn("Traceback", err["traceback"])

    def test_minimise_failure_is_not_fatal(self):
        def boom(*a, **k):
            raise RuntimeError("minimiser exploded")
        with mock.patch.dict(sys.modules, {"abp.pipeline.minimise": types.SimpleNamespace(minimise=boom)}):
            r = self.client.post("/reports", data={"complaint": "c", "steps_json": STEPS.model_dump_json()})
            d = self.wait_terminal(r.json()["job_id"])
        self.assertEqual(d["stage"], "done")
        self.assertIsNone(d["minimise"])
        self.assertTrue(d["meta"]["stage_times"]["minimise"]["error"])
        self.assertTrue(any(e["kind"] == "warning" for e in d["events"]))

    def test_rerun_after_vision_failure_with_hand_written_steps(self):
        def broken_steps(*a, **k):
            raise RuntimeError("VLM_API_KEY not set")
        with mock.patch.dict(sys.modules, {"abp.pipeline.steps": types.SimpleNamespace(extract_steps=broken_steps)}):
            jid = self.post_video()
            d = self.wait_terminal(jid)
        self.assertEqual((d["stage"], d["meta"]["failed_stage"]), ("error", "steps"))
        self.assertEqual(self.client.post(f"/reports/{jid}/rerun").status_code, 400)  # no steps yet
        self.assertEqual(self.client.put(f"/reports/{jid}/steps", json=STEPS.model_dump()).status_code, 200)
        self.assertEqual(self.client.post(f"/reports/{jid}/rerun").status_code, 200)
        d = self.wait_terminal(jid)
        self.assertEqual(d["stage"], "done", d.get("error"))
        self.assertEqual(len(d["keyframes"]), 2)  # kept from the first run
        self.assertEqual(d["meta"]["stage_times"]["steps"], {"skipped": "steps were edited by hand"})
        self.assertIn("end", d["meta"]["stage_times"]["keyframes"])

    def test_validation(self):
        self.assertEqual(self.client.post("/reports", data={"complaint": "  "}).status_code, 400)  # nothing at all
        self.assertEqual(self.client.get("/report").status_code, 200)  # customer page
        self.assertEqual(self.client.post("/reports", data={"complaint": "x", "steps_json": "{bad"}).status_code, 422)
        self.assertEqual(self.client.get("/reports/nope").status_code, 404)
        self.assertEqual(self.client.post("/reports/nope/rerun").status_code, 404)

    def test_restart_reloads_jobs_and_marks_interrupted(self):
        r = self.client.post("/reports", data={"complaint": "c", "steps_json": STEPS.model_dump_json()})
        done_id = r.json()["job_id"]
        self.wait_terminal(done_id)
        # fake a job that was mid-replay when the server died
        stuck = self.runs / "stuck-job"
        stuck.mkdir()
        (stuck / "job.json").write_text(json.dumps({"id": "stuck-job", "complaint": "x", "created_at": 1.0,
                                                    "stage": "replay", "events": [], "meta": {}}))
        client2 = TestClient(server.create_app(self.runs))
        d = client2.get(f"/reports/{done_id}").json()
        self.assertEqual(d["stage"], "done")
        self.assertEqual(d["ticket"]["verdict"], "reproduced")
        s = client2.get("/reports/stuck-job").json()
        self.assertEqual(s["stage"], "error")
        self.assertIn("Interrupted", s["error"])
        self.assertEqual({row["id"] for row in client2.get("/reports").json()}, {done_id, "stuck-job"})

    def test_config_and_index(self):
        with mock.patch.dict("os.environ", {"HAI_API_KEY": "hk-x", "ZENDESK_SUBDOMAIN": "acme",
                                            "ZENDESK_EMAIL": "", "ZENDESK_OAUTH_TOKEN": "",
                                            "ZENDESK_CLIENT_ID": "", "ZENDESK_CLIENT_SECRET": "",
                                            "REPLAY_MOCK": "1"}):
            c = self.client.get("/config").json()
        self.assertTrue(c["hai"])
        self.assertFalse(c["zendesk"])
        self.assertTrue(c["mock"])
        self.assertIn("shop_url", c)
        self.assertTrue(all(isinstance(c[k], bool) for k in ("hai", "vlm", "zendesk", "incidentio", "elevenlabs", "mock", "public_base_url")))
        idx = self.client.get("/")
        self.assertEqual(idx.status_code, 200)
        self.assertIn("Agent Bug Protocol", idx.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
