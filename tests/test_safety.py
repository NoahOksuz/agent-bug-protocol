"""Regression tests for input that comes from customers (complaints, steps) or from the browser."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from abp import server
from abp.pipeline import fixer, replay, tickets


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    return TestClient(server.create_app(tmp_path))


def test_ticket_images_stay_inside_the_job_directory(tmp_path, monkeypatch):
    job = tmp_path / "job"
    (job / "keyframes").mkdir(parents=True)
    (job / "keyframes" / "ok.png").write_bytes(b"png")
    (job / "notes.txt").write_text("not an image")
    (tmp_path / "secret.png").write_bytes(b"outside")
    uploaded = []
    monkeypatch.setattr(tickets, "zendesk_upload",
                        lambda c, path: uploaded.append(path.name) or ("tok", "https://zd.example/x.png"))
    sources = ["keyframes/ok.png", "../secret.png", str(tmp_path / "secret.png"), "notes.txt"]
    payload = {"ticket": {"comment": {"html_body": "".join(f'<img src="{s}" alt="">' for s in sources)}}}
    assert tickets.inline_zendesk_images(httpx.Client(), payload, job) == 1
    assert uploaded == ["ok.png"]


@pytest.mark.parametrize("path", ["http://evil.example/cart?a=1", "HTTPS://evil.example/cart?a=1", "/cart?a=1",
                                  "cart?a=1"])
def test_steps_cannot_leave_the_site_under_test(path):
    assert replay._join("https://staging.example", path) == "https://staging.example/cart?a=1"


def test_zendesk_callback_escapes_query_parameters(client):
    r = client.get("/zendesk/callback", params={"error": "<script>x()</script>", "error_description": "<img>"})
    assert r.status_code == 400
    assert "<script>" not in r.text and "<img>" not in r.text


def test_cross_site_posts_are_refused(client):
    body = {"data": {"complaint": ""}}
    assert client.post("/reports", headers={"Origin": "https://evil.example"}, **body).status_code == 403
    # same origin and no origin both reach the endpoint (which rejects the empty report)
    assert client.post("/reports", headers={"Origin": "http://testserver"}, **body).status_code == 400
    assert client.post("/reports", **body).status_code == 400


def test_fix_needs_an_explicit_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(fixer, "REPO", "")
    monkeypatch.setattr(fixer, "DEMO_DIR", tmp_path / "clone")
    with pytest.raises(fixer.FixError, match="FIX_REPO"):
        fixer.ensure_repo()


def test_model_written_code_does_not_see_api_keys(monkeypatch):
    monkeypatch.setenv("HAI_API_KEY", "secret")
    monkeypatch.setenv("ZENDESK_OAUTH_TOKEN", "secret")
    assert "secret" not in json.dumps(fixer._clean_env())
