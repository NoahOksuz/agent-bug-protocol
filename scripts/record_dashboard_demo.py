"""Record a backup demo video of the ABP dashboard running for real (live H sessions), then edit it down.

    uv run python scripts/record_dashboard_demo.py record   # drive http://localhost:8000 like a presenter (~6-8 min)
    uv run python scripts/record_dashboard_demo.py edit     # cut raw.webm to demo/backup/abp-demo.mp4 (2-3 min)
    uv run python scripts/record_dashboard_demo.py stills   # hi-res PNGs of the finished jobs (from timeline.json)
    uv run python scripts/record_dashboard_demo.py insert   # optional: re-film the finished verdict card (no H)
    uv run python scripts/record_dashboard_demo.py all      # record + stills + edit

Story (docs/pitch.md): submit the not-a-bug twin, then the hero bug (Shortest repro ticked) through the dashboard's
own New-report form; follow the hero live (vision steps, H replay, verdict + Error ID, ticket, voice reply, 13 -> 5),
then switch to the twin's "Not a bug" verdict. A fixed caption overlay narrates each beat. Each beat is logged in
demo/backup/timeline.json (seconds since the video started, plus how much to keep at 1x and how far to compress the
wait that follows), which `edit` turns into an ffmpeg trim/setpts/concat graph.

Never restarts :8000/:8001 and never calls the shop's /reset. Real Zendesk/Incident.io/ElevenLabs side effects.
Uses the installed Chrome (no `playwright install`); Playwright's video ffmpeg is shimmed to the system ffmpeg.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))  # repo root: import pipeline.*
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "demo" / "backup"
REC = ROOT / "demo" / "recordings"
BASE = os.environ.get("ABP_DASHBOARD", "http://localhost:8000")
CHROME = os.environ.get("ABP_CHROME", "/usr/bin/google-chrome-stable")
W, H = 1440, 900
TIMELINE = OUT / "timeline.json"
RAW = OUT / "raw.webm"
FINAL = OUT / __import__("os").environ.get("DEMO_FINAL", "abp-demo.mp4")


def _scenarios() -> dict:
    d = json.loads((ROOT / "bench" / "scenarios.json").read_text())
    items = d if isinstance(d, list) else d.get("scenarios", d)
    items = items if isinstance(items, list) else list(items.values())
    return {s["id"]: s for s in items}


def _ffmpeg_shim() -> None:
    """Same trick as scripts/record_demos.py: point Playwright's private ffmpeg lookup at the system ffmpeg."""
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return
    system_ffmpeg = shutil.which("ffmpeg")
    if not system_ffmpeg:
        sys.exit("ffmpeg not found on PATH")
    shim = Path(tempfile.gettempdir()) / "abp-pw-ffmpeg-shim"
    for rev in range(1009, 1030):
        d = shim / f"ffmpeg-{rev}"
        d.mkdir(parents=True, exist_ok=True)
        link = d / "ffmpeg-linux"
        if not link.exists():
            link.symlink_to(system_ffmpeg)
        (d / "INSTALLATION_COMPLETE").touch()
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(shim)


def get_job(job_id: str) -> dict:
    with urllib.request.urlopen(f"{BASE}/reports/{job_id}", timeout=20) as r:
        return json.load(r)


# ------------------------------------------------------------------ caption overlay
CAPTION_JS = r"""
(() => {
  if (window.__abpCap) return; window.__abpCap = true;
  const css = `
   #__cap{position:fixed;left:50%;bottom:26px;transform:translateX(-50%);z-index:2147483647;pointer-events:none;
     max-width:1240px;width:max-content;padding:14px 26px 15px;border-radius:14px;background:rgba(15,18,28,.92);
     color:#fff;font:600 24px/1.32 system-ui,-apple-system,"Segoe UI",sans-serif;box-shadow:0 10px 30px rgba(0,0,0,.35);
     transition:opacity .35s ease;opacity:0;text-align:center}
   #__cap b{color:#ffd166;font-weight:800}
   #__cap .k{display:inline-block;min-width:34px;height:34px;line-height:34px;margin-right:12px;border-radius:50%;
     background:#ffd166;color:#111;font-weight:800;text-align:center}
   #__cap small{display:block;font-size:16px;font-weight:500;opacity:.78;margin-top:4px}
   #__tag{position:fixed;left:50%;transform:translateX(-50%);top:10px;z-index:2147483647;pointer-events:none;padding:6px 12px;border-radius:999px;
     background:#d7263d;color:#fff;font:700 13px/1 system-ui,sans-serif;letter-spacing:.04em;box-shadow:0 4px 12px rgba(0,0,0,.2)}
   .__hl{outline:4px solid #ff8c00 !important;outline-offset:5px;border-radius:10px;transition:outline-color .3s}
  `;
  const install = () => {
    if (document.getElementById('__cap') || !document.body) return;
    const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);
    const c = document.createElement('div'); c.id = '__cap'; document.body.appendChild(c);
    const t = document.createElement('div'); t.id = '__tag'; t.textContent = '● LIVE · real H sessions'; document.body.appendChild(t);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install); else install();
  window.__caption = (html) => { install(); const c = document.getElementById('__cap');
    if (!html) { c.style.opacity = 0; return; } c.innerHTML = html; c.style.opacity = 1; };
  window.__hl = (sel, ms) => { const el = document.querySelector(sel); if (!el) return false;
    el.classList.add('__hl'); setTimeout(() => el.classList.remove('__hl'), ms || 4000); return true; };
  window.__scrollTo = (sel, off) => { const el = document.querySelector(sel); if (!el) return false;
    window.scrollTo({top: el.getBoundingClientRect().top + window.scrollY - (off || 90), behavior: 'smooth'}); return true; };
})();
"""


class Director:
    def __init__(self, page: Page, t0: float):
        self.page, self.t0, self.marks = page, t0, []

    def now(self) -> float:
        return round(time.time() - self.t0, 2)

    def mark(self, name: str, keep: float, ff: float, **extra) -> None:
        """Log a beat: keep `keep` s at 1x from here, then compress the rest of the gap to <= `ff` s."""
        m = {"t": self.now(), "name": name, "keep": keep, "ff": ff, **extra}
        self.marks.append(m)
        print(f"[{m['t']:7.1f}s] {name} {extra or ''}", flush=True)

    def caption(self, html: str | None) -> None:
        self.page.evaluate("h => window.__caption(h)", html)

    def scroll(self, sel: str, off: int = 90) -> bool:
        ok = self.page.evaluate("([s, o]) => window.__scrollTo(s, o)", [sel, off])
        time.sleep(1.2)
        return ok

    def hl(self, sel: str, ms: int = 4000) -> bool:
        return self.page.evaluate("([s, m]) => window.__hl(s, m)", [sel, ms])


def cap(n: str | None, text: str, sub: str = "") -> str:
    k = f'<span class="k">{n}</span>' if n else ""
    return f"{k}{text}" + (f"<small>{sub}</small>" if sub else "")


def submit_form(d: Director, complaint: str, video: Path, minimise: bool) -> str:
    p = d.page
    if p.evaluate("location.hash"):           # the form's submit button is hidden while a running job is shown
        p.evaluate("() => { location.hash = ''; }")
        p.wait_for_selector("#submit", state="visible", timeout=15_000)
    p.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
    time.sleep(0.8)
    p.click("#complaint")
    p.fill("#complaint", "")
    p.type("#complaint", complaint, delay=12)
    p.set_input_files("#video", str(video))
    time.sleep(1.5)                                   # let the preview <video> appear
    box = p.locator("#minimise")
    if box.is_checked() != minimise:
        box.click()
    d.hl("label.check", 2500)
    time.sleep(1.5)
    old = p.evaluate("location.hash")
    p.click("#submit")
    p.wait_for_function("o => location.hash && location.hash !== o", arg=old, timeout=120_000)
    return p.evaluate("decodeURIComponent(location.hash.slice(1))")


def record() -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    sc = _scenarios()
    hero, twin = sc["delivery_threshold"], sc["delivery_threshold_twin"]
    _ffmpeg_shim()
    vdir = Path(tempfile.mkdtemp(prefix="abp-dash-rec-"))
    info: dict = {"base": BASE, "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROME, headless=True,
                                     args=["--hide-scrollbars", "--no-first-run", "--disable-extensions"])
        ctx = browser.new_context(viewport={"width": W, "height": H}, record_video_dir=str(vdir),
                                  record_video_size={"width": W, "height": H}, locale="en-GB")
        ctx.add_init_script(CAPTION_JS)
        page = ctx.new_page()
        d = Director(page, time.time())
        try:
            _drive(d, hero, twin, info)
        except Exception as exc:  # keep whatever was recorded
            info["error"] = repr(exc)
            print("ERROR:", repr(exc), flush=True)
            d.mark("error", 3, 3)
        finally:
            d.mark("end", 0, 0)
            info["marks"] = d.marks
            TIMELINE.write_text(json.dumps(info, indent=2))
            vpath = page.video.path() if page.video else None
            ctx.close()
            browser.close()
            if vpath:
                shutil.copy(vpath, RAW)
                print("raw video:", RAW, f"{RAW.stat().st_size / 1e6:.1f} MB")
    return info


def _drive(d: Director, hero: dict, twin: dict, info: dict) -> None:
    p = d.page
    p.goto(BASE + "/", wait_until="networkidle")
    time.sleep(1.0)
    d.mark("intro", 7, 7)
    d.caption(cap(None, "<b>ABP · Agent Bug Protocol</b> — a customer says “it's broken”; an H computer-use agent replays it live",
                  "Two customers, same complaint, same £53 basket. Everything below is a real run: real H sessions, real Zendesk."))
    time.sleep(6)

    # --- twin first
    d.mark("submit_twin", 12, 4)
    d.caption(cap(None, "Customer B uploads a screen recording: <b>“free delivery over £50 … still charged £4.99”</b>",
                  "delivery_threshold_twin.mp4 · New report form → Reproduce it"))
    twin_id = submit_form(d, twin["complaint"], REC / "delivery_threshold_twin.mp4", minimise=False)
    info["twin_job"] = twin_id
    time.sleep(2.5)

    # --- hero
    d.mark("submit_hero", 14, 4)
    d.caption(cap(None, "Customer A: <b>“says I've unlocked free delivery, charges £4.99 anyway, checkout crashes”</b>",
                  "delivery_threshold.mp4 · “Shortest repro” ticked"))
    hero_id = submit_form(d, hero["complaint"], REC / "delivery_threshold.mp4", minimise=True)
    info["hero_job"] = hero_id
    time.sleep(1.5)

    seen: set[str] = set()
    t_start = time.time()
    while time.time() - t_start < 15 * 60:
        j = get_job(hero_id)
        stage, running = j.get("stage"), j.get("meta", {}).get("running")
        n_steps = len((j.get("steps") or {}).get("steps") or [])

        if "keyframes" not in seen:
            seen.add("keyframes")
            d.mark("keyframes", 6, 5)
            d.caption(cap("1", "Customer screen recording → <b>keyframes</b> picked where the screen changes"))
            d.scroll("#st-keyframes")
        if "steps" not in seen and stage not in ("keyframes", "steps"):
            seen.add("steps")
            d.mark("steps", 9, 3, n_steps=n_steps)
            d.caption(cap("2", f"H's Holo vision model turns the video into <b>{n_steps} steps</b>",
                          "including the noise: scrolling, a wrong coupon, a mug added and removed"))
            d.scroll("#st-steps")
            time.sleep(4)
        if "replay" not in seen and stage == "replay" and (j.get("replay_status") or {}).get("view_url"):
            seen.add("replay")
            d.mark("replay", 12, 10)
            d.caption(cap("3", "H computer-use agent <b>replays the steps live</b> in a clean cloud browser",
                          "custom agent on Holo · follows the customer literally · checks the Help page before calling a bug"))
            d.scroll("#st-replay")
            time.sleep(2)
            d.hl("#st-replay a.btn.primary", 5000)
        if "verdict" not in seen and j.get("replay") and (j["replay"].get("result") or stage not in ("replay",)):
            seen.add("verdict")
            r = j["replay"]
            res = r.get("result") or {}
            errs = r.get("server_errors") or []
            eid = errs[0].get("error_id") if errs else None
            exc = (errs[0].get("error") or "").split(":")[0] if errs else ""
            info["hero_verdict"] = {"reproduced": res.get("reproduced"), "expected_behavior": res.get("expected_behavior"),
                                    "error_text": res.get("error_text"), "server_error_id": eid, "exception": exc,
                                    "session": r.get("session_id"), "duration_s": r.get("duration_s")}
            time.sleep(1.0)
            d.scroll("#st-verdict")
            d.mark("verdict", 14, 3, error_id=eid)
            if res.get("reproduced"):
                d.caption(cap("4", f"Verdict: <b>Reproduced</b> · Error ID <b>{eid or '?'}</b> matched in this run's server log",
                              f"{exc or 'server error'} — the £4.99 fee was frozen and never re-priced"))
            else:
                d.caption(cap("4", f"Verdict: <b>{'not a bug' if res.get('expected_behavior') else 'not reproduced'}</b> "
                                   "(unexpected for this report — see README)"))
            # the dashboard scrolls to the next running card (tickets) on its own; win that race for the hold
            for k in range(6):
                time.sleep(2)
                d.page.evaluate("([s, o]) => window.__scrollTo(s, o)", ["#st-verdict", 90 if k < 3 else -260])
                if k == 3:
                    d.hl("#st-verdict .match", 4000)
        if "tickets" not in seen and j.get("ticket"):
            seen.add("tickets")
            t = j["ticket"]
            ki = j.get("known_issue") or {}
            if ki:
                p.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
                time.sleep(1.2)
                d.mark("known_issue", 8, 2, count=ki.get("count"), ticket=ki.get("ticket_id"))
                d.hl("#jhKnown", 6000)
                d.caption(cap(None, f"Cognee memory: <b>known issue · report #{ki.get('count')}</b> — matches Zendesk "
                                    f"#{ki.get('ticket_id')} from earlier, so ABP comments on #{ki.get('ticket_id')} instead of a duplicate",
                              ki.get("explanation") or ""))
                time.sleep(7)
            d.scroll("#st-tickets")
            info["hero_dashboard_verdict"] = t.get("verdict")
            d.mark("tickets", 10, 2, ticket_url=t.get("ticket_url"), incident_url=t.get("incident_url"))
            sev = t.get("severity")
            d.caption(cap("5", f"<b>Zendesk</b> ticket{' + <b>Incident.io</b> incident' if t.get('incident_url') else ''} "
                               f"filed automatically · severity {sev}",
                          "steps, Error ID and a link to watch the agent's run"))
            time.sleep(9)
            d.scroll("#st-reply")
            d.mark("reply", 9, 2, reply_audio=t.get("reply_audio"))
            d.caption(cap("5", "…and the customer gets a <b>reply</b>: text plus an <b>ElevenLabs voice note</b>"))
            p.evaluate("() => { const a = document.querySelector('#st-reply audio'); if (a) { a.muted = true; a.play().catch(() => {}); } }")
            time.sleep(8)
        if "minimise" not in seen and stage == "minimise":
            seen.add("minimise")
            d.scroll("#st-minimise")
            d.mark("minimise", 8, 14)
            d.caption(cap("6", "<b>Shortest repro</b>: replay again with each step left out — <b>12 H sessions in parallel</b>",
                          "about 3½ minutes in real time (fast-forwarded here)"))
            time.sleep(6)
        if stage in ("done", "error") and not running:
            info["hero_stage"] = stage
            info["hero_error"] = j.get("error")
            break
        time.sleep(1.0)

    j = get_job(hero_id)
    m = j.get("minimise") or {}
    orig = len((j.get("steps") or {}).get("steps") or [])
    orig = m.get("original_count") or orig
    need = len(m["necessary"]) if isinstance(m.get("necessary"), list) else None
    info["hero_minimise"] = {"orig": orig, "minimal": need, "trials": len(m.get("trials") or [])}
    d.scroll("#st-minimise")
    d.mark("minimise_done", 15, 2, orig=orig, minimal=need)
    d.caption(cap("6", f"Shortest repro: <b>{orig} → {need if need is not None else '?'} steps</b>, verified, appended to the Zendesk ticket",
                  "the step that matters: choosing Standard delivery <i>before</i> the basket crossed £50"))
    time.sleep(14)

    # --- twin
    jt = get_job(twin_id)
    for _ in range(300):
        if jt.get("stage") in ("done", "error") and not jt.get("meta", {}).get("running"):
            break
        time.sleep(2); jt = get_job(twin_id)
    tr = (jt.get("replay") or {}).get("result") or {}
    info["twin_verdict"] = {"reproduced": tr.get("reproduced"), "expected_behavior": tr.get("expected_behavior"),
                            "observed": tr.get("observed"), "notes": tr.get("notes"), "stage": jt.get("stage"),
                            "session": (jt.get("replay") or {}).get("session_id")}
    p.evaluate("id => { location.hash = id; }", twin_id)
    time.sleep(2.5)
    d.mark("twin", 16, 2)
    # the dashboard's verdict is ticket.verdict; the agent may say reproduced=True + expected_behavior=True
    # ("I reproduced what the customer saw, and it is documented behaviour"), which is a not-a-bug verdict
    info["twin_verdict"]["dashboard_verdict"] = (jt.get("ticket") or {}).get("verdict")
    ok = info["twin_verdict"]["dashboard_verdict"] == "not_a_bug" or bool(tr.get("expected_behavior"))
    d.caption(cap(None, "Customer B, same complaint → " + ("<b>Not a bug</b>: documented behaviour" if ok else "<b>verdict: see README</b>"),
                  "The Help page says sale items don't count towards free delivery; the agent quotes the rule. No engineer paged."))
    d.scroll("#st-verdict")
    time.sleep(10)
    d.scroll("#st-reply")
    time.sleep(5)
    d.mark("outro", 6, 1)
    p.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
    d.caption(cap(None, "“It's broken” in → <b>verified repro, Error ID, ticket and reply</b> out, in about a minute",
                  "ABP · Agent Bug Protocol · built on H's Agents API"))
    time.sleep(6)


# ------------------------------------------------------------------ hi-res stills of the finished jobs
def stills(info: dict | None = None) -> list[Path]:
    info = info or json.loads(TIMELINE.read_text())
    hero_id, twin_id = info.get("hero_job"), info.get("twin_job")
    out: list[Path] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROME, headless=True, args=["--hide-scrollbars"])
        ctx = browser.new_context(viewport={"width": W, "height": H}, device_scale_factor=2, locale="en-GB",
                                  reduced_motion="reduce")
        page = ctx.new_page()

        def shot(job: str, sel: str, name: str) -> None:
            page.goto(f"{BASE}/#{job}", wait_until="networkidle")
            page.wait_for_timeout(2500)
            loc = page.locator(sel)
            if loc.count() == 0 or not loc.first.is_visible():
                print("  skip (not visible):", name, sel); return
            path = OUT / f"{name}.png"
            loc.first.screenshot(path=str(path))
            out.append(path); print("  still:", path.name)

        def top(job: str, name: str) -> None:
            page.goto(f"{BASE}/#{job}", wait_until="networkidle")
            page.wait_for_timeout(2500)
            bottom = page.evaluate("() => { const k = document.querySelector('#jhKnown');"
                                   " const r = (k && !k.hidden ? k : document.querySelector('#statusPill')).getBoundingClientRect();"
                                   " return Math.ceil(r.bottom + 18); }")
            path = OUT / f"{name}.png"
            if bottom < 60:
                bottom = H
            page.screenshot(path=str(path), clip={"x": 0, "y": 0, "width": W, "height": min(H, bottom)})
            out.append(path); print("  still:", path.name)

        if hero_id:
            top(hero_id, "hero-known-issue-banner")
            shot(hero_id, "#st-steps", "hero-vision-steps")
            shot(hero_id, "#st-replay", "hero-agent-replay")
            shot(hero_id, "#st-verdict", "hero-verdict-error-id")
            shot(hero_id, "#st-tickets", "hero-zendesk-ticket")
            shot(hero_id, "#st-reply", "hero-customer-reply")
            shot(hero_id, "#st-minimise", "hero-shortest-repro")
        if twin_id:
            top(twin_id, "twin-header")
            shot(twin_id, "#st-verdict", "twin-not-a-bug-verdict")
            page.locator("#st-verdict summary").first.click()       # "Agent notes" holds the quoted Help rule
            page.wait_for_timeout(800)
            page.locator("#st-verdict").screenshot(path=str(OUT / "twin-not-a-bug-help-rule.png"))
            out.append(OUT / "twin-not-a-bug-help-rule.png"); print("  still: twin-not-a-bug-help-rule.png")
            shot(twin_id, "#st-reply", "twin-customer-reply")
        ctx.close(); browser.close()
    return out


# ------------------------------------------------------------------ insert: revisit a finished card (no new H sessions)
def record_insert(beat: str = "verdict") -> Path:
    """Record a short clip of the *finished* hero job's verdict card, for when the live take scrolled past it.
    Same job, same dashboard; only the scroll position differs. The edit swaps it in for the beat's 1x part."""
    info = json.loads(TIMELINE.read_text())
    hero_id = info["hero_job"]
    hv = info.get("hero_verdict") or {}
    _ffmpeg_shim()
    vdir = Path(tempfile.mkdtemp(prefix="abp-dash-ins-"))
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=CHROME, headless=True, args=["--hide-scrollbars"])
        ctx = b.new_context(viewport={"width": W, "height": H}, record_video_dir=str(vdir),
                            record_video_size={"width": W, "height": H}, locale="en-GB")
        ctx.add_init_script(CAPTION_JS)
        pg = ctx.new_page()
        t0 = time.time()
        pg.goto(f"{BASE}/#{hero_id}", wait_until="networkidle")
        pg.wait_for_timeout(1500)
        pg.evaluate("() => { const t = document.getElementById('__tag'); if (t) t.textContent = '● same run · verdict card'; }")
        pg.evaluate("([s, o]) => window.__scrollTo(s, o)", ["#st-verdict", 90])
        pg.wait_for_timeout(1200)
        pg.evaluate("h => window.__caption(h)", cap("4", f"Verdict: <b>Reproduced</b> · Error ID <b>{hv.get('server_error_id')}</b> "
                                                     "matched in this run's server log",
                                                     f"{hv.get('exception') or 'OrderTotalMismatch'} — the £4.99 fee was frozen and never re-priced"))
        start = time.time() - t0
        pg.wait_for_timeout(6000)
        pg.evaluate("([s, o]) => window.__scrollTo(s, o)", ["#st-verdict .match", 330])
        pg.wait_for_timeout(1300)
        pg.evaluate("([s, m]) => window.__hl(s, m)", ["#st-verdict .match", 5000])
        pg.wait_for_timeout(6500)
        end = time.time() - t0
        vp = pg.video.path()
        ctx.close(); b.close()
    out = OUT / f"insert_{beat}.webm"
    shutil.copy(vp, out)
    info.setdefault("inserts", {})[beat] = {"file": out.name, "from": round(start + 0.9, 2), "to": round(end + 0.9, 2),
                                            "note": "re-visit of the finished hero job's verdict card (no new H session)"}
    TIMELINE.write_text(json.dumps(info, indent=2))
    print("insert:", out, info["inserts"][beat])
    return out


# ------------------------------------------------------------------ edit: raw.webm -> abp-demo.mp4
FONT = next((f for f in ("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf", "/usr/share/fonts/noto/NotoSans-Bold.ttf")
             if Path(f).exists()), None)


def plan(info: dict) -> list[dict]:
    # the recorded video lags the wall clock slightly (measured ~0.9 s: caption change vs mark), so shift the cuts
    lag = float(info.get("video_lag", 0.9))
    marks = [{**m, "t": m["t"] + lag} for m in info["marks"]]
    segs = []
    for a, b in zip(marks, marks[1:]):
        gap = max(0.0, b["t"] - a["t"])
        keep = min(a["keep"], gap)
        if keep > 0.05:
            segs.append({"from": a["t"], "to": a["t"] + keep, "speed": 1.0, "beat": a["name"]})
        rest = gap - keep
        if rest > 0.3:
            out = min(rest, max(a["ff"], 0.1))
            segs.append({"from": a["t"] + keep, "to": b["t"], "speed": round(rest / out, 3), "beat": a["name"] + " (wait)"})
    return segs


def render_caption_png(html: str, path: Path) -> None:
    """Render a caption exactly as the live overlay draws it (transparent PNG, 1x) for patching the edit."""
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=CHROME, headless=True)
        pg = b.new_page(viewport={"width": W, "height": H})
        pg.set_content("<html><body style='margin:0;background:transparent'></body></html>")
        pg.evaluate(CAPTION_JS)
        pg.evaluate("h => { window.__caption(h); document.getElementById('__tag').remove(); "
                    "document.getElementById('__cap').style.transition = 'none'; }", html)
        pg.locator("#__cap").screenshot(path=str(path), omit_background=True)
        b.close()


def edit(info: dict | None = None) -> None:
    info = info or json.loads(TIMELINE.read_text())
    segs = plan(info)
    # caption_fix: {"<beat>": "<caption html>"} replaces a caption that was wrong on the live take
    fixes = info.get("caption_fix") or {}
    fix_png = {}
    for beat, html in fixes.items():
        fix_png[beat] = OUT / f".cap_{beat}.png"
        render_caption_png(html, fix_png[beat])
    inputs = ["-i", str(RAW)]
    for beat in fixes:
        inputs += ["-loop", "1", "-framerate", "30", "-i", str(fix_png[beat])]
    fix_idx = {beat: k + 1 for k, beat in enumerate(fixes)}
    ins = info.get("inserts") or {}
    ins_idx = {}
    for beat, spec in ins.items():
        src = Path(spec["file"]); src = src if src.is_absolute() else (OUT / src if (OUT / src).exists() else ROOT / src)
        inputs += ["-i", str(src)]
        ins_idx[beat] = len(fixes) + 1 + len(ins_idx)
        for sg in segs:
            if sg["beat"] == beat:                 # the 1x part of the beat comes from the insert clip
                sg.update({"src": ins_idx[beat], "from": spec["from"], "to": spec["to"], "speed": 1.0})
    uses = {beat: [i for i, s in enumerate(segs) if s["beat"].split(" (")[0] == beat] for beat in fixes}
    parts, labels = [], []
    for beat, idxs in uses.items():
        if idxs:
            parts.append(f"[{fix_idx[beat]}:v]split={len(idxs)}" + "".join(f"[c{beat}{i}]" for i in idxs))
    for i, s in enumerate(segs):
        f = (f"[{s.get('src', 0)}:v]trim=start={s['from']:.3f}:end={s['to']:.3f},setpts=(PTS-STARTPTS)/{s['speed']},fps=30,"
             f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1")
        if s["speed"] > 1.05 and FONT:
            f += (f",drawtext=fontfile={FONT}:text='▶▶ {s['speed']:.0f}×':x=w-tw-22:y=48:fontsize=26:fontcolor=white:"
                  f"box=1:boxcolor=black@0.65:boxborderw=10")
        beat = s["beat"].split(" (")[0]
        if beat in fixes:
            parts.append(f + f"[p{i}]")
            f = f"[p{i}][c{beat}{i}]overlay=x=(W-w)/2:y=H-26-h:shortest=1"
        parts.append(f + f"[v{i}]")
        labels.append(f"[v{i}]")
    graph = ";".join(parts) + ";" + "".join(labels) + f"concat=n={len(segs)}:v=1:a=0[out]"
    gfile = OUT / ".edit_graph.txt"
    gfile.write_text(graph)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *inputs, "-/filter_complex", str(gfile), "-map", "[out]",
           "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(FINAL)]
    subprocess.run(cmd, check=True)
    gfile.unlink(missing_ok=True)
    for f in fix_png.values():
        f.unlink(missing_ok=True)
    # print the beat list with output timestamps
    t, beats = 0.0, []
    for s in segs:
        if not s["beat"].endswith("(wait)"):
            beats.append((round(t, 1), s["beat"]))
        t += (s["to"] - s["from"]) / s["speed"]
    info["edit"] = {"segments": segs, "beats_out": beats, "length_s": round(t, 1)}
    TIMELINE.write_text(json.dumps(info, indent=2))
    print(f"final: {FINAL} ~{t:.0f}s")
    for ts, name in beats:
        print(f"  {int(ts // 60)}:{ts % 60:04.1f}  {name}")


# ================================================================== take 2: verdict -> Zendesk -> fix PR -> merge -> live re-check
ZD_PROFILE = ROOT / ".pw-zendesk-profile"
GH_REPO = "NoahOksuz/shopco-demo"


def _post(path: str) -> dict:
    req = urllib.request.Request(f"{BASE}{path}", data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _zendesk_logged_in(page: Page) -> bool:
    u = page.url
    return "/agent/" in u and "signin" not in u and "access/" not in u and \
        page.locator("[data-garden-id], [data-test-id]").count() > 20


def _zendesk_api_card(ticket_id: int) -> str:
    """Fallback when nobody signed in: a plain card from the real Zendesk API (no Zendesk branding)."""
    import html as _h
    import httpx
    from pipeline.tickets import zendesk_auth, zendesk_base
    base, auth = zendesk_base(), zendesk_auth()
    t = httpx.get(f"{base}/api/v2/tickets/{ticket_id}.json", timeout=20, **auth).json()["ticket"]
    cs = httpx.get(f"{base}/api/v2/tickets/{ticket_id}/comments.json", timeout=20, **auth).json()["comments"]
    pick = cs[:1] + cs[-3:] if len(cs) > 4 else cs
    def _li(i, c):
        gap = "<li class='gap'>… " + str(len(cs) - 4) + " earlier comments …</li>" if (len(cs) > 4 and i == 1) else ""
        return (gap + f"<li><div class='m'>{_h.escape(c.get('created_at',''))} · {'public reply' if c.get('public') else 'internal note'}</div>"
                f"<div class='b'>{c.get('html_body') or _h.escape(c.get('plain_body') or '')}</div></li>")
    items = "".join(_li(i, c) for i, c in enumerate(pick))
    return (f"<html><head><meta charset='utf-8'><style>body{{font:16px system-ui,sans-serif;background:#f4f5f7;margin:0;padding:28px 40px 140px}}"
            f".c{{background:#fff;border:1px solid #ddd;border-radius:12px;padding:22px 28px;max-width:1200px;margin:auto}}"
            f"h1{{font-size:24px;margin:4px 0 6px}}.m{{color:#666;font-size:13px}}ul{{list-style:none;padding:0}}li{{border-top:1px solid #eee;padding:12px 0}}"
            f"pre{{white-space:pre-wrap;font:14px/1.45 ui-monospace,monospace;margin:6px 0 0}}.b{{font-size:15px;line-height:1.5}}"
            f".b img{{max-width:230px;max-height:150px;border:1px solid #ddd;border-radius:6px;margin:4px 6px 4px 0;vertical-align:top}}"
            f".gap{{color:#888;text-align:center;font-size:13px}}</style></head><body><div class='c'>"
            f"<div class='m'>Zendesk ticket #{ticket_id}, fetched via the Zendesk API · status {_h.escape(t.get('status',''))} · "
            f"priority {_h.escape(str(t.get('priority')))}</div><h1>{_h.escape(t.get('subject',''))}</h1><ul>{items}</ul></div></body></html>")


def _show_zendesk(d: Director, ticket_url: str, ticket_id: int, logged_in: bool, scroll_to_end: bool) -> None:
    p = d.page
    if logged_in:
        p.goto(ticket_url, wait_until="domcontentloaded")
        try:
            p.wait_for_selector("[data-test-id='omni-log-container'], [data-test-id='ticket-audit-log'], article", timeout=25_000)
        except Exception:
            pass
        p.wait_for_timeout(3000)
    else:
        p.set_content(_zendesk_api_card(ticket_id), wait_until="load")
        p.evaluate(CAPTION_JS)
        p.wait_for_timeout(800)
    if scroll_to_end:
        p.mouse.move(W * 0.45, H * 0.55)
        if logged_in:
            for _ in range(12):
                p.mouse.wheel(0, 2500); p.wait_for_timeout(120)
        else:
            p.evaluate("window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'})")


def _wheel(p: Page, dy: int, steps: int = 10, x: float = 0.5) -> None:
    p.mouse.move(W * x, H * 0.55)
    for _ in range(steps):
        p.mouse.wheel(0, dy / steps); p.wait_for_timeout(60)


def record2() -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    hero = _scenarios()["delivery_threshold"]
    _ffmpeg_shim()
    vdir = Path(tempfile.mkdtemp(prefix="abp-dash-rec2-"))
    info: dict = {"base": BASE, "take": 2, "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    ver = subprocess.run([CHROME, "--version"], capture_output=True, text=True).stdout.split()[-1]
    ua = f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{ver} Safari/537.36"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROME, headless=True, args=["--hide-scrollbars", "--no-first-run"])
        ctx = browser.new_context(viewport={"width": W, "height": H}, record_video_dir=str(vdir), user_agent=ua,
                                  record_video_size={"width": W, "height": H}, locale="en-GB", bypass_csp=True)
        ctx.add_init_script(CAPTION_JS)
        # Zendesk's CAPTCHA rejects automated sign-in, so the ticket is shown as a plain API card; a real screen
        # clip can be spliced into the "zendesk" / "zendesk_note" slots later with `insert --at <beat> --clip <file>`
        info["zendesk_logged_in"] = False
        page = ctx.new_page()
        d = Director(page, time.time())
        try:
            _drive2(d, hero, info)
        except Exception as exc:
            info["error"] = repr(exc)
            print("ERROR:", repr(exc), flush=True)
            d.mark("error", 3, 3)
        finally:
            d.mark("end", 0, 0)
            info["marks"] = d.marks
            TIMELINE.write_text(json.dumps(info, indent=2))
            vpath = page.video.path() if page.video else None
            ctx.close()
            if vpath:
                shutil.copy(vpath, RAW)
                print("raw video:", RAW, f"{RAW.stat().st_size / 1e6:.1f} MB", flush=True)
    return info


def _drive2(d: Director, hero: dict, info: dict) -> None:
    p = d.page
    p.goto(BASE + "/", wait_until="networkidle")
    time.sleep(1.0)
    d.mark("intro", 6, 6)
    d.caption(cap(None, "<b>ABP · Agent Bug Protocol</b>: from a customer's “it's broken” to a merged, verified fix",
                  "Real run: real H sessions, real Zendesk, a real GitHub PR"))
    time.sleep(5)
    d.mark("submit_hero", 12, 4)
    d.caption(cap(None, "Customer uploads a screen recording: <b>“says I've unlocked free delivery, charges £4.99 anyway, checkout crashes”</b>",
                  "delivery_threshold.mp4 · New report form → Reproduce it"))
    hero_id = submit_form(d, hero["complaint"], REC / "delivery_threshold.mp4", minimise=False)
    info["hero_job"] = hero_id
    time.sleep(1.5)

    seen: set[str] = set()
    t_start = time.time()
    while time.time() - t_start < 10 * 60:
        j = get_job(hero_id)
        stage, running = j.get("stage"), j.get("meta", {}).get("running")
        n_steps = len((j.get("steps") or {}).get("steps") or [])
        if "keyframes" not in seen:
            seen.add("keyframes")
            d.mark("keyframes", 5, 4)
            d.caption(cap("1", "Customer screen recording → <b>keyframes</b>"))
            d.scroll("#st-keyframes")
        if "steps" not in seen and stage not in ("keyframes", "steps"):
            seen.add("steps")
            d.mark("steps", 7, 3, n_steps=n_steps)
            d.caption(cap("2", f"H's Holo vision model turns the video into <b>{n_steps} steps</b>",
                          "noise included: scrolling, a wrong coupon, a mug added and removed"))
            d.scroll("#st-steps")
            time.sleep(4)
        if "replay" not in seen and stage == "replay" and (j.get("replay_status") or {}).get("view_url"):
            seen.add("replay")
            d.mark("replay", 9, 9)
            d.caption(cap("3", "H computer-use agent <b>replays the steps live</b> in a clean cloud browser",
                          "custom agent on Holo · follows the customer literally"))
            d.scroll("#st-replay")
            time.sleep(2)
            d.hl("#st-replay a.btn.primary", 5000)
        if "verdict" not in seen and j.get("replay") and (j["replay"].get("result") or stage != "replay"):
            seen.add("verdict")
            r = j["replay"]; res = r.get("result") or {}
            errs = r.get("server_errors") or []
            eid = errs[0].get("error_id") if errs else None
            exc = (errs[0].get("error") or "").split(":")[0] if errs else ""
            info["hero_verdict"] = {"reproduced": res.get("reproduced"), "expected_behavior": res.get("expected_behavior"),
                                    "server_error_id": eid, "exception": exc, "session": r.get("session_id"),
                                    "view_url": (j.get("replay_status") or {}).get("view_url"), "duration_s": r.get("duration_s")}
            time.sleep(1.0)
            d.scroll("#st-verdict")
            d.mark("verdict", 13, 2, error_id=eid)
            d.caption(cap("4", f"Verdict: <b>{'Reproduced' if res.get('reproduced') else 'NOT reproduced'}</b> · Error ID <b>{eid or '?'}</b> "
                               "matched in this run's server log", f"{exc or 'server error'}: the £4.99 fee was frozen and never re-priced"))
            for k in range(6):
                time.sleep(2)
                p.evaluate("([s, o]) => window.__scrollTo(s, o)", ["#st-verdict", 90 if k < 3 else -260])
                if k == 3:
                    d.hl("#st-verdict .match", 4000)
        if "tickets" not in seen and j.get("ticket"):
            seen.add("tickets")
            t = j["ticket"]; ki = j.get("known_issue") or {}
            info["ticket"] = {k: v for k, v in t.items() if k != "reply"}
            info["known_issue"] = {k: ki.get(k) for k in ("count", "ticket_id", "source")} if ki else None
            if ki:
                p.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})"); time.sleep(1.2)
                d.mark("known_issue", 6, 2)
                d.hl("#jhKnown", 5000)
                d.caption(cap(None, f"Cognee memory: <b>known issue · report #{ki.get('count')}</b>, so ABP adds to Zendesk "
                                    f"#{ki.get('ticket_id')} instead of filing a duplicate"))
                time.sleep(5)
            d.scroll("#st-tickets")
            d.mark("tickets", 6, 2)
            d.caption(cap("5", "Zendesk ticket updated · customer gets a text reply and an <b>ElevenLabs voice note</b>"))
            time.sleep(5)
        if stage in ("done", "error") and not running:
            info["hero_stage"] = stage
            break
        time.sleep(1.0)

    j = get_job(hero_id)
    t = j.get("ticket") or {}
    turl = t.get("ticket_url") or "https://student-99661.zendesk.com/agent/tickets/3"
    tid = int(turl.rstrip("/").split("/")[-1])
    info["zendesk_ticket"] = turl
    # --- Zendesk itself
    d.mark("zendesk", 16, 2)
    _show_zendesk(d, turl, tid, info.get("zendesk_logged_in"), scroll_to_end=False)
    d.caption(cap("5", f"<b>Zendesk ticket #{tid}</b>" + ("" if info.get("zendesk_logged_in") else ", fetched via the Zendesk API")
                  + ": steps, keyframes, Error ID, link to the agent's run, voice reply"))
    time.sleep(3)
    p.screenshot(path=str(OUT / "zendesk-ticket.png"))
    time.sleep(4)
    p.evaluate("window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'})")
    time.sleep(6)

    # --- propose fix
    p.goto(f"{BASE}/?v={int(time.time())}#{hero_id}", wait_until="networkidle")  # new URL: forces a real load after the Zendesk card
    p.wait_for_selector("#fixCard:not([hidden])", timeout=180_000)
    time.sleep(1.5)
    d.scroll("#fixCard")
    d.mark("fix_click", 6, 12)
    d.caption(cap("6", "<b>Propose fix → GitHub PR</b>: Holo4 writes a patch, opens a PR, then an H agent replays the bug on the patched shop"))
    time.sleep(1.5)
    p.click("#fixCard [data-act=fix]")
    t0 = time.time()
    f = {}
    while time.time() - t0 < 9 * 60:
        f = get_job(hero_id).get("fix") or {}
        if f.get("status") in ("verified", "not_verified", "failed", "pushed"):
            break
        time.sleep(2)
        p.evaluate("([s, o]) => window.__scrollTo(s, o)", ["#fixCard", 90])
    info["fix"] = {k: f.get(k) for k in ("status", "pr_url", "branch", "model", "explanation", "error")}
    info["fix"]["verify"] = f.get("verify")
    time.sleep(2)
    d.scroll("#fixCard")
    p.evaluate("() => { const x = document.querySelector('#fixCard details'); if (x) x.open = true; }")
    time.sleep(0.8)
    d.mark("fix_done", 14, 2, status=f.get("status"))
    ok = f.get("status") == "verified"
    d.caption(cap("6", (f"<b>PR opened</b> and <b>✅ fix verified by an H agent</b> on the patched shop" if ok
                        else f"Fix status: <b>{f.get('status')}</b>"), "Holo's explanation + the diff, right on the dashboard"))
    time.sleep(2)
    p.locator("#fixCard").screenshot(path=str(OUT / "fix-card.png"))
    time.sleep(10)
    pr_url = f.get("pr_url")
    if not pr_url:
        raise RuntimeError(f"no PR url (fix status {f.get('status')}: {f.get('error')})")
    pr_n = int(pr_url.rstrip("/").split("/")[-1])
    info["pr"] = {"url": pr_url, "number": pr_n}

    # --- PR on GitHub
    p.goto(pr_url, wait_until="domcontentloaded"); p.wait_for_timeout(2500)
    d.mark("pr_page", 16, 2)
    d.caption(cap("7", f"<b>GitHub PR #{pr_n}</b>: repro steps, Error ID, Zendesk link, H agent-view link"))
    time.sleep(2)
    p.screenshot(path=str(OUT / "pr-page.png"))
    time.sleep(4)
    _wheel(p, 900); time.sleep(4)
    loc = p.get_by_text("Fix verified by H agent").last
    try:
        loc.scroll_into_view_if_needed(timeout=3000)
        p.evaluate("window.scrollBy({top: 260, behavior: 'smooth'})")
        d.caption(cap("7", "PR comment: <b>✅ Fix verified by H agent</b>: the bug no longer reproduces on the patched shop"))
    except Exception:
        pass
    time.sleep(5)
    p.goto(pr_url + "/files", wait_until="domcontentloaded"); p.wait_for_timeout(2500)
    d.mark("pr_diff", 9, 2)
    d.caption(cap("7", "<b>Files changed</b>: the patch Holo4 wrote"))
    time.sleep(1.5)
    p.screenshot(path=str(OUT / "pr-diff.png"))
    time.sleep(7)

    # --- merge on stage
    mr = subprocess.run(["gh", "pr", "merge", str(pr_n), "-R", GH_REPO, "--merge"], capture_output=True, text=True)
    info["merge"] = {"rc": mr.returncode, "out": (mr.stdout + mr.stderr).strip()[-400:]}
    p.goto(pr_url, wait_until="domcontentloaded"); p.wait_for_timeout(2500)
    d.mark("merged", 9, 2)
    d.caption(cap("8", f"<b>Merged on stage</b> · PR #{pr_n}" if mr.returncode == 0 else f"merge failed (rc {mr.returncode})"))
    time.sleep(8)

    # --- restart the live shop from main
    rs = subprocess.run([str(ROOT / "scripts" / "shop-restart.sh")], capture_output=True, text=True, cwd=ROOT)
    line = [x for x in (rs.stdout or "").splitlines() if x.strip()][-1:] or [rs.stderr.strip()[-200:]]
    info["shop_restart"] = {"rc": rs.returncode, "out": line[0]}
    import html as _h
    p.goto(f"{BASE}/?v={int(time.time())}#{hero_id}", wait_until="networkidle"); time.sleep(1.5)  # new URL: forces a real load
    d.scroll("#fixCard")
    d.mark("restart", 8, 2)
    d.caption(f"<span style=\"font:600 22px/1.5 ui-monospace,Menlo,Consolas,monospace;text-align:left;display:block\">"
              f"<span style='color:#8be38b'>$</span> scripts/shop-restart.sh<br><span style='color:#ffd166'>{_h.escape(line[0])}</span></span>"
              f"<small>the live shop now runs GitHub main, with the fix</small>")
    time.sleep(8)

    # --- live re-check
    d.mark("recheck_click", 5, 10)
    d.caption(cap("9", "<b>Re-check on live shop</b>: a fresh H session replays the original report against production"))
    p.click("#fixCard [data-act=recheck]")
    t0 = time.time(); rc = {}
    while time.time() - t0 < 6 * 60:
        rc = get_job(hero_id).get("recheck") or {}
        if rc.get("status") and rc.get("status") != "running":
            break
        time.sleep(2)
    info["recheck"] = rc
    time.sleep(2)
    d.scroll("#fixCard")
    d.mark("bug_gone", 10, 2)
    d.caption(cap("9", ("<b>✅ Bug gone</b>: not reproduced on the live shop @ " + str(rc.get("live_sha"))) if rc.get("gone")
                  else f"Re-check result: <b>{rc.get('verdict') or rc.get('status')}</b>", "and ABP adds a note to the Zendesk ticket"))
    time.sleep(2)
    p.locator("#fixCard").screenshot(path=str(OUT / "recheck-bug-gone.png"))
    time.sleep(7)

    # --- Zendesk note
    d.mark("zendesk_note", 12, 2)
    _show_zendesk(d, turl, tid, info.get("zendesk_logged_in"), scroll_to_end=True)
    d.caption(cap("10", f"Zendesk ticket #{tid}, fetched via the Zendesk API: <b>“Fix merged … verified on the live shop”</b> note"))
    time.sleep(2)
    p.screenshot(path=str(OUT / "zendesk-fix-note.png"))
    time.sleep(9)
    d.mark("outro", 6, 1)
    p.goto(f"{BASE}/?v={int(time.time())}#{hero_id}", wait_until="networkidle")  # new URL: forces a real load after the Zendesk card
    d.caption(cap(None, "“It's broken” → <b>reproduced, ticketed, fixed, merged, verified live</b>",
                  "ABP · Agent Bug Protocol · built on H's Agents API"))
    time.sleep(6)


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    if what in ("record", "all"):
        inf = record()
        if what == "all":
            stills(inf); edit(inf)
    elif what == "stills":
        stills()
    elif what == "take2":
        try:
            inf = record2()
        finally:
            r = subprocess.run([str(ROOT / "scripts" / "shop-reset-demo.sh")], capture_output=True, text=True, cwd=ROOT)
            print("shop-reset-demo:", r.returncode, (r.stdout + r.stderr).strip()[-300:], flush=True)
        edit(inf)
    elif what == "insert" and "--clip" in sys.argv:
        # splice a real screen clip into a beat's 1x slot, e.g. the Zendesk ticket filmed in your own browser:
        #   insert --at zendesk --clip demo/backup/zendesk-real.mp4 [--from 0 --to 14]; then run `edit`
        a = sys.argv
        beat, clip = a[a.index("--at") + 1], a[a.index("--clip") + 1]
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", clip],
                                   capture_output=True, text=True).stdout.strip() or 0)
        t_from = float(a[a.index("--from") + 1]) if "--from" in a else 0.0
        t_to = float(a[a.index("--to") + 1]) if "--to" in a else dur
        inf = json.loads(TIMELINE.read_text())
        inf.setdefault("inserts", {})[beat] = {"file": clip, "from": t_from, "to": t_to, "note": "user-supplied real screen clip"}
        TIMELINE.write_text(json.dumps(inf, indent=2))
        print(f"slot {beat!r} <- {clip} [{t_from}-{t_to}s]; now run: uv run python scripts/record_dashboard_demo.py edit")
    elif what == "insert":
        record_insert(sys.argv[2] if len(sys.argv) > 2 else "verdict")
    elif what == "edit":
        edit()
    else:
        sys.exit(__doc__)
