"""ULTRON Autonomous Proactive Intelligence Agent.

Continuously observes multi-modal context (camera, desktop activity, tasks, study).
Independently evaluates whether to speak or remain silent using contextual intelligence.
Initiates natural, dynamic conversations without requiring wake words or direct user prompts.
"""

import time
import threading
from typing import Dict, Any, Optional, Callable
from core.context_engine import ContextEngine
from core.decision_engine import DecisionEngine, DecisionResult
from core.brain import UltronBrain
from voice.speaker import Speaker


class ProactiveAgent:
    def __init__(
        self,
        context_engine: ContextEngine,
        decision_engine: DecisionEngine,
        brain: UltronBrain,
        speaker: Speaker,
        eval_interval_sec: float = 6.0
    ):
        self.context_engine = context_engine
        self.decision_engine = decision_engine
        self.brain = brain
        self.speaker = speaker
        self.eval_interval_sec = eval_interval_sec

        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.on_intervention_callback: Optional[Callable[[str, str], None]] = None

        # Autonomous mode active by default
        self.proactive_enabled = True

    def set_intervention_listener(self, callback: Callable[[str, str], None]):
        self.on_intervention_callback = callback

    def set_voice_alerts(self, enabled: bool):
        self.proactive_enabled = enabled
        print(f"[ProactiveAgent] Autonomous interactions set to: {'ENABLED' if enabled else 'PAUSED'}")

    @property
    def voice_alerts_enabled(self) -> bool:
        return self.proactive_enabled

    def start_study_session(self, subject: str = "Focus Session"):
        self.context_engine.start_study_session(subject)

    def stop_study_session(self):
        self.context_engine.stop_study_session()

    def start(self):
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._agent_loop, daemon=True)
        self.thread.start()
        print("[ProactiveAgent] Autonomous context-driven supervisor loop started.")

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2.0)
        print("[ProactiveAgent] Autonomous supervisor stopped.")

    def _agent_loop(self):
        while self.running:
            time.sleep(self.eval_interval_sec)

            if not self.proactive_enabled:
                continue

            try:
                # 1. Capture comprehensive temporal context snapshot
                snapshot = self.context_engine.get_context_snapshot()

                # Update speaker status in context engine
                if hasattr(self.speaker, "is_speaking"):
                    self.context_engine.set_speaking_state(self.speaker.is_speaking)

                # 2. Evaluate context with intelligent decision engine
                decision: Optional[DecisionResult] = self.decision_engine.evaluate(snapshot)

                if decision:
                    # 3. Generate natural, dynamic spoken response via AI Brain
                    speech_text = self.brain.generate_proactive_speech(
                        topic=decision.topic,
                        reason=decision.reason,
                        context=snapshot
                    )

                    if speech_text:
                        print(f"[ProactiveAgent] Speaking autonomously ({decision.topic}): \"{speech_text}\"")

                        # Record for temporal context and feedback learner
                        self.context_engine.record_ultron_speech(speech_text)
                        self.brain.register_proactive_speech(
                            topic=decision.topic,
                            text=speech_text,
                            reason=decision.reason
                        )

                        # Broadcast to UI clients (updates chat and triggers sphere speaking animation)
                        if self.on_intervention_callback:
                            try:
                                self.on_intervention_callback(decision.topic, speech_text)
                            except Exception as cb_err:
                                print(f"[ProactiveAgent] Broadcast callback notice: {cb_err}")

                        # Speak aloud through neural voice
                        self.speaker.speak(speech_text, block=False)

            except Exception as e:
                print(f"[ProactiveAgent] Loop evaluation error: {e}")
