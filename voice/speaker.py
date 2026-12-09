"""ULTRON Reliable Low-Latency Neural Voice Engine.

Features:
1. Complete multi-paragraph speech (no arbitrary 360-char truncation)
2. Paragraph- and sentence-aware chunking with natural pacing
3. Incremental streaming TTS (`begin_streaming_utterance` / `feed_streaming_chunk`)
   so Sentence 1 plays while later paragraphs are still generating
4. Strict utterance_id + chunk_index ordering, retries, and offline Piper fallback
5. Deterministic cancellation (`interrupt`) and structured non-PII diagnostics
"""

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import io
import queue
import re
import subprocess
import threading
import time
import wave
from typing import Any, Callable, Dict, List, Optional, Tuple
import edge_tts
from config import IS_CLOUD_DEPLOYMENT, MODELS_DIR, SPEAKER_OUTPUT_TARGET

PIPER_MODEL_PATH = MODELS_DIR / "piper" / "en_US-lessac-medium.onnx"
DEFAULT_VOICE = "en-US-BrianMultilingualNeural"
MAX_TTS_CHUNK_CHARS = 260


def sanitize_for_speech(text: str) -> str:
    """Cleans markdown & LaTeX into natural spoken teacher phrasing while preserving paragraph breaks."""
    if not text:
        return ""
    text = re.sub(r"\[\[TEACHER_VOICE:\s*([\s\S]*?)\]\]", " ", text)
    text = re.sub(r"\[\[ACTION:[^\]]+\]\]", " ", text)
    text = re.sub(r"\[\[/?SOL\]\]", " ", text)
    text = re.sub(r"```[\s\S]*?```", " Here is the code solution. ", text)
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)

    # Expand common physics/math LaTeX and units cleanly
    text = re.sub(r"\\frac\{([^}]+)\}\{([^}]+)\}", r"\1 over \2", text)
    text = re.sub(r"\\sqrt\{([^}]+)\}", r"square root of \1", text)
    text = re.sub(r"\\times|\\cdot", " times ", text)
    text = re.sub(r"\\div", " divided by ", text)
    text = re.sub(r"\\pm", " plus or minus ", text)
    text = re.sub(r"\\pi\b", " pi ", text)
    text = re.sub(r"\\theta\b", " theta ", text)
    text = re.sub(r"\\alpha\b", " alpha ", text)
    text = re.sub(r"\\beta\b", " beta ", text)
    text = re.sub(r"\\Delta\b", " delta ", text)
    text = re.sub(r"\\int\b", " the integral of ", text)
    text = re.sub(r"\\infty\b", " infinity ", text)
    text = re.sub(r"\\approx", " is approximately ", text)
    text = re.sub(r"\\neq", " is not equal to ", text)
    text = re.sub(r"\\leq", " is less than or equal to ", text)
    text = re.sub(r"\\geq", " is greater than or equal to ", text)
    text = re.sub(r"\^2\b", " squared ", text)
    text = re.sub(r"\^3\b", " cubed ", text)
    text = re.sub(r"\^\{([^}]+)\}", r" to the power of \1", text)
    text = re.sub(r"\\[a-zA-Z]+", " ", text)

    # Units & arrows
    text = text.replace("°C", " degrees Celsius ").replace("°F", " degrees Fahrenheit ")
    text = re.sub(r"\bm/s\^?2\b", "meters per second squared", text)
    text = re.sub(r"\bm/s\b", "meters per second", text)
    text = re.sub(r"\bkm/h\b", "kilometers per hour", text)
    text = text.replace("->", " gives ").replace("=>", " implies ")
    text = re.sub(r"\+", " plus ", text)
    text = re.sub(r"=", " equals ", text)
    text = re.sub(r"(?<=\s)-(?=\s)", " minus ", text)

    # Preserve paragraph breaks (`\n\n`) while turning list/heading markers into gentle pauses
    text = text.replace("\r\n", "\n")
    paragraphs = re.split(r"\n\s*\n+", text)
    cleaned_paragraphs: List[str] = []
    for para in paragraphs:
        lines = []
        for raw_line in para.split("\n"):
            line = re.sub(r"^#{1,6}\s+", "", raw_line.strip())
            line = re.sub(r"^\s*[-*•]\s+", "", line)
            line = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", line)
            line = re.sub(r"`([^`]+)`", r"\1", line)
            line = re.sub(r"[^\w\s.,!?;:'\"%-]", " ", line)
            line = re.sub(r"\s+", " ", line).strip()
            if line:
                if line[-1] not in ".!?:;,":
                    line += "."
                lines.append(line)
        joined = " ".join(lines).strip()
        if joined:
            cleaned_paragraphs.append(joined)
    return "\n\n".join(cleaned_paragraphs)


def split_sentences(text: str) -> List[str]:
    """Splits text into natural sentences without losing abbreviations or trailing fragments."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text.strip()) if p.strip()]
    if not parts:
        return [text.strip()] if text.strip() else []
    merged: List[str] = []
    for p in parts:
        if merged and len(merged[-1]) < 12:
            merged[-1] = f"{merged[-1]} {p}"
        else:
            merged.append(p)
    return merged


def _split_long_sentence(sentence: str, max_chars: int = MAX_TTS_CHUNK_CHARS) -> List[str]:
    """Safely splits overly long clauses at commas/semicolons/spaces so TTS API limits are never hit."""
    if len(sentence) <= max_chars:
        return [sentence]
    pieces: List[str] = []
    clauses = re.split(r"(?<=[,;:])\s+", sentence)
    curr = ""
    for cl in clauses:
        if len(cl) > max_chars:
            if curr:
                pieces.append(curr.strip())
                curr = ""
            words = cl.split()
            wbuf = ""
            for w in words:
                if wbuf and len(wbuf) + 1 + len(w) > max_chars:
                    pieces.append(wbuf.strip())
                    wbuf = w
                else:
                    wbuf = f"{wbuf} {w}".strip()
            if wbuf:
                pieces.append(wbuf.strip())
        elif curr and len(curr) + 1 + len(cl) > max_chars:
            pieces.append(curr.strip())
            curr = cl
        else:
            curr = f"{curr} {cl}".strip()
    if curr:
        pieces.append(curr.strip())
    return [p for p in pieces if p]


def _tts_text_for_chunk(text: str, *, is_final: bool) -> str:
    """Avoid a full punctuation pause at an audio boundary that immediately continues."""
    if is_final:
        return text
    # The next audio chunk continues the same utterance, so trailing punctuation
    # makes Edge-TTS insert a sentence/clause pause that the player then repeats.
    text = text.rstrip()
    closing_marks = "\"'’”)]}"
    closing = ""
    while text and text[-1] in closing_marks:
        closing = text[-1] + closing
        text = text[:-1].rstrip()
    while text and text[-1] in ".!?,;:":
        text = text[:-1].rstrip()
    return text + closing


def chunk_for_speech(clean_text: str, first_chunk_target: int = 150, max_chunk_chars: int = MAX_TTS_CHUNK_CHARS) -> List[Tuple[str, bool]]:
    """Splits sanitized text into [(chunk_text, is_paragraph_end), ...] preserving every paragraph in order.

    Chunk 0 stays concise (`~150 chars` / 1 sentence) for minimal time-to-first-audio,
    while subsequent chunks group 1-2 sentences up to `max_chunk_chars` for natural continuity.
    """
    if not clean_text or not clean_text.strip():
        return []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", clean_text) if p.strip()]
    out: List[Tuple[str, bool]] = []
    is_very_first = True

    for para in paragraphs:
        sentences: List[str] = []
        for s in split_sentences(para):
            sentences.extend(_split_long_sentence(s, max_chunk_chars))

        para_chunks: List[str] = []
        buf = ""
        for s in sentences:
            limit = first_chunk_target if (is_very_first and not para_chunks and not buf) else max_chunk_chars
            if not buf:
                buf = s
                if is_very_first:
                    para_chunks.append(buf)
                    buf = ""
                    is_very_first = False
            elif len(buf) + 1 + len(s) <= limit:
                buf = f"{buf} {s}"
            else:
                para_chunks.append(buf)
                buf = s
                is_very_first = False
        if buf:
            para_chunks.append(buf)
            is_very_first = False

        for idx, ch in enumerate(para_chunks):
            out.append((ch, idx == len(para_chunks) - 1))

    return out


def extract_spoken_lead(clean_text: str, max_chars: int = 360) -> str:
    """Compatibility helper; main Speaker.speak() no longer truncates paragraphs."""
    if len(clean_text) <= max_chars:
        return clean_text
    sentences = split_sentences(clean_text)
    lead = []
    total = 0
    for s in sentences:
        if total + len(s) <= max_chars or not lead:
            lead.append(s)
            total += len(s) + 1
        else:
            break
    result = " ".join(lead).strip()
    if len(result) > max_chars:
        result = result[:max_chars].rsplit(" ", 1)[0] + "."
    return result


class Speaker:
    def __init__(self, voice: str = DEFAULT_VOICE, output_target: str = SPEAKER_OUTPUT_TARGET):
        self.voice = voice
        if IS_CLOUD_DEPLOYMENT and output_target not in ("browser", "mute"):
            output_target = "browser"
        self.output_target = output_target  # "browser", "laptop", "both", "mute"
        self.lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.is_speaking = False
        self._cancel_seq = 0
        self._utterance_seq = 0
        self._active_utterance_id = 0

        # Callback: (spoken_text, audio_bytes, mime_type, meta_dict) OR legacy 3-arg
        self.on_speak_callback: Optional[Callable[..., None]] = None
        self.on_interrupt_callback: Optional[Callable[[int], None]] = None
        self._piper_voice = None
        self._piper_lock = threading.Lock()

        # Streaming utterance queues: utterance_id -> Queue[(chunk_text, paragraph_end) | None]
        self._stream_queues: Dict[int, "queue.Queue[Optional[Tuple[str, bool]]]"] = {}

        # Structured non-PII diagnostics
        self._diag: Dict[str, Any] = {
            "utterances_started": 0,
            "utterances_completed": 0,
            "utterances_interrupted": 0,
            "chunks_generated": 0,
            "chunks_retried": 0,
            "chunks_failed": 0,
            "fallback_piper_count": 0,
            "last_first_chunk_ms": 0.0,
            "avg_first_chunk_ms": 0.0,
            "active_utterance_id": 0,
        }
        self._first_chunk_samples: deque = deque(maxlen=25)
        self._diag_events: deque = deque(maxlen=50)

    def _log_event(self, event: str, **fields: Any):
        entry = {"ts": round(time.time(), 3), "event": event, **fields}
        with self.state_lock:
            self._diag_events.append(entry)

    def get_diagnostics(self) -> Dict[str, Any]:
        with self.state_lock:
            return {
                **self._diag,
                "voice": self.voice,
                "output_target": self.output_target,
                "is_speaking": self.is_speaking,
                "cancel_seq": self._cancel_seq,
                "recent_events": list(self._diag_events)[-20:],
            }

    def set_voice(self, voice_name: str):
        self.voice = voice_name

    def set_output_target(self, target: str):
        if IS_CLOUD_DEPLOYMENT and target not in ("browser", "mute"):
            target = "browser"
        self.output_target = target
        print(f"[Speaker] Audio output routed to: {target}")

    def set_on_speak_listener(self, callback: Callable[..., None]):
        """Callback receives (spoken_text, audio_bytes, mime_type, meta_dict)."""
        self.on_speak_callback = callback

    def set_on_interrupt_listener(self, callback: Callable[[int], None]):
        """Callback receives min_valid_utterance_id so connected clients drop stale queues."""
        self.on_interrupt_callback = callback

    def _emit_audio(self, text: str, audio_bytes: bytes, mime: str, meta: Dict[str, Any]):
        if not self.on_speak_callback:
            return
        try:
            self.on_speak_callback(text, audio_bytes, mime, meta)
        except TypeError:
            # Backward compatibility for 3-arg listeners
            self.on_speak_callback(text, audio_bytes, mime)
        except Exception as e:
            print(f"[Speaker] Speak callback error: {e}")

    def interrupt(self) -> int:
        """Cancels any queued/playing utterance cleanly and notifies WebSocket clients."""
        with self.state_lock:
            self._cancel_seq += 1
            if self.is_speaking:
                self._diag["utterances_interrupted"] += 1
            self.is_speaking = False
            min_valid_id = self._utterance_seq + 1
            # Unblock any waiting streaming queues cleanly
            for q in self._stream_queues.values():
                try:
                    q.put_nowait(None)
                except Exception:
                    pass
            self._stream_queues.clear()
        self._log_event("utterance_interrupted", min_valid_utterance_id=min_valid_id)
        if self.on_interrupt_callback:
            try:
                self.on_interrupt_callback(min_valid_id)
            except Exception:
                pass
        return min_valid_id

    def _get_piper_voice(self):
        if self._piper_voice is None and PIPER_MODEL_PATH.exists():
            try:
                from piper.voice import PiperVoice
                self._piper_voice = PiperVoice.load(str(PIPER_MODEL_PATH))
            except Exception as e:
                print(f"[Speaker] Could not load Piper voice: {e}")
        return self._piper_voice

    def _synthesize_edge_memory(self, text: str) -> Optional[bytes]:
        """Streams Edge-TTS directly into RAM with slight warm teacher cadence (+6%)."""
        async def _stream():
            tts = edge_tts.Communicate(text, self.voice, rate="+6%")
            buf = bytearray()
            async for msg in tts.stream():
                if msg["type"] == "audio":
                    buf.extend(msg["data"])
            return bytes(buf)

        return asyncio.run(asyncio.wait_for(_stream(), timeout=15.0))

    def _synthesize_piper_memory(self, text: str) -> Optional[bytes]:
        with self._piper_lock:
            p_voice = self._get_piper_voice()
            if not p_voice:
                return None
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wav_file:
                p_voice.synthesize_wav(text, wav_file)
            return buf.getvalue()

    def _synthesize_chunk(self, chunk_text: str, retries: int = 2) -> Tuple[Optional[bytes], str]:
        """Synthesizes a single chunk with bounded retries and offline Piper fallback."""
        if self.voice == "browser-instant":
            return b"", "browser-instant"

        if self.voice.startswith("local-piper") or not self.voice:
            wav_bytes = self._synthesize_piper_memory(chunk_text)
            if wav_bytes:
                return wav_bytes, "audio/wav"

        last_err = None
        for attempt in range(retries + 1):
            try:
                mp3_bytes = self._synthesize_edge_memory(chunk_text)
                if mp3_bytes:
                    return mp3_bytes, "audio/mp3"
            except Exception as edge_err:
                last_err = edge_err
                if attempt < retries:
                    with self.state_lock:
                        self._diag["chunks_retried"] += 1
                    time.sleep(0.15 * (attempt + 1))

        if last_err:
            print(f"[Speaker] Edge-TTS fallback after retries ({last_err}), trying Piper...")
        wav_bytes = self._synthesize_piper_memory(chunk_text)
        if wav_bytes:
            with self.state_lock:
                self._diag["fallback_piper_count"] += 1
            return wav_bytes, "audio/wav"
        return None, ""

    def _allocate_utterance(self) -> Tuple[int, int]:
        with self.state_lock:
            self._utterance_seq += 1
            uid = self._utterance_seq
            self._active_utterance_id = uid
            self._diag["utterances_started"] += 1
            self._diag["active_utterance_id"] = uid
            seq = self._cancel_seq
        return uid, seq

    def _record_first_chunk_latency(self, uid: int, elapsed_ms: float):
        with self.state_lock:
            self._diag["last_first_chunk_ms"] = round(elapsed_ms, 1)
            self._first_chunk_samples.append(elapsed_ms)
            avg = sum(self._first_chunk_samples) / len(self._first_chunk_samples)
            self._diag["avg_first_chunk_ms"] = round(avg, 1)
        self._log_event("first_chunk_ready", utterance_id=uid, latency_ms=round(elapsed_ms, 1))

    def _play_local_laptop(self, audio_bytes: bytes):
        if not audio_bytes or IS_CLOUD_DEPLOYMENT:
            return
        try:
            subprocess.run(
                ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-i", "pipe:0"],
                input=audio_bytes,
                check=False,
                timeout=30,
            )
        except Exception:
            pass

    def speak(self, text: str, block: bool = False) -> int:
        """Speaks ALL paragraphs completely in strict order using low-latency sentence chunks."""
        if self.output_target == "mute":
            return 0
        clean_text = sanitize_for_speech(text)
        chunks = chunk_for_speech(clean_text)
        if not chunks:
            return 0

        uid, my_seq = self._allocate_utterance()
        self._log_event("utterance_queued", utterance_id=uid, chunk_count=len(chunks), char_count=len(clean_text))

        if block:
            self._speak_chunks_worker(uid, my_seq, chunks)
        else:
            threading.Thread(
                target=self._speak_chunks_worker,
                args=(uid, my_seq, chunks),
                daemon=True,
            ).start()
        return uid

    def _speak_chunks_worker(self, uid: int, my_seq: int, chunks: List[Tuple[str, bool]]):
        t0 = time.perf_counter()
        total_chunks = len(chunks)
        tts_chunks = [
            _tts_text_for_chunk(text, is_final=(idx == total_chunks - 1))
            for idx, (text, _) in enumerate(chunks)
        ]
        with self.lock:
            if self._cancel_seq != my_seq:
                return
            self.is_speaking = True
            completed = False
            executor: Optional[ThreadPoolExecutor] = None
            try:
                if total_chunks > 1:
                    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix=f"tts-{uid}")
                next_submit = 1
                pending_futures: Dict[int, Any] = {}

                # Kick off up to 2 prefetch tasks ahead while synthesizing chunk 0 cleanly
                if executor is not None:
                    while next_submit < total_chunks and len(pending_futures) < 2:
                        pending_futures[next_submit] = executor.submit(
                            self._synthesize_chunk, tts_chunks[next_submit]
                        )
                        next_submit += 1

                for idx, (ch_text, para_end) in enumerate(chunks):
                    if self._cancel_seq != my_seq:
                        return
                    if idx == 0:
                        audio_bytes, mime = self._synthesize_chunk(tts_chunks[idx])
                    else:
                        fut = pending_futures.pop(idx)
                        audio_bytes, mime = fut.result()
                        if executor is not None:
                            while (
                                next_submit < total_chunks
                                and len(pending_futures) < 2
                                and self._cancel_seq == my_seq
                            ):
                                pending_futures[next_submit] = executor.submit(
                                    self._synthesize_chunk, tts_chunks[next_submit]
                                )
                                next_submit += 1

                    if self._cancel_seq != my_seq:
                        return
                    if audio_bytes is None:
                        with self.state_lock:
                            self._diag["chunks_failed"] += 1
                        self._log_event("chunk_failed", utterance_id=uid, chunk_index=idx)
                        continue

                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    if idx == 0:
                        self._record_first_chunk_latency(uid, elapsed_ms)

                    with self.state_lock:
                        self._diag["chunks_generated"] += 1

                    meta = {
                        "utterance_id": uid,
                        "chunk_index": idx,
                        "total_chunks": total_chunks,
                        "is_final": (idx == total_chunks - 1),
                        "paragraph_end": para_end,
                        "latency_ms": round(elapsed_ms, 1),
                    }
                    if self.output_target in ("browser", "both"):
                        audio_text = tts_chunks[idx] if mime == "browser-instant" else ch_text
                        self._emit_audio(audio_text, audio_bytes, mime, meta)
                    if self.output_target in ("laptop", "both") and mime != "browser-instant":
                        self._play_local_laptop(audio_bytes)
                completed = True
            except Exception as e:
                with self.state_lock:
                    self._diag["chunks_failed"] += 1
                print(f"[Speaker] Playback error: {e}")
            finally:
                if executor is not None:
                    executor.shutdown(wait=False, cancel_futures=True)
                self.is_speaking = False
                if completed and self._cancel_seq == my_seq:
                    with self.state_lock:
                        self._diag["utterances_completed"] += 1
                    self._log_event("utterance_synthesized", utterance_id=uid, chunks=total_chunks)

    # ==========================================================
    # INCREMENTAL STREAMING UTTERANCE API (LLM -> TTS Overlap)
    # ==========================================================
    def begin_streaming_utterance(self) -> int:
        """Starts an incremental utterance worker that speaks sentences as soon as generated."""
        if self.output_target == "mute":
            return 0
        uid, my_seq = self._allocate_utterance()
        q: "queue.Queue[Optional[Tuple[str, bool]]]" = queue.Queue()
        with self.state_lock:
            self._stream_queues[uid] = q
        self._log_event("stream_utterance_started", utterance_id=uid)
        threading.Thread(
            target=self._stream_worker,
            args=(uid, my_seq, q),
            daemon=True,
        ).start()
        return uid

    def feed_streaming_chunk(self, uid: int, raw_text: str, paragraph_end: bool = False):
        if not uid or self.output_target == "mute":
            return
        q = self._stream_queues.get(uid)
        if not q:
            return
        clean_text = sanitize_for_speech(raw_text)
        chunks = chunk_for_speech(clean_text, first_chunk_target=160)
        for idx, (ch, p_end) in enumerate(chunks):
            is_last_para = paragraph_end if idx == len(chunks) - 1 else p_end
            q.put((ch, is_last_para))

    def finish_streaming_utterance(self, uid: int):
        if not uid:
            return
        q = self._stream_queues.get(uid)
        if q:
            q.put(None)

    def _stream_worker(self, uid: int, my_seq: int, q: "queue.Queue[Optional[Tuple[str, bool]]]"):
        t0 = time.perf_counter()
        chunk_idx = 0
        pending_next: Optional[Tuple[str, bool]] = None

        with self.lock:
            if self._cancel_seq != my_seq:
                return
            self.is_speaking = True
            completed = False
            try:
                while True:
                    if self._cancel_seq != my_seq:
                        return
                    if pending_next is None:
                        item = q.get(timeout=45.0)
                        if item is None:
                            break
                        pending_next = item

                    # Look ahead one item so we know `is_final` accurately!
                    curr_text, curr_para_end = pending_next
                    next_item = q.get(timeout=45.0)
                    is_final = next_item is None
                    pending_next = next_item
                    tts_text = _tts_text_for_chunk(curr_text, is_final=is_final)

                    if self._cancel_seq != my_seq:
                        return
                    audio_bytes, mime = self._synthesize_chunk(tts_text)
                    if self._cancel_seq != my_seq:
                        return
                    if audio_bytes is None:
                        with self.state_lock:
                            self._diag["chunks_failed"] += 1
                        self._log_event("chunk_failed", utterance_id=uid, chunk_index=chunk_idx)
                    else:
                        elapsed_ms = (time.perf_counter() - t0) * 1000.0
                        if chunk_idx == 0:
                            self._record_first_chunk_latency(uid, elapsed_ms)
                        with self.state_lock:
                            self._diag["chunks_generated"] += 1
                        meta = {
                            "utterance_id": uid,
                            "chunk_index": chunk_idx,
                            "total_chunks": None,
                            "is_final": is_final,
                            "paragraph_end": curr_para_end,
                            "latency_ms": round(elapsed_ms, 1),
                        }
                        if self.output_target in ("browser", "both"):
                            audio_text = tts_text if mime == "browser-instant" else curr_text
                            self._emit_audio(audio_text, audio_bytes, mime, meta)
                        if self.output_target in ("laptop", "both") and mime != "browser-instant":
                            self._play_local_laptop(audio_bytes)
                    chunk_idx += 1
                    if is_final:
                        break
                completed = True
            except queue.Empty:
                print(f"[Speaker] Stream utterance {uid} timed out waiting for final flush.")
            except Exception as e:
                print(f"[Speaker] Stream worker error: {e}")
            finally:
                with self.state_lock:
                    self._stream_queues.pop(uid, None)
                    if completed and self._cancel_seq == my_seq:
                        self._diag["utterances_completed"] += 1
                self.is_speaking = False
                self._log_event("stream_utterance_finished", utterance_id=uid, chunks=chunk_idx)
