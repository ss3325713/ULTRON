"""ULTRON Proactive Guardian & Study Supervisor.

Runs an autonomous, continuous loop evaluating real-time vision, focus,
and desktop activity to decide when to stay silent and when to speak up and intervene.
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
        check_interval_sec: float = 5.0
    ):
        self.vision = vision
        self.activity = activity
        self.brain = brain
        self.speaker = speaker
        self.check_interval_sec = check_interval_sec

        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.last_intervention_time = 0.0
        self.intervention_cooldown_sec = 75.0  # Prevents nagging too frequently

        # Study Mode State
        self.is_studying = True
        self.study_subject = "Core Learning"
        self.study_start_time = time.time()
        self.on_intervention_callback: Optional[Callable[[str, str], None]] = None

    def set_intervention_listener(self, callback: Callable[[str, str], None]):
        self.on_intervention_callback = callback

    def start(self):
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._guardian_loop, daemon=True)
        self.thread.start()
        print("[Guardian] Proactive supervisor loop started.")

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2.0)
        print("[Guardian] Proactive supervisor stopped.")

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

            # Check if cooled down
            if (now - self.last_intervention_time) < self.intervention_cooldown_sec:
                continue

            reason = None

            # 1. Check for extreme fatigue / sleeping at desk
            if v_state.get("present") and v_state.get("fatigue_level") == "sleeping":
                reason = "Severe fatigue: user eyes closed or head slumped at desk"

            # 2. Check for phone distraction during study
            elif self.is_studying and v_state.get("phone_detected") and v_state.get("distraction_sec", 0) > 12:
                reason = "Distraction: user picked up cell phone while studying"

            # 3. Check for social media / game app distraction on desktop
            elif self.is_studying and a_state.get("category") == "distraction" and a_state.get("distraction_duration_sec", 0) > 60:
                reason = f"Distraction: user has been on {a_state.get('window_title')} for over a minute during study"

            # 4. Check for sudden drowsiness warning
            elif self.is_studying and v_state.get("fatigue_level") == "drowsy":
                # Only intervene if drowsy for > 30s
                if v_state.get("last_seen_sec_ago", 0) < 5:
                    reason = "Drowsiness: user showing frequent blinks and yawning signs"

            if reason:
                self.last_intervention_time = now
                print(f"[Guardian] Triggering proactive intervention: {reason}")

                # Brain synthesizes words
                spoken_text = self.brain.generate_proactive_intervention(reason, v_state, a_state)

                # Speak aloud
                self.speaker.speak(spoken_text, block=False)

                # Notify listeners (e.g. Web Dashboard)
                if self.on_intervention_callback:
                    try:
                        self.on_intervention_callback(reason, spoken_text)
                    except Exception:
                        pass
