"""ULTRON Autonomous Task & Event-Driven Scheduler.

Supports:
1. Time-delayed scheduling (e.g. "turn off the computer after 5 minutes", "close chrome in 10 mins")
2. Condition-based scheduling (e.g. "play faded and turn off the computer after the song is played")
3. System power actions (Shutdown, Suspend/Sleep, Lock Screen, Reboot)
4. Desktop application actions (Close App, Open App)
5. Custom spoken reminders and arbitrary command execution
6. Active task inspection and task cancellation
"""

import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional, Callable


_WORD_NUMS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "fifteen": 15, "twenty": 20, "twenty five": 25, "twenty-five": 25,
    "thirty": 30, "forty": 40, "forty five": 45, "forty-five": 45, "fifty": 50, "sixty": 60
}


def parse_duration_seconds(text: str) -> Optional[int]:
    """Extracts duration in seconds from digits or spoken words like '2 hours', 'five minutes', 'half an hour'."""
    low = text.lower()
    if "half an hour" in low or "half hour" in low:
        return 1800

    # Numeric duration (e.g. "2 hours", "120 minutes", "1.5 hrs")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(second|sec|minute|min|hour|hr)s?", low)
    if m:
        val = float(m.group(1))
        unit = m.group(2)
        if unit.startswith("sec"):
            return max(1, int(val))
        elif unit.startswith("min"):
            return max(1, int(val * 60))
        elif unit.startswith("hour") or unit.startswith("hr"):
            return max(1, int(val * 3600))

    # Word-based duration (e.g. "two hours", "an hour", "ten minutes")
    word_pat = "|".join(sorted(_WORD_NUMS.keys(), key=len, reverse=True))
    wm = re.search(rf"\b({word_pat})\s*(second|sec|minute|min|hour|hr)s?\b", low)
    if wm:
        val = float(_WORD_NUMS[wm.group(1)])
        unit = wm.group(2)
        if unit.startswith("sec"):
            return max(1, int(val))
        elif unit.startswith("min"):
            return max(1, int(val * 60))
        elif unit.startswith("hour") or unit.startswith("hr"):
            return max(1, int(val * 3600))

    return None


@dataclass
class ScheduledTask:
    id: str
    name: str
    action_type: str
    target: Optional[str]
    scheduled_time: float
    delay_seconds: float
    condition: Optional[str] = None  # None or "media_completion"
    status: str = "pending"  # "pending", "executing", "completed", "cancelled"
    details: Dict[str, Any] = field(default_factory=dict)
    _timer: Optional[threading.Timer] = None
    _thread: Optional[threading.Thread] = None


class TaskScheduler:
    def __init__(self, task_executor=None, speaker=None):
        self.executor = task_executor
        self.speaker = speaker
        self.tasks: Dict[str, ScheduledTask] = {}
        self.lock = threading.Lock()

    def set_dependencies(self, task_executor=None, speaker=None):
        if task_executor:
            self.executor = task_executor
        if speaker:
            self.speaker = speaker

    def schedule_delay(
        self,
        name: str,
        delay_seconds: float,
        action_type: str,
        target: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        callback: Optional[Callable] = None
    ) -> ScheduledTask:
        """Schedules any task to execute after delay_seconds."""
        task_id = f"task_{uuid.uuid4().hex[:6]}"
        task = ScheduledTask(
            id=task_id,
            name=name,
            action_type=action_type,
            target=target,
            scheduled_time=time.time() + delay_seconds,
            delay_seconds=delay_seconds,
            condition=None,
            status="pending",
            details=details or {}
        )

        def _runner():
            with self.lock:
                if task.status != "pending":
                    return
                task.status = "executing"
            print(f"[Scheduler] Executing scheduled task '{task.name}' ({task.action_type})...")
            try:
                if callback:
                    callback()
                else:
                    self._execute_action(task.action_type, task.target, task.details)
            except Exception as e:
                print(f"[Scheduler] Error executing task '{task.name}': {e}")
            finally:
                with self.lock:
                    task.status = "completed"

        timer = threading.Timer(delay_seconds, _runner)
        task._timer = timer
        timer.daemon = True
        timer.start()

        with self.lock:
            self.tasks[task_id] = task

        print(f"[Scheduler] Scheduled task '{name}' in {delay_seconds:.1f}s (ID: {task_id})")
        return task

    def schedule_after_media(
        self,
        name: str,
        action_type: str,
        target: Optional[str] = None,
        duration_sec: Optional[float] = None,
        details: Optional[Dict[str, Any]] = None,
        callback: Optional[Callable] = None
    ) -> ScheduledTask:
        """Schedules a task to run after the currently playing media/song finishes."""
        task_id = f"task_{uuid.uuid4().hex[:6]}"
        effective_duration = duration_sec if (duration_sec and duration_sec > 10) else 210.0  # default ~3.5m

        task = ScheduledTask(
            id=task_id,
            name=name,
            action_type=action_type,
            target=target,
            scheduled_time=time.time() + effective_duration,
            delay_seconds=effective_duration,
            condition="media_completion",
            status="pending",
            details=details or {}
        )

        def _media_watcher():
            # Wait for media duration plus 3s buffer so the track fully finishes
            time.sleep(effective_duration + 3.0)
            with self.lock:
                if task.status != "pending":
                    return
                task.status = "executing"
            print(f"[Scheduler] Media track completed. Executing post-playback task '{task.name}'...")
            try:
                if callback:
                    callback()
                else:
                    self._execute_action(task.action_type, task.target, task.details)
            except Exception as e:
                print(f"[Scheduler] Error executing post-media task: {e}")
            finally:
                with self.lock:
                    task.status = "completed"

        thread = threading.Thread(target=_media_watcher, daemon=True)
        task._thread = thread
        thread.start()

        with self.lock:
            self.tasks[task_id] = task

        print(f"[Scheduler] Scheduled post-media task '{name}' (estimated duration: {effective_duration}s, ID: {task_id})")
        return task

    def _execute_action(self, action_type: str, target: Optional[str], details: Dict[str, Any]):
        act = action_type.lower().strip()
        if act in ["shutdown", "poweroff", "turn_off", "turn off"]:
            print("[Scheduler] Executing system shutdown...")
            subprocess.run(["systemctl", "poweroff"], check=False)
        elif act in ["sleep", "suspend"]:
            print("[Scheduler] Executing system suspend/sleep...")
            subprocess.run(["systemctl", "suspend"], check=False)
        elif act in ["lock", "lock_screen", "lock screen"]:
            print("[Scheduler] Executing screen lock...")
            subprocess.run(["loginctl", "lock-session"], check=False)
        elif act in ["reboot", "restart"]:
            print("[Scheduler] Executing system reboot...")
            subprocess.run(["systemctl", "reboot"], check=False)
        elif act in ["close_app"] and target and self.executor:
            self.executor.close_app(target)
        elif act in ["open_app"] and target and self.executor:
            self.executor.open_app(target)
        elif act in ["reminder"]:
            msg = target or details.get("message", "Reminder")
            if self.speaker:
                self.speaker.speak(f"Sumit, here is your scheduled reminder: {msg}")
            print(f"[Scheduler] Spoke reminder: {msg}")
        elif act in ["media_pause", "pause"]:
            if self.executor:
                self.executor.control_media("pause")

    def cancel_task(self, keyword_or_id: str) -> bool:
        """Cancels any pending task matching the keyword or ID."""
        clean = keyword_or_id.lower().strip()
        cancelled_any = False
        with self.lock:
            for t_id, task in self.tasks.items():
                if task.status == "pending":
                    if (clean in t_id.lower() or
                        clean in task.name.lower() or
                        clean in task.action_type.lower() or
                        clean in ["all", "tasks", "everything", "shutdown"]):
                        task.status = "cancelled"
                        if task._timer:
                            task._timer.cancel()
                        cancelled_any = True
                        print(f"[Scheduler] Cancelled task '{task.name}' ({t_id})")
        return cancelled_any

    def get_pending_tasks(self) -> List[Dict[str, Any]]:
        """Returns list of all active pending tasks."""
        with self.lock:
            now = time.time()
            res = []
            for t in self.tasks.values():
                if t.status == "pending":
                    rem_sec = max(0, int(t.scheduled_time - now))
                    formatted_time = f"{rem_sec // 60}m {rem_sec % 60}s" if rem_sec >= 60 else f"{rem_sec}s"
                    res.append({
                        "id": t.id,
                        "name": t.name,
                        "action": t.action_type,
                        "target": t.target,
                        "condition": t.condition,
                        "remaining_seconds": rem_sec,
                        "remaining_formatted": formatted_time
                    })
            return res
