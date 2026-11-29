"""ULTRON System Entrypoint and Subsystem Launcher."""

import socket
import uvicorn
from config import HOST, PORT, USER_NAME, DEVICE_NAME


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
    print("=" * 65)
    print("      ██╗   ██╗██╗  ████████╗██████╗  ██████╗ ███╗   ██╗")
    print("      ██║   ██║██║  ╚══██╔══╝██╔══██╗██╔═══██╗████╗  ██║")
    print("      ██║   ██║██║     ██║   ██████╔╝██║   ██║██╔██╗ ██║")
    print("      ██║   ██║██║     ██║   ██╔══██╗██║   ██║██║╚██╗██║")
    print("      ╚██████╔╝███████╗██║   ██║  ██║╚██████╔╝██║ ╚████║")
    print("       ╚═════╝ ╚══════╝╚═╝   ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═══╝")
    print("=" * 65)
    print(f"  Device:     {DEVICE_NAME}")
    print(f"  Companion:  {USER_NAME}")
    print(f"  Local Web:  http://localhost:{PORT}")
    print(f"  Mobile/LAN: http://{local_ip}:{PORT}")
    print("  Subsystems: Vision (Camera 0), Activity Watcher, Brain, Speaker")
    print("=" * 65)
    print("\n[ULTRON] Starting server... Open the URL on your laptop or phone!\n")


if __name__ == "__main__":
    print_banner()
    uvicorn.run("server:app", host=HOST, port=PORT, reload=False, log_level="info")
