"""Secure Custom Background Image Validation, Sanitization & Storage Backend.

Enforces:
- Dedicated user-data directory outside static/ (data/study_backgrounds/)
- Streaming byte size ceiling (5 MB) before full decode
- Magic-byte format verification (JPG, PNG, WebP only; no SVG/HTML/EXE/GIF)
- Actual pixel decode & bounds checks via OpenCV (320x240 .. 4096x4096, <= 16.8 MP)
- Lossless/safe re-encode via OpenCV stripping EXIF metadata & appended payloads
- Strict UUID filenames & path-traversal rejection (never trusts user filenames)
"""

import hashlib
import os
from pathlib import Path
import re
import uuid
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np
from fastapi import HTTPException, Request

from config import BG_STORAGE_BACKEND, DATA_DIR
from study.repository import StudyRepository

MAX_BG_BYTES = 5 * 1024 * 1024  # 5 MB
MIN_BG_BYTES = 32
MIN_WIDTH = 320
MIN_HEIGHT = 240
MAX_WIDTH = 4096
MAX_HEIGHT = 4096
MAX_PIXELS = 4096 * 4096

STUDY_BG_DIR = (DATA_DIR / "study_backgrounds").resolve()
STUDY_BG_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_BG_ID_RE = re.compile(r"^[a-f0-9]{32}$")


def detect_image_magic(raw: bytes) -> Optional[Tuple[str, str]]:
    """Detects image format strictly from binary magic bytes."""
    if len(raw) >= 3 and raw[:3] == b"\xff\xd8\xff":
        return (".jpg", "image/jpeg")
    if len(raw) >= 8 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        return (".png", "image/png")
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return (".webp", "image/webp")
    return None


def _sanitize_label(label: str) -> str:
    clean = re.sub(r"[<>\"'\\/\x00-\x1f]", "", (label or "").strip())
    return (clean[:60] or "Custom Background")


class BackgroundManager:
    """Validates, sanitizes, persists, and serves Study Space user backgrounds."""

    def __init__(
        self,
        repo: StudyRepository,
        storage_dir: Optional[Path] = None,
        storage_backend: Optional[str] = None,
    ):
        self.repo = repo
        self.storage_dir = (storage_dir or STUDY_BG_DIR).resolve()
        self.storage_backend = (storage_backend or BG_STORAGE_BACKEND or "local").strip().lower()
        if getattr(self.repo.db, "is_postgres", False):
            self.storage_backend = "database"
        if self.storage_backend != "database":
            self.storage_dir.mkdir(parents=True, exist_ok=True)

    async def read_bounded_stream(self, request: Request) -> bytes:
        """Enforces MAX_BG_BYTES limit while streaming HTTP request body."""
        content_len = request.headers.get("content-length")
        if content_len:
            try:
                if int(content_len) > MAX_BG_BYTES:
                    raise HTTPException(status_code=413, detail="Background image exceeds 5 MB maximum size.")
            except ValueError:
                pass

        buf = bytearray()
        async for chunk in request.stream():
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > MAX_BG_BYTES:
                raise HTTPException(status_code=413, detail="Background image exceeds 5 MB maximum size.")
        return bytes(buf)

    def validate_and_reencode(self, raw_bytes: bytes) -> Tuple[bytes, str, str, int, int]:
        """Validates magic bytes, pixel dimensions, and re-encodes to strip EXIF/metadata."""
        if len(raw_bytes) < MIN_BG_BYTES:
            raise HTTPException(status_code=400, detail="Uploaded file is too small or empty.")
        if len(raw_bytes) > MAX_BG_BYTES:
            raise HTTPException(status_code=413, detail="Background image exceeds 5 MB maximum size.")

        magic = detect_image_magic(raw_bytes)
        if not magic:
            raise HTTPException(
                status_code=400,
                detail="Unsupported or invalid image content. Only valid JPG, PNG, and WebP images are allowed.",
            )
        ext, mime = magic

        arr = np.frombuffer(raw_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
        if img is None or img.size == 0 or len(img.shape) < 2:
            raise HTTPException(status_code=400, detail="Corrupted or unreadable image file.")

        height, width = int(img.shape[0]), int(img.shape[1])
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            raise HTTPException(
                status_code=400,
                detail=f"Image dimensions ({width}x{height}) are too small; minimum is {MIN_WIDTH}x{MIN_HEIGHT}.",
            )
        if width > MAX_WIDTH or height > MAX_HEIGHT or (width * height) > MAX_PIXELS:
            raise HTTPException(
                status_code=400,
                detail=f"Image dimensions ({width}x{height}) exceed {MAX_WIDTH}x{MAX_HEIGHT} limit.",
            )

        # Normalize to 3/4 channels cleanly before re-encoding (strips EXIF, comments & polyglot trailing payloads)
        if ext == ".jpg":
            if len(img.shape) == 3 and img.shape[2] == 4:
                img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
            ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        elif ext == ".png":
            ok, enc = cv2.imencode(".png", img, [int(cv2.IMWRITE_PNG_COMPRESSION), 6])
        else:
            if len(img.shape) == 3 and img.shape[2] == 4:
                img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
            ok, enc = cv2.imencode(".webp", img, [int(cv2.IMWRITE_WEBP_QUALITY), 88])

        if not ok or enc is None:
            raise HTTPException(status_code=400, detail="Failed to sanitize and re-encode image.")

        clean_bytes = enc.tobytes()
        if len(clean_bytes) > MAX_BG_BYTES:
            raise HTTPException(status_code=413, detail="Processed image exceeds 5 MB limit.")

        return clean_bytes, ext, mime, width, height

    def save_uploaded_image(self, raw_bytes: bytes, label: str = "Custom Background") -> Dict[str, Any]:
        """Validates, sanitizes, stores safely (local disk or DB blob), and registers metadata."""
        clean_bytes, ext, mime, width, height = self.validate_and_reencode(raw_bytes)
        bg_id = uuid.uuid4().hex
        stored_filename = f"{bg_id}{ext}"
        digest = hashlib.sha256(clean_bytes).hexdigest()

        use_db_blobs = (self.storage_backend == "database") or getattr(self.repo.db, "is_postgres", False)
        if not use_db_blobs:
            self.storage_dir.mkdir(parents=True, exist_ok=True)
            target_path = (self.storage_dir / stored_filename).resolve()
            if not target_path.is_relative_to(self.storage_dir):
                raise HTTPException(status_code=400, detail="Invalid target storage path.")

            tmp_path = self.storage_dir / f".tmp_{stored_filename}"
            try:
                with open(tmp_path, "wb") as f:
                    f.write(clean_bytes)
                os.replace(tmp_path, target_path)
                os.chmod(target_path, 0o600)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except Exception:
                        pass

        return self.repo.register_background(
            bg_id=bg_id,
            label=_sanitize_label(label),
            stored_filename=stored_filename,
            mime_type=mime,
            width=width,
            height=height,
            size_bytes=len(clean_bytes),
            sha256=digest,
            kind="uploaded",
            image_bytes=clean_bytes if use_db_blobs else None,
        )

    def resolve_uploaded_payload(self, bg_id: str) -> Tuple[Optional[Path], Optional[bytes], str]:
        """Validates `bg_id` strictly and resolves either DB blob bytes or safe local path."""
        if not ALLOWED_BG_ID_RE.fullmatch(bg_id or ""):
            raise HTTPException(status_code=404, detail="Background not found.")
        meta = self.repo.get_background(bg_id)
        if not meta or meta.get("kind") != "uploaded":
            raise HTTPException(status_code=404, detail="Background not found.")

        use_db_blobs = (self.storage_backend == "database") or getattr(self.repo.db, "is_postgres", False)
        if use_db_blobs:
            blob = self.repo.get_background_blob(bg_id)
            if blob and blob.get("image_bytes"):
                return None, blob["image_bytes"], blob.get("mime_type") or meta["mime_type"]

        fname = meta.get("stored_filename", "")
        if not fname or "/" in fname or "\\" in fname or ".." in fname:
            raise HTTPException(status_code=404, detail="Invalid background filename.")

        resolved = (self.storage_dir / fname).resolve()
        if resolved.is_relative_to(self.storage_dir) and resolved.is_file():
            return resolved, None, meta["mime_type"]

        blob = self.repo.get_background_blob(bg_id)
        if blob and blob.get("image_bytes"):
            return None, blob["image_bytes"], blob.get("mime_type") or meta["mime_type"]
        raise HTTPException(status_code=404, detail="Background file missing.")

    def resolve_uploaded_file(self, bg_id: str) -> Tuple[Path, str]:
        """Validates `bg_id` strictly and resolves safe path inside data/study_backgrounds/."""
        if not ALLOWED_BG_ID_RE.fullmatch(bg_id or ""):
            raise HTTPException(status_code=404, detail="Background not found.")
        meta = self.repo.get_background(bg_id)
        if not meta or meta.get("kind") != "uploaded":
            raise HTTPException(status_code=404, detail="Background not found.")

        fname = meta.get("stored_filename", "")
        if not fname or "/" in fname or "\\" in fname or ".." in fname:
            raise HTTPException(status_code=404, detail="Invalid background filename.")

        resolved = (self.storage_dir / fname).resolve()
        if not resolved.is_relative_to(self.storage_dir) or not resolved.is_file():
            raise HTTPException(status_code=404, detail="Background file missing.")
        return resolved, meta["mime_type"]

    def delete_uploaded_image(self, bg_id: str) -> Dict[str, Any]:
        if not ALLOWED_BG_ID_RE.fullmatch(bg_id or ""):
            raise HTTPException(status_code=404, detail="Background not found.")
        meta = self.repo.get_background(bg_id)
        if not meta or meta.get("kind") != "uploaded":
            raise HTTPException(status_code=404, detail="Custom background not found.")

        resolved = (self.storage_dir / meta["stored_filename"]).resolve()
        deleted = self.repo.delete_background(bg_id)
        if deleted and resolved.is_relative_to(self.storage_dir) and resolved.exists():
            try:
                resolved.unlink()
            except Exception:
                pass

        prefs = self.repo.get_prefs()
        if prefs.get("active_background_id") == bg_id:
            prefs = self.repo.reset_background_prefs()
        return {"deleted": deleted, "preferences": prefs}
