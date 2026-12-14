"""Phase 7.5 Assessment & Examination Centre FastAPI Router."""

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from memory.db_backend import DBIntegrityError


class AssessmentCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    assessment_type: str = Field(default="quiz", max_length=32)
    goal_id: Optional[str] = Field(default=None, max_length=64)
    node_id: Optional[str] = Field(default=None, max_length=64)
    subject_id: Optional[int] = None
    topic: str = Field(default="", max_length=120)
    difficulty: str = Field(default="medium", max_length=24)
    time_limit_min: Optional[int] = Field(default=None, ge=1, le=300)
    questions: List[Dict[str, Any]] = Field(default_factory=list)


class AssessmentGenerateRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=160)
    topic: str = Field(min_length=1, max_length=120)
    assessment_type: str = Field(default="quiz", max_length=32)
    question_count: int = Field(default=5, ge=1, le=20)
    question_format: str = Field(default="mixed", max_length=24)
    difficulty: str = Field(default="medium", max_length=24)
    time_limit_min: Optional[int] = Field(default=None, ge=1, le=300)
    goal_id: Optional[str] = Field(default=None, max_length=64)
    node_id: Optional[str] = Field(default=None, max_length=64)
    subject_id: Optional[int] = None


class AttemptSubmitRequest(BaseModel):
    answers: Dict[str, str] = Field(default_factory=dict)


class MistakeReattemptRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=160)
    limit: int = Field(default=10, ge=1, le=30)


def create_assessments_router(*, require_auth_dep: Any, service: Any) -> APIRouter:
    router = APIRouter(
        prefix="/api/study/assessments",
        tags=["assessments"],
        dependencies=[Depends(require_auth_dep)],
    )

    @router.get("")
    async def list_assessments(
        limit: int = Query(default=50, ge=1, le=200),
        node_id: Optional[str] = Query(default=None, max_length=64),
    ):
        return {"assessments": service.repo.list_assessments(limit=limit, node_id=node_id)}

    @router.post("")
    async def create_assessment(req: AssessmentCreateRequest):
        try:
            item = service.create_manual_assessment(
                title=req.title,
                questions=req.questions,
                assessment_type=req.assessment_type,
                goal_id=req.goal_id,
                node_id=req.node_id,
                subject_id=req.subject_id,
                topic=req.topic,
                difficulty=req.difficulty,
                time_limit_min=req.time_limit_min,
            )
            return {"assessment": item}
        except (ValueError, *DBIntegrityError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/generate")
    async def generate_assessment(req: AssessmentGenerateRequest):
        try:
            item = await asyncio.to_thread(
                service.generate_assessment,
                title=req.title,
                topic=req.topic,
                assessment_type=req.assessment_type,
                question_count=req.question_count,
                question_format=req.question_format,
                difficulty=req.difficulty,
                time_limit_min=req.time_limit_min,
                goal_id=req.goal_id,
                node_id=req.node_id,
                subject_id=req.subject_id,
            )
            return {"assessment": item}
        except (ValueError, *DBIntegrityError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/mistakes")
    async def list_mistakes(limit: int = Query(default=50, ge=1, le=200)):
        return {"mistakes": service.repo.list_assessment_mistakes(limit=limit)}

    @router.post("/reattempt-mistakes")
    async def reattempt_mistakes(req: Optional[MistakeReattemptRequest] = None):
        payload = req or MistakeReattemptRequest()
        try:
            item = service.create_mistake_reattempt(title=payload.title, limit=payload.limit)
            return {"assessment": item}
        except (ValueError, *DBIntegrityError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/attempts")
    async def list_recent_attempts(limit: int = Query(default=30, ge=1, le=100)):
        return {"attempts": service.repo.list_assessment_attempts(limit=limit)}

    @router.get("/attempts/{attempt_id}")
    async def get_attempt(attempt_id: str):
        attempt = service.repo.get_assessment_attempt(attempt_id)
        if not attempt:
            raise HTTPException(status_code=404, detail="Attempt not found.")
        responses = service.repo.list_attempt_responses(attempt_id)
        return {"attempt": attempt, "responses": responses}

    @router.post("/attempts/{attempt_id}/submit")
    async def submit_attempt(attempt_id: str, req: AttemptSubmitRequest):
        try:
            return await asyncio.to_thread(service.submit_attempt, attempt_id, req.answers)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except (ValueError, *DBIntegrityError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/{assessment_id}")
    async def get_assessment(assessment_id: str):
        item = service.repo.get_assessment(assessment_id)
        if not item:
            raise HTTPException(status_code=404, detail="Assessment not found.")
        attempts = service.repo.list_assessment_attempts(assessment_id=assessment_id)
        return {"assessment": item, "attempts": attempts}

    @router.delete("/{assessment_id}")
    async def delete_assessment(assessment_id: str):
        ok = service.repo.delete_assessment(assessment_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Assessment not found.")
        return {"deleted": True}

    @router.post("/{assessment_id}/attempts")
    async def start_attempt(assessment_id: str):
        try:
            return service.start_attempt(assessment_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except (ValueError, *DBIntegrityError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/{assessment_id}/attempts")
    async def list_assessment_attempts(assessment_id: str, limit: int = Query(default=30, ge=1, le=100)):
        item = service.repo.get_assessment(assessment_id)
        if not item:
            raise HTTPException(status_code=404, detail="Assessment not found.")
        return {"attempts": service.repo.list_assessment_attempts(assessment_id=assessment_id, limit=limit)}

    return router
