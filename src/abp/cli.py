"""The `abp` command.

    abp demo     offline tour: demo shop + dashboard with a simulated agent, no API keys
    abp serve    dashboard + API, configured from ./.env
    abp shop     ShopCo, the demo shop with planted bugs
    abp agent    create or update the custom H agent `repro-qa`

Settings and runs/ live in the current directory (override with ABP_HOME).
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import threading
import time
from importlib import resources
from pathlib import Path

from abp import __version__

# `abp demo` must never spend credits or file real tickets, so these are blanked even if exported.
_DEMO_BLANK = (
    "HAI_API_KEY", "VLM_API_KEY", "FIX_API_KEY", "FIX_AUTO", "FIX_REPO",
    "ZENDESK_SUBDOMAIN", "ZENDESK_EMAIL", "ZENDESK_TOKEN", "ZENDESK_OAUTH_TOKEN",
    "ZENDESK_CLIENT_ID", "ZENDESK_CLIENT_SECRET",
    "INCIDENTIO_API_KEY", "ELEVENLABS_API_KEY", "ELEVENLABS_AGENT_ID",
    "COGNEE_API_KEY", "COGNEE_BASE_URL", "COGNEE_DATASET", "PUBLIC_BASE_URL",
)


def _check_port(host: str, port: int) -> None:
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError as exc:
            raise SystemExit(f"abp: cannot listen on {host}:{port} ({exc.strerror}); pick another port") from exc


def _run(app, host: str, port: int) -> None:
    import uvicorn
    uvicorn.run(app, host=host, port=port)


def serve(args: argparse.Namespace) -> None:
    _check_port(args.host, args.port)
    _run("abp.server:app", args.host, args.port)


def shop(args: argparse.Namespace) -> None:
    _check_port(args.host, args.port)
    _run("abp.shop.app:app", args.host, args.port)


def demo(args: argparse.Namespace) -> None:
    for key in _DEMO_BLANK:
        os.environ[key] = ""
    os.environ["REPLAY_MOCK"] = "1"
    os.environ["SHOP_URL"] = f"http://127.0.0.1:{args.shop_port}"
    os.environ.setdefault("ABP_HOME", str(Path.cwd() / ".abp-demo"))
    _check_port(args.host, args.port)
    _check_port(args.host, args.shop_port)

    import uvicorn

    from abp.shop.app import app as shop_app

    shop_server = uvicorn.Server(uvicorn.Config(shop_app, host=args.host, port=args.shop_port,
                                                log_level="warning"))
    threading.Thread(target=shop_server.run, daemon=True, name="abp-demo-shop").start()
    deadline = time.time() + 15
    while not shop_server.started:
        if time.time() > deadline:
            raise SystemExit("abp: the demo shop did not start")
        time.sleep(0.05)

    from abp import server  # imported late: reads the environment set above

    sample = _seed(server.app.state.store)
    link = f"http://localhost:{args.port}" + (f"/#{sample}" if sample else "")
    print(f"\n  ABP demo (simulated agent, nothing leaves this machine)\n"
          f"  dashboard  {link}\n"
          f"  demo shop  http://localhost:{args.shop_port}\n")
    _run(server.app, args.host, args.port)


def _seed(store) -> str | None:
    """Start the sample reports on first run; returns the id of the one to open first."""
    if store.list():
        return None
    from abp.pipeline.models import ReproSteps
    from abp.pipeline.runner import RunOptions, run_job

    samples = json.loads(resources.files("abp").joinpath("samples.json").read_text(encoding="utf-8"))
    ids = []
    for sample in samples:
        steps = ReproSteps.model_validate(sample["steps"])
        opts = RunOptions(minimise=sample["minimise"], agent=None)
        job = store.create(sample["complaint"], opts, source="steps_json")
        store.start(job.id, run_job, job.id, None, steps, opts, store)
        ids.append(job.id)
    return ids[0]


def agent(args: argparse.Namespace) -> None:
    from abp.agent import main as agent_main
    raise SystemExit(agent_main(["--show"] if args.show else []))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="abp", description="Agent Bug Protocol: 'it's broken' in, verified repro out.")
    ap.add_argument("--version", action="version", version=f"abp {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    def add(name: str, func, help_: str, port: int | None = None) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_, description=help_)
        p.set_defaults(func=func)
        if port:
            p.add_argument("--host", default="127.0.0.1",
                           help="bind address (default %(default)s; there is no authentication)")
            p.add_argument("--port", type=int, default=port)
        return p

    add("demo", demo, "offline tour with a simulated agent, no API keys", 8000).add_argument(
        "--shop-port", type=int, default=8001)
    add("serve", serve, "run the dashboard and API", 8000)
    add("shop", shop, "run the demo shop with planted bugs", 8001)
    add("agent", agent, "create or update the custom H agent").add_argument(
        "--show", action="store_true", help="print the agent spec and exit")

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
