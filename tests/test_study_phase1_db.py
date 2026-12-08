"""Phase 1 Database Hardening, Additive Migration & StudyRepository QA Tests.

Tests run exclusively against cloned temporary SQLite files so live DB stays untouched until verified.
"""

import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from memory.db import MemoryDB
from study.repository import StudyRepository, compute_merged_interval_minutes

PRE_MIGRATION_BACKUP = os.path.join(ROOT_DIR, "data", "backups", "ultron_memory_pre_study_phase1.db.bak")


class StudyPhase1DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="ultron_study_p1_")
        self.db_path = os.path.join(self.tmp_dir, "cloned_memory.db")
        if os.path.exists(PRE_MIGRATION_BACKUP):
            shutil.copy2(PRE_MIGRATION_BACKUP, self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_wal_pragmas_and_backup_integrity(self):
        db = MemoryDB(db_path=self.db_path)
        repo = StudyRepository(db=db)
        health = db.verify_integrity()
        self.assertTrue(health["ok"])
        self.assertEqual(health["journal_mode"].lower(), "wal")
        self.assertEqual(health["foreign_keys"], 1)
        self.assertEqual(health["busy_timeout"], 5000)
        self.assertGreaterEqual(health["user_version"], 1)

        bak_path = os.path.join(self.tmp_dir, "verified_bak.db")
        bak_res = db.create_backup(bak_path)
        self.assertTrue(bak_res["ok"])
        self.assertTrue(os.path.exists(bak_path))

        # Re-running migrations is strictly idempotent
        health2 = repo.apply_migrations()
        self.assertTrue(health2["ok"])

    def test_cloned_live_db_migration_preserves_all_existing_rows(self):
        if not os.path.exists(PRE_MIGRATION_BACKUP):
            self.skipTest("Pre-migration live backup not present")

        # Snapshot baseline table counts & first chat row before migration
        raw = sqlite3.connect(self.db_path)
        tables = [
            r[0]
            for r in raw.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence' ORDER BY name"
            ).fetchall()
        ]
        before_counts = {t: raw.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
        sample_chat = raw.execute("SELECT id, role, message FROM chat_history ORDER BY id ASC LIMIT 3").fetchall()
        user_profile_before = raw.execute("SELECT key, value FROM user_habits WHERE key != 'study_space_prefs' ORDER BY key ASC").fetchall()
        raw.close()

        db = MemoryDB(db_path=self.db_path)
        repo = StudyRepository(db=db)
        health = repo.apply_migrations()
        self.assertTrue(health["ok"])

        after = db._get_connection()
        try:
            for t, expected_cnt in before_counts.items():
                actual_cnt = after.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                if t == "user_habits":
                    self.assertEqual(actual_cnt, expected_cnt + 1)
                else:
                    self.assertEqual(actual_cnt, expected_cnt, f"Row count mismatch on {t}")
            after_sample = after.execute("SELECT id, role, message FROM chat_history ORDER BY id ASC LIMIT 3").fetchall()
            self.assertEqual([tuple(r) for r in after_sample], [tuple(r) for r in sample_chat])
            user_profile_after = after.execute("SELECT key, value FROM user_habits WHERE key != 'study_space_prefs' ORDER BY key ASC").fetchall()
            self.assertEqual([tuple(r) for r in user_profile_after], [tuple(r) for r in user_profile_before])
        finally:
            after.close()

    def test_idempotent_session_commit_and_overlap_interval_union(self):
        self.assertEqual(compute_merged_interval_minutes([(1000, 2500), (1600, 2800)]), 30.0)
        self.assertEqual(compute_merged_interval_minutes([(500, 400), (-1, 100)]), 0.0)

        db = MemoryDB(db_path=self.db_path)
        repo = StudyRepository(db=db)

        today_noon = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
        day_k = datetime.fromtimestamp(today_noon).strftime("%Y-%m-%d")

        # Record 25m countdown [12:00 -> 12:25]
        r1 = repo.record_session(
            commit_id="cd-100",
            start_time=today_noon,
            end_time=today_noon + 1500,
            subject="Physics",
            timer_mode="countdown",
            pomodoro_phase="work",
            pomodoro_cycle=1,
            target_minutes=25,
        )
        self.assertFalse(r1["duplicate"])

        # Retry with exact same commit_id must be rejected cleanly as duplicate
        r1_dup = repo.record_session(
            commit_id="cd-100",
            start_time=today_noon,
            end_time=today_noon + 1500,
            subject="Physics",
            timer_mode="countdown",
        )
        self.assertTrue(r1_dup["duplicate"])

        # Overlapping 20m stopwatch [12:10 -> 12:30]
        r2 = repo.record_session(
            commit_id="sw-200",
            start_time=today_noon + 600,
            end_time=today_noon + 1800,
            subject="Physics",
            timer_mode="stopwatch",
            target_minutes=0,
        )
        self.assertFalse(r2["duplicate"])

        rollups = {r["day_key"]: r for r in repo.get_daily_rollups(days=30)}
        today_r = rollups[day_k]
        # Both individual sessions kept: 25m countdown + 20m stopwatch = 2 sessions
        self.assertEqual(today_r["countdown_minutes"], 25.0)
        self.assertEqual(today_r["stopwatch_minutes"], 20.0)
        # Merged active study time does NOT double-count [12:10 -> 12:25]: union is 30.0 min
        self.assertEqual(today_r["merged_active_minutes"], 30.0)

    def test_crud_timer_state_backgrounds_streaks_and_wal_concurrency(self):
        db = MemoryDB(db_path=self.db_path)
        repo = StudyRepository(db=db)

        subj = repo.create_subject("Quantum Mechanics", color_hex="#d99b43", target_weekly_min=360)
        task = repo.create_task("Solve Griffiths Ch 2", subject_id=subj["id"], estimated_pomodoros=2, status="planned")
        self.assertEqual(task["status"], "planned")
        blk = repo.create_plan_block("2026-12-08", "Problem Set A", start_hhmm="18:00", duration_min=50, subject_id=subj["id"], task_id=task["id"])
        self.assertEqual(blk["duration_min"], 50)

        # Dual timer checkpoint persistence & independent slots
        repo.save_timer_state("countdown", {"status": "running", "duration_sec": 1500, "accumulated_sec": 120.5, "last_resumed_epoch": 1700000100.0, "subject_id": subj["id"], "task_id": task["id"]})
        repo.save_timer_state("stopwatch", {"status": "running", "accumulated_sec": 45.0, "last_resumed_epoch": 1700000150.0, "laps": [{"idx": 1, "sec": 20.0}]})
        cd = repo.get_timer_state("countdown")
        sw = repo.get_timer_state("stopwatch")
        self.assertEqual(cd["status"], "running")
        self.assertEqual(cd["accumulated_sec"], 120.5)
        self.assertEqual(sw["laps"], [{"idx": 1, "sec": 20.0}])

        # Background metadata & reset defaults
        bg = repo.register_background(
            bg_id="a" * 32,
            label="Desk Photo",
            stored_filename=("a" * 32) + ".jpg",
            mime_type="image/jpeg",
            width=1920,
            height=1080,
            size_bytes=204800,
            sha256="deadbeef",
        )
        self.assertEqual(bg["kind"], "uploaded")
        repo.update_prefs({"active_background_id": "a" * 32, "bg_brightness": 0.6})
        self.assertEqual(repo.get_prefs()["active_background_id"], "a" * 32)
        reset_p = repo.reset_background_prefs()
        self.assertEqual(reset_p["active_background_id"], "builtin_library_lamp")
        self.assertTrue(repo.delete_background("a" * 32))

        # 3-day goal streak unlocks streak_3 achievement
        now_noon = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
        for d_off in (0, 1, 2):
            base = (now_noon - timedelta(days=d_off)).timestamp()
            repo.record_session(
                commit_id=f"streak-day-{d_off}",
                start_time=base,
                end_time=base + 7200,
                subject="Quantum Mechanics",
                subject_id=subj["id"],
                task_id=task["id"],
                timer_mode="countdown",
                pomodoro_phase="work",
                pomodoro_cycle=d_off + 1,
            )
        streak = repo.get_streak_summary()
        self.assertGreaterEqual(streak["current_streak_days"], 3)
        ach_map = {a["code"]: a for a in repo.evaluate_achievements()}
        self.assertIsNotNone(ach_map["streak_3"]["unlocked_at"])
        self.assertIsNotNone(ach_map["deep_hour"]["unlocked_at"])

        # Concurrent multi-thread WAL test (no database locked errors)
        errors = []

        def worker(idx):
            try:
                repo.create_journal_entry(f"Concurrent revision note {idx}", subject_id=subj["id"], confidence=4)
                repo.list_journal_entries(limit=10)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
