"""ULTRON Intelligent Study Engine.

Integrates authentic open-source student study tools:
1. FSRS v6 (Free Spaced Repetition Scheduler — open-spaced-repetition/fsrs)
2. Cornell Note-Taking System (Cues • Structured Notes • Summary)
3. Exam / Assignment Countdown Tracker
4. Active Recall Flashcard Generation & Grading
5. Topic Mastery & Study Analytics
"""

import json
import re
import time
from typing import Dict, Any, List, Optional, Callable
import fsrs
from memory.db import MemoryDB
from study.resources import StudyResourceFetcher


def calculate_sm2(quality: int, repetitions: int, previous_interval: int, previous_ease_factor: float) -> Dict[str, Any]:
    """Backward-compatible SM-2 fallback calculation."""
    q = max(0, min(5, int(quality)))
    if q >= 3:
        if repetitions == 0:
            interval = 1
        elif repetitions == 1:
            interval = 6
        else:
            interval = max(1, round(previous_interval * previous_ease_factor))
        repetitions += 1
    else:
        repetitions = 0
        interval = 1

    ease_factor = previous_ease_factor + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    ease_factor = max(1.3, round(ease_factor, 2))
    return {"interval_days": interval, "repetitions": repetitions, "ease_factor": ease_factor}


class StudyEngine:
    def __init__(self, db: MemoryDB, resource_fetcher: Optional[StudyResourceFetcher] = None):
        self.db = db
        self.resources = resource_fetcher or StudyResourceFetcher()
        self.fsrs_scheduler = fsrs.Scheduler()
        self.pending_quiz: Optional[Dict[str, Any]] = None

    def create_flashcard(self, topic: str, question: str, answer: str) -> int:
        card_id = self.db.add_flashcard(topic, question, answer)
        # Initialize FSRS card state
        f_card = fsrs.Card()
        self.db.update_flashcard_fsrs(card_id, f_card.due.timestamp(), f_card.to_json(), 0)
        self.db.upsert_study_topic(topic=topic, subject=topic)
        return card_id

    def generate_flashcards_for_topic(
        self,
        topic: str,
        llm_fn: Optional[Callable[[str], Optional[str]]] = None,
        count: int = 3
    ) -> List[Dict[str, Any]]:
        """Generates concise active-recall flashcards using Wikipedia context + AI model."""
        wiki = self.resources.fetch_wikipedia_summary(topic)
        wiki_ctx = wiki.get("extract", "") if wiki.get("success") else ""

        cards: List[Dict[str, Any]] = []
        if llm_fn:
            prompt = (
                f"Create {count} concise active-recall study flashcards on the topic '{topic}'.\n"
                f"{('Reference summary: ' + wiki_ctx[:700]) if wiki_ctx else ''}\n"
                "Return ONLY valid JSON array of objects with keys 'question' and 'answer'. "
                "Keep questions sharp and answers under 25 words. Use $...$ for any math formulas."
            )
            raw = llm_fn(prompt)
            if raw:
                match = re.search(r"\[[\s\S]*\]", raw)
                if match:
                    try:
                        parsed = json.loads(match.group(0))
                        for item in parsed[:count]:
                            q = str(item.get("question", "")).strip()
                            a = str(item.get("answer", "")).strip()
                            if q and a:
                                cid = self.create_flashcard(topic, q, a)
                                cards.append({"id": cid, "topic": topic, "question": q, "answer": a})
                    except Exception:
                        pass

        if not cards:
            if wiki_ctx:
                q1 = f"What is the core definition or principle of {topic}?"
                a1 = wiki_ctx.split(".")[0].strip() + "."
            else:
                q1 = f"Explain the fundamental idea and one real-world application of {topic}."
                a1 = f"Review your primary notes on {topic} and verify key definitions and examples."
            cid = self.create_flashcard(topic, q1, a1)
            cards.append({"id": cid, "topic": topic, "question": q1, "answer": a1})

        return cards

    def start_next_quiz_question(
        self,
        topic: Optional[str] = None,
        llm_fn: Optional[Callable[[str], Optional[str]]] = None
    ) -> Optional[Dict[str, Any]]:
        due = self.db.get_due_flashcards(topic=topic, limit=1)
        if not due and topic:
            self.generate_flashcards_for_topic(topic, llm_fn=llm_fn, count=2)
            due = self.db.get_due_flashcards(topic=topic, limit=1)

        if not due:
            return None

        card = due[0]
        self.pending_quiz = {
            "card_id": card["id"],
            "topic": card["topic"],
            "question": card["question"],
            "expected_answer": card["answer"],
            "fsrs_json": card.get("fsrs_json", ""),
        }
        return self.pending_quiz

    def has_pending_quiz(self) -> bool:
        return self.pending_quiz is not None

    def cancel_pending_quiz(self):
        self.pending_quiz = None

    def evaluate_quiz_answer(
        self,
        user_answer: str,
        llm_fn: Optional[Callable[[str], Optional[str]]] = None
    ) -> Dict[str, Any]:
        """Grades response and schedules next review using FSRS v6 memory stability."""
        if not self.pending_quiz:
            return {"evaluated": False}

        quiz = self.pending_quiz
        self.pending_quiz = None

        quality = 3
        feedback = ""
        if llm_fn:
            grade_prompt = (
                f"Evaluate the student's answer to this study flashcard:\n"
                f"Topic: {quiz['topic']}\n"
                f"Question: {quiz['question']}\n"
                f"Expected Answer: {quiz['expected_answer']}\n"
                f"Student's Answer: {user_answer}\n\n"
                "Return JSON only: {\"quality\": <integer 1=Again, 2=Hard, 3=Good, 4=Easy>, \"feedback\": \"<1-2 warm encouraging sentences>\"}"
            )
            raw = llm_fn(grade_prompt)
            if raw:
                m = re.search(r"\{[\s\S]*\}", raw)
                if m:
                    try:
                        parsed = json.loads(m.group(0))
                        quality = max(1, min(4, int(parsed.get("quality", 3))))
                        feedback = str(parsed.get("feedback", "")).strip()
                    except Exception:
                        pass

        if not feedback:
            exp_words = set(re.findall(r"[a-z]{4,}", quiz["expected_answer"].lower()))
            ans_words = set(re.findall(r"[a-z]{4,}", user_answer.lower()))
            overlap = len(exp_words.intersection(ans_words))
            if overlap >= max(1, len(exp_words) // 4):
                quality = 3
                feedback = f"Nice work! Key point: {quiz['expected_answer']}"
            else:
                quality = 1
                feedback = f"Good try! Keep this in mind: {quiz['expected_answer']}"

        is_correct = quality >= 3
        rating_map = {
            1: fsrs.Rating.Again,
            2: fsrs.Rating.Hard,
            3: fsrs.Rating.Good,
            4: fsrs.Rating.Easy,
        }
        try:
            f_card = fsrs.Card.from_json(quiz["fsrs_json"]) if quiz.get("fsrs_json") else fsrs.Card()
        except Exception:
            f_card = fsrs.Card()

        updated_card, _ = self.fsrs_scheduler.review_card(f_card, rating_map.get(quality, fsrs.Rating.Good))
        next_ts = updated_card.due.timestamp()
        delta_hours = max(0.1, (next_ts - time.time()) / 3600.0)
        next_days = round(delta_hours / 24.0, 1) if delta_hours >= 24 else 0
        next_label = f"{int(round(next_days))} day(s)" if next_days >= 1 else f"{max(1, int(round(delta_hours * 60)))} min(s)"

        self.db.update_flashcard_fsrs(quiz["card_id"], next_ts, updated_card.to_json(), quality)
        self.db.upsert_study_topic(topic=quiz["topic"], correct=is_correct)

        return {
            "evaluated": True,
            "topic": quiz["topic"],
            "correct": is_correct,
            "quality": quality,
            "next_review_days": next_days,
            "next_review_label": next_label,
            "feedback": feedback,
        }

    # ==========================================================
    # CORNELL NOTES & EXAM DEADLINES
    # ==========================================================
    def generate_cornell_note(
        self,
        topic: str,
        raw_content: str = "",
        llm_fn: Optional[Callable[[str], Optional[str]]] = None
    ) -> Dict[str, Any]:
        """Generates and saves structured Cornell Notes (Cues, Detailed Notes, Summary)."""
        wiki = self.resources.fetch_wikipedia_summary(topic)
        ref = raw_content.strip() or (wiki.get("extract", "") if wiki.get("success") else "")

        cues = f"• Key principle of {topic}?\n• Core formula / rule?\n• Common pitfall?"
        notes = ref[:500] if ref else f"Core study notes on {topic}."
        summary = f"{topic}: Focus on fundamental definitions, formulas, and 2 solved examples."

        if llm_fn:
            prompt = (
                f"Create concise Cornell Notes for a student on '{topic}'.\n"
                f"{('Context: ' + ref[:800]) if ref else ''}\n"
                "Return JSON only with keys 'cues' (3 bullet questions), 'notes' (3-4 crisp bullets with $...$ formulas if relevant), 'summary' (1-2 sentence takeaway)."
            )
            raw = llm_fn(prompt)
            if raw:
                m = re.search(r"\{[\s\S]*\}", raw)
                if m:
                    try:
                        parsed = json.loads(m.group(0))
                        cues = str(parsed.get("cues", cues))
                        notes = str(parsed.get("notes", notes))
                        summary = str(parsed.get("summary", summary))
                    except Exception:
                        pass

        note_id = self.db.add_cornell_note(topic, cues, notes, summary)
        return {"id": note_id, "topic": topic, "cues": cues, "notes": notes, "summary": summary}

    def add_exam_deadline(self, title: str, days_from_now: float, subject: str = "") -> Dict[str, Any]:
        due_ts = time.time() + (days_from_now * 86400.0)
        did = self.db.add_study_deadline(title, subject or title, due_ts)
        return {"id": did, "title": title, "days_left": round(days_from_now, 1), "due_timestamp": due_ts}

    def get_upcoming_deadlines(self) -> List[Dict[str, Any]]:
        now = time.time()
        rows = self.db.get_study_deadlines()
        out = []
        for r in rows:
            days = max(0.0, round((r["due_timestamp"] - now) / 86400.0, 1))
            out.append({"id": r["id"], "title": r["title"], "subject": r["subject"], "days_left": days})
        return out

    def get_study_summary(self) -> Dict[str, Any]:
        sessions = self.db.get_recent_study_sessions(limit=25)
        topics = self.db.get_study_topics()
        due_count = self.db.count_due_flashcards()
        deadlines = self.get_upcoming_deadlines()
        cornell = self.db.get_cornell_notes(limit=5)

        total_min = round(sum(s.get("actual_minutes", 0) for s in sessions), 1)
        avg_focus = round(
            sum(s.get("focus_score", 85) for s in sessions) / len(sessions), 1
        ) if sessions else 100.0

        weak_topics = [
            t["topic"] for t in topics
            if t.get("difficulty_score", 0.5) >= 0.6 or (t.get("quiz_attempts", 0) >= 2 and (t["quiz_correct"] / t["quiz_attempts"]) < 0.6)
        ]

        return {
            "total_sessions": len(sessions),
            "recent_minutes": total_min,
            "avg_focus_score": avg_focus,
            "due_flashcards": due_count,
            "tracked_topics": topics[:8],
            "difficult_topics": weak_topics[:5],
            "upcoming_deadlines": deadlines[:4],
            "cornell_notes_count": len(cornell),
        }
