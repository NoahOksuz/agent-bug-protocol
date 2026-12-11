"""Background job runner + thread-safe, disk-persisted job store.

Flow (run_job):  keyframes -> steps -> replay -> tickets -> minimise (only if reproduced; appended to the ticket) -> done
Any exception -> stage="error" (+ message, traceback in events). Stage modules are imported lazily so a
half-written module never stops the server from starting; an import failure becomes a clear job error.

Persistence: runs/<id>/job.json = Job.model_dump() + {"events": [...], "meta": {...}} on every update.
`Job.model_validate` ignores the extra keys, so job.json stays a valid Job document.
"""
from __future__ import annotations

import copy
import importlib
import json
import os
import secrets
import threading
import time
import traceback
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from abp.pipeline.config import RUNS_DIR, settings
from abp.pipeline.models import Job, ReproSteps

TERMINAL = ("done", "error")
MAX_EVENTS = 400
PIPELINE_STAGES = ("keyframes", "steps", "replay", "tickets", "minimise")


@dataclass
class RunOptions:
    minimise: bool = True
    agent: str | None = None

    @classmethod
    def from_dict(cls, d: dict | None) -> "RunOptions":
        d = d or {}
        return cls(minimise=bool(d.get("minimise", True)), agent=d.get("agent") or None)


class StageImportError(RuntimeError):
    pass


def _jsonable(obj: Any) -> Any:
    """Round-trip through JSON so whatever a stage hands us is safe to persist/serve."""
    return json.loads(json.dumps(obj, default=str))


# --------------------------------------------------------------------------------------------
# Job store
# --------------------------------------------------------------------------------------------
class JobStore:
    def __init__(self, runs_dir: Path = RUNS_DIR):
        self.runs_dir = Path(runs_dir)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._jobs: dict[str, Job] = {}
        self._events: dict[str, list[dict]] = {}
        self._meta: dict[str, dict] = {}
        self._threads: dict[str, threading.Thread] = {}

    # ---- paths / ids -------------------------------------------------------------------------
    def job_dir(self, job_id: str) -> Path:
        return self.runs_dir / job_id

    def new_id(self) -> str:
        while True:
            jid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
            if jid not in self._jobs and not self.job_dir(jid).exists():
                return jid

    # ---- create / load -----------------------------------------------------------------------
    def create(self, complaint: str, opts: RunOptions, source: str) -> Job:
        with self._lock:
            jid = self.new_id()
            self.job_dir(jid).mkdir(parents=True, exist_ok=True)
            job = Job(id=jid, complaint=complaint, created_at=time.time())
            self._jobs[jid] = job
            self._events[jid] = []
            self._meta[jid] = {"track": f"{jid}.{secrets.token_urlsafe(24)}", "source": source, "opts": asdict(opts), "stage_times": {},
                               "minimise_progress": None, "failed_stage": None, "runs": 1}
            self._append(jid, "stage", "Report received", stage="queued")
            self._persist(jid)
            return job.model_copy(deep=True)

    def load_all(self) -> int:
        """Load runs/*/job.json. Jobs that were mid-flight when the server died are marked error."""
        n = 0
        with self._lock:
            for path in sorted(self.runs_dir.glob("*/job.json")):
                try:
                    data = json.loads(path.read_text())
                    job = Job.model_validate(data)
                except Exception:
                    continue
                self._jobs[job.id] = job
                self._events[job.id] = list(data.get("events") or [])
                meta = data.get("meta") or {}
                meta.setdefault("stage_times", {})
                meta.setdefault("opts", {})
                self._meta[job.id] = meta
                if job.stage not in TERMINAL:
                    meta["failed_stage"] = job.stage
                    job.error = f"Interrupted: server restarted during '{job.stage}' stage"
                    job.stage = "error"
                    self._append(job.id, "error", job.error, stage="error")
                    self._persist(job.id)
                n += 1
        return n

    # ---- reads -------------------------------------------------------------------------------
    def track_token(self, job_id: str) -> str | None:
        with self._lock:
            return self._meta.get(job_id, {}).get("track")

    def exists(self, job_id: str) -> bool:
        return job_id in self._jobs

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.model_copy(deep=True) if job else None

    def opts(self, job_id: str) -> RunOptions:
        with self._lock:
            return RunOptions.from_dict(self._meta.get(job_id, {}).get("opts"))

    def snapshot(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            out = job.model_dump(mode="json")
            out["events"] = copy.deepcopy(self._events.get(job_id, []))
            meta = copy.deepcopy(self._meta.get(job_id, {}))
            meta["running"] = self.is_running(job_id)
            out["meta"] = meta
            return out

    def list(self) -> list[dict]:
        with self._lock:
            rows = [{"id": j.id, "complaint": j.complaint, "stage": j.stage, "created_at": j.created_at,
                     "verdict": verdict_of(j), "source": self._meta.get(j.id, {}).get("source"),
                     "steps": len(j.steps.steps) if j.steps else None}
                    for j in self._jobs.values()]
        return sorted(rows, key=lambda r: r["created_at"], reverse=True)

    def is_running(self, job_id: str) -> bool:
        t = self._threads.get(job_id)
        return bool(t and t.is_alive())

    # ---- writes ------------------------------------------------------------------------------
    def update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs[job_id]
            for k, v in fields.items():
                setattr(job, k, v)
            # re-validate so dict payloads become models and bad data fails loudly here
            self._jobs[job_id] = Job.model_validate(job.model_dump())
            self._persist(job_id)

    def mutate(self, job_id: str, fn: Callable[[Job, dict], None]) -> None:
        with self._lock:
            fn(self._jobs[job_id], self._meta[job_id])
            self._persist(job_id)

    def event(self, job_id: str, kind: str, message: str, **data: Any) -> None:
        with self._lock:
            self._append(job_id, kind, message, **data)
            self._persist(job_id)

    def set_stage(self, job_id: str, stage: str, message: str | None = None) -> None:
        now = time.time()
        with self._lock:
            job = self._jobs[job_id]
            times = self._meta[job_id].setdefault("stage_times", {})
            prev = times.get(job.stage)
            if prev and not prev.get("end"):
                prev["end"] = now
            job.stage = stage  # type: ignore[assignment]
            if stage in PIPELINE_STAGES:
                times[stage] = {"start": now}
            self._append(job_id, "stage", message or f"Stage: {stage}", stage=stage)
            self._persist(job_id)

    def skip_stage(self, job_id: str, stage: str, reason: str) -> None:
        with self._lock:
            self._meta[job_id].setdefault("stage_times", {})[stage] = {"skipped": reason}
            self._append(job_id, "stage", f"Skipped {stage}: {reason}", stage=stage)
            self._persist(job_id)

    def replay_status(self, job_id: str, status: dict) -> None:
        status = _jsonable(status or {})
        status.setdefault("ts", time.time())
        with self._lock:
            job = self._jobs[job_id]
            job.replay_status = status
            last = next((e for e in reversed(self._events[job_id]) if e.get("kind") == "replay"), None)
            msg = str(status.get("message") or status.get("status") or "")
            if msg and not (last and last.get("message") == msg and last.get("status") == status.get("status")):
                self._append(job_id, "replay", msg, status=status.get("status"),
                             screenshot=status.get("screenshot"), ts=status.get("ts"))
            self._persist(job_id)

    def minimise_progress(self, job_id: str, progress: dict) -> None:
        progress = _jsonable(progress or {})
        with self._lock:
            self._meta[job_id]["minimise_progress"] = progress
            if progress.get("done") is not None:
                self._append(job_id, "minimise",
                             f"Trial {progress.get('done')}/{progress.get('total')}: without step "
                             f"{progress.get('removed')} -> "
                             f"{'still reproduces (step not needed)' if progress.get('reproduced') else 'bug gone (step needed)'}",
                             **progress)
            self._persist(job_id)

    def fail(self, job_id: str, exc: BaseException, tb: str) -> None:
        with self._lock:
            job = self._jobs[job_id]
            meta = self._meta[job_id]
            meta["failed_stage"] = job.stage if job.stage not in TERMINAL else meta.get("failed_stage")
            times = meta.setdefault("stage_times", {})
            cur = times.get(job.stage)
            if cur and not cur.get("end"):
                cur["end"] = time.time()
                cur["error"] = True
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage = "error"
            self._append(job_id, "error", job.error, stage="error", traceback=tb)
            self._persist(job_id)

    def reset_for_rerun(self, job_id: str, steps: ReproSteps) -> None:
        with self._lock:
            job = self._jobs[job_id]
            meta = self._meta[job_id]
            job.steps = steps
            job.replay = job.minimise = job.ticket = None
            job.error = None
            job.replay_status = {}
            job.stage = "queued"
            times = meta.setdefault("stage_times", {})
            for st in ("replay", "minimise", "tickets"):
                times.pop(st, None)
            for st in ("keyframes", "steps"):  # vision failed earlier -> steps now written by hand
                if (times.get(st) or {}).get("error") or not (times.get(st) or {}).get("end"):
                    if not (times.get(st) or {}).get("skipped"):
                        times[st] = {"skipped": "steps were edited by hand"}
            meta["minimise_progress"] = None
            meta["failed_stage"] = None
            meta["runs"] = int(meta.get("runs", 1)) + 1
            self._append(job_id, "stage", f"Re-running from replay (run #{meta['runs']}) with "
                                          f"{len(steps.steps)} steps", stage="queued")
            self._persist(job_id)

    def start(self, job_id: str, target: Callable, *args: Any) -> bool:
        with self._lock:
            if self.is_running(job_id):
                return False
            t = threading.Thread(target=target, args=args, name=f"job-{job_id}", daemon=True)
            self._threads[job_id] = t
            t.start()
            return True

    def wait(self, job_id: str, timeout: float | None = None) -> None:
        t = self._threads.get(job_id)
        if t:
            t.join(timeout)

    # ---- internals (call with lock held) -----------------------------------------------------
    def _append(self, job_id: str, kind: str, message: str, **data: Any) -> None:
        ev = {"ts": data.pop("ts", None) or time.time(), "kind": kind, "message": message}
        ev.update({k: v for k, v in data.items() if v is not None})
        events = self._events.setdefault(job_id, [])
        events.append(_jsonable(ev))
        if len(events) > MAX_EVENTS:
            del events[: len(events) - MAX_EVENTS]

    def _persist(self, job_id: str) -> None:
        d = self.job_dir(job_id)
        d.mkdir(parents=True, exist_ok=True)
        data = self._jobs[job_id].model_dump(mode="json")
        data["events"] = self._events.get(job_id, [])
        data["meta"] = self._meta.get(job_id, {})
        tmp = d / f".job.json.{threading.get_ident()}.tmp"
        tmp.write_text(json.dumps(data, indent=2, default=str))
        os.replace(tmp, d / "job.json")


def verdict_of(job: Job) -> str | None:
    if job.ticket:
        return job.ticket.verdict
    if job.replay:
        r = job.replay.result
        return "not_a_bug" if r.expected_behavior else ("reproduced" if r.reproduced else "not_reproduced")
    return None


_store: JobStore | None = None
_store_lock = threading.Lock()


def get_store() -> JobStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = JobStore(RUNS_DIR)
            _store.load_all()
        return _store


# --------------------------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------------------------
def _load(module: str, attr: str) -> Callable:
    try:
        mod = importlib.import_module(module)
    except Exception as exc:  # SyntaxError, ImportError, missing deps, ...
        raise StageImportError(f"stage module '{module}' failed to import: "
                               f"{type(exc).__name__}: {exc}") from exc
    fn = getattr(mod, attr, None)
    if not callable(fn):
        raise StageImportError(f"stage module '{module}' has no callable '{attr}'")
    return fn


def _memory(hook: str, store: JobStore, job_id: str) -> None:
    """abp.pipeline.memory hooks are optional: any failure is a warning event, never a job error."""
    try:
        getattr(importlib.import_module("abp.pipeline.memory"), hook)(store, job_id)
    except Exception as exc:  # noqa: BLE001
        store.event(job_id, "warning", f"Bug memory {hook} skipped — {type(exc).__name__}: {exc}")


def _auto_fix(store: JobStore, job_id: str) -> None:
    """Start pipeline.fixer.propose_fix in its own thread (never blocks or fails the job)."""
    try:
        propose_fix = _load("abp.pipeline.fixer", "propose_fix")
    except StageImportError as exc:
        store.event(job_id, "warning", f"Auto-fix skipped — {exc}")
        return
    last = {"s": None}

    def rec(fix: dict) -> None:
        store.update(job_id, fix=fix)
        if fix.get("status") != last["s"]:
            last["s"] = fix.get("status")
            store.event(job_id, "info", f"Fix: {last['s']}" + (f" — {fix['pr_url']}" if fix.get("pr_url") else ""))

    store.event(job_id, "info", "FIX_AUTO: H Holo4 is writing a fix (GitHub PR + H verification)")
    threading.Thread(target=propose_fix, args=(store.job_dir(job_id),), kwargs={"on_update": rec},
                     daemon=True, name=f"fix-{job_id}").start()


def run_job(job_id: str, video_path: Path | str | None, steps: ReproSteps | None,
            opts: RunOptions | None = None, store: JobStore | None = None) -> None:
    store = store or get_store()
    opts = opts or RunOptions()
    job_dir = store.job_dir(job_id)
    try:
        job = store.get(job_id)
        if job is None:
            raise KeyError(f"unknown job {job_id}")
        complaint = job.complaint

        # ---- [1] keyframes + [2] steps --------------------------------------------------------
        if steps is None:
            if video_path is None:
                raise ValueError("need either a video or steps_json")
            store.set_stage(job_id, "keyframes", "Extracting keyframes from the recording")
            extract_keyframes = _load("abp.pipeline.keyframes", "extract_keyframes")
            keyframes = extract_keyframes(Path(video_path), job_dir)
            store.update(job_id, keyframes=keyframes)
            store.event(job_id, "info", f"Kept {len(keyframes)} keyframes")

            store.set_stage(job_id, "steps", "Vision model is reading the frames")
            extract_steps = _load("abp.pipeline.steps", "extract_steps")
            steps = extract_steps(job_dir, keyframes, complaint)
            store.update(job_id, steps=steps)
            store.event(job_id, "info", f"Extracted {len(steps.steps)} repro steps: {steps.summary}")
        else:
            store.update(job_id, steps=steps)
            times = (store.snapshot(job_id) or {}).get("meta", {}).get("stage_times", {})
            for st, why in (("keyframes", "steps were provided"), ("steps", "steps were provided")):
                t = times.get(st) or {}
                if not (t.get("end") or t.get("skipped")):
                    store.skip_stage(job_id, st, why)
        steps = ReproSteps.model_validate(steps.model_dump() if hasattr(steps, "model_dump") else steps)
        keyframes = store.get(job_id).keyframes
        _memory("check_known", store, job_id)  # known-bug memory (Cognee / fallback); never fatal

        # ---- [3] replay -----------------------------------------------------------------------
        store.set_stage(job_id, "replay", f"H agent replaying {len(steps.steps)} steps on the shop")
        replay = _load("abp.pipeline.replay", "replay")
        outcome = replay(steps, complaint, job_dir=job_dir,
                         on_status=lambda s: store.replay_status(job_id, s),
                         agent=opts.agent, shop_url=settings.SHOP_URL or None)
        store.update(job_id, replay=outcome)
        r = store.get(job_id).replay.result
        verdict = "Not a bug (expected behaviour)" if r.expected_behavior else (
            "Bug reproduced" if r.reproduced else "Could not reproduce")
        store.event(job_id, "verdict", f"{verdict}: {r.observed}")
        _memory("confirm_known", store, job_id)  # exact error-signature match vs past reports

        # ---- [4] tickets: filed right after the verdict; minimise appends to it later -------
        store.set_stage(job_id, "tickets", "Filing ticket, incident and customer reply")
        file_ticket = _load("abp.pipeline.tickets", "file_ticket")
        ticket = file_ticket(job_dir, complaint, steps, store.get(job_id).replay, minimal=None,
                             keyframes=keyframes or None,
                             public_base_url=settings.PUBLIC_BASE_URL or None,
                             **({"known_issue": ki} if (ki := store.get(job_id).known_issue) else {}))
        store.update(job_id, ticket=ticket)
        t = store.get(job_id).ticket
        store.event(job_id, "info", f"Ticket filed ({t.verdict}, severity {t.severity})"
                    + (f" — {t.ticket_url}" if t.ticket_url else ""))
        # ---- [6] optional: FIX_AUTO=1 -> Holo4 fix -> GitHub PR -> H verification, in the background
        minimal = None
        reproduced = r.reproduced and not r.expected_behavior
        if reproduced and t.verdict == "reproduced" and \
                str(settings.FIX_AUTO).strip().lower() in ("1", "true", "yes", "on"):
            _auto_fix(store, job_id)
        # ---- [5] minimise: after the ticket, so nobody waits ~6 min for it --------------------
        if not reproduced:
            store.skip_stage(job_id, "minimise", "not a bug (expected behaviour)" if r.expected_behavior
                             else "bug not reproduced")
        elif not opts.minimise:
            store.skip_stage(job_id, "minimise", "disabled for this report")
        elif len(steps.steps) <= 1:
            store.skip_stage(job_id, "minimise", "only one step")
        else:
            store.set_stage(job_id, "minimise", "Finding the shortest repro (leave-one-out)")
            try:
                minimise = _load("abp.pipeline.minimise", "minimise")
                minimal = minimise(steps, complaint, job_dir=job_dir,
                                   on_progress=lambda p: store.minimise_progress(job_id, p),
                                   baseline=outcome)
                store.update(job_id, minimise=minimal)
                minimal = store.get(job_id).minimise
                store.event(job_id, "info", f"Shortest repro: {len(minimal.necessary)} of "
                                            f"{minimal.original_count} steps")
            except Exception as exc:  # non-fatal: a ticket with the full steps is still valuable
                store.event(job_id, "warning", f"Minimise failed, filing with full steps — "
                                               f"{type(exc).__name__}: {exc}",
                            traceback=traceback.format_exc())
                store.mutate(job_id, lambda j, m: m["stage_times"].get("minimise", {}).update(error=True))
                minimal = None

        if minimal is not None and minimal.necessary and store.get(job_id).ticket:
            try:  # never fatal: the ticket already exists
                add_shortest_repro = _load("abp.pipeline.tickets", "add_shortest_repro")
                err = add_shortest_repro(job_dir, store.get(job_id).ticket, steps, minimal)
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"
            store.event(job_id, "warning" if err else "info",
                        f"Could not add shortest repro to the ticket — {err}" if err else
                        f"Shortest repro ({len(minimal.necessary)} steps) added to the ticket")
        _memory("remember_job", store, job_id)
        store.set_stage(job_id, "done", "Done")
    except Exception as exc:
        store.fail(job_id, exc, traceback.format_exc())
