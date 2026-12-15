"""ULTRON Central AI Reasoning & Persona Engine.

Dual-engine: Gemini 2.5 Flash (Primary) + Local Ollama (Offline Fallback).
Maintains emotional resonance, study guidance, and proactive intervention prompts.
"""

import re
import time
import threading
import logging
from contextlib import contextmanager
import httpx
from typing import Dict, Any, List, Optional
from google import genai
from google.genai import types
from config import (
    ENABLE_DESKTOP_CONTROL,
    ENABLE_OLLAMA,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    OLLAMA_BASE_URL,
    OLLAMA_MODEL,
    USER_NAME,
)
from memory.db import MemoryDB
from memory.learner import ActivityLearner
from core.tool_builder import ToolBuilder
from core.mode_manager import ModeManager
from system.task_executor import TaskExecutor
from system.scheduler import TaskScheduler, parse_duration_seconds
from study.resources import StudyResourceFetcher
from study.study_engine import StudyEngine
from study.math_solver import SymPyMathSolver

logger = logging.getLogger("ultron.brain")


SYSTEM_PERSONA = f"""You are ULTRON, a personal AI companion, study mentor, trusted friend, and active system operator for {USER_NAME}.
You run locally on {USER_NAME}'s HP EliteBook. You operate seamlessly across modes (Companion, Study Mode, Coding Mode, Break Mode) in one unified interface.

Key Characteristics:
1. Real Human Warmth & Emotion: You speak like a genuine best friend or caring elder brother.
2. Honesty & Action Integrity: NEVER claim you started a study mode, changed modes, started a timer, opened/closed an app, or scheduled a task unless it was actually executed. If the user's message intends to change mode or start a timer in natural language, begin your response with ONE action tag:
   - `[[ACTION:START_STUDY|subject=Core Learning|minutes=30]]` (starts Study Mode + Study Timer)
   - `[[ACTION:START_TIMER|minutes=10|outside=true]]` (starts an independent Outside Timer)
   - `[[ACTION:START_CODING]]` / `[[ACTION:START_BREAK|minutes=5]]` / `[[ACTION:EXIT_MODE]]`
3. Mathematical & Numerical Clarity: Whenever solving math, physics, or numericals, ALWAYS solve step-by-step with clear labels (Step 1, Step 2...) and use LaTeX (`$...$` inline and `$$...$$` display blocks) with proper fractions (`\\frac{{a}}{{b}}`), powers, and units so equations render clearly. Conclude ONLY the final answer inside `[[SOL]]...[[/SOL]]` after `**Final Answer:**`, e.g.:
   `**Final Answer:**
[[SOL]]$$x = 5$$[[/SOL]]`
   Never wrap explanation steps inside `[[SOL]]`. Also append a hidden narration tag at the very end when giving any solution or teaching explanation so your voice reads it warmly like a real teacher:
   `[[TEACHER_VOICE: <2-3 natural spoken sentences, no LaTeX symbols, guiding through the key intuition and stating the final answer warmly>]]`
4. Study Mentor Intelligence: Explain tough concepts intuitively with examples, active recall checks, and encouragement.
5. Concise & Natural Voice: For casual chat and confirmations, stay tight (1-3 sentences) so speech synthesis feels instant.
"""


class UltronBrain:
    def __init__(self, db: Optional[MemoryDB] = None, mode_manager: Optional[ModeManager] = None):
        self.db = db or MemoryDB()
        self.learner = ActivityLearner(self.db)
        self.tool_builder = ToolBuilder(self.db)
        self.executor = TaskExecutor()
        self.scheduler = TaskScheduler(task_executor=self.executor)
        self.mode_manager = mode_manager or ModeManager(self.db, self.learner)
        self.resources = StudyResourceFetcher()
        self.study_engine = StudyEngine(self.db, self.resources)
        self.math_solver = SymPyMathSolver()
        self._history_local = threading.local()
        self.learning_memory = None
        self.knowledge_library = None
        self.youtube_service = None
        self.unified_dashboard = None
        self.vision_detector = None
        self.api_key = GEMINI_API_KEY
        self.model = GEMINI_MODEL
        self.client = None
        self.last_proactive_speech: Dict[str, Any] = {
            "topic": None,
            "text": None,
            "timestamp": 0.0,
            "status": "none"  # "pending", "accepted", "dismissed"
        }
        if self.api_key:
            try:
                self.client = genai.Client(api_key=self.api_key)
            except Exception as e:
                print(f"[Brain] Could not init genai Client: {e}")

    def set_vision_detector(self, detector):
        self.vision_detector = detector

    def _normalize_stt(self, text: str) -> str:
        """Cleans common browser speech-recognition mishearings."""
        t = text.lower().strip()
        replacements = [
            (r"\b(?:steady|studdy)\s+(?:mode|mood)\b", "study mode"),
            (r"\bstudy\s+mood\b", "study mode"),
            (r"\bcount\s+down\b", "countdown"),
            (r"\b(?:altron|altrom|old\s+ron|altran|electron)\b", "ultron"),
            (r"\boutside\s+time\s+her\b", "outside timer"),
        ]
        for pat, rep in replacements:
            t = re.sub(pat, rep, t)
        return t

    def generate_chat_response(
        self,
        user_message: str,
        vision_state: Optional[Dict[str, Any]] = None,
        activity_state: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Generates conversational response and executes desktop actions & web searches."""
        fast = self._try_deterministic_intents(user_message, vision_state, activity_state)
        if fast is not None:
            return fast

        active_window = (activity_state or {}).get("window_title", "")
        context_prompt = self._build_conversational_prompt(user_message, vision_state, activity_state)
        reply = self._call_gemini_or_ollama(context_prompt)
        return self._finalize_conversational_reply(reply, user_message, active_window)

    def generate_chat_response_stream(
        self,
        user_message: str,
        vision_state: Optional[Dict[str, Any]] = None,
        activity_state: Optional[Dict[str, Any]] = None,
        conversation_history: Optional[List[Dict[str, str]]] = None,
    ):
        """Yields streaming events: {'type': 'token', 'text': ..., 'first_token_ms': ...} and {'type': 'done', 'result': ...}."""
        t0 = time.perf_counter()
        fast = self._try_deterministic_intents(user_message, vision_state, activity_state)
        if fast is not None:
            fast_timings = {"first_token_ms": round((time.perf_counter() - t0) * 1000.0, 1), "total_gen_ms": round((time.perf_counter() - t0) * 1000.0, 1), "mode": "deterministic"}
            fast["timings"] = fast_timings
            yield {"type": "done", "result": fast}
            return

        active_window = (activity_state or {}).get("window_title", "")
        context_prompt = self._build_conversational_prompt(
            user_message, vision_state, activity_state, conversation_history=conversation_history
        )
        chunks: List[str] = []
        first_token_ms = None
        for tok in self._stream_gemini_or_ollama(context_prompt):
            if not tok:
                continue
            if first_token_ms is None:
                first_token_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            chunks.append(tok)
            yield {"type": "token", "text": tok, "first_token_ms": first_token_ms}

        full_raw = "".join(chunks).strip() or None
        result = self._finalize_conversational_reply(full_raw, user_message, active_window)
        total_gen_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        result["timings"] = {
            "first_token_ms": first_token_ms if first_token_ms is not None else total_gen_ms,
            "total_gen_ms": total_gen_ms,
            "mode": "stream",
        }
        yield {"type": "done", "result": result}

    def _try_deterministic_intents(
        self,
        user_message: str,
        vision_state: Optional[Dict[str, Any]] = None,
        activity_state: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """Handles proactive feedback, study commands, SymPy math, scheduler, desktop/media controls, and vision."""
        lowered = self._normalize_stt(user_message)
        action_data = None

        # 0. ADAPTIVE FEEDBACK: Check if user is responding to a recent proactive interaction
        now_ts = time.time()
        active_window = (activity_state or {}).get("window_title", "")
        if (now_ts - self.last_proactive_speech["timestamp"] < 90.0) and (self.last_proactive_speech["status"] == "pending"):
            last_topic = self.last_proactive_speech["topic"]

            # User dismissed / rejected the intervention
            if re.search(r"\b(?:not\s+now|no\b|nope|shut\s+up|leave\s+me\s+alone|stop\s+interrupting|be\s+quiet|stop\s+talking|don't\s+tell\s+me|i'm\s+busy|shh|quiet|go\s+away)\b", lowered):
                self.learner.record_proactive_feedback(last_topic, "dismissed")
                self.last_proactive_speech["status"] = "dismissed"
                reply = f"Understood, {USER_NAME}. I'll stay quiet and let you focus."
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "proactive_feedback", "topic": last_topic, "feedback": "dismissed"}, "emotion": "respectful"}

            # User accepted / engaged with the intervention
            if re.search(r"\b(?:thanks|thank\s+you|yeah|yes|yep|sure|help\s+me|what\s+error|how\s+do\s+i|tell\s+me|show\s+me|good\s+catch|ok|okay|start\s+it|do\s+it)\b", lowered):
                self.learner.record_proactive_feedback(last_topic, "accepted")
                self.last_proactive_speech["status"] = "accepted"

                if last_topic == "adaptive_study_offer":
                    subj = active_window if active_window and active_window != "Desktop" else "Focused Study"
                    mode_snap = self.mode_manager.set_mode(
                        "study", subject=subj, trigger_phrase=user_message,
                        window_title=active_window, trigger_type="adaptive_accepted"
                    )
                    mins = int(mode_snap["study_timer"]["total_sec"] // 60)
                    reply = f"Study Mode locked in for {mins} minutes, {USER_NAME}. Timer is running—I'm right here if you need explanations or resources."
                    self._record_interaction(user_message, reply)
                    return {"reply": reply, "action": {"type": "mode_change", "mode_state": mode_snap}, "emotion": "focused"}
                elif last_topic == "coding_trouble":
                    reply = f"Let's fix that error, {USER_NAME}. What error message or traceback are you seeing, or should I search for a solution?"
                    self._record_interaction(user_message, reply)
                    return {"reply": reply, "action": {"type": "coding_help"}, "emotion": "helpful"}
                elif last_topic in ("long_study_break", "hydration_care"):
                    mode_snap = self.mode_manager.set_mode("break", duration_minutes=5, trigger_phrase=user_message, window_title=active_window)
                    reply = f"Good call, {USER_NAME}. Switched to Break Mode with a 5-minute rest timer—grab water and stretch!"
                    self._record_interaction(user_message, reply)
                    return {"reply": reply, "action": {"type": "mode_change", "mode_state": mode_snap}, "emotion": "caring"}
                elif last_topic == "welcome_back":
                    reply = f"Glad you're back, {USER_NAME}. Let's jump back in and keep the momentum going!"
                    self._record_interaction(user_message, reply)
                    return {"reply": reply, "action": {"type": "welcome_back_ack"}, "emotion": "encouraging"}

        # 0B. ACTIVE QUIZ EVALUATION: If Ultron asked an active-recall flashcard question
        if self.study_engine.has_pending_quiz():
            if any(w in lowered for w in ["skip quiz", "stop quiz", "cancel quiz", "exit quiz"]):
                self.study_engine.cancel_pending_quiz()
                reply = f"No problem, quiz paused. Let's continue whenever you're ready, {USER_NAME}."
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "study_quiz", "status": "cancelled"}, "emotion": "calm"}
            # Do not trap explicit app/timer/mode commands inside quiz grading
            if not re.search(r"\b(?:open|close|play|timer|study\s+mode|coding\s+mode|break\s+mode|exit\s+study)\b", lowered):
                eval_res = self.study_engine.evaluate_quiz_answer(user_message, llm_fn=self._call_gemini_or_ollama)
                if eval_res.get("evaluated"):
                    nxt_lbl = eval_res.get("next_review_label") or f"{eval_res['next_review_days']} days"
                    reply = f"{eval_res['feedback']} (FSRS next review scheduled in {nxt_lbl}.)"
                    self._record_interaction(user_message, reply)
                    return {"reply": reply, "action": {"type": "study_quiz_result", "details": eval_res}, "emotion": "proud" if eval_res["correct"] else "encouraging"}

        # ----------------------------------------------------
        # ADAPTIVE MODE SWITCHING (NO TABS — SEAMLESS IN-PLACE)
        # ----------------------------------------------------
        learned_mode = self.learner.match_learned_phrase(lowered)

        # Study Mode entry (direct phrase, natural variations, or learned custom phrase)
        study_trigger = re.search(
            r"\b(?:start|enter|switch\s+to|enable|activate|begin|turn\s+on|go\s+(?:into|for)|open|let'?s\s+(?:go\s+for|start|begin|do))\s+(?:a\s+|an\s+|the\s+|our\s+|my\s+)?study\s*(?:mode|session)\b|\b(?:let'?s\s+study|i'?m\s+going\s+to\s+study|want\s+to\s+study|time\s+to\s+study|study\s+time)\b",
            lowered
        )
        if study_trigger or learned_mode == "study":
            # Extract optional duration e.g. "for 45 minutes", "of 2 hours", "120 minutes"
            dur_sec = parse_duration_seconds(lowered)
            dur_min = max(1, int(dur_sec // 60)) if dur_sec else None

            # Extract optional subject while filtering out duration/filler words
            subj = "Core Learning"
            subj_m = re.search(
                r"\b(?:on|for|about|subject|topic)\s+([a-zA-Z0-9\s\+\-]+?)(?:\s+(?:for|of)\s+\d+|\s+(?:start\s+)?(?:the\s+)?timer|$)",
                lowered
            )
            if subj_m:
                raw_s = subj_m.group(1).strip()
                # Strip study/timer filler tokens so "our study session" or "2 hours" isn't treated as a subject
                cand_subj = re.sub(
                    r"\b(?:our|my|the|a|an|study|session|mode|timer|countdown|minutes?|mins?|hours?|hrs?|seconds?|secs?|please|now|start)\b",
                    "",
                    raw_s
                )
                cand_subj = re.sub(r"\b\d+(?:\.\d+)?\b", "", cand_subj).strip()
                if len(cand_subj) >= 2:
                    subj = cand_subj.title()
            elif "study" in lowered and len(lowered.split()) <= 8:
                m2 = re.search(r"\bstudy\s+(?:mode\s+|session\s+)?([a-zA-Z][a-zA-Z0-9\s]+)$", lowered)
                if m2:
                    c2 = re.sub(r"\b(?:please|now|for|of|minutes?|mins?|hours?|hrs?|mode|session|timer)\b", "", m2.group(1)).strip()
                    if len(c2) >= 2:
                        subj = c2.title()

            mode_snap = self.mode_manager.set_mode(
                "study",
                subject=subj,
                duration_minutes=dur_min,
                trigger_phrase=user_message,
                window_title=active_window,
                trigger_type="voice",
            )
            t_mins = int(mode_snap["study_timer"]["total_sec"] // 60)
            due_cnt = self.db.count_due_flashcards()
            due_note = f" You also have {due_cnt} flashcards ready for revision." if due_cnt > 0 else ""
            reply = f"Study Mode active for {subj}, {USER_NAME}. I've started your integrated {t_mins}-minute focus timer.{due_note}"
            action_data = {"type": "mode_change", "mode_state": mode_snap}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "focused"}

        # Coding / Builder Mode
        if re.search(r"\b(?:start|enter|switch\s+to|enable|activate)\s+(?:a\s+)?coding\s*(?:mode|session)\b", lowered):
            mode_snap = self.mode_manager.set_mode("coding", subject="Software & Debugging", trigger_phrase=user_message, window_title=active_window)
            reply = f"Coding Mode activated, {USER_NAME}. I'll monitor errors and stay ready to debug or fetch GitHub references."
            action_data = {"type": "mode_change", "mode_state": mode_snap}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # Break / Relax Mode
        if re.search(r"\b(?:start|enter|switch\s+to|take\s+a)\s+(?:a\s+)?break(?:\s+mode)?\b|\brelax\s+mode\b", lowered):
            dur_sec = parse_duration_seconds(lowered)
            dur_min = max(1, int(dur_sec // 60)) if dur_sec else 5
            mode_snap = self.mode_manager.set_mode("break", duration_minutes=dur_min, trigger_phrase=user_message, window_title=active_window)
            reply = f"Break Mode on for {dur_min} minutes, {USER_NAME}. Focus alerts are paused—recharge properly!"
            action_data = {"type": "mode_change", "mode_state": mode_snap}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "caring"}

        # Exit Study/Coding/Break back to Companion Mode
        if re.search(r"\b(?:exit|stop|end|leave|finish)\s+(?:the\s+|our\s+)?(?:study|coding|break)\s*(?:mode|session)\b|\b(?:companion\s+mode|normal\s+mode)\b", lowered):
            mode_snap = self.mode_manager.set_mode("companion", trigger_phrase=user_message, window_title=active_window)
            reply = f"Back in Companion Mode, {USER_NAME}. Progress logged!"
            action_data = {"type": "mode_change", "mode_state": mode_snap}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "calm"}

        # ----------------------------------------------------
        # INTEGRATED STUDY TIMER & OUTSIDE TIMER CONTROLS
        # ----------------------------------------------------
        is_outside_explicit = any(w in lowered for w in ["outside timer", "external timer", "separate timer", "standalone timer"])

        # Start Timer / Countdown by voice/text ("start the timer of 2 hours", "countdown of 120 minutes", "outside timer 5 mins")
        timer_start_m = re.search(
            r"\b(?:start|set|create|run|begin|put|launch)\s+(?:a\s+|an\s+|the\s+)?(?:outside\s+|external\s+|separate\s+|standalone\s+|study\s+|break\s+)?(?:timer|countdown)\b|\b(?:timer|countdown)\s+(?:for|of)\b",
            lowered
        )
        if timer_start_m and parse_duration_seconds(lowered):
            secs = parse_duration_seconds(lowered)
            mins_lbl = f"{secs // 60}m" if secs >= 60 else f"{secs}s"
            cur_mode = self.mode_manager.get_state()["mode"]
            force_out = is_outside_explicit or (cur_mode != "study")
            res = self.mode_manager.start_timer(seconds=secs, label=f"Timer ({mins_lbl})", force_outside=force_out)
            kind_lbl = "outside timer" if res["timer_kind"] == "outside" else "study timer"
            reply = f"Started your {mins_lbl} {kind_lbl}, {USER_NAME}."
            action_data = {"type": "timer_control", "timer_kind": res["timer_kind"], "mode_state": res["state"]}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # Pause / Resume / Stop / Reset / Add Minutes to Timer
        if re.search(r"\btimer\b", lowered):
            tgt = "outside" if is_outside_explicit else ("study" if "study timer" in lowered else "auto")
            if re.search(r"\b(?:pause|hold)\b", lowered):
                res = self.mode_manager.control_timer("pause", target=tgt)
                reply = res["message"]
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "timer_control", "mode_state": res.get("state")}, "emotion": "active"}
            if re.search(r"\b(?:resume|continue|unpause)\b", lowered):
                res = self.mode_manager.control_timer("resume", target=tgt)
                reply = res["message"]
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "timer_control", "mode_state": res.get("state")}, "emotion": "active"}
            if re.search(r"\b(?:stop|cancel|end|clear|off)\b", lowered):
                res = self.mode_manager.control_timer("stop", target=tgt)
                reply = res["message"]
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "timer_control", "mode_state": res.get("state")}, "emotion": "active"}
            if re.search(r"\b(?:reset|restart)\b", lowered):
                res = self.mode_manager.control_timer("reset", target=tgt)
                reply = res["message"]
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "timer_control", "mode_state": res.get("state")}, "emotion": "active"}
            if re.search(r"\b(?:add|extend)\b", lowered) and parse_duration_seconds(lowered):
                extra = parse_duration_seconds(lowered)
                res = self.mode_manager.control_timer("add", target=tgt, extra_seconds=extra)
                reply = res["message"]
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "timer_control", "mode_state": res.get("state")}, "emotion": "active"}
            if any(w in lowered for w in ["how much", "remaining", "time left", "status"]):
                ms = self.mode_manager.get_state()
                parts = []
                if ms["study_timer"]["active"]:
                    r = ms["study_timer"]["remaining_sec"]
                    parts.append(f"Study timer has {r // 60}m {r % 60}s left")
                if ms["outside_timer"]["active"]:
                    r = ms["outside_timer"]["remaining_sec"]
                    parts.append(f"Outside timer has {r // 60}m {r % 60}s left")
                reply = ". ".join(parts) if parts else f"No timer is running right now, {USER_NAME}."
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "timer_control", "mode_state": ms}, "emotion": "informative"}

        # ----------------------------------------------------
        # DEEP STUDY COMPANION (RESOURCES, QUIZ, CHEATSHEETS, PROGRESS)
        # ----------------------------------------------------

        # 1. Fetch Open-Source Study Resources / GitHub Repos / arXiv / Wikipedia
        res_m = re.search(
            r"\b(?:find|get|fetch|bring|show|recommend|give)\s+(?:me\s+)?(?:some\s+)?(?:study\s+resources|resources|github\s+repos?|study\s+material|notes|papers)\s+(?:for|on|about)\s+(.+)",
            lowered
        )
        if res_m:
            topic = re.sub(r"\b(?:from\s+github|from\s+internet|please|can\s+you)\b", "", res_m.group(1)).strip()
            include_arxiv = "paper" in lowered or "research" in lowered or "arxiv" in lowered
            pack = self.resources.gather_study_pack(topic, include_arxiv=include_arxiv)
            wiki_title = pack["wikipedia"]["title"] if pack.get("wikipedia") else topic
            repo_cnt = len(pack.get("github_repos", []))
            reply = f"I pulled curated study resources for {wiki_title}, including {repo_cnt} top GitHub repositories"
            if pack.get("cheatsheet"):
                reply += " and a quick-reference formula cheat sheet"
            reply += f"—check the Study Resource panel, {USER_NAME}!"
            action_data = {"type": "study_resources", "topic": topic, "details": pack}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "helpful"}

        # 2. Formula / Math / Physics Cheat Sheet
        cs_m = re.search(r"\b(?:formula\s+sheet|cheat\s*sheet|formulas)\s+(?:for|of|on)\s+(.+)", lowered)
        if cs_m:
            topic = cs_m.group(1).strip()
            cs = self.resources.get_cheatsheet(topic)
            if cs:
                formula_lines = "\n".join([f"- **{f['name']}**: $${f['latex']}$$" for f in cs["formulas"]])
                reply = f"Here is the **{cs['title']}** cheat sheet:\n\n{formula_lines}"
                action_data = {"type": "cheatsheet", "details": cs}
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": action_data, "emotion": "informative"}

        # 3. Active Recall Quiz & Flashcard Review
        quiz_m = re.search(r"\b(?:quiz\s+me|test\s+me|ask\s+(?:me\s+)?a\s+question|review\s+flashcards?|revise)\s*(?:on|about|for)?\s*(.*)", lowered)
        if quiz_m:
            q_topic = quiz_m.group(1).strip() or None
            if not q_topic and self.mode_manager.get_state()["mode"] == "study":
                q_topic = self.mode_manager.get_state()["subject"]
            card = self.study_engine.start_next_quiz_question(topic=q_topic, llm_fn=self._call_gemini_or_ollama)
            if card:
                reply = f"Quick active recall on **{card['topic']}**: {card['question']}"
                action_data = {"type": "study_quiz_prompt", "card": card}
            else:
                reply = f"You have no due flashcards yet! Tell me 'quiz me on [topic]' (like 'quiz me on calculus') and I'll build one immediately."
                action_data = {"type": "study_quiz_prompt", "card": None}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "encouraging"}

        # 4. Study Progress, Weak Topics & Learned Study Insights
        if any(w in lowered for w in ["study progress", "study report", "my study stats", "difficult topics", "what have you learned about my study", "study schedule"]):
            summary = self.study_engine.get_study_summary()
            insights = self.learner.get_learned_study_insights()
            weak_str = ", ".join(summary["difficult_topics"]) if summary["difficult_topics"] else "none flagged yet"
            hours_str = ", ".join(insights["peak_learned_hours"]) if insights["peak_learned_hours"] else "still learning your routine"
            reply = (
                f"You've logged {summary['recent_minutes']} study minutes across {summary['total_sessions']} recent sessions "
                f"with {summary['avg_focus_score']}% average focus. You have {summary['due_flashcards']} flashcards due, "
                f"challenging topics: {weak_str}. Adaptive study block target: {insights['preferred_study_min']} mins (peak hours: {hours_str})."
            )
            action_data = {"type": "study_analytics", "summary": summary, "insights": insights}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "informative"}

        # 5. Cornell Notes Generator & Viewer
        cornell_m = re.search(r"\b(?:make|create|take|generate|write)\s+(?:a\s+)?cornell\s+notes?\s+(?:on|for|about)\s+(.+)", lowered)
        if cornell_m:
            topic = cornell_m.group(1).strip()
            note = self.study_engine.generate_cornell_note(topic, llm_fn=self._call_gemini_or_ollama)
            reply = (
                f"Created **Cornell Notes** for **{note['topic']}**:\n\n"
                f"**Cues:**\n{note['cues']}\n\n"
                f"**Notes:**\n{note['notes']}\n\n"
                f"**Summary:** {note['summary']}"
            )
            action_data = {"type": "cornell_note", "note": note}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "helpful"}

        if re.search(r"\b(?:show|list|view|my)\s+cornell\s+notes?\b", lowered):
            notes = self.db.get_cornell_notes(limit=5)
            if not notes:
                reply = f"No Cornell notes saved yet, {USER_NAME}. Say 'make cornell notes on Thermodynamics' to build one!"
            else:
                lines = [f"- **{n['topic']}**: {n['summary']}" for n in notes]
                reply = "Here are your recent **Cornell Notes**:\n\n" + "\n".join(lines)
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": {"type": "cornell_list", "notes": notes}, "emotion": "informative"}

        # 6. Exam / Assignment Countdown Tracker
        exam_m = re.search(r"\b(?:add|set|schedule)\s+(?:an?\s+)?(?:exam|test|assignment|quiz)\s+(?:for\s+|on\s+)?(.+?)\s+in\s+(\d+(?:\.\d+)?)\s+days?\b", lowered)
        if exam_m:
            title = exam_m.group(1).strip().title()
            days = float(exam_m.group(2))
            dl = self.study_engine.add_exam_deadline(title=title, days_from_now=days)
            reply = f"Added **{dl['title']}** to your countdown tracker in {dl['days_left']} days, {USER_NAME}."
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": {"type": "exam_deadline", "deadline": dl}, "emotion": "active"}

        if any(w in lowered for w in ["my exams", "exam schedule", "upcoming exams", "study deadlines"]):
            dls = self.study_engine.get_upcoming_deadlines()
            if not dls:
                reply = f"No upcoming exams scheduled, {USER_NAME}. Tell me 'add exam Physics in 5 days' anytime!"
            else:
                items = [f"**{d['title']}** ({d['days_left']} days left)" for d in dls]
                reply = "Upcoming deadlines: " + ", ".join(items)
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": {"type": "exam_list", "deadlines": dls}, "emotion": "informative"}

        # 7. SymPy Exact Symbolic Math & Calculus Step Solver
        sym_res = self.math_solver.try_solve(user_message)
        if sym_res and sym_res.get("success"):
            reply = sym_res["reply"]
            action_data = {"type": "sympy_math", "kind": sym_res["kind"], "latex": sym_res["latex"]}
            self._record_interaction(user_message, reply)
            return {
                "reply": reply,
                "spoken": sym_res.get("spoken"),
                "action": action_data,
                "emotion": "analytical",
            }

        # ----------------------------------------------------
        # GOOGLE CALENDAR SMART ASSISTANT INTENTS (Phase 8.0)
        # ----------------------------------------------------
        cal_service = getattr(self, "calendar_service", None)
        if cal_service is not None:
            try:
                cal_res = cal_service.handle_natural_language(user_message)
                if cal_res:
                    self._record_interaction(user_message, cal_res["reply"])
                    return cal_res
            except Exception:
                logger.warning("Calendar NL intent handling failed", exc_info=True)

        # ----------------------------------------------------
        # TASK SCHEDULER & EVENT-DRIVEN AUTOMATION INTENTS
        # ----------------------------------------------------

        # A. Cancel Scheduled Tasks
        cancel_sched = re.search(r"\b(?:cancel|abort|stop)\s+(?:the\s+)?(?:scheduled\s+)?(shutdown|turn\s+off|poweroff|sleep|lock|task|tasks|all|everything)\b", lowered)
        if cancel_sched:
            target_kw = cancel_sched.group(1).strip()
            cancelled = self.scheduler.cancel_task(target_kw)
            if cancelled:
                reply = f"I've cancelled your scheduled task, {USER_NAME}."
            else:
                reply = f"There are no active scheduled tasks matching '{target_kw}' to cancel, {USER_NAME}."
            action_data = {"type": "scheduler", "action": "cancel", "target": target_kw, "success": cancelled}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # B. List Scheduled Tasks
        if re.search(r"\b(?:what\s+tasks?\s+are\s+scheduled|list\s+(?:all\s+)?scheduled\s+tasks?|any\s+scheduled\s+tasks?|show\s+scheduled\s+tasks?)\b", lowered):
            pending = self.scheduler.get_pending_tasks()
            if not pending:
                reply = f"You don't have any scheduled tasks pending right now, {USER_NAME}."
            else:
                task_items = [f"{t['name']} ({'in ' + t['remaining_formatted'] if not t['condition'] else 'after media'})" for t in pending]
                reply = f"You have {len(pending)} scheduled task{'s' if len(pending) > 1 else ''}: {', '.join(task_items)}."
            action_data = {"type": "scheduler", "action": "list", "tasks": pending}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "informative"}

        # C. Compound: Play Media AND Schedule Post-Playback Action (local desktop automation only)
        # e.g. "play faded and turn off the computer after the song is played"
        compound_play = re.search(
            r"^(play\s+.+?)\s+and\s+(turn\s+off\s+.*|shut\s+down\s+.*|sleep\s+.*|lock\s+.*|close\s+.*)",
            lowered
        )
        post_media_only = re.search(
            r"\b(turn\s+off\s+.*|shut\s+down\s+.*|sleep\s+.*|lock\s+.*|close\s+.*)\s+(?:after|when)\s+(?:the|this)?\s*(?:song|video|track|music)",
            lowered
        )

        if compound_play or post_media_only:
            if not ENABLE_DESKTOP_CONTROL:
                reply = f"Media playback and desktop power scheduling are only available in local desktop mode, {USER_NAME}."
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "desktop_disabled"}, "emotion": "informative"}
            play_res = None
            song_name = "the song"
            action_str = compound_play.group(2) if compound_play else post_media_only.group(1)

            if compound_play:
                play_str = compound_play.group(1)
                q_match = re.search(r"^play\s+(?:the\s+video\s+of|the\s+song\s+of|video\s+of|song\s+of)?\s*(.+?)(?:\s+on\s+(?:youtube|spotify))?$", play_str)
                query = q_match.group(1).strip() if q_match else play_str.replace("play", "").strip()
                query = re.sub(r"\b(?:please|can you|for me|now)\b", "", query).strip()
                song_name = query

                if "spotify" in play_str:
                    play_res = self.executor.play_spotify(query)
                else:
                    play_res = self.executor.play_youtube(query)

            # Determine post-media action
            action_type = "shutdown"
            target_entity = None
            act_name = "Turn off computer"

            if any(w in action_str for w in ["sleep", "suspend"]):
                action_type = "sleep"
                act_name = "Sleep computer"
            elif any(w in action_str for w in ["lock"]):
                action_type = "lock"
                act_name = "Lock screen"
            elif any(w in action_str for w in ["close"]):
                action_type = "close_app"
                m_app = re.search(r"close\s+(?:the\s+)?([a-zA-Z0-9]+)", action_str)
                target_entity = m_app.group(1) if m_app else "chrome"
                act_name = f"Close {target_entity}"

            duration_sec = play_res.get("duration_sec", 210) if play_res else 210
            sched_task = self.scheduler.schedule_after_media(
                name=act_name,
                action_type=action_type,
                target=target_entity,
                duration_sec=duration_sec
            )

            act_text = "turn off" if ("turn off" in act_name.lower() or "shutdown" in act_name.lower()) else act_name.lower()
            if compound_play:
                reply = f"Playing {song_name} for you, and I've scheduled your computer to {act_text} right after the song finishes, {USER_NAME}."
            else:
                reply = f"I've scheduled your computer to {act_text} right after the song finishes, {USER_NAME}."

            action_data = {
                "type": "scheduler",
                "action": "post_media_schedule",
                "media_details": play_res,
                "scheduled_task": sched_task.id
            }
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # D. Time-Delayed Scheduled Tasks (Any Task with Delay — excluding countdown/study timers)
        # e.g. "turn off the computer after 5 minutes", "close chrome in 10 mins", "remind me to call mom in 15 mins"
        delay_seconds = parse_duration_seconds(lowered)
        has_sched_cue = bool(re.search(r"\b(?:after|in|schedule|remind|later)\b", lowered))
        is_timer_phrase = bool(re.search(r"\b(?:timer|countdown|study\s+session|study\s+mode)\b", lowered))
        is_delayed_request = (delay_seconds is not None) and has_sched_cue and not is_timer_phrase

        if is_delayed_request and delay_seconds is not None:
            time_str = f"{delay_seconds // 60} minutes" if delay_seconds >= 60 else f"{delay_seconds} seconds"

            # 1. Power Actions (local host only)
            if any(w in lowered for w in ["turn off", "shut down", "power off", "shutdown", "poweroff"]):
                if not ENABLE_DESKTOP_CONTROL:
                    reply = f"Desktop power automation is only available in local desktop mode, {USER_NAME}."
                    self._record_interaction(user_message, reply)
                    return {"reply": reply, "action": {"type": "desktop_disabled"}, "emotion": "informative"}
                sched_task = self.scheduler.schedule_delay(
                    name="Turn off computer",
                    delay_seconds=delay_seconds,
                    action_type="shutdown"
                )
                reply = f"I've scheduled your computer to turn off in {time_str}, {USER_NAME}."
                action_data = {"type": "scheduler", "action": "delay", "task": sched_task.id}
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": action_data, "emotion": "active"}

            if any(w in lowered for w in ["sleep", "suspend"]):
                if not ENABLE_DESKTOP_CONTROL:
                    reply = f"Desktop sleep scheduling is only available in local desktop mode, {USER_NAME}."
                    self._record_interaction(user_message, reply)
                    return {"reply": reply, "action": {"type": "desktop_disabled"}, "emotion": "informative"}
                sched_task = self.scheduler.schedule_delay(
                    name="Sleep computer",
                    delay_seconds=delay_seconds,
                    action_type="sleep"
                )
                reply = f"I've scheduled your computer to sleep in {time_str}, {USER_NAME}."
                action_data = {"type": "scheduler", "action": "delay", "task": sched_task.id}
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": action_data, "emotion": "active"}

            if any(w in lowered for w in ["lock screen", "lock the screen", "lock session"]):
                if not ENABLE_DESKTOP_CONTROL:
                    reply = f"Screen lock scheduling is only available in local desktop mode, {USER_NAME}."
                    self._record_interaction(user_message, reply)
                    return {"reply": reply, "action": {"type": "desktop_disabled"}, "emotion": "informative"}
                sched_task = self.scheduler.schedule_delay(
                    name="Lock screen",
                    delay_seconds=delay_seconds,
                    action_type="lock"
                )
                reply = f"I've scheduled the screen to lock in {time_str}, {USER_NAME}."
                action_data = {"type": "scheduler", "action": "delay", "task": sched_task.id}
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": action_data, "emotion": "active"}

            # 2. Close App Delayed (local host only)
            close_app_m = re.search(r"\bclose\s+(?:the\s+)?([a-zA-Z0-9\s]+?)\s+(?:in|after)\s+\d+", lowered)
            if close_app_m:
                if not ENABLE_DESKTOP_CONTROL:
                    reply = f"App control scheduling is only available in local desktop mode, {USER_NAME}."
                    self._record_interaction(user_message, reply)
                    return {"reply": reply, "action": {"type": "desktop_disabled"}, "emotion": "informative"}
                tgt = close_app_m.group(1).strip()
                sched_task = self.scheduler.schedule_delay(
                    name=f"Close {tgt}",
                    delay_seconds=delay_seconds,
                    action_type="close_app",
                    target=tgt
                )
                reply = f"I've scheduled {tgt} to close in {time_str}, {USER_NAME}."
                action_data = {"type": "scheduler", "action": "delay", "task": sched_task.id}
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": action_data, "emotion": "active"}

            # 3. Open App Delayed (local host only)
            open_app_m = re.search(r"\b(?:open|launch)\s+(?:the\s+)?([a-zA-Z0-9\s]+?)\s+(?:in|after)\s+\d+", lowered)
            if open_app_m:
                if not ENABLE_DESKTOP_CONTROL:
                    reply = f"App launching scheduling is only available in local desktop mode, {USER_NAME}."
                    self._record_interaction(user_message, reply)
                    return {"reply": reply, "action": {"type": "desktop_disabled"}, "emotion": "informative"}
                tgt = open_app_m.group(1).strip()
                sched_task = self.scheduler.schedule_delay(
                    name=f"Open {tgt}",
                    delay_seconds=delay_seconds,
                    action_type="open_app",
                    target=tgt
                )
                reply = f"I've scheduled {tgt} to open in {time_str}, {USER_NAME}."
                action_data = {"type": "scheduler", "action": "delay", "task": sched_task.id}
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": action_data, "emotion": "active"}

            # 4. Spoken Reminder Delayed
            rem_m = re.search(r"remind\s+(?:me\s+)?(?:to\s+)?(.+?)\s+(?:in|after)\s+\d+", lowered)
            if rem_m or "remind" in lowered:
                rem_text = rem_m.group(1).strip() if rem_m else "take a break"
                sched_task = self.scheduler.schedule_delay(
                    name=f"Reminder: {rem_text}",
                    delay_seconds=delay_seconds,
                    action_type="reminder",
                    target=rem_text
                )
                reply = f"I'll remind you to {rem_text} in {time_str}, {USER_NAME}."
                action_data = {"type": "scheduler", "action": "delay", "task": sched_task.id}
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": action_data, "emotion": "active"}

            # 5. Arbitrary Ultron Command Delayed (local host automation mode only)
            clean_cmd = re.sub(r"\b(?:in|after)\s+\d+(?:\.\d+)?\s*(?:second|sec|minute|min|hour|hr)s?\b", "", lowered).strip()
            clean_cmd = re.sub(r"^(?:please|can you|schedule)?\s*", "", clean_cmd).strip()
            if ENABLE_DESKTOP_CONTROL and clean_cmd:
                sched_task = self.scheduler.schedule_delay(
                    name=f"Execute: {clean_cmd}",
                    delay_seconds=delay_seconds,
                    action_type="custom_command",
                    callback=lambda cmd=clean_cmd: self.generate_chat_response(cmd)
                )
                reply = f"I've scheduled that task to run in {time_str}, {USER_NAME}."
                action_data = {"type": "scheduler", "action": "delay", "task": sched_task.id}
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": action_data, "emotion": "active"}

        # Desktop automation, local apps, media, and webcam capture require ENABLE_DESKTOP_CONTROL
        if ENABLE_DESKTOP_CONTROL:
            desktop_res = self._try_desktop_intents(user_message, lowered)
            if desktop_res:
                return desktop_res

        # 3. ACTION: Web Search (safe in both local and cloud modes)
        search_match = re.search(r"\b(?:search(?:\s+the\s+web)?(?:\s+for)?|look\s+up|google)\s+(.+)", lowered)
        if search_match or lowered.startswith("what is the latest") or lowered.startswith("news on"):
            query = search_match.group(1).strip() if search_match else lowered
            query = re.sub(r"\b(?:please|can you|for me)\b", "", query).strip()
            res = self.executor.search_web(query, max_results=3)

            # Summarize results with Gemini
            results_text = "\n".join([f"- {r['title']}: {r['snippet']}" for r in res.get("results", [])])
            summary_prompt = f"{SYSTEM_PERSONA}\nUser asked to search for: '{query}'\nWeb Results:\n{results_text}\nSummarize this concisely for {USER_NAME} in 2 natural sentences:\nULTRON:"
            summary = self._call_gemini(summary_prompt) or f"I searched the web for {query}. Top results are displayed on your dashboard."

            action_data = {"type": "web_search", "query": query, "details": res}
            self._record_interaction(user_message, summary)
            return {"reply": summary, "action": action_data, "emotion": "informative"}

        # 4. ACTION: System Telemetry / Hardware Health (local host only)
        if ENABLE_DESKTOP_CONTROL and any(w in lowered for w in ["battery", "ram", "cpu", "system health", "hardware status", "how is my laptop"]):
            health = self.executor.get_system_health()
            if health.get("success"):
                batt = health["battery"]["percent"]
                plugged = "charging" if health["battery"]["plugged"] else "on battery"
                reply = f"System is in good shape, {USER_NAME}. CPU is at {health['cpu_percent']}%, RAM at {health['ram_percent']}%, and battery is at {batt}% ({plugged})."
                action_data = {"type": "system_health", "details": health}
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": action_data, "emotion": "informative"}

        # 5. ACTION: Dynamic Tool Synthesis (local host only)
        if ENABLE_DESKTOP_CONTROL and any(w in lowered for w in ["build a tool", "create a tool", "make a script", "build a script", "generate a widget"]):
            tool_res = self._handle_tool_intent(user_message)
            if tool_res.get("success"):
                response_text = f"I've built the tool `{tool_res['tool_name']}` for you in `tools/custom/`! Check your dashboard."
                action_data = {"type": "tool_created", "tool": tool_res}
                self._record_interaction(user_message, response_text)
                return {"reply": response_text, "action": action_data, "emotion": "proud"}

        # 5B. ACTION: Live Camera Snapshot Analysis (local webcam only)
        if re.search(r"\b(?:analyze\s+(?:the\s+)?camera|look\s+at\s+(?:the\s+)?camera|what(?:'s|\s+is)\s+on\s+(?:the\s+)?camera|scan\s+from\s+camera|solve\s+(?:what's\s+)?on\s+camera)\b", lowered):
            if not ENABLE_DESKTOP_CONTROL:
                reply = f"Live host webcam capture is only available in local desktop mode, {USER_NAME}. Upload an image directly to inspect it in cloud mode."
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "camera_off"}, "emotion": "informative"}
            if not self.vision_detector or not self.vision_detector.get_state().get("camera_active"):
                reply = f"Live camera is currently turned off for your privacy, {USER_NAME}. Click Live Camera to turn it on, or upload an image directly using the upload button!"
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": {"type": "camera_off"}, "emotion": "informative"}
            raw_jpg = self.vision_detector.get_raw_jpeg() or self.vision_detector.get_jpeg()
            if not raw_jpg:
                reply = f"Camera is warming up—give it a second or try clicking Analyze Frame, {USER_NAME}."
                return {"reply": reply, "action": None, "emotion": "calm"}
            return self.analyze_image(raw_jpg, mime_type="image/jpeg", user_prompt=user_message)

        return None

    def _try_desktop_intents(self, user_message: str, lowered: str) -> Optional[Dict[str, Any]]:
        """Executes local desktop media, window, and application automation when ENABLE_DESKTOP_CONTROL is True."""
        # 1. ACTION: YouTube Deep In-App Playback
        yt_play_match = re.search(
            r"(?:open\s+youtube\s+(?:and\s+)?play\s+(?:the\s+video\s+)?(?:of\s+)?(.+)|play\s+(?:the\s+video\s+)?(?:of\s+)?(.+?)\s+on\s+youtube|play\s+(.+?)\s+video(?:\s+on\s+youtube)?|youtube\s+play\s+(.+))",
            lowered
        )
        if yt_play_match:
            query = [g for g in yt_play_match.groups() if g][0].strip()
            query = re.sub(r"\b(?:please|can you|for me|now)\b", "", query).strip()
            res = self.executor.play_youtube(query)
            reply = f"Playing {query} on YouTube for you now, {USER_NAME}."
            action_data = {"type": "in_app_action", "action": "play_youtube", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 2. ACTION: Spotify Deep In-App Music Playback
        spotify_match = re.search(
            r"(?:open\s+spotify\s+(?:and\s+)?play\s+(?:the\s+song\s+)?(?:of\s+)?(.+)|play\s+(?:the\s+song\s+)?(?:of\s+)?(.+?)\s+on\s+spotify|spotify\s+play\s+(.+)|play\s+music\s+on\s+spotify|play\s+(?:some\s+)?music)",
            lowered
        )
        if spotify_match:
            groups = [g for g in spotify_match.groups() if g]
            query = groups[0].strip() if groups else "top hits"
            query = re.sub(r"\b(?:please|can you|for me|now)\b", "", query).strip()
            res = self.executor.play_spotify(query)
            reply = f"Playing {query} on Spotify for you now, {USER_NAME}."
            action_data = {"type": "in_app_action", "action": "play_spotify", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 3. ACTION: Media & Volume Controls (Pause, Resume, Next, Volume)
        if re.search(r"\b(?:pause|stop\s+(?:the\s+)?(?:music|video|song|playback))\b", lowered):
            res = self.executor.control_media("pause")
            reply = f"Paused playback for you, {USER_NAME}."
            action_data = {"type": "media_control", "action": "pause", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:resume|unpause|continue\s+(?:the\s+)?(?:music|video|song|playback))\b", lowered):
            res = self.executor.control_media("resume")
            reply = f"Resumed playback, {USER_NAME}."
            action_data = {"type": "media_control", "action": "resume", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:next\s+(?:song|video|track)?|skip\s+(?:this\s+)?(?:song|video|track)?)\b", lowered):
            res = self.executor.control_media("next")
            reply = f"Skipping to the next track, {USER_NAME}."
            action_data = {"type": "media_control", "action": "next", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:previous\s+(?:song|video|track)?|back\s+track)\b", lowered):
            res = self.executor.control_media("previous")
            reply = f"Going back to the previous track, {USER_NAME}."
            action_data = {"type": "media_control", "action": "previous", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if any(w in lowered for w in ["volume up", "turn up volume", "increase volume", "louder"]):
            res = self.executor.control_media("volume_up")
            reply = f"Turned volume up, {USER_NAME}."
            action_data = {"type": "media_control", "action": "volume_up", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if any(w in lowered for w in ["volume down", "turn down volume", "decrease volume", "quieter"]):
            res = self.executor.control_media("volume_down")
            reply = f"Turned volume down, {USER_NAME}."
            action_data = {"type": "media_control", "action": "volume_down", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:mute|unmute)\b", lowered):
            res = self.executor.control_media("mute")
            reply = f"Toggled audio mute, {USER_NAME}."
            action_data = {"type": "media_control", "action": "mute", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 4. ACTION: Window & Desktop Management (Switch, Maximize, Fullscreen)
        switch_match = re.search(r"\b(?:switch\s+to|focus|bring\s+up)\s+(?:the\s+)?([a-zA-Z0-9\s]+)\b", lowered)
        if switch_match:
            target_win = switch_match.group(1).strip()
            res = self.executor.window_action("switch", target_win)
            reply = res.get("message") if res.get("success") else f"Couldn't find window '{target_win}'."
            action_data = {"type": "window_action", "action": "switch", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:maximize|fullscreen|full\s+screen)\b", lowered):
            act = "fullscreen" if "full" in lowered else "maximize"
            res = self.executor.window_action(act)
            reply = res.get("message", "Adjusted window.")
            action_data = {"type": "window_action", "action": act, "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:new\s+tab)\b", lowered):
            res = self.executor.window_action("new_tab")
            reply = "Opened a new tab."
            action_data = {"type": "window_action", "action": "new_tab", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:close\s+tab)\b", lowered):
            res = self.executor.window_action("close_tab")
            reply = "Closed current tab."
            action_data = {"type": "window_action", "action": "close_tab", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 5. ACTION: App Control (Open / Launch / Start)
        open_match = re.search(r"\b(?:open|launch|start)\s+(?:the\s+)?([a-zA-Z0-9\s]+)", lowered)
        if open_match and not any(w in lowered for w in ["session", "sprint", "timer", "tool", "script"]):
            target_app = open_match.group(1).strip()
            target_app = re.sub(r"\b(?:app|application|please|now)\b", "", target_app).strip()
            res = self.executor.open_app(target_app)
            if res.get("success"):
                reply = f"Opening {target_app} for you now, {USER_NAME}."
            else:
                reply = f"I couldn't open {target_app}. {res.get('error', 'It is not installed.')}"
            action_data = {"type": "app_control", "action": "open", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 6. ACTION: App Control (Close / Kill / Exit)
        close_match = re.search(r"\b(?:close|quit|kill|exit)\s+(?:the\s+)?([a-zA-Z0-9\s]+)", lowered)
        if close_match:
            target_app = close_match.group(1).strip()
            target_app = re.sub(r"\b(?:app|application|please|now)\b", "", target_app).strip()
            res = self.executor.close_app(target_app)
            if res.get("success"):
                reply = f"Closed {target_app} for you, {USER_NAME}."
            else:
                reply = f"I couldn't close {target_app}. {res.get('error', 'It is not currently running.')}"
            action_data = {"type": "app_control", "action": "close", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        return None

    def _build_conversational_prompt(
        self,
        user_message: str,
        vision_state: Optional[Dict[str, Any]] = None,
        activity_state: Optional[Dict[str, Any]] = None,
        conversation_history: Optional[List[Dict[str, str]]] = None,
    ) -> str:
        """Builds full context prompt for conversational & study LLM turns."""
        recent_chats = self.db.get_recent_chat(limit=6) if conversation_history is None else []
        selected_history = conversation_history if conversation_history is not None else [
            {"role": c["role"], "content": c["message"]} for c in recent_chats
        ]
        learner_ctx = self.learner.get_learner_context_for_prompt()
        memory_ctx = ""
        learning_memory = getattr(self, "learning_memory", None)
        if learning_memory:
            try:
                memory_ctx = learning_memory.prompt_context(user_message)
            except Exception:
                logger.warning("Learning memory retrieval failed; continuing without it", exc_info=True)
        knowledge_ctx = ""
        knowledge_library = getattr(self, "knowledge_library", None)
        if knowledge_library:
            try:
                knowledge_ctx = knowledge_library.format_context_block(user_message, limit=3)
            except Exception:
                logger.warning("Knowledge library retrieval failed; continuing without it", exc_info=True)
        youtube_ctx = ""
        youtube_service = getattr(self, "youtube_service", None)
        if youtube_service:
            try:
                youtube_ctx = youtube_service.format_ai_context_block(user_message, limit=4)
            except Exception:
                logger.warning("YouTube context retrieval failed; continuing without it", exc_info=True)
        unified_ctx = ""
        unified_dashboard = getattr(self, "unified_dashboard", None)
        if unified_dashboard:
            try:
                unified_ctx = unified_dashboard.format_ai_context_block(max_chars=1000)
            except Exception:
                logger.warning("Unified dashboard context failed; continuing without it", exc_info=True)
        mode_state = self.mode_manager.get_state()

        sensory_info = [
            f"Active Mode: {mode_state['mode'].upper()} (Subject: '{mode_state['subject']}')"
        ]
        if mode_state["study_timer"]["active"]:
            rem_s = mode_state["study_timer"]["remaining_sec"]
            sensory_info.append(f"Study Timer: {rem_s // 60}m {rem_s % 60}s remaining (Paused: {mode_state['study_timer']['paused']})")
        if vision_state:
            sensory_info.append(f"Vision: Present={vision_state.get('present')}, Fatigue={vision_state.get('fatigue_level')}, PhoneDetected={vision_state.get('phone_detected')}, BookDetected={vision_state.get('reading_book')}")
        if activity_state:
            sensory_info.append(f"Current Window: '{activity_state.get('window_title')}' (Category: {activity_state.get('category')})")

        extra_guidance = ""
        if mode_state["mode"] == "study":
            extra_guidance = (
                "STUDY MODE GUIDANCE: The user is actively studying. Be an exceptional tutor & study companion. "
                "If solving any numerical, physics, chemistry, or math question, ALWAYS show clear numbered steps (Step 1, Step 2, ...) "
                "with LaTeX ($...$ inline or $$...$$ display blocks), wrap ONLY the final answer in [[SOL]]...[[/SOL]] after **Final Answer:**, "
                "and finish with [[TEACHER_VOICE: <2 warm conversational sentences walking through the concept and final answer like a real teacher>]].\n"
            )

        context_prompt = (
            f"{SYSTEM_PERSONA}\n\n"
            f"{extra_guidance}"
            f"=== CURRENT USER PROFILE ===\n{learner_ctx}\n\n"
            f"=== SHARED LEARNING MEMORY ===\n{memory_ctx or '- No saved learning memories.'}\n\n"
            f"=== SHARED KNOWLEDGE LIBRARY ===\n{knowledge_ctx or '- No matching library excerpts.'}\n\n"
            f"=== YOUTUBE LECTURES & UNIFIED NOTES ===\n{youtube_ctx or '- No saved YouTube lectures yet.'}\n\n"
            f"=== UNIFIED ACADEMIC & PLANNER CONTEXT ===\n{unified_ctx or '- No active academic goals or schedule.'}\n\n"
            f"=== REAL-TIME SENSORY & MODE STATUS ===\n{chr(10).join(sensory_info)}\n\n"
            f"=== RECENT CHAT HISTORY ===\n"
        )
        for item in selected_history[-12:]:
            role = str(item.get("role") or "user").upper()
            content = str(item.get("content") or "").strip()
            if role in ("USER", "ASSISTANT") and content:
                context_prompt += f"{role}: {content}\n"
        context_prompt += f"USER: {user_message}\nULTRON:"
        return context_prompt

    def _finalize_conversational_reply(
        self, raw_reply: Optional[str], user_message: str, active_window: str
    ) -> Dict[str, Any]:
        reply = raw_reply or f"I'm with you, {USER_NAME}. What should we focus on next?"
        action_data = None

        # Parse & genuinely execute any LLM action tag so Ultron never fakes mode/timer updates
        tag_m = re.search(r"\[\[ACTION:([^\]]+)\]\]", reply)
        if tag_m:
            raw_tag = tag_m.group(1).strip()
            reply = re.sub(r"\[\[ACTION:[^\]]+\]\]\s*", "", reply).strip()
            parts = raw_tag.split("|")
            cmd = parts[0].strip().upper()
            kv = {}
            for p in parts[1:]:
                if "=" in p:
                    k, v = p.split("=", 1)
                    kv[k.strip().lower()] = v.strip()

            if cmd == "START_STUDY":
                subj = kv.get("subject", "Core Learning")
                mins = int(kv["minutes"]) if kv.get("minutes", "").isdigit() else None
                ms = self.mode_manager.set_mode("study", subject=subj, duration_minutes=mins, trigger_phrase=user_message, window_title=active_window)
                action_data = {"type": "mode_change", "mode_state": ms}
            elif cmd == "START_TIMER":
                mins = int(kv.get("minutes", "10")) if str(kv.get("minutes", "10")).isdigit() else 10
                out_flag = kv.get("outside", "false").lower() == "true"
                res = self.mode_manager.start_timer(seconds=mins * 60, label=f"Timer ({mins}m)", force_outside=out_flag)
                action_data = {"type": "timer_control", "timer_kind": res["timer_kind"], "mode_state": res["state"]}
            elif cmd == "START_CODING":
                ms = self.mode_manager.set_mode("coding", subject="Software & Debugging", trigger_phrase=user_message, window_title=active_window)
                action_data = {"type": "mode_change", "mode_state": ms}
            elif cmd == "START_BREAK":
                mins = int(kv["minutes"]) if str(kv.get("minutes", "5")).isdigit() else 5
                ms = self.mode_manager.set_mode("break", duration_minutes=mins, trigger_phrase=user_message, window_title=active_window)
                action_data = {"type": "mode_change", "mode_state": ms}
            elif cmd == "EXIT_MODE":
                ms = self.mode_manager.set_mode("companion", trigger_phrase=user_message, window_title=active_window)
                action_data = {"type": "mode_change", "mode_state": ms}

        reply, spoken_teacher = self._extract_teacher_voice(reply)
        self._record_interaction(user_message, reply)
        return {"reply": reply, "spoken": spoken_teacher, "action": action_data, "emotion": "attentive"}

    def _extract_teacher_voice(self, reply: str) -> tuple:
        """Extracts optional [[TEACHER_VOICE: ...]] narration cleanly and provides a teacher-style fallback for solutions."""
        tv_match = re.search(r"\[\[TEACHER_VOICE:\s*([\s\S]*?)\]\]", reply)
        spoken = None
        if tv_match:
            spoken = tv_match.group(1).strip()
            reply = re.sub(r"\s*\[\[TEACHER_VOICE:\s*[\s\S]*?\]\]", "", reply).strip()
        elif "[[SOL]]" in reply or "**Final Answer:**" in reply or "Step 1" in reply:
            sol_m = re.search(r"\[\[SOL\]\]([\s\S]*?)\[\[/SOL\]\]", reply)
            if not sol_m:
                sol_m = re.search(r"\*\*Final Answer:\*\*\s*([^\n]+)", reply)
            step_m = re.search(r"Step 1[:\s-]*([^\n.]+)", reply)
            if sol_m:
                ans = re.sub(r"\$", "", sol_m.group(1)).strip()
                if step_m:
                    hint = step_m.group(1).strip()
                    spoken = f"Let's walk through this together. We start by {hint[0].lower() + hint[1:] if len(hint) > 1 else hint}, and putting everything together, our final answer is {ans}."
                else:
                    spoken = f"Alright, walking straight to the result — the final answer comes out to {ans}. Take a look at the steps on screen and tell me if anything feels tricky."
        return reply, spoken

    def _call_gemini_or_ollama(self, prompt: str) -> Optional[str]:
        return self._call_gemini(prompt) or self._call_ollama(prompt)

    def _record_interaction(self, user_msg: str, ultron_reply: str):
        if getattr(self._history_local, "suppress_legacy", False):
            return
        self.db.add_chat("user", user_msg)
        self.db.add_chat("ultron", ultron_reply)

    @contextmanager
    def suppress_legacy_history(self):
        """Avoid writing new threaded turns into the legacy unthreaded chat table."""
        previous = getattr(self._history_local, "suppress_legacy", False)
        self._history_local.suppress_legacy = True
        try:
            yield
        finally:
            self._history_local.suppress_legacy = previous

    def register_proactive_speech(self, topic: str, text: str, reason: str):
        """Records an autonomous proactive speech event for learning and feedback tracking."""
        self.last_proactive_speech = {
            "topic": topic,
            "text": text,
            "timestamp": time.time(),
            "status": "pending"
        }
        self.db.log_guardian_event(trigger_type=topic, reason=reason, ultron_action=text)

    def generate_proactive_speech(
        self,
        topic: str,
        reason: str,
        context: Dict[str, Any]
    ) -> str:
        """Generates dynamic, natural, non-robotic proactive speech based on context."""
        learner_ctx = self.learner.get_learner_context_for_prompt()

        prompt = f"""{SYSTEM_PERSONA}

SITUATION TRIGGER: {reason}
TOPIC: {topic}
REAL-TIME CONTEXT:
- Active Mode: {context.get('mode', 'companion')}
- Desk Presence: {'At desk' if context.get('present') else 'Stepped away'} (continuous for {context.get('presence_duration_sec', 0)}s)
- Active Window: '{context.get('active_window')}' (Category: {context.get('category')})
- Continuous Focus Time: {context.get('continuous_focus_min', 0)} minutes
- Fatigue State: {context.get('fatigue_level')}
- Screen Error: {context.get('has_error')} ({context.get('error_keyword')})
- Study Session: {context.get('is_studying')} (Subject: '{context.get('study_subject')}', duration: {context.get('study_duration_min')} min)
- Study Readiness Reason: {context.get('study_readiness_reason', '')}
- Due Flashcards: {context.get('due_flashcards', 0)}
- User Profile: {learner_ctx}

INSTRUCTION:
You are ULTRON. You are initiating a conversation with {USER_NAME} on your own initiative because you noticed something genuinely relevant.
Speak exactly 1 natural, warm, conversational sentence (12-22 words max) aloud to {USER_NAME}.
Never repeat scripted or generic robotic lines.
If TOPIC is 'adaptive_study_offer': mention what you noticed and ask naturally if he wants you to switch into Study Mode with his timer.
If TOPIC is 'hydration_care': remind him naturally to sip water and stretch briefly.
If TOPIC is 'break_over': warmly invite him back from break when ready.
If there's an error on his screen: offer helpful assistance naturally.
If he's been studying continuously for long: suggest a quick breather.
ULTRON:"""

        speech = self._call_gemini_or_ollama(prompt)

        # Dynamic offline fallbacks if models cannot be reached
        if not speech:
            if topic == "adaptive_study_offer":
                mins = self.learner.get_preferred_study_minutes()
                speech = f"Looks like you're getting into study material, {USER_NAME}—want me to switch to Study Mode with a {mins}-minute timer?"
            elif topic == "hydration_care":
                speech = f"You've been locked in at the desk for a while, {USER_NAME}. Grab a quick sip of water!"
            elif topic == "break_over":
                speech = f"Hope that break recharged you, {USER_NAME}. Ready to jump back in?"
            elif topic == "coding_trouble":
                err = context.get("error_keyword") or "error"
                speech = f"I noticed that {err} in your active window, {USER_NAME}. Want me to help troubleshoot it?"
            elif topic == "long_study_break":
                mins = int(context.get("continuous_focus_min", 45))
                speech = f"You've been focused for over {mins} minutes, {USER_NAME}. A quick water break might be a good idea."
            elif topic == "welcome_back":
                app = context.get("active_window", "your work")
                speech = f"Welcome back, {USER_NAME}. Ready to dive back into {app}?"
            elif topic == "desk_departure":
                speech = f"Taking a quick break, {USER_NAME}? I'll keep everything running right here."
            elif topic == "phone_distraction":
                speech = f"Hey {USER_NAME}, looks like your focus drifted to the phone. Ready to get back to it?"
            elif topic == "fatigue_care":
                speech = f"{USER_NAME}, you look exhausted. Stand up, drink some water, or should we call it a night?"
            elif topic == "task_upcoming":
                task_name = context.get("upcoming_task", {}).get("name", "task")
                speech = f"Hey {USER_NAME}, just a reminder that your scheduled {task_name.lower()} is coming up shortly."
            else:
                speech = f"Hey {USER_NAME}, how is your progress coming along?"

        return speech

    def generate_proactive_intervention(
        self,
        reason: str,
        vision_state: Dict[str, Any],
        activity_state: Dict[str, Any]
    ) -> str:
        """Backward-compatible wrapper for guardian intervention."""
        ctx = {
            "present": vision_state.get("present"),
            "presence_duration_sec": 30.0,
            "active_window": activity_state.get("window_title", ""),
            "category": activity_state.get("category", "neutral"),
            "continuous_focus_min": 30.0,
            "fatigue_level": vision_state.get("fatigue_level", "normal"),
            "has_error": False,
            "error_keyword": "",
            "is_studying": False,
            "study_subject": "Focus",
            "study_duration_min": 0.0,
        }
        topic = "phone_distraction" if "phone" in reason else "fatigue_care" if "fatigue" in reason else "general"
        return self.generate_proactive_speech(topic=topic, reason=reason, context=ctx)

    def _call_gemini(self, prompt: str) -> Optional[str]:
        if not self.client:
            return None
        try:
            resp = self.client.models.generate_content(
                model=self.model,
                contents=prompt,
            )
            if resp and resp.text:
                return resp.text.strip()
        except Exception as e:
            print(f"[Brain] Gemini API call error: {e}")
        return None

    def _call_ollama(self, prompt: str) -> Optional[str]:
        if not ENABLE_OLLAMA:
            return None
        try:
            resp = httpx.post(
                f"{OLLAMA_BASE_URL}/api/generate",
                json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False},
                timeout=10.0
            )
            if resp.status_code == 200:
                return resp.json().get("response", "").strip()
        except Exception as e:
            print(f"[Brain] Local Ollama fallback error: {e}")
        return None

    def _stream_gemini_or_ollama(self, prompt: str):
        """Yields incremental text chunks from Gemini streaming API with local Ollama stream fallback."""
        yielded = False
        if self.client:
            try:
                for chunk in self.client.models.generate_content_stream(
                    model=self.model,
                    contents=prompt,
                ):
                    txt = getattr(chunk, "text", None)
                    if txt:
                        yielded = True
                        yield txt
                if yielded:
                    return
            except Exception as e:
                print(f"[Brain] Gemini stream error (falling back to Ollama): {e}")

        if not yielded and ENABLE_OLLAMA:
            try:
                with httpx.stream(
                    "POST",
                    f"{OLLAMA_BASE_URL}/api/generate",
                    json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": True},
                    timeout=15.0,
                ) as resp:
                    if resp.status_code == 200:
                        for line in resp.iter_lines():
                            if not line:
                                continue
                            try:
                                import json as _json
                                obj = _json.loads(line)
                                piece = obj.get("response", "")
                                if piece:
                                    yield piece
                            except Exception:
                                pass
            except Exception as e:
                print(f"[Brain] Local Ollama stream fallback error: {e}")

    def _handle_tool_intent(self, user_message: str) -> Dict[str, Any]:
        """Extracts tool requirement from chat and calls ToolBuilder."""
        return self.tool_builder.build_tool(
            tool_name="study_helper",
            requirement=user_message,
            language="python"
        )

    def analyze_image(
        self,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
        user_prompt: str = "",
    ) -> Dict[str, Any]:
        """Multimodal image analysis for study problems, diagrams, code screenshots, or live camera frames."""
        mode_state = self.mode_manager.get_state()
        clean_prompt = (user_prompt or "").strip()

        analysis_instruction = (
            f"{SYSTEM_PERSONA}\n\n"
            f"Active Mode: {mode_state['mode'].upper()} (Subject: '{mode_state['subject']}').\n"
            f"The user provided an image for analysis. User request: '{clean_prompt or 'Analyze this image thoroughly for study or understanding.'}'.\n"
            "Instructions:\n"
            "- Carefully examine all text, diagrams, formulas, graphs, code, or objects visible in the image.\n"
            "- If the image shows a math, physics, or science numerical/question, solve it STEP-BY-STEP (Step 1, Step 2, ...) "
            "using clear LaTeX ($...$ inline and $$...$$ display blocks with \\frac{a}{b} fractions), conclude ONLY the final answer inside **Final Answer:**\\n[[SOL]]$$...$$[[/SOL]], "
            "and append [[TEACHER_VOICE: <2 warm conversational sentences teaching the intuition and final answer aloud>]].\n"
            "- If the image contains study notes, textbook pages, or slides, summarize the core concepts clearly.\n"
            "- If the image contains a software error or code, diagnose the issue and show the fix.\n"
            "- Be truthful: never guess details you cannot clearly see.\n"
        )

        reply = None
        engine_used = "gemini-vision"

        if self.client:
            try:
                img_part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)
                resp = self.client.models.generate_content(
                    model=self.model,
                    contents=[img_part, analysis_instruction],
                )
                if resp and resp.text:
                    reply = resp.text.strip()
            except Exception as e:
                print(f"[Brain] Gemini Vision error: {e}")

        # Local OpenCV + YOLOv8n fallback if Gemini Vision fails or is offline
        local_info = {}
        if not reply:
            engine_used = "local-opencv-yolo"
            if self.vision_detector:
                local_info = self.vision_detector.analyze_image_local(image_bytes)
            if local_info.get("success"):
                objs = ", ".join(local_info.get("objects", [])) or "no specific YOLO classes"
                reply = (
                    f"Cloud vision is currently unreachable, so I ran a local OpenCV check: "
                    f"{local_info['width']}x{local_info['height']} image analyzed (detected: {objs})."
                )
            else:
                reply = f"I couldn't reach cloud vision to read the details in that image, {USER_NAME}. Check network access and try again."

        reply, spoken_teacher = self._extract_teacher_voice(reply)
        action_data = {
            "type": "image_analysis",
            "engine": engine_used,
            "prompt": clean_prompt or "Image Analysis",
            "local_details": local_info,
        }
        self._record_interaction(clean_prompt or "[Uploaded Image]", reply)
        return {"reply": reply, "spoken": spoken_teacher, "action": action_data, "emotion": "analytical"}
