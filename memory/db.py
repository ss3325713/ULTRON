"""ULTRON Local Memory and Habit Learning Database (SQLite + PostgreSQL)."""

import sqlite3
import json
import time
from pathlib import Path
from typing import Dict, Any, List, Optional

from config import DATA_DIR, DATABASE_URL
from memory.db_backend import (
    PostgresConnectionPool,
    ddl_sqlite_to_postgres,
    ensure_table_column,
    insert_returning_id,
    is_postgres_url,
    normalize_database_url,
)

DB_PATH = DATA_DIR / "ultron_memory.db"


class ClosingSQLiteConnection(sqlite3.Connection):
    """Close SQLite handles when their transaction context exits, like the PG adapter."""

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()


class MemoryDB:
    def __init__(self, db_path=DB_PATH, database_url: Optional[str] = None):
        self.db_path = str(db_path)
        if database_url is not None:
            effective_url = normalize_database_url(database_url)
        elif self.db_path == str(DB_PATH):
            effective_url = normalize_database_url(DATABASE_URL)
        else:
            effective_url = ""
        self.database_url = effective_url
        self.is_postgres = is_postgres_url(effective_url)
        self.dialect = "postgresql" if self.is_postgres else "sqlite"
        self._pg_pool: Optional[PostgresConnectionPool] = (
            PostgresConnectionPool(effective_url) if self.is_postgres else None
        )
        if not self.is_postgres:
            self._configure_wal_once()
        self._init_tables()

    def close(self):
        if self._pg_pool is not None:
            self._pg_pool.close_all()

    def health_check(self) -> bool:
        """Perform a lightweight connection check without scanning stored user data."""
        conn = self._get_connection()
        try:
            row = conn.execute("SELECT 1").fetchone()
            return bool(row and row[0] == 1)
        except Exception:
            return False
        finally:
            conn.close()

    def _configure_wal_once(self):
        """Enables WAL journaling once during DB initialization (never repeatedly per connection)."""
        if self.is_postgres or self.db_path == ":memory:":
            return
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        finally:
            conn.close()

    def _get_connection(self):
        if self.is_postgres and self._pg_pool is not None:
            return self._pg_pool.borrow()
        conn = sqlite3.connect(self.db_path, timeout=5.0, factory=ClosingSQLiteConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def verify_integrity(self) -> Dict[str, Any]:
        """Runs integrity verification and returns structured health status."""
        conn = self._get_connection()
        try:
            if self.is_postgres:
                ping = conn.execute("SELECT 1").fetchone()[0]
                uv = 0
                has_meta = conn.execute(
                    """SELECT 1 FROM information_schema.tables
                       WHERE table_schema = current_schema() AND table_name = 'ultron_schema_meta'"""
                ).fetchone()
                if has_meta:
                    row = conn.execute(
                        "SELECT value_int FROM ultron_schema_meta WHERE key = 'user_version'"
                    ).fetchone()
                    uv = int(row[0]) if row else 0
                return {
                    "ok": (ping == 1),
                    "integrity": "ok" if ping == 1 else "error",
                    "dialect": "postgresql",
                    "journal_mode": "postgresql",
                    "foreign_keys": 1,
                    "busy_timeout": 0,
                    "user_version": uv,
                }
            res = conn.execute("PRAGMA integrity_check").fetchone()[0]
            jm = conn.execute("PRAGMA journal_mode").fetchone()[0]
            fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
            bt = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            uv = conn.execute("PRAGMA user_version").fetchone()[0]
            return {
                "ok": (res == "ok"),
                "integrity": res,
                "dialect": "sqlite",
                "journal_mode": jm,
                "foreign_keys": int(fk),
                "busy_timeout": int(bt),
                "user_version": int(uv),
            }
        finally:
            conn.close()

    def create_backup(self, backup_path: str) -> Dict[str, Any]:
        """Creates an atomic online SQLite backup and verifies its integrity."""
        if self.is_postgres:
            raise RuntimeError("SQLite file backup is only supported in local SQLite mode.")
        dst_path = Path(backup_path)
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(self.db_path, timeout=5.0)
        dst = sqlite3.connect(str(dst_path), timeout=5.0)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        chk_conn = sqlite3.connect(str(dst_path), timeout=5.0)
        try:
            integrity = chk_conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            chk_conn.close()
        return {"backup_path": str(dst_path), "ok": (integrity == "ok"), "integrity": integrity}

    def _init_tables(self):
        ddl = """
            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL,
                role TEXT,
                message TEXT,
                emotion_detected TEXT,
                metadata TEXT
            );

            CREATE TABLE IF NOT EXISTS study_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                start_time REAL,
                end_time REAL,
                subject TEXT,
                target_minutes INTEGER,
                actual_minutes REAL,
                focus_score REAL,
                distraction_count INTEGER,
                notes TEXT
            );

            CREATE TABLE IF NOT EXISTS guardian_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL,
                trigger_type TEXT,
                reason TEXT,
                ultron_action TEXT,
                user_feedback TEXT
            );

            CREATE TABLE IF NOT EXISTS user_habits (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at REAL
            );

            CREATE TABLE IF NOT EXISTS self_repairs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL,
                module_name TEXT,
                error_trace TEXT,
                diff TEXT,
                success INTEGER
            );

            CREATE TABLE IF NOT EXISTS custom_tools (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE,
                description TEXT,
                code_path TEXT,
                created_at REAL
            );

            CREATE TABLE IF NOT EXISTS mode_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mode TEXT,
                subject TEXT,
                trigger_type TEXT,
                trigger_phrase TEXT,
                window_title TEXT,
                hour_of_day INTEGER,
                day_of_week INTEGER,
                duration_sec INTEGER DEFAULT 0,
                started_at REAL,
                ended_at REAL
            );

            CREATE TABLE IF NOT EXISTS flashcards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT,
                question TEXT,
                answer TEXT,
                ease_factor REAL DEFAULT 2.5,
                interval_days INTEGER DEFAULT 1,
                repetitions INTEGER DEFAULT 0,
                next_review_at REAL,
                last_quality INTEGER DEFAULT 0,
                created_at REAL
            );

            CREATE TABLE IF NOT EXISTS study_topics (
                topic TEXT PRIMARY KEY,
                subject TEXT,
                status TEXT DEFAULT 'in_progress',
                notes TEXT DEFAULT '',
                total_minutes REAL DEFAULT 0.0,
                quiz_attempts INTEGER DEFAULT 0,
                quiz_correct INTEGER DEFAULT 0,
                difficulty_score REAL DEFAULT 0.5,
                last_studied_at REAL
            );

            CREATE TABLE IF NOT EXISTS cornell_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT,
                cues TEXT,
                notes TEXT,
                summary TEXT,
                created_at REAL
            );

            CREATE TABLE IF NOT EXISTS study_deadlines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT,
                subject TEXT,
                due_timestamp REAL,
                completed INTEGER DEFAULT 0,
                created_at REAL
            );
            """
        with self._get_connection() as conn:
            conn.executescript(ddl_sqlite_to_postgres(ddl) if self.is_postgres else ddl)
            ensure_table_column(conn, "flashcards", "fsrs_json", "TEXT DEFAULT ''")
            ensure_table_column(conn, "flashcards", "source_video_id", "TEXT DEFAULT ''")
            conn.commit()

    def add_chat(self, role: str, message: str, emotion: str = "neutral", metadata: Optional[Dict] = None):
        with self._get_connection() as conn:
            conn.cursor().execute(
                "INSERT INTO chat_history (timestamp, role, message, emotion_detected, metadata) VALUES (?, ?, ?, ?, ?)",
                (time.time(), role, message, emotion, json.dumps(metadata or {}))
            )
            conn.commit()

    def get_recent_chat(self, limit: int = 15) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT role, message, emotion_detected, timestamp FROM chat_history ORDER BY id DESC LIMIT ?",
                (limit,)
            )
            rows = cursor.fetchall()
            return [{"role": r["role"], "message": r["message"], "emotion": r["emotion_detected"], "time": r["timestamp"]} for r in reversed(rows)]

    def log_guardian_event(self, trigger_type: str, reason: str, ultron_action: str):
        with self._get_connection() as conn:
            conn.cursor().execute(
                "INSERT INTO guardian_events (timestamp, trigger_type, reason, ultron_action) VALUES (?, ?, ?, ?)",
                (time.time(), trigger_type, reason, ultron_action)
            )
            conn.commit()

    def log_repair(self, module_name: str, error_trace: str, diff: str, success: bool):
        with self._get_connection() as conn:
            conn.cursor().execute(
                "INSERT INTO self_repairs (timestamp, module_name, error_trace, diff, success) VALUES (?, ?, ?, ?, ?)",
                (time.time(), module_name, error_trace, diff, 1 if success else 0)
            )
            conn.commit()

    def register_tool(self, name: str, description: str, code_path: str):
        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO custom_tools (name, description, code_path, created_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT (name) DO UPDATE SET
                       description = EXCLUDED.description,
                       code_path = EXCLUDED.code_path,
                       created_at = EXCLUDED.created_at""",
                (name, description, code_path, time.time())
            )
            conn.commit()

    def list_tools(self) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT name, description, code_path, created_at FROM custom_tools ORDER BY id DESC")
            return [dict(r) for r in cursor.fetchall()]

    def set_habit(self, key: str, value: Any):
        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO user_habits (key, value, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT (key) DO UPDATE SET
                       value = EXCLUDED.value,
                       updated_at = EXCLUDED.updated_at""",
                (key, json.dumps(value), time.time())
            )
            conn.commit()

    def get_habit(self, key: str, default: Any = None) -> Any:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM user_habits WHERE key = ?", (key,))
            row = cursor.fetchone()
            if row:
                try:
                    return json.loads(row["value"])
                except Exception:
                    return row["value"]
            return default

    def get_all_habits(self) -> Dict[str, Any]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT key, value FROM user_habits")
            result = {}
            for row in cursor.fetchall():
                try:
                    result[row["key"]] = json.loads(row["value"])
                except Exception:
                    result[row["key"]] = row["value"]
            return result

    # --- Mode & Adaptive Study Pattern Persistence ---
    def log_mode_start(self, mode: str, subject: str, trigger_type: str, trigger_phrase: str, window_title: str) -> int:
        now = time.time()
        lt = time.localtime(now)
        with self._get_connection() as conn:
            row_id = insert_returning_id(
                conn,
                """INSERT INTO mode_history
                   (mode, subject, trigger_type, trigger_phrase, window_title, hour_of_day, day_of_week, started_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (mode, subject, trigger_type, trigger_phrase, window_title, lt.tm_hour, lt.tm_wday, now)
            )
            conn.commit()
            return row_id

    def log_mode_end(self, entry_id: int):
        now = time.time()
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT started_at FROM mode_history WHERE id = ?", (entry_id,))
            row = cur.fetchone()
            if row and row["started_at"]:
                dur = max(0, int(now - row["started_at"]))
                cur.execute("UPDATE mode_history SET ended_at = ?, duration_sec = ? WHERE id = ?", (now, dur, entry_id))
                conn.commit()

    def get_mode_history(self, mode: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cur = conn.cursor()
            if mode:
                cur.execute("SELECT * FROM mode_history WHERE mode = ? ORDER BY id DESC LIMIT ?", (mode, limit))
            else:
                cur.execute("SELECT * FROM mode_history ORDER BY id DESC LIMIT ?", (limit,))
            return [dict(r) for r in cur.fetchall()]

    # --- Study Sessions ---
    def add_study_session(self, subject: str, target_min: int, actual_min: float, focus_score: float, distractions: int, notes: str = ""):
        now = time.time()
        with self._get_connection() as conn:
            conn.cursor().execute(
                """INSERT INTO study_sessions
                   (start_time, end_time, subject, target_minutes, actual_minutes, focus_score, distraction_count, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (now - (actual_min * 60), now, subject, target_min, actual_min, focus_score, distractions, notes)
            )
            conn.commit()

    def get_recent_study_sessions(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM study_sessions ORDER BY id DESC LIMIT ?", (limit,))
            return [dict(r) for r in cur.fetchall()]

    # --- SM-2 Spaced Repetition Flashcards & Topics ---
    def add_flashcard(self, topic: str, question: str, answer: str) -> int:
        now = time.time()
        with self._get_connection() as conn:
            row_id = insert_returning_id(
                conn,
                """INSERT INTO flashcards
                   (topic, question, answer, ease_factor, interval_days, repetitions, next_review_at, created_at)
                   VALUES (?, ?, ?, 2.5, 1, 0, ?, ?)""",
                (topic.strip(), question.strip(), answer.strip(), now, now)
            )
            conn.commit()
            return row_id

    def get_due_flashcards(self, topic: Optional[str] = None, limit: int = 10) -> List[Dict[str, Any]]:
        now = time.time()
        with self._get_connection() as conn:
            cur = conn.cursor()
            if topic:
                cur.execute(
                    "SELECT * FROM flashcards WHERE lower(topic) LIKE ? AND next_review_at <= ? ORDER BY next_review_at ASC LIMIT ?",
                    (f"%{topic.lower()}%", now, limit)
                )
            else:
                cur.execute(
                    "SELECT * FROM flashcards WHERE next_review_at <= ? ORDER BY next_review_at ASC LIMIT ?",
                    (now, limit)
                )
            return [dict(r) for r in cur.fetchall()]

    def count_due_flashcards(self) -> int:
        now = time.time()
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) as cnt FROM flashcards WHERE next_review_at <= ?", (now,))
            row = cur.fetchone()
            return int(row["cnt"]) if row else 0

    def update_flashcard_sm2(self, card_id: int, ease_factor: float, interval_days: int, repetitions: int, quality: int):
        next_review = time.time() + (interval_days * 86400.0)
        with self._get_connection() as conn:
            conn.cursor().execute(
                """UPDATE flashcards
                   SET ease_factor = ?, interval_days = ?, repetitions = ?, next_review_at = ?, last_quality = ?
                   WHERE id = ?""",
                (ease_factor, interval_days, repetitions, next_review, quality, card_id)
            )
            conn.commit()

    def upsert_study_topic(self, topic: str, subject: str = "", add_minutes: float = 0.0, correct: Optional[bool] = None, status: Optional[str] = None):
        now = time.time()
        clean = topic.strip()
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM study_topics WHERE lower(topic) = ?", (clean.lower(),))
            row = cur.fetchone()
            if not row:
                attempts = 1 if correct is not None else 0
                corr = 1 if correct else 0
                diff = 0.7 if correct is False else 0.4
                cur.execute(
                    """INSERT INTO study_topics
                       (topic, subject, status, total_minutes, quiz_attempts, quiz_correct, difficulty_score, last_studied_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (clean, subject or clean, status or "in_progress", add_minutes, attempts, corr, diff, now)
                )
            else:
                tot_min = row["total_minutes"] + add_minutes
                attempts = row["quiz_attempts"] + (1 if correct is not None else 0)
                corr = row["quiz_correct"] + (1 if correct else 0)
                diff = row["difficulty_score"]
                if correct is True:
                    diff = max(0.1, round(diff - 0.1, 2))
                elif correct is False:
                    diff = min(1.0, round(diff + 0.15, 2))
                new_status = status or row["status"]
                cur.execute(
                    """UPDATE study_topics
                       SET total_minutes = ?, quiz_attempts = ?, quiz_correct = ?, difficulty_score = ?, status = ?, last_studied_at = ?
                       WHERE topic = ?""",
                    (tot_min, attempts, corr, diff, new_status, now, row["topic"])
                )
            conn.commit()

    def get_study_topics(self) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM study_topics ORDER BY last_studied_at DESC")
            return [dict(r) for r in cur.fetchall()]

    def update_flashcard_fsrs(self, card_id: int, next_review_at: float, fsrs_json: str, quality: int):
        with self._get_connection() as conn:
            conn.cursor().execute(
                "UPDATE flashcards SET next_review_at = ?, fsrs_json = ?, last_quality = ? WHERE id = ?",
                (next_review_at, fsrs_json, quality, card_id)
            )
            conn.commit()

    # --- Cornell Notes ---
    def add_cornell_note(self, topic: str, cues: str, notes: str, summary: str) -> int:
        with self._get_connection() as conn:
            row_id = insert_returning_id(
                conn,
                "INSERT INTO cornell_notes (topic, cues, notes, summary, created_at) VALUES (?, ?, ?, ?, ?)",
                (topic.strip(), cues.strip(), notes.strip(), summary.strip(), time.time())
            )
            conn.commit()
            return row_id

    def get_cornell_notes(self, topic: Optional[str] = None, limit: int = 10) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cur = conn.cursor()
            if topic:
                cur.execute("SELECT * FROM cornell_notes WHERE lower(topic) LIKE ? ORDER BY id DESC LIMIT ?", (f"%{topic.lower()}%", limit))
            else:
                cur.execute("SELECT * FROM cornell_notes ORDER BY id DESC LIMIT ?", (limit,))
            return [dict(r) for r in cur.fetchall()]

    # --- Study Deadlines / Exams ---
    def add_study_deadline(self, title: str, subject: str, due_timestamp: float) -> int:
        with self._get_connection() as conn:
            row_id = insert_returning_id(
                conn,
                "INSERT INTO study_deadlines (title, subject, due_timestamp, completed, created_at) VALUES (?, ?, ?, 0, ?)",
                (title.strip(), subject.strip(), due_timestamp, time.time())
            )
            conn.commit()
            return row_id

    def get_study_deadlines(self, include_completed: bool = False) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cur = conn.cursor()
            if include_completed:
                cur.execute("SELECT * FROM study_deadlines ORDER BY due_timestamp ASC")
            else:
                cur.execute("SELECT * FROM study_deadlines WHERE completed = 0 AND due_timestamp >= ? ORDER BY due_timestamp ASC", (time.time() - 86400,))
            return [dict(r) for r in cur.fetchall()]
