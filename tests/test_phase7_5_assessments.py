"""Phase 7.5 Assessment & Examination Centre tests."""

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from memory.db import MemoryDB
from memory.db_backend import ddl_sqlite_to_postgres
from study.assessments import AssessmentService
from study.repository import StudyRepository


class _FakeBrainOK:
    def _call_gemini(self, prompt: str) -> str:
        if "Grade the student answer" in prompt:
            return json.dumps({
                "score": 1.8,
                "is_correct": True,
                "confident": True,
                "feedback": "Good explanation of Gauss's Law.",
            })
        return json.dumps([
            {
                "question_type": "mcq",
                "prompt": "SI unit of electric flux?",
                "options": ["N*m^2/C", "N/C", "J/C", "C/m^2"],
                "correct_answer": "N*m^2/C",
                "explanation": "Flux = E * A = (N/C) * m^2.",
                "max_marks": 1.0,
            },
            {
                "question_type": "short_answer",
                "prompt": "State Gauss's Law.",
                "options": [],
                "correct_answer": "Total electric flux equals enclosed charge divided by epsilon_0.",
                "explanation": "Integral E.dA = q_enc / eps0.",
                "max_marks": 2.0,
            },
        ])


def _make_repo(tmp_path: Path) -> StudyRepository:
    db_file = tmp_path / "phase7_5_test.db"
    db = MemoryDB(str(db_file))
    return StudyRepository(db)


def test_schema_and_postgres_ddl_translation(tmp_path: Path):
    repo = _make_repo(tmp_path)
    with repo._connect() as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    assert "assessments" in tables
    assert "assessment_attempts" in tables
    assert "assessment_responses" in tables

    pg_sql = ddl_sqlite_to_postgres(
        "CREATE TABLE IF NOT EXISTS assessments (id TEXT PRIMARY KEY, created_at REAL NOT NULL);"
    )
    assert "DOUBLE PRECISION" in pg_sql


def test_offline_generation_grading_mistakes_and_evidence(tmp_path: Path):
    repo = _make_repo(tmp_path)
    goal = repo.create_academic_goal(title="JEE Physics")
    node = repo.create_academic_node(
        goal_id=goal["id"], node_type="topic", title="Electrostatics"
    )

    # No brain -> deterministic fallback & uncertain open-ended grading
    svc = AssessmentService(repo=repo, brain=None)
    assess = svc.generate_assessment(
        topic="Electrostatics",
        assessment_type="timed_test",
        question_count=3,
        question_format="mixed",
        difficulty="medium",
        time_limit_min=15,
        goal_id=goal["id"],
        node_id=node["id"],
    )
    assert len(assess["questions"]) == 3
    assert assess["time_limit_min"] == 15

    started = svc.start_attempt(assess["id"])
    attempt_id = started["attempt"]["id"]

    # Answer Q1 wrong (MCQ), Q2 right (MCQ), Q3 partial (short_answer -> uncertain)
    qs = assess["questions"]
    answers = {
        qs[0]["id"]: qs[0]["options"][1],
        qs[1]["id"]: qs[1]["correct_answer"],
        qs[2]["id"]: "Core definition of Electrostatics",
    }
    res = svc.submit_attempt(attempt_id, answers)
    assert res["attempt"]["status"] == "submitted"
    assert res["attempt"]["correct_count"] == 1
    assert res["attempt"]["summary"]["uncertain_count"] == 1
    assert res["evidence_emitted"] == 3

    # Verify Phase 7.4 academic evidence was recorded & weak_label remains False
    ev_list = repo.list_academic_evidence(node["id"])
    assert len(ev_list) == 3
    mastery = repo.compute_node_mastery(node["id"])
    assert mastery["total_events"] == 3
    assert mastery["weak_label"] is False

    # Verify mistakes bank & reattempt generation
    mistakes = repo.list_assessment_mistakes()
    assert len(mistakes) == 2  # 1 incorrect + 1 uncertain
    reattempt = svc.create_mistake_reattempt(limit=5)
    assert reattempt["source"] == "mistake_reattempt"
    assert len(reattempt["questions"]) == 2


def test_ai_generation_and_grading_with_mock_brain(tmp_path: Path):
    repo = _make_repo(tmp_path)
    svc = AssessmentService(repo=repo, brain=_FakeBrainOK())
    assess = svc.generate_assessment(topic="Gauss Law", question_count=2)
    assert assess["source"] == "ai_generated"
    assert len(assess["questions"]) == 2

    started = svc.start_attempt(assess["id"])
    qs = assess["questions"]
    res = svc.submit_attempt(
        started["attempt"]["id"],
        {qs[0]["id"]: "N*m^2/C", qs[1]["id"]: "Flux equals enclosed charge over eps0."},
    )
    assert res["attempt"]["total_score"] == 2.8
    assert res["attempt"]["max_score"] == 3.0
    statuses = [r["evaluation_status"] for r in res["responses"]]
    assert statuses == ["graded_exact", "graded_ai"]


def test_assessments_api_auth_and_lifecycle():
    from server import app

    unauth_client = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    r_unauth = unauth_client.get("/api/study/assessments")
    assert r_unauth.status_code == 401

    client = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    assert client.get("/").status_code == 200

    # Create manual assessment
    r_create = client.post(
        "/api/study/assessments",
        json={
            "title": "[TEST] Phase 7.5 Quick Quiz",
            "assessment_type": "quiz",
            "topic": "Kinematics",
            "questions": [
                {
                    "question_type": "mcq",
                    "prompt": "Derivative of velocity with respect to time?",
                    "options": ["Acceleration", "Displacement", "Momentum", "Jerk"],
                    "correct_answer": "Acceleration",
                    "max_marks": 1.0,
                }
            ],
        },
    )
    assert r_create.status_code == 200
    assess = r_create.json()["assessment"]
    aid = assess["id"]

    try:
        r_start = client.post(f"/api/study/assessments/{aid}/attempts")
        assert r_start.status_code == 200
        att_id = r_start.json()["attempt"]["id"]

        qid = assess["questions"][0]["id"]
        r_sub = client.post(
            f"/api/study/assessments/attempts/{att_id}/submit",
            json={"answers": {qid: "Acceleration"}},
        )
        assert r_sub.status_code == 200
        assert r_sub.json()["attempt"]["percentage"] == 100.0

        # Duplicate submit blocked
        r_dup = client.post(
            f"/api/study/assessments/attempts/{att_id}/submit",
            json={"answers": {qid: "Acceleration"}},
        )
        assert r_dup.status_code == 400
    finally:
        r_del = client.delete(f"/api/study/assessments/{aid}")
        assert r_del.status_code == 200
