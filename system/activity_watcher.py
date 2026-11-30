"""ULTRON System Activity Watcher.

Monitors active desktop window, running processes, detects study focus vs distraction,
and identifies coding or terminal errors on screen with near-zero CPU overhead.
"""

import subprocess
import time
import threading
import re
from typing import Dict, Any, Tuple

DISTRACTION_KEYWORDS = [
    "instagram", "reddit", "twitter", "facebook", "tiktok",
    "netflix", "twitch", "discord", "minecraft", "tlauncher", "steam", "game"
]

CODING_KEYWORDS = [
    "code", "vscode", "visual studio", "terminal", "bash", "python", "py", "c++",
    "rust", "git", "github", "stack overflow", "editor", "nvim", "vim", "ide"
]

STUDY_KEYWORDS = [
    "pdf", "document", "lecture", "tutorial", "coursera", "udemy", "khan academy",
    "math", "physics", "eduflow", "notes", "obsidian", "notion", "research", "paper"
]

ERROR_KEYWORDS = [
    "syntaxerror", "typeerror", "referenceerror", "attributeerror", "valueerror",
    "exception", "traceback", "fatal", "failed", "failure", "crash", "bug",
    "npm err", "exit status 1", "error 404", "build failed", "panic:", "error:"
]


class ActivityWatcher:
    def __init__(self, check_interval_sec: float = 3.0):
        self.check_interval_sec = check_interval_sec
        self.lock = threading.Lock()
        self.running = False
        self.thread = None

        self.latest_state: Dict[str, Any] = {
            "window_title": "Desktop",
            "category": "neutral",  # coding, studying, distraction, neutral
            "active_duration_sec": 0,
            "continuous_productive_sec": 0,
            "distraction_duration_sec": 0,
            "total_distraction_sec": 0,
            "last_distraction_app": "",
            "has_error": False,
            "error_keyword": "",
            "error_duration_sec": 0,
        }

        self.current_app_title = ""
        self.app_start_time = time.time()
        self.continuous_productive_start = time.time()
        self.total_distraction_sec = 0

        self.error_start_time = 0.0
        self.last_error_keyword = ""

    def start(self):
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._watch_loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2.0)

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            return dict(self.latest_state)

    def _get_active_window_title(self) -> str:
        try:
            res = subprocess.run(
                ["xdotool", "getactivewindow", "getwindowname"],
                capture_output=True,
                text=True,
                timeout=1.0
            )
            if res.returncode == 0:
                return res.stdout.strip()
        except Exception:
            pass
        return "Desktop"

    def _classify_window(self, title: str) -> str:
        lowered = title.lower()
        # Nuance for YouTube (educational lectures vs music/distraction)
        if "youtube" in lowered:
            if any(k in lowered for k in ["tutorial", "lecture", "course", "study", "code", "learn"]):
                return "studying"
            return "distraction"
        if any(d in lowered for d in DISTRACTION_KEYWORDS):
            return "distraction"
        if any(c in lowered for c in CODING_KEYWORDS):
            return "coding"
        if any(s in lowered for s in STUDY_KEYWORDS):
            return "studying"
        return "neutral"

    def _detect_error(self, title: str) -> Tuple[bool, str]:
        lowered = title.lower()
        for err_kw in ERROR_KEYWORDS:
            if err_kw in lowered:
                return True, err_kw
        return False, ""

    def _watch_loop(self):
        while self.running:
            title = self._get_active_window_title()
            now = time.time()

            if title != self.current_app_title:
                self.current_app_title = title
                self.app_start_time = now

            duration = int(now - self.app_start_time)
            category = self._classify_window(title)

            # Continuous productive streak
            if category in ["coding", "studying"]:
                continuous_prod = int(now - self.continuous_productive_start)
            else:
                self.continuous_productive_start = now
                continuous_prod = 0

            # Distraction tracking
            if category == "distraction":
                self.total_distraction_sec += int(self.check_interval_sec)
                last_dist_app = title
            else:
                last_dist_app = self.latest_state.get("last_distraction_app", "")

            # Error detection in title
            has_err, err_kw = self._detect_error(title)
            if has_err:
                if self.last_error_keyword != err_kw:
                    self.last_error_keyword = err_kw
                    self.error_start_time = now
                err_dur = int(now - self.error_start_time)
            else:
                self.last_error_keyword = ""
                self.error_start_time = 0.0
                err_dur = 0

            with self.lock:
                self.latest_state = {
                    "window_title": title,
                    "category": category,
                    "active_duration_sec": duration,
                    "continuous_productive_sec": continuous_prod,
                    "distraction_duration_sec": duration if category == "distraction" else 0,
                    "total_distraction_sec": self.total_distraction_sec,
                    "last_distraction_app": last_dist_app,
                    "has_error": has_err,
                    "error_keyword": err_kw,
                    "error_duration_sec": err_dur,
                }

            time.sleep(self.check_interval_sec)
