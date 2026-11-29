"""ULTRON Local Memory and Habit Learning Database."""

import sqlite3
import json
import time
from typing import Dict, Any, List, Optional
from config import DATA_DIR

DB_PATH = DATA_DIR / "ultron_memory.db"


class MemoryDB:
    def __init__(self, db_path=DB_PATH):
        self.db_path = str(db_path)
        self._init_tables()

    def _get_connection(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_tables(self):
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.executescript("""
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
            """)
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
            conn.cursor().execute(
                "INSERT OR REPLACE INTO custom_tools (name, description, code_path, created_at) VALUES (?, ?, ?, ?)",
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
            conn.cursor().execute(
                "INSERT OR REPLACE INTO user_habits (key, value, updated_at) VALUES (?, ?, ?)",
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
