"""Phase 4 Study Management API + Legacy Preservation + Chrome CDP E2E Suite.

Tests cleanly in isolated temporary SQLite databases & temp background folders
(never modifies data/ultron_memory.db or data/study_backgrounds/):
  1. Pre-existing study_topics / flashcards / cornell_notes / study_sessions preservation
  2. Complete CRUD & relationship tests for Subjects, Topics, Tasks, Planner, Sessions,
     Revision Journal, Cornell Notes (with search), and Flashcards (FSRS v6 + SM-2 fallback)
  3. Authentication guard (401/403) on new/extended Phase 4 endpoints
  4. Real Headless Chrome CDP UI workflows across Desktop (1280x900) and Mobile (390x844),
     including destructive confirmation modal, page reload persistence, and Focus linking
  5. HP EliteBook latency measurement for /api/study/dashboard
"""

import asyncio
import base64
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request

from fastapi.testclient import TestClient
import uvicorn
import websockets

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def detect_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return ""


def seed_legacy_records(db, study_repo):
    """Seeds pre-existing study records simulating existing user data before Phase 4."""
    db.upsert_study_topic("Classical Mechanics", subject="Physics", add_minutes=45.0, status="in_progress")
    cid = db.add_flashcard("Classical Mechanics", "State Newton's Second Law.", "Force equals mass times acceleration (F = dp/dt).")
    db.update_flashcard_sm2(cid, 2.6, 1, 2, 4)
    # Keep legacy flashcard immediately due for review test
    with study_repo._connect() as conn:
        conn.execute("UPDATE flashcards SET next_review_at = ? WHERE id = ?", (time.time() - 120.0, cid))
    db.add_cornell_note("Legacy Optics Notes", "Snell Law?", "n1 sin(i) = n2 sin(r)", "Refraction obeys Snell's ratio.")
    db.add_study_session("Physics", 25, 25.0, 95.0, 0, notes="Pre-existing session")
    return cid


class Phase4BackendAndPreservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="ultron_p4_api_")
        self.db_path = os.path.join(self.tmp_dir, "p4_api.db")
        self.bg_dir = Path(self.tmp_dir) / "bgs"
        self.bg_dir.mkdir(parents=True, exist_ok=True)

        import server
        from memory.db import MemoryDB

        self.server = server
        self.orig_db = server.db
        self.orig_repo_db = server.study_repo.db
        self.orig_engine_db = server.brain.study_engine.db
        self.orig_gam_db = server.study_gamification.repo.db
        self.orig_bg_dir = server.study_bg_manager.storage_dir

        self.temp_db = MemoryDB(db_path=self.db_path)
        server.db = self.temp_db
        server.study_repo.db = self.temp_db
        server.study_repo.apply_migrations()
        server.brain.study_engine.db = self.temp_db
        server.study_gamification.repo.db = self.temp_db
        server.study_bg_manager.storage_dir = self.bg_dir
        mm = server.brain.mode_manager
        with mm.lock:
            mm._countdown = mm._default_countdown_slot()
            mm._stopwatch = mm._default_stopwatch_slot()

        self.legacy_fc_id = seed_legacy_records(self.temp_db, server.study_repo)

    def tearDown(self):
        mm = self.server.brain.mode_manager
        with mm.lock:
            mm._countdown = mm._default_countdown_slot()
            mm._stopwatch = mm._default_stopwatch_slot()
        self.server.db = self.orig_db
        self.server.study_repo.db = self.orig_repo_db
        self.server.brain.study_engine.db = self.orig_engine_db
        self.server.study_gamification.repo.db = self.orig_gam_db
        self.server.study_bg_manager.storage_dir = self.orig_bg_dir
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_full_phase4_crud_preservation_auth_and_sm2_fallback(self):
        # Verify unauthenticated LAN access rejected on new/updated Phase 4 routes
        with patch.object(self.server, "ALLOW_LAN_ACCESS", True), patch.object(
            self.server, "_get_allowed_hostnames", return_value={"192.168.31.8", "localhost", "127.0.0.1"}
        ):
            with TestClient(self.server.app, base_url="https://192.168.31.8:8443", client=("192.168.31.42", 52000)) as anon:
                for method, path in [
                    ("DELETE", "/api/study/subjects/1"),
                    ("DELETE", "/api/study/topics?topic=x"),
                    ("GET", "/api/study/sessions"),
                    ("POST", "/api/study/sessions"),
                    ("PATCH", "/api/study/notes/1"),
                    ("DELETE", "/api/study/notes/1"),
                    ("PATCH", "/api/study/flashcards/1"),
                    ("DELETE", "/api/study/flashcards/1"),
                ]:
                    r = anon.request(method, path)
                    self.assertEqual(r.status_code, 401, f"Expected 401 for unauthed {method} {path}, got {r.status_code}")

        with TestClient(self.server.app, base_url="https://127.0.0.1:8443", client=("127.0.0.1", 52001)) as c:
            self.assertEqual(c.get("/study").status_code, 200)
            # 1. Verify legacy records preserved & dashboard latency fast
            t0 = time.perf_counter()
            dash = c.get("/api/study/dashboard")
            dash_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(dash.status_code, 200)
            payload = dash.json()
            topic_names = [t["topic"] for t in payload["topics"]]
            self.assertIn("Classical Mechanics", topic_names)
            self.assertGreaterEqual(len(payload["recent_sessions"]), 1)

            # 2. Subjects & Topics CRUD
            sr = c.post("/api/study/subjects", json={"name": "Electrodynamics", "color_hex": "#c88a36", "target_weekly_min": 420})
            self.assertEqual(sr.status_code, 200)
            sid = sr.json()["subject"]["id"]
            self.assertEqual(c.patch(f"/api/study/subjects/{sid}", json={"target_weekly_min": 480}).json()["subject"]["target_weekly_min"], 480)

            tr = c.post("/api/study/topics", json={
                "topic": "Maxwell Equations",
                "subject_id": sid,
                "priority": 1,
                "target_minutes": 180,
                "status": "revision_needed",
                "notes": "Gauss + Ampere laws",
            })
            self.assertEqual(tr.status_code, 200)
            mx = [t for t in tr.json()["topics"] if t["topic"] == "Maxwell Equations"][0]
            self.assertEqual(mx["subject_id"], sid)
            self.assertEqual(mx["priority"], 1)
            self.assertEqual(mx["target_minutes"], 180)
            self.assertEqual(mx["status"], "revision_needed")

            # 3. Tasks & Overdue Date Handling + Planner Range Query
            yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
            today = datetime.now().strftime("%Y-%m-%d")
            next_week = (datetime.now() + timedelta(days=6)).strftime("%Y-%m-%d")

            tsk = c.post("/api/study/tasks", json={
                "title": "Derive Poynting Vector",
                "subject_id": sid,
                "topic_text": "Maxwell Equations",
                "status": "backlog",
                "priority": 1,
                "estimated_pomodoros": 2,
                "due_date": yesterday,
                "scheduled_date": today,
            }).json()["task"]
            self.assertEqual(c.patch(f"/api/study/tasks/{tsk['id']}", json={"status": "in_progress"}).json()["task"]["status"], "in_progress")

            blk = c.post("/api/study/planner", json={
                "plan_date": today,
                "title": "Maxwell Problem Set",
                "start_hhmm": "18:00",
                "duration_min": 50,
                "subject_id": sid,
                "task_id": tsk["id"],
            }).json()["block"]
            wk_blks = c.get(f"/api/study/planner?start_date={today}&end_date={next_week}").json()["blocks"]
            self.assertTrue(any(b["id"] == blk["id"] for b in wk_blks))

            # 4. Manual Study Session -> Journal -> Structured Cornell Note CRUD + Search
            sess_res = c.post("/api/study/sessions", json={
                "subject": "Electrodynamics",
                "subject_id": sid,
                "topic_text": "Maxwell Equations",
                "actual_minutes": 40,
                "notes": "Completed Griffiths Ch.7",
            }).json()
            sess_id = sess_res["session"]["id"]

            note_res = c.post("/api/study/notes", json={
                "topic": "Displacement Current",
                "cues": "Why add dD/dt?",
                "notes": "Ensures continuity equation div J + drho/dt = 0",
                "summary": "Ampere-Maxwell resolves capacitor paradox.",
                "subject_id": sid,
                "session_id": sess_id,
            }).json()
            nid = note_res["note_id"]
            self.assertEqual(c.get("/api/study/notes?q=capacitor").json()["notes"][0]["id"], nid)
            self.assertEqual(c.get("/api/study/notes?q=Legacy").json()["notes"][0]["topic"], "Legacy Optics Notes")
            self.assertEqual(c.patch(f"/api/study/notes/{nid}", json={"summary": "Updated summary"}).json()["note"]["summary"], "Updated summary")

            j_res = c.post("/api/study/journal", json={
                "summary": "Derived continuity & wave equations.",
                "subject_id": sid,
                "topic_text": "Maxwell Equations",
                "session_id": sess_id,
                "cornell_note_id": nid,
                "key_takeaways": "Displacement current preserves charge conservation.",
                "mistakes_or_gaps": "Re-check boundary conditions in conductors.",
                "confidence": 4,
            }).json()["entry"]
            self.assertEqual(j_res["cornell_note_id"], nid)

            # 5. Flashcards CRUD + FSRS v6 Review + Automatic SM-2 Fallback + Preserved Legacy Card
            cards_init = c.get("/api/study/flashcards").json()["cards"]
            legacy_card = [x for x in cards_init if x["id"] == self.legacy_fc_id][0]
            self.assertEqual(legacy_card["repetitions"], 2)  # Preserved pre-existing history!

            # Review legacy card normally via FSRS v6
            rev_fsrs = c.post(f"/api/study/flashcards/{self.legacy_fc_id}/review", json={"quality": 4})
            self.assertEqual(rev_fsrs.status_code, 200)
            self.assertEqual(rev_fsrs.json()["scheduler"], "fsrs")
            self.assertEqual(rev_fsrs.json()["card"]["repetitions"], 3)

            # Create + Edit new card + Test SM-2 Fallback when FSRS throws
            new_fc = c.post("/api/study/flashcards", json={
                "topic": "Maxwell Equations",
                "question": "curl E equals?",
                "answer": "-dB/dt",
            }).json()["card"]
            edited_fc = c.patch(f"/api/study/flashcards/{new_fc['id']}", json={"answer": "-dB/dt (Faraday Law)"}).json()["card"]
            self.assertEqual(edited_fc["answer"], "-dB/dt (Faraday Law)")

            with patch.object(self.server.brain.study_engine.fsrs_scheduler, "review_card", side_effect=RuntimeError("FSRS simulated fault")):
                rev_sm2 = c.post(f"/api/study/flashcards/{new_fc['id']}/review", json={"quality": 3})
                self.assertEqual(rev_sm2.status_code, 200)
                self.assertEqual(rev_sm2.json()["scheduler"], "sm2")
                self.assertEqual(rev_sm2.json()["card"]["repetitions"], 1)

            # 6. Clean Deletions
            self.assertEqual(c.delete(f"/api/study/flashcards/{new_fc['id']}").status_code, 200)
            self.assertEqual(c.delete(f"/api/study/notes/{nid}").status_code, 200)
            self.assertEqual(c.delete(f"/api/study/journal/{j_res['id']}").status_code, 200)
            self.assertEqual(c.delete(f"/api/study/planner/{blk['id']}").status_code, 200)
            self.assertEqual(c.delete(f"/api/study/tasks/{tsk['id']}").status_code, 200)
            self.assertEqual(c.delete("/api/study/topics?topic=Maxwell%20Equations").status_code, 200)
            self.assertEqual(c.delete(f"/api/study/subjects/{sid}").status_code, 200)
            t1 = time.perf_counter()
            dash_warm = c.get("/api/study/dashboard")
            warm_ms = (time.perf_counter() - t1) * 1000.0
            self.assertEqual(dash_warm.status_code, 200)
            print(f"[Phase 4 API Bench] cold_dashboard_ms={dash_ms:.1f}ms warm_dashboard_ms={warm_ms:.1f}ms")

    def test_phase4_fk_null_clearing_validation_and_timer_context_cleanup(self):
        with TestClient(self.server.app, base_url="https://127.0.0.1:8443", client=("127.0.0.1", 52002)) as c:
            self.assertEqual(c.get("/study").status_code, 200)
            today = datetime.now().strftime("%Y-%m-%d")

            # Seed linked entities
            s1 = c.post("/api/study/subjects", json={"name": "Thermodynamics", "color_hex": "#c88a36"})
            self.assertEqual(s1.status_code, 200)
            sid = s1.json()["subject"]["id"]

            s2 = c.post("/api/study/subjects", json={"name": "Statistical Mechanics"})
            self.assertEqual(s2.status_code, 200)
            sid2 = s2.json()["subject"]["id"]

            t_resp = c.post("/api/study/topics", json={"topic": "Entropy", "subject_id": sid, "priority": 1})
            self.assertEqual(t_resp.status_code, 200)
            entropy = [t for t in t_resp.json()["topics"] if t["topic"] == "Entropy"][0]
            self.assertEqual(entropy["subject_id"], sid)

            tsk = c.post("/api/study/tasks", json={"title": "Derive Carnot Efficiency", "subject_id": sid, "topic_text": "Entropy"})
            self.assertEqual(tsk.status_code, 200)
            tid = tsk.json()["task"]["id"]

            blk = c.post("/api/study/planner", json={"plan_date": today, "title": "Thermo Block", "subject_id": sid, "task_id": tid})
            self.assertEqual(blk.status_code, 200)
            bid = blk.json()["block"]["id"]

            sess = c.post("/api/study/sessions", json={"subject": "Thermodynamics", "subject_id": sid, "actual_minutes": 25})
            self.assertEqual(sess.status_code, 200)
            sess_id = sess.json()["session"]["id"]

            note = c.post("/api/study/notes", json={
                "topic": "Gibbs Free Energy",
                "cues": "dG = VdP - SdT",
                "notes": "Spontaneous at constant T, P when dG < 0.",
                "summary": "G = H - TS",
                "subject_id": sid,
                "session_id": sess_id,
            })
            self.assertEqual(note.status_code, 200)
            nid = note.json()["note_id"]

            jnl = c.post("/api/study/journal", json={"summary": "Reviewed Second Law.", "subject_id": sid, "topic_text": "Entropy"})
            self.assertEqual(jnl.status_code, 200)
            jid = jnl.json()["entry"]["id"]

            # 1. Explicit null clearing of nullable FKs via PATCH & POST /topics
            r_task_clr = c.patch(f"/api/study/tasks/{tid}", json={"subject_id": None})
            self.assertEqual(r_task_clr.status_code, 200)
            self.assertIsNone(r_task_clr.json()["task"]["subject_id"])

            r_topic_clr = c.post("/api/study/topics", json={"topic": "Entropy", "subject_id": None})
            self.assertEqual(r_topic_clr.status_code, 200)
            entropy_after = [t for t in r_topic_clr.json()["topics"] if t["topic"] == "Entropy"][0]
            self.assertIsNone(entropy_after["subject_id"])

            r_blk_clr = c.patch(f"/api/study/planner/{bid}", json={"task_id": None})
            self.assertEqual(r_blk_clr.status_code, 200)
            self.assertIsNone(r_blk_clr.json()["block"]["task_id"])

            r_jnl_link = c.patch(f"/api/study/journal/{jid}", json={"session_id": sess_id, "cornell_note_id": nid})
            self.assertEqual(r_jnl_link.status_code, 200)
            self.assertEqual(r_jnl_link.json()["entry"]["session_id"], sess_id)
            self.assertEqual(r_jnl_link.json()["entry"]["cornell_note_id"], nid)

            r_jnl_clr = c.patch(f"/api/study/journal/{jid}", json={"subject_id": None, "session_id": None, "cornell_note_id": None})
            self.assertEqual(r_jnl_clr.status_code, 200)
            self.assertIsNone(r_jnl_clr.json()["entry"]["subject_id"])
            self.assertIsNone(r_jnl_clr.json()["entry"]["session_id"])
            self.assertIsNone(r_jnl_clr.json()["entry"]["cornell_note_id"])

            # 2. Invalid subject_id / duplicate subject / null required fields return 400 (NOT 500)
            for method, url, body in [
                ("POST", "/api/study/tasks", {"title": "Bad Subj Task", "subject_id": 999999}),
                ("PATCH", f"/api/study/tasks/{tid}", {"subject_id": 999999}),
                ("POST", "/api/study/topics", {"topic": "Bad Subj Topic", "subject_id": 999999}),
                ("POST", "/api/study/planner", {"plan_date": today, "title": "Bad Block", "subject_id": 999999}),
                ("PATCH", f"/api/study/planner/{bid}", {"subject_id": 999999}),
                ("POST", "/api/study/journal", {"summary": "Bad Journal", "subject_id": 999999}),
                ("PATCH", f"/api/study/journal/{jid}", {"subject_id": 999999}),
                ("POST", "/api/study/notes", {"topic": "T", "cues": "C", "notes": "N", "summary": "S", "subject_id": 999999}),
                ("PATCH", f"/api/study/notes/{nid}", {"subject_id": 999999}),
                ("POST", "/api/study/sessions", {"subject": "Thermodynamics", "actual_minutes": 10, "subject_id": 999999}),
                ("POST", "/api/study/subjects", {"name": "Thermodynamics"}),
                ("PATCH", f"/api/study/subjects/{sid2}", {"name": "Thermodynamics"}),
                ("PATCH", f"/api/study/notes/{nid}", {"topic": None}),
                ("PATCH", f"/api/study/subjects/{sid}", {"name": None}),
                ("PATCH", f"/api/study/tasks/{tid}", {"title": None}),
                ("PATCH", f"/api/study/planner/{bid}", {"title": None}),
                ("PATCH", f"/api/study/journal/{jid}", {"summary": None}),
                ("POST", "/api/study/topics", {"topic": "   "}),
            ]:
                resp = c.request(method, url, json=body)
                self.assertEqual(resp.status_code, 400, f"Expected 400 for {method} {url} with {body}, got {resp.status_code}: {resp.text}")

            # Start valid countdown timer linked to sid & tid, then attempt corrupting updates
            cd_ok = c.post("/api/study/timers/countdown/start", json={
                "preset_key": "pomodoro_25_5",
                "subject": "Thermodynamics",
                "subject_id": sid,
                "topic_text": "Carnot Cycle",
                "task_id": tid,
            })
            self.assertEqual(cd_ok.status_code, 200)

            bad_cd_start = c.post("/api/study/timers/countdown/start", json={
                "preset_key": "pomodoro_25_5",
                "subject": "Corrupt Subject",
                "subject_id": 999999,
                "topic_text": "Corrupt Topic",
                "task_id": tid,
            })
            self.assertEqual(bad_cd_start.status_code, 400)

            bad_cd_ctrl = c.post("/api/study/timers/countdown/control", json={
                "action": "update_context",
                "subject": "Corrupt Control",
                "subject_id": 999999,
                "topic_text": "Corrupt Topic 2",
            })
            self.assertEqual(bad_cd_ctrl.status_code, 400)

            # Confirm RAM timers in mode_manager & GET /api/study/timers remain uncorrupted
            api_timers = c.get("/api/study/timers").json()
            ram_timers = self.server.brain.mode_manager.get_study_timers_state()
            for snap in (api_timers, ram_timers):
                self.assertEqual(snap["countdown"]["status"], "running")
                self.assertEqual(snap["countdown"]["subject"], "Thermodynamics")
                self.assertEqual(snap["countdown"]["subject_id"], sid)
                self.assertEqual(snap["countdown"]["topic_text"], "Carnot Cycle")
                self.assertEqual(snap["countdown"]["task_id"], tid)

            # 3. Deleting task/subject linked on active/paused Focus Room timers clears task_id/subject_id cleanly
            self.assertEqual(c.post("/api/study/timers/countdown/control", json={"action": "pause"}).status_code, 200)
            self.assertEqual(c.post("/api/study/timers/stopwatch/start", json={
                "subject": "Thermodynamics",
                "subject_id": sid,
                "topic_text": "Carnot Lab",
                "task_id": tid,
            }).status_code, 200)

            self.assertEqual(c.delete(f"/api/study/tasks/{tid}").status_code, 200)
            after_task_del = c.get("/api/study/timers").json()
            self.assertIsNone(after_task_del["countdown"]["task_id"])
            self.assertIsNone(after_task_del["stopwatch"]["task_id"])
            self.assertEqual(after_task_del["countdown"]["subject_id"], sid)
            self.assertEqual(after_task_del["stopwatch"]["subject_id"], sid)

            self.assertEqual(c.delete(f"/api/study/subjects/{sid}").status_code, 200)
            after_subj_del = c.get("/api/study/timers").json()
            self.assertIsNone(after_subj_del["countdown"]["subject_id"])
            self.assertIsNone(after_subj_del["stopwatch"]["subject_id"])
            self.assertEqual(after_subj_del["countdown"]["status"], "paused")
            self.assertEqual(after_subj_del["stopwatch"]["status"], "running")

            # Clean reset
            self.assertEqual(c.post("/api/study/timers/countdown/control", json={"action": "reset"}).status_code, 200)
            self.assertEqual(c.post("/api/study/timers/stopwatch/control", json={"action": "reset"}).status_code, 200)


class CDPClient:
    def __init__(self, ws_url: str):
        self.ws_url = ws_url
        self.ws = None
        self._id = 0
        self._pending = {}
        self.console_errors = []
        self.exceptions = []
        self.http_errors = []
        self._recv_task = None

    async def connect(self):
        self.ws = await websockets.connect(self.ws_url, max_size=16 * 1024 * 1024)
        self._recv_task = asyncio.create_task(self._reader())

    async def close(self):
        if self._recv_task:
            self._recv_task.cancel()
            try:
                await self._recv_task
            except BaseException:
                pass
        if self.ws:
            await self.ws.close()

    async def _reader(self):
        async for raw in self.ws:
            msg = json.loads(raw)
            if "id" in msg:
                fut = self._pending.pop(msg["id"], None)
                if fut and not fut.done():
                    fut.set_result(msg)
            else:
                method = msg.get("method", "")
                params = msg.get("params", {})
                if method == "Runtime.exceptionThrown":
                    self.exceptions.append(params.get("exceptionDetails", {}).get("text", str(params)))
                elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
                    args_txt = " ".join(str(a.get("value", a.get("description", ""))) for a in params.get("args", []))
                    self.console_errors.append(args_txt)
                elif method == "Network.responseReceived":
                    resp = params.get("response", {})
                    url_str = str(resp.get("url", ""))
                    if int(resp.get("status", 200)) >= 400 and not url_str.endswith("/favicon.ico"):
                        self.http_errors.append(f"{resp.get('status')} {url_str}")

    async def call(self, method: str, params=None):
        self._id += 1
        cid = self._id
        fut = asyncio.get_running_loop().create_future()
        self._pending[cid] = fut
        await self.ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
        res = await asyncio.wait_for(fut, timeout=15)
        if "error" in res:
            raise RuntimeError(f"CDP {method} failed: {res['error']}")
        return res.get("result", {})

    async def eval(self, expr: str):
        res = await self.call("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True})
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    async def screenshot(self, path: str):
        res = await self.call("Page.captureScreenshot", {"format": "png"})
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(base64.b64decode(res["data"]))


async def run_phase4_browser_e2e(screenshots_dir: str):
    tmp_dir = tempfile.mkdtemp(prefix="ultron_p4_cdp_")
    chrome_profile = os.path.join(tmp_dir, "chrome-profile")
    bg_dir = os.path.join(tmp_dir, "bgs")
    db_path = os.path.join(tmp_dir, "p4_cdp.db")
    os.makedirs(chrome_profile, exist_ok=True)
    os.makedirs(bg_dir, exist_ok=True)

    import server
    from memory.db import MemoryDB

    orig_db = server.db
    orig_repo_db = server.study_repo.db
    orig_eng_db = server.brain.study_engine.db
    orig_gam_db = server.study_gamification.repo.db
    orig_bg_dir = server.study_bg_manager.storage_dir

    temp_db = MemoryDB(db_path=db_path)
    server.db = temp_db
    server.study_repo.db = temp_db
    server.study_repo.apply_migrations()
    server.brain.study_engine.db = temp_db
    server.study_gamification.repo.db = temp_db
    server.study_bg_manager.storage_dir = Path(bg_dir).resolve()
    seed_legacy_records(temp_db, server.study_repo)

    mm = server.brain.mode_manager
    with mm.lock:
        mm._countdown = mm._default_countdown_slot()
        mm._stopwatch = mm._default_stopwatch_slot()

    lan_ip = detect_lan_ip()
    srv_port = find_free_port()
    cdp_port = find_free_port()
    allowed_hosts = {"127.0.0.1", "localhost"}
    if lan_ip:
        allowed_hosts.add(lan_ip)

    p_lan = patch.object(server, "ALLOW_LAN_ACCESS", True)
    p_hosts = patch.object(server, "_get_allowed_hostnames", return_value=allowed_hosts)
    p_lan.start()
    p_hosts.start()

    from config import SSL_CERT_PATH, SSL_KEY_PATH
    cfg = uvicorn.Config(
        server.app,
        host="0.0.0.0" if lan_ip else "127.0.0.1",
        port=srv_port,
        ssl_keyfile=str(SSL_KEY_PATH),
        ssl_certfile=str(SSL_CERT_PATH),
        log_level="warning",
    )
    uv_server = uvicorn.Server(cfg)
    srv_thread = threading.Thread(target=uv_server.run, daemon=True)
    srv_thread.start()

    ctx = ssl._create_unverified_context()
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"https://127.0.0.1:{srv_port}/study", context=ctx, timeout=1) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(0.15)

    chrome_proc = None
    cdp = None
    try:
        chrome_proc = subprocess.Popen(
            [
                "google-chrome", "--headless=new", f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={chrome_profile}", "--ignore-certificate-errors",
                "--window-size=1280,900", "--no-sandbox", "about:blank",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        ws_url = None
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1) as r:
                    pages = json.loads(r.read().decode())
                    if pages:
                        ws_url = pages[0]["webSocketDebuggerUrl"]
                        break
            except Exception:
                time.sleep(0.15)
        assert ws_url, "Chrome CDP failed to start"

        cdp = CDPClient(ws_url)
        await cdp.connect()
        await cdp.call("Page.enable")
        await cdp.call("Runtime.enable")
        await cdp.call("Network.enable")
        target_host = lan_ip or "127.0.0.1"
        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 900, "deviceScaleFactor": 1, "mobile": False})

        await cdp.call("Page.navigate", {"url": f"https://{target_host}:{srv_port}/study"})
        for _ in range(40):
            if await cdp.eval("document.getElementById('study-ws-label')?.textContent === 'Online' && document.body.innerText.includes('Classical Mechanics')"):
                break
            await asyncio.sleep(0.15)
        assert await cdp.eval("document.body.innerText.includes('Classical Mechanics')"), "Pre-existing topic missing!"

        # -------------------------------------------------------
        # 4A. Subjects & Topics + Focus Room Linking
        # -------------------------------------------------------
        await cdp.eval("""(() => {
            document.getElementById('subj-name-input').value = 'Quantum Mechanics';
            document.getElementById('subj-weekly-input').value = '360';
            document.getElementById('subject-form').requestSubmit();
        })()""")
        for _ in range(25):
            if await cdp.eval("document.getElementById('subjects-list').innerText.includes('Quantum Mechanics')"):
                break
            await asyncio.sleep(0.1)

        await cdp.eval("""(() => {
            const sel = document.getElementById('topic-subject-select');
            const opt = Array.from(sel.options).find(o => o.text.includes('Quantum Mechanics'));
            if (opt) sel.value = opt.value;
            document.getElementById('topic-name-input').value = 'Wavefunction Collapse';
            document.getElementById('topic-priority-select').value = '1';
            document.getElementById('topic-target-input').value = '90';
            document.getElementById('topic-form').requestSubmit();
        })()""")
        for _ in range(25):
            if await cdp.eval("document.getElementById('topics-list').innerText.includes('Wavefunction Collapse')"):
                break
            await asyncio.sleep(0.1)
        await cdp.eval("document.getElementById('study-desk-section').scrollIntoView({block:'start'})")
        await asyncio.sleep(0.15)
        await cdp.screenshot(os.path.join(screenshots_dir, "study-p4-01-subjects-topics.png"))

        # Click Focus on topic -> updates Focus Room context pill & subject input!
        await cdp.eval("document.querySelector('#topics-list [data-action=\"focus-topic\"]').click()")
        for _ in range(25):
            if await cdp.eval("!document.getElementById('active-context-pill').classList.contains('hidden')"):
                break
            await asyncio.sleep(0.1)
        ctx_txt = await cdp.eval("document.getElementById('active-context-pill').textContent")
        assert "Wavefunction Collapse" in ctx_txt, f"Focus context pill failed: {ctx_txt!r}"

        # -------------------------------------------------------
        # 4B. Tasks & Overdue Backlog + Confirm Modal Guard + Per-Tab Focus Independence
        # -------------------------------------------------------
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        today = datetime.now().strftime("%Y-%m-%d")
        await cdp.eval("window.__ultronStudy.switchDeskTab('tasks')")
        await cdp.eval(f"""(() => {{
            const sel = document.getElementById('task-subject-select');
            const opt = Array.from(sel.options).find(o => o.text.includes('Quantum Mechanics'));
            if (opt) sel.value = opt.value;
            document.getElementById('task-title-input').value = 'Derive Infinite Well Eigenstates';
            document.getElementById('task-topic-input').value = 'Wavefunction Collapse';
            document.getElementById('task-priority-select').value = '1';
            document.getElementById('task-due-input').value = '{yesterday}';
            document.getElementById('task-sched-input').value = '{today}';
            document.getElementById('task-form').requestSubmit();
        }})()""")
        for _ in range(25):
            if await cdp.eval("document.getElementById('tasks-list').innerText.includes('Derive Infinite Well Eigenstates')"):
                break
            await asyncio.sleep(0.1)
        assert await cdp.eval("document.getElementById('tasks-overdue-badge').textContent.includes('1 overdue')"), "Overdue count did not update!"
        await cdp.eval("document.querySelector('#tasks-list [data-action=\"plan-today\"]').click()")
        for _ in range(25):
            if await cdp.eval("(document.getElementById('planner-schedule-list')?.textContent || '').includes('Derive Infinite Well Eigenstates')"):
                break
            await asyncio.sleep(0.1)
        await cdp.screenshot(os.path.join(screenshots_dir, "study-p4-02-tasks-overdue.png"))

        # Verify Focus Room per-tab independence (slotContexts.countdown vs slotContexts.stopwatch)
        await cdp.eval("document.querySelector('#tasks-list [data-action=\"focus-task\"]').click()")
        for _ in range(25):
            if await cdp.eval("(document.getElementById('active-context-pill')?.textContent || '').includes('Task #')"):
                break
            await asyncio.sleep(0.1)
        cd_ctx = await cdp.eval("window.__ultronStudy.timerCtrl.getTimerContext()")
        assert cd_ctx["task_id"] is not None and cd_ctx["topic_text"] == "Wavefunction Collapse", f"Countdown context missing: {cd_ctx}"

        await cdp.eval("document.getElementById('tab-stopwatch').click()")
        await asyncio.sleep(0.1)
        sw_ctx = await cdp.eval("window.__ultronStudy.timerCtrl.getTimerContext()")
        sw_pill_hidden = await cdp.eval("document.getElementById('active-context-pill').classList.contains('hidden')")
        sw_subj_val = await cdp.eval("document.getElementById('session-subject-input').value")
        assert sw_ctx["task_id"] is None and sw_ctx["topic_text"] == "", f"Countdown context leaked into Stopwatch: {sw_ctx}"
        assert sw_pill_hidden, "Active context pill remained visible on Stopwatch tab!"
        assert sw_subj_val == "Core Learning", f"Expected Stopwatch subject 'Core Learning', got {sw_subj_val!r}"

        await cdp.eval("document.getElementById('tab-countdown').click()")
        await asyncio.sleep(0.1)
        cd_ctx_back = await cdp.eval("window.__ultronStudy.timerCtrl.getTimerContext()")
        assert cd_ctx_back["task_id"] == cd_ctx["task_id"] and cd_ctx_back["topic_text"] == "Wavefunction Collapse", (
            f"Countdown context did not stay intact after tab switch: {cd_ctx_back}"
        )

        # Test confirmation modal on temporary extra task: Cancel keeps it, Confirm deletes it!
        await cdp.eval("document.getElementById('task-title-input').value = 'Disposable Temp Task'; document.getElementById('task-form').requestSubmit();")
        for _ in range(25):
            if await cdp.eval("document.getElementById('tasks-list').innerText.includes('Disposable Temp Task')"):
                break
            await asyncio.sleep(0.1)
        await cdp.eval("""(() => {
            const card = Array.from(document.querySelectorAll('#tasks-list .mgmt-item-card')).find(el => el.innerText.includes('Disposable Temp Task'));
            card.querySelector('[data-action="del-task"]').click();
        })()""")
        assert await cdp.eval("!document.getElementById('study-confirm-modal').classList.contains('hidden')"), "Confirm modal did not open"
        await cdp.eval("document.getElementById('confirm-modal-cancel').click()")
        await asyncio.sleep(0.15)
        assert await cdp.eval("document.getElementById('tasks-list').innerText.includes('Disposable Temp Task')"), "Cancelling modal deleted the item!"

        await cdp.eval("""(() => {
            const card = Array.from(document.querySelectorAll('#tasks-list .mgmt-item-card')).find(el => el.innerText.includes('Disposable Temp Task'));
            card.querySelector('[data-action="del-task"]').click();
        })()""")
        await cdp.eval("document.getElementById('confirm-modal-ok').click()")
        for _ in range(25):
            if await cdp.eval("!document.getElementById('tasks-list').innerText.includes('Disposable Temp Task')"):
                break
            await asyncio.sleep(0.1)

        # Verify deleting a task that has a planned Today block updates Planner immediately via refreshPlannerRange
        await cdp.eval(f"""(() => {{
            document.getElementById('task-title-input').value = 'Cascade Sync Task';
            document.getElementById('task-sched-input').value = '{today}';
            document.getElementById('task-form').requestSubmit();
        }})()""")
        for _ in range(25):
            if await cdp.eval("document.getElementById('tasks-list').innerText.includes('Cascade Sync Task')"):
                break
            await asyncio.sleep(0.1)
        await cdp.eval("""(() => {
            const card = Array.from(document.querySelectorAll('#tasks-list .mgmt-item-card')).find(el => el.innerText.includes('Cascade Sync Task'));
            card.querySelector('[data-action="plan-today"]').click();
        })()""")
        for _ in range(25):
            if await cdp.eval("(document.getElementById('planner-schedule-list')?.textContent || '').includes('Cascade Sync Task')"):
                break
            await asyncio.sleep(0.1)

        await cdp.eval("""(() => {
            const card = Array.from(document.querySelectorAll('#tasks-list .mgmt-item-card')).find(el => el.innerText.includes('Cascade Sync Task'));
            card.querySelector('[data-action="del-task"]').click();
        })()""")
        await cdp.eval("document.getElementById('confirm-modal-ok').click()")
        for _ in range(30):
            if await cdp.eval(
                "!document.getElementById('tasks-list').innerText.includes('Cascade Sync Task') "
                "&& !(document.getElementById('planner-schedule-list')?.textContent || '').includes('Cascade Sync Task')"
            ):
                break
            await asyncio.sleep(0.1)

        # -------------------------------------------------------
        # 4C. Study Planner (Daily & Weekly + Overdue Strip + Cascade Sync Check)
        # -------------------------------------------------------
        await cdp.eval("document.querySelector('[data-desk-tab=\"planner\"]').click()")
        await cdp.eval("document.getElementById('study-desk-section').scrollIntoView({block:'start'})")
        await asyncio.sleep(0.2)
        planner_ok = await cdp.eval(
            "document.getElementById('planner-schedule-list').innerText.includes('Derive Infinite Well Eigenstates') "
            "&& !document.getElementById('planner-schedule-list').innerText.includes('Cascade Sync Task') "
            "&& document.getElementById('planner-deadlines-list').innerText.includes('Overdue')"
        )
        assert planner_ok, "Planner did not reflect scheduled block, cascade deletion sync, and overdue deadline alert!"
        await cdp.screenshot(os.path.join(screenshots_dir, "study-p4-03-planner-week.png"))

        # -------------------------------------------------------
        # 4D. Completed Sessions + Revision Journal
        # -------------------------------------------------------
        await cdp.eval("window.__ultronStudy.switchDeskTab('journal')")
        await cdp.eval("""(() => {
            document.getElementById('man-sess-subj').value = 'Quantum Mechanics';
            document.getElementById('man-sess-topic').value = 'Operators';
            document.getElementById('man-sess-minutes').value = '35';
            document.getElementById('manual-session-form').requestSubmit();
        })()""")
        for _ in range(25):
            if await cdp.eval("document.getElementById('recent-sessions-list').innerText.includes('Operators')"):
                break
            await asyncio.sleep(0.1)
        await cdp.eval("""(() => {
            document.getElementById('journal-topic-input').value = 'Hermitian Operators';
            document.getElementById('journal-summary-input').value = 'Verified real eigenvalues & orthogonal eigenfunctions.';
            document.getElementById('journal-takeaways-input').value = 'Inner product symmetry proofs.';
            document.getElementById('journal-gaps-input').value = 'Review Dirac bra-ket notation.';
            document.getElementById('journal-form').requestSubmit();
        })()""")
        for _ in range(25):
            if await cdp.eval("document.getElementById('journal-entries-list').innerText.includes('Hermitian Operators')"):
                break
            await asyncio.sleep(0.1)

        # -------------------------------------------------------
        # 4E. Structured Cornell Notes + Search + Edit
        # -------------------------------------------------------
        await cdp.eval("window.__ultronStudy.switchDeskTab('notes')")
        await cdp.eval("document.getElementById('study-desk-section').scrollIntoView({block:'start'})")
        await cdp.eval("""(() => {
            document.getElementById('cornell-topic-input').value = 'Time-Independent Hamiltonian';
            document.getElementById('cornell-cues-input').value = 'What does H psi = E psi express?';
            document.getElementById('cornell-notes-input').value = 'Stationary state eigenvalue problem separates time dependence.';
            document.getElementById('cornell-summary-input').value = 'Eigenstates of H evolve only by a phase factor.';
            document.getElementById('cornell-form').requestSubmit();
        })()""")
        for _ in range(25):
            if await cdp.eval("document.getElementById('cornell-notes-list').innerText.includes('Time-Independent Hamiltonian')"):
                break
            await asyncio.sleep(0.1)

        await cdp.eval("""(() => {
            const inp = document.getElementById('notes-search-input');
            inp.value = 'Eigenstates';
            inp.dispatchEvent(new Event('input'));
        })()""")
        await asyncio.sleep(0.45)
        search_filtered = await cdp.eval(
            "document.getElementById('cornell-notes-list').innerText.includes('Time-Independent Hamiltonian') "
            "&& !document.getElementById('cornell-notes-list').innerText.includes('Legacy Optics Notes')"
        )
        assert search_filtered, "Cornell search filter did not narrow notes accurately"
        await cdp.eval("document.getElementById('cornell-notes-list').scrollIntoView({block:'nearest'})")
        await cdp.screenshot(os.path.join(screenshots_dir, "study-p4-04-cornell-notes.png"))

        # Clear search so both notes show
        await cdp.eval("""(() => {
            const inp = document.getElementById('notes-search-input');
            inp.value = '';
            inp.dispatchEvent(new Event('input'));
        })()""")
        await asyncio.sleep(0.35)

        # -------------------------------------------------------
        # 4F. Flashcards Review + Create
        # -------------------------------------------------------
        await cdp.eval("window.__ultronStudy.switchDeskTab('flashcards')")
        await cdp.eval("document.getElementById('study-desk-section').scrollIntoView({block:'start'})")
        await asyncio.sleep(0.25)
        await cdp.eval("document.getElementById('fc-reveal-btn').click()")
        await asyncio.sleep(0.15)
        await cdp.screenshot(os.path.join(screenshots_dir, "study-p4-05-flashcards-review.png"))
        await cdp.eval("document.querySelector('[data-rate=\"3\"]').click()")
        for _ in range(25):
            if await cdp.eval("document.getElementById('fc-progress-text').textContent.includes('Reviewed this sitting: 1')"):
                break
            await asyncio.sleep(0.1)

        await cdp.eval("""(() => {
            document.getElementById('fc-topic-input').value = 'Wavefunction Collapse';
            document.getElementById('fc-question-input').value = 'What is the normalization condition?';
            document.getElementById('fc-answer-input').value = 'Integral of |psi|^2 dx over all space equals 1.';
            document.getElementById('flashcard-form').requestSubmit();
        })()""")
        for _ in range(25):
            if await cdp.eval("document.getElementById('fc-deck-list').innerText.includes('normalization condition')"):
                break
            await asyncio.sleep(0.1)

        # -------------------------------------------------------
        # Reload Persistence + Mobile 390x844 Layout
        # -------------------------------------------------------
        desktop_overflow = await cdp.eval("document.documentElement.scrollWidth > window.innerWidth")
        assert not desktop_overflow, "Desktop horizontal overflow in Phase 4!"

        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
        await cdp.call("Page.navigate", {"url": f"https://{target_host}:{srv_port}/study"})
        for _ in range(40):
            if await cdp.eval(
                "document.getElementById('study-ws-label')?.textContent === 'Online' "
                "&& document.body.innerText.includes('normalization condition') "
                "&& document.getElementById('session-subject-input').value === 'Quantum Mechanics'"
            ):
                break
            await asyncio.sleep(0.15)
        assert await cdp.eval("document.getElementById('session-subject-input').value === 'Quantum Mechanics'"), (
            f"Focus subject did not persist on reload: {await cdp.eval('document.getElementById(\"session-subject-input\").value')!r}"
        )
        mobile_overflow = await cdp.eval("document.documentElement.scrollWidth > window.innerWidth")
        assert not mobile_overflow, "Mobile 390x844 horizontal overflow in Phase 4!"
        await cdp.screenshot(os.path.join(screenshots_dir, "study-p4-06-mobile-desk.png"))

        assert not cdp.exceptions, f"JS exceptions: {cdp.exceptions}"
        assert not cdp.console_errors, f"Console errors: {cdp.console_errors}"
        assert not cdp.http_errors, f"Unexpected HTTP >= 400 errors: {cdp.http_errors}"

        return {
            "lan_url": f"https://{target_host}:{srv_port}/study",
            "desktop_overflow": desktop_overflow,
            "mobile_overflow": mobile_overflow,
            "console_errors": 0,
            "http_errors": 0,
        }
    finally:
        if cdp:
            await cdp.close()
        if chrome_proc:
            chrome_proc.terminate()
            try:
                chrome_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                chrome_proc.kill()
        uv_server.should_exit = True
        srv_thread.join(timeout=5)
        p_lan.stop()
        p_hosts.stop()
        server.db = orig_db
        server.study_repo.db = orig_repo_db
        server.brain.study_engine.db = orig_eng_db
        server.study_gamification.repo.db = orig_gam_db
        server.study_bg_manager.storage_dir = orig_bg_dir
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Phase4BackendAndPreservationTests)
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    if not res.wasSuccessful():
        sys.exit(1)
    out_dir = "/home/sumit/.gemini/antigravity/brain/7bdedd2f-85e9-4dc0-8e2e-2c50f295a4da/qa-audit/screenshots"
    e2e_metrics = asyncio.run(run_phase4_browser_e2e(out_dir))
    print("PHASE4_E2E_PASS", json.dumps(e2e_metrics))
