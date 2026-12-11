"""Known-bug memory: "have we seen this bug before?" (optional, never fatal).

Backends
  * Cognee Cloud (hosted HTTP API) when COGNEE_API_KEY + COGNEE_BASE_URL are set:
      POST {base}/api/v1/add      multipart: datasetName + one text file per bug record
      POST {base}/api/v1/cognify  {"datasets": [name]}  (synchronous, ~5-10 s)
      POST {base}/api/v1/search   {"search_type": "CHUNKS", "query", "datasets", "top_k"}
    Auth header: X-Api-Key. CHUNKS hits carry the stored text plus a vector *distance* in `score`
    (lower = closer); a hit is a confident match when distance <= COGNEE_MATCH_DISTANCE (default 0.52;
    measured: same bug 0.30-0.47, different bug 0.57+, unrelated 0.85).
  * Fallback "similar-report matcher" (no Cognee): TF-IDF cosine over the complaints + step summaries of
    past reproduced jobs in runs/*/job.json. Labelled as such in events, so Cognee is never claimed
    when it did not run.
  * After the replay, an exact server-error signature match (path + exception text, same as
    pipeline.minimise._sig) against past jobs confirms or creates the match. Local, backend-agnostic.

Safety: Cognee is only used for the real runs dir (pipeline.config.RUNS_DIR), or for any runs dir when
COGNEE_DATASET is set explicitly, so test servers with scratch runs dirs never write to the shared
memory. BUG_MEMORY=0 turns the whole feature off.

Runner hooks (each takes (store, job_id), catches everything and logs a warning event):
    check_known    after steps, before replay  -> job.known_issue (+ "Known issue: ..." event)
    confirm_known  after replay                -> adds/creates the error-signature match
    remember_job   after tickets               -> stores the bug record (reproduced jobs only)

CLI:  uv run python -m abp.pipeline.memory backfill      # push past reproduced runs into Cognee
      uv run python -m abp.pipeline.memory search "I was charged delivery even though it said free"
"""
from __future__ import annotations

import json
import logging
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

from abp.pipeline.config import RUNS_DIR, settings

log = logging.getLogger(__name__)

DEFAULT_DATASET = "abp_bug_memory"
TIMEOUT = httpx.Timeout(20.0, read=120.0)
FALLBACK_LABEL = "similar-report matcher (Cognee not configured)"
FALLBACK_MIN_SIM = 0.30


# =========================================================================================
# config
# =========================================================================================
def _off() -> bool:
    return str(settings.BUG_MEMORY).strip().lower() in {"0", "false", "no", "off"}


def cognee_configured() -> bool:
    return bool(settings.COGNEE_API_KEY.strip() and settings.COGNEE_BASE_URL.strip())


def use_cognee(runs_dir: Path | None) -> bool:
    if not cognee_configured():
        return False
    if settings.COGNEE_DATASET.strip():
        return True
    try:
        return Path(runs_dir or RUNS_DIR).resolve() == RUNS_DIR.resolve()
    except Exception:  # noqa: BLE001
        return False


def dataset() -> str:
    return settings.COGNEE_DATASET.strip() or DEFAULT_DATASET


def max_distance() -> float:
    try:
        return float(settings.COGNEE_MATCH_DISTANCE or 0.52)
    except ValueError:
        return 0.52


def _base() -> str:
    return settings.COGNEE_BASE_URL.strip().rstrip("/")


def _headers() -> dict:
    return {"X-Api-Key": settings.COGNEE_API_KEY.strip()}


# =========================================================================================
# records
# =========================================================================================
def sig(e: Any) -> tuple[str, str]:
    """Same as pipeline.minimise._sig: (path, exception text up to the first comma/digit)."""
    path = e.get("path") if isinstance(e, dict) else e.path
    err = e.get("error") if isinstance(e, dict) else e.error
    return (path or "", re.split(r"[,\d]", err or "", maxsplit=1)[0].strip())


def ticket_id_of(url: str | None) -> int | None:
    m = re.search(r"/tickets/(\d+)", url or "")
    return int(m.group(1)) if m else None


def _g(d: Any, *keys: str) -> Any:
    for k in keys:
        if d is None:
            return None
        d = d.get(k) if isinstance(d, dict) else getattr(d, k, None)
    return d


def _as_dict(job: Any) -> dict:
    return job.model_dump(mode="json") if hasattr(job, "model_dump") else dict(job)


def record_text(job: Any) -> str:
    """Compact bug-memory document. Header line is machine-parsed back out of search hits."""
    d = _as_dict(job)
    steps = d.get("steps") or {}
    replay = d.get("replay") or {}
    ticket = d.get("ticket") or {}
    minimal = (d.get("minimise") or {}).get("necessary") or []
    sigs = sorted({" ".join(s).strip() for s in map(sig, replay.get("server_errors") or []) if s[1]})
    root = _g(d, "known_issue", "matched_job_id") or d["id"]
    fmt = lambda ss: "; ".join(f"{s.get('n')}. {s.get('action')} {s.get('target')}"  # noqa: E731
                               + (f" = {s.get('value')}" if s.get("value") else "") for s in ss)
    lines = [
        f"[ABP bug memory] job_id={d['id']} root_job_id={root} ticket_url={ticket.get('ticket_url') or '-'}",
        f"Customer complaint: {d.get('complaint', '').strip()}",
        f"Bug summary: {steps.get('summary', '')}",
        f"Expected: {steps.get('expected', '')}. Actual: {steps.get('actual', '')}",
        f"Verdict: {ticket.get('verdict') or '-'} (severity {ticket.get('severity') or '-'}). "
        f"Observed by replay agent: {_g(replay, 'result', 'observed') or '-'}",
        f"Error signature: {' | '.join(sigs) or 'none'}",
        f"Repro steps: {fmt(steps.get('steps') or [])}",
    ]
    if minimal:
        lines.append(f"Shortest repro: {fmt(minimal)}")
    return "\n".join(lines)[:3000]


def _parse_header(text: str) -> dict:
    m = re.search(r"job_id=(\S+) root_job_id=(\S+) ticket_url=(\S+)", text or "")
    if not m:
        return {}
    return {"job_id": m.group(1), "root": m.group(2), "ticket_url": None if m.group(3) == "-" else m.group(3)}


def past_jobs(runs_dir: Path, exclude: str | None = None) -> dict[str, dict]:
    """Finished, reproduced jobs on disk: id -> job.json dict."""
    out: dict[str, dict] = {}
    for p in sorted(Path(runs_dir).glob("*/job.json")):
        try:
            d = json.loads(p.read_text())
        except Exception:  # noqa: BLE001
            continue
        if d.get("id") == exclude or d.get("stage") != "done" or _g(d, "ticket", "verdict") != "reproduced":
            continue
        out[d["id"]] = d
    return out


def _root(jid: str, jobs: dict[str, dict]) -> str:
    seen = set()
    while jid in jobs and jid not in seen:
        seen.add(jid)
        nxt = _g(jobs[jid], "known_issue", "matched_job_id")
        if not nxt or nxt == jid:
            break
        jid = nxt
    return jid


def _known_issue(matched: str, jobs: dict[str, dict], *, source: str, similarity: float, explanation: str,
                 ticket_url: str | None = None) -> dict:
    root = _root(matched, jobs)
    rd = jobs.get(root) or jobs.get(matched) or {}
    url = _g(rd, "ticket", "ticket_url") or _g(jobs.get(matched), "ticket", "ticket_url") or ticket_url
    count = 1 + sum(1 for j in jobs if _root(j, jobs) == root)
    return {"matched_job_id": root, "matched_complaint": (rd.get("complaint") or "")[:300],
            "ticket_url": url, "ticket_id": ticket_id_of(url), "similarity": round(similarity, 3),
            "explanation": explanation, "count": max(count, 2), "source": source, "confirmed": False}


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def headline(ki: dict) -> str:
    tid = ki.get("ticket_id")
    where = f"ZD #{tid}" if tid else f"report {ki.get('matched_job_id')}"
    return f"Known issue: matches {where} — {_ordinal(int(ki.get('count') or 2))} report"


# =========================================================================================
# Cognee Cloud
# =========================================================================================
def _client(client: httpx.Client | None) -> httpx.Client:
    return client or httpx.Client(timeout=TIMEOUT, follow_redirects=True)


def cognee_add(texts: dict[str, str], *, client: httpx.Client | None = None) -> None:
    """texts: job_id -> record. One add (multipart files) + one synchronous cognify."""
    http = _client(client)
    try:
        files = [("data", (f"abp_{jid}.txt", t.encode(), "text/plain")) for jid, t in texts.items()]
        r = http.post(f"{_base()}/api/v1/add", data={"datasetName": dataset()}, files=files, headers=_headers())
        if r.status_code >= 300:
            raise RuntimeError(f"Cognee add HTTP {r.status_code}: {r.text[:200]}")
        r = http.post(f"{_base()}/api/v1/cognify", json={"datasets": [dataset()], "run_in_background": False},
                      headers=_headers())
        if r.status_code >= 300:
            raise RuntimeError(f"Cognee cognify HTTP {r.status_code}: {r.text[:200]}")
    finally:
        if client is None:
            http.close()


def cognee_search(query: str, *, top_k: int = 5, client: httpx.Client | None = None) -> list[dict]:
    """[{job_id, root, ticket_url, distance, text}] best first. Empty dataset -> []."""
    http = _client(client)
    try:
        r = http.post(f"{_base()}/api/v1/search", headers=_headers(), json={
            "search_type": "CHUNKS", "query": query[:2000], "datasets": [dataset()], "top_k": top_k})
        if r.status_code == 404 and ("NoDataError" in r.text or "not found" in r.text.lower()
                                     or "DatasetNotFound" in r.text):
            return []
        if r.status_code >= 300:
            raise RuntimeError(f"Cognee search HTTP {r.status_code}: {r.text[:200]}")
        body = r.json()
    finally:
        if client is None:
            http.close()
    hits = []
    groups = body if isinstance(body, list) else [body]
    for g in groups:
        results = g.get("search_result", []) if isinstance(g, dict) else []
        for h in results if isinstance(results, list) else []:
            if not isinstance(h, dict):
                continue
            meta = _parse_header(h.get("text", ""))
            if not meta.get("job_id"):
                m = re.match(r"abp_(.+)$", str(h.get("document_name") or ""))
                if not m:
                    continue
                meta = {"job_id": m.group(1), "root": m.group(1), "ticket_url": None}
            hits.append({**meta, "distance": float(h.get("score") if h.get("score") is not None else 1.0),
                         "text": h.get("text", "")})
    return sorted(hits, key=lambda h: h["distance"])


# =========================================================================================
# fallback: TF-IDF cosine
# =========================================================================================
_STOP = set("""a an and are as at be been but by can could did do does for from had has have i if in into is it
its just me my no not of on or our so that the their then there they this to was we were what when which while
who will with would you your it's i'm im got get said says say even though also very really please""".split())


def _tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9£$€]+", (text or "").lower()):
        if w in _STOP or len(w) < 2:
            continue
        for suf in ("ing", "ed", "es", "s"):
            if len(w) > 4 and w.endswith(suf):
                w = w[: -len(suf)]
                break
        out.append(w)
    return out


def _doc_text(d: dict) -> str:
    st = d.get("steps") or {}
    return " ".join([d.get("complaint") or "", st.get("summary") or "", st.get("actual") or ""])


def tfidf_rank(query: str, docs: dict[str, str]) -> list[tuple[str, float]]:
    toks = {k: Counter(_tokens(v)) for k, v in docs.items()}
    q = Counter(_tokens(query))
    n = len(toks) + 1
    df = Counter(t for c in [*toks.values(), q] for t in c)
    idf = {t: math.log((n + 1) / (df[t] + 1)) + 1 for t in df}

    def vec(c: Counter) -> dict:
        return {t: (1 + math.log(f)) * idf[t] for t, f in c.items()}

    def cos(a: dict, b: dict) -> float:
        num = sum(a[t] * b.get(t, 0.0) for t in a)
        den = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
        return num / den if den else 0.0

    qv = vec(q)
    return sorted(((k, cos(qv, vec(c))) for k, c in toks.items()), key=lambda kv: -kv[1])


# =========================================================================================
# lookup / confirm / remember (pure-ish, testable)
# =========================================================================================
def query_text(complaint: str, steps: Any) -> str:
    s = _as_dict(steps) if steps is not None else {}
    # plain text, no field labels: labels shared with every stored record inflate vector similarity
    return f"{complaint.strip()} {s.get('summary', '')}".strip()


def lookup(job_id: str, complaint: str, steps: Any, runs_dir: Path, *,
           client: httpx.Client | None = None) -> tuple[dict | None, str]:
    """-> (known_issue or None, human message describing what ran)."""
    jobs = past_jobs(runs_dir, exclude=job_id)
    q = query_text(complaint, steps)
    if use_cognee(runs_dir):
        hits = [h for h in cognee_search(q, client=client) if h["job_id"] != job_id]
        if not hits:
            return None, "Cognee memory: no similar past reports"
        best = hits[0]
        if best["distance"] > max_distance():
            return None, (f"Cognee memory: closest past report {best['job_id']} is not similar enough "
                          f"(distance {best['distance']:.2f} > {max_distance():.2f})")
        matched = best["root"] if best["root"] in jobs or best["job_id"] not in jobs else best["job_id"]
        ki = _known_issue(matched, jobs, source="cognee", similarity=1 - best["distance"],
                          ticket_url=best.get("ticket_url"),
                          explanation=f"Cognee semantic match (vector distance {best['distance']:.2f}) "
                                      f"to report {best['job_id']}")
        return ki, f"Cognee memory: {headline(ki)}"
    if not jobs:
        return None, f"{FALLBACK_LABEL}: no past reproduced reports"
    ranked = tfidf_rank(q, {jid: _doc_text(d) for jid, d in jobs.items()})
    jid, score = ranked[0]
    if score < FALLBACK_MIN_SIM:
        return None, f"{FALLBACK_LABEL}: no similar past report (best {score:.2f})"
    ki = _known_issue(jid, jobs, source="fallback", similarity=score,
                      explanation=f"{FALLBACK_LABEL}: TF-IDF similarity {score:.2f} to report {jid}")
    return ki, f"{FALLBACK_LABEL}: {headline(ki)}"


def confirm(job_id: str, replay: Any, known: dict | None, runs_dir: Path) -> tuple[dict | None, str | None]:
    """Exact server-error signature match after replay. Returns (updated known_issue, message|None)."""
    errs = _g(replay, "server_errors") or []
    mine = {sig(e) for e in errs if sig(e)[1]}
    if not mine:
        return known, None
    jobs = past_jobs(runs_dir, exclude=job_id)
    if known:
        root = known.get("matched_job_id")
        family = [j for j in jobs if _root(j, jobs) == root]
        fam_sigs = set().union(*[{sig(e) for e in (_g(jobs[j], "replay", "server_errors") or []) if sig(e)[1]}
                                 for j in family]) if family else set()
        if mine & fam_sigs:
            known = {**known, "confirmed": True,
                     "explanation": known.get("explanation", "") + " + identical server error signature"}
            return known, f"Known issue confirmed: same server error signature as {root}"
        if not fam_sigs:
            return known, None  # matched report had no server error to compare: keep the semantic match
        # The replay proved a DIFFERENT crash than the matched report: the semantic match was wrong.
        rejected = (f"Not the same bug after all: replay hit {sorted(mine)[0][1] or sorted(mine)[0][0]}, "
                    f"report {root} hit {sorted(fam_sigs)[0][1]} — treating as a new issue")
        for jid, d in sorted(jobs.items(), key=lambda kv: kv[1].get("created_at") or 0):
            both = mine & {sig(e) for e in (_g(d, "replay", "server_errors") or [])}
            if both:
                path, text = sorted(both)[0]
                ki = _known_issue(jid, jobs, source="signature", similarity=1.0,
                                  explanation=f"identical server error signature: {path} {text}")
                ki["confirmed"] = True
                return ki, rejected + f"; error-signature match instead: {headline(ki)}"
        return None, rejected
    for jid, d in sorted(jobs.items(), key=lambda kv: kv[1].get("created_at") or 0):
        both = mine & {sig(e) for e in (_g(d, "replay", "server_errors") or [])}
        if both:
            path, text = sorted(both)[0]
            ki = _known_issue(jid, jobs, source="signature", similarity=1.0,
                              explanation=f"identical server error signature: {path} {text}")
            ki["confirmed"] = True
            return ki, f"Error-signature match: {headline(ki)}"
    return None, None


def should_remember(job: Any) -> bool:
    return _g(job, "ticket", "verdict") == "reproduced"


# =========================================================================================
# runner hooks — never raise
# =========================================================================================
def _warn(store, job_id: str, what: str, exc: BaseException) -> None:
    try:
        store.event(job_id, "warning", f"Bug memory {what} skipped — {type(exc).__name__}: {exc}")
    except Exception:  # noqa: BLE001
        log.exception("bug memory warning failed")


def check_known(store, job_id: str) -> None:
    if _off():
        return
    try:
        job = store.get(job_id)
        ki, msg = lookup(job_id, job.complaint, job.steps, store.runs_dir)
        store.update(job_id, known_issue=ki)
        store.event(job_id, "known_issue" if ki else "info", headline(ki) if ki else msg,
                    **({"detail": ki["explanation"], "source": ki["source"]} if ki else {}))
    except Exception as exc:  # noqa: BLE001
        _warn(store, job_id, "lookup", exc)


def confirm_known(store, job_id: str) -> None:
    if _off():
        return
    try:
        job = store.get(job_id)
        ki, msg = confirm(job_id, job.replay, job.known_issue, store.runs_dir)
        if msg:
            store.update(job_id, known_issue=ki)
            store.event(job_id, "known_issue", msg, source=(ki or {}).get("source"))
    except Exception as exc:  # noqa: BLE001
        _warn(store, job_id, "signature check", exc)


def remember_job(store, job_id: str) -> None:
    if _off():
        return
    try:
        job = store.get(job_id)
        if not should_remember(job) or not use_cognee(store.runs_dir):
            return  # the fallback matcher reads runs/*/job.json directly; nothing to store
        cognee_add({job_id: record_text(job)})
        store.event(job_id, "info", f"Saved to Cognee bug memory (dataset {dataset()})")
    except Exception as exc:  # noqa: BLE001
        _warn(store, job_id, "save", exc)


# =========================================================================================
# CLI
# =========================================================================================
def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("backfill", "search"):
        print(__doc__)
        return 2
    if not cognee_configured():
        print("Cognee not configured (COGNEE_API_KEY / COGNEE_BASE_URL)")
        return 1
    if argv[0] == "backfill":
        jobs = past_jobs(RUNS_DIR)
        if not jobs:
            print("no reproduced jobs to backfill")
            return 0
        cognee_add({jid: record_text(d) for jid, d in jobs.items()})
        print(f"stored {len(jobs)} bug records in Cognee dataset {dataset()}: {', '.join(jobs)}")
        return 0
    for h in cognee_search(" ".join(argv[1:])):
        print(f"{h['distance']:.3f}  {h['job_id']}  root={h['root']}  {h['ticket_url'] or '-'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
