"""ULTRON Expressive Neural Voice Engine.

Supports:
1. Microsoft Natural Neural Voices (e.g. en-US-BrianMultilingualNeural, en-US-ChristopherNeural)
2. Local Piper ONNX Neural Voice (100% offline, zero internet required)
3. Text sanitizer to strip markdown, code, and symbols for human-flowing cadence
"""

import asyncio
import edge_tts
import os
import re
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Optional, Callable
from config import DATA_DIR, MODELS_DIR

VOICE_CACHE_DIR = DATA_DIR / "voice_cache"
VOICE_CACHE_DIR.mkdir(parents=True, exist_ok=True)

PIPER_MODEL_PATH = MODELS_DIR / "piper" / "en_US-lessac-medium.onnx"

DEFAULT_VOICE = "en-US-BrianMultilingualNeural"


def sanitize_for_speech(text: str) -> str:
    """Cleans text and LaTeX math so TTS sounds fluid, human, and conversational."""
    # Remove code blocks
    text = re.sub(r"```[\s\S]*?```", "Here is the code structure.", text)
    # Remove markdown links keeping label
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    # Convert common LaTeX math to natural spoken English before stripping symbols
    text = re.sub(r"\\frac\{([^}]+)\}\{([^}]+)\}", r"\1 over \2", text)
    text = re.sub(r"\\sqrt\{([^}]+)\}", r"square root of \1", text)
    text = re.sub(r"\\times|\\cdot", " times ", text)
    text = re.sub(r"\\div", " divided by ", text)
    text = re.sub(r"\\pm", " plus or minus ", text)
    text = re.sub(r"\^2\b", " squared ", text)
    text = re.sub(r"\^3\b", " cubed ", text)
    text = re.sub(r"\^\{([^}]+)\}", r" to the power of \1", text)
    text = re.sub(r"\\[a-zA-Z]+", " ", text)
    # Remove markdown headers and bullets
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.MULTILINE)
    # Remove markdown bold/italic
    text = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", text)
    # Remove inline code backticks
    text = re.sub(r"`([^`]+)`", r"\1", text)
    # Remove emojis and special symbols (keep basic math operators for speech)
    text = re.sub(r"[^\w\s.,!?'\"+=%-]", " ", text)
    # Normalize whitespace
    text = re.sub(r"\s+", " ", text).strip()
    return text


class Speaker:
    def __init__(self, voice: str = DEFAULT_VOICE, output_target: str = "browser"):
        self.voice = voice
        self.output_target = output_target  # "browser" (default), "laptop", "both", "mute"
        self.lock = threading.Lock()
        self.is_speaking = False
        self.on_speak_callback: Optional[Callable[[str, bytes], None]] = None
        self._piper_voice = None

    def set_voice(self, voice_name: str):
        self.voice = voice_name

    def set_output_target(self, target: str):
        """Sets destination: 'browser' (web audio), 'laptop' (ffplay), 'both', or 'mute'."""
        self.output_target = target
        print(f"[Speaker] Audio output routed to: {target}")

    def set_on_speak_listener(self, callback: Callable[[str, bytes], None]):
        self.on_speak_callback = callback

    def _get_piper_voice(self):
        if self._piper_voice is None and PIPER_MODEL_PATH.exists():
            try:
                from piper.voice import PiperVoice
                self._piper_voice = PiperVoice.load(str(PIPER_MODEL_PATH))
            except Exception as e:
                print(f"[Speaker] Could not load Piper voice: {e}")
        return self._piper_voice

    def speak(self, text: str, block: bool = False):
        clean_text = sanitize_for_speech(text)
        if not clean_text:
            return

        if block:
            self._speak_worker(clean_text)
        else:
            threading.Thread(target=self._speak_worker, args=(clean_text,), daemon=True).start()

    def _speak_worker(self, clean_text: str):
        with self.lock:
            self.is_speaking = True
            audio_file = None
            audio_bytes = None

            try:
                # 1. Check if user selected local Piper voice
                if self.voice.startswith("local-piper") or not self.voice:
                    p_voice = self._get_piper_voice()
                    if p_voice:
                        audio_file = str(VOICE_CACHE_DIR / f"piper_{int(time.time()*1000)}.wav")
                        with wave.open(audio_file, "wb") as wav_file:
                            wav_file.setnchannels(1)
                            wav_file.setsampwidth(2)
                            wav_file.setframerate(p_voice.config.sample_rate)
                            p_voice.synthesize(clean_text, wav_file)
                        with open(audio_file, "rb") as f:
                            audio_bytes = f.read()

                # 2. Default: Microsoft Natural Neural Voice via Edge-TTS
                if audio_bytes is None:
                    audio_file = str(VOICE_CACHE_DIR / f"edge_{int(time.time()*1000)}.mp3")

                    async def _edge():
                        tts = edge_tts.Communicate(clean_text, self.voice)
                        await tts.save(audio_file)

                    try:
                        asyncio.run(_edge())
                        if os.path.exists(audio_file):
                            with open(audio_file, "rb") as f:
                                audio_bytes = f.read()
                    except Exception as edge_err:
                        # Fallback to local Piper if Edge-TTS has connection issue
                        print(f"[Speaker] Edge-TTS warning ({edge_err}), falling back to local Piper...")
                        p_voice = self._get_piper_voice()
                        if p_voice:
                            audio_file = str(VOICE_CACHE_DIR / f"piper_{int(time.time()*1000)}.wav")
                            with wave.open(audio_file, "wb") as wav_file:
                                wav_file.setnchannels(1)
                                wav_file.setsampwidth(2)
                                wav_file.setframerate(p_voice.config.sample_rate)
                                p_voice.synthesize(clean_text, wav_file)
                            with open(audio_file, "rb") as f:
                                audio_bytes = f.read()

                # 1. Dispatch to web/phone clients if output_target is 'browser' or 'both'
                if self.output_target in ("browser", "both") and audio_bytes and self.on_speak_callback:
                    try:
                        self.on_speak_callback(clean_text, audio_bytes)
                    except Exception:
                        pass

                # 2. Play on laptop speakers only if target is 'laptop' or 'both' (prevents echo / double voice)
                if self.output_target in ("laptop", "both") and audio_file and os.path.exists(audio_file):
                    subprocess.run(
                        ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", audio_file],
                        check=False
                    )

            except Exception as e:
                print(f"[Speaker] Playback error: {e}")
            finally:
                if audio_file and os.path.exists(audio_file):
                    try:
                        os.remove(audio_file)
                    except Exception:
                        pass
                self.is_speaking = False
