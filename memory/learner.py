"""ULTRON Continuous Activity, Habit & Adaptive Mode Learner.

Tracks user habits, focus patterns, and dynamically adapts:
1. Proactive intervention timing (acceptance vs dismissal cooldowns)
2. How & when the user starts Study Mode (learned trigger phrases, app signatures, and circadian study hours)
3. Adaptive default Study Timer duration based on real completed sessions
"""

import time
import re
from typing import Dict, Any, List, Optional, Tuple
from memory.db import MemoryDB

BASE_STUDY_WINDOW_SIGNATURES = [
    "pdf", "lecture", "coursera", "udemy", "khan", "notes", "obsidian",
    "notion", "physics", "calculus", "chemistry", "math", "ncert", "mit", "arxiv", "wikipedia"
]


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
                "preferred_study_min": 30,
                "intervention_tolerance": "high",
                "proactive_preferences": {
                    "coding_trouble": {"weight": 1.1, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "fatigue_care": {"weight": 1.2, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "long_study_break": {"weight": 1.0, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "welcome_back": {"weight": 0.9, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "phone_distraction": {"weight": 1.1, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "desk_departure": {"weight": 0.8, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "task_upcoming": {"weight": 1.2, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "adaptive_study_offer": {"weight": 1.05, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "hydration_care": {"weight": 1.0, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                    "break_over": {"weight": 1.0, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0},
                },
                "learned_study_model": {
                    "hour_counts": {},           # {"21": 4, "9": 3}
                    "learned_app_keywords": [],  # Window keywords active when user starts Study Mode
                    "learned_phrases": {},       # {"custom trigger phrase": "study"}
                    "auto_enter_confidence": 0.5
                }
            }
            self.db.set_habit("user_profile", default_profile)
        else:
            # Ensure newer keys exist for backward compatibility
            changed = False
            if "preferred_study_min" not in profile:
                profile["preferred_study_min"] = 30
                changed = True
            if "learned_study_model" not in profile:
                profile["learned_study_model"] = {
                    "hour_counts": {},
                    "learned_app_keywords": [],
                    "learned_phrases": {},
                    "auto_enter_confidence": 0.5
                }
                changed = True
            prefs = profile.setdefault("proactive_preferences", {})
            for k in ["adaptive_study_offer", "hydration_care", "break_over"]:
                if k not in prefs:
                    prefs[k] = {"weight": 1.0, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0}
                    changed = True
            if changed:
                self.db.set_habit("user_profile", profile)

    def get_profile(self) -> Dict[str, Any]:
        return self.db.get_habit("user_profile", {})

    def update_profile(self, updates: Dict[str, Any]):
        profile = self.get_profile()
        profile.update(updates)
        self.db.set_habit("user_profile", profile)

    def record_study_session(self, subject: str, minutes: float, focus_score: float, distractions: int):
        profile = self.get_profile()
        profile["total_study_minutes"] = round(profile.get("total_study_minutes", 0) + minutes, 1)
        prev_count = profile.get("sessions_completed", 0)
        profile["sessions_completed"] = prev_count + 1

        # Exponential moving average of preferred study session length (bounded 15-60 min)
        if minutes >= 10:
            cur_pref = float(profile.get("preferred_study_min", 30))
            new_pref = round(0.7 * cur_pref + 0.3 * minutes)
            profile["preferred_study_min"] = max(15, min(60, int(new_pref)))

        if focus_score > 85:
            strengths = set(profile.get("focus_strengths", []))
            strengths.add(subject)
            profile["focus_strengths"] = list(strengths)

        self.update_profile(profile)

    def get_preferred_study_minutes(self) -> int:
        return int(self.get_profile().get("preferred_study_min", 30))

    # ==========================================================
    # ADAPTIVE MODE TRIGGER & SCHEDULE LEARNING
    # ==========================================================
    def record_mode_entry(self, mode: str, subject: str, trigger_phrase: str, window_title: str, trigger_type: str = "voice"):
        """Learns WHEN and HOW the user enters a mode (especially Study Mode)."""
        now = time.time()
        lt = time.localtime(now)
        hour_key = str(lt.tm_hour)

        profile = self.get_profile()
        model = profile.setdefault("learned_study_model", {
            "hour_counts": {},
            "learned_app_keywords": [],
            "learned_phrases": {},
            "auto_enter_confidence": 0.5
        })

        if mode == "study":
            # 1. Learn peak study hours
            hc = model.setdefault("hour_counts", {})
            hc[hour_key] = hc.get(hour_key, 0) + 1

            # 2. Learn app/window signature preceding Study Mode
            win_low = (window_title or "").lower()
            tokens = [t for t in re.findall(r"[a-z]{4,}", win_low) if t not in {"google", "chrome", "desktop", "window", "ultron", "directory", "elitebook"}]
            learned_apps = set(model.get("learned_app_keywords", []))
            for tok in tokens[:3]:
                if len(learned_apps) < 35:
                    learned_apps.add(tok)
            model["learned_app_keywords"] = list(learned_apps)

            # 3. Learn custom user trigger phrase if non-generic
            clean_p = re.sub(r"[^a-z0-9\s]", "", (trigger_phrase or "").lower()).strip()
            if clean_p and 2 <= len(clean_p.split()) <= 6 and "study mode" not in clean_p:
                phrases = model.setdefault("learned_phrases", {})
                phrases[clean_p] = "study"

            self.update_profile(profile)

    def match_learned_phrase(self, text: str) -> Optional[str]:
        """Checks if user's utterance matches a previously learned custom mode trigger phrase."""
        clean_p = re.sub(r"[^a-z0-9\s]", "", (text or "").lower()).strip()
        if not clean_p:
            return None
        model = self.get_profile().get("learned_study_model", {})
        phrases = model.get("learned_phrases", {})
        return phrases.get(clean_p)

    def evaluate_study_readiness(self, ctx: Dict[str, Any]) -> Tuple[float, str]:
        """Scores how likely the user is starting/ready for Study Mode right now (0.0 - 1.0)."""
        if ctx.get("mode") == "study" or ctx.get("mode") == "break":
            return 0.0, "Already in structured mode"
        if not ctx.get("present", False):
            return 0.0, "User not at desk"

        score = 0.0
        reasons: List[str] = []

        profile = self.get_profile()
        model = profile.get("learned_study_model", {})
        hour_counts = model.get("hour_counts", {})
        cur_hour = time.localtime().tm_hour

        # Factor 1: Learned study hour or configured best_focus_hours
        in_learned_hour = hour_counts.get(str(cur_hour), 0) >= 2
        in_default_window = (9 <= cur_hour <= 12) or (20 <= cur_hour <= 23)
        if in_learned_hour:
            score += 0.35
            reasons.append(f"matches your learned {cur_hour}:00 study routine")
        elif in_default_window:
            score += 0.18
            reasons.append("within your peak focus hours")

        # Factor 2: Active desktop window / physical book detection
        win_title = (ctx.get("active_window") or "").lower()
        cat = ctx.get("category", "neutral")
        learned_apps = set(model.get("learned_app_keywords", []))

        if ctx.get("reading_book"):
            score += 0.45
            reasons.append("reading a physical book/notebook on camera")
        elif cat == "studying":
            score += 0.45
            reasons.append(f"engaged in study window '{ctx.get('active_window')}'")
        elif any(k in win_title for k in BASE_STUDY_WINDOW_SIGNATURES) or any(k in win_title for k in learned_apps):
            score += 0.35
            reasons.append(f"opened study material ('{ctx.get('active_window')}')")

        # Factor 3: Sustained focus without phone distraction
        if ctx.get("continuous_focus_min", 0) >= 2.0 and not ctx.get("phone_detected"):
            score += 0.20
            reasons.append("focused without phone distraction")

        return min(1.0, round(score, 2)), ", ".join(reasons)

    def get_learned_study_insights(self) -> Dict[str, Any]:
        profile = self.get_profile()
        model = profile.get("learned_study_model", {})
        hc = model.get("hour_counts", {})
        top_hours = sorted(hc.items(), key=lambda kv: kv[1], reverse=True)[:3]
        return {
            "preferred_study_min": profile.get("preferred_study_min", 30),
            "peak_learned_hours": [f"{int(h):02d}:00" for h, _ in top_hours],
            "learned_app_keywords": model.get("learned_app_keywords", [])[:10],
            "custom_phrases": list(model.get("learned_phrases", {}).keys())[:10],
        }

    # ==========================================================
    # PROACTIVE FEEDBACK LEARNING
    # ==========================================================
    def record_proactive_feedback(self, topic: str, feedback: str):
        """Adapts interruption timing and topic weights based on user feedback."""
        profile = self.get_profile()
        prefs = profile.get("proactive_preferences", {})

        if topic not in prefs:
            prefs[topic] = {"weight": 1.0, "cooldown_mult": 1.0, "acceptances": 0, "dismissals": 0}

        entry = prefs[topic]
        if feedback == "dismissed":
            entry["dismissals"] = entry.get("dismissals", 0) + 1
            entry["cooldown_mult"] = min(3.0, round(entry.get("cooldown_mult", 1.0) * 1.4, 2))
            entry["weight"] = max(0.3, round(entry.get("weight", 1.0) * 0.8, 2))
            print(f"[Learner] User dismissed '{topic}'. Cooldown multiplier -> {entry['cooldown_mult']}x.")
        elif feedback == "accepted":
            entry["acceptances"] = entry.get("acceptances", 0) + 1
            entry["cooldown_mult"] = max(0.7, round(entry.get("cooldown_mult", 1.0) * 0.9, 2))
            entry["weight"] = min(2.0, round(entry.get("weight", 1.0) * 1.2, 2))
            print(f"[Learner] User welcomed '{topic}'. Weight -> {entry['weight']}.")

        profile["proactive_preferences"] = prefs
        self.update_profile(profile)

    def get_topic_settings(self, topic: str) -> Dict[str, float]:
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
        active_prefs = [
            f"{k}: weight {v.get('weight', 1.0)}, dismissals {v.get('dismissals', 0)}"
            for k, v in prefs.items()
            if v.get("dismissals", 0) > 0 or v.get("acceptances", 0) > 0
        ]
        insights = self.get_learned_study_insights()
        peak_h = ", ".join(insights["peak_learned_hours"]) or ", ".join(profile.get("best_focus_hours", []))

        return (
            f"User Profile for {profile.get('name', 'Sumit')}:\n"
            f"- Primary Goal: {profile.get('goal')}\n"
            f"- Study Stats: {profile.get('total_study_minutes', 0)} mins across {profile.get('sessions_completed', 0)} sessions (Adaptive session target: {insights['preferred_study_min']} mins)\n"
            f"- Learned Study Hours: {peak_h}\n"
            f"- Known Distraction Triggers: {', '.join(profile.get('distraction_triggers', []))}\n"
            f"- Known Strengths: {', '.join(profile.get('focus_strengths', []) or ['Building endurance'])}\n"
            f"- Proactive Adaptation: {'; '.join(active_prefs) if active_prefs else 'Standard observant baseline'}\n"
            f"- Tone Guidance: Honest brotherly mentor, warm, crystal-clear step-by-step explanations."
        )
