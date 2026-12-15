"""Phase 8.1 / 9: Complete YouTube Learning Integration Service for ULTRON.

Unifies:
- YouTube URL validation & canonical deduplication (watch, youtu.be, embed, shorts, live).
- Metadata, chapters, and honest caption/transcript retrieval (never fabricates transcripts).
- Full 7-level automatic academic classification (Goal -> Exam -> Course -> Subject -> Chapter -> Topic -> Subtopic)
  with user correction propagation and classification history.
- Automated source-grounded learning materials (summary, key concepts, chapter notes, flashcards, quizzes)
  stored in the shared Knowledge Library.
- Unified timestamped notes shared across Video Library, Notes & Journal, AI Mentor, and Main ULTRON.
- Four independent progress metrics: actual wall-clock watch time, unique video coverage intervals,
  LWW-synchronized resume position, and session/rewatch/topic learning analytics.
- Idempotent real-time + offline queue synchronization backed by SQLite / Neon PostgreSQL.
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
from memory.db_backend import DBIntegrityError
from study.repository import StudyRepository, local_day_key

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


def format_timestamp(sec: Any) -> str:
    s = max(0, int(float(sec or 0)))
    h = s // 3600
    m = (s % 3600) // 60
    r = s % 60
    return f"{h}:{m:02d}:{r:02d}" if h > 0 else f"{m:02d}:{r:02d}"


def merge_watched_segments(
    existing_segments: List[Any],
    new_segments: List[Any],
    *,
    duration_sec: int = 0,
    max_delta_sec: Optional[int] = None,
    playback_rate: float = 1.0,
) -> Tuple[List[List[int]], int, int]:
    """Merges watched [start, end] playback segments without inflating on rewatches or seeks."""
    def _clean(raw_list: List[Any], *, enforce_cap: bool) -> List[Tuple[int, int]]:
        cleaned: List[Tuple[int, int]] = []
        cap = None
        if enforce_cap and max_delta_sec is not None:
            rate = max(0.25, min(4.0, float(playback_rate or 1.0)))
            cap = max(8.0, float(max_delta_sec) * max(1.0, rate) + 6.0)
        for seg in raw_list or []:
            if not isinstance(seg, (list, tuple)) or len(seg) < 2:
                continue
            try:
                s = float(seg[0])
                e = float(seg[1])
            except (TypeError, ValueError):
                continue
            if s < 0:
                s = 0.0
            if duration_sec > 0:
                s = min(s, float(duration_sec))
                e = min(e, float(duration_sec))
            if e <= s:
                continue
            if cap is not None and (e - s) > cap:
                # Reject oversized jump spans caused by seeking across unwatched ranges
                continue
            cleaned.append((int(round(s)), int(round(e))))
        return cleaned

    def _merge(pairs: List[Tuple[int, int]]) -> List[List[int]]:
        if not pairs:
            return []
        ordered = sorted(pairs, key=lambda p: (p[0], p[1]))
        merged: List[List[int]] = [[ordered[0][0], ordered[0][1]]]
        for s, e in ordered[1:]:
            if s <= merged[-1][1] + 1:
                if e > merged[-1][1]:
                    merged[-1][1] = e
            else:
                merged.append([s, e])
        return merged

    prev_merged = _merge(_clean(existing_segments, enforce_cap=False))
    prev_unique = sum(e - s for s, e in prev_merged)

    combined = [(s, e) for s, e in prev_merged] + _clean(new_segments, enforce_cap=True)
    next_merged = _merge(combined)
    next_unique = sum(e - s for s, e in next_merged)
    return next_merged, int(next_unique), max(0, int(next_unique - prev_unique))


def _strip_json_fence(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


class YouTubeLearningService:
    """Canonical YouTube Video Library, Genuine Tracking, Material Automation & AI Sync Service."""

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

    def _emit_sync(self, kind: str = "youtube_updated", extra: Optional[Dict[str, Any]] = None) -> None:
        if callable(self.notify):
            try:
                payload = {"type": kind, "surface": "youtube"}
                if extra:
                    payload.update(extra)
                self.notify(payload)
            except Exception:
                pass

    @staticmethod
    def _parse_json_field(raw: Any, default: Any) -> Any:
        if isinstance(raw, (list, dict)):
            return raw
        try:
            parsed = json.loads(raw or json.dumps(default))
            return parsed if isinstance(parsed, type(default)) else default
        except Exception:
            return default

    def _resolve_hierarchy_labels(self, row_dict: Dict[str, Any]) -> Dict[str, Any]:
        """Resolves human-readable labels for the 7-level hierarchy without raising."""
        labels: Dict[str, Any] = {
            "goal_title": "",
            "exam_title": "",
            "course_title": "",
            "subject_name": "",
            "chapter_title": "",
            "topic_title": "",
        }
        try:
            sid = row_dict.get("subject_id")
            if sid is not None:
                for s in self.repo.list_subjects(include_archived=True):
                    if int(s["id"]) == int(sid):
                        labels["subject_name"] = s.get("name") or ""
                        break
            gid = (row_dict.get("goal_id") or "").strip()
            if gid:
                g = self.repo.get_academic_goal(gid)
                if g:
                    labels["goal_title"] = g.get("title") or ""
                    if not labels["exam_title"] and g.get("exam_name"):
                        labels["exam_title"] = g["exam_name"]
            for nid_key, lbl_key in (
                ("exam_node_id", "exam_title"),
                ("course_node_id", "course_title"),
                ("chapter_node_id", "chapter_title"),
                ("topic_node_id", "topic_title"),
            ):
                nid = (row_dict.get(nid_key) or "").strip()
                if nid:
                    node = self.repo.get_academic_node(nid)
                    if node and node.get("title"):
                        labels[lbl_key] = node["title"]
        except Exception:
            pass
        return labels

    def _decode_video(self, row: Any) -> Dict[str, Any]:
        d = dict(row)
        d["chapters"] = self._parse_json_field(d.get("chapters_json"), [])
        d["classification_history"] = self._parse_json_field(d.get("classification_history_json"), [])
        d["concepts"] = self._parse_json_field(d.get("concepts_json"), [])
        d["chapter_notes"] = self._parse_json_field(d.get("chapter_notes_json"), [])
        d["watched_segments"] = self._parse_json_field(d.get("watched_segments_json"), [])
        d["embed_allowed"] = bool(d.get("embed_allowed", 1))
        d["availability_status"] = d.get("availability_status") or (
            "available" if d["embed_allowed"] else "embed_restricted"
        )
        d["embed_url"] = f"https://www.youtube.com/embed/{d['video_id']}?enablejsapi=1&rel=0"
        d["unique_watched_sec"] = int(d.get("unique_watched_sec") or 0)
        d["watched_sec"] = int(d.get("watched_sec") or 0)
        d["last_position_sec"] = int(d.get("last_position_sec") or 0)
        d["coverage_pct"] = float(d.get("coverage_pct") or 0.0)
        d["progress_pct"] = float(d.get("progress_pct") or 0.0)
        d["resume_updated_at"] = float(d.get("resume_updated_at") or 0.0)
        d["hierarchy_labels"] = self._resolve_hierarchy_labels(d)
        return d

    # ------------------------------------------------------------------
    # Metadata & Honest Caption Retrieval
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

            if meta["availability_status"] != "unavailable":
                for params in ({"lang": "en", "v": video_id}, {"lang": "en", "kind": "asr", "v": video_id}):
                    try:
                        tt = client.get("https://www.youtube.com/api/timedtext", params=params)
                        if tt.status_code == 200 and tt.text and "<text" in tt.text:
                            root = ET.fromstring(tt.text)
                            cues = []
                            for el in root.findall(".//text"):
                                txt = "".join(el.itertext()).replace("\n", " ").strip()
                                if txt:
                                    cues.append(txt)
                            joined = " ".join(cues)
                            if len(joined) >= 40:
                                meta["transcript_text"] = joined[:30000]
                                meta["transcript_status"] = "available"
                                break
                    except Exception:
                        pass

        if meta["description"]:
            meta["chapters"] = extract_chapters(meta["description"])
        return meta

    # ------------------------------------------------------------------
    # Full 7-Level Academic Hierarchy Classification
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
        goals: List[Dict[str, Any]],
        nodes: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        if self.brain is None or not hasattr(self.brain, "_call_gemini_or_ollama"):
            return None
        if not subjects and not goals and not nodes:
            return None

        goal_lines = [f"{g['id']} | title={g['title']} | exam={g.get('exam_name', '')} | subject_id={g.get('subject_id')}" for g in goals[:20]]
        subj_lines = [f"{s['id']}: {s['name']}" for s in subjects[:30]]
        node_lines = [
            f"{n['id']} | goal={n.get('goal_id')} | type={n.get('node_type')} | subject_id={n.get('subject_id')} | parent={n.get('parent_node_id')} | title={n['title']}"
            for n in nodes[:80]
        ]
        transcript_note = (
            f"Transcript excerpt:\n{meta['transcript_text'][:2500]}"
            if meta.get("transcript_status") == "available" and meta.get("transcript_text")
            else "Transcript: UNAVAILABLE (do not invent transcript details)."
        )
        chapters_str = "; ".join(c.get("title", "") for c in (meta.get("chapters") or [])[:15])
        prompt = (
            "Classify this educational YouTube video into the user's Study Space hierarchy "
            "(Goal -> Exam -> Course -> Subject -> Chapter -> Topic -> Subtopic).\n"
            "Return ONLY valid JSON with keys:\n"
            '{"goal_id": str|null, "exam_node_id": str|null, "course_node_id": str|null, '
            '"subject_id": int|null, "chapter_node_id": str|null, "topic_node_id": str|null, '
            '"subtopic_text": str, "suggested_new_topic": str, "confidence": float(0..1), "reason": str}\n'
            "Rules:\n"
            "- Only use existing IDs from the lists below. Never invent IDs.\n"
            "- If uncertain or no clear match, keep confidence < 0.70.\n\n"
            f"Video Title: {meta.get('title')}\n"
            f"Channel: {meta.get('channel_title')}\n"
            f"Description: {(meta.get('description') or '')[:800]}\n"
            f"Chapters: {chapters_str}\n"
            f"{transcript_note}\n\n"
            f"Goals:\n{chr(10).join(goal_lines) or 'None'}\n\n"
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
            valid_gids = {g["id"] for g in goals}
            valid_sids = {int(s["id"]) for s in subjects}
            valid_nids = {n["id"]: n for n in nodes}

            gid = parsed.get("goal_id")
            if gid not in valid_gids:
                gid = None

            sid = parsed.get("subject_id")
            if sid is not None:
                try:
                    sid = int(sid)
                except Exception:
                    sid = None
                if sid not in valid_sids:
                    sid = None

            def _valid_node(key: str) -> Optional[str]:
                val = parsed.get(key)
                return val if val in valid_nids else None

            exam_id = _valid_node("exam_node_id")
            course_id = _valid_node("course_node_id")
            chap_id = _valid_node("chapter_node_id")
            topic_id = _valid_node("topic_node_id")
            if not gid:
                for nid in (topic_id, chap_id, course_id, exam_id):
                    if nid and valid_nids[nid].get("goal_id") in valid_gids:
                        gid = valid_nids[nid]["goal_id"]
                        break

            conf = max(0.0, min(1.0, float(parsed.get("confidence") or 0.0)))
            return {
                "goal_id": gid or "",
                "exam_node_id": exam_id or "",
                "course_node_id": course_id or "",
                "subject_id": sid,
                "chapter_node_id": chap_id,
                "topic_node_id": topic_id,
                "subtopic_text": str(parsed.get("subtopic_text") or "")[:180].strip(),
                "suggested_new_topic": str(parsed.get("suggested_new_topic") or "")[:120].strip(),
                "confidence": round(conf, 2),
                "reason": str(parsed.get("reason") or "AI classification from available video metadata.")[:220],
            }
        except Exception:
            return None

    def classify_video(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        subjects, goals, nodes = self._load_hierarchy_context()
        ai_res = self._try_ai_classify(meta, subjects, goals, nodes)
        if ai_res is not None and (
            ai_res["subject_id"] is not None
            or ai_res["topic_node_id"] is not None
            or ai_res["goal_id"]
        ):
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

        def _score_label(label: str) -> float:
            low = (label or "").strip().lower()
            if not low:
                return 0.0
            l_tokens = set(re.findall(r"[a-z0-9]{3,}", low))
            if not l_tokens:
                return 0.0
            ov = len(tokens & l_tokens) / max(1, len(l_tokens))
            if low in text_blob:
                ov = max(ov, 0.85)
            return ov

        best_subject_id: Optional[int] = None
        best_subject_score = 0.0
        for s in subjects:
            sc = _score_label(s.get("name") or "")
            if sc > best_subject_score:
                best_subject_score = sc
                best_subject_id = int(s["id"])

        best_goal_id = ""
        best_goal_score = 0.0
        for g in goals:
            sc = max(_score_label(g.get("title") or ""), _score_label(g.get("exam_name") or ""))
            if best_subject_id is not None and g.get("subject_id") == best_subject_id:
                sc = max(sc, 0.55)
            if sc > best_goal_score:
                best_goal_score = sc
                best_goal_id = g["id"]

        best_by_type: Dict[str, Tuple[float, Optional[Dict[str, Any]]]] = {
            "exam": (0.0, None),
            "course": (0.0, None),
            "chapter": (0.0, None),
            "topic": (0.0, None),
        }
        node_by_id = {n["id"]: n for n in nodes}
        for n in nodes:
            if best_subject_id is not None and n.get("subject_id") not in (None, best_subject_id):
                continue
            sc = _score_label(n.get("title") or "")
            ntype = (n.get("node_type") or "topic").lower()
            bucket = "topic" if ntype in ("topic", "concept") else ntype
            if bucket in best_by_type and sc > best_by_type[bucket][0]:
                best_by_type[bucket] = (sc, n)

        topic_score, topic_node = best_by_type["topic"]
        chap_score, chap_node = best_by_type["chapter"]
        course_score, course_node = best_by_type["course"]
        exam_score, exam_node = best_by_type["exam"]

        # Walk ancestor chain upward from most specific matched node to fill missing hierarchy levels
        chain_node = topic_node or chap_node or course_node or exam_node
        while chain_node:
            if not best_goal_id and chain_node.get("goal_id"):
                best_goal_id = chain_node["goal_id"]
            if best_subject_id is None and chain_node.get("subject_id") is not None:
                best_subject_id = int(chain_node["subject_id"])
            nt = (chain_node.get("node_type") or "").lower()
            if nt == "chapter" and chap_node is None:
                chap_node = chain_node
            elif nt == "course" and course_node is None:
                course_node = chain_node
            elif nt == "exam" and exam_node is None:
                exam_node = chain_node
            pid = chain_node.get("parent_node_id")
            chain_node = node_by_id.get(pid) if pid else None

        confidence = round(min(1.0, max(best_subject_score, topic_score, chap_score, course_score, exam_score, best_goal_score)), 2)
        if best_subject_id is None and not topic_node and not chap_node and not best_goal_id:
            return {
                "goal_id": "",
                "exam_node_id": "",
                "course_node_id": "",
                "subject_id": None,
                "chapter_node_id": None,
                "topic_node_id": None,
                "subtopic_text": "",
                "suggested_new_topic": "",
                "confidence": 0.0,
                "classification_status": "needs_review",
                "needs_confirmation": True,
                "reason": "No matching subject, goal, or topic found in Study Space. Review or create a location.",
            }

        needs_confirm = confidence < 0.70
        return {
            "goal_id": best_goal_id,
            "exam_node_id": exam_node["id"] if exam_node else "",
            "course_node_id": course_node["id"] if course_node else "",
            "subject_id": best_subject_id,
            "chapter_node_id": chap_node["id"] if chap_node else None,
            "topic_node_id": topic_node["id"] if topic_node else None,
            "subtopic_text": "",
            "suggested_new_topic": "",
            "confidence": confidence,
            "classification_status": "needs_review" if needs_confirm else "confirmed",
            "needs_confirmation": needs_confirm,
            "reason": (
                "Low-confidence match across existing hierarchy; confirmation recommended."
                if needs_confirm
                else "Automatically classified into existing Study Space academic hierarchy."
            ),
        }

    def ensure_topic_node(
        self,
        *,
        title: str,
        node_type: str = "topic",
        subject_id: Optional[int] = None,
        goal_id: Optional[str] = None,
        parent_node_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Finds an existing hierarchy node case-insensitively or creates one without duplicating."""
        clean_title = (title or "").strip()[:120]
        if not clean_title:
            raise ValueError("Node title is required.")
        clean_type = node_type if node_type in ("exam", "course", "chapter", "topic", "concept") else "topic"

        goals = self.repo.list_academic_goals(status="active")
        target_goal_id = (goal_id or "").strip() or None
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
            created_goal = self.repo.create_academic_goal(title=f"{subj_name} Plan", subject_id=subject_id)
            target_goal_id = created_goal["id"]

        existing_nodes = self.repo.list_academic_nodes(target_goal_id)
        for n in existing_nodes:
            if (n.get("title") or "").strip().lower() == clean_title.lower() and (n.get("node_type") or "").lower() == clean_type:
                return n
        # Fallback match ignoring type if exact same title already exists under goal
        for n in existing_nodes:
            if (n.get("title") or "").strip().lower() == clean_title.lower():
                return n

        return self.repo.create_academic_node(
            goal_id=target_goal_id,
            node_type=clean_type,
            title=clean_title,
            parent_node_id=parent_node_id,
            subject_id=subject_id,
        )

    # ------------------------------------------------------------------
    # Knowledge Library Synchronization (Single Canonical Linked Document)
    # ------------------------------------------------------------------
    def _sync_to_knowledge_library(self, video: Dict[str, Any]) -> Optional[str]:
        if self.knowledge is None:
            return None
        try:
            labels = video.get("hierarchy_labels") or self._resolve_hierarchy_labels(video)
            topic_label = (
                video.get("subtopic_text")
                or labels.get("topic_title")
                or labels.get("chapter_title")
                or labels.get("subject_name")
                or ""
            )

            path_parts = [
                p
                for p in (
                    labels.get("goal_title"),
                    labels.get("exam_title"),
                    labels.get("course_title"),
                    labels.get("subject_name"),
                    labels.get("chapter_title"),
                    labels.get("topic_title"),
                    video.get("subtopic_text"),
                )
                if p
            ]
            hierarchy_str = " > ".join(path_parts) if path_parts else "Unclassified"

            lines = [
                f"# {video.get('title') or 'YouTube Video'}",
                f"- Video Record ID: {video.get('id')}",
                f"- YouTube Video ID: {video.get('video_id')}",
                f"- Source URL: {video.get('url')}",
                f"- Channel: {video.get('channel_title') or 'YouTube'}",
                f"- Academic Path: {hierarchy_str}",
                f"- Watch Progress: {video.get('watched_sec', 0)}s watched, {video.get('coverage_pct', 0.0)}% unique coverage",
                f"- Transcript Status: {video.get('transcript_status')}",
            ]
            if video.get("description"):
                lines.append("\n## Description (Source-Derived)\n" + video["description"][:1500])
            if video.get("chapters"):
                ch_lines = [
                    f"- [{format_timestamp(c.get('timestamp_sec', 0))}] {c.get('title', '')}"
                    for c in video["chapters"]
                ]
                lines.append("\n## Chapters (Source-Derived)\n" + "\n".join(ch_lines))
            if video.get("ai_summary"):
                lines.append("\n## Lecture Summary\n" + video["ai_summary"])
            if video.get("concepts"):
                c_lines = []
                for c in video["concepts"]:
                    ts = f"@{format_timestamp(c['timestamp_sec'])}" if c.get("timestamp_sec") is not None else ""
                    src = c.get("source_type") or "source_derived"
                    c_lines.append(f"- **{c.get('title', '')}** {ts} [{src}]: {c.get('explanation', '')}")
                lines.append("\n## Key Concepts\n" + "\n".join(c_lines))
            if video.get("chapter_notes"):
                cn_lines = [
                    f"- [{format_timestamp(cn.get('timestamp_sec', 0))}] **{cn.get('chapter_title', '')}** ({cn.get('source_type', 'source_derived')}): {cn.get('notes', '')}"
                    for cn in video["chapter_notes"]
                ]
                lines.append("\n## Chapter-Wise Notes\n" + "\n".join(cn_lines))

            with self.repo._connect() as conn:
                note_rows = conn.execute(
                    "SELECT timestamp_sec, content FROM youtube_video_notes WHERE video_record_id = ? AND owner_key = 'primary' ORDER BY timestamp_sec ASC",
                    (video["id"],),
                ).fetchall()
            if note_rows:
                n_lines = [f"- [{format_timestamp(r['timestamp_sec'])}] {r['content']}" for r in note_rows]
                lines.append("\n## User Timestamped Notes\n" + "\n".join(n_lines))

            if video.get("transcript_status") == "available" and video.get("transcript_text"):
                lines.append("\n## Transcript (Source-Derived)\n" + video["transcript_text"][:15000])
            else:
                lines.append("\n## Transcript\nTranscript/captions unavailable for this video.")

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
                goal_id=(video.get("goal_id") or None),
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
    # CRUD, Academic Hierarchy Propagation & Learning Materials
    # ------------------------------------------------------------------
    def add_video(
        self,
        *,
        url: str,
        goal_id: Optional[str] = None,
        exam_node_id: Optional[str] = None,
        course_node_id: Optional[str] = None,
        subject_id: Optional[int] = None,
        chapter_node_id: Optional[str] = None,
        topic_node_id: Optional[str] = None,
        subtopic_text: str = "",
        auto_materials: bool = False,
    ) -> Dict[str, Any]:
        vid, canonical_url = parse_youtube_url(url)
        with self.repo._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM youtube_videos WHERE video_id = ? AND owner_key = 'primary'", (vid,)
            ).fetchone()
            if existing:
                return {
                    "video": self.get_video(existing["id"]),
                    "already_saved": True,
                    "classification": None,
                }

        meta = self.fetch_video_metadata(vid, canonical_url)
        cls = self.classify_video(meta)

        final_goal_id = (goal_id or cls.get("goal_id") or "").strip()
        final_exam_id = (exam_node_id or cls.get("exam_node_id") or "").strip()
        final_course_id = (course_node_id or cls.get("course_node_id") or "").strip()
        final_subject_id = subject_id if subject_id is not None else cls["subject_id"]
        final_chapter_id = chapter_node_id if chapter_node_id is not None else cls["chapter_node_id"]
        final_topic_id = topic_node_id if topic_node_id is not None else cls["topic_node_id"]
        final_subtopic = (subtopic_text or cls.get("subtopic_text") or "").strip()
        user_provided = any(v is not None and v != "" for v in (goal_id, exam_node_id, course_node_id, subject_id, chapter_node_id, topic_node_id))
        cls_status = "confirmed" if user_provided else cls["classification_status"]
        cls_source = "user_override" if user_provided else "auto"

        now = time.time()
        history = [
            {
                "timestamp": now,
                "source": cls_source,
                "goal_id": final_goal_id,
                "exam_node_id": final_exam_id,
                "course_node_id": final_course_id,
                "subject_id": final_subject_id,
                "chapter_node_id": final_chapter_id,
                "topic_node_id": final_topic_id,
                "subtopic_text": final_subtopic,
                "confidence": float(cls["confidence"]),
                "reason": cls.get("reason", ""),
            }
        ]

        rec_id = str(uuid.uuid4())
        with self.repo._connect() as conn:
            conn.execute(
                """INSERT INTO youtube_videos
                   (id, owner_key, video_id, url, title, channel_title, description, thumbnail_url,
                    duration_sec, embed_allowed, availability_status, chapters_json, transcript_text, transcript_status,
                    ai_summary, concepts_json, chapter_notes_json,
                    classification_confidence, classification_status, classification_source, classification_reason, classification_history_json,
                    goal_id, exam_node_id, course_node_id, subject_id, chapter_node_id, topic_node_id, subtopic_text,
                    watched_sec, unique_watched_sec, watched_segments_json, last_position_sec, resume_updated_at, progress_pct, coverage_pct,
                    completion_status, knowledge_doc_id, last_watch_token, created_at, updated_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '[]', '[]', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, '[]', 0, 0.0, 0.0, 0.0, 'not_started', '', '', ?, ?)""",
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
                    cls_source,
                    cls.get("reason", ""),
                    json.dumps(history),
                    final_goal_id,
                    final_exam_id,
                    final_course_id,
                    final_subject_id,
                    final_chapter_id,
                    final_topic_id,
                    final_subtopic,
                    now,
                    now,
                ),
            )
        decoded = self.get_video(rec_id)
        if auto_materials or decoded["transcript_status"] == "available" or decoded.get("chapters"):
            try:
                self.prepare_learning_materials(rec_id, generate_cards=False)
                decoded = self.get_video(rec_id)
            except Exception:
                pass

        doc_id = self._sync_to_knowledge_library(decoded)
        if doc_id:
            decoded["knowledge_doc_id"] = doc_id
        self._emit_sync("youtube_updated", {"video_record_id": rec_id})
        return {
            "video": decoded,
            "already_saved": False,
            "classification": cls,
        }

    def list_videos(
        self,
        *,
        subject_id: Optional[int] = None,
        goal_id: Optional[str] = None,
        topic_node_id: Optional[str] = None,
        completion_status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["owner_key = 'primary'"]
        params: List[Any] = []
        if subject_id is not None:
            clauses.append("subject_id = ?")
            params.append(subject_id)
        if goal_id:
            clauses.append("goal_id = ?")
            params.append(goal_id.strip())
        if topic_node_id:
            clauses.append("topic_node_id = ?")
            params.append(topic_node_id)
        if completion_status:
            clauses.append("completion_status = ?")
            params.append(completion_status)
        if search:
            clauses.append("(LOWER(title) LIKE ? OR LOWER(subtopic_text) LIKE ? OR LOWER(channel_title) LIKE ?)")
            q = f"%{search.strip().lower()}%"
            params.extend([q, q, q])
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
                    "SELECT * FROM youtube_video_notes WHERE video_record_id = ? AND owner_key = 'primary' ORDER BY timestamp_sec ASC, created_at ASC",
                    (record_id,),
                ).fetchall()
            ]
        v = self._decode_video(row)
        v["notes"] = notes
        return v

    def update_video(self, record_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        clean = dict(updates)
        new_topic_title = (clean.pop("new_topic_title", None) or "").strip()
        new_chapter_title = (clean.pop("new_chapter_title", None) or "").strip()
        cur = self.get_video(record_id)

        target_goal = (clean.get("goal_id") if clean.get("goal_id") is not None else cur.get("goal_id") or "").strip() or None
        target_subj = clean.get("subject_id", cur.get("subject_id"))

        if new_chapter_title:
            ch_node = self.ensure_topic_node(
                title=new_chapter_title,
                node_type="chapter",
                subject_id=target_subj,
                goal_id=target_goal,
                parent_node_id=clean.get("course_node_id") or cur.get("course_node_id") or None,
            )
            clean["chapter_node_id"] = ch_node["id"]
            if not target_goal:
                target_goal = ch_node["goal_id"]
                clean["goal_id"] = target_goal

        if new_topic_title:
            node = self.ensure_topic_node(
                title=new_topic_title,
                node_type="topic",
                subject_id=target_subj,
                goal_id=target_goal,
                parent_node_id=clean.get("chapter_node_id", cur.get("chapter_node_id")) or None,
            )
            clean["topic_node_id"] = node["id"]
            if not target_goal:
                clean["goal_id"] = node["goal_id"]
            if node.get("parent_node_id") and "chapter_node_id" not in clean:
                clean["chapter_node_id"] = node["parent_node_id"]

        allowed = {
            "goal_id", "exam_node_id", "course_node_id", "subject_id",
            "chapter_node_id", "topic_node_id", "subtopic_text",
            "classification_status", "embed_allowed", "availability_status", "completion_status",
        }
        filtered = {k: v for k, v in clean.items() if k in allowed}
        if "embed_allowed" in filtered:
            filtered["embed_allowed"] = 1 if filtered["embed_allowed"] else 0
            if not filtered["embed_allowed"] and "availability_status" not in filtered:
                filtered["availability_status"] = "embed_restricted"

        cls_keys = {"goal_id", "exam_node_id", "course_node_id", "subject_id", "chapter_node_id", "topic_node_id", "subtopic_text", "classification_status"}
        cls_changed = any(k in filtered for k in cls_keys)
        if cls_changed:
            now = time.time()
            filtered["classification_source"] = "user_override"
            history = list(cur.get("classification_history") or [])
            history.append(
                {
                    "timestamp": now,
                    "source": "user_override",
                    "goal_id": filtered.get("goal_id", cur.get("goal_id", "")),
                    "exam_node_id": filtered.get("exam_node_id", cur.get("exam_node_id", "")),
                    "course_node_id": filtered.get("course_node_id", cur.get("course_node_id", "")),
                    "subject_id": filtered.get("subject_id", cur.get("subject_id")),
                    "chapter_node_id": filtered.get("chapter_node_id", cur.get("chapter_node_id")),
                    "topic_node_id": filtered.get("topic_node_id", cur.get("topic_node_id")),
                    "subtopic_text": filtered.get("subtopic_text", cur.get("subtopic_text", "")),
                    "confidence": float(cur.get("classification_confidence") or 1.0),
                    "reason": "User verified/edited academic classification.",
                }
            )
            filtered["classification_history_json"] = json.dumps(history[-25:])

        if not filtered:
            return cur

        filtered["updated_at"] = time.time()
        sets = ", ".join(f"{k} = ?" for k in filtered)
        vals = list(filtered.values()) + [record_id]
        with self.repo._connect() as conn:
            row_cur = conn.execute(
                f"UPDATE youtube_videos SET {sets} WHERE id = ? AND owner_key = 'primary'",
                tuple(vals),
            )
            if row_cur.rowcount == 0:
                raise KeyError(f"YouTube video '{record_id}' not found.")
            if cls_changed:
                new_sid = filtered.get("subject_id", cur.get("subject_id"))
                new_gid = filtered.get("goal_id", cur.get("goal_id", ""))
                new_tid = filtered.get("topic_node_id", cur.get("topic_node_id"))
                conn.execute(
                    "UPDATE youtube_video_notes SET subject_id = ?, goal_id = ?, topic_node_id = ?, updated_at = ? WHERE video_record_id = ? AND owner_key = 'primary'",
                    (new_sid, new_gid or "", new_tid, time.time(), record_id),
                )

        updated = self.get_video(record_id)
        if cls_changed:
            self._sync_to_knowledge_library(updated)
            updated = self.get_video(record_id)
        self._emit_sync("youtube_updated", {"video_record_id": record_id})
        return updated

    # ------------------------------------------------------------------
    # 4-Dimension Progress, Idempotent Ledger & Analytics
    # ------------------------------------------------------------------
    def update_progress(
        self,
        record_id: str,
        *,
        last_position_sec: int,
        watched_delta_sec: int = 0,
        duration_sec: Optional[int] = None,
        watch_token: Optional[str] = None,
        playback_rate: float = 1.0,
        segments: Optional[List[Any]] = None,
        position_updated_at: Optional[float] = None,
        started_at: Optional[float] = None,
        ended_at: Optional[float] = None,
        device_id: str = "",
        seek_count: int = 0,
        pause_count: int = 0,
    ) -> Dict[str, Any]:
        v = self.get_video(record_id)
        dur = max(0, int(duration_sec if duration_sec and duration_sec > 0 else v.get("duration_sec") or 0))
        pos = max(0, int(last_position_sec))
        if dur > 0:
            pos = min(pos, dur)

        clean_tok = (watch_token or "").strip()[:80]
        is_duplicate = False
        if clean_tok:
            if clean_tok == (v.get("last_watch_token") or ""):
                is_duplicate = True
            else:
                with self.repo._connect() as conn:
                    hit = conn.execute(
                        "SELECT id FROM youtube_watch_sessions WHERE watch_token = ?",
                        (clean_tok,),
                    ).fetchone()
                    if hit:
                        is_duplicate = True

        delta = 0 if is_duplicate else max(0, min(3600, int(watched_delta_sec)))
        watched = max(0, int(v.get("watched_sec") or 0) + delta)

        existing_segs = v.get("watched_segments") or []
        has_segment_mode = bool(segments is not None or existing_segs)
        new_segs = [] if is_duplicate else (segments or [])
        merged_segs, unique_sec, newly_covered = merge_watched_segments(
            existing_segs,
            new_segs,
            duration_sec=dur,
            max_delta_sec=delta if new_segs else None,
            playback_rate=playback_rate,
        )

        # Resume position LWW resolution across devices/queues
        now = time.time()
        incoming_pos_ts = float(position_updated_at) if position_updated_at else now
        prev_pos_ts = float(v.get("resume_updated_at") or 0.0)
        if incoming_pos_ts >= prev_pos_ts:
            final_pos = pos
            final_pos_ts = incoming_pos_ts
        else:
            final_pos = int(v.get("last_position_sec") or 0)
            final_pos_ts = prev_pos_ts

        if dur > 0:
            coverage_pct = min(100.0, round((unique_sec / dur) * 100.0, 1)) if has_segment_mode else min(100.0, round((final_pos / dur) * 100.0, 1))
        else:
            coverage_pct = float(v.get("coverage_pct") or 0.0)
        progress_pct = coverage_pct if has_segment_mode else (min(100.0, round((final_pos / dur) * 100.0, 1)) if dur > 0 else float(v.get("progress_pct") or 0.0))

        status = v.get("completion_status") or "not_started"
        if progress_pct >= 90.0:
            status = "completed"
        elif final_pos > 0 or watched > 0 or unique_sec > 0:
            if status != "completed":
                status = "in_progress"

        with self.repo._connect() as conn:
            if (delta > 0 or newly_covered > 0) and not is_duplicate:
                tok_val = clean_tok or f"auto:{record_id}:{uuid.uuid4()}"
                s_ts = float(started_at) if started_at else max(0.0, now - delta)
                e_ts = float(ended_at) if ended_at else now
                try:
                    conn.execute(
                        """INSERT INTO youtube_watch_sessions
                           (id, owner_key, video_record_id, subject_id, topic_node_id,
                            started_at, ended_at, actual_watched_sec, unique_covered_sec,
                            playback_rate, device_id, watch_token, segments_json,
                            seek_count, pause_count, created_at)
                           VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            str(uuid.uuid4()),
                            record_id,
                            v.get("subject_id"),
                            v.get("topic_node_id"),
                            s_ts,
                            e_ts,
                            delta,
                            newly_covered,
                            float(playback_rate or 1.0),
                            (device_id or "")[:64],
                            tok_val,
                            json.dumps(new_segs),
                            max(0, int(seek_count or 0)),
                            max(0, int(pause_count or 0)),
                            now,
                        ),
                    )
                except DBIntegrityError:
                    conn.rollback()
                    return self.get_video(record_id)

            conn.execute(
                """UPDATE youtube_videos
                   SET duration_sec = ?, last_position_sec = ?, resume_updated_at = ?,
                       watched_sec = ?, unique_watched_sec = ?, watched_segments_json = ?,
                       progress_pct = ?, coverage_pct = ?, completion_status = ?,
                       last_watch_token = ?, last_watched_at = ?, updated_at = ?
                   WHERE id = ? AND owner_key = 'primary'""",
                (
                    dur,
                    final_pos,
                    final_pos_ts,
                    watched,
                    unique_sec,
                    json.dumps(merged_segs),
                    progress_pct,
                    coverage_pct,
                    status,
                    clean_tok or v.get("last_watch_token") or "",
                    now,
                    now,
                    record_id,
                ),
            )
        self._emit_sync("youtube_updated", {"video_record_id": record_id})
        return self.get_video(record_id)

    def get_player_state(self) -> Dict[str, Any]:
        st = self.repo.db.get_habit("yt_player_state", {})
        if not isinstance(st, dict):
            return {}
        return st

    def update_player_state(self, state: Dict[str, Any]) -> Dict[str, Any]:
        cur = self.get_player_state()
        incoming_ts = float(state.get("updated_at") or time.time())
        if incoming_ts < float(cur.get("updated_at") or 0.0):
            return cur
        clean = {
            "video_record_id": str(state.get("video_record_id") or "")[:80],
            "video_id": str(state.get("video_id") or "")[:32],
            "title": str(state.get("title") or "")[:180],
            "url": str(state.get("url") or "")[:300],
            "position_sec": max(0, int(state.get("position_sec") or 0)),
            "playback_state": str(state.get("playback_state") or "paused")[:24],
            "minimized": bool(state.get("minimized", False)),
            "device_id": str(state.get("device_id") or "")[:64],
            "updated_at": incoming_ts,
        }
        self.repo.db.set_habit("yt_player_state", clean)
        self._emit_sync("youtube_player_state", clean)
        return clean

    def get_video_analytics(self, *, days: int = 30, video_record_id: Optional[str] = None) -> Dict[str, Any]:
        cutoff = time.time() - max(1, min(365, int(days))) * 86400.0
        with self.repo._connect() as conn:
            if video_record_id:
                vrows = conn.execute(
                    "SELECT * FROM youtube_videos WHERE owner_key = 'primary' AND id = ?",
                    (video_record_id,),
                ).fetchall()
                srows = conn.execute(
                    "SELECT * FROM youtube_watch_sessions WHERE owner_key = 'primary' AND video_record_id = ? AND ended_at >= ? ORDER BY ended_at DESC LIMIT 100",
                    (video_record_id, cutoff),
                ).fetchall()
            else:
                vrows = conn.execute(
                    "SELECT * FROM youtube_videos WHERE owner_key = 'primary' ORDER BY updated_at DESC"
                ).fetchall()
                srows = conn.execute(
                    "SELECT * FROM youtube_watch_sessions WHERE owner_key = 'primary' AND ended_at >= ? ORDER BY ended_at DESC LIMIT 200",
                    (cutoff,),
                ).fetchall()

        videos = [self._decode_video(r) for r in vrows]
        v_map = {v["id"]: v for v in videos}
        total_actual = sum(int(v.get("watched_sec") or 0) for v in videos)
        total_unique = sum(int(v.get("unique_watched_sec") or 0) for v in videos)
        avg_cov = round(sum(float(v.get("coverage_pct") or 0.0) for v in videos) / len(videos), 1) if videos else 0.0

        # Repeated 30-second bucket detection across session segments
        bucket_hits: Dict[Tuple[str, int], int] = {}
        daily_map: Dict[str, int] = {}
        total_seeks = 0
        total_pauses = 0
        recent_sessions: List[Dict[str, Any]] = []
        for r in srows:
            sd = dict(r)
            total_seeks += int(sd.get("seek_count") or 0)
            total_pauses += int(sd.get("pause_count") or 0)
            dk = local_day_key(sd.get("ended_at") or sd.get("created_at"))
            daily_map[dk] = daily_map.get(dk, 0) + int(sd.get("actual_watched_sec") or 0)
            segs = self._parse_json_field(sd.get("segments_json"), [])
            seen_in_session = set()
            for seg in segs:
                if not isinstance(seg, list) or len(seg) < 2:
                    continue
                b_start = int(float(seg[0])) // 30 * 30
                b_end = int(float(seg[1])) // 30 * 30
                for b in range(b_start, b_end + 1, 30):
                    key = (sd["video_record_id"], b)
                    if key not in seen_in_session:
                        bucket_hits[key] = bucket_hits.get(key, 0) + 1
                        seen_in_session.add(key)
            if len(recent_sessions) < 20:
                vid_info = v_map.get(sd["video_record_id"]) or {}
                recent_sessions.append({
                    "id": sd["id"],
                    "video_record_id": sd["video_record_id"],
                    "video_title": vid_info.get("title") or "Lecture",
                    "actual_watched_sec": int(sd.get("actual_watched_sec") or 0),
                    "unique_covered_sec": int(sd.get("unique_covered_sec") or 0),
                    "playback_rate": float(sd.get("playback_rate") or 1.0),
                    "seek_count": int(sd.get("seek_count") or 0),
                    "pause_count": int(sd.get("pause_count") or 0),
                    "ended_at": sd.get("ended_at"),
                })

        repeated_sections = []
        for (v_rec_id, bucket_sec), count in sorted(bucket_hits.items(), key=lambda item: item[1], reverse=True):
            if count < 2:
                continue
            vid_info = v_map.get(v_rec_id) or {}
            repeated_sections.append({
                "video_record_id": v_rec_id,
                "video_title": vid_info.get("title") or "Lecture",
                "start_sec": bucket_sec,
                "end_sec": bucket_sec + 30,
                "label": f"{format_timestamp(bucket_sec)}–{format_timestamp(bucket_sec + 30)}",
                "rewatch_count": count,
            })
            if len(repeated_sections) >= 12:
                break

        topic_agg: Dict[str, Dict[str, Any]] = {}
        for v in videos:
            lbl = v["hierarchy_labels"]
            t_label = v.get("subtopic_text") or lbl.get("topic_title") or lbl.get("chapter_title") or lbl.get("subject_name") or "Unclassified"
            entry = topic_agg.setdefault(
                t_label,
                {"topic": t_label, "subject": lbl.get("subject_name") or "", "videos_count": 0, "actual_watched_sec": 0, "avg_coverage_pct": 0.0, "_sum_cov": 0.0},
            )
            entry["videos_count"] += 1
            entry["actual_watched_sec"] += int(v.get("watched_sec") or 0)
            entry["_sum_cov"] += float(v.get("coverage_pct") or 0.0)
        topic_activity = []
        for entry in topic_agg.values():
            entry["avg_coverage_pct"] = round(entry["_sum_cov"] / max(1, entry["videos_count"]), 1)
            entry.pop("_sum_cov", None)
            topic_activity.append(entry)
        topic_activity.sort(key=lambda x: x["actual_watched_sec"], reverse=True)

        daily_pattern = [{"day_key": k, "watched_sec": v} for k, v in sorted(daily_map.items())]
        return {
            "total_videos": len(videos),
            "completed_videos": sum(1 for v in videos if v.get("completion_status") == "completed"),
            "total_actual_watched_sec": total_actual,
            "total_unique_watched_sec": total_unique,
            "avg_coverage_pct": avg_cov,
            "total_sessions": len(srows),
            "total_seeks": total_seeks,
            "total_pauses": total_pauses,
            "recent_sessions": recent_sessions,
            "repeated_sections": repeated_sections,
            "topic_activity": topic_activity,
            "daily_pattern": daily_pattern,
        }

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
        self._emit_sync("youtube_updated", {"deleted_id": record_id})
        return {"deleted": True, "id": record_id}

    # ------------------------------------------------------------------
    # Unified Timestamped Notes (Shared Across Video Library, Notes & AI)
    # ------------------------------------------------------------------
    def add_note(
        self,
        record_id: str,
        *,
        timestamp_sec: int = 0,
        content: str,
        topic_node_id: Optional[str] = None,
        client_note_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean = (content or "").strip()
        if not clean:
            raise ValueError("Note content is required.")
        v = self.get_video(record_id)
        c_nid = (client_note_id or "").strip()[:80]
        if c_nid:
            with self.repo._connect() as conn:
                dup = conn.execute(
                    "SELECT * FROM youtube_video_notes WHERE owner_key = 'primary' AND video_record_id = ? AND client_note_id = ?",
                    (record_id, c_nid),
                ).fetchone()
                if dup:
                    return dict(dup)

        note_id = str(uuid.uuid4())
        now = time.time()
        ts = max(0, int(timestamp_sec))
        t_node = topic_node_id if topic_node_id is not None else v.get("topic_node_id")
        note_title = f"{v.get('title') or 'Video'} @ {format_timestamp(ts)}"[:140]
        with self.repo._connect() as conn:
            conn.execute(
                """INSERT INTO youtube_video_notes
                   (id, owner_key, video_record_id, timestamp_sec, content, topic_node_id,
                    title, subject_id, goal_id, client_note_id, created_at, updated_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    note_id,
                    record_id,
                    ts,
                    clean,
                    t_node,
                    note_title,
                    v.get("subject_id"),
                    v.get("goal_id") or "",
                    c_nid,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM youtube_video_notes WHERE id = ?", (note_id,)).fetchone()
        self._sync_to_knowledge_library(v)
        self._emit_sync("youtube_updated", {"video_record_id": record_id})
        return dict(row)

    def list_notes(
        self,
        *,
        video_record_id: Optional[str] = None,
        subject_id: Optional[int] = None,
        topic_node_id: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 80,
    ) -> List[Dict[str, Any]]:
        clauses = ["n.owner_key = 'primary'"]
        params: List[Any] = []
        if video_record_id:
            clauses.append("n.video_record_id = ?")
            params.append(video_record_id)
        if subject_id is not None:
            clauses.append("COALESCE(n.subject_id, v.subject_id) = ?")
            params.append(int(subject_id))
        if topic_node_id:
            clauses.append("COALESCE(n.topic_node_id, v.topic_node_id) = ?")
            params.append(topic_node_id)
        if q and q.strip():
            needle = f"%{q.strip().lower()}%"
            clauses.append("(LOWER(n.content) LIKE ? OR LOWER(v.title) LIKE ? OR LOWER(v.subtopic_text) LIKE ?)")
            params.extend([needle, needle, needle])
        params.append(max(1, min(200, int(limit))))
        sql = (
            "SELECT n.*, v.title AS video_title, v.video_id AS youtube_video_id, v.url AS video_url, v.subtopic_text "
            "FROM youtube_video_notes n "
            "JOIN youtube_videos v ON v.id = n.video_record_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY n.created_at DESC LIMIT ?"
        )
        with self.repo._connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def delete_note(self, record_id: str, note_id: str) -> Dict[str, Any]:
        with self.repo._connect() as conn:
            cur = conn.execute(
                "DELETE FROM youtube_video_notes WHERE id = ? AND video_record_id = ? AND owner_key = 'primary'",
                (note_id, record_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Note '{note_id}' not found.")
        try:
            self._sync_to_knowledge_library(self.get_video(record_id))
        except Exception:
            pass
        self._emit_sync("youtube_updated", {"video_record_id": record_id})
        return {"deleted": True, "id": note_id}

    # ------------------------------------------------------------------
    # Learning Material Automation (Summary, Concepts, Chapter Notes, Flashcards, Quiz)
    # ------------------------------------------------------------------
    def prepare_learning_materials(
        self,
        record_id: str,
        *,
        generate_cards: bool = False,
        card_count: int = 4,
    ) -> Dict[str, Any]:
        v = self.get_video(record_id)
        transcript = (v.get("transcript_text") or "").strip()
        transcript_avail = v.get("transcript_status") == "available" and bool(transcript)
        chapters = v.get("chapters") or []
        desc = (v.get("description") or "").strip()

        summary_text = (v.get("ai_summary") or "").strip()
        concepts: List[Dict[str, Any]] = []
        chapter_notes: List[Dict[str, Any]] = []

        if self.brain is not None and hasattr(self.brain, "_call_gemini_or_ollama") and (transcript_avail or chapters or len(desc) >= 60):
            try:
                src_block = (
                    f"Transcript (SOURCE-DERIVED):\n{transcript[:10000]}"
                    if transcript_avail
                    else f"Transcript: UNAVAILABLE.\nDescription:\n{desc[:2000]}"
                )
                ch_block = "\n".join(f"- {format_timestamp(c.get('timestamp_sec', 0))}: {c.get('title', '')}" for c in chapters[:20])
                prompt = (
                    "Prepare structured study materials for this educational video.\n"
                    "Return ONLY valid JSON matching:\n"
                    '{"summary": str, '
                    '"concepts": [{"title": str, "explanation": str, "timestamp_sec": int|null, "source_type": "source_derived"|"ai_explanation"}], '
                    '"chapter_notes": [{"chapter_title": str, "timestamp_sec": int, "notes": str, "source_type": "source_derived"|"ai_explanation"}]}\n'
                    "STRICT RULES:\n"
                    "- Distinguish directly observed source facts (`source_derived`) from general AI elaborations (`ai_explanation`).\n"
                    "- If transcript is UNAVAILABLE, state explicitly in summary that transcript was inaccessible and rely ONLY on title/description/chapters.\n\n"
                    f"Title: {v['title']}\nChapters:\n{ch_block or 'None'}\n{src_block}\n"
                )
                raw = self.brain._call_gemini_or_ollama(prompt)
                if raw:
                    parsed = json.loads(_strip_json_fence(raw))
                    if isinstance(parsed, dict):
                        if parsed.get("summary") and transcript_avail:
                            summary_text = str(parsed["summary"]).strip()
                        for c in (parsed.get("concepts") or [])[:8]:
                            if isinstance(c, dict) and c.get("title"):
                                concepts.append({
                                    "title": str(c["title"])[:100],
                                    "explanation": str(c.get("explanation") or "")[:360],
                                    "timestamp_sec": int(c["timestamp_sec"]) if c.get("timestamp_sec") is not None else None,
                                    "source_type": "ai_explanation" if c.get("source_type") == "ai_explanation" else "source_derived",
                                })
                        for cn in (parsed.get("chapter_notes") or [])[:15]:
                            if isinstance(cn, dict) and cn.get("chapter_title"):
                                chapter_notes.append({
                                    "chapter_title": str(cn["chapter_title"])[:120],
                                    "timestamp_sec": max(0, int(cn.get("timestamp_sec") or 0)),
                                    "notes": str(cn.get("notes") or "")[:360],
                                    "source_type": "ai_explanation" if cn.get("source_type") == "ai_explanation" else "source_derived",
                                })
            except Exception:
                pass

        # Deterministic fallbacks preserving strict source vs unavailable honesty
        if transcript_avail and not summary_text:
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", transcript) if len(s.strip()) > 20]
            summary_text = " ".join(sentences[:5]) or transcript[:500]
        if not concepts:
            if chapters:
                for ch in chapters[:6]:
                    concepts.append({
                        "title": ch.get("title", "Section"),
                        "explanation": "Derived from video chapter metadata.",
                        "timestamp_sec": int(ch.get("timestamp_sec") or 0),
                        "source_type": "source_derived",
                    })
            elif transcript_avail:
                sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", transcript) if len(s.strip()) > 25]
                for idx, s in enumerate(sentences[:4]):
                    concepts.append({
                        "title": f"Key Point {idx + 1}",
                        "explanation": s[:320],
                        "timestamp_sec": None,
                        "source_type": "source_derived",
                    })
        if not chapter_notes and chapters:
            for ch in chapters[:15]:
                chapter_notes.append({
                    "chapter_title": ch.get("title", ""),
                    "timestamp_sec": int(ch.get("timestamp_sec") or 0),
                    "notes": "Chapter marker extracted from video metadata.",
                    "source_type": "source_derived",
                })

        with self.repo._connect() as conn:
            conn.execute(
                """UPDATE youtube_videos
                   SET ai_summary = ?, concepts_json = ?, chapter_notes_json = ?, updated_at = ?
                   WHERE id = ? AND owner_key = 'primary'""",
                (
                    summary_text,
                    json.dumps(concepts),
                    json.dumps(chapter_notes),
                    time.time(),
                    record_id,
                ),
            )

        created_cards: List[Dict[str, Any]] = []
        if generate_cards:
            created_cards = self.generate_flashcards(record_id, count=card_count)

        updated = self.get_video(record_id)
        self._sync_to_knowledge_library(updated)
        self._emit_sync("youtube_updated", {"video_record_id": record_id})
        return {
            "video": updated,
            "transcript_status": updated["transcript_status"],
            "concepts": concepts,
            "chapter_notes": chapter_notes,
            "flashcards_created": created_cards,
        }

    def generate_flashcards(self, record_id: str, *, count: int = 4) -> List[Dict[str, Any]]:
        v = self.get_video(record_id)
        transcript = (v.get("transcript_text") or "").strip()
        notes_text = "\n".join(n.get("content", "") for n in (v.get("notes") or [])).strip()
        concepts = v.get("concepts") or []
        if v.get("transcript_status") != "available" and not notes_text and not concepts:
            raise ValueError("Insufficient transcript, concepts, or user notes to create reliable flashcards.")

        lbl = v.get("hierarchy_labels") or {}
        topic_name = v.get("subtopic_text") or lbl.get("topic_title") or lbl.get("subject_name") or v["title"][:60]
        existing_cards = self.repo.list_flashcards(due_only=False, limit=300)
        existing_q = {
            (c.get("question") or "").strip().lower()
            for c in existing_cards
            if (c.get("source_video_id") == record_id or (c.get("topic") or "").strip().lower() == topic_name.strip().lower())
        }

        candidates: List[Tuple[str, str]] = []
        if self.brain is not None and hasattr(self.brain, "_call_gemini_or_ollama") and (transcript or notes_text):
            try:
                src = transcript[:6000] if transcript else notes_text[:4000]
                prompt = (
                    f"Create {max(1, min(8, int(count)))} concise active-recall flashcards based strictly on this content.\n"
                    "Return ONLY a JSON array: [{\"question\": str, \"answer\": str}].\n\n"
                    f"Topic: {topic_name}\nVideo: {v['title']}\nSource:\n{src}"
                )
                raw = self.brain._call_gemini_or_ollama(prompt)
                if raw:
                    arr = json.loads(_strip_json_fence(raw))
                    if isinstance(arr, list):
                        for item in arr:
                            if isinstance(item, dict) and item.get("question") and item.get("answer"):
                                candidates.append((str(item["question"]).strip(), str(item["answer"]).strip()))
            except Exception:
                pass

        if not candidates:
            for c in concepts[:count]:
                if c.get("title") and c.get("explanation"):
                    ts = f" [{format_timestamp(c['timestamp_sec'])}]" if c.get("timestamp_sec") is not None else ""
                    candidates.append((f"What does {c['title']} explain in '{v['title'][:50]}'{ts}?", c["explanation"]))
            for n in (v.get("notes") or [])[:count]:
                if n.get("content"):
                    ts = format_timestamp(n.get("timestamp_sec") or 0)
                    candidates.append((f"Key takeaway at [{ts}] in '{v['title'][:50]}'?", n["content"]))

        created: List[Dict[str, Any]] = []
        for q_text, a_text in candidates[: max(1, min(10, int(count)))]:
            if not q_text or not a_text or q_text.lower() in existing_q:
                continue
            cid = self.repo.db.add_flashcard(topic_name, q_text, a_text)
            with self.repo._connect() as conn:
                conn.execute("UPDATE flashcards SET source_video_id = ? WHERE id = ?", (record_id, cid))
            card = self.repo.get_flashcard(cid)
            if card:
                created.append(card)
                existing_q.add(q_text.lower())
        if created:
            self._emit_sync("flashcards_updated", {"video_record_id": record_id})
        return created

    def generate_summary(self, record_id: str) -> Dict[str, Any]:
        v = self.get_video(record_id)
        transcript = (v.get("transcript_text") or "").strip()
        if v.get("transcript_status") != "available" or not transcript:
            raise ValueError(
                "Transcript/captions are unavailable for this video. ULTRON cannot generate a "
                "transcript-based summary without accessible transcript content."
            )
        res = self.prepare_learning_materials(record_id, generate_cards=False)
        return {
            "summary": res["video"]["ai_summary"],
            "transcript_status": v["transcript_status"],
            "concepts": res["concepts"],
            "chapter_notes": res["chapter_notes"],
        }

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

    # ------------------------------------------------------------------
    # Shared AI Prompt Context (Main ULTRON + Study Space Mentor)
    # ------------------------------------------------------------------
    def format_ai_context_block(self, query: str = "", limit: int = 4) -> str:
        """Retrieves structured lecture metadata, timestamps, notes & transcripts for AI grounding."""
        videos = self.list_videos()
        if not videos:
            return ""
        q_terms = set(re.findall(r"[a-z0-9]{2,}", (query or "").lower()))
        all_notes = self.list_notes(limit=80)
        notes_by_vid: Dict[str, List[Dict[str, Any]]] = {}
        for n in all_notes:
            notes_by_vid.setdefault(n["video_record_id"], []).append(n)

        scored: List[Tuple[float, Dict[str, Any]]] = []
        for idx, v in enumerate(videos):
            lbl = v.get("hierarchy_labels") or {}
            v_notes = notes_by_vid.get(v["id"], [])
            searchable = " ".join([
                v.get("title") or "",
                v.get("channel_title") or "",
                v.get("subtopic_text") or "",
                lbl.get("subject_name") or "",
                lbl.get("topic_title") or "",
                lbl.get("chapter_title") or "",
                v.get("ai_summary") or "",
                " ".join(c.get("title", "") + " " + c.get("explanation", "") for c in (v.get("concepts") or [])),
                " ".join(ch.get("title", "") for ch in (v.get("chapters") or [])),
                " ".join(n.get("content", "") for n in v_notes),
                (v.get("transcript_text") or "")[:3000],
            ]).lower()
            score = 0.0
            for t in q_terms:
                if t in searchable:
                    score += 1.0
            # Boost most recently watched lecture so "my previous lecture" works naturally
            if idx == 0 or (v.get("last_watched_at") or 0) > 0:
                score += 0.35 if idx == 0 else 0.15
            scored.append((score, v))

        scored.sort(key=lambda pair: (pair[0], float(pair[1].get("last_watched_at") or pair[1].get("updated_at") or 0)), reverse=True)
        chosen = [v for _, v in scored[:max(1, min(6, int(limit)))]]

        lines = [
            "Saved YouTube Lectures (cite exact title & timestamp [MM:SS] when available; never invent transcript facts when unavailable):"
        ]
        for v in chosen:
            lbl = v.get("hierarchy_labels") or {}
            path = " > ".join(p for p in (lbl.get("subject_name"), lbl.get("chapter_title"), lbl.get("topic_title"), v.get("subtopic_text")) if p) or "Unclassified"
            lines.append(
                f"- **{v['title']}** (Path: {path} | Watched: {v['watched_sec']}s, Unique Coverage: {v['coverage_pct']}%, Resume: {format_timestamp(v['last_position_sec'])}, Transcript: {v['transcript_status']})"
            )
            if v.get("chapters"):
                ch_str = "; ".join(f"[{format_timestamp(c.get('timestamp_sec', 0))}] {c.get('title', '')}" for c in v["chapters"][:6])
                lines.append(f"  Chapters: {ch_str}")
            v_notes = notes_by_vid.get(v["id"], [])
            if v_notes:
                n_str = "; ".join(f"[{format_timestamp(n.get('timestamp_sec', 0))}] {n['content'][:120]}" for n in v_notes[:4])
                lines.append(f"  Unified Notes: {n_str}")
            if v.get("ai_summary"):
                lines.append(f"  Summary: {v['ai_summary'][:300]}")
            elif v.get("transcript_status") == "available" and v.get("transcript_text"):
                lines.append(f"  Transcript Excerpt: {v['transcript_text'][:320]}")
        return "\n".join(lines)
