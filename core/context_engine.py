"""ULTRON Continuous Perception & Temporal Context Engine.

Accumulates and synthesizes sensory observations over time:
- Camera vision (presence streaks, arrival/departure transitions, fatigue, phone, reading book)
- Desktop activity (continuous focus duration, window switches, coding errors)
- Active Mode & Integrated/Outside Timers (Study Mode, Coding, Break, Companion)
- Adaptive Study Readiness score (learned circadian hours & app signatures)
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
        learner: Optional[ActivityLearner] = None,
        mode_manager=None,
    ):
        self.vision = vision
        self.activity = activity
        self.scheduler = scheduler
        self.db = db
        self.learner = learner
        self.mode_manager = mode_manager

        self.lock = threading.Lock()

        # Temporal Presence Tracking
        self.was_present = False
        self.present_start_time = time.time()
        self.absent_start_time = time.time()

        # Fatigue & Phone Temporal Tracking
        self.drowsy_start_time = 0.0
        self.phone_start_time = 0.0
        self.last_distraction_counted = 0.0

        # Fallback Study State (if mode_manager not attached)
        self.is_studying = False
        self.study_subject = "Core Learning"
        self.study_start_time = time.time()

        # Conversation & Interaction State
        self.last_user_message_time = 0.0
        self.last_ultron_speech_time = 0.0
        self.is_ultron_speaking = False

    def set_mode_manager(self, mode_manager):
        self.mode_manager = mode_manager

    def record_user_message(self, text: str):
        with self.lock:
            self.last_user_message_time = time.time()

    def record_ultron_speech(self, text: str):
        with self.lock:
            self.last_ultron_speech_time = time.time()

    def set_speaking_state(self, speaking: bool):
        with self.lock:
            self.is_ultron_speaking = speaking

    def start_study_session(self, subject: str = "Focus Session"):
        if self.mode_manager:
            self.mode_manager.set_mode("study", subject=subject, trigger_type="manual")
        with self.lock:
            self.is_studying = True
            self.study_subject = subject
            self.study_start_time = time.time()

    def stop_study_session(self):
        if self.mode_manager:
            self.mode_manager.set_mode("companion", trigger_type="manual")
        with self.lock:
            self.is_studying = False

    def get_context_snapshot(self) -> Dict[str, Any]:
        """Synthesizes all current inputs into a cohesive temporal context snapshot."""
        now = time.time()
        v_state = self.vision.get_state()
        a_state = self.activity.get_state()
        m_state = self.mode_manager.get_state() if self.mode_manager else None

        with self.lock:
            camera_active = bool(v_state.get("camera_active", False))
            desk_transition = None

            if camera_active:
                is_present = bool(v_state.get("present", False))
                if is_present != self.was_present:
                    if is_present:
                        away_duration = now - self.absent_start_time
                        if away_duration >= 45.0:
                            desk_transition = "just_arrived"
                        self.present_start_time = now
                    else:
                        presence_duration = now - self.present_start_time
                        if presence_duration >= 60.0:
                            desk_transition = "just_left"
                        self.absent_start_time = now
                    self.was_present = is_present
                presence_duration_sec = (now - self.present_start_time) if is_present else 0.0
                absence_duration_sec = (now - self.absent_start_time) if not is_present else 0.0
            else:
                # Camera is OFF (privacy default): assume active at computer without firing visual transitions
                is_present = True
                presence_duration_sec = now - self.present_start_time
                absence_duration_sec = 0.0
                self.was_present = True

            fatigue = v_state.get("fatigue_level", "normal")
            if fatigue in ["drowsy", "sleeping"]:
                if self.drowsy_start_time == 0.0:
                    self.drowsy_start_time = now
                drowsy_sec = now - self.drowsy_start_time
            else:
                self.drowsy_start_time = 0.0
                drowsy_sec = 0.0

            has_phone = bool(v_state.get("phone_detected", False))
            if has_phone:
                if self.phone_start_time == 0.0:
                    self.phone_start_time = now
                phone_sec = now - self.phone_start_time
                if phone_sec > 60 and (now - self.last_distraction_counted) > 120:
                    self.last_distraction_counted = now
                    if self.mode_manager:
                        self.mode_manager.increment_study_distraction()
            else:
                self.phone_start_time = 0.0
                phone_sec = 0.0

            continuous_focus_sec = a_state.get("continuous_productive_sec", 0)
            continuous_focus_min = round(continuous_focus_sec / 60.0, 1)

            upcoming_task = None
            if self.scheduler:
                pending = self.scheduler.get_pending_tasks()
                if pending:
                    sorted_tasks = sorted(pending, key=lambda t: t.get("remaining_seconds", 99999))
                    if sorted_tasks and sorted_tasks[0].get("remaining_seconds", 99999) <= 120:
                        upcoming_task = sorted_tasks[0]

            if m_state:
                active_mode = m_state["mode"]
                study_subj = m_state["subject"]
                is_studying = (active_mode == "study")
                mode_elapsed_sec = m_state["mode_elapsed_sec"]
                study_timer = m_state["study_timer"]
                if is_studying and study_timer.get("active"):
                    study_min = round((study_timer["total_sec"] - study_timer["remaining_sec"]) / 60.0, 1)
                else:
                    study_min = round(mode_elapsed_sec / 60.0, 1) if is_studying else 0.0
            else:
                active_mode = "study" if self.is_studying else "companion"
                study_subj = self.study_subject
                is_studying = self.is_studying
                mode_elapsed_sec = 0
                study_min = round((now - self.study_start_time) / 60.0, 1) if self.is_studying else 0.0

            sec_since_user = (now - self.last_user_message_time) if self.last_user_message_time > 0 else 9999.0
            due_cards = self.db.count_due_flashcards() if self.db else 0

            snapshot = {
                "timestamp": now,
                "camera_active": camera_active,
                "mode": active_mode,
                "mode_elapsed_sec": mode_elapsed_sec,
                "present": is_present,
                "presence_duration_sec": round(presence_duration_sec, 1),
                "absence_duration_sec": round(absence_duration_sec, 1),
                "desk_transition": desk_transition,
                "fatigue_level": fatigue,
                "drowsy_duration_sec": round(drowsy_sec, 1),
                "phone_detected": has_phone,
                "phone_duration_sec": round(phone_sec, 1),
                "reading_book": bool(v_state.get("reading_book", False)),
                "active_window": a_state.get("window_title", "Desktop"),
                "category": a_state.get("category", "neutral"),
                "continuous_focus_min": continuous_focus_min,
                "has_error": a_state.get("has_error", False),
                "error_keyword": a_state.get("error_keyword", ""),
                "error_duration_sec": a_state.get("error_duration_sec", 0),
                "is_studying": is_studying,
                "study_subject": study_subj,
                "study_duration_min": study_min,
                "due_flashcards": due_cards,
                "upcoming_task": upcoming_task,
                "seconds_since_user_speech": round(sec_since_user, 1),
                "is_ultron_speaking": self.is_ultron_speaking,
            }

            if self.learner:
                readiness, reason = self.learner.evaluate_study_readiness(snapshot)
                snapshot["study_readiness_score"] = readiness
                snapshot["study_readiness_reason"] = reason
            else:
                snapshot["study_readiness_score"] = 0.0
                snapshot["study_readiness_reason"] = ""

            return snapshot
