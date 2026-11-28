"""Voice hotline: LLM turns, transcript -> steps, ElevenLabs STT/TTS and the /hotline/* endpoints.
All network calls are mocked (fake OpenAI client, httpx.MockTransport, patched run_job).

    uv run python tests/test_hotline.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from pipeline import hotline  # noqa: E402

STEPS = {"summary": "Standard delivery then beans -> still charged, checkout 500", "start_path": "/",
         "steps": [{"n": 1, "action": "click", "target": "Add Smart Kettle to cart button"},
                   {"n": 2, "action": "press", "target": "Choose Standard delivery (£4.99) button"},
                   {"n": 3, "action": "click", "target": "Add Coffee Beans 1kg to cart button"},
                   {"n": 4, "action": "click", "target": "Checkout button", "frame": 7}],
         "expected": "free delivery", "actual": "charged £4.99, checkout crashed", "error_text": None}
CALL = [{"role": "ava", "text": hotline.GREETING},
        {"role": "caller", "text": "I picked standard delivery, then added the coffee beans it suggested, it said "
                                   "free delivery unlocked but still charged me 4.99 and checkout crashed."}]


class FakeLLM:
    """Minimal OpenAI-client stand-in: returns queued replies, records messages."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, model, messages, **opts):
        self.calls.append(messages)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=r))])


class HistoryTests(unittest.TestCase):
    def test_normalise(self):
        h = hotline.normalise_history(json.dumps([{"role": "assistant", "text": "hi"}, {"role": "user", "text": " x "},
                                                  {"role": "bogus", "text": "y"}, "junk", {"role": "caller"}]))
        self.assertEqual(h, [{"role": "ava", "text": "hi"}, {"role": "caller", "text": "x"}])
        self.assertEqual(hotline.normalise_history("not json"), [])
        self.assertIn("Caller: x", hotline.transcript_text(h))


class AvaTests(unittest.TestCase):
    def test_greeting_and_followup(self):
        self.assertEqual(hotline.ava_reply([])["say"], hotline.GREETING)
        llm = FakeLLM('{"say": "What was in your basket before you chose Standard delivery?", "done": false}')
        r = hotline.ava_reply(CALL, client=llm)
        self.assertFalse(r["done"])
        self.assertIn("basket", r["say"])
        sent = llm.calls[0]
        self.assertEqual(sent[0]["role"], "system")
        self.assertEqual([m["role"] for m in sent[1:3]], ["assistant", "user"])

    def test_done_line_mentions_reproduction(self):
        r = hotline.ava_reply(CALL, client=FakeLLM('{"say": "Thanks so much.", "done": true}'))
        self.assertTrue(r["done"])
        self.assertIn("reproduce", r["say"])

    def test_max_turns_forces_close_without_llm(self):
        h = CALL + [{"role": "ava", "text": "q"}, {"role": "caller", "text": "a"},
                    {"role": "ava", "text": "q"}, {"role": "caller", "text": "b"}]
        r = hotline.ava_reply(h, client=FakeLLM())  # no replies queued: must not call the LLM
        self.assertTrue(r["done"])
        self.assertEqual(r["say"], hotline.CLOSING)

    def test_llm_failure_falls_back(self):
        r = hotline.ava_reply(CALL, client=FakeLLM(RuntimeError("boom")))
        self.assertEqual(r["say"], hotline.FALLBACK_QUESTIONS[0])
        self.assertFalse(r["done"])


class ExtractTests(unittest.TestCase):
    def test_extract(self):
        llm = FakeLLM("```json\n" + json.dumps({"complaint": "Charged 4.99 and checkout crashed.", "steps": STEPS})
                      + "\n```")
        complaint, steps, _ = hotline.extract_report(CALL, client=llm)
        self.assertEqual(complaint, "Charged 4.99 and checkout crashed.")
        self.assertEqual([s.action for s in steps.steps], ["click"] * 4)  # "press" alias normalised
        self.assertTrue(all(s.frame is None for s in steps.steps))
        self.assertIn("Caller: I picked standard delivery", llm.calls[0][1]["content"])
        self.assertIn("Choose Standard delivery (£4.99) button", llm.calls[0][0]["content"])  # real labels

    def test_repair_round_trip_and_complaint_fallback(self):
        llm = FakeLLM("sorry, no json", json.dumps({"steps": STEPS}))
        complaint, steps, _ = hotline.extract_report(CALL, client=llm)
        self.assertEqual(len(llm.calls), 2)
        self.assertTrue(complaint.startswith("I picked standard delivery"))
        self.assertEqual(len(steps.steps), 4)


class ElevenLabsTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"ELEVENLABS_API_KEY": "k", "ELEVENLABS_VOICE_ID": "",
                                                "ELEVENLABS_STT_MODEL": "", "ELEVENLABS_HOTLINE_MODEL_ID": ""})
        self.env.start()
        self.seen: list[httpx.Request] = []

    def tearDown(self):
        self.env.stop()

    def client(self, handler):
        def h(req):
            self.seen.append(req)
            return handler(req)
        return httpx.Client(transport=httpx.MockTransport(h))

    def test_stt(self):
        c = self.client(lambda r: httpx.Response(200, json={"text": "hello (background noise) there"}))
        self.assertEqual(hotline.stt(b"abc", "t.webm", "audio/webm", client=c), "hello there")
        req = self.seen[0]
        self.assertEqual(str(req.url), "https://api.elevenlabs.io/v1/speech-to-text")
        self.assertEqual(req.headers["xi-api-key"], "k")
        body = req.read()
        self.assertIn(b'name="model_id"', body)
        self.assertIn(b"scribe_v2", body)
        self.assertIn(b'name="file"; filename="t.webm"', body)

    def test_stt_error(self):
        c = self.client(lambda r: httpx.Response(401, text="bad key"))
        with self.assertRaises(RuntimeError):
            hotline.stt(b"abc", client=c)

    def test_tts(self):
        c = self.client(lambda r: httpx.Response(200, content=b"ID3mp3"))
        url = hotline.tts_data_url("Hello", client=c)
        self.assertTrue(url.startswith("data:audio/mpeg;base64,"))
        req = self.seen[0]
        self.assertIn(f"/v1/text-to-speech/{hotline.DEFAULT_VOICE_ID}", str(req.url))
        self.assertEqual(json.loads(req.read())["model_id"], "eleven_v4_turbo")

    def test_no_key(self):
        with mock.patch.dict(os.environ, {"ELEVENLABS_API_KEY": ""}):
            self.assertIsNone(hotline.tts("hi"))
            with self.assertRaises(RuntimeError):
                hotline.stt(b"x")

    def test_agent_body(self):
        body = hotline.agent_create_body()
        tool = body["conversation_config"]["agent"]["prompt"]["tools"][0]
        self.assertEqual((tool["type"], tool["name"]), ("client", hotline.SUBMIT_TOOL))
        self.assertEqual(body["conversation_config"]["agent"]["first_message"], hotline.GREETING)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "VLM_API_KEY": "x", "VLM_MODEL": "m",
                                                "ELEVENLABS_AGENT_ID": ""})
        self.env.start()
        import server
        self.started = []
        self.run = mock.patch("pipeline.runner.run_job", lambda *a: self.started.append(a))
        self.run.start()
        self.app = server.create_app(Path(self.tmp.name))
        self.c = TestClient(self.app)

    def tearDown(self):
        self.run.stop()
        self.env.stop()
        self.tmp.cleanup()

    def test_page_and_config_without_key(self):
        self.assertEqual(self.c.get("/hotline").status_code, 200)
        self.assertIn("ELEVENLABS_API_KEY", self.c.get("/hotline").text)
        cfg = self.c.get("/hotline/config").json()
        self.assertEqual((cfg["voice"], cfg["llm"], cfg["agent_id"]), (False, True, None))
        start = self.c.post("/hotline/start").json()
        self.assertEqual((start["say"], start["audio"]), (hotline.GREETING, None))

    def test_typed_turn(self):
        llm = FakeLLM('{"say": "What was in your basket first?", "done": false}')
        with mock.patch.object(hotline, "_client", lambda: llm):
            r = self.c.post("/hotline/turn", data={"history": json.dumps(CALL[:1]), "text": CALL[1]["text"]}).json()
        self.assertEqual(r["heard"], CALL[1]["text"])
        self.assertEqual(r["say"], "What was in your basket first?")
        self.assertIsNone(r["audio"])
        self.assertEqual([h["role"] for h in r["history"]], ["ava", "caller", "ava"])

    def test_audio_turn_without_key_reports_stt_error(self):
        r = self.c.post("/hotline/turn", data={"history": "[]"},
                        files={"audio": ("t.webm", b"x" * 2000, "audio/webm")}).json()
        self.assertEqual(r["heard"], "")
        self.assertIn("ELEVENLABS_API_KEY", r["stt_error"])

    def test_end_creates_hotline_report(self):
        llm = FakeLLM(json.dumps({"complaint": "Charged 4.99 and checkout crashed.", "steps": STEPS}))
        with mock.patch.object(hotline, "_client", lambda: llm):
            r = self.c.post("/hotline/end", data={"history": json.dumps(CALL)})
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertEqual(j["url"], f"/#{j['job_id']}")
        self.assertEqual(len(self.started), 1)
        job_id, video, steps = self.started[0][:3]
        self.assertEqual((job_id, video, len(steps.steps)), (j["job_id"], None, 4))
        snap = self.c.get(f"/reports/{j['job_id']}").json()
        self.assertEqual(snap["complaint"], "Charged 4.99 and checkout crashed.")
        self.assertEqual(snap["meta"]["source"], "hotline")
        self.assertEqual(snap["meta"]["transcript"], "transcript.json")
        t = json.loads((Path(self.tmp.name) / j["job_id"] / "transcript.json").read_text())
        self.assertEqual(t["turns"], CALL)
        self.assertEqual(self.c.get(f"/runs/{j['job_id']}/transcript.json").json()["turns"], CALL)
        self.assertEqual(self.c.get("/reports").json()[0]["source"], "hotline")

    def test_end_needs_caller_words(self):
        self.assertEqual(self.c.post("/hotline/end", data={"history": json.dumps(CALL[:1])}).status_code, 400)

    def test_end_reports_llm_failure(self):
        with mock.patch.object(hotline, "_client", lambda: FakeLLM("nope", "still nope")):
            r = self.c.post("/hotline/end", data={"history": json.dumps(CALL)})
        self.assertEqual(r.status_code, 502)
        self.assertEqual(self.started, [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
