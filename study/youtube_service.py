"""Phase 8.1 / Final Phase 9: YouTube Learning Integration Service for Study Space.

Provides:
- YouTube URL parsing & validation (watch, youtu.be, embed, shorts, live).
- Metadata fetching via official YouTube oEmbed + optional YouTube Data API v3,
  with graceful handling for unavailable, private, deleted, and embed-restricted videos.
- Chapter timestamp extraction from video descriptions.
- Safe transcript/caption retrieval with strict availability honesty
  (never fabricates transcript summaries or quizzes when captions are unavailable).
- AI + lexical confidence-aware academic classification against existing
  Subject -> Course/Chapter -> Topic -> Subtopic hierarchy (no duplicate creation).
- Genuine wall-clock watch-time tracking with watch_token anti-duplicate idempotency,
  resume position, timestamped notes, Knowledge Library synchronization, and quiz generation.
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


def _strip_json_fence(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


class YouTubeLearningService:
    """YouTube Video Integration, Genuine Watch Tracking & Academic Classification Service."""

    def __init__(
        self,
        *,
        repo: StudyRepository,
        brain: Any = None,
        assessments: Any = None,
        knowledge: Any = None,
        notify: Optional[Callable[[Dict[str, Any]], None]] = None,
        http_client_factory: Optional[Callable[[], httpx.Client]] = None,
    ) -> None:
        self.repo = repo
        self.brain = brain
        self.assessments = assessments
        self.knowledge = knowledge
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
        d["availability_status"] = d.get("availability_status") or ("available" if d["embed_allowed"] else "embed_restricted")
        d["embed_url"] = f"https://www.youtube.com/embed/{d['video_id']}?enablejsapi=1&rel=0"
        return d

    # ------------------------------------------------------------------
    # Metadata & Transcript Fetching (with Graceful Availability Checks)
    # ------------------------------------------------------------------
    def fetch_video_metadata(self, video_id: str, canonical_url: str) -> Dict[str, Any]:
        meta: Dict[str, Any] = {
            "title": f"YouTube Video ({video_id})",
            "channel_title": "",
            "description": "",
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "duration_sec": 0,
            "embed_allowed": True,
            "availability_status": "available",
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
                elif oe.status_code in (401, 403):
                    meta["embed_allowed"] = False
                    meta["availability_status"] = "embed_restricted"
                elif oe.status_code == 404:
                    meta["embed_allowed"] = False
                    meta["availability_status"] = "unavailable"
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
                        if not items:
                            meta["embed_allowed"] = False
                            meta["availability_status"] = "unavailable"
                        else:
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
                            if st.get("privacyStatus") == "private":
                                meta["embed_allowed"] = False
                                meta["availability_status"] = "unavailable"
                            elif "embeddable" in st and not st["embeddable"]:
                                meta["embed_allowed"] = False
                                meta["availability_status"] = "embed_restricted"
                except Exception:
                    logger.debug("YouTube Data API fetch failed for %s", video_id, exc_info=True)

            # 3. Best-effort public timedtext caption fetch (strictly honest if unavailable)
            if meta["availability_status"] != "unavailable":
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
    # AI + Lexical Confidence-Aware Academic Organization
    # ------------------------------------------------------------------
    def _load_hierarchy_context(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        subjects = self.repo.list_subjects(include_archived=False)
        goals = self.repo.list_academic_goals(status="active")
        nodes: List[Dict[str, Any]] = []
        for g in goals:
            nodes.extend(self.repo.list_academic_nodes(g["id"]))
        return subjects, goals, nodes

    def _try_ai_classify(
        self,
        meta: Dict[str, Any],
        subjects: List[Dict[str, Any]],
        nodes: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        if self.brain is None or not hasattr(self.brain, "_call_gemini_or_ollama"):
            return None
        if not subjects and not nodes:
            return None

        subj_lines = [f"{s['id']}: {s['name']}" for s in subjects[:30]]
        node_lines = [
            f"{n['id']} | type={n.get('node_type')} | subject_id={n.get('subject_id')} | parent={n.get('parent_node_id')} | title={n['title']}"
            for n in nodes[:80]
        ]
        transcript_note = (
            f"Transcript excerpt:\n{meta['transcript_text'][:2500]}"
            if meta.get("transcript_status") == "available" and meta.get("transcript_text")
            else "Transcript: UNAVAILABLE (do not invent transcript details)."
        )
        chapters_str = "; ".join(c.get("title", "") for c in (meta.get("chapters") or [])[:15])
        prompt = (
            "Classify this educational YouTube video into the user's existing Study Space hierarchy.\n"
            "Return ONLY valid JSON with keys:\n"
            '{"subject_id": int|null, "chapter_node_id": str|null, "topic_node_id": str|null, '
            '"subtopic_text": str, "suggested_new_topic": str, "confidence": float(0..1), "reason": str}\n'
            "Rules:\n"
            "- Only use existing IDs from the lists below. Never invent IDs.\n"
            "- If uncertain or no good match, keep confidence < 0.70.\n\n"
            f"Video Title: {meta.get('title')}\n"
            f"Channel: {meta.get('channel_title')}\n"
            f"Description: {(meta.get('description') or '')[:800]}\n"
            f"Chapters: {chapters_str}\n"
            f"{transcript_note}\n\n"
            f"Subjects:\n{chr(10).join(subj_lines) or 'None'}\n\n"
            f"Hierarchy Nodes:\n{chr(10).join(node_lines) or 'None'}\n"
        )
        try:
            raw = self.brain._call_gemini_or_ollama(prompt)
            if not raw:
                return None
            parsed = json.loads(_strip_json_fence(raw))
            if not isinstance(parsed, dict):
                return None
            valid_sids = {int(s["id"]) for s in subjects}
            valid_nids = {n["id"] for n in nodes}
            sid = parsed.get("subject_id")
            if sid is not None:
                try:
                    sid = int(sid)
                except Exception:
                    sid = None
                if sid not in valid_sids:
                    sid = None
            cid = parsed.get("chapter_node_id")
            if cid not in valid_nids:
                cid = None
            tid = parsed.get("topic_node_id")
            if tid not in valid_nids:
                tid = None
            conf = max(0.0, min(1.0, float(parsed.get("confidence") or 0.0)))
            return {
                "subject_id": sid,
                "chapter_node_id": cid,
                "topic_node_id": tid,
                "subtopic_text": str(parsed.get("subtopic_text") or "")[:180].strip(),
                "suggested_new_topic": str(parsed.get("suggested_new_topic") or "")[:120].strip(),
                "confidence": round(conf, 2),
                "reason": str(parsed.get("reason") or "AI classification based on available metadata.")[:220],
            }
        except Exception:
            return None

    def classify_video(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        subjects, goals, nodes = self._load_hierarchy_context()
        ai_res = self._try_ai_classify(meta, subjects, nodes)
        if ai_res is not None and (ai_res["subject_id"] is not None or ai_res["topic_node_id"] is not None):
            needs_confirm = ai_res["confidence"] < 0.70
            return {
                **ai_res,
                "classification_status": "needs_review" if needs_confirm else "confirmed",
                "needs_confirmation": needs_confirm,
            }

        text_parts = [
            meta.get("title") or "",
            meta.get("description") or "",
            " ".join(c.get("title", "") for c in (meta.get("chapters") or [])),
        ]
        if meta.get("transcript_status") == "available" and meta.get("transcript_text"):
            text_parts.append(meta["transcript_text"][:2500])
        text_blob = " ".join(text_parts).lower()
        tokens = set(re.findall(r"[a-z0-9]{3,}", text_blob))

        best_subject_id: Optional[int] = None
        best_subject_score = 0.0
        for s in subjects:
            s_name = (s.get("name") or "").lower()
            s_tokens = set(re.findall(r"[a-z0-9]{3,}", s_name))
            if not s_tokens:
                continue
            overlap = len(tokens & s_tokens) / max(1, len(s_tokens))
            if s_name and s_name in text_blob:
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
            n_title = (n.get("title") or "").lower()
            n_tokens = set(re.findall(r"[a-z0-9]{3,}", n_title))
            if not n_tokens:
                continue
            overlap = len(tokens & n_tokens) / max(1, len(n_tokens))
            if n_title and n_title in text_blob:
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
                "suggested_new_topic": "",
                "confidence": 0.0,
                "classification_status": "needs_review",
                "needs_confirmation": True,
                "reason": "No matching subject or topic found in your Study Space hierarchy. Please choose or create a location.",
            }

        needs_confirm = confidence < 0.70
        return {
            "subject_id": best_subject_id,
            "chapter_node_id": best_chapter_id,
            "topic_node_id": best_topic_id,
            "subtopic_text": "",
            "suggested_new_topic": "",
            "confidence": confidence,
            "classification_status": "needs_review" if needs_confirm else "confirmed",
            "needs_confirmation": needs_confirm,
            "reason": (
                "Classification confidence is below threshold; please confirm the Study Space topic."
                if needs_confirm
                else "Automatically associated with existing Study Space academic hierarchy."
            ),
        }

    def ensure_topic_node(
        self,
        *,
        title: str,
        subject_id: Optional[int] = None,
        goal_id: Optional[str] = None,
        parent_node_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Finds an existing topic case-insensitively or creates one without duplicating."""
        clean_title = (title or "").strip()[:120]
        if not clean_title:
            raise ValueError("Topic title is required.")
        goals = self.repo.list_academic_goals(status="active")
        target_goal_id = goal_id
        if not target_goal_id and subject_id is not None:
            for g in goals:
                if g.get("subject_id") == subject_id:
                    target_goal_id = g["id"]
                    break
        if not target_goal_id and goals:
            target_goal_id = goals[0]["id"]
        if not target_goal_id:
            subj_name = "General Study"
            if subject_id is not None:
                for s in self.repo.list_subjects(include_archived=True):
                    if int(s["id"]) == int(subject_id):
                        subj_name = s["name"]
                        break
            created_goal = self.repo.create_academic_goal(
                title=f"{subj_name} Plan",
                subject_id=subject_id,
            )
            target_goal_id = created_goal["id"]

        existing_nodes = self.repo.list_academic_nodes(target_goal_id)
        for n in existing_nodes:
            if (n.get("title") or "").strip().lower() == clean_title.lower():
                return n

        return self.repo.create_academic_node(
            goal_id=target_goal_id,
            node_type="topic",
            title=clean_title,
            parent_node_id=parent_node_id,
            subject_id=subject_id,
        )

    # ------------------------------------------------------------------
    # Knowledge Library Synchronization
    # ------------------------------------------------------------------
    def _sync_to_knowledge_library(self, video: Dict[str, Any]) -> Optional[str]:
        if self.knowledge is None:
            return None
        try:
            topic_label = video.get("subtopic_text") or ""
            if not topic_label and video.get("topic_node_id"):
                node = self.repo.get_academic_node(video["topic_node_id"])
                if node:
                    topic_label = node.get("title") or ""

            lines = [
                f"# {video.get('title') or 'YouTube Video'}",
                f"- Source URL: {video.get('url')}",
                f"- Channel: {video.get('channel_title') or 'YouTube'}",
                f"- Transcript Status: {video.get('transcript_status')}",
            ]
            if video.get("description"):
                lines.append("\n## Description\n" + video["description"][:1500])
            if video.get("chapters"):
                ch_lines = [f"- {c.get('timestamp_sec', 0)}s: {c.get('title', '')}" for c in video["chapters"]]
                lines.append("\n## Chapters\n" + "\n".join(ch_lines))
            if video.get("transcript_status") == "available" and video.get("transcript_text"):
                lines.append("\n## Transcript\n" + video["transcript_text"][:15000])
            else:
                lines.append("\n## Transcript\nTranscript/captions unavailable for this video.")
            if video.get("ai_summary"):
                lines.append("\n## Summary\n" + video["ai_summary"])

            content_bytes = "\n".join(lines).encode("utf-8")
            old_doc_id = (video.get("knowledge_doc_id") or "").strip()
            if old_doc_id:
                try:
                    self.knowledge.delete_document(old_doc_id)
                except Exception:
                    pass

            doc = self.knowledge.upload_document(
                raw_bytes=content_bytes,
                filename=f"youtube_{video['video_id']}.md",
                title=f"[YouTube] {video.get('title') or video['video_id']}"[:140],
                folder="YouTube Lectures",
                tags=["youtube", "video"],
                subject_id=video.get("subject_id"),
                topic_text=topic_label[:90],
            )
            doc_id = doc["id"]
            with self.repo._connect() as conn:
                conn.execute(
                    "UPDATE youtube_videos SET knowledge_doc_id = ? WHERE id = ?",
                    (doc_id, video["id"]),
                )
            return doc_id
        except Exception:
            logger.debug("Knowledge library sync skipped for video %s", video.get("id"), exc_info=True)
            return None

    # ------------------------------------------------------------------
    # CRUD, Genuine Progress & Notes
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
                decoded = self._decode_video(existing)
                return {
                    "video": decoded,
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
                    duration_sec, embed_allowed, availability_status, chapters_json, transcript_text, transcript_status,
                    ai_summary, classification_confidence, classification_status,
                    subject_id, chapter_node_id, topic_node_id, subtopic_text,
                    watched_sec, last_position_sec, progress_pct, completion_status,
                    knowledge_doc_id, last_watch_token, created_at, updated_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, 0, 0, 0.0, 'not_started', '', '', ?, ?)""",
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
                    meta["availability_status"],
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
        decoded = self._decode_video(row)
        doc_id = self._sync_to_knowledge_library(decoded)
        if doc_id:
            decoded["knowledge_doc_id"] = doc_id
        self._emit_sync("youtube_updated")
        return {
            "video": decoded,
            "already_saved": False,
            "classification": cls,
        }

    def list_videos(
        self,
        *,
        subject_id: Optional[int] = None,
        topic_node_id: Optional[str] = None,
        completion_status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["owner_key = 'primary'"]
        params: List[Any] = []
        if subject_id is not None:
            clauses.append("subject_id = ?")
            params.append(subject_id)
        if topic_node_id:
            clauses.append("topic_node_id = ?")
            params.append(topic_node_id)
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
        clean = dict(updates)
        new_topic_title = (clean.pop("new_topic_title", None) or "").strip()
        goal_id = clean.pop("goal_id", None)
        if new_topic_title:
            cur = self.get_video(record_id)
            subj = clean.get("subject_id", cur.get("subject_id"))
            node = self.ensure_topic_node(
                title=new_topic_title,
                subject_id=subj,
                goal_id=goal_id,
                parent_node_id=clean.get("chapter_node_id", cur.get("chapter_node_id")),
            )
            clean["topic_node_id"] = node["id"]
            if node.get("parent_node_id") and "chapter_node_id" not in clean:
                clean["chapter_node_id"] = node["parent_node_id"]

        allowed = {
            "subject_id", "chapter_node_id", "topic_node_id", "subtopic_text",
            "classification_status", "embed_allowed", "availability_status", "completion_status",
        }
        filtered = {k: v for k, v in clean.items() if k in allowed}
        if "embed_allowed" in filtered:
            filtered["embed_allowed"] = 1 if filtered["embed_allowed"] else 0
            if not filtered["embed_allowed"] and "availability_status" not in filtered:
                filtered["availability_status"] = "embed_restricted"
        if not filtered:
            return self.get_video(record_id)
        filtered["updated_at"] = time.time()
        sets = ", ".join(f"{k} = ?" for k in filtered)
        vals = list(filtered.values()) + [record_id]
        with self.repo._connect() as conn:
            cur = conn.execute(
                f"UPDATE youtube_videos SET {sets} WHERE id = ? AND owner_key = 'primary'",
                tuple(vals),
            )
            if cur.rowcount == 0:
                raise KeyError(f"YouTube video '{record_id}' not found.")
        updated = self.get_video(record_id)
        if any(k in filtered for k in ("subject_id", "topic_node_id", "subtopic_text", "classification_status")):
            self._sync_to_knowledge_library(updated)
            updated = self.get_video(record_id)
        self._emit_sync("youtube_updated")
        return updated

    def update_progress(
        self,
        record_id: str,
        *,
        last_position_sec: int,
        watched_delta_sec: int = 0,
        duration_sec: Optional[int] = None,
        watch_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        v = self.get_video(record_id)
        dur = max(0, int(duration_sec if duration_sec and duration_sec > 0 else v.get("duration_sec") or 0))
        pos = max(0, int(last_position_sec))
        if dur > 0:
            pos = min(pos, dur)

        clean_tok = (watch_token or "").strip()[:80]
        is_duplicate_token = bool(clean_tok and clean_tok == (v.get("last_watch_token") or ""))
        delta = 0 if is_duplicate_token else max(0, min(3600, int(watched_delta_sec)))
        watched = max(0, int(v.get("watched_sec") or 0) + delta)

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
                       progress_pct = ?, completion_status = ?, last_watch_token = ?,
                       last_watched_at = ?, updated_at = ?
                   WHERE id = ? AND owner_key = 'primary'""",
                (dur, pos, watched, pct, status, clean_tok or v.get("last_watch_token") or "", now, now, record_id),
            )
        self._emit_sync("youtube_updated")
        return self.get_video(record_id)

    def delete_video(self, record_id: str) -> Dict[str, Any]:
        v = self.get_video(record_id)
        doc_id = (v.get("knowledge_doc_id") or "").strip()
        with self.repo._connect() as conn:
            cur = conn.execute(
                "DELETE FROM youtube_videos WHERE id = ? AND owner_key = 'primary'", (record_id,)
            )
            if cur.rowcount == 0:
                raise KeyError(f"YouTube video '{record_id}' not found.")
        if doc_id and self.knowledge is not None:
            try:
                self.knowledge.delete_document(doc_id)
            except Exception:
                pass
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
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", transcript) if len(s.strip()) > 25]
            summary_text = " ".join(sentences[:5]) or transcript[:500]

        with self.repo._connect() as conn:
            conn.execute(
                "UPDATE youtube_videos SET ai_summary = ?, updated_at = ? WHERE id = ?",
                (summary_text, time.time(), record_id),
            )
        updated = self.get_video(record_id)
        self._sync_to_knowledge_library(updated)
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
