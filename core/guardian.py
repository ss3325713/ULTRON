"""ULTRON Calm Guardian & Non-Intrusive Supervisor.

Observes focus and environment silently.
Only interrupts with spoken voice if:
1. Voice alerts are explicitly toggled ON by the user.
2. A critical trigger occurs (e.g. phone in hand for > 2 mins during active study).
3. At least 10 minutes have elapsed since the last spoken alert (prevents nagging).
"""

import time
import threading
from typing import Optional, Callable
from vision.detector import VisionDetector
from system.activity_watcher import ActivityWatcher
from core.brain import UltronBrain
from voice.speaker import Speaker


class UltronGuardian:
    def __init__(
        self,
        vision: VisionDetector,
        activity: ActivityWatcher,
        brain: UltronBrain,
        speaker: Speaker,
        check_interval_sec: float = 6.0
    ):
        self.vision = vision
        self.activity = activity
        self.brain = brain
        self.speaker = speaker
        self.check_interval_sec = check_interval_sec

        self.running = False
        self.thread: Optional[threading.Thread] = None

        # Voice alert settings - calm by default
        self.voice_alerts_enabled = False
        self.last_intervention_time = 0.0
        self.intervention_cooldown_sec = 600.0  # 10 minutes minimum between proactive spoken alerts

        # Study Mode State
        self.is_studying = False
        self.study_subject = "Core Learning"
        self.study_start_time = time.time()
        self.on_intervention_callback: Optional[Callable[[str, str], None]] = None

    def set_intervention_listener(self, callback: Callable[[str, str], None]):
        self.on_intervention_callback = callback

    def set_voice_alerts(self, enabled: bool):
        self.voice_alerts_enabled = enabled
        print(f"[Guardian] Voice proactive alerts set to: {'ENABLED' if enabled else 'MUTED (Calm Mode)'}")

    def start(self):
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._guardian_loop, daemon=True)
        self.thread.start()
        print("[Guardian] Calm supervisor loop started (non-intrusive).")

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2.0)
        print("[Guardian] Supervisor stopped.")

    def start_study_session(self, subject: str = "Focus Session"):
        self.is_studying = True
        self.study_subject = subject
        self.study_start_time = time.time()

    def stop_study_session(self):
        self.is_studying = False

    def _guardian_loop(self):
        while self.running:
            time.sleep(self.check_interval_sec)
            now = time.time()

            v_state = self.vision.get_state()
            a_state = self.activity.get_state()

            # If voice alerts are muted or within 10-minute cooldown, stay completely silent
            if not self.voice_alerts_enabled:
                continue

            if (now - self.last_intervention_time) < self.intervention_cooldown_sec:
                continue

            reason = None

            # 1. Extreme fatigue only if verified for extended duration
            if v_state.get("present") and v_state.get("fatigue_level") == "sleeping":
                reason = "Severe fatigue: user appears to be sleeping at desk"

            # 2. Prolonged phone distraction during active study (at least 60 seconds)
            elif self.is_studying and v_state.get("phone_detected") and v_state.get("distraction_sec", 0) > 60:
                reason = "Distraction: user has been on cell phone for over a minute during study session"

            # 3. Prolonged social media / gaming on desktop (at least 3 minutes)
            elif self.is_studying and a_state.get("category") == "distraction" and a_state.get("distraction_duration_sec", 0) > 180:
                reason = f"Distraction: extended browsing on {a_state.get('window_title')}"

            if reason:
                self.last_intervention_time = now
                print(f"[Guardian] Triggering proactive intervention: {reason}")

                spoken_text = self.brain.generate_proactive_intervention(reason, v_state, a_state)
                self.speaker.speak(spoken_text, block=False)

                if self.on_intervention_callback:
                    try:
                        self.on_intervention_callback(reason, spoken_text)
                    except Exception:
                        pass
