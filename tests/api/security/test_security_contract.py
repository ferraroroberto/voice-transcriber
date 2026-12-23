"""Remote-control security contract: this app's redirect, replay and ticket behaviour.

Contract: docs/ratchets/safety/security-ratchet.md ("Safe remote control"); the checks: fleet_ratchets.security_contract.
"""

# security-contract-exempt: replay: the app exposes no webhook or signed-delivery route; its only inbound writes are authenticated /api calls from the page.

from __future__ import annotations

from fastapi.testclient import TestClient
from fleet_ratchets.security_contract import (
    assert_redirect_to_metadata_refused,
    assert_ticket_single_use,
)


def test_a_redirect_to_the_metadata_address_is_refused() -> None:
    from src.safe_outbound import OutboundRefused, fetch

    # The installer's download goes through this one door, so it is the door under test.
    assert_redirect_to_metadata_refused(lambda url: fetch(url, allow_loopback=True), refused=OutboundRefused)


def test_an_event_stream_ticket_opens_one_connection(webapp_client) -> None:
    client, app, _ = webapp_client
    app.state.webapp_config.auth_token = "contract-token"

    async def remote(scope, receive, send):
        if scope.get("type") == "http":
            scope["client"] = ("10.0.0.42", 12345)
        await app(scope, receive, send)

    class _Finished:
        async def subscribe(self):
            return
            yield  # an async generator that ends at once, so the stream closes after opening

    caller = TestClient(remote)
    session_id = client.post("/api/sessions", json={}).json()["session_id"]
    app.state.partial_workers[session_id] = _Finished()

    def mint() -> str:
        reply = caller.post(
            f"/api/sessions/{session_id}/events-ticket",
            headers={"Authorization": "Bearer contract-token"},
        )
        return reply.json()["ticket"]

    def redeem(ticket: str) -> bool:
        return caller.get(f"/api/sessions/{session_id}/events?ticket={ticket}").status_code == 200

    assert_ticket_single_use(mint, redeem)
