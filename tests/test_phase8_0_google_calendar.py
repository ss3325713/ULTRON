"""Tests for Phase 8.0: Google Calendar Smart Assistant & Two-Way Sync."""

import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import config
from memory.db import MemoryDB
from memory.db_backend import ddl_sqlite_to_postgres
from study.calendar_service import GoogleCalendarService
from study.repository import STUDY_SCHEMA_VERSION, StudyRepository


def _make_repo(tmp_path: Path) -> StudyRepository:
    db = MemoryDB(db_path=tmp_path / "cal_test.db", database_url="")
    return StudyRepository(db=db, auto_migrate=True)


def test_schema_v9_and_postgres_ddl(tmp_path: Path):
    repo = _make_repo(tmp_path)
    assert STUDY_SCHEMA_VERSION >= 9
    with repo._connect() as conn:
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver >= 9
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "google_calendar_connections" in tables
        assert "calendar_events" in tables
        assert "calendar_pending_actions" in tables

    pg_sql = ddl_sqlite_to_postgres(
        "CREATE TABLE IF NOT EXISTS calendar_events (id TEXT PRIMARY KEY, all_day INTEGER NOT NULL DEFAULT 0);"
    )
    assert "CREATE TABLE IF NOT EXISTS calendar_events" in pg_sql


def test_oauth_encryption_refresh_and_revoke(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "GOOGLE_CALENDAR_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(config, "GOOGLE_CALENDAR_CLIENT_SECRET", "test-client-secret")

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.url.path == "/token":
            body = request.content.decode("utf-8")
            if "grant_type=authorization_code" in body:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "acc-1",
                        "refresh_token": "ref-1",
                        "expires_in": 3600,
                        "scope": "https://www.googleapis.com/auth/calendar.events",
                    },
                )
            if "grant_type=refresh_token" in body:
                return httpx.Response(200, json={"access_token": "acc-2", "expires_in": 3600})
        if request.url.path == "/calendar/v3/calendars/primary":
            return httpx.Response(200, json={"id": "dev@example.com"})
        if request.url.path == "/revoke":
            return httpx.Response(200, json={})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    repo = _make_repo(tmp_path)
    svc = GoogleCalendarService(
        repo=repo,
        http_client_factory=lambda: httpx.Client(transport=transport),
    )

    url_info = svc.build_oauth_url("http://127.0.0.1:8080")
    assert "accounts.google.com/o/oauth2/v2/auth" in url_info["auth_url"]

    status = svc.exchange_oauth_code(code="auth-code-123", state=url_info["state"], request_base_url="http://127.0.0.1:8080")
    assert status["connected"] is True
    assert status["account_email"] == "dev@example.com"
    # Never expose tokens in status
    assert "acc-1" not in json.dumps(status)
    assert "ref-1" not in json.dumps(status)

    # Stored tokens must be encrypted
    raw = svc._get_raw_connection()
    assert raw["access_token_enc"] != "acc-1"
    assert raw["refresh_token_enc"] != "ref-1"

    # Force expiry -> triggers refresh
    with repo._connect() as conn:
        conn.execute("UPDATE google_calendar_connections SET expires_at = ? WHERE slot = 'primary'", (time.time() - 10,))
    assert svc._get_valid_access_token() == "acc-2"

    # Revoke / disconnect
    disc = svc.disconnect()
    assert disc["connected"] is False
    assert any("/revoke" in u for _, u in calls)


def test_two_way_sync_and_conflict_resolution(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "GOOGLE_CALENDAR_CLIENT_ID", "cid")
    monkeypatch.setattr(config, "GOOGLE_CALENDAR_CLIENT_SECRET", "csec")

    remote_events = [
        {
            "id": "g-ev-1",
            "summary": "Physics Lecture",
            "start": {"dateTime": "2026-12-15T10:00:00+05:30"},
            "end": {"dateTime": "2026-12-15T11:00:00+05:30"},
            "etag": "etag-1",
            "updated": "2026-12-14T10:00:00Z",
            "status": "confirmed",
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return httpx.Response(200, json={"access_token": "acc", "refresh_token": "ref", "expires_in": 3600})
        if request.url.path == "/calendar/v3/calendars/primary":
            return httpx.Response(200, json={"id": "dev@example.com"})
        if request.method == "GET" and request.url.path.endswith("/events"):
            return httpx.Response(200, json={"items": remote_events, "nextSyncToken": "sync-tok-1"})
        if request.method == "POST" and request.url.path.endswith("/events"):
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(201, json={"id": "g-ev-created", "summary": body["summary"], "etag": "etag-c1", "updated": "2026-12-14T12:00:00Z"})
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(handler)
    repo = _make_repo(tmp_path)
    svc = GoogleCalendarService(repo=repo, http_client_factory=lambda: httpx.Client(transport=transport))
    url_info = svc.build_oauth_url("http://127.0.0.1:8080")
    svc.exchange_oauth_code(code="c", state=url_info["state"], request_base_url="http://127.0.0.1:8080")

    # Initial pull
    res1 = svc.sync_two_way()
    assert res1["pulled"] == 1
    events = svc.list_events()
    assert len(events) == 1
    assert events[0]["title"] == "Physics Lecture"

    # Propose & confirm local create -> pushed to Google
    pa = svc.propose_action(
        action_type="create",
        payload={
            "title": "Math Revision",
            "start_iso": "2026-12-15T14:00:00+05:30",
            "end_iso": "2026-12-15T15:00:00+05:30",
        },
    )
    conf = svc.confirm_action(pa["id"])
    assert conf["confirmed"] is True
    assert conf["event"]["google_event_id"] == "g-ev-created"

    # Simulate conflict: local pending_push AND remote etag changed
    with repo._connect() as conn:
        conn.execute("UPDATE calendar_events SET title = 'Local Edited Physics', sync_state = 'pending_push' WHERE google_event_id = 'g-ev-1'")
    remote_events[0]["summary"] = "Remote Edited Physics"
    remote_events[0]["etag"] = "etag-2"
    res2 = svc.sync_two_way()
    assert res2["conflicts"] == 1

    ev_conflict = [e for e in svc.list_events() if e["google_event_id"] == "g-ev-1"][0]
    assert ev_conflict["sync_state"] == "conflict"
    resolved = svc.resolve_conflict(event_id=ev_conflict["id"], resolution="keep_google")
    assert resolved["title"] == "Remote Edited Physics"
    assert resolved["sync_state"] == "synced"


def test_availability_study_block_and_nl_confirmation(tmp_path: Path):
    repo = _make_repo(tmp_path)
    svc = GoogleCalendarService(repo=repo)

    # Add a study plan block on 2026-12-16 09:00-10:00
    blk = repo.create_plan_block(plan_date="2026-12-16", title="Chemistry Block", start_hhmm="09:00", duration_min=60)
    ev = svc.sync_study_block_to_calendar(blk["id"])
    assert ev["study_block_id"] == blk["id"]

    avail = svc.check_availability(target_date="2026-12-16", duration_min=60)
    assert avail["busy_count"] >= 1
    assert any(s["start_hhmm"] == "10:00" for s in avail["free_slots"])

    # Natural language scheduling requires confirmation
    nl_res = svc.handle_natural_language("Schedule a mathematics revision session tomorrow at 5pm")
    assert nl_res is not None
    assert nl_res["action"]["type"] == "calendar_confirm"
    assert nl_res["action"]["pending_action"]["status"] == "pending"


def test_calendar_api_endpoints_auth():
    import server

    client = TestClient(server.app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    r_unauth = client.get("/api/calendar/status")
    assert r_unauth.status_code == 401

    headers = {"Authorization": f"Bearer {config.ULTRON_API_TOKEN}"}
    r_ok = client.get("/api/calendar/status", headers=headers)
    assert r_ok.status_code == 200
    assert "connected" in r_ok.json()
