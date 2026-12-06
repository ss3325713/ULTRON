"""ULTRON Unified Mode & Integrated/Outside Timer Manager.

Manages:
1. Active Modes: 'companion', 'study', 'coding', 'break' (single unified interface, no UI tabs)
2. Integrated Study Timer: automatically included inside Study Mode (adaptive learned duration)
3. Outside Timer: standalone timer when explicitly requested outside Study Mode or as an independent timer
4. Mode transition logging & adaptive pattern reinforcement
"""

import threading
import time
from typing import Dict, Any, Optional, Callable
from memory.db import MemoryDB
from memory.learner import ActivityLearner


VALID_MODES = ("companion", "study", "coding", "break")


class ModeManager:
    def __init__(self, db: MemoryDB, learner: ActivityLearner, speaker=None):
        self.db = db
        self.learner = learner
        self.speaker = speaker
        self.lock = threading.Lock()

        # Active Mode State
        self.mode: str = "companion"
        self.subject: str = "General"
        self.mode_started_at: float = time.time()
        self.active_history_id: Optional[int] = None

        # Integrated Study Timer State
        self.study_timer: Dict[str, Any] = {
            "active": False,
            "paused": False,
            "label": "Study Session",
            "total_sec": 0,
            "remaining_sec": 0,
            "started_at": 0.0,
            "distractions": 0,
        }

        # Outside / Standalone Timer State
        self.outside_timer: Dict[str, Any] = {
            "active": False,
            "paused": False,
            "label": "Timer",
            "total_sec": 0,
            "remaining_sec": 0,
            "started_at": 0.0,
        }

        self.on_state_broadcast: Optional[Callable[[Dict[str, Any]], None]] = None
        self.on_timer_complete: Optional[Callable[[str, str], None]] = None

        self.running = False
        self.tick_thread: Optional[threading.Thread] = None

    def set_dependencies(self, speaker=None):
        if speaker:
            self.speaker = speaker

    def set_callbacks(
        self,
        on_state_broadcast: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_timer_complete: Optional[Callable[[str, str], None]] = None,
    ):
        self.on_state_broadcast = on_state_broadcast
        self.on_timer_complete = on_timer_complete

    def start(self):
        if self.running:
            return
        self.running = True
        self.tick_thread = threading.Thread(target=self._tick_loop, daemon=True)
        self.tick_thread.start()

    def stop(self):
        self.running = False
        if self.tick_thread and self.tick_thread.is_alive():
            self.tick_thread.join(timeout=2.0)

    # ==========================================================
    # MODE SWITCHING
    # ==========================================================
    def set_mode(
        self,
        new_mode: str,
        subject: Optional[str] = None,
        duration_minutes: Optional[int] = None,
        trigger_phrase: str = "",
        window_title: str = "",
        trigger_type: str = "voice",
    ) -> Dict[str, Any]:
        """Switches Ultron seamlessly into a mode and configures integrated study timer if needed."""
        clean_mode = new_mode.lower().strip()
        if clean_mode not in VALID_MODES:
            clean_mode = "companion"

        with self.lock:
            prev_mode = self.mode

            # If leaving active study mode, log completed minutes cleanly
            if prev_mode == "study" and clean_mode != "study":
                self._finalize_study_session_locked()

            if self.active_history_id is not None:
                try:
                    self.db.log_mode_end(self.active_history_id)
                except Exception:
                    pass

            self.mode = clean_mode
            self.mode_started_at = time.time()

            if clean_mode == "study":
                chosen_subj = (subject or "").strip() or "Core Learning"
                self.subject = chosen_subj
                target_min = duration_minutes if (duration_minutes and duration_minutes > 0) else self.learner.get_preferred_study_minutes()
                total_sec = int(target_min * 60)

                # Study Mode automatically includes its integrated timer
                self.study_timer = {
                    "active": True,
                    "paused": False,
                    "label": f"Study: {chosen_subj}",
                    "total_sec": total_sec,
                    "remaining_sec": total_sec,
                    "started_at": time.time(),
                    "distractions": 0,
                }
                self.db.upsert_study_topic(topic=chosen_subj, subject=chosen_subj)
            elif clean_mode == "coding":
                self.subject = (subject or "").strip() or "Software Engineering"
            elif clean_mode == "break":
                self.subject = "Recovery Break"
                # Optionally start a gentle break timer if duration provided
                if duration_minutes and duration_minutes > 0:
                    self._start_outside_timer_locked("Break Timer", duration_minutes * 60)
            else:
                self.subject = "General"

            # Record transition in DB & Learner
            try:
                self.active_history_id = self.db.log_mode_start(
                    mode=clean_mode,
                    subject=self.subject,
                    trigger_type=trigger_type,
                    trigger_phrase=trigger_phrase,
                    window_title=window_title,
                )
                self.learner.record_mode_entry(
                    mode=clean_mode,
                    subject=self.subject,
                    trigger_phrase=trigger_phrase,
                    window_title=window_title,
                    trigger_type=trigger_type,
                )
            except Exception as e:
                print(f"[ModeManager] Mode log notice: {e}")

            snap = self.get_state_unlocked()

        self._emit_broadcast(snap)
        return snap

    def _finalize_study_session_locked(self):
        """Saves completed or partial study session progress when exiting Study Mode or finishing timer."""
        if not self.study_timer.get("active") and self.mode != "study":
            return
        total_sec = self.study_timer.get("total_sec", 0)
        rem_sec = self.study_timer.get("remaining_sec", 0)
        elapsed_min = round(max(0, total_sec - rem_sec) / 60.0, 1)
        if elapsed_min >= 1.0:
            distractions = int(self.study_timer.get("distractions", 0))
            focus_score = max(40.0, min(100.0, 100.0 - distractions * 8.0))
            target_min = max(1, int(total_sec / 60))
            try:
                self.db.add_study_session(
                    subject=self.subject,
                    target_min=target_min,
                    actual_min=elapsed_min,
                    focus_score=focus_score,
                    distractions=distractions,
                )
                self.db.upsert_study_topic(topic=self.subject, subject=self.subject, add_minutes=elapsed_min)
                self.learner.record_study_session(self.subject, elapsed_min, focus_score, distractions)
            except Exception as e:
                print(f"[ModeManager] Session record warning: {e}")

        self.study_timer["active"] = False
        self.study_timer["paused"] = False
        self.study_timer["remaining_sec"] = 0

    def increment_study_distraction(self):
        with self.lock:
            if self.mode == "study" and self.study_timer.get("active"):
                self.study_timer["distractions"] = self.study_timer.get("distractions", 0) + 1

    # ==========================================================
    # TIMERS (INTEGRATED STUDY TIMER & OUTSIDE TIMER)
    # ==========================================================
    def _start_outside_timer_locked(self, label: str, seconds: int):
        self.outside_timer = {
            "active": True,
            "paused": False,
            "label": label,
            "total_sec": seconds,
            "remaining_sec": seconds,
            "started_at": time.time(),
        }

    def start_timer(self, seconds: int, label: str = "Timer", force_outside: bool = False) -> Dict[str, Any]:
        """Starts a timer: updates Study Timer if inside Study Mode unless force_outside=True."""
        secs = max(5, int(seconds))
        with self.lock:
            use_study_timer = (self.mode == "study") and not force_outside
            if use_study_timer:
                self.study_timer["active"] = True
                self.study_timer["paused"] = False
                self.study_timer["total_sec"] = secs
                self.study_timer["remaining_sec"] = secs
                self.study_timer["started_at"] = time.time()
                if label and label != "Timer":
                    self.study_timer["label"] = label
                timer_kind = "study"
            else:
                self._start_outside_timer_locked(label or "Outside Timer", secs)
                timer_kind = "outside"
            snap = self.get_state_unlocked()

        self._emit_broadcast(snap)
        return {"timer_kind": timer_kind, "seconds": secs, "state": snap}

    def control_timer(self, action: str, target: str = "auto", extra_seconds: int = 0) -> Dict[str, Any]:
        """Controls timer: pause, resume, stop/cancel, add_time, reset."""
        act = action.lower().strip()
        with self.lock:
            # Resolve which timer to act on
            if target == "outside":
                t_obj = self.outside_timer
                kind = "outside"
            elif target == "study":
                t_obj = self.study_timer
                kind = "study"
            else:
                # Auto-pick active timer
                if self.mode == "study" and self.study_timer.get("active"):
                    t_obj = self.study_timer
                    kind = "study"
                elif self.outside_timer.get("active"):
                    t_obj = self.outside_timer
                    kind = "outside"
                elif self.study_timer.get("active"):
                    t_obj = self.study_timer
                    kind = "study"
                else:
                    return {"success": False, "message": "There is no active timer right now."}

            if not t_obj.get("active"):
                return {"success": False, "message": f"No active {kind} timer right now."}

            msg = ""
            if act == "pause":
                t_obj["paused"] = True
                msg = f"Paused the {kind} timer."
            elif act == "resume":
                t_obj["paused"] = False
                msg = f"Resumed the {kind} timer."
            elif act in ("stop", "cancel"):
                if kind == "study":
                    self._finalize_study_session_locked()
                else:
                    t_obj["active"] = False
                    t_obj["paused"] = False
                    t_obj["remaining_sec"] = 0
                msg = f"Stopped the {kind} timer."
            elif act == "add":
                t_obj["remaining_sec"] += int(extra_seconds)
                t_obj["total_sec"] += int(extra_seconds)
                mins = max(1, int(extra_seconds // 60))
                msg = f"Added {mins} minutes to your {kind} timer."
            elif act == "reset":
                t_obj["remaining_sec"] = t_obj["total_sec"]
                t_obj["paused"] = False
                msg = f"Reset the {kind} timer."

            snap = self.get_state_unlocked()

        self._emit_broadcast(snap)
        return {"success": True, "timer_kind": kind, "message": msg, "state": snap}

    def get_state_unlocked(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "subject": self.subject,
            "mode_elapsed_sec": int(time.time() - self.mode_started_at),
            "study_timer": dict(self.study_timer),
            "outside_timer": dict(self.outside_timer),
            "preferred_study_min": self.learner.get_preferred_study_minutes(),
        }

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            return self.get_state_unlocked()

    def _emit_broadcast(self, state_snap: Dict[str, Any]):
        if self.on_state_broadcast:
            try:
                self.on_state_broadcast({
                    "type": "mode_update",
                    "mode_state": state_snap,
                })
            except Exception:
                pass

    def _tick_loop(self):
        while self.running:
            time.sleep(1.0)
            completed_events = []
            should_broadcast = False

            with self.lock:
                # 1. Tick Study Timer
                if self.study_timer.get("active") and not self.study_timer.get("paused"):
                    if self.study_timer["remaining_sec"] > 0:
                        self.study_timer["remaining_sec"] -= 1
                        should_broadcast = True
                    if self.study_timer["remaining_sec"] <= 0:
                        subj = self.subject
                        self._finalize_study_session_locked()
                        completed_events.append(("study", subj))
                        should_broadcast = True

                # 2. Tick Outside Timer
                if self.outside_timer.get("active") and not self.outside_timer.get("paused"):
                    if self.outside_timer["remaining_sec"] > 0:
                        self.outside_timer["remaining_sec"] -= 1
                        should_broadcast = True
                    if self.outside_timer["remaining_sec"] <= 0:
                        lbl = self.outside_timer.get("label", "Outside Timer")
                        self.outside_timer["active"] = False
                        self.outside_timer["remaining_sec"] = 0
                        completed_events.append(("outside", lbl))
                        should_broadcast = True

                snap = self.get_state_unlocked() if should_broadcast else None

            if snap:
                self._emit_broadcast(snap)

            for kind, info in completed_events:
                if kind == "study":
                    msg = f"Awesome focus, Sumit! Your study session on {info} is complete. Take a quick water break or ask me for a rapid quiz."
                else:
                    msg = f"Time's up, Sumit! Your {info} has finished."

                if self.on_timer_complete:
                    try:
                        self.on_timer_complete(kind, msg)
                    except Exception:
                        pass
                if self.speaker:
                    self.speaker.speak(msg, block=False)
