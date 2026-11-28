"""ABP-Bench: run the scenario x agent x repeat matrix through pipeline.replay.replay() and
write one slide-ready results table.

    uv run python scripts/abp_bench.py --dry-run                      # matrix + session count, no runs
    uv run python scripts/abp_bench.py --mock                         # simulator against the real shop
    uv run python scripts/abp_bench.py --mock --minimise bug1         # + leave-one-out (simulated)
    uv run python scripts/abp_bench.py --agents repro-qa --baseline --repeats 1 --scenarios notabug,bug1
                                                                       # repro-qa vs bare VLM (docs/baseline.md)
    uv run python scripts/abp_bench.py --agents repro-qa,h/web-surfer-flash --repeats 3 \
        --scenarios delivery_threshold,delivery_threshold_twin,giftcard_locale,kettle_resurrect \
        --minimise delivery_threshold                                  # REAL H sessions (costs credits)

Design: docs/abp-bench.md. Scenarios: bench/scenarios.json (status "pending" = not yet in the shop;
skipped unless --include-pending). Output: bench/results/<timestamp>/{results.jsonl,summary.md,runs/}.

Concurrency is capped at 3 (the account's session limit). The minimise phase runs only after the
matrix has drained, so the two phases never compete for the 3 slots. The benchmark disables the
fallback agent by default so each row measures exactly one agent (--fallback to mimic production).
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
import os
import re
import statistics
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.config import settings  # noqa: E402  (loads .env; never print its values)
from pipeline.models import ReproSteps  # noqa: E402

MAX_CONCURRENCY = int(os.environ.get("H_MAX_CONCURRENCY", "3"))  # H account limit (raised for the event)
# Baseline rows (agent "baseline:<model>", pipeline/baseline_agent.py) run local Chrome + the user's GPU,
# so they get their own cap and their own pool; they never take an H session slot.
BASELINE_CONCURRENCY = int(os.environ.get("BASELINE_CONCURRENCY") or 4)
DEFAULT_AGENTS = "repro-qa,h/web-surfer-flash"
ERROR_ID_RE = re.compile(r"error\s*id\W{0,3}([0-9a-f]{6,32})", re.I)

# Time model fitted to the 30 measured H replays: 3 steps ~43 s, 12 steps ~75 s (incl. browser start).
EST_BASE_S, EST_PER_STEP_S = 32.0, 3.6
# Parallel waves finish at their slowest session; the measured 12-step minimise took ~7 min vs ~5.6
# predicted from medians, so wall-time estimates are scaled by this tail factor.
EST_TAIL = 1.25


def is_baseline(agent: str) -> bool:
    return agent.startswith("baseline:")


def agent_label(agent: str) -> str:
    """Column label. Baseline rows say what they are: a bare model, no pipeline."""
    if not is_baseline(agent):
        return f"`{agent}`"
    if os.environ.get("BASELINE_LABEL"):
        return os.environ["BASELINE_LABEL"]
    model = agent.split(":", 1)[1]
    low = model.lower()
    fam = next((name for key, name in (("qwen3-vl", "Qwen3-VL"), ("qwen2.5-vl", "Qwen2.5-VL"),
                                       ("qwen2_5-vl", "Qwen2.5-VL"), ("holo", model.split("/")[-1]))
                if key in low), model.split("/")[-1])
    return f"{fam} (no pipeline)"


# ----------------------------------------------------------------------------- scenarios
def load_scenarios(path: Path) -> list[dict]:
    data = json.loads(path.read_text())
    out = []
    for sc in data["scenarios"] if isinstance(data, dict) else data:
        sc = dict(sc)
        sc["_steps"] = ReproSteps.model_validate(sc["gold_steps"])  # schema check up front
        sc.setdefault("status", "ready")
        out.append(sc)
    return out


def pick_scenarios(all_sc: list[dict], wanted: str | None, include_pending: bool) -> list[dict]:
    by_id = {s["id"]: s for s in all_sc}
    if wanted and wanted != "all":
        ids = [w.strip() for w in wanted.split(",") if w.strip()]
        unknown = [i for i in ids if i not in by_id]
        if unknown:
            sys.exit(f"unknown scenario(s): {', '.join(unknown)}; have: {', '.join(by_id)}")
        chosen = [by_id[i] for i in ids]
    else:
        chosen = list(all_sc)
    keep = []
    for s in chosen:
        if s["status"] != "ready" and not include_pending:
            print(f"  skip {s['id']}: status={s['status']} (not implemented in the shop yet; "
                  f"--include-pending to force)")
            continue
        keep.append(s)
    return keep


def expected_verdict(sc: dict) -> str:
    e = sc["expected"]
    if e.get("expected_behavior"):
        return "not_a_bug"
    return "reproduced" if e.get("reproduced") else "not_reproduced"


# ----------------------------------------------------------------------------- matrix
def build_matrix(scenarios: list[dict], agents: list[str], repeats: int, conditions: list[str],
                 vision_steps: dict[str, ReproSteps]) -> list[dict]:
    """Interleaved order (rep -> scenario -> agent) so repeats of one cell are spread over the run
    and agents share platform conditions; a stopped run still has balanced partial data."""
    cells = []
    for rep in range(1, repeats + 1):
        for cond in conditions:
            for sc in scenarios:
                if cond == "vision" and sc["id"] not in vision_steps:
                    continue
                steps = sc["_steps"] if cond == "gold" else vision_steps[sc["id"]]
                for agent in agents:
                    cells.append({"idx": len(cells), "scenario": sc["id"], "kind": sc["kind"],
                                  "condition": cond, "agent": agent, "rep": rep,
                                  "n_steps": len(steps.steps), "_sc": sc, "_steps": steps})
    return cells


def est_session_s(n_steps: int) -> float:
    return EST_BASE_S + EST_PER_STEP_S * n_steps


def est_wall_s(durations: list[float], workers: int) -> float:
    """Greedy list scheduling in submission order on `workers` slots."""
    if not durations:
        return 0.0
    slots = [0.0] * max(1, workers)
    heapq.heapify(slots)
    for d in durations:
        heapq.heappush(slots, heapq.heappop(slots) + d)
    return max(slots) * EST_TAIL


def minimise_plan(sc: dict) -> tuple[int, list[float]]:
    """Sessions a leave-one-out run costs: one trial per non-skippable step + one verify run."""
    st = sc["_steps"]
    n = len(st.steps)
    first = st.steps[0]
    skip_first = first.action == "navigate" and (first.value or first.target).strip("/") == st.start_path.strip("/")
    trials = n - (1 if skip_first else 0)
    durs = [est_session_s(n - 1)] * trials + [est_session_s(len(sc["expected"].get("minimal_steps") or [])
                                                             or max(3, n // 2))]
    return trials + 1, durs


# ----------------------------------------------------------------------------- scoring
def sig(path: str | None, error: str | None) -> tuple[str, str]:
    """Same as pipeline.minimise._sig: path + exception text up to the first comma or digit."""
    return (path or "", re.split(r"[,\d]", error or "", maxsplit=1)[0].strip())


def verdict_of(result) -> str:
    """Mirror of pipeline.runner.verdict_of / tickets.classify (expected_behavior wins)."""
    if result.expected_behavior:
        return "not_a_bug"
    return "reproduced" if result.reproduced else "not_reproduced"


def score_run(cell: dict, outcome, wall_s: float) -> dict:
    sc = cell["_sc"]
    r = outcome.result
    verdict = verdict_of(r) if outcome.status == "completed" else "incomplete"
    reported = sorted({m.group(1).lower() for m in ERROR_ID_RE.finditer(" ".join(filter(None, [r.error_text, r.observed])))})
    logged = [e for e in outcome.server_errors]
    logged_ids = sorted({(e.error_id or "").lower() for e in logged if e.error_id})
    exp_sig = sc["expected"].get("error_signature")
    exp_t = sig(exp_sig["path"], exp_sig["error"]) if exp_sig else None
    sig_hit = bool(exp_t) and any(sig(e.path, e.error) == exp_t for e in logged)
    id_match = bool(set(reported) & set(logged_ids))
    # Error-ID match = agent quoted an Error ID that the server log has for THIS run, and that
    # log row carries the scenario's expected exception signature.
    id_sig_match = bool(exp_t) and any((e.error_id or "").lower() in reported and sig(e.path, e.error) == exp_t
                                       for e in logged)
    return {
        "type": "replay", "idx": cell["idx"], "scenario": cell["scenario"], "kind": cell["kind"],
        "condition": cell["condition"], "agent": cell["agent"], "rep": cell["rep"],
        "n_steps": cell["n_steps"], "run_tag": cell.get("run_tag"),
        "session_id": outcome.session_id, "agent_reported": outcome.agent, "status": outcome.status,
        "wall_s": round(wall_s, 2), "duration_s": outcome.duration_s,
        "verdict": verdict, "expected_verdict": expected_verdict(sc),
        "correct": verdict == expected_verdict(sc),
        "reproduced": r.reproduced, "expected_behavior": r.expected_behavior,
        "error_ids_reported": reported, "error_ids_logged": logged_ids,
        "expects_error": bool(exp_t), "signature_logged": sig_hit,
        "error_id_match": id_match, "error_id_sig_match": id_sig_match,
        "observed": (r.observed or "")[:400], "error_text": r.error_text, "notes": (r.notes or "")[:400],
    }


_STOP = {"the", "a", "an", "button", "link", "on", "page", "to", "field", "in", "of", "for", "your"}


def _toks(s: str | None) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if t not in _STOP}


def _step_sim(p, g) -> float:
    if p.action != g.action:
        return 0.0
    a, b = _toks(p.target), _toks(g.target)
    jac = len(a & b) / len(a | b) if (a | b) else 1.0
    val_ok = (p.value or "").strip() == (g.value or "").strip()
    return 0.4 + 0.4 * jac + (0.2 if val_ok else 0.0)


def _step_exact(p, g) -> bool:
    """action equal, value equal (case-sensitive: SAVE5O vs SAVE50 and 50,00 vs 50.00 matter),
    target equal after normalisation (token Jaccard >= 0.5, since targets are free text)."""
    if p.action != g.action or (p.value or "").strip() != (g.value or "").strip():
        return False
    a, b = _toks(p.target), _toks(g.target)
    return (len(a & b) / len(a | b) if (a | b) else 1.0) >= 0.5


def score_extraction(pred: ReproSteps, gold: ReproSteps, essential: list[int] | None) -> dict:
    """Order-preserving alignment (DP) of extracted vs gold steps, then per-step exact match."""
    P, G = pred.steps, gold.steps
    dp = [[0.0] * (len(G) + 1) for _ in range(len(P) + 1)]
    for i in range(1, len(P) + 1):
        for j in range(1, len(G) + 1):
            s = _step_sim(P[i - 1], G[j - 1])
            dp[i][j] = max(dp[i - 1][j], dp[i][j - 1], dp[i - 1][j - 1] + (s if s >= 0.5 else -1e9))
    pairs, i, j = [], len(P), len(G)
    while i and j:
        s = _step_sim(P[i - 1], G[j - 1])
        if s >= 0.5 and math.isclose(dp[i][j], dp[i - 1][j - 1] + s):
            pairs.append((P[i - 1], G[j - 1])); i -= 1; j -= 1
        elif dp[i][j] == dp[i - 1][j]:
            i -= 1
        else:
            j -= 1
    exact = [(p, g) for p, g in pairs if _step_exact(p, g)]
    exact_gold_ns = {g.n for _, g in exact}
    return {"n_pred": len(P), "n_gold": len(G), "aligned": len(pairs), "exact": len(exact),
            "recall": round(len(exact) / len(G), 3) if G else None,
            "precision": round(len(exact) / len(P), 3) if P else None,
            "essential_preserved": (all(n in exact_gold_ns for n in essential) if essential else None)}


# ----------------------------------------------------------------------------- stats
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]  # nearest rank


def frac(k: int, n: int, ci: bool = False) -> str:
    if n == 0:
        return "n/a"
    s = f"{k}/{n} ({100 * k / n:.0f}%)"
    if ci:
        lo, hi = wilson(k, n)
        s += f" [{100 * lo:.0f}-{100 * hi:.0f}]"
    return s


def secs(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.0f}s"


# ----------------------------------------------------------------------------- summary
def summarise(rows: list[dict], mins: list[dict], extractions: dict[str, dict], meta: dict) -> str:
    reps = [r for r in rows if r["type"] == "replay"]
    agents = list(dict.fromkeys(r["agent"] for r in reps))
    conds = list(dict.fromkeys(r["condition"] for r in reps))
    L = [f"# ABP-Bench results ({meta['started']})", ""]
    if meta["mock"]:
        L += ["> **MOCK RUN.** `REPLAY_MOCK=1`: a rule-based simulator drove the real shop over HTTP. "
              "It ignores the agent, so agent rows are identical. These numbers test the harness, "
              "not H agents. Do not put them on a slide.", ""]
    L += [f"Scenarios: {', '.join(meta['scenarios'])} · repeats: {meta['repeats']} · "
          f"concurrency: {meta['concurrency']} · fallback agent: {'on' if meta['fallback'] else 'off'} · "
          f"sessions: {len(reps) + sum(m.get('sessions', 0) for m in mins)} · wall: {meta['wall_s'] / 60:.1f} min", ""]

    for cond in conds:
        cr = [r for r in reps if r["condition"] == cond]
        label = {"gold": "hand-written gold steps (agent only)",
                 "vision": "steps extracted by the vision model from the recording (end to end)"}.get(cond, cond)
        L += [f"## Headline: {label}", "",
              "| Agent | Real bugs reproduced | False positives on not-a-bugs | Correct verdict (all) "
              "| Error ID matched to server log | Median / p90 time to verdict | Runs |",
              "|---|---|---|---|---|---|---|"]
        for a in agents:
            ar = [r for r in cr if r["agent"] == a]
            if not ar:
                continue
            bugs = [r for r in ar if r["kind"] == "bug"]
            nabs = [r for r in ar if r["kind"] == "not_a_bug"]
            rep_bugs = [r for r in bugs if r["verdict"] == "reproduced"]
            fp = [r for r in nabs if r["verdict"] == "reproduced"]
            err_rows = [r for r in rep_bugs if r["expects_error"]]
            t = [r["wall_s"] for r in ar if r["status"] == "completed"]
            L.append(f"| {agent_label(a)} | {frac(len(rep_bugs), len(bugs))} | {frac(len(fp), len(nabs))} "
                     f"| {frac(sum(r['correct'] for r in ar), len(ar))} "
                     f"| {frac(sum(r['error_id_sig_match'] for r in err_rows), len(err_rows))} "
                     f"| {secs(statistics.median(t) if t else None)} / {secs(pct(t, 0.9))} | {len(ar)} |")
        L.append("")

    # ---- slide: metrics as rows, agents as columns (gold condition), + minimise line --------
    gold = [r for r in reps if r["condition"] == "gold"]
    if gold:
        cols = [a for a in agents if any(r["agent"] == a for r in gold)]

        def cell(a: str, what: str) -> str:
            ar = [r for r in gold if r["agent"] == a]
            bugs = [r for r in ar if r["kind"] == "bug"]
            nabs = [r for r in ar if r["kind"] == "not_a_bug"]
            if what == "rep":
                return f"{sum(r['verdict'] == 'reproduced' for r in bugs)}/{len(bugs)}" if bugs else "n/a"
            if what == "fp":
                return f"{sum(r['verdict'] == 'reproduced' for r in nabs)}/{len(nabs)}" if nabs else "n/a"
            if what == "eid":
                er = [r for r in bugs if r["verdict"] == "reproduced" and r["expects_error"]]
                return f"{sum(r['error_id_sig_match'] for r in er)}/{len(er)}" if er else "n/a"
            t = [r["wall_s"] for r in ar if r["status"] == "completed"]
            return f"{statistics.median(t):.0f}s ({pct(t, 0.9):.0f}s)" if t else "n/a"

        n_sc = len({r["scenario"] for r in gold})
        n_bug = len({r["scenario"] for r in gold if r["kind"] == "bug"})
        L += ["## Slide", "",
              f"ABP-Bench: {n_sc} scenarios ({n_bug} planted bug{'s' * (n_bug != 1)} + {n_sc - n_bug} not-a-bug "
              f"twin{'s' * (n_sc - n_bug != 1)}), {meta['repeats']} run{'s' * (meta['repeats'] != 1)} each, live cloud browser"
              + (" (baseline: same steps, local headless Chrome, no pipeline)" if any(map(is_baseline, cols)) else "") + (" — MOCK, not for the slide" if meta["mock"] else ""), "",
              "| | " + " | ".join(agent_label(a) for a in cols) + " |", "|---|" + "---|" * len(cols),
              "| Real bugs reproduced | " + " | ".join(cell(a, "rep") for a in cols) + " |",
              "| Not-a-bug called a bug (false positive) | " + " | ".join(cell(a, "fp") for a in cols) + " |",
              "| Error ID matched to server log | " + " | ".join(cell(a, "eid") for a in cols) + " |",
              "| Median (p90) time to verdict | " + " | ".join(cell(a, "t") for a in cols) + " |"]
        for m in mins:
            if not m.get("error"):
                L.append(f"| Shortest repro, {m['scenario']} | {m['original_count']} → {m['minimal_count']} steps, "
                         f"{m['sessions']} sessions, {m['wall_s'] / 60:.0f} min (`{m['agent']}`) |" + " |" * (len(cols) - 1))
        L.append("")

    L += ["## Per scenario", "", "| Scenario | Kind | Condition | Agent | Correct | Verdicts | Median time | Incomplete |",
          "|---|---|---|---|---|---|---|---|"]
    order = {sid: i for i, sid in enumerate(meta["scenarios"])}
    keys = sorted(dict.fromkeys((r["scenario"], r["condition"], r["agent"]) for r in reps),
                  key=lambda k: (order.get(k[0], 99), conds.index(k[1]), agents.index(k[2])))
    for sid, cond, a in keys:
        cr = [r for r in reps if (r["scenario"], r["condition"], r["agent"]) == (sid, cond, a)]
        vc: dict[str, int] = {}
        for r in cr:
            vc[r["verdict"]] = vc.get(r["verdict"], 0) + 1
        t = [r["wall_s"] for r in cr if r["status"] == "completed"]
        L.append(f"| {sid} | {cr[0]['kind']} | {cond} | {agent_label(a)} | {frac(sum(r['correct'] for r in cr), len(cr), ci=False)} "
                 f"| {', '.join(f'{k}×{v}' for k, v in sorted(vc.items()))} | {secs(statistics.median(t) if t else None)} "
                 f"| {sum(r['status'] != 'completed' for r in cr)} |")
    L.append("")

    if mins:
        L += ["## Minimisation (leave-one-out)", "",
              "| Scenario | Agent | Steps in → out | Step reduction | Matches expected minimal set | Sessions | Wall time |",
              "|---|---|---|---|---|---|---|"]
        for m in mins:
            if m.get("error"):
                L.append(f"| {m['scenario']} | `{m['agent']}` | error: {m['error'][:80]} | | | {m.get('sessions', 0)} | |")
                continue
            exp = m.get("expected_minimal")
            match = "n/a (no expected set)" if not exp else ("yes" if m["kept_original_n"] == exp else
                                                              f"no (kept {m['kept_original_n']}, expected {exp})")
            L.append(f"| {m['scenario']} | `{m['agent']}` | {m['original_count']} → {m['minimal_count']} "
                     f"| {100 * (1 - m['minimal_count'] / m['original_count']):.0f}% | {match} "
                     f"| {m['sessions']} | {m['wall_s'] / 60:.1f} min |")
        L.append("")

    if extractions:
        L += ["## Steps extraction vs gold (vision condition)", "",
              "| Scenario | Extracted / gold steps | Per-step exact match (recall) | Precision | Trigger steps preserved |",
              "|---|---|---|---|---|"]
        for sid, x in extractions.items():
            ep = x["essential_preserved"]
            L.append(f"| {sid} | {x['n_pred']} / {x['n_gold']} | {x['exact']}/{x['n_gold']} ({100 * (x['recall'] or 0):.0f}%) "
                     f"| {100 * (x['precision'] or 0):.0f}% | {'n/a' if ep is None else ('yes' if ep else 'no')} |")
        L.append("")

    L += ["## Definitions", "",
          "- **Real bugs reproduced**: runs on `kind=bug` whose verdict is `reproduced`. Runs that did not "
          "complete (failed, timed out, errored) count as misses.",
          "- **False positives**: runs on `kind=not_a_bug` whose verdict is `reproduced`, i.e. documented "
          "behaviour called a bug. (`not_reproduced` on a not-a-bug is not a false positive, but it is not "
          "a correct verdict either.)",
          "- **Correct verdict**: verdict equals the scenario's expected verdict (`reproduced` / `not_a_bug`).",
          "- **Error ID matched**: among reproduced runs on bugs that raise a server 500, the agent quoted an "
          "Error ID that the shop's run-tagged log holds for that run, and the log row has the expected "
          "exception signature.",
          "- **Time to verdict**: wall time of the `replay()` call (cloud browser start + agent + log "
          "cross-check), completed runs only. p90 is nearest rank; with n < 10 it is close to the max.",
          "- Percentages on n ≤ 12 are coarse: one run is 8–33 points. Report k/n."]
    if any(is_baseline(a) for a in agents):
        L.insert(len(L) - 1, "- **(no pipeline)** columns: `baseline:<model>` = the bare model driving local headless Chrome "
                 "(pipeline/baseline_agent.py) with the complaint + the same gold steps in a plain prompt; no "
                 "replay rules, no documented-exception rule, no log tool, no server-log cross-check. The log is "
                 "read after the run for scoring only. Its time is the whole local run (Chrome start + model turns).")
    return "\n".join(L) + "\n"


# ----------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenarios", default="all", help="comma list of scenario ids, or 'all' (default)")
    ap.add_argument("--agents", default=DEFAULT_AGENTS, help=f"comma list (default {DEFAULT_AGENTS}); "
                    "'baseline:<model>' = bare VLM + local Chrome (pipeline/baseline_agent.py)")
    ap.add_argument("--baseline", nargs="?", const="", default=None, metavar="MODEL",
                    help="add a baseline:<MODEL> agent (default MODEL: BASELINE_MODEL from .env)")
    ap.add_argument("--baseline-concurrency", type=int, default=BASELINE_CONCURRENCY,
                    help="parallel baseline runs (default BASELINE_CONCURRENCY or 4)")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--conditions", default="gold", help="gold[,vision] (vision needs recordings or cached steps)")
    ap.add_argument("--minimise", default="", help="comma list of scenario ids to minimise after the matrix")
    ap.add_argument("--minimise-agent", default=None, help="agent for minimise trials (default: first --agents)")
    ap.add_argument("--concurrency", type=int, default=MAX_CONCURRENCY, help="max parallel sessions (capped by H_MAX_CONCURRENCY)")
    ap.add_argument("--include-pending", action="store_true", help="also run scenarios marked status=pending")
    ap.add_argument("--fallback", action="store_true", help="allow replay()'s fallback agent (off: pure per-agent rows)")
    ap.add_argument("--scenario-file", default=str(ROOT / "bench" / "scenarios.json"))
    ap.add_argument("--out", default=None, help="results dir (default bench/results/<timestamp>)")
    ap.add_argument("--shop", default=None, help="shop base URL (default: SHOP_URL from .env)")
    ap.add_argument("--dry-run", action="store_true", help="print the matrix and session count; run nothing")
    ap.add_argument("--mock", action="store_true", help="REPLAY_MOCK=1: simulator drives the shop over HTTP, no H sessions")
    ap.add_argument("--mock-seconds", type=float, default=None, help="REPLAY_MOCK_SECONDS per simulated run (default 8)")
    args = ap.parse_args()

    if args.mock:
        os.environ["REPLAY_MOCK"] = "1"
        if args.mock_seconds is not None:
            os.environ["REPLAY_MOCK_SECONDS"] = str(args.mock_seconds)
    mock = str(settings.REPLAY_MOCK).strip().lower() in {"1", "true", "yes", "on"}
    workers = max(1, min(MAX_CONCURRENCY, args.concurrency))
    agents = [a.strip() for a in args.agents.split(",") if a.strip()]
    if args.baseline is not None:
        bmodel = args.baseline or settings.BASELINE_MODEL
        if not bmodel:
            sys.exit("--baseline needs a model: --baseline <model> or BASELINE_MODEL in .env")
        if f"baseline:{bmodel}" not in agents:
            agents.append(f"baseline:{bmodel}")
    b_workers = max(1, args.baseline_concurrency)
    conditions = [c.strip() for c in args.conditions.split(",") if c.strip()]
    if bad := [c for c in conditions if c not in ("gold", "vision")]:
        sys.exit(f"unknown condition(s): {bad}")

    print("ABP-Bench")
    all_sc = load_scenarios(Path(args.scenario_file))
    scenarios = pick_scenarios(all_sc, args.scenarios, args.include_pending)
    min_ids = [m.strip() for m in args.minimise.split(",") if m.strip()]
    min_sc = pick_scenarios(all_sc, ",".join(min_ids), args.include_pending) if min_ids else []
    min_agent = args.minimise_agent or next((a for a in agents if not is_baseline(a)), agents[0])
    if not scenarios and not min_sc:
        sys.exit("nothing to run")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = Path(args.out) if args.out else ROOT / "bench" / "results" / stamp

    # ---- vision condition: extracted steps per scenario (VLM calls, not H sessions) ------------
    vision_steps: dict[str, ReproSteps] = {}
    extractions: dict[str, dict] = {}
    if "vision" in conditions:
        for sc in scenarios:
            cached = sc.get("vision_steps")
            rec = sc.get("recording")
            try:
                if cached and (ROOT / cached).exists():
                    vision_steps[sc["id"]] = ReproSteps.model_validate_json((ROOT / cached).read_text())
                elif rec and (ROOT / rec).exists() and not (mock or args.dry_run):
                    from pipeline.keyframes import extract_keyframes
                    from pipeline.steps import extract_steps
                    jd = out / "extract" / sc["id"]
                    kfs = extract_keyframes(ROOT / rec, jd)
                    vision_steps[sc["id"]] = extract_steps(jd, kfs, sc["complaint"])
                else:
                    why = ("no recording/vision_steps in scenarios.json" if not (cached or rec) else
                           "file missing" if not args.dry_run and not mock else "VLM not called in --mock/--dry-run")
                    print(f"  vision: skip {sc['id']} ({why})")
                    continue
                extractions[sc["id"]] = score_extraction(vision_steps[sc["id"]], sc["_steps"], sc.get("essential_steps"))
            except Exception as exc:
                print(f"  vision: extraction failed for {sc['id']}: {type(exc).__name__}: {exc}")

    cells = build_matrix(scenarios, agents, args.repeats, conditions, vision_steps)

    # ---- plan --------------------------------------------------------------------------------
    m_sessions, m_durs = 0, []
    for sc in min_sc:
        s, d = minimise_plan(sc)
        m_sessions += s
        m_durs.append(d)
    est_matrix = max(est_wall_s([est_session_s(c["n_steps"]) for c in cells if not is_baseline(c["agent"])], workers),
                     est_wall_s([est_session_s(c["n_steps"]) for c in cells if is_baseline(c["agent"])], b_workers))
    est_min = sum(est_wall_s(d[:-1], workers) + d[-1] * EST_TAIL for d in m_durs)
    only_base = bool(agents) and all(map(is_baseline, agents)) and not min_sc
    print(f"  mode: {'baseline only (local Chrome, no H sessions)' if only_base else 'MOCK (REPLAY_MOCK=1, no H sessions)' if mock else 'LIVE H sessions'}"
          f"{' [dry run]' if args.dry_run else ''} | shop: {'--shop' if args.shop else 'SHOP_URL from .env'}"
          f" | concurrency {workers} H / {b_workers} baseline | fallback {'on' if args.fallback else 'off'}")
    print(f"  scenarios: {', '.join(s['id'] for s in scenarios) or '-'} | agents: {', '.join(agents)} | "
          f"repeats: {args.repeats} | conditions: {', '.join(conditions)}")
    print(f"\n  {'#':>3}  {'scenario':<26} {'kind':<10} {'cond':<6} {'agent':<28} {'rep':>3} {'steps':>5} {'est':>5}")
    for c in cells:
        print(f"  {c['idx']:>3}  {c['scenario']:<26} {c['kind']:<10} {c['condition']:<6} {c['agent']:<28} "
              f"{c['rep']:>3} {c['n_steps']:>5} {est_session_s(c['n_steps']):>4.0f}s"
              + ("  (local Chrome, no H session)" if is_baseline(c["agent"]) else ""))
    for sc, d in zip(min_sc, m_durs):
        print(f"  min  {sc['id']:<26} leave-one-out with {min_agent}: {len(d) - 1} trials + 1 verify "
              f"(+1 baseline if the matrix has no reproduced run)")
    b_cells = [c for c in cells if is_baseline(c["agent"])]
    h_cells = [c for c in cells if not is_baseline(c["agent"])]
    total = len(h_cells) + m_sessions
    print(f"\n  H sessions: {len(h_cells)} matrix + {m_sessions} minimise = {total}"
          f"{'  (simulated, 0 real)' if mock else ''}"
          + (f" | baseline runs: {len(b_cells)} (local Chrome, {b_workers} parallel; est. times above are "
             f"H-fitted)" if b_cells else ""))
    print(f"  est. wall time at {workers} concurrent (live timings): matrix {est_matrix / 60:.1f} min + "
          f"minimise {est_min / 60:.1f} min = {(est_matrix + est_min) / 60:.1f} min")
    if args.dry_run:
        return 0

    # ---- run matrix --------------------------------------------------------------------------
    from pipeline.replay import replay  # after REPLAY_MOCK is set

    out.mkdir(parents=True, exist_ok=True)
    (out / "runs").mkdir(exist_ok=True)
    res_path = out / "results.jsonl"
    lock = threading.Lock()
    rows: list[dict] = []
    t_start = time.time()
    tag_base = f"abp{uuid.uuid4().hex[:6]}"

    def record(row: dict) -> None:
        with lock:
            rows.append(row)
            with res_path.open("a") as f:
                f.write(json.dumps(row, default=str) + "\n")

    outcomes: dict[int, object] = {}

    def run_cell(c: dict) -> dict:
        c["run_tag"] = f"{tag_base}-{c['idx']:03d}"
        cid = f"{c['idx']:03d}_{c['scenario']}_{c['condition']}_{re.sub(r'[^a-z0-9]+', '-', c['agent'].lower())}_r{c['rep']}"
        t0 = time.time()
        try:
            if is_baseline(c["agent"]):
                from pipeline import baseline_agent
                o = baseline_agent.run(c["_steps"], c["_sc"]["complaint"], job_dir=out / "runs" / cid,
                                       shop_url=args.shop, run_tag=c["run_tag"], model=c["agent"].split(":", 1)[1])
            else:
                o = replay(c["_steps"], c["_sc"]["complaint"], job_dir=out / "runs" / cid, on_status=None,
                           agent=c["agent"], shop_url=args.shop, fallback=args.fallback, run_tag=c["run_tag"])
            outcomes[c["idx"]] = o
            return score_run(c, o, time.time() - t0)
        except Exception as exc:
            return {"type": "replay", "idx": c["idx"], "scenario": c["scenario"], "kind": c["kind"],
                    "condition": c["condition"], "agent": c["agent"], "rep": c["rep"], "n_steps": c["n_steps"],
                    "run_tag": c["run_tag"], "status": "error", "wall_s": round(time.time() - t0, 2),
                    "verdict": "incomplete", "expected_verdict": expected_verdict(c["_sc"]), "correct": False,
                    "expects_error": bool(c["_sc"]["expected"].get("error_signature")),
                    "error_id_match": False, "error_id_sig_match": False, "signature_logged": False,
                    "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-2000:]}

    if cells:
        print(f"\n  running {len(cells)} replays -> {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
        # two pools: H sessions capped by H_MAX_CONCURRENCY, baseline runs by BASELINE_CONCURRENCY
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="abp") as pool, \
                ThreadPoolExecutor(max_workers=b_workers, thread_name_prefix="abp-base") as bpool:
            futs = [(bpool if is_baseline(c["agent"]) else pool).submit(run_cell, c) for c in cells]
            for n_done, fut in enumerate(as_completed(futs), 1):
                row = fut.result()
                record(row)
                flag = "ok " if row["correct"] else "BAD"
                print(f"  [{time.time() - t_start:6.0f}s] {n_done:>3}/{len(cells)} {flag} {row['scenario']:<24} "
                      f"{row['agent']:<28} r{row['rep']} {row['status']:<10} verdict={row['verdict']:<14} "
                      f"err_id={'Y' if row['error_id_sig_match'] else '-'} {row['wall_s']:.0f}s", flush=True)

    # ---- minimise phase (after the matrix drained: never more than `workers` sessions) --------
    mins: list[dict] = []
    if min_sc:
        from pipeline.minimise import minimise
        prev_agent = os.environ.get("H_AGENT")
        os.environ["H_AGENT"] = min_agent  # minimise() replays with settings.H_AGENT
        try:
            for sc in min_sc:
                print(f"\n  minimise {sc['id']} with {min_agent}", flush=True)
                t0 = time.time()
                sessions = 0
                rec: dict = {"type": "minimise", "scenario": sc["id"], "agent": min_agent,
                             "expected_minimal": sc["expected"].get("minimal_steps")}
                try:
                    base = next((outcomes[r["idx"]] for r in rows if r["scenario"] == sc["id"]
                                 and r["condition"] == "gold" and r["agent"] == min_agent
                                 and r["verdict"] == "reproduced" and r["idx"] in outcomes), None)
                    if base is None:
                        print("    no reproduced matrix run to use as baseline; running one", flush=True)
                        base = replay(sc["_steps"], sc["complaint"], job_dir=out / "minimise" / sc["id"] / "baseline",
                                      agent=min_agent, shop_url=args.shop, fallback=False)
                        sessions += 1
                    mo = minimise(sc["_steps"], sc["complaint"], job_dir=out / "minimise" / sc["id"],
                                  max_workers=workers, baseline=base,
                                  on_progress=lambda p: print(f"    trial {p['done']}/{p['total']}: without step "
                                                              f"{p['removed']} -> reproduced={p['reproduced']}", flush=True))
                    kept_path = out / "minimise" / sc["id"] / "minimal.json"
                    kept = json.loads(kept_path.read_text()).get("kept_original_n") if kept_path.exists() else None
                    sessions += len(mo.trials)
                    rec.update(original_count=mo.original_count, minimal_count=len(mo.necessary),
                               kept_original_n=kept, trials=mo.trials)
                except Exception as exc:
                    rec["error"] = f"{type(exc).__name__}: {exc}"
                    rec["traceback"] = traceback.format_exc()[-2000:]
                rec.update(sessions=sessions, wall_s=round(time.time() - t0, 1))
                mins.append(rec)
                record(rec)
                if "error" not in rec:
                    print(f"    {rec['original_count']} -> {rec['minimal_count']} steps (kept {rec['kept_original_n']}) "
                          f"in {rec['wall_s'] / 60:.1f} min, {sessions} sessions", flush=True)
        finally:
            if prev_agent is None:
                os.environ.pop("H_AGENT", None)
            else:
                os.environ["H_AGENT"] = prev_agent

    for sid, x in extractions.items():
        record({"type": "extraction", "scenario": sid, **x})

    meta = {"started": stamp, "mock": mock, "scenarios": [s["id"] for s in scenarios], "repeats": args.repeats,
            "concurrency": workers if not any(map(is_baseline, agents)) else f"{workers} H / {b_workers} baseline",
            "fallback": args.fallback, "wall_s": time.time() - t_start}
    md = summarise(rows, mins, extractions, meta)
    (out / "summary.md").write_text(md)
    print("\n" + md)
    print(f"wrote {res_path} and {out / 'summary.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
