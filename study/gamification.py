"""ULTRON Study Space Deterministic Gamification & Analytics Service (Phase 2)."""

from typing import Any, Dict, List
from study.repository import StudyRepository, local_day_key


class GamificationService:
    """Computes streaks, daily goal progress, overlap-safe rollups, and achievements."""

    def __init__(self, repo: StudyRepository):
        self.repo = repo

    def get_overview(self, days: int = 30) -> Dict[str, Any]:
        clean_days = max(1, min(365, int(days)))
        today = local_day_key()
        rollups = self.repo.get_daily_rollups(days=clean_days)
        streak = self.repo.get_streak_summary()
        achievements = self.repo.evaluate_achievements()
        goals = self.repo.list_goals()
        daily_goal = next((g for g in goals if g["scope"] == "daily" and g["subject_id"] is None), None)
        daily_target_min = int(daily_goal["target_minutes"]) if daily_goal else 120

        today_rollup = next((r for r in rollups if r["day_key"] == today), None)
        today_merged = float(today_rollup["merged_active_minutes"]) if today_rollup else 0.0
        pct = min(100.0, round((today_merged / max(1, daily_target_min)) * 100.0, 1))

        total_countdown = round(sum(float(r.get("countdown_minutes", 0.0)) for r in rollups), 2)
        total_stopwatch = round(sum(float(r.get("stopwatch_minutes", 0.0)) for r in rollups), 2)
        total_merged = round(sum(float(r.get("merged_active_minutes", 0.0)) for r in rollups), 2)

        return {
            "range_days": clean_days,
            "today_day_key": today,
            "daily_goal_minutes": daily_target_min,
            "today_merged_minutes": today_merged,
            "today_goal_progress_pct": pct,
            "today_goal_met": streak["today_goal_met"],
            "streak": streak,
            "totals": {
                "countdown_minutes": total_countdown,
                "stopwatch_minutes": total_stopwatch,
                "merged_active_minutes": total_merged,
                "sessions_count": sum(int(r.get("sessions_count", 0)) for r in rollups),
                "pomodoros_count": sum(int(r.get("pomodoros_count", 0)) for r in rollups),
            },
            "rollups": rollups,
            "subject_breakdown": self.repo.get_subject_analytics(days=clean_days),
            "achievements": achievements,
            "unlocked_count": sum(1 for a in achievements if a.get("unlocked_at") is not None),
        }

    def update_daily_goal(self, target_minutes: int) -> Dict[str, Any]:
        goal = self.repo.update_daily_goal(target_minutes)
        return {"goal": goal, "overview": self.get_overview(days=30)}
