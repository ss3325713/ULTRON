"""Phase 8.1: YouTube Learning Integration Service for Study Space.

Provides:
- YouTube URL parsing & validation (watch, youtu.be, embed, shorts, live).
- Metadata fetching via official YouTube oEmbed + optional YouTube Data API v3.
- Chapter timestamp extraction from video descriptions.
- Safe transcript/caption retrieval with strict availability honesty
  (never fabricates transcript summaries or quizzes when captions are unavailable).
- Confidence-aware academic classification against existing
  Subject -> Chapter/Section -> Topic -> Subtopic hierarchy (no duplicate creation).
- Watch progress tracking, resume position, timestamped notes, and assessment integration.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

import config
from study.repository import StudyRepository

logger = logging.getLogger("ultron.youtube")

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_CHAPTER_LINE_RE = re.compile(r"^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\s+[-–—:]?\s*(.+?)\s*$")
_ISO_DUR_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def parse_youtube_url(url: str) -> Tuple[str, str]:
    """Validates a YouTube URL and returns (video_id, canonical_watch_url)."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("YouTube URL is required.")
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    parsed = urllib.parse.urlparse(raw)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]

    vid = ""
    if host == "youtu.be":
        vid = parsed.path.strip("/").split("/")[0]
    elif host in ("youtube.com", "youtube-nocookie.com"):
        parts = [p for p in parsed.path.split("/") if p]
        if parsed.path == "/watch":
            qs = urllib.parse.parse_qs(parsed.query)
            vid = (qs.get("v") or [""])[0]
        elif len(parts) >= 2 and parts[0] in ("embed", "shorts", "live", "v"):
            vid = parts[1]
    else:
        raise ValueError("Unsupported URL. Please provide a valid youtube.com or youtu.be link.")

    if not _VIDEO_ID_RE.match(vid):
        raise ValueError("Invalid YouTube video ID in URL.")

    return vid, f"https://www.youtube.com/watch?v={vid}"


def parse_iso8601_duration(iso_dur: str) -> int:
    m = _ISO_DUR_RE.match((iso_dur or "").strip())
    if not m:
        return 0
    h = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    secs = int(m.group(3) or 0)
    return h * 3600 + mins * 60 + secs


def extract_chapters(description: str) -> List[Dict[str, Any]]:
    chapters: List[Dict[str, Any]] = []
    for line in (description or "").splitlines():
        m = _CHAPTER_LINE_RE.match(line)
        if not m:
            continue
        h = int(m.group(1) or 0)
        mm = int(m.group(2) or 0)
        ss = int(m.group(3) or 0)
        title = m.group(4).strip()
        if title and len(title) <= 160:
            chapters.append({"timestamp_sec": h * 3600 + mm * 60 + ss, "title": title})
    return chapters[:50]


class YouTubeLearningService:
    """YouTube Video Integration & Academic Classification Service."""

    def __init__(
        self,
        *,
        repo: StudyRepository,
        brain: Any = None,
        assessments: Any = None,
        notify: Optional[Callable[[Dict[str, Any]], None]] = None,
        http_client_factory: Optional[Callable[[], httpx.Client]] = None,
    ) -> None:
        self.repo = repo
        self.brain = brain
        self.assessments = assessments
        self.notify = notify
        self._http_client_factory = http_client_factory or (lambda: httpx.Client(timeout=12.0, follow_redirects=True))

    def _emit_sync(self, kind: str = "youtube_updated") -> None:
        if callable(self.notify):
            try:
                self.notify({"type": kind, "surface": "youtube"})
            except Exception:
                pass

    def _decode_video(self, row: Any) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["chapters"] = json.loads(d.get("chapters_json") or "[]")
        except Exception:
            d["chapters"] = []
        d["embed_allowed"] = bool(d.get("embed_allowed", 1))
        d["embed_url"] = f"https://www.youtube.com/embed/{d['video_id']}?enablejsapi=1&rel=0"
        return d

    # ------------------------------------------------------------------
    # Metadata & Transcript Fetching
    # ------------------------------------------------------------------
    def fetch_video_metadata(self, video_id: str, canonical_url: str) -> Dict[str, Any]:
        meta: Dict[str, Any] = {
            "title": f"YouTube Video ({video_id})",
            "channel_title": "",
            "description": "",
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "duration_sec": 0,
            "embed_allowed": True,
            "chapters": [],
            "transcript_text": "",
            "transcript_status": "unavailable",
        }
        with self._http_client_factory() as client:
            # 1. Official YouTube oEmbed (no API key required)
            try:
                oe = client.get(
                    "https://www.youtube.com/oembed",
                    params={"url": canonical_url, "format": "json"},
                )
                if oe.status_code == 200:
                    oj = oe.json()
                    if oj.get("title"):
                        meta["title"] = str(oj["title"]).strip()
                    if oj.get("author_name"):
                        meta["channel_title"] = str(oj["author_name"]).strip()
                    if oj.get("thumbnail_url"):
                        meta["thumbnail_url"] = str(oj["thumbnail_url"]).strip()
            except Exception:
                logger.debug("oEmbed fetch failed for %s", video_id, exc_info=True)

            # 2. Optional YouTube Data API v3 (if YOUTUBE_API_KEY configured)
            if config.YOUTUBE_API_KEY:
                try:
                    api_resp = client.get(
                        "https://www.googleapis.com/youtube/v3/videos",
                        params={
                            "part": "snippet,contentDetails,status",
                            "id": video_id,
                            "key": config.YOUTUBE_API_KEY,
                        },
                    )
                    if api_resp.status_code == 200:
                        items = api_resp.json().get("items") or []
                        if items:
                            item = items[0]
                            snip = item.get("snippet") or {}
                            cd = item.get("contentDetails") or {}
                            st = item.get("status") or {}
                            if snip.get("title"):
                                meta["title"] = str(snip["title"]).strip()
                            if snip.get("channelTitle"):
                                meta["channel_title"] = str(snip["channelTitle"]).strip()
                            if snip.get("description"):
                                meta["description"] = str(snip["description"]).strip()
                            meta["duration_sec"] = parse_iso8601_duration(cd.get("duration") or "")
                            if "embeddable" in st:
                                meta["embed_allowed"] = bool(st["embeddable"])
                except Exception:
                    logger.debug("YouTube Data API fetch failed for %s", video_id, exc_info=True)

            # 3. Best-effort public timedtext caption fetch (strictly honest if unavailable)
            try:
                tt = client.get(
                    "https://www.youtube.com/api/timedtext",
                    params={"lang": "en", "v": video_id},
                )
                if tt.status_code == 200 and tt.text and "<text" in tt.text:
                    root = ET.fromstring(tt.text)
                    lines = ["".join(el.itertext()).strip() for el in root.findall(".//text")]
                    joined = " ".join(l for l in lines if l)
                    if len(joined) >= 40:
                        meta["transcript_text"] = joined[:30000]
                        meta["transcript_status"] = "available"
            except Exception:
                pass

        if meta["description"]:
            meta["chapters"] = extract_chapters(meta["description"])
        return meta

    # ------------------------------------------------------------------
    # Confidence-Aware Academic Classification
    # ------------------------------------------------------------------
    def classify_video(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        subjects = self.repo.list_subjects(include_archived=False)
        goals = self.repo.list_academic_goals(status="active")
        nodes: List[Dict[str, Any]] = []
        for g in goals:
            nodes.extend(self.repo.list_academic_nodes(g["id"]))

        text_blob = " ".join(
            [
                meta.get("title") or "",
                meta.get("description") or "",
                " ".join(c.get("title", "") for c in (meta.get("chapters") or [])),
                (meta.get("transcript_text") or "")[:2000],
            ]
        ).lower()
        tokens = set(re.findall(r"[a-z0-9]{3,}", text_blob))

        best_subject_id: Optional[int] = None
        best_subject_score = 0.0
        for s in subjects:
            s_tokens = set(re.findall(r"[a-z0-9]{3,}", (s.get("name") or "").lower()))
            if not s_tokens:
                continue
            overlap = len(tokens & s_tokens) / max(1, len(s_tokens))
            if (s.get("name") or "").lower() in text_blob:
                overlap = max(overlap, 0.85)
            if overlap > best_subject_score:
                best_subject_score = overlap
                best_subject_id = int(s["id"])

        best_chapter_id: Optional[str] = None
        best_topic_id: Optional[str] = None
        best_node_score = 0.0
        for n in nodes:
            if best_subject_id is not None and n.get("subject_id") not in (None, best_subject_id):
                continue
            n_tokens = set(re.findall(r"[a-z0-9]{3,}", (n.get("title") or "").lower()))
            if not n_tokens:
                continue
            overlap = len(tokens & n_tokens) / max(1, len(n_tokens))
            if (n.get("title") or "").lower() in text_blob:
                overlap = max(overlap, 0.82)
            if overlap > best_node_score:
                best_node_score = overlap
                if n.get("node_type") in ("chapter", "course"):
                    best_chapter_id = n["id"]
                else:
                    best_topic_id = n["id"]
                    if n.get("parent_node_id"):
                        best_chapter_id = n["parent_node_id"]

        confidence = round(min(1.0, max(best_subject_score, best_node_score)), 2)
        if best_subject_id is None and best_topic_id is None and best_chapter_id is None:
            return {
                "subject_id": None,
                "chapter_node_id": None,
                "topic_node_id": None,
                "subtopic_text": "",
                "confidence": 0.0,
                "classification_status": "needs_review",
                "needs_confirmation": True,
                "reason": "No matching subject or topic found in your academic hierarchy. Please choose where to save this video.",
            }

        needs_confirm = confidence < 0.75
        return {
            "subject_id": best_subject_id,
            "chapter_node_id": best_chapter_id,
            "topic_node_id": best_topic_id,
            "subtopic_text": "",
            "confidence": confidence,
            "classification_status": "needs_review" if needs_confirm else "confirmed",
            "needs_confirmation": needs_confirm,
            "reason": (
                "Low-confidence match; please confirm the academic location."
                if needs_confirm
                else "Matched existing Study Space academic hierarchy."
            ),
        }

    # ------------------------------------------------------------------
    # CRUD, Progress & Notes
    # ------------------------------------------------------------------
    def add_video(
        self,
        *,
        url: str,
        subject_id: Optional[int] = None,
        chapter_node_id: Optional[str] = None,
        topic_node_id: Optional[str] = None,
        subtopic_text: str = "",
    ) -> Dict[str, Any]:
        vid, canonical_url = parse_youtube_url(url)
        with self.repo._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM youtube_videos WHERE video_id = ? AND owner_key = 'primary'", (vid,)
            ).fetchone()
            if existing:
                return {
                    "video": self._decode_video(existing),
                    "already_saved": True,
                    "classification": None,
                }

        meta = self.fetch_video_metadata(vid, canonical_url)
        cls = self.classify_video(meta)

        final_subject_id = subject_id if subject_id is not None else cls["subject_id"]
        final_chapter_id = chapter_node_id if chapter_node_id is not None else cls["chapter_node_id"]
        final_topic_id = topic_node_id if topic_node_id is not None else cls["topic_node_id"]
        final_subtopic = (subtopic_text or cls.get("subtopic_text") or "").strip()
        cls_status = "confirmed" if subject_id is not None else cls["classification_status"]

        rec_id = str(uuid.uuid4())
        now = time.time()
        with self.repo._connect() as conn:
            conn.execute(
                """INSERT INTO youtube_videos
                   (id, owner_key, video_id, url, title, channel_title, description, thumbnail_url,
                    duration_sec, embed_allowed, chapters_json, transcript_text, transcript_status,
                    ai_summary, classification_confidence, classification_status,
                    subject_id, chapter_node_id, topic_node_id, subtopic_text,
                    watched_sec, last_position_sec, progress_pct, completion_status,
                    created_at, updated_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, 0, 0, 0.0, 'not_started', ?, ?)""",
                (
                    rec_id,
                    vid,
                    canonical_url,
                    meta["title"],
                    meta["channel_title"],
                    meta["description"],
                    meta["thumbnail_url"],
                    int(meta["duration_sec"] or 0),
                    1 if meta["embed_allowed"] else 0,
                    json.dumps(meta["chapters"]),
                    meta["transcript_text"],
                    meta["transcript_status"],
                    float(cls["confidence"]),
                    cls_status,
                    final_subject_id,
                    final_chapter_id,
                    final_topic_id,
                    final_subtopic,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM youtube_videos WHERE id = ?", (rec_id,)).fetchone()
        self._emit_sync("youtube_updated")
        return {
            "video": self._decode_video(row),
            "already_saved": False,
            "classification": cls,
        }

    def list_videos(
        self,
        *,
        subject_id: Optional[int] = None,
        completion_status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["owner_key = 'primary'"]
        params: List[Any] = []
        if subject_id is not None:
            clauses.append("subject_id = ?")
            params.append(subject_id)
        if completion_status:
            clauses.append("completion_status = ?")
            params.append(completion_status)
        if search:
            clauses.append("(LOWER(title) LIKE ? OR LOWER(subtopic_text) LIKE ?)")
            q = f"%{search.strip().lower()}%"
            params.extend([q, q])
        sql = f"SELECT * FROM youtube_videos WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC"
        with self.repo._connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [self._decode_video(r) for r in rows]

    def get_video(self, record_id: str) -> Dict[str, Any]:
        with self.repo._connect() as conn:
            row = conn.execute(
                "SELECT * FROM youtube_videos WHERE id = ? AND owner_key = 'primary'", (record_id,)
            ).fetchone()
            if not row:
                raise KeyError(f"YouTube video '{record_id}' not found.")
            notes = [
                dict(n)
                for n in conn.execute(
                    "SELECT * FROM youtube_video_notes WHERE video_record_id = ? ORDER BY timestamp_sec ASC, created_at ASC",
                    (record_id,),
                ).fetchall()
            ]
        v = self._decode_video(row)
        v["notes"] = notes
        return v

    def update_video(self, record_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {
            "subject_id", "chapter_node_id", "topic_node_id", "subtopic_text",
            "classification_status", "embed_allowed", "completion_status",
        }
        clean = {k: v for k, v in updates.items() if k in allowed}
        if "embed_allowed" in clean:
            clean["embed_allowed"] = 1 if clean["embed_allowed"] else 0
        if not clean:
            return self.get_video(record_id)
        clean["updated_at"] = time.time()
        sets = ", ".join(f"{k} = ?" for k in clean)
        vals = list(clean.values()) + [record_id]
        with self.repo._connect() as conn:
            cur = conn.execute(
                f"UPDATE youtube_videos SET {sets} WHERE id = ? AND owner_key = 'primary'",
                tuple(vals),
            )
            if cur.rowcount == 0:
                raise KeyError(f"YouTube video '{record_id}' not found.")
        self._emit_sync("youtube_updated")
        return self.get_video(record_id)

    def update_progress(
        self,
        record_id: str,
        *,
        last_position_sec: int,
        watched_delta_sec: int = 0,
        duration_sec: Optional[int] = None,
    ) -> Dict[str, Any]:
        v = self.get_video(record_id)
        dur = max(0, int(duration_sec if duration_sec and duration_sec > 0 else v.get("duration_sec") or 0))
        pos = max(0, int(last_position_sec))
        watched = max(0, int(v.get("watched_sec") or 0) + max(0, int(watched_delta_sec)))
        pct = min(100.0, round((pos / dur) * 100.0, 1)) if dur > 0 else float(v.get("progress_pct") or 0.0)
        status = v.get("completion_status") or "not_started"
        if pct >= 90.0:
            status = "completed"
        elif pos > 0 or watched > 0:
            if status != "completed":
                status = "in_progress"
        now = time.time()
        with self.repo._connect() as conn:
            conn.execute(
                """UPDATE youtube_videos
                   SET duration_sec = ?, last_position_sec = ?, watched_sec = ?,
                       progress_pct = ?, completion_status = ?, last_watched_at = ?, updated_at = ?
                   WHERE id = ? AND owner_key = 'primary'""",
                (dur, pos, watched, pct, status, now, now, record_id),
            )
        self._emit_sync("youtube_updated")
        return self.get_video(record_id)

    def delete_video(self, record_id: str) -> Dict[str, Any]:
        with self.repo._connect() as conn:
            cur = conn.execute(
                "DELETE FROM youtube_videos WHERE id = ? AND owner_key = 'primary'", (record_id,)
            )
            if cur.rowcount == 0:
                raise KeyError(f"YouTube video '{record_id}' not found.")
        self._emit_sync("youtube_updated")
        return {"deleted": True, "id": record_id}

    def add_note(self, record_id: str, *, timestamp_sec: int = 0, content: str, topic_node_id: Optional[str] = None) -> Dict[str, Any]:
        clean = (content or "").strip()
        if not clean:
            raise ValueError("Note content is required.")
        self.get_video(record_id)
        note_id = str(uuid.uuid4())
        now = time.time()
        with self.repo._connect() as conn:
            conn.execute(
                """INSERT INTO youtube_video_notes
                   (id, owner_key, video_record_id, timestamp_sec, content, topic_node_id, created_at, updated_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, ?)""",
                (note_id, record_id, max(0, int(timestamp_sec)), clean, topic_node_id, now, now),
            )
            row = conn.execute("SELECT * FROM youtube_video_notes WHERE id = ?", (note_id,)).fetchone()
        self._emit_sync("youtube_updated")
        return dict(row)

    def delete_note(self, record_id: str, note_id: str) -> Dict[str, Any]:
        with self.repo._connect() as conn:
            cur = conn.execute(
                "DELETE FROM youtube_video_notes WHERE id = ? AND video_record_id = ? AND owner_key = 'primary'",
                (note_id, record_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Note '{note_id}' not found.")
        self._emit_sync("youtube_updated")
        return {"deleted": True, "id": note_id}

    # ------------------------------------------------------------------
    # Transcript-Honest Summarization & Assessment Integration
    # ------------------------------------------------------------------
    def generate_summary(self, record_id: str) -> Dict[str, Any]:
        v = self.get_video(record_id)
        transcript = (v.get("transcript_text") or "").strip()
        if v.get("transcript_status") != "available" or not transcript:
            raise ValueError(
                "Transcript/captions are unavailable for this video. ULTRON cannot generate a "
                "transcript-based summary without accessible transcript content."
            )

        summary_text = ""
        if self.brain is not None:
            try:
                prompt = (
                    f"Summarize this educational YouTube video accurately based ONLY on the transcript below.\n"
                    f"Title: {v['title']}\n\nTranscript:\n{transcript[:12000]}\n\n"
                    "Provide: 1) Core topic, 2) Key concepts/takeaways (bullets)."
                )
                summary_text = (self.brain._call_gemini_or_ollama(prompt) or "").strip()
            except Exception:
                summary_text = ""

        if not summary_text:
            # Deterministic extractive summary fallback
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", transcript) if len(s.strip()) > 25]
            summary_text = " ".join(sentences[:5]) or transcript[:500]

        with self.repo._connect() as conn:
            conn.execute(
                "UPDATE youtube_videos SET ai_summary = ?, updated_at = ? WHERE id = ?",
                (summary_text, time.time(), record_id),
            )
        self._emit_sync("youtube_updated")
        return {"summary": summary_text, "transcript_status": v["transcript_status"]}

    def generate_quiz(self, record_id: str, *, num_questions: int = 3) -> Dict[str, Any]:
        v = self.get_video(record_id)
        transcript = (v.get("transcript_text") or "").strip()
        notes_text = "\n".join(n.get("content", "") for n in (v.get("notes") or [])).strip()
        source_text = "\n".join(p for p in (transcript, notes_text) if p).strip()
        if len(source_text) < 80:
            raise ValueError(
                "Insufficient accessible learning content (transcript or video notes) to generate "
                "reliable practice questions for this video."
            )
        if self.assessments is None:
            raise ValueError("Assessment service is not attached.")

        assessment = self.assessments.generate_assessment(
            title=f"Video Quiz: {v['title'][:60]}",
            topic=f"{v['title']} ({source_text[:1200]})",
            assessment_type="quiz",
            subject_id=v.get("subject_id"),
            node_id=v.get("topic_node_id") or v.get("chapter_node_id"),
            question_count=max(1, min(10, int(num_questions))),
        )
        return {"assessment": assessment}
