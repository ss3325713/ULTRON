"""ULTRON Voice Synthesis and Playback Engine.

Uses Edge-TTS for ultra-realistic neural speech with zero local GPU/RAM footprint.
Supports direct laptop speaker output (ffplay) AND browser audio streaming.
"""

import asyncio
import edge_tts
import subprocess
import threading
import os
import time
from typing import Optional, Callable
from config import DATA_DIR, ULTRON_VOICE

VOICE_CACHE_DIR = DATA_DIR / "voice_cache"
VOICE_CACHE_DIR.mkdir(parents=True, exist_ok=True)


class Speaker:
    def __init__(self, voice: str = ULTRON_VOICE):
        self.voice = voice
        self.lock = threading.Lock()
        self.is_speaking = False
        self.on_speak_callback: Optional[Callable[[str, bytes], None]] = None

    def set_on_speak_listener(self, callback: Callable[[str, bytes], None]):
        """Sets a callback triggered whenever ULTRON speaks (for Web/Mobile streaming)."""
        self.on_speak_callback = callback

    def speak(self, text: str, block: bool = False, rate: str = "+0%", pitch: str = "+0Hz"):
        """Speaks text. If block is False, speaks in a background worker thread."""
        if not text.strip():
            return

        if block:
            self._speak_worker(text, rate, pitch)
        else:
            threading.Thread(target=self._speak_worker, args=(text, rate, pitch), daemon=True).start()

    def _speak_worker(self, text: str, rate: str, pitch: str):
        with self.lock:
            self.is_speaking = True
            audio_file = str(VOICE_CACHE_DIR / f"speech_{int(time.time()*1000)}.mp3")

            async def _synthesize():
                tts = edge_tts.Communicate(text, self.voice, rate=rate, pitch=pitch)
                await tts.save(audio_file)

            try:
                asyncio.run(_synthesize())

                # Read bytes for web/mobile broadcast
                if os.path.exists(audio_file):
                    with open(audio_file, "rb") as f:
                        audio_bytes = f.read()

                    if self.on_speak_callback:
                        try:
                            self.on_speak_callback(text, audio_bytes)
                        except Exception:
                            pass

                    # Play locally on laptop speaker
                    subprocess.run(
                        ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", audio_file],
                        check=False
                    )

                    # Clean up old file
                    try:
                        os.remove(audio_file)
                    except Exception:
                        pass
            except Exception as e:
                print(f"[Speaker] Speech error: {e}")
            finally:
                self.is_speaking = False
