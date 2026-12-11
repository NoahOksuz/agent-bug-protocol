"""Optional login for the dashboard. Off by default: turn it on with ABP_LOGIN=1 or `abp serve --login`.

Users live in <ABP_HOME>/users.json (scrypt hashes) and are managed with `abp user`. Sessions are kept in
memory, so restarting the server logs everyone out.

With login on, everything needs a session except the pages customers use, because customers have no
accounts. ABP_CUSTOMER_PAGES=0 closes those too.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from abp.pipeline.config import ROOT, settings

USERS_FILE = ROOT / "users.json"
COOKIE = "abp_session"
SESSION_SECONDS = 12 * 3600
MIN_PASSWORD = 8
ATTEMPT_WINDOW = 300
MAX_ATTEMPTS = 5  # per client address and user name
MAX_ATTEMPTS_PER_NAME = 30  # from all addresses together: a proxy lets clients forge theirs

_NAME = re.compile(r"[A-Za-z0-9._@+-]{1,64}")
_SCRYPT = {"n": 2**14, "r": 8, "p": 5}

# Reachable without a session. Anything not listed, including routes added later, needs one.
_LOGIN_ROUTES = {("GET", "/login"), ("POST", "/login"), ("POST", "/logout")}
_CUSTOMER_ROUTES = {("GET", "/report"), ("POST", "/reports"), ("GET", "/hotline"), ("GET", "/hotline/config"),
                    ("GET", "/hotline/signed-url"), ("POST", "/hotline/start"), ("POST", "/hotline/turn"),
                    ("POST", "/hotline/end")}
_TRACK = re.compile(r"/track/[A-Za-z0-9._-]+(/reply\.mp3)?")


class UserError(ValueError):
    pass


# ---- users file ---------------------------------------------------------------------------------
def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT).hex()


def load_users(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {}


def _save_users(path: Path, users: dict) -> None:
    tmp = Path(f"{path}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(users, f, indent=1)
    os.replace(tmp, path)


def set_password(path: Path, name: str, password: str, *, new: bool) -> None:
    """Create a user (new=True) or change an existing user's password."""
    if not _NAME.fullmatch(name):
        raise UserError("user names are 1-64 letters, digits or . _ @ + -")
    users = load_users(path)
    if new and name in users:
        raise UserError(f"user {name!r} already exists (change the password with `abp user passwd {name}`)")
    if not new and name not in users:
        raise UserError(f"no user {name!r}")
    if len(password) < MIN_PASSWORD:
        raise UserError(f"passwords need at least {MIN_PASSWORD} characters")
    salt = secrets.token_bytes(16)
    users[name] = {"salt": salt.hex(), "hash": _hash(password, salt)}
    _save_users(path, users)


def remove_user(path: Path, name: str) -> None:
    users = load_users(path)
    if users.pop(name, None) is None:
        raise UserError(f"no user {name!r}")
    _save_users(path, users)


def _verify(path: Path, name: str, password: str) -> str | None:
    """The stored hash if the password is right. Unknown names cost the same time as wrong passwords."""
    record = load_users(path).get(name)
    computed = _hash(password, bytes.fromhex(record["salt"]) if record else bytes(16))
    return record["hash"] if record and hmac.compare_digest(computed, record["hash"]) else None


# ---- server side --------------------------------------------------------------------------------
# Both settings fail closed: a value we do not recognise turns login on and customer pages off.
def enabled() -> bool:
    return str(settings.ABP_LOGIN).strip().lower() not in ("", "0", "false", "no", "off")


def _customer_pages_open() -> bool:
    return str(settings.ABP_CUSTOMER_PAGES).strip().lower() in ("", "1", "true", "yes", "on")


def is_anonymous(request: Request) -> bool:
    """True for a request with no session while login is on, i.e. a customer."""
    return enabled() and not request.state.user


def _is_public(method: str, path: str) -> bool:
    if (method, path) in _LOGIN_ROUTES:
        return True
    return _customer_pages_open() and ((method, path) in _CUSTOMER_ROUTES
                                       or (method == "GET" and bool(_TRACK.fullmatch(path))))


class _Sessions:
    def __init__(self, users_path: Path):
        self.users_path = users_path
        self._lock = threading.Lock()
        self._sessions: dict[str, tuple[str, str, float]] = {}  # token -> (name, password hash, expiry)
        self._attempts: dict[tuple[str, str], list[float]] = {}

    def allow_attempt(self, key: tuple[str, str]) -> bool:
        """Counts the attempt before the password is checked, so parallel guesses are limited too."""
        now = time.time()
        with self._lock:
            for old in [k for k, v in self._attempts.items() if now - v[-1] >= ATTEMPT_WINDOW]:
                del self._attempts[old]
            limits = {key: MAX_ATTEMPTS, ("*", key[1]): MAX_ATTEMPTS_PER_NAME}
            recent = {k: [t for t in self._attempts.get(k, []) if now - t < ATTEMPT_WINDOW] for k in limits}
            if any(len(recent[k]) >= limit for k, limit in limits.items()):
                return False
            for k in limits:
                self._attempts[k] = [*recent[k], now]
            return True

    def start(self, key: tuple[str, str], name: str, password: str) -> str | None:
        stored = _verify(self.users_path, name, password)
        if stored is None:
            return None
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._attempts.pop(key, None)
            everyone = self._attempts.get(("*", key[1]))
            if everyone:  # a successful login is not a guess
                everyone.pop()
                if not everyone:
                    del self._attempts[("*", key[1])]
            self._sessions[token] = (name, stored, time.time() + SESSION_SECONDS)
        return token

    def user(self, token: str | None) -> str | None:
        entry = self._sessions.get(token or "")
        if entry is None:
            return None
        name, stored, expires = entry
        # removing a user or changing their password ends their sessions
        if time.time() > expires or load_users(self.users_path).get(name, {}).get("hash") != stored:
            self.end(token)
            return None
        return name

    def end(self, token: str | None) -> None:
        with self._lock:
            self._sessions.pop(token or "", None)


def install(app: FastAPI, users_path: Path, login_page: Path) -> None:
    sessions = _Sessions(users_path)

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        request.state.user = None
        if enabled():
            request.state.user = sessions.user(request.cookies.get(COOKIE))
            if request.state.user is None and not _is_public(request.method, request.scope["path"]):
                if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
                    return RedirectResponse("/login", status_code=303)
                return JSONResponse({"detail": "login required"}, status_code=401)
        return await call_next(request)

    @app.get("/login", include_in_schema=False)
    def show_login(request: Request):
        if not enabled() or request.state.user:
            return RedirectResponse("/", status_code=303)
        return FileResponse(login_page, headers={"Cache-Control": "no-store"})

    @app.post("/login", include_in_schema=False)
    def log_in(request: Request, username: str = Form(""), password: str = Form("")):
        if not enabled():
            return RedirectResponse("/", status_code=303)
        key = (request.client.host if request.client else "", username[:64].lower())
        if not sessions.allow_attempt(key):
            return RedirectResponse("/login?error=locked", status_code=303)
        token = sessions.start(key, username, password)
        if token is None:
            return RedirectResponse("/login?error=wrong", status_code=303)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https")
        return response

    @app.post("/logout", include_in_schema=False)
    def log_out(request: Request):
        sessions.end(request.cookies.get(COOKIE))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE)
        return response
