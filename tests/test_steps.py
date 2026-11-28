"""steps.py without a real VLM: JSON extraction, provider fallback and repair path via a fake client.

    uv run python tests/test_steps.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import cv2
import httpx
import numpy as np
import openai

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.models import Keyframe, ReproSteps  # noqa: E402
from pipeline.steps import extract_json, extract_steps  # noqa: E402

GOOD = {
    "summary": "Mistyped coupon rejected",
    "steps": [
        {"action": "Click", "target": "Add Pro Blender to cart button", "frame": 1},
        {"n": 7, "action": "type", "target": "Coupon code field", "value": "SAVE5O", "frame": 2},
        {"n": 9, "action": "press", "target": "Apply coupon button", "frame": 99},
        {"n": 3, "action": "type", "target": "Quantity field for Pro Blender", "value": 1},
    ],
    "expected": "50% off", "actual": "Coupon not recognised", "error_text": None,
}


class FakeClient:
    """Returns canned replies in order; optionally rejects response_format first."""

    def __init__(self, replies: list[str], reject_json_mode: bool = False):
        self.replies, self.reject, self.calls = list(replies), reject_json_mode, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        if self.reject and "response_format" in kw:
            resp = httpx.Response(400, request=httpx.Request("POST", "http://fake/v1/chat/completions"))
            raise openai.BadRequestError("response_format json_object not supported", response=resp, body=None)
        msg = SimpleNamespace(content=self.replies.pop(0))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def _job(tmp: Path) -> list[Keyframe]:
    (tmp / "keyframes").mkdir()
    kfs = []
    for i in (1, 2):
        cv2.imwrite(str(tmp / f"keyframes/frame_{i:02d}.png"), np.full((900, 1600, 3), 255, np.uint8))
        kfs.append(Keyframe(i=i, t=i * 2.0, path=f"keyframes/frame_{i:02d}.png"))
    return kfs


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('Sure!\n```json\n{"a": {"b": "}"}}\n```\nDone') == {"a": {"b": "}"}}
    assert extract_json('<think>maybe {x}</think> Here: {"a": 2} and {"c": 3}') == {"a": 2}
    try:
        extract_json("no json here")
        raise AssertionError("should fail")
    except ValueError:
        pass


def test_happy_path_with_fallback_and_normalisation():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        kfs = _job(tmp)
        client = FakeClient(["```json\n" + json.dumps(GOOD) + "\n```"], reject_json_mode=True)
        steps = extract_steps(tmp, kfs, "my coupon doesn't work", client=client)
        assert len(client.calls) == 2 and "response_format" not in client.calls[1]
        assert [s.n for s in steps.steps] == [1, 2, 3, 4]
        assert [s.action for s in steps.steps] == ["click", "type", "click", "type"]
        assert steps.steps[1].value == "SAVE5O" and steps.steps[3].value == "1"
        assert steps.steps[2].frame is None and steps.start_path == "/"
        # message layout: system + user[complaint, ("Frame i", image)*, closing]
        user = client.calls[0]["messages"][1]["content"]
        assert user[1]["text"] == "Frame 1 (t=2.0s)" and user[2]["image_url"]["url"].startswith("data:image/png;base64,")
        saved = ReproSteps.model_validate_json((tmp / "steps.json").read_text())
        assert saved == steps


def test_repair_retry():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        kfs = _job(tmp)
        bad = json.dumps({"summary": "x", "steps": [{"action": "hover", "target": "y"}]})
        client = FakeClient([bad, json.dumps(GOOD)])
        steps = extract_steps(tmp, kfs, "c", client=client)
        assert len(client.calls) == 2 and len(steps.steps) == 4
        repair = client.calls[1]["messages"][-1]["content"]
        assert "invalid" in repair and client.calls[1]["messages"][-2]["content"] == bad
        # two bad replies -> clear RuntimeError
        try:
            extract_steps(tmp, kfs, "c", client=FakeClient(["nope", "still nope"]))
            raise AssertionError("should fail")
        except RuntimeError as e:
            assert "after repair" in str(e)


def test_missing_credentials():
    import os
    old = {k: os.environ.pop(k, None) for k in ("VLM_API_KEY", "VLM_MODEL")}
    try:
        extract_steps(Path("."), [], "c")
        raise AssertionError("should fail")
    except RuntimeError as e:
        assert "VLM_API_KEY" in str(e)
    finally:
        os.environ.update({k: v for k, v in old.items() if v is not None})


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
