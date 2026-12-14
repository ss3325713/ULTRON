"""Phase 7.5 Assessment & Examination Centre Service.

Supports:
- Manual and AI-generated assessments (quiz, practice, timed_test, mock_exam)
- Deterministic MCQ grading and transparent short/descriptive evaluation
- Persisted attempts and per-question responses
- Mistake tracking & targeted reattempt generation
- Automatic evidence emission to Phase 7.4 Academic Hierarchy (without single-miss weak labels)
"""

import json
import logging
import re
import time
import uuid
from typing import Any, Dict, List, Optional

logger = logging.getLogger("ultron.assessments")

VALID_ASSESSMENT_TYPES = ("quiz", "practice", "timed_test", "mock_exam")
VALID_DIFFICULTIES = ("easy", "medium", "hard", "mixed")
VALID_QUESTION_TYPES = ("mcq", "short_answer", "descriptive")


def _strip_json_fences(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def _normalize_text(val: Any) -> str:
    return re.sub(r"\s+", " ", str(val or "").strip().lower())


def normalize_questions(raw_questions: List[Dict[str, Any]], default_node_id: Optional[str] = None) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for idx, q in enumerate(raw_questions or []):
        if not isinstance(q, dict):
            continue
        qtype = str(q.get("question_type") or "mcq").strip().lower()
        if qtype not in VALID_QUESTION_TYPES:
            qtype = "mcq"
        prompt = str(q.get("prompt") or q.get("question") or "").strip()
        if not prompt:
            continue
        options = [str(opt).strip() for opt in (q.get("options") or []) if str(opt).strip()]
        if qtype == "mcq" and len(options) < 2:
            qtype = "short_answer"
        correct_answer = str(q.get("correct_answer") or q.get("answer") or "").strip()
        if qtype == "mcq" and options and not correct_answer:
            correct_answer = options[0]
        try:
            max_marks = max(0.5, float(q.get("max_marks") or (2.0 if qtype == "descriptive" else 1.0)))
        except (TypeError, ValueError):
            max_marks = 1.0
        normalized.append({
            "id": str(q.get("id") or f"q_{idx + 1}_{uuid.uuid4().hex[:6]}"),
            "question_type": qtype,
            "prompt": prompt,
            "options": options if qtype == "mcq" else [],
            "correct_answer": correct_answer,
            "explanation": str(q.get("explanation") or "").strip(),
            "max_marks": max_marks,
            "node_id": q.get("node_id") or default_node_id,
        })
    return normalized


class AssessmentService:
    def __init__(self, *, repo, brain=None):
        self.repo = repo
        self.brain = brain

    def _call_ai(self, prompt: str) -> Optional[str]:
        if self.brain is None:
            return None
        try:
            if hasattr(self.brain, "_call_gemini"):
                out = self.brain._call_gemini(prompt)
                if out and str(out).strip():
                    return str(out).strip()
        except Exception as exc:
            logger.debug("Gemini call failed in AssessmentService: %s", exc)
        try:
            if hasattr(self.brain, "_call_ollama"):
                out = self.brain._call_ollama(prompt)
                if out and str(out).strip():
                    return str(out).strip()
        except Exception as exc:
            logger.debug("Ollama call failed in AssessmentService: %s", exc)
        return None

    def _fallback_questions(
        self,
        *,
        topic: str,
        question_count: int,
        question_format: str,
        difficulty: str,
        node_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        topic_label = topic or "Core Concepts"
        fmt = question_format if question_format in ("mcq", "short_answer", "descriptive", "mixed") else "mixed"
        questions: List[Dict[str, Any]] = []
        for i in range(question_count):
            if fmt == "mixed":
                qtype = "mcq" if i % 3 != 2 else "short_answer"
            else:
                qtype = fmt
            if qtype == "mcq":
                questions.append({
                    "id": f"q_{i + 1}_{uuid.uuid4().hex[:6]}",
                    "question_type": "mcq",
                    "prompt": f"[{difficulty.title()}] Key principle check #{i + 1} for {topic_label}: Which statement best describes the core concept?",
                    "options": [
                        f"It follows the fundamental definition and governing relation of {topic_label}.",
                        f"It ignores boundary conditions and conservation rules in {topic_label}.",
                        f"It applies only when all variables are zero.",
                        f"It contradicts standard empirical observations in {topic_label}.",
                    ],
                    "correct_answer": f"It follows the fundamental definition and governing relation of {topic_label}.",
                    "explanation": f"Grounded in the core principles of {topic_label}.",
                    "max_marks": 1.0,
                    "node_id": node_id,
                })
            else:
                questions.append({
                    "id": f"q_{i + 1}_{uuid.uuid4().hex[:6]}",
                    "question_type": qtype,
                    "prompt": f"[{difficulty.title()}] Explain the key mechanism or derivation step #{i + 1} in {topic_label}.",
                    "options": [],
                    "correct_answer": f"Core definition, governing relation, and assumptions of {topic_label}.",
                    "explanation": f"Include the primary definition, key conditions, and a brief example for {topic_label}.",
                    "max_marks": 2.0 if qtype == "descriptive" else 1.0,
                    "node_id": node_id,
                })
        return questions

    def generate_assessment(
        self,
        *,
        title: Optional[str] = None,
        topic: str = "",
        assessment_type: str = "quiz",
        question_count: int = 5,
        question_format: str = "mixed",
        difficulty: str = "medium",
        time_limit_min: Optional[int] = None,
        goal_id: Optional[str] = None,
        node_id: Optional[str] = None,
        subject_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        atype = assessment_type if assessment_type in VALID_ASSESSMENT_TYPES else "quiz"
        diff = difficulty if difficulty in VALID_DIFFICULTIES else "medium"
        qcount = max(1, min(20, int(question_count)))
        clean_topic = (topic or "").strip() or "General Study"
        clean_title = (title or "").strip() or f"{clean_topic} — {atype.replace('_', ' ').title()}"

        prompt = (
            f"Generate {qcount} {diff} study assessment questions on '{clean_topic}' "
            f"(format: {question_format}, type: {atype}).\n"
            "Return ONLY a valid JSON array (no markdown outside JSON) where each item has:\n"
            '{"question_type": "mcq"|"short_answer"|"descriptive", "prompt": "...", '
            '"options": ["A", "B", "C", "D"] (only for mcq, else []), '
            '"correct_answer": "...", "explanation": "...", "max_marks": 1}\n'
            "Keep explanations concise and accurate."
        )

        questions: List[Dict[str, Any]] = []
        raw_ai = self._call_ai(prompt)
        if raw_ai:
            try:
                parsed = json.loads(_strip_json_fences(raw_ai))
                if isinstance(parsed, dict) and isinstance(parsed.get("questions"), list):
                    parsed = parsed["questions"]
                if isinstance(parsed, list):
                    questions = normalize_questions(parsed[:qcount], default_node_id=node_id)
            except Exception as exc:
                logger.debug("Failed parsing AI assessment JSON: %s", exc)

        if not questions:
            questions = self._fallback_questions(
                topic=clean_topic,
                question_count=qcount,
                question_format=question_format,
                difficulty=diff,
                node_id=node_id,
            )

        return self.repo.create_assessment(
            title=clean_title,
            assessment_type=atype,
            goal_id=goal_id,
            node_id=node_id,
            subject_id=subject_id,
            topic=clean_topic,
            difficulty=diff,
            time_limit_min=time_limit_min,
            source="ai_generated" if raw_ai else "manual",
            questions=questions,
        )

    def create_manual_assessment(
        self,
        *,
        title: str,
        questions: List[Dict[str, Any]],
        assessment_type: str = "quiz",
        goal_id: Optional[str] = None,
        node_id: Optional[str] = None,
        subject_id: Optional[int] = None,
        topic: str = "",
        difficulty: str = "medium",
        time_limit_min: Optional[int] = None,
    ) -> Dict[str, Any]:
        norm_qs = normalize_questions(questions, default_node_id=node_id)
        if not norm_qs:
            raise ValueError("At least one valid question is required.")
        atype = assessment_type if assessment_type in VALID_ASSESSMENT_TYPES else "quiz"
        diff = difficulty if difficulty in VALID_DIFFICULTIES else "medium"
        return self.repo.create_assessment(
            title=title,
            assessment_type=atype,
            goal_id=goal_id,
            node_id=node_id,
            subject_id=subject_id,
            topic=topic,
            difficulty=diff,
            time_limit_min=time_limit_min,
            source="manual",
            questions=norm_qs,
        )

    def start_attempt(self, assessment_id: str) -> Dict[str, Any]:
        assessment = self.repo.get_assessment(assessment_id)
        if not assessment:
            raise KeyError(f"Assessment '{assessment_id}' not found.")
        questions = assessment.get("questions") or []
        max_score = sum(float(q.get("max_marks", 1.0)) for q in questions)
        attempt = self.repo.create_assessment_attempt(
            assessment_id=assessment_id,
            total_questions=len(questions),
            max_score=max_score,
        )
        return {"attempt": attempt, "assessment": assessment}

    def _grade_mcq(self, q: Dict[str, Any], user_answer: str) -> Dict[str, Any]:
        max_marks = float(q.get("max_marks", 1.0))
        ua_norm = _normalize_text(user_answer)
        ca = str(q.get("correct_answer") or "").strip()
        ca_norm = _normalize_text(ca)
        options = q.get("options") or []

        matched = bool(ua_norm and ua_norm == ca_norm)
        if not matched and ua_norm.isdigit() and options:
            idx = int(ua_norm)
            if 0 <= idx < len(options) and _normalize_text(options[idx]) == ca_norm:
                matched = True

        if not ua_norm:
            return {
                "is_correct": 0,
                "score": 0.0,
                "max_score": max_marks,
                "evaluation_status": "graded_exact",
                "feedback": f"No answer submitted. Correct answer: {ca}",
            }
        if matched:
            return {
                "is_correct": 1,
                "score": max_marks,
                "max_score": max_marks,
                "evaluation_status": "graded_exact",
                "feedback": q.get("explanation") or "Correct.",
            }
        return {
            "is_correct": 0,
            "score": 0.0,
            "max_score": max_marks,
            "evaluation_status": "graded_exact",
            "feedback": f"Incorrect. Expected: {ca}. {q.get('explanation') or ''}".strip(),
        }

    def _grade_open_ended(self, q: Dict[str, Any], user_answer: str) -> Dict[str, Any]:
        max_marks = float(q.get("max_marks", 1.0))
        ua = (user_answer or "").strip()
        ca = str(q.get("correct_answer") or "").strip()
        if not ua:
            return {
                "is_correct": 0,
                "score": 0.0,
                "max_score": max_marks,
                "evaluation_status": "graded_exact",
                "feedback": f"No answer submitted. Reference answer: {ca}",
            }

        if ca and _normalize_text(ua) == _normalize_text(ca):
            return {
                "is_correct": 1,
                "score": max_marks,
                "max_score": max_marks,
                "evaluation_status": "graded_exact",
                "feedback": q.get("explanation") or "Exact match with reference answer.",
            }

        # Try AI evaluation if available
        eval_prompt = (
            "Grade the student answer fairly against the reference key.\n"
            f"Question: {q.get('prompt')}\n"
            f"Reference Answer: {ca}\n"
            f"Student Answer: {ua}\n"
            f"Max Marks: {max_marks}\n"
            'Return ONLY valid JSON: {"score": number, "is_correct": true|false|null, '
            '"confident": true|false, "feedback": "concise explanation"}'
        )
        raw_ai = self._call_ai(eval_prompt)
        if raw_ai:
            try:
                parsed = json.loads(_strip_json_fences(raw_ai))
                score = max(0.0, min(max_marks, float(parsed.get("score", 0.0))))
                confident = bool(parsed.get("confident", True))
                raw_ic = parsed.get("is_correct")
                is_correct = 1 if raw_ic is True else (0 if raw_ic is False else None)
                return {
                    "is_correct": is_correct,
                    "score": round(score, 2),
                    "max_score": max_marks,
                    "evaluation_status": "graded_ai" if confident else "uncertain",
                    "feedback": str(parsed.get("feedback") or "Evaluated by AI.").strip(),
                }
            except Exception as exc:
                logger.debug("AI grading parse failed: %s", exc)

        # Transparent uncertain fallback (keyword overlap) when AI is unavailable
        ca_tokens = {w for w in re.findall(r"[a-z0-9]{3,}", _normalize_text(ca))}
        ua_tokens = {w for w in re.findall(r"[a-z0-9]{3,}", _normalize_text(ua))}
        overlap = len(ca_tokens & ua_tokens) / max(1, len(ca_tokens)) if ca_tokens else 0.0
        est_score = round(max_marks * min(1.0, overlap), 2)
        return {
            "is_correct": None,
            "score": est_score,
            "max_score": max_marks,
            "evaluation_status": "uncertain",
            "feedback": f"Automated AI grading unavailable; marked uncertain (key-term overlap {int(overlap * 100)}%). Reference: {ca}",
        }

    def submit_attempt(self, attempt_id: str, answers: Dict[str, str]) -> Dict[str, Any]:
        attempt = self.repo.get_assessment_attempt(attempt_id)
        if not attempt:
            raise KeyError(f"Attempt '{attempt_id}' not found.")
        if attempt.get("status") == "submitted":
            raise ValueError("This attempt has already been submitted.")

        assessment = self.repo.get_assessment(attempt["assessment_id"])
        if not assessment:
            raise KeyError("Parent assessment not found.")

        questions = assessment.get("questions") or []
        graded_responses: List[Dict[str, Any]] = []
        correct_count = 0
        total_score = 0.0
        max_score = 0.0
        uncertain_count = 0

        for q in questions:
            qid = str(q["id"])
            qtype = q.get("question_type", "mcq")
            ua = str((answers or {}).get(qid, "") or "")
            if qtype == "mcq":
                g = self._grade_mcq(q, ua)
            else:
                g = self._grade_open_ended(q, ua)

            if g["is_correct"] == 1:
                correct_count += 1
            if g["evaluation_status"] == "uncertain":
                uncertain_count += 1
            total_score += float(g["score"])
            max_score += float(g["max_score"])

            graded_responses.append({
                "question_id": qid,
                "question_type": qtype,
                "user_answer": ua,
                "is_correct": g["is_correct"],
                "score": g["score"],
                "max_score": g["max_score"],
                "evaluation_status": g["evaluation_status"],
                "feedback": g["feedback"],
                "node_id": q.get("node_id") or assessment.get("node_id"),
            })

        pct = round((total_score / max_score) * 100.0, 1) if max_score > 0 else 0.0
        summary = {
            "total_questions": len(questions),
            "correct_count": correct_count,
            "uncertain_count": uncertain_count,
            "percentage": pct,
        }

        finalized = self.repo.finalize_assessment_attempt(
            attempt_id=attempt_id,
            assessment_id=assessment["id"],
            responses=graded_responses,
            correct_count=correct_count,
            total_score=round(total_score, 2),
            max_score=round(max_score, 2),
            percentage=pct,
            summary=summary,
        )

        # Emit academic evidence to linked Phase 7.4 nodes
        now = time.time()
        evidence_emitted = 0
        for resp in graded_responses:
            target_node = resp.get("node_id")
            if not target_node:
                continue
            if resp["is_correct"] == 1:
                ev_type = "quiz_correct"
                conf_delta = 0.1
            elif resp["is_correct"] == 0:
                ev_type = "quiz_incorrect"
                conf_delta = -0.05
            else:
                ev_type = "practice_completed"
                conf_delta = 0.0
            try:
                self.repo.add_academic_evidence(
                    node_id=target_node,
                    evidence_type=ev_type,
                    source_ref_id=attempt_id,
                    source_ref_type="assessment_attempt",
                    confidence_delta=conf_delta,
                    demonstrated_at=now,
                    metadata={"assessment_id": assessment["id"], "question_id": resp["question_id"]},
                )
                evidence_emitted += 1
            except Exception as exc:
                logger.debug("Could not emit academic evidence for node %s: %s", target_node, exc)

        return {
            "attempt": finalized,
            "responses": self.repo.list_attempt_responses(attempt_id),
            "evidence_emitted": evidence_emitted,
        }

    def create_mistake_reattempt(self, *, title: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        mistakes = self.repo.list_assessment_mistakes(limit=max(1, min(30, int(limit))))
        seen_prompts = set()
        reattempt_qs: List[Dict[str, Any]] = []
        first_node_id = None
        for m in mistakes:
            q = m.get("question")
            if not q or not q.get("prompt"):
                continue
            key = _normalize_text(q["prompt"])
            if key in seen_prompts:
                continue
            seen_prompts.add(key)
            if first_node_id is None and q.get("node_id"):
                first_node_id = q.get("node_id")
            reattempt_qs.append({
                "id": f"re_{uuid.uuid4().hex[:8]}",
                "question_type": q.get("question_type", "mcq"),
                "prompt": q["prompt"],
                "options": q.get("options") or [],
                "correct_answer": q.get("correct_answer", ""),
                "explanation": q.get("explanation", ""),
                "max_marks": q.get("max_marks", 1.0),
                "node_id": q.get("node_id"),
            })
        if not reattempt_qs:
            raise ValueError("No missed or uncertain questions found to reattempt yet.")
        clean_title = (title or "").strip() or f"Mistake Reattempt ({len(reattempt_qs)} Qs)"
        return self.repo.create_assessment(
            title=clean_title,
            assessment_type="practice",
            node_id=first_node_id,
            topic="Mistake Review",
            difficulty="mixed",
            source="mistake_reattempt",
            questions=reattempt_qs,
        )
