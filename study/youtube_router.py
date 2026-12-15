"""Phase 8.1 / 9: YouTube Learning Integration FastAPI Router."""

from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field


class YouTubeAddRequest(BaseModel):
    url: str = Field(min_length=5, max_length=500)
    goal_id: Optional[str] = Field(default=None, max_length=80)
    exam_node_id: Optional[str] = Field(default=None, max_length=80)
    course_node_id: Optional[str] = Field(default=None, max_length=80)
    subject_id: Optional[int] = None
    chapter_node_id: Optional[str] = None
    topic_node_id: Optional[str] = None
    subtopic_text: str = Field(default="", max_length=200)
    auto_materials: bool = False


class YouTubeUpdateRequest(BaseModel):
    goal_id: Optional[str] = Field(default=None, max_length=80)
    exam_node_id: Optional[str] = Field(default=None, max_length=80)
    course_node_id: Optional[str] = Field(default=None, max_length=80)
    subject_id: Optional[int] = None
    chapter_node_id: Optional[str] = None
    topic_node_id: Optional[str] = None
    new_chapter_title: Optional[str] = Field(default=None, max_length=120)
    new_topic_title: Optional[str] = Field(default=None, max_length=120)
    subtopic_text: Optional[str] = Field(default=None, max_length=200)
    classification_status: Optional[str] = Field(default=None, pattern="^(confirmed|needs_review|unclassified)$")
    embed_allowed: Optional[bool] = None
    availability_status: Optional[str] = Field(default=None, pattern="^(available|embed_restricted|unavailable)$")
    completion_status: Optional[str] = Field(default=None, pattern="^(not_started|in_progress|completed)$")


class YouTubeProgressRequest(BaseModel):
    last_position_sec: int = Field(ge=0)
    watched_delta_sec: int = Field(default=0, ge=0, le=3600)
    duration_sec: Optional[int] = Field(default=None, ge=0)
    watch_token: Optional[str] = Field(default=None, max_length=80)
    playback_rate: float = Field(default=1.0, ge=0.25, le=4.0)
    segments: Optional[List[List[float]]] = None
    position_updated_at: Optional[float] = None
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    device_id: str = Field(default="", max_length=64)
    seek_count: int = Field(default=0, ge=0, le=1000)
    pause_count: int = Field(default=0, ge=0, le=1000)


class YouTubePlayerStateRequest(BaseModel):
    video_record_id: str = Field(default="", max_length=80)
    video_id: str = Field(default="", max_length=32)
    title: str = Field(default="", max_length=180)
    url: str = Field(default="", max_length=300)
    position_sec: int = Field(default=0, ge=0)
    playback_state: str = Field(default="paused", max_length=24)
    minimized: bool = False
    device_id: str = Field(default="", max_length=64)
    updated_at: Optional[float] = None


class YouTubeNoteCreateRequest(BaseModel):
    timestamp_sec: int = Field(default=0, ge=0)
    content: str = Field(min_length=1, max_length=2000)
    topic_node_id: Optional[str] = None
    client_note_id: Optional[str] = Field(default=None, max_length=80)


class YouTubeMaterialsRequest(BaseModel):
    generate_cards: bool = False
    card_count: int = Field(default=4, ge=1, le=10)


class YouTubeFlashcardsRequest(BaseModel):
    count: int = Field(default=4, ge=1, le=10)


class YouTubeQuizRequest(BaseModel):
    num_questions: int = Field(default=3, ge=1, le=10)


def create_youtube_router(*, require_auth_dep: Any, service: Any) -> APIRouter:
    router = APIRouter(
        prefix="/api/study/youtube",
        tags=["youtube"],
        dependencies=[Depends(require_auth_dep)],
    )

    @router.get("")
    async def list_youtube_videos(
        subject_id: Optional[int] = Query(default=None),
        goal_id: Optional[str] = Query(default=None),
        topic_node_id: Optional[str] = Query(default=None),
        completion_status: Optional[str] = Query(default=None),
        search: Optional[str] = Query(default=None, max_length=120),
    ):
        return {
            "videos": service.list_videos(
                subject_id=subject_id,
                goal_id=goal_id,
                topic_node_id=topic_node_id,
                completion_status=completion_status,
                search=search,
            )
        }

    @router.post("")
    async def add_youtube_video(req: YouTubeAddRequest):
        try:
            return service.add_video(
                url=req.url,
                goal_id=req.goal_id,
                exam_node_id=req.exam_node_id,
                course_node_id=req.course_node_id,
                subject_id=req.subject_id,
                chapter_node_id=req.chapter_node_id,
                topic_node_id=req.topic_node_id,
                subtopic_text=req.subtopic_text,
                auto_materials=req.auto_materials,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # Static collection/global endpoints MUST come before /{record_id}
    @router.get("/notes")
    async def list_all_youtube_notes(
        video_record_id: Optional[str] = Query(default=None),
        subject_id: Optional[int] = Query(default=None),
        topic_node_id: Optional[str] = Query(default=None),
        q: Optional[str] = Query(default=None, max_length=120),
        limit: int = Query(default=80, ge=1, le=200),
    ):
        return {
            "notes": service.list_notes(
                video_record_id=video_record_id,
                subject_id=subject_id,
                topic_node_id=topic_node_id,
                q=q,
                limit=limit,
            )
        }

    @router.get("/analytics")
    async def get_youtube_analytics(
        days: int = Query(default=30, ge=1, le=365),
        video_record_id: Optional[str] = Query(default=None),
    ):
        return service.get_video_analytics(days=days, video_record_id=video_record_id)

    @router.get("/player-state")
    async def get_youtube_player_state():
        return {"player_state": service.get_player_state()}

    @router.put("/player-state")
    async def update_youtube_player_state(req: YouTubePlayerStateRequest):
        return {"player_state": service.update_player_state(req.model_dump())}

    @router.get("/{record_id}")
    async def get_youtube_video(record_id: str):
        try:
            return {"video": service.get_video(record_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.patch("/{record_id}")
    async def update_youtube_video(record_id: str, req: YouTubeUpdateRequest):
        try:
            updates = req.model_dump(exclude_none=True)
            return {"video": service.update_video(record_id, updates)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/{record_id}/progress")
    async def update_youtube_progress(record_id: str, req: YouTubeProgressRequest):
        try:
            return {
                "video": service.update_progress(
                    record_id,
                    last_position_sec=req.last_position_sec,
                    watched_delta_sec=req.watched_delta_sec,
                    duration_sec=req.duration_sec,
                    watch_token=req.watch_token,
                    playback_rate=req.playback_rate,
                    segments=req.segments,
                    position_updated_at=req.position_updated_at,
                    started_at=req.started_at,
                    ended_at=req.ended_at,
                    device_id=req.device_id,
                    seek_count=req.seek_count,
                    pause_count=req.pause_count,
                )
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.delete("/{record_id}")
    async def delete_youtube_video(record_id: str):
        try:
            return service.delete_video(record_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.post("/{record_id}/notes")
    async def add_youtube_note(record_id: str, req: YouTubeNoteCreateRequest):
        try:
            return {
                "note": service.add_note(
                    record_id,
                    timestamp_sec=req.timestamp_sec,
                    content=req.content,
                    topic_node_id=req.topic_node_id,
                    client_note_id=req.client_note_id,
                )
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.delete("/{record_id}/notes/{note_id}")
    async def delete_youtube_note(record_id: str, note_id: str):
        try:
            return service.delete_note(record_id, note_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.post("/{record_id}/generate-materials")
    async def prepare_youtube_materials(record_id: str, req: YouTubeMaterialsRequest):
        try:
            return service.prepare_learning_materials(
                record_id,
                generate_cards=req.generate_cards,
                card_count=req.card_count,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @router.post("/{record_id}/generate-flashcards")
    async def generate_youtube_flashcards(record_id: str, req: YouTubeFlashcardsRequest):
        try:
            cards = service.generate_flashcards(record_id, count=req.count)
            return {"cards": cards, "count": len(cards)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @router.post("/{record_id}/summarize")
    async def summarize_youtube_video(record_id: str):
        try:
            return service.generate_summary(record_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @router.post("/{record_id}/generate-quiz")
    async def generate_youtube_quiz(record_id: str, req: YouTubeQuizRequest):
        try:
            return service.generate_quiz(record_id, num_questions=req.num_questions)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    return router
