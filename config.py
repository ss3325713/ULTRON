"""ULTRON Configuration Loader and System Settings."""

import os
import secrets
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

# Load .env file
load_dotenv(BASE_DIR / ".env")

# API Keys & Models
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:1.5b")

# Voice
ULTRON_VOICE = os.getenv("ULTRON_VOICE", "en-IN-PrabhatNeural")

# Vision & Hardware
CAMERA_INDEX = int(os.getenv("CAMERA_INDEX", "0"))
VISION_ENABLED = os.getenv("VISION_ENABLED", "true").lower() == "true"
VISION_FPS = int(os.getenv("VISION_FPS", "3"))

# Paths
MODELS_DIR = BASE_DIR / "models"
DATA_DIR = BASE_DIR / "data"
TOOLS_DIR = BASE_DIR / "tools" / "custom"
STATIC_DIR = BASE_DIR / "static"
CERTS_DIR = BASE_DIR / "certs"

for directory in (MODELS_DIR, DATA_DIR, TOOLS_DIR, STATIC_DIR, CERTS_DIR):
    directory.mkdir(parents=True, exist_ok=True)

# SSL / TLS Secure Transfer Protocol
SSL_ENABLED = os.getenv("SSL_ENABLED", "true").lower() == "true"
SSL_CERT_PATH = CERTS_DIR / "cert.pem"
SSL_KEY_PATH = CERTS_DIR / "key.pem"

# Network Binding & API Security (Defaults strictly to localhost)
ALLOW_LAN_ACCESS = os.getenv("ALLOW_LAN_ACCESS", "false").lower() == "true"
_configured_host = os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1"
HOST = _configured_host if ALLOW_LAN_ACCESS else "127.0.0.1"
PORT = int(os.getenv("PORT", "8080"))
ULTRON_API_TOKEN = os.getenv("ULTRON_API_TOKEN", "").strip() or secrets.token_urlsafe(32)
ULTRON_SESSION_SECRET = (os.getenv("ULTRON_SESSION_SECRET", "").strip().encode("utf-8")) or secrets.token_bytes(32)
DEVICE_NAME = os.getenv("DEVICE_NAME", "HP EliteBook 745 G2")
USER_NAME = os.getenv("USER_NAME", "Sumit")
