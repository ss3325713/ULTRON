"""ULTRON Study Space AI Mentor & Deterministic Revision Prioritizer (Phase 6).

Unifies deterministic Study Space context (timers, subjects, topics, tasks, planner blocks,
Cornell notes, flashcards, revision journal, gamification) with ULTRON's dual LLM engines
(Gemini primary + local Ollama fallback), natural-language timer control, SymPy math
verification, and a rich zero-500 offline mentor fallback.
"""

import re
import sqlite3
import logging
from typing import Any, Dict, List, Optional

from config import ENABLE_OLLAMA, OLLAMA_MODEL, ULTRON_DEPLOYMENT_MODE
from study.repository import local_day_key

logger = logging.getLogger("ultron.study.mentor")

VALID_MENTOR_MODES = ("explain", "doubt", "revision", "quiz")

_PRIORITY_LABELS = {
    1: "Urgent",
    2: "High",
    3: "Medium",
    4: "Planned",
}

_OFFLINE_NOTICE = (
    (
        "Cloud Gemini & local Ollama are currently offline, so I prepared this local "
        "Study Space brief from your saved notes, cards, and revision queue."
    )
    if ENABLE_OLLAMA
    else (
        "Cloud Gemini is currently offline (and local Ollama fallback is disabled in cloud mode), "
        "so I prepared this Study Space brief from your saved notes, cards, and revision queue."
    )
)

# Reject question/explanatory phrasing before matching imperative timer commands
_NON_COMMAND_PREFIX_RE = re.compile(
    r"^\s*(?:how|why|what|when|where|who|which|is|are|was|were|do|does|did|should|"
    r"would|explain|describe|tell\s+me\s+about|define|teach)\b",
    re.IGNORECASE,
)
_CONCEPT_QUESTION_RE = re.compile(
    r"\b(?:how\s+does|why\s+should|what\s+is|what\s+are|explain\s+how|works\??$)\b",
    re.IGNORECASE,
)
_POLITE_LEAD_RE = re.compile(
    r"^(?:(?:hey\s+)?ultron[\s,]+)?(?:(?:please|kindly)\s+|(?:can|could|would)\s+you\s+(?:please\s+)?)?",
    re.IGNORECASE,
)


class StudyMentorService:
    """AI Study Mentor reusing ULTRON's existing Brain, Repository, ModeManager, and Speaker."""

    def __init__(self, *, brain, repo, mode_manager, gamification, speaker=None):
        self.brain = brain
        self.repo = repo
        self.mode_manager = mode_manager
        self.gamification = gamification
        self.speaker = speaker

    # ----------------------------------------------------------
    # SUBJECT / TOPIC CONTEXT HELPERS
    # ----------------------------------------------------------
    def _subject_map(self) -> Dict[int, Dict[str, Any]]:
        return {int(s["id"]): s for s in self.repo.list_subjects(include_archived=True)}

    def _resolve_subject(
        self,
        *,
        subject: Optional[str] = None,
        subject_id: Optional[int] = None,
        strict: bool = False,
    ) -> tuple[Optional[str], Optional[int]]:
        subjects = self.repo.list_subjects(include_archived=True)
        by_id = {int(s["id"]): s for s in subjects}

        matched_row: Optional[Dict[str, Any]] = None
        if subject_id is not None:
            matched_row = by_id.get(int(subject_id))
            if matched_row is None and strict:
                raise ValueError("Subject not found")

        clean_subj = subject.strip() if isinstance(subject, str) and subject.strip() else None
        if clean_subj is None and matched_row is not None:
            clean_subj = str(matched_row["name"])

        resolved_id = int(subject_id) if (subject_id is not None and matched_row is not None) else (
            int(subject_id) if (subject_id is not None and not strict) else None
        )
        if resolved_id is None and clean_subj is not None:
            for row in subjects:
                if str(row["name"]).strip().lower() == clean_subj.lower():
                    resolved_id = int(row["id"])
                    break

        return clean_subj, resolved_id

    # ----------------------------------------------------------
    # DETERMINISTIC REVISION PRIORITIZATION
    # ----------------------------------------------------------
    def get_recommendations(self) -> List[Dict[str, Any]]:
        """Builds a deterministic, priority-ranked Study Space revision queue."""
        today = local_day_key()
        subj_map = self._subject_map()
        tasks = self.repo.list_tasks()
        task_topic_by_id = {int(t["id"]): (t.get("topic_text") or "").strip() for t in tasks}
        topics = self.repo.db.get_study_topics()
        topic_subject_map = {
            str(t.get("topic", "")).strip().lower(): (
                (subj_map.get(t.get("subject_id")) or {}).get("name")
                or (t.get("subject") or "").strip()
            )
            for t in topics
            if t.get("topic")
        }
        topic_subject_id_map = {
            str(t.get("topic", "")).strip().lower(): (
                int(t["subject_id"]) if t.get("subject_id") is not None else None
            )
            for t in topics
            if t.get("topic")
        }

        items: List[Dict[str, Any]] = []

        # Priority 1: Overdue tasks (non-empty due_date < today and status != 'done')
        overdue_tasks = [
            t for t in tasks
            if (t.get("due_date") or "").strip()
            and (t.get("due_date") or "").strip() < today
            and (t.get("status") or "").lower() != "done"
        ]
        overdue_tasks.sort(key=lambda t: ((t.get("due_date") or "").strip(), int(t.get("priority") or 2), int(t.get("id") or 0)))
        for t in overdue_tasks:
            sid = t.get("subject_id")
            sid_int = int(sid) if sid is not None else None
            subj_name = (subj_map.get(sid_int) or {}).get("name", "") if sid_int is not None else ""
            due = (t.get("due_date") or "").strip()
            items.append({
                "category": "overdue_task",
                "priority": 1,
                "priority_label": _PRIORITY_LABELS[1],
                "title": f"Overdue: {t['title']}",
                "reason": f"Due on {due} (currently {t.get('status', 'planned')}).",
                "subject": subj_name,
                "subject_id": sid_int,
                "task_id": int(t["id"]),
                "topic": (t.get("topic_text") or "").strip(),
                "action_type": "planner",
            })

        # Priority 2a: Topics flagged revision_needed or high difficulty (>= 0.65)
        flagged_topics = [
            t for t in topics
            if (t.get("status") or "").lower() == "revision_needed"
            or float(t.get("difficulty_score") or 0.0) >= 0.65
        ]
        flagged_topics.sort(
            key=lambda t: (
                0 if (t.get("status") or "").lower() == "revision_needed" else 1,
                -float(t.get("difficulty_score") or 0.0),
                str(t.get("topic") or "").lower(),
            )
        )
        for t in flagged_topics:
            topic_name = str(t.get("topic") or "").strip()
            diff = float(t.get("difficulty_score") or 0.0)
            status_str = (t.get("status") or "in_progress").strip()
            sid = t.get("subject_id")
            sid_int = int(sid) if sid is not None else None
            subj_name = (
                (subj_map.get(sid_int) or {}).get("name", "")
                if sid_int is not None
                else (t.get("subject") or "").strip()
            )
            reasons: List[str] = []
            if status_str.lower() == "revision_needed":
                reasons.append("marked revision_needed")
            if diff >= 0.65:
                reasons.append(f"difficulty {diff:.2f}")
            items.append({
                "category": "topic_revision",
                "priority": 2,
                "priority_label": _PRIORITY_LABELS[2],
                "title": f"Revise {topic_name}",
                "reason": "Topic " + " & ".join(reasons) + ".",
                "subject": subj_name,
                "subject_id": sid_int,
                "task_id": None,
                "topic": topic_name,
                "action_type": "focus",
            })

        # Priority 2b: Due flashcards grouped by earliest due topic
        if self.repo.db.count_due_flashcards() > 0:
            due_cards = self.repo.list_flashcards(due_only=True, limit=200)
            grouped: Dict[str, List[Dict[str, Any]]] = {}
            for card in due_cards:
                t_name = (card.get("topic") or "General").strip() or "General"
                grouped.setdefault(t_name, []).append(card)
            for t_name, cards in grouped.items():
                items.append({
                    "category": "due_flashcards",
                    "priority": 2,
                    "priority_label": _PRIORITY_LABELS[2],
                    "title": f"Review {len(cards)} due flashcard{'s' if len(cards) != 1 else ''}: {t_name}",
                    "reason": f"{len(cards)} spaced-repetition card(s) due for active recall.",
                    "subject": topic_subject_map.get(t_name.lower(), ""),
                    "subject_id": topic_subject_id_map.get(t_name.lower()),
                    "task_id": None,
                    "topic": t_name,
                    "action_type": "flashcards",
                })

        # Priority 3: Low-confidence (<= 2) or gap-flagged journal entries
        for entry in self.repo.list_journal_entries(limit=30):
            conf = int(entry.get("confidence") or 3)
            gaps = (entry.get("mistakes_or_gaps") or "").strip()
            if conf <= 2 or gaps:
                sid = entry.get("subject_id")
                sid_int = int(sid) if sid is not None else None
                subj_name = (subj_map.get(sid_int) or {}).get("name", "") if sid_int is not None else ""
                topic_txt = (entry.get("topic_text") or "").strip()
                reason_parts: List[str] = []
                if conf <= 2:
                    reason_parts.append(f"low confidence ({conf}/5)")
                if gaps:
                    snippet = gaps[:90] + ("..." if len(gaps) > 90 else "")
                    reason_parts.append(f"gap noted: {snippet}")
                items.append({
                    "category": "journal_gap",
                    "priority": 3,
                    "priority_label": _PRIORITY_LABELS[3],
                    "title": f"Address gap: {topic_txt}" if topic_txt else f"Review journal reflection ({entry.get('entry_date', today)})",
                    "reason": "; ".join(reason_parts).capitalize() + ".",
                    "subject": subj_name,
                    "subject_id": sid_int,
                    "task_id": None,
                    "topic": topic_txt,
                    "action_type": "journal",
                })

        # Priority 4: Today's scheduled planner blocks
        for block in self.repo.list_plan_blocks(plan_date=today):
            if (block.get("status") or "").lower() != "scheduled":
                continue
            sid = block.get("subject_id")
            sid_int = int(sid) if sid is not None else None
            subj_name = (subj_map.get(sid_int) or {}).get("name", "") if sid_int is not None else ""
            tid = block.get("task_id")
            tid_int = int(tid) if tid is not None else None
            topic_txt = task_topic_by_id.get(tid_int, "") if tid_int is not None else ""
            items.append({
                "category": "planner_block",
                "priority": 4,
                "priority_label": _PRIORITY_LABELS[4],
                "title": (block.get("title") or "Scheduled study block").strip(),
                "reason": f"Scheduled today at {block.get('start_hhmm') or '09:00'} ({int(block.get('duration_min') or 25)} min).",
                "subject": subj_name,
                "subject_id": sid_int,
                "task_id": tid_int,
                "topic": topic_txt,
                "action_type": "planner",
            })

        items.sort(key=lambda item: item["priority"])
        return items

    # ----------------------------------------------------------
    # CONTEXT SNAPSHOT
    # ----------------------------------------------------------
    def build_context_snapshot(
        self,
        subject: Optional[str] = None,
        subject_id: Optional[int] = None,
        topic: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Collects live timers, subject/topic focus, Cornell notes, due cards, gamification, and engine status."""
        resolved_subject, resolved_subject_id = self._resolve_subject(
            subject=subject,
            subject_id=subject_id,
            strict=False,
        )
        clean_topic = topic.strip() if isinstance(topic, str) and topic.strip() else None

        timers = self.mode_manager.get_study_timers_state()
        all_topics = self.repo.db.get_study_topics()
        matching_topics = []
        for t in all_topics:
            if clean_topic and clean_topic.lower() not in str(t.get("topic", "")).lower():
                continue
            if resolved_subject_id is not None and t.get("subject_id") is not None:
                if int(t["subject_id"]) != resolved_subject_id:
                    continue
            elif resolved_subject and resolved_subject.lower() not in str(t.get("subject", "")).lower():
                if not clean_topic:
                    continue
            matching_topics.append(t)
        if not matching_topics and not clean_topic and not resolved_subject:
            matching_topics = all_topics[:8]

        raw_notes = self.repo.list_cornell_notes(
            topic=clean_topic,
            subject_id=resolved_subject_id,
            limit=5,
        )
        if not raw_notes and clean_topic and resolved_subject_id is not None:
            raw_notes = self.repo.list_cornell_notes(topic=clean_topic, limit=5)
        cornell_snippets = [
            {
                "id": n["id"],
                "topic": n.get("topic", ""),
                "cues": (n.get("cues") or "")[:180],
                "notes": (n.get("notes") or "")[:320],
                "summary": (n.get("summary") or "")[:200],
            }
            for n in raw_notes
        ]

        overview = self.gamification.get_overview(days=30)
        recommendations = self.get_recommendations()
        due_count = self.repo.db.count_due_flashcards()

        return {
            "timers": timers,
            "subject": resolved_subject,
            "subject_id": resolved_subject_id,
            "topic": clean_topic,
            "matching_topics": matching_topics[:10],
            "cornell_notes": cornell_snippets,
            "due_flashcards_count": due_count,
            "streak": overview.get("streak", {}),
            "today_merged_minutes": overview.get("today_merged_minutes", 0.0),
            "daily_goal_minutes": overview.get("daily_goal_minutes", 120),
            "today_goal_progress_pct": overview.get("today_goal_progress_pct", 0.0),
            "today_goal_met": overview.get("today_goal_met", False),
            "recommendations": recommendations,
            "engine_status": {
                "gemini_configured": bool(getattr(self.brain, "client", None)),
                "ollama_available": bool(ENABLE_OLLAMA),
                "ollama_model": OLLAMA_MODEL if ENABLE_OLLAMA else "",
                "deployment_mode": ULTRON_DEPLOYMENT_MODE,
            },
        }

    # ----------------------------------------------------------
    # DETERMINISTIC NATURAL-LANGUAGE TIMER COMMANDS
    # ----------------------------------------------------------
    def try_timer_command(
        self,
        message: str,
        *,
        subject: Optional[str] = None,
        subject_id: Optional[int] = None,
        topic: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Parses narrow imperative Study Space timer commands without false-positive question triggers."""
        raw = (message or "").strip()
        if not raw:
            return None
        low = raw.lower()

        if _NON_COMMAND_PREFIX_RE.match(low) or _CONCEPT_QUESTION_RE.search(low):
            return None

        cmd_body = _POLITE_LEAD_RE.sub("", low).strip().rstrip(".! ")
        if not cmd_body:
            return None

        topic_text = (topic or "").strip()

        # 1. Stopwatch commands
        if re.match(r"^(?:start|begin|launch)\s+(?:the\s+|a\s+)?stopwatch\b", cmd_body):
            snap = self.mode_manager.start_study_stopwatch(
                subject=subject,
                subject_id=subject_id,
                topic_text=topic_text,
            )
            reply = "Started your Study Space stopwatch."
            return {
                "executed": True,
                "command": "stopwatch_start",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        if re.match(r"^(?:pause|stop)\s+(?:the\s+)?stopwatch\b", cmd_body):
            res = self.mode_manager.control_study_stopwatch("pause")
            snap = res.get("timers") or self.mode_manager.get_study_timers_state()
            reply = "Paused your Study Space stopwatch."
            return {
                "executed": True,
                "command": "stopwatch_pause",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        if re.match(r"^(?:resume|continue)\s+(?:the\s+)?stopwatch\b", cmd_body):
            res = self.mode_manager.control_study_stopwatch("resume")
            snap = res.get("timers") or self.mode_manager.get_study_timers_state()
            reply = "Resumed your Study Space stopwatch."
            return {
                "executed": True,
                "command": "stopwatch_resume",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        if re.match(r"^reset\s+(?:the\s+)?stopwatch\b", cmd_body):
            res = self.mode_manager.control_study_stopwatch("reset")
            snap = res.get("timers") or self.mode_manager.get_study_timers_state()
            reply = "Reset your Study Space stopwatch."
            return {
                "executed": True,
                "command": "stopwatch_reset",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        if re.match(r"^(?:(?:take|record|add)\s+(?:a\s+)?(?:stopwatch\s+)?lap|stopwatch\s+lap)\b", cmd_body):
            res = self.mode_manager.control_study_stopwatch("lap")
            snap = res.get("timers") or self.mode_manager.get_study_timers_state()
            laps = snap.get("stopwatch", {}).get("laps", [])
            lap_num = len(laps)
            reply = f"Recorded stopwatch lap {lap_num}." if lap_num else "Recorded a stopwatch lap."
            return {
                "executed": True,
                "command": "stopwatch_lap",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        # 2. Countdown controls
        if re.match(r"^(?:pause|stop)\s+(?:the\s+)?(?:timer|countdown|pomodoro)\b", cmd_body):
            res = self.mode_manager.control_study_countdown("pause")
            snap = res.get("timers") or self.mode_manager.get_study_timers_state()
            reply = "Paused your Study Space countdown timer."
            return {
                "executed": True,
                "command": "countdown_pause",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        if re.match(r"^(?:resume|continue)\s+(?:the\s+)?(?:timer|countdown|pomodoro)\b", cmd_body):
            res = self.mode_manager.control_study_countdown("resume")
            snap = res.get("timers") or self.mode_manager.get_study_timers_state()
            reply = "Resumed your Study Space countdown timer."
            return {
                "executed": True,
                "command": "countdown_resume",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        if re.match(r"^reset\s+(?:the\s+)?(?:timer|countdown|pomodoro)\b", cmd_body):
            res = self.mode_manager.control_study_countdown("reset")
            snap = res.get("timers") or self.mode_manager.get_study_timers_state()
            reply = "Reset your Study Space countdown timer."
            return {
                "executed": True,
                "command": "countdown_reset",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        if re.match(r"^(?:skip|next)\s+(?:the\s+)?(?:phase|break|interval)\b", cmd_body):
            res = self.mode_manager.control_study_countdown("skip_phase")
            snap = res.get("timers") or self.mode_manager.get_study_timers_state()
            phase = snap.get("countdown", {}).get("phase", "work")
            reply = f"Advanced countdown to the {phase.replace('_', ' ')} phase."
            return {
                "executed": True,
                "command": "countdown_skip_phase",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        # 3. Countdown start commands
        custom_m = re.match(
            r"^(?:start|begin|launch)\s+(?:a\s+|an\s+)?(-?\d+)\s*(?:-\s*)?(?:m|min|mins|minute|minutes)\s*(?:timer|countdown|focus|block|study|pomodoro)?\b",
            cmd_body,
        ) or re.match(
            r"^(?:start|begin|launch)\s+(?:a\s+|an\s+)?(?:timer|countdown)\s+(?:for\s+)?(-?\d+)\s*(?:m|min|mins|minute|minutes)\b",
            cmd_body,
        )
        if custom_m:
            minutes = int(custom_m.group(1))
            if minutes < 1 or minutes > 240:
                raise ValueError("Countdown duration must be between 1 and 240 minutes.")
            snap = self.mode_manager.start_study_countdown(
                preset_key="custom",
                work_minutes=minutes,
                subject=subject,
                subject_id=subject_id,
                topic_text=topic_text,
            )
            reply = f"Started a {minutes}-minute Study Space countdown timer."
            return {
                "executed": True,
                "command": "countdown_start_custom",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        if re.match(r"^(?:start|begin|launch)\s+(?:a\s+|an\s+)?deep\s*(?:work\s*)?block\b", cmd_body):
            snap = self.mode_manager.start_study_countdown(
                preset_key="deep_50_10",
                subject=subject,
                subject_id=subject_id,
                topic_text=topic_text,
            )
            reply = "Started a 50/10 Deep Focus block."
            return {
                "executed": True,
                "command": "countdown_start_deep_block",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        if re.match(r"^(?:start|begin|launch)\s+(?:a\s+|an\s+)?pomodoro(?:\s+timer|\s+countdown|\s+session)?\b", cmd_body):
            snap = self.mode_manager.start_study_countdown(
                preset_key="pomodoro_25_5",
                subject=subject,
                subject_id=subject_id,
                topic_text=topic_text,
            )
            reply = "Started a 25/5 Pomodoro focus session."
            return {
                "executed": True,
                "command": "countdown_start_pomodoro",
                "reply": reply,
                "spoken": reply,
                "timers": snap,
            }

        return None

    # ----------------------------------------------------------
    # PROMPT & OFFLINE FALLBACK BUILDERS
    # ----------------------------------------------------------
    def _build_mentor_prompt(
        self,
        *,
        message: str,
        mode: str,
        ctx: Dict[str, Any],
        math_res: Optional[Dict[str, Any]] = None,
        conversation_history: Optional[List[Dict[str, str]]] = None,
    ) -> str:
        cd = ctx["timers"].get("countdown", {})
        sw = ctx["timers"].get("stopwatch", {})
        notes_lines = [
            f"- [{n['topic']}] Cues: {n['cues']} | Notes: {n['notes']} | Summary: {n['summary']}"
            for n in ctx.get("cornell_notes", [])[:3]
        ]
        rec_lines = [
            f"- (P{r['priority']} {r['action_type']}) {r['title']}: {r['reason']}"
            for r in ctx.get("recommendations", [])[:4]
        ]

        # Include recent journal gaps relevant to context
        gap_lines: List[str] = []
        subj_id = ctx.get("subject_id")
        topic_q = (ctx.get("topic") or "").lower()
        for entry in self.repo.list_journal_entries(limit=12):
            if subj_id is not None and entry.get("subject_id") not in (None, subj_id):
                continue
            gaps = (entry.get("mistakes_or_gaps") or "").strip()
            conf = int(entry.get("confidence") or 3)
            e_topic = (entry.get("topic_text") or "").strip()
            if topic_q and topic_q not in e_topic.lower() and not gaps:
                continue
            if conf <= 2 or gaps:
                gap_lines.append(
                    f"- [{e_topic or entry.get('entry_date', '')}] confidence={conf}/5; gaps={gaps[:140]}"
                )
            if len(gap_lines) >= 3:
                break

        mode_instructions = {
            "explain": (
                "MODE: EXPLAIN — Teach the concept intuitively from first principles with a crisp "
                "example and a 1-question check for understanding at the end."
            ),
            "doubt": (
                "MODE: DOUBT — Directly resolve the student's question or calculation step-by-step. "
                "Use LaTeX ($...$ / $$...$$) for math/physics and end calculations with "
                "**Final Answer:**\\n[[SOL]]...[[/SOL]]."
            ),
            "revision": (
                "MODE: REVISION — Synthesize a high-yield revision brief referencing the student's "
                "saved Cornell notes, journal gaps, due flashcards, and priority queue."
            ),
            "quiz": (
                "MODE: QUIZ — Run an active-recall quiz. Ask 1 focused, probing question (or grade "
                "their answer if they replied to a question) based on the active topic, notes, or flashcards."
            ),
        }[mode]

        math_anchor = ""
        if math_res and math_res.get("success"):
            math_anchor = (
                "\nVERIFIED SYMPY COMPUTATION (exact mathematical anchor; stay consistent with it):\n"
                f"{math_res.get('reply', '')}\n"
            )

        conversation_context = ""
        if conversation_history is not None:
            history = []
            for item in conversation_history[-12:]:
                role = str(item.get("role") or "user").upper()
                content = str(item.get("content") or "").strip()
                if role in ("USER", "ASSISTANT") and content:
                    history.append(f"{role}: {content}")
            if history:
                conversation_context = "RELEVANT EARLIER MESSAGES IN THIS CONVERSATION:\n" + "\n".join(history) + "\n\n"
        memory_context = ""
        learning_memory = getattr(self.brain, "learning_memory", None)
        if learning_memory:
            try:
                saved_memories = learning_memory.prompt_context(message)
                if saved_memories:
                    memory_context = saved_memories + "\n\n"
            except Exception:
                logger.warning("Learning memory retrieval failed; continuing without it", exc_info=True)

        knowledge_context = ""
        knowledge_lib = getattr(self.brain, "knowledge_library", None)
        if knowledge_lib:
            try:
                kb_block = knowledge_lib.format_context_block(message, limit=3)
                if kb_block:
                    knowledge_context = kb_block + "\n\n"
            except Exception:
                logger.warning("Knowledge library retrieval failed in Mentor; continuing without it", exc_info=True)

        youtube_context = ""
        youtube_svc = getattr(self.brain, "youtube_service", None)
        if youtube_svc:
            try:
                yt_query = f"{ctx.get('topic') or ''} {message}".strip()
                yt_block = youtube_svc.format_ai_context_block(yt_query, limit=4)
                if yt_block:
                    youtube_context = yt_block + "\n\n"
            except Exception:
                logger.warning("YouTube lecture retrieval failed in Mentor; continuing without it", exc_info=True)

        return (
            "You are ULTRON's Study Space Mentor — warm, sharp, structured, and grounded in the student's real workspace.\n\n"
            f"ACTIVE CONTEXT:\n"
            f"- Subject: {ctx.get('subject') or 'General'} | Topic: {ctx.get('topic') or 'Unspecified'}\n"
            f"- Focus Countdown: status={cd.get('status', 'idle')}, phase={cd.get('phase', 'work')}, "
            f"remaining_sec={cd.get('remaining_sec', 0)}, subject={cd.get('subject', '')}, topic={cd.get('topic_text', '')}\n"
            f"- Study Stopwatch: status={sw.get('status', 'idle')}, elapsed_sec={sw.get('elapsed_sec', 0)}\n"
            f"- Today Active Minutes: {ctx.get('today_merged_minutes', 0.0)} / {ctx.get('daily_goal_minutes', 120)} min "
            f"(streak={ctx.get('streak', {}).get('current_streak_days', 0)} days)\n"
            f"- Due Flashcards: {ctx.get('due_flashcards_count', 0)}\n\n"
            f"CORNELL NOTES EXCERPTS:\n{chr(10).join(notes_lines) if notes_lines else '- None saved for this query yet.'}\n\n"
            f"RECENT JOURNAL GAPS:\n{chr(10).join(gap_lines) if gap_lines else '- None flagged.'}\n\n"
            f"TOP REVISION PRIORITIES:\n{chr(10).join(rec_lines) if rec_lines else '- Queue is clear.'}\n"
            f"{math_anchor}\n"
            f"{memory_context}"
            f"{knowledge_context}"
            f"{youtube_context}"
            f"{conversation_context}"
            f"{mode_instructions}\n\n"
            "Append [[TEACHER_VOICE: <1-3 warm spoken sentences without LaTeX syntax>]] at the very end.\n\n"
            f"STUDENT MESSAGE: {message}\n"
            "MENTOR:"
        )

    def _build_offline_reply(
        self,
        *,
        message: str,
        mode: str,
        ctx: Dict[str, Any],
        math_res: Optional[Dict[str, Any]],
    ) -> tuple[str, str]:
        """Synthesizes a deterministic local Study Space brief when Gemini and Ollama are offline."""
        sections: List[str] = [_OFFLINE_NOTICE]
        spoken_parts: List[str] = [
            "Cloud Gemini and local Ollama are currently offline, so here is a local Study Space brief from your saved materials."
        ]

        # Check SymPy even outside doubt mode if not already evaluated
        if math_res is None and getattr(self.brain, "math_solver", None) is not None:
            try:
                math_res = self.brain.math_solver.try_solve(message)
            except Exception:
                math_res = None

        if math_res and math_res.get("success"):
            sections.append(f"### Verified Math Solution\n{math_res['reply']}")
            if math_res.get("spoken"):
                spoken_parts.append(math_res["spoken"])

        # Matching Cornell notes
        query_term = ctx.get("topic") or message[:40]
        notes = self.repo.list_cornell_notes(
            q=query_term,
            subject_id=ctx.get("subject_id"),
            limit=2,
        )
        if not notes and ctx.get("topic"):
            notes = self.repo.list_cornell_notes(topic=ctx["topic"], limit=2)
        if notes:
            note_lines = []
            for n in notes:
                summary = (n.get("summary") or n.get("notes") or "").strip()[:180]
                note_lines.append(f"- **{n.get('topic', 'Note')}**: {summary}")
            sections.append("### Saved Cornell Notes\n" + "\n".join(note_lines))

        # Relevant due flashcards
        due_cards = self.repo.db.get_due_flashcards(topic=ctx.get("topic"), limit=3)
        if not due_cards:
            due_cards = self.repo.list_flashcards(due_only=True, limit=3)
        if due_cards:
            card_lines = []
            for c in due_cards:
                if mode == "quiz":
                    card_lines.append(f"- **[{c.get('topic', 'Card')}] Q:** {c.get('question', '')}")
                else:
                    card_lines.append(
                        f"- **[{c.get('topic', 'Card')}] Q:** {c.get('question', '')} — **A:** {c.get('answer', '')}"
                    )
            sections.append("### Due Flashcards\n" + "\n".join(card_lines))

        # YouTube lecture context offline
        youtube_svc = getattr(self.brain, "youtube_service", None)
        if youtube_svc:
            try:
                yt_block = youtube_svc.format_ai_context_block(f"{ctx.get('topic') or ''} {message}", limit=2)
                if yt_block:
                    sections.append("### Saved YouTube Lectures & Notes\n" + yt_block)
            except Exception:
                pass

        # Ranked recommendations
        top_recs = ctx.get("recommendations", [])[:3]
        if top_recs:
            rec_lines = [
                f"{idx}. **{r['title']}** ({r['action_type']}) — {r['reason']}"
                for idx, r in enumerate(top_recs, start=1)
            ]
            sections.append("### Top Recommended Study Steps\n" + "\n".join(rec_lines))
            spoken_parts.append(f"Your top priority right now is {top_recs[0]['title']}.")
        elif not notes and not due_cards and not (math_res and math_res.get("success")):
            sections.append(
                f"### Next Step ({mode.title()})\n"
                "Add a Cornell note, flashcard, or study task for this topic so local briefs can pull deeper context even offline."
            )

        return "\n\n".join(sections), " ".join(spoken_parts)

    # ----------------------------------------------------------
    # MAIN ASK ENTRYPOINT
    # ----------------------------------------------------------
    def ask(
        self,
        *,
        message: str,
        mode: str = "explain",
        subject: Optional[str] = None,
        subject_id: Optional[int] = None,
        topic: Optional[str] = None,
        speak: bool = False,
        conversation_history: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        clean_msg = (message or "").strip()
        if not clean_msg:
            raise ValueError("Message cannot be empty.")

        clean_mode = (mode or "explain").strip().lower()
        if clean_mode == "revision_plan":
            clean_mode = "revision"
        if clean_mode not in VALID_MENTOR_MODES:
            raise ValueError(f"Unsupported mentor mode '{mode}'. Expected one of: {', '.join(VALID_MENTOR_MODES)}.")

        resolved_subject, resolved_subject_id = self._resolve_subject(
            subject=subject,
            subject_id=subject_id,
            strict=True,
        )

        # 1. Deterministic Study Space timer commands take precedence
        timer_cmd = self.try_timer_command(
            clean_msg,
            subject=resolved_subject,
            subject_id=resolved_subject_id,
            topic=topic,
        )
        if timer_cmd is not None:
            reply = timer_cmd["reply"]
            spoken = timer_cmd.get("spoken") or reply
            try:
                self.brain._record_interaction(clean_msg, reply)
            except Exception:
                pass
            spoken_on_server = False
            if speak and self.speaker is not None:
                try:
                    self.speaker.speak(spoken)
                    spoken_on_server = True
                except Exception:
                    spoken_on_server = False
            return {
                "reply": reply,
                "spoken": spoken,
                "spoken_on_server": spoken_on_server,
                "engine": "timer_cmd",
                "mode": clean_mode,
                "action": {"type": "timer_cmd", "command": timer_cmd["command"]},
                "timers": timer_cmd["timers"],
                "recommendations": self.get_recommendations(),
            }

        # 2. Symbolic math anchor for doubt mode
        math_res: Optional[Dict[str, Any]] = None
        if clean_mode == "doubt" and getattr(self.brain, "math_solver", None) is not None:
            try:
                math_res = self.brain.math_solver.try_solve(clean_msg)
            except Exception:
                math_res = None

        # 3. Build rich context snapshot & prompt
        ctx = self.build_context_snapshot(
            subject=resolved_subject,
            subject_id=resolved_subject_id,
            topic=topic,
        )
        prompt = self._build_mentor_prompt(
            message=clean_msg,
            mode=clean_mode,
            ctx=ctx,
            math_res=math_res,
            conversation_history=conversation_history,
        )

        # 4. Try Gemini primary -> local Ollama fallback
        raw_reply: Optional[str] = None
        engine = "offline_mentor"
        try:
            raw_reply = self.brain._call_gemini(prompt)
        except Exception:
            raw_reply = None

        if raw_reply and raw_reply.strip():
            engine = "gemini"
        else:
            try:
                raw_reply = self.brain._call_ollama(prompt)
            except Exception:
                raw_reply = None
            if raw_reply and raw_reply.strip():
                engine = "ollama"

        # 5. Graceful zero-500 offline fallback
        offline_spoken: Optional[str] = None
        if not raw_reply or not raw_reply.strip():
            engine = "offline_mentor"
            raw_reply, offline_spoken = self._build_offline_reply(
                message=clean_msg,
                mode=clean_mode,
                ctx=ctx,
                math_res=math_res,
            )

        reply, extracted_spoken = self.brain._extract_teacher_voice(raw_reply)
        spoken = extracted_spoken or offline_spoken

        try:
            self.brain._record_interaction(clean_msg, reply)
        except Exception:
            pass

        spoken_on_server = False
        if speak and self.speaker is not None:
            try:
                self.speaker.speak(spoken or reply)
                spoken_on_server = True
            except Exception:
                spoken_on_server = False

        action_data: Optional[Dict[str, Any]] = None
        if math_res and math_res.get("success"):
            action_data = {
                "type": "sympy_math",
                "kind": math_res["kind"],
                "latex": math_res["latex"],
            }

        return {
            "reply": reply,
            "spoken": spoken,
            "spoken_on_server": spoken_on_server,
            "engine": engine,
            "mode": clean_mode,
            "subject": resolved_subject,
            "subject_id": resolved_subject_id,
            "topic": (topic or "").strip() or None,
            "action": action_data,
            "timers": ctx["timers"],
            "recommendations": ctx["recommendations"],
        }
