"""Phase 7.7 Intelligent Planner & Reminders FastAPI Router."""

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field


class ProposalGenerateRequest(BaseModel):
    plan_date: str = Field(min_length=8, max_length=16)
    available_minutes: int = Field(default=150, ge=25, le=480)
    start_hhmm: str = Field(default="09:00", max_length=8)


class ReminderCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    remind_at: str = Field(min_length=10, max_length=40)
    message: str = Field(default="", max_length=300)
    repeat_rule: str = Field(default="none", max_length=16)


class ReminderUpdateRequest(BaseModel):
    enabled: Optional[bool] = None
    status: Optional[str] = Field(default=None, max_length=20)
    title: Optional[str] = Field(default=None, max_length=120)


def create_planner_automation_router(*, require_auth_dep: Any, service: Any) -> APIRouter:
    router = APIRouter(
        prefix="/api/study/automation",
        tags=["planner_automation"],
        dependencies=[Depends(require_auth_dep)],
    )

    @router.get("/proposals")
    async def list_proposals(limit: int = Query(default=20, ge=1, le=50)):
        return {"proposals": service.list_proposals(limit=limit)}

    @router.post("/proposals/generate")
    async def generate_proposal(req: ProposalGenerateRequest):
        try:
            return {
                "proposal": service.propose_schedule_diff(
                    plan_date=req.plan_date,
                    available_minutes=req.available_minutes,
                    start_hhmm=req.start_hhmm,
                )
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/proposals/{proposal_id}/apply")
    async def apply_proposal(proposal_id: str):
        try:
            return service.apply_proposal(proposal_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/proposals/{proposal_id}/undo")
    async def undo_proposal(proposal_id: str):
        try:
            return service.undo_proposal(proposal_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/proposals/{proposal_id}/dismiss")
    async def dismiss_proposal(proposal_id: str):
        try:
            return {"proposal": service.dismiss_proposal(proposal_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.get("/reminders")
    async def list_reminders():
        return {"reminders": service.list_reminders()}

    @router.post("/reminders")
    async def create_reminder(req: ReminderCreateRequest):
        try:
            return {
                "reminder": service.create_reminder(
                    title=req.title,
                    remind_at=req.remind_at,
                    message=req.message,
                    repeat_rule=req.repeat_rule,
                )
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.patch("/reminders/{reminder_id}")
    async def update_reminder(reminder_id: str, req: ReminderUpdateRequest):
        item = service.update_reminder(
            reminder_id,
            enabled=req.enabled,
            status=req.status,
            title=req.title,
        )
        if not item:
            raise HTTPException(status_code=404, detail="Reminder not found.")
        return {"reminder": item}

    @router.delete("/reminders/{reminder_id}")
    async def delete_reminder(reminder_id: str):
        ok = service.delete_reminder(reminder_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Reminder not found.")
        return {"deleted": True}

    @router.post("/reminders/check")
    async def check_due_reminders():
        return {"due": service.check_due_reminders()}

    return router
