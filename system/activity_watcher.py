"""ULTRON System Activity Watcher.

Monitors active desktop window, running processes, and detects study focus vs distraction.
Uses native Linux X11 utilities (xdotool/xprop) with near-zero CPU overhead.
"""

import subprocess
import time
import threading
from typing import Dict, Any

DISTRACTION_KEYWORDS = [
    "youtube", "instagram", "reddit", "twitter", "facebook", "tiktok",
    "netflix", "twitch", "discord", "minecraft", "tlauncher", "steam", "game"
]

STUDY_KEYWORDS = [
    "code", "vscode", "terminal", "bash", "python", "pdf", "document", "lecture",
    "tutorial", "coursera", "udemy", "khan academy", "math", "physics", "eduflow",
    "github", "stack overflow", "gemini", "chatgpt", "notes", "obsidian", "notion"
]


class ActivityWatcher:
    def __init__(self, check_interval_sec: float = 3.0):
        self.check_interval_sec = check_interval_sec
        self.lock = threading.Lock()
        self.running = False
        self.thread = None

        self.latest_state: Dict[str, Any] = {
            "window_title": "Unknown",
            "category": "neutral",  # productive, distraction, neutral
            "active_duration_sec": 0,
            "distraction_duration_sec": 0,
            "last_distraction_app": "",
        }

        self.current_app_title = ""
        self.app_start_time = time.time()
        self.total_distraction_sec = 0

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
        # If studying tutorial on youtube, treat with nuance
        if "youtube" in lowered and any(k in lowered for k in ["tutorial", "lecture", "course", "study", "code"]):
            return "productive"
        if any(d in lowered for d in DISTRACTION_KEYWORDS):
            return "distraction"
        if any(s in lowered for s in STUDY_KEYWORDS):
            return "productive"
        return "neutral"

    def _watch_loop(self):
        while self.running:
            title = self._get_active_window_title()
            now = time.time()

            if title != self.current_app_title:
                self.current_app_title = title
                self.app_start_time = now

            duration = int(now - self.app_start_time)
            category = self._classify_window(title)

            if category == "distraction":
                self.total_distraction_sec += int(self.check_interval_sec)
                last_dist_app = title
            else:
                last_dist_app = self.latest_state.get("last_distraction_app", "")

            with self.lock:
                self.latest_state = {
                    "window_title": title,
                    "category": category,
                    "active_duration_sec": duration,
                    "distraction_duration_sec": duration if category == "distraction" else 0,
                    "total_distraction_sec": self.total_distraction_sec,
                    "last_distraction_app": last_dist_app,
                }

            time.sleep(self.check_interval_sec)
