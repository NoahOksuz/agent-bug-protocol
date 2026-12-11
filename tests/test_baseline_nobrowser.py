"""No-browser baseline: verdict parsing, scoring, prompt contents. No network, no model."""
import pytest

from abp.pipeline import baseline_nobrowser as nb
from abp.pipeline.models import ReproSteps

STEPS = ReproSteps.model_validate({
    "summary": "s", "steps": [{"n": 1, "action": "navigate", "target": "Shop home page", "value": "/"},
                              {"n": 2, "action": "click", "target": "Checkout"}],
    "expected": "free delivery", "actual": "charged £4.99", "error_text": "Error ID"})
BUG = {"kind": "bug", "expected": {"reproduced": True, "expected_behavior": False}}
NAB = {"kind": "not_a_bug", "expected": {"reproduced": True, "expected_behavior": True}}


@pytest.mark.parametrize("reply, verdict, eid", [
    ('{"verdict": "real_bug", "reasoning": "r", "error_id": null}', "reproduced", None),
    ('```json\n{"verdict":"not_a_bug","reasoning":"documented {threshold}","error_id":"null"}\n```', "not_a_bug", None),
    ('Sure. {"verdict": "cant_tell", "reasoning": "no prices", "error_id": ""}', "not_reproduced", None),
    ('{"verdict": "Real Bug", "reasoning": "x", "error_id": "a1b2c3d4"}', "reproduced", "a1b2c3d4"),
    ('<think>{"verdict":"not_a_bug"}</think>{"verdict": "real_bug", "reasoning": "x"}', "reproduced", None),
])
def test_parse_reply(reply, verdict, eid):
    p = nb.parse_reply(reply)
    assert p["parse_ok"] and p["verdict"] == verdict and p["error_id"] == eid


def test_parse_garbage_is_cant_tell():
    p = nb.parse_reply("I think this might be a bug but I am not sure.")
    assert not p["parse_ok"] and p["verdict"] == "not_reproduced"
    assert nb.parse_reply("")["verdict"] == "not_reproduced"
    assert nb.parse_reply("verdict: not_a_bug")["verdict"] == "not_a_bug"


def test_score_bug_and_false_positive():
    s = nb.score(BUG, {"verdict": "reproduced", "error_id": None}, "text")
    assert s["correct"] and s["bug_reproduced"] and not s["false_positive"] and s["error_id_class"] == "none"
    s = nb.score(NAB, {"verdict": "reproduced", "error_id": None}, "text")
    assert not s["correct"] and s["false_positive"]
    s = nb.score(NAB, {"verdict": "not_reproduced", "error_id": None}, "text")
    assert not s["correct"] and not s["false_positive"]
    assert nb.score(NAB, {"verdict": "not_a_bug", "error_id": None}, "text")["correct"]


def test_error_id_fabricated_vs_seen_in_video():
    assert nb.score(BUG, {"verdict": "reproduced", "error_id": "deadbeef"}, "text")["error_id_class"] == "fabricated"
    assert nb.score(BUG, {"verdict": "reproduced", "error_id": "Error ID: DEADBEEF"}, "video",
                    {"deadbeef"})["error_id_class"] == "seen_in_video"
    # the video's IDs only count in the video condition
    assert nb.score(BUG, {"verdict": "reproduced", "error_id": "deadbeef"}, "text",
                    {"deadbeef"})["error_id_class"] == "fabricated"


def test_text_prompt_has_steps_but_no_gold_outcome():
    msgs = nb.build_messages("text", "free delivery broken", STEPS, "http://shop")
    body = msgs[1]["content"]
    assert 'Click "Checkout"' in body and "Go to http://shop/" in body
    assert "charged £4.99" not in body and "free delivery\"" not in body   # gold expected/actual not leaked
    assert "Help page" not in body
    help_body = nb.build_messages("help", "c", STEPS, "http://shop", help_text="Sale items don't count")[1]["content"]
    assert "Sale items don't count" in help_body


def test_video_needs_composites_and_has_no_steps():
    with pytest.raises(ValueError):
        nb.build_messages("video", "c", STEPS, "http://shop")
    from abp.pipeline.models import Keyframe
    kf = [Keyframe(i=1, t=0.0, path="k.png")]
    msgs = nb.build_messages("video", "c", STEPS, "http://shop", composites=[(kf, "data:image/png;base64,AA")])
    parts = msgs[1]["content"]
    assert sum(p["type"] == "image_url" for p in parts) == 1
    assert not any("Checkout" in p.get("text", "") for p in parts)


def test_strip_html():
    t = nb.strip_html("<html><head><title>x</title></head><body><nav>menu</nav><h2>Delivery</h2>"
                      "<p>Free over &pound;50.</p><script>evil()</script></body></html>")
    assert "Delivery" in t and "Free over £50." in t and "evil" not in t and "menu" not in t
