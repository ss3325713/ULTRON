"""Phase 5 Study Analytics, Goals, Streaks & Achievements API/Unit + Chrome CDP E2E Suite.

Tests cleanly in isolated temporary SQLite databases & temp background folders
(never modifies data/ultron_memory.db or data/study_backgrounds/):
  1. Dense zero-filled calendar_days for ?days=7, 14, 30 & cold ?days=7 weekly_summary delta accuracy
  2. Overlap-safe interval union merge for simultaneous Countdown + Stopwatch sessions while
     preserving individual countdown/stopwatch totals
  3. Subject breakdown enrichment (color_hex, target_weekly_min, total_minutes, avg_focus_score)
     without SQL join row duplication
  4. PUT /api/study/goals bounds (10..720 -> 422), 401 unauthenticated guard, recomputed
     today goal_met, streak updates, and achievement progress/unlocks (first_session,
     deep_hour, journal_five)
  5. Live Headless Chrome CDP E2E over local LAN HTTPS URL at Desktop 1280x900 + Mobile 390x844:
     KPIs, inline <svg> bar chart + goal line, consistency heatmap tiles, subject swatches,
     achievements cards, 7d/14d/30d range switcher with preserveRange across manual session
     refresh, daily goal update -> Focus Room HUD sync + Page.reload persistence, zero
     console/JS/HTTP>=400 errors, zero horizontal overflow, and screenshots.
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


def day_timestamp(days_ago: int, hour: int = 10, minute: int = 0) -> float:
    target_date = datetime.now().date() - timedelta(days=days_ago)
    dt = datetime(target_date.year, target_date.month, target_date.day, hour, minute, 0)
    return dt.timestamp()


class Phase5AnalyticsBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="ultron_p5_api_")
        self.db_path = os.path.join(self.tmp_dir, "p5_api.db")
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

    def test_calendar_days_weekly_delta_overlap_merge_and_subject_breakdown(self):
        repo = self.server.study_repo
        phys = repo.create_subject("Physics", color_hex="#4a90d9", target_weekly_min=300)
        math = repo.create_subject("Mathematics", color_hex="#d96b43", target_weekly_min=420)

        # Pick safe within-day timestamp for today (00:05 if hour >= 1 else yesterday 10:00 for overlap)
        now_dt = datetime.now()
        if now_dt.hour >= 1:
            t_today_cd = day_timestamp(0, hour=0, minute=5)
        else:
            t_today_cd = now_dt.timestamp() - 25 * 60.0

        # Today: overlapping Countdown [0, +30m] and Stopwatch [+15m, +45m] -> union = 45.0m!
        # Wait: ensure both intervals stay in today's local date even near midnight
        today_str = now_dt.date().isoformat()
        if datetime.fromtimestamp(t_today_cd).date().isoformat() != today_str:
            t_today_cd = day_timestamp(0, hour=0, minute=5)

        repo.record_session(
            commit_id="p5_cd_today",
            start_time=t_today_cd,
            end_time=t_today_cd + 30 * 60.0,
            subject="Physics",
            subject_id=phys["id"],
            timer_mode="countdown",
            focus_score=90.0,
        )
        repo.record_session(
            commit_id="p5_sw_today",
            start_time=t_today_cd + 15 * 60.0,
            end_time=t_today_cd + 45 * 60.0,
            subject="Physics",
            subject_id=phys["id"],
            timer_mode="stopwatch",
            focus_score=80.0,
        )

        # Day -2 (inside current 7d window): 25m Mathematics
        t_d2 = day_timestamp(2, hour=14, minute=0)
        repo.record_session(
            commit_id="p5_d2_math",
            start_time=t_d2,
            end_time=t_d2 + 25 * 60.0,
            subject="Mathematics",
            subject_id=math["id"],
            timer_mode="countdown",
            focus_score=95.0,
        )

        # Day -8 & Day -10 (inside previous 7d window: days 7..13 ago): 30m + 20m = 50m
        t_d8 = day_timestamp(8, hour=11, minute=0)
        repo.record_session(
            commit_id="p5_d8_math",
            start_time=t_d8,
            end_time=t_d8 + 30 * 60.0,
            subject="Mathematics",
            subject_id=math["id"],
            timer_mode="countdown",
            focus_score=85.0,
        )
        t_d10 = day_timestamp(10, hour=16, minute=0)
        repo.record_session(
            commit_id="p5_d10_phys",
            start_time=t_d10,
            end_time=t_d10 + 20 * 60.0,
            subject="Physics",
            subject_id=phys["id"],
            timer_mode="stopwatch",
            focus_score=100.0,
        )

        # Day -20 (outside 14d, inside 30d): 40m Physics
        t_d20 = day_timestamp(20, hour=9, minute=30)
        repo.record_session(
            commit_id="p5_d20_phys",
            start_time=t_d20,
            end_time=t_d20 + 40 * 60.0,
            subject="Physics",
            subject_id=phys["id"],
            timer_mode="countdown",
            focus_score=90.0,
        )

        with TestClient(self.server.app, base_url="https://127.0.0.1:8443", client=("127.0.0.1", 52100)) as c:
            self.assertEqual(c.get("/study").status_code, 200)
            # 1. Cold query with ?days=7 MUST still compute accurate current_7d vs previous_7d delta!
            t0 = time.perf_counter()
            r7 = c.get("/api/study/analytics?days=7")
            cold_7d_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(r7.status_code, 200)
            ov7 = r7.json()
            self.assertEqual(ov7["range_days"], 7)
            self.assertEqual(len(ov7["calendar_days"]), 7)
            expected_7_keys = [
                (now_dt.date() - timedelta(days=d)).isoformat() for d in range(6, -1, -1)
            ]
            self.assertEqual([d["day_key"] for d in ov7["calendar_days"]], expected_7_keys)
            # Zero-filled days (e.g. day -1) must be present with 0.0
            d1_entry = [d for d in ov7["calendar_days"] if d["day_key"] == (now_dt.date() - timedelta(days=1)).isoformat()][0]
            self.assertEqual(d1_entry["merged_active_minutes"], 0.0)
            self.assertEqual(d1_entry["sessions_count"], 0)

            # Verify overlap-safe merge on today: 30m CD + 30m SW overlapping 15m => 45.0m merged!
            today_entry = ov7["calendar_days"][-1]
            self.assertAlmostEqual(today_entry["countdown_minutes"], 30.0, places=2)
            self.assertAlmostEqual(today_entry["stopwatch_minutes"], 30.0, places=2)
            self.assertAlmostEqual(today_entry["merged_active_minutes"], 45.0, places=2)

            # Verify cold ?days=7 weekly_summary: current 7d = 45 + 25 = 70.0; previous 7d = 30 + 20 = 50.0; delta = +20.0
            ws = ov7["weekly_summary"]
            self.assertAlmostEqual(ws["current_7d_minutes"], 70.0, places=2)
            self.assertAlmostEqual(ws["previous_7d_minutes"], 50.0, places=2)
            self.assertAlmostEqual(ws["delta_minutes"], 20.0, places=2)

            # 2. Verify ?days=14 & ?days=30 dense zero-filled series
            r14 = c.get("/api/study/analytics?days=14")
            self.assertEqual(r14.status_code, 200)
            ov14 = r14.json()
            self.assertEqual(len(ov14["calendar_days"]), 14)
            self.assertAlmostEqual(ov14["totals"]["merged_active_minutes"], 120.0, places=2)
            self.assertAlmostEqual(ov14["totals"]["countdown_minutes"], 85.0, places=2)
            self.assertAlmostEqual(ov14["totals"]["stopwatch_minutes"], 50.0, places=2)

            t1 = time.perf_counter()
            r30 = c.get("/api/study/analytics?days=30")
            warm_30d_ms = (time.perf_counter() - t1) * 1000.0
            self.assertEqual(r30.status_code, 200)
            ov30 = r30.json()
            self.assertEqual(len(ov30["calendar_days"]), 30)
            self.assertAlmostEqual(ov30["totals"]["merged_active_minutes"], 160.0, places=2)

            # 3. Verify subject_breakdown includes color_hex, target_weekly_min, total_minutes, avg_focus_score without duplication
            sb = ov30["subject_breakdown"]
            self.assertEqual(len(sb), 2, f"Expected 2 unique subjects in breakdown, got {sb}")
            by_subj = {row["subject"]: row for row in sb}
            self.assertIn("Physics", by_subj)
            self.assertIn("Mathematics", by_subj)

            p_row = by_subj["Physics"]
            self.assertEqual(p_row["color_hex"], "#4a90d9")
            self.assertEqual(p_row["target_weekly_min"], 300)
            self.assertEqual(p_row["sessions_count"], 4)
            self.assertAlmostEqual(p_row["countdown_minutes"], 70.0, places=2)
            self.assertAlmostEqual(p_row["stopwatch_minutes"], 50.0, places=2)
            self.assertAlmostEqual(p_row["total_minutes"], 120.0, places=2)
            # Focus scores: 90, 80, 100, 90 -> avg = 90.0
            self.assertAlmostEqual(p_row["avg_focus_score"], 90.0, places=1)

            m_row = by_subj["Mathematics"]
            self.assertEqual(m_row["color_hex"], "#d96b43")
            self.assertEqual(m_row["target_weekly_min"], 420)
            self.assertEqual(m_row["sessions_count"], 2)
            self.assertAlmostEqual(m_row["total_minutes"], 55.0, places=2)
            self.assertAlmostEqual(m_row["avg_focus_score"], 90.0, places=1)

            print(f"[Phase 5 API Bench] cold_7d_ms={cold_7d_ms:.1f}ms warm_30d_ms={warm_30d_ms:.1f}ms")

    def test_goals_bounds_auth_streak_and_achievements_unlock(self):
        repo = self.server.study_repo

        # 1. Verify 401 unauthenticated on LAN for analytics/goals/achievements
        with patch.object(self.server, "ALLOW_LAN_ACCESS", True), patch.object(
            self.server, "_get_allowed_hostnames", return_value={"192.168.31.8", "localhost", "127.0.0.1"}
        ):
            with TestClient(self.server.app, base_url="https://192.168.31.8:8443", client=("192.168.31.42", 52101)) as anon:
                for method, path, kwargs in [
                    ("GET", "/api/study/analytics", {}),
                    ("GET", "/api/study/goals", {}),
                    ("PUT", "/api/study/goals", {"json": {"daily_target_minutes": 45}}),
                    ("GET", "/api/study/achievements", {}),
                ]:
                    resp = anon.request(method, path, **kwargs)
                    self.assertEqual(resp.status_code, 401, f"Expected 401 for unauthed {method} {path}, got {resp.status_code}")

        # Seed yesterday with 130m (meets default 120m goal -> streak=1) and today with 50m (below 120m)
        t_yest = day_timestamp(1, hour=10, minute=0)
        repo.record_session(
            commit_id="p5_yest_130",
            start_time=t_yest,
            end_time=t_yest + 130 * 60.0,
            subject="Physics",
            timer_mode="countdown",
        )
        t_today = day_timestamp(0, hour=0, minute=5) if datetime.now().hour >= 1 else datetime.now().timestamp() - 50 * 60.0
        if datetime.fromtimestamp(t_today).date() != datetime.now().date():
            t_today = day_timestamp(0, hour=0, minute=5)
        repo.record_session(
            commit_id="p5_today_50",
            start_time=t_today,
            end_time=t_today + 50 * 60.0,
            subject="Physics",
            timer_mode="countdown",
        )

        with TestClient(self.server.app, base_url="https://127.0.0.1:8443", client=("127.0.0.1", 52102)) as c:
            self.assertEqual(c.get("/study").status_code, 200)
            # 2. Enforce 10..720 bounds (422 out of range)
            for bad_val in (9, 0, -10, 721, 1000):
                bad_res = c.put("/api/study/goals", json={"daily_target_minutes": bad_val})
                self.assertEqual(bad_res.status_code, 422, f"Expected 422 for target={bad_val}, got {bad_res.status_code}")

            init_ov = c.get("/api/study/analytics").json()
            self.assertEqual(init_ov["daily_goal_minutes"], 120)
            self.assertFalse(init_ov["today_goal_met"])
            self.assertEqual(init_ov["streak"]["current_streak_days"], 1)

            # Check initial achievements: first_session unlocked, deep_hour unlocked (yesterday=130m >= 60m),
            # Wait: let's also verify deep_hour threshold progression cleanly by testing a fresh 50m -> 65m case below;
            # here check journal_five is locked with progress 0.
            ach_map = {a["code"]: a for a in init_ov["achievements"]}
            self.assertIsNotNone(ach_map["first_session"]["unlocked_at"])
            self.assertGreaterEqual(ach_map["first_session"]["progress_value"], 1.0)
            self.assertIsNotNone(ach_map["deep_hour"]["unlocked_at"])
            self.assertIsNone(ach_map["journal_five"]["unlocked_at"])
            self.assertEqual(ach_map["journal_five"]["progress_value"], 0.0)

            # 3. PUT /api/study/goals -> 45m recomputes today's goal_met=True & streak becomes 2
            t0 = time.perf_counter()
            upd = c.put("/api/study/goals", json={"daily_target_minutes": 45})
            goal_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(upd.status_code, 200)
            ov_after = upd.json()["overview"]
            self.assertEqual(ov_after["daily_goal_minutes"], 45)
            self.assertTrue(ov_after["today_goal_met"])
            self.assertEqual(ov_after["streak"]["current_streak_days"], 2)
            self.assertEqual(ov_after["streak"]["best_streak_days"], 2)

            # Verify /api/study/goals reflects 45
            goals = c.get("/api/study/goals").json()["goals"]
            daily = [g for g in goals if g["scope"] == "daily" and g["subject_id"] is None][0]
            self.assertEqual(daily["target_minutes"], 45)

            # 4. Verify journal_five progress (2/5 locked -> 5/5 unlocked)
            for idx in range(2):
                c.post("/api/study/journal", json={"summary": f"Reflection pass {idx + 1}", "confidence": 4})
            ach_mid = {a["code"]: a for a in c.get("/api/study/achievements").json()["achievements"]}
            self.assertEqual(ach_mid["journal_five"]["progress_value"], 2.0)
            self.assertIsNone(ach_mid["journal_five"]["unlocked_at"])

            for idx in range(2, 5):
                c.post("/api/study/journal", json={"summary": f"Reflection pass {idx + 1}", "confidence": 5})
            ach_done = {a["code"]: a for a in c.get("/api/study/achievements").json()["achievements"]}
            self.assertEqual(ach_done["journal_five"]["progress_value"], 5.0)
            self.assertIsNotNone(ach_done["journal_five"]["unlocked_at"])
            print(f"[Phase 5 Goal Bench] put_goals_ms={goal_ms:.1f}ms")

    def test_deep_hour_progress_and_unlock_transition(self):
        repo = self.server.study_repo
        t0 = day_timestamp(0, hour=0, minute=5) if datetime.now().hour >= 1 else datetime.now().timestamp() - 50 * 60.0
        if datetime.fromtimestamp(t0).date() != datetime.now().date():
            t0 = day_timestamp(0, hour=0, minute=5)

        repo.record_session(
            commit_id="p5_dh_40",
            start_time=t0,
            end_time=t0 + 40 * 60.0,
            subject="Biology",
            timer_mode="countdown",
        )
        ach_before = {a["code"]: a for a in repo.evaluate_achievements()}
        self.assertEqual(ach_before["deep_hour"]["progress_value"], 40.0)
        self.assertIsNone(ach_before["deep_hour"]["unlocked_at"])

        # Add non-overlapping 25m on same day -> merged = 65m >= 60m -> deep_hour unlocks!
        repo.record_session(
            commit_id="p5_dh_25",
            start_time=t0 + 45 * 60.0,
            end_time=t0 + 70 * 60.0,
            subject="Biology",
            timer_mode="stopwatch",
        )
        ach_after = {a["code"]: a for a in repo.evaluate_achievements()}
        self.assertGreaterEqual(ach_after["deep_hour"]["progress_value"], 60.0)
        self.assertIsNotNone(ach_after["deep_hour"]["unlocked_at"])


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


def seed_phase5_demo_data(study_repo):
    astro = study_repo.create_subject("Astrophysics", color_hex="#4f9da6", target_weekly_min=300)
    linalg = study_repo.create_subject("Linear Algebra", color_hex="#d99b43", target_weekly_min=240)

    # Today: 30m Countdown + overlapping 30m Stopwatch (+10m offset) => 30m CD, 30m SW, 40m merged
    t_today = day_timestamp(0, hour=0, minute=5) if datetime.now().hour >= 1 else datetime.now().timestamp() - 45 * 60.0
    if datetime.fromtimestamp(t_today).date() != datetime.now().date():
        t_today = day_timestamp(0, hour=0, minute=5)

    study_repo.record_session(
        commit_id="p5_e2e_today_cd",
        start_time=t_today,
        end_time=t_today + 30 * 60.0,
        subject="Astrophysics",
        subject_id=astro["id"],
        topic_text="Stellar Nucleosynthesis",
        timer_mode="countdown",
        focus_score=94.0,
    )
    study_repo.record_session(
        commit_id="p5_e2e_today_sw",
        start_time=t_today + 10 * 60.0,
        end_time=t_today + 40 * 60.0,
        subject="Linear Algebra",
        subject_id=linalg["id"],
        topic_text="Singular Value Decomposition",
        timer_mode="stopwatch",
        focus_score=90.0,
    )

    # Day -1: 130m (meets default 120m goal & unlocks deep_hour)
    t_d1 = day_timestamp(1, hour=14, minute=0)
    study_repo.record_session(
        commit_id="p5_e2e_d1",
        start_time=t_d1,
        end_time=t_d1 + 130 * 60.0,
        subject="Astrophysics",
        subject_id=astro["id"],
        topic_text="Radiative Transfer",
        timer_mode="countdown",
        focus_score=96.0,
    )

    # Day -3: 65m Linear Algebra
    t_d3 = day_timestamp(3, hour=16, minute=0)
    study_repo.record_session(
        commit_id="p5_e2e_d3",
        start_time=t_d3,
        end_time=t_d3 + 65 * 60.0,
        subject="Linear Algebra",
        subject_id=linalg["id"],
        topic_text="Spectral Theorem",
        timer_mode="stopwatch",
        focus_score=88.0,
    )

    # Day -9 (prior 7d window): 55m Astrophysics
    t_d9 = day_timestamp(9, hour=11, minute=0)
    study_repo.record_session(
        commit_id="p5_e2e_d9",
        start_time=t_d9,
        end_time=t_d9 + 55 * 60.0,
        subject="Astrophysics",
        subject_id=astro["id"],
        topic_text="Keplerian Orbits",
        timer_mode="countdown",
        focus_score=92.0,
    )

    # Day -18 (30d window): 50m Linear Algebra
    t_d18 = day_timestamp(18, hour=15, minute=0)
    study_repo.record_session(
        commit_id="p5_e2e_d18",
        start_time=t_d18,
        end_time=t_d18 + 50 * 60.0,
        subject="Linear Algebra",
        subject_id=linalg["id"],
        topic_text="Eigenbasis Diagonalization",
        timer_mode="countdown",
        focus_score=91.0,
    )

    # Seed 2 journal entries so Reflective Chronicler shows partial progress (2 / 5)
    study_repo.create_journal_entry(
        summary="Derived Saha ionization equilibrium.",
        subject_id=astro["id"],
        topic_text="Stellar Atmospheres",
        confidence=4,
    )
    study_repo.create_journal_entry(
        summary="Proved orthogonal diagonalizability of symmetric matrices.",
        subject_id=linalg["id"],
        topic_text="Spectral Theorem",
        confidence=5,
    )


async def run_phase5_browser_e2e(screenshots_dir: str):
    tmp_dir = tempfile.mkdtemp(prefix="ultron_p5_cdp_")
    chrome_profile = os.path.join(tmp_dir, "chrome-profile")
    bg_dir = os.path.join(tmp_dir, "bgs")
    db_path = os.path.join(tmp_dir, "p5_cdp.db")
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
    seed_phase5_demo_data(server.study_repo)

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
            if await cdp.eval(
                "document.getElementById('study-ws-label')?.textContent === 'Online' "
                "&& document.querySelectorAll('#analytics-kpi-grid .kpi-card').length === 5"
            ):
                break
            await asyncio.sleep(0.15)

        # Open Analytics & Goals tab
        await cdp.eval("document.querySelector('[data-desk-tab=\"analytics\"]').click()")
        await cdp.eval("document.getElementById('study-desk-section').scrollIntoView({block:'start'})")
        await asyncio.sleep(0.25)

        # 1. Verify KPIs, inline <svg> chart + goal line, heatmap tiles, subject swatches, achievements
        ui_check = await cdp.eval("""(() => {
            const kpis = document.querySelectorAll('#analytics-kpi-grid .kpi-card').length;
            const svg = document.querySelector('#analytics-daily-chart svg.analytics-svg');
            const bars = svg ? svg.querySelectorAll('.svg-bar-met, .svg-bar-brass').length : 0;
            const goalLine = svg ? Boolean(svg.querySelector('.svg-goal-line')) : false;
            const goalLabel = svg ? (svg.querySelector('.svg-goal-label')?.textContent || '') : '';
            const tiles = document.querySelectorAll('#analytics-consistency-grid .consistency-tile').length;
            const subjCards = document.querySelectorAll('#analytics-subjects-list .analytics-subject-card').length;
            const swatches = document.querySelectorAll('#analytics-subjects-list .color-swatch-dot').length;
            const subjTxt = document.getElementById('analytics-subjects-list')?.innerText || '';
            const achCards = document.querySelectorAll('#analytics-achievements-list .achievement-card').length;
            const achBadge = document.getElementById('analytics-achievements-badge')?.textContent || '';
            return { kpis, hasSvg: Boolean(svg), bars, goalLine, goalLabel, tiles, subjCards, swatches, subjTxt, achCards, achBadge };
        })()""")
        assert ui_check["kpis"] == 5, f"Expected 5 KPI cards: {ui_check}"
        assert ui_check["hasSvg"] and ui_check["bars"] >= 4 and ui_check["goalLine"], f"SVG chart incomplete: {ui_check}"
        assert "120m" in ui_check["goalLabel"], f"Expected 120m goal label: {ui_check}"
        assert ui_check["tiles"] == 30, f"Expected 30 heatmap tiles on default 30d: {ui_check}"
        assert ui_check["subjCards"] == 2 and ui_check["swatches"] == 2, f"Expected 2 subject cards with swatches: {ui_check}"
        assert "Astrophysics" in ui_check["subjTxt"] and "Linear Algebra" in ui_check["subjTxt"], f"Missing subjects: {ui_check}"
        assert ui_check["achCards"] == 6 and "Unlocked" in ui_check["achBadge"], f"Achievements render error: {ui_check}"

        await cdp.screenshot(os.path.join(screenshots_dir, "study-p5-01-analytics-desktop.png"))

        # 2. Range Switcher 14 Days -> 30 Days -> 7 Days + preserveRange across manual session refresh
        await cdp.eval("document.querySelector('[data-analytics-days=\"14\"]').click()")
        for _ in range(25):
            if await cdp.eval(
                "document.querySelectorAll('#analytics-consistency-grid .consistency-tile').length === 14 "
                "&& document.getElementById('analytics-kpi-grid').textContent.includes('Merged Active (14d)')"
            ):
                break
            await asyncio.sleep(0.1)
        assert await cdp.eval(
            "document.querySelectorAll('#analytics-consistency-grid .consistency-tile').length === 14 "
            "&& document.getElementById('analytics-kpi-grid').textContent.includes('Merged Active (14d)')"
        ), "14d range failed"

        await cdp.eval("document.querySelector('[data-analytics-days=\"30\"]').click()")
        for _ in range(25):
            if await cdp.eval(
                "document.querySelectorAll('#analytics-consistency-grid .consistency-tile').length === 30 "
                "&& document.getElementById('analytics-kpi-grid').textContent.includes('Merged Active (30d)')"
            ):
                break
            await asyncio.sleep(0.1)
        assert await cdp.eval(
            "document.querySelectorAll('#analytics-consistency-grid .consistency-tile').length === 30 "
            "&& document.getElementById('analytics-kpi-grid').textContent.includes('Merged Active (30d)')"
        ), "30d range failed"

        await cdp.eval("document.querySelector('[data-analytics-days=\"7\"]').click()")
        for _ in range(25):
            if await cdp.eval(
                "document.querySelectorAll('#analytics-consistency-grid .consistency-tile').length === 7 "
                "&& document.getElementById('analytics-kpi-grid').textContent.includes('Merged Active (7d)')"
            ):
                break
            await asyncio.sleep(0.1)
        assert await cdp.eval(
            "document.querySelectorAll('#analytics-consistency-grid .consistency-tile').length === 7 "
            "&& document.getElementById('analytics-kpi-grid').textContent.includes('Merged Active (7d)')"
        ), "7d range failed"

        # Log a manual session (which triggers refreshDashboard -> applyOverview(dash.overview, {preserveRange: true}))
        # and verify 7 Days stays active!
        await cdp.eval("window.__ultronStudy.switchDeskTab('journal')")
        await cdp.eval("""(() => {
            document.getElementById('man-sess-subj').value = 'Astrophysics';
            document.getElementById('man-sess-topic').value = 'Pulsar Timing';
            document.getElementById('man-sess-minutes').value = '15';
            document.getElementById('manual-session-form').requestSubmit();
        })()""")
        for _ in range(35):
            if await cdp.eval(
                "document.getElementById('recent-sessions-list').textContent.includes('Pulsar Timing') "
                "&& Number(document.getElementById('today-merged-text').textContent) >= 55.0"
            ):
                break
            await asyncio.sleep(0.1)

        await cdp.eval("window.__ultronStudy.switchDeskTab('analytics')")
        for _ in range(30):
            if await cdp.eval(
                "document.querySelector('[data-analytics-days=\"7\"]').classList.contains('active') "
                "&& document.querySelectorAll('#analytics-consistency-grid .consistency-tile').length === 7 "
                "&& document.getElementById('analytics-kpi-grid').textContent.includes('Merged Active (7d)')"
            ):
                break
            await asyncio.sleep(0.1)
        preserve_ok = await cdp.eval(
            "document.querySelector('[data-analytics-days=\"7\"]').classList.contains('active') "
            "&& document.querySelector('[data-analytics-days=\"7\"]').getAttribute('aria-pressed') === 'true' "
            "&& document.querySelectorAll('#analytics-consistency-grid .consistency-tile').length === 7 "
            "&& document.getElementById('analytics-kpi-grid').textContent.includes('Merged Active (7d)')"
        )
        assert preserve_ok, "preserveRange did not keep 7 Days active across dashboard refresh after manual session!"

        # 3. Daily Goal update in UI -> Focus Room HUD sync + Page.reload persistence
        await cdp.eval("""(() => {
            const inp = document.getElementById('goal-target-input');
            inp.value = '45';
            document.getElementById('goal-update-form').requestSubmit();
        })()""")
        for _ in range(30):
            if await cdp.eval(
                "document.getElementById('today-goal-text').textContent === '45' "
                "&& document.getElementById('analytics-chart-meta').textContent.includes('45m goal')"
            ):
                break
            await asyncio.sleep(0.1)
        hud_after_goal = await cdp.eval("""(() => ({
            goalText: document.getElementById('today-goal-text').textContent,
            fillWidth: document.getElementById('today-goal-fill').style.width,
            streakText: document.getElementById('streak-days-text').textContent,
            chartMeta: document.getElementById('analytics-chart-meta').textContent,
            active7d: document.querySelector('[data-analytics-days="7"]').classList.contains('active'),
        }))()""")
        assert hud_after_goal["goalText"] == "45", f"Expected #today-goal-text === '45': {hud_after_goal}"
        assert hud_after_goal["fillWidth"] == "100%", f"Expected #today-goal-fill === '100%': {hud_after_goal}"
        assert hud_after_goal["active7d"], f"Expected 7d to stay active after goal update: {hud_after_goal}"

        desktop_overflow = await cdp.eval("document.documentElement.scrollWidth > window.innerWidth")
        assert not desktop_overflow, "Desktop 1280x900 horizontal overflow detected!"

        # Reload via Page.reload and verify goal persistence
        await cdp.eval("window.__beforeReload = true")
        await cdp.call("Page.reload", {"ignoreCache": True})
        for _ in range(50):
            try:
                if await cdp.eval(
                    "!window.__beforeReload && Boolean(window.__ultronStudy) "
                    "&& document.getElementById('study-ws-label')?.textContent === 'Online' "
                    "&& document.getElementById('today-goal-text')?.textContent === '45'"
                ):
                    break
            except RuntimeError:
                pass
            await asyncio.sleep(0.15)
        reload_check = await cdp.eval("""(() => ({
            goalText: document.getElementById('today-goal-text').textContent,
            fillWidth: document.getElementById('today-goal-fill').style.width,
            goalInput: document.getElementById('goal-target-input').value,
        }))()""")
        assert reload_check["goalText"] == "45" and reload_check["fillWidth"] == "100%" and reload_check["goalInput"] == "45", (
            f"Daily goal did not persist across Page.reload: {reload_check}"
        )

        # 4. Mobile 390x844 check with 7 Days active + screenshot
        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
        await cdp.eval("window.__beforeReload = true")
        await cdp.call("Page.reload", {"ignoreCache": True})
        for _ in range(50):
            try:
                if await cdp.eval(
                    "!window.__beforeReload && Boolean(window.__ultronStudy) "
                    "&& document.getElementById('study-ws-label')?.textContent === 'Online' "
                    "&& document.getElementById('today-goal-text')?.textContent === '45'"
                ):
                    break
            except RuntimeError:
                pass
            await asyncio.sleep(0.15)
        await cdp.eval("window.__ultronStudy.switchDeskTab('analytics')")
        await cdp.eval("document.querySelector('[data-analytics-days=\"7\"]').click()")
        for _ in range(25):
            if await cdp.eval("document.querySelectorAll('#analytics-consistency-grid .consistency-tile').length === 7"):
                break
            await asyncio.sleep(0.1)
        await cdp.eval("document.getElementById('study-desk-section').scrollIntoView({block:'start'})")
        await asyncio.sleep(0.25)

        mobile_overflow = await cdp.eval("document.documentElement.scrollWidth > window.innerWidth")
        assert not mobile_overflow, "Mobile 390x844 horizontal overflow detected!"
        await cdp.screenshot(os.path.join(screenshots_dir, "study-p5-02-analytics-7d-mobile.png"))

        assert not cdp.exceptions, f"JS exceptions: {cdp.exceptions}"
        assert not cdp.console_errors, f"Console errors: {cdp.console_errors}"
        assert not cdp.http_errors, f"Unexpected HTTP >= 400 errors: {cdp.http_errors}"

        return {
            "lan_url": f"https://{target_host}:{srv_port}/study",
            "desktop_overflow": desktop_overflow,
            "mobile_overflow": mobile_overflow,
            "console_errors": 0,
            "http_errors": 0,
            "goal_after_reload": reload_check["goalText"],
            "streak_after_goal": hud_after_goal["streakText"],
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
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Phase5AnalyticsBackendTests)
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    if not res.wasSuccessful():
        sys.exit(1)
    out_dir = "/home/sumit/.gemini/antigravity/brain/7bdedd2f-85e9-4dc0-8e2e-2c50f295a4da/qa-audit/screenshots"
    e2e_metrics = asyncio.run(run_phase5_browser_e2e(out_dir))
    print("PHASE5_E2E_PASS", json.dumps(e2e_metrics))
