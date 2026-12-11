"""ABP voice hotline: "Ava from ShopCo support" takes a bug report by phone-style turns.

Tier 1 (push-to-talk, needs only ELEVENLABS_API_KEY for voice; text works without any key but VLM_*):
  caller audio --ElevenLabs Speech-to-Text--> text --H Models API (text chat)--> Ava's line
  --ElevenLabs TTS (same voice/model as tickets.py)--> mp3 played in the browser.
  When the call ends: transcript --LLM--> {complaint, ReproSteps} -> a normal report (source "hotline").

Tier 2 (optional): ElevenLabs Agents widget with a `submit_bug_report` client tool; see
`agent_config()` / `create_agent()` and docs at the bottom of .env.example.

Docs used:
  STT    POST https://api.elevenlabs.io/v1/speech-to-text  (multipart: file, model_id="scribe_v2"; resp .text)
         https://elevenlabs.io/docs/api-reference/speech-to-text/convert
  TTS    POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id}  (see pipeline/tickets.py)
  Agent  POST https://api.elevenlabs.io/v1/convai/agents/create -> {"agent_id"}
"""
from __future__ import annotations

import base64
import json
import re
import sys
from typing import Any

import httpx
import openai
from fastapi import File, Form, HTTPException, UploadFile, Request
from fastapi.responses import FileResponse
from pydantic import ValidationError

from abp.auth import is_anonymous
from abp.pipeline.config import settings
from abp.pipeline.models import ReproSteps
from abp.pipeline.steps import ACTION_ALIASES, _create, _normalise, extract_json  # noqa: F401  (shared prompt style)
from abp.pipeline.tickets import DEFAULT_VOICE_ID, ELEVENLABS_API, tts_payload

MAX_CALLER_TURNS = 3
DEFAULT_STT_MODEL = "scribe_v2"
DEFAULT_HOTLINE_TTS_MODEL = "eleven_v4_turbo"  # live turns: lowest latency (~0.8 s)
GREETING = "Hi, this is Ava from ShopCo support. Thanks for calling. What happened?"
CLOSING = ("Thanks, that's really clear. I'm going to reproduce this on our side right now, "
           "and you'll get a reply with what we found shortly. Bye for now!")
FALLBACK_QUESTIONS = [
    "Sorry to hear that. Can you walk me through it: what was in your basket, and what did you click, in order?",
    "Got it. And what exactly did you see on screen at the end, any message or amount?",
]

# What the caller could have touched. Labels are copied from shop/app.py so steps target real elements.
SHOP_FACTS = """ShopCo shop (start page "/"). Real element labels, use them verbatim:
- Top nav links: "Shop link" (/), "Cart link" (/cart), "Gift cards link" (/gift-card), "Help link" (/help).
- Shop page: "Add Pro Blender to cart button" (£60), "Add Smart Kettle to cart button" (£35),
  "Add Ceramic Mug to cart button" (£8), "Add Coffee Beans 1kg to cart button" (£18),
  "Add Retro Toaster to cart button" (£18, on sale). Adding an item jumps to the cart page.
  Region buttons: "Ship to United Kingdom (£ GBP) button", "Ship to France (€ EUR) button".
  "Sign in as demo customer (no password) button".
- Cart page: "Choose Standard delivery (£4.99) button", "Choose Express delivery (£9.99) button"
  (a delivery method can only be chosen once the basket has an item), "Popular add-ons" with
  "Add Coffee Beans 1kg to cart button" and "Add Ceramic Mug to cart button",
  "<Product> quantity field" + "Update <Product> quantity button", "Remove <Product> button",
  "Coupon code field" + "Apply coupon button", "Delivery date (YYYY-MM-DD) field" + "Book delivery button",
  "Checkout button". After Checkout: "Place order button".
- Gift cards page: "Gift card amount field", "Recipient name (optional) field", "Message (optional) field",
  "Add gift card to cart button".
- Free standard delivery over £50 of eligible items (sale items and gift cards don't count).
If the caller is vague about how the basket was filled, add the minimal steps to reach that state
(e.g. a delivery method needs an item first: add an item that keeps the basket under £50, such as the
Smart Kettle, before choosing Standard delivery).
ORDER MATTERS. If the caller did not say WHEN they chose the delivery method relative to adding items, put the
delivery choice right after the FIRST item is added (adding an item lands on the cart page, where the delivery
buttons are, so that is the natural flow). The same goes for a coupon: apply it where the caller says, otherwise
right after the items they mention first."""

AVA_SYSTEM = f"""You are Ava, a warm, efficient phone support agent for ShopCo, an online shop.
A customer has called to report a problem. Your only job on this call is to get enough detail for an
engineer to reproduce it: which page, what they clicked or chose, what they typed, in what order, and
what they saw (amounts, messages, errors). You can't fix anything or issue refunds on the call.

Style: spoken phone English. One or two short sentences, max ~35 words. No lists, no markdown, no emoji.
Ask ONE focused follow-up question at a time, using the shop's real wording when it helps.
The ORDER of actions often decides whether the bug happens. If the caller hasn't said when they did something
order-sensitive (chose a delivery option, applied a coupon, changed a quantity, switched region) relative to
adding items, make that your first question, e.g. "Did you pick Standard delivery before or after adding the
coffee beans?"
Ask at most 2 follow-up questions in total. As soon as you have the order of actions and the outcome,
or after the caller's 3rd answer, wrap up: say you'll reproduce it now and they'll get a reply shortly,
and set "done": true.

{SHOP_FACTS}

Reply with ONLY a JSON object: {{"say": "<what you say next>", "done": <true|false>}}"""

EXAMPLE_EXTRACT = {
    "complaint": "I booked delivery for two Ceramic Mugs but never got a confirmation.",
    "steps": {
        "summary": "Booking delivery for two Ceramic Mugs shows no confirmation",
        "start_path": "/",
        "steps": [
            {"n": 1, "action": "click", "target": "Add Ceramic Mug to cart button", "value": None, "frame": None},
            {"n": 2, "action": "click", "target": "Shop link", "value": None, "frame": None},
            {"n": 3, "action": "click", "target": "Add Ceramic Mug to cart button", "value": None, "frame": None},
            {"n": 4, "action": "type", "target": "Delivery date (YYYY-MM-DD) field", "value": "2026-01-15",
             "frame": None},
            {"n": 5, "action": "click", "target": "Book delivery button", "value": None, "frame": None},
        ],
        "expected": "A 'Delivery booked' confirmation appears",
        "actual": "The page reloads with no confirmation",
        "error_text": None,
    },
}

EXTRACT_SYSTEM = f"""You are a QA engineer. A customer phoned support about a bug on a web shop.
You get the call transcript (Ava = support agent, Caller = customer). Reconstruct the exact steps a
tester must perform in a fresh browser session to reproduce what the caller did, so a browser
automation agent can replay them, and rewrite the caller's complaint in their own voice.

{SHOP_FACTS}

Rules:
- action is one of: navigate, click, type, select, scroll, wait. Nothing else.
- target is the visible label text of the element plus its kind, taken from the list above
  (e.g. "Choose Standard delivery (£4.99) button", "Coupon code field", "Checkout button").
- For navigate, value is the URL path. For type/select, value is the text typed/chosen, copied EXACTLY
  as the caller said it (never correct their input). Otherwise value is null. frame is always null.
- Keep the caller's ORDER of actions: the order is often what triggers the bug.
- start_path is "/".
- expected = what the caller reasonably expected; actual = what happened, quoting amounts/messages.
- error_text = any error message the caller quoted, verbatim; else null.
- complaint = the caller's own complaint, first person, cleaned of filler words ("um", "like"),
  1-3 sentences, keeping their facts and amounts.

Reply with ONLY a JSON object (no prose, no markdown): {{"complaint": "...", "steps": <ReproSteps>}}
where ReproSteps matches this JSON schema:
{json.dumps(ReproSteps.model_json_schema(), separators=(",", ":"))}

Example of the shape (content is illustrative only):
{json.dumps(EXAMPLE_EXTRACT)}"""


# =========================================================================================
# transcript helpers
# =========================================================================================
def normalise_history(history: Any) -> list[dict]:
    """[{"role": "ava"|"caller", "text": str}], tolerating JSON strings and junk entries."""
    if isinstance(history, str):
        try:
            history = json.loads(history) if history.strip() else []
        except json.JSONDecodeError:
            history = []
    out = []
    for h in history or []:
        if not isinstance(h, dict):
            continue
        role = str(h.get("role", "")).lower()
        role = "ava" if role in ("ava", "assistant", "agent") else "caller" if role in ("caller", "user") else ""
        text = str(h.get("text") or "").strip()
        if role and text:
            out.append({"role": role, "text": text[:2000]})
    return out[-20:]


def transcript_text(history: list[dict]) -> str:
    return "\n".join(f"{'Ava' if h['role'] == 'ava' else 'Caller'}: {h['text']}" for h in history)


def caller_turns(history: list[dict]) -> int:
    return sum(1 for h in history if h["role"] == "caller")


def caller_words(history: list[dict]) -> str:
    return " ".join(h["text"] for h in history if h["role"] == "caller").strip()


# =========================================================================================
# LLM (H Models API, OpenAI-compatible, text only)
# =========================================================================================
def llm_configured() -> bool:
    return bool(settings.VLM_API_KEY and settings.VLM_MODEL)


def _client():
    if not llm_configured():
        raise RuntimeError("VLM_API_KEY and VLM_MODEL must be set for the hotline LLM")
    return openai.OpenAI(base_url=settings.VLM_BASE_URL or None, api_key=settings.VLM_API_KEY,
                         timeout=60, max_retries=1)


def _chat(client, messages: list[dict], json_mode: bool = True) -> str:
    opts: dict = {"temperature": 0.2}
    if json_mode:
        opts["response_format"] = {"type": "json_object"}
    return _create(client, settings.VLM_MODEL or "llm", messages, opts)


def _strip_say(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    text = re.sub(r"[*_#`>]+", "", text).strip().strip('"')
    return re.sub(r"\s+", " ", text)[:400]


def ava_reply(history: list[dict], client=None) -> dict:
    """Next thing Ava says: {"say": str, "done": bool}. Never raises (falls back to scripted lines)."""
    n = caller_turns(history)
    if n == 0:
        return {"say": GREETING, "done": False}
    if n >= MAX_CALLER_TURNS:
        return {"say": CLOSING, "done": True}
    try:
        client = client or _client()
        msgs = [{"role": "system", "content": AVA_SYSTEM}]
        for h in history:
            msgs.append({"role": "assistant" if h["role"] == "ava" else "user", "content": h["text"]})
        msgs.append({"role": "user", "content": f"(Caller has answered {n} of max {MAX_CALLER_TURNS} times. "
                                                "Reply with the JSON object only.)"})
        raw = _chat(client, msgs)
        try:
            obj = extract_json(raw)
            say, done = _strip_say(str(obj.get("say") or "")), bool(obj.get("done"))
        except ValueError:
            say, done = _strip_say(raw), False
        if not say:
            raise ValueError("empty reply")
        if done and not re.search(r"reproduc|look into|check|reply", say, re.I):
            say = f"{say} I'll reproduce it on our side now, and you'll get a reply shortly."
        return {"say": say, "done": done}
    except Exception as exc:  # noqa: BLE001 — the call must keep going
        print(f"[hotline] LLM turn failed, using scripted line: {type(exc).__name__}: {exc}", file=sys.stderr)
        return {"say": FALLBACK_QUESTIONS[min(n - 1, len(FALLBACK_QUESTIONS) - 1)], "done": False}


def extract_report(history: list[dict], client=None) -> tuple[str, ReproSteps, str]:
    """Transcript -> (complaint, ReproSteps, raw LLM reply). One repair round-trip, like pipeline.steps."""
    client = client or _client()
    messages = [{"role": "system", "content": EXTRACT_SYSTEM},
                {"role": "user", "content": f"Call transcript:\n{transcript_text(history)}\n\n"
                                            "Now output the JSON object."}]

    def parse(raw: str) -> tuple[str, ReproSteps]:
        obj = extract_json(raw)
        steps_obj = obj.get("steps") if isinstance(obj.get("steps"), dict) else obj
        steps = ReproSteps.model_validate(_normalise(dict(steps_obj)))
        complaint = str(obj.get("complaint") or "").strip()
        return complaint, steps

    raw = _chat(client, messages)
    try:
        complaint, steps = parse(raw)
    except (ValueError, ValidationError, TypeError) as err:
        print(f"[hotline] invalid extraction, asking for repair: {err}", file=sys.stderr)
        messages += [{"role": "assistant", "content": raw},
                     {"role": "user", "content": f"That reply was invalid:\n{err}\n"
                                                 "Reply with ONLY the corrected JSON object."}]
        raw = _chat(client, messages)
        complaint, steps = parse(raw)  # raises -> caller reports the error
    for n, s in enumerate(steps.steps, 1):
        s.n, s.frame = n, None
    steps.start_path = steps.start_path or "/"
    if not steps.steps:
        raise ValueError("no steps could be extracted from the call")
    return complaint or caller_words(history)[:600] or steps.summary, steps, raw


# =========================================================================================
# ElevenLabs
# =========================================================================================
def voice_configured() -> bool:
    return bool(settings.ELEVENLABS_API_KEY)


def tts(text: str, client: httpx.Client | None = None) -> bytes | None:
    """mp3 bytes for Ava's line (same voice/model/format as the reply voice note), or None."""
    if not voice_configured() or not text.strip():
        return None
    voice = settings.ELEVENLABS_VOICE_ID or DEFAULT_VOICE_ID
    own = client is None
    client = client or httpx.Client()
    try:
        r = client.post(f"{ELEVENLABS_API}/v1/text-to-speech/{voice}", params={"output_format": "mp3_44100_128"},
                        json={**tts_payload(text), "model_id": settings.ELEVENLABS_HOTLINE_MODEL_ID
                                                     or DEFAULT_HOTLINE_TTS_MODEL}, timeout=40,
                        headers={"xi-api-key": settings.ELEVENLABS_API_KEY, "Accept": "audio/mpeg"})
        if r.status_code >= 300 or not r.content:
            print(f"[hotline] TTS failed: HTTP {r.status_code}: {r.text[:200]}", file=sys.stderr)
            return None
        return r.content
    except Exception as exc:  # noqa: BLE001
        print(f"[hotline] TTS failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None
    finally:
        if own:
            client.close()


def tts_data_url(text: str, client: httpx.Client | None = None) -> str | None:
    audio = tts(text, client)
    return "data:audio/mpeg;base64," + base64.b64encode(audio).decode() if audio else None


def stt(audio: bytes, filename: str = "turn.webm", content_type: str = "audio/webm",
        client: httpx.Client | None = None) -> str:
    """ElevenLabs Speech-to-Text. Raises RuntimeError with a short reason on failure."""
    if not voice_configured():
        raise RuntimeError("ELEVENLABS_API_KEY is not set")
    if not audio:
        raise RuntimeError("empty recording")
    own = client is None
    client = client or httpx.Client()
    try:
        r = client.post(f"{ELEVENLABS_API}/v1/speech-to-text", timeout=60,
                        headers={"xi-api-key": settings.ELEVENLABS_API_KEY},
                        data={"model_id": settings.ELEVENLABS_STT_MODEL or DEFAULT_STT_MODEL,
                              "tag_audio_events": "false"},
                        files={"file": (filename, audio, content_type or "application/octet-stream")})
        if r.status_code >= 300:
            raise RuntimeError(f"speech-to-text HTTP {r.status_code}: {r.text[:200]}")
        text = str(r.json().get("text") or "").strip()
        text = re.sub(r"\((?:[a-z ]+)\)|\[(?:[a-z ]+)\]", "", text)  # drop "(background noise)" tags
        return re.sub(r"\s+", " ", text).strip()
    except httpx.HTTPError as exc:
        raise RuntimeError(f"speech-to-text {type(exc).__name__}: {exc}") from exc
    finally:
        if own:
            client.close()


# =========================================================================================
# Tier 2: ElevenLabs Agents (real-time) — optional
# =========================================================================================
SUBMIT_TOOL = "submit_bug_report"

AGENT_PROMPT = AVA_SYSTEM.split("Reply with ONLY")[0] + f"""
When you have the steps and the outcome (or after the caller's 3rd answer), call the
`{SUBMIT_TOOL}` tool with `complaint` (the caller's problem in their words) and `details`
(everything they told you: each action in order, values typed, what they saw). Then tell them you'll
reproduce it now and they'll get a reply shortly, say goodbye and end the call."""


def agent_create_body() -> dict:
    """Body for POST /v1/convai/agents/create (prompt-level client tool; tool_ids is the newer way)."""
    return {
        "name": "ABP Hotline – Ava",
        "conversation_config": {
            "agent": {
                "first_message": GREETING,
                "language": "en",
                "prompt": {
                    "prompt": AGENT_PROMPT,
                    "tools": [{
                        "type": "client", "name": SUBMIT_TOOL, "expects_response": True,
                        "response_timeout_secs": 30,
                        "description": "Submit the caller's bug report so the team reproduces it. "
                                       "Call once, when you have the steps and the outcome.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "complaint": {"type": "string", "description": "The caller's problem in their words"},
                                "details": {"type": "string", "description": "Every action in order, values "
                                                                             "typed, and what they saw"},
                            },
                            "required": ["complaint", "details"],
                        },
                    }],
                },
            },
            "tts": {"voice_id": settings.ELEVENLABS_VOICE_ID or DEFAULT_VOICE_ID},
        },
    }


def create_agent(client: httpx.Client | None = None) -> str:
    """Create the Tier-2 agent in the user's ElevenLabs account; returns agent_id."""
    if not voice_configured():
        raise RuntimeError("ELEVENLABS_API_KEY is not set")
    own = client is None
    client = client or httpx.Client()
    try:
        r = client.post(f"{ELEVENLABS_API}/v1/convai/agents/create", json=agent_create_body(), timeout=30,
                        headers={"xi-api-key": settings.ELEVENLABS_API_KEY})
        if r.status_code >= 300:
            raise RuntimeError(f"agent create HTTP {r.status_code}: {r.text[:300]}")
        return r.json()["agent_id"]
    finally:
        if own:
            client.close()


def agent_config() -> dict:
    return {"agent_id": settings.ELEVENLABS_AGENT_ID or None, "tool": SUBMIT_TOOL}


# =========================================================================================
# HTTP routes (mounted by server.create_app)
# =========================================================================================
def submit_call(store, history: list[dict], *, minimise: bool = True, agent: str | None = None,
                channel: str = "push-to-talk", client=None) -> dict:
    """Transcript -> new report (source "hotline") + runs/<id>/transcript.json; starts the pipeline."""
    import time

    from abp.pipeline.runner import RunOptions, run_job

    complaint, steps, raw = extract_report(history, client=client)
    opts = RunOptions(minimise=minimise, agent=(agent or "").strip() or None)
    job = store.create(complaint, opts, source="hotline")
    jd = store.job_dir(job.id)
    (jd / "transcript.json").write_text(json.dumps(
        {"channel": channel, "persona": "Ava from ShopCo support", "ended_at": time.time(),
         "turns": history}, indent=2))
    (jd / "steps_raw.txt").write_text(raw or "")
    store.mutate(job.id, lambda j, m: m.update(transcript="transcript.json", hotline_channel=channel))
    store.event(job.id, "info", f"Hotline call with Ava ({caller_turns(history)} caller turns, {channel}); "
                                f"extracted {len(steps.steps)} steps: {steps.summary}")
    store.start(job.id, run_job, job.id, None, steps, opts, store)
    return {"job_id": job.id, "track": store.track_token(job.id), "url": f"/#{job.id}", "complaint": complaint,
            "steps": steps.model_dump(mode="json")}


def register_routes(app, store, static_dir) -> None:
    @app.get("/hotline", include_in_schema=False)
    def hotline_page():
        return FileResponse(static_dir / "hotline.html", headers={"Cache-Control": "no-store"})

    @app.get("/hotline/config")
    def hotline_config():
        return {"voice": voice_configured(), "llm": llm_configured(), "max_turns": MAX_CALLER_TURNS,
                "greeting": GREETING, **agent_config()}

    @app.get("/hotline/signed-url")
    def hotline_signed_url():
        """Tier 2: signed URL so the widget works with a private agent (key stays server-side)."""
        if not (voice_configured() and settings.ELEVENLABS_AGENT_ID):
            raise HTTPException(404, "ELEVENLABS_AGENT_ID / ELEVENLABS_API_KEY not set")
        try:
            r = httpx.get(f"{ELEVENLABS_API}/v1/convai/conversation/get-signed-url", timeout=15,
                          params={"agent_id": settings.ELEVENLABS_AGENT_ID},
                          headers={"xi-api-key": settings.ELEVENLABS_API_KEY})
            r.raise_for_status()
            return {"signed_url": r.json()["signed_url"]}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"signed URL failed: {type(exc).__name__}")

    @app.post("/hotline/start")
    def hotline_start():
        return {"say": GREETING, "done": False, "audio": tts_data_url(GREETING)}

    @app.post("/hotline/turn")
    def hotline_turn(history: str = Form("[]"), text: str = Form(""), audio: UploadFile | None = File(None)):
        hist = normalise_history(history)
        heard, stt_error = (text or "").strip(), None
        if not heard and audio is not None and audio.filename:
            try:
                heard = stt(audio.file.read(), audio.filename, audio.content_type or "audio/webm")
            except RuntimeError as exc:
                stt_error = str(exc)
        if not heard:
            return {"heard": "", "stt_error": stt_error or "didn't catch that", "say": None, "done": False,
                    "audio": None, "history": hist}
        hist.append({"role": "caller", "text": heard[:2000]})
        nxt = ava_reply(hist)
        hist.append({"role": "ava", "text": nxt["say"]})
        return {"heard": heard, "stt_error": None, "say": nxt["say"], "done": nxt["done"],
                "audio": tts_data_url(nxt["say"]), "history": hist}

    @app.post("/hotline/end")
    def hotline_end(request: Request, history: str = Form("[]"), minimise: bool = Form(True),
                    agent: str | None = Form(None), channel: str = Form("push-to-talk")):
        if is_anonymous(request):
            agent = None
        hist = normalise_history(history)
        if not caller_words(hist):
            raise HTTPException(400, "the caller hasn't said anything yet")
        if not llm_configured():
            raise HTTPException(503, "VLM_API_KEY / VLM_MODEL not set: can't turn the call into steps")
        try:
            return submit_call(store, hist, minimise=minimise, agent=agent, channel=channel[:40])
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"couldn't turn the call into repro steps: {type(exc).__name__}: {exc}")


if __name__ == "__main__":  # uv run python -m abp.pipeline.hotline create-agent
    if sys.argv[1:] == ["create-agent"]:
        print(create_agent())  # agent ids are not secret; paste into ELEVENLABS_AGENT_ID
    else:
        sys.exit("usage: python -m abp.pipeline.hotline create-agent")
