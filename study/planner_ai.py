"""Phase 7.7 Intelligent Planner & User-Controlled Automation Service.

Provides:
- Non-destructive schedule diff proposals (never overwrites existing blocks or deletes tasks)
- Apply & Undo support using stored undo_snapshot_json block IDs
- Durable user-controlled study reminders with repeat rules ('none', 'daily', 'weekdays')
"""

import json
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from config import APP_TIMEZONE


def _hhmm_to_min(hhmm: str) -> int:
    try:
        parts = (hhmm or "09:00").strip().split(":")
        return max(0, min(23 * 60 + 59, int(parts[0]) * 60 + int(parts[1])))
    except Exception:
        return 9 * 60


def _min_to_hhmm(mins: int) -> str:
    m = max(0, min(23 * 60 + 59, int(mins)))
    return f"{m // 60:02d}:{m % 60:02d}"


def _parse_remind_at(remind_at: str) -> Tuple[str, float]:
    clean = (remind_at or "").strip()
    if not clean:
        raise ValueError("Reminder date/time is required.")
    tz = ZoneInfo(APP_TIMEZONE)
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(clean, fmt).replace(tzinfo=tz)
            return dt.strftime("%Y-%m-%d %H:%M"), dt.timestamp()
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M"), dt.timestamp()
    except Exception as exc:
        raise ValueError("Invalid remind_at format; use YYYY-MM-DD HH:MM or ISO format.") from exc


class IntelligentPlannerService:
    def __init__(self, *, repo):
        self.repo = repo

    def _decode_proposal(self, row: Any) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["diff"] = json.loads(d.get("diff_json") or "[]")
        except Exception:
            d["diff"] = []
        try:
            d["undo_snapshot"] = json.loads(d.get("undo_snapshot_json") or "[]")
        except Exception:
            d["undo_snapshot"] = []
        return d

    def propose_schedule_diff(
        self,
        *,
        plan_date: str,
        available_minutes: int = 150,
        start_hhmm: str = "09:00",
    ) -> Dict[str, Any]:
        clean_date = (plan_date or "").strip()
        if not clean_date:
            raise ValueError("plan_date is required (YYYY-MM-DD).")

        existing_blocks = self.repo.list_plan_blocks(plan_date=clean_date)
        occupied: List[Tuple[int, int]] = []
        for b in existing_blocks:
            s = _hhmm_to_min(b.get("start_hhmm", "09:00"))
            e = s + max(5, int(b.get("duration_min") or 50))
            occupied.append((s, e))

        def find_next_slot(cursor_min: int, duration_min: int) -> Optional[int]:
            cur = cursor_min
            while cur + duration_min <= 22 * 60 + 30:
                conflict = False
                for os_min, oe_min in occupied:
                    if not (cur + duration_min <= os_min or cur >= oe_min):
                        cur = oe_min + 10
                        conflict = True
                        break
                if not conflict:
                    return cur
            return None

        candidates: List[Dict[str, Any]] = []
        # 1. Pending tasks (preserve tasks, propose schedule blocks linked to them)
        pending_tasks = [t for t in self.repo.list_tasks() if t.get("status") != "done"]
        for t in pending_tasks[:4]:
            est_blocks = max(1, min(2, int(t.get("estimated_pomodoros") or 1)))
            dur = 50 if est_blocks >= 2 else 30
            candidates.append({
                "title": t["title"],
                "duration_min": dur,
                "subject_id": t.get("subject_id"),
                "task_id": t.get("id"),
                "reason": f"Pending P{t.get('priority', 2)} task" + (f" (due {t['due_date']})" if t.get("due_date") else ""),
            })

        # 2. Due flashcards
        due_cards = self.repo.db.count_due_flashcards()
        if due_cards > 0:
            candidates.append({
                "title": f"Spaced Flashcard Review ({due_cards} due)",
                "duration_min": 25,
                "subject_id": None,
                "task_id": None,
                "reason": f"{due_cards} flashcard(s) due for active recall",
            })

        # 3. Topics marked revision_needed
        topics = self.repo.list_topics_with_stats()
        for tp in topics:
            if tp.get("status") == "revision_needed":
                candidates.append({
                    "title": f"Revise: {tp['topic']}",
                    "duration_min": 40,
                    "subject_id": tp.get("subject_id"),
                    "task_id": None,
                    "reason": "Topic marked Needs Revision",
                })
                if len(candidates) >= 6:
                    break

        if not candidates:
            candidates.append({
                "title": "Deep Focus & Practice Block",
                "duration_min": 50,
                "subject_id": None,
                "task_id": None,
                "reason": "General structured focus block",
            })

        budget = max(25, min(480, int(available_minutes)))
        cursor = _hhmm_to_min(start_hhmm)
        diff_items: List[Dict[str, Any]] = []
        used_min = 0

        for cand in candidates:
            if used_min + cand["duration_min"] > budget and diff_items:
                break
            slot_start = find_next_slot(cursor, cand["duration_min"])
            if slot_start is None:
                break
            occupied.append((slot_start, slot_start + cand["duration_min"]))
            cursor = slot_start + cand["duration_min"] + 10
            used_min += cand["duration_min"]
            diff_items.append({
                "action": "add",
                "plan_date": clean_date,
                "start_hhmm": _min_to_hhmm(slot_start),
                "duration_min": cand["duration_min"],
                "title": cand["title"],
                "subject_id": cand.get("subject_id"),
                "task_id": cand.get("task_id"),
                "reason": cand["reason"],
            })

        pid = uuid.uuid4().hex
        now = time.time()
        rationale = (
            f"Proposed {len(diff_items)} non-overlapping block(s) ({used_min} min) for {clean_date}; "
            f"{len(existing_blocks)} existing block(s) and all tasks preserved."
        )
        with self.repo._connect() as conn:
            conn.execute(
                """INSERT INTO planner_proposals
                   (id, owner_key, plan_date, title, rationale, diff_json, undo_snapshot_json, status, created_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, '[]', 'proposed', ?)""",
                (pid, clean_date, f"Smart Schedule for {clean_date}", rationale, json.dumps(diff_items), now),
            )
            r = conn.execute("SELECT * FROM planner_proposals WHERE id = ?", (pid,)).fetchone()
        return self._decode_proposal(r)

    def list_proposals(self, limit: int = 20) -> List[Dict[str, Any]]:
        lim = max(1, min(50, int(limit)))
        with self.repo._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM planner_proposals WHERE owner_key = 'primary' ORDER BY created_at DESC LIMIT ?",
                (lim,),
            ).fetchall()
        return [self._decode_proposal(r) for r in rows]

    def apply_proposal(self, proposal_id: str) -> Dict[str, Any]:
        with self.repo._connect() as conn:
            row = conn.execute(
                "SELECT * FROM planner_proposals WHERE id = ? AND owner_key = 'primary'",
                (proposal_id,),
            ).fetchone()
        if not row:
            raise KeyError(f"Proposal '{proposal_id}' not found.")
        prop = self._decode_proposal(row)
        if prop["status"] == "applied":
            raise ValueError("Proposal is already applied.")

        created_ids: List[int] = []
        created_blocks: List[Dict[str, Any]] = []
        for item in prop["diff"]:
            if item.get("action") != "add":
                continue
            blk = self.repo.create_plan_block(
                plan_date=item["plan_date"],
                title=item["title"],
                start_hhmm=item["start_hhmm"],
                duration_min=item["duration_min"],
                subject_id=item.get("subject_id"),
                task_id=item.get("task_id"),
            )
            created_ids.append(int(blk["id"]))
            created_blocks.append(blk)

        now = time.time()
        with self.repo._connect() as conn:
            conn.execute(
                """UPDATE planner_proposals
                   SET status = 'applied', undo_snapshot_json = ?, applied_at = ?
                   WHERE id = ? AND owner_key = 'primary'""",
                (json.dumps(created_ids), now, proposal_id),
            )
            r = conn.execute("SELECT * FROM planner_proposals WHERE id = ?", (proposal_id,)).fetchone()
        return {"proposal": self._decode_proposal(r), "created_blocks": created_blocks}

    def undo_proposal(self, proposal_id: str) -> Dict[str, Any]:
        with self.repo._connect() as conn:
            row = conn.execute(
                "SELECT * FROM planner_proposals WHERE id = ? AND owner_key = 'primary'",
                (proposal_id,),
            ).fetchone()
        if not row:
            raise KeyError(f"Proposal '{proposal_id}' not found.")
        prop = self._decode_proposal(row)
        if prop["status"] != "applied":
            raise ValueError("Only an applied proposal can be undone.")

        removed_count = 0
        for bid in prop["undo_snapshot"]:
            if self.repo.delete_plan_block(int(bid)):
                removed_count += 1

        now = time.time()
        with self.repo._connect() as conn:
            conn.execute(
                """UPDATE planner_proposals
                   SET status = 'undone', undone_at = ?
                   WHERE id = ? AND owner_key = 'primary'""",
                (now, proposal_id),
            )
            r = conn.execute("SELECT * FROM planner_proposals WHERE id = ?", (proposal_id,)).fetchone()
        return {"proposal": self._decode_proposal(r), "removed_count": removed_count}

    def dismiss_proposal(self, proposal_id: str) -> Dict[str, Any]:
        with self.repo._connect() as conn:
            cur = conn.execute(
                "UPDATE planner_proposals SET status = 'dismissed' WHERE id = ? AND owner_key = 'primary'",
                (proposal_id,),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Proposal '{proposal_id}' not found.")
            r = conn.execute("SELECT * FROM planner_proposals WHERE id = ?", (proposal_id,)).fetchone()
        return self._decode_proposal(r)

    # ==================== User-Controlled Reminders ====================
    def create_reminder(
        self,
        *,
        title: str,
        remind_at: str,
        message: str = "",
        repeat_rule: str = "none",
    ) -> Dict[str, Any]:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Reminder title is required.")
        rep = repeat_rule if repeat_rule in ("none", "daily", "weekdays") else "none"
        fmt_time, epoch = _parse_remind_at(remind_at)
        rid = uuid.uuid4().hex
        now = time.time()
        with self.repo._connect() as conn:
            conn.execute(
                """INSERT INTO study_reminders
                   (id, owner_key, title, message, remind_at, remind_epoch, repeat_rule,
                    enabled, status, created_at, updated_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, 1, 'scheduled', ?, ?)""",
                (rid, clean_title[:120], (message or "").strip()[:300], fmt_time, epoch, rep, now, now),
            )
            r = conn.execute("SELECT * FROM study_reminders WHERE id = ?", (rid,)).fetchone()
        return dict(r)

    def list_reminders(self) -> List[Dict[str, Any]]:
        with self.repo._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM study_reminders WHERE owner_key = 'primary' ORDER BY remind_epoch ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def update_reminder(
        self,
        reminder_id: str,
        *,
        enabled: Optional[bool] = None,
        status: Optional[str] = None,
        title: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        fields: List[str] = []
        vals: List[Any] = []
        if enabled is not None:
            fields.append("enabled = ?")
            vals.append(1 if enabled else 0)
        if status in ("scheduled", "triggered", "dismissed"):
            fields.append("status = ?")
            vals.append(status)
        if title is not None and title.strip():
            fields.append("title = ?")
            vals.append(title.strip()[:120])
        if not fields:
            with self.repo._connect() as conn:
                r = conn.execute("SELECT * FROM study_reminders WHERE id = ? AND owner_key = 'primary'", (reminder_id,)).fetchone()
                return dict(r) if r else None
        fields.append("updated_at = ?")
        vals.append(time.time())
        vals.append(reminder_id)
        with self.repo._connect() as conn:
            cur = conn.execute(
                f"UPDATE study_reminders SET {', '.join(fields)} WHERE id = ? AND owner_key = 'primary'",
                vals,
            )
            if cur.rowcount == 0:
                return None
            r = conn.execute("SELECT * FROM study_reminders WHERE id = ?", (reminder_id,)).fetchone()
        return dict(r)

    def delete_reminder(self, reminder_id: str) -> bool:
        with self.repo._connect() as conn:
            cur = conn.execute(
                "DELETE FROM study_reminders WHERE id = ? AND owner_key = 'primary'",
                (reminder_id,),
            )
            return cur.rowcount > 0

    def check_due_reminders(self, now_epoch: Optional[float] = None) -> List[Dict[str, Any]]:
        now = float(now_epoch if now_epoch is not None else time.time())
        tz = ZoneInfo(APP_TIMEZONE)
        with self.repo._connect() as conn:
            due = conn.execute(
                """SELECT * FROM study_reminders
                   WHERE owner_key = 'primary' AND enabled = 1 AND status = 'scheduled' AND remind_epoch <= ?
                   ORDER BY remind_epoch ASC""",
                (now,),
            ).fetchall()
            triggered: List[Dict[str, Any]] = []
            for r in due:
                d = dict(r)
                triggered.append(d)
                rep = d.get("repeat_rule", "none")
                if rep in ("daily", "weekdays"):
                    dt = datetime.fromtimestamp(float(d["remind_epoch"]), tz=tz) + timedelta(days=1)
                    if rep == "weekdays":
                        while dt.weekday() >= 5:
                            dt += timedelta(days=1)
                    conn.execute(
                        """UPDATE study_reminders
                           SET remind_at = ?, remind_epoch = ?, last_triggered_at = ?, updated_at = ?
                           WHERE id = ?""",
                        (dt.strftime("%Y-%m-%d %H:%M"), dt.timestamp(), now, now, d["id"]),
                    )
                else:
                    conn.execute(
                        """UPDATE study_reminders
                           SET status = 'triggered', last_triggered_at = ?, updated_at = ?
                           WHERE id = ?""",
                        (now, now, d["id"]),
                    )
        return triggered
