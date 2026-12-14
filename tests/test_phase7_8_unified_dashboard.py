import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.brain import UltronBrain
from memory.db import MemoryDB
from study.conversations import ConversationStore
from study.gamification import GamificationService
from study.knowledge import KnowledgeLibraryService
from study.learning_memory import LearningMemoryService
from study.planner_ai import IntelligentPlannerService
from study.repository import StudyRepository, local_day_key
from study.unified_dashboard import UnifiedDashboardService


class TestPhase78UnifiedDashboard(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_unified.db"
        self.db = MemoryDB(db_path=str(self.db_path))
        self.repo = StudyRepository(self.db)
        self.gamification = GamificationService(self.repo)
        self.learning_memory = LearningMemoryService(self.db)
        self.knowledge = KnowledgeLibraryService(
            repo=self.repo,
            storage_dir=Path(self.tmpdir.name) / "knowledge_files",
        )
        self.planner_ai = IntelligentPlannerService(repo=self.repo)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_unified_summary_and_ai_context(self):
        # Seed Subject, Task, Plan Block, Academic Goal + Node + Evidence, Knowledge Doc, Learning Memory
        subj = self.repo.create_subject("Physics", color_hex="#38bdf8", target_weekly_min=300)
        self.repo.create_task("Solve Kinematics Sheet", subject_id=subj["id"], priority=1)
        self.repo.create_plan_block(
            plan_date=local_day_key(),
            start_hhmm="18:00",
            duration_min=60,
            title="Mechanics Revision",
            subject_id=subj["id"],
        )
        future_exam = (date.today() + timedelta(days=14)).isoformat()
        goal = self.repo.create_academic_goal(
            title="JEE Physics 2027",
            exam_name="JEE Main",
            exam_date=future_exam,
            priority=1,
        )
        node = self.repo.create_academic_node(
            goal_id=goal["id"],
            title="Rotational Motion",
            node_type="chapter",
        )
        self.repo.add_academic_evidence(
            node_id=node["id"],
            evidence_type="quiz_correct",
            confidence_delta=0.2,
        )
        self.knowledge.upload_document(
            filename="notes.md",
            raw_bytes=b"# Rotational Dynamics\nTorque equals moment of inertia times angular acceleration.\n",
            title="Rotational Notes",
            subject_id=subj["id"],
        )
        conv_store = ConversationStore(self.db)
        conv = conv_store.create("main")
        turn = conv_store.begin_turn(conv["id"], "My goal is JEE Main 2027.", "key-unified-1")
        self.learning_memory.observe_turn(
            text="My goal is JEE Main 2027.",
            surface="main",
            conversation_id=conv["id"],
            message_id=turn["messages"][0]["id"],
        )

        svc = UnifiedDashboardService(
            repo=self.repo,
            gamification=self.gamification,
            mode_manager=None,
            learning_memory=self.learning_memory,
            knowledge_library=self.knowledge,
            planner_automation=self.planner_ai,
        )
        summary = svc.get_unified_summary()
        self.assertEqual(summary["today"], local_day_key())
        self.assertEqual(summary["academic"]["total_goals"], 1)
        self.assertEqual(summary["academic"]["active_goals"][0]["days_remaining"], 14)
        self.assertGreater(summary["academic"]["active_goals"][0]["mastery_pct"], 0)
        self.assertEqual(summary["planner"]["today_blocks_count"], 1)
        self.assertEqual(summary["planner"]["pending_tasks_count"], 1)
        self.assertEqual(summary["knowledge"]["document_count"], 1)
        self.assertGreaterEqual(summary["memory"]["active_count"] + summary["memory"]["pending_review_count"], 1)

        ctx_block = svc.format_ai_context_block(max_chars=400)
        self.assertLessEqual(len(ctx_block), 400)
        self.assertIn("JEE Physics 2027", ctx_block)
        self.assertIn("Mechanics Revision", ctx_block)

        brain = UltronBrain(self.db)
        brain.unified_dashboard = svc
        prompt = brain._build_conversational_prompt("What should I study today?")
        self.assertIn("=== UNIFIED ACADEMIC & PLANNER CONTEXT ===", prompt)
        self.assertIn("JEE Physics 2027", prompt)

    def test_unified_dashboard_endpoint(self):
        import server

        unauth = TestClient(server.app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
        self.assertEqual(unauth.get("/api/dashboard/unified").status_code, 401)

        client = TestClient(server.app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
        self.assertEqual(client.get("/").status_code, 200)
        resp = client.get("/api/dashboard/unified")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        for key in ("today", "study", "academic", "planner", "assessments", "knowledge", "memory"):
            self.assertIn(key, data)


if __name__ == "__main__":
    unittest.main()
