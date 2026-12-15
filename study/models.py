"""Pydantic request schemas for ULTRON Study Space APIs (Phase 2)."""

from typing import Optional
from pydantic import BaseModel, Field


class CountdownStartRequest(BaseModel):
    preset_key: str = "pomodoro_25_5"  # pomodoro_25_5 | deep_50_10 | custom
    work_minutes: Optional[int] = Field(default=None, ge=1, le=240)
    short_break_minutes: Optional[int] = Field(default=None, ge=1, le=60)
    long_break_minutes: Optional[int] = Field(default=None, ge=1, le=90)
    target_cycles: Optional[int] = Field(default=None, ge=1, le=12)
    phase: Optional[str] = None  # work | short_break | long_break | custom
    subject: Optional[str] = None
    subject_id: Optional[int] = None
    topic_text: str = ""
    task_id: Optional[int] = None
    commit_id: Optional[str] = None


class CountdownControlRequest(BaseModel):
    action: str  # pause | resume | reset | skip_phase | update_context
    subject: Optional[str] = None
    subject_id: Optional[int] = None
    topic_text: Optional[str] = None
    task_id: Optional[int] = None


class StopwatchStartRequest(BaseModel):
    subject: Optional[str] = None
    subject_id: Optional[int] = None
    topic_text: str = ""
    task_id: Optional[int] = None
    commit_id: Optional[str] = None


class StopwatchControlRequest(BaseModel):
    action: str  # pause | resume | reset | lap | update_context
    label: Optional[str] = None
    subject: Optional[str] = None
    subject_id: Optional[int] = None
    topic_text: Optional[str] = None
    task_id: Optional[int] = None


class TimerCommitRequest(BaseModel):
    slot: str  # countdown | stopwatch
    commit_id: Optional[str] = None
    notes: str = ""
    reset_after: bool = True


class BackgroundPrefsRequest(BaseModel):
    active_background_id: Optional[str] = None
    bg_fit: Optional[str] = None  # cover | contain
    bg_pos_x: Optional[int] = Field(default=None, ge=0, le=100)
    bg_pos_y: Optional[int] = Field(default=None, ge=0, le=100)
    bg_brightness: Optional[float] = Field(default=None, ge=0.25, le=1.15)
    bg_overlay_opacity: Optional[float] = Field(default=None, ge=0.15, le=0.85)


class StudyPrefsUpdateRequest(BaseModel):
    pomodoro_work_min: Optional[int] = Field(default=None, ge=1, le=240)
    pomodoro_short_break_min: Optional[int] = Field(default=None, ge=1, le=60)
    pomodoro_long_break_min: Optional[int] = Field(default=None, ge=1, le=90)
    pomodoro_rounds: Optional[int] = Field(default=None, ge=1, le=12)
    daily_goal_min: Optional[int] = Field(default=None, ge=10, le=720)
    ambient_sound: Optional[str] = None
    ambient_volume: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    yt_player_layout: Optional[str] = Field(default=None, pattern="^(right|below|theatre)$")


class SubjectCreateRequest(BaseModel):
    name: str = Field(max_length=120)
    color_hex: str = Field(default="#d99b43", pattern=r"^#[0-9a-fA-F]{6}$")
    icon: str = Field(default="book", max_length=40)
    target_weekly_min: int = Field(default=300, ge=15, le=4200)


class SubjectUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    color_hex: Optional[str] = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    icon: Optional[str] = Field(default=None, max_length=40)
    target_weekly_min: Optional[int] = Field(default=None, ge=15, le=4200)
    archived: Optional[int] = Field(default=None, ge=0, le=1)
    sort_order: Optional[int] = None


class TopicUpsertRequest(BaseModel):
    topic: str = Field(max_length=200)
    subject: str = Field(default="", max_length=120)
    subject_id: Optional[int] = None
    clear_subject: bool = False
    status: Optional[str] = Field(default=None, max_length=40)
    target_minutes: Optional[int] = Field(default=None, ge=5, le=3000)
    priority: Optional[int] = Field(default=None, ge=1, le=3)
    notes: Optional[str] = Field(default=None, max_length=10000)
    add_minutes: float = Field(default=0.0, ge=0.0, le=600.0)


class TaskCreateRequest(BaseModel):
    title: str = Field(max_length=240)
    subject_id: Optional[int] = None
    topic_text: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=10000)
    status: str = Field(default="backlog", max_length=40)  # backlog | planned | in_progress | done
    priority: int = Field(default=2, ge=1, le=3)
    estimated_pomodoros: int = Field(default=1, ge=1, le=20)
    due_date: str = Field(default="", max_length=32)
    scheduled_date: str = Field(default="", max_length=32)


class TaskUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=240)
    subject_id: Optional[int] = None
    topic_text: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = Field(default=None, max_length=10000)
    status: Optional[str] = Field(default=None, max_length=40)
    priority: Optional[int] = Field(default=None, ge=1, le=3)
    estimated_pomodoros: Optional[int] = Field(default=None, ge=1, le=20)
    due_date: Optional[str] = Field(default=None, max_length=32)
    scheduled_date: Optional[str] = Field(default=None, max_length=32)
    position: Optional[int] = None


class PlanBlockCreateRequest(BaseModel):
    plan_date: str = Field(max_length=32)
    title: str = Field(max_length=240)
    start_hhmm: str = Field(default="09:00", max_length=16)
    duration_min: int = Field(default=25, ge=5, le=360)
    subject_id: Optional[int] = None
    task_id: Optional[int] = None


class PlanBlockUpdateRequest(BaseModel):
    plan_date: Optional[str] = Field(default=None, max_length=32)
    title: Optional[str] = Field(default=None, max_length=240)
    start_hhmm: Optional[str] = Field(default=None, max_length=16)
    duration_min: Optional[int] = Field(default=None, ge=5, le=360)
    status: Optional[str] = Field(default=None, max_length=40)
    subject_id: Optional[int] = None
    task_id: Optional[int] = None


class JournalCreateRequest(BaseModel):
    summary: str = Field(max_length=10000)
    subject_id: Optional[int] = None
    topic_text: str = Field(default="", max_length=200)
    session_id: Optional[int] = None
    cornell_note_id: Optional[int] = None
    key_takeaways: str = Field(default="", max_length=10000)
    mistakes_or_gaps: str = Field(default="", max_length=10000)
    confidence: int = Field(default=3, ge=1, le=5)
    entry_date: Optional[str] = Field(default=None, max_length=32)


class JournalUpdateRequest(BaseModel):
    summary: Optional[str] = Field(default=None, max_length=10000)
    subject_id: Optional[int] = None
    topic_text: Optional[str] = Field(default=None, max_length=200)
    session_id: Optional[int] = None
    cornell_note_id: Optional[int] = None
    key_takeaways: Optional[str] = Field(default=None, max_length=10000)
    mistakes_or_gaps: Optional[str] = Field(default=None, max_length=10000)
    confidence: Optional[int] = Field(default=None, ge=1, le=5)
    entry_date: Optional[str] = Field(default=None, max_length=32)


class FlashcardCreateRequest(BaseModel):
    topic: str = Field(max_length=200)
    question: str = Field(max_length=5000)
    answer: str = Field(max_length=10000)


class FlashcardUpdateRequest(BaseModel):
    topic: Optional[str] = Field(default=None, max_length=200)
    question: Optional[str] = Field(default=None, max_length=5000)
    answer: Optional[str] = Field(default=None, max_length=10000)


class FlashcardReviewRequest(BaseModel):
    quality: int = Field(ge=1, le=4)  # 1=Again, 2=Hard, 3=Good, 4=Easy


class CornellCreateRequest(BaseModel):
    topic: str = Field(max_length=200)
    cues: str = Field(max_length=10000)
    notes: str = Field(max_length=20000)
    summary: str = Field(max_length=10000)
    subject_id: Optional[int] = None
    session_id: Optional[int] = None


class CornellUpdateRequest(BaseModel):
    topic: Optional[str] = Field(default=None, max_length=200)
    cues: Optional[str] = Field(default=None, max_length=10000)
    notes: Optional[str] = Field(default=None, max_length=20000)
    summary: Optional[str] = Field(default=None, max_length=10000)
    subject_id: Optional[int] = None
    session_id: Optional[int] = None


class SessionManualCreateRequest(BaseModel):
    subject: str
    actual_minutes: float = Field(ge=1.0, le=600.0)
    subject_id: Optional[int] = None
    topic_text: str = ""
    timer_mode: str = "manual"
    notes: str = ""
    commit_id: Optional[str] = None


class GoalUpdateRequest(BaseModel):
    daily_target_minutes: int = Field(ge=10, le=720)


class MentorAskRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    mode: str = "explain"
    subject: Optional[str] = Field(default=None, max_length=80)
    subject_id: Optional[int] = None
    topic: Optional[str] = Field(default=None, max_length=120)
    speak: bool = False
    conversation_id: Optional[str] = None
    user_message_id: Optional[str] = None
    assistant_message_id: Optional[str] = None

