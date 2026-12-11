"""[4] Minimise: one round of leave-one-out over the repro steps.

For each step i, replay all steps except i (renumbered) in parallel (ThreadPoolExecutor, capped at
MINIMISE_WORKERS, default 4, and at the
org's free H session slots). Step i is *necessary* if the bug no longer reproduces without it, or
if that trial errored / did not complete (conservative). No fallback agent is used here.

Choices:
  * Step 1 is not tested (and always kept) when it is a `navigate` to the start path: every replay
    starts from a fresh visit to start_path anyway, so removing it can only ever "pass" and would
    waste a replay credit; keeping it makes the ticket read naturally ("1. Go to /").
  * The LAST step (unless it is a `wait`) is not tested and always kept: it is where the customer saw
    the bug (recordings stop at the symptom). Measured on real H: with it removed, the agent still
    "completed" the flow by clicking Checkout, so the trial falsely passed and the verify run then
    discarded the whole result (13 -> 13). Keeping it also saves one replay.
  * One round only: two steps that are each individually redundant (e.g. duplicates) might be
    jointly needed. So, if anything was removed, the minimal set is replayed once more
    (`verify=True`); if it does not reproduce, the full original steps are returned.
    The verification run is recorded in `trials` as {"removed": [ns...], "verify": true, ...} and
    is not reported through on_progress.
  * Trials run in strict mode (no complaint, "do only these steps") so the agent cannot fill in
    removed steps from context. Each trial's browser is run-tagged, so its server 500s are its own.
  * Oracle: if the baseline replay produced server 500s, a trial reproduces iff it hits a 500 with
    the same signature (path + exception text up to the first comma/digit). Otherwise the strict
    agent verdict against the baseline's observed symptom is used.
  * `necessary` steps are renumbered 1..k (frames preserved). Original numbers of the kept steps
    are written to minimal.json as "kept_original_n".
"""
from __future__ import annotations

import json
import re
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

from abp.pipeline.config import settings
from abp.pipeline.models import MinimiseOutcome, ReproSteps, Step

log = logging.getLogger(__name__)


def _renumber(steps: list[Step]) -> list[Step]:
    return [s.model_copy(update={"n": i}) for i, s in enumerate(steps, 1)]


def _norm_path(p: str | None) -> str:
    p = (p or "/").strip()
    if "://" in p:
        p = "/" + p.split("://", 1)[1].partition("/")[2]
    return "/" + p.strip("/")


def _skippable(steps: ReproSteps, idx: int) -> bool:
    s = steps.steps[idx]
    if idx == len(steps.steps) - 1 and idx > 0 and s.action != "wait":
        return True  # the step where the customer saw the bug: always kept (see module doc)
    return idx == 0 and s.action == "navigate" and _norm_path(s.value or s.target) == _norm_path(steps.start_path)


def _subset(steps: ReproSteps, keep: list[int]) -> ReproSteps:
    return steps.model_copy(update={"steps": _renumber([steps.steps[i] for i in keep])})


def _free_session_slots(default: int) -> int:
    """Cap parallelism at the org's free H session slots (free plan: limit=3); extra sessions would
    sit in the platform queue and eat into each trial's timeout. Mock mode / errors -> default."""
    from abp.pipeline.replay import _is_mock, _make_client
    if _is_mock() or not settings.HAI_API_KEY:
        return default
    try:
        client = _make_client()
        try:
            q = client.sessions.get_session_quota()
        finally:
            client.close()
        avail = getattr(q, "available", None)
        return max(1, int(avail if avail is not None else getattr(q, "limit", default)))
    except Exception as exc:
        log.warning("could not read session quota: %s", exc)
        return default


def _sig(e) -> tuple[str, str]:
    """(path, exception text without the variable bits): 'ValueError: payment amount must be positive'."""
    return (e.path, re.split(r"[,\d]", e.error or "", maxsplit=1)[0].strip())


def _oracle(baseline):
    sigs = {_sig(e) for e in (baseline.server_errors if baseline else [])}

    def still_reproduces(outcome) -> bool:
        if outcome.status != "completed":
            return False
        if sigs:
            return any(_sig(e) in sigs for e in outcome.server_errors)
        r = outcome.result
        return r.reproduced and not r.expected_behavior
    return still_reproduces, sigs


def _with_symptom(steps: ReproSteps, baseline) -> ReproSteps:
    """Trials judge the symptom the baseline replay actually observed, not the customer's wording."""
    if not baseline:
        return steps
    r = baseline.result
    return steps.model_copy(update={"actual": r.observed or steps.actual,
                                    "error_text": r.error_text or steps.error_text})


def minimise(steps: ReproSteps, complaint: str, job_dir: Path | None = None,
             on_progress: Callable[[dict], None] | None = None, max_workers: int | None = None,
             verify: bool = True, baseline=None) -> MinimiseOutcome:
    """baseline: the full-steps ReplayOutcome that reproduced the bug (defines the oracle)."""
    from abp.pipeline.replay import replay  # late import: keeps module import cheap

    still_reproduces, sigs = _oracle(baseline)
    steps = _with_symptom(steps, baseline)
    if sigs:
        log.info("minimise oracle: server error signature %s", sorted(sigs))

    n = len(steps.steps)
    job_dir = Path(job_dir) if job_dir is not None else None
    try:
        workers = int(max_workers or settings.MINIMISE_WORKERS or 4)
    except ValueError:
        workers = 4
    workers = max(1, min(workers, _free_session_slots(workers)))

    candidates = [i for i in range(n) if not _skippable(steps, i)] if n > 1 else []
    total = len(candidates)
    necessary_idx = set(range(n)) - set(candidates)       # untested steps are kept
    trials: list[dict] = []
    done = removed_count = 0

    def run_trial(i: int) -> dict:
        orig_n = steps.steps[i].n
        sub = _subset(steps, [j for j in range(n) if j != i])
        tdir = job_dir / "minimise" / f"without_{orig_n:02d}" if job_dir else None
        t0 = time.time()
        try:
            out = replay(sub, complaint, job_dir=tdir, on_status=None, fallback=False, strict=True)
            return {"removed": orig_n, "reproduced": still_reproduces(out), "status": out.status,
                    "agent_said": out.result.reproduced,
                    "session_id": out.session_id, "observed": out.result.observed[:300],
                    "duration_s": round(time.time() - t0, 1)}
        except Exception as exc:  # errored trial -> treat the step as necessary
            log.exception("minimise trial without step %s failed", orig_n)
            return {"removed": orig_n, "reproduced": False, "status": "error",
                    "error": f"{type(exc).__name__}: {exc}", "duration_s": round(time.time() - t0, 1)}

    if candidates:
        with ThreadPoolExecutor(max_workers=min(workers, total), thread_name_prefix="minimise") as pool:
            futs = {pool.submit(run_trial, i): i for i in candidates}
            for fut in as_completed(futs):
                i = futs[fut]
                trial = fut.result()
                trials.append(trial)
                done += 1
                if trial["reproduced"]:
                    removed_count += 1          # step i is not needed
                else:
                    necessary_idx.add(i)
                if on_progress is not None:
                    try:
                        on_progress({"done": done, "total": total, "removed": trial["removed"],
                                     "reproduced": trial["reproduced"]})
                    except Exception:
                        log.exception("on_progress callback raised")

    trials.sort(key=lambda t: t["removed"])
    keep = sorted(necessary_idx)

    if verify and len(keep) < n:
        dropped = [steps.steps[i].n for i in range(n) if i not in necessary_idx]
        sub = _subset(steps, keep)
        tdir = job_dir / "minimise" / "verify" if job_dir else None
        try:
            out = replay(sub, complaint, job_dir=tdir, on_status=None, fallback=False, strict=True)
            ok = still_reproduces(out)
            trials.append({"removed": dropped, "verify": True, "reproduced": ok, "status": out.status,
                           "session_id": out.session_id, "observed": out.result.observed[:300]})
        except Exception as exc:
            ok = False
            trials.append({"removed": dropped, "verify": True, "reproduced": False, "status": "error",
                           "error": f"{type(exc).__name__}: {exc}"})
        if not ok:
            log.warning("minimal step set did not reproduce on verification; keeping all steps")
            keep = list(range(n))

    outcome = MinimiseOutcome(original_count=n, necessary=_renumber([steps.steps[i] for i in keep]),
                              trials=trials)
    if job_dir is not None:
        try:
            job_dir.mkdir(parents=True, exist_ok=True)
            data = outcome.model_dump()
            data["kept_original_n"] = [steps.steps[i].n for i in keep]
            (job_dir / "minimal.json").write_text(json.dumps(data, indent=2))
        except Exception:
            log.exception("could not write minimal.json")
    return outcome
