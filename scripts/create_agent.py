"""Create or update the custom H agent `repro-qa` (idempotent).

    uv run python scripts/create_agent.py            # create, or update if it exists
    uv run python scripts/create_agent.py --show     # print the spec only

Spec: holo4-35b-a3b on h/browser, QA guardrails as instructions, ReproResult as answer_format,
and two client-executed tools (report_step, fetch_server_logs) that pipeline.replay dispatches.
Region comes from H_BASE_URL in .env (EU at the hackathon: US capacity was full).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.models import ReproResult  # noqa: E402
from pipeline.replay import _make_client, default_tools  # noqa: E402

NAME = "repro-qa"
DESCRIPTION = ("QA engineer that replays a customer's bug-report steps on a web shop exactly as given "
               "and reports whether the problem reproduces, with exact values and Error IDs.")
MODEL = "holo4-35b-a3b"
ENVIRONMENTS = ["h/browser"]
SKILLS = ["h/planning", "h/answering", "h/user-collaboration"]

INSTRUCTIONS = """You are a meticulous QA engineer reproducing customer bug reports. Nobody is watching
live: never ask questions or wait for confirmation; decide, act, and report.

Rules:
1. Follow the numbered steps literally and in order. Use values character for character, even if
   they look like typos (SAVE5O with a letter O is NOT SAVE50). Never "fix" the customer's input.
2. No workarounds. If a page shows an error, that is evidence: read it, do not route around it.
3. If the task says some steps were removed on purpose (a minimisation trial), do ONLY the listed
   steps. Never add, repeat, reorder or complete steps. If a step is impossible on the current page,
   skip it and say so.
4. After each step, call report_step(n, observation) with what the page now shows, quoting totals and
   messages exactly. Keep observations short.
5. Before calling something a bug, check whether it is documented behaviour (e.g. the site's Help
   page). If it is, set expected_behavior=true and explain. When Help documents an exception or
   condition (items that don't count, case-sensitive codes, limits), check whether it applies to THIS
   case: look at every item and value involved for labels or badges (e.g. "SALE", gift card, excluded)
   on the product list and the cart, and quote what you found for each item.
6. When an error page shows an Error ID, call fetch_server_logs() and say in notes whether the ID
   appears in the server log and with which exception.
6b. When the complaint is about something not visible on screen (a card charge, a bank statement,
   an email), call fetch_server_logs() after the last step and judge from the log, not the page: a
   server error logged during your steps counts as reproduced (reproduced=true) even if every page
   looked fine. Quote the logged error text and its Error ID in error_text
   (e.g. "Server log: <error> (Error ID: <id>)").
7. Quote every value, message and Error ID exactly as displayed. Never invent or round numbers.
8. Do not place real orders beyond what the steps say."""


def tool_definitions() -> list[dict]:
    return [t.definition() for t in default_tools("http://unused", 0.0, lambda *a, **k: None)]


def spec() -> dict:
    return dict(name=NAME, description=DESCRIPTION, environments=ENVIRONMENTS, model=MODEL,
                instructions=INSTRUCTIONS, skills=SKILLS,
                answer_format=ReproResult.model_json_schema(), tools=tool_definitions())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true", help="print the spec and exit")
    args = ap.parse_args()
    s = spec()
    if args.show:
        print(json.dumps(s, indent=2))
        return 0
    client = _make_client()
    digest = hashlib.sha256(json.dumps(s, sort_keys=True).encode()).hexdigest()[:16]
    try:
        client.agents.get_agent(NAME)
        exists = True
    except Exception as exc:
        if getattr(exc, "status_code", None) != 404:
            raise
        exists = False
    if exists:
        agent = client.agents.update_agent(NAME, message=f"spec {digest}", **s)
        print(f"updated {NAME}")
    else:
        agent = client.agents.create_agent(idempotency_key=f"{NAME}-{digest}", message=f"spec {digest}", **s)
        print(f"created {NAME}")
    d = agent.model_dump() if hasattr(agent, "model_dump") else {}
    print(json.dumps({k: d.get(k) for k in ("name", "model", "environments", "skills")}, default=str))
    print("tools:", [t["name"] for t in s["tools"]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
