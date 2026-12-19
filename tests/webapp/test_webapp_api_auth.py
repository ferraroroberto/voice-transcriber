"""FastAPI tests for the BearerTokenMiddleware.

Loopback callers (the TestClient is one — 127.0.0.1) always bypass, so
to exercise the gate we override `request.client.host` via the ASGI
``scope``-rewriting middleware below.
"""

from __future__ import annotations

# Standard library imports
import logging
import threading

# Third-party imports
import pytest
from fastapi.testclient import TestClient

from app.webapp.middleware import NO_TOKEN_DETAIL
from app.webapp.routers.auth import make_login_alert
from src.login_lockout import FREE_ATTEMPTS, LoginLockout


@pytest.fixture
def non_loopback_client(webapp_client):
    """Wrap the app in a tiny middleware that rewrites the ASGI client
    tuple so the bearer-token middleware sees us as a non-loopback
    caller. Lets us test the gate end-to-end without monkeypatching
    Starlette internals."""
    _, app, _ = webapp_client

    async def fake_remote(scope, receive, send):
        if scope.get("type") == "http":
            scope["client"] = ("10.0.0.42", 12345)
        await app(scope, receive, send)

    return TestClient(fake_remote)


@pytest.fixture
def loopback_client(webapp_client):
    """Counterpart of non_loopback_client — pins the ASGI client to
    127.0.0.1 so the middleware's loopback bypass kicks in. The default
    TestClient reports ``("testclient", 50000)``, which is NOT in
    ``_LOOPBACK_HOSTS``."""
    _, app, _ = webapp_client

    async def fake_loopback(scope, receive, send):
        if scope.get("type") == "http":
            scope["client"] = ("127.0.0.1", 12345)
        await app(scope, receive, send)

    return TestClient(fake_loopback)


class TestNoTokenConfigured:
    """With no token there is nothing a remote caller could present, so only
    the PC itself is served."""

    def test_loopback_works_without_a_token(self, webapp_client, loopback_client):
        _, app, _ = webapp_client
        assert app.state.webapp_config.auth_token == ""
        assert loopback_client.get("/api/config").status_code == 200

    def test_remote_caller_is_refused(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        assert app.state.webapp_config.auth_token == ""
        resp = non_loopback_client.get("/api/config")
        assert resp.status_code == 401
        assert resp.json()["detail"] == NO_TOKEN_DETAIL

    def test_remote_write_is_refused(self, webapp_client, non_loopback_client):
        resp = non_loopback_client.post("/api/sessions", json={})
        assert resp.status_code == 401

    def test_remote_query_token_cannot_match_an_empty_one(
        self, webapp_client, non_loopback_client
    ):
        assert non_loopback_client.get("/api/config?token=").status_code == 401

    def test_remote_page_still_boots(self, webapp_client, non_loopback_client):
        assert non_loopback_client.get("/healthz").status_code == 200

    def test_startup_logs_why(self, webapp_client, caplog):
        _, app, _ = webapp_client
        with caplog.at_level(logging.ERROR, logger="app.webapp.server"):
            with TestClient(app):
                pass
        assert any("No auth_token configured" in r.message for r in caplog.records)


class TestLoopbackBypass:
    def test_loopback_skips_token_even_when_configured(
        self, webapp_client, loopback_client
    ):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        # No Authorization header — loopback still allowed.
        resp = loopback_client.get("/api/config")
        assert resp.status_code == 200


class TestCrossOriginWriteOnBypass:
    """A page on another site, open in the PC's own browser, reaches the app as
    loopback; its writes must not ride the token bypass."""

    def test_cross_origin_write_is_refused(self, webapp_client, loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = loopback_client.post(
            "/api/save-text",
            headers={"Origin": "https://evil.example"},
            json={"text": "planted"},
        )
        assert resp.status_code == 403

    def test_cross_origin_write_is_refused_with_the_gate_off(self, webapp_client):
        client, app, _ = webapp_client
        assert app.state.webapp_config.auth_token == ""
        resp = client.post(
            "/api/save-text",
            headers={"Origin": "null"},
            json={"text": "planted"},
        )
        assert resp.status_code == 403

    def test_same_origin_write_passes(self, webapp_client, loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = loopback_client.post(
            "/api/save-text",
            headers={"Origin": "http://testserver"},
            json={"text": "mine"},
        )
        assert resp.status_code == 200

    def test_write_without_origin_passes(self, webapp_client, loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = loopback_client.post("/api/save-text", json={"text": "script"})
        assert resp.status_code == 200

    def test_cross_origin_read_is_not_refused(self, webapp_client, loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = loopback_client.get(
            "/api/config", headers={"Origin": "https://evil.example"}
        )
        assert resp.status_code == 200


class TestNonLoopback:
    def test_missing_token_returns_401(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = non_loopback_client.get("/api/config")
        assert resp.status_code == 401
        assert resp.headers.get("WWW-Authenticate", "").startswith("Bearer")

    def test_wrong_token_returns_401(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = non_loopback_client.get(
            "/api/config",
            headers={"Authorization": "Bearer wrong"},
        )
        assert resp.status_code == 401

    def test_correct_token_in_header(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = non_loopback_client.get(
            "/api/config",
            headers={"Authorization": "Bearer secret-token"},
        )
        assert resp.status_code == 200

    def test_correct_token_in_query_string_is_refused(self, webapp_client, non_loopback_client):
        # A URL lands in logs, history and Referer headers, so the token is
        # accepted from the Authorization header only.
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = non_loopback_client.get("/api/config?token=secret-token")
        assert resp.status_code == 401

    def test_non_ascii_wrong_token_returns_401(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        header = non_loopback_client.get(
            "/api/config", headers={"Authorization": "Bearer café".encode("latin-1")},
        )
        assert header.status_code == 401

    def test_non_ascii_token_is_accepted(self, webapp_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "señor-token"

        # The test client re-encodes a non-ASCII header, so the raw latin-1 bytes
        # a browser sends are put on the ASGI scope directly.
        async def remote_with_header(scope, receive, send):
            if scope.get("type") == "http":
                scope["client"] = ("10.0.0.42", 12345)
                scope["headers"] = [
                    *scope["headers"],
                    (b"authorization", "Bearer señor-token".encode("latin-1")),
                ]
            await app(scope, receive, send)

        assert TestClient(remote_with_header).get("/api/config").status_code == 200

    def test_healthz_is_exempt(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = non_loopback_client.get("/healthz")
        assert resp.status_code == 200

    @pytest.mark.parametrize("path", ["/healthz-detail", "/install-ca-key"])
    def test_route_sharing_an_exempt_prefix_still_needs_the_token(
        self, webapp_client, non_loopback_client, path
    ):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        app.add_api_route(path, lambda: {"private": True})
        resp = non_loopback_client.get(path)
        assert resp.status_code == 401

    def test_static_is_exempt(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        # Static mount serves the JS file; the gate must not block it.
        resp = non_loopback_client.get("/static/app.js")
        # 200 if app.js exists, 404 if missing — but NEVER 401.
        assert resp.status_code != 401

    def test_login_is_exempt(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        app.state.webapp_config.auth_password = "letmein"
        # No token presented — login should still be reachable.
        resp = non_loopback_client.post(
            "/api/login",
            json={"password": "letmein"},
        )
        # 200 with the token handed back.
        assert resp.status_code == 200
        assert resp.json()["token"] == "secret-token"


class TestLoginEndpoint:
    def test_stored_hash_replaces_the_legacy_password(self, webapp_client, tmp_path, monkeypatch):
        from src import password

        monkeypatch.setenv(password.ENV_VAR, str(tmp_path / "app_password.json"))
        client, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        app.state.webapp_config.auth_password = "letmein"
        password.set_password("43214321")
        assert client.post("/api/login", json={"password": "43214321"}).json()["token"] == "secret-token"
        assert client.post("/api/login", json={"password": "letmein"}).status_code == 401

    def test_503_when_no_password_configured(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_password = ""
        resp = client.post("/api/login", json={"password": "x"})
        assert resp.status_code == 503

    def test_503_when_no_token_configured(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_password = "letmein"
        app.state.webapp_config.auth_token = ""
        resp = client.post("/api/login", json={"password": "letmein"})
        assert resp.status_code == 503

    def test_401_on_bad_password(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_password = "letmein"
        app.state.webapp_config.auth_token = "tok"
        resp = client.post("/api/login", json={"password": "wrong"})
        assert resp.status_code == 401

    def test_401_on_non_ascii_bad_password(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_password = "letmein"
        app.state.webapp_config.auth_token = "secret-token"
        resp = client.post("/api/login", json={"password": "letmèin"})
        assert resp.status_code == 401

    def test_200_with_non_ascii_owner_password(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_password = "passñword"
        app.state.webapp_config.auth_token = "secret-token"
        resp = client.post("/api/login", json={"password": "passñword"})
        assert resp.status_code == 200
        assert resp.json()["token"] == "secret-token"

    def test_200_with_token_on_good_password(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_password = "letmein"
        app.state.webapp_config.auth_token = "tok"
        resp = client.post("/api/login", json={"password": "letmein"})
        assert resp.status_code == 200
        assert resp.json() == {"token": "tok"}


class _FakeClock:
    """A monotonic clock the test advances by hand, so nothing sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.delivered = threading.Event()

    def send_text(self, text: str) -> None:
        self.sent.append(text)
        self.delivered.set()


class _AlertOutcome(logging.Handler):
    """Sets ``seen`` when the alert thread logs its outcome."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.seen = threading.Event()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())
        self.seen.set()


@pytest.fixture
def lockout_rig(webapp_client, non_loopback_client):
    """The app with a lock-out on a fake clock and a fake alert notifier.

    The client is remote: the PC itself is never locked out.
    """
    _, app, _ = webapp_client
    client = non_loopback_client
    cfg = app.state.webapp_config
    cfg.auth_password = "correct horse battery"
    cfg.auth_token = "tok"
    cfg.notifier = "telegram"
    cfg.telegram_bot_token = "bot-secret"
    cfg.telegram_alert_chat_id = "chat-secret"
    clock = _FakeClock()
    notifier = _FakeNotifier()
    builds: list[str] = []

    def build(name, telegram):
        builds.append(name)
        return notifier

    app.state.login_lockout = LoginLockout(
        clock=clock, on_alert=make_login_alert(lambda: cfg, build=build)
    )
    return client, app, clock, notifier, builds


class TestLoginLockoutRoute:
    def test_wrong_passwords_then_429_then_success_after_the_wait(self, lockout_rig):
        client, _, clock, _, _ = lockout_rig
        codes = [
            client.post("/api/login", json={"password": f"guess-{i}"}).status_code
            for i in range(FREE_ATTEMPTS + 1)
        ]
        assert codes == [401] * (FREE_ATTEMPTS + 1)
        locked = client.post("/api/login", json={"password": "correct horse battery"})
        assert locked.status_code == 429
        assert int(locked.headers["Retry-After"]) >= 1
        clock.now += float(locked.headers["Retry-After"])
        ok = client.post("/api/login", json={"password": "correct horse battery"})
        assert ok.status_code == 200
        assert ok.json() == {"token": "tok"}

    def test_three_wrong_passwords_alert_the_owner_once(self, lockout_rig):
        client, _, _, notifier, builds = lockout_rig
        for i in range(2):
            client.post("/api/login", json={"password": f"guess-{i}"})
        assert builds == []
        client.post("/api/login", json={"password": "guess-2"})
        assert notifier.delivered.wait(timeout=5)
        for i in range(3, 6):
            client.post("/api/login", json={"password": f"guess-{i}"})
        assert builds == ["telegram"]
        assert len(notifier.sent) == 1
        text = notifier.sent[0]
        assert "voice-transcriber" in text
        assert "3 wrong passwords" in text
        assert "10.0.0.42" in text
        for secret in ("guess-", "correct horse", "tok", "bot-secret", "chat-secret"):
            assert secret not in text

    def test_notifier_none_sends_nothing(self, lockout_rig):
        client, app, _, notifier, _ = lockout_rig
        app.state.webapp_config.notifier = "none"
        app.state.login_lockout = LoginLockout(
            on_alert=make_login_alert(lambda: app.state.webapp_config)
        )
        outcome = _AlertOutcome()
        alert_log = logging.getLogger("src.login_alert")
        alert_log.addHandler(outcome)
        try:
            for i in range(4):
                assert client.post("/api/login", json={"password": f"g{i}"}).status_code == 401
            assert outcome.seen.wait(5)
        finally:
            alert_log.removeHandler(outcome)
        assert notifier.sent == []
        assert "unconfigured" in outcome.messages[0]

    def test_the_pc_itself_is_never_locked_out(self, lockout_rig, loopback_client):
        _, _, _, notifier, builds = lockout_rig
        codes = [
            loopback_client.post("/api/login", json={"password": f"guess-{i}"}).status_code
            for i in range(FREE_ATTEMPTS + 4)
        ]
        assert codes == [401] * (FREE_ATTEMPTS + 4)
        ok = loopback_client.post("/api/login", json={"password": "correct horse battery"})
        assert ok.status_code == 200
        assert builds == [] and notifier.sent == []


class TestLoginThrottling:
    """End-to-end: repeated rejections from a remote caller stop being answered on their merits."""

    def test_repeated_rejections_eventually_return_429(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        client = non_loopback_client
        app.state.webapp_config.auth_password = "correct horse battery"
        app.state.webapp_config.auth_token = "tok"

        codes = [
            client.post("/api/login", json={"password": f"guess-{i}"}).status_code
            for i in range(FREE_ATTEMPTS + 2)
        ]
        # The free allowance is answered normally; past it the endpoint
        # stops evaluating the guess at all.
        assert codes[:FREE_ATTEMPTS] == [401] * FREE_ATTEMPTS
        assert codes[-1] == 429

    def test_throttled_response_carries_retry_after(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        client = non_loopback_client
        app.state.webapp_config.auth_password = "correct horse battery"
        app.state.webapp_config.auth_token = "tok"
        for i in range(FREE_ATTEMPTS + 2):
            resp = client.post("/api/login", json={"password": f"guess-{i}"})
        assert resp.status_code == 429
        assert int(resp.headers["Retry-After"]) >= 1

    def test_correct_password_still_works_inside_the_allowance(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        client = non_loopback_client
        app.state.webapp_config.auth_password = "correct horse battery"
        app.state.webapp_config.auth_token = "tok"
        for i in range(FREE_ATTEMPTS - 1):
            client.post("/api/login", json={"password": f"guess-{i}"})
        resp = client.post(
            "/api/login", json={"password": "correct horse battery"}
        )
        assert resp.status_code == 200

    def test_success_resets_the_counter(self, webapp_client, non_loopback_client):
        _, app, _ = webapp_client
        client = non_loopback_client
        app.state.webapp_config.auth_password = "correct horse battery"
        app.state.webapp_config.auth_token = "tok"
        for i in range(FREE_ATTEMPTS - 1):
            client.post("/api/login", json={"password": f"guess-{i}"})
        client.post("/api/login", json={"password": "correct horse battery"})
        # Counter cleared — the next wrong guess is answered on its merits,
        # not throttled.
        resp = client.post("/api/login", json={"password": "wrong-again"})
        assert resp.status_code == 401


class _FinishedWorker:
    """A rolling-transcription worker whose stream ends after one ``final`` event."""

    async def subscribe(self):
        from types import SimpleNamespace

        yield SimpleNamespace(kind="final", payload={"transcript": "done"})


class TestEventStreamTicket:
    """EventSource cannot send a header, so the stream opens with a single-use ticket."""

    TOKEN = {"Authorization": "Bearer secret-token"}

    @pytest.fixture
    def session_id(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        sid = client.post("/api/sessions", json={}).json()["session_id"]
        app.state.partial_workers[sid] = _FinishedWorker()
        return sid

    def _mint(self, client, sid) -> str:
        resp = client.post(f"/api/sessions/{sid}/events-ticket", headers=self.TOKEN)
        assert resp.status_code == 200
        return resp.json()["ticket"]

    def test_minting_needs_the_token(self, non_loopback_client, session_id):
        resp = non_loopback_client.post(f"/api/sessions/{session_id}/events-ticket")
        assert resp.status_code == 401

    def test_minting_for_an_unknown_session_is_404(self, non_loopback_client, session_id):
        resp = non_loopback_client.post("/api/sessions/nope/events-ticket", headers=self.TOKEN)
        assert resp.status_code == 404

    def test_a_ticket_opens_the_stream_once(self, non_loopback_client, session_id):
        ticket = self._mint(non_loopback_client, session_id)
        url = f"/api/sessions/{session_id}/events?ticket={ticket}"
        first = non_loopback_client.get(url)
        assert first.status_code == 200
        assert "event: final" in first.text
        assert non_loopback_client.get(url).status_code == 401

    def test_the_token_in_the_query_does_not_open_the_stream(self, non_loopback_client, session_id):
        resp = non_loopback_client.get(f"/api/sessions/{session_id}/events?token=secret-token")
        assert resp.status_code == 401

    def test_a_ticket_is_bound_to_its_session(self, webapp_client, non_loopback_client, session_id):
        client, app, _ = webapp_client
        other = client.post("/api/sessions", json={}).json()["session_id"]
        app.state.partial_workers[other] = _FinishedWorker()
        ticket = self._mint(non_loopback_client, session_id)
        assert non_loopback_client.get(f"/api/sessions/{other}/events?ticket={ticket}").status_code == 401
        # The refused attempt spent it.
        assert non_loopback_client.get(
            f"/api/sessions/{session_id}/events?ticket={ticket}"
        ).status_code == 401

    def test_a_ticket_opens_no_other_route(self, non_loopback_client, session_id):
        ticket = self._mint(non_loopback_client, session_id)
        assert non_loopback_client.get(f"/api/config?ticket={ticket}").status_code == 401

    def test_a_ticket_is_bound_to_the_caller_address(self, webapp_client, non_loopback_client, session_id):
        _, app, _ = webapp_client
        ticket = self._mint(non_loopback_client, session_id)

        async def elsewhere(scope, receive, send):
            if scope.get("type") == "http":
                scope["client"] = ("10.0.0.99", 4000)
            await app(scope, receive, send)

        other = TestClient(elsewhere)
        assert other.get(f"/api/sessions/{session_id}/events?ticket={ticket}").status_code == 401

    def test_an_expired_ticket_is_refused(self, webapp_client, non_loopback_client, session_id):
        _, app, _ = webapp_client
        now = [1000.0]
        app.state.stream_tickets._clock = lambda: now[0]
        ticket = self._mint(non_loopback_client, session_id)
        now[0] += 31
        assert non_loopback_client.get(
            f"/api/sessions/{session_id}/events?ticket={ticket}"
        ).status_code == 401


class TestSecurityHeaders:
    @pytest.mark.parametrize("path", ["/healthz", "/api/config"])
    def test_every_reply_carries_the_three_headers(self, webapp_client, path):
        client, _, _ = webapp_client
        resp = client.get(path)
        assert resp.headers["x-frame-options"] == "DENY"
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["referrer-policy"] == "no-referrer"

    def test_a_refusal_carries_them_too(self, webapp_client, non_loopback_client):
        resp = non_loopback_client.get("/api/config")
        assert resp.status_code == 401
        assert resp.headers["x-frame-options"] == "DENY"
