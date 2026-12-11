"""Agent Bug Protocol (ABP) dashboard + API.   Run:  abp serve

POST /reports                 multipart: video?, complaint, steps_json?, minimise?, agent?  -> {"job_id"}
GET  /reports                 history, newest first
GET  /reports/{id}            Job JSON + "events" (live log) + "meta" (stage timings, progress, opts)
PUT  /reports/{id}/steps      replace steps (JSON ReproSteps)
POST /reports/{id}/rerun      re-run from the replay stage with the current steps
POST /reports/{id}/fix        Holo4 writes a fix -> GitHub PR -> H agent verifies it (pipeline/fixer.py)
POST /reports/{id}/recheck    re-run the replay on the live shop (SHOP_URL) to prove a merged fix
GET  /config                  which integrations are configured (booleans) + SHOP_URL
/runs/...                     job artefacts (keyframes, screenshots, ticket.md, reply.mp3)
/                             dashboard (static/index.html)
GET  /track/{token}           customer-safe progress and reply for one report (+ /reply.mp3)
/login, /logout               when login is on (abp/auth.py)
"""
from __future__ import annotations

import hmac
import html
import json
import mimetypes
import os
import re
import secrets
import urllib.parse
import shutil
import threading
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from abp import auth
from abp.pipeline.config import ROOT, RUNS_DIR, settings
from abp.pipeline.models import ReproSteps
from abp.pipeline.runner import JobStore, RunOptions, run_job
from abp.pipeline.tickets import zendesk_configured

STATIC_DIR = Path(__file__).resolve().parent / "static"
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}

# ticket.md should open in the browser, not download
mimetypes.add_type("text/plain", ".md")


def _truthy(v: str | None) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _parse_steps(raw: str | dict) -> ReproSteps:
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(data, list):  # tolerate a bare list of steps
            data = {"summary": "", "steps": data, "expected": "", "actual": ""}
        return ReproSteps.model_validate(data)
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        raise HTTPException(422, f"invalid steps JSON: {exc}") from exc


ZD_REDIRECT = "http://localhost:8000/zendesk/callback"
ZD_SCOPE = "read write"


def _set_env(key: str, value: str) -> None:
    """Write KEY=value into .env (replace or append) and into this process; never logs the value."""
    path = ROOT / ".env"
    lines = path.read_text().splitlines() if path.exists() else []
    out, done = [], False
    for ln in lines:
        if re.match(rf"^\s*{re.escape(key)}\s*=", ln):
            out.append(f"{key}={value}"); done = True
        else:
            out.append(ln)
    if not done:
        out.append(f"{key}={value}")
    path.write_text("\n".join(out) + "\n")
    path.chmod(0o600)
    os.environ[key] = value


def create_app(runs_dir: Path | None = None, users_file: Path | None = None) -> FastAPI:
    runs_dir = Path(runs_dir or RUNS_DIR)
    store = JobStore(runs_dir)
    store.load_all()

    app = FastAPI(title="Agent Bug Protocol (ABP)")
    app.state.store = store

    @app.middleware("http")
    async def refuse_cross_site_writes(request: Request, call_next):
        # Browsers send Origin on cross-site POSTs; the recorder, curl and tests send none.
        origin = request.headers.get("origin")
        if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
            allowed = {request.headers.get("host"), urllib.parse.urlsplit(settings.PUBLIC_BASE_URL).netloc}
            if urllib.parse.urlsplit(origin).netloc not in allowed - {None, ""}:
                return PlainTextResponse("cross-origin request refused", status_code=403)
        return await call_next(request)

    auth.install(app, users_file or auth.USERS_FILE, STATIC_DIR / "login.html")

    @app.post("/reports")
    def create_report(
        request: Request,
        complaint: str = Form(""),
        video: UploadFile | None = File(None),
        steps_json: str | None = Form(None),
        minimise: bool = Form(True),
        agent: str | None = Form(None),
    ):
        if auth.is_anonymous(request):  # customers send a recording or a description, nothing else
            steps_json = agent = None
        has_video = video is not None and bool(video.filename)
        steps = _parse_steps(steps_json) if steps_json and steps_json.strip() else None
        complaint = (complaint or "").strip()
        source = "steps_json" if steps else "video"
        if not has_video and steps is None:
            if not complaint:
                raise HTTPException(400, "upload a screen recording, describe the problem, or both")
            # description only (customer page): turn the written description into steps, like a hotline call
            from abp.pipeline.hotline import extract_report
            try:
                complaint, steps, _raw = extract_report([{"role": "caller", "text": complaint}])
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(422, f"couldn't work out the steps from the description: {exc}") from exc
            source = "description"
        complaint = complaint or (steps.summary if steps else "") or "Customer screen recording (no description)"

        opts = RunOptions(minimise=minimise, agent=(agent or "").strip() or None)
        job = store.create(complaint, opts, source=source)

        video_path = None
        if has_video and steps is None:
            ext = Path(video.filename).suffix.lower()
            ext = ext if ext in VIDEO_EXTS else ".mp4"
            video_path = store.job_dir(job.id) / f"input{ext}"
            with video_path.open("wb") as f:
                shutil.copyfileobj(video.file, f)
            store.event(job.id, "info", f"Saved recording ({video_path.stat().st_size / 1e6:.1f} MB)")
        store.start(job.id, run_job, job.id, video_path, steps, opts, store)
        return {"job_id": job.id, "track": store.track_token(job.id)}

    @app.get("/reports")
    def list_reports():
        return store.list()

    @app.get("/reports/{job_id}")
    def get_report(job_id: str):
        snap = store.snapshot(job_id)
        if snap is None:
            raise HTTPException(404, "no such report")
        return snap

    # ---- what a customer may see of their own report (static/report.html)
    def _tracked(token: str):
        job_id = token.partition(".")[0]
        expected = store.track_token(job_id)
        if not expected or not hmac.compare_digest(expected.encode(), token.encode()):
            raise HTTPException(404, "no such report")
        return store.get(job_id)

    @app.get("/track/{token}")
    def track(token: str):
        job = _tracked(token)
        t = job.ticket
        number = re.search(r"tickets/(\d+)", (t.ticket_url if t else None) or "")
        return {"stage": job.stage, "reply": t.reply if t else None, "reference": number.group(1) if number else None,
                "voice_note": bool(t and t.reply_audio)}

    @app.get("/track/{token}/reply.mp3")
    def track_voice_note(token: str):
        job = _tracked(token)
        path = store.job_dir(job.id) / "reply.mp3"
        if not (job.ticket and job.ticket.reply_audio and path.is_file()):
            raise HTTPException(404, "no voice note")
        return FileResponse(path, media_type="audio/mpeg")

    @app.put("/reports/{job_id}/steps")
    def put_steps(job_id: str, body: dict | list = Body(...)):
        if not store.exists(job_id):
            raise HTTPException(404, "no such report")
        if store.is_running(job_id):
            raise HTTPException(409, "report is still running")
        steps = _parse_steps(body)
        store.update(job_id, steps=steps)
        store.event(job_id, "info", f"Steps edited ({len(steps.steps)} steps)")
        return store.snapshot(job_id)

    @app.post("/reports/{job_id}/rerun")
    def rerun(job_id: str):
        job = store.get(job_id)
        if job is None:
            raise HTTPException(404, "no such report")
        if store.is_running(job_id):
            raise HTTPException(409, "report is still running")
        if job.steps is None:
            raise HTTPException(400, "report has no steps to replay")
        store.reset_for_rerun(job_id, job.steps)
        opts = store.opts(job_id)
        store.start(job_id, run_job, job_id, None, job.steps, opts, store)
        return {"job_id": job_id}

    # ---- [6] propose fix -> GitHub PR -> verified by H; re-check on the live shop (pipeline/fixer.py)
    side_threads: dict[str, threading.Thread] = {}

    def _busy(key: str) -> bool:
        t = side_threads.get(key)
        return bool(t and t.is_alive())

    def _recorder(job_id: str, field: str, label: str):
        last = {"status": None}

        def rec(d: dict) -> None:
            store.update(job_id, **{field: d})
            st = d.get("status")
            if st != last["status"]:
                last["status"] = st
                store.event(job_id, "warning" if st in ("failed", "not_verified", "error") else "info",
                            f"{label}: {st}" + (f" — {d.get('pr_url')}" if d.get("pr_url") else "")
                            + (f" ({d.get('error')})" if d.get("error") else ""))
        return rec

    def _reproduced(job) -> bool:
        from abp.pipeline.runner import verdict_of
        return verdict_of(job) == "reproduced"

    @app.post("/reports/{job_id}/fix", status_code=202)
    def propose_fix_ep(job_id: str):
        job = store.get(job_id)
        if job is None:
            raise HTTPException(404, "no such report")
        if not _reproduced(job):
            raise HTTPException(409, "only reproduced bugs can get a fix")
        if _busy(f"fix:{job_id}"):
            raise HTTPException(409, "a fix is already being written for this report")
        from abp.pipeline.fixer import propose_fix
        t = threading.Thread(target=propose_fix, args=(store.job_dir(job_id),),
                             kwargs={"on_update": _recorder(job_id, "fix", "Fix")}, daemon=True,
                             name=f"fix-{job_id}")
        side_threads[f"fix:{job_id}"] = t
        t.start()
        return {"job_id": job_id, "status": "writing"}

    @app.post("/reports/{job_id}/recheck", status_code=202)
    def recheck_ep(job_id: str):
        job = store.get(job_id)
        if job is None:
            raise HTTPException(404, "no such report")
        if not _reproduced(job) or job.steps is None:
            raise HTTPException(409, "only reproduced bugs with steps can be re-checked")
        if _busy(f"recheck:{job_id}"):
            raise HTTPException(409, "a re-check is already running for this report")
        from abp.pipeline.fixer import recheck
        t = threading.Thread(target=recheck, args=(store.job_dir(job_id),),
                             kwargs={"on_update": _recorder(job_id, "recheck", "Live re-check")}, daemon=True,
                             name=f"recheck-{job_id}")
        side_threads[f"recheck:{job_id}"] = t
        t.start()
        return {"job_id": job_id, "status": "running"}

    @app.get("/config")
    def config(request: Request):
        return {
            "user": request.state.user,
            "hai": bool(settings.HAI_API_KEY),
            "vlm": bool(settings.VLM_API_KEY),
            "zendesk": zendesk_configured(),
            "incidentio": bool(settings.INCIDENTIO_API_KEY),
            "elevenlabs": bool(settings.ELEVENLABS_API_KEY),
            "fix": bool(settings.FIX_REPO),
            "mock": _truthy(settings.REPLAY_MOCK),
            "shop_url": settings.SHOP_URL,
            "h_view_base": "https://platform" + (".eu" if ".eu." in (settings.H_BASE_URL or "") else "") + ".hcompany.ai",
            "agent": settings.H_AGENT,
            "agent_fallback": settings.H_AGENT_FALLBACK,
            "public_base_url": bool(settings.PUBLIC_BASE_URL),
        }

    zd_state: dict[str, str] = {}

    @app.get("/zendesk/connect", include_in_schema=False)
    def zendesk_connect():
        """Start Zendesk OAuth (authorization-code): the user clicks Allow once on Zendesk's own page."""
        from abp.pipeline.tickets import zendesk_base
        if not (settings.ZENDESK_SUBDOMAIN and settings.ZENDESK_CLIENT_ID):
            raise HTTPException(400, "set ZENDESK_SUBDOMAIN and ZENDESK_CLIENT_ID first")
        zd_state["state"] = secrets.token_urlsafe(16)
        q = urllib.parse.urlencode({"response_type": "code", "client_id": settings.ZENDESK_CLIENT_ID,
                                    "redirect_uri": ZD_REDIRECT, "scope": ZD_SCOPE, "state": zd_state["state"]})
        return RedirectResponse(f"{zendesk_base()}/oauth/authorizations/new?{q}")

    @app.get("/zendesk/callback", include_in_schema=False)
    def zendesk_callback(code: str = "", state: str = "", error: str = "", error_description: str = ""):
        import httpx
        from abp.pipeline.tickets import zendesk_base
        if error:
            return HTMLResponse(f"<h2>Zendesk said: {html.escape(error)}</h2><p>{html.escape(error_description)}</p>",
                                status_code=400)
        if not code or state != zd_state.pop("state", None):
            raise HTTPException(400, "missing code or state mismatch; start again at /zendesk/connect")
        r = httpx.post(f"{zendesk_base()}/oauth/tokens", timeout=20, json={
            "grant_type": "authorization_code", "code": code, "client_id": settings.ZENDESK_CLIENT_ID,
            "client_secret": settings.ZENDESK_CLIENT_SECRET, "redirect_uri": ZD_REDIRECT, "scope": ZD_SCOPE})
        if r.status_code >= 300 or "access_token" not in r.json():
            return HTMLResponse(f"<h2>Token exchange failed (HTTP {r.status_code})</h2><pre>{html.escape(r.text[:400])}</pre>",
                                status_code=502)
        _set_env("ZENDESK_OAUTH_TOKEN", r.json()["access_token"])
        return HTMLResponse("<h2>Zendesk connected ✓</h2><p>Token saved to .env. <a href='/'>Back to the dashboard</a></p>")

    # voice hotline: GET /hotline, /hotline/config, POST /hotline/start|turn|end (see pipeline/hotline.py)
    from abp.pipeline.hotline import register_routes as _hotline_routes
    _hotline_routes(app, store, STATIC_DIR)

    @app.get("/report", include_in_schema=False)
    def customer_page():  # customer-facing: call the hotline, or send a recording and/or a description
        return FileResponse(STATIC_DIR / "report.html", headers={"Cache-Control": "no-store"})

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/runs", StaticFiles(directory=runs_dir), name="runs")
    STATIC_DIR.mkdir(exist_ok=True)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
