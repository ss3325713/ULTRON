"""Phase 7.6 Shared Knowledge Library Service.

Provides:
- Secure document upload (PDF, TXT, MD, CSV, JSON) with magic-byte & UTF-8 validation
- Local file storage outside static/ (never storing large raw bytes in PostgreSQL rows)
- Page-aware text extraction (pypdf for PDFs, heading/chunk splitting for text/markdown)
- Shared lexical search & retrieval with page-level citations for Main ULTRON & Study Mentor
- Rename, folder move, tag updates, and clean deletion of both DB chunks and stored files
"""

import hashlib
import io
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pypdf import PdfReader, PdfWriter

from config import DATA_DIR

logger = logging.getLogger("ultron.knowledge")

MAX_DOC_BYTES = 10 * 1024 * 1024  # 10 MB ceiling
KNOWLEDGE_DIR = (DATA_DIR / "knowledge_library").resolve()
KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_EXTS = {".pdf", ".txt", ".md", ".csv", ".json"}
DOC_ID_RE = re.compile(r"^[a-f0-9-]{8,64}$")

_HTML_SCRIPT_PREFIXES = (
    b"<!doctype html",
    b"<html",
    b"<script",
    b"<svg",
    b"<?php",
    b"mz",  # PE executable
    b"\x7felf",  # ELF executable
)


def _sanitize_text_label(raw: str, default: str = "", max_len: int = 120) -> str:
    clean = re.sub(r"[<>\"'\x00-\x1f]", "", (raw or "").strip())
    return (clean[:max_len] or default)


def _normalize_tags(raw_tags: Any) -> List[str]:
    if isinstance(raw_tags, str):
        items = [t.strip() for t in raw_tags.split(",")]
    elif isinstance(raw_tags, list):
        items = [str(t).strip() for t in raw_tags]
    else:
        items = []
    seen = set()
    out: List[str] = []
    for t in items:
        clean = _sanitize_text_label(t, max_len=40)
        low = clean.lower()
        if clean and low not in seen:
            seen.add(low)
            out.append(clean)
    return out[:15]


def detect_document_type(raw: bytes, filename: str = "") -> Tuple[str, str]:
    """Validates document type from binary signature / UTF-8 content, never extension alone."""
    if not raw or len(raw) == 0:
        raise ValueError("Uploaded file is empty.")
    if len(raw) > MAX_DOC_BYTES:
        raise ValueError("File exceeds maximum allowed size of 10 MB.")

    head_low = raw[:256].lstrip().lower()
    for sig in _HTML_SCRIPT_PREFIXES:
        if head_low.startswith(sig):
            raise ValueError("Executable, HTML, or script payloads are not permitted.")

    if raw.lstrip()[:5] == b"%PDF-":
        return (".pdf", "application/pdf")

    if b"\x00" in raw[:4096]:
        raise ValueError("Unsupported binary file format. Upload PDF or UTF-8 text/markdown.")

    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("File must be a valid PDF or UTF-8 text document.") from exc

    ext = Path(filename or "").suffix.lower()
    if ext == ".md":
        return (".md", "text/markdown")
    if ext == ".csv":
        return (".csv", "text/csv")
    if ext == ".json":
        return (".json", "application/json")
    return (".txt", "text/plain")


def chunk_text(text: str, *, chunk_size: int = 1200, overlap: int = 150) -> List[str]:
    clean = re.sub(r"\r\n?", "\n", text or "").strip()
    if not clean:
        return []
    if len(clean) <= chunk_size:
        return [clean]
    chunks: List[str] = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + chunk_size)
        if end < len(clean):
            split_at = clean.rfind("\n", start + chunk_size // 2, end)
            if split_at == -1:
                split_at = clean.rfind(" ", start + chunk_size // 2, end)
            if split_at > start:
                end = split_at
        piece = clean[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(clean):
            break
        start = max(end - overlap, start + 1)
    return chunks


class KnowledgeLibraryService:
    """Shared Knowledge Library persistence, extraction, and retrieval."""

    def __init__(self, *, repo, storage_dir: Optional[Path] = None):
        self.repo = repo
        self.storage_dir = (storage_dir or KNOWLEDGE_DIR).resolve()
        self.storage_dir.mkdir(parents=True, exist_ok=True)

    def _safe_file_path(self, storage_key: str) -> Optional[Path]:
        if not storage_key or "/" in storage_key or "\\" in storage_key or ".." in storage_key:
            return None
        candidate = (self.storage_dir / storage_key).resolve()
        try:
            candidate.relative_to(self.storage_dir)
        except ValueError:
            return None
        return candidate

    def _decode_doc_row(self, row: Any) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["tags"] = json.loads(d.get("tags_json") or "[]")
        except Exception:
            d["tags"] = []
        return d

    def _extract_pages(self, raw: bytes, file_ext: str) -> List[Tuple[int, str, str]]:
        """Returns list of (page_number, heading, text)."""
        if file_ext == ".pdf":
            reader = PdfReader(io.BytesIO(raw))
            pages: List[Tuple[int, str, str]] = []
            for idx, page in enumerate(reader.pages, start=1):
                txt = (page.extract_text() or "").strip()
                if txt:
                    pages.append((idx, f"Page {idx}", txt))
            return pages or [(1, "Page 1", "")]

        text = raw.decode("utf-8", errors="replace")
        if file_ext == ".md":
            sections = re.split(r"(?m)^(#{1,4}\s+.+)$", text)
            if len(sections) > 1:
                out: List[Tuple[int, str, str]] = []
                cur_heading = ""
                for part in sections:
                    part_s = part.strip()
                    if not part_s:
                        continue
                    if re.match(r"^#{1,4}\s+", part_s):
                        cur_heading = re.sub(r"^#{1,4}\s+", "", part_s)[:100]
                    else:
                        out.append((1, cur_heading, part_s))
                if out:
                    return out
        return [(1, "", text)]

    def upload_document(
        self,
        *,
        raw_bytes: bytes,
        filename: str = "document.txt",
        title: Optional[str] = None,
        folder: str = "General",
        tags: Any = None,
        subject_id: Optional[int] = None,
        goal_id: Optional[str] = None,
        topic_text: str = "",
    ) -> Dict[str, Any]:
        file_ext, mime_type = detect_document_type(raw_bytes, filename)
        doc_id = uuid.uuid4().hex
        storage_key = f"{doc_id}{file_ext}"
        file_path = self._safe_file_path(storage_key)
        if file_path is None:
            raise ValueError("Invalid storage key.")

        clean_title = _sanitize_text_label(title or Path(filename).stem, default="Untitled Document", max_len=140)
        clean_orig = _sanitize_text_label(Path(filename).name, default=f"document{file_ext}", max_len=140)
        resolved_folder = (folder or "").strip()
        if subject_id is not None and (not resolved_folder or resolved_folder.lower() in ("general", "notes")):
            with self.repo._connect() as conn:
                sr = conn.execute("SELECT name FROM study_subjects WHERE id = ?", (int(subject_id),)).fetchone()
                if sr and sr["name"]:
                    resolved_folder = sr["name"]
        clean_folder = _sanitize_text_label(resolved_folder, default="General", max_len=60)
        clean_topic = _sanitize_text_label(topic_text, default="", max_len=90)
        norm_tags = _normalize_tags(tags)
        sha = hashlib.sha256(raw_bytes).hexdigest()
        now = time.time()

        file_path.write_bytes(raw_bytes)

        with self.repo._connect() as conn:
            conn.execute(
                """INSERT INTO knowledge_documents
                   (id, owner_key, title, original_filename, mime_type, file_ext, byte_size,
                    sha256, storage_backend, storage_key, folder, tags_json, page_count,
                    processing_status, error_message, subject_id, goal_id, topic_text, created_at, updated_at)
                   VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, 'local', ?, ?, ?, 1, 'processing', '', ?, ?, ?, ?, ?)""",
                (
                    doc_id, clean_title, clean_orig, mime_type, file_ext, len(raw_bytes),
                    sha, storage_key, clean_folder, json.dumps(norm_tags),
                    subject_id, goal_id, clean_topic, now, now,
                ),
            )

        try:
            pages = self._extract_pages(raw_bytes, file_ext)
            page_count = max(1, max((p[0] for p in pages), default=1))
            chunks_to_insert: List[Tuple[str, str, int, int, str, str, int, float]] = []
            c_idx = 0
            for page_num, heading, page_txt in pages:
                for piece in chunk_text(page_txt):
                    chunks_to_insert.append((
                        uuid.uuid4().hex, doc_id, c_idx, page_num, heading, piece, len(piece), now
                    ))
                    c_idx += 1

            with self.repo._connect() as conn:
                for row_vals in chunks_to_insert:
                    conn.execute(
                        """INSERT INTO knowledge_chunks
                           (id, owner_key, document_id, chunk_index, page_number, heading, content, char_count, created_at)
                           VALUES (?, 'primary', ?, ?, ?, ?, ?, ?, ?)""",
                        row_vals,
                    )
                conn.execute(
                    """UPDATE knowledge_documents
                       SET processing_status = 'ready', page_count = ?, updated_at = ?
                       WHERE id = ? AND owner_key = 'primary'""",
                    (page_count, time.time(), doc_id),
                )
        except Exception as exc:
            logger.warning("Knowledge extraction failed for doc %s: %s", doc_id, type(exc).__name__)
            with self.repo._connect() as conn:
                conn.execute(
                    """UPDATE knowledge_documents
                       SET processing_status = 'failed', error_message = ?, updated_at = ?
                       WHERE id = ? AND owner_key = 'primary'""",
                    (str(exc)[:240], time.time(), doc_id),
                )

        return self.get_document(doc_id)

    def create_note_document(
        self,
        *,
        title: str,
        content: str,
        folder: str = "Notes",
        tags: Any = None,
        subject_id: Optional[int] = None,
        goal_id: Optional[str] = None,
        topic_text: str = "",
    ) -> Dict[str, Any]:
        clean_content = (content or "").strip()
        if not clean_content:
            raise ValueError("Note content cannot be empty.")
        clean_title = _sanitize_text_label(title, default="Knowledge Note", max_len=140)
        return self.upload_document(
            raw_bytes=clean_content.encode("utf-8"),
            filename=f"{clean_title}.md",
            title=clean_title,
            folder=folder,
            tags=tags,
            subject_id=subject_id,
            goal_id=goal_id,
            topic_text=topic_text,
        )

    def list_documents(
        self,
        *,
        folder: Optional[str] = None,
        tag: Optional[str] = None,
        q: Optional[str] = None,
        subject_id: Optional[int] = None,
        topic: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        lim = max(1, min(200, int(limit)))
        with self.repo._connect() as conn:
            if folder:
                rows = conn.execute(
                    "SELECT * FROM knowledge_documents WHERE owner_key = 'primary' AND folder = ? ORDER BY updated_at DESC LIMIT ?",
                    (folder.strip(), lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM knowledge_documents WHERE owner_key = 'primary' ORDER BY updated_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        docs = [self._decode_doc_row(r) for r in rows]
        if subject_id is not None:
            docs = [d for d in docs if d.get("subject_id") is not None and int(d["subject_id"]) == int(subject_id)]
        if topic:
            tp_low = topic.strip().lower()
            docs = [d for d in docs if (d.get("topic_text") or "").strip().lower() == tp_low]
        if tag:
            t_low = tag.strip().lower()
            docs = [d for d in docs if any(str(x).lower() == t_low for x in d.get("tags", []))]
        if q:
            q_low = q.strip().lower()
            docs = [
                d for d in docs
                if q_low in (d.get("title") or "").lower()
                or q_low in (d.get("folder") or "").lower()
                or any(q_low in str(x).lower() for x in d.get("tags", []))
            ]
        return docs

    def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        with self.repo._connect() as conn:
            r = conn.execute(
                "SELECT * FROM knowledge_documents WHERE id = ? AND owner_key = 'primary'",
                (doc_id,),
            ).fetchone()
            if not r:
                return None
            chunks = conn.execute(
                "SELECT id, chunk_index, page_number, heading, content, char_count FROM knowledge_chunks WHERE document_id = ? AND owner_key = 'primary' ORDER BY chunk_index ASC LIMIT 100",
                (doc_id,),
            ).fetchall()
        doc = self._decode_doc_row(r)
        doc["chunks"] = [dict(c) for c in chunks]
        return doc

    def update_document(
        self,
        doc_id: str,
        *,
        title: Optional[str] = None,
        folder: Optional[str] = None,
        tags: Any = None,
        subject_id: Optional[int] = None,
        goal_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        existing = self.get_document(doc_id)
        if not existing:
            return None
        new_title = _sanitize_text_label(title, default=existing["title"], max_len=140) if title is not None else existing["title"]
        new_folder = _sanitize_text_label(folder, default=existing["folder"], max_len=60) if folder is not None else existing["folder"]
        new_tags = _normalize_tags(tags) if tags is not None else existing["tags"]
        new_subj = subject_id if subject_id is not None else existing.get("subject_id")
        new_goal = goal_id if goal_id is not None else existing.get("goal_id")

        with self.repo._connect() as conn:
            conn.execute(
                """UPDATE knowledge_documents
                   SET title = ?, folder = ?, tags_json = ?, subject_id = ?, goal_id = ?, updated_at = ?
                   WHERE id = ? AND owner_key = 'primary'""",
                (new_title, new_folder, json.dumps(new_tags), new_subj, new_goal, time.time(), doc_id),
            )
        return self.get_document(doc_id)

    def delete_document(self, doc_id: str) -> bool:
        doc = self.get_document(doc_id)
        if not doc:
            return False
        with self.repo._connect() as conn:
            cur = conn.execute(
                "DELETE FROM knowledge_documents WHERE id = ? AND owner_key = 'primary'",
                (doc_id,),
            )
            deleted = cur.rowcount > 0
        if deleted:
            fp = self._safe_file_path(doc.get("storage_key", ""))
            if fp and fp.exists():
                try:
                    fp.unlink()
                except Exception:
                    pass
        return deleted

    def get_download_path(self, doc_id: str) -> Optional[Tuple[Path, Dict[str, Any]]]:
        doc = self.get_document(doc_id)
        if not doc:
            return None
        fp = self._safe_file_path(doc.get("storage_key", ""))
        if not fp or not fp.exists():
            return None
        return (fp, doc)

    def get_pdf_page_bytes(self, doc_id: str, page_number: int) -> Optional[bytes]:
        """Extracts a single PDF page as a standalone 1-page PDF for slide-by-slide viewing."""
        resolved = self.get_download_path(doc_id)
        if not resolved:
            return None
        fp, doc = resolved
        if doc.get("file_ext") != ".pdf":
            return None
        reader = PdfReader(str(fp))
        total = len(reader.pages)
        if total == 0:
            return None
        idx = max(0, min(total - 1, int(page_number) - 1))
        writer = PdfWriter()
        writer.add_page(reader.pages[idx])
        buf = io.BytesIO()
        writer.write(buf)
        return buf.getvalue()

    def retrieve_relevant_chunks(
        self,
        query: str,
        *,
        limit: int = 5,
        folder: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Shared page-aware retrieval across Main ULTRON & Study Space."""
        terms = [t for t in re.findall(r"[a-z0-9]{2,}", (query or "").lower()) if len(t) >= 2]
        if not terms:
            return []

        with self.repo._connect() as conn:
            if folder:
                rows = conn.execute(
                    """SELECT c.id, c.document_id, c.chunk_index, c.page_number, c.heading, c.content,
                              d.title, d.folder, d.tags_json
                       FROM knowledge_chunks c
                       JOIN knowledge_documents d ON d.id = c.document_id
                       WHERE c.owner_key = 'primary' AND d.processing_status = 'ready' AND d.folder = ?""",
                    (folder.strip(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT c.id, c.document_id, c.chunk_index, c.page_number, c.heading, c.content,
                              d.title, d.folder, d.tags_json
                       FROM knowledge_chunks c
                       JOIN knowledge_documents d ON d.id = c.document_id
                       WHERE c.owner_key = 'primary' AND d.processing_status = 'ready'""",
                ).fetchall()

        scored: List[Tuple[float, Dict[str, Any]]] = []
        for r in rows:
            content_low = (r["content"] or "").lower()
            title_low = (r["title"] or "").lower()
            tags_low = (r["tags_json"] or "").lower()
            hits = 0.0
            for term in terms:
                if term in content_low:
                    hits += 1.0 + min(2.0, content_low.count(term) * 0.2)
                if term in title_low:
                    hits += 1.5
                if term in tags_low:
                    hits += 1.0
            if hits <= 0:
                continue
            snippet = (r["content"] or "").strip()
            if len(snippet) > 420:
                snippet = snippet[:417].rstrip() + "..."
            scored.append((hits, {
                "chunk_id": r["id"],
                "document_id": r["document_id"],
                "title": r["title"],
                "folder": r["folder"],
                "page_number": int(r["page_number"] or 1),
                "heading": r["heading"] or "",
                "snippet": snippet,
                "citation": f"[{r['title']}, p. {int(r['page_number'] or 1)}]",
                "score": round(hits, 2),
            }))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:max(1, min(12, int(limit)))]]

    def format_context_block(self, query: str, limit: int = 3) -> str:
        """Formats top knowledge chunks with page-level citations for AI prompts."""
        hits = self.retrieve_relevant_chunks(query, limit=limit)
        if not hits:
            return ""
        lines = ["Relevant Knowledge Library Excerpts (cite as [Title, p. N] when used):"]
        for h in hits:
            lines.append(f"- {h['citation']}: {h['snippet']}")
        return "\n".join(lines)
