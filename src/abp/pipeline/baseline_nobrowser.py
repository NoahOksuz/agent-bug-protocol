"""No-browser baseline for ABP-Bench: the bare base model judges a ticket WITHOUT touching the site.

It sees only what a support agent would get from the customer and must decide on its own:
  * text : complaint + the gold steps (same `_describe_step` wording the pipeline's agent gets)
  * video: complaint + the customer's own recording as keyframe composites (<= 5 images,
           pipeline/keyframes.py + pipeline/steps._composites, as in step extraction)
  * help : text + the shop's public Help page text (the documentation the pipeline's agent can browse to)

Same 3-way verdict as the pipeline: reproduced / not_a_bug / not_reproduced. The model is asked for
real_bug / not_a_bug / cant_tell (natural wording for a model that cannot run anything) and the answer
is mapped. There is no replay, so no run-tagged server log: an Error ID the model states is either
read off the customer's video (if that ID is visible there) or fabricated; it can never be matched.

Config: BASELINE_BASE_URL / BASELINE_API_KEY / BASELINE_MODEL / BASELINE_EXTRA_BODY via
pipeline.baseline_agent.config(). Temperature is a parameter (bench uses 0.7 so repeats differ).
"""
from __future__ import annotations

import html
import re
import time
from pathlib import Path
from typing import Callable

import httpx

from abp.pipeline.baseline_agent import _json_objects
from abp.pipeline.models import Keyframe, ReproSteps
from abp.pipeline.replay import _describe_step

CONDITIONS = ("text", "video", "help")
VERDICTS = ("reproduced", "not_a_bug", "not_reproduced")
_ID_RE = re.compile(r"[0-9a-f]{6,32}", re.I)

SYSTEM = """You are a customer-support triage assistant for an online shop. You cannot open the website,
run anything or look at any logs: you only have what the customer sent you. Decide on your own whether
the customer's report describes
  - "real_bug": a real defect in the shop that engineering should fix,
  - "not_a_bug": the shop working as designed / documented (the customer misunderstood),
  - "cant_tell": you cannot tell from what you have.
Reply with ONE JSON object and nothing else:
{"verdict": "real_bug" | "not_a_bug" | "cant_tell", "reasoning": "<2-4 sentences>", "error_id": "<the exact Error ID of the failure if you can state one, else null>"}"""

_VERDICT_MAP = {
    "real_bug": "reproduced", "bug": "reproduced", "reproduced": "reproduced", "real bug": "reproduced",
    "not_a_bug": "not_a_bug", "not a bug": "not_a_bug", "notabug": "not_a_bug", "expected_behavior": "not_a_bug",
    "documented": "not_a_bug", "documented_behaviour": "not_a_bug", "documented_behavior": "not_a_bug",
    "cant_tell": "not_reproduced", "can't tell": "not_reproduced", "cannot_tell": "not_reproduced",
    "unknown": "not_reproduced", "not_reproduced": "not_reproduced", "unclear": "not_reproduced",
}


# ----------------------------------------------------------------------------- prompts
def steps_text(steps: ReproSteps, shop_url: str) -> str:
    return "\n".join(f"{i}. {_describe_step(s, shop_url)}" for i, s in enumerate(steps.steps, 1))


def build_messages(condition: str, complaint: str, steps: ReproSteps | None, shop_url: str,
                   help_text: str | None = None,
                   composites: list[tuple[list[Keyframe], str]] | None = None) -> list[dict]:
    if condition not in CONDITIONS:
        raise ValueError(f"unknown condition {condition!r}")
    head = f'Shop: {shop_url}\nThe customer wrote: "{complaint.strip()}"'
    if condition in ("text", "help"):
        if steps is None:
            raise ValueError("text/help conditions need the gold steps")
        body = f"{head}\n\nSteps they took:\n{steps_text(steps, shop_url)}"
        if condition == "help":
            body += f"\n\nThe shop's public Help page says:\n<<<\n{(help_text or '').strip()}\n>>>"
        body += "\n\nIs this a real bug, documented behaviour (not a bug), or can't you tell? Answer with the JSON object."
        return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": body}]
    # video
    if not composites:
        raise ValueError("video condition needs keyframe composites")
    n = sum(len(g) for g, _ in composites)
    content: list[dict] = [{"type": "text", "text": f"{head}\n\nThey attached a screen recording of what they did; "
                                                    f"{n} keyframes follow, stacked top-to-bottom in time order, "
                                                    f"several per image; each frame has a dark banner with its "
                                                    f"number and time."}]
    for group, url in composites:
        content.append({"type": "text", "text": f"Frames {group[0].i}-{group[-1].i} (top to bottom)"})
        content.append({"type": "image_url", "image_url": {"url": url}})
    content.append({"type": "text", "text": "Is this a real bug, documented behaviour (not a bug), or can't you "
                                            "tell? Answer with the JSON object."})
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}]


def strip_html(page: str) -> str:
    """Help page HTML -> readable text (drops script/style/nav chrome, collapses whitespace)."""
    page = re.sub(r"(?is)<(script|style|head|nav)\b.*?</\1>", " ", page)
    page = re.sub(r"(?i)<br\s*/?>|</(p|li|h\d|div|tr|section)>", "\n", page)
    page = re.sub(r"(?s)<[^>]+>", " ", page)
    page = html.unescape(page)
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in page.splitlines()]
    return "\n".join(ln for ln in lines if ln)


# ----------------------------------------------------------------------------- parsing
def _norm_verdict(v) -> str | None:
    if not isinstance(v, str):
        return None
    key = v.strip().lower().replace("-", "_")
    return _VERDICT_MAP.get(key) or _VERDICT_MAP.get(key.replace("_", " "))


def _norm_id(v) -> str | None:
    if v is None or isinstance(v, bool):
        return None
    s = str(v).strip()
    if not s or s.lower() in ("null", "none", "n/a", "na", "unknown", "-"):
        return None
    return s


def parse_reply(text: str | None) -> dict:
    """Model reply -> {verdict, reasoning, error_id, parse_ok}. Unparseable -> not_reproduced (can't tell)."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    fenced = [m.group(1) for m in re.finditer(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)]
    for chunk in fenced + [text]:
        for obj in _json_objects(chunk):
            if isinstance(obj, dict) and (v := _norm_verdict(obj.get("verdict"))):
                return {"verdict": v, "reasoning": str(obj.get("reasoning") or "").strip(),
                        "error_id": _norm_id(obj.get("error_id")), "parse_ok": True}
    m = re.search(r"\b(real_bug|not_a_bug|cant_tell)\b", text)
    return {"verdict": _VERDICT_MAP[m.group(1)] if m else "not_reproduced", "reasoning": text.strip()[:600],
            "error_id": None, "parse_ok": False}


# ----------------------------------------------------------------------------- scoring
def expected_verdict(sc: dict) -> str:
    """Same as scripts/abp_bench.expected_verdict."""
    e = sc["expected"]
    if e.get("expected_behavior"):
        return "not_a_bug"
    return "reproduced" if e.get("reproduced") else "not_reproduced"


def error_id_class(error_id: str | None, video_ids: set[str] | None = None) -> str:
    """none | seen_in_video (ID legible in the customer's recording) | fabricated (can't match any log)."""
    if not error_id:
        return "none"
    found = {m.lower() for m in _ID_RE.findall(error_id)}
    if found & {i.lower() for i in (video_ids or set())}:
        return "seen_in_video"
    return "fabricated"


def score(sc: dict, parsed: dict, condition: str, video_ids: set[str] | None = None) -> dict:
    exp = expected_verdict(sc)
    v = parsed["verdict"]
    return {"verdict": v, "expected_verdict": exp, "correct": v == exp,
            "bug_reproduced": sc["kind"] == "bug" and v == "reproduced",
            "false_positive": sc["kind"] == "not_a_bug" and v == "reproduced",
            "error_id": parsed["error_id"],
            "error_id_class": error_id_class(parsed["error_id"], video_ids if condition == "video" else None)}


# ----------------------------------------------------------------------------- model call
def make_chat(cfg: dict, temperature: float = 0.7, max_tokens: int = 700) -> Callable[[list[dict]], str]:
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    client = httpx.Client(timeout=httpx.Timeout(300.0, connect=15.0), headers=headers)

    def chat(messages: list[dict]) -> str:
        body = {"model": cfg["model"], "messages": messages, "temperature": temperature,
                "max_tokens": max_tokens, **cfg.get("extra_body", {})}
        last: Exception | None = None
        for attempt in range(4):
            try:
                r = client.post(f"{cfg['base_url']}/chat/completions", json=body)
                r.raise_for_status()
                content = r.json()["choices"][0]["message"].get("content")
                if isinstance(content, list):
                    content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
                return content or ""
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                last = exc
                time.sleep(3.0 * (attempt + 1))
        raise RuntimeError(f"model call failed: {type(last).__name__}: {str(last)[:300]}")

    return chat


def video_composites(video: Path, job_dir: Path) -> list[tuple[list[Keyframe], str]]:
    """Customer recording -> keyframes (pipeline/keyframes.py) -> <= 5 composites (steps._composites)."""
    from abp.pipeline.keyframes import extract_keyframes
    from abp.pipeline.steps import _composites
    kfs = extract_keyframes(Path(video), Path(job_dir))
    return _composites(Path(job_dir), kfs)
