"""ULTRON Intelligent Interruption & Decision Engine.

Evaluates multi-source context snapshots against an adaptive decision matrix.
Decides when to speak, when to wait, and when to deliberately remain silent.
Mode-aware: protects genuine breaks in Break Mode, supports focus in Study Mode,
and adaptively suggests Study Mode when learned habits/app signatures match.
"""

from typing import Dict, Any, Optional, List
from dataclasses import dataclass
from memory.learner import ActivityLearner


@dataclass
class DecisionResult:
    topic: str
    score: float
    reason: str
    context: Dict[str, Any]


class DecisionEngine:
    def __init__(self, learner: ActivityLearner, decision_threshold: float = 0.72):
        self.learner = learner
        self.decision_threshold = decision_threshold
        self.last_triggered: Dict[str, float] = {}

        # Base Cooldowns (in seconds) per topic
        self.base_cooldowns: Dict[str, float] = {
            "coding_trouble": 600.0,        # 10 minutes
            "fatigue_care": 900.0,          # 15 minutes
            "long_study_break": 2400.0,     # 40 minutes
            "hydration_care": 2700.0,       # 45 minutes
            "welcome_back": 1200.0,         # 20 minutes
            "phone_distraction": 900.0,     # 15 minutes
            "desk_departure": 1800.0,       # 30 minutes
            "task_upcoming": 600.0,         # 10 minutes
            "adaptive_study_offer": 1800.0, # 30 minutes
            "break_over": 900.0,            # 15 minutes
        }

    def evaluate(self, ctx: Dict[str, Any]) -> Optional[DecisionResult]:
        """Evaluates whether Ultron should proactively initiate an interaction."""
        now = ctx["timestamp"]
        active_mode = ctx.get("mode", "companion")

        # Gate 1: Interruption Lock (never interrupt recent chat or active TTS)
        if ctx.get("seconds_since_user_speech", 9999.0) < 45.0 or ctx.get("is_ultron_speaking"):
            return None

        candidates: List[DecisionResult] = []

        # If in BREAK mode, protect rest: skip distraction/error alerts, only wrap up long breaks or extreme sleep
        if active_mode == "break":
            if ctx.get("mode_elapsed_sec", 0) >= 900 and ctx.get("present"):
                candidates.append(DecisionResult(
                    topic="break_over",
                    score=0.78,
                    reason="User has rested in break mode for 15 minutes and is back at desk",
                    context=ctx
                ))
            elif ctx.get("fatigue_level") == "sleeping" and ctx.get("drowsy_duration_sec", 0) >= 15:
                candidates.append(DecisionResult(
                    topic="fatigue_care",
                    score=0.90,
                    reason="User appears to be asleep at desk",
                    context=ctx
                ))
        else:
            # Candidate 1: Adaptive Study Mode Offer (when not yet in Study Mode)
            if active_mode == "companion" and ctx.get("study_readiness_score", 0.0) >= 0.72:
                candidates.append(DecisionResult(
                    topic="adaptive_study_offer",
                    score=0.80,
                    reason=f"Adaptive study pattern detected: {ctx.get('study_readiness_reason')}",
                    context=ctx
                ))

            # Candidate 2: Coding or Terminal Error
            if ctx.get("has_error") and ctx.get("error_duration_sec", 0) >= 12:
                candidates.append(DecisionResult(
                    topic="coding_trouble",
                    score=0.88,
                    reason=f"Persistent code error '{ctx.get('error_keyword')}' detected on '{ctx.get('active_window')}'",
                    context=ctx
                ))

            # Candidate 3: Fatigue & Drowsiness
            if ctx.get("fatigue_level") in ["drowsy", "sleeping"] and ctx.get("drowsy_duration_sec", 0) >= 8:
                is_sleep = ctx.get("fatigue_level") == "sleeping"
                candidates.append(DecisionResult(
                    topic="fatigue_care",
                    score=0.95 if is_sleep else 0.85,
                    reason=f"User showing signs of fatigue ({ctx.get('fatigue_level')}) at desk",
                    context=ctx
                ))

            # Candidate 4: Long Continuous Study / Focus Break Recommendation
            effective_focus_min = max(ctx.get("continuous_focus_min", 0), ctx.get("study_duration_min", 0))
            if ctx.get("present") and effective_focus_min >= 45.0:
                candidates.append(DecisionResult(
                    topic="long_study_break",
                    score=0.82,
                    reason=f"User has been focused continuously for {effective_focus_min} minutes without a break",
                    context=ctx
                ))

            # Candidate 5: Water / Hydration Care during long desk stretch
            if ctx.get("present") and ctx.get("presence_duration_sec", 0) >= 3000.0:
                candidates.append(DecisionResult(
                    topic="hydration_care",
                    score=0.76,
                    reason="User has been seated continuously for over 50 minutes",
                    context=ctx
                ))

            # Candidate 6: Desk Return After Break
            if ctx.get("desk_transition") == "just_arrived":
                candidates.append(DecisionResult(
                    topic="welcome_back",
                    score=0.76,
                    reason="User returned to desk after stepping away",
                    context=ctx
                ))

            # Candidate 7: Phone Distraction During Focus / Study Mode
            is_focus_mode = ctx.get("is_studying") or ctx.get("category") in ["coding", "studying"]
            if ctx.get("phone_detected") and ctx.get("phone_duration_sec", 0) >= 70 and is_focus_mode:
                candidates.append(DecisionResult(
                    topic="phone_distraction",
                    score=0.84,
                    reason=f"Phone distraction detected for {ctx.get('phone_duration_sec')}s during active focus",
                    context=ctx
                ))

            # Candidate 8: Desk Departure After Prolonged Work
            if ctx.get("desk_transition") == "just_left" and effective_focus_min >= 25.0:
                candidates.append(DecisionResult(
                    topic="desk_departure",
                    score=0.73,
                    reason="User stepped away from desk following an extended work block",
                    context=ctx
                ))

            # Candidate 9: Upcoming Scheduled Task
            if ctx.get("upcoming_task"):
                t = ctx["upcoming_task"]
                candidates.append(DecisionResult(
                    topic="task_upcoming",
                    score=0.86,
                    reason=f"Scheduled task '{t.get('name')}' executing in {t.get('remaining_formatted')}",
                    context=ctx
                ))

        if not candidates:
            return None

        # Filter candidates by adaptive cooldowns and learned weights
        valid_candidates: List[DecisionResult] = []
        for cand in candidates:
            settings = self.learner.get_topic_settings(cand.topic)
            weight = settings.get("weight", 1.0)
            cooldown_mult = settings.get("cooldown_mult", 1.0)
            effective_cd = self.base_cooldowns.get(cand.topic, 900.0) * cooldown_mult

            if (now - self.last_triggered.get(cand.topic, 0.0)) < effective_cd:
                continue

            adjusted_score = min(1.0, cand.score * weight)
            if adjusted_score >= self.decision_threshold:
                cand.score = adjusted_score
                valid_candidates.append(cand)

        if not valid_candidates:
            return None

        valid_candidates.sort(key=lambda c: c.score, reverse=True)
        chosen = valid_candidates[0]
        self.last_triggered[chosen.topic] = now
        print(f"[DecisionEngine] Chosen '{chosen.topic}' (score {chosen.score:.2f}): {chosen.reason}")
        return chosen
