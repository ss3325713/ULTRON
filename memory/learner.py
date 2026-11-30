"""ULTRON Continuous Activity & Habit Learner.

Tracks user habits, focus patterns, and dynamically adapts proactive intervention
frequency based on real-time feedback (acceptance vs dismissal).
"""

import time
from typing import Dict, Any, Optional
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
                "proactive_preferences": {
                    "coding_trouble": {"weight": 1.1, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "fatigue_care": {"weight": 1.2, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "long_study_break": {"weight": 1.0, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "welcome_back": {"weight": 0.9, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "phone_distraction": {"weight": 1.1, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "desk_departure": {"weight": 0.8, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "task_upcoming": {"weight": 1.2, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                }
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

        if focus_score > 85:
            strengths = set(profile.get("focus_strengths", []))
            strengths.add(subject)
            profile["focus_strengths"] = list(strengths)

        self.update_profile(profile)

    def record_proactive_feedback(self, topic: str, feedback: str):
        """Adapts interruption timing and topic weights based on user feedback.
        
        feedback: 'accepted' (user welcomed or engaged with proactive advice)
                  'dismissed' (user said 'not now', 'shut up', 'leave me alone')
        """
        profile = self.get_profile()
        prefs = profile.get("proactive_preferences", {})

        if topic not in prefs:
            prefs[topic] = {"weight": 1.0, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0}

        entry = prefs[topic]
        if feedback == "dismissed":
            entry["dismissals"] = entry.get("dismissals", 0) + 1
            # Increase cooldown (up to 3.0x longer between reminders)
            entry["cooldown_mult"] = min(3.0, round(entry.get("cooldown_mult", 1.0) * 1.4, 2))
            # Decrease weight/priority
            entry["weight"] = max(0.3, round(entry.get("weight", 1.0) * 0.8, 2))
            print(f"[Learner] Learned user dismissed '{topic}'. Cooldown multiplier increased to {entry['cooldown_mult']}x.")
        elif feedback == "accepted":
            entry["acceptances"] = entry.get("acceptances", 0) + 1
            # Slightly reduce cooldown if user appreciates help
            entry["cooldown_mult"] = max(0.7, round(entry.get("cooldown_mult", 1.0) * 0.9, 2))
            # Boost weight/priority
            entry["weight"] = min(2.0, round(entry.get("weight", 1.0) * 1.2, 2))
            print(f"[Learner] Learned user welcomed '{topic}'. Weight increased to {entry['weight']}.")

        profile["proactive_preferences"] = prefs
        self.update_profile(profile)

    def get_topic_settings(self, topic: str) -> Dict[str, float]:
        """Returns adaptive weight and cooldown multiplier for a topic."""
        profile = self.get_profile()
        prefs = profile.get("proactive_preferences", {})
        entry = prefs.get(topic, {"weight": 1.0, "cooldown_mult": 1.0})
        return {
            "weight": entry.get("weight", 1.0),
            "cooldown_mult": entry.get("cooldown_mult", 1.0)
        }

    def get_learner_context_for_prompt(self) -> str:
        profile = self.get_profile()
        prefs = profile.get("proactive_preferences", {})
        active_prefs = [f"{k}: weight {v.get('weight', 1.0)}, dismissals {v.get('dismissals', 0)}" for k, v in prefs.items() if v.get("dismissals", 0) > 0 or v.get("acceptances", 0) > 0]

        return (
            f"User Profile for {profile.get('name', 'Sumit')}:\n"
            f"- Primary Goal: {profile.get('goal')}\n"
            f"- Total Study Time Logged: {profile.get('total_study_minutes', 0)} mins across {profile.get('sessions_completed', 0)} sessions\n"
            f"- Known Distraction Triggers: {', '.join(profile.get('distraction_triggers', []))}\n"
            f"- Known Strengths: {', '.join(profile.get('focus_strengths', []) or ['Building endurance'])}\n"
            f"- Learned Proactive Adaptation: {'; '.join(active_prefs) if active_prefs else 'Standard observant baseline'}\n"
            f"- Tone Guidance: User expects honest brotherly tough love, candid feedback, and emotional encouragement when fatigued."
        )
