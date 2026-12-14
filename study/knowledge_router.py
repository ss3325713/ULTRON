"""Phase 7.6 Shared Knowledge Library FastAPI Router."""

import asyncio
import base64
import json
from typing import Any, List, Optional
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from study.knowledge import MAX_DOC_BYTES


class KnowledgeNoteCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=140)
    content: str = Field(min_length=1, max_length=250000)
    folder: str = Field(default="Notes", max_length=60)
    tags: List[str] = Field(default_factory=list)
    subject_id: Optional[int] = None
    goal_id: Optional[str] = Field(default=None, max_length=64)
    topic_text: str = Field(default="", max_length=90)


class KnowledgeUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=140)
    folder: Optional[str] = Field(default=None, max_length=60)
    tags: Optional[List[str]] = None
    subject_id: Optional[int] = None
    goal_id: Optional[str] = Field(default=None, max_length=64)


async def _read_bounded_bytes(request: Request, max_bytes: int) -> bytes:
    cl = request.headers.get("content-length")
    if cl:
        try:
            if int(cl) > max_bytes:
                raise HTTPException(status_code=413, detail="Document exceeds 10 MB upload limit.")
        except ValueError:
            pass
    buf = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise HTTPException(status_code=413, detail="Document exceeds 10 MB upload limit.")
    return bytes(buf)


def create_knowledge_router(*, require_auth_dep: Any, service: Any) -> APIRouter:
    router = APIRouter(
        prefix="/api/knowledge",
        tags=["knowledge_library"],
        dependencies=[Depends(require_auth_dep)],
    )

    @router.get("/documents")
    async def list_documents(
        folder: Optional[str] = Query(default=None, max_length=60),
        tag: Optional[str] = Query(default=None, max_length=40),
        q: Optional[str] = Query(default=None, max_length=120),
        subject_id: Optional[int] = Query(default=None),
        topic: Optional[str] = Query(default=None, max_length=90),
        limit: int = Query(default=100, ge=1, le=200),
    ):
        return {
            "documents": service.list_documents(
                folder=folder, tag=tag, q=q, subject_id=subject_id, topic=topic, limit=limit
            )
        }

    @router.post("/documents/upload")
    async def upload_document(request: Request):
        ct = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        filename = unquote(request.headers.get("x-document-filename") or "document.txt")
        title = unquote(request.headers.get("x-document-title") or "") or None
        folder = unquote(request.headers.get("x-document-folder") or "General")
        tags_raw = unquote(request.headers.get("x-document-tags") or "")
        subj_raw = request.headers.get("x-subject-id")
        subject_id = int(subj_raw) if subj_raw and subj_raw.isdigit() else None
        goal_id = request.headers.get("x-goal-id") or None
        topic_text = unquote(request.headers.get("x-topic-text") or "")

        if ct == "application/json":
            raw_json = await _read_bounded_bytes(request, int(MAX_DOC_BYTES * 1.4))
            try:
                body = json.loads(raw_json.decode("utf-8"))
                b64 = str(body.get("file_base64") or "").strip()
                if b64.startswith("data:") and "," in b64:
                    b64 = b64.split(",", 1)[1]
                raw_bytes = base64.b64decode(b64, validate=True)
                filename = str(body.get("filename") or filename)
                title = body.get("title") or title
                folder = str(body.get("folder") or folder)
                tags_raw = body.get("tags") if body.get("tags") is not None else tags_raw
                subject_id = body.get("subject_id", subject_id)
                goal_id = body.get("goal_id", goal_id)
                topic_text = str(body.get("topic_text") or topic_text)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid JSON document payload: {exc}")
        else:
            raw_bytes = await _read_bounded_bytes(request, MAX_DOC_BYTES)

        try:
            doc = await asyncio.to_thread(
                service.upload_document,
                raw_bytes=raw_bytes,
                filename=filename,
                title=title,
                folder=folder,
                tags=tags_raw,
                subject_id=subject_id,
                goal_id=goal_id,
                topic_text=topic_text,
            )
            return {"document": doc}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/documents/note")
    async def create_note_document(req: KnowledgeNoteCreateRequest):
        try:
            doc = await asyncio.to_thread(
                service.create_note_document,
                title=req.title,
                content=req.content,
                folder=req.folder,
                tags=req.tags,
                subject_id=req.subject_id,
                goal_id=req.goal_id,
                topic_text=req.topic_text,
            )
            return {"document": doc}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/search")
    async def search_knowledge(
        q: str = Query(..., min_length=1, max_length=200),
        folder: Optional[str] = Query(default=None, max_length=60),
        limit: int = Query(default=6, ge=1, le=12),
    ):
        hits = service.retrieve_relevant_chunks(q, limit=limit, folder=folder)
        return {"query": q, "results": hits}

    @router.get("/documents/{doc_id}")
    async def get_document(doc_id: str):
        doc = service.get_document(doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found.")
        return {"document": doc}

    @router.get("/documents/{doc_id}/view")
    async def view_document_inline(
        doc_id: str,
        page: Optional[int] = Query(default=None, ge=1, le=2000),
    ):
        resolved = service.get_download_path(doc_id)
        if not resolved:
            raise HTTPException(status_code=404, detail="Stored document file not found.")
        fp, doc = resolved
        safe_name = doc.get("original_filename") or f"document{doc.get('file_ext', '.txt')}"
        if doc.get("file_ext") == ".pdf" and page is not None:
            page_bytes = await asyncio.to_thread(service.get_pdf_page_bytes, doc_id, page)
            if not page_bytes:
                raise HTTPException(status_code=404, detail="PDF page not found.")
            return Response(
                content=page_bytes,
                media_type="application/pdf",
                headers={
                    "Content-Disposition": f'inline; filename="slide_{page}_{safe_name}"',
                    "X-Content-Type-Options": "nosniff",
                },
            )
        return FileResponse(
            path=str(fp),
            media_type=doc.get("mime_type") or "text/plain",
            headers={
                "Content-Disposition": f'inline; filename="{safe_name}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get("/documents/{doc_id}/download")
    async def download_document(doc_id: str):
        resolved = service.get_download_path(doc_id)
        if not resolved:
            raise HTTPException(status_code=404, detail="Stored document file not found.")
        fp, doc = resolved
        safe_name = doc.get("original_filename") or f"document{doc.get('file_ext', '.txt')}"
        return FileResponse(
            path=str(fp),
            media_type=doc.get("mime_type") or "application/octet-stream",
            filename=safe_name,
            headers={
                "Content-Disposition": f'attachment; filename="{safe_name}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.patch("/documents/{doc_id}")
    async def update_document(doc_id: str, req: KnowledgeUpdateRequest):
        doc = service.update_document(
            doc_id,
            title=req.title,
            folder=req.folder,
            tags=req.tags,
            subject_id=req.subject_id,
            goal_id=req.goal_id,
        )
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found.")
        return {"document": doc}

    @router.delete("/documents/{doc_id}")
    async def delete_document(doc_id: str):
        ok = service.delete_document(doc_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Document not found.")
        return {"deleted": True}

    return router
