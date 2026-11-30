"""ULTRON Intelligent Interruption & Decision Engine.

Evaluates multi-source context snapshots against an adaptive decision matrix.
Decides when to speak, when to wait, and when to deliberately remain silent.
Applies per-topic cooldowns adjusted by user feedback (dismissal vs acceptance).
"""

import time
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
            "coding_trouble": 600.0,      # 10 minutes
            "fatigue_care": 900.0,        # 15 minutes
            "long_study_break": 2400.0,   # 40 minutes
            "welcome_back": 1200.0,       # 20 minutes
            "phone_distraction": 900.0,   # 15 minutes
            "desk_departure": 1800.0,     # 30 minutes
            "task_upcoming": 600.0,       # 10 minutes
        }

    def evaluate(self, ctx: Dict[str, Any]) -> Optional[DecisionResult]:
        """Evaluates whether Ultron should proactively initiate an interaction."""
        now = ctx["timestamp"]

        # Gate 1: Interruption Lock
        # Do not interrupt if user spoke recently (< 45s) or Ultron is actively speaking
        if ctx["seconds_since_user_speech"] < 45.0 or ctx["is_ultron_speaking"]:
            return None

        candidates: List[DecisionResult] = []

        # Candidate 1: Coding or Terminal Error
        if ctx.get("has_error") and ctx.get("error_duration_sec", 0) >= 12:
            candidates.append(DecisionResult(
                topic="coding_trouble",
                score=0.88,
                reason=f"Persistent code error '{ctx.get('error_keyword')}' detected on active window '{ctx.get('active_window')}'",
                context=ctx
            ))

        # Candidate 2: Fatigue & Drowsiness
        if ctx.get("fatigue_level") in ["drowsy", "sleeping"] and ctx.get("drowsy_duration_sec", 0) >= 8:
            is_sleep = ctx.get("fatigue_level") == "sleeping"
            candidates.append(DecisionResult(
                topic="fatigue_care",
                score=0.95 if is_sleep else 0.85,
                reason=f"User showing signs of severe fatigue ({ctx.get('fatigue_level')}) at desk for {ctx.get('drowsy_duration_sec')}s",
                context=ctx
            ))

        # Candidate 3: Long Continuous Study / Focus (Break Recommendation)
        effective_focus_min = max(ctx.get("continuous_focus_min", 0), ctx.get("study_duration_min", 0))
        if ctx.get("present") and effective_focus_min >= 45.0:
            candidates.append(DecisionResult(
                topic="long_study_break",
                score=0.82,
                reason=f"User has been focused continuously for {effective_focus_min} minutes without a break",
                context=ctx
            ))

        # Candidate 4: Desk Return After Break
        if ctx.get("desk_transition") == "just_arrived":
            candidates.append(DecisionResult(
                topic="welcome_back",
                score=0.76,
                reason="User returned to desk after stepping away",
                context=ctx
            ))

        # Candidate 5: Phone Distraction During Focus
        is_focus_mode = ctx.get("is_studying") or ctx.get("category") in ["coding", "studying"]
        if ctx.get("phone_detected") and ctx.get("phone_duration_sec", 0) >= 70 and is_focus_mode:
            candidates.append(DecisionResult(
                topic="phone_distraction",
                score=0.84,
                reason=f"Phone distraction detected for {ctx.get('phone_duration_sec')}s during active focus session",
                context=ctx
            ))

        # Candidate 6: Desk Departure After Prolonged Work
        if ctx.get("desk_transition") == "just_left" and effective_focus_min >= 25.0:
            candidates.append(DecisionResult(
                topic="desk_departure",
                score=0.73,
                reason="User stepped away from desk following an extended work block",
                context=ctx
            ))

        # Candidate 7: Upcoming Task / Schedule
        if ctx.get("upcoming_task"):
            t = ctx["upcoming_task"]
            candidates.append(DecisionResult(
                topic="task_upcoming",
                score=0.86,
                reason=f"Scheduled task '{t.get('name')}' is executing in {t.get('remaining_formatted')}",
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

            base_cd = self.base_cooldowns.get(cand.topic, 900.0)
            effective_cd = base_cd * cooldown_mult

            # Check if this topic is in cooldown
            last_time = self.last_triggered.get(cand.topic, 0.0)
            if (now - last_time) < effective_cd:
                continue

            # Apply learned weight to candidate score
            adjusted_score = min(1.0, cand.score * weight)
            if adjusted_score >= self.decision_threshold:
                cand.score = adjusted_score
                valid_candidates.append(cand)

        if not valid_candidates:
            # Deliberate decision to remain silent
            return None

        # Select highest-priority candidate
        valid_candidates.sort(key=lambda c: c.score, reverse=True)
        chosen = valid_candidates[0]

        # Record trigger timestamp
        self.last_triggered[chosen.topic] = now
        print(f"[DecisionEngine] Chosen candidate '{chosen.topic}' with score {chosen.score:.2f}: {chosen.reason}")
        return chosen
