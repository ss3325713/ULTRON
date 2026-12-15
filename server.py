"""ULTRON Cross-Device Server & Real-Time Hub.

Runs FastAPI with WebSockets to power:
- Local laptop monitoring
- Remote mobile/tablet access across home Wi-Fi
- Live MJPEG video stream with HUD
- Proactive spoken intervention broadcasts
"""

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import posixpath
import re
import secrets
import socket
import threading
import time
import urllib.parse
import uvicorn
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Dict, Any, List, Optional

from config import (
    ALLOWED_HOSTS,
    ALLOW_LAN_ACCESS,
    ENABLE_DESKTOP_CONTROL,
    ENABLE_OLLAMA,
    HOST,
    IS_CLOUD_DEPLOYMENT,
    PORT,
    PUBLIC_HOSTNAME,
    RENDER_EXTERNAL_HOSTNAME,
    SSL_CA_CERT_PATH,
    STATIC_DIR,
    TRUST_PROXY_HEADERS,
    ULTRON_API_TOKEN,
    ULTRON_DEPLOYMENT_MODE,
    ULTRON_SESSION_SECRET,
    ULTRON_SESSION_TTL_SEC,
    get_cloud_security_issues,
    get_local_hostnames,
    get_local_lan_ips,
)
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
from study.backgrounds import BackgroundManager
from study.gamification import GamificationService
from study.mentor import StudyMentorService
from study.router import create_study_router
from study.conversations import ConversationStore, create_conversation_router
from study.learning_memory import LearningMemoryService, create_learning_memory_router
from study.academic_router import router as academic_router
from study.assessments import AssessmentService
from study.assessments_router import create_assessments_router
from study.knowledge import KnowledgeLibraryService
from study.knowledge_router import create_knowledge_router
from study.planner_ai import IntelligentPlannerService
from study.planner_router import create_planner_automation_router
from study.unified_dashboard import UnifiedDashboardService
from study.calendar_service import GoogleCalendarService
from study.calendar_router import create_calendar_router
from study.youtube_service import YouTubeLearningService
from study.youtube_router import create_youtube_router

logger = logging.getLogger("ultron.server")

# System Components
db = MemoryDB()
vision = VisionDetector()
activity = ActivityWatcher()
speaker = Speaker()
brain = UltronBrain(db)
study_repo = brain.mode_manager.study_repo
study_bg_manager = BackgroundManager(study_repo)
study_gamification = GamificationService(study_repo)
study_mentor = StudyMentorService(
    brain=brain,
    repo=study_repo,
    mode_manager=brain.mode_manager,
    gamification=study_gamification,
    speaker=speaker,
)
conversation_store = ConversationStore(db)
learning_memory = LearningMemoryService(db)
assessment_service = AssessmentService(repo=study_repo, brain=brain)
knowledge_library = KnowledgeLibraryService(repo=study_repo)
planner_automation = IntelligentPlannerService(repo=study_repo)
calendar_service = GoogleCalendarService(
    repo=study_repo,
    notify=lambda payload: threadsafe_broadcast(payload),
)
youtube_service = YouTubeLearningService(
    repo=study_repo,
    brain=brain,
    assessments=assessment_service,
    knowledge=knowledge_library,
    notify=lambda payload: threadsafe_broadcast(payload),
)
unified_dashboard = UnifiedDashboardService(
    repo=study_repo,
    gamification=study_gamification,
    mode_manager=brain.mode_manager,
    learning_memory=learning_memory,
    knowledge_library=knowledge_library,
    planner_automation=planner_automation,
    calendar_service=calendar_service,
    youtube_service=youtube_service,
)
brain.learning_memory = learning_memory
brain.knowledge_library = knowledge_library
brain.calendar_service = calendar_service
brain.youtube_service = youtube_service
brain.unified_dashboard = unified_dashboard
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


def on_speaker_audio(text: str, audio_bytes: bytes, mime_type: str = "audio/mp3", meta: Optional[Dict[str, Any]] = None):
    """Callback when ULTRON speaks aloud (streams ordered sentence/paragraph chunks)."""
    b64_audio = base64.b64encode(audio_bytes).decode("utf-8") if audio_bytes else ""
    m = meta or {}
    threadsafe_broadcast({
        "type": "audio_playback",
        "text": text,
        "mime_type": mime_type,
        "audio_base64": b64_audio,
        "utterance_id": m.get("utterance_id", 0),
        "chunk_index": m.get("chunk_index", 0),
        "total_chunks": m.get("total_chunks"),
        "is_final": m.get("is_final", True),
        "paragraph_end": m.get("paragraph_end", True),
        "latency_ms": m.get("latency_ms", 0.0),
    })


def on_speaker_interrupt(min_utterance_id: int):
    """Notifies all connected UIs to cancel stale playback queues immediately."""
    threadsafe_broadcast({
        "type": "audio_interrupt",
        "min_utterance_id": min_utterance_id,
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
speaker.set_on_interrupt_listener(on_speaker_interrupt)
brain.mode_manager.set_callbacks(
    on_state_broadcast=on_mode_broadcast,
    on_timer_complete=on_timer_complete
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global main_loop
    main_loop = asyncio.get_running_loop()

    logger.info(
        "Starting ULTRON subsystems (mode=%s, desktop=%s, ollama=%s)",
        ULTRON_DEPLOYMENT_MODE,
        ENABLE_DESKTOP_CONTROL,
        ENABLE_OLLAMA,
    )
    if IS_CLOUD_DEPLOYMENT:
        for issue in get_cloud_security_issues():
            logger.warning("Cloud configuration issue: %s", issue)
    # Do NOT start continuous webcam recording automatically; starts only on explicit Live Camera click.
    if ENABLE_DESKTOP_CONTROL:
        activity.start()
    brain.mode_manager.start()
    guardian.start()
    state_task = asyncio.create_task(state_broadcast_loop(), name="ultron-state-broadcast")
    try:
        yield
    finally:
        logger.info("Stopping ULTRON subsystems")
        state_task.cancel()
        try:
            await state_task
        except asyncio.CancelledError:
            pass
        guardian.stop()
        brain.mode_manager.stop()
        vision.stop()
        activity.stop()
        db.close()


app = FastAPI(
    title="ULTRON Companion Core",
    lifespan=lifespan,
    docs_url=None if IS_CLOUD_DEPLOYMENT else "/docs",
    redoc_url=None if IS_CLOUD_DEPLOYMENT else "/redoc",
    openapi_url=None if IS_CLOUD_DEPLOYMENT else "/openapi.json",
)

SESSION_COOKIE_NAME = "ultron_session"
LOOPBACK_IPS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}

_auth_lock = threading.Lock()
_SESSION_EPOCH = 1
_FAILED_LOGINS: Dict[str, List[float]] = {}  # ip -> [timestamps]


def _get_allowed_hostnames() -> set:
    allowed = {"localhost", "127.0.0.1", "::1", "[::1]"}
    if ALLOW_LAN_ACCESS:
        for ip in get_local_lan_ips():
            allowed.add(ip)
        for hn in get_local_hostnames():
            allowed.add(hn.lower())
    if IS_CLOUD_DEPLOYMENT:
        for hn in (PUBLIC_HOSTNAME, RENDER_EXTERNAL_HOSTNAME, *ALLOWED_HOSTS):
            cleaned = (hn or "").strip().lower()
            if cleaned:
                allowed.add(cleaned)
    return allowed


def _is_request_https(conn) -> bool:
    """Checks direct TLS scheme or trusted reverse-proxy X-Forwarded-Proto header."""
    scheme = getattr(conn.url, "scheme", "")
    if scheme in ("https", "wss"):
        return True
    if TRUST_PROXY_HEADERS:
        xfp = (conn.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if xfp in ("https", "wss"):
            return True
    return False


def _get_rate_limit_ip(request: Request) -> str:
    if TRUST_PROXY_HEADERS:
        xff_parts = [p.strip() for p in (request.headers.get("x-forwarded-for") or "").split(",") if p.strip()]
        if xff_parts:
            return xff_parts[-1]
    return request.client.host if request.client else "unknown"


def _extract_host_only(host_hdr: str) -> str:
    cleaned = (host_hdr or "").strip().lower()
    if not cleaned:
        return ""
    if cleaned.startswith("["):
        return cleaned.split("]")[0] + "]" if "]" in cleaned else cleaned
    return cleaned.split(":")[0]


def _sanitize_next_path(raw: Optional[str], default: str = "/study") -> str:
    if not raw or not isinstance(raw, str):
        return default
    cleaned = raw.strip()
    if cleaned in ("/", "/study"):
        return cleaned
    if (cleaned.startswith("/study?") or cleaned.startswith("/study#")) and not cleaned.startswith("//") and "\\" not in cleaned and "://" not in cleaned:
        return cleaned
    return default


def _is_loopback(client_ip: Optional[str]) -> bool:
    if not client_ip:
        return False
    if client_ip in LOOPBACK_IPS:
        return True
    try:
        ip_obj = ipaddress.ip_address(client_ip.split("%")[0])
        return ip_obj.is_loopback
    except ValueError:
        return False


def _is_authorized_network_ip(client_ip: Optional[str]) -> bool:
    """Allows cloud reverse-proxy traffic in cloud mode; strictly loopback/private LAN in local mode."""
    if IS_CLOUD_DEPLOYMENT:
        return True
    if not client_ip:
        return False
    if _is_loopback(client_ip):
        return True
    if not ALLOW_LAN_ACCESS:
        return False
    try:
        ip_obj = ipaddress.ip_address(client_ip.split("%")[0])
        # Handle IPv4-mapped IPv6 ::ffff:192.168.x.x
        if ip_obj.version == 6 and ip_obj.ipv4_mapped:
            ip_obj = ip_obj.ipv4_mapped
        return ip_obj.is_private or ip_obj.is_link_local or ip_obj.is_loopback
    except ValueError:
        return False


def _sign_session(ttl_sec: int = ULTRON_SESSION_TTL_SEC) -> str:
    exp = str(int(time.time()) + max(1, ttl_sec))
    payload = f"{exp}.{_SESSION_EPOCH}"
    sig = hmac.new(ULTRON_SESSION_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _verify_session(cookie_val: Optional[str]) -> bool:
    if IS_CLOUD_DEPLOYMENT and get_cloud_security_issues():
        return False
    if not cookie_val:
        return False
    parts = cookie_val.split(".")
    if len(parts) != 3:
        return False
    exp_str, epoch_str, sig = parts
    if not (exp_str.isdigit() and epoch_str.isdigit()):
        return False
    if int(epoch_str) != _SESSION_EPOCH:
        return False
    if int(exp_str) < int(time.time()):
        return False
    payload = f"{exp_str}.{epoch_str}"
    expected = hmac.new(ULTRON_SESSION_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _check_rate_limit(client_ip: str) -> None:
    now = time.time()
    with _auth_lock:
        recent = [t for t in _FAILED_LOGINS.get(client_ip, []) if (now - t) < 300.0]
        _FAILED_LOGINS[client_ip] = recent
        if len(recent) >= 5 and (now - recent[-1]) < 60.0:
            raise HTTPException(status_code=429, detail="Too many failed login attempts. Try again in 60 seconds.")


def _record_login_failure(client_ip: str) -> None:
    with _auth_lock:
        _FAILED_LOGINS.setdefault(client_ip, []).append(time.time())


def _clear_login_failures(client_ip: str) -> None:
    with _auth_lock:
        _FAILED_LOGINS.pop(client_ip, None)


def _verify_bearer_or_header(headers) -> bool:
    if IS_CLOUD_DEPLOYMENT and get_cloud_security_issues():
        return False
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        tok = auth[7:].strip()
        if tok and hmac.compare_digest(tok, ULTRON_API_TOKEN):
            return True
    x_tok = headers.get("x-ultron-token", "").strip()
    if x_tok and hmac.compare_digest(x_tok, ULTRON_API_TOKEN):
        return True
    return False


def _validate_host_and_origin(headers, allow_cross_origin_nav: bool = False) -> None:
    host_hdr = (headers.get("host") or "").strip().lower()
    if not host_hdr and IS_CLOUD_DEPLOYMENT:
        raise HTTPException(status_code=403, detail="Host header required.")
    if host_hdr:
        host_only = _extract_host_only(host_hdr)
        if host_only not in _get_allowed_hostnames():
            raise HTTPException(status_code=403, detail="Untrusted Host header.")

    sec_fetch = (headers.get("sec-fetch-site") or "").strip().lower()
    if not allow_cross_origin_nav and sec_fetch == "cross-site":
        raise HTTPException(status_code=403, detail="Cross-site requests are blocked.")

    origin = (headers.get("origin") or "").strip()
    if origin:
        parsed_origin = urllib.parse.urlparse(origin)
        origin_netloc = parsed_origin.netloc.lower()
        if not origin_netloc or (host_hdr and origin_netloc != host_hdr):
            raise HTTPException(status_code=403, detail="Cross-origin requests are blocked.")


async def require_auth(request: Request):
    client_ip = request.client.host if request.client else None
    if not _is_authorized_network_ip(client_ip):
        raise HTTPException(status_code=403, detail="Access restricted to local network.")
    if not _is_loopback(client_ip) and not _is_request_https(request):
        raise HTTPException(status_code=403, detail="HTTPS required.")
    _validate_host_and_origin(request.headers, allow_cross_origin_nav=False)
    if IS_CLOUD_DEPLOYMENT and get_cloud_security_issues():
        raise HTTPException(
            status_code=503,
            detail="Cloud authentication is misconfigured on server: strong ULTRON_API_TOKEN and ULTRON_SESSION_SECRET are required.",
        )
    if _verify_bearer_or_header(request.headers):
        return True
    if _verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return True
    raise HTTPException(status_code=401, detail="Authentication required.")


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    path = request.url.path
    norm_path = posixpath.normpath(path)
    raw_path_bytes = (request.scope.get("raw_path") or b"").decode("latin-1").lower()
    client_ip = request.client.host if request.client else None
    is_healthz = (norm_path == "/healthz" and request.method in ("GET", "HEAD"))

    if not is_healthz:
        # Enforce private/local network boundary in local mode & HTTPS-only on non-loopback clients
        if not _is_authorized_network_ip(client_ip):
            return JSONResponse({"detail": "Access restricted to local network."}, status_code=403)
        if not _is_loopback(client_ip) and not _is_request_https(request):
            return JSONResponse({"detail": "HTTPS required."}, status_code=403)

        # Protect /static/* cleanly against dot-segment traversal, untrusted hosts, and unauth remote/cloud clients
        if norm_path.startswith("/static") or path.lower().startswith("/static"):
            try:
                _validate_host_and_origin(request.headers, allow_cross_origin_nav=False)
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
            if ".." in path.split("/") or "\\" in path or "%2e" in raw_path_bytes or "%5c" in raw_path_bytes:
                return JSONResponse({"detail": "Invalid static asset path."}, status_code=400)
            # Allow /static/vendor/* and /static/login.html so the sign-in screen renders offline/cloud without leaks
            is_public_asset = norm_path.startswith("/static/vendor/") or norm_path == "/static/login.html"
            needs_static_auth = IS_CLOUD_DEPLOYMENT or (ALLOW_LAN_ACCESS and not _is_loopback(client_ip))
            if not is_public_asset and needs_static_auth:
                if not (_verify_bearer_or_header(request.headers) or _verify_session(request.cookies.get(SESSION_COOKIE_NAME))):
                    return JSONResponse({"detail": "Authentication required."}, status_code=401)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    is_inline_doc_view = norm_path.startswith("/api/knowledge/documents/") and norm_path.endswith("/view")
    response.headers["X-Frame-Options"] = "SAMEORIGIN" if is_inline_doc_view else "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    host_only = _extract_host_only(request.headers.get("host") or "")
    if _is_request_https(request) and host_only not in ("localhost", "127.0.0.1", "::1", "[::1]"):
        response.headers["Strict-Transport-Security"] = "max-age=86400"
    if norm_path.startswith("/api/") or norm_path in ("/video_feed", "/login") or (IS_CLOUD_DEPLOYMENT and norm_path in ("/", "/study")):
        response.headers["Cache-Control"] = "no-store"
    return response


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


class AuthLoginRequest(BaseModel):
    token: str = ""


@app.get("/healthz")
async def healthz_endpoint():
    """Lightweight readiness check that returns no secrets or user data."""
    cloud_configured = (not IS_CLOUD_DEPLOYMENT) or (len(get_cloud_security_issues()) == 0)
    database_ready = db.health_check()
    ready = cloud_configured and database_ready
    body = {
        "status": "ok" if ready else "not_ready",
        "mode": ULTRON_DEPLOYMENT_MODE,
        "cloud_configured": cloud_configured,
        "database_ready": database_ready,
    }
    return JSONResponse(body, status_code=200 if ready else 503)


@app.get("/login", response_class=HTMLResponse)
async def get_login_page(request: Request):
    """Serves the private single-user passphrase sign-in page."""
    _validate_host_and_origin(request.headers, allow_cross_origin_nav=True)
    client_ip = request.client.host if request.client else None
    if not _is_authorized_network_ip(client_ip):
        return JSONResponse({"detail": "Access restricted to local network."}, status_code=403)
    if not _is_loopback(client_ip) and not _is_request_https(request):
        return JSONResponse({"detail": "HTTPS required."}, status_code=403)

    next_path = _sanitize_next_path(request.query_params.get("next"), default="/study")
    has_valid_auth = (
        _verify_session(request.cookies.get(SESSION_COOKIE_NAME))
        or _verify_bearer_or_header(request.headers)
    )
    if has_valid_auth:
        return RedirectResponse(url=next_path, status_code=307)

    with open(STATIC_DIR / "login.html", "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


@app.post("/api/auth/login")
async def auth_login_endpoint(request: Request, req: Optional[AuthLoginRequest] = None):
    """Exchanges an API token for an HttpOnly SameSite=Strict session cookie."""
    client_ip = request.client.host if request.client else "unknown"
    if not _is_authorized_network_ip(client_ip):
        raise HTTPException(status_code=403, detail="Access restricted to local network.")
    is_https = _is_request_https(request)
    if not _is_loopback(client_ip) and not is_https:
        raise HTTPException(status_code=403, detail="HTTPS required.")
    _validate_host_and_origin(request.headers, allow_cross_origin_nav=False)

    if IS_CLOUD_DEPLOYMENT and get_cloud_security_issues():
        raise HTTPException(
            status_code=503,
            detail="Cloud authentication is misconfigured on server: strong ULTRON_API_TOKEN and ULTRON_SESSION_SECRET are required.",
        )

    rate_ip = _get_rate_limit_ip(request)
    _check_rate_limit(rate_ip)

    candidate = (req.token.strip() if req and req.token else "")
    header_ok = _verify_bearer_or_header(request.headers)
    token_ok = bool(candidate and hmac.compare_digest(candidate, ULTRON_API_TOKEN))

    if not (header_ok or token_ok):
        _record_login_failure(rate_ip)
        raise HTTPException(status_code=401, detail="Invalid API token.")

    _clear_login_failures(rate_ip)
    resp = JSONResponse({"status": "authenticated"})
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=_sign_session(),
        httponly=True,
        samesite="strict",
        secure=is_https,
        path="/",
    )
    return resp


@app.post("/api/auth/logout")
async def auth_logout_endpoint(request: Request):
    _validate_host_and_origin(request.headers, allow_cross_origin_nav=False)
    resp = JSONResponse({"status": "logged_out"})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return resp


@app.post("/api/auth/revoke-sessions", dependencies=[Depends(require_auth)])
async def revoke_sessions_endpoint(request: Request):
    """Invalidates all active session cookies AND terminates active remote WebSockets."""
    global _SESSION_EPOCH
    client_ip = request.client.host if request.client else None
    if not IS_CLOUD_DEPLOYMENT and not _is_loopback(client_ip):
        raise HTTPException(status_code=403, detail="Only host machine can revoke all sessions.")
    with _auth_lock:
        _SESSION_EPOCH += 1
    # Actively close connected WebSockets so revocation takes effect immediately
    for ws in list(active_websockets):
        try:
            ws_ip = ws.client.host if ws.client else None
            if IS_CLOUD_DEPLOYMENT or not _is_loopback(ws_ip):
                await ws.close(code=1008)
                if ws in active_websockets:
                    active_websockets.remove(ws)
        except Exception:
            pass
    # Re-issue a fresh session cookie for the caller
    is_https = _is_request_https(request)
    resp = JSONResponse({"status": "revoked", "session_epoch": _SESSION_EPOCH})
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=_sign_session(),
        httponly=True,
        samesite="strict",
        secure=is_https,
        path="/",
    )
    return resp


@app.get("/api/auth/ca-cert")
async def download_ca_cert_endpoint(request: Request):
    """Serves ONLY the public Root CA certificate so authorized local devices can establish LAN HTTPS trust."""
    if IS_CLOUD_DEPLOYMENT:
        raise HTTPException(status_code=404, detail="Local Root CA certificate is disabled in cloud mode.")
    client_ip = request.client.host if request.client else None
    if not _is_authorized_network_ip(client_ip):
        raise HTTPException(status_code=403, detail="Access restricted to local network.")
    _validate_host_and_origin(request.headers, allow_cross_origin_nav=True)
    if not SSL_CA_CERT_PATH.exists():
        raise HTTPException(status_code=404, detail="Local Root CA certificate not found.")
    return FileResponse(
        path=str(SSL_CA_CERT_PATH),
        media_type="application/x-x509-ca-cert",
        filename="ultron-local-ca.crt",
    )


def _serve_protected_html(request: Request, html_path):
    """Serves an HTML workspace page with strict Host/Origin, TLS, and cloud login or local session guards."""
    _validate_host_and_origin(request.headers, allow_cross_origin_nav=True)
    if "token" in request.query_params:
        return JSONResponse(
            {"detail": "API tokens in URLs are forbidden. Sign in via POST /api/auth/login or Authorization header."},
            status_code=400,
        )

    client_ip = request.client.host if request.client else None
    if not _is_authorized_network_ip(client_ip):
        return JSONResponse({"detail": "Access restricted to local network."}, status_code=403)
    is_https = _is_request_https(request)
    if not _is_loopback(client_ip) and not is_https:
        return JSONResponse({"detail": "HTTPS required."}, status_code=403)

    has_valid_auth = (
        _verify_session(request.cookies.get(SESSION_COOKIE_NAME))
        or _verify_bearer_or_header(request.headers)
    )
    sec_fetch = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch == "cross-site":
        return JSONResponse({"detail": "Cross-site requests are blocked."}, status_code=403)

    # Cloud deployments NEVER auto-issue cookies; require explicit passphrase authentication via /login
    if IS_CLOUD_DEPLOYMENT and not has_valid_auth:
        next_target = _sanitize_next_path(request.url.path, default="/study")
        return RedirectResponse(url=f"/login?next={urllib.parse.quote(next_target, safe='/')}", status_code=307)

    with open(html_path, "r", encoding="utf-8") as f:
        html_resp = HTMLResponse(content=f.read())

    # Local mode preserves seamless zero-PIN auto-session on loopback & private-LAN HTTPS
    if not IS_CLOUD_DEPLOYMENT and not has_valid_auth and (_is_loopback(client_ip) or (ALLOW_LAN_ACCESS and is_https)):
        html_resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=_sign_session(),
            httponly=True,
            samesite="strict",
            secure=is_https,
            path="/",
        )
    return html_resp


@app.get("/", response_class=HTMLResponse)
async def get_index(request: Request):
    return _serve_protected_html(request, STATIC_DIR / "index.html")


@app.get("/study", response_class=HTMLResponse)
async def get_study_space(request: Request):
    return _serve_protected_html(request, STATIC_DIR / "study.html")


@app.get("/video_feed", dependencies=[Depends(require_auth)])
async def video_feed():
    """On-demand MJPEG streaming route. Never silently starts the camera."""
    if not ENABLE_DESKTOP_CONTROL:
        return JSONResponse({"error": "Server hardware webcam is disabled in cloud mode."}, status_code=503)
    if not vision.running:
        return JSONResponse({"error": "Live camera is off. Turn on Live Camera first."}, status_code=409)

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


@app.post("/api/camera/toggle", dependencies=[Depends(require_auth)])
async def camera_toggle_endpoint(req: CameraToggleRequest):
    if not ENABLE_DESKTOP_CONTROL:
        return JSONResponse({"error": "Server hardware webcam is disabled in cloud mode. Upload images instead."}, status_code=503)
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


@app.post("/api/analyze_image", dependencies=[Depends(require_auth)])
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

    # Speak full teacher narration or full step analysis cleanly (no arbitrary truncation)
    spoken = result.get("spoken") or result["reply"]
    context_engine.record_ultron_speech(spoken)
    utt_id = speaker.speak(spoken, block=False)
    result["utterance_id"] = utt_id
    return result


class CameraSnapshotRequest(BaseModel):
    prompt: str = ""


@app.post("/api/camera/analyze_snapshot", dependencies=[Depends(require_auth)])
async def analyze_camera_snapshot_endpoint(req: CameraSnapshotRequest):
    if not ENABLE_DESKTOP_CONTROL:
        return JSONResponse({"error": "Server hardware webcam is disabled in cloud mode. Upload images instead."}, status_code=503)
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
    context_engine.record_ultron_speech(spoken)
    utt_id = speaker.speak(spoken, block=False)
    result["utterance_id"] = utt_id
    return result


class ChatRequest(BaseModel):
    message: str
    conversation_id: Optional[str] = None
    user_message_id: Optional[str] = None
    assistant_message_id: Optional[str] = None


@app.post("/api/voice/interrupt", dependencies=[Depends(require_auth)])
async def interrupt_voice_endpoint():
    min_id = speaker.interrupt()
    return {"status": "interrupted", "min_utterance_id": min_id}


@app.get("/api/voice/diagnostics", dependencies=[Depends(require_auth)])
async def voice_diagnostics_endpoint():
    return speaker.get_diagnostics()


@app.post("/api/chat", dependencies=[Depends(require_auth)])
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

    # Speak teacher narration when present, else full response completely across paragraphs
    spoken_text = result.get("spoken") or result["reply"]
    context_engine.record_ultron_speech(spoken_text)
    utt_id = speaker.speak(spoken_text, block=False)
    result["utterance_id"] = utt_id

    return result


@app.post("/api/chat/stream", dependencies=[Depends(require_auth)])
async def chat_stream_endpoint(req: ChatRequest):
    """Streams LLM text deltas while incrementally feeding complete sentences into TTS."""
    conversation_turn = None
    conversation_history = None
    if any((req.conversation_id, req.user_message_id, req.assistant_message_id)):
        if not all((req.conversation_id, req.user_message_id, req.assistant_message_id)):
            raise HTTPException(status_code=400, detail="All conversation turn IDs are required together")
        try:
            conversation_turn = conversation_store.validate_turn(
                req.conversation_id, req.user_message_id, req.assistant_message_id
            )
            if conversation_turn["user"]["content"] != req.message.strip():
                raise HTTPException(status_code=400, detail="Message does not match the saved conversation turn")
            if not conversation_store.claim_generation(req.conversation_id, req.assistant_message_id):
                raise HTTPException(status_code=409, detail="This response is already running or complete")
            conversation_history = conversation_store.context_before(
                req.conversation_id, conversation_turn["user"]["seq"], limit=12
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    speaker.interrupt()
    context_engine.record_user_message(req.message)
    v_state = vision.get_state()
    a_state = activity.get_state()

    loop = asyncio.get_running_loop()
    ev_queue: "asyncio.Queue[Optional[Dict[str, Any]]]" = asyncio.Queue()
    utt_id = speaker.begin_streaming_utterance()
    cancel_flag = threading.Event()

    def _producer():
        speech_buf = ""
        full_raw = ""
        last_persisted_len = 0
        last_persisted_at = time.monotonic()
        defer_speech = False
        held_for_leading_tag = True

        try:
            with brain.suppress_legacy_history():
                stream = brain.generate_chat_response_stream(
                    user_message=req.message,
                    vision_state=v_state,
                    activity_state=a_state,
                    conversation_history=conversation_history,
                )
                for ev in stream:
                    if cancel_flag.is_set():
                        speaker.interrupt()
                        return

                    if ev["type"] == "token":
                        tok = ev["text"]
                        full_raw += tok
                        speech_buf += tok

                        if conversation_turn and (
                            len(full_raw) - last_persisted_len >= 600
                            or time.monotonic() - last_persisted_at >= 1.5
                        ):
                            conversation_store.update_assistant(
                                req.conversation_id, req.assistant_message_id, full_raw, "generating"
                            )
                            last_persisted_len = len(full_raw)
                            last_persisted_at = time.monotonic()

                        # Forward raw delta only once leading [[ACTION:...]] tag (if any) finishes
                        if held_for_leading_tag:
                            stripped = full_raw.lstrip()
                            if stripped.startswith("[["):
                                if "]]" in stripped:
                                    held_for_leading_tag = False
                                    speech_buf = re.sub(r"^\s*\[\[[^\]]+\]\]\s*", "", full_raw)
                            elif len(stripped) >= 3 or (stripped and not stripped.startswith("[")):
                                held_for_leading_tag = False

                        if not held_for_leading_tag:
                            if not defer_speech and re.search(r"(\$\$|\[\[SOL\]\]|\[\[TEACHER_VOICE|Step\s*1\b|```)", full_raw):
                                defer_speech = True

                            if not defer_speech:
                                safe_part = speech_buf
                                if "[[" in safe_part and "]]" not in safe_part.split("[[")[-1]:
                                    safe_part = safe_part[:safe_part.rfind("[[")]
                                while "\n\n" in safe_part:
                                    para, rest = safe_part.split("\n\n", 1)
                                    if para.strip():
                                        speaker.feed_streaming_chunk(utt_id, para.strip(), paragraph_end=True)
                                    consumed = len(para) + 2
                                    speech_buf = speech_buf[consumed:]
                                    safe_part = rest

                                sent_matches = list(re.finditer(r"[.!?]\s+", safe_part))
                                if sent_matches:
                                    split_idx = sent_matches[-1].end()
                                    complete_block = safe_part[:split_idx].strip()
                                    if complete_block:
                                        speaker.feed_streaming_chunk(utt_id, complete_block, paragraph_end=False)
                                    speech_buf = speech_buf[split_idx:]

                        loop.call_soon_threadsafe(
                            ev_queue.put_nowait,
                            {"type": "delta", "text": tok, "first_token_ms": ev.get("first_token_ms")},
                        )

                    elif ev["type"] == "done":
                        result = ev["result"]
                        if result.get("action"):
                            threadsafe_broadcast({"type": "action_execution", "action": result["action"]})
                        result["mode_state"] = brain.mode_manager.get_state()
                        spoken_text = result.get("spoken") or result["reply"]
                        context_engine.record_ultron_speech(spoken_text)

                        if conversation_turn:
                            conversation_store.update_assistant(
                                req.conversation_id, req.assistant_message_id, result.get("reply", full_raw), "completed"
                            )
                            threadsafe_broadcast({"type": "conversation_changed", "conversation_id": req.conversation_id, "surface": "main"})
                            try:
                                learning_memory.observe_turn(
                                    text=req.message, surface="main", conversation_id=req.conversation_id,
                                    message_id=conversation_turn["user"]["id"],
                                )
                            except Exception:
                                logger.exception("Could not save candidate learning memories for Main conversation")

                        if utt_id:
                            if defer_speech or not full_raw:
                                speaker.feed_streaming_chunk(utt_id, spoken_text, paragraph_end=True)
                            elif speech_buf.strip():
                                rem = re.sub(r"\[\[TEACHER_VOICE:[\s\S]*?\]\]", "", speech_buf).strip()
                                if rem:
                                    speaker.feed_streaming_chunk(utt_id, rem, paragraph_end=True)
                            speaker.finish_streaming_utterance(utt_id)

                        result["utterance_id"] = utt_id
                        loop.call_soon_threadsafe(ev_queue.put_nowait, {"type": "done", **result})
        except Exception as e:
            if conversation_turn:
                try:
                    conversation_store.update_assistant(
                        req.conversation_id, req.assistant_message_id, full_raw, "failed"
                    )
                    threadsafe_broadcast({"type": "conversation_changed", "conversation_id": req.conversation_id, "surface": "main"})
                except Exception:
                    pass
            speaker.finish_streaming_utterance(utt_id)
            loop.call_soon_threadsafe(ev_queue.put_nowait, {"type": "error", "error": str(e)})
        finally:
            if conversation_turn and cancel_flag.is_set():
                try:
                    conversation_store.update_assistant(
                        req.conversation_id, req.assistant_message_id, full_raw, "interrupted"
                    )
                    threadsafe_broadcast({"type": "conversation_changed", "conversation_id": req.conversation_id, "surface": "main"})
                except Exception:
                    pass
            loop.call_soon_threadsafe(ev_queue.put_nowait, None)

    threading.Thread(target=_producer, daemon=True).start()

    async def ndjson_generator():
        try:
            while True:
                item = await ev_queue.get()
                if item is None:
                    break
                yield json.dumps(item) + "\n"
        except asyncio.CancelledError:
            cancel_flag.set()
            speaker.interrupt()
            raise

    return StreamingResponse(ndjson_generator(), media_type="application/x-ndjson")


class TimerControlRequest(BaseModel):
    action: str  # "pause", "resume", "stop", "reset"
    target: str = "auto"  # "study", "outside", "auto"


@app.post("/api/timer/control", dependencies=[Depends(require_auth)])
async def timer_control_endpoint(req: TimerControlRequest):
    return brain.mode_manager.control_timer(req.action, target=req.target)


class ModeSwitchRequest(BaseModel):
    mode: str
    subject: Optional[str] = None


@app.post("/api/mode", dependencies=[Depends(require_auth)])
async def mode_switch_endpoint(req: ModeSwitchRequest):
    target = (req.mode or "companion").strip().lower()
    if target == "normal":
        target = "companion"
    state = brain.mode_manager.set_mode(
        target,
        subject=req.subject,
        trigger_type="ui",
    )
    return {"status": "ok", "state": state}


class SessionRequest(BaseModel):
    active: bool
    subject: str = "Core Focus"


@app.post("/api/session", dependencies=[Depends(require_auth)])
async def session_endpoint(req: SessionRequest):
    if req.active:
        guardian.start_study_session(req.subject)
    else:
        guardian.stop_study_session()
    return {"status": "ok", "active": req.active, "subject": req.subject, "mode_state": brain.mode_manager.get_state()}


class VoiceAlertsRequest(BaseModel):
    enabled: bool


@app.post("/api/settings/alerts", dependencies=[Depends(require_auth)])
async def alerts_endpoint(req: VoiceAlertsRequest):
    guardian.set_voice_alerts(req.enabled)
    return {"status": "ok", "voice_alerts_enabled": req.enabled}


class VoiceSelectRequest(BaseModel):
    voice: str


@app.post("/api/settings/voice", dependencies=[Depends(require_auth)])
async def voice_endpoint(req: VoiceSelectRequest):
    speaker.set_voice(req.voice)
    return {"status": "ok", "current_voice": req.voice}


class AudioTargetRequest(BaseModel):
    target: str  # "browser", "laptop", "both", "mute"


@app.post("/api/settings/audio_target", dependencies=[Depends(require_auth)])
async def audio_target_endpoint(req: AudioTargetRequest):
    speaker.set_output_target(req.target)
    return {"status": "ok", "audio_target": speaker.output_target}


@app.get("/api/status", dependencies=[Depends(require_auth)])
async def status_endpoint(request: Request):
    client_ip = request.client.host if request.client else None
    expose_lan = (not IS_CLOUD_DEPLOYMENT) and ALLOW_LAN_ACCESS
    lan_ips = get_local_lan_ips() if expose_lan else []
    hostnames = get_local_hostnames() if expose_lan else []
    mdns_host = next((h for h in hostnames if h.endswith(".local")), "")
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
        "deployment": {
            "mode": ULTRON_DEPLOYMENT_MODE,
            "cloud": IS_CLOUD_DEPLOYMENT,
            "ollama_enabled": ENABLE_OLLAMA,
            "desktop_control_enabled": ENABLE_DESKTOP_CONTROL,
        },
        "network": {
            "lan_access_enabled": expose_lan,
            "is_loopback_client": _is_loopback(client_ip),
            "lan_urls": [f"https://{ip}:8443" for ip in lan_ips],
            "hostname_url": f"https://{mdns_host}:8443" if mdns_host else "",
            "localhost_url": "https://localhost:8443" if not IS_CLOUD_DEPLOYMENT else "",
            "ca_cert_available": (not IS_CLOUD_DEPLOYMENT) and SSL_CA_CERT_PATH.exists(),
        },
    }


@app.get("/api/tools", dependencies=[Depends(require_auth)])
async def tools_endpoint():
    return db.list_tools()


app.include_router(
    create_study_router(
        require_auth_dep=require_auth,
        mode_manager=brain.mode_manager,
        study_engine=brain.study_engine,
        repo=study_repo,
        bg_manager=study_bg_manager,
        gamification=study_gamification,
        mentor=study_mentor,
        conversation_store=conversation_store,
        conversation_notify=threadsafe_broadcast,
        learning_memory=learning_memory,
    )
)
app.include_router(create_conversation_router(require_auth_dep=require_auth, store=conversation_store, notify=threadsafe_broadcast))
app.include_router(create_learning_memory_router(require_auth_dep=require_auth, service=learning_memory))
app.include_router(academic_router)
app.include_router(create_assessments_router(require_auth_dep=require_auth, service=assessment_service))
app.include_router(create_knowledge_router(require_auth_dep=require_auth, service=knowledge_library))
app.include_router(create_planner_automation_router(require_auth_dep=require_auth, service=planner_automation))
app.include_router(create_calendar_router(require_auth_dep=require_auth, service=calendar_service))
app.include_router(create_youtube_router(require_auth_dep=require_auth, service=youtube_service))


@app.get("/api/dashboard/unified", dependencies=[Depends(require_auth)])
async def get_unified_dashboard():
    return unified_dashboard.get_unified_summary()


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    client_ip = ws.client.host if ws.client else None
    if not _is_authorized_network_ip(client_ip):
        await ws.close(code=1008)
        return
    if not _is_loopback(client_ip) and not _is_request_https(ws):
        await ws.close(code=1008)
        return
    try:
        _validate_host_and_origin(ws.headers, allow_cross_origin_nav=False)
    except HTTPException:
        await ws.close(code=1008)
        return

    if "token" in ws.query_params:
        await ws.close(code=1008)
        return

    is_authed = (
        _verify_session(ws.cookies.get(SESSION_COOKIE_NAME))
        or _verify_bearer_or_header(ws.headers)
    )
    if not is_authed:
        await ws.close(code=1008)
        return

    await ws.accept()
    active_websockets.append(ws)
    try:
        # Send immediate initial mode, sensory & study timer snapshot
        await ws.send_text(json.dumps({
            "type": "mode_update",
            "mode_state": brain.mode_manager.get_state()
        }))
        await ws.send_text(json.dumps({
            "type": "study_timer_update",
            "timers": brain.mode_manager.get_study_timers_state()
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
