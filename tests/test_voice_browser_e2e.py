"""Headless Chrome CDP end-to-end QA suite for Ultron Voice Engine (Scenarios E-J, L).

Tests the real static/index.html frontend served over HTTPS by FastAPI/uvicorn using an
isolated temporary SQLite DB, verifying:
  - Scenario E: 10 rapid consecutive voice turns without state corruption or chunk leaks
  - Scenario F: 20 continuous listening cycles without manual reactivation
  - Scenario G: Repeated silence (3x no-speech) cleanly transitions LISTENING -> IDLE
  - Scenario H: Low-confidence ambient noise & self-echo transcripts are filtered
  - Scenario I: Barge-in ("stop") cancels queued/playing audio and returns to LISTENING
  - Scenario J: WebSocket disconnect + reconnect recovery without breaking state machine
  - Scenario L: Mic permission error (not-allowed) shows notice and recovers when granted
  - Diagnostics UI: #voice-diag-details inside Settings popover renders live telemetry
"""

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from unittest.mock import patch

import websockets

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


def find_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


CHROME_INIT_SCRIPT = r"""
(() => {
    // Deterministic SpeechRecognition driver that exercises index.html's real voice state machine
    window.__mockRecInstances = [];
    window.__audioPlayEvents = [];
    window.__audioStopEvents = 0;

    // Spy HTMLAudioElement playback (without breaking real Audio API or WAV decoding)
    const OrigAudio = window.Audio;
    window.Audio = function(src) {
        const a = new OrigAudio(src);
        const origPlay = a.play.bind(a);
        a.play = function() {
            window.__audioPlayEvents.push({ srcLen: (src || '').length, ts: Date.now() });
            return origPlay().catch(() => {
                // In headless Chrome, dispatch ended shortly so queue progression is also testable if decode blocked
                setTimeout(() => { if (a.onended) a.onended(); }, 180);
            });
        };
        const origPause = a.pause.bind(a);
        a.pause = function() {
            window.__audioStopEvents += 1;
            return origPause();
        };
        return a;
    };

    class MockSpeechRecognition {
        constructor() {
            this.continuous = false;
            this.interimResults = false;
            this.maxAlternatives = 1;
            this.lang = 'en-US';
            this._started = false;
            this.id = window.__mockRecInstances.length + 1;
            window.__mockRecInstances.push(this);
        }
        start() {
            if (window.__mockForceStartError) {
                throw new DOMException('Simulated start error', 'InvalidStateError');
            }
            this._started = true;
            setTimeout(() => {
                if (this.onstart) this.onstart();
                if (this.onaudiostart) this.onaudiostart();
                if (window.__mockAutoFireError) {
                    const err = window.__mockAutoFireError;
                    window.__mockAutoFireError = null;
                    if (this.onerror) this.onerror({ error: err });
                    this._started = false;
                    if (this.onend) this.onend();
                }
            }, 25);
        }
        stop() {
            if (!this._started) return;
            this._started = false;
            setTimeout(() => { if (this.onend) this.onend(); }, 15);
        }
        abort() {
            this._started = false;
        }
        __emitTranscript(text, confidence = 0.94, isFinal = true) {
            if (!this.onresult) return;
            const alt = [{ transcript: text, confidence }];
            const res = Object.assign([alt[0]], { isFinal, length: 1, item: (i) => alt[i] });
            // Mock Chrome SpeechRecognitionResultList structure: e.results[lastIdx][i]
            const resultItem = {
                0: { transcript: text, confidence },
                length: 1,
                isFinal,
            };
            this.onresult({ results: [resultItem] });
        }
        __emitError(errCode, triggerEnd = true) {
            if (this.onerror) this.onerror({ error: errCode });
            if (triggerEnd) {
                this._started = false;
                if (this.onend) this.onend();
            }
        }
        __emitEnd() {
            this._started = false;
            if (this.onend) this.onend();
        }
    }

    window.SpeechRecognition = MockSpeechRecognition;
    window.webkitSpeechRecognition = MockSpeechRecognition;
})();
"""


class CDPClient:
    def __init__(self, ws_url):
        self.ws_url = ws_url
        self._id = 0
        self.ws = None

    async def connect(self):
        self.ws = await websockets.connect(self.ws_url, max_size=32 * 1024 * 1024)

    async def close(self):
        if self.ws:
            await self.ws.close()

    async def call(self, method, params=None):
        self._id += 1
        req_id = self._id
        await self.ws.send(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=20)
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error for {method}: {msg['error']}")
                return msg.get("result", {})

    async def eval(self, expr):
        res = await self.call(
            "Runtime.evaluate",
            {"expression": expr, "awaitPromise": True, "returnByValue": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    async def screenshot(self, path):
        res = await self.call("Page.captureScreenshot", {"format": "png"})
        import base64

        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(base64.b64decode(res["data"]))


def start_isolated_https_server(port, db_path):
    import uvicorn
    import server
    from memory.db import MemoryDB

    server.db = MemoryDB(db_path=db_path)

    turn_counter = {"n": 0}

    def fake_chat_stream(user_message="", **kwargs):
        user_text = user_message
        turn_counter["n"] += 1
        n = turn_counter["n"]
        if "long" in user_text.lower() or n == 1:
            p1 = f"Turn {n} paragraph one starts right away so first audio plays without waiting."
            p2 = f"Turn {n} paragraph two delivers the complete second part after a calm breath pause."
            p3 = f"Turn {n} paragraph three confirms every multi-paragraph answer finishes cleanly."
            yield {"type": "token", "text": p1 + "\n\n", "first_token_ms": 14.0}
            yield {"type": "token", "text": p2 + "\n\n", "first_token_ms": 14.0}
            yield {"type": "token", "text": p3, "first_token_ms": 14.0}
            full = f"{p1}\n\n{p2}\n\n{p3}"
        else:
            full = f"Turn {n} acknowledged clearly. Moving straight to the next question."
            yield {"type": "token", "text": full, "first_token_ms": 10.0}
        yield {
            "type": "done",
            "result": {
                "reply": full,
                "spoken": full,
                "source": "e2e_stream_stub",
                "timings": {"total_ms": 30.0, "first_token_ms": 12.0},
            },
        }

    # Patch Edge-TTS with instant local Piper WAV or fast Edge synthesis? Keep Edge-TTS patched to fast tiny Piper/RIFF
    # ONLY if Edge-TTS takes long? Better: use real Piper ONNX synthesis (fast ~180ms local WAV, real playable audio!)
    orig_stream = server.brain.generate_chat_response_stream
    server.brain.generate_chat_response_stream = fake_chat_stream

    from config import SSL_CERT_PATH, SSL_KEY_PATH

    cfg = uvicorn.Config(
        server.app,
        host="127.0.0.1",
        port=port,
        ssl_keyfile=str(SSL_KEY_PATH),
        ssl_certfile=str(SSL_CERT_PATH),
        log_level="warning",
    )
    uv_server = uvicorn.Server(cfg)
    th = threading.Thread(target=uv_server.run, daemon=True)
    th.start()

    # Wait until HTTPS endpoint responds
    import ssl
    ctx = ssl._create_unverified_context()
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"https://127.0.0.1:{port}/", context=ctx, timeout=1) as r:
                if r.status == 200:
                    return uv_server, server, orig_stream
        except Exception:
            time.sleep(0.15)
    raise RuntimeError("Isolated HTTPS server failed to start")


async def run_browser_e2e(screenshots_dir):
    tmp_dir = tempfile.mkdtemp(prefix="ultron_voice_cdp_")
    chrome_profile = os.path.join(tmp_dir, "chrome-profile")
    os.makedirs(chrome_profile, exist_ok=True)
    db_path = os.path.join(tmp_dir, "e2e_memory.db")
    srv_port = find_free_port()
    cdp_port = find_free_port()

    uv_server, server_mod, orig_stream = start_isolated_https_server(srv_port, db_path)

    # Use local fast Piper fallback inside E2E so 10 consecutive TTS turns execute quickly with real RIFF audio
    # while skipping external Bing network flakiness during rapid stress loops
    orig_edge = server_mod.speaker._synthesize_edge_memory
    chrome_proc = None
    cdp = None

    try:
        def fast_piper_tts(text):
            return server_mod.speaker._synthesize_piper_memory(text)

        server_mod.speaker._synthesize_edge_memory = fast_piper_tts

        chrome_proc = subprocess.Popen(
            [
                "google-chrome",
                "--headless=new",
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={chrome_profile}",
                "--ignore-certificate-errors",
                "--autoplay-policy=no-user-gesture-required",
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                "--window-size=1280,900",
                "--no-sandbox",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        ws_url = None
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1) as r:
                    pages = json.loads(r.read().decode())
                    if pages:
                        ws_url = pages[0]["webSocketDebuggerUrl"]
                        break
            except Exception:
                time.sleep(0.15)
        if not ws_url:
            raise RuntimeError("Chrome CDP websocket did not start")

        cdp = CDPClient(ws_url)
        await cdp.connect()
        await cdp.call("Page.enable")
        await cdp.call("Runtime.enable")
        await cdp.call("Network.enable")
        await cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": CHROME_INIT_SCRIPT})

        await cdp.call("Page.navigate", {"url": f"https://127.0.0.1:{srv_port}/"})
        # Wait until UI initializes & WS connects
        for _ in range(40):
            ready = await cdp.eval("typeof enterLiveSphereMode === 'function' && window.ws && ws.readyState === 1")
            if ready:
                break
            await asyncio.sleep(0.2)
        assert await cdp.eval("ws && ws.readyState === 1"), "WebSocket did not connect"

        # -------------------------------------------------------
        # Test L: Permission error (not-allowed) -> clear notice -> restored permission
        # -------------------------------------------------------
        await cdp.eval("window.__mockAutoFireError = 'not-allowed'; toggleLiveSphereFromOrb();")
        await asyncio.sleep(0.4)
        notice_txt = await cdp.eval("document.getElementById('voice-error-text').textContent")
        state_after_deny = await cdp.eval("voiceState")
        assert "permission denied" in notice_txt.lower(), f"Expected mic permission notice, got: {notice_txt}"
        assert state_after_deny == "ERROR", f"Expected ERROR after permission error, got: {state_after_deny}"

        # Restore permission & re-enter Live Sphere Mode cleanly
        await cdp.eval("enterLiveSphereMode();")
        await asyncio.sleep(0.3)
        assert await cdp.eval("isLiveVoiceActive === true && voiceState === 'LISTENING'"), "Failed recovery from mic deny"

        # -------------------------------------------------------
        # Test H: Background noise fragment + self-echo rejection
        # -------------------------------------------------------
        before_turn_msgs = await cdp.eval("document.querySelectorAll('#messages-container > div').length")
        await cdp.eval("""
            (() => {
                const rec = window.__mockRecInstances[window.__mockRecInstances.length - 1];
                recordUltronUtterance('Newton second law states net force equals mass times acceleration.');
                ultronSpeechEndedAt = Date.now() - 1200;
                rec.__emitTranscript('uh', 0.22, true);
                rec.__emitTranscript('net force equals mass times', 0.85, true);
            })();
        """)
        await asyncio.sleep(0.2)
        after_noise_msgs = await cdp.eval("document.querySelectorAll('#messages-container > div').length")
        assert after_noise_msgs == before_turn_msgs, "Noise or self-echo leaked into chat!"

        # -------------------------------------------------------
        # Test F: 20 continuous listening cycles without stalling
        # -------------------------------------------------------
        for cyc in range(20):
            await cdp.eval("""
                (() => {
                    const rec = window.__mockRecInstances[window.__mockRecInstances.length - 1];
                    rec.__emitEnd();
                })();
            """)
            await asyncio.sleep(0.22)
        cycles_state = await cdp.eval("({ state: voiceState, cycles: voiceDiag.listeningCycles, active: isLiveVoiceActive })")
        assert cycles_state["active"] is True and cycles_state["state"] == "LISTENING", f"Stuck during 20 cycles: {cycles_state}"
        assert cycles_state["cycles"] >= 20, f"Expected >=20 cycles, got {cycles_state}"

        # -------------------------------------------------------
        # Test E: 10 rapid consecutive conversations with audio completion
        # -------------------------------------------------------
        for turn in range(1, 11):
            await cdp.eval(f"""
                (() => {{
                    ultronSpeechEndedAt = Date.now() - 3000;
                    dirtyEchoUtterance = false;
                    const rec = window.__mockRecInstances[window.__mockRecInstances.length - 1];
                    rec.__emitTranscript({json.dumps(f'Question number {turn} please answer concisely.')}, 0.95, true);
                }})();
            """)
            # Wait for stream & audio queue to finish and transition back to LISTENING
            ok = False
            last_st = None
            for _ in range(120):
                st = await cdp.eval("({ vs: voiceState, speaking: isUltronSpeaking, qLen: audioQueue.length, chats: document.querySelectorAll('#messages-container > div').length, diag: voiceDiag, bubble: document.getElementById('sphere-bubble').textContent })")
                last_st = st
                if st["vs"] == "LISTENING" and not st["speaking"] and st["qLen"] == 0:
                    if st["chats"] >= before_turn_msgs + turn * 2:
                        ok = True
                        break
                await asyncio.sleep(0.2)
            assert ok, f"Turn {turn}/10 did not complete: before={before_turn_msgs}, last_st={last_st}"

        if screenshots_dir:
            await cdp.screenshot(os.path.join(screenshots_dir, "voice-e2e-10turns.png"))

        # -------------------------------------------------------
        # Test I: Barge-in ("stop") mid-playback cancels remaining chunks
        # -------------------------------------------------------
        await asyncio.sleep(0.25)
        await cdp.eval("""
            (() => {
                ultronSpeechEndedAt = Date.now() - 4000;
                dirtyEchoUtterance = false;
                const rec = window.__mockRecInstances[window.__mockRecInstances.length - 1];
                rec.__emitTranscript('Give me a long explanation of wave optics', 0.96, true);
            })();
        """)
        barge_triggered = False
        last_barge_st = None
        for _ in range(100):
            st = await cdp.eval("({ speaking: isUltronSpeaking, vs: voiceState, qLen: audioQueue.length, bubble: document.getElementById('sphere-bubble').textContent, err: document.getElementById('voice-error-text').textContent })")
            last_barge_st = st
            if st["speaking"] or st["vs"] == "RESPONDING":
                await cdp.eval("""
                    (() => {
                        const rec = window.__mockRecInstances[window.__mockRecInstances.length - 1];
                        rec.__emitTranscript('stop', 0.93, true);
                    })();
                """)
                barge_triggered = True
                break
            await asyncio.sleep(0.08)
        assert barge_triggered, f"Failed to catch speaking state for barge-in: {last_barge_st}"
        await asyncio.sleep(0.35)
        post_barge = await cdp.eval("({ vs: voiceState, speaking: isUltronSpeaking, qLen: audioQueue.length })")
        assert post_barge["vs"] == "LISTENING" and not post_barge["speaking"] and post_barge["qLen"] == 0, f"Barge-in failed: {post_barge}"

        # -------------------------------------------------------
        # Test G: 3 consecutive no-speech silence cycles -> clean IDLE pause
        # -------------------------------------------------------
        for _ in range(3):
            await cdp.eval("""
                (() => {
                    const rec = window.__mockRecInstances[window.__mockRecInstances.length - 1];
                    rec.__emitError('no-speech', true);
                })();
            """)
            await asyncio.sleep(0.24)
        silence_state = await cdp.eval("({ vs: voiceState, active: isLiveVoiceActive, status: document.getElementById('sphere-bubble').textContent })")
        assert silence_state["vs"] == "IDLE" and silence_state["active"] is False, f"Silence watchdog failed: {silence_state}"

        # -------------------------------------------------------
        # Test J: Network offline / WS close -> reconnect recovery
        # -------------------------------------------------------
        await cdp.eval("ws.close();")
        await asyncio.sleep(0.3)
        # Trigger offline/online UI path cleanly & wait for WS reconnect timer (<= 4s)
        reconnected = False
        for _ in range(30):
            if await cdp.eval("ws && ws.readyState === 1"):
                reconnected = True
                break
            await asyncio.sleep(0.25)
        assert reconnected, "WebSocket did not recover after close"

        # -------------------------------------------------------
        # Verify Settings -> Voice Diagnostics collapsible UI
        # -------------------------------------------------------
        await cdp.eval("""
            (() => {
                toggleSettingsPopover();
                const d = document.getElementById('voice-diag-details');
                if (d) d.open = true;
                refreshServerVoiceDiag();
            })();
        """)
        await asyncio.sleep(0.35)
        diag_ui = await cdp.eval("({ text: document.getElementById('voice-diag-details').textContent, cycles: document.getElementById('diag-listen-cycles').textContent, srv: document.getElementById('diag-server-line').textContent })")
        assert int(diag_ui["cycles"]) >= 20 and "utt " in diag_ui["srv"].lower(), f"Diagnostics panel unexpected: {diag_ui}"
        if screenshots_dir:
            await cdp.screenshot(os.path.join(screenshots_dir, "voice-e2e-diagnostics.png"))

        final_diag = await cdp.eval("voiceDiag")
        print(
            f"[Browser E2E PASS] cycles={final_diag['listeningCycles']} "
            f"turns=10 bargeIn=PASS silencePause=PASS wsReconnect=PASS micDenyRecover=PASS"
        )
    finally:
        if cdp:
            await cdp.close()
        if chrome_proc:
            chrome_proc.terminate()
            try:
                chrome_proc.wait(timeout=3)
            except Exception:
                chrome_proc.kill()
        server_mod.speaker._synthesize_edge_memory = orig_edge
        server_mod.brain.generate_chat_response_stream = orig_stream
        uv_server.should_exit = True
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("--screenshots-dir", default="")
    args = p.parse_args()
    asyncio.run(run_browser_e2e(args.screenshots_dir or None))
