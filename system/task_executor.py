"""ULTRON Real-Time Task & System Action Executor.

Enables ULTRON to act on your laptop:
- Launch and close desktop applications
- Perform live web searches via DuckDuckGo
- Query real-time hardware telemetry (CPU, RAM, Battery, Disk)
- Manage study sprints and focus blocks
"""

import subprocess
import psutil
import shutil
import time
from typing import Dict, Any, List, Optional
from duckduckgo_search import DDGS

APP_MAPPINGS = {
    "chrome": "google-chrome",
    "google chrome": "google-chrome",
    "browser": "google-chrome",
    "vscode": "code",
    "code": "code",
    "vs code": "code",
    "editor": "code",
    "terminal": "x-terminal-emulator",
    "bash": "x-terminal-emulator",
    "console": "x-terminal-emulator",
    "calculator": "gnome-calculator",
    "calc": "gnome-calculator",
    "files": "nautilus",
    "file manager": "nautilus",
    "spotify": "spotify",
    "youtube": "google-chrome https://youtube.com",
    "github": "google-chrome https://github.com",
    "chatgpt": "google-chrome https://chat.openai.com",
}


class TaskExecutor:
    def __init__(self):
        pass

    def open_app(self, app_name: str) -> Dict[str, Any]:
        """Launches a desktop application."""
        clean = app_name.lower().strip()
        cmd_str = APP_MAPPINGS.get(clean, clean)

        # Handle URL launches (e.g. "google-chrome https://...")
        if " " in cmd_str:
            parts = cmd_str.split(" ", 1)
            binary = parts[0]
            args = parts[1:]
        else:
            binary = cmd_str
            args = []

        bin_path = shutil.which(binary)
        if not bin_path:
            # Fallback to direct xdg-open if it looks like a URL or file
            if clean.startswith("http://") or clean.startswith("https://"):
                subprocess.Popen(["xdg-open", clean], start_new_session=True)
                return {"success": True, "app": clean, "message": f"Opened URL {clean}"}
            return {"success": False, "app": clean, "error": f"Application '{clean}' is not installed."}

        try:
            full_cmd = [bin_path] + args
            proc = subprocess.Popen(full_cmd, start_new_session=True)
            return {
                "success": True,
                "app": clean,
                "pid": proc.pid,
                "message": f"Launched {clean} successfully (PID {proc.pid})."
            }
        except Exception as e:
            return {"success": False, "app": clean, "error": str(e)}

    def close_app(self, app_name: str) -> Dict[str, Any]:
        """Closes a running desktop application."""
        clean = app_name.lower().strip()
        binary = APP_MAPPINGS.get(clean, clean).split()[0]
        binary_name = binary.split("/")[-1]

        killed_count = 0
        try:
            for p in psutil.process_iter(["pid", "name"]):
                p_name = p.info["name"] or ""
                if binary_name in p_name.lower() or clean in p_name.lower():
                    try:
                        p.terminate()
                        killed_count += 1
                    except Exception:
                        pass

            if killed_count > 0:
                return {
                    "success": True,
                    "app": clean,
                    "message": f"Closed {clean} ({killed_count} process instances terminated)."
                }
            else:
                return {"success": True, "app": clean, "message": f"{clean} is not currently running."}
        except Exception as e:
            return {"success": False, "app": clean, "error": str(e)}

    def search_web(self, query: str, max_results: int = 4) -> Dict[str, Any]:
        """Performs a live DuckDuckGo web search."""
        try:
            with DDGS() as ddgs:
                raw_results = list(ddgs.text(query, max_results=max_results))

            results = []
            for r in raw_results:
                results.append({
                    "title": r.get("title", ""),
                    "snippet": r.get("body", ""),
                    "url": r.get("href", "")
                })

            return {
                "success": True,
                "query": query,
                "results": results,
                "count": len(results)
            }
        except Exception as e:
            return {"success": False, "query": query, "error": str(e), "results": []}

    def get_system_health(self) -> Dict[str, Any]:
        """Queries HP EliteBook real-time hardware status."""
        try:
            cpu_pct = psutil.cpu_percent(interval=0.2)
            vm = psutil.virtual_memory()
            disk = psutil.disk_usage("/")
            batt = psutil.sensors_battery()

            battery_info = {
                "percent": batt.percent if batt else 100,
                "plugged": batt.power_plugged if batt else True
            }

            return {
                "success": True,
                "cpu_percent": cpu_pct,
                "ram_percent": vm.percent,
                "ram_used_gb": round(vm.used / (1024 ** 3), 1),
                "ram_total_gb": round(vm.total / (1024 ** 3), 1),
                "disk_percent": disk.percent,
                "disk_free_gb": round(disk.free / (1024 ** 3), 1),
                "battery": battery_info,
            }
        except Exception as e:
            return {"success": False, "error": str(e)}
