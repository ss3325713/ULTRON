"""ULTRON Subsystem Orchestrator & Dual Server (HTTPS + HTTP).

Runs both:
- HTTPS on Port 8443 (Secure TLS/WSS)
- HTTP on Port 8080 (Accessible, zero ERR_EMPTY_RESPONSE)
"""

import asyncio
import socket
import uvicorn
from config import HOST, USER_NAME, DEVICE_NAME, SSL_ENABLED, SSL_CERT_PATH, SSL_KEY_PATH, ALLOW_LAN_ACCESS

HTTP_PORT = 8080
HTTPS_PORT = 8443


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def print_banner():
    local_ip = get_local_ip()
    print("=" * 68)
    print("      ██╗   ██╗██╗  ████████╗██████╗  ██████╗ ███╗   ██╗")
    print("      ██║   ██║██║  ╚══██╔══╝██╔══██╗██╔═══██╗████╗  ██║")
    print("      ██║   ██║██║     ██║   ██████╔╝██║   ██║██╔██╗ ██║")
    print("      ██║   ██║██║     ██║   ██╔══██╗██║   ██║██║╚██╗██║")
    print("      ╚██████╔╝███████╗██║   ██║  ██║╚██████╔╝██║ ╚████║")
    print("       ╚═════╝ ╚══════╝╚═╝   ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═══╝")
    print("=" * 68)
    print(f"  Device:         {DEVICE_NAME}")
    print(f"  Companion:      {USER_NAME}")
    print(f"  Bind Host:      {HOST} ({'LAN Enabled - Auth Required' if ALLOW_LAN_ACCESS else 'Localhost-Only'})")
    if ALLOW_LAN_ACCESS:
        print(f"  [1] Secure TLS: https://localhost:{HTTPS_PORT}  (or https://{local_ip}:{HTTPS_PORT})")
        print(f"  [2] Plain HTTP: http://localhost:{HTTP_PORT}   (or http://{local_ip}:{HTTP_PORT})")
    else:
        print(f"  [1] Secure TLS: https://localhost:{HTTPS_PORT}")
        print(f"  [2] Plain HTTP: http://localhost:{HTTP_PORT}")
    print("  Subsystems:     Vision (Camera 0), Activity Watcher, Brain, Speaker")
    print("=" * 68)
    print("\n[ULTRON] Starting dual servers... Both HTTP and HTTPS are active!\n")


async def run_dual_servers():
    print_banner()

    servers = []

    # 1. Plain HTTP on port 8080 (always accessible, zero connection drops)
    http_config = uvicorn.Config(
        "server:app",
        host=HOST,
        port=HTTP_PORT,
        log_level="info",
        access_log=False
    )
    servers.append(uvicorn.Server(http_config).serve())

    # 2. Secure HTTPS on port 8443
    if SSL_ENABLED and SSL_CERT_PATH.exists() and SSL_KEY_PATH.exists():
        https_config = uvicorn.Config(
            "server:app",
            host=HOST,
            port=HTTPS_PORT,
            ssl_keyfile=str(SSL_KEY_PATH),
            ssl_certfile=str(SSL_CERT_PATH),
            log_level="info",
            access_log=False
        )
        servers.append(uvicorn.Server(https_config).serve())

    await asyncio.gather(*servers)


if __name__ == "__main__":
    try:
        asyncio.run(run_dual_servers())
    except KeyboardInterrupt:
        print("\n[ULTRON] Stopped by user.")
