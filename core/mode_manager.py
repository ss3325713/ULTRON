"""ULTRON Unified Authoritative Mode, Countdown & Stopwatch Manager.

Single authoritative timing coordinator (one `_tick_loop` thread):
1. Companion Hub Modes ('companion', 'study', 'coding', 'break') + outside_timer.
2. Independent Study Space Countdown Slot (Pomodoro work/short-break/long-break cycles + custom).
3. Independent Study Space Stopwatch Slot (count-up elapsed + laps).
4. Monotonic elapsed tracking during active execution + persisted wall-clock checkpoints
   for drift-free restart recovery and system-clock-jump protection.
5. Idempotent session commits & overlap-safe analytics via StudyRepository.
"""

import copy
import threading
import time
import uuid
from typing import Any, Callable, Dict, Optional

from memory.db import MemoryDB
from memory.learner import ActivityLearner
from study.repository import StudyRepository

VALID_MODES = ("companion", "study", "coding", "break")
MIN_EXPLICIT_COMMIT_SEC = 5.0
MAX_REASONABLE_RECOVERY_SEC = 7 * 86400.0
PERIODIC_CHECKPOINT_SEC = 10.0

COUNTDOWN_PRESETS: Dict[str, Dict[str, int]] = {
    "pomodoro_25_5": {"work_sec": 1500, "short_break_sec": 300, "long_break_sec": 900, "target_cycles": 4},
    "deep_50_10": {"work_sec": 3000, "short_break_sec": 600, "long_break_sec": 1200, "target_cycles": 3},
}

_UNSET = object()


class ModeManager:
    def __init__(
        self,
        db: MemoryDB,
        learner: ActivityLearner,
        speaker=None,
        study_repo: Optional[StudyRepository] = None,
    ):
        self.db = db
        self.learner = learner
        self.speaker = speaker
        self.study_repo = study_repo or StudyRepository(self.db)
        self.lock = threading.Lock()

        # Active Companion Mode State
        self.mode: str = "companion"
        self.subject: str = "General"
        self.mode_started_at: float = time.time()
        self.active_history_id: Optional[int] = None

        # Companion Hub Study Timer & Outside Timer (monotonic-backed)
        self.study_timer: Dict[str, Any] = {
            "active": False,
            "paused": False,
            "label": "Study Session",
            "total_sec": 0,
            "remaining_sec": 0,
            "started_at": 0.0,
            "distractions": 0,
            "_accumulated_sec": 0.0,
            "_last_mono": 0.0,
        }

        self.outside_timer: Dict[str, Any] = {
            "active": False,
            "paused": False,
            "label": "Timer",
            "total_sec": 0,
            "remaining_sec": 0,
            "started_at": 0.0,
            "_accumulated_sec": 0.0,
            "_last_mono": 0.0,
        }

        # Study Space Dual Independent Timing Slots
        self._countdown: Dict[str, Any] = self._default_countdown_slot()
        self._stopwatch: Dict[str, Any] = self._default_stopwatch_slot()
        self._last_checkpoint_mono: float = time.monotonic()

        self.on_state_broadcast: Optional[Callable[[Dict[str, Any]], None]] = None
        self.on_timer_complete: Optional[Callable[[str, str], None]] = None

        self.running = False
        self.tick_thread: Optional[threading.Thread] = None

        # Recover durable Study Space timers on startup cleanly
        self.recover_persisted_timers()

    @staticmethod
    def _default_countdown_slot() -> Dict[str, Any]:
        return {
            "slot": "countdown",
            "status": "idle",
            "preset_key": "pomodoro_25_5",
            "phase": "work",
            "cycle_index": 1,
            "target_cycles": 4,
            "work_sec": 1500,
            "short_break_sec": 300,
            "long_break_sec": 900,
            "duration_sec": 1500,
            "accumulated_sec": 0.0,
            "last_resumed_epoch": 0.0,
            "clock_valid": True,
            "subject": "Core Learning",
            "subject_id": None,
            "topic_text": "",
            "task_id": None,
            "active_commit_id": "",
            "laps": [],
            "_last_resumed_mono": 0.0,
            "_session_started_epoch": 0.0,
            "_paused_total_sec": 0.0,
            "_last_paused_epoch": 0.0,
        }

    @staticmethod
    def _default_stopwatch_slot() -> Dict[str, Any]:
        return {
            "slot": "stopwatch",
            "status": "idle",
            "preset_key": "stopwatch",
            "phase": "stopwatch",
            "cycle_index": 1,
            "target_cycles": 1,
            "work_sec": 0,
            "short_break_sec": 0,
            "long_break_sec": 0,
            "duration_sec": 0,
            "accumulated_sec": 0.0,
            "last_resumed_epoch": 0.0,
            "clock_valid": True,
            "subject": "Core Learning",
            "subject_id": None,
            "topic_text": "",
            "task_id": None,
            "active_commit_id": "",
            "laps": [],
            "_last_resumed_mono": 0.0,
            "_session_started_epoch": 0.0,
            "_paused_total_sec": 0.0,
            "_last_paused_epoch": 0.0,
        }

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
        self.tick_thread = threading.Thread(target=self._tick_loop, daemon=True, name="ModeManagerTick")
        self.tick_thread.start()

    def stop(self):
        self.running = False
        self.checkpoint_persisted_timers()
        if self.tick_thread and self.tick_thread.is_alive():
            self.tick_thread.join(timeout=2.0)

    # ==========================================================
    # MONOTONIC & PERSISTED RECOVERY ENGINE
    # ==========================================================
    @staticmethod
    def _slot_elapsed_locked(slot: Dict[str, Any], mono_now: float) -> float:
        acc = max(0.0, float(slot.get("accumulated_sec", 0.0)))
        if slot.get("status") != "running":
            return acc
        mono_anchor = float(slot.get("_last_resumed_mono", 0.0))
        if mono_anchor > 0.0:
            return acc + max(0.0, mono_now - mono_anchor)
        return acc

    def _slot_snapshot_locked(self, slot: Dict[str, Any], mono_now: float, wall_now: float) -> Dict[str, Any]:
        elapsed = self._slot_elapsed_locked(slot, mono_now)
        dur = max(0, int(slot.get("duration_sec", 0)))
        if slot["slot"] == "countdown":
            if slot["status"] == "idle":
                elapsed = 0.0
            remaining = max(0.0, dur - elapsed)
        else:
            remaining = 0.0
        return {
            "slot": slot["slot"],
            "status": slot["status"],
            "preset_key": slot["preset_key"],
            "phase": slot["phase"],
            "cycle_index": int(slot["cycle_index"]),
            "target_cycles": int(slot["target_cycles"]),
            "work_sec": int(slot["work_sec"]),
            "short_break_sec": int(slot["short_break_sec"]),
            "long_break_sec": int(slot["long_break_sec"]),
            "duration_sec": dur,
            "elapsed_sec": round(elapsed, 2),
            "remaining_sec": round(remaining, 2),
            "accumulated_sec": round(float(slot.get("accumulated_sec", 0.0)), 3),
            "last_resumed_epoch": float(slot.get("last_resumed_epoch", 0.0)),
            "clock_valid": bool(slot.get("clock_valid", True)),
            "subject": slot.get("subject", "Core Learning"),
            "subject_id": slot.get("subject_id"),
            "topic_text": slot.get("topic_text", ""),
            "task_id": slot.get("task_id"),
            "active_commit_id": slot.get("active_commit_id", ""),
            "laps": list(slot.get("laps", [])),
            "server_epoch": wall_now,
        }

    def _persist_slot_locked(self, slot: Dict[str, Any], mono_now: Optional[float] = None, wall_now: Optional[float] = None):
        if not self.study_repo:
            return
        m_now = time.monotonic() if mono_now is None else mono_now
        w_now = time.time() if wall_now is None else wall_now
        # Snapshot true accumulated progress up to now cleanly without corrupting running delta
        if slot.get("status") == "running" and float(slot.get("_last_resumed_mono", 0.0)) > 0.0:
            elapsed = self._slot_elapsed_locked(slot, m_now)
            payload = dict(slot)
            payload["accumulated_sec"] = elapsed
            payload["last_resumed_epoch"] = w_now
        else:
            payload = slot
        self.study_repo.save_timer_state(slot["slot"], payload)

    def checkpoint_persisted_timers(self):
        m_now = time.monotonic()
        w_now = time.time()
        with self.lock:
            self._persist_slot_locked(self._countdown, m_now, w_now)
            self._persist_slot_locked(self._stopwatch, m_now, w_now)

    def recover_persisted_timers(self):
        """Loads durable timer checkpoints from SQLite with clock-jump & overdue completion safety."""
        if not self.study_repo:
            return
        mono_now = time.monotonic()
        wall_now = time.time()
        pending_commits = []

        with self.lock:
            for slot_name, target_dict in (("countdown", self._countdown), ("stopwatch", self._stopwatch)):
                saved = self.study_repo.get_timer_state(slot_name)
                if not saved:
                    continue
                for k in (
                    "status", "preset_key", "phase", "cycle_index", "target_cycles",
                    "work_sec", "short_break_sec", "long_break_sec", "duration_sec",
                    "accumulated_sec", "last_resumed_epoch", "subject", "subject_id",
                    "topic_text", "task_id", "active_commit_id", "laps",
                ):
                    if k in saved:
                        target_dict[k] = saved[k]
                target_dict["clock_valid"] = bool(saved.get("clock_valid", 1))

                if target_dict["status"] == "running":
                    wall_anchor = float(target_dict.get("last_resumed_epoch", 0.0))
                    acc = max(0.0, float(target_dict.get("accumulated_sec", 0.0)))
                    if wall_anchor <= 0.0 or wall_now < wall_anchor or (wall_now - wall_anchor) > MAX_REASONABLE_RECOVERY_SEC:
                        # System clock jumped backwards or invalid timestamp: pause safely preserving elapsed
                        target_dict["status"] = "paused"
                        target_dict["clock_valid"] = False
                        target_dict["_last_resumed_mono"] = 0.0
                        target_dict["last_resumed_epoch"] = 0.0
                    else:
                        recovered_elapsed = acc + (wall_now - wall_anchor)
                        target_dict["clock_valid"] = True
                        if slot_name == "countdown" and recovered_elapsed >= float(target_dict["duration_sec"]):
                            dur = float(target_dict["duration_sec"])
                            target_dict["accumulated_sec"] = dur
                            target_dict["_last_resumed_mono"] = 0.0
                            target_dict["last_resumed_epoch"] = 0.0
                            if target_dict.get("phase") in ("work", "custom") and target_dict.get("active_commit_id"):
                                end_ts = wall_anchor + max(0.0, dur - acc)
                                start_ts = max(0.0, end_ts - dur)
                                pending_commits.append({
                                    "commit_id": target_dict["active_commit_id"],
                                    "start_time": start_ts,
                                    "end_time": end_ts,
                                    "subject": target_dict.get("subject", "Core Learning"),
                                    "timer_mode": "countdown",
                                    "pomodoro_phase": target_dict.get("phase", "work"),
                                    "pomodoro_cycle": int(target_dict.get("cycle_index", 1)),
                                    "target_minutes": max(1, int(round(dur / 60.0))),
                                    "subject_id": target_dict.get("subject_id"),
                                    "topic_text": target_dict.get("topic_text", ""),
                                    "task_id": target_dict.get("task_id"),
                                })
                            self._advance_countdown_phase_locked(completed_auto=True)
                        else:
                            target_dict["accumulated_sec"] = recovered_elapsed
                            target_dict["_last_resumed_mono"] = mono_now
                            target_dict["last_resumed_epoch"] = wall_now
                            target_dict["_session_started_epoch"] = max(0.0, wall_now - recovered_elapsed)
                else:
                    target_dict["_last_resumed_mono"] = 0.0
                    if target_dict.get("accumulated_sec", 0.0) > 0 and not target_dict.get("_session_started_epoch"):
                        target_dict["_session_started_epoch"] = max(0.0, wall_now - float(target_dict["accumulated_sec"]))

                self.study_repo.save_timer_state(slot_name, target_dict)

        for item in pending_commits:
            try:
                self.study_repo.record_session(**item)
            except Exception as e:
                print(f"[ModeManager] Recovery commit notice: {e}")

    def _advance_countdown_phase_locked(self, completed_auto: bool = False):
        """Transitions Pomodoro phase cleanly into next ready state (`paused`, waiting for user Start/Resume)."""
        cd = self._countdown
        cur_phase = cd.get("phase", "work")
        cur_cycle = int(cd.get("cycle_index", 1))
        max_cycles = max(1, int(cd.get("target_cycles", 4)))

        if cur_phase == "custom":
            cd["status"] = "completed"
            cd["accumulated_sec"] = float(cd["duration_sec"])
            cd["_last_resumed_mono"] = 0.0
            cd["last_resumed_epoch"] = 0.0
            cd["active_commit_id"] = ""
            return

        if cur_phase == "work":
            if cur_cycle >= max_cycles:
                next_phase = "long_break"
                next_dur = int(cd.get("long_break_sec", 900))
            else:
                next_phase = "short_break"
                next_dur = int(cd.get("short_break_sec", 300))
        elif cur_phase == "short_break":
            next_phase = "work"
            next_dur = int(cd.get("work_sec", 1500))
            cd["cycle_index"] = min(max_cycles, cur_cycle + 1)
        else:  # long_break
            next_phase = "work"
            next_dur = int(cd.get("work_sec", 1500))
            cd["cycle_index"] = 1

        cd["phase"] = next_phase
        cd["duration_sec"] = max(5, next_dur)
        cd["accumulated_sec"] = 0.0
        cd["_last_resumed_mono"] = 0.0
        cd["last_resumed_epoch"] = 0.0
        cd["_session_started_epoch"] = 0.0
        cd["_paused_total_sec"] = 0.0
        cd["_last_paused_epoch"] = 0.0
        cd["active_commit_id"] = uuid.uuid4().hex if next_phase == "work" else ""
        cd["status"] = "paused" if completed_auto else "idle"

    # ==========================================================
    # STUDY SPACE COUNTDOWN & STOPWATCH PUBLIC API
    # ==========================================================
    def _study_timers_snapshot_locked(self, mono_now: float, wall_now: float) -> Dict[str, Any]:
        return {
            "countdown": self._slot_snapshot_locked(self._countdown, mono_now, wall_now),
            "stopwatch": self._slot_snapshot_locked(self._stopwatch, mono_now, wall_now),
            "server_epoch": wall_now,
        }

    def get_study_timers_state(self) -> Dict[str, Any]:
        mono_now = time.monotonic()
        wall_now = time.time()
        with self.lock:
            return self._study_timers_snapshot_locked(mono_now, wall_now)

    def start_study_countdown(
        self,
        *,
        preset_key: str = "pomodoro_25_5",
        work_minutes: Optional[int] = None,
        short_break_minutes: Optional[int] = None,
        long_break_minutes: Optional[int] = None,
        target_cycles: Optional[int] = None,
        phase: Optional[str] = None,
        subject: Optional[str] = None,
        subject_id: Optional[int] = None,
        topic_text: str = "",
        task_id: Optional[int] = None,
        commit_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Starts or configures Study Space Countdown independently of Stopwatch."""
        mono_now = time.monotonic()
        wall_now = time.time()
        preset = COUNTDOWN_PRESETS.get(preset_key, COUNTDOWN_PRESETS["pomodoro_25_5"])

        with self.lock:
            cd = self._countdown
            prev_cd = copy.deepcopy(cd)
            w_sec = int(work_minutes * 60) if work_minutes else int(preset["work_sec"])
            sb_sec = int(short_break_minutes * 60) if short_break_minutes else int(preset["short_break_sec"])
            lb_sec = int(long_break_minutes * 60) if long_break_minutes else int(preset["long_break_sec"])
            cycles = int(target_cycles) if target_cycles else int(preset["target_cycles"])

            chosen_phase = phase or ("custom" if preset_key == "custom" else "work")
            if chosen_phase not in ("work", "short_break", "long_break", "custom"):
                chosen_phase = "work"

            dur_map = {
                "work": w_sec,
                "custom": w_sec,
                "short_break": sb_sec,
                "long_break": lb_sec,
            }
            dur_sec = max(5, dur_map[chosen_phase])

            try:
                cd.update({
                    "status": "running",
                    "preset_key": preset_key,
                    "phase": chosen_phase,
                    "cycle_index": 1 if chosen_phase in ("work", "custom") else cd.get("cycle_index", 1),
                    "target_cycles": max(1, cycles),
                    "work_sec": w_sec,
                    "short_break_sec": sb_sec,
                    "long_break_sec": lb_sec,
                    "duration_sec": dur_sec,
                    "accumulated_sec": 0.0,
                    "last_resumed_epoch": wall_now,
                    "clock_valid": True,
                    "subject": (subject or cd.get("subject") or "Core Learning").strip(),
                    "subject_id": subject_id,
                    "topic_text": (topic_text or "").strip(),
                    "task_id": task_id,
                    "active_commit_id": (commit_id or uuid.uuid4().hex) if chosen_phase in ("work", "custom") else "",
                    "_last_resumed_mono": mono_now,
                    "_session_started_epoch": wall_now,
                    "_paused_total_sec": 0.0,
                    "_last_paused_epoch": 0.0,
                })
                self._persist_slot_locked(cd, mono_now, wall_now)
            except Exception:
                self._countdown = prev_cd
                raise
            snap = {
                "countdown": self._slot_snapshot_locked(cd, mono_now, wall_now),
                "stopwatch": self._slot_snapshot_locked(self._stopwatch, mono_now, wall_now),
                "server_epoch": wall_now,
            }

        self._emit_broadcast({"type": "study_timer_update", "timers": snap})
        return snap

    def control_study_countdown(
        self,
        action: str,
        *,
        subject: Any = _UNSET,
        subject_id: Any = _UNSET,
        topic_text: Any = _UNSET,
        task_id: Any = _UNSET,
    ) -> Dict[str, Any]:
        act = (action or "").lower().strip()
        mono_now = time.monotonic()
        wall_now = time.time()

        with self.lock:
            cd = self._countdown
            prev_cd = copy.deepcopy(cd)
            try:
                if act == "pause":
                    if cd["status"] == "running":
                        cd["accumulated_sec"] = min(float(cd["duration_sec"]), self._slot_elapsed_locked(cd, mono_now))
                        cd["status"] = "paused"
                        cd["_last_resumed_mono"] = 0.0
                        cd["last_resumed_epoch"] = 0.0
                        cd["_last_paused_epoch"] = wall_now
                elif act == "resume":
                    if cd["status"] in ("paused", "idle"):
                        if cd["status"] == "idle":
                            cd["accumulated_sec"] = 0.0
                            cd["_session_started_epoch"] = wall_now
                            if cd["phase"] in ("work", "custom") and not cd.get("active_commit_id"):
                                cd["active_commit_id"] = uuid.uuid4().hex
                        elif cd.get("_last_paused_epoch", 0.0) > 0:
                            cd["_paused_total_sec"] += max(0.0, wall_now - cd["_last_paused_epoch"])
                        if not cd.get("_session_started_epoch"):
                            cd["_session_started_epoch"] = wall_now
                        cd["status"] = "running"
                        cd["clock_valid"] = True
                        cd["_last_resumed_mono"] = mono_now
                        cd["last_resumed_epoch"] = wall_now
                        cd["_last_paused_epoch"] = 0.0
                elif act == "reset":
                    cd["status"] = "idle"
                    cd["accumulated_sec"] = 0.0
                    cd["_last_resumed_mono"] = 0.0
                    cd["last_resumed_epoch"] = 0.0
                    cd["_session_started_epoch"] = 0.0
                    cd["_paused_total_sec"] = 0.0
                    cd["_last_paused_epoch"] = 0.0
                    cd["clock_valid"] = True
                    cd["active_commit_id"] = ""
                elif act == "skip_phase":
                    self._advance_countdown_phase_locked(completed_auto=False)
                elif act == "update_context":
                    prev_subj = (cd.get("subject") or "").strip().lower()
                    if subject is not _UNSET:
                        cd["subject"] = (subject or "").strip() or "Core Learning"
                    if subject_id is not _UNSET:
                        cd["subject_id"] = subject_id
                    if topic_text is not _UNSET:
                        cd["topic_text"] = (topic_text or "").strip()
                    elif subject is not _UNSET and cd["subject"].strip().lower() != prev_subj:
                        cd["topic_text"] = ""
                    if task_id is not _UNSET:
                        cd["task_id"] = task_id
                    elif subject is not _UNSET and cd["subject"].strip().lower() != prev_subj:
                        cd["task_id"] = None
                    cd["subject_id"] = self.study_repo.sync_subject_id(cd.get("subject", ""), cd.get("subject_id"))
                else:
                    return {"success": False, "message": f"Unsupported countdown action: {action}"}

                self._persist_slot_locked(cd, mono_now, wall_now)
            except Exception:
                self._countdown = prev_cd
                raise
            snap = {
                "countdown": self._slot_snapshot_locked(cd, mono_now, wall_now),
                "stopwatch": self._slot_snapshot_locked(self._stopwatch, mono_now, wall_now),
                "server_epoch": wall_now,
            }

        self._emit_broadcast({"type": "study_timer_update", "timers": snap})
        return {"success": True, "timers": snap}

    def start_study_stopwatch(
        self,
        *,
        subject: Optional[str] = None,
        subject_id: Optional[int] = None,
        topic_text: str = "",
        task_id: Optional[int] = None,
        commit_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Starts Study Space Stopwatch independently without affecting active Countdown."""
        mono_now = time.monotonic()
        wall_now = time.time()

        with self.lock:
            sw = self._stopwatch
            prev_sw = copy.deepcopy(sw)
            try:
                sw.update({
                    "status": "running",
                    "accumulated_sec": 0.0,
                    "last_resumed_epoch": wall_now,
                    "clock_valid": True,
                    "subject": (subject or sw.get("subject") or "Core Learning").strip(),
                    "subject_id": subject_id,
                    "topic_text": (topic_text or "").strip(),
                    "task_id": task_id,
                    "active_commit_id": commit_id or uuid.uuid4().hex,
                    "laps": [],
                    "_last_resumed_mono": mono_now,
                    "_session_started_epoch": wall_now,
                    "_paused_total_sec": 0.0,
                    "_last_paused_epoch": 0.0,
                })
                self._persist_slot_locked(sw, mono_now, wall_now)
            except Exception:
                self._stopwatch = prev_sw
                raise
            snap = {
                "countdown": self._slot_snapshot_locked(self._countdown, mono_now, wall_now),
                "stopwatch": self._slot_snapshot_locked(sw, mono_now, wall_now),
                "server_epoch": wall_now,
            }

        self._emit_broadcast({"type": "study_timer_update", "timers": snap})
        return snap

    def control_study_stopwatch(
        self,
        action: str,
        *,
        label: Any = _UNSET,
        subject: Any = _UNSET,
        subject_id: Any = _UNSET,
        topic_text: Any = _UNSET,
        task_id: Any = _UNSET,
    ) -> Dict[str, Any]:
        act = (action or "").lower().strip()
        mono_now = time.monotonic()
        wall_now = time.time()

        with self.lock:
            sw = self._stopwatch
            prev_sw = copy.deepcopy(sw)
            try:
                if act == "pause":
                    if sw["status"] == "running":
                        sw["accumulated_sec"] = self._slot_elapsed_locked(sw, mono_now)
                        sw["status"] = "paused"
                        sw["_last_resumed_mono"] = 0.0
                        sw["last_resumed_epoch"] = 0.0
                        sw["_last_paused_epoch"] = wall_now
                elif act == "resume":
                    if sw["status"] in ("paused", "idle"):
                        if sw["status"] == "idle":
                            sw["accumulated_sec"] = 0.0
                            sw["laps"] = []
                            sw["_session_started_epoch"] = wall_now
                            sw["active_commit_id"] = uuid.uuid4().hex
                        elif sw.get("_last_paused_epoch", 0.0) > 0:
                            sw["_paused_total_sec"] += max(0.0, wall_now - sw["_last_paused_epoch"])
                        if not sw.get("_session_started_epoch"):
                            sw["_session_started_epoch"] = wall_now
                        sw["status"] = "running"
                        sw["clock_valid"] = True
                        sw["_last_resumed_mono"] = mono_now
                        sw["last_resumed_epoch"] = wall_now
                        sw["_last_paused_epoch"] = 0.0
                elif act == "reset":
                    sw["status"] = "idle"
                    sw["accumulated_sec"] = 0.0
                    sw["_last_resumed_mono"] = 0.0
                    sw["last_resumed_epoch"] = 0.0
                    sw["_session_started_epoch"] = 0.0
                    sw["_paused_total_sec"] = 0.0
                    sw["_last_paused_epoch"] = 0.0
                    sw["clock_valid"] = True
                    sw["laps"] = []
                    sw["active_commit_id"] = ""
                elif act == "lap":
                    elapsed = round(self._slot_elapsed_locked(sw, mono_now), 2)
                    prev_total = float(sw["laps"][-1]["total_sec"]) if sw.get("laps") else 0.0
                    idx = len(sw.get("laps", [])) + 1
                    lbl = None if label is _UNSET else label
                    sw.setdefault("laps", []).append({
                        "index": idx,
                        "total_sec": elapsed,
                        "split_sec": round(max(0.0, elapsed - prev_total), 2),
                        "label": (lbl or f"Lap {idx}")[:40],
                    })
                elif act == "update_context":
                    prev_subj = (sw.get("subject") or "").strip().lower()
                    if subject is not _UNSET:
                        sw["subject"] = (subject or "").strip() or "Core Learning"
                    if subject_id is not _UNSET:
                        sw["subject_id"] = subject_id
                    if topic_text is not _UNSET:
                        sw["topic_text"] = (topic_text or "").strip()
                    elif subject is not _UNSET and sw["subject"].strip().lower() != prev_subj:
                        sw["topic_text"] = ""
                    if task_id is not _UNSET:
                        sw["task_id"] = task_id
                    elif subject is not _UNSET and sw["subject"].strip().lower() != prev_subj:
                        sw["task_id"] = None
                    sw["subject_id"] = self.study_repo.sync_subject_id(sw.get("subject", ""), sw.get("subject_id"))
                else:
                    return {"success": False, "message": f"Unsupported stopwatch action: {action}"}

                self._persist_slot_locked(sw, mono_now, wall_now)
            except Exception:
                self._stopwatch = prev_sw
                raise
            snap = {
                "countdown": self._slot_snapshot_locked(self._countdown, mono_now, wall_now),
                "stopwatch": self._slot_snapshot_locked(sw, mono_now, wall_now),
                "server_epoch": wall_now,
            }

        self._emit_broadcast({"type": "study_timer_update", "timers": snap})
        return {"success": True, "timers": snap}

    def clear_deleted_context(
        self,
        *,
        subject_id: Optional[int] = None,
        task_id: Optional[int] = None,
    ) -> bool:
        """Clears stale subject_id/task_id from in-memory timer slots after deletion."""
        if subject_id is None and task_id is None:
            return False
        mono_now = time.monotonic()
        wall_now = time.time()
        snap: Optional[Dict[str, Any]] = None
        with self.lock:
            changed = False
            for slot in (self._countdown, self._stopwatch):
                slot_changed = False
                if subject_id is not None and slot.get("subject_id") == subject_id:
                    slot["subject_id"] = None
                    slot_changed = True
                if task_id is not None and slot.get("task_id") == task_id:
                    slot["task_id"] = None
                    slot_changed = True
                if slot_changed:
                    self._persist_slot_locked(slot, mono_now, wall_now)
                    changed = True
            if changed:
                snap = self._study_timers_snapshot_locked(mono_now, wall_now)
        if snap is not None:
            self._emit_broadcast({"type": "study_timer_update", "timers": snap})
            return True
        return False

    def commit_timer_session(
        self,
        slot_name: str,
        *,
        commit_id: Optional[str] = None,
        notes: str = "",
        reset_after: bool = True,
    ) -> Dict[str, Any]:
        """Idempotently commits active/paused Countdown or Stopwatch elapsed work to analytics."""
        if slot_name not in ("countdown", "stopwatch"):
            raise ValueError("slot must be 'countdown' or 'stopwatch'")

        mono_now = time.monotonic()
        wall_now = time.time()

        with self.lock:
            slot = self._countdown if slot_name == "countdown" else self._stopwatch
            elapsed = self._slot_elapsed_locked(slot, mono_now)
            chosen_cid = (commit_id or slot.get("active_commit_id") or "").strip()

            if not chosen_cid:
                chosen_cid = uuid.uuid4().hex

            if elapsed < MIN_EXPLICIT_COMMIT_SEC:
                # Check if this commit_id was already previously persisted cleanly (idempotent retry!)
                existing_row = self.study_repo.get_session_by_commit_id(chosen_cid)
                snap_now = self._study_timers_snapshot_locked(mono_now, wall_now)
                if existing_row:
                    return {"committed": True, "duplicate": True, "session": existing_row, "timers": snap_now}
                return {"committed": False, "reason": "Elapsed time under 5 seconds was not logged.", "timers": snap_now}

            start_ts = float(slot.get("_session_started_epoch") or 0.0)
            paused_sec = float(slot.get("_paused_total_sec") or 0.0)
            if slot["status"] == "paused" and float(slot.get("_last_paused_epoch") or 0.0) > 0:
                paused_sec += max(0.0, wall_now - float(slot["_last_paused_epoch"]))
            if start_ts <= 0.0 or start_ts > wall_now:
                start_ts = max(0.0, wall_now - elapsed - paused_sec)
            end_ts = max(start_ts + elapsed, wall_now)
            # Re-anchor interval so (end_ts - start_ts - paused_total_sec) == elapsed reliably
            paused_sec = max(0.0, (end_ts - start_ts) - elapsed)

            payload = {
                "commit_id": chosen_cid,
                "start_time": start_ts,
                "end_time": end_ts,
                "subject": slot.get("subject", "Core Learning"),
                "timer_mode": slot_name,
                "pomodoro_phase": slot.get("phase", "work") if slot_name == "countdown" else "stopwatch",
                "pomodoro_cycle": int(slot.get("cycle_index", 1)) if slot_name == "countdown" else 0,
                "target_minutes": max(1, int(round(float(slot.get("duration_sec", 0)) / 60.0))) if slot_name == "countdown" else 0,
                "paused_total_sec": round(paused_sec, 2),
                "completed": (slot_name == "stopwatch") or (elapsed >= float(slot.get("duration_sec", 0))),
                "subject_id": slot.get("subject_id"),
                "topic_text": slot.get("topic_text", ""),
                "task_id": slot.get("task_id"),
                "notes": notes,
            }

        res = self.study_repo.record_session(**payload)

        if reset_after and not res.get("duplicate"):
            if slot_name == "countdown":
                self.control_study_countdown("reset")
            else:
                self.control_study_stopwatch("reset")

        return {
            "committed": True,
            "duplicate": bool(res.get("duplicate")),
            "session": res.get("session"),
            "timers": self.get_study_timers_state(),
        }

    # ==========================================================
    # COMPANION HUB MODE SWITCHING & TIMERS (PRESERVED COMPATIBLE)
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

        mono_now = time.monotonic()
        wall_now = time.time()

        with self.lock:
            prev_mode = self.mode

            if prev_mode == "study" and clean_mode != "study":
                self._finalize_study_session_locked(mono_now)

            if self.active_history_id is not None:
                try:
                    self.db.log_mode_end(self.active_history_id)
                except Exception:
                    pass

            self.mode = clean_mode
            self.mode_started_at = wall_now

            if clean_mode == "study":
                chosen_subj = (subject or "").strip() or "Core Learning"
                self.subject = chosen_subj
                target_min = duration_minutes if (duration_minutes and duration_minutes > 0) else self.learner.get_preferred_study_minutes()
                total_sec = int(target_min * 60)

                self.study_timer = {
                    "active": True,
                    "paused": False,
                    "label": f"Study: {chosen_subj}",
                    "total_sec": total_sec,
                    "remaining_sec": total_sec,
                    "started_at": wall_now,
                    "distractions": 0,
                    "_accumulated_sec": 0.0,
                    "_last_mono": mono_now,
                }
                self.db.upsert_study_topic(topic=chosen_subj, subject=chosen_subj)
            elif clean_mode == "coding":
                self.subject = (subject or "").strip() or "Software Engineering"
            elif clean_mode == "break":
                self.subject = "Recovery Break"
                if duration_minutes and duration_minutes > 0:
                    self._start_outside_timer_locked("Break Timer", duration_minutes * 60, mono_now, wall_now)
            else:
                self.subject = "General"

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

    def _finalize_study_session_locked(self, mono_now: Optional[float] = None):
        """Saves completed or partial study session progress when exiting Study Mode or finishing timer."""
        if not self.study_timer.get("active") and self.mode != "study":
            return
        m_now = time.monotonic() if mono_now is None else mono_now
        total_sec = self.study_timer.get("total_sec", 0)
        elapsed_sec = float(self.study_timer.get("_accumulated_sec", 0.0))
        if not self.study_timer.get("paused") and self.study_timer.get("_last_mono", 0.0) > 0.0:
            elapsed_sec += max(0.0, m_now - self.study_timer["_last_mono"])
        elapsed_min = round(min(float(total_sec), elapsed_sec) / 60.0, 1)
        if elapsed_min >= 1.0:
            distractions = int(self.study_timer.get("distractions", 0))
            focus_score = max(40.0, min(100.0, 100.0 - distractions * 8.0))
            target_min = max(1, int(total_sec / 60))
            now_w = time.time()
            try:
                self.study_repo.record_session(
                    commit_id=f"companion-{uuid.uuid4().hex[:16]}",
                    start_time=now_w - (elapsed_min * 60.0),
                    end_time=now_w,
                    subject=self.subject,
                    timer_mode="countdown",
                    pomodoro_phase="work",
                    target_minutes=target_min,
                    focus_score=focus_score,
                    distraction_count=distractions,
                    completed=(elapsed_sec >= total_sec),
                )
                self.db.upsert_study_topic(topic=self.subject, subject=self.subject, add_minutes=elapsed_min)
                self.learner.record_study_session(self.subject, elapsed_min, focus_score, distractions)
            except Exception as e:
                print(f"[ModeManager] Session record warning: {e}")

        self.study_timer["active"] = False
        self.study_timer["paused"] = False
        self.study_timer["remaining_sec"] = 0
        self.study_timer["_accumulated_sec"] = 0.0
        self.study_timer["_last_mono"] = 0.0

    def increment_study_distraction(self):
        with self.lock:
            if self.mode == "study" and self.study_timer.get("active"):
                self.study_timer["distractions"] = self.study_timer.get("distractions", 0) + 1

    def _start_outside_timer_locked(self, label: str, seconds: int, mono_now: Optional[float] = None, wall_now: Optional[float] = None):
        m_now = time.monotonic() if mono_now is None else mono_now
        w_now = time.time() if wall_now is None else wall_now
        self.outside_timer = {
            "active": True,
            "paused": False,
            "label": label,
            "total_sec": seconds,
            "remaining_sec": seconds,
            "started_at": w_now,
            "_accumulated_sec": 0.0,
            "_last_mono": m_now,
        }

    def start_timer(self, seconds: int, label: str = "Timer", force_outside: bool = False) -> Dict[str, Any]:
        """Starts a Companion Hub timer: updates Study Timer if inside Study Mode unless force_outside=True."""
        secs = max(5, int(seconds))
        mono_now = time.monotonic()
        wall_now = time.time()
        with self.lock:
            use_study_timer = (self.mode == "study") and not force_outside
            if use_study_timer:
                self.study_timer["active"] = True
                self.study_timer["paused"] = False
                self.study_timer["total_sec"] = secs
                self.study_timer["remaining_sec"] = secs
                self.study_timer["started_at"] = wall_now
                self.study_timer["_accumulated_sec"] = 0.0
                self.study_timer["_last_mono"] = mono_now
                if label and label != "Timer":
                    self.study_timer["label"] = label
                timer_kind = "study"
            else:
                self._start_outside_timer_locked(label or "Outside Timer", secs, mono_now, wall_now)
                timer_kind = "outside"
            snap = self.get_state_unlocked()

        self._emit_broadcast(snap)
        return {"timer_kind": timer_kind, "seconds": secs, "state": snap}

    def control_timer(self, action: str, target: str = "auto", extra_seconds: int = 0) -> Dict[str, Any]:
        """Controls Companion Hub timer: pause, resume, stop/cancel, add, reset."""
        act = action.lower().strip()
        mono_now = time.monotonic()
        with self.lock:
            if target == "outside":
                t_obj = self.outside_timer
                kind = "outside"
            elif target == "study":
                t_obj = self.study_timer
                kind = "study"
            else:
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
                if not t_obj.get("paused") and t_obj.get("_last_mono", 0.0) > 0.0:
                    t_obj["_accumulated_sec"] = float(t_obj.get("_accumulated_sec", 0.0)) + max(0.0, mono_now - t_obj["_last_mono"])
                t_obj["_last_mono"] = 0.0
                t_obj["paused"] = True
                msg = f"Paused the {kind} timer."
            elif act == "resume":
                t_obj["paused"] = False
                t_obj["_last_mono"] = mono_now
                msg = f"Resumed the {kind} timer."
            elif act in ("stop", "cancel"):
                if kind == "study":
                    self._finalize_study_session_locked(mono_now)
                else:
                    t_obj["active"] = False
                    t_obj["paused"] = False
                    t_obj["remaining_sec"] = 0
                    t_obj["_accumulated_sec"] = 0.0
                    t_obj["_last_mono"] = 0.0
                msg = f"Stopped the {kind} timer."
            elif act == "add":
                t_obj["remaining_sec"] += int(extra_seconds)
                t_obj["total_sec"] += int(extra_seconds)
                mins = max(1, int(extra_seconds // 60))
                msg = f"Added {mins} minutes to your {kind} timer."
            elif act == "reset":
                t_obj["remaining_sec"] = t_obj["total_sec"]
                t_obj["paused"] = False
                t_obj["_accumulated_sec"] = 0.0
                t_obj["_last_mono"] = mono_now
                msg = f"Reset the {kind} timer."

            snap = self.get_state_unlocked()

        self._emit_broadcast(snap)
        return {"success": True, "timer_kind": kind, "message": msg, "state": snap}

    @staticmethod
    def _clean_companion_timer(t: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in t.items() if not k.startswith("_")}

    def get_state_unlocked(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "subject": self.subject,
            "mode_elapsed_sec": int(time.time() - self.mode_started_at),
            "study_timer": self._clean_companion_timer(self.study_timer),
            "outside_timer": self._clean_companion_timer(self.outside_timer),
            "preferred_study_min": self.learner.get_preferred_study_minutes(),
        }

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            return self.get_state_unlocked()

    def _emit_broadcast(self, payload: Dict[str, Any]):
        if not self.on_state_broadcast:
            return
        try:
            # Preserve legacy callers passing bare `snap` vs typed dict
            if "type" in payload:
                self.on_state_broadcast(payload)
            else:
                self.on_state_broadcast({"type": "mode_update", "mode_state": payload})
        except Exception:
            pass

    @staticmethod
    def _update_companion_timer_remaining(t: Dict[str, Any], mono_now: float) -> bool:
        if not t.get("active") or t.get("paused"):
            return False
        acc = float(t.get("_accumulated_sec", 0.0))
        lm = float(t.get("_last_mono", 0.0))
        elapsed = acc + (max(0.0, mono_now - lm) if lm > 0.0 else 0.0)
        rem = max(0, int(round(float(t.get("total_sec", 0)) - elapsed)))
        changed = (rem != int(t.get("remaining_sec", 0)))
        t["remaining_sec"] = rem
        return changed

    def _tick_once(self):
        """Executes a single authoritative monotonic tick (exposed cleanly for deterministic tests)."""
        mono_now = time.monotonic()
        wall_now = time.time()
        completed_events = []
        study_phase_done = None
        study_commit_payload = None
        companion_snap = None
        study_timers_snap = None

        with self.lock:
            should_broadcast_companion = False

            # 1. Companion Hub Study Timer
            if self.study_timer.get("active") and not self.study_timer.get("paused"):
                if self._update_companion_timer_remaining(self.study_timer, mono_now):
                    should_broadcast_companion = True
                if self.study_timer["remaining_sec"] <= 0:
                    subj = self.subject
                    self._finalize_study_session_locked(mono_now)
                    completed_events.append(("study", subj))
                    should_broadcast_companion = True

            # 2. Companion Hub Outside Timer
            if self.outside_timer.get("active") and not self.outside_timer.get("paused"):
                if self._update_companion_timer_remaining(self.outside_timer, mono_now):
                    should_broadcast_companion = True
                if self.outside_timer["remaining_sec"] <= 0:
                    lbl = self.outside_timer.get("label", "Outside Timer")
                    self.outside_timer["active"] = False
                    self.outside_timer["remaining_sec"] = 0
                    self.outside_timer["_accumulated_sec"] = 0.0
                    self.outside_timer["_last_mono"] = 0.0
                    completed_events.append(("outside", lbl))
                    should_broadcast_companion = True

            if should_broadcast_companion:
                companion_snap = self.get_state_unlocked()

            # 3. Study Space Independent Countdown + Stopwatch
            cd = self._countdown
            sw = self._stopwatch
            study_active = False

            if cd["status"] == "running":
                study_active = True
                elapsed = self._slot_elapsed_locked(cd, mono_now)
                if elapsed >= float(cd["duration_sec"]):
                    finished_phase = cd["phase"]
                    finished_cycle = int(cd["cycle_index"])
                    dur_sec = int(cd["duration_sec"])
                    subj = cd.get("subject", "Core Learning")
                    if finished_phase in ("work", "custom") and cd.get("active_commit_id"):
                        start_ts = float(cd.get("_session_started_epoch") or (wall_now - dur_sec))
                        paused_sec = float(cd.get("_paused_total_sec") or 0.0)
                        end_ts = max(start_ts + dur_sec + paused_sec, wall_now)
                        study_commit_payload = {
                            "commit_id": cd["active_commit_id"],
                            "start_time": start_ts,
                            "end_time": end_ts,
                            "subject": subj,
                            "timer_mode": "countdown",
                            "pomodoro_phase": finished_phase,
                            "pomodoro_cycle": finished_cycle,
                            "target_minutes": max(1, int(round(dur_sec / 60.0))),
                            "paused_total_sec": round(paused_sec, 2),
                            "completed": True,
                            "subject_id": cd.get("subject_id"),
                            "topic_text": cd.get("topic_text", ""),
                            "task_id": cd.get("task_id"),
                        }
                    self._advance_countdown_phase_locked(completed_auto=True)
                    self._persist_slot_locked(cd, mono_now, wall_now)
                    study_phase_done = {
                        "finished_phase": finished_phase,
                        "finished_cycle": finished_cycle,
                        "subject": subj,
                        "next_phase": cd["phase"],
                        "next_duration_sec": cd["duration_sec"],
                    }

            if sw["status"] == "running":
                study_active = True

            if study_active and (mono_now - self._last_checkpoint_mono) >= PERIODIC_CHECKPOINT_SEC:
                if cd["status"] == "running":
                    self._persist_slot_locked(cd, mono_now, wall_now)
                if sw["status"] == "running":
                    self._persist_slot_locked(sw, mono_now, wall_now)
                self._last_checkpoint_mono = mono_now

            if study_active or study_phase_done:
                study_timers_snap = {
                    "countdown": self._slot_snapshot_locked(cd, mono_now, wall_now),
                    "stopwatch": self._slot_snapshot_locked(sw, mono_now, wall_now),
                    "server_epoch": wall_now,
                }

        if study_commit_payload and self.study_repo:
            try:
                self.study_repo.record_session(**study_commit_payload)
            except Exception as e:
                print(f"[ModeManager] Study Space commit warning: {e}")

        if companion_snap:
            self._emit_broadcast(companion_snap)

        if study_timers_snap:
            self._emit_broadcast({"type": "study_timer_update", "timers": study_timers_snap})

        if study_phase_done:
            self._emit_broadcast({"type": "study_phase_complete", "event": study_phase_done, "timers": study_timers_snap})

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

    def _tick_loop(self):
        while self.running:
            time.sleep(1.0)
            try:
                self._tick_once()
            except Exception as e:
                print(f"[ModeManager] Tick loop error: {e}")
