"""``/api/security/password``: Settings sets the sign-in password through the app's own gate.

`src/security_routes.py` is vendored verbatim and tested in project-scaffolding; this covers the
app-side wiring: the route sits behind the bearer gate, a saved password is the one `/api/login`
accepts, and the terminal setter and the page store the same hash.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src import password

TOKEN = "t" * 32
NEW = "a-new-password"
JSON_HEADERS = {"Content-Type": "application/json"}


@pytest.fixture(autouse=True)
def _password_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the store at a temp file so a run never reads or writes the live hash."""
    path = tmp_path / "app_password.json"
    monkeypatch.setenv(password.ENV_VAR, str(path))
    return path


def _from(app: FastAPI, host: str) -> TestClient:
    """A client the middleware sees at ``host``: the default TestClient is neither loopback nor remote."""

    async def fake_client(scope, receive, send):
        if scope.get("type") == "http":
            scope["client"] = (host, 12345)
        await app(scope, receive, send)

    return TestClient(fake_client)


def _remote(app: FastAPI) -> TestClient:
    return _from(app, "10.0.0.42")


def test_the_state_reads_not_set_until_a_password_is_stored(webapp_client) -> None:
    client, app, _ = webapp_client
    app.state.webapp_config.auth_password = ""
    assert client.get("/api/security/password").json() == {"configured": False}
    password.set_password(NEW)
    assert client.get("/api/security/password").json() == {"configured": True}


def test_the_old_plaintext_password_counts_as_set(webapp_client) -> None:
    client, app, _ = webapp_client
    app.state.webapp_config.auth_password = "letmein"
    assert client.get("/api/security/password").json() == {"configured": True}


def test_a_saved_password_is_the_one_login_accepts_and_needs_no_restart(webapp_client) -> None:
    _, app, _ = webapp_client
    client = _from(app, "127.0.0.1")
    app.state.webapp_config.auth_token = TOKEN
    app.state.webapp_config.auth_password = ""
    saved = client.post("/api/security/password", json={"password": NEW})
    assert saved.status_code == 200
    assert saved.json() == {"restart_needed": False, "access_token_created": False}
    assert password.check_password(NEW)
    assert client.post("/api/login", json={"password": NEW}).json() == {"token": TOKEN}
    assert client.post("/api/login", json={"password": "wrong-password"}).status_code == 401


def test_a_password_under_the_minimum_is_refused_and_stores_nothing(webapp_client, _password_file: Path) -> None:
    client, app, _ = webapp_client
    app.state.webapp_config.auth_password = ""
    res = client.post("/api/security/password", json={"password": "short"})
    assert res.status_code == 422
    assert not _password_file.exists()


def test_the_reply_never_carries_the_password(webapp_client) -> None:
    client, _, _ = webapp_client
    res = client.post("/api/security/password", json={"password": NEW})
    assert NEW not in res.text
    assert NEW not in client.get("/api/security/password").text


def test_a_remote_caller_without_the_token_cannot_read_or_set_it(webapp_client, _password_file: Path) -> None:
    _, app, _ = webapp_client
    app.state.webapp_config.auth_token = TOKEN
    remote = _remote(app)
    assert remote.get("/api/security/password").status_code == 401
    assert remote.post("/api/security/password", json={"password": NEW}).status_code == 401
    assert not _password_file.exists()


def test_a_remote_caller_with_the_token_can_set_it(webapp_client) -> None:
    _, app, _ = webapp_client
    app.state.webapp_config.auth_token = TOKEN
    res = _remote(app).post(
        "/api/security/password", json={"password": NEW},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert res.status_code == 200
    assert password.check_password(NEW)
