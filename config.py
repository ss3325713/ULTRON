"""ULTRON Configuration Loader and System Settings."""

import ipaddress
import os
import secrets
import socket
import subprocess
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

# Load .env file cleanly (never overrides Render/cloud process environment variables)
load_dotenv(BASE_DIR / ".env")

# Deployment Environment Isolation (`local` default preserves HP EliteBook; Render is always cloud)
IS_RENDER_DEPLOYMENT = (
    os.getenv("RENDER", "").strip().lower() == "true"
    or bool(os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip())
)
_requested_deployment_mode = os.getenv("ULTRON_DEPLOYMENT_MODE", "local").strip().lower() or "local"
ULTRON_DEPLOYMENT_MODE = "cloud" if IS_RENDER_DEPLOYMENT else _requested_deployment_mode
if ULTRON_DEPLOYMENT_MODE not in ("local", "cloud"):
    ULTRON_DEPLOYMENT_MODE = "local"
IS_CLOUD_DEPLOYMENT = ULTRON_DEPLOYMENT_MODE == "cloud"

# Canonical User Timezone for Streak/Rollup Day Boundaries (critical when Render runs in UTC)
APP_TIMEZONE = os.getenv("APP_TIMEZONE", "Asia/Kolkata").strip() or "Asia/Kolkata"

# Database & Persistent Object/Blob Storage Config (Phase CLOUD-002 ready; local SQLite preserved)
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
BG_STORAGE_BACKEND = os.getenv(
    "BG_STORAGE_BACKEND",
    "database" if DATABASE_URL.lower().startswith(("postgres://", "postgresql://")) else "local",
).strip().lower()

# API Keys & Models
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:1.5b")
ENABLE_OLLAMA = os.getenv("ENABLE_OLLAMA", "false" if IS_CLOUD_DEPLOYMENT else "true").lower() == "true"

# Voice & Hardware Capabilities
ULTRON_VOICE = os.getenv("ULTRON_VOICE", "en-IN-PrabhatNeural")
SPEAKER_OUTPUT_TARGET = os.getenv("SPEAKER_OUTPUT_TARGET", "browser").strip().lower() or "browser"
if IS_CLOUD_DEPLOYMENT:
    SPEAKER_OUTPUT_TARGET = "browser"

CAMERA_INDEX = int(os.getenv("CAMERA_INDEX", "0"))
VISION_ENABLED = os.getenv("VISION_ENABLED", "false" if IS_CLOUD_DEPLOYMENT else "true").lower() == "true"
VISION_FPS = int(os.getenv("VISION_FPS", "3"))
ENABLE_DESKTOP_CONTROL = os.getenv("ENABLE_DESKTOP_CONTROL", "false" if IS_CLOUD_DEPLOYMENT else "true").lower() == "true"

# Paths
MODELS_DIR = BASE_DIR / "models"
DATA_DIR = Path(os.getenv("ULTRON_DATA_DIR", str(BASE_DIR / "data"))).resolve()
TOOLS_DIR = BASE_DIR / "tools" / "custom"
STATIC_DIR = BASE_DIR / "static"
CERTS_DIR = BASE_DIR / "certs"

for directory in (MODELS_DIR, DATA_DIR, TOOLS_DIR, STATIC_DIR, CERTS_DIR):
    directory.mkdir(parents=True, exist_ok=True)

# SSL / TLS Secure Transfer Protocol (local certs used only when running uvicorn locally directly)
SSL_ENABLED = os.getenv("SSL_ENABLED", "false" if IS_CLOUD_DEPLOYMENT else "true").lower() == "true"
TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS", "true" if IS_CLOUD_DEPLOYMENT else "false").lower() == "true"
SSL_CA_CERT_PATH = CERTS_DIR / "ca.crt"
SSL_CA_KEY_PATH = CERTS_DIR / "ca.key"
SSL_CERT_PATH = CERTS_DIR / "cert.pem"
SSL_KEY_PATH = CERTS_DIR / "key.pem"


def get_local_lan_ips() -> list[str]:
    """Detects active private/RFC1918 IPv4 addresses on local network interfaces."""
    found: list[str] = []
    # Method 1: default-route interface IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        ip_obj = ipaddress.ip_address(ip)
        if ip_obj.version == 4 and ip_obj.is_private and not ip_obj.is_loopback:
            found.append(ip)
    except Exception:
        pass
    # Method 2: hostname -I fallback (works completely offline without default gateway)
    try:
        out = subprocess.check_output(["hostname", "-I"], text=True, timeout=2).strip().split()
        for tok in out:
            try:
                ip_obj = ipaddress.ip_address(tok)
                if ip_obj.version == 4 and ip_obj.is_private and not ip_obj.is_loopback and tok not in found:
                    found.append(tok)
            except ValueError:
                pass
    except Exception:
        pass
    return found


def get_local_hostnames() -> list[str]:
    """Returns local machine hostnames and .local mDNS variants."""
    names: list[str] = []
    try:
        hn = socket.gethostname().strip()
        if hn:
            names.append(hn)
            low = hn.lower()
            if low not in names:
                names.append(low)
            if not low.endswith(".local"):
                names.append(f"{low}.local")
    except Exception:
        pass
    return names


# Network Binding & API Security (Defaults strictly to localhost in local mode)
ALLOW_LAN_ACCESS = os.getenv("ALLOW_LAN_ACCESS", "false").lower() == "true"
_configured_host = os.getenv("HOST", "0.0.0.0" if IS_CLOUD_DEPLOYMENT else "127.0.0.1").strip() or "127.0.0.1"
HOST = _configured_host if (ALLOW_LAN_ACCESS or IS_CLOUD_DEPLOYMENT) else "127.0.0.1"
PORT = int(os.getenv("PORT", "8080"))
LAN_BIND_HOST = os.getenv("LAN_BIND_HOST", "").strip()

# Cloud Public Hostname Allowlist (Render injects RENDER_EXTERNAL_HOSTNAME automatically)
PUBLIC_HOSTNAME = os.getenv("PUBLIC_HOSTNAME", "").strip().lower()
RENDER_EXTERNAL_HOSTNAME = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip().lower()
ALLOWED_HOSTS = [
    h.strip().lower()
    for h in os.getenv("ALLOWED_HOSTS", "").split(",")
    if h.strip()
]

_raw_api_token = os.getenv("ULTRON_API_TOKEN", "").strip()
_raw_session_secret = os.getenv("ULTRON_SESSION_SECRET", "").strip()
ULTRON_API_TOKEN_CONFIGURED = bool(_raw_api_token)
ULTRON_SESSION_SECRET_CONFIGURED = bool(_raw_session_secret)

ULTRON_API_TOKEN = _raw_api_token or secrets.token_urlsafe(32)
ULTRON_SESSION_SECRET = _raw_session_secret.encode("utf-8") if _raw_session_secret else secrets.token_bytes(32)
ULTRON_SESSION_TTL_SEC = int(os.getenv("ULTRON_SESSION_TTL_SEC", "43200"))
DEVICE_NAME = os.getenv("DEVICE_NAME", "ULTRON Cloud" if IS_CLOUD_DEPLOYMENT else "HP EliteBook 745 G2")
USER_NAME = os.getenv("USER_NAME", "Sumit")

# Phase 8.0 & 8.1 Integrations (Optional; configured via environment variables)
GOOGLE_CALENDAR_CLIENT_ID = os.getenv("GOOGLE_CALENDAR_CLIENT_ID", "").strip()
GOOGLE_CALENDAR_CLIENT_SECRET = os.getenv("GOOGLE_CALENDAR_CLIENT_SECRET", "").strip()
GOOGLE_CALENDAR_REDIRECT_URI = os.getenv("GOOGLE_CALENDAR_REDIRECT_URI", "").strip()
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()


def get_cloud_security_issues(
    *,
    is_cloud: Optional[bool] = None,
    api_token_configured: Optional[bool] = None,
    session_secret_configured: Optional[bool] = None,
    api_token_value: Optional[str] = None,
    session_secret_value: Optional[bytes] = None,
) -> list[str]:
    """Returns fatal security misconfigurations when running in public cloud mode."""
    cloud = IS_CLOUD_DEPLOYMENT if is_cloud is None else is_cloud
    if not cloud:
        return []
    issues: list[str] = []
    tok_cfg = ULTRON_API_TOKEN_CONFIGURED if api_token_configured is None else api_token_configured
    sec_cfg = ULTRON_SESSION_SECRET_CONFIGURED if session_secret_configured is None else session_secret_configured
    tok_val = ULTRON_API_TOKEN if api_token_value is None else api_token_value
    sec_val = ULTRON_SESSION_SECRET if session_secret_value is None else session_secret_value

    if not tok_cfg or len(tok_val) < 16 or tok_val.lower().startswith("change_this"):
        issues.append("ULTRON_API_TOKEN must be explicitly configured (>= 16 chars) in cloud mode.")
    if not sec_cfg or len(sec_val) < 16 or sec_val.lower().startswith(b"change_this"):
        issues.append("ULTRON_SESSION_SECRET must be explicitly configured (>= 16 bytes) in cloud mode.")
    return issues
