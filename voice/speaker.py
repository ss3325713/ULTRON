"""ULTRON Low-Latency Expressive Neural Voice Engine.

Supports:
1. Fast In-Memory Sentence-Chunked Streaming via Microsoft Edge-TTS (zero disk I/O delay)
2. Local Piper ONNX Neural Voice via synthesize_wav (100% offline fallback)
3. Instant Browser SpeechSynthesis mode (zero network latency)
4. LaTeX-aware speech sanitizer & long-reply concise spoken lead extraction
"""

import asyncio
import io
import re
import subprocess
import threading
import wave
from typing import Optional, Callable, List
import edge_tts
from config import DATA_DIR, MODELS_DIR

PIPER_MODEL_PATH = MODELS_DIR / "piper" / "en_US-lessac-medium.onnx"
DEFAULT_VOICE = "en-US-BrianMultilingualNeural"


def sanitize_for_speech(text: str) -> str:
    """Cleans text and LaTeX math so TTS sounds fluid, human, and teacher-like."""
    text = re.sub(r"\[\[TEACHER_VOICE:\s*[\s\S]*?\]\]", " ", text)
    text = re.sub(r"\[\[/?SOL\]\]", " ", text)
    text = re.sub(r"```[\s\S]*?```", "Here is the code solution.", text)
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    # Convert LaTeX and algebraic symbols to natural spoken teacher English
    text = re.sub(r"\\frac\{([^}]+)\}\{([^}]+)\}", r"\1 over \2", text)
    text = re.sub(r"\\sqrt\{([^}]+)\}", r"square root of \1", text)
    text = re.sub(r"\\times|\\cdot", " times ", text)
    text = re.sub(r"\\div", " divided by ", text)
    text = re.sub(r"\\pm", " plus or minus ", text)
    text = re.sub(r"\\pi\b", " pi ", text)
    text = re.sub(r"\\theta\b", " theta ", text)
    text = re.sub(r"\\int\b", " the integral of ", text)
    text = re.sub(r"\\approx", " is approximately ", text)
    text = re.sub(r"\\neq", " is not equal to ", text)
    text = re.sub(r"\\leq", " is less than or equal to ", text)
    text = re.sub(r"\\geq", " is greater than or equal to ", text)
    text = re.sub(r"\^2\b", " squared ", text)
    text = re.sub(r"\^3\b", " cubed ", text)
    text = re.sub(r"\^\{([^}]+)\}", r" to the power of \1", text)
    text = re.sub(r"\\[a-zA-Z]+", " ", text)
    text = re.sub(r"\+", " plus ", text)
    text = re.sub(r"=", " equals ", text)
    text = re.sub(r"(?<=\s)-(?=\s)", " minus ", text)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"[^\w\s.,!?'\"%-]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_spoken_lead(clean_text: str, max_chars: int = 360) -> str:
    """Keeps long explanations natural and punchy while letting teacher walkthroughs finish cleanly."""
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


def split_sentences(text: str) -> List[str]:
    """Splits clean text into natural spoken chunks so Sentence 1 plays immediately."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    if not parts:
        return [text] if text.strip() else []
    merged: List[str] = []
    for p in parts:
        if merged and len(merged[-1]) < 10:
            merged[-1] = f"{merged[-1]} {p}"
        else:
            merged.append(p)
    return merged


class Speaker:
    def __init__(self, voice: str = DEFAULT_VOICE, output_target: str = "browser"):
        self.voice = voice
        self.output_target = output_target  # "browser", "laptop", "both", "mute"
        self.lock = threading.Lock()
        self.is_speaking = False
        self._cancel_seq = 0
        self.on_speak_callback: Optional[Callable[[str, bytes, str], None]] = None
        self._piper_voice = None

    def set_voice(self, voice_name: str):
        self.voice = voice_name

    def set_output_target(self, target: str):
        self.output_target = target
        print(f"[Speaker] Audio output routed to: {target}")

    def set_on_speak_listener(self, callback: Callable[[str, bytes, str], None]):
        """Callback receives (spoken_text, audio_bytes, mime_type)."""
        self.on_speak_callback = callback

    def interrupt(self):
        """Cancels remaining queued chunks when user interrupts."""
        self._cancel_seq += 1
        self.is_speaking = False

    def _get_piper_voice(self):
        if self._piper_voice is None and PIPER_MODEL_PATH.exists():
            try:
                from piper.voice import PiperVoice
                self._piper_voice = PiperVoice.load(str(PIPER_MODEL_PATH))
            except Exception as e:
                print(f"[Speaker] Could not load Piper voice: {e}")
        return self._piper_voice

    def _synthesize_edge_memory(self, text: str) -> Optional[bytes]:
        """Streams Edge-TTS directly into RAM (zero disk latency) with smooth natural cadence."""
        async def _stream():
            tts = edge_tts.Communicate(text, self.voice, rate="+10%")
            buf = bytearray()
            async for msg in tts.stream():
                if msg["type"] == "audio":
                    buf.extend(msg["data"])
            return bytes(buf)

        return asyncio.run(_stream())

    def _synthesize_piper_memory(self, text: str) -> Optional[bytes]:
        p_voice = self._get_piper_voice()
        if not p_voice:
            return None
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav_file:
            p_voice.synthesize_wav(text, wav_file)
        return buf.getvalue()

    def _synthesize_chunk(self, chunk_text: str):
        """Returns (audio_bytes, mime_type) using configured voice + offline Piper fallback."""
        if self.voice.startswith("local-piper") or not self.voice:
            wav_bytes = self._synthesize_piper_memory(chunk_text)
            if wav_bytes:
                return wav_bytes, "audio/wav"

        try:
            mp3_bytes = self._synthesize_edge_memory(chunk_text)
            if mp3_bytes:
                return mp3_bytes, "audio/mp3"
        except Exception as edge_err:
            print(f"[Speaker] Edge-TTS fallback ({edge_err}), using local Piper...")

        wav_bytes = self._synthesize_piper_memory(chunk_text)
        if wav_bytes:
            return wav_bytes, "audio/wav"
        return None, ""

    def speak(self, text: str, block: bool = False):
        if self.output_target == "mute":
            return
        clean_text = extract_spoken_lead(sanitize_for_speech(text), max_chars=360)
        if not clean_text:
            return

        if self.voice == "browser-instant":
            # Browser speechSynthesis handles playback with ~0ms latency via JSON text signal
            if self.output_target in ("browser", "both") and self.on_speak_callback:
                try:
                    self.on_speak_callback(clean_text, b"", "browser-instant")
                except Exception:
                    pass
            return

        if block:
            self._speak_worker(clean_text)
        else:
            threading.Thread(target=self._speak_worker, args=(clean_text,), daemon=True).start()

    def _speak_worker(self, clean_text: str):
        my_seq = self._cancel_seq
        with self.lock:
            self.is_speaking = True
            try:
                if self._cancel_seq != my_seq:
                    return
                # Single continuous synthesis pass so punctuation pauses stay completely natural (no inter-sentence lag)
                audio_bytes, mime = self._synthesize_chunk(clean_text)
                if not audio_bytes or self._cancel_seq != my_seq:
                    return

                if self.output_target in ("browser", "both") and self.on_speak_callback:
                    try:
                        self.on_speak_callback(clean_text, audio_bytes, mime)
                    except Exception:
                        pass

                if self.output_target in ("laptop", "both"):
                    try:
                        subprocess.run(
                            ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-i", "pipe:0"],
                            input=audio_bytes,
                            check=False
                        )
                    except Exception:
                        pass
            except Exception as e:
                print(f"[Speaker] Playback error: {e}")
            finally:
                self.is_speaking = False
