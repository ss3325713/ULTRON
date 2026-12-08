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


class SubjectCreateRequest(BaseModel):
    name: str
    color_hex: str = "#d99b43"
    icon: str = "book"
    target_weekly_min: int = Field(default=300, ge=15, le=4200)


class SubjectUpdateRequest(BaseModel):
    name: Optional[str] = None
    color_hex: Optional[str] = None
    icon: Optional[str] = None
    target_weekly_min: Optional[int] = Field(default=None, ge=15, le=4200)
    archived: Optional[int] = Field(default=None, ge=0, le=1)
    sort_order: Optional[int] = None


class TopicUpsertRequest(BaseModel):
    topic: str
    subject: str = ""
    status: Optional[str] = None
    add_minutes: float = Field(default=0.0, ge=0.0, le=600.0)


class TaskCreateRequest(BaseModel):
    title: str
    subject_id: Optional[int] = None
    topic_text: str = ""
    description: str = ""
    status: str = "backlog"  # backlog | planned | in_progress | done
    priority: int = Field(default=2, ge=1, le=3)
    estimated_pomodoros: int = Field(default=1, ge=1, le=20)
    due_date: str = ""
    scheduled_date: str = ""


class TaskUpdateRequest(BaseModel):
    title: Optional[str] = None
    subject_id: Optional[int] = None
    topic_text: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None
    priority: Optional[int] = Field(default=None, ge=1, le=3)
    estimated_pomodoros: Optional[int] = Field(default=None, ge=1, le=20)
    due_date: Optional[str] = None
    scheduled_date: Optional[str] = None
    position: Optional[int] = None


class PlanBlockCreateRequest(BaseModel):
    plan_date: str
    title: str
    start_hhmm: str = "09:00"
    duration_min: int = Field(default=25, ge=5, le=360)
    subject_id: Optional[int] = None
    task_id: Optional[int] = None


class PlanBlockUpdateRequest(BaseModel):
    plan_date: Optional[str] = None
    title: Optional[str] = None
    start_hhmm: Optional[str] = None
    duration_min: Optional[int] = Field(default=None, ge=5, le=360)
    status: Optional[str] = None
    subject_id: Optional[int] = None
    task_id: Optional[int] = None


class JournalCreateRequest(BaseModel):
    summary: str
    subject_id: Optional[int] = None
    topic_text: str = ""
    session_id: Optional[int] = None
    cornell_note_id: Optional[int] = None
    key_takeaways: str = ""
    mistakes_or_gaps: str = ""
    confidence: int = Field(default=3, ge=1, le=5)
    entry_date: Optional[str] = None


class JournalUpdateRequest(BaseModel):
    summary: Optional[str] = None
    subject_id: Optional[int] = None
    topic_text: Optional[str] = None
    key_takeaways: Optional[str] = None
    mistakes_or_gaps: Optional[str] = None
    confidence: Optional[int] = Field(default=None, ge=1, le=5)
    entry_date: Optional[str] = None


class FlashcardCreateRequest(BaseModel):
    topic: str
    question: str
    answer: str


class FlashcardReviewRequest(BaseModel):
    quality: int = Field(ge=1, le=4)  # 1=Again, 2=Hard, 3=Good, 4=Easy


class CornellCreateRequest(BaseModel):
    topic: str
    cues: str
    notes: str
    summary: str


class GoalUpdateRequest(BaseModel):
    daily_target_minutes: int = Field(ge=10, le=720)
