"""``GET /api/schema``, the wiring behind Settings > Data structure.

The reader is the vendored ``src/schema_routes.py``; these tests pin which
files this app declares, that a reply holds no row and no path, that nothing
is written beside a database, and the auth gate.
"""

from __future__ import annotations

# Standard library imports
from pathlib import Path

# Third-party imports
from fastapi.testclient import TestClient

from src.history.activity_log import record_event

_ROW_VALUE = "invented-row-value-that-must-never-be-sent"


def _write_both(client: TestClient) -> None:
    """One row in each database, through the code that writes it for real."""
    record_event("transcribed", session_id=_ROW_VALUE, source="webapp", error=_ROW_VALUE)
    resp = client.post("/api/usage/events", json={
        "session_id": "3f0e8c2a-7a52-4b6e-9d57-1c2f6f0a9b11",
        "device_class": "phone",
        "os_class": "ios",
        "events": [{"kind": "tap", "id": "text.copy"}],
    })
    assert resp.json()["accepted"] == 1


def _files(folder: Path) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir())


def test_lists_both_databases_with_structure_only(webapp_client, tmp_path):
    client, _, _ = webapp_client
    _write_both(client)

    resp = client.get("/api/schema")

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    databases = resp.json()["databases"]
    assert [(d["id"], d["label"], d["state"]) for d in databases] == [
        ("activity", "Activity log", "ok"),
        ("usage", "Usage log", "ok"),
    ]
    assert [t["name"] for t in databases[0]["tables"]] == ["events"]
    assert databases[1]["tables"]
    assert _ROW_VALUE not in resp.text
    assert tmp_path.name not in resp.text


def test_reading_writes_nothing_beside_a_database(webapp_client, tmp_path):
    client, _, _ = webapp_client
    _write_both(client)
    before = _files(tmp_path)

    assert client.get("/api/schema").status_code == 200

    assert _files(tmp_path) == before


def test_a_database_not_yet_written_reads_unknown_and_is_not_created(webapp_client, tmp_path):
    client, _, _ = webapp_client

    databases = client.get("/api/schema").json()["databases"]

    assert [(d["state"], d["reason"]) for d in databases] == [("unknown", "missing")] * 2
    assert not (tmp_path / "activity.sqlite3").exists()
    assert not (tmp_path / "usage.sqlite3").exists()


def test_non_loopback_needs_the_token(webapp_client):
    _, app, _ = webapp_client
    app.state.webapp_config.auth_token = "secret-token"
    remote = TestClient(app, client=("203.0.113.9", 50000))

    assert remote.get("/api/schema").status_code == 401
    ok = remote.get("/api/schema", headers={"Authorization": "Bearer secret-token"})
    assert ok.status_code == 200
