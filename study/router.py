"""ULTRON Study Space FastAPI Router (Phase 2).

All routes are protected via ULTRON's existing `require_auth` dependency (session cookie,
Bearer/X-Ultron-Token header, Host/Origin CSRF checks, LAN IP & HTTPS enforcement).
Notice: Gemini/Ollama availability is strictly decoupled from deterministic timers & CRUD.
"""

import base64
import json
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse

from core.mode_manager import ModeManager
from study.backgrounds import BackgroundManager, MAX_BG_BYTES
from study.gamification import GamificationService
from study.models import (
    BackgroundPrefsRequest,
    CornellCreateRequest,
    CountdownControlRequest,
    CountdownStartRequest,
    FlashcardCreateRequest,
    FlashcardReviewRequest,
    GoalUpdateRequest,
    JournalCreateRequest,
    JournalUpdateRequest,
    PlanBlockCreateRequest,
    PlanBlockUpdateRequest,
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
from study.study_engine import StudyEngine

MAX_B64_JSON_BYTES = int(MAX_BG_BYTES * 1.45) + 4096


def create_study_router(
    *,
    require_auth_dep: Callable[..., Any],
    mode_manager: ModeManager,
    study_engine: StudyEngine,
    repo: StudyRepository,
    bg_manager: BackgroundManager,
    gamification: GamificationService,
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
            "topics": repo.db.get_study_topics(),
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

    @router.post("/timers/countdown/control")
    async def control_countdown(req: CountdownControlRequest):
        res = mode_manager.control_study_countdown(
            req.action,
            subject=req.subject,
            subject_id=req.subject_id,
            topic_text=req.topic_text,
            task_id=req.task_id,
        )
        if not res.get("success"):
            raise HTTPException(status_code=400, detail=res.get("message", "Invalid countdown control action"))
        return res

    @router.post("/timers/stopwatch/start")
    async def start_stopwatch(req: StopwatchStartRequest):
        return mode_manager.start_study_stopwatch(
            subject=req.subject,
            subject_id=req.subject_id,
            topic_text=req.topic_text,
            task_id=req.task_id,
            commit_id=req.commit_id,
        )

    @router.post("/timers/stopwatch/control")
    async def control_stopwatch(req: StopwatchControlRequest):
        res = mode_manager.control_study_stopwatch(
            req.action,
            label=req.label,
            subject=req.subject,
            subject_id=req.subject_id,
            topic_text=req.topic_text,
            task_id=req.task_id,
        )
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
        except ValueError as e:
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
        resolved_path, mime = bg_manager.resolve_uploaded_file(bg_id)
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
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.patch("/subjects/{subject_id}")
    async def update_subject(subject_id: int, req: SubjectUpdateRequest):
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        subj = repo.update_subject(subject_id, updates)
        if not subj:
            raise HTTPException(status_code=404, detail="Subject not found.")
        return {"subject": subj}

    @router.get("/topics")
    async def list_topics():
        return {"topics": repo.db.get_study_topics()}

    @router.post("/topics")
    async def upsert_topic(req: TopicUpsertRequest):
        repo.db.upsert_study_topic(
            topic=req.topic,
            subject=req.subject or req.topic,
            add_minutes=req.add_minutes,
            status=req.status,
        )
        return {"topics": repo.db.get_study_topics()}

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
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.patch("/tasks/{task_id}")
    async def update_task(task_id: int, req: TaskUpdateRequest):
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        if "status" in updates and updates["status"] not in ("backlog", "planned", "in_progress", "done"):
            raise HTTPException(status_code=400, detail="Invalid task status.")
        task = repo.update_task(task_id, updates)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found.")
        return {"task": task}

    @router.delete("/tasks/{task_id}")
    async def delete_task(task_id: int):
        ok = repo.delete_task(task_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Task not found.")
        return {"deleted": True}

    @router.get("/planner")
    async def list_planner(plan_date: Optional[str] = Query(default=None)):
        return {"blocks": repo.list_plan_blocks(plan_date=plan_date)}

    @router.post("/planner")
    async def create_planner_block(req: PlanBlockCreateRequest):
        block = repo.create_plan_block(
            plan_date=req.plan_date,
            title=req.title,
            start_hhmm=req.start_hhmm,
            duration_min=req.duration_min,
            subject_id=req.subject_id,
            task_id=req.task_id,
        )
        return {"block": block}

    @router.patch("/planner/{block_id}")
    async def update_planner_block(block_id: int, req: PlanBlockUpdateRequest):
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        blk = repo.update_plan_block(block_id, updates)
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
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @router.patch("/journal/{entry_id}")
    async def update_journal(entry_id: int, req: JournalUpdateRequest):
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        entry = repo.update_journal_entry(entry_id, updates)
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
        return {
            "cards": repo.list_flashcards(due_only=due_only),
            "due_count": repo.db.count_due_flashcards(),
        }

    @router.post("/flashcards")
    async def create_flashcard(req: FlashcardCreateRequest):
        cid = study_engine.create_flashcard(req.topic, req.question, req.answer)
        return {"card": repo.get_flashcard(cid)}

    @router.post("/flashcards/{card_id}/review")
    async def review_flashcard(card_id: int, req: FlashcardReviewRequest):
        card = repo.get_flashcard(card_id)
        if not card:
            raise HTTPException(status_code=404, detail="Flashcard not found.")
        import fsrs as _fsrs
        rating_map = {
            1: _fsrs.Rating.Again,
            2: _fsrs.Rating.Hard,
            3: _fsrs.Rating.Good,
            4: _fsrs.Rating.Easy,
        }
        try:
            f_card = _fsrs.Card.from_json(card["fsrs_json"]) if card.get("fsrs_json") else _fsrs.Card()
        except Exception:
            f_card = _fsrs.Card()
        updated_card, _ = study_engine.fsrs_scheduler.review_card(f_card, rating_map[req.quality])
        next_ts = updated_card.due.timestamp()
        repo.db.update_flashcard_fsrs(card_id, next_ts, updated_card.to_json(), req.quality)
        repo.db.upsert_study_topic(topic=card["topic"], correct=(req.quality >= 3))
        return {"card": repo.get_flashcard(card_id)}

    @router.get("/notes")
    async def list_notes(topic: Optional[str] = Query(default=None)):
        return {"notes": repo.db.get_cornell_notes(topic=topic, limit=30)}

    @router.post("/notes")
    async def create_note(req: CornellCreateRequest):
        nid = repo.db.add_cornell_note(req.topic, req.cues, req.notes, req.summary)
        return {"note_id": nid}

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

    return router
