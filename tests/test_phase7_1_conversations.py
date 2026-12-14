"""Phase 7.1 persistent conversation store and authenticated API tests."""

import asyncio
import os
import shutil
import tempfile
import time
import unittest

from fastapi import FastAPI, HTTPException, Request
import httpx

from memory.db import MemoryDB
from study.conversations import ConversationStore, create_conversation_router
from study.repository import StudyRepository


class Phase71ConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="ultron_p71_")
        self.db = MemoryDB(db_path=os.path.join(self.tmp_dir, "conversations.db"))
        self.repo = StudyRepository(db=self.db)
        self.store = ConversationStore(self.db)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_migration_is_additive_and_idempotent(self):
        before = self.db._get_connection()
        try:
            old_rows = before.execute("SELECT COUNT(*) FROM chat_history").fetchone()[0]
        finally:
            before.close()

        self.assertTrue(self.repo.apply_migrations()["ok"])
        self.assertTrue(self.repo.apply_migrations()["ok"])
        conn = self.db._get_connection()
        try:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()}
            self.assertIn("conversations", tables)
            self.assertIn("conversation_messages", tables)
            self.assertIn("learning_memories", tables)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM chat_history").fetchone()[0], old_rows)
            self.assertGreaterEqual(conn.execute("PRAGMA user_version").fetchone()[0], 4)
        finally:
            conn.close()

    def test_turn_is_durable_idempotent_ordered_and_recoverable(self):
        conv = self.store.create("study")
        started = self.store.begin_turn(conv["id"], "Explain moles", "client-1")
        self.assertFalse(started["duplicate"])
        self.assertEqual([m["role"] for m in started["messages"]], ["user", "assistant"])
        self.assertEqual([m["seq"] for m in started["messages"]], [1, 2])
        self.assertEqual(started["messages"][0]["status"], "saved")
        self.assertEqual(started["messages"][1]["status"], "saved")
        self.assertTrue(self.store.claim_generation(conv["id"], started["messages"][1]["id"]))
        self.assertFalse(self.store.claim_generation(conv["id"], started["messages"][1]["id"]))

        retry = self.store.begin_turn(conv["id"], "Explain moles", "client-1")
        self.assertTrue(retry["duplicate"])
        self.assertEqual([m["id"] for m in retry["messages"]], [m["id"] for m in started["messages"]])

        completed = self.store.update_assistant(
            conv["id"], started["messages"][1]["id"], "A mole is a counting unit.", "completed"
        )
        self.assertEqual(completed["status"], "completed")
        page = self.store.get_messages(conv["id"], limit=1)
        self.assertTrue(page["has_more"])
        self.assertEqual(page["messages"][0]["role"], "assistant")

        # A second store instance simulates a process restart against the same DB.
        recovered = ConversationStore(self.db).get_messages(conv["id"], limit=10)
        self.assertEqual(len(recovered["messages"]), 2)
        self.assertEqual(recovered["messages"][1]["content"], "A mole is a counting unit.")

        second = self.store.begin_turn(conv["id"], "Give me one practice question", "client-2")
        self.assertEqual(
            self.store.context_before(conv["id"], second["messages"][0]["seq"]),
            [{"role": "user", "content": "Explain moles"},
             {"role": "assistant", "content": "A mole is a counting unit."}],
        )
        assistant_id = second["messages"][1]["id"]
        self.assertTrue(self.store.claim_generation(conv["id"], assistant_id))
        conn = self.db._get_connection()
        try:
            conn.execute(
                "UPDATE conversation_messages SET updated_at = ? WHERE id = ?",
                (time.time() - 901, assistant_id),
            )
            conn.commit()
        finally:
            conn.close()
        recovered = self.store.get_messages(conv["id"], limit=10)
        self.assertEqual(recovered["messages"][-1]["status"], "interrupted")
        self.assertTrue(self.store.claim_generation(conv["id"], assistant_id))

    def test_archive_restore_surface_scope_and_soft_delete(self):
        study = self.store.create("study", "Chemistry review")
        main = self.store.create("main", "Daily planning")
        self.store.begin_turn(study["id"], "Explain equilibrium", "study-1")
        self.assertEqual([c["id"] for c in self.store.list("study", False, 10)], [study["id"]])
        self.assertEqual([c["id"] for c in self.store.list(None, True, 10, query="equilibrium")], [study["id"]])
        self.store.update_metadata(study["id"], pinned=True, archived=True)
        with self.assertRaises(ValueError):
            self.store.begin_turn(study["id"], "Next question", "study-2")
        self.store.update_metadata(study["id"], archived=False, title="Equilibrium notes")
        self.assertEqual(self.store.get(study["id"])["title"], "Equilibrium notes")

        self.assertTrue(self.store.soft_delete(study["id"])["restorable"])
        self.assertEqual([c["id"] for c in self.store.list(None, True, 10)], [main["id"]])
        self.store.soft_delete(study["id"], deleted=False)
        self.assertEqual(self.store.get(study["id"])["id"], study["id"])

    def test_routes_are_auth_gated_and_owner_is_server_derived(self):
        async def auth(request: Request):
            if request.headers.get("x-test-auth") != "ok":
                raise HTTPException(status_code=401, detail="Authentication required")
            return True

        notifications = []
        router = create_conversation_router(
            require_auth_dep=auth, store=self.store, notify=notifications.append
        )
        self.assertEqual(len(router.routes), 8)
        for route in router.routes:
            self.assertEqual(len(route.dependencies), 1)
        app = FastAPI()
        app.include_router(router)

        async def exercise_api():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                self.assertEqual((await client.get("/api/conversations")).status_code, 401)
                headers = {"X-Test-Auth": "ok"}
                created = await client.post("/api/conversations", headers=headers,
                                            json={"surface": "main", "title": "Math"})
                self.assertEqual(created.status_code, 200)
                conversation_id = created.json()["id"]
                self.assertEqual(notifications[-1]["type"], "conversation_changed")
                self.assertEqual(notifications[-1]["surface"], "main")
                posted = await client.post(
                    f"/api/conversations/{conversation_id}/turns", headers=headers,
                    json={"content": "What is a mole?", "idempotency_key": "turn-1", "owner_id": "attacker"},
                )
                self.assertEqual(posted.status_code, 200)
                self.assertNotIn("owner_key", posted.json()["messages"][0])
                self.assertEqual(notifications[-1]["conversation_id"], conversation_id)

        asyncio.run(exercise_api())


if __name__ == "__main__":
    unittest.main()
