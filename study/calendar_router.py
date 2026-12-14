"""Phase 8.0: Google Calendar FastAPI Router."""

import html
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field


class CalendarActionProposeRequest(BaseModel):
    action_type: str = Field(pattern="^(create|update|delete)$")
    event_id: Optional[str] = None
    title: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    location: Optional[str] = Field(default=None, max_length=300)
    start_iso: Optional[str] = Field(default=None, max_length=64)
    end_iso: Optional[str] = Field(default=None, max_length=64)
    all_day: Optional[bool] = False
    timezone: Optional[str] = Field(default=None, max_length=64)
    subject_id: Optional[int] = None
    study_block_id: Optional[int] = None


class ConflictResolveRequest(BaseModel):
    resolution: str = Field(pattern="^(keep_local|keep_google)$")


def create_calendar_router(*, require_auth_dep: Any, service: Any) -> APIRouter:
    router = APIRouter(prefix="/api/calendar", tags=["google_calendar"])

    @router.get("/status", dependencies=[Depends(require_auth_dep)])
    async def calendar_status():
        return service.get_status()

    @router.get("/oauth/url", dependencies=[Depends(require_auth_dep)])
    async def calendar_oauth_url(request: Request):
        try:
            base = str(request.base_url).rstrip("/")
            return service.build_oauth_url(request_base_url=base)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/oauth/callback")
    async def calendar_oauth_callback(
        request: Request,
        code: Optional[str] = None,
        state: Optional[str] = None,
        error: Optional[str] = None,
    ):
        if error:
            safe_err = html.escape(error)
            return HTMLResponse(
                f"<html><body><h3>Google Calendar connection cancelled</h3><p>{safe_err}</p>"
                "<script>if(window.opener){window.opener.postMessage({type:'ultron_calendar_oauth',ok:false},window.location.origin);}</script>"
                "</body></html>",
                status_code=400,
            )
        if not code or not state:
            raise HTTPException(status_code=400, detail="Missing OAuth code or state.")
        try:
            base = str(request.base_url).rstrip("/")
            status = service.exchange_oauth_code(code=code, state=state, request_base_url=base)
            safe_email = html.escape(status.get("account_email") or "Google Calendar")
            return HTMLResponse(
                "<html><body style='font-family:sans-serif;background:#0f172a;color:#e2e8f0;padding:2rem;'>"
                f"<h3>Connected: {safe_email}</h3>"
                "<p>You can close this window and return to ULTRON.</p>"
                "<script>if(window.opener){window.opener.postMessage({type:'ultron_calendar_oauth',ok:true},window.location.origin);}"
                "setTimeout(()=>window.close(),1200);</script></body></html>"
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/disconnect", dependencies=[Depends(require_auth_dep)])
    async def calendar_disconnect():
        return service.disconnect()

    @router.post("/sync", dependencies=[Depends(require_auth_dep)])
    async def calendar_sync():
        try:
            return service.sync_two_way()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/events", dependencies=[Depends(require_auth_dep)])
    async def calendar_events(
        start_date: Optional[str] = Query(default=None, max_length=16),
        end_date: Optional[str] = Query(default=None, max_length=16),
    ):
        return {"events": service.list_events(start_date=start_date, end_date=end_date)}

    @router.get("/availability", dependencies=[Depends(require_auth_dep)])
    async def calendar_availability(
        target_date: Optional[str] = Query(default=None, max_length=16),
        duration_min: int = Query(default=60, ge=15, le=480),
    ):
        return service.check_availability(target_date=target_date or "", duration_min=duration_min)

    @router.get("/actions/pending", dependencies=[Depends(require_auth_dep)])
    async def calendar_pending_actions():
        return {"actions": service.list_pending_actions()}

    @router.post("/actions/propose", dependencies=[Depends(require_auth_dep)])
    async def calendar_propose_action(req: CalendarActionProposeRequest):
        try:
            payload: Dict[str, Any] = req.model_dump(exclude={"action_type", "event_id"}, exclude_none=True)
            pending = service.propose_action(
                action_type=req.action_type,
                event_id=req.event_id,
                payload=payload,
            )
            return {"pending_action": pending, "requires_confirmation": True}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/actions/{action_id}/confirm", dependencies=[Depends(require_auth_dep)])
    async def calendar_confirm_action(action_id: str):
        try:
            return service.confirm_action(action_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/actions/{action_id}/cancel", dependencies=[Depends(require_auth_dep)])
    async def calendar_cancel_action(action_id: str):
        try:
            return service.cancel_action(action_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.post("/events/{event_id}/resolve-conflict", dependencies=[Depends(require_auth_dep)])
    async def calendar_resolve_conflict(event_id: str, req: ConflictResolveRequest):
        try:
            return {"event": service.resolve_conflict(event_id=event_id, resolution=req.resolution)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/sync-study-block/{block_id}", dependencies=[Depends(require_auth_dep)])
    async def calendar_sync_study_block(block_id: int):
        try:
            return {"event": service.sync_study_block_to_calendar(block_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    return router
