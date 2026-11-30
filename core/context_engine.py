"""ULTRON Continuous Perception & Temporal Context Engine.

Accumulates and synthesizes sensory observations over time:
- Camera vision (presence streaks, arrival/departure transitions, fatigue, phone)
- Desktop activity (continuous focus duration, window switches, coding errors)
- Active tasks & schedules (upcoming events, study sprints)
- Conversational state (interruption locks, recent user prompts)
"""

import time
import threading
from typing import Dict, Any, Optional
from vision.detector import VisionDetector
from system.activity_watcher import ActivityWatcher
from system.scheduler import TaskScheduler
from memory.db import MemoryDB
from memory.learner import ActivityLearner


class ContextEngine:
    def __init__(
        self,
        vision: VisionDetector,
        activity: ActivityWatcher,
        scheduler: Optional[TaskScheduler] = None,
        db: Optional[MemoryDB] = None,
        learner: Optional[ActivityLearner] = None
    ):
        self.vision = vision
        self.activity = activity
        self.scheduler = scheduler
        self.db = db
        self.learner = learner

        self.lock = threading.Lock()

        # Temporal Presence Tracking
        self.was_present = False
        self.present_start_time = time.time()
        self.absent_start_time = time.time()

        # Fatigue & Phone Temporal Tracking
        self.drowsy_start_time = 0.0
        self.phone_start_time = 0.0

        # Study Session State
        self.is_studying = False
        self.study_subject = "Core Learning"
        self.study_start_time = time.time()

        # Conversation & Interaction State
        self.last_user_message_time = 0.0
        self.last_ultron_speech_time = 0.0
        self.is_ultron_speaking = False

    def record_user_message(self, text: str):
        """Called whenever user speaks or submits a message."""
        with self.lock:
            self.last_user_message_time = time.time()

    def record_ultron_speech(self, text: str):
        """Called whenever Ultron speaks."""
        with self.lock:
            self.last_ultron_speech_time = time.time()

    def set_speaking_state(self, speaking: bool):
        with self.lock:
            self.is_ultron_speaking = speaking

    def start_study_session(self, subject: str = "Focus Session"):
        with self.lock:
            self.is_studying = True
            self.study_subject = subject
            self.study_start_time = time.time()
            print(f"[ContextEngine] Study session started: '{subject}'")

    def stop_study_session(self):
        with self.lock:
            self.is_studying = False
            print("[ContextEngine] Study session ended.")

    def get_context_snapshot(self) -> Dict[str, Any]:
        """Synthesizes all current inputs into a cohesive temporal context snapshot."""
        now = time.time()
        v_state = self.vision.get_state()
        a_state = self.activity.get_state()

        with self.lock:
            is_present = bool(v_state.get("present", False))
            desk_transition = None

            # Detect Desk Transitions
            if is_present != self.was_present:
                if is_present:
                    # User was absent and now arrived
                    away_duration = now - self.absent_start_time
                    if away_duration >= 45.0:
                        desk_transition = "just_arrived"
                    self.present_start_time = now
                else:
                    # User was present and now stepped away
                    presence_duration = now - self.present_start_time
                    if presence_duration >= 60.0:
                        desk_transition = "just_left"
                    self.absent_start_time = now
                self.was_present = is_present

            presence_duration_sec = (now - self.present_start_time) if is_present else 0.0
            absence_duration_sec = (now - self.absent_start_time) if not is_present else 0.0

            # Fatigue temporal tracking
            fatigue = v_state.get("fatigue_level", "normal")
            if fatigue in ["drowsy", "sleeping"]:
                if self.drowsy_start_time == 0.0:
                    self.drowsy_start_time = now
                drowsy_sec = now - self.drowsy_start_time
            else:
                self.drowsy_start_time = 0.0
                drowsy_sec = 0.0

            # Phone temporal tracking
            has_phone = bool(v_state.get("phone_detected", False))
            if has_phone:
                if self.phone_start_time == 0.0:
                    self.phone_start_time = now
                phone_sec = now - self.phone_start_time
            else:
                self.phone_start_time = 0.0
                phone_sec = 0.0

            # Focus tracking from activity watcher
            continuous_focus_sec = a_state.get("continuous_productive_sec", 0)
            continuous_focus_min = round(continuous_focus_sec / 60.0, 1)

            # Check upcoming scheduled tasks
            upcoming_task = None
            if self.scheduler:
                pending = self.scheduler.get_pending_tasks()
                if pending:
                    # Find task closest to execution
                    sorted_tasks = sorted(pending, key=lambda t: t.get("remaining_seconds", 99999))
                    if sorted_tasks and sorted_tasks[0].get("remaining_seconds", 99999) <= 120:
                        upcoming_task = sorted_tasks[0]

            # Study session duration
            study_min = round((now - self.study_start_time) / 60.0, 1) if self.is_studying else 0.0

            sec_since_user = (now - self.last_user_message_time) if self.last_user_message_time > 0 else 9999.0

            return {
                "timestamp": now,
                "present": is_present,
                "presence_duration_sec": round(presence_duration_sec, 1),
                "absence_duration_sec": round(absence_duration_sec, 1),
                "desk_transition": desk_transition,
                "fatigue_level": fatigue,
                "drowsy_duration_sec": round(drowsy_sec, 1),
                "phone_detected": has_phone,
                "phone_duration_sec": round(phone_sec, 1),
                "active_window": a_state.get("window_title", "Desktop"),
                "category": a_state.get("category", "neutral"),
                "continuous_focus_min": continuous_focus_min,
                "has_error": a_state.get("has_error", False),
                "error_keyword": a_state.get("error_keyword", ""),
                "error_duration_sec": a_state.get("error_duration_sec", 0),
                "is_studying": self.is_studying,
                "study_subject": self.study_subject,
                "study_duration_min": study_min,
                "upcoming_task": upcoming_task,
                "seconds_since_user_speech": round(sec_since_user, 1),
                "is_ultron_speaking": self.is_ultron_speaking,
            }
