"""Optional dashboard login (abp/auth.py) and the customer-safe tracking link."""
import io
import re
import stat

import pytest
from fastapi.testclient import TestClient

from abp import auth, cli, server

PASSWORD = "correct horse"
PUBLIC_WITH_LOGIN = {"/login", "/logout", "/report", "/hotline", "/hotline/config", "/hotline/signed-url",
                     "/hotline/start", "/hotline/turn", "/hotline/end", "/track/{token}",
                     "/track/{token}/reply.mp3"}


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "run_job", lambda *args: calls.append(args))
    return calls


@pytest.fixture
def make(tmp_path, monkeypatch, started):
    for name in ("ABP_LOGIN", "ABP_CUSTOMER_PAGES", "PUBLIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)

    def build(login=True):
        if login:
            monkeypatch.setenv("ABP_LOGIN", "1")
        app = server.create_app(tmp_path / "runs", users_file=tmp_path / "users.json")
        return TestClient(app, follow_redirects=False)

    return build


@pytest.fixture
def users(tmp_path):
    path = tmp_path / "users.json"
    auth.set_password(path, "alice", PASSWORD, new=True)
    return path


def log_in(client, password=PASSWORD, name="alice"):
    return client.post("/login", data={"username": name, "password": password})


def submit(client, **data):
    files = {"video": ("clip.mp4", b"not really a video", "video/mp4")}
    return client.post("/reports", data={"complaint": "it is broken", **data}, files=files)


def test_login_is_off_by_default(make):
    client = make(login=False)
    assert client.get("/").status_code == 200
    assert client.get("/reports").status_code == 200
    assert client.get("/config").json()["user"] is None
    assert client.get("/login").headers["location"] == "/"


def test_every_route_needs_a_session_unless_listed_as_public(make, users):
    client = make()
    checked = 0
    for route in client.app.routes:
        path = getattr(route, "path", "")
        if not path or path in PUBLIC_WITH_LOGIN:
            continue
        url = re.sub(r"\{[^}]+\}", "x", path)
        for method in getattr(route, "methods", None) or {"GET"}:
            if (method, path) == ("POST", "/reports"):  # customer intake
                continue
            assert client.request(method, url).status_code == 401, f"{method} {path} is open"
            checked += 1
    assert checked >= 10
    for url in ("/runs/x/job.json", "/static/index.html", "/reports/", "/anything-new"):
        assert client.get(url).status_code == 401


def test_browsers_are_sent_to_the_login_page(make, users):
    client = make()
    r = client.get("/", headers={"Accept": "text/html"})
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert "Log in" in client.get("/login").text


def test_log_in_and_out(make, users):
    client = make()
    assert log_in(client, "wrong password").headers["location"] == "/login?error=wrong"
    assert log_in(client, name="mallory").headers["location"] == "/login?error=wrong"
    assert client.get("/reports").status_code == 401
    r = log_in(client)
    assert r.headers["location"] == "/"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert client.get("/reports").status_code == 200
    assert client.get("/config").json()["user"] == "alice"
    token = client.cookies[auth.COOKIE]
    client.post("/logout")
    client.cookies.set(auth.COOKIE, token)  # a copied cookie is dead too
    assert client.get("/reports").status_code == 401


@pytest.mark.parametrize("change", [
    lambda path: auth.set_password(path, "alice", "a new password", new=False),
    lambda path: auth.remove_user(path, "alice"),
])
def test_changing_or_removing_a_user_ends_their_sessions(make, users, change):
    client = make()
    log_in(client)
    change(users)
    assert client.get("/reports").status_code == 401


def test_repeated_guesses_are_locked_out(make, users):
    client = make()
    for _ in range(auth.MAX_ATTEMPTS):
        assert log_in(client, "guess").headers["location"] == "/login?error=wrong"
    assert log_in(client).headers["location"] == "/login?error=locked"


def test_passwords_are_hashed_in_a_private_file(users):
    assert PASSWORD not in users.read_text()
    assert stat.S_IMODE(users.stat().st_mode) == 0o600


def test_customers_can_report_but_not_steer_the_agent(make, users, started):
    client = make()
    steps = '{"summary": "x", "steps": [], "expected": "", "actual": ""}'
    r = submit(client, steps_json=steps, agent="h/expensive-agent")
    assert r.status_code == 200
    _, video_path, given_steps, opts, _ = started[-1]
    assert given_steps is None and video_path is not None and opts.agent is None


def test_staff_can_still_choose_steps_and_agent(make, users, started):
    client = make()
    log_in(client)
    steps = '{"summary": "x", "steps": [], "expected": "", "actual": ""}'
    submit(client, steps_json=steps, agent="h/web-surfer-pro")
    _, _, given_steps, opts, _ = started[-1]
    assert given_steps is not None and opts.agent == "h/web-surfer-pro"


def test_tracking_link_shows_only_what_a_customer_may_see(make, users):
    client = make()
    body = submit(client).json()
    r = client.get(f"/track/{body['track']}")
    assert r.status_code == 200
    assert set(r.json()) == {"stage", "reply", "reference", "voice_note"}
    for guess in (body["job_id"], body["job_id"] + ".guess", "nope"):
        assert client.get(f"/track/{guess}").status_code == 404
    assert client.get(f"/reports/{body['job_id']}").status_code == 401
    assert client.get(f"/track/{body['track']}/reply.mp3").status_code == 404


def test_customer_pages_can_be_closed(make, users, monkeypatch):
    monkeypatch.setenv("ABP_CUSTOMER_PAGES", "0")
    client = make()
    assert client.get("/report").status_code == 401
    assert client.get("/hotline").status_code == 401
    assert submit(client).status_code == 401


def test_user_commands(tmp_path, monkeypatch, capsys):
    path = tmp_path / "users.json"
    monkeypatch.setattr(auth, "USERS_FILE", path)

    def run(*argv, stdin=""):
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        cli.main(["user", *argv])
        return capsys.readouterr().out

    run("add", "bob", "--password-stdin", stdin="a long password\n")
    assert run("list") == "bob\n"
    with pytest.raises(SystemExit, match="already exists"):
        run("add", "bob", "--password-stdin", stdin="another password\n")
    with pytest.raises(SystemExit, match="at least"):
        run("passwd", "bob", "--password-stdin", stdin="short\n")
    with pytest.raises(SystemExit, match="no user"):
        run("passwd", "carol", "--password-stdin", stdin="a long password\n")
    run("remove", "bob")
    assert auth.load_users(path) == {}


def test_serve_with_login_needs_a_user(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setenv("ABP_LOGIN", "")  # restored after the test; --login sets it
    with pytest.raises(SystemExit, match="abp user add"):
        cli.main(["serve", "--login"])


def test_forging_the_client_address_does_not_buy_unlimited_guesses(users):
    sessions = auth._Sessions(users)
    allowed = [sessions.allow_attempt((f"10.0.0.{i}", "alice")) for i in range(auth.MAX_ATTEMPTS_PER_NAME + 5)]
    assert allowed.count(True) == auth.MAX_ATTEMPTS_PER_NAME


def test_successful_logins_do_not_count_as_guesses(users):
    sessions = auth._Sessions(users)
    for _ in range(auth.MAX_ATTEMPTS_PER_NAME + 5):
        assert sessions.allow_attempt(("10.0.0.1", "alice"))
        assert sessions.start(("10.0.0.1", "alice"), "alice", PASSWORD)


@pytest.mark.parametrize("value", ["enabled", "y", "TRUE", "on "])
def test_an_unusual_value_turns_login_on_rather_than_off(monkeypatch, value):
    monkeypatch.setenv("ABP_LOGIN", value)
    assert auth.enabled()


@pytest.mark.parametrize("value", ["closed", "none", "0"])
def test_an_unusual_value_closes_customer_pages(monkeypatch, value):
    monkeypatch.setenv("ABP_CUSTOMER_PAGES", value)
    assert not auth._is_public("GET", "/report")
