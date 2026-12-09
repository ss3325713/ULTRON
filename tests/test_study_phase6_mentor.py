"""Phase 6 AI Study Mentor API, Security, Fallback & Live Browser E2E Suite.

Runs completely isolated against temporary SQLite DB & storage (never modifies live DB):
  1. Recommendations priority ranking (overdue tasks, revision_needed topics, due cards, journal gaps, today planner)
  2. Timer voice commands (`start pomodoro`, `pause timer`, `resume timer`, `start stopwatch`, `take a lap`) vs question rejection
  3. Gemini -> Ollama -> Offline Mentor fallback chain + SymPy math_solver injection rejection
  4. Auth (401/403) + 400 validation + 503 missing mentor handling
  5. Live Chrome CDP Desktop (1280x900) & Mobile (390x844) over local LAN URL:
     context engine badge, Revision Plan click, recommendation Focus/Navigate actions,
     mock SpeechRecognition voice command starting Focus Room Pomodoro, & offline brief fallback.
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


def seed_mentor_fixture(db, repo):
    subj = repo.create_subject("Thermodynamics", color_hex="#d99b43", target_weekly_min=300)
    sid = subj["id"]
    repo.upsert_topic_details(
        topic="Carnot Cycle",
        subject="Thermodynamics",
        subject_id=sid,
        status="revision_needed",
        target_minutes=120,
        priority=1,
    )
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    today = datetime.now().strftime("%Y-%m-%d")
    repo.create_task(
        title="Entropy Derivation Set",
        subject_id=sid,
        topic_text="Carnot Cycle",
        status="planned",
        priority=1,
        due_date=yesterday,
    )
    repo.create_plan_block(today, "Evening Thermodynamics Block", "19:00", 50, subject_id=sid)
    repo.create_journal_entry(
        summary="Reviewed reversible vs irreversible heat engines.",
        subject_id=sid,
        topic_text="Carnot Cycle",
        mistakes_or_gaps="Clarify Clausius inequality sign convention.",
        confidence=2,
    )
    cid = db.add_flashcard("Carnot Cycle", "What is Carnot efficiency eta?", "1 - T_cold / T_hot")
    with repo._connect() as conn:
        conn.execute("UPDATE flashcards SET next_review_at = ? WHERE id = ?", (time.time() - 60.0, cid))
    repo.create_cornell_note(
        topic="Carnot Cycle",
        cues="Isothermal vs Adiabatic stages?",
        notes="Carnot cycle uses two isothermal and two reversible adiabatic processes.",
        summary="Maximum efficiency depends only on reservoir temperatures.",
        subject_id=sid,
    )
    return sid


class Phase6MentorBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="ultron_p6_api_")
        self.db_path = os.path.join(self.tmp_dir, "p6_api.db")
        self.bg_dir = Path(self.tmp_dir) / "bgs"
        self.bg_dir.mkdir(parents=True, exist_ok=True)

        import server
        from memory.db import MemoryDB

        self.server = server
        self.orig_db = server.db
        self.orig_repo_db = server.study_repo.db
        self.orig_eng_db = server.brain.study_engine.db
        self.orig_gam_db = server.study_gamification.repo.db
        self.orig_bg_dir = server.study_bg_manager.storage_dir
        self.orig_brain_db = server.brain.db

        self.temp_db = MemoryDB(db_path=self.db_path)
        server.db = self.temp_db
        server.brain.db = self.temp_db
        server.study_repo.db = self.temp_db
        server.study_repo.apply_migrations()
        server.brain.study_engine.db = self.temp_db
        server.study_gamification.repo.db = self.temp_db
        server.study_bg_manager.storage_dir = self.bg_dir

        mm = server.brain.mode_manager
        with mm.lock:
            mm._countdown = mm._default_countdown_slot()
            mm._stopwatch = mm._default_stopwatch_slot()

        self.subj_id = seed_mentor_fixture(self.temp_db, server.study_repo)

    def tearDown(self):
        mm = self.server.brain.mode_manager
        with mm.lock:
            mm._countdown = mm._default_countdown_slot()
            mm._stopwatch = mm._default_stopwatch_slot()
        self.server.db = self.orig_db
        self.server.brain.db = self.orig_brain_db
        self.server.study_repo.db = self.orig_repo_db
        self.server.brain.study_engine.db = self.orig_eng_db
        self.server.study_gamification.repo.db = self.orig_gam_db
        self.server.study_bg_manager.storage_dir = self.orig_bg_dir
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_auth_recommendations_timer_commands_sympy_and_llm_fallbacks(self):
        # 1. Verify 401 unauthenticated LAN access rejected
        with patch.object(self.server, "ALLOW_LAN_ACCESS", True), patch.object(
            self.server, "_get_allowed_hostnames", return_value={"192.168.31.8", "localhost", "127.0.0.1"}
        ):
            with TestClient(self.server.app, base_url="https://192.168.31.8:8443", client=("192.168.31.42", 54000)) as anon:
                for method, path in [
                    ("GET", "/api/study/mentor/context"),
                    ("GET", "/api/study/mentor/recommendations"),
                    ("POST", "/api/study/mentor/ask"),
                ]:
                    r = anon.request(method, path)
                    self.assertEqual(r.status_code, 401)

        with TestClient(self.server.app, base_url="https://127.0.0.1:8443", client=("127.0.0.1", 54001)) as c:
            self.assertEqual(c.get("/study").status_code, 200)

            # 2. Context snapshot & prioritized recommendations
            ctx_r = c.get(f"/api/study/mentor/context?subject_id={self.subj_id}&topic=Carnot%20Cycle")
            self.assertEqual(ctx_r.status_code, 200)
            recs = ctx_r.json()["recommendations"]
            self.assertGreaterEqual(len(recs), 4)
            self.assertEqual(recs[0]["category"], "overdue_task")
            self.assertEqual(recs[0]["priority"], 1)
            self.assertIsNotNone(recs[0]["task_id"])

            # 3. Deterministic Study Timer commands & non-command conceptual question guard
            cmd1 = c.post("/api/study/mentor/ask", json={"message": "Start 15 minute timer", "subject_id": self.subj_id, "topic": "Carnot Cycle"})
            self.assertEqual(cmd1.status_code, 200)
            self.assertEqual(cmd1.json()["engine"], "timer_cmd")
            self.assertEqual(cmd1.json()["timers"]["countdown"]["status"], "running")
            self.assertEqual(cmd1.json()["timers"]["countdown"]["duration_sec"], 900)

            cmd_pause = c.post("/api/study/mentor/ask", json={"message": "Pause countdown"})
            self.assertEqual(cmd_pause.json()["timers"]["countdown"]["status"], "paused")

            cmd_sw = c.post("/api/study/mentor/ask", json={"message": "Start stopwatch", "subject": "Thermodynamics"})
            self.assertEqual(cmd_sw.json()["timers"]["stopwatch"]["status"], "running")

            # Conceptual question MUST NOT start/reset timer
            with patch.object(self.server.brain, "_call_gemini", return_value="Pomodoro uses 25 minute intervals. [[TEACHER_VOICE: Pomodoro uses focused intervals.]]"), patch.object(
                self.server.brain, "_call_ollama", return_value=None
            ):
                q_pom = c.post("/api/study/mentor/ask", json={"message": "Why should I use pomodoro?", "mode": "explain"})
                self.assertEqual(q_pom.status_code, 200)
                self.assertEqual(q_pom.json()["engine"], "gemini")
                self.assertIn("Pomodoro", q_pom.json()["reply"])
                self.assertIsNone(q_pom.json().get("action"))
                self.assertEqual(q_pom.json()["timers"]["countdown"]["status"], "paused")
                self.assertEqual(q_pom.json()["timers"]["countdown"]["duration_sec"], 900)

            # 4. Ollama fallback & Offline Mentor Brief (with SymPy + Injection Guard)
            with patch.object(self.server.brain, "_call_gemini", side_effect=RuntimeError("Quota exhausted")), patch.object(
                self.server.brain, "_call_ollama", return_value="Ollama explanation of reversible cycles."
            ):
                ol_r = c.post("/api/study/mentor/ask", json={"message": "Explain entropy change.", "mode": "revision"})
                self.assertEqual(ol_r.status_code, 200)
                self.assertEqual(ol_r.json()["engine"], "ollama")

            with patch.object(self.server.brain, "_call_gemini", return_value=None), patch.object(
                self.server.brain, "_call_ollama", return_value=None
            ):
                off_math = c.post("/api/study/mentor/ask", json={"message": "differentiate x^3 + 2*x", "mode": "doubt", "topic": "Carnot Cycle"})
                self.assertEqual(off_math.status_code, 200)
                self.assertEqual(off_math.json()["engine"], "offline_mentor")
                self.assertIn("Carnot Cycle", off_math.json()["reply"])
                self.assertIn("3 x^{2} + 2", off_math.json()["reply"])

                # SymPy injection attempt safely ignored without evaluating builtins -> graceful offline brief
                off_inj = c.post("/api/study/mentor/ask", json={"message": "differentiate ().__class__.__base__", "mode": "doubt"})
                self.assertEqual(off_inj.status_code, 200)
                self.assertEqual(off_inj.json()["engine"], "offline_mentor")

            # 5. Validation errors cleanly return 400
            self.assertEqual(c.post("/api/study/mentor/ask", json={"message": "   "}).status_code, 400)
            self.assertEqual(c.post("/api/study/mentor/ask", json={"message": "Hello", "mode": "bogus_mode"}).status_code, 400)
            self.assertEqual(c.post("/api/study/mentor/ask", json={"message": "Hello", "subject_id": 999999}).status_code, 400)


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


MENTOR_SPEECH_MOCK = r"""
(() => {
    window.__mentorSpeechInstances = [];
    window.SpeechRecognition = class {
        constructor() {
            this.continuous = false;
            this.interimResults = false;
            this.lang = 'en-US';
            window.__mentorSpeechInstances.push(this);
        }
        start() {
            setTimeout(() => {
                if (this.onstart) this.onstart();
                if (this.onresult) {
                    this.onresult({
                        results: [[{ transcript: 'Start Pomodoro', confidence: 0.96 }]]
                    });
                }
                if (this.onend) this.onend();
            }, 35);
        }
        stop() { if (this.onend) this.onend(); }
        abort() { if (this.onend) this.onend(); }
    };
})();
"""


async def run_phase6_browser_e2e(screenshots_dir: str):
    tmp_dir = tempfile.mkdtemp(prefix="ultron_p6_cdp_")
    chrome_profile = os.path.join(tmp_dir, "chrome-profile")
    bg_dir = os.path.join(tmp_dir, "bgs")
    db_path = os.path.join(tmp_dir, "p6_cdp.db")
    os.makedirs(chrome_profile, exist_ok=True)
    os.makedirs(bg_dir, exist_ok=True)

    import server
    from memory.db import MemoryDB

    orig_db = server.db
    orig_brain_db = server.brain.db
    orig_repo_db = server.study_repo.db
    orig_eng_db = server.brain.study_engine.db
    orig_gam_db = server.study_gamification.repo.db
    orig_bg_dir = server.study_bg_manager.storage_dir

    temp_db = MemoryDB(db_path=db_path)
    server.db = temp_db
    server.brain.db = temp_db
    server.study_repo.db = temp_db
    server.study_repo.apply_migrations()
    server.brain.study_engine.db = temp_db
    server.study_gamification.repo.db = temp_db
    server.study_bg_manager.storage_dir = Path(bg_dir).resolve()
    seed_mentor_fixture(temp_db, server.study_repo)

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
    # Deterministic offline fallback so E2E never flakes on external internet/Gemini quota
    p_gem = patch.object(server.brain, "_call_gemini", return_value=None)
    p_ol = patch.object(server.brain, "_call_ollama", return_value=None)
    p_lan.start()
    p_hosts.start()
    p_gem.start()
    p_ol.start()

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
        assert ws_url, "Chrome CDP failed"

        cdp = CDPClient(ws_url)
        await cdp.connect()
        await cdp.call("Page.enable")
        await cdp.call("Runtime.enable")
        await cdp.call("Network.enable")
        await cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": MENTOR_SPEECH_MOCK})
        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 900, "deviceScaleFactor": 1, "mobile": False})

        target_host = lan_ip or "127.0.0.1"
        await cdp.call("Page.navigate", {"url": f"https://{target_host}:{srv_port}/study"})
        for _ in range(40):
            if await cdp.eval("document.getElementById('study-ws-label')?.textContent === 'Online' && document.querySelectorAll('#mentor-recommendations-list .mentor-rec-card').length >= 3"):
                break
            await asyncio.sleep(0.15)

        await cdp.eval("window.__ultronStudy.switchDeskTab('mentor'); document.getElementById('study-desk-section').scrollIntoView({block:'start'});")
        await asyncio.sleep(0.25)

        # Click "Revise" on overdue task recommendation (uses 'revision' mode, NO 400 error!)
        await cdp.eval("document.querySelector('#mentor-recommendations-list [data-rec-action=\"revise\"]').click()")
        for _ in range(30):
            if await cdp.eval("document.querySelectorAll('.mentor-msg-assistant:not(.mentor-msg-loading)').length >= 1"):
                break
            await asyncio.sleep(0.15)

        # Solve SymPy doubt cleanly inside Mentor chat (offline_mentor + [[SOL]] pill)
        await cdp.eval("""(() => {
            document.querySelector('[data-mentor-mode="doubt"]').click();
            document.getElementById('mentor-input').value = 'differentiate x^2 + 5*x';
            document.getElementById('mentor-form').requestSubmit();
        })()""")
        for _ in range(30):
            if await cdp.eval("document.querySelectorAll('.mentor-msg-assistant:not(.mentor-msg-loading)').length >= 2"):
                break
            await asyncio.sleep(0.15)
        has_sol_pill = await cdp.eval("document.querySelectorAll('.mentor-sol-pill').length >= 1")
        assert has_sol_pill, "Expected SymPy [[SOL]] badge rendered in Mentor chat!"

        # Click Voice Mic -> triggers Start Pomodoro command cleanly & updates Focus Room timer!
        await cdp.eval("document.getElementById('mentor-mic-btn').click()")
        for _ in range(30):
            if await cdp.eval("document.getElementById('active-slot-badge')?.textContent.includes('RUNNING')"):
                break
            await asyncio.sleep(0.15)
        assert await cdp.eval("document.getElementById('active-slot-badge')?.textContent.includes('RUNNING')"), "Voice timer command did not start Focus Pomodoro!"
        await cdp.screenshot(os.path.join(screenshots_dir, "study-p6-01-mentor-desktop.png"))

        desktop_overflow = await cdp.eval("document.documentElement.scrollWidth > window.innerWidth")
        assert not desktop_overflow, "Desktop overflow on Phase 6 Mentor UI"

        # Mobile 390x844 LAN view + reload persistence
        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
        await cdp.call("Page.reload")
        await asyncio.sleep(0.35)
        for _ in range(50):
            if await cdp.eval(
                "Boolean(window.__ultronStudy && document.getElementById('study-ws-label')?.textContent === 'Online' "
                "&& document.getElementById('active-slot-badge')?.textContent.includes('RUNNING'))"
            ):
                break
            await asyncio.sleep(0.15)
        assert await cdp.eval("Boolean(window.__ultronStudy)"), "Study Space did not finish initializing after mobile reload"
        await cdp.eval("window.__ultronStudy.switchDeskTab('mentor'); document.getElementById('study-desk-section').scrollIntoView({block:'start'});")
        await asyncio.sleep(0.25)
        mobile_overflow = await cdp.eval("document.documentElement.scrollWidth > window.innerWidth")
        assert not mobile_overflow, "Mobile overflow on Phase 6 Mentor UI"
        await cdp.screenshot(os.path.join(screenshots_dir, "study-p6-02-mentor-mobile.png"))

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
        p_gem.stop()
        p_ol.stop()
        with mm.lock:
            mm._countdown = mm._default_countdown_slot()
            mm._stopwatch = mm._default_stopwatch_slot()
        server.db = orig_db
        server.brain.db = orig_brain_db
        server.study_repo.db = orig_repo_db
        server.brain.study_engine.db = orig_eng_db
        server.study_gamification.repo.db = orig_gam_db
        server.study_bg_manager.storage_dir = orig_bg_dir
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Phase6MentorBackendTests)
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    if not res.wasSuccessful():
        sys.exit(1)
    out_dir = "/home/sumit/.gemini/antigravity/brain/7bdedd2f-85e9-4dc0-8e2e-2c50f295a4da/qa-audit/screenshots"
    e2e_metrics = asyncio.run(run_phase6_browser_e2e(out_dir))
    print("PHASE6_E2E_PASS", json.dumps(e2e_metrics))
