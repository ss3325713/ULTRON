"""Phase 7.7 Intelligent Planner & Automation tests."""

import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from memory.db import MemoryDB
from memory.db_backend import ddl_sqlite_to_postgres
from study.planner_ai import IntelligentPlannerService
from study.repository import StudyRepository


def test_schema_and_schedule_diff_apply_undo(tmp_path: Path):
    repo = StudyRepository(MemoryDB(str(tmp_path / "p77.db")))
    with repo._connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "planner_proposals" in tables
    assert "study_reminders" in tables

    pg_sql = ddl_sqlite_to_postgres("CREATE TABLE IF NOT EXISTS planner_proposals (id TEXT PRIMARY KEY, created_at REAL NOT NULL);")
    assert "DOUBLE PRECISION" in pg_sql

    # Existing manual block at 09:00-10:00 and existing pending task
    manual_blk = repo.create_plan_block(plan_date="2026-12-20", title="Morning Class", start_hhmm="09:00", duration_min=60)
    task = repo.create_task(title="Solve Optics Sheet", priority=1, estimated_pomodoros=2)

    svc = IntelligentPlannerService(repo=repo)
    prop = svc.propose_schedule_diff(plan_date="2026-12-20", available_minutes=120, start_hhmm="09:00")
    assert prop["status"] == "proposed"
    assert len(prop["diff"]) >= 1
    # Must not overlap 09:00-10:00 manual block
    assert prop["diff"][0]["start_hhmm"] >= "10:10"

    applied = svc.apply_proposal(prop["id"])
    assert applied["proposal"]["status"] == "applied"
    assert len(repo.list_plan_blocks(plan_date="2026-12-20")) >= 2

    # Undo removes only applied blocks, preserving manual block and task
    undone = svc.undo_proposal(prop["id"])
    assert undone["proposal"]["status"] == "undone"
    remaining_blocks = repo.list_plan_blocks(plan_date="2026-12-20")
    assert len(remaining_blocks) == 1
    assert remaining_blocks[0]["id"] == manual_blk["id"]
    assert len(repo.list_tasks()) == 1
    assert repo.list_tasks()[0]["id"] == task["id"]


def test_reminders_lifecycle_and_repeat(tmp_path: Path):
    repo = StudyRepository(MemoryDB(str(tmp_path / "p77_rem.db")))
    svc = IntelligentPlannerService(repo=repo)

    r_once = svc.create_reminder(title="One-shot", remind_at="2026-12-14 08:00", repeat_rule="none")
    r_daily = svc.create_reminder(title="Daily Review", remind_at="2026-12-14 08:00", repeat_rule="daily")

    due = svc.check_due_reminders(now_epoch=float(r_once["remind_epoch"]) + 60)
    assert len(due) == 2

    all_rems = {r["id"]: r for r in svc.list_reminders()}
    assert all_rems[r_once["id"]]["status"] == "triggered"
    assert all_rems[r_daily["id"]]["status"] == "scheduled"
    assert all_rems[r_daily["id"]]["remind_at"].startswith("2026-12-15")

    paused = svc.update_reminder(r_daily["id"], enabled=False)
    assert paused["enabled"] == 0
    assert svc.delete_reminder(r_once["id"]) is True
    assert svc.delete_reminder(r_daily["id"]) is True


def test_planner_automation_api_auth_and_lifecycle():
    from server import app

    unauth = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    assert unauth.get("/api/study/automation/proposals").status_code == 401
    assert unauth.get("/api/study/automation/reminders").status_code == 401

    client = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    assert client.get("/").status_code == 200

    r_gen = client.post(
        "/api/study/automation/proposals/generate",
        json={"plan_date": "2026-12-25", "available_minutes": 90, "start_hhmm": "10:00"},
    )
    assert r_gen.status_code == 200
    pid = r_gen.json()["proposal"]["id"]

    r_app = client.post(f"/api/study/automation/proposals/{pid}/apply")
    assert r_app.status_code == 200
    r_undo = client.post(f"/api/study/automation/proposals/{pid}/undo")
    assert r_undo.status_code == 200

    r_rem = client.post(
        "/api/study/automation/reminders",
        json={"title": "[TEST] Reminder", "remind_at": "2026-12-25 18:00", "repeat_rule": "none"},
    )
    assert r_rem.status_code == 200
    rid = r_rem.json()["reminder"]["id"]
    assert client.delete(f"/api/study/automation/reminders/{rid}").status_code == 200
