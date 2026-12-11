"""[2] Keyframes + complaint -> structured repro steps via an OpenAI-compatible VLM.

    uv run python -m abp.pipeline.steps job_dir "complaint text"
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
from pathlib import Path

import cv2
import numpy as np
import openai
from pydantic import ValidationError

from abp.pipeline.config import settings
from abp.pipeline.models import Keyframe, ReproSteps

MAX_IMAGE_W = 1024

EXAMPLE = {  # deliberately a different flow from the planted bugs, to avoid anchoring the model
    "summary": "Booking delivery for two Ceramic Mugs shows no confirmation",
    "start_path": "/",
    "steps": [
        {"n": 1, "action": "click", "target": "Add Ceramic Mug to cart button", "value": None, "frame": 1},
        {"n": 2, "action": "click", "target": "Shop link", "value": None, "frame": 2},
        {"n": 3, "action": "click", "target": "Add Ceramic Mug to cart button", "value": None, "frame": 2},
        {"n": 4, "action": "type", "target": "Delivery date (YYYY-MM-DD) field", "value": "2026-01-15", "frame": 3},
        {"n": 5, "action": "click", "target": "Book delivery button", "value": None, "frame": 4},
    ],
    "expected": "A 'Delivery booked' confirmation appears",
    "actual": "The page reloads with no confirmation; Total stays £16.00",
    "error_text": None,
}

SYSTEM = f"""You are a QA engineer. A customer recorded their screen while hitting a bug on a web shop.
You get their one-line complaint and keyframes from the recording, in time order ("Frame i (t=…s)").
Reconstruct the exact steps a tester must perform in a fresh browser session to reproduce what the
customer did, so a browser automation agent can replay them.

Rules:
- action is one of: navigate, click, type, select, scroll, wait. Nothing else.
- target is the visible label text of the element plus its kind, e.g. "Apply coupon button",
  "Coupon code field", "Quantity field for Pro Blender", "Add Pro Blender to cart button", "Cart link".
- For navigate, value is the URL path (e.g. "/cart", "/help"). For type/select, value is the text
  typed/chosen. Otherwise value is null.
- Copy values EXACTLY as they appear on screen, character for character. Never correct the customer's
  input: if they typed "SAVE5O" (letter O) write "SAVE5O", not "SAVE50". Quote amounts exactly ("£-30.00").
- Infer actions from what changes between frames. Repeated clicks are separate steps (an item reaching
  quantity 3 via "Add ... to cart" = 3 click steps); a changed Quantity field = a type step followed by
  clicking the matching "Update ... quantity" button.
- frame is the number of the keyframe that shows the step (or its result).
- start_path is the page the recording starts on (usually "/").
- expected = what the customer reasonably expected; actual = what happened, quoting on-screen values.
- error_text = any error message visible, verbatim, including the Error ID if shown; else null.
- Clicking a nav link (Shop, Cart, Help) is a click on "<label> link"; include every page change the
  customer made (adding an item may jump to the cart page, so going back to add more is a step).
- If the recording starts mid-flow (e.g. cart already filled), add the steps needed to reach that state.

Reply with ONLY a JSON object (no prose, no markdown) matching this JSON schema:
{json.dumps(ReproSteps.model_json_schema(), separators=(",", ":"))}

Example of the shape (content is illustrative only):
{json.dumps(EXAMPLE)}"""

ACTION_ALIASES = {"goto": "navigate", "go": "navigate", "open": "navigate", "visit": "navigate",
                  "press": "click", "tap": "click", "input": "type", "fill": "type", "enter": "type",
                  "choose": "select", "pick": "select", "wait_for": "wait"}


MAX_IMAGES = int(os.environ.get("VLM_MAX_IMAGES", "5"))   # H Models API rejects >5 images/request


def _load(path: Path):
    img = cv2.imread(str(path))
    if img is None:
        raise RuntimeError(f"cannot read keyframe {path}")
    h, w = img.shape[:2]
    if w > MAX_IMAGE_W:
        img = cv2.resize(img, (MAX_IMAGE_W, round(h * MAX_IMAGE_W / w)), interpolation=cv2.INTER_AREA)
    return img


def _data_url(img) -> str:
    return "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", img)[1].tobytes()).decode()


def _image_url(path: Path) -> str:
    return _data_url(_load(path))


def _labelled(img, label: str):
    """Burn 'Frame i (t=..s)' into a top banner so frames stay identifiable inside a composite."""
    w = img.shape[1]
    bar = np.full((36, w, 3), 30, dtype=np.uint8)
    cv2.putText(bar, label, (10, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
    return np.vstack([bar, img])


def _composites(job_dir: Path, keyframes: list[Keyframe]) -> list[tuple[list[Keyframe], str]]:
    """Group consecutive keyframes so at most MAX_IMAGES images are sent; stack each group vertically."""
    n = len(keyframes)
    per = max(1, -(-n // MAX_IMAGES))                      # ceil(n / MAX_IMAGES)
    groups = [keyframes[i:i + per] for i in range(0, n, per)]
    out = []
    for g in groups:
        tiles = [_labelled(_load(Path(job_dir) / k.path), f"Frame {k.i}  (t={k.t:.1f}s)") for k in g]
        w = max(t.shape[1] for t in tiles)
        tiles = [t if t.shape[1] == w else cv2.copyMakeBorder(t, 0, 0, 0, w - t.shape[1], cv2.BORDER_CONSTANT)
                 for t in tiles]
        out.append((g, _data_url(np.vstack(tiles))))
    return out


def build_messages(job_dir: Path, keyframes: list[Keyframe], complaint: str) -> list[dict]:
    content: list[dict] = [{"type": "text", "text": f"Customer complaint: {complaint.strip()}\n"
                                                    f"{len(keyframes)} keyframes follow."}]
    if len(keyframes) <= MAX_IMAGES:
        for k in keyframes:
            content.append({"type": "text", "text": f"Frame {k.i} (t={k.t:.1f}s)"})
            content.append({"type": "image_url", "image_url": {"url": _image_url(Path(job_dir) / k.path)}})
    else:
        content.append({"type": "text", "text": "Frames are stacked top-to-bottom in time order, several per "
                                                "image; each frame has a dark banner with its number and time."})
        for group, url in _composites(job_dir, keyframes):
            content.append({"type": "text", "text": f"Frames {group[0].i}-{group[-1].i} (top to bottom)"})
            content.append({"type": "image_url", "image_url": {"url": url}})
    content.append({"type": "text", "text": "Now output the ReproSteps JSON object."})
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}]


def extract_json(text: str) -> dict:
    """First JSON object in a model reply (handles <think> blocks, ```json fences, prose around it)."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    candidates = [m.group(1), text] if m else [text]
    dec = json.JSONDecoder()
    for cand in candidates:
        for start in [i for i, ch in enumerate(cand) if ch == "{"]:
            try:
                obj, _ = dec.raw_decode(cand, start)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
    raise ValueError("no JSON object found in model reply")


def _normalise(obj: dict) -> dict:
    """Forgive common near-misses before strict validation."""
    if "steps" not in obj and len(obj) == 1 and isinstance(next(iter(obj.values())), dict):
        obj = next(iter(obj.values()))  # {"repro_steps": {...}}
    steps = obj.get("steps")
    if isinstance(steps, list):
        for n, s in enumerate(steps, 1):
            if not isinstance(s, dict):
                continue
            s.setdefault("n", n)
            if isinstance(s.get("action"), str):
                a = s["action"].strip().lower()
                s["action"] = ACTION_ALIASES.get(a, a)
            if s.get("value") is not None and not isinstance(s["value"], str):
                s["value"] = str(s["value"])
    if not obj.get("start_path"):
        obj["start_path"] = "/"
    return obj


def _parse(text: str) -> ReproSteps:
    return ReproSteps.model_validate(_normalise(extract_json(text)))


def _create(client, model: str, messages: list[dict], opts: dict) -> str:
    """Chat call; drops optional params (response_format, temperature) the provider rejects."""
    while True:
        try:
            resp = client.chat.completions.create(model=model, messages=messages, **opts)
            return resp.choices[0].message.content or ""
        except openai.APIStatusError as e:
            if e.status_code in (401, 403, 404, 429) or e.status_code > 500 or not opts:
                raise
            msg = str(e).lower()
            drop = next((k for k in opts if k in msg), None) or \
                ("response_format" if "response_format" in opts else next(iter(opts)))
            print(f"[steps] provider rejected request ({e.status_code}); retrying without {drop}", file=sys.stderr)
            opts.pop(drop)


def extract_steps(job_dir: Path, keyframes: list[Keyframe], complaint: str, client=None) -> ReproSteps:
    job_dir = Path(job_dir)
    model = settings.VLM_MODEL
    if client is None:
        if not settings.VLM_API_KEY or not model:
            raise RuntimeError("VLM_API_KEY and VLM_MODEL must be set (see .env.example) to extract steps")
        client = openai.OpenAI(base_url=settings.VLM_BASE_URL or None, api_key=settings.VLM_API_KEY,
                               timeout=180, max_retries=2)
    if not keyframes:
        raise RuntimeError("no keyframes to extract steps from")

    messages = build_messages(job_dir, keyframes, complaint)
    opts: dict = {"response_format": {"type": "json_object"}, "temperature": 0}
    raw = _create(client, model or "vlm", messages, opts)
    try:
        steps = _parse(raw)
    except (ValueError, ValidationError) as err:  # one repair round-trip
        print(f"[steps] invalid reply, asking for repair: {err}", file=sys.stderr)
        messages += [{"role": "assistant", "content": raw},
                     {"role": "user", "content": f"That reply was invalid:\n{err}\n"
                                                 "Reply with ONLY the corrected JSON object matching the schema."}]
        raw = _create(client, model or "vlm", messages, opts)
        try:
            steps = _parse(raw)
        except (ValueError, ValidationError) as err2:
            (job_dir / "steps_raw.txt").write_text(raw or "")
            raise RuntimeError(f"VLM returned invalid steps after repair: {err2}") from err2

    valid_frames = {k.i for k in keyframes}
    for n, s in enumerate(steps.steps, 1):
        s.n = n
        if s.frame not in valid_frames:
            s.frame = None
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "steps_raw.txt").write_text(raw)
    (job_dir / "steps.json").write_text(steps.model_dump_json(indent=2))
    return steps


def load_keyframes(job_dir: Path) -> list[Keyframe]:
    """Keyframes from job_dir/keyframes (keyframes.json written by pipeline.keyframes, else PNG glob)."""
    kdir = Path(job_dir) / "keyframes"
    if (kdir / "keyframes.json").exists():
        return [Keyframe(**k) for k in json.loads((kdir / "keyframes.json").read_text())]
    return [Keyframe(i=i, t=0.0, path=f"keyframes/{p.name}")
            for i, p in enumerate(sorted(kdir.glob("frame_*.png")), 1)]


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit('usage: python -m abp.pipeline.steps job_dir "complaint"')
    jd = Path(sys.argv[1])
    print(extract_steps(jd, load_keyframes(jd), sys.argv[2]).model_dump_json(indent=2))
