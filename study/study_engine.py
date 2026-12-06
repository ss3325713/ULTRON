"""ULTRON Intelligent Study Engine.

Implements:
- Open-Source SuperMemo-2 (SM-2) Spaced Repetition Algorithm
- Active Recall Flashcard Generation & Voice/Chat Quiz Loop
- Chapter/Topic Mastery & Difficulty Identification
- Revision Recommendations & Study Progress Analytics
"""

import json
import re
from typing import Dict, Any, List, Optional, Callable
from memory.db import MemoryDB
from study.resources import StudyResourceFetcher


def calculate_sm2(quality: int, repetitions: int, previous_interval: int, previous_ease_factor: float) -> Dict[str, Any]:
    """Open-source SM-2 Spaced Repetition interval calculation.

    quality: 0-5 (0=blackout, 3=recalled with difficulty, 4=good, 5=perfect)
    """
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

    return {
        "interval_days": interval,
        "repetitions": repetitions,
        "ease_factor": ease_factor,
    }


class StudyEngine:
    def __init__(self, db: MemoryDB, resource_fetcher: Optional[StudyResourceFetcher] = None):
        self.db = db
        self.resources = resource_fetcher or StudyResourceFetcher()
        # Active quiz state if waiting for user's answer
        self.pending_quiz: Optional[Dict[str, Any]] = None

    def create_flashcard(self, topic: str, question: str, answer: str) -> int:
        card_id = self.db.add_flashcard(topic, question, answer)
        self.db.upsert_study_topic(topic=topic, subject=topic)
        return card_id

    def generate_flashcards_for_topic(
        self,
        topic: str,
        llm_fn: Optional[Callable[[str], Optional[str]]] = None,
        count: int = 3
    ) -> List[Dict[str, Any]]:
        """Generates concise Q&A flashcards using Wikipedia context + AI model (with deterministic fallback)."""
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

        # Fallback if offline or LLM parsing failed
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
        """Selects a due flashcard (or creates one if topic given) and sets it as the active quiz."""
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
            "ease_factor": card["ease_factor"],
            "interval_days": card["interval_days"],
            "repetitions": card["repetitions"],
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
        """Grades the user's quiz response, updates SM-2 spacing, and logs mastery."""
        if not self.pending_quiz:
            return {"evaluated": False}

        quiz = self.pending_quiz
        self.pending_quiz = None

        quality = 3
        feedback = ""
        is_correct = True

        if llm_fn:
            grade_prompt = (
                f"You are evaluating a student's spoken/written answer to a study flashcard.\n"
                f"Topic: {quiz['topic']}\n"
                f"Question: {quiz['question']}\n"
                f"Expected Answer: {quiz['expected_answer']}\n"
                f"Student's Answer: {user_answer}\n\n"
                "Return JSON only: {\"quality\": <integer 1 to 5 where >=3 is correct/mostly right, <3 is incorrect>, \"feedback\": \"<1-2 warm encouraging sentences explaining why and giving the exact key point>\"}"
            )
            raw = llm_fn(grade_prompt)
            if raw:
                m = re.search(r"\{[\s\S]*\}", raw)
                if m:
                    try:
                        parsed = json.loads(m.group(0))
                        quality = int(parsed.get("quality", 3))
                        feedback = str(parsed.get("feedback", "")).strip()
                    except Exception:
                        pass

        if not feedback:
            exp_words = set(re.findall(r"[a-z]{4,}", quiz["expected_answer"].lower()))
            ans_words = set(re.findall(r"[a-z]{4,}", user_answer.lower()))
            overlap = len(exp_words.intersection(ans_words))
            if overlap >= max(1, len(exp_words) // 4):
                quality = 4
                feedback = f"Nice work! Key point: {quiz['expected_answer']}"
            else:
                quality = 2
                feedback = f"Good try! Keep this in mind: {quiz['expected_answer']}"

        is_correct = quality >= 3
        sm2 = calculate_sm2(
            quality=quality,
            repetitions=quiz["repetitions"],
            previous_interval=quiz["interval_days"],
            previous_ease_factor=quiz["ease_factor"],
        )
        self.db.update_flashcard_sm2(
            card_id=quiz["card_id"],
            ease_factor=sm2["ease_factor"],
            interval_days=sm2["interval_days"],
            repetitions=sm2["repetitions"],
            quality=quality,
        )
        self.db.upsert_study_topic(topic=quiz["topic"], correct=is_correct)

        return {
            "evaluated": True,
            "topic": quiz["topic"],
            "correct": is_correct,
            "quality": quality,
            "next_review_days": sm2["interval_days"],
            "feedback": feedback,
        }

    def get_study_summary(self) -> Dict[str, Any]:
        """Returns comprehensive study analytics, weak topics, and revision backlog."""
        sessions = self.db.get_recent_study_sessions(limit=25)
        topics = self.db.get_study_topics()
        due_count = self.db.count_due_flashcards()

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
        }
