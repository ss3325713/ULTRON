"""Phase 8.0: Google Calendar Integration Service (Smart Assistant + Two-Way Sync).

Provides:
- Official Google OAuth 2.0 URL generation, CSRF state verification, token exchange,
  auto-refresh, and revocation.
- Encrypted token persistence at rest (Fernet derived from ULTRON_SESSION_SECRET).
- Two-way synchronization (Google Calendar <-> ULTRON) with syncToken incremental
  pulls, deduplication by google_event_id, and safe conflict detection/resolution.
- Smart Assistant confirmation workflow for creating, editing, and deleting events.
- Study Space planner integration (availability across study_plan_blocks + calendar_events,
  and syncing study blocks to calendar).
- Natural-language scheduling parser for Main ULTRON AI integration.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
import urllib.parse
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet, InvalidToken

import config
from study.repository import StudyRepository, local_day_key

logger = logging.getLogger("ultron.calendar")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GOOGLE_CALENDAR_API = "https://www.googleapis.com/calendar/v3"

CALENDAR_SCOPES = (
    "https://www.googleapis.com/auth/calendar.events "
    "https://www.googleapis.com/auth/calendar.readonly"
)


def _derive_fernet_key(secret: bytes) -> bytes:
    digest = hashlib.sha256(secret or b"ultron-dev-calendar-key").digest()
    return base64.urlsafe_b64encode(digest)


def _parse_iso_to_epoch(iso_str: str, tz_name: str = config.APP_TIMEZONE) -> Optional[float]:
    raw = (iso_str or "").strip()
    if not raw:
        return None
    try:
        if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
            dt = datetime.fromisoformat(raw).replace(tzinfo=ZoneInfo(tz_name))
            return dt.timestamp()
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(tz_name))
        return dt.timestamp()
    except Exception:
        return None


def _day_bounds_iso(day_str: str, tz_name: str = config.APP_TIMEZONE) -> Tuple[str, str]:
    tz = ZoneInfo(tz_name)
    d = date.fromisoformat(day_str[:10])
    start = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=tz)
    end = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def _hhmm_from_iso(iso_str: str, tz_name: str = config.APP_TIMEZONE) -> str:
    ep = _parse_iso_to_epoch(iso_str, tz_name)
    if ep is None:
        return "09:00"
    dt = datetime.fromtimestamp(ep, tz=ZoneInfo(tz_name))
    return dt.strftime("%H:%M")


def _min_to_hhmm(mins: int) -> str:
    m = max(0, min(23 * 60 + 59, int(mins)))
    return f"{m // 60:02d}:{m % 60:02d}"


def _hhmm_to_min(hhmm: str) -> int:
    try:
        h, m = (hhmm or "09:00").strip().split(":")[:2]
        return max(0, min(23 * 60 + 59, int(h) * 60 + int(m)))
    except Exception:
        return 9 * 60


class GoogleCalendarService:
    """Google Calendar Smart Assistant & Two-Way Sync Service."""

    def __init__(
        self,
        *,
        repo: StudyRepository,
        notify: Optional[Callable[[Dict[str, Any]], None]] = None,
        http_client_factory: Optional[Callable[[], httpx.Client]] = None,
    ) -> None:
        self.repo = repo
        self.notify = notify
        self._http_client_factory = http_client_factory or (lambda: httpx.Client(timeout=15.0))
        self._fernet = Fernet(_derive_fernet_key(config.ULTRON_SESSION_SECRET))
        self._oauth_states: Dict[str, float] = {}

    def _emit_sync_event(self, kind: str = "calendar_updated") -> None:
        if callable(self.notify):
            try:
                self.notify({"type": kind, "surface": "calendar"})
            except Exception:
                pass

    def _encrypt(self, value: str) -> str:
        if not value:
            return ""
        return self._fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def _decrypt(self, token_enc: str) -> str:
        if not token_enc:
            return ""
        try:
            return self._fernet.decrypt(token_enc.encode("ascii")).decode("utf-8")
        except (InvalidToken, Exception):
            return ""

    # ------------------------------------------------------------------
    # OAuth 2.0 Configuration & Token Lifecycle
    # ------------------------------------------------------------------
    def is_oauth_configured(self) -> bool:
        return bool(config.GOOGLE_CALENDAR_CLIENT_ID and config.GOOGLE_CALENDAR_CLIENT_SECRET)

    def _resolve_redirect_uri(self, request_base_url: str = "") -> str:
        if config.GOOGLE_CALENDAR_REDIRECT_URI:
            return config.GOOGLE_CALENDAR_REDIRECT_URI
        base = (request_base_url or "").rstrip("/")
        if base:
            return f"{base}/api/calendar/oauth/callback"
        scheme = "https" if config.SSL_ENABLED and not config.IS_CLOUD_DEPLOYMENT else "http"
        host = config.PUBLIC_HOSTNAME or f"{config.HOST}:{config.PORT}"
        return f"{scheme}://{host}/api/calendar/oauth/callback"

    def create_oauth_state(self) -> str:
        now = int(time.time())
        # Prune expired states (>15 min)
        expired = [k for k, ts in self._oauth_states.items() if now - ts > 900]
        for k in expired:
            self._oauth_states.pop(k, None)
        nonce = secrets.token_urlsafe(18)
        payload = f"{now}:{nonce}"
        sig = hmac.new(config.ULTRON_SESSION_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
        state = f"{payload}:{sig}"
        self._oauth_states[state] = float(now)
        return state

    def verify_oauth_state(self, state: str) -> bool:
        clean = (state or "").strip()
        if not clean or clean.count(":") != 2:
            return False
        ts_str, nonce, sig = clean.split(":", 2)
        try:
            ts = int(ts_str)
        except ValueError:
            return False
        if abs(int(time.time()) - ts) > 900:
            return False
        expected = hmac.new(
            config.ULTRON_SESSION_SECRET,
            f"{ts_str}:{nonce}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:24]
        if not hmac.compare_digest(sig, expected):
            return False
        if clean in self._oauth_states:
            self._oauth_states.pop(clean, None)
            return True
        return False

    def build_oauth_url(self, request_base_url: str = "") -> Dict[str, Any]:
        if not self.is_oauth_configured():
            raise ValueError(
                "Google Calendar OAuth is not configured. Set GOOGLE_CALENDAR_CLIENT_ID and "
                "GOOGLE_CALENDAR_CLIENT_SECRET in your environment."
            )
        state = self.create_oauth_state()
        redirect_uri = self._resolve_redirect_uri(request_base_url)
        params = {
            "client_id": config.GOOGLE_CALENDAR_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": CALENDAR_SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        }
        return {
            "auth_url": f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}",
            "redirect_uri": redirect_uri,
            "state": state,
        }

    def exchange_oauth_code(self, *, code: str, state: str, request_base_url: str = "") -> Dict[str, Any]:
        if not self.verify_oauth_state(state):
            raise ValueError("Invalid or expired OAuth state parameter.")
        if not self.is_oauth_configured():
            raise ValueError("Google Calendar OAuth is not configured.")
        redirect_uri = self._resolve_redirect_uri(request_base_url)
        with self._http_client_factory() as client:
            resp = client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": config.GOOGLE_CALENDAR_CLIENT_ID,
                    "client_secret": config.GOOGLE_CALENDAR_CLIENT_SECRET,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            if resp.status_code != 200:
                raise ValueError(f"Google OAuth token exchange failed ({resp.status_code}).")
            tok = resp.json()

            access_token = tok.get("access_token") or ""
            refresh_token = tok.get("refresh_token") or ""
            expires_in = float(tok.get("expires_in") or 3600)
            scope = tok.get("scope") or CALENDAR_SCOPES
            if not access_token:
                raise ValueError("Google OAuth did not return an access token.")

            # Fetch primary calendar metadata (email/id) without exposing tokens
            account_email = ""
            cal_resp = client.get(
                f"{GOOGLE_CALENDAR_API}/calendars/primary",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if cal_resp.status_code == 200:
                cal_data = cal_resp.json()
                account_email = str(cal_data.get("id") or "")

        now = time.time()
        existing = self._get_raw_connection()
        if not refresh_token and existing:
            refresh_token = self._decrypt(existing.get("refresh_token_enc", ""))

        with self.repo._connect() as conn:
            conn.execute(
                """INSERT INTO google_calendar_connections
                   (slot, owner_key, account_email, calendar_id, scope, access_token_enc,
                    refresh_token_enc, expires_at, sync_token, last_synced_at, status, updated_at)
                   VALUES ('primary', 'primary', ?, 'primary', ?, ?, ?, ?, '', 0.0, 'connected', ?)
                   ON CONFLICT (slot) DO UPDATE SET
                       account_email = EXCLUDED.account_email,
                       scope = EXCLUDED.scope,
                       access_token_enc = EXCLUDED.access_token_enc,
                       refresh_token_enc = CASE
                           WHEN EXCLUDED.refresh_token_enc != '' THEN EXCLUDED.refresh_token_enc
                           ELSE google_calendar_connections.refresh_token_enc
                       END,
                       expires_at = EXCLUDED.expires_at,
                       status = 'connected',
                       updated_at = EXCLUDED.updated_at""",
                (
                    account_email,
                    scope,
                    self._encrypt(access_token),
                    self._encrypt(refresh_token),
                    now + expires_in,
                    now,
                ),
            )
        self._emit_sync_event("calendar_connected")
        return self.get_status()

    def _get_raw_connection(self) -> Optional[Dict[str, Any]]:
        with self.repo._connect() as conn:
            row = conn.execute(
                "SELECT * FROM google_calendar_connections WHERE slot = 'primary'"
            ).fetchone()
            return dict(row) if row else None

    def get_status(self) -> Dict[str, Any]:
        conn_row = self._get_raw_connection()
        with self.repo._connect() as conn:
            pending_cnt = conn.execute(
                "SELECT COUNT(*) FROM calendar_pending_actions WHERE owner_key = 'primary' AND status = 'pending'"
            ).fetchone()[0]
            conflict_cnt = conn.execute(
                "SELECT COUNT(*) FROM calendar_events WHERE owner_key = 'primary' AND sync_state = 'conflict' AND status = 'confirmed'"
            ).fetchone()[0]
        if not conn_row:
            return {
                "oauth_configured": self.is_oauth_configured(),
                "connected": False,
                "status": "disconnected",
                "account_email": "",
                "calendar_id": "primary",
                "last_synced_at": 0.0,
                "pending_actions": int(pending_cnt or 0),
                "conflicts": int(conflict_cnt or 0),
            }
        return {
            "oauth_configured": self.is_oauth_configured(),
            "connected": conn_row.get("status") == "connected",
            "status": conn_row.get("status") or "disconnected",
            "account_email": conn_row.get("account_email") or "",
            "calendar_id": conn_row.get("calendar_id") or "primary",
            "last_synced_at": float(conn_row.get("last_synced_at") or 0.0),
            "expires_at": float(conn_row.get("expires_at") or 0.0),
            "pending_actions": int(pending_cnt or 0),
            "conflicts": int(conflict_cnt or 0),
        }

    def _get_valid_access_token(self) -> str:
        conn_row = self._get_raw_connection()
        if not conn_row or conn_row.get("status") != "connected":
            raise ValueError("Google Calendar is not connected.")
        access_token = self._decrypt(conn_row.get("access_token_enc", ""))
        refresh_token = self._decrypt(conn_row.get("refresh_token_enc", ""))
        expires_at = float(conn_row.get("expires_at") or 0.0)
        now = time.time()

        if access_token and expires_at > now + 60:
            return access_token

        if not refresh_token or not self.is_oauth_configured():
            raise ValueError("Google Calendar token expired and cannot be refreshed. Please reconnect.")

        with self._http_client_factory() as client:
            resp = client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": config.GOOGLE_CALENDAR_CLIENT_ID,
                    "client_secret": config.GOOGLE_CALENDAR_CLIENT_SECRET,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            if resp.status_code != 200:
                with self.repo._connect() as conn:
                    conn.execute(
                        "UPDATE google_calendar_connections SET status = 'error', updated_at = ? WHERE slot = 'primary'",
                        (now,),
                    )
                raise ValueError("Google Calendar token refresh failed. Please reconnect.")
            tok = resp.json()
            new_access = tok.get("access_token") or ""
            expires_in = float(tok.get("expires_in") or 3600)
            if not new_access:
                raise ValueError("Google Calendar token refresh returned empty token.")

        with self.repo._connect() as conn:
            conn.execute(
                """UPDATE google_calendar_connections
                   SET access_token_enc = ?, expires_at = ?, status = 'connected', updated_at = ?
                   WHERE slot = 'primary'""",
                (self._encrypt(new_access), now + expires_in, now),
            )
        return new_access

    def disconnect(self) -> Dict[str, Any]:
        conn_row = self._get_raw_connection()
        if conn_row:
            token = self._decrypt(conn_row.get("refresh_token_enc") or "") or self._decrypt(
                conn_row.get("access_token_enc") or ""
            )
            if token:
                try:
                    with self._http_client_factory() as client:
                        client.post(GOOGLE_REVOKE_URL, params={"token": token})
                except Exception:
                    logger.warning("Google OAuth revoke request failed; clearing local tokens anyway.")
            with self.repo._connect() as conn:
                conn.execute(
                    """UPDATE google_calendar_connections
                       SET access_token_enc = '', refresh_token_enc = '', expires_at = 0.0,
                           sync_token = '', status = 'disconnected', updated_at = ?
                       WHERE slot = 'primary'""",
                    (time.time(),),
                )
        self._emit_sync_event("calendar_disconnected")
        return self.get_status()

    # ------------------------------------------------------------------
    # Event Listing, Availability & Conflict Helpers
    # ------------------------------------------------------------------
    def list_events(
        self,
        *,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        include_cancelled: bool = False,
    ) -> List[Dict[str, Any]]:
        clauses = ["owner_key = 'primary'"]
        params: List[Any] = []
        if not include_cancelled:
            clauses.append("status = 'confirmed'")
        if start_date:
            s_iso, _ = _day_bounds_iso(start_date)
            clauses.append("end_iso >= ?")
            params.append(s_iso)
        if end_date:
            _, e_iso = _day_bounds_iso(end_date)
            clauses.append("start_iso <= ?")
            params.append(e_iso)
        sql = f"SELECT * FROM calendar_events WHERE {' AND '.join(clauses)} ORDER BY start_iso ASC"
        with self.repo._connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                if d.get("conflict_payload_json"):
                    try:
                        d["conflict_payload"] = json.loads(d["conflict_payload_json"])
                    except Exception:
                        d["conflict_payload"] = None
                else:
                    d["conflict_payload"] = None
                out.append(d)
            return out

    def check_availability(
        self,
        *,
        target_date: str,
        duration_min: int = 60,
        work_start_hhmm: str = "08:00",
        work_end_hhmm: str = "22:00",
    ) -> Dict[str, Any]:
        day = (target_date or local_day_key()).strip()[:10]
        dur = max(15, min(480, int(duration_min or 60)))
        win_start = _hhmm_to_min(work_start_hhmm)
        win_end = _hhmm_to_min(work_end_hhmm)
        occupied: List[Tuple[int, int, str]] = []

        # 1. Calendar events on target_date
        for ev in self.list_events(start_date=day, end_date=day):
            if ev.get("all_day"):
                continue
            s_ep = _parse_iso_to_epoch(ev["start_iso"])
            e_ep = _parse_iso_to_epoch(ev["end_iso"])
            if s_ep is None or e_ep is None:
                continue
            tz = ZoneInfo(config.APP_TIMEZONE)
            s_dt = datetime.fromtimestamp(s_ep, tz)
            e_dt = datetime.fromtimestamp(e_ep, tz)
            if s_dt.date().isoformat() != day and e_dt.date().isoformat() != day:
                continue
            s_m = 0 if s_dt.date().isoformat() < day else s_dt.hour * 60 + s_dt.minute
            e_m = 24 * 60 if e_dt.date().isoformat() > day else e_dt.hour * 60 + e_dt.minute
            if e_m > s_m:
                occupied.append((s_m, e_m, ev.get("title") or "Calendar Event"))

        # 2. Study Space plan blocks on target_date
        for blk in self.repo.list_plan_blocks(plan_date=day):
            if blk.get("status") == "skipped":
                continue
            s_m = _hhmm_to_min(blk.get("start_hhmm") or "09:00")
            e_m = s_m + max(5, int(blk.get("duration_min") or 25))
            occupied.append((s_m, e_m, blk.get("title") or "Study Block"))

        occupied.sort(key=lambda x: x[0])
        # Merge overlapping intervals
        merged: List[Tuple[int, int]] = []
        for s_m, e_m, _ in occupied:
            if not merged or s_m > merged[-1][1]:
                merged.append((s_m, e_m))
            else:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e_m))

        free_slots: List[Dict[str, Any]] = []
        cursor = win_start
        for s_m, e_m in merged:
            if s_m > cursor and (s_m - cursor) >= dur:
                free_slots.append(
                    {
                        "start_hhmm": _min_to_hhmm(cursor),
                        "end_hhmm": _min_to_hhmm(s_m),
                        "duration_min": s_m - cursor,
                    }
                )
            cursor = max(cursor, e_m)
        if win_end > cursor and (win_end - cursor) >= dur:
            free_slots.append(
                {
                    "start_hhmm": _min_to_hhmm(cursor),
                    "end_hhmm": _min_to_hhmm(win_end),
                    "duration_min": win_end - cursor,
                }
            )

        return {
            "date": day,
            "requested_duration_min": dur,
            "busy_count": len(occupied),
            "free_slots": free_slots,
            "total_free_min": sum(s["duration_min"] for s in free_slots),
        }

    def detect_conflicts_for_range(self, *, start_iso: str, end_iso: str, exclude_event_id: Optional[str] = None) -> List[Dict[str, Any]]:
        s_ep = _parse_iso_to_epoch(start_iso)
        e_ep = _parse_iso_to_epoch(end_iso)
        if s_ep is None or e_ep is None or e_ep <= s_ep:
            return []
        day = datetime.fromtimestamp(s_ep, ZoneInfo(config.APP_TIMEZONE)).date().isoformat()
        conflicts: List[Dict[str, Any]] = []
        for ev in self.list_events(start_date=day, end_date=day):
            if exclude_event_id and ev["id"] == exclude_event_id:
                continue
            if ev.get("all_day"):
                continue
            es = _parse_iso_to_epoch(ev["start_iso"])
            ee = _parse_iso_to_epoch(ev["end_iso"])
            if es is not None and ee is not None and not (e_ep <= es or s_ep >= ee):
                conflicts.append({"kind": "calendar_event", "id": ev["id"], "title": ev["title"], "start_iso": ev["start_iso"], "end_iso": ev["end_iso"]})
        return conflicts

    # ------------------------------------------------------------------
    # Smart Assistant Confirmation Workflow (Create / Update / Delete)
    # ------------------------------------------------------------------
    def list_pending_actions(self) -> List[Dict[str, Any]]:
        with self.repo._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM calendar_pending_actions WHERE owner_key = 'primary' AND status = 'pending' ORDER BY created_at DESC"
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    d["payload"] = json.loads(d.get("payload_json") or "{}")
                except Exception:
                    d["payload"] = {}
                out.append(d)
            return out

    def propose_action(
        self,
        *,
        action_type: str,
        payload: Dict[str, Any],
        event_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        atype = (action_type or "").strip().lower()
        if atype not in ("create", "update", "delete"):
            raise ValueError("action_type must be 'create', 'update', or 'delete'.")
        if atype in ("update", "delete") and not event_id:
            raise ValueError("event_id is required for update or delete actions.")

        existing = None
        if event_id:
            with self.repo._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM calendar_events WHERE id = ? AND owner_key = 'primary'", (event_id,)
                ).fetchone()
                if not row:
                    raise KeyError(f"Calendar event '{event_id}' not found.")
                existing = dict(row)

        if atype == "create":
            title = (payload.get("title") or "").strip()
            start_iso = (payload.get("start_iso") or "").strip()
            end_iso = (payload.get("end_iso") or "").strip()
            if not title or not start_iso or not end_iso:
                raise ValueError("title, start_iso, and end_iso are required to schedule an event.")
            conflicts = self.detect_conflicts_for_range(start_iso=start_iso, end_iso=end_iso)
            summary = f"Create event '{title}' ({start_iso} to {end_iso})"
            if conflicts:
                summary += f" [Warning: overlaps with {len(conflicts)} existing event(s)]"
        elif atype == "update":
            new_title = (payload.get("title") or existing["title"]).strip()
            new_start = (payload.get("start_iso") or existing["start_iso"]).strip()
            new_end = (payload.get("end_iso") or existing["end_iso"]).strip()
            conflicts = self.detect_conflicts_for_range(start_iso=new_start, end_iso=new_end, exclude_event_id=event_id)
            summary = f"Update event '{new_title}' ({new_start} to {new_end})"
            if conflicts:
                summary += f" [Warning: overlaps with {len(conflicts)} existing event(s)]"
        else:
            conflicts = []
            summary = f"Delete event '{existing['title']}' ({existing['start_iso']})"

        action_id = str(uuid.uuid4())
        now = time.time()
        clean_payload = dict(payload)
        clean_payload["conflicts"] = conflicts
        with self.repo._connect() as conn:
            conn.execute(
                """INSERT INTO calendar_pending_actions
                   (id, owner_key, action_type, event_id, payload_json, summary, status, created_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, 'pending', ?)""",
                (action_id, atype, event_id, json.dumps(clean_payload), summary, now),
            )
            row = conn.execute("SELECT * FROM calendar_pending_actions WHERE id = ?", (action_id,)).fetchone()
        res = dict(row)
        res["payload"] = clean_payload
        return res

    def confirm_action(self, action_id: str) -> Dict[str, Any]:
        with self.repo._connect() as conn:
            row = conn.execute(
                "SELECT * FROM calendar_pending_actions WHERE id = ? AND owner_key = 'primary'", (action_id,)
            ).fetchone()
            if not row:
                raise KeyError(f"Pending action '{action_id}' not found.")
            act = dict(row)
            if act["status"] != "pending":
                raise ValueError(f"Action is already {act['status']}.")

        payload = json.loads(act.get("payload_json") or "{}")
        atype = act["action_type"]
        event_id = act.get("event_id")
        now = time.time()
        conn_status = self.get_status()
        connected = conn_status["connected"]

        affected_event: Optional[Dict[str, Any]] = None
        if atype == "create":
            ev_id = str(uuid.uuid4())
            sync_state = "pending_push" if connected else "local_only"
            with self.repo._connect() as conn:
                conn.execute(
                    """INSERT INTO calendar_events
                       (id, owner_key, google_event_id, calendar_id, title, description, location,
                        start_iso, end_iso, all_day, timezone, status, etag, google_updated_at,
                        local_updated_at, sync_state, study_block_id, subject_id, source)
                       VALUES (?, 'primary', NULL, 'primary', ?, ?, ?, ?, ?, ?, ?, 'confirmed', '', '', ?, ?, ?, ?, ?)""",
                    (
                        ev_id,
                        payload["title"].strip(),
                        (payload.get("description") or "").strip(),
                        (payload.get("location") or "").strip(),
                        payload["start_iso"].strip(),
                        payload["end_iso"].strip(),
                        1 if payload.get("all_day") else 0,
                        payload.get("timezone") or config.APP_TIMEZONE,
                        now,
                        sync_state,
                        payload.get("study_block_id"),
                        payload.get("subject_id"),
                        payload.get("source") or "ultron",
                    ),
                )
                affected_event = dict(conn.execute("SELECT * FROM calendar_events WHERE id = ?", (ev_id,)).fetchone())
        elif atype == "update":
            with self.repo._connect() as conn:
                cur = conn.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone()
                if not cur:
                    raise KeyError(f"Calendar event '{event_id}' not found.")
                cur_d = dict(cur)
                sync_state = "pending_push" if (connected or cur_d.get("google_event_id")) else "local_only"
                conn.execute(
                    """UPDATE calendar_events
                       SET title = ?, description = ?, location = ?, start_iso = ?, end_iso = ?,
                           local_updated_at = ?, sync_state = ?
                       WHERE id = ?""",
                    (
                        (payload.get("title") or cur_d["title"]).strip(),
                        (payload.get("description") if payload.get("description") is not None else cur_d["description"]),
                        (payload.get("location") if payload.get("location") is not None else cur_d["location"]),
                        (payload.get("start_iso") or cur_d["start_iso"]).strip(),
                        (payload.get("end_iso") or cur_d["end_iso"]).strip(),
                        now,
                        sync_state,
                        event_id,
                    ),
                )
                affected_event = dict(conn.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone())
        elif atype == "delete":
            with self.repo._connect() as conn:
                cur = conn.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone()
                if not cur:
                    raise KeyError(f"Calendar event '{event_id}' not found.")
                cur_d = dict(cur)
                if cur_d.get("google_event_id"):
                    conn.execute(
                        "UPDATE calendar_events SET status = 'cancelled', sync_state = 'pending_delete', local_updated_at = ? WHERE id = ?",
                        (now, event_id),
                    )
                else:
                    conn.execute(
                        "UPDATE calendar_events SET status = 'cancelled', sync_state = 'local_only', local_updated_at = ? WHERE id = ?",
                        (now, event_id),
                    )
                affected_event = dict(conn.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone())

        with self.repo._connect() as conn:
            conn.execute(
                "UPDATE calendar_pending_actions SET status = 'confirmed', resolved_at = ? WHERE id = ?",
                (now, action_id),
            )

        sync_result = None
        if connected:
            try:
                sync_result = self.sync_two_way()
                if affected_event:
                    with self.repo._connect() as conn:
                        refreshed = conn.execute(
                            "SELECT * FROM calendar_events WHERE id = ?", (affected_event["id"],)
                        ).fetchone()
                        if refreshed:
                            affected_event = dict(refreshed)
            except Exception as exc:
                logger.warning("Post-confirm calendar sync failed: %s", exc)
                sync_result = {"error": str(exc)}

        self._emit_sync_event("calendar_updated")
        return {"confirmed": True, "action_id": action_id, "event": affected_event, "sync": sync_result}

    def cancel_action(self, action_id: str) -> Dict[str, Any]:
        with self.repo._connect() as conn:
            row = conn.execute(
                "SELECT * FROM calendar_pending_actions WHERE id = ? AND owner_key = 'primary'", (action_id,)
            ).fetchone()
            if not row:
                raise KeyError(f"Pending action '{action_id}' not found.")
            conn.execute(
                "UPDATE calendar_pending_actions SET status = 'cancelled', resolved_at = ? WHERE id = ?",
                (time.time(), action_id),
            )
        return {"cancelled": True, "action_id": action_id}

    # ------------------------------------------------------------------
    # Two-Way Synchronization (Google Calendar <-> ULTRON)
    # ------------------------------------------------------------------
    def sync_two_way(self) -> Dict[str, Any]:
        access_token = self._get_valid_access_token()
        conn_row = self._get_raw_connection() or {}
        calendar_id = conn_row.get("calendar_id") or "primary"
        sync_token = (conn_row.get("sync_token") or "").strip()
        headers = {"Authorization": f"Bearer {access_token}"}

        pushed = 0
        deleted = 0
        pulled = 0
        conflicts = 0

        with self.repo._connect() as conn:
            pending_push = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM calendar_events WHERE owner_key = 'primary' AND sync_state = 'pending_push' AND status = 'confirmed'"
                ).fetchall()
            ]
            pending_del = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM calendar_events WHERE owner_key = 'primary' AND sync_state = 'pending_delete'"
                ).fetchall()
            ]

        with self._http_client_factory() as client:
            # 1. Pull Google -> ULTRON first so remote changes/conflicts are detected before pushing
            params: Dict[str, Any] = {"singleEvents": "true", "maxResults": 250}
            if sync_token:
                params["syncToken"] = sync_token
            else:
                now_dt = datetime.now(timezone.utc)
                params["timeMin"] = (now_dt - timedelta(days=7)).isoformat()
                params["timeMax"] = (now_dt + timedelta(days=60)).isoformat()

            next_sync_token = sync_token
            page_token: Optional[str] = None
            while True:
                req_params = dict(params)
                if page_token:
                    req_params["pageToken"] = page_token
                resp = client.get(
                    f"{GOOGLE_CALENDAR_API}/calendars/{urllib.parse.quote(calendar_id)}/events",
                    headers=headers,
                    params=req_params,
                )
                if resp.status_code == 410 and "syncToken" in req_params:
                    params.pop("syncToken", None)
                    now_dt = datetime.now(timezone.utc)
                    params["timeMin"] = (now_dt - timedelta(days=7)).isoformat()
                    params["timeMax"] = (now_dt + timedelta(days=60)).isoformat()
                    page_token = None
                    continue
                if resp.status_code != 200:
                    raise ValueError(f"Google Calendar sync pull failed ({resp.status_code}).")
                data = resp.json()
                for item in data.get("items") or []:
                    res = self._apply_remote_event(item, calendar_id=calendar_id)
                    if res == "conflict":
                        conflicts += 1
                    elif res in ("inserted", "updated", "cancelled"):
                        pulled += 1
                page_token = data.get("nextPageToken")
                if not page_token:
                    if data.get("nextSyncToken"):
                        next_sync_token = data["nextSyncToken"]
                    break

            # Reload pending queues after pull so conflicted events are NOT overwritten
            with self.repo._connect() as conn:
                pending_push = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM calendar_events WHERE owner_key = 'primary' AND sync_state = 'pending_push' AND status = 'confirmed'"
                    ).fetchall()
                ]
                pending_del = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM calendar_events WHERE owner_key = 'primary' AND sync_state = 'pending_delete'"
                    ).fetchall()
                ]

            # 2. Push local creates/updates -> Google
            for ev in pending_push:
                body = {
                    "summary": ev["title"],
                    "description": ev.get("description") or "",
                    "location": ev.get("location") or "",
                    "start": {"dateTime": ev["start_iso"], "timeZone": ev.get("timezone") or config.APP_TIMEZONE},
                    "end": {"dateTime": ev["end_iso"], "timeZone": ev.get("timezone") or config.APP_TIMEZONE},
                }
                gid = ev.get("google_event_id")
                if gid:
                    patch_headers = dict(headers)
                    if ev.get("etag"):
                        patch_headers["If-Match"] = ev["etag"]
                    resp = client.patch(
                        f"{GOOGLE_CALENDAR_API}/calendars/{urllib.parse.quote(calendar_id)}/events/{urllib.parse.quote(gid)}",
                        headers=patch_headers,
                        json=body,
                    )
                else:
                    resp = client.post(
                        f"{GOOGLE_CALENDAR_API}/calendars/{urllib.parse.quote(calendar_id)}/events",
                        headers=headers,
                        json=body,
                    )
                if resp.status_code in (200, 201):
                    g_ev = resp.json()
                    with self.repo._connect() as conn:
                        conn.execute(
                            """UPDATE calendar_events
                               SET google_event_id = ?, etag = ?, google_updated_at = ?, sync_state = 'synced'
                               WHERE id = ?""",
                            (
                                g_ev.get("id"),
                                g_ev.get("etag") or "",
                                g_ev.get("updated") or "",
                                ev["id"],
                            ),
                        )
                    pushed += 1

            # 3. Push local deletes -> Google
            for ev in pending_del:
                gid = ev.get("google_event_id")
                if gid:
                    resp = client.delete(
                        f"{GOOGLE_CALENDAR_API}/calendars/{urllib.parse.quote(calendar_id)}/events/{urllib.parse.quote(gid)}",
                        headers=headers,
                    )
                    if resp.status_code in (200, 204, 404, 410):
                        with self.repo._connect() as conn:
                            conn.execute(
                                "UPDATE calendar_events SET sync_state = 'synced', status = 'cancelled' WHERE id = ?",
                                (ev["id"],),
                            )
                        deleted += 1

        now = time.time()
        with self.repo._connect() as conn:
            conn.execute(
                """UPDATE google_calendar_connections
                   SET sync_token = ?, last_synced_at = ?, updated_at = ?
                   WHERE slot = 'primary'""",
                (next_sync_token, now, now),
            )
        self._emit_sync_event("calendar_synced")
        return {
            "pushed": pushed,
            "deleted": deleted,
            "pulled": pulled,
            "conflicts": conflicts,
            "last_synced_at": now,
        }

    def _apply_remote_event(self, item: Dict[str, Any], *, calendar_id: str) -> str:
        gid = item.get("id")
        if not gid:
            return "ignored"
        status = "cancelled" if item.get("status") == "cancelled" else "confirmed"
        start_obj = item.get("start") or {}
        end_obj = item.get("end") or {}
        all_day = 1 if ("date" in start_obj and "dateTime" not in start_obj) else 0
        start_iso = start_obj.get("dateTime") or start_obj.get("date") or ""
        end_iso = end_obj.get("dateTime") or end_obj.get("date") or start_iso
        title = (item.get("summary") or "(Untitled Event)").strip()
        desc = (item.get("description") or "").strip()
        loc = (item.get("location") or "").strip()
        etag = item.get("etag") or ""
        g_updated = item.get("updated") or ""
        tz_name = start_obj.get("timeZone") or config.APP_TIMEZONE
        now = time.time()

        with self.repo._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM calendar_events WHERE google_event_id = ? AND owner_key = 'primary'", (gid,)
            ).fetchone()
            if not existing:
                if status == "cancelled":
                    return "ignored"
                conn.execute(
                    """INSERT INTO calendar_events
                       (id, owner_key, google_event_id, calendar_id, title, description, location,
                        start_iso, end_iso, all_day, timezone, status, etag, google_updated_at,
                        local_updated_at, sync_state, source)
                       VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, 'synced', 'google')""",
                    (str(uuid.uuid4()), gid, calendar_id, title, desc, loc, start_iso, end_iso, all_day, tz_name, etag, g_updated, now),
                )
                return "inserted"

            ex = dict(existing)
            # Conflict check: local has unsynced edits AND remote etag/updated changed
            if ex.get("sync_state") in ("pending_push", "pending_delete") and (
                (etag and etag != ex.get("etag")) or (g_updated and g_updated != ex.get("google_updated_at"))
            ):
                conflict_payload = {
                    "title": title,
                    "description": desc,
                    "location": loc,
                    "start_iso": start_iso,
                    "end_iso": end_iso,
                    "all_day": all_day,
                    "status": status,
                    "etag": etag,
                    "google_updated_at": g_updated,
                }
                conn.execute(
                    "UPDATE calendar_events SET sync_state = 'conflict', conflict_payload_json = ? WHERE id = ?",
                    (json.dumps(conflict_payload), ex["id"]),
                )
                return "conflict"

            if status == "cancelled":
                conn.execute(
                    "UPDATE calendar_events SET status = 'cancelled', sync_state = 'synced', etag = ?, google_updated_at = ? WHERE id = ?",
                    (etag, g_updated, ex["id"]),
                )
                return "cancelled"

            conn.execute(
                """UPDATE calendar_events
                   SET title = ?, description = ?, location = ?, start_iso = ?, end_iso = ?,
                       all_day = ?, timezone = ?, status = 'confirmed', etag = ?, google_updated_at = ?,
                       sync_state = 'synced'
                   WHERE id = ?""",
                (title, desc, loc, start_iso, end_iso, all_day, tz_name, etag, g_updated, ex["id"]),
            )
            return "updated"

    def resolve_conflict(self, *, event_id: str, resolution: str) -> Dict[str, Any]:
        choice = (resolution or "").strip().lower()
        if choice not in ("keep_local", "keep_google"):
            raise ValueError("resolution must be 'keep_local' or 'keep_google'.")
        with self.repo._connect() as conn:
            row = conn.execute(
                "SELECT * FROM calendar_events WHERE id = ? AND owner_key = 'primary'", (event_id,)
            ).fetchone()
            if not row:
                raise KeyError(f"Calendar event '{event_id}' not found.")
            ev = dict(row)
            if ev.get("sync_state") != "conflict":
                raise ValueError("Event is not in conflict state.")

            if choice == "keep_local":
                conn.execute(
                    "UPDATE calendar_events SET sync_state = 'pending_push', conflict_payload_json = '' WHERE id = ?",
                    (event_id,),
                )
            else:
                cp = json.loads(ev.get("conflict_payload_json") or "{}")
                conn.execute(
                    """UPDATE calendar_events
                       SET title = ?, description = ?, location = ?, start_iso = ?, end_iso = ?,
                           all_day = ?, status = ?, etag = ?, google_updated_at = ?,
                           sync_state = 'synced', conflict_payload_json = ''
                       WHERE id = ?""",
                    (
                        cp.get("title", ev["title"]),
                        cp.get("description", ev["description"]),
                        cp.get("location", ev["location"]),
                        cp.get("start_iso", ev["start_iso"]),
                        cp.get("end_iso", ev["end_iso"]),
                        int(cp.get("all_day", ev["all_day"])),
                        cp.get("status", "confirmed"),
                        cp.get("etag", ev["etag"]),
                        cp.get("google_updated_at", ev["google_updated_at"]),
                        event_id,
                    ),
                )
            updated = dict(conn.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone())
        self._emit_sync_event("calendar_updated")
        return updated

    # ------------------------------------------------------------------
    # Study Space Planner Integration
    # ------------------------------------------------------------------
    def sync_study_block_to_calendar(self, block_id: int) -> Dict[str, Any]:
        with self.repo._connect() as conn:
            blk = conn.execute("SELECT * FROM study_plan_blocks WHERE id = ?", (block_id,)).fetchone()
            if not blk:
                raise KeyError(f"Study plan block {block_id} not found.")
            b = dict(blk)
            existing = conn.execute(
                "SELECT * FROM calendar_events WHERE study_block_id = ? AND status = 'confirmed'", (block_id,)
            ).fetchone()

        tz = ZoneInfo(config.APP_TIMEZONE)
        d = date.fromisoformat(b["plan_date"][:10])
        hh, mm = [int(x) for x in (b.get("start_hhmm") or "09:00").split(":")[:2]]
        start_dt = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz)
        end_dt = start_dt + timedelta(minutes=max(5, int(b.get("duration_min") or 25)))
        connected = self.get_status()["connected"]
        now = time.time()

        if existing:
            ex = dict(existing)
            with self.repo._connect() as conn:
                conn.execute(
                    """UPDATE calendar_events
                       SET title = ?, start_iso = ?, end_iso = ?, local_updated_at = ?,
                           sync_state = ?
                       WHERE id = ?""",
                    (
                        b["title"],
                        start_dt.isoformat(),
                        end_dt.isoformat(),
                        now,
                        "pending_push" if (connected or ex.get("google_event_id")) else "local_only",
                        ex["id"],
                    ),
                )
                ev = dict(conn.execute("SELECT * FROM calendar_events WHERE id = ?", (ex["id"],)).fetchone())
        else:
            ev_id = str(uuid.uuid4())
            with self.repo._connect() as conn:
                conn.execute(
                    """INSERT INTO calendar_events
                       (id, owner_key, google_event_id, calendar_id, title, description, location,
                        start_iso, end_iso, all_day, timezone, status, etag, google_updated_at,
                        local_updated_at, sync_state, study_block_id, subject_id, source)
                       VALUES (?, 'primary', NULL, 'primary', ?, 'Study Space block', '', ?, ?, 0, ?, 'confirmed', '', '', ?, ?, ?, ?, 'study_planner')""",
                    (
                        ev_id,
                        b["title"],
                        start_dt.isoformat(),
                        end_dt.isoformat(),
                        config.APP_TIMEZONE,
                        now,
                        "pending_push" if connected else "local_only",
                        block_id,
                        b.get("subject_id"),
                    ),
                )
                ev = dict(conn.execute("SELECT * FROM calendar_events WHERE id = ?", (ev_id,)).fetchone())
        self._emit_sync_event("calendar_updated")
        return ev

    # ------------------------------------------------------------------
    # Natural-Language Scheduling Assistant (for Main ULTRON AI)
    # ------------------------------------------------------------------
    def handle_natural_language(self, user_message: str) -> Optional[Dict[str, Any]]:
        msg = (user_message or "").strip()
        low = msg.lower()
        if not msg:
            return None

        cal_keywords = (
            "calendar", "schedule", "free slot", "availability", "available",
            "study time", "my day", "events today", "events tomorrow",
            "move my study", "reschedule", "cancel event", "delete event",
        )
        if not any(k in low for k in cal_keywords):
            return None

        tz = ZoneInfo(config.APP_TIMEZONE)
        today_dt = datetime.now(tz).date()
        target_date = today_dt
        if "tomorrow" in low:
            target_date = today_dt + timedelta(days=1)
        elif "yesterday" in low:
            target_date = today_dt - timedelta(days=1)
        date_str = target_date.isoformat()

        # 1. Study time this week
        if "how much study time" in low or ("study time" in low and "week" in low):
            week_end = (today_dt + timedelta(days=6)).isoformat()
            events = self.list_events(start_date=today_dt.isoformat(), end_date=week_end)
            free_total = 0
            for i in range(7):
                d_str = (today_dt + timedelta(days=i)).isoformat()
                free_total += self.check_availability(target_date=d_str, duration_min=30)["total_free_min"]
            hrs = free_total // 60
            mins = free_total % 60
            return {
                "reply": (
                    f"Across the next 7 days, you have {len(events)} scheduled calendar event(s) "
                    f"and roughly {hrs}h {mins}m of open study availability (08:00–22:00)."
                ),
                "action": {"type": "calendar_summary", "events_count": len(events), "free_minutes": free_total},
                "emotion": "informative",
            }

        # 2. Read calendar today / tomorrow
        if any(p in low for p in ("what is on my calendar", "what's on my calendar", "events today", "events tomorrow", "my schedule")):
            events = self.list_events(start_date=date_str, end_date=date_str)
            if not events:
                return {
                    "reply": f"You have no calendar events scheduled for {date_str}.",
                    "action": {"type": "calendar_events", "date": date_str, "events": []},
                    "emotion": "informative",
                }
            lines = [f"- {_hhmm_from_iso(e['start_iso'])}–{_hhmm_from_iso(e['end_iso'])}: {e['title']}" for e in events[:10]]
            return {
                "reply": f"Here is your calendar for {date_str}:\n" + "\n".join(lines),
                "action": {"type": "calendar_events", "date": date_str, "events": events[:10]},
                "emotion": "informative",
            }

        # 3. Find free slot / availability
        if any(p in low for p in ("free slot", "availability", "available", "when can i study")):
            avail = self.check_availability(target_date=date_str, duration_min=60)
            slots = avail["free_slots"]
            if not slots:
                return {
                    "reply": f"I couldn't find a 60-minute free slot on {date_str}.",
                    "action": {"type": "calendar_availability", "availability": avail},
                    "emotion": "informative",
                }
            top = ", ".join(f"{s['start_hhmm']}–{s['end_hhmm']}" for s in slots[:4])
            return {
                "reply": f"Open slots on {date_str} (60m+): {top}.",
                "action": {"type": "calendar_availability", "availability": avail},
                "emotion": "helpful",
            }

        # 4. Schedule / create event (requires confirmation!)
        if re.search(r"\b(schedule|add|book|create)\b", low):
            # Extract time if mentioned (e.g., "at 5pm", "at 17:30", "at 9 am", "evening")
            hh, mm = 17, 0
            m_time = re.search(r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", low)
            if m_time:
                hh = int(m_time.group(1))
                mm = int(m_time.group(2) or 0)
                ampm = m_time.group(3)
                if ampm == "pm" and hh < 12:
                    hh += 12
                elif ampm == "am" and hh == 12:
                    hh = 0
            elif "morning" in low:
                hh, mm = 9, 0
            elif "afternoon" in low:
                hh, mm = 14, 0
            elif "evening" in low:
                hh, mm = 18, 0

            # Clean title
            title = re.sub(
                r"^(?:please\s+)?(?:schedule|add|book|create)\s+(?:a|an)?\s*",
                "",
                msg,
                flags=re.IGNORECASE,
            )
            title = re.sub(r"\b(?:today|tomorrow|at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?|in\s+the\s+(?:morning|afternoon|evening)|on\s+my\s+calendar)\b", "", title, flags=re.IGNORECASE).strip(" .,-")
            if not title:
                title = "Study Session"
            start_dt = datetime(target_date.year, target_date.month, target_date.day, hh, mm, tzinfo=tz)
            end_dt = start_dt + timedelta(minutes=60)
            pending = self.propose_action(
                action_type="create",
                payload={
                    "title": title,
                    "start_iso": start_dt.isoformat(),
                    "end_iso": end_dt.isoformat(),
                    "source": "ultron",
                },
            )
            return {
                "reply": f"I've prepared a calendar event: **{title}** on {date_str} from {start_dt.strftime('%H:%M')} to {end_dt.strftime('%H:%M')}. Please confirm if you'd like me to add it.",
                "action": {"type": "calendar_confirm", "pending_action": pending},
                "emotion": "helpful",
            }

        # 5. Move / reschedule / delete event (requires confirmation!)
        if re.search(r"\b(move|reschedule|delete|cancel|remove)\b", low):
            events = self.list_events(start_date=date_str, end_date=date_str)
            if not events:
                return {
                    "reply": f"I didn't find any events on {date_str} to modify.",
                    "action": None,
                    "emotion": "informative",
                }
            target_ev = events[0]
            if re.search(r"\b(delete|cancel|remove)\b", low):
                pending = self.propose_action(action_type="delete", payload={}, event_id=target_ev["id"])
                return {
                    "reply": f"Please confirm if you want to delete **{target_ev['title']}** ({target_ev['start_iso']}).",
                    "action": {"type": "calendar_confirm", "pending_action": pending},
                    "emotion": "caring",
                }
            # Move to evening/morning/afternoon or specific time
            hh, mm = 18, 0
            if "morning" in low:
                hh, mm = 9, 0
            elif "afternoon" in low:
                hh, mm = 14, 0
            start_dt = datetime(target_date.year, target_date.month, target_date.day, hh, mm, tzinfo=tz)
            end_dt = start_dt + timedelta(minutes=60)
            pending = self.propose_action(
                action_type="update",
                event_id=target_ev["id"],
                payload={"start_iso": start_dt.isoformat(), "end_iso": end_dt.isoformat()},
            )
            return {
                "reply": f"Please confirm moving **{target_ev['title']}** to {date_str} at {start_dt.strftime('%H:%M')}–{end_dt.strftime('%H:%M')}.",
                "action": {"type": "calendar_confirm", "pending_action": pending},
                "emotion": "helpful",
            }

        return None
