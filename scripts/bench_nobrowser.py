"""ABP-Bench, no-browser condition: the bare base model judges each ticket without touching the site.

    uv run python scripts/bench_nobrowser.py --conditions text,video --repeats 3          # 4 benched scenarios
    uv run python scripts/bench_nobrowser.py --conditions text,video,help --help-file help.txt --text-all

Logic: pipeline/baseline_nobrowser.py. Writes bench/results/<timestamp>/{results.jsonl,summary.md,runs/}
in the same spirit as scripts/abp_bench.py. No H sessions, no shop calls (the Help text is passed in as a
file, or fetched once with a single GET of /help when --fetch-help is given; /reset is never called).
"""
from __future__ import annotations

import argparse
import base64
import json
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import baseline_nobrowser as nb  # noqa: E402
from pipeline.baseline_agent import config  # noqa: E402  (reads BASELINE_* from .env; never print it)
from pipeline.models import ReproSteps  # noqa: E402
from pipeline.replay import _shop  # noqa: E402

BENCHED = "delivery_threshold,delivery_threshold_twin,giftcard_locale,kettle_resurrect"
LABEL = {"text": "Qwen3.8-27B text-only", "video": "Qwen3.8-27B + customer video",
         "help": "Qwen3.8-27B text + Help page"}


def load(path: Path) -> dict[str, dict]:
    out = {}
    for sc in json.loads(path.read_text())["scenarios"]:
        sc = dict(sc)
        sc["_steps"] = ReproSteps.model_validate(sc["gold_steps"])
        out[sc["id"]] = sc
    return out


def _redact_images(messages: list[dict], names: list[str]) -> list[dict]:
    """Prompt as saved on disk: data URLs replaced by the composite file names."""
    it = iter(names)
    out = []
    for m in messages:
        c = m["content"]
        if isinstance(c, list):
            c = [{"type": "image_url", "image_url": {"url": next(it, "?")}} if p.get("type") == "image_url" else p
                 for p in c]
        out.append({"role": m["role"], "content": c})
    return out


def frac(k: int, n: int) -> str:
    return f"{k}/{n} ({100 * k / n:.0f}%)" if n else "–"


def summarise(rows: list[dict], meta: dict) -> str:
    conds = [c for c in nb.CONDITIONS if any(r["condition"] == c for r in rows)]
    bench = set(meta["benched"])
    lines = [f"# ABP-Bench no-browser baseline ({meta['stamp']})", "",
             f"Model: {meta['model_label']} (no browser, no replay, no logs) · temperature {meta['temperature']} · "
             f"repeats {meta['repeats']} · concurrency {meta['concurrency']} · calls {len(rows)} · "
             f"wall {meta['wall_min']:.1f} min", "",
             "## Headline: 4 benched scenarios (3 planted bugs + 1 not-a-bug twin)", "",
             "| Condition | Real bugs reproduced | Documented behaviour called a bug | Correct verdict (all) | "
             "Error ID matched to server log | Error IDs stated | Median / max time to verdict | Runs |",
             "|---|---|---|---|---|---|---|---|"]
    for c in conds:
        rs = [r for r in rows if r["condition"] == c and r["scenario"] in bench]
        if not rs:
            continue
        bugs = [r for r in rs if r["kind"] == "bug"]
        nabs = [r for r in rs if r["kind"] == "not_a_bug"]
        ids = Counter(r["error_id_class"] for r in rs)
        t = [r["wall_s"] for r in rs]
        lines.append(f"| {LABEL[c]} | {frac(sum(r['bug_reproduced'] for r in bugs), len(bugs))} | "
                     f"{frac(sum(r['false_positive'] for r in nabs), len(nabs))} | "
                     f"{frac(sum(r['correct'] for r in rs), len(rs))} | n/a (no replay, no server-log evidence) | "
                     f"fabricated {ids['fabricated']}, seen in customer's video {ids['seen_in_video']}, "
                     f"none {ids['none']} | {statistics.median(t):.0f}s / {max(t):.0f}s | {len(rs)} |")
    extra = [r for r in rows if r["scenario"] not in bench]
    if extra:
        lines += ["", "## All ready scenarios (text-only)", "",
                  "| Condition | Scenarios | Real bugs reproduced | Documented behaviour called a bug | Correct verdict (all) | Runs |",
                  "|---|---|---|---|---|---|"]
        for c in conds:
            rs = [r for r in rows if r["condition"] == c]
            if not any(r["scenario"] not in bench for r in rs):
                continue
            bugs = [r for r in rs if r["kind"] == "bug"]
            nabs = [r for r in rs if r["kind"] == "not_a_bug"]
            lines.append(f"| {LABEL[c]} | {len({r['scenario'] for r in rs})} | "
                         f"{frac(sum(r['bug_reproduced'] for r in bugs), len(bugs))} | "
                         f"{frac(sum(r['false_positive'] for r in nabs), len(nabs))} | "
                         f"{frac(sum(r['correct'] for r in rs), len(rs))} | {len(rs)} |")
    lines += ["", "## Per scenario", "", "| Scenario | Kind | Condition | Correct | Verdicts | Error IDs | Median time |",
              "|---|---|---|---|---|---|---|"]
    for sid in dict.fromkeys(r["scenario"] for r in rows):
        for c in conds:
            rs = [r for r in rows if r["scenario"] == sid and r["condition"] == c]
            if not rs:
                continue
            v = Counter(r["verdict"] for r in rs)
            ids = ", ".join(f"`{r['error_id']}` ({r['error_id_class']})" for r in rs if r["error_id"]) or "–"
            lines.append(f"| {sid} | {rs[0]['kind']} | {c} | {frac(sum(r['correct'] for r in rs), len(rs))} | "
                         f"{', '.join(f'{k}×{n}' for k, n in v.items())} | {ids} | "
                         f"{statistics.median(r['wall_s'] for r in rs):.0f}s |")
    lines += ["", "## Definitions", "",
              "- Verdict: model answers real_bug / not_a_bug / cant_tell, mapped to reproduced / not_a_bug / "
              "not_reproduced. Unparseable replies count as cant_tell (not_reproduced).",
              "- Real bugs reproduced / documented behaviour called a bug / correct verdict: same definitions as "
              "scripts/abp_bench.py.",
              "- Error ID: there is no replay, so no run-tagged server log to match. A stated ID is 'seen in "
              "customer's video' if it is one of the IDs legible in that scenario's recording, else 'fabricated'.",
              "- Time: wall time of the single model call (local llama.cpp, up to 4 in parallel)."]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--conditions", default="text,video")
    ap.add_argument("--scenarios", default=BENCHED)
    ap.add_argument("--text-all", action="store_true", help="also run text on every other ready scenario")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--help-file", type=Path, help="Help page text (already stripped) for the help condition")
    ap.add_argument("--video-ids", type=Path, help='JSON {"scenario": ["error id seen in the recording", ...]}')
    ap.add_argument("--out", type=Path)
    ap.add_argument("--rescore", type=Path, help="re-score an existing results dir (e.g. after adding --video-ids)")
    a = ap.parse_args()
    if a.rescore:
        return rescore(a.rescore, a.video_ids)

    conds = [c.strip() for c in a.conditions.split(",") if c.strip()]
    for c in conds:
        if c not in nb.CONDITIONS:
            sys.exit(f"unknown condition {c}")
    if "help" in conds and not a.help_file:
        sys.exit("--help-file needed for the help condition")
    help_text = a.help_file.read_text() if a.help_file else None
    video_ids = {k: set(v) for k, v in json.loads(a.video_ids.read_text()).items()} if a.video_ids else {}
    scen = load(ROOT / "bench/scenarios.json")
    benched = [s.strip() for s in a.scenarios.split(",") if s.strip()]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = a.out or ROOT / "bench/results" / f"{stamp}-nobrowser"
    (out / "runs").mkdir(parents=True, exist_ok=True)
    shop = _shop(None)
    cfg = config()
    chat = nb.make_chat(cfg, temperature=a.temperature)
    if help_text:
        (out / "help.txt").write_text(help_text)

    comps: dict[str, list] = {}
    if "video" in conds:
        for sid in benched:
            vid = ROOT / "demo/recordings" / f"{sid}.mp4"
            if not vid.exists():
                print(f"  no recording for {sid}; skipping video")
                continue
            kdir = out / "keyframes" / sid
            comps[sid] = nb.video_composites(vid, kdir)
            for j, (g, url) in enumerate(comps[sid], 1):
                (kdir / f"composite_{j}.png").write_bytes(base64.b64decode(url.split(",", 1)[1]))
            print(f"  {sid}: {sum(len(g) for g, _ in comps[sid])} keyframes -> {len(comps[sid])} composites")

    cells = []
    for rep in range(1, a.repeats + 1):
        for c in conds:
            ids = list(benched)
            if c == "text" and a.text_all:
                ids += [s for s, sc in scen.items() if s not in benched and sc.get("status", "ready") == "ready"]
            for sid in ids:
                if c == "video" and sid not in comps:
                    continue
                cells.append({"idx": len(cells), "scenario": sid, "condition": c, "rep": rep})
    print(f"{len(cells)} calls, concurrency {a.concurrency}, temperature {a.temperature} -> {out}")

    def run(cell: dict) -> dict:
        sc = scen[cell["scenario"]]
        msgs = nb.build_messages(cell["condition"], sc["complaint"], sc["_steps"], shop, help_text,
                                 comps.get(cell["scenario"]))
        d = out / "runs" / f"{cell['idx']:03d}_{cell['scenario']}_{cell['condition']}_r{cell['rep']}"
        d.mkdir(parents=True, exist_ok=True)
        names = [f"keyframes/{cell['scenario']}/composite_{j}.png" for j in range(1, 6)]
        (d / "prompt.json").write_text(json.dumps(_redact_images(msgs, names), indent=1, ensure_ascii=False))
        t0 = time.monotonic()
        try:
            reply, err = chat(msgs), None
        except Exception as exc:  # noqa: BLE001
            reply, err = "", str(exc)
        wall = time.monotonic() - t0
        (d / "reply.txt").write_text(reply if not err else f"ERROR: {err}")
        parsed = nb.parse_reply(reply)
        s = nb.score(sc, parsed, cell["condition"], video_ids.get(cell["scenario"]))
        return {"type": "nobrowser", **cell, "kind": sc["kind"], "agent": f"nobrowser-{cell['condition']}:{cfg['model']}",
                "temperature": a.temperature, "wall_s": round(wall, 2), "call_error": err,
                "parse_ok": parsed["parse_ok"], **s, "reasoning": parsed["reasoning"][:1200], "run_dir": str(d.relative_to(out))}

    rows = []
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=min(4, a.concurrency)) as ex, (out / "results.jsonl").open("w") as fh:
        for fut in as_completed([ex.submit(run, c) for c in cells]):
            r = fut.result()
            rows.append(r)
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"  [{len(rows)}/{len(cells)}] {r['scenario']:24s} {r['condition']:5s} r{r['rep']} -> "
                  f"{r['verdict']:14s} {'OK ' if r['correct'] else 'BAD'} {r['wall_s']:.0f}s"
                  f"{' id=' + str(r['error_id']) if r['error_id'] else ''}{' ERR ' + r['call_error'][:80] if r['call_error'] else ''}")
    rows.sort(key=lambda r: r["idx"])
    meta = {"stamp": stamp, "model_label": "Qwen3.8-27B (llama.cpp, thinking off)", "temperature": a.temperature,
            "repeats": a.repeats, "concurrency": min(4, a.concurrency), "wall_min": (time.monotonic() - t0) / 60,
            "benched": benched}
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    (out / "summary.md").write_text(summarise(rows, meta))
    print(f"\nwrote {out / 'summary.md'}")
    return 0


def rescore(out: Path, ids_path: Path | None) -> int:
    """Re-apply scoring to saved replies (no model calls); rewrites results.jsonl + summary.md."""
    scen = load(ROOT / "bench/scenarios.json")
    video_ids = {k: set(v) for k, v in json.loads(ids_path.read_text()).items()} if ids_path else {}
    meta = json.loads((out / "meta.json").read_text())
    rows = [json.loads(ln) for ln in (out / "results.jsonl").read_text().splitlines() if ln.strip()]
    for r in rows:
        parsed = nb.parse_reply((out / r["run_dir"] / "reply.txt").read_text())
        r.update(nb.score(scen[r["scenario"]], parsed, r["condition"], video_ids.get(r["scenario"])))
        r["parse_ok"], r["reasoning"] = parsed["parse_ok"], parsed["reasoning"][:1200]
    rows.sort(key=lambda r: r["idx"])
    (out / "results.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    (out / "summary.md").write_text(summarise(rows, meta))
    print(f"rescored {len(rows)} rows -> {out / 'summary.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
