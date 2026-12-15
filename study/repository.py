"""ULTRON Study Space Database Repository & Additive Migration Manager.

Phase 1 strictly covers:
- Idempotent additive SQLite migrations (versioned via PRAGMA user_version)
- Pre-migration backup & integrity verification hooks
- Durable dual-timer checkpoint persistence (Countdown + Stopwatch slots)
- Idempotent study session recording (`commit_id` unique constraint)
- Overlap-aware interval-merge analytics policy (preserves individual timer rows
  while merging overlapping [start_time, end_time] windows for daily active totals)
- CRUD persistence for subjects, topics, tasks/backlog, planner blocks,
  revision journal, background metadata/preferences, goals, rollups, and achievements.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from config import APP_TIMEZONE, DATA_DIR
from memory.db import MemoryDB
from memory.db_backend import (
    DBIntegrityError,
    ddl_sqlite_to_postgres,
    ensure_table_column,
    get_table_columns,
    insert_returning_id,
    is_postgres_conn,
)

STUDY_SCHEMA_VERSION = 10

DEFAULT_STUDY_PREFS: Dict[str, Any] = {
    "active_background_id": "builtin_library_lamp",
    "bg_fit": "cover",
    "bg_pos_x": 50,
    "bg_pos_y": 50,
    "bg_brightness": 0.75,
    "bg_overlay_opacity": 0.55,
    "pomodoro_work_min": 25,
    "pomodoro_short_break_min": 5,
    "pomodoro_long_break_min": 15,
    "pomodoro_rounds": 4,
    "daily_goal_min": 120,
    "ambient_sound": "none",
    "ambient_volume": 0.35,
    "yt_player_layout": "right",
}

BUILTIN_BACKGROUNDS: List[Dict[str, Any]] = [
    {
        "id": "builtin_library_lamp",
        "label": "Candlelit Library Desk",
        "kind": "builtin",
        "stored_filename": "builtin_library_lamp.svg",
        "mime_type": "image/svg+xml",
        "width": 1920,
        "height": 1080,
    },
    {
        "id": "builtin_rain_study",
        "label": "Rainy Conservatory",
        "kind": "builtin",
        "stored_filename": "builtin_rain_study.svg",
        "mime_type": "image/svg+xml",
        "width": 1920,
        "height": 1080,
    },
    {
        "id": "builtin_charcoal_desk",
        "label": "Minimal Charcoal Paper",
        "kind": "builtin",
        "stored_filename": "builtin_charcoal_desk.svg",
        "mime_type": "image/svg+xml",
        "width": 1920,
        "height": 1080,
    },
]

ACHIEVEMENTS_CATALOG: List[Dict[str, Any]] = [
    {
        "code": "first_session",
        "title": "First Ink on Paper",
        "description": "Complete and record your first focused study session.",
        "category": "milestone",
        "threshold": 1.0,
    },
    {
        "code": "pomodoro_four",
        "title": "Four-Candle Cycle",
        "description": "Complete 4 Pomodoro work intervals.",
        "category": "focus",
        "threshold": 4.0,
    },
    {
        "code": "deep_hour",
        "title": "Sixty Unbroken Minutes",
        "description": "Accumulate 60 merged active minutes in a single day.",
        "category": "endurance",
        "threshold": 60.0,
    },
    {
        "code": "streak_3",
        "title": "Steady Lantern (3 Days)",
        "description": "Meet your daily study goal 3 consecutive days.",
        "category": "streak",
        "threshold": 3.0,
    },
    {
        "code": "streak_7",
        "title": "Scholar's Week (7 Days)",
        "description": "Meet your daily study goal 7 consecutive days.",
        "category": "streak",
        "threshold": 7.0,
    },
    {
        "code": "journal_five",
        "title": "Reflective Chronicler",
        "description": "Write 5 entries in your Revision Journal.",
        "category": "reflection",
        "threshold": 5.0,
    },
]


def compute_merged_interval_minutes(intervals: List[Tuple[float, float]]) -> float:
    """Computes total active minutes as the union of potentially overlapping intervals.

    Preserves accuracy when Countdown and Stopwatch run simultaneously so overlapping
    wall-clock windows are counted once in daily totals while raw sessions stay intact.
    """
    valid: List[Tuple[float, float]] = []
    for start_ts, end_ts in intervals:
        try:
            s = float(start_ts)
            e = float(end_ts)
        except (TypeError, ValueError):
            continue
        if s <= 0 or e <= s:
            continue
        valid.append((s, e))

    if not valid:
        return 0.0

    valid.sort(key=lambda pair: (pair[0], pair[1]))
    merged_sec = 0.0
    cur_start, cur_end = valid[0]
    for s, e in valid[1:]:
        if s <= cur_end:
            if e > cur_end:
                cur_end = e
        else:
            merged_sec += cur_end - cur_start
            cur_start, cur_end = s, e
    merged_sec += cur_end - cur_start
    return round(merged_sec / 60.0, 2)


_APP_TZ_CACHE: Dict[str, Optional[ZoneInfo]] = {"tz": None, "name": ""}


def _get_app_timezone() -> Optional[ZoneInfo]:
    if _APP_TZ_CACHE["name"] != APP_TIMEZONE:
        _APP_TZ_CACHE["name"] = APP_TIMEZONE
        try:
            _APP_TZ_CACHE["tz"] = ZoneInfo(APP_TIMEZONE) if APP_TIMEZONE else None
        except Exception:
            _APP_TZ_CACHE["tz"] = None
    return _APP_TZ_CACHE["tz"]


def local_day_key(ts: Optional[float] = None) -> str:
    """Formats a timestamp into configured application timezone YYYY-MM-DD day key cleanly."""
    val = time.time() if ts is None else float(ts)
    tz = _get_app_timezone()
    dt = datetime.fromtimestamp(val, tz=tz) if tz else datetime.fromtimestamp(val)
    return dt.strftime("%Y-%m-%d")


def _day_bounds_epoch(day_key: str) -> Tuple[float, float]:
    """Returns [start_epoch, end_epoch) for a YYYY-MM-DD key in APP_TIMEZONE cleanly across SQLite/Postgres."""
    base_dt = datetime.strptime(day_key.strip(), "%Y-%m-%d")
    tz = _get_app_timezone()
    if tz is not None:
        start_dt = base_dt.replace(tzinfo=tz)
        end_dt = (base_dt + timedelta(days=1)).replace(tzinfo=tz)
    else:
        start_dt = base_dt
        end_dt = base_dt + timedelta(days=1)
    return (start_dt.timestamp(), end_dt.timestamp())


class StudyRepository:
    """Database repository for ULTRON Study Space backed by MemoryDB SQLite."""

    def __init__(self, db: Optional[MemoryDB] = None, auto_migrate: bool = True):
        self.db = db or MemoryDB()
        if auto_migrate:
            self.apply_migrations()

    @contextmanager
    def _connect(self):
        conn = self.db._get_connection()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _table_columns(conn: Any, table: str) -> set[str]:
        return get_table_columns(conn, table)

    def _ensure_column(self, conn: Any, table: str, column: str, definition: str):
        ensure_table_column(conn, table, column, definition)

    def apply_migrations(self) -> Dict[str, Any]:
        """Idempotently creates Study Space tables, additive columns, indexes, and seeds."""
        with self._connect() as conn:
            pg = is_postgres_conn(conn)
            ddl_parent = """
                CREATE TABLE IF NOT EXISTS ultron_schema_meta (
                    key TEXT PRIMARY KEY,
                    value_int INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0.0
                );

                CREATE TABLE IF NOT EXISTS study_subjects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    color_hex TEXT NOT NULL DEFAULT '#d99b43',
                    icon TEXT NOT NULL DEFAULT 'book',
                    target_weekly_min INTEGER NOT NULL DEFAULT 300,
                    archived INTEGER NOT NULL DEFAULT 0,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS study_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    topic_text TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'backlog',
                    priority INTEGER NOT NULL DEFAULT 2,
                    estimated_pomodoros INTEGER NOT NULL DEFAULT 1,
                    completed_pomodoros INTEGER NOT NULL DEFAULT 0,
                    due_date TEXT NOT NULL DEFAULT '',
                    scheduled_date TEXT NOT NULL DEFAULT '',
                    position INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    completed_at REAL
                );

                CREATE TABLE IF NOT EXISTS study_plan_blocks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plan_date TEXT NOT NULL,
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    task_id INTEGER REFERENCES study_tasks(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    start_hhmm TEXT NOT NULL,
                    duration_min INTEGER NOT NULL DEFAULT 25,
                    status TEXT NOT NULL DEFAULT 'scheduled',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS study_timer_state (
                    slot TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'idle',
                    preset_key TEXT NOT NULL DEFAULT 'pomodoro_25_5',
                    phase TEXT NOT NULL DEFAULT 'work',
                    cycle_index INTEGER NOT NULL DEFAULT 1,
                    target_cycles INTEGER NOT NULL DEFAULT 4,
                    work_sec INTEGER NOT NULL DEFAULT 1500,
                    short_break_sec INTEGER NOT NULL DEFAULT 300,
                    long_break_sec INTEGER NOT NULL DEFAULT 900,
                    duration_sec INTEGER NOT NULL DEFAULT 1500,
                    accumulated_sec REAL NOT NULL DEFAULT 0.0,
                    last_resumed_epoch REAL NOT NULL DEFAULT 0.0,
                    clock_valid INTEGER NOT NULL DEFAULT 1,
                    subject TEXT NOT NULL DEFAULT 'Core Learning',
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    topic_text TEXT NOT NULL DEFAULT '',
                    task_id INTEGER REFERENCES study_tasks(id) ON DELETE SET NULL,
                    active_commit_id TEXT NOT NULL DEFAULT '',
                    laps_json TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS study_backgrounds (
                    id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    stored_filename TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS study_background_blobs (
                    bg_id TEXT PRIMARY KEY REFERENCES study_backgrounds(id) ON DELETE CASCADE,
                    mime_type TEXT NOT NULL,
                    image_bytes BLOB NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS study_goals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL DEFAULT 'daily',
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE CASCADE,
                    target_minutes INTEGER NOT NULL DEFAULT 120,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_study_rollups (
                    day_key TEXT PRIMARY KEY,
                    countdown_minutes REAL NOT NULL DEFAULT 0.0,
                    stopwatch_minutes REAL NOT NULL DEFAULT 0.0,
                    merged_active_minutes REAL NOT NULL DEFAULT 0.0,
                    sessions_count INTEGER NOT NULL DEFAULT 0,
                    pomodoros_count INTEGER NOT NULL DEFAULT 0,
                    goal_met INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS achievements (
                    code TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    category TEXT NOT NULL,
                    threshold REAL NOT NULL DEFAULT 1.0,
                    progress_value REAL NOT NULL DEFAULT 0.0,
                    unlocked_at REAL
                );

                CREATE TABLE IF NOT EXISTS study_room_state (
                    room_id TEXT PRIMARY KEY,
                    host_label TEXT NOT NULL DEFAULT 'Solo Study Desk',
                    ambient_theme TEXT NOT NULL DEFAULT 'library_lamp',
                    active_participants_json TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    surface TEXT NOT NULL CHECK (surface IN ('main', 'study')),
                    title TEXT NOT NULL DEFAULT 'New conversation',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0,
                    deleted_at REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_message_at REAL NOT NULL,
                    last_seq INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS conversation_messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    turn_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                    content TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL CHECK (status IN ('saved', 'generating', 'completed', 'interrupted', 'failed')),
                    idempotency_key TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE (conversation_id, seq),
                    UNIQUE (conversation_id, turn_id, role),
                    UNIQUE (conversation_id, idempotency_key)
                );

                CREATE INDEX IF NOT EXISTS idx_conversations_owner_surface_updated
                    ON conversations(owner_key, surface, deleted_at, archived, updated_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_conversation_messages_page
                    ON conversation_messages(conversation_id, seq DESC);

                CREATE TABLE IF NOT EXISTS learning_memories (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    memory_type TEXT NOT NULL CHECK (memory_type IN ('academic_goal', 'learning_preference', 'knowledge_gap')),
                    content TEXT NOT NULL,
                    memory_key TEXT NOT NULL,
                    source_surface TEXT NOT NULL CHECK (source_surface IN ('main', 'study')),
                    source_conversation_id TEXT REFERENCES conversations(id) ON DELETE SET NULL,
                    source_message_id TEXT REFERENCES conversation_messages(id) ON DELETE SET NULL,
                    confidence REAL NOT NULL DEFAULT 0.5 CHECK (confidence >= 0.0 AND confidence <= 1.0),
                    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'review', 'dismissed', 'superseded')),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_confirmed_at REAL NOT NULL,
                    user_edited INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (owner_key, memory_key)
                );

                CREATE INDEX IF NOT EXISTS idx_learning_memories_owner_status
                    ON learning_memories(owner_key, status, memory_type, updated_at DESC);

                CREATE TABLE IF NOT EXISTS academic_goals (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    exam_name TEXT NOT NULL DEFAULT '',
                    exam_date TEXT,
                    target_date TEXT,
                    parent_goal_id TEXT REFERENCES academic_goals(id) ON DELETE CASCADE,
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'archived', 'on_hold')),
                    priority INTEGER NOT NULL DEFAULT 1 CHECK (priority >= 1 AND priority <= 5),
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    completed_at REAL
                );

                CREATE INDEX IF NOT EXISTS idx_academic_goals_owner_status
                    ON academic_goals(owner_key, status, priority DESC, sort_order, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_academic_goals_parent
                    ON academic_goals(parent_goal_id);

                CREATE TABLE IF NOT EXISTS academic_nodes (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    goal_id TEXT NOT NULL REFERENCES academic_goals(id) ON DELETE CASCADE,
                    node_type TEXT NOT NULL CHECK (node_type IN ('exam', 'course', 'chapter', 'concept', 'topic')),
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    parent_node_id TEXT REFERENCES academic_nodes(id) ON DELETE CASCADE,
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    -- study_topics has a TEXT primary key ("topic"), not "id", so a
                    -- referencing FK here causes a SQLite "foreign key mismatch" that
                    -- breaks every cascade delete on academic tables. Keep plain column.
                    topic_id INTEGER,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    is_milestone INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_academic_nodes_goal
                    ON academic_nodes(goal_id, node_type, parent_node_id, sort_order);
                CREATE INDEX IF NOT EXISTS idx_academic_nodes_subject
                    ON academic_nodes(subject_id);
                CREATE INDEX IF NOT EXISTS idx_academic_nodes_topic
                    ON academic_nodes(topic_id);

                CREATE TABLE IF NOT EXISTS academic_evidence (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    node_id TEXT NOT NULL REFERENCES academic_nodes(id) ON DELETE CASCADE,
                    evidence_type TEXT NOT NULL CHECK (evidence_type IN ('quiz_correct', 'quiz_incorrect', 'practice_completed', 'session_logged', 'flashcard_review', 'journal_entry', 'mentor_turn', 'manual')),
                    source_ref_id TEXT,
                    source_ref_type TEXT,
                    confidence_delta REAL NOT NULL DEFAULT 0.0,
                    demonstrated_at REAL NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_academic_evidence_node
                    ON academic_evidence(node_id, demonstrated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_academic_evidence_type
                    ON academic_evidence(evidence_type);

                CREATE TABLE IF NOT EXISTS assessments (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    title TEXT NOT NULL,
                    assessment_type TEXT NOT NULL DEFAULT 'quiz' CHECK (assessment_type IN ('quiz', 'practice', 'timed_test', 'mock_exam')),
                    goal_id TEXT REFERENCES academic_goals(id) ON DELETE SET NULL,
                    node_id TEXT REFERENCES academic_nodes(id) ON DELETE SET NULL,
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    topic TEXT NOT NULL DEFAULT '',
                    difficulty TEXT NOT NULL DEFAULT 'medium' CHECK (difficulty IN ('easy', 'medium', 'hard', 'mixed')),
                    time_limit_min INTEGER,
                    source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'ai_generated', 'mistake_reattempt')),
                    questions_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_assessments_owner_created
                    ON assessments(owner_key, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_assessments_node
                    ON assessments(node_id);

                CREATE TABLE IF NOT EXISTS assessment_attempts (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    assessment_id TEXT NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
                    status TEXT NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress', 'submitted', 'abandoned')),
                    started_at REAL NOT NULL,
                    submitted_at REAL,
                    duration_sec REAL,
                    total_questions INTEGER NOT NULL DEFAULT 0,
                    correct_count INTEGER NOT NULL DEFAULT 0,
                    total_score REAL NOT NULL DEFAULT 0.0,
                    max_score REAL NOT NULL DEFAULT 0.0,
                    percentage REAL NOT NULL DEFAULT 0.0,
                    summary_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_assessment_attempts_assessment
                    ON assessment_attempts(owner_key, assessment_id, started_at DESC);

                CREATE TABLE IF NOT EXISTS assessment_responses (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    attempt_id TEXT NOT NULL REFERENCES assessment_attempts(id) ON DELETE CASCADE,
                    assessment_id TEXT NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
                    question_id TEXT NOT NULL,
                    question_type TEXT NOT NULL CHECK (question_type IN ('mcq', 'short_answer', 'descriptive')),
                    user_answer TEXT NOT NULL DEFAULT '',
                    is_correct INTEGER,
                    score REAL NOT NULL DEFAULT 0.0,
                    max_score REAL NOT NULL DEFAULT 1.0,
                    evaluation_status TEXT NOT NULL DEFAULT 'pending' CHECK (evaluation_status IN ('graded_exact', 'graded_ai', 'uncertain', 'pending')),
                    feedback TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_assessment_responses_attempt
                    ON assessment_responses(attempt_id, created_at ASC);
                CREATE INDEX IF NOT EXISTS idx_assessment_responses_mistakes
                    ON assessment_responses(owner_key, is_correct, evaluation_status, created_at DESC);

                CREATE TABLE IF NOT EXISTS knowledge_documents (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    title TEXT NOT NULL,
                    original_filename TEXT NOT NULL DEFAULT '',
                    mime_type TEXT NOT NULL DEFAULT 'text/plain',
                    file_ext TEXT NOT NULL DEFAULT '.txt',
                    byte_size INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT NOT NULL DEFAULT '',
                    storage_backend TEXT NOT NULL DEFAULT 'local',
                    storage_key TEXT NOT NULL DEFAULT '',
                    folder TEXT NOT NULL DEFAULT 'General',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    page_count INTEGER NOT NULL DEFAULT 1,
                    processing_status TEXT NOT NULL DEFAULT 'pending' CHECK (processing_status IN ('pending', 'processing', 'ready', 'failed')),
                    error_message TEXT NOT NULL DEFAULT '',
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    goal_id TEXT REFERENCES academic_goals(id) ON DELETE SET NULL,
                    topic_text TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_knowledge_docs_owner_folder
                    ON knowledge_documents(owner_key, folder, updated_at DESC);

                CREATE TABLE IF NOT EXISTS knowledge_chunks (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    document_id TEXT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
                    chunk_index INTEGER NOT NULL,
                    page_number INTEGER NOT NULL DEFAULT 1,
                    heading TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    char_count INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_doc_page
                    ON knowledge_chunks(document_id, page_number, chunk_index);

                CREATE TABLE IF NOT EXISTS planner_proposals (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    plan_date TEXT NOT NULL,
                    title TEXT NOT NULL,
                    rationale TEXT NOT NULL DEFAULT '',
                    diff_json TEXT NOT NULL DEFAULT '[]',
                    undo_snapshot_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'applied', 'undone', 'dismissed')),
                    created_at REAL NOT NULL,
                    applied_at REAL,
                    undone_at REAL
                );

                CREATE INDEX IF NOT EXISTS idx_planner_proposals_owner_date
                    ON planner_proposals(owner_key, plan_date, created_at DESC);

                CREATE TABLE IF NOT EXISTS study_reminders (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    title TEXT NOT NULL,
                    message TEXT NOT NULL DEFAULT '',
                    remind_at TEXT NOT NULL,
                    remind_epoch REAL NOT NULL,
                    repeat_rule TEXT NOT NULL DEFAULT 'none' CHECK (repeat_rule IN ('none', 'daily', 'weekdays')),
                    enabled INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled', 'triggered', 'dismissed')),
                    last_triggered_at REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_study_reminders_due
                    ON study_reminders(owner_key, enabled, status, remind_epoch ASC);

                CREATE TABLE IF NOT EXISTS google_calendar_connections (
                    slot TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    account_email TEXT NOT NULL DEFAULT '',
                    calendar_id TEXT NOT NULL DEFAULT 'primary',
                    scope TEXT NOT NULL DEFAULT '',
                    access_token_enc TEXT NOT NULL DEFAULT '',
                    refresh_token_enc TEXT NOT NULL DEFAULT '',
                    expires_at REAL NOT NULL DEFAULT 0.0,
                    sync_token TEXT NOT NULL DEFAULT '',
                    last_synced_at REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'disconnected' CHECK (status IN ('connected', 'disconnected', 'error')),
                    updated_at REAL NOT NULL DEFAULT 0.0
                );

                CREATE TABLE IF NOT EXISTS calendar_events (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    google_event_id TEXT UNIQUE,
                    calendar_id TEXT NOT NULL DEFAULT 'primary',
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    start_iso TEXT NOT NULL,
                    end_iso TEXT NOT NULL,
                    all_day INTEGER NOT NULL DEFAULT 0,
                    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
                    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'cancelled')),
                    etag TEXT NOT NULL DEFAULT '',
                    google_updated_at TEXT NOT NULL DEFAULT '',
                    local_updated_at REAL NOT NULL DEFAULT 0.0,
                    sync_state TEXT NOT NULL DEFAULT 'synced' CHECK (sync_state IN ('synced', 'pending_push', 'pending_delete', 'conflict', 'local_only')),
                    study_block_id INTEGER REFERENCES study_plan_blocks(id) ON DELETE SET NULL,
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    source TEXT NOT NULL DEFAULT 'ultron' CHECK (source IN ('google', 'ultron', 'study_planner')),
                    conflict_payload_json TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_calendar_events_start
                    ON calendar_events(owner_key, status, start_iso);

                CREATE TABLE IF NOT EXISTS calendar_pending_actions (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    action_type TEXT NOT NULL CHECK (action_type IN ('create', 'update', 'delete')),
                    event_id TEXT,
                    payload_json TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'cancelled')),
                    created_at REAL NOT NULL,
                    resolved_at REAL
                );

                CREATE INDEX IF NOT EXISTS idx_calendar_pending_actions_status
                    ON calendar_pending_actions(owner_key, status, created_at DESC);

                CREATE TABLE IF NOT EXISTS youtube_videos (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    video_id TEXT NOT NULL UNIQUE,
                    url TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    channel_title TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    thumbnail_url TEXT NOT NULL DEFAULT '',
                    duration_sec INTEGER NOT NULL DEFAULT 0,
                    embed_allowed INTEGER NOT NULL DEFAULT 1,
                    chapters_json TEXT NOT NULL DEFAULT '[]',
                    transcript_text TEXT NOT NULL DEFAULT '',
                    transcript_status TEXT NOT NULL DEFAULT 'unavailable' CHECK (transcript_status IN ('available', 'unavailable', 'partial')),
                    ai_summary TEXT NOT NULL DEFAULT '',
                    classification_confidence REAL NOT NULL DEFAULT 0.0,
                    classification_status TEXT NOT NULL DEFAULT 'unclassified' CHECK (classification_status IN ('confirmed', 'needs_review', 'unclassified')),
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    chapter_node_id TEXT,
                    topic_node_id TEXT,
                    subtopic_text TEXT NOT NULL DEFAULT '',
                    watched_sec INTEGER NOT NULL DEFAULT 0,
                    last_position_sec INTEGER NOT NULL DEFAULT 0,
                    progress_pct REAL NOT NULL DEFAULT 0.0,
                    completion_status TEXT NOT NULL DEFAULT 'not_started' CHECK (completion_status IN ('not_started', 'in_progress', 'completed')),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_watched_at REAL
                );

                CREATE INDEX IF NOT EXISTS idx_youtube_videos_subject
                    ON youtube_videos(owner_key, subject_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS youtube_video_notes (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    video_record_id TEXT NOT NULL REFERENCES youtube_videos(id) ON DELETE CASCADE,
                    timestamp_sec INTEGER NOT NULL DEFAULT 0,
                    content TEXT NOT NULL,
                    topic_node_id TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_youtube_video_notes_vid
                    ON youtube_video_notes(video_record_id, timestamp_sec ASC, created_at ASC);

                CREATE TABLE IF NOT EXISTS youtube_watch_sessions (
                    id TEXT PRIMARY KEY,
                    owner_key TEXT NOT NULL DEFAULT 'primary',
                    video_record_id TEXT NOT NULL REFERENCES youtube_videos(id) ON DELETE CASCADE,
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    topic_node_id TEXT,
                    started_at REAL NOT NULL,
                    ended_at REAL NOT NULL,
                    actual_watched_sec INTEGER NOT NULL DEFAULT 0,
                    unique_covered_sec INTEGER NOT NULL DEFAULT 0,
                    playback_rate REAL NOT NULL DEFAULT 1.0,
                    device_id TEXT NOT NULL DEFAULT '',
                    watch_token TEXT NOT NULL UNIQUE,
                    segments_json TEXT NOT NULL DEFAULT '[]',
                    seek_count INTEGER NOT NULL DEFAULT 0,
                    pause_count INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_yt_watch_sessions_vid
                    ON youtube_watch_sessions(owner_key, video_record_id, ended_at DESC);
                CREATE INDEX IF NOT EXISTS idx_yt_watch_sessions_topic
                    ON youtube_watch_sessions(owner_key, topic_node_id, ended_at DESC);
                """
            # 1. Parent catalog tables first (so foreign keys resolve cleanly)
            conn.executescript(ddl_sqlite_to_postgres(ddl_parent) if pg else ddl_parent)

            # 2. Additive column upgrades on existing ULTRON tables
            self._ensure_column(conn, "study_sessions", "commit_id", "TEXT")
            self._ensure_column(conn, "study_sessions", "timer_mode", "TEXT DEFAULT 'countdown'")
            self._ensure_column(conn, "study_sessions", "pomodoro_phase", "TEXT DEFAULT 'work'")
            self._ensure_column(conn, "study_sessions", "pomodoro_cycle", "INTEGER DEFAULT 0")
            self._ensure_column(
                conn, "study_sessions", "subject_id", "INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL"
            )
            self._ensure_column(conn, "study_sessions", "topic_text", "TEXT DEFAULT ''")
            self._ensure_column(conn, "knowledge_documents", "topic_text", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(
                conn, "study_sessions", "task_id", "INTEGER REFERENCES study_tasks(id) ON DELETE SET NULL"
            )
            self._ensure_column(conn, "study_sessions", "paused_total_sec", "REAL DEFAULT 0.0")
            self._ensure_column(conn, "study_sessions", "completed", "INTEGER DEFAULT 1")

            self._ensure_column(
                conn, "study_topics", "subject_id", "INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL"
            )
            self._ensure_column(conn, "study_topics", "target_minutes", "INTEGER DEFAULT 120")
            self._ensure_column(conn, "study_topics", "priority", "INTEGER DEFAULT 2")

            self._ensure_column(
                conn, "cornell_notes", "subject_id", "INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL"
            )
            self._ensure_column(
                conn, "cornell_notes", "session_id", "INTEGER REFERENCES study_sessions(id) ON DELETE SET NULL"
            )
            self._ensure_column(conn, "cornell_notes", "updated_at", "REAL DEFAULT 0.0")
            self._ensure_column(conn, "youtube_videos", "availability_status", "TEXT NOT NULL DEFAULT 'available'")
            self._ensure_column(conn, "youtube_videos", "knowledge_doc_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "youtube_videos", "last_watch_token", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "youtube_videos", "goal_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "youtube_videos", "exam_node_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "youtube_videos", "course_node_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "youtube_videos", "classification_source", "TEXT NOT NULL DEFAULT 'auto'")
            self._ensure_column(conn, "youtube_videos", "classification_reason", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "youtube_videos", "classification_history_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(conn, "youtube_videos", "concepts_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(conn, "youtube_videos", "chapter_notes_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(conn, "youtube_videos", "watched_segments_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(conn, "youtube_videos", "unique_watched_sec", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "youtube_videos", "coverage_pct", "REAL NOT NULL DEFAULT 0.0")
            self._ensure_column(conn, "youtube_videos", "resume_updated_at", "REAL NOT NULL DEFAULT 0.0")
            self._ensure_column(conn, "youtube_video_notes", "title", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "youtube_video_notes", "subject_id", "INTEGER")
            self._ensure_column(conn, "youtube_video_notes", "goal_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "youtube_video_notes", "cornell_note_id", "INTEGER")
            self._ensure_column(conn, "youtube_video_notes", "client_note_id", "TEXT NOT NULL DEFAULT ''")

            # 3. Child tables referencing study_sessions / cornell_notes
            ddl_child = """
                CREATE TABLE IF NOT EXISTS revision_journal (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
                    topic_text TEXT NOT NULL DEFAULT '',
                    session_id INTEGER REFERENCES study_sessions(id) ON DELETE SET NULL,
                    cornell_note_id INTEGER REFERENCES cornell_notes(id) ON DELETE SET NULL,
                    entry_date TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    key_takeaways TEXT NOT NULL DEFAULT '',
                    mistakes_or_gaps TEXT NOT NULL DEFAULT '',
                    confidence INTEGER NOT NULL DEFAULT 3,
                    next_revision_at REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_study_sessions_commit_id
                    ON study_sessions(commit_id) WHERE commit_id IS NOT NULL;
                CREATE INDEX IF NOT EXISTS idx_study_sessions_start_time
                    ON study_sessions(start_time DESC);
                CREATE INDEX IF NOT EXISTS idx_study_tasks_status_date
                    ON study_tasks(status, scheduled_date);
                CREATE INDEX IF NOT EXISTS idx_study_plan_date
                    ON study_plan_blocks(plan_date, start_hhmm);
                CREATE INDEX IF NOT EXISTS idx_revision_journal_date
                    ON revision_journal(entry_date DESC);
                """
            conn.executescript(ddl_sqlite_to_postgres(ddl_child) if pg else ddl_child)

            # 4. Safe idempotent seeding (ON CONFLICT DO NOTHING; portable across SQLite & PostgreSQL)
            now = time.time()
            conn.execute(
                """INSERT INTO study_timer_state
                   (slot, status, preset_key, phase, duration_sec, work_sec, short_break_sec, long_break_sec, target_cycles, updated_at)
                   VALUES ('countdown', 'idle', 'pomodoro_25_5', 'work', 1500, 1500, 300, 900, 4, ?)
                   ON CONFLICT (slot) DO NOTHING""",
                (now,),
            )
            conn.execute(
                """INSERT INTO study_timer_state
                   (slot, status, preset_key, phase, duration_sec, updated_at)
                   VALUES ('stopwatch', 'idle', 'stopwatch', 'stopwatch', 0, ?)
                   ON CONFLICT (slot) DO NOTHING""",
                (now,),
            )
            for bg in BUILTIN_BACKGROUNDS:
                conn.execute(
                    """INSERT INTO study_backgrounds
                       (id, label, kind, stored_filename, mime_type, width, height, size_bytes, sha256, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 0, '', ?)
                       ON CONFLICT (id) DO NOTHING""",
                    (bg["id"], bg["label"], bg["kind"], bg["stored_filename"], bg["mime_type"], bg["width"], bg["height"], now),
                )
            for ach in ACHIEVEMENTS_CATALOG:
                conn.execute(
                    """INSERT INTO achievements
                       (code, title, description, category, threshold, progress_value, unlocked_at)
                       VALUES (?, ?, ?, ?, ?, 0.0, NULL)
                       ON CONFLICT (code) DO NOTHING""",
                    (ach["code"], ach["title"], ach["description"], ach["category"], ach["threshold"]),
                )
            existing_goal = conn.execute(
                "SELECT id FROM study_goals WHERE scope = 'daily' AND subject_id IS NULL LIMIT 1"
            ).fetchone()
            if not existing_goal:
                conn.execute(
                    "INSERT INTO study_goals (scope, subject_id, target_minutes, active, created_at) VALUES ('daily', NULL, 120, 1, ?)",
                    (now,),
                )

            if pg:
                conn.execute(
                    """INSERT INTO ultron_schema_meta (key, value_int, updated_at)
                       VALUES ('user_version', ?, ?)
                       ON CONFLICT (key) DO UPDATE SET
                           value_int = CASE
                               WHEN ultron_schema_meta.value_int < EXCLUDED.value_int THEN EXCLUDED.value_int
                               ELSE ultron_schema_meta.value_int
                           END,
                           updated_at = EXCLUDED.updated_at""",
                    (STUDY_SCHEMA_VERSION, now),
                )
            else:
                cur_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
                if cur_ver < STUDY_SCHEMA_VERSION:
                    conn.execute(f"PRAGMA user_version = {STUDY_SCHEMA_VERSION}")

        # Seed default prefs without clobbering existing user settings
        if self.db.get_habit("study_space_prefs") is None:
            self.db.set_habit("study_space_prefs", dict(DEFAULT_STUDY_PREFS))

        # Backfill daily rollups from existing study_sessions safely if empty
        self.recompute_all_daily_rollups()
        return self.db.verify_integrity()

    # ==========================================================
    # PREFERENCES & BACKUP HELPERS
    # ==========================================================
    def get_prefs(self) -> Dict[str, Any]:
        saved = self.db.get_habit("study_space_prefs", {})
        merged = dict(DEFAULT_STUDY_PREFS)
        if isinstance(saved, dict):
            merged.update(saved)
        return merged

    def update_prefs(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        prefs = self.get_prefs()
        prefs.update(updates)
        self.db.set_habit("study_space_prefs", prefs)
        return prefs

    def reset_background_prefs(self) -> Dict[str, Any]:
        return self.update_prefs(
            {
                "active_background_id": DEFAULT_STUDY_PREFS["active_background_id"],
                "bg_fit": DEFAULT_STUDY_PREFS["bg_fit"],
                "bg_pos_x": DEFAULT_STUDY_PREFS["bg_pos_x"],
                "bg_pos_y": DEFAULT_STUDY_PREFS["bg_pos_y"],
                "bg_brightness": DEFAULT_STUDY_PREFS["bg_brightness"],
                "bg_overlay_opacity": DEFAULT_STUDY_PREFS["bg_overlay_opacity"],
            }
        )

    # ==========================================================
    # DURABLE DUAL-TIMER CHECKPOINTS
    # ==========================================================
    def get_timer_state(self, slot: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM study_timer_state WHERE slot = ?", (slot,)).fetchone()
            if not row:
                return None
            out = dict(row)
            try:
                out["laps"] = json.loads(out.pop("laps_json", "[]") or "[]")
            except Exception:
                out["laps"] = []
            return out

    def save_timer_state(self, slot: str, state: Dict[str, Any]) -> Dict[str, Any]:
        laps_json = json.dumps(state.get("laps", []))
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """UPDATE study_timer_state
                   SET status = ?, preset_key = ?, phase = ?, cycle_index = ?, target_cycles = ?,
                       work_sec = ?, short_break_sec = ?, long_break_sec = ?, duration_sec = ?,
                       accumulated_sec = ?, last_resumed_epoch = ?, clock_valid = ?,
                       subject = ?, subject_id = ?, topic_text = ?, task_id = ?,
                       active_commit_id = ?, laps_json = ?, updated_at = ?
                   WHERE slot = ?""",
                (
                    state.get("status", "idle"),
                    state.get("preset_key", "pomodoro_25_5" if slot == "countdown" else "stopwatch"),
                    state.get("phase", "work" if slot == "countdown" else "stopwatch"),
                    int(state.get("cycle_index", 1)),
                    int(state.get("target_cycles", 4)),
                    int(state.get("work_sec", 1500)),
                    int(state.get("short_break_sec", 300)),
                    int(state.get("long_break_sec", 900)),
                    int(state.get("duration_sec", 1500)),
                    float(state.get("accumulated_sec", 0.0)),
                    float(state.get("last_resumed_epoch", 0.0)),
                    1 if state.get("clock_valid", True) else 0,
                    str(state.get("subject", "Core Learning")),
                    state.get("subject_id"),
                    str(state.get("topic_text", "")),
                    state.get("task_id"),
                    str(state.get("active_commit_id", "")),
                    laps_json,
                    now,
                    slot,
                ),
            )
        return self.get_timer_state(slot) or {}

    # ==========================================================
    # IDEMPOTENT SESSION RECORDING & OVERLAP-SAFE ANALYTICS
    # ==========================================================
    def record_session(
        self,
        *,
        commit_id: str,
        start_time: float,
        end_time: float,
        subject: str,
        timer_mode: str = "countdown",
        pomodoro_phase: str = "work",
        pomodoro_cycle: int = 0,
        target_minutes: int = 25,
        focus_score: float = 100.0,
        distraction_count: int = 0,
        paused_total_sec: float = 0.0,
        completed: bool = True,
        subject_id: Optional[int] = None,
        topic_text: str = "",
        task_id: Optional[int] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        """Records a study session idempotently using unique `commit_id`."""
        clean_commit = (commit_id or "").strip()
        if not clean_commit:
            raise ValueError("commit_id is required for idempotent session recording")

        start_ts = max(0.0, float(start_time))
        end_ts = max(start_ts, float(end_time))
        actual_min = round(max(0.0, (end_ts - start_ts) - max(0.0, float(paused_total_sec))) / 60.0, 2)
        if actual_min == 0.0 and end_ts > start_ts:
            actual_min = round((end_ts - start_ts) / 60.0, 2)

        t_mode = timer_mode if timer_mode in ("countdown", "stopwatch") else "countdown"
        clean_subject = (subject or "").strip() or "Core Learning"
        resolved_subject_id = self.sync_subject_id(clean_subject, subject_id)

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM study_sessions WHERE commit_id = ?", (clean_commit,)
            ).fetchone()
            if existing:
                return {"duplicate": True, "session": dict(existing)}

            try:
                row_id = insert_returning_id(
                    conn,
                    """INSERT INTO study_sessions
                       (start_time, end_time, subject, target_minutes, actual_minutes,
                        focus_score, distraction_count, notes, commit_id, timer_mode,
                        pomodoro_phase, pomodoro_cycle, subject_id, topic_text, task_id,
                        paused_total_sec, completed)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        start_ts,
                        end_ts,
                        clean_subject,
                        int(target_minutes),
                        actual_min,
                        float(focus_score),
                        int(distraction_count),
                        notes,
                        clean_commit,
                        t_mode,
                        pomodoro_phase,
                        int(pomodoro_cycle),
                        resolved_subject_id,
                        topic_text.strip(),
                        task_id,
                        float(paused_total_sec),
                        1 if completed else 0,
                    ),
                )
                if completed and task_id and t_mode == "countdown" and pomodoro_phase == "work":
                    conn.execute(
                        "UPDATE study_tasks SET completed_pomodoros = completed_pomodoros + 1 WHERE id = ?",
                        (task_id,),
                    )
                clean_topic = (topic_text or "").strip()
                if clean_topic and actual_min > 0:
                    conn.execute(
                        """UPDATE study_topics
                           SET total_minutes = COALESCE(total_minutes, 0) + ?,
                               last_studied_at = ?
                           WHERE LOWER(TRIM(topic)) = LOWER(TRIM(?))""",
                        (actual_min, end_ts, clean_topic),
                    )
            except DBIntegrityError:
                conn.rollback()
                row = conn.execute(
                    "SELECT * FROM study_sessions WHERE commit_id = ?", (clean_commit,)
                ).fetchone()
                if not row:
                    raise
                return {"duplicate": True, "session": dict(row)}

            inserted = conn.execute("SELECT * FROM study_sessions WHERE id = ?", (row_id,)).fetchone()

        day_k = local_day_key(end_ts or time.time())
        self.recompute_daily_rollup(day_k)
        self.evaluate_achievements()
        return {"duplicate": False, "session": dict(inserted)}

    def get_session_by_commit_id(self, commit_id: str) -> Optional[Dict[str, Any]]:
        if not commit_id:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM study_sessions WHERE commit_id = ?", (commit_id,)).fetchone()
            return dict(row) if row else None

    def list_sessions(self, day_key: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if day_key:
                start_b, end_b = _day_bounds_epoch(day_key)
                rows = conn.execute(
                    """SELECT * FROM study_sessions
                       WHERE COALESCE(end_time, start_time) >= ? AND COALESCE(end_time, start_time) < ?
                       ORDER BY start_time DESC LIMIT ?""",
                    (start_b, end_b, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM study_sessions ORDER BY start_time DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    def recompute_daily_rollup(self, day_key: str) -> Dict[str, Any]:
        """Recomputes countdown, stopwatch, and union-merged active minutes for `day_key`."""
        start_b, end_b = _day_bounds_epoch(day_key)
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT start_time, end_time, actual_minutes, timer_mode, pomodoro_phase, completed
                   FROM study_sessions
                   WHERE COALESCE(end_time, start_time) >= ? AND COALESCE(end_time, start_time) < ?""",
                (start_b, end_b),
            ).fetchall()

            goal_row = conn.execute(
                "SELECT target_minutes FROM study_goals WHERE scope = 'daily' AND subject_id IS NULL AND active = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            daily_target = float(goal_row["target_minutes"]) if goal_row else 120.0

            countdown_min = 0.0
            stopwatch_min = 0.0
            pomodoros = 0
            intervals: List[Tuple[float, float]] = []

            for r in rows:
                t_mode = (r["timer_mode"] or "countdown").lower()
                mins = max(0.0, float(r["actual_minutes"] or 0.0))
                if t_mode == "stopwatch":
                    stopwatch_min += mins
                else:
                    countdown_min += mins
                    if (r["pomodoro_phase"] or "work") == "work" and int(r["completed"] if r["completed"] is not None else 1) == 1:
                        pomodoros += 1

                s_ts = r["start_time"]
                e_ts = r["end_time"]
                if s_ts and e_ts and float(e_ts) > float(s_ts):
                    intervals.append((float(s_ts), float(e_ts)))
                elif mins > 0 and e_ts:
                    intervals.append((float(e_ts) - mins * 60.0, float(e_ts)))

            merged_min = compute_merged_interval_minutes(intervals)
            if merged_min == 0.0 and (countdown_min + stopwatch_min) > 0:
                merged_min = round(max(countdown_min, stopwatch_min), 2)

            goal_met = 1 if merged_min >= daily_target else 0
            now = time.time()
            conn.execute(
                """INSERT INTO daily_study_rollups
                   (day_key, countdown_minutes, stopwatch_minutes, merged_active_minutes, sessions_count, pomodoros_count, goal_met, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(day_key) DO UPDATE SET
                       countdown_minutes = excluded.countdown_minutes,
                       stopwatch_minutes = excluded.stopwatch_minutes,
                       merged_active_minutes = excluded.merged_active_minutes,
                       sessions_count = excluded.sessions_count,
                       pomodoros_count = excluded.pomodoros_count,
                       goal_met = excluded.goal_met,
                       updated_at = excluded.updated_at""",
                (day_key, round(countdown_min, 2), round(stopwatch_min, 2), merged_min, len(rows), pomodoros, goal_met, now),
            )
            row = conn.execute("SELECT * FROM daily_study_rollups WHERE day_key = ?", (day_key,)).fetchone()
            return dict(row)

    def recompute_all_daily_rollups(self) -> int:
        with self._connect() as conn:
            ts_rows = conn.execute(
                "SELECT COALESCE(end_time, start_time) as ts FROM study_sessions WHERE COALESCE(end_time, start_time) IS NOT NULL"
            ).fetchall()
            days = sorted({local_day_key(float(r["ts"])) for r in ts_rows if r["ts"] is not None})
        for dk in days:
            self.recompute_daily_rollup(dk)
        return len(days)

    # ==========================================================
    # SUBJECTS CRUD
    # ==========================================================
    def sync_subject_id(self, subject_name: str, subject_id: Optional[int] = None) -> Optional[int]:
        """Ensures subject_id matches subject_name (resolving by name if missing or mismatched)."""
        clean = (subject_name or "").strip().lower()
        with self._connect() as conn:
            if subject_id is not None:
                row = conn.execute("SELECT id, name FROM study_subjects WHERE id = ?", (int(subject_id),)).fetchone()
                if row and ((not clean) or (row["name"] or "").strip().lower() == clean):
                    return int(row["id"])
            if clean:
                row = conn.execute(
                    "SELECT id FROM study_subjects WHERE LOWER(TRIM(name)) = ? LIMIT 1",
                    (clean,),
                ).fetchone()
                if row:
                    return int(row["id"])
        return None

    def list_subjects(self, include_archived: bool = False) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if include_archived:
                rows = conn.execute("SELECT * FROM study_subjects ORDER BY sort_order ASC, name ASC").fetchall()
            else:
                rows = conn.execute("SELECT * FROM study_subjects WHERE archived = 0 ORDER BY sort_order ASC, name ASC").fetchall()
            sess_rows = conn.execute(
                "SELECT subject_id, subject, COALESCE(actual_minutes, 0) AS mins FROM study_sessions"
            ).fetchall()

        subjects = [dict(r) for r in rows]
        name_to_id = {(s.get("name") or "").strip().lower(): int(s["id"]) for s in subjects}
        by_id: Dict[int, float] = {}
        for sr in sess_rows:
            mins = float(sr["mins"] or 0.0)
            key = (sr["subject"] or "").strip().lower()
            if key in name_to_id:
                sid = name_to_id[key]
                by_id[sid] = by_id.get(sid, 0.0) + mins
            elif sr["subject_id"] is not None:
                sid = int(sr["subject_id"])
                by_id[sid] = by_id.get(sid, 0.0) + mins

        for s in subjects:
            sid = int(s["id"])
            s["total_minutes"] = round(by_id.get(sid, 0.0), 1)
        return subjects

    def list_topics_with_stats(self) -> List[Dict[str, Any]]:
        topics = self.db.get_study_topics()
        with self._connect() as conn:
            sess_rows = conn.execute(
                "SELECT topic_text, subject, COALESCE(actual_minutes, 0) AS mins FROM study_sessions"
            ).fetchall()
        by_topic: Dict[str, float] = {}
        for sr in sess_rows:
            mins = float(sr["mins"] or 0.0)
            t_key = (sr["topic_text"] or "").strip().lower()
            if t_key:
                by_topic[t_key] = by_topic.get(t_key, 0.0) + mins
            else:
                s_key = (sr["subject"] or "").strip().lower()
                if s_key:
                    by_topic[s_key] = by_topic.get(s_key, 0.0) + mins
        for t in topics:
            key = (t.get("topic") or "").strip().lower()
            stored = float(t.get("total_minutes") or 0.0)
            sess_mins = by_topic.get(key, 0.0)
            t["total_minutes"] = round(max(stored, sess_mins), 1)
        return topics

    def create_subject(self, name: str, color_hex: str = "#d99b43", icon: str = "book", target_weekly_min: int = 300) -> Dict[str, Any]:
        clean = name.strip()
        if not clean:
            raise ValueError("Subject name is required")
        now = time.time()
        with self._connect() as conn:
            sid = insert_returning_id(
                conn,
                """INSERT INTO study_subjects (name, color_hex, icon, target_weekly_min, archived, created_at)
                   VALUES (?, ?, ?, ?, 0, ?)""",
                (clean, color_hex, icon, int(target_weekly_min), now),
            )
            row = conn.execute("SELECT * FROM study_subjects WHERE id = ?", (sid,)).fetchone()
            return dict(row)

    def update_subject(self, subject_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"name", "color_hex", "icon", "target_weekly_min", "archived", "sort_order"}
        fields: List[Tuple[str, Any]] = []
        for k in allowed:
            if k not in updates:
                continue
            val = updates[k]
            if k == "name":
                clean_name = (val or "").strip() if val is None or isinstance(val, str) else str(val).strip()
                if not clean_name:
                    raise ValueError("Subject name cannot be blank.")
                val = clean_name
            elif k == "color_hex":
                if not isinstance(val, str) or not re.match(r"^#[0-9a-fA-F]{6}$", val):
                    raise ValueError("Invalid color_hex; expected #RRGGBB.")
            elif k in ("icon", "target_weekly_min", "archived", "sort_order") and val is None:
                raise ValueError(f"{k} cannot be null.")
            fields.append((k, val))
        if not fields:
            with self._connect() as conn:
                r = conn.execute("SELECT * FROM study_subjects WHERE id = ?", (subject_id,)).fetchone()
                return dict(r) if r else None
        set_sql = ", ".join(f"{k} = ?" for k, _ in fields)
        vals = [v for _, v in fields] + [subject_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE study_subjects SET {set_sql} WHERE id = ?", vals)
            r = conn.execute("SELECT * FROM study_subjects WHERE id = ?", (subject_id,)).fetchone()
            return dict(r) if r else None

    def delete_subject(self, subject_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM study_subjects WHERE id = ?", (subject_id,))
            return cur.rowcount > 0

    def upsert_topic_details(
        self,
        *,
        topic: str,
        subject: str = "",
        subject_id: Optional[int] = None,
        clear_subject_id: bool = False,
        status: Optional[str] = None,
        target_minutes: Optional[int] = None,
        priority: Optional[int] = None,
        notes: Optional[str] = None,
        add_minutes: float = 0.0,
    ) -> List[Dict[str, Any]]:
        clean_topic = topic.strip()
        if not clean_topic:
            raise ValueError("Topic name is required")
        subj_label = subject.strip()
        if subject_id is not None and not clear_subject_id:
            with self._connect() as conn:
                sr = conn.execute("SELECT name FROM study_subjects WHERE id = ?", (int(subject_id),)).fetchone()
                if not sr:
                    raise ValueError("Referenced subject not found.")
                if not subj_label:
                    subj_label = str(sr["name"])
        self.db.upsert_study_topic(
            topic=clean_topic,
            subject=subj_label or clean_topic,
            add_minutes=add_minutes,
            status=status,
        )
        updates: List[Tuple[str, Any]] = []
        if clear_subject_id:
            updates.append(("subject_id", None))
        elif subject_id is not None:
            updates.append(("subject_id", int(subject_id)))
        if subj_label:
            updates.append(("subject", subj_label))
        if target_minutes is not None:
            updates.append(("target_minutes", max(5, int(target_minutes))))
        if priority is not None:
            updates.append(("priority", max(1, min(3, int(priority)))))
        if notes is not None:
            updates.append(("notes", notes))
        if updates:
            set_sql = ", ".join(f"{k} = ?" for k, _ in updates)
            vals = [v for _, v in updates] + [clean_topic.lower()]
            with self._connect() as conn:
                conn.execute(f"UPDATE study_topics SET {set_sql} WHERE lower(topic) = ?", vals)
        return self.db.get_study_topics()

    def delete_topic(self, topic: str) -> bool:
        clean = (topic or "").strip()
        if not clean:
            return False
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM study_topics WHERE lower(topic) = ?", (clean.lower(),))
            return cur.rowcount > 0

    # ==========================================================
    # TASKS & BACKLOG CRUD
    # ==========================================================
    def list_tasks(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM study_tasks WHERE status = ? ORDER BY priority ASC, position ASC, id DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM study_tasks ORDER BY CASE status WHEN 'in_progress' THEN 0 WHEN 'planned' THEN 1 WHEN 'backlog' THEN 2 ELSE 3 END, priority ASC, id DESC"
                ).fetchall()
            return [dict(r) for r in rows]

    def create_task(
        self,
        title: str,
        subject_id: Optional[int] = None,
        topic_text: str = "",
        description: str = "",
        status: str = "backlog",
        priority: int = 2,
        estimated_pomodoros: int = 1,
        due_date: str = "",
        scheduled_date: str = "",
    ) -> Dict[str, Any]:
        clean = title.strip()
        if not clean:
            raise ValueError("Task title is required")
        now = time.time()
        with self._connect() as conn:
            tid = insert_returning_id(
                conn,
                """INSERT INTO study_tasks
                   (subject_id, topic_text, title, description, status, priority, estimated_pomodoros, due_date, scheduled_date, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (subject_id, topic_text.strip(), clean, description, status, int(priority), max(1, int(estimated_pomodoros)), due_date, scheduled_date, now),
            )
            r = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (tid,)).fetchone()
            return dict(r)

    def update_task(self, task_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"subject_id", "topic_text", "title", "description", "status", "priority", "estimated_pomodoros", "completed_pomodoros", "due_date", "scheduled_date", "position"}
        fields: List[Tuple[str, Any]] = []
        for k in allowed:
            if k not in updates:
                continue
            val = updates[k]
            if k == "title":
                clean_title = (val or "").strip() if val is None or isinstance(val, str) else str(val).strip()
                if not clean_title:
                    raise ValueError("Task title cannot be blank.")
                val = clean_title
            elif k == "topic_text":
                val = (val or "").strip() if val is None or isinstance(val, str) else str(val).strip()
            elif k == "status":
                if val not in ("backlog", "planned", "in_progress", "done"):
                    raise ValueError("Invalid task status.")
            elif k in ("description", "due_date", "scheduled_date") and val is None:
                val = ""
            fields.append((k, val))
        if "status" in updates:
            if updates["status"] == "done":
                fields.append(("completed_at", time.time()))
            else:
                fields.append(("completed_at", None))
        if not fields:
            with self._connect() as conn:
                r = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (task_id,)).fetchone()
                return dict(r) if r else None
        set_sql = ", ".join(f"{k} = ?" for k, _ in fields)
        vals = [v for _, v in fields] + [task_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE study_tasks SET {set_sql} WHERE id = ?", vals)
            r = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (task_id,)).fetchone()
            return dict(r) if r else None

    def delete_task(self, task_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM study_tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    # ==========================================================
    # STUDY PLANNER BLOCKS
    # ==========================================================
    def list_plan_blocks(
        self,
        plan_date: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if plan_date:
                rows = conn.execute(
                    "SELECT * FROM study_plan_blocks WHERE plan_date = ? ORDER BY start_hhmm ASC, id ASC",
                    (plan_date,),
                ).fetchall()
            elif start_date and end_date:
                rows = conn.execute(
                    "SELECT * FROM study_plan_blocks WHERE plan_date >= ? AND plan_date <= ? ORDER BY plan_date ASC, start_hhmm ASC, id ASC",
                    (start_date, end_date),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM study_plan_blocks ORDER BY plan_date ASC, start_hhmm ASC LIMIT 200"
                ).fetchall()
            return [dict(r) for r in rows]

    def create_plan_block(
        self,
        plan_date: str,
        title: str,
        start_hhmm: str = "09:00",
        duration_min: int = 25,
        subject_id: Optional[int] = None,
        task_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        clean_date = (plan_date or "").strip()
        if not clean_date:
            raise ValueError("Plan date is required")
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Plan block title is required")
        clean_hhmm = (start_hhmm or "").strip() or "09:00"
        now = time.time()
        with self._connect() as conn:
            bid = insert_returning_id(
                conn,
                """INSERT INTO study_plan_blocks (plan_date, subject_id, task_id, title, start_hhmm, duration_min, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'scheduled', ?)""",
                (clean_date, subject_id, task_id, clean_title, clean_hhmm, max(5, int(duration_min)), now),
            )
            r = conn.execute("SELECT * FROM study_plan_blocks WHERE id = ?", (bid,)).fetchone()
            return dict(r)

    # ==========================================================
    # REVISION JOURNAL
    # ==========================================================
    def list_journal_entries(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM revision_journal ORDER BY entry_date DESC, id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def create_journal_entry(
        self,
        summary: str,
        subject_id: Optional[int] = None,
        topic_text: str = "",
        session_id: Optional[int] = None,
        cornell_note_id: Optional[int] = None,
        key_takeaways: str = "",
        mistakes_or_gaps: str = "",
        confidence: int = 3,
        entry_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean = summary.strip()
        if not clean:
            raise ValueError("Journal summary is required")
        now = time.time()
        e_date = entry_date or local_day_key(now)
        conf = max(1, min(5, int(confidence)))
        with self._connect() as conn:
            jid = insert_returning_id(
                conn,
                """INSERT INTO revision_journal
                   (subject_id, topic_text, session_id, cornell_note_id, entry_date, summary, key_takeaways, mistakes_or_gaps, confidence, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (subject_id, topic_text.strip(), session_id, cornell_note_id, e_date, clean, key_takeaways, mistakes_or_gaps, conf, now, now),
            )
            r = conn.execute("SELECT * FROM revision_journal WHERE id = ?", (jid,)).fetchone()
        self.evaluate_achievements()
        return dict(r)

    # ==========================================================
    # BACKGROUNDS METADATA
    # ==========================================================
    def list_backgrounds(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM study_backgrounds ORDER BY CASE kind WHEN 'builtin' THEN 0 ELSE 1 END, created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def register_background(
        self,
        *,
        bg_id: str,
        label: str,
        stored_filename: str,
        mime_type: str,
        width: int,
        height: int,
        size_bytes: int,
        sha256: str,
        kind: str = "uploaded",
        image_bytes: Optional[bytes] = None,
    ) -> Dict[str, Any]:
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO study_backgrounds
                   (id, label, kind, stored_filename, mime_type, width, height, size_bytes, sha256, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (bg_id, label.strip() or "Custom Wallpaper", kind, stored_filename, mime_type, int(width), int(height), int(size_bytes), sha256, now),
            )
            if image_bytes is not None:
                conn.execute(
                    """INSERT INTO study_background_blobs (bg_id, mime_type, image_bytes, sha256, size_bytes, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT (bg_id) DO UPDATE SET
                           mime_type = EXCLUDED.mime_type,
                           image_bytes = EXCLUDED.image_bytes,
                           sha256 = EXCLUDED.sha256,
                           size_bytes = EXCLUDED.size_bytes""",
                    (bg_id, mime_type, bytes(image_bytes), sha256, len(image_bytes), now),
                )
            r = conn.execute("SELECT * FROM study_backgrounds WHERE id = ?", (bg_id,)).fetchone()
            return dict(r)

    def get_background(self, bg_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM study_backgrounds WHERE id = ?", (bg_id,)).fetchone()
            return dict(r) if r else None

    def delete_background(self, bg_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM study_backgrounds WHERE id = ? AND kind = 'uploaded'", (bg_id,))
            return cur.rowcount > 0

    def save_background_blob(self, *, bg_id: str, mime_type: str, image_bytes: bytes, sha256: str) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO study_background_blobs (bg_id, mime_type, image_bytes, sha256, size_bytes, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT (bg_id) DO UPDATE SET
                       mime_type = EXCLUDED.mime_type,
                       image_bytes = EXCLUDED.image_bytes,
                       sha256 = EXCLUDED.sha256,
                       size_bytes = EXCLUDED.size_bytes""",
                (bg_id, mime_type, bytes(image_bytes), sha256, len(image_bytes), now),
            )

    def get_background_blob(self, bg_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute(
                "SELECT bg_id, mime_type, image_bytes, sha256, size_bytes FROM study_background_blobs WHERE bg_id = ?",
                (bg_id,),
            ).fetchone()
            if not r:
                return None
            return {
                "bg_id": r["bg_id"],
                "mime_type": r["mime_type"],
                "image_bytes": bytes(r["image_bytes"]),
                "sha256": r["sha256"],
                "size_bytes": int(r["size_bytes"]),
            }

    # ==========================================================
    # STREAKS, ROLLUPS & ACHIEVEMENTS
    # ==========================================================
    def get_daily_rollups(self, days: int = 30) -> List[Dict[str, Any]]:
        tz = _get_app_timezone()
        today = datetime.now(tz=tz).date() if tz else datetime.now().date()
        cutoff_day = (today - timedelta(days=max(0, int(days) - 1))).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM daily_study_rollups WHERE day_key >= ? ORDER BY day_key ASC",
                (cutoff_day,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_streak_summary(self) -> Dict[str, Any]:
        today = local_day_key()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT day_key, goal_met, merged_active_minutes FROM daily_study_rollups ORDER BY day_key DESC"
            ).fetchall()
            day_map = {r["day_key"]: dict(r) for r in rows}

        # Calculate current streak allowing today to be in-progress if yesterday met goal
        cur_streak = 0
        cursor_dt = datetime.strptime(today, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        for offset in range(365):
            dk = datetime.fromtimestamp(cursor_dt.timestamp() - offset * 86400, tz=timezone.utc).strftime("%Y-%m-%d")
            info = day_map.get(dk)
            if info and int(info["goal_met"]) == 1:
                cur_streak += 1
            elif offset == 0:
                continue  # Today not yet completed doesn't break yesterday's live streak
            else:
                break

        best_streak = cur_streak
        running = 0
        for dk in sorted(day_map.keys()):
            if int(day_map[dk]["goal_met"]) == 1:
                running += 1
                if running > best_streak:
                    best_streak = running
            else:
                running = 0

        today_info = day_map.get(today, {"merged_active_minutes": 0.0, "goal_met": 0})
        return {
            "current_streak_days": cur_streak,
            "best_streak_days": best_streak,
            "today_merged_minutes": float(today_info.get("merged_active_minutes", 0.0)),
            "today_goal_met": bool(today_info.get("goal_met", 0)),
        }

    def evaluate_achievements(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            tot_sessions = conn.execute("SELECT COUNT(*) FROM study_sessions").fetchone()[0]
            tot_pomos = conn.execute("SELECT COALESCE(SUM(pomodoros_count), 0) FROM daily_study_rollups").fetchone()[0]
            max_day_min = conn.execute("SELECT COALESCE(MAX(merged_active_minutes), 0) FROM daily_study_rollups").fetchone()[0]
            journal_cnt = conn.execute("SELECT COUNT(*) FROM revision_journal").fetchone()[0]
        streak_info = self.get_streak_summary()
        best_streak = float(streak_info["best_streak_days"])

        progress_map = {
            "first_session": float(tot_sessions),
            "pomodoro_four": float(tot_pomos),
            "deep_hour": float(max_day_min),
            "streak_3": best_streak,
            "streak_7": best_streak,
            "journal_five": float(journal_cnt),
        }

        now = time.time()
        with self._connect() as conn:
            for code, val in progress_map.items():
                row = conn.execute("SELECT threshold, unlocked_at FROM achievements WHERE code = ?", (code,)).fetchone()
                if not row:
                    continue
                unlocked = row["unlocked_at"]
                if unlocked is None and val >= float(row["threshold"]):
                    unlocked = now
                conn.execute(
                    "UPDATE achievements SET progress_value = ?, unlocked_at = ? WHERE code = ?",
                    (val, unlocked, code),
                )
            rows = conn.execute("SELECT * FROM achievements ORDER BY category ASC, threshold ASC").fetchall()
            return [dict(r) for r in rows]

    # ==========================================================
    # ADDITIONAL CRUD & ANALYTICS HELPERS (PHASE 2)
    # ==========================================================
    def update_plan_block(self, block_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"plan_date", "subject_id", "task_id", "title", "start_hhmm", "duration_min", "status"}
        fields: List[Tuple[str, Any]] = []
        for k in allowed:
            if k not in updates:
                continue
            val = updates[k]
            if k == "title":
                clean_title = (val or "").strip() if val is None or isinstance(val, str) else str(val).strip()
                if not clean_title:
                    raise ValueError("Plan block title cannot be blank.")
                val = clean_title
            elif k == "plan_date":
                clean_date = (val or "").strip() if val is None or isinstance(val, str) else str(val).strip()
                if not clean_date:
                    raise ValueError("Plan date cannot be blank.")
                val = clean_date
            elif k == "start_hhmm":
                clean_hhmm = (val or "").strip() if val is None or isinstance(val, str) else str(val).strip()
                if not clean_hhmm:
                    raise ValueError("Start time cannot be blank.")
                val = clean_hhmm
            elif k == "status":
                if val not in ("scheduled", "completed", "skipped"):
                    raise ValueError("Invalid plan block status.")
            fields.append((k, val))
        if not fields:
            with self._connect() as conn:
                r = conn.execute("SELECT * FROM study_plan_blocks WHERE id = ?", (block_id,)).fetchone()
                return dict(r) if r else None
        set_sql = ", ".join(f"{k} = ?" for k, _ in fields)
        vals = [v for _, v in fields] + [block_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE study_plan_blocks SET {set_sql} WHERE id = ?", vals)
            r = conn.execute("SELECT * FROM study_plan_blocks WHERE id = ?", (block_id,)).fetchone()
            return dict(r) if r else None

    def delete_plan_block(self, block_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM study_plan_blocks WHERE id = ?", (block_id,))
            return cur.rowcount > 0

    def update_journal_entry(self, entry_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {
            "subject_id",
            "topic_text",
            "session_id",
            "cornell_note_id",
            "entry_date",
            "summary",
            "key_takeaways",
            "mistakes_or_gaps",
            "confidence",
        }
        fields: List[Tuple[str, Any]] = []
        for k in allowed:
            if k not in updates:
                continue
            val = updates[k]
            if k == "summary":
                clean_summary = (val or "").strip() if val is None or isinstance(val, str) else str(val).strip()
                if not clean_summary:
                    raise ValueError("Journal summary cannot be blank.")
                val = clean_summary
            elif k == "entry_date":
                clean_date = (val or "").strip() if val is None or isinstance(val, str) else str(val).strip()
                if not clean_date:
                    raise ValueError("Entry date cannot be blank.")
                val = clean_date
            elif k == "topic_text":
                val = (val or "").strip() if val is None or isinstance(val, str) else str(val).strip()
            elif k in ("key_takeaways", "mistakes_or_gaps") and val is None:
                val = ""
            fields.append((k, val))
        if not fields:
            with self._connect() as conn:
                r = conn.execute("SELECT * FROM revision_journal WHERE id = ?", (entry_id,)).fetchone()
                return dict(r) if r else None
        fields.append(("updated_at", time.time()))
        set_sql = ", ".join(f"{k} = ?" for k, _ in fields)
        vals = [v for _, v in fields] + [entry_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE revision_journal SET {set_sql} WHERE id = ?", vals)
            r = conn.execute("SELECT * FROM revision_journal WHERE id = ?", (entry_id,)).fetchone()
            return dict(r) if r else None

    def delete_journal_entry(self, entry_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM revision_journal WHERE id = ?", (entry_id,))
            return cur.rowcount > 0

    def list_flashcards(self, due_only: bool = False, limit: int = 50) -> List[Dict[str, Any]]:
        now = time.time()
        with self._connect() as conn:
            if due_only:
                rows = conn.execute(
                    "SELECT * FROM flashcards WHERE next_review_at <= ? ORDER BY next_review_at ASC LIMIT ?",
                    (now, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM flashcards ORDER BY next_review_at ASC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_flashcard(self, card_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM flashcards WHERE id = ?", (card_id,)).fetchone()
            return dict(r) if r else None

    def update_flashcard(self, card_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"topic", "question", "answer"}
        fields = [(k, str(updates[k]).strip()) for k in allowed if k in updates and updates[k] is not None]
        if any(not v for _, v in fields):
            raise ValueError("Topic, question, and answer cannot be blank.")
        if not fields:
            return self.get_flashcard(card_id)
        set_sql = ", ".join(f"{k} = ?" for k, _ in fields)
        vals = [v for _, v in fields] + [card_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE flashcards SET {set_sql} WHERE id = ?", vals)
            r = conn.execute("SELECT * FROM flashcards WHERE id = ?", (card_id,)).fetchone()
            return dict(r) if r else None

    def delete_flashcard(self, card_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM flashcards WHERE id = ?", (card_id,))
            return cur.rowcount > 0

    def record_flashcard_fsrs_progress(self, card_id: int, interval_days: int):
        with self._connect() as conn:
            conn.execute(
                "UPDATE flashcards SET repetitions = COALESCE(repetitions, 0) + 1, interval_days = ? WHERE id = ?",
                (max(0, int(interval_days)), card_id),
            )

    def list_cornell_notes(
        self,
        *,
        topic: Optional[str] = None,
        subject_id: Optional[int] = None,
        q: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        where: List[str] = []
        params: List[Any] = []
        if topic and topic.strip():
            where.append("lower(topic) LIKE ?")
            params.append(f"%{topic.strip().lower()}%")
        if subject_id is not None:
            where.append("subject_id = ?")
            params.append(int(subject_id))
        if q and q.strip():
            needle = f"%{q.strip().lower()}%"
            where.append("(lower(topic) LIKE ? OR lower(cues) LIKE ? OR lower(notes) LIKE ? OR lower(summary) LIKE ?)")
            params.extend([needle, needle, needle, needle])
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        params.append(max(1, min(200, int(limit))))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM cornell_notes {where_sql} ORDER BY COALESCE(updated_at, created_at) DESC, id DESC LIMIT ?",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def get_cornell_note(self, note_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM cornell_notes WHERE id = ?", (note_id,)).fetchone()
            return dict(r) if r else None

    def create_cornell_note(
        self,
        *,
        topic: str,
        cues: str,
        notes: str,
        summary: str,
        subject_id: Optional[int] = None,
        session_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        clean_topic = topic.strip()
        if not clean_topic:
            raise ValueError("Cornell note topic is required.")
        now = time.time()
        with self._connect() as conn:
            nid = insert_returning_id(
                conn,
                """INSERT INTO cornell_notes (topic, cues, notes, summary, subject_id, session_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (clean_topic, cues.strip(), notes.strip(), summary.strip(), subject_id, session_id, now, now),
            )
            r = conn.execute("SELECT * FROM cornell_notes WHERE id = ?", (nid,)).fetchone()
            return dict(r)

    def update_cornell_note(self, note_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"topic", "cues", "notes", "summary", "subject_id", "session_id"}
        fields: List[Tuple[str, Any]] = []
        for k in allowed:
            if k in updates:
                val = updates[k]
                if k == "topic":
                    if val is None:
                        raise ValueError("Cornell note topic cannot be blank.")
                    if isinstance(val, str):
                        val = val.strip()
                        if not val:
                            raise ValueError("Cornell note topic cannot be blank.")
                elif isinstance(val, str):
                    val = val.strip()
                fields.append((k, val))
        if not fields:
            return self.get_cornell_note(note_id)
        fields.append(("updated_at", time.time()))
        set_sql = ", ".join(f"{k} = ?" for k, _ in fields)
        vals = [v for _, v in fields] + [note_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE cornell_notes SET {set_sql} WHERE id = ?", vals)
            r = conn.execute("SELECT * FROM cornell_notes WHERE id = ?", (note_id,)).fetchone()
            return dict(r) if r else None

    def delete_cornell_note(self, note_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM cornell_notes WHERE id = ?", (note_id,))
            return cur.rowcount > 0

    def list_goals(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM study_goals WHERE active = 1 ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

    def update_daily_goal(self, target_minutes: int) -> Dict[str, Any]:
        target = max(10, min(720, int(target_minutes)))
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM study_goals WHERE scope = 'daily' AND subject_id IS NULL AND active = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row:
                conn.execute("UPDATE study_goals SET target_minutes = ? WHERE id = ?", (target, row["id"]))
                gid = row["id"]
            else:
                gid = insert_returning_id(
                    conn,
                    "INSERT INTO study_goals (scope, subject_id, target_minutes, active, created_at) VALUES ('daily', NULL, ?, 1, ?)",
                    (target, now),
                )
            res = conn.execute("SELECT * FROM study_goals WHERE id = ?", (gid,)).fetchone()
        self.update_prefs({"daily_goal_min": target})
        self.recompute_daily_rollup(local_day_key())
        return dict(res)

    def get_subject_analytics(self, days: int = 30) -> List[Dict[str, Any]]:
        cutoff = time.time() - (max(1, int(days)) * 86400.0)
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT subject,
                          MAX(subject_id) as subject_id,
                          COUNT(*) as sessions_count,
                          SUM(CASE WHEN COALESCE(timer_mode, 'countdown') = 'countdown' THEN COALESCE(actual_minutes, 0) ELSE 0 END) as countdown_minutes,
                          SUM(CASE WHEN timer_mode = 'stopwatch' THEN COALESCE(actual_minutes, 0) ELSE 0 END) as stopwatch_minutes,
                          AVG(COALESCE(focus_score, 100.0)) as avg_focus_score
                   FROM study_sessions
                   WHERE COALESCE(end_time, start_time) >= ?
                   GROUP BY subject""",
                (cutoff,),
            ).fetchall()
            subj_rows = conn.execute(
                "SELECT id, name, color_hex, target_weekly_min FROM study_subjects"
            ).fetchall()

        by_id = {int(s["id"]): dict(s) for s in subj_rows}
        by_name = {str(s["name"]).strip().lower(): dict(s) for s in subj_rows}

        enriched: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            sid = item.get("subject_id")
            subj_meta = by_id.get(int(sid)) if sid is not None else None
            if subj_meta is None:
                subj_meta = by_name.get(str(item.get("subject") or "").strip().lower())

            cd_min = round(float(item.get("countdown_minutes") or 0.0), 2)
            sw_min = round(float(item.get("stopwatch_minutes") or 0.0), 2)
            item["countdown_minutes"] = cd_min
            item["stopwatch_minutes"] = sw_min
            item["avg_focus_score"] = round(float(item.get("avg_focus_score") or 100.0), 1)
            item["subject_id"] = int(subj_meta["id"]) if subj_meta else sid
            item["color_hex"] = str(subj_meta["color_hex"]) if subj_meta else "#d99b43"
            item["target_weekly_min"] = int(subj_meta["target_weekly_min"]) if subj_meta else 0
            item["total_minutes"] = round(cd_min + sw_min, 2)
            enriched.append(item)
        enriched.sort(key=lambda x: x["total_minutes"], reverse=True)
        return enriched

    # ==========================================================
    # ACADEMIC HIERARCHY & ADAPTIVE EVIDENCE (Phase 7.4)
    # ==========================================================
    def _generate_id(self) -> str:
        """Generate a unique ID using timestamp + random."""
        import uuid
        return str(uuid.uuid4())

    # Academic Goals
    def list_academic_goals(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM academic_goals WHERE owner_key = 'primary' AND status = ? ORDER BY priority DESC, sort_order, created_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM academic_goals WHERE owner_key = 'primary' ORDER BY status, priority DESC, sort_order, created_at DESC"
                ).fetchall()
            return [dict(r) for r in rows]

    def get_academic_goal(self, goal_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM academic_goals WHERE id = ? AND owner_key = 'primary'", (goal_id,)).fetchone()
            return dict(r) if r else None

    def create_academic_goal(
        self,
        title: str,
        description: str = "",
        exam_name: str = "",
        exam_date: Optional[str] = None,
        target_date: Optional[str] = None,
        parent_goal_id: Optional[str] = None,
        subject_id: Optional[int] = None,
        priority: int = 1,
        sort_order: int = 0,
    ) -> Dict[str, Any]:
        now = time.time()
        goal_id = self._generate_id()
        with self._connect() as conn:
            insert_returning_id(
                conn,
                """INSERT INTO academic_goals
                   (id, owner_key, title, description, exam_name, exam_date, target_date,
                    parent_goal_id, subject_id, status, priority, sort_order,
                    created_at, updated_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)""",
                (goal_id, title, description, exam_name, exam_date, target_date,
                 parent_goal_id, subject_id, priority, sort_order, now, now),
            )
            r = conn.execute("SELECT * FROM academic_goals WHERE id = ?", (goal_id,)).fetchone()
        return dict(r)

    def update_academic_goal(self, goal_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"title", "description", "exam_name", "exam_date", "target_date",
                   "parent_goal_id", "subject_id", "status", "priority", "sort_order"}
        filtered = {k: v for k, v in updates.items() if k in allowed}
        if not filtered:
            return self.get_academic_goal(goal_id)
        now = time.time()
        filtered["updated_at"] = now
        if updates.get("status") == "completed":
            filtered["completed_at"] = now
        set_clause = ", ".join(f"{k} = ?" for k in filtered.keys())
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE academic_goals SET {set_clause} WHERE id = ? AND owner_key = 'primary'",
                (*filtered.values(), goal_id),
            )
            if cur.rowcount == 0:
                return None
            r = conn.execute("SELECT * FROM academic_goals WHERE id = ?", (goal_id,)).fetchone()
        return dict(r)

    def delete_academic_goal(self, goal_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM academic_goals WHERE id = ? AND owner_key = 'primary'", (goal_id,))
            return cur.rowcount > 0

    # Academic Nodes
    def list_academic_nodes(self, goal_id: str, node_type: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if node_type:
                rows = conn.execute(
                    "SELECT * FROM academic_nodes WHERE owner_key = 'primary' AND goal_id = ? AND node_type = ? ORDER BY parent_node_id, sort_order",
                    (goal_id, node_type),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM academic_nodes WHERE owner_key = 'primary' AND goal_id = ? ORDER BY node_type, parent_node_id, sort_order",
                    (goal_id,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_academic_node(self, node_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM academic_nodes WHERE id = ? AND owner_key = 'primary'", (node_id,)).fetchone()
            return dict(r) if r else None

    def create_academic_node(
        self,
        goal_id: str,
        node_type: str,
        title: str,
        description: str = "",
        parent_node_id: Optional[str] = None,
        subject_id: Optional[int] = None,
        topic_id: Optional[int] = None,
        sort_order: int = 0,
        is_milestone: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        import json
        now = time.time()
        node_id = self._generate_id()
        metadata_json = json.dumps(metadata or {})
        with self._connect() as conn:
            insert_returning_id(
                conn,
                """INSERT INTO academic_nodes
                   (id, owner_key, goal_id, node_type, title, description, parent_node_id,
                    subject_id, topic_id, sort_order, is_milestone, metadata_json,
                    created_at, updated_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (node_id, goal_id, node_type, title, description, parent_node_id,
                 subject_id, topic_id, sort_order, is_milestone, metadata_json, now, now),
            )
            r = conn.execute("SELECT * FROM academic_nodes WHERE id = ?", (node_id,)).fetchone()
        return dict(r)

    def update_academic_node(self, node_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"title", "description", "parent_node_id", "subject_id", "topic_id",
                   "sort_order", "is_milestone", "metadata_json"}
        filtered = {k: v for k, v in updates.items() if k in allowed}
        if "metadata" in updates:
            filtered["metadata_json"] = json.dumps(updates["metadata"])
        if not filtered:
            return self.get_academic_node(node_id)
        now = time.time()
        filtered["updated_at"] = now
        set_clause = ", ".join(f"{k} = ?" for k in filtered.keys())
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE academic_nodes SET {set_clause} WHERE id = ? AND owner_key = 'primary'",
                (*filtered.values(), node_id),
            )
            if cur.rowcount == 0:
                return None
            r = conn.execute("SELECT * FROM academic_nodes WHERE id = ?", (node_id,)).fetchone()
        return dict(r)

    def delete_academic_node(self, node_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM academic_nodes WHERE id = ? AND owner_key = 'primary'", (node_id,))
            return cur.rowcount > 0

    def get_academic_tree(self, goal_id: str) -> Dict[str, Any]:
        """Get full academic tree for a goal as nested structure."""
        nodes = self.list_academic_nodes(goal_id)
        # Build tree
        node_map = {n["id"]: {**n, "children": []} for n in nodes}
        roots = []
        for node in node_map.values():
            parent_id = node.get("parent_node_id")
            if parent_id and parent_id in node_map:
                node_map[parent_id]["children"].append(node)
            else:
                roots.append(node)
        goal = self.get_academic_goal(goal_id)
        return {"goal": goal, "tree": roots, "nodes": nodes}

    # Academic Evidence - adaptive evidence tracking separate from confidence
    def add_academic_evidence(
        self,
        node_id: str,
        evidence_type: str,
        source_ref_id: Optional[str] = None,
        source_ref_type: Optional[str] = None,
        confidence_delta: float = 0.0,
        demonstrated_at: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        import json
        now = time.time()
        evidence_id = self._generate_id()
        demonstrated_at = demonstrated_at or now
        metadata_json = json.dumps(metadata or {})
        with self._connect() as conn:
            insert_returning_id(
                conn,
                """INSERT INTO academic_evidence
                   (id, owner_key, node_id, evidence_type, source_ref_id, source_ref_type,
                    confidence_delta, demonstrated_at, metadata_json, created_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, ?)""",
                (evidence_id, node_id, evidence_type, source_ref_id, source_ref_type,
                 confidence_delta, demonstrated_at, metadata_json, now),
            )
            r = conn.execute("SELECT * FROM academic_evidence WHERE id = ?", (evidence_id,)).fetchone()
        return dict(r)

    def list_academic_evidence(self, node_id: str, evidence_type: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if evidence_type:
                rows = conn.execute(
                    "SELECT * FROM academic_evidence WHERE owner_key = 'primary' AND node_id = ? AND evidence_type = ? ORDER BY demonstrated_at DESC LIMIT ?",
                    (node_id, evidence_type, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM academic_evidence WHERE owner_key = 'primary' AND node_id = ? ORDER BY demonstrated_at DESC LIMIT ?",
                    (node_id, limit),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_node_evidence_summary(self, node_id: str) -> Dict[str, Any]:
        """Get evidence summary for a node - separates demonstrated evidence from confidence."""
        with self._connect() as conn:
            # Count by type
            rows = conn.execute(
                """SELECT evidence_type, COUNT(*) as count,
                          SUM(confidence_delta) as total_confidence_delta
                   FROM academic_evidence
                   WHERE owner_key = 'primary' AND node_id = ?
                   GROUP BY evidence_type""",
                (node_id,),
            ).fetchall()
            by_type = {r["evidence_type"]: dict(r) for r in rows}
            # Recent evidence
            recent = conn.execute(
                "SELECT * FROM academic_evidence WHERE owner_key = 'primary' AND node_id = ? ORDER BY demonstrated_at DESC LIMIT 10",
                (node_id,),
            ).fetchall()
            return {
                "by_type": by_type,
                "recent": [dict(r) for r in recent],
                "total_events": sum(r["count"] for r in rows),
            }

    def compute_node_mastery(self, node_id: str) -> Dict[str, Any]:
        """
        Compute mastery for a node based on demonstrated evidence.
        Separates confidence (subjective) from demonstrated evidence (objective).
        No weak-topic label from one miss.
        """
        summary = self.get_node_evidence_summary(node_id)
        by_type = summary["by_type"]

        # Weighted evidence scoring
        # quiz_correct: +1.0, quiz_incorrect: -0.3 (not enough for weak label alone)
        # practice_completed: +0.2, session_logged: +0.1
        # flashcard_review: +0.15 per review, journal_entry: +0.25
        # mentor_turn: +0.1, manual: +0.2
        weights = {
            "quiz_correct": 1.0,
            "quiz_incorrect": -0.3,
            "practice_completed": 0.2,
            "session_logged": 0.1,
            "flashcard_review": 0.15,
            "journal_entry": 0.25,
            "mentor_turn": 0.1,
            "manual": 0.2,
        }

        total_score = 0.0
        total_events = 0
        for ev_type, data in by_type.items():
            weight = weights.get(ev_type, 0.0)
            count = data["count"]
            total_score += weight * count
            total_events += count

        # Mastery level 0-100 based on evidence
        # More events = more reliable score
        if total_events == 0:
            mastery = 0.0
            confidence = 0.0
        else:
            # Sigmoid-like scaling: more evidence = more stable mastery
            raw = total_score / max(1, total_events) * 50 + 50  # center around 50
            confidence = min(1.0, total_events / 20.0)  # confidence increases with evidence count
            mastery = max(0.0, min(100.0, raw))

        # No weak-topic label from single miss
        weak_label = False
        if by_type.get("quiz_incorrect", {}).get("count", 0) == 1 and total_events == 1:
            weak_label = False  # explicitly disabled

        return {
            "mastery": round(mastery, 1),
            "confidence": round(confidence, 2),
            "total_events": total_events,
            "weak_label": weak_label,
            "evidence_breakdown": {k: v["count"] for k, v in by_type.items()},
        }

    def get_goal_mastery_summary(self, goal_id: str) -> Dict[str, Any]:
        """Get mastery summary for all nodes in a goal."""
        nodes = self.list_academic_nodes(goal_id)
        node_masteries = []
        for node in nodes:
            mastery = self.compute_node_mastery(node["id"])
            node_masteries.append({
                "node_id": node["id"],
                "node_title": node["title"],
                "node_type": node["node_type"],
                "mastery": mastery["mastery"],
                "confidence": mastery["confidence"],
                "total_events": mastery["total_events"],
            })
        # Aggregate
        avg_mastery = sum(m["mastery"] for m in node_masteries) / len(node_masteries) if node_masteries else 0
        avg_confidence = sum(m["confidence"] for m in node_masteries) / len(node_masteries) if node_masteries else 0
        return {
            "goal_id": goal_id,
            "avg_mastery": round(avg_mastery, 1),
            "avg_confidence": round(avg_confidence, 2),
            "nodes": node_masteries,
            "node_count": len(node_masteries),
        }

    # ==================== Phase 7.5: Assessments & Attempts ====================
    def _decode_assessment_row(self, row: Any) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["questions"] = json.loads(d.get("questions_json") or "[]")
        except Exception:
            d["questions"] = []
        return d

    def create_assessment(
        self,
        *,
        title: str,
        assessment_type: str = "quiz",
        goal_id: Optional[str] = None,
        node_id: Optional[str] = None,
        subject_id: Optional[int] = None,
        topic: str = "",
        difficulty: str = "medium",
        time_limit_min: Optional[int] = None,
        source: str = "manual",
        questions: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Assessment title is required.")
        aid = self._generate_id()
        now = time.time()
        q_list = list(questions or [])
        q_json = json.dumps(q_list)
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO assessments
                   (id, owner_key, title, assessment_type, goal_id, node_id, subject_id,
                    topic, difficulty, time_limit_min, source, questions_json, created_at, updated_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    aid, clean_title, assessment_type, goal_id, node_id, subject_id,
                    (topic or "").strip(), difficulty, time_limit_min, source, q_json, now, now,
                ),
            )
            r = conn.execute("SELECT * FROM assessments WHERE id = ?", (aid,)).fetchone()
        return self._decode_assessment_row(r)

    def get_assessment(self, assessment_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute(
                "SELECT * FROM assessments WHERE id = ? AND owner_key = 'primary'",
                (assessment_id,),
            ).fetchone()
        return self._decode_assessment_row(r) if r else None

    def list_assessments(self, limit: int = 50, node_id: Optional[str] = None) -> List[Dict[str, Any]]:
        lim = max(1, min(200, int(limit)))
        with self._connect() as conn:
            if node_id:
                rows = conn.execute(
                    "SELECT * FROM assessments WHERE owner_key = 'primary' AND node_id = ? ORDER BY created_at DESC LIMIT ?",
                    (node_id, lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM assessments WHERE owner_key = 'primary' ORDER BY created_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        return [self._decode_assessment_row(r) for r in rows]

    def delete_assessment(self, assessment_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM assessments WHERE id = ? AND owner_key = 'primary'",
                (assessment_id,),
            )
            return cur.rowcount > 0

    def create_assessment_attempt(self, assessment_id: str, total_questions: int, max_score: float) -> Dict[str, Any]:
        attempt_id = self._generate_id()
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO assessment_attempts
                   (id, owner_key, assessment_id, status, started_at, total_questions, max_score)
                   VALUES (?, 'primary', ?, 'in_progress', ?, ?, ?)""",
                (attempt_id, assessment_id, now, int(total_questions), float(max_score)),
            )
            r = conn.execute("SELECT * FROM assessment_attempts WHERE id = ?", (attempt_id,)).fetchone()
        return dict(r)

    def get_assessment_attempt(self, attempt_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute(
                "SELECT * FROM assessment_attempts WHERE id = ? AND owner_key = 'primary'",
                (attempt_id,),
            ).fetchone()
        if not r:
            return None
        d = dict(r)
        try:
            d["summary"] = json.loads(d.get("summary_json") or "{}")
        except Exception:
            d["summary"] = {}
        return d

    def list_assessment_attempts(self, assessment_id: Optional[str] = None, limit: int = 30) -> List[Dict[str, Any]]:
        lim = max(1, min(100, int(limit)))
        with self._connect() as conn:
            if assessment_id:
                rows = conn.execute(
                    "SELECT * FROM assessment_attempts WHERE owner_key = 'primary' AND assessment_id = ? ORDER BY started_at DESC LIMIT ?",
                    (assessment_id, lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM assessment_attempts WHERE owner_key = 'primary' ORDER BY started_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["summary"] = json.loads(d.get("summary_json") or "{}")
            except Exception:
                d["summary"] = {}
            out.append(d)
        return out

    def finalize_assessment_attempt(
        self,
        *,
        attempt_id: str,
        assessment_id: str,
        responses: List[Dict[str, Any]],
        correct_count: int,
        total_score: float,
        max_score: float,
        percentage: float,
        summary: Dict[str, Any],
    ) -> Dict[str, Any]:
        now = time.time()
        with self._connect() as conn:
            attempt = conn.execute(
                "SELECT started_at FROM assessment_attempts WHERE id = ? AND owner_key = 'primary'",
                (attempt_id,),
            ).fetchone()
            started_at = float(attempt["started_at"]) if attempt else now
            duration_sec = max(0.0, round(now - started_at, 1))

            for resp in responses:
                rid = self._generate_id()
                conn.execute(
                    """INSERT INTO assessment_responses
                       (id, owner_key, attempt_id, assessment_id, question_id, question_type,
                        user_answer, is_correct, score, max_score, evaluation_status, feedback, created_at)
                       VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        rid, attempt_id, assessment_id,
                        resp["question_id"], resp["question_type"], resp.get("user_answer", ""),
                        resp.get("is_correct"), float(resp.get("score", 0.0)), float(resp.get("max_score", 1.0)),
                        resp.get("evaluation_status", "pending"), resp.get("feedback", ""), now,
                    ),
                )

            conn.execute(
                """UPDATE assessment_attempts
                   SET status = 'submitted',
                       submitted_at = ?,
                       duration_sec = ?,
                       correct_count = ?,
                       total_score = ?,
                       max_score = ?,
                       percentage = ?,
                       summary_json = ?
                   WHERE id = ? AND owner_key = 'primary'""",
                (
                    now, duration_sec, int(correct_count),
                    float(total_score), float(max_score), float(percentage),
                    json.dumps(summary), attempt_id,
                ),
            )
            r = conn.execute("SELECT * FROM assessment_attempts WHERE id = ?", (attempt_id,)).fetchone()
        d = dict(r)
        d["summary"] = summary
        return d

    def list_attempt_responses(self, attempt_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM assessment_responses WHERE owner_key = 'primary' AND attempt_id = ? ORDER BY created_at ASC",
                (attempt_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_assessment_mistakes(self, limit: int = 50) -> List[Dict[str, Any]]:
        lim = max(1, min(200, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT r.*, a.title AS assessment_title, a.topic AS assessment_topic, a.questions_json
                   FROM assessment_responses r
                   JOIN assessments a ON a.id = r.assessment_id
                   WHERE r.owner_key = 'primary'
                     AND (r.is_correct = 0 OR r.evaluation_status = 'uncertain')
                   ORDER BY r.created_at DESC
                   LIMIT ?""",
                (lim,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            q_match = None
            try:
                qs = json.loads(d.pop("questions_json", "[]") or "[]")
                for q in qs:
                    if str(q.get("id")) == str(d.get("question_id")):
                        q_match = q
                        break
            except Exception:
                q_match = None
            d["question"] = q_match
            out.append(d)
        return out
