"""ULTRON Study Space FastAPI Router (Phase 2).

All routes are protected via ULTRON's existing `require_auth` dependency (session cookie,
Bearer/X-Ultron-Token header, Host/Origin CSRF checks, LAN IP & HTTPS enforcement).
Notice: Gemini/Ollama availability is strictly decoupled from deterministic timers & CRUD.
"""

import asyncio
import base64
import json
import logging
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response

from memory.db_backend import DBIntegrityError

from core.mode_manager import ModeManager
from study.backgrounds import BackgroundManager, MAX_BG_BYTES
from study.gamification import GamificationService
from study.models import (
    BackgroundPrefsRequest,
    CornellCreateRequest,
    CornellUpdateRequest,
    CountdownControlRequest,
    CountdownStartRequest,
    FlashcardCreateRequest,
    FlashcardReviewRequest,
    FlashcardUpdateRequest,
    GoalUpdateRequest,
    JournalCreateRequest,
    JournalUpdateRequest,
    MentorAskRequest,
    PlanBlockCreateRequest,
    PlanBlockUpdateRequest,
    SessionManualCreateRequest,
    StopwatchControlRequest,
    StopwatchStartRequest,
    StudyPrefsUpdateRequest,
    SubjectCreateRequest,
    SubjectUpdateRequest,
    TaskCreateRequest,
    TaskUpdateRequest,
    TimerCommitRequest,
    TopicUpsertRequest,
)
from study.repository import StudyRepository, local_day_key
from study.study_engine import StudyEngine, calculate_sm2

MAX_B64_JSON_BYTES = int(MAX_BG_BYTES * 1.45) + 4096
logger = logging.getLogger("ultron.study.router")


def create_study_router(
    *,
    require_auth_dep: Callable[..., Any],
    mode_manager: ModeManager,
    study_engine: StudyEngine,
    repo: StudyRepository,
    bg_manager: BackgroundManager,
    gamification: GamificationService,
    mentor: Optional[Any] = None,
    conversation_store: Optional[Any] = None,
    conversation_notify: Optional[Callable[[Dict[str, Any]], Any]] = None,
    learning_memory: Optional[Any] = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/study", tags=["study_space"], dependencies=[Depends(require_auth_dep)])

    # ==========================================================
    # CONSOLIDATED DASHBOARD BOOTSTRAP
    # ==========================================================
    @router.get("/dashboard")
    async def get_dashboard():
        today = local_day_key()
        return {
            "timers": mode_manager.get_study_timers_state(),
            "preferences": repo.get_prefs(),
            "backgrounds": repo.list_backgrounds(),
            "subjects": repo.list_subjects(),
            "topics": repo.list_topics_with_stats(),
            "tasks": repo.list_tasks(),
            "planner_today": repo.list_plan_blocks(plan_date=today),
            "journal_recent": repo.list_journal_entries(limit=10),
            "recent_sessions": repo.list_sessions(limit=15),
            "due_flashcards_count": repo.db.count_due_flashcards(),
            "overview": gamification.get_overview(days=30),
        }

    # ==========================================================
    # DUAL INDEPENDENT TIMERS (COUNTDOWN / POMODORO + STOPWATCH)
    # ==========================================================
    @router.get("/timers")
    async def get_timers():
        return mode_manager.get_study_timers_state()

    @router.post("/timers/countdown/start")
    async def start_countdown(req: CountdownStartRequest):
        try:
            return mode_manager.start_study_countdown(
                preset_key=req.preset_key,
                work_minutes=req.work_minutes,
                short_break_minutes=req.short_break_minutes,
                long_break_minutes=req.long_break_minutes,
                target_cycles=req.target_cycles,
                phase=req.phase,
                subject=req.subject,
                subject_id=req.subject_id,
                topic_text=req.topic_text,
                task_id=req.task_id,
                commit_id=req.commit_id,
            )
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.post("/timers/countdown/control")
    async def control_countdown(req: CountdownControlRequest):
        kwargs: Dict[str, Any] = {}
        for field in ("subject", "subject_id", "topic_text", "task_id"):
            if field in req.model_fields_set:
                kwargs[field] = getattr(req, field)
        try:
            res = mode_manager.control_study_countdown(req.action, **kwargs)
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not res.get("success"):
            raise HTTPException(status_code=400, detail=res.get("message", "Invalid countdown control action"))
        return res

    @router.post("/timers/stopwatch/start")
    async def start_stopwatch(req: StopwatchStartRequest):
        try:
            return mode_manager.start_study_stopwatch(
                subject=req.subject,
                subject_id=req.subject_id,
                topic_text=req.topic_text,
                task_id=req.task_id,
                commit_id=req.commit_id,
            )
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.post("/timers/stopwatch/control")
    async def control_stopwatch(req: StopwatchControlRequest):
        kwargs: Dict[str, Any] = {}
        for field in ("label", "subject", "subject_id", "topic_text", "task_id"):
            if field in req.model_fields_set:
                kwargs[field] = getattr(req, field)
        try:
            res = mode_manager.control_study_stopwatch(req.action, **kwargs)
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not res.get("success"):
            raise HTTPException(status_code=400, detail=res.get("message", "Invalid stopwatch control action"))
        return res

    @router.post("/timers/commit")
    async def commit_timer(req: TimerCommitRequest):
        try:
            return mode_manager.commit_timer_session(
                req.slot,
                commit_id=req.commit_id,
                notes=req.notes,
                reset_after=req.reset_after,
            )
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))

    # ==========================================================
    # SECURE CUSTOM BACKGROUNDS & PERSONALIZATION
    # ==========================================================
    @router.get("/backgrounds")
    async def list_backgrounds():
        return {
            "backgrounds": repo.list_backgrounds(),
            "preferences": repo.get_prefs(),
        }

    @router.post("/backgrounds/upload")
    async def upload_background(request: Request):
        ct = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        label = request.headers.get("x-background-label", "Custom Background")

        if ct == "application/json":
            cl = request.headers.get("content-length")
            if cl:
                try:
                    if int(cl) > MAX_B64_JSON_BYTES:
                        raise HTTPException(status_code=413, detail="Background payload exceeds 5 MB image limit.")
                except ValueError:
                    pass
            buf = bytearray()
            async for chunk in request.stream():
                if not chunk:
                    continue
                buf.extend(chunk)
                if len(buf) > MAX_B64_JSON_BYTES:
                    raise HTTPException(status_code=413, detail="Background payload exceeds 5 MB image limit.")
            try:
                body = json.loads(bytes(buf).decode("utf-8"))
                b64 = str(body.get("image_base64", "")).strip()
                if b64.startswith("data:") and "," in b64:
                    b64 = b64.split(",", 1)[1]
                raw_bytes = base64.b64decode(b64, validate=True)
                label = str(body.get("label") or label)
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=400, detail="Invalid JSON/base64 image payload.")
        else:
            raw_bytes = await bg_manager.read_bounded_stream(request)

        meta = bg_manager.save_uploaded_image(raw_bytes, label=label)
        return {"status": "uploaded", "background": meta}

    @router.get("/backgrounds/file/{bg_id}")
    async def get_background_file(bg_id: str):
        resolved_path, blob_bytes, mime = bg_manager.resolve_uploaded_payload(bg_id)
        if blob_bytes is not None:
            return Response(
                content=blob_bytes,
                media_type=mime,
                headers={"Cache-Control": "private, max-age=86400"},
            )
        return FileResponse(path=str(resolved_path), media_type=mime)

    @router.put("/backgrounds/preferences")
    async def update_background_prefs(req: BackgroundPrefsRequest):
        updates: Dict[str, Any] = {}
        if req.active_background_id is not None:
            bg = repo.get_background(req.active_background_id)
            if not bg:
                raise HTTPException(status_code=404, detail="Selected background not found.")
            updates["active_background_id"] = req.active_background_id
        if req.bg_fit is not None:
            if req.bg_fit not in ("cover", "contain"):
                raise HTTPException(status_code=400, detail="bg_fit must be 'cover' or 'contain'.")
            updates["bg_fit"] = req.bg_fit
        if req.bg_pos_x is not None:
            updates["bg_pos_x"] = req.bg_pos_x
        if req.bg_pos_y is not None:
            updates["bg_pos_y"] = req.bg_pos_y
        if req.bg_brightness is not None:
            updates["bg_brightness"] = req.bg_brightness
        if req.bg_overlay_opacity is not None:
            updates["bg_overlay_opacity"] = req.bg_overlay_opacity
        prefs = repo.update_prefs(updates)
        return {"preferences": prefs}

    @router.post("/backgrounds/reset")
    async def reset_background_prefs():
        return {"preferences": repo.reset_background_prefs()}

    @router.delete("/backgrounds/{bg_id}")
    async def delete_background(bg_id: str):
        return bg_manager.delete_uploaded_image(bg_id)

    # ==========================================================
    # STUDY SPACE PREFERENCES
    # ==========================================================
    @router.get("/preferences")
    async def get_preferences():
        return {"preferences": repo.get_prefs()}

    @router.put("/preferences")
    async def update_preferences(req: StudyPrefsUpdateRequest):
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        if "daily_goal_min" in updates:
            repo.update_daily_goal(int(updates["daily_goal_min"]))
        return {"preferences": repo.update_prefs(updates)}

    # ==========================================================
    # SUBJECTS & TOPICS
    # ==========================================================
    @router.get("/subjects")
    async def list_subjects(include_archived: bool = Query(default=False)):
        return {"subjects": repo.list_subjects(include_archived=include_archived)}

    @router.post("/subjects")
    async def create_subject(req: SubjectCreateRequest):
        try:
            subj = repo.create_subject(
                req.name,
                color_hex=req.color_hex,
                icon=req.icon,
                target_weekly_min=req.target_weekly_min,
            )
            return {"subject": subj}
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.patch("/subjects/{subject_id}")
    async def update_subject(subject_id: int, req: SubjectUpdateRequest):
        updates = req.model_dump(exclude_unset=True)
        try:
            subj = repo.update_subject(subject_id, updates)
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not subj:
            raise HTTPException(status_code=404, detail="Subject not found.")
        return {"subject": subj}

    @router.delete("/subjects/{subject_id}")
    async def delete_subject(subject_id: int):
        ok = repo.delete_subject(subject_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Subject not found.")
        mode_manager.clear_deleted_context(subject_id=subject_id)
        return {"deleted": True}

    @router.get("/topics")
    async def list_topics():
        return {"topics": repo.list_topics_with_stats()}

    @router.post("/topics")
    async def upsert_topic(req: TopicUpsertRequest):
        clear_subject_id = req.clear_subject or (
            "subject_id" in req.model_fields_set and req.subject_id is None
        )
        try:
            topics = repo.upsert_topic_details(
                topic=req.topic,
                subject=req.subject,
                subject_id=None if clear_subject_id else req.subject_id,
                clear_subject_id=clear_subject_id,
                status=req.status,
                target_minutes=req.target_minutes,
                priority=req.priority,
                notes=req.notes,
                add_minutes=req.add_minutes,
            )
            return {"topics": topics}
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.delete("/topics")
    async def delete_topic(topic: str = Query(..., min_length=1)):
        ok = repo.delete_topic(topic)
        if not ok:
            raise HTTPException(status_code=404, detail="Topic not found.")
        return {"deleted": True}

    @router.get("/sessions")
    async def list_study_sessions(limit: int = Query(default=30, ge=1, le=200)):
        return {"sessions": repo.list_sessions(limit=limit)}

    @router.post("/sessions")
    async def create_manual_session(req: SessionManualCreateRequest):
        import time as _time
        import uuid as _uuid

        end_ts = _time.time()
        start_ts = end_ts - (float(req.actual_minutes) * 60.0)
        try:
            res = repo.record_session(
                commit_id=req.commit_id or f"manual_{_uuid.uuid4().hex}",
                timer_mode="countdown",
                start_time=start_ts,
                end_time=end_ts,
                subject=req.subject,
                target_minutes=max(1, int(round(req.actual_minutes))),
                pomodoro_phase="manual",
                pomodoro_cycle=0,
                subject_id=req.subject_id,
                topic_text=req.topic_text,
                notes=req.notes,
                completed=True,
            )
            return res
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))

    # ==========================================================
    # TASKS & STUDY PLANNER
    # ==========================================================
    @router.get("/tasks")
    async def list_tasks(status: Optional[str] = Query(default=None)):
        return {"tasks": repo.list_tasks(status=status)}

    @router.post("/tasks")
    async def create_task(req: TaskCreateRequest):
        if req.status not in ("backlog", "planned", "in_progress", "done"):
            raise HTTPException(status_code=400, detail="Invalid task status.")
        try:
            task = repo.create_task(
                title=req.title,
                subject_id=req.subject_id,
                topic_text=req.topic_text,
                description=req.description,
                status=req.status,
                priority=req.priority,
                estimated_pomodoros=req.estimated_pomodoros,
                due_date=req.due_date,
                scheduled_date=req.scheduled_date,
            )
            return {"task": task}
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.patch("/tasks/{task_id}")
    async def update_task(task_id: int, req: TaskUpdateRequest):
        updates = req.model_dump(exclude_unset=True)
        if "status" in updates and updates["status"] not in ("backlog", "planned", "in_progress", "done"):
            raise HTTPException(status_code=400, detail="Invalid task status.")
        try:
            task = repo.update_task(task_id, updates)
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not task:
            raise HTTPException(status_code=404, detail="Task not found.")
        return {"task": task}

    @router.delete("/tasks/{task_id}")
    async def delete_task(task_id: int):
        ok = repo.delete_task(task_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Task not found.")
        mode_manager.clear_deleted_context(task_id=task_id)
        return {"deleted": True}

    @router.get("/planner")
    async def list_planner(
        plan_date: Optional[str] = Query(default=None),
        start_date: Optional[str] = Query(default=None),
        end_date: Optional[str] = Query(default=None),
    ):
        return {
            "blocks": repo.list_plan_blocks(
                plan_date=plan_date,
                start_date=start_date,
                end_date=end_date,
            )
        }

    @router.post("/planner")
    async def create_planner_block(req: PlanBlockCreateRequest):
        try:
            block = repo.create_plan_block(
                plan_date=req.plan_date,
                title=req.title,
                start_hhmm=req.start_hhmm,
                duration_min=req.duration_min,
                subject_id=req.subject_id,
                task_id=req.task_id,
            )
            return {"block": block}
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.patch("/planner/{block_id}")
    async def update_planner_block(block_id: int, req: PlanBlockUpdateRequest):
        updates = req.model_dump(exclude_unset=True)
        try:
            blk = repo.update_plan_block(block_id, updates)
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not blk:
            raise HTTPException(status_code=404, detail="Plan block not found.")
        return {"block": blk}

    @router.delete("/planner/{block_id}")
    async def delete_planner_block(block_id: int):
        ok = repo.delete_plan_block(block_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Plan block not found.")
        return {"deleted": True}

    # ==========================================================
    # REVISION JOURNAL, FLASHCARDS & CORNELL NOTES
    # ==========================================================
    @router.get("/journal")
    async def list_journal(limit: int = Query(default=30, ge=1, le=200)):
        return {"entries": repo.list_journal_entries(limit=limit)}

    @router.post("/journal")
    async def create_journal(req: JournalCreateRequest):
        try:
            entry = repo.create_journal_entry(
                summary=req.summary,
                subject_id=req.subject_id,
                topic_text=req.topic_text,
                session_id=req.session_id,
                cornell_note_id=req.cornell_note_id,
                key_takeaways=req.key_takeaways,
                mistakes_or_gaps=req.mistakes_or_gaps,
                confidence=req.confidence,
                entry_date=req.entry_date,
            )
            return {"entry": entry}
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.patch("/journal/{entry_id}")
    async def update_journal(entry_id: int, req: JournalUpdateRequest):
        updates = req.model_dump(exclude_unset=True)
        try:
            entry = repo.update_journal_entry(entry_id, updates)
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not entry:
            raise HTTPException(status_code=404, detail="Journal entry not found.")
        return {"entry": entry}

    @router.delete("/journal/{entry_id}")
    async def delete_journal(entry_id: int):
        ok = repo.delete_journal_entry(entry_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Journal entry not found.")
        return {"deleted": True}

    @router.get("/flashcards")
    async def list_flashcards(due_only: bool = Query(default=False)):
        cards = repo.list_flashcards(due_only=due_only, limit=200)
        return {
            "cards": cards,
            "due_count": repo.db.count_due_flashcards(),
        }

    @router.post("/flashcards")
    async def create_flashcard(req: FlashcardCreateRequest):
        if not req.topic.strip() or not req.question.strip() or not req.answer.strip():
            raise HTTPException(status_code=400, detail="Topic, question, and answer are required.")
        cid = study_engine.create_flashcard(req.topic, req.question, req.answer)
        return {"card": repo.get_flashcard(cid), "due_count": repo.db.count_due_flashcards()}

    @router.patch("/flashcards/{card_id}")
    async def update_flashcard(card_id: int, req: FlashcardUpdateRequest):
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        try:
            card = repo.update_flashcard(card_id, updates)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not card:
            raise HTTPException(status_code=404, detail="Flashcard not found.")
        return {"card": card, "due_count": repo.db.count_due_flashcards()}

    @router.delete("/flashcards/{card_id}")
    async def delete_flashcard(card_id: int):
        ok = repo.delete_flashcard(card_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Flashcard not found.")
        return {"deleted": True, "due_count": repo.db.count_due_flashcards()}

    @router.post("/flashcards/{card_id}/review")
    async def review_flashcard(card_id: int, req: FlashcardReviewRequest):
        import time as _time

        card = repo.get_flashcard(card_id)
        if not card:
            raise HTTPException(status_code=404, detail="Flashcard not found.")
        scheduler_used = "fsrs"
        next_ts = _time.time() + 86400.0
        interval_days = 1
        try:
            import fsrs as _fsrs

            rating_map = {
                1: _fsrs.Rating.Again,
                2: _fsrs.Rating.Hard,
                3: _fsrs.Rating.Good,
                4: _fsrs.Rating.Easy,
            }
            f_card = _fsrs.Card.from_json(card["fsrs_json"]) if card.get("fsrs_json") else _fsrs.Card()
            updated_card, _ = study_engine.fsrs_scheduler.review_card(f_card, rating_map[req.quality])
            next_ts = updated_card.due.timestamp()
            interval_days = max(0, round((next_ts - _time.time()) / 86400.0))
            repo.db.update_flashcard_fsrs(card_id, next_ts, updated_card.to_json(), req.quality)
            repo.record_flashcard_fsrs_progress(card_id, interval_days)
        except Exception:
            scheduler_used = "sm2"
            sm2_quality = {1: 1, 2: 3, 3: 4, 4: 5}.get(req.quality, 4)
            sm2 = calculate_sm2(
                sm2_quality,
                int(card.get("repetitions") or 0),
                int(card.get("interval_days") or 1),
                float(card.get("ease_factor") or 2.5),
            )
            repo.db.update_flashcard_sm2(
                card_id,
                sm2["ease_factor"],
                sm2["interval_days"],
                sm2["repetitions"],
                req.quality,
            )
            updated_after_sm2 = repo.get_flashcard(card_id)
            next_ts = float(updated_after_sm2["next_review_at"]) if updated_after_sm2 else next_ts

        repo.db.upsert_study_topic(topic=card["topic"], correct=(req.quality >= 3))
        return {
            "card": repo.get_flashcard(card_id),
            "due_count": repo.db.count_due_flashcards(),
            "scheduler": scheduler_used,
            "next_review_at": next_ts,
        }

    @router.get("/notes")
    async def list_notes(
        topic: Optional[str] = Query(default=None),
        subject_id: Optional[int] = Query(default=None),
        q: Optional[str] = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ):
        return {"notes": repo.list_cornell_notes(topic=topic, subject_id=subject_id, q=q, limit=limit)}

    @router.post("/notes")
    async def create_note(req: CornellCreateRequest):
        try:
            note = repo.create_cornell_note(
                topic=req.topic,
                cues=req.cues,
                notes=req.notes,
                summary=req.summary,
                subject_id=req.subject_id,
                session_id=req.session_id,
            )
            return {"note_id": note["id"], "note": note}
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.patch("/notes/{note_id}")
    async def update_note(note_id: int, req: CornellUpdateRequest):
        updates = req.model_dump(exclude_unset=True)
        try:
            note = repo.update_cornell_note(note_id, updates)
        except (ValueError, *DBIntegrityError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not note:
            raise HTTPException(status_code=404, detail="Cornell note not found.")
        return {"note": note}

    @router.delete("/notes/{note_id}")
    async def delete_note(note_id: int):
        ok = repo.delete_cornell_note(note_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Cornell note not found.")
        return {"deleted": True}

    # ==========================================================
    # ANALYTICS, GOALS & ACHIEVEMENTS
    # ==========================================================
    @router.get("/analytics")
    async def get_analytics(days: int = Query(default=30, ge=1, le=365)):
        return gamification.get_overview(days=days)

    @router.get("/goals")
    async def get_goals():
        return {"goals": repo.list_goals()}

    @router.put("/goals")
    async def update_goals(req: GoalUpdateRequest):
        return gamification.update_daily_goal(req.daily_target_minutes)

    @router.get("/achievements")
    async def get_achievements():
        return {"achievements": repo.evaluate_achievements()}

    # ==========================================================
    # AI STUDY MENTOR & REVISION PRIORITIZATION (PHASE 6)
    # ==========================================================
    def _require_mentor():
        if mentor is None:
            raise HTTPException(status_code=503, detail="Study Mentor service is not initialized.")
        return mentor

    @router.get("/mentor/context")
    async def get_mentor_context(
        subject: Optional[str] = Query(default=None, max_length=80),
        subject_id: Optional[int] = Query(default=None),
        topic: Optional[str] = Query(default=None, max_length=120),
    ):
        svc = _require_mentor()
        return svc.build_context_snapshot(subject=subject, subject_id=subject_id, topic=topic)

    @router.get("/mentor/recommendations")
    async def get_mentor_recommendations():
        svc = _require_mentor()
        return {"recommendations": svc.get_recommendations()}

    @router.post("/mentor/ask")
    async def ask_mentor(req: MentorAskRequest):
        svc = _require_mentor()
        turn = None
        turn_history = None
        generation_claimed = False
        try:
            if any((req.conversation_id, req.user_message_id, req.assistant_message_id)):
                if conversation_store is None or not all((req.conversation_id, req.user_message_id, req.assistant_message_id)):
                    raise ValueError("All conversation turn IDs are required together")
                turn = conversation_store.validate_turn(
                    req.conversation_id, req.user_message_id, req.assistant_message_id
                )
                if turn["user"]["content"] != req.message.strip():
                    raise ValueError("Message does not match the saved conversation turn")
                if not conversation_store.claim_generation(req.conversation_id, req.assistant_message_id):
                    raise HTTPException(status_code=409, detail="This response is already running or complete")
                generation_claimed = True
                turn_history = conversation_store.context_before(
                    req.conversation_id, turn["user"]["seq"], limit=12
                )

            def run_mentor():
                if turn is None:
                    return svc.ask(
                        message=req.message, mode=req.mode, subject=req.subject,
                        subject_id=req.subject_id, topic=req.topic, speak=req.speak,
                    )
                with svc.brain.suppress_legacy_history():
                    return svc.ask(
                        message=req.message, mode=req.mode, subject=req.subject,
                        subject_id=req.subject_id, topic=req.topic, speak=req.speak,
                        conversation_history=turn_history,
                    )

            result = await asyncio.to_thread(run_mentor)
            if turn is not None:
                conversation_store.update_assistant(
                    req.conversation_id, req.assistant_message_id, result.get("reply", ""), "completed"
                )
                if conversation_notify:
                    conversation_notify({"type": "conversation_changed", "conversation_id": req.conversation_id, "surface": "study"})
                if learning_memory:
                    try:
                        learning_memory.observe_turn(
                            text=req.message, surface="study", conversation_id=req.conversation_id,
                            message_id=turn["user"]["id"],
                        )
                    except Exception:
                        logger.exception("Could not save candidate learning memories for Study conversation")
            return result
        except KeyError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except (ValueError, *DBIntegrityError) as e:
            if generation_claimed:
                try:
                    conversation_store.update_assistant(
                        req.conversation_id, req.assistant_message_id, "", "failed"
                    )
                    if conversation_notify:
                        conversation_notify({"type": "conversation_changed", "conversation_id": req.conversation_id, "surface": "study"})
                except Exception:
                    pass
            raise HTTPException(status_code=400, detail=str(e))
        except HTTPException:
            raise
        except Exception:
            if generation_claimed:
                try:
                    conversation_store.update_assistant(
                        req.conversation_id, req.assistant_message_id, "", "failed"
                    )
                    if conversation_notify:
                        conversation_notify({"type": "conversation_changed", "conversation_id": req.conversation_id, "surface": "study"})
                except Exception:
                    pass
            raise

    return router
