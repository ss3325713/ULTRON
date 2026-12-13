"""Phase 7.3 user-controlled learning memory tests."""

import asyncio
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException, Request
import httpx

from memory.db import MemoryDB
from study.conversations import ConversationStore
from study.learning_memory import LearningMemoryService, create_learning_memory_router
from study.repository import StudyRepository
from study.mentor import StudyMentorService
from core.brain import UltronBrain


class Phase73LearningMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="ultron_p73_memory_")
        self.db = MemoryDB(db_path=os.path.join(self.tmp_dir, "learning_memory.db"))
        self.repo = StudyRepository(db=self.db)
        self.conversations = ConversationStore(self.db)
        self.service = LearningMemoryService(self.db)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def add_source_message(self, surface, content):
        conversation = self.conversations.create(surface)
        turn = self.conversations.begin_turn(conversation["id"], content, f"key-{surface}-{len(content)}")
        return conversation["id"], turn["messages"][0]["id"]

    def test_extracts_explicit_academic_context_and_rejects_sensitive_context(self):
        candidates = LearningMemoryService.extract_candidates(
            "I'm preparing for JEE 2028. I prefer step-by-step examples. I struggle with mole concept."
        )
        self.assertEqual([x["memory_type"] for x in candidates], ["academic_goal", "learning_preference", "knowledge_gap"])
        self.assertEqual(LearningMemoryService.extract_candidates("My password is abc123 and I am preparing for JEE."), [])
        self.assertEqual(LearningMemoryService.extract_candidates("I prefer blue notebooks."), [])

    def test_memory_dedup_conflict_review_controls_and_selective_prompt_context(self):
        conv_id, message_id = self.add_source_message("study", "My goal is JEE 2028.")
        first = self.service.observe_turn(
            text="My goal is JEE 2028.", surface="study", conversation_id=conv_id, message_id=message_id
        )[0]
        again = self.service.observe_turn(
            text="My goal is JEE 2028.", surface="study", conversation_id=conv_id, message_id=message_id
        )[0]
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(len(self.service.list_memories("all")), 1)

        conv2, message2 = self.add_source_message("main", "My goal is NEET 2028.")
        second = self.service.observe_turn(
            text="My goal is NEET 2028.", surface="main", conversation_id=conv2, message_id=message2
        )[0]
        self.assertEqual(first["status"], "active")
        rows = self.service.list_memories("review")
        self.assertEqual({row["id"] for row in rows}, {first["id"], second["id"]})

        revised = self.service.update_memory(first["id"], content="Academic goal: JEE 2028", status="active")
        self.assertTrue(revised["user_edited"])
        self.assertIn("Academic goal: JEE 2028", self.service.prompt_context("Help me plan JEE revision"))
        self.assertTrue(self.service.delete_memory(second["id"]))
        self.assertFalse(self.service.delete_memory(second["id"]))

    def test_authenticated_memory_api_and_owner_is_server_derived(self):
        conv_id, message_id = self.add_source_message("study", "I prefer simple examples.")
        memory = self.service.observe_turn(
            text="I prefer simple examples.", surface="study", conversation_id=conv_id, message_id=message_id
        )[0]

        async def auth(request: Request):
            if request.headers.get("x-test-auth") != "ok":
                raise HTTPException(status_code=401, detail="Authentication required")

        app = FastAPI()
        app.include_router(create_learning_memory_router(require_auth_dep=auth, service=self.service))

        async def exercise():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                self.assertEqual((await client.get("/api/learning-memories")).status_code, 401)
                headers = {"X-Test-Auth": "ok"}
                listed = await client.get("/api/learning-memories?status=all", headers=headers)
                self.assertEqual(listed.status_code, 200)
                self.assertEqual(listed.json()["memories"][0]["id"], memory["id"])
                updated = await client.patch(
                    f"/api/learning-memories/{memory['id']}", headers=headers,
                    json={"content": "I prefer simple step-by-step examples.", "status": "active", "owner_key": "attacker"},
                )
                self.assertEqual(updated.status_code, 200)
                self.assertNotIn("owner_key", updated.json())
                self.assertEqual((await client.delete(f"/api/learning-memories/{memory['id']}", headers=headers)).status_code, 200)

        asyncio.run(exercise())

    def test_same_memory_context_reaches_main_and_study_prompts(self):
        conv_id, message_id = self.add_source_message("study", "I prefer simple examples.")
        self.service.observe_turn(
            text="I prefer simple examples.", surface="study", conversation_id=conv_id, message_id=message_id
        )
        brain = object.__new__(UltronBrain)
        brain.db = SimpleNamespace(get_recent_chat=lambda limit: [])
        brain.learner = SimpleNamespace(get_learner_context_for_prompt=lambda: "student profile")
        brain.learning_memory = self.service
        brain.mode_manager = SimpleNamespace(get_state=lambda: {
            "mode": "chat", "subject": "General", "study_timer": {"active": False},
        })
        main_prompt = UltronBrain._build_conversational_prompt(brain, "Explain the mole concept", conversation_history=[])

        mentor = object.__new__(StudyMentorService)
        mentor.brain = brain
        mentor.repo = SimpleNamespace(list_journal_entries=lambda limit: [])
        mentor_context = {
            "timers": {"countdown": {}, "stopwatch": {}}, "cornell_notes": [], "recommendations": [],
            "subject_id": None, "topic": "Mole concept", "today_merged_minutes": 0,
            "daily_goal_minutes": 120, "streak": {"current_streak_days": 0}, "due_flashcards_count": 0,
        }
        study_prompt = StudyMentorService._build_mentor_prompt(
            mentor, message="Explain the mole concept", mode="explain", ctx=mentor_context,
        )
        self.assertIn("Learning preference: simple examples", main_prompt)
        self.assertIn("Learning preference: simple examples", study_prompt)


if __name__ == "__main__":
    unittest.main()
