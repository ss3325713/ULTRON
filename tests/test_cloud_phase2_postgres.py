"""Phase CLOUD-002 Real PostgreSQL 16 + Persistent Blob Storage + Restart Recovery E2E Suite.

Boots a temporary, isolated PostgreSQL 16 cluster inside /tmp (zero root/system changes),
exercises every ULTRON MemoryDB, StudyRepository, ModeManager, GamificationService,
StudyMentorService, and BackgroundManager (`BG_STORAGE_BACKEND=database`) flow against real
PostgreSQL, AND launches live Uvicorn restarts + Chrome CDP to prove data, timers, and
custom wallpapers survive ephemeral container restarts with zero SQLite dependencies.
"""

import asyncio
import base64
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

import cv2
import httpx
import numpy as np
import websockets

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

PG_BIN_DIR = Path("/usr/lib/postgresql/16/bin")
SCREENSHOTS_DIR = Path("/tmp/ultron-qa-artifacts/screenshots")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _stop_chrome_process_group(proc: subprocess.Popen):
    """Stop Chrome and child processes before cleaning the temporary browser profile."""
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=4)


def _make_sample_png_bytes(width: int = 400, height: int = 300) -> bytes:
    img = np.zeros((height, width, 3), dtype=np.uint8)
    img[:, :, 0] = 28
    img[:, :, 1] = 65
    img[:, :, 2] = 140
    ok, enc = cv2.imencode(".png", img)
    assert ok
    return enc.tobytes()


class TempPostgresCluster:
    """Ephemeral non-root PostgreSQL 16 instance isolated inside a temporary directory."""

    def __init__(self, base_dir: Path):
        self.base_dir = base_dir
        self.pgdata = base_dir / "pgdata"
        self.sockdir = base_dir / "pgsock"
        self.sockdir.mkdir(parents=True, exist_ok=True)
        self.logfile = base_dir / "postgres.log"
        self.port = _free_port()
        self.started = False

    def __enter__(self) -> str:
        initdb = str(PG_BIN_DIR / "initdb")
        pg_ctl = str(PG_BIN_DIR / "pg_ctl")
        subprocess.run(
            [
                initdb,
                "-D",
                str(self.pgdata),
                "-U",
                "postgres",
                "-A",
                "trust",
                "--encoding=UTF8",
                "--locale=C.UTF-8",
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        opts = f"-h 127.0.0.1 -p {self.port} -k {self.sockdir} -F"
        subprocess.run(
            [pg_ctl, "-D", str(self.pgdata), "-l", str(self.logfile), "-o", opts, "-w", "start"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.started = True
        return f"postgresql://postgres@127.0.0.1:{self.port}/postgres"

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.started:
            pg_ctl = str(PG_BIN_DIR / "pg_ctl")
            subprocess.run(
                [pg_ctl, "-D", str(self.pgdata), "-m", "immediate", "-w", "stop"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


class CloudPhase2PostgresTests(unittest.TestCase):
    def test_sql_translator_and_ddl_helpers(self):
        from memory.db_backend import (
            CompatRow,
            ddl_sqlite_to_postgres,
            normalize_database_url,
            split_sql_statements,
            translate_qmarks_to_pg,
        )

        self.assertEqual(normalize_database_url("postgres://u:p@h/db"), "postgresql://u:p@h/db")
        # `?` and `%` inside single quotes must NEVER be rewritten
        q = "SELECT * FROM notes WHERE title LIKE ? AND txt = 'what? 100%' -- keep ?\nAND id = ?"
        self.assertEqual(
            translate_qmarks_to_pg(q),
            "SELECT * FROM notes WHERE title LIKE %s AND txt = 'what? 100%' -- keep ?\nAND id = %s",
        )
        stmts = split_sql_statements("CREATE TABLE a(x TEXT DEFAULT 'a;b'); CREATE TABLE b(id INTEGER);")
        self.assertEqual(len(stmts), 2)
        pg_ddl = ddl_sqlite_to_postgres("id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL, raw BLOB")
        self.assertIn("SERIAL PRIMARY KEY", pg_ddl)
        self.assertIn("DOUBLE PRECISION", pg_ddl)
        self.assertIn("BYTEA", pg_ddl)

        row = CompatRow(["id", "name"], [7, "Physics"])
        self.assertEqual(row["id"], 7)
        self.assertEqual(row[1], "Physics")
        self.assertEqual(tuple(row), (7, "Physics"))
        self.assertEqual(dict(row), {"id": 7, "name": "Physics"})
        self.assertIsNone(row.get("missing"))

    def test_postgres_full_schema_crud_timers_analytics_blobs_and_mentor(self):
        if not (PG_BIN_DIR / "postgres").exists():
            self.skipTest("PostgreSQL 16 binary not installed")

        from core.mode_manager import ModeManager
        from memory.db import MemoryDB
        from memory.db_backend import DBIntegrityError
        from study.backgrounds import BackgroundManager
        from study.conversations import ConversationStore
        from study.gamification import GamificationService
        from study.learning_memory import LearningMemoryService
        from study.mentor import StudyMentorService
        from study.repository import STUDY_SCHEMA_VERSION, StudyRepository, local_day_key
        from study.study_engine import StudyEngine
        from study.youtube_service import YouTubeLearningService

        with tempfile.TemporaryDirectory(prefix="ultron_pg_unit_") as tmp:
            tmp_path = Path(tmp)
            with TempPostgresCluster(tmp_path) as pg_dsn:
                db = MemoryDB(db_path=tmp_path / "unused.db", database_url=pg_dsn)
                repo = StudyRepository(db=db, auto_migrate=True)
                try:
                    # Idempotent re-migration + integrity status
                    health = repo.apply_migrations()
                    self.assertTrue(health["ok"])
                    self.assertEqual(health["dialect"], "postgresql")
                    self.assertEqual(health["user_version"], STUDY_SCHEMA_VERSION)

                    # MemoryDB core methods
                    db.add_chat("user", "Hello Postgres?", "curious", {"src": "test"})
                    chats = db.get_recent_chat(limit=5)
                    self.assertEqual(len(chats), 1)
                    self.assertEqual(chats[0]["message"], "Hello Postgres?")

                    conversations = ConversationStore(db)
                    conversation = conversations.create("study", "Postgres persistence")
                    turn = conversations.begin_turn(conversation["id"], "Retain this turn", "pg-turn-1")
                    self.assertEqual([m["seq"] for m in turn["messages"]], [1, 2])
                    self.assertEqual(conversations.list("study", False, 10)[0]["id"], conversation["id"])
                    self.assertTrue(conversations.claim_generation(conversation["id"], turn["messages"][1]["id"]))
                    saved = conversations.update_assistant(
                        conversation["id"], turn["messages"][1]["id"], "Saved response", "completed"
                    )
                    self.assertEqual(saved["status"], "completed")
                    next_turn = conversations.begin_turn(conversation["id"], "Continue that topic", "pg-turn-2")
                    self.assertEqual(
                        conversations.context_before(conversation["id"], next_turn["messages"][0]["seq"]),
                        [{"role": "user", "content": "Retain this turn"},
                         {"role": "assistant", "content": "Saved response"}],
                    )
                    learning_memory = LearningMemoryService(db)
                    saved_memory = learning_memory.observe_turn(
                        text="My goal is JEE 2028.", surface="study",
                        conversation_id=conversation["id"], message_id=turn["messages"][0]["id"],
                    )
                    self.assertEqual(saved_memory[0]["memory_type"], "academic_goal")
                    self.assertEqual(len(learning_memory.list_memories("active")), 1)

                    db.register_tool("unit_calc", "test tool", "/tmp/calc.py")
                    db.register_tool("unit_calc", "updated tool", "/tmp/calc2.py")
                    tools = db.list_tools()
                    self.assertEqual(len(tools), 1)
                    self.assertEqual(tools[0]["description"], "updated tool")

                    mid = db.log_mode_start("study", "Physics", "manual", "focus", "notes")
                    db.log_mode_end(mid)
                    self.assertEqual(len(db.get_mode_history("study")), 1)

                    # Flashcards + SM-2 + FSRS
                    cid = db.add_flashcard("Thermodynamics", "Second law?", "Entropy increases")
                    self.assertEqual(db.count_due_flashcards(), 1)
                    db.update_flashcard_fsrs(cid, time.time() + 86400, '{"state": 1}', 4)
                    self.assertEqual(db.count_due_flashcards(), 0)

                    # Subjects + duplicate IntegrityError parity
                    subj = repo.create_subject("Quantum Mechanics", color_hex="#d99b43", target_weekly_min=360)
                    sid = subj["id"]
                    with self.assertRaises(DBIntegrityError):
                        repo.create_subject("Quantum Mechanics")

                    # Tasks, Planner, Topics, Journal, Cornell
                    task = repo.create_task("Solve perturbation problems", subject_id=sid, priority=1, due_date="2026-12-10")
                    block = repo.create_plan_block(local_day_key(), "Morning QM Drill", "09:00", 50, subject_id=sid, task_id=task["id"])
                    self.assertEqual(block["subject_id"], sid)
                    repo.upsert_topic_details(topic="Wavefunction", subject="Quantum Mechanics", subject_id=sid, status="revision_needed")
                    note = repo.create_cornell_note(
                        topic="Wavefunction",
                        cues="Normalization?",
                        notes="Integral of |psi|^2 dx = 1",
                        summary="Probability amplitude normalization",
                        subject_id=sid,
                    )
                    self.assertTrue(len(repo.list_cornell_notes(q="normalization")) == 1)

                    # Sessions + overlap union + idempotent commit_id + subject analytics (no SQLite ROUND/localtime!)
                    now = time.time()
                    s1 = repo.record_session(
                        start_time=now - 1800,
                        end_time=now,
                        subject="Quantum Mechanics",
                        subject_id=sid,
                        timer_mode="countdown",
                        commit_id="pg-commit-1",
                    )
                    s1_dup = repo.record_session(
                        start_time=now - 1800,
                        end_time=now,
                        subject="Quantum Mechanics",
                        subject_id=sid,
                        timer_mode="countdown",
                        commit_id="pg-commit-1",
                    )
                    self.assertFalse(s1["duplicate"])
                    self.assertTrue(s1_dup["duplicate"])

                    journal = repo.create_journal_entry(
                        summary="Completed normalization proofs",
                        subject_id=sid,
                        session_id=s1["session"]["id"],
                        cornell_note_id=note["id"],
                        mistakes_or_gaps="Review boundary conditions",
                        confidence=3,
                    )
                    self.assertEqual(journal["subject_id"], sid)

                    subj_stats = repo.get_subject_analytics(days=30)
                    self.assertEqual(len(subj_stats), 1)
                    self.assertAlmostEqual(subj_stats[0]["total_minutes"], 30.0, places=1)

                    gamification = GamificationService(repo)
                    ov = gamification.get_overview(days=7)
                    self.assertAlmostEqual(ov["today_merged_minutes"], 30.0, places=1)

                    # Database blob wallpaper persistence (no local disk directory required!)
                    bg_mgr = BackgroundManager(repo=repo, storage_dir=tmp_path / "bg_unused", storage_backend="database")
                    sample_png = _make_sample_png_bytes()
                    meta = bg_mgr.save_uploaded_image(sample_png, label="Postgres Lamp")
                    bg_id = meta["id"]
                    self.assertFalse((tmp_path / "bg_unused" / meta["stored_filename"]).exists())
                    disk_p, blob_bytes, mime = bg_mgr.resolve_uploaded_payload(bg_id)
                    self.assertIsNone(disk_p)
                    self.assertEqual(mime, "image/png")
                    self.assertTrue(blob_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
                    bg_mgr.delete_uploaded_image(bg_id)
                    self.assertIsNone(repo.get_background_blob(bg_id))

                    # StudyMentor + ModeManager against PostgreSQL
                    from memory.learner import ActivityLearner

                    class _DummyBrain:
                        client = None
                        def __init__(self, d):
                            self.db = d
                            self.learner = ActivityLearner(d)
                        def _call_gemini(self, prompt):
                            return None
                        def _call_ollama(self, prompt):
                            return None

                    dummy_brain = _DummyBrain(db)
                    mm = ModeManager(db=db, learner=dummy_brain.learner, study_repo=repo)
                    mentor = StudyMentorService(
                        brain=dummy_brain,
                        repo=repo,
                        mode_manager=mm,
                        gamification=gamification,
                    )
                    ctx = mentor.build_context_snapshot(subject_id=sid)
                    self.assertEqual(ctx["subject"], "Quantum Mechanics")
                    cmd_res = mentor.try_timer_command("Start Pomodoro", subject="Quantum Mechanics", subject_id=sid)
                    self.assertIsNotNone(cmd_res)
                    self.assertTrue(mm.get_study_timers_state()["countdown"]["status"] == "running")

                    # Verify YouTube Learning Integration against PostgreSQL 16
                    yt_svc = YouTubeLearningService(
                        repo=repo,
                        http_client_factory=lambda: httpx.Client(
                            transport=httpx.MockTransport(
                                lambda req: httpx.Response(200, json={"title": "Quantum Mechanics Lecture 1", "author_name": "PG Lab"})
                                if "oembed" in str(req.url)
                                else httpx.Response(404)
                            )
                        ),
                    )
                    yt_added = yt_svc.add_video(url="https://www.youtube.com/watch?v=PgTest12345", subject_id=sid)
                    yt_vid = yt_added["video"]
                    yt_prog = yt_svc.update_progress(
                        yt_vid["id"],
                        last_position_sec=45,
                        watched_delta_sec=45,
                        duration_sec=300,
                        segments=[[0, 45]],
                        watch_token="pg-tok-1",
                    )
                    self.assertEqual(yt_prog["watched_sec"], 45)
                    self.assertEqual(yt_prog["unique_watched_sec"], 45)
                    yt_note = yt_svc.add_note(yt_vid["id"], timestamp_sec=20, content="Wavefunction normalization in PG", client_note_id="pg-n-1")
                    self.assertEqual(yt_note["subject_id"], sid)
                    yt_analytics = yt_svc.get_video_analytics(days=7, video_record_id=yt_vid["id"])
                    self.assertEqual(yt_analytics["total_sessions"], 1)
                finally:
                    db.close()

    def test_postgres_ephemeral_container_restart_recovery_and_cdp_e2e(self):
        if not (PG_BIN_DIR / "postgres").exists():
            self.skipTest("PostgreSQL 16 binary not installed")

        token = "ultron-pg-cloud-passphrase-2026-secret"
        sec = "ultron-pg-cloud-hmac-key-2026-secret-xyz"
        sample_png = _make_sample_png_bytes(480, 320)

        with tempfile.TemporaryDirectory(prefix="ultron_pg_e2e_") as tmp:
            tmp_path = Path(tmp)
            with TempPostgresCluster(tmp_path) as pg_dsn:
                # Instance 1: Fresh ephemeral DATA_DIR_1 + Postgres DSN
                ephemeral_1 = tmp_path / "ephemeral_container_1"
                ephemeral_1.mkdir()
                port_1 = _free_port()
                proc_1 = self._spawn_cloud_server(port_1, ephemeral_1, pg_dsn, token, sec)
                bg_id = ""
                try:
                    base_1 = f"http://127.0.0.1:{port_1}"
                    with httpx.Client(timeout=10.0) as client:
                        r_login = client.post(f"{base_1}/api/auth/login", json={"token": token})
                        self.assertEqual(r_login.status_code, 200)
                        cookie_hdr = {"Cookie": f"ultron_session={r_login.cookies.get('ultron_session')}"}

                        # Create Subject, upload wallpaper into Postgres BYTEA, set active bg, start Pomodoro
                        r_subj = client.post(
                            f"{base_1}/api/study/subjects",
                            headers=cookie_hdr,
                            json={"name": "Render Cloud Physics", "color_hex": "#d99b43", "target_weekly_min": 300},
                        )
                        self.assertEqual(r_subj.status_code, 200)
                        r_up = client.post(
                            f"{base_1}/api/study/backgrounds/upload",
                            headers={**cookie_hdr, "X-Background-Label": "PG Persisted Art", "Content-Type": "image/png"},
                            content=sample_png,
                        )
                        self.assertEqual(r_up.status_code, 200)
                        bg_id = r_up.json()["background"]["id"]
                        client.put(
                            f"{base_1}/api/study/backgrounds/preferences",
                            headers=cookie_hdr,
                            json={"active_background_id": bg_id},
                        )
                        r_start = client.post(
                            f"{base_1}/api/study/timers/countdown/start",
                            headers=cookie_hdr,
                            json={"duration_sec": 1500, "subject": "Render Cloud Physics"},
                        )
                        self.assertEqual(r_start.status_code, 200)
                        time.sleep(1.1)
                finally:
                    self._stop_proc(proc_1)

                # Completely wipe ephemeral container 1 filesystem -> start brand-new ephemeral container 2 on same Postgres!
                shutil.rmtree(ephemeral_1, ignore_errors=True)
                ephemeral_2 = tmp_path / "ephemeral_container_2"
                ephemeral_2.mkdir()
                port_2 = _free_port()
                proc_2 = self._spawn_cloud_server(port_2, ephemeral_2, pg_dsn, token, sec)
                try:
                    asyncio.run(self._verify_container2_cdp(port_2, token, bg_id))
                finally:
                    self._stop_proc(proc_2)

    async def _verify_container2_cdp(self, port: int, token: str, expected_bg_id: str):
        cdp_port = _free_port()
        with tempfile.TemporaryDirectory(prefix="ultron_pg_chrome_", ignore_cleanup_errors=True) as chrome_profile:
            chrome_proc = subprocess.Popen(
                [
                    "google-chrome",
                    "--headless=new",
                    f"--remote-debugging-port={cdp_port}",
                    f"--user-data-dir={chrome_profile}",
                    "--window-size=1280,900",
                    "--no-sandbox",
                    "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            ws = None
            recv_task = None
            try:
                ws_url = None
                for _ in range(50):
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1) as r:
                            pages = json.loads(r.read().decode())
                            if pages:
                                ws_url = pages[0]["webSocketDebuggerUrl"]
                                break
                    except Exception:
                        await asyncio.sleep(0.15)
                self.assertTrue(ws_url)
                pending = {}
                msg_id = 0
                console_errs = []
                ws = await websockets.connect(ws_url, max_size=16 * 1024 * 1024)

                async def _reader():
                    async for raw in ws:
                        msg = json.loads(raw)
                        if "id" in msg:
                            fut = pending.pop(msg["id"], None)
                            if fut and not fut.done():
                                fut.set_result(msg)
                        else:
                            m = msg.get("method", "")
                            p = msg.get("params", {})
                            if m == "Runtime.consoleAPICalled" and p.get("type") == "error":
                                args_txt = " ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", []))
                                console_errs.append(args_txt)

                recv_task = asyncio.create_task(_reader())

                async def cdp_call(method: str, params=None):
                    nonlocal msg_id
                    msg_id += 1
                    cid = msg_id
                    fut = asyncio.get_running_loop().create_future()
                    pending[cid] = fut
                    await ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
                    res = await asyncio.wait_for(fut, timeout=15)
                    return res.get("result", {})

                async def cdp_eval(expr: str):
                    res = await cdp_call("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True})
                    if "exceptionDetails" in res:
                        raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
                    return res.get("result", {}).get("value")

                await cdp_call("Page.enable")
                await cdp_call("Runtime.enable")
                await cdp_call("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 900, "deviceScaleFactor": 1, "mobile": False})

                base = f"http://127.0.0.1:{port}"
                await cdp_call("Page.navigate", {"url": f"{base}/study"})
                for _ in range(40):
                    if await cdp_eval("window.location.pathname === '/login' && !!document.getElementById('tokenInput')"):
                        break
                    await asyncio.sleep(0.15)
                await cdp_eval(f"""(() => {{
                    document.getElementById('tokenInput').value = {json.dumps(token)};
                    document.getElementById('submitBtn').click();
                }})()""")

                for _ in range(60):
                    ok = await cdp_eval("""
                        window.location.pathname === '/study' &&
                        document.getElementById('study-ws-label')?.textContent === 'Online' &&
                        document.getElementById('session-subject-input')?.value === 'Render Cloud Physics'
                    """)
                    if ok:
                        break
                    await asyncio.sleep(0.2)

                state = await cdp_eval("""
                    (async () => {
                        const r = await fetch('/api/study/backgrounds/file/' + """ + json.dumps(expected_bg_id) + """);
                        return {
                            path: window.location.pathname,
                            ws: document.getElementById('study-ws-label')?.textContent,
                            subj: document.getElementById('session-subject-input')?.value,
                            clock: document.getElementById('study-clock-display')?.textContent,
                            bgStatus: r.status,
                            bgType: r.headers.get('content-type'),
                        };
                    })()
                """)
                self.assertEqual(state["path"], "/study")
                self.assertEqual(state["ws"], "Online")
                self.assertEqual(state["subj"], "Render Cloud Physics")
                self.assertNotEqual(state["clock"], "25 : 00", f"Timer did not recover elapsed time across container restart: {state}")
                self.assertEqual(state["bgStatus"], 200)
                self.assertEqual(state["bgType"], "image/png")

                shot = await cdp_call("Page.captureScreenshot", {"format": "png"})
                SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
                (SCREENSHOTS_DIR / "cloud-p2-postgres-recovery.png").write_bytes(base64.b64decode(shot["data"]))
                self.assertEqual([e for e in console_errs if "401" not in e], [])
            finally:
                if recv_task:
                    recv_task.cancel()
                    try:
                        await recv_task
                    except BaseException:
                        pass
                if ws:
                    await ws.close()
                _stop_chrome_process_group(chrome_proc)

    def _spawn_cloud_server(self, port: int, data_dir: Path, pg_dsn: str, token: str, secret: str) -> subprocess.Popen:
        env = os.environ.copy()
        env.update(
            {
                "ULTRON_DEPLOYMENT_MODE": "cloud",
                "ULTRON_DATA_DIR": str(data_dir),
                "DATABASE_URL": pg_dsn,
                "BG_STORAGE_BACKEND": "database",
                "ULTRON_API_TOKEN": token,
                "ULTRON_SESSION_SECRET": secret,
                "TRUST_PROXY_HEADERS": "true",
                "ALLOW_LAN_ACCESS": "false",
                "SSL_ENABLED": "false",
                "HOST": "127.0.0.1",
                "PORT": str(port),
            }
        )
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=str(ROOT_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.time() + 18.0
        while time.time() < deadline:
            try:
                r = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=2.0)
                if r.status_code == 200:
                    return proc
            except Exception:
                pass
            time.sleep(0.2)
        self._stop_proc(proc)
        raise AssertionError("Cloud Postgres server failed to become healthy")

    def _stop_proc(self, proc: subprocess.Popen):
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.communicate(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate(timeout=4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
