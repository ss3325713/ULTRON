"""Phase 7.8: Unified Dashboard & Main ULTRON Context Aggregation Service.

Aggregates study progress, academic goals/mastery, today's planner blocks &
tasks, assessments/mistakes, shared knowledge library documents, and learning
memory into one lightweight summary for the Main ULTRON UI and AI prompt context.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from study.repository import StudyRepository, local_day_key

logger = logging.getLogger("ultron.unified_dashboard")


def _compute_days_remaining(date_str: Optional[str]) -> Optional[int]:
    if not date_str:
        return None
    raw = str(date_str).strip()[:10]
    try:
        target = date.fromisoformat(raw)
        return (target - date.today()).days
    except Exception:
        return None


class UnifiedDashboardService:
    """Read-only aggregator unifying Study Space and Main ULTRON state."""

    def __init__(
        self,
        repo: StudyRepository,
        gamification: Any = None,
        mode_manager: Any = None,
        learning_memory: Any = None,
        knowledge_library: Any = None,
        planner_automation: Any = None,
        calendar_service: Any = None,
        youtube_service: Any = None,
    ) -> None:
        self.repo = repo
        self.gamification = gamification
        self.mode_manager = mode_manager
        self.learning_memory = learning_memory
        self.knowledge_library = knowledge_library
        self.planner_automation = planner_automation
        self.calendar_service = calendar_service
        self.youtube_service = youtube_service

    def get_unified_summary(self) -> Dict[str, Any]:
        today = local_day_key()

        # 1. Study & Streak Overview
        overview: Dict[str, Any] = {}
        if self.gamification is not None:
            try:
                overview = self.gamification.get_overview(days=30) or {}
            except Exception:
                logger.warning("Failed to load gamification overview", exc_info=True)

        mode_state: Dict[str, Any] = {}
        timers_state: Dict[str, Any] = {}
        if self.mode_manager is not None:
            try:
                mode_state = self.mode_manager.get_state() or {}
                timers_state = self.mode_manager.get_study_timers_state() or {}
            except Exception:
                logger.warning("Failed to load mode_manager state", exc_info=True)

        streak_info = overview.get("streak") or {}
        study_block = {
            "today_minutes": round(float(overview.get("today_merged_minutes") or 0.0), 1),
            "daily_goal_minutes": int(overview.get("daily_goal_minutes") or 120),
            "goal_progress_pct": round(float(overview.get("today_goal_progress_pct") or 0.0), 1),
            "streak_days": int(streak_info.get("current_streak_days") or 0),
            "xp": int(overview.get("xp") or 0),
            "level": int(overview.get("level") or 1),
            "active_mode": mode_state.get("mode") or "normal",
            "active_subject": mode_state.get("subject") or "",
            "timers": timers_state,
        }

        # 2. Academic Goals & Mastery
        all_goals = self.repo.list_academic_goals()
        active_goals_raw = [g for g in all_goals if (g.get("status") or "active") == "active"]
        active_goals: List[Dict[str, Any]] = []
        for g in active_goals_raw[:6]:
            gid = g.get("id")
            mastery_pct = 0.0
            node_count = 0
            try:
                ms = self.repo.get_goal_mastery_summary(gid) or {}
                nodes = ms.get("nodes") or []
                node_count = int(ms.get("node_count") or len(nodes))
                mastery_pct = round(float(ms.get("avg_mastery") or 0.0), 1)
            except Exception:
                pass
            target_dt = g.get("exam_date") or g.get("target_date")
            active_goals.append(
                {
                    "id": gid,
                    "title": g.get("title") or "",
                    "exam_name": g.get("exam_name") or "",
                    "exam_date": g.get("exam_date"),
                    "target_date": g.get("target_date"),
                    "priority": g.get("priority") or "medium",
                    "days_remaining": _compute_days_remaining(target_dt),
                    "mastery_pct": mastery_pct,
                    "node_count": node_count,
                }
            )

        # 3. Planner & Pending Tasks
        today_blocks = self.repo.list_plan_blocks(plan_date=today)
        all_tasks = self.repo.list_tasks()
        pending_tasks = [
            t for t in all_tasks if (t.get("status") or "pending") not in ("completed", "done", "cancelled")
        ]

        pending_proposals_count = 0
        active_reminders_count = 0
        if self.planner_automation is not None:
            try:
                proposals = self.planner_automation.list_proposals(limit=20) or []
                pending_proposals_count = sum(1 for p in proposals if p.get("status") == "pending")
            except Exception:
                pass
            try:
                reminders = self.planner_automation.list_reminders() or []
                active_reminders_count = sum(1 for r in reminders if r.get("enabled", True))
            except Exception:
                pass

        # 4. Assessments & Mistakes
        assessments = self.repo.list_assessments(limit=20)
        recent_attempts = self.repo.list_assessment_attempts(limit=5)
        mistakes = self.repo.list_assessment_mistakes(limit=50)
        unresolved_mistakes = [m for m in mistakes if not m.get("resolved")]

        # 5. Shared Knowledge Library
        recent_docs: List[Dict[str, Any]] = []
        doc_count = 0
        if self.knowledge_library is not None:
            try:
                docs = self.knowledge_library.list_documents(limit=50) or []
                doc_count = len(docs)
                recent_docs = [
                    {
                        "id": d.get("id"),
                        "title": d.get("title"),
                        "file_type": d.get("file_type"),
                        "page_count": d.get("page_count") or 1,
                        "subject_id": d.get("subject_id"),
                        "topic_id": d.get("topic_id"),
                    }
                    for d in docs[:5]
                ]
            except Exception:
                logger.warning("Failed to list knowledge documents", exc_info=True)

        # 6. Learning Memory Counts
        active_memories_count = 0
        pending_memories_count = 0
        if self.learning_memory is not None:
            try:
                active_memories_count = len(self.learning_memory.list_memories(status="active", limit=100) or [])
                pending_memories_count = len(self.learning_memory.list_memories(status="review", limit=100) or [])
            except Exception:
                pass

        return {
            "today": today,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "study": study_block,
            "academic": {
                "total_goals": len(all_goals),
                "active_goals": active_goals,
            },
            "planner": {
                "today_blocks": today_blocks[:6],
                "today_blocks_count": len(today_blocks),
                "pending_tasks": pending_tasks[:6],
                "pending_tasks_count": len(pending_tasks),
                "pending_proposals_count": pending_proposals_count,
                "active_reminders_count": active_reminders_count,
            },
            "assessments": {
                "total_assessments": len(assessments),
                "recent_attempts": recent_attempts[:3],
                "unresolved_mistakes_count": len(unresolved_mistakes),
            },
            "knowledge": {
                "document_count": doc_count,
                "recent_documents": recent_docs,
            },
            "memory": {
                "active_count": active_memories_count,
                "pending_review_count": pending_memories_count,
            },
            "calendar": self._get_calendar_block(today),
            "youtube": self._get_youtube_block(),
        }

    def _get_youtube_block(self) -> Dict[str, Any]:
        if self.youtube_service is None:
            return {"video_count": 0, "total_watched_min": 0.0, "avg_coverage_pct": 0.0, "recent_videos": []}
        try:
            videos = self.youtube_service.list_videos() or []
            total_sec = sum(int(v.get("watched_sec") or 0) for v in videos)
            avg_cov = round(sum(float(v.get("coverage_pct") or 0.0) for v in videos) / len(videos), 1) if videos else 0.0
            recent = [
                {
                    "id": v.get("id"),
                    "video_id": v.get("video_id"),
                    "title": v.get("title"),
                    "url": v.get("url"),
                    "watched_sec": int(v.get("watched_sec") or 0),
                    "coverage_pct": float(v.get("coverage_pct") or 0.0),
                    "last_position_sec": int(v.get("last_position_sec") or 0),
                    "completion_status": v.get("completion_status") or "not_started",
                    "topic_label": (v.get("subtopic_text") or (v.get("hierarchy_labels") or {}).get("topic_title") or (v.get("hierarchy_labels") or {}).get("subject_name") or ""),
                }
                for v in videos[:5]
            ]
            return {
                "video_count": len(videos),
                "total_watched_min": round(total_sec / 60.0, 1),
                "avg_coverage_pct": avg_cov,
                "recent_videos": recent,
            }
        except Exception:
            logger.warning("Failed to load YouTube summary", exc_info=True)
            return {"video_count": 0, "total_watched_min": 0.0, "avg_coverage_pct": 0.0, "recent_videos": []}

    def _get_calendar_block(self, today: str) -> Dict[str, Any]:
        if self.calendar_service is None:
            return {"connected": False, "today_events": [], "pending_actions_count": 0}
        try:
            st = self.calendar_service.get_status()
            evs = self.calendar_service.list_events(start_date=today, end_date=today)
            return {
                "connected": bool(st.get("connected")),
                "account_email": st.get("account_email") or "",
                "today_events": evs[:6],
                "pending_actions_count": int(st.get("pending_actions") or 0),
                "conflicts_count": int(st.get("conflicts") or 0),
            }
        except Exception:
            logger.warning("Failed to load calendar summary", exc_info=True)
            return {"connected": False, "today_events": [], "pending_actions_count": 0}

    def format_ai_context_block(self, max_chars: int = 1200) -> str:
        """Compact bounded summary for Main ULTRON's system prompt."""
        try:
            summary = self.get_unified_summary()
        except Exception:
            logger.warning("Unified context build failed", exc_info=True)
            return ""

        lines: List[str] = []
        st = summary["study"]
        lines.append(
            f"- Study Today: {st['today_minutes']}m / {st['daily_goal_minutes']}m "
            f"({st['goal_progress_pct']}%), Streak: {st['streak_days']}d, XP: {st['xp']} (Lv {st['level']})"
        )

        goals = summary["academic"]["active_goals"]
        if goals:
            g_parts = []
            for g in goals[:3]:
                rem = f", {g['days_remaining']}d left" if g.get("days_remaining") is not None else ""
                g_parts.append(f"{g['title']} (mastery {g['mastery_pct']}%{rem})")
            lines.append("- Active Goals: " + "; ".join(g_parts))

        pl = summary["planner"]
        if pl["today_blocks"]:
            b_parts = [
                f"{b.get('start_hhmm') or ''} ({b.get('duration_min') or 25}m) {b.get('title', '')}".strip()
                for b in pl["today_blocks"][:3]
            ]
            lines.append("- Today's Schedule: " + "; ".join(b_parts))
        if pl["pending_tasks"]:
            t_parts = [f"{t.get('title', '')} ({t.get('priority', 'medium')})" for t in pl["pending_tasks"][:3]]
            lines.append(f"- Pending Tasks ({pl['pending_tasks_count']}): " + "; ".join(t_parts))

        asmt = summary["assessments"]
        if asmt["unresolved_mistakes_count"] > 0:
            lines.append(f"- Assessment Mistakes to Review: {asmt['unresolved_mistakes_count']}")

        kb = summary["knowledge"]
        if kb["document_count"] > 0:
            lines.append(f"- Knowledge Library: {kb['document_count']} shared documents")

        cal = summary.get("calendar") or {}
        if cal.get("today_events"):
            ev_parts = [f"{e.get('title', '')} ({str(e.get('start_iso', ''))[11:16]})" for e in cal["today_events"][:3]]
            lines.append("- Calendar Today: " + "; ".join(ev_parts))

        yt = summary.get("youtube") or {}
        if yt.get("video_count", 0) > 0:
            lines.append(
                f"- YouTube Lectures: {yt['video_count']} saved ({yt['total_watched_min']}m watched, {yt['avg_coverage_pct']}% avg unique coverage)"
            )

        text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[: max_chars - 3].rstrip() + "..."
        return text
