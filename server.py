"""ULTRON Cross-Device Server & Real-Time Hub.

Runs FastAPI with WebSockets to power:
- Local laptop monitoring
- Remote mobile/tablet access across home Wi-Fi
- Live MJPEG video stream with HUD
- Proactive spoken intervention broadcasts
"""

import asyncio
import base64
import json
import uvicorn
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Dict, Any, List, Optional

from config import HOST, PORT, STATIC_DIR
from memory.db import MemoryDB
from vision.detector import VisionDetector
from system.activity_watcher import ActivityWatcher
from voice.speaker import Speaker
from core.brain import UltronBrain
from core.guardian import UltronGuardian
from core.context_engine import ContextEngine
from core.decision_engine import DecisionEngine
from core.proactive_agent import ProactiveAgent
from core.self_healing import SelfHealingEngine

# System Components
db = MemoryDB()
vision = VisionDetector()
activity = ActivityWatcher()
speaker = Speaker()
brain = UltronBrain(db)
brain.scheduler.set_dependencies(brain.executor, speaker)
brain.mode_manager.set_dependencies(speaker=speaker)
brain.set_vision_detector(vision)

context_engine = ContextEngine(
    vision=vision,
    activity=activity,
    scheduler=brain.scheduler,
    db=db,
    learner=brain.learner,
    mode_manager=brain.mode_manager
)
decision_engine = DecisionEngine(learner=brain.learner)
guardian = ProactiveAgent(
    context_engine=context_engine,
    decision_engine=decision_engine,
    brain=brain,
    speaker=speaker
)
healer = SelfHealingEngine(db)

# Connected WebSockets & Main Loop Reference
active_websockets: List[WebSocket] = []
main_loop: Optional[asyncio.AbstractEventLoop] = None


async def broadcast_ws(payload: Dict[str, Any]):
    dead = []
    for ws in list(active_websockets):
        try:
            await ws.send_text(json.dumps(payload))
        except Exception:
            dead.append(ws)
    for ws in dead:
        if ws in active_websockets:
            active_websockets.remove(ws)


def threadsafe_broadcast(payload: Dict[str, Any]):
    """Thread-safe dispatch to all connected WebSockets."""
    if main_loop and main_loop.is_running():
        asyncio.run_coroutine_threadsafe(broadcast_ws(payload), main_loop)


def on_guardian_intervention(reason: str, text: str):
    """Callback when proactive guardian intervenes."""
    threadsafe_broadcast({
        "type": "intervention",
        "reason": reason,
        "text": text
    })


def on_speaker_audio(text: str, audio_bytes: bytes, mime_type: str = "audio/mp3"):
    """Callback when ULTRON speaks aloud (streams sentence chunks for zero-lag playback)."""
    b64_audio = base64.b64encode(audio_bytes).decode("utf-8") if audio_bytes else ""
    threadsafe_broadcast({
        "type": "audio_playback",
        "text": text,
        "mime_type": mime_type,
        "audio_base64": b64_audio
    })


def on_mode_broadcast(payload: Dict[str, Any]):
    """Callback when ULTRON mode or timer ticks."""
    threadsafe_broadcast(payload)


def on_timer_complete(kind: str, text: str):
    """Callback when Study Timer or Outside Timer finishes."""
    threadsafe_broadcast({
        "type": "intervention",
        "reason": f"{kind}_timer_complete",
        "text": text
    })


guardian.set_intervention_listener(on_guardian_intervention)
speaker.set_on_speak_listener(on_speaker_audio)
brain.mode_manager.set_callbacks(
    on_state_broadcast=on_mode_broadcast,
    on_timer_complete=on_timer_complete
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global main_loop
    main_loop = asyncio.get_running_loop()

    print("[ULTRON] Booting autonomous subsystems (Live Camera OFF by default)...")
    # Do NOT start continuous webcam recording automatically; starts only on explicit Live Camera click.
    activity.start()
    brain.mode_manager.start()
    guardian.start()
    asyncio.create_task(state_broadcast_loop())
    yield
    print("[ULTRON] Shutting down subsystems...")
    guardian.stop()
    brain.mode_manager.stop()
    vision.stop()
    activity.stop()


app = FastAPI(title="ULTRON Companion Core", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


async def state_broadcast_loop():
    """Continuously broadcasts live sensory state over WebSockets every 1.5s."""
    while True:
        await asyncio.sleep(1.5)
        if active_websockets:
            payload = {
                "type": "state_update",
                "vision": vision.get_state(),
                "activity": activity.get_state(),
                "context": context_engine.get_context_snapshot(),
            }
            await broadcast_ws(payload)


@app.get("/", response_class=HTMLResponse)
async def get_index():
    with open(STATIC_DIR / "index.html", "r", encoding="utf-8") as f:
        return f.read()


@app.get("/video_feed")
async def video_feed():
    """On-demand MJPEG streaming route for live webcam preview."""
    if not vision.running:
        vision.start()

    async def frame_generator():
        try:
            while vision.running:
                jpeg_bytes = vision.get_jpeg()
                if jpeg_bytes:
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: " + str(len(jpeg_bytes)).encode() + b"\r\n\r\n" +
                        jpeg_bytes + b"\r\n"
                    )
                await asyncio.sleep(0.15)
        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        frame_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"}
    )


class CameraToggleRequest(BaseModel):
    active: bool


@app.post("/api/camera/toggle")
async def camera_toggle_endpoint(req: CameraToggleRequest):
    if req.active:
        vision.start()
    else:
        vision.stop()
    st = vision.get_state()
    threadsafe_broadcast({"type": "state_update", "vision": st, "activity": activity.get_state()})
    return {"status": "ok", "camera_active": st.get("camera_active", False), "vision": st}


class ImageAnalysisRequest(BaseModel):
    image_base64: str
    mime_type: str = "image/jpeg"
    prompt: str = ""


@app.post("/api/analyze_image")
async def analyze_image_endpoint(req: ImageAnalysisRequest):
    b64_data = req.image_base64.strip()
    mime = req.mime_type or "image/jpeg"
    if b64_data.startswith("data:") and "," in b64_data:
        header, b64_data = b64_data.split(",", 1)
        if ";" in header and ":" in header:
            mime = header.split(":", 1)[1].split(";", 1)[0]

    try:
        img_bytes = base64.b64decode(b64_data)
    except Exception:
        return JSONResponse({"error": "Invalid image encoding."}, status_code=400)

    context_engine.record_user_message(req.prompt or "[Image Upload]")
    result = brain.analyze_image(img_bytes, mime_type=mime, user_prompt=req.prompt)
    result["mode_state"] = brain.mode_manager.get_state()

    if result.get("action"):
        threadsafe_broadcast({"type": "action_execution", "action": result["action"]})

    # Speak teacher narration if present, else fall back to sanitized reply
    spoken = result.get("spoken") or result["reply"]
    if not result.get("spoken") and len(spoken) > 360:
        spoken = spoken[:350].rsplit(".", 1)[0] + ". Full step-by-step analysis is displayed on screen."
    context_engine.record_ultron_speech(spoken)
    speaker.speak(spoken, block=False)
    return result


class CameraSnapshotRequest(BaseModel):
    prompt: str = ""


@app.post("/api/camera/analyze_snapshot")
async def analyze_camera_snapshot_endpoint(req: CameraSnapshotRequest):
    if not vision.running:
        return JSONResponse({"error": "Live camera is off. Turn on Live Camera first."}, status_code=400)

    raw_jpg = vision.get_raw_jpeg() or vision.get_jpeg()
    if not raw_jpg:
        return JSONResponse({"error": "Camera frame not ready yet. Please retry in a moment."}, status_code=503)

    context_engine.record_user_message(req.prompt or "[Live Camera Snapshot]")
    result = brain.analyze_image(raw_jpg, mime_type="image/jpeg", user_prompt=req.prompt or "Analyze what I am showing on camera right now for my study.")
    result["mode_state"] = brain.mode_manager.get_state()

    if result.get("action"):
        threadsafe_broadcast({"type": "action_execution", "action": result["action"]})

    spoken = result.get("spoken") or result["reply"]
    if not result.get("spoken") and len(spoken) > 360:
        spoken = spoken[:350].rsplit(".", 1)[0] + ". Full analysis is shown on your screen."
    context_engine.record_ultron_speech(spoken)
    speaker.speak(spoken, block=False)
    return result


class ChatRequest(BaseModel):
    message: str


@app.post("/api/voice/interrupt")
async def interrupt_voice_endpoint():
    speaker.interrupt()
    return {"status": "interrupted"}


@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest):
    speaker.interrupt()
    context_engine.record_user_message(req.message)
    v_state = vision.get_state()
    a_state = activity.get_state()

    result = brain.generate_chat_response(
        user_message=req.message,
        vision_state=v_state,
        activity_state=a_state
    )

    # Broadcast visual action event if an action was executed
    if result.get("action"):
        threadsafe_broadcast({
            "type": "action_execution",
            "action": result["action"]
        })

    result["mode_state"] = brain.mode_manager.get_state()

    # Speak teacher narration when present (so solutions read warmly like a tutor), else full reply
    spoken_text = result.get("spoken") or result["reply"]
    context_engine.record_ultron_speech(spoken_text)
    speaker.speak(spoken_text, block=False)

    return result


class TimerControlRequest(BaseModel):
    action: str  # "pause", "resume", "stop", "reset"
    target: str = "auto"  # "study", "outside", "auto"


@app.post("/api/timer/control")
async def timer_control_endpoint(req: TimerControlRequest):
    return brain.mode_manager.control_timer(req.action, target=req.target)


class SessionRequest(BaseModel):
    active: bool
    subject: str = "Core Focus"


@app.post("/api/session")
async def session_endpoint(req: SessionRequest):
    if req.active:
        guardian.start_study_session(req.subject)
    else:
        guardian.stop_study_session()
    return {"status": "ok", "active": req.active, "subject": req.subject, "mode_state": brain.mode_manager.get_state()}


class VoiceAlertsRequest(BaseModel):
    enabled: bool


@app.post("/api/settings/alerts")
async def alerts_endpoint(req: VoiceAlertsRequest):
    guardian.set_voice_alerts(req.enabled)
    return {"status": "ok", "voice_alerts_enabled": req.enabled}


class VoiceSelectRequest(BaseModel):
    voice: str


@app.post("/api/settings/voice")
async def voice_endpoint(req: VoiceSelectRequest):
    speaker.set_voice(req.voice)
    return {"status": "ok", "current_voice": req.voice}


class AudioTargetRequest(BaseModel):
    target: str  # "browser", "laptop", "both", "mute"


@app.post("/api/settings/audio_target")
async def audio_target_endpoint(req: AudioTargetRequest):
    speaker.set_output_target(req.target)
    return {"status": "ok", "audio_target": req.target}


@app.get("/api/status")
async def status_endpoint():
    return {
        "vision": vision.get_state(),
        "activity": activity.get_state(),
        "mode_state": brain.mode_manager.get_state(),
        "study_summary": brain.study_engine.get_study_summary(),
        "learned_insights": brain.learner.get_learned_study_insights(),
        "habits": db.get_all_habits(),
        "voice_alerts_enabled": guardian.voice_alerts_enabled,
        "current_voice": speaker.voice,
        "audio_target": speaker.output_target,
    }


@app.get("/api/tools")
async def tools_endpoint():
    return db.list_tools()


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    active_websockets.append(ws)
    try:
        # Send immediate initial mode & sensory snapshot
        await ws.send_text(json.dumps({
            "type": "mode_update",
            "mode_state": brain.mode_manager.get_state()
        }))
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        if ws in active_websockets:
            active_websockets.remove(ws)


if __name__ == "__main__":
    from config import SSL_ENABLED, SSL_CERT_PATH, SSL_KEY_PATH
    ssl_kwargs = {}
    if SSL_ENABLED and SSL_CERT_PATH.exists() and SSL_KEY_PATH.exists():
        ssl_kwargs = {
            "ssl_keyfile": str(SSL_KEY_PATH),
            "ssl_certfile": str(SSL_CERT_PATH)
        }
    uvicorn.run("server:app", host=HOST, port=PORT, reload=False, log_level="info", **ssl_kwargs)
