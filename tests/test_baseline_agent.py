"""Baseline agent: action parsing, coordinate mapping, prompt fairness. No browser, no model."""
import pytest

from abp.pipeline import baseline_agent as ba
from abp.pipeline.models import ReproSteps


# ---- parse_action -------------------------------------------------------------------------
@pytest.mark.parametrize("reply, expected", [
    ('{"action":"click","x":120,"y":340}', {"action": "click", "x": 120.0, "y": 340.0}),
    ('\n\n{"action": "type", "text": "SAVE5O"}', {"action": "type", "text": "SAVE5O"}),
    ('```json\n{"action":"press","key":"Enter"}\n```', {"action": "press", "key": "Enter"}),
    ('I will scroll down now. {"action": "scroll", "dy": 600} then look again.',
     {"action": "scroll", "dy": 600.0}),
    ('{"action":"goto","path":"/cart"}', {"action": "goto", "path": "/cart"}),
    # Qwen-style variants
    ('{"action":"left_click","coordinate":[412, 88]}', {"action": "click", "x": 412.0, "y": 88.0}),
    ('{"action":"click","x":"512","y":"300"}', {"action": "click", "x": 512.0, "y": 300.0}),
    ('{"action":"click","bbox":[100,200,300,240]}', {"action": "click", "x": 200.0, "y": 220.0}),
    ('{"action":"navigate","url":"/help"}', {"action": "goto", "path": "/help"}),
    ('{"type":"click","x":1,"y":2}', {"action": "click", "x": 1.0, "y": 2.0}),
    ('<think>{"action":"goto","path":"/x"}</think>{"action":"press","key":"Tab"}',
     {"action": "press", "key": "Tab"}),
])
def test_parse_action_variants(reply, expected):
    assert ba.parse_action(reply) == expected


def test_parse_done_with_braces_in_strings():
    reply = ('Final answer:\n```json\n{"action": "done", "reproduced": true, "expected_behavior": false, '
             '"observed": "Total shows -£30.00 {weird}", "error_text": "Internal server error. Error ID: 3fa9c1d2"}\n```')
    a = ba.parse_action(reply)
    assert a["action"] == "done" and a["reproduced"] is True and a["expected_behavior"] is False
    assert a["observed"] == "Total shows -£30.00 {weird}"
    assert a["error_text"] == "Internal server error. Error ID: 3fa9c1d2"


def test_parse_done_string_bools_and_null_error():
    a = ba.parse_action('{"action":"done","reproduced":"yes","expected_behavior":"false","observed":"ok","error_text":null}')
    assert (a["reproduced"], a["expected_behavior"], a["error_text"]) == (True, False, None)
    assert "_missing_reproduced" not in a


def test_parse_done_missing_reproduced_is_flagged():
    a = ba.parse_action('{"action":"done","observed":"hmm"}')
    assert a["reproduced"] is False and a["_missing_reproduced"] is True


@pytest.mark.parametrize("reply", [None, "", "I clicked the button.", '{"action":"fly"}',
                                   '{"action":"click","x":5}', '{"action": "click", "x": 1,'])
def test_parse_action_rejects_garbage(reply):
    assert ba.parse_action(reply) is None


def test_first_valid_object_wins():
    assert ba.parse_action('{"thought":"click cart"} {"action":"goto","path":"/cart"}') == \
        {"action": "goto", "path": "/cart"}


# ---- to_viewport --------------------------------------------------------------------------
def test_pixels_identity_when_image_is_viewport():
    assert ba.to_viewport(640, 400, "pixels") == (640, 400)


def test_pixels_scaled_from_smaller_image():
    # model saw a 640x400 downscale; (320, 200) is the centre of the 1280x800 viewport
    assert ba.to_viewport(320, 200, "pixels", img_w=640, img_h=400) == (640, 400)


def test_norm1000():
    assert ba.to_viewport(500, 500, "norm1000") == (640, 400)
    assert ba.to_viewport(341, 32, "norm1000") == (436, 26)   # the Help link, as holo4-27b answered


def test_fractions_accepted_in_any_mode():
    assert ba.to_viewport(0.5, 0.25, "pixels") == (640, 200)
    assert ba.to_viewport(0.5, 0.25, "norm1000") == (640, 200)


def test_clamped_on_screen():
    assert ba.to_viewport(1200, -5, "norm1000") == (1279, 0)
    assert ba.to_viewport(5000, 5000, "pixels") == (1279, 799)


# ---- config / prompt ----------------------------------------------------------------------
def test_config_coords_validation(monkeypatch):
    monkeypatch.setenv("BASELINE_COORDS", "norm1000")
    monkeypatch.setenv("BASELINE_MAX_STEPS", "")
    cfg = ba.config("m")
    assert cfg["coords"] == "norm1000" and cfg["max_steps"] == 25 and cfg["model"] == "m"
    monkeypatch.setenv("BASELINE_COORDS", "relative")
    with pytest.raises(ValueError):
        ba.config("m")


def _steps():
    return ReproSteps.model_validate({
        "summary": "coupon rejected", "start_path": "/", "expected": "50% off", "actual": "not recognised",
        "steps": [{"n": 1, "action": "click", "target": "Add Ceramic Mug to cart"},
                  {"n": 2, "action": "type", "target": "Coupon code", "value": "SAVE5O"},
                  {"n": 3, "action": "click", "target": "Apply coupon"}]})


def test_task_prompt_is_plain():
    t = ba.build_task(_steps(), "SAVE50 doesn't work", "http://localhost:8005", "norm1000")
    assert "SAVE50 doesn't work" in t and "SAVE5O" in t and "0-1000 grid" in t
    assert '"action": "done"' in t
    for pipeline_extra in ("fetch_server_logs", "Help page documents", "EXACTLY", "badges"):
        assert pipeline_extra not in t


# ---- run loop with a mocked model and a fake browser -------------------------------------------
class _FakeMouse:
    def __init__(self, log): self.log = log
    def click(self, x, y): self.log.append(("click", x, y))
    def move(self, x, y): pass
    def wheel(self, dx, dy): self.log.append(("wheel", dy))


class _FakeKeyboard:
    def __init__(self, log): self.log = log
    def type(self, text, delay=0): self.log.append(("type", text))
    def press(self, key): self.log.append(("press", key))


class _FakePage:
    def __init__(self, log):
        self.log, self.url = log, ""
        self.mouse, self.keyboard = _FakeMouse(log), _FakeKeyboard(log)
    def goto(self, url, **kw): self.url = url; self.log.append(("goto", url))
    def screenshot(self, **kw): return b"\xff\xd8fakejpeg"
    def wait_for_load_state(self, *a, **kw): pass
    def wait_for_timeout(self, ms): pass


class _FakePW:
    def __init__(self, log): self.log = log
    def __enter__(self):
        page = _FakePage(self.log)
        ctx = type("Ctx", (), {"new_page": lambda s: page})()
        browser = type("B", (), {"new_context": lambda s, **kw: ctx, "close": lambda s: None})()
        self.chromium = type("C", (), {"launch": lambda s, **kw: browser})()
        return self
    def __exit__(self, *a): return False


def test_run_loop_mocked(monkeypatch, tmp_path):
    import playwright.sync_api as psa
    log: list = []
    monkeypatch.setattr(psa, "sync_playwright", lambda: _FakePW(log))
    monkeypatch.setattr(ba, "fetch_server_errors", lambda *a, **kw: [])
    monkeypatch.setenv("BASELINE_COORDS", "norm1000")
    replies = iter([
        "Let me add the mug: {\"action\":\"click\",\"x\":500,\"y\":250}",
        "sorry, thinking...",                                      # unparseable -> one retry
        '```json\n{"action":"type","text":"SAVE5O"}\n```',
        '{"action":"press","key":"enter"}',
        '{"action":"done","reproduced":true,"expected_behavior":true,"observed":"Coupon not recognised",'
        '"error_text":null}',
    ])
    seen: list[list[dict]] = []

    def chat(messages):
        seen.append(messages)
        return next(replies)

    o = ba.run(_steps(), "SAVE50 doesn't work", job_dir=tmp_path, shop_url="http://localhost:8005",
               run_tag="t1", model="mock-vl", chat=chat)
    assert o.status == "completed" and o.agent == "baseline:mock-vl"
    assert o.result.reproduced and o.result.expected_behavior
    assert log[0] == ("goto", "http://localhost:8005/?run=t1")
    assert ("click", 640, 200) in log and ("type", "SAVE5O") in log and ("press", "Enter") in log
    # exactly one image per request
    for msgs in seen:
        imgs = [p for m in msgs if isinstance(m["content"], list) for p in m["content"] if p["type"] == "image_url"]
        assert len(imgs) == 1
    assert (tmp_path / "actions.jsonl").exists() and (tmp_path / "screens" / "001.jpg").exists()
    assert len(o.screenshots) == 4


def test_run_out_of_steps_is_not_completed(monkeypatch, tmp_path):
    import playwright.sync_api as psa
    monkeypatch.setattr(psa, "sync_playwright", lambda: _FakePW([]))
    monkeypatch.setattr(ba, "fetch_server_errors", lambda *a, **kw: [])
    monkeypatch.setenv("BASELINE_MAX_STEPS", "3")
    o = ba.run(_steps(), "x", job_dir=tmp_path, shop_url="http://s", run_tag="t2", model="m",
               chat=lambda m: '{"action":"scroll","dy":300}')
    assert o.status == "timed_out" and not o.result.reproduced
