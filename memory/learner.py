"""ULTRON Continuous Activity & Habit Learner."""

import time
from typing import Dict, Any
from memory.db import MemoryDB


class ActivityLearner:
    def __init__(self, db: MemoryDB):
        self.db = db
        self._ensure_default_profile()

    def _ensure_default_profile(self):
        profile = self.db.get_habit("user_profile")
        if not profile:
            default_profile = {
                "name": "Sumit",
                "goal": "Master deep work, focus on core studies, build impactful AI systems",
                "focus_strengths": [],
                "distraction_triggers": ["phone", "social media", "aimless web browsing"],
                "best_focus_hours": ["09:00-11:30", "21:00-23:30"],
                "total_study_minutes": 0,
                "sessions_completed": 0,
                "preferred_break_min": 5,
                "intervention_tolerance": "high",  # Expects ULTRON to be firm and stop distractions
            }
            self.db.set_habit("user_profile", default_profile)

    def get_profile(self) -> Dict[str, Any]:
        return self.db.get_habit("user_profile", {})

    def update_profile(self, updates: Dict[str, Any]):
        profile = self.get_profile()
        profile.update(updates)
        self.db.set_habit("user_profile", profile)

    def record_study_session(self, subject: str, minutes: float, focus_score: float, distractions: int):
        profile = self.get_profile()
        profile["total_study_minutes"] = round(profile.get("total_study_minutes", 0) + minutes, 1)
        profile["sessions_completed"] = profile.get("sessions_completed", 0) + 1

        # Adjust focus strengths or alerts based on score
        if focus_score > 85:
            strengths = set(profile.get("focus_strengths", []))
            strengths.add(subject)
            profile["focus_strengths"] = list(strengths)

        self.update_profile(profile)

    def get_learner_context_for_prompt(self) -> str:
        profile = self.get_profile()
        habits = self.db.get_all_habits()
        return (
            f"User Profile for {profile.get('name', 'Sumit')}:\n"
            f"- Primary Goal: {profile.get('goal')}\n"
            f"- Total Study Time Logged: {profile.get('total_study_minutes', 0)} mins across {profile.get('sessions_completed', 0)} sessions\n"
            f"- Known Distraction Triggers: {', '.join(profile.get('distraction_triggers', []))}\n"
            f"- Known Strengths: {', '.join(profile.get('focus_strengths', []) or ['Building endurance'])}\n"
            f"- Tone Guidance: User expects honest brotherly tough love, candid feedback, and emotional encouragement when fatigued."
        )
