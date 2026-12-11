"""The `abp` command.

    abp demo     offline tour: demo shop + dashboard with a simulated agent, no API keys
    abp serve    dashboard + API, configured from ./.env (--login to require a login)
    abp user     add, remove and list dashboard users
    abp shop     ShopCo, the demo shop with planted bugs
    abp agent    create or update the custom H agent `repro-qa`

Settings and runs/ live in the current directory (override with ABP_HOME).
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import socket
import sys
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
    "COGNEE_API_KEY", "COGNEE_BASE_URL", "COGNEE_DATASET", "PUBLIC_BASE_URL", "ABP_LOGIN",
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
    if args.login:
        os.environ["ABP_LOGIN"] = "1"
    from abp import auth  # imports the config, which loads .env

    if auth.enabled() and not auth.load_users(auth.USERS_FILE):
        raise SystemExit(f"abp: login is on but {auth.USERS_FILE} has no users. Create one: abp user add <name>")
    if not auth.enabled() and args.host not in ("127.0.0.1", "localhost", "::1"):
        print("abp: warning: no login, so anyone who can reach this address controls the dashboard (see --login)",
              file=sys.stderr)
    _check_port(args.host, args.port)
    _run("abp.server:app", args.host, args.port)


def shop(args: argparse.Namespace) -> None:
    _check_port(args.host, args.port)
    _run("abp.shop.app:app", args.host, args.port)


def demo(args: argparse.Namespace) -> None:
    if os.environ.get("ABP_LOGIN"):
        print("abp: note: the demo never asks for a login. Use `abp serve --login` for that.", file=sys.stderr)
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


def _ask_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != first:
        raise SystemExit("abp: the passwords do not match")
    return first


def user(args: argparse.Namespace) -> None:
    from abp import auth

    path = auth.USERS_FILE
    try:
        if args.action == "list":
            print("\n".join(sorted(auth.load_users(path))) or f"no users in {path}")
        elif args.action == "remove":
            auth.remove_user(path, args.name)
            print(f"removed {args.name}")
        else:
            new = args.action == "add"
            if new == (args.name in auth.load_users(path)):  # fail before asking for a password
                raise auth.UserError(f"user {args.name!r} already exists" if new else f"no user {args.name!r}")
            auth.set_password(path, args.name, _ask_password(args.password_stdin), new=new)
            print(f"{'added' if new else 'updated'} {args.name} in {path}")
            if new and not auth.enabled():
                print("Login is off. Turn it on with ABP_LOGIN=1 in .env, or: abp serve --login")
    except auth.UserError as exc:
        raise SystemExit(f"abp: {exc}") from exc


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="abp", description="Agent Bug Protocol: 'it's broken' in, verified repro out.")
    ap.add_argument("--version", action="version", version=f"abp {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    def add(name: str, func, help_: str, port: int | None = None) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_, description=help_)
        p.set_defaults(func=func)
        if port:
            p.add_argument("--host", default="127.0.0.1",
                           help="bind address (default %(default)s)")
            p.add_argument("--port", type=int, default=port)
        return p

    add("demo", demo, "offline tour with a simulated agent, no API keys", 8000).add_argument(
        "--shop-port", type=int, default=8001)
    add("serve", serve, "run the dashboard and API", 8000).add_argument(
        "--login", action="store_true", help="require a login for the dashboard (same as ABP_LOGIN=1)")
    users = add("user", user, "manage dashboard users").add_subparsers(dest="action", required=True)
    for action, help_ in (("add", "create a user"), ("passwd", "change a password"), ("remove", "delete a user")):
        p = users.add_parser(action, help=help_)
        p.add_argument("name")
        if action != "remove":
            p.add_argument("--password-stdin", action="store_true", help="read the password from standard input")
    users.add_parser("list", help="list user names")
    add("shop", shop, "run the demo shop with planted bugs", 8001)
    add("agent", agent, "create or update the custom H agent").add_argument(
        "--show", action="store_true", help="print the agent spec and exit")

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
