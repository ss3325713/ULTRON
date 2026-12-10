"""Persistent single-user conversation store and authenticated HTTP API.

Conversation data is scoped to the one authenticated ULTRON identity. The owner key
is supplied by the server and is never accepted from a client request.
"""

import json
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from memory.db import MemoryDB

OWNER_KEY = "primary"
VALID_STATUSES = {"generating", "completed", "interrupted", "failed"}


class ConversationStore:
    def __init__(self, db: MemoryDB):
        self.db = db

    def _connect(self):
        return self.db._get_connection()

    @staticmethod
    def _dict(row: Any) -> Dict[str, Any]:
        result = dict(row)
        if "metadata_json" in result:
            try:
                result["metadata"] = json.loads(result.pop("metadata_json") or "{}")
            except (TypeError, ValueError):
                result["metadata"] = {}
                result.pop("metadata_json", None)
        return result

    def create(self, surface: str, title: str = "New conversation") -> Dict[str, Any]:
        if surface not in ("main", "study"):
            raise ValueError("surface must be 'main' or 'study'")
        clean_title = " ".join((title or "New conversation").split())[:120] or "New conversation"
        now = time.time()
        conversation_id = str(uuid.uuid4())
        conn = self._connect()
        try:
            conn.execute(
                """INSERT INTO conversations
                   (id, owner_key, surface, title, created_at, updated_at, last_message_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (conversation_id, OWNER_KEY, surface, clean_title, now, now, now),
            )
            conn.commit()
            return self.get(conversation_id)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get(self, conversation_id: str) -> Dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                """SELECT id, surface, title, pinned, archived, created_at, updated_at,
                          last_message_at, last_seq
                   FROM conversations WHERE owner_key = ? AND id = ? AND deleted_at IS NULL""",
                (OWNER_KEY, conversation_id),
            ).fetchone()
            if row is None:
                raise KeyError("Conversation not found")
            return dict(row)
        finally:
            conn.close()

    def list(self, surface: Optional[str], include_archived: bool, limit: int,
             before_updated_at: Optional[float] = None, before_id: Optional[str] = None,
             query: Optional[str] = None, before_pinned: Optional[bool] = None) -> List[Dict[str, Any]]:
        if surface not in (None, "main", "study"):
            raise ValueError("surface must be 'main' or 'study'")
        where = ["owner_key = ?", "deleted_at IS NULL"]
        args: List[Any] = [OWNER_KEY]
        if surface:
            where.append("surface = ?")
            args.append(surface)
        if not include_archived:
            where.append("archived = 0")
        if before_updated_at is not None and before_id and before_pinned is not None:
            where.append("(pinned < ? OR (pinned = ? AND (updated_at < ? OR (updated_at = ? AND id < ?))))")
            args.extend([int(before_pinned), int(before_pinned), before_updated_at, before_updated_at, before_id])
        clean_query = " ".join((query or "").split())[:120]
        if clean_query:
            where.append("(LOWER(c.title) LIKE LOWER(?) OR EXISTS (SELECT 1 FROM conversation_messages m WHERE m.conversation_id = c.id AND LOWER(m.content) LIKE LOWER(?)))")
            pattern = f"%{clean_query}%"
            args.extend([pattern, pattern])
        args.append(limit)
        conn = self._connect()
        try:
            rows = conn.execute(
                f"""SELECT c.id, c.surface, c.title, c.pinned, c.archived, c.created_at,
                           c.updated_at, c.last_message_at, c.last_seq,
                           (SELECT COUNT(*) FROM conversation_messages m WHERE m.conversation_id = c.id) AS message_count
                    FROM conversations c WHERE {' AND '.join('c.' + x if x.split()[0] in ('owner_key', 'deleted_at', 'surface', 'archived') else x for x in where)}
                    ORDER BY c.pinned DESC, c.updated_at DESC, c.id DESC LIMIT ?""",
                args,
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def get_messages(self, conversation_id: str, limit: int,
                     before_seq: Optional[int] = None) -> Dict[str, Any]:
        self.get(conversation_id)
        conn = self._connect()
        try:
            stale_before = time.time() - 900
            conn.execute(
                """UPDATE conversation_messages SET status = 'interrupted', updated_at = ?
                   WHERE conversation_id = ? AND role = 'assistant' AND status = 'generating' AND updated_at < ?""",
                (time.time(), conversation_id, stale_before),
            )
            conn.commit()
            where = "conversation_id = ?"
            args: List[Any] = [conversation_id]
            if before_seq is not None:
                where += " AND seq < ?"
                args.append(before_seq)
            args.append(limit + 1)
            rows = conn.execute(
                f"""SELECT id, conversation_id, turn_id, seq, role, content, status,
                           idempotency_key, metadata_json, created_at, updated_at
                    FROM conversation_messages WHERE {where} ORDER BY seq DESC LIMIT ?""",
                args,
            ).fetchall()
            has_more = len(rows) > limit
            selected = list(reversed(rows[:limit]))
            messages = [self._dict(row) for row in selected]
            return {
                "messages": messages,
                "has_more": has_more,
                "before_seq": messages[0]["seq"] if has_more and messages else None,
            }
        finally:
            conn.close()

    def begin_turn(self, conversation_id: str, content: str, idempotency_key: str,
                   metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        clean_content = (content or "").strip()
        clean_key = (idempotency_key or "").strip()
        if not clean_content:
            raise ValueError("Message content is required")
        if len(clean_content) > 40000:
            raise ValueError("Message is too long (maximum 40000 characters)")
        if not clean_key or len(clean_key) > 120:
            raise ValueError("A client idempotency key (1-120 characters) is required")
        metadata_json = json.dumps(metadata if isinstance(metadata, dict) else {}, ensure_ascii=False)
        if len(metadata_json) > 8000:
            raise ValueError("Message metadata is too large")
        now = time.time()
        conn = self._connect()
        try:
            conversation = conn.execute(
                """SELECT id, title, archived FROM conversations
                   WHERE owner_key = ? AND id = ? AND deleted_at IS NULL""",
                (OWNER_KEY, conversation_id),
            ).fetchone()
            if conversation is None:
                raise KeyError("Conversation not found")
            if conversation["archived"]:
                raise ValueError("Restore this conversation before continuing it")
            existing = conn.execute(
                """SELECT turn_id FROM conversation_messages
                   WHERE conversation_id = ? AND role = 'user' AND idempotency_key = ?""",
                (conversation_id, clean_key),
            ).fetchone()
            if existing:
                turn_id = existing["turn_id"]
                rows = conn.execute(
                    """SELECT id, conversation_id, turn_id, seq, role, content, status,
                              idempotency_key, metadata_json, created_at, updated_at
                       FROM conversation_messages WHERE conversation_id = ? AND turn_id = ? ORDER BY seq""",
                    (conversation_id, turn_id),
                ).fetchall()
                conn.commit()
                return {"duplicate": True, "messages": [self._dict(row) for row in rows]}

            conn.execute(
                "UPDATE conversations SET last_seq = last_seq + 2 WHERE owner_key = ? AND id = ?",
                (OWNER_KEY, conversation_id),
            )
            last_seq = int(conn.execute(
                "SELECT last_seq FROM conversations WHERE owner_key = ? AND id = ?",
                (OWNER_KEY, conversation_id),
            ).fetchone()[0])
            user_seq = last_seq - 1
            turn_id = str(uuid.uuid4())
            user_id = str(uuid.uuid4())
            assistant_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO conversation_messages
                   (id, conversation_id, turn_id, seq, role, content, status, idempotency_key,
                    metadata_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 'user', ?, 'saved', ?, ?, ?, ?)""",
                (user_id, conversation_id, turn_id, user_seq, clean_content, clean_key, metadata_json, now, now),
            )
            conn.execute(
                """INSERT INTO conversation_messages
                   (id, conversation_id, turn_id, seq, role, content, status,
                    metadata_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 'assistant', '', 'saved', '{}', ?, ?)""",
                (assistant_id, conversation_id, turn_id, user_seq + 1, now, now),
            )
            title = str(conversation["title"] or "New conversation")
            if title == "New conversation":
                title = " ".join(clean_content.split())[:80] or title
            conn.execute(
                """UPDATE conversations SET title = ?, updated_at = ?, last_message_at = ?, last_seq = ?
                   WHERE owner_key = ? AND id = ?""",
                (title, now, now, user_seq + 1, OWNER_KEY, conversation_id),
            )
            rows = conn.execute(
                """SELECT id, conversation_id, turn_id, seq, role, content, status,
                          idempotency_key, metadata_json, created_at, updated_at
                   FROM conversation_messages WHERE conversation_id = ? AND turn_id = ? ORDER BY seq""",
                (conversation_id, turn_id),
            ).fetchall()
            conn.commit()
            return {"duplicate": False, "messages": [self._dict(row) for row in rows]}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def update_assistant(self, conversation_id: str, message_id: str,
                         content: str, status: str) -> Dict[str, Any]:
        self.get(conversation_id)
        if status not in VALID_STATUSES:
            raise ValueError("Invalid assistant response status")
        if len(content or "") > 200000:
            raise ValueError("Assistant response is too long")
        now = time.time()
        conn = self._connect()
        try:
            row = conn.execute(
                """SELECT id, status FROM conversation_messages
                   WHERE id = ? AND conversation_id = ? AND role = 'assistant'""",
                (message_id, conversation_id),
            ).fetchone()
            if row is None:
                raise KeyError("Assistant message not found")
            current = row["status"]
            allowed = {
                "saved": {"generating", "interrupted", "failed"},
                "generating": {"generating", "completed", "interrupted", "failed"},
                "interrupted": {"generating", "interrupted", "failed"},
                "failed": {"generating", "failed"},
                "completed": {"completed"},
            }
            if status not in allowed.get(current, set()):
                raise ValueError(f"Invalid message transition: {current} to {status}")
            conn.execute(
                "UPDATE conversation_messages SET content = ?, status = ?, updated_at = ? WHERE id = ?",
                (content or "", status, now, message_id),
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ?, last_message_at = ? WHERE owner_key = ? AND id = ?",
                (now, now, OWNER_KEY, conversation_id),
            )
            result = conn.execute(
                """SELECT id, conversation_id, turn_id, seq, role, content, status,
                          idempotency_key, metadata_json, created_at, updated_at
                   FROM conversation_messages WHERE id = ?""",
                (message_id,),
            ).fetchone()
            conn.commit()
            return self._dict(result)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def validate_turn(self, conversation_id: str, user_message_id: str,
                      assistant_message_id: str) -> Dict[str, Any]:
        self.get(conversation_id)
        conn = self._connect()
        try:
            rows = conn.execute(
                """SELECT id, conversation_id, turn_id, seq, role, content, status,
                          idempotency_key, metadata_json, created_at, updated_at
                   FROM conversation_messages
                   WHERE conversation_id = ? AND id IN (?, ?) ORDER BY seq""",
                (conversation_id, user_message_id, assistant_message_id),
            ).fetchall()
            if len(rows) != 2 or rows[0]["role"] != "user" or rows[1]["role"] != "assistant":
                raise KeyError("Conversation turn not found")
            if rows[0]["turn_id"] != rows[1]["turn_id"]:
                raise ValueError("Messages do not belong to the same turn")
            return {"user": self._dict(rows[0]), "assistant": self._dict(rows[1])}
        finally:
            conn.close()

    def claim_generation(self, conversation_id: str, message_id: str) -> bool:
        self.get(conversation_id)
        conn = self._connect()
        try:
            cur = conn.execute(
                """UPDATE conversation_messages SET status = 'generating', content = '', updated_at = ?
                   WHERE id = ? AND conversation_id = ? AND role = 'assistant'
                     AND status IN ('saved', 'interrupted', 'failed')""",
                (time.time(), message_id, conversation_id),
            )
            claimed = cur.rowcount == 1
            conn.commit()
            return claimed
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def context_before(self, conversation_id: str, seq: int, limit: int = 12) -> List[Dict[str, str]]:
        page = self.get_messages(conversation_id, limit, before_seq=seq)
        return [{"role": row["role"], "content": row["content"]}
                for row in page["messages"]
                if (row["role"] == "user" or row["status"] == "completed") and row["content"].strip()]

    def update_metadata(self, conversation_id: str, *, title: Optional[str] = None,
                        pinned: Optional[bool] = None, archived: Optional[bool] = None) -> Dict[str, Any]:
        self.get(conversation_id)
        updates: List[str] = []
        args: List[Any] = []
        if title is not None:
            clean_title = " ".join(title.split())[:120]
            if not clean_title:
                raise ValueError("Conversation title cannot be empty")
            updates.append("title = ?")
            args.append(clean_title)
        if pinned is not None:
            updates.append("pinned = ?")
            args.append(int(pinned))
        if archived is not None:
            updates.append("archived = ?")
            args.append(int(archived))
        if not updates:
            return self.get(conversation_id)
        now = time.time()
        updates.append("updated_at = ?")
        args.extend([now, OWNER_KEY, conversation_id])
        conn = self._connect()
        try:
            conn.execute(
                f"UPDATE conversations SET {', '.join(updates)} WHERE owner_key = ? AND id = ? AND deleted_at IS NULL",
                args,
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self.get(conversation_id)

    def soft_delete(self, conversation_id: str, deleted: bool = True) -> Dict[str, Any]:
        now = time.time()
        conn = self._connect()
        try:
            exists = conn.execute(
                "SELECT id, surface FROM conversations WHERE owner_key = ? AND id = ?",
                (OWNER_KEY, conversation_id),
            ).fetchone()
            if exists is None:
                raise KeyError("Conversation not found")
            conn.execute(
                """UPDATE conversations SET deleted_at = ?, updated_at = ?
                   WHERE owner_key = ? AND id = ?""",
                (now if deleted else None, now, OWNER_KEY, conversation_id),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {"id": conversation_id, "surface": exists["surface"], "deleted": deleted, "restorable": True}


class ConversationCreateRequest(BaseModel):
    surface: str = Field(pattern=r"^(main|study)$")
    title: str = Field(default="New conversation", max_length=120)


class ConversationUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=120)
    pinned: Optional[bool] = None
    archived: Optional[bool] = None


class ConversationTurnRequest(BaseModel):
    content: str = Field(min_length=1, max_length=40000)
    idempotency_key: str = Field(min_length=1, max_length=120)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class AssistantUpdateRequest(BaseModel):
    content: str = Field(default="", max_length=200000)
    status: str


def create_conversation_router(*, require_auth_dep, store: ConversationStore, notify=None):
    router = APIRouter(prefix="/api/conversations", tags=["conversations"],
                       dependencies=[Depends(require_auth_dep)])

    def notify_change(conversation_id: str, surface: Optional[str] = None):
        if notify is None:
            return
        try:
            conversation = store.get(conversation_id) if surface is None else {"surface": surface}
            notify({"type": "conversation_changed", "conversation_id": conversation_id,
                    "surface": conversation["surface"]})
        except Exception:
            pass

    @router.post("")
    async def create_conversation(req: ConversationCreateRequest):
        try:
            result = store.create(req.surface, req.title)
            notify_change(result["id"])
            return result
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("")
    async def list_conversations(
        surface: Optional[str] = Query(default=None),
        include_archived: bool = Query(default=False),
        limit: int = Query(default=30, ge=1, le=100),
        before_updated_at: Optional[float] = Query(default=None, ge=0),
        before_id: Optional[str] = Query(default=None, max_length=64),
        before_pinned: Optional[bool] = Query(default=None),
        q: Optional[str] = Query(default=None, max_length=120),
    ):
        try:
            rows = store.list(surface, include_archived, limit + 1, before_updated_at, before_id, q, before_pinned)
            has_more = len(rows) > limit
            conversations = rows[:limit]
            cursor = None
            if has_more and conversations:
                last = conversations[-1]
                cursor = {
                    "before_updated_at": last["updated_at"],
                    "before_id": last["id"],
                    "before_pinned": bool(last["pinned"]),
                }
            return {"conversations": conversations, "has_more": has_more, "next_cursor": cursor}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/{conversation_id}/messages")
    async def get_messages(
        conversation_id: str,
        limit: int = Query(default=50, ge=1, le=100),
        before_seq: Optional[int] = Query(default=None, ge=1),
    ):
        try:
            return store.get_messages(conversation_id, limit, before_seq)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.post("/{conversation_id}/turns")
    async def begin_turn(conversation_id: str, req: ConversationTurnRequest):
        try:
            result = store.begin_turn(conversation_id, req.content, req.idempotency_key, req.metadata)
            if not result.get("duplicate"):
                notify_change(conversation_id)
            return result
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.patch("/{conversation_id}/messages/{message_id}")
    async def update_assistant_message(conversation_id: str, message_id: str, req: AssistantUpdateRequest):
        try:
            result = store.update_assistant(conversation_id, message_id, req.content, req.status)
            notify_change(conversation_id)
            return result
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.patch("/{conversation_id}")
    async def update_conversation(conversation_id: str, req: ConversationUpdateRequest):
        try:
            result = store.update_metadata(conversation_id, title=req.title, pinned=req.pinned, archived=req.archived)
            notify_change(conversation_id)
            return result
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.delete("/{conversation_id}")
    async def delete_conversation(conversation_id: str):
        try:
            result = store.soft_delete(conversation_id, True)
            notify_change(conversation_id, result.get("surface"))
            return result
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.post("/{conversation_id}/restore")
    async def restore_conversation(conversation_id: str):
        try:
            result = store.soft_delete(conversation_id, False)
            notify_change(conversation_id, result.get("surface"))
            return result
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    return router
