"""Phase 8.1: YouTube Learning Integration FastAPI Router."""

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field


class YouTubeAddRequest(BaseModel):
    url: str = Field(min_length=5, max_length=500)
    subject_id: Optional[int] = None
    chapter_node_id: Optional[str] = None
    topic_node_id: Optional[str] = None
    subtopic_text: str = Field(default="", max_length=200)


class YouTubeUpdateRequest(BaseModel):
    subject_id: Optional[int] = None
    chapter_node_id: Optional[str] = None
    topic_node_id: Optional[str] = None
    new_topic_title: Optional[str] = Field(default=None, max_length=120)
    goal_id: Optional[str] = Field(default=None, max_length=80)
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


class YouTubeNoteCreateRequest(BaseModel):
    timestamp_sec: int = Field(default=0, ge=0)
    content: str = Field(min_length=1, max_length=2000)
    topic_node_id: Optional[str] = None


class YouTubeQuizRequest(BaseModel):
    num_questions: int = Field(default=3, ge=1, le=10)


def create_youtube_router(*, require_auth_dep: Any, service: Any) -> APIRouter:
    router = APIRouter(
        prefix="/api/study/youtube",
        tags=["youtube_learning"],
        dependencies=[Depends(require_auth_dep)],
    )

    @router.get("")
    async def list_youtube_videos(
        subject_id: Optional[int] = Query(default=None),
        topic_node_id: Optional[str] = Query(default=None),
        completion_status: Optional[str] = Query(default=None),
        search: Optional[str] = Query(default=None, max_length=120),
    ):
        return {
            "videos": service.list_videos(
                subject_id=subject_id,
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
                subject_id=req.subject_id,
                chapter_node_id=req.chapter_node_id,
                topic_node_id=req.topic_node_id,
                subtopic_text=req.subtopic_text,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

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
