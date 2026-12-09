"""ULTRON Study Space Deterministic Gamification & Analytics Service (Phase 2 / Phase 5)."""

from datetime import datetime, timedelta
from typing import Any, Dict, List
from study.repository import StudyRepository, local_day_key


class GamificationService:
    """Computes streaks, daily goal progress, overlap-safe rollups, and achievements."""

    def __init__(self, repo: StudyRepository):
        self.repo = repo

    def get_overview(self, days: int = 30) -> Dict[str, Any]:
        clean_days = max(1, min(365, int(days)))
        today = local_day_key()
        today_date = datetime.strptime(today, "%Y-%m-%d").date()
        rollups = self.repo.get_daily_rollups(days=clean_days)
        streak = self.repo.get_streak_summary()
        achievements = self.repo.evaluate_achievements()
        goals = self.repo.list_goals()
        daily_goal = next((g for g in goals if g["scope"] == "daily" and g["subject_id"] is None), None)
        daily_target_min = int(daily_goal["target_minutes"]) if daily_goal else 120

        rollup_map = {r["day_key"]: r for r in rollups}
        today_rollup = rollup_map.get(today)
        today_merged = float(today_rollup["merged_active_minutes"]) if today_rollup else 0.0
        pct = min(100.0, round((today_merged / max(1, daily_target_min)) * 100.0, 1))

        total_countdown = round(sum(float(r.get("countdown_minutes", 0.0)) for r in rollups), 2)
        total_stopwatch = round(sum(float(r.get("stopwatch_minutes", 0.0)) for r in rollups), 2)
        total_merged = round(sum(float(r.get("merged_active_minutes", 0.0)) for r in rollups), 2)

        # Dense chronological calendar series from (today - (clean_days - 1)) to today
        start_date = today_date - timedelta(days=clean_days - 1)
        calendar_days: List[Dict[str, Any]] = []
        for offset in range(clean_days):
            dk = (start_date + timedelta(days=offset)).isoformat()
            r = rollup_map.get(dk)
            calendar_days.append(
                {
                    "day_key": dk,
                    "countdown_minutes": round(float(r.get("countdown_minutes", 0.0)), 2) if r else 0.0,
                    "stopwatch_minutes": round(float(r.get("stopwatch_minutes", 0.0)), 2) if r else 0.0,
                    "merged_active_minutes": round(float(r.get("merged_active_minutes", 0.0)), 2) if r else 0.0,
                    "sessions_count": int(r.get("sessions_count", 0)) if r else 0,
                    "pomodoros_count": int(r.get("pomodoros_count", 0)) if r else 0,
                    "goal_met": 1 if (r and int(r.get("goal_met", 0)) == 1) else 0,
                }
            )

        # Rolling 7-day comparison against prior 7-day window
        weekly_rollups = rollups if clean_days >= 14 else self.repo.get_daily_rollups(days=14)
        weekly_map = {r["day_key"]: float(r.get("merged_active_minutes", 0.0)) for r in weekly_rollups}
        current_7d_keys = [(today_date - timedelta(days=d)).isoformat() for d in range(7)]
        previous_7d_keys = [(today_date - timedelta(days=d)).isoformat() for d in range(7, 14)]
        current_7d_minutes = round(sum(weekly_map.get(dk, 0.0) for dk in current_7d_keys), 2)
        previous_7d_minutes = round(sum(weekly_map.get(dk, 0.0) for dk in previous_7d_keys), 2)
        weekly_summary = {
            "current_7d_minutes": current_7d_minutes,
            "previous_7d_minutes": previous_7d_minutes,
            "delta_minutes": round(current_7d_minutes - previous_7d_minutes, 2),
            "goals_met_count": sum(1 for d in calendar_days if d["goal_met"] == 1),
        }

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
            "calendar_days": calendar_days,
            "weekly_summary": weekly_summary,
            "subject_breakdown": self.repo.get_subject_analytics(days=clean_days),
            "achievements": achievements,
            "unlocked_count": sum(1 for a in achievements if a.get("unlocked_at") is not None),
        }

    def update_daily_goal(self, target_minutes: int) -> Dict[str, Any]:
        goal = self.repo.update_daily_goal(target_minutes)
        return {"goal": goal, "overview": self.get_overview(days=30)}
