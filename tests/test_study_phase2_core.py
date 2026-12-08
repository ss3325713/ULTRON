"""Phase 2 Core Study Engine QA Suite.

Tests unified ModeManager Countdown + Stopwatch, Pomodoro cycles, delayed ticks,
restart recovery, clock-jump safety, idempotent session commits, overlap analytics,
secure image upload/serving validation, auth protections on all /api/study/* routes,
WebSocket sync, and HP EliteBook latency benchmarks — isolated from live DB/storage.
"""

import base64
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from memory.db import MemoryDB
from memory.learner import ActivityLearner
from core.mode_manager import ModeManager
from study.repository import StudyRepository
from study.backgrounds import BackgroundManager
from study.gamification import GamificationService
from study.study_engine import StudyEngine


def make_png_bytes(width: int = 400, height: int = 300) -> bytes:
    img = np.zeros((height, width, 3), dtype=np.uint8)
    img[:, :, 0] = 45
    img[:, :, 1] = 80
    img[:, :, 2] = 140
    ok, enc = cv2.imencode(".png", img)
    assert ok
    return enc.tobytes()


def make_webp_bytes(width: int = 400, height: int = 300) -> bytes:
    img = np.full((height, width, 3), 90, dtype=np.uint8)
    ok, enc = cv2.imencode(".webp", img)
    assert ok
    return enc.tobytes()


def make_jpg_with_fake_exif(width: int = 400, height: int = 300) -> bytes:
    img = np.full((height, width, 3), 120, dtype=np.uint8)
    ok, enc = cv2.imencode(".jpg", img)
    assert ok
    raw = enc.tobytes()
    # Inject a mock APP1 Exif marker right after SOI (FF D8)
    exif_payload = b"Exif\x00\x00SECRET_GPS_COORD_DATA"
    seg_len = (len(exif_payload) + 2).to_bytes(2, "big")
    app1 = b"\xff\xe1" + seg_len + exif_payload
    return raw[:2] + app1 + raw[2:]


class StudyPhase2UnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="ultron_study_p2_")
        self.db_path = os.path.join(self.tmp_dir, "p2_test.db")
        self.bg_dir = Path(self.tmp_dir) / "study_backgrounds"
        self.db = MemoryDB(db_path=self.db_path)
        self.repo = StudyRepository(db=self.db)
        self.learner = ActivityLearner(self.db)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_countdown_stopwatch_independence_pomodoro_and_delayed_ticks(self):
        mm = ModeManager(self.db, self.learner, study_repo=self.repo)
        events = []
        mm.set_callbacks(on_state_broadcast=lambda p: events.append(p))

        # 1. Start Pomodoro (1m work, 1m short_break, 1m long_break, 2 cycles)
        s1 = mm.start_study_countdown(
            preset_key="custom",
            work_minutes=1,
            short_break_minutes=1,
            long_break_minutes=1,
            target_cycles=2,
            phase="work",
            subject="Calculus",
        )
        self.assertEqual(s1["countdown"]["status"], "running")
        self.assertEqual(s1["countdown"]["phase"], "work")
        self.assertEqual(s1["stopwatch"]["status"], "idle")

        # 2. Start independent Stopwatch simultaneously; must not pause or reset Countdown
        s2 = mm.start_study_stopwatch(subject="Calculus")
        self.assertEqual(s2["countdown"]["status"], "running")
        self.assertEqual(s2["stopwatch"]["status"], "running")

        # Pause/Resume + Lap on Stopwatch while Countdown continues untouched
        mm.control_study_stopwatch("lap", label="Problem 1")
        mm.control_study_stopwatch("pause")
        st_paused = mm.get_study_timers_state()
        self.assertEqual(st_paused["stopwatch"]["status"], "paused")
        self.assertEqual(len(st_paused["stopwatch"]["laps"]), 1)
        self.assertEqual(st_paused["countdown"]["status"], "running")

        mm.control_study_stopwatch("resume")
        # Pause & resume Countdown cleanly
        mm.control_study_countdown("pause")
        self.assertEqual(mm.get_study_timers_state()["countdown"]["status"], "paused")
        self.assertEqual(mm.get_study_timers_state()["stopwatch"]["status"], "running")
        mm.control_study_countdown("resume")

        # 3. Delayed server tick test: shift monotonic anchor back 62s -> single _tick_once() completes work phase 1 cleanly
        with mm.lock:
            mm._countdown["_last_resumed_mono"] -= 62.0
            mm._countdown["_session_started_epoch"] -= 62.0
            mm._stopwatch["_last_resumed_mono"] -= 62.0
            mm._stopwatch["_session_started_epoch"] -= 62.0
        mm._tick_once()

        after_tick = mm.get_study_timers_state()
        self.assertEqual(after_tick["countdown"]["phase"], "short_break")
        self.assertEqual(after_tick["countdown"]["cycle_index"], 1)
        self.assertEqual(after_tick["countdown"]["status"], "paused")
        self.assertGreaterEqual(after_tick["stopwatch"]["elapsed_sec"], 61.5)
        self.assertTrue(any(e.get("type") == "study_phase_complete" for e in events))

        # Cycle 1 short_break -> skip -> work cycle 2 -> skip -> long_break -> skip -> work cycle 1
        mm.control_study_countdown("skip_phase")
        self.assertEqual(mm.get_study_timers_state()["countdown"]["phase"], "work")
        self.assertEqual(mm.get_study_timers_state()["countdown"]["cycle_index"], 2)
        mm.control_study_countdown("skip_phase")
        self.assertEqual(mm.get_study_timers_state()["countdown"]["phase"], "long_break")
        mm.control_study_countdown("skip_phase")
        self.assertEqual(mm.get_study_timers_state()["countdown"]["phase"], "work")
        self.assertEqual(mm.get_study_timers_state()["countdown"]["cycle_index"], 1)

        # Verify Companion Hub set_mode / start_timer compatibility preserved
        ms = mm.set_mode("study", subject="Physics", duration_minutes=15)
        self.assertEqual(ms["mode"], "study")
        self.assertTrue(ms["study_timer"]["active"])
        self.assertEqual(mm.get_study_timers_state()["stopwatch"]["status"], "running")

    def test_restart_recovery_overdue_completion_and_clock_jump_protection(self):
        # Case A: Running stopwatch + running countdown survive restart cleanly
        now = time.time()
        self.repo.save_timer_state(
            "stopwatch",
            {
                "status": "running",
                "accumulated_sec": 30.0,
                "last_resumed_epoch": now - 45.0,
                "subject": "Algorithms",
                "active_commit_id": "sw-recover-1",
                "laps": [{"index": 1, "total_sec": 15.0, "split_sec": 15.0}],
            },
        )
        # Overdue countdown (duration 60s, started 100s ago) should auto-commit idempotently & advance to short_break
        self.repo.save_timer_state(
            "countdown",
            {
                "status": "running",
                "phase": "work",
                "cycle_index": 1,
                "target_cycles": 4,
                "duration_sec": 60,
                "work_sec": 60,
                "short_break_sec": 300,
                "long_break_sec": 900,
                "accumulated_sec": 10.0,
                "last_resumed_epoch": now - 90.0,
                "subject": "Algorithms",
                "active_commit_id": "cd-overdue-1",
            },
        )

        mm_recovered = ModeManager(self.db, self.learner, study_repo=self.repo)
        st = mm_recovered.get_study_timers_state()
        self.assertEqual(st["stopwatch"]["status"], "running")
        self.assertGreaterEqual(st["stopwatch"]["elapsed_sec"], 74.0)
        self.assertEqual(st["countdown"]["phase"], "short_break")
        committed = self.repo.get_session_by_commit_id("cd-overdue-1")
        self.assertIsNotNone(committed)
        self.assertEqual(committed["timer_mode"], "countdown")

        # Case B: System clock moved backwards -> invalid recovery timestamp pauses safely without negative drift
        self.repo.save_timer_state(
            "stopwatch",
            {
                "status": "running",
                "accumulated_sec": 120.0,
                "last_resumed_epoch": time.time() + 7200.0,  # Clock in future vs system now!
                "subject": "Algorithms",
                "active_commit_id": "sw-clockjump",
            },
        )
        mm_jump = ModeManager(self.db, self.learner, study_repo=self.repo)
        st_jump = mm_jump.get_study_timers_state()
        self.assertEqual(st_jump["stopwatch"]["status"], "paused")
        self.assertFalse(st_jump["stopwatch"]["clock_valid"])
        self.assertEqual(st_jump["stopwatch"]["elapsed_sec"], 120.0)

    def test_background_validation_security_metadata_strip_and_traversal(self):
        from fastapi import HTTPException

        bgm = BackgroundManager(self.repo, storage_dir=self.bg_dir)

        # 1. Valid EXIF JPG -> strips secret EXIF bytes cleanly and stays outside static/
        jpg_raw = make_jpg_with_fake_exif()
        self.assertIn(b"SECRET_GPS_COORD_DATA", jpg_raw)
        saved_jpg = bgm.save_uploaded_image(jpg_raw, label="Library <script>Desk</script>")
        self.assertNotIn("<", saved_jpg["label"])
        resolved, mime = bgm.resolve_uploaded_file(saved_jpg["id"])
        self.assertEqual(mime, "image/jpeg")
        self.assertTrue(str(resolved).startswith(str(self.bg_dir)))
        self.assertNotIn("static", resolved.parts)
        disk_bytes = resolved.read_bytes()
        self.assertNotIn(b"SECRET_GPS_COORD_DATA", disk_bytes)

        # Valid PNG & WebP
        saved_png = bgm.save_uploaded_image(make_png_bytes(), label="PNG Desk")
        self.assertEqual(saved_png["mime_type"], "image/png")
        saved_webp = bgm.save_uploaded_image(make_webp_bytes(), label="WebP Desk")
        self.assertEqual(saved_webp["mime_type"], "image/webp")

        # 2. Reject SVG, fake HTML masquerading as image, too-small & too-large dimensions
        with self.assertRaises(HTTPException) as ctx_svg:
            bgm.save_uploaded_image(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>" * 6)
        self.assertEqual(ctx_svg.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx_small_dim:
            bgm.save_uploaded_image(make_png_bytes(width=100, height=100))
        self.assertEqual(ctx_small_dim.exception.status_code, 400)

        # Oversized > 5 MB
        with self.assertRaises(HTTPException) as ctx_big:
            bgm.save_uploaded_image(b"\xff\xd8\xff" + (b"\x00" * (5 * 1024 * 1024 + 10)))
        self.assertEqual(ctx_big.exception.status_code, 413)

        # Path traversal bg_id rejection
        for bad_id in ("../../.env", "a" * 31, "../cert.pem", "a" * 32 + "/../x"):
            with self.assertRaises(HTTPException) as ctx_pt:
                bgm.resolve_uploaded_file(bad_id)
            self.assertEqual(ctx_pt.exception.status_code, 404)


class StudyPhase2ServerAndAuthTests(unittest.TestCase):
    def test_all_study_api_routes_auth_upload_timers_and_ws_sync(self):
        from fastapi.testclient import TestClient
        import server

        tmp_dir = tempfile.mkdtemp(prefix="ultron_study_api_")
        tmp_db = MemoryDB(db_path=os.path.join(tmp_dir, "api_test.db"))
        tmp_repo = StudyRepository(db=tmp_db)
        tmp_learner = ActivityLearner(tmp_db)
        tmp_mm = ModeManager(tmp_db, tmp_learner, study_repo=tmp_repo)
        tmp_bgm = BackgroundManager(tmp_repo, storage_dir=Path(tmp_dir) / "bgs")
        tmp_gam = GamificationService(tmp_repo)
        tmp_se = StudyEngine(tmp_db)

        # Swap test router dependencies cleanly onto isolated app router OR patch server module refs safely
        orig_db = server.db
        orig_repo = server.study_repo
        orig_mm = server.brain.mode_manager
        orig_bgm = server.study_bg_manager
        orig_gam = server.study_gamification
        orig_se = server.brain.study_engine

        # Find study routes mounted on server.app and replace router temporarily via fresh router over server.app?
        # Even cleaner: build a FastAPI app reusing server.security_headers_middleware & server.require_auth & websocket_endpoint!
        from fastapi import FastAPI
        test_app = FastAPI()
        test_app.middleware("http")(server.security_headers_middleware)
        test_app.include_router(
            server.create_study_router(
                require_auth_dep=server.require_auth,
                mode_manager=tmp_mm,
                study_engine=tmp_se,
                repo=tmp_repo,
                bg_manager=tmp_bgm,
                gamification=tmp_gam,
            )
        )
        # Include login/index bootstrap + websocket_endpoint for full auth/WS parity testing
        test_app.add_api_route("/", server.get_index, methods=["GET"])
        test_app.add_api_route("/api/auth/login", server.auth_login_endpoint, methods=["POST"])
        test_app.add_api_route("/api/auth/pairing-code", server.create_pairing_code_endpoint, methods=["POST"], dependencies=[server.Depends(server.require_auth)])
        test_app.add_api_websocket_route("/ws", server.websocket_endpoint)

        try:
            server.db = tmp_db
            server.study_repo = tmp_repo
            server.brain.mode_manager = tmp_mm

            # 1. Verify authentication failures across ALL key protected /api/study/* endpoints
            protected_checks = [
                ("GET", "/api/study/dashboard"),
                ("GET", "/api/study/timers"),
                ("POST", "/api/study/timers/countdown/start"),
                ("POST", "/api/study/timers/stopwatch/start"),
                ("POST", "/api/study/timers/commit"),
                ("GET", "/api/study/backgrounds"),
                ("POST", "/api/study/backgrounds/upload"),
                ("PUT", "/api/study/backgrounds/preferences"),
                ("POST", "/api/study/backgrounds/reset"),
                ("GET", "/api/study/subjects"),
                ("GET", "/api/study/tasks"),
                ("GET", "/api/study/planner"),
                ("GET", "/api/study/journal"),
                ("GET", "/api/study/analytics"),
                ("GET", "/api/study/goals"),
                ("GET", "/api/study/achievements"),
            ]
            with TestClient(test_app, base_url="https://192.168.1.45:8443", client=("192.168.1.45", 55000)) as remote_anon:
                for method, url in protected_checks:
                    with patch.object(server, "ALLOW_LAN_ACCESS", True), patch.object(server, "_get_allowed_hostnames", return_value={"192.168.1.45", "localhost", "127.0.0.1"}):
                        r = remote_anon.request(method, url)
                        self.assertEqual(r.status_code, 401, f"Unauthed {method} {url} should return 401, got {r.status_code}")

            # Non-private public IP blocked 403
            with TestClient(test_app, base_url="https://127.0.0.1:8443", client=("8.8.8.8", 55000)) as pub_client:
                r_pub = pub_client.get("/api/study/dashboard")
                self.assertEqual(r_pub.status_code, 403)

            # 2. Authorized localhost session + WebSocket + Dual Timers + Idempotent Commit + Background Upload + Latency check
            with TestClient(test_app, base_url="https://127.0.0.1:8443", client=("127.0.0.1", 50001)) as client:
                self.assertEqual(client.get("/").status_code, 200)

                # WebSocket receives both mode_update and study_timer_update immediately on connect
                with client.websocket_connect("wss://127.0.0.1:8443/ws", cookies=dict(client.cookies)) as ws_conn:
                    m1 = json.loads(ws_conn.receive_text())
                    m2 = json.loads(ws_conn.receive_text())
                    self.assertEqual(m1["type"], "mode_update")
                    self.assertEqual(m2["type"], "study_timer_update")
                    self.assertIn("countdown", m2["timers"])
                    self.assertIn("stopwatch", m2["timers"])

                # Measure dashboard latency on HP EliteBook
                t0 = time.perf_counter()
                r_dash = client.get("/api/study/dashboard")
                dash_ms = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(r_dash.status_code, 200)
                self.assertLess(dash_ms, 500.0)

                # Simultaneous Countdown + Stopwatch HTTP flow & idempotent commit
                r_cd = client.post("/api/study/timers/countdown/start", json={"preset_key": "pomodoro_25_5", "subject": "Physics", "commit_id": "http-cd-1"})
                self.assertEqual(r_cd.status_code, 200)
                r_sw = client.post("/api/study/timers/stopwatch/start", json={"subject": "Physics", "commit_id": "http-sw-1"})
                self.assertEqual(r_sw.status_code, 200)

                # Simulate 120s elapsed on both overlapping slots
                with tmp_mm.lock:
                    tmp_mm._countdown["_last_resumed_mono"] -= 120.0
                    tmp_mm._countdown["_session_started_epoch"] -= 120.0
                    tmp_mm._stopwatch["_last_resumed_mono"] -= 120.0
                    tmp_mm._stopwatch["_session_started_epoch"] -= 120.0

                r_c1 = client.post("/api/study/timers/commit", json={"slot": "countdown", "commit_id": "http-cd-1", "reset_after": True})
                self.assertTrue(r_c1.json()["committed"])
                self.assertFalse(r_c1.json()["duplicate"])

                # Duplicate commit retry -> duplicate=True!
                r_c1_dup = client.post("/api/study/timers/commit", json={"slot": "countdown", "commit_id": "http-cd-1", "reset_after": True})
                self.assertTrue(r_c1_dup.json()["duplicate"])

                r_c2 = client.post("/api/study/timers/commit", json={"slot": "stopwatch", "commit_id": "http-sw-1", "reset_after": True})
                self.assertTrue(r_c2.json()["committed"])

                r_ana = client.get("/api/study/analytics?days=30")
                totals = r_ana.json()["totals"]
                self.assertGreaterEqual(totals["countdown_minutes"], 1.9)
                self.assertGreaterEqual(totals["stopwatch_minutes"], 1.9)
                # Overlapping 2m countdown + 2m stopwatch -> merged active minutes ~2.0m (NOT ~4.0m!)
                self.assertLess(totals["merged_active_minutes"], 2.5)

                # Upload PNG over raw binary endpoint -> retrieve securely with nosniff
                t_up = time.perf_counter()
                png_bytes = make_png_bytes(800, 600)
                r_up = client.post(
                    "/api/study/backgrounds/upload",
                    content=png_bytes,
                    headers={"Content-Type": "image/png", "X-Background-Label": "Mahogany Desk"},
                )
                up_ms = (time.perf_counter() - t_up) * 1000.0
                self.assertEqual(r_up.status_code, 200)
                bg_id = r_up.json()["background"]["id"]

                r_file = client.get(f"/api/study/backgrounds/file/{bg_id}")
                self.assertEqual(r_file.status_code, 200)
                self.assertEqual(r_file.headers.get("x-content-type-options"), "nosniff")

                # Update background prefs & verify persistence + reset
                r_pref = client.put("/api/study/backgrounds/preferences", json={"active_background_id": bg_id, "bg_fit": "contain", "bg_brightness": 0.8})
                self.assertEqual(r_pref.status_code, 200)
                self.assertEqual(r_pref.json()["preferences"]["bg_fit"], "contain")

                r_rst = client.post("/api/study/backgrounds/reset")
                self.assertEqual(r_rst.json()["preferences"]["active_background_id"], "builtin_library_lamp")

                # Reject oversized & HTML upload over HTTP
                r_html = client.post("/api/study/backgrounds/upload", content=b"<html><script>evil()</script></html>" * 10, headers={"Content-Type": "image/jpeg"})
                self.assertEqual(r_html.status_code, 400)

                r_trav = client.get("/api/study/backgrounds/file/..%2F..%2F.env")
                self.assertIn(r_trav.status_code, (400, 404))

                # Excess dimension > 4096 rejected cleanly
                huge_img = np.zeros((4200, 4200, 1), dtype=np.uint8)
                _, huge_png = cv2.imencode(".png", huge_img)
                r_huge = client.post("/api/study/backgrounds/upload", content=huge_png.tobytes(), headers={"Content-Type": "image/png"})
                self.assertEqual(r_huge.status_code, 400)

                print(f"\n[HP EliteBook Perf] dashboard_ms={dash_ms:.1f}ms | png_800x600_sanitize_upload_ms={up_ms:.1f}ms")
        finally:
            server.db = orig_db
            server.study_repo = orig_repo
            server.brain.mode_manager = orig_mm
            server.study_bg_manager = orig_bgm
            server.study_gamification = orig_gam
            server.brain.study_engine = orig_se
            shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
