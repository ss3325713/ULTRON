"""Non-Destructive, Idempotent SQLite-to-PostgreSQL Data & Wallpaper Migration Tool.

Usage:
  1. Dry-run verification (no writes to PostgreSQL):
     python tools/migrate_sqlite_to_postgres.py --dry-run --target "$DATABASE_URL"

  2. Apply additive, idempotent migration (read-only snapshot of SQLite):
     python tools/migrate_sqlite_to_postgres.py --apply --target "$DATABASE_URL"

Safety guarantees:
- Opens source SQLite via an isolated online backup snapshot in /tmp (never modifies live SQLite).
- Never drops, truncates, or deletes existing PostgreSQL rows.
- Preserves primary keys idempotently (`ON CONFLICT DO NOTHING`) and resets PostgreSQL serial sequences.
- Copies custom wallpaper files from `data/study_backgrounds/` into PostgreSQL `study_background_blobs`.
"""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from memory.db import MemoryDB
from memory.db_backend import is_postgres_url, normalize_database_url
from study.backgrounds import STUDY_BG_DIR
from study.repository import StudyRepository


# Topological parent-first table order preserving all foreign-key dependencies
MIGRATION_TABLES: List[Tuple[str, Optional[str], Tuple[str, ...]]] = [
    ("chat_history", "id", ("timestamp", "role", "message", "emotion_detected", "metadata")),
    ("guardian_events", "id", ("timestamp", "trigger_type", "reason", "ultron_action", "user_feedback")),
    ("self_repairs", "id", ("timestamp", "module_name", "error_trace", "diff", "success")),
    ("custom_tools", "id", ("name", "description", "code_path", "created_at")),
    ("user_habits", None, ("key", "value", "updated_at")),
    ("mode_history", "id", ("mode", "subject", "trigger_type", "trigger_phrase", "window_title", "hour_of_day", "day_of_week", "duration_sec", "started_at", "ended_at")),
    ("flashcards", "id", ("topic", "question", "answer", "ease_factor", "interval_days", "repetitions", "next_review_at", "last_quality", "created_at", "fsrs_json")),
    ("study_deadlines", "id", ("title", "subject", "due_timestamp", "completed", "created_at")),
    ("study_subjects", "id", ("name", "color_hex", "icon", "target_weekly_min", "archived", "sort_order", "created_at")),
    ("study_topics", None, ("topic", "subject", "status", "notes", "total_minutes", "quiz_attempts", "quiz_correct", "difficulty_score", "last_studied_at", "subject_id", "target_minutes", "priority")),
    ("study_backgrounds", None, ("id", "label", "kind", "stored_filename", "mime_type", "width", "height", "size_bytes", "sha256", "created_at")),
    ("study_tasks", "id", ("subject_id", "topic_text", "title", "description", "status", "priority", "estimated_pomodoros", "completed_pomodoros", "due_date", "scheduled_date", "position", "created_at", "completed_at")),
    ("study_plan_blocks", "id", ("plan_date", "subject_id", "task_id", "title", "start_hhmm", "duration_min", "status", "created_at")),
    ("study_sessions", "id", ("start_time", "end_time", "subject", "target_minutes", "actual_minutes", "focus_score", "distraction_count", "notes", "commit_id", "timer_mode", "pomodoro_phase", "pomodoro_cycle", "subject_id", "topic_text", "task_id", "paused_total_sec", "completed")),
    ("cornell_notes", "id", ("topic", "cues", "notes", "summary", "created_at", "subject_id", "session_id", "updated_at")),
    ("revision_journal", "id", ("subject_id", "topic_text", "session_id", "cornell_note_id", "entry_date", "summary", "key_takeaways", "mistakes_or_gaps", "confidence", "next_revision_at", "created_at", "updated_at")),
    ("study_timer_state", None, ("slot", "status", "preset_key", "phase", "cycle_index", "target_cycles", "work_sec", "short_break_sec", "long_break_sec", "duration_sec", "accumulated_sec", "last_resumed_epoch", "clock_valid", "subject", "subject_id", "topic_text", "task_id", "active_commit_id", "laps_json", "updated_at")),
    ("study_goals", "id", ("scope", "subject_id", "target_minutes", "active", "created_at")),
    ("daily_study_rollups", None, ("day_key", "countdown_minutes", "stopwatch_minutes", "merged_active_minutes", "sessions_count", "pomodoros_count", "goal_met", "updated_at")),
    ("achievements", None, ("code", "title", "description", "category", "threshold", "progress_value", "unlocked_at")),
    ("study_room_state", None, ("room_id", "host_label", "ambient_theme", "active_participants_json", "updated_at")),
    ("study_background_blobs", None, ("bg_id", "mime_type", "image_bytes", "sha256", "size_bytes", "created_at")),
]

_NATURAL_CONFLICT_COLS: Dict[str, str] = {
    "custom_tools": "name",
    "user_habits": "key",
    "study_topics": "topic",
    "study_backgrounds": "id",
    "study_timer_state": "slot",
    "daily_study_rollups": "day_key",
    "achievements": "code",
    "study_room_state": "room_id",
    "study_background_blobs": "bg_id",
}


def _snapshot_sqlite(sqlite_path: Path, snap_dir: Path) -> Path:
    if not sqlite_path.exists():
        raise FileNotFoundError(f"Source SQLite database not found: {sqlite_path}")
    snap_path = snap_dir / "source_snapshot.db"
    src = sqlite3.connect(str(sqlite_path), timeout=5.0)
    dst = sqlite3.connect(str(snap_path), timeout=5.0)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    chk = sqlite3.connect(str(snap_path), timeout=5.0)
    try:
        res = chk.execute("PRAGMA integrity_check").fetchone()[0]
        if res != "ok":
            raise RuntimeError(f"Source SQLite integrity check failed: {res}")
    finally:
        chk.close()
    return snap_path


def _sqlite_table_cols(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r[1]) for r in rows}


def _inspect_source_counts(
    src_conn: sqlite3.Connection,
    bg_dir: Path,
) -> Tuple[Dict[str, int], List[Dict[str, Any]]]:
    counts: Dict[str, int] = {}
    existing_tables = {
        r[0] for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    for table, _, _ in MIGRATION_TABLES:
        if table in existing_tables:
            counts[table] = int(src_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        else:
            counts[table] = 0

    wallpapers: List[Dict[str, Any]] = []
    if "study_backgrounds" in existing_tables:
        rows = src_conn.execute(
            "SELECT id, stored_filename, mime_type FROM study_backgrounds WHERE kind = 'uploaded'"
        ).fetchall()
        for r in rows:
            bg_id = str(r[0])
            fname = str(r[1])
            mime = str(r[2])
            fpath = (bg_dir / fname).resolve()
            if fpath.is_relative_to(bg_dir.resolve()) and fpath.is_file():
                wallpapers.append({"bg_id": bg_id, "mime_type": mime, "path": fpath})
    return counts, wallpapers


def run_migration(
    *,
    source_sqlite: Path,
    target_url: str,
    bg_dir: Path = STUDY_BG_DIR,
    apply: bool = False,
) -> Dict[str, Any]:
    norm_url = normalize_database_url(target_url)
    if apply and not is_postgres_url(norm_url):
        raise ValueError("Target --target DATABASE_URL must start with postgres:// or postgresql://")

    with tempfile.TemporaryDirectory(prefix="ultron_mig_") as tmp_dir:
        snap_path = _snapshot_sqlite(Path(source_sqlite), Path(tmp_dir))
        src_conn = sqlite3.connect(str(snap_path), timeout=5.0)
        src_conn.row_factory = sqlite3.Row
        try:
            source_counts, disk_wallpapers = _inspect_source_counts(src_conn, Path(bg_dir))
            report: Dict[str, Any] = {
                "mode": "apply" if apply else "dry_run",
                "source_sqlite": str(source_sqlite),
                "source_counts": source_counts,
                "disk_wallpapers_found": len(disk_wallpapers),
                "migrated_rows": {},
                "migrated_blobs": 0,
                "target_counts": {},
                "verified": False,
            }
            if not apply:
                return report

            target_db = MemoryDB(db_path=Path(tmp_dir) / "unused_pg_proxy.db", database_url=norm_url)
            target_repo = StudyRepository(db=target_db, auto_migrate=True)
            try:
                existing_src_tables = {
                    r[0] for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                with target_db._get_connection() as pg_conn:
                    for table, id_col, schema_cols in MIGRATION_TABLES:
                        if table not in existing_src_tables:
                            report["migrated_rows"][table] = 0
                            continue
                        src_cols = _sqlite_table_cols(src_conn, table)
                        cols = ([id_col] if id_col else []) + [c for c in schema_cols if c in src_cols]
                        if not cols:
                            report["migrated_rows"][table] = 0
                            continue
                        col_sql = ", ".join(cols)
                        order_sql = f" ORDER BY {id_col} ASC" if id_col else ""
                        rows = src_conn.execute(f"SELECT {col_sql} FROM {table}{order_sql}").fetchall()

                        placeholders = ", ".join(["?"] * len(cols))
                        if id_col:
                            conflict_sql = f"ON CONFLICT ({id_col}) DO NOTHING"
                        else:
                            nat_col = _NATURAL_CONFLICT_COLS.get(table)
                            conflict_sql = f"ON CONFLICT ({nat_col}) DO NOTHING" if nat_col else "ON CONFLICT DO NOTHING"

                        # User preferences/state tables: preserve seeded or source rows safely
                        if table == "study_timer_state" or table == "achievements":
                            conflict_sql = (
                                "ON CONFLICT (slot) DO UPDATE SET "
                                "status = EXCLUDED.status, preset_key = EXCLUDED.preset_key, phase = EXCLUDED.phase, "
                                "cycle_index = EXCLUDED.cycle_index, target_cycles = EXCLUDED.target_cycles, "
                                "work_sec = EXCLUDED.work_sec, short_break_sec = EXCLUDED.short_break_sec, "
                                "long_break_sec = EXCLUDED.long_break_sec, duration_sec = EXCLUDED.duration_sec, "
                                "accumulated_sec = EXCLUDED.accumulated_sec, last_resumed_epoch = EXCLUDED.last_resumed_epoch, "
                                "clock_valid = EXCLUDED.clock_valid, subject = EXCLUDED.subject, "
                                "subject_id = EXCLUDED.subject_id, topic_text = EXCLUDED.topic_text, "
                                "task_id = EXCLUDED.task_id, active_commit_id = EXCLUDED.active_commit_id, "
                                "laps_json = EXCLUDED.laps_json, updated_at = EXCLUDED.updated_at"
                                if table == "study_timer_state"
                                else "ON CONFLICT (code) DO UPDATE SET "
                                "progress_value = GREATEST(achievements.progress_value, EXCLUDED.progress_value), "
                                "unlocked_at = COALESCE(achievements.unlocked_at, EXCLUDED.unlocked_at)"
                            )
                        elif table == "user_habits":
                            conflict_sql = (
                                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at"
                            )

                        insert_sql = f"INSERT INTO {table} ({col_sql}) VALUES ({placeholders}) {conflict_sql}"
                        inserted = 0
                        for row in rows:
                            vals = tuple(bytes(row[c]) if isinstance(row[c], memoryview) else row[c] for c in cols)
                            cur = pg_conn.execute(insert_sql, vals)
                            inserted += max(0, cur.rowcount)
                        report["migrated_rows"][table] = inserted

                        if id_col:
                            pg_conn.execute(
                                f"SELECT setval(pg_get_serial_sequence('{table}', '{id_col}'), COALESCE((SELECT MAX({id_col}) FROM {table}), 1), (SELECT MAX({id_col}) FROM {table}) IS NOT NULL)"
                            )

                # Upload local wallpaper image binaries into study_background_blobs
                blobs_written = 0
                for wp in disk_wallpapers:
                    raw_img = wp["path"].read_bytes()
                    digest = hashlib.sha256(raw_img).hexdigest()
                    target_repo.save_background_blob(
                        bg_id=wp["bg_id"],
                        mime_type=wp["mime_type"],
                        image_bytes=raw_img,
                        sha256=digest,
                    )
                    blobs_written += 1
                report["migrated_blobs"] = blobs_written

                # Backfill rollups cleanly in APP_TIMEZONE & verify target counts
                target_repo.recompute_all_daily_rollups()
                with target_db._get_connection() as chk_conn:
                    for table, _, _ in MIGRATION_TABLES:
                        report["target_counts"][table] = int(
                            chk_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                        )
                report["verified"] = all(
                    report["target_counts"][t] >= source_counts.get(t, 0)
                    for t, _, _ in MIGRATION_TABLES
                )
                return report
            finally:
                target_db.close()
        finally:
            src_conn.close()


def main():
    parser = argparse.ArgumentParser(description="Safely migrate ULTRON SQLite memory & Study Space data to PostgreSQL.")
    parser.add_argument(
        "--source",
        default=str(ROOT_DIR / "data" / "ultron_memory.db"),
        help="Path to source SQLite DB (default: data/ultron_memory.db)",
    )
    parser.add_argument(
        "--bg-dir",
        default=str(STUDY_BG_DIR),
        help="Path to local study_backgrounds directory",
    )
    parser.add_argument(
        "--target",
        default=os.getenv("DATABASE_URL", ""),
        help="Target PostgreSQL connection URL (defaults to DATABASE_URL env var)",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Inspect counts without touching PostgreSQL (default)")
    group.add_argument("--apply", action="store_true", help="Execute non-destructive additive migration into PostgreSQL")
    args = parser.parse_args()

    res = run_migration(
        source_sqlite=Path(args.source),
        target_url=args.target,
        bg_dir=Path(args.bg_dir),
        apply=bool(args.apply),
    )
    import json
    print(json.dumps(res, indent=2))
    if args.apply and not res.get("verified"):
        sys.exit(2)


if __name__ == "__main__":
    main()
