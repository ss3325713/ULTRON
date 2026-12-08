"""ULTRON Deep System & In-App Action Automation Executor.

Enables ULTRON to control your laptop:
- Launch and close desktop applications with status reporting
- Scrape YouTube, resolve video IDs, and auto-play videos without user clicks
- Launch and control Spotify desktop and web playback
- Control media playback (Play, Pause, Resume, Next, Previous, Volume, Mute)
- Window management (Switch window, Maximize, Fullscreen, Minimize, Tabs)
- Perform live web searches via DuckDuckGo
- Hardware telemetry (CPU, RAM, Battery, Disk)
"""

import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from typing import Dict, Any, List, Optional
import psutil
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


def _get_display_env() -> Dict[str, str]:
    env = os.environ.copy()
    if "DISPLAY" not in env or not env["DISPLAY"]:
        env["DISPLAY"] = ":0"
    return env


class TaskExecutor:
    def __init__(self):
        self.env = _get_display_env()

    # ==========================================
    # APPLICATION MANAGEMENT
    # ==========================================
    def open_app(self, app_name: str) -> Dict[str, Any]:
        """Launches a desktop application with safe URL/binary validation."""
        clean = app_name.lower().strip()
        cmd_str = APP_MAPPINGS.get(clean, clean)

        # Restrict direct URL launches strictly to http/https
        if clean.startswith(("http://", "https://")):
            parsed = urllib.parse.urlparse(clean)
            if parsed.scheme in ("http", "https") and parsed.netloc:
                subprocess.Popen(["xdg-open", clean], env=self.env, start_new_session=True)
                return {"success": True, "app": clean, "message": f"Opened URL {clean}"}
            return {"success": False, "app": clean, "error": "Blocked unsafe URL."}

        # Handle mapped URL launches (e.g. "google-chrome https://...")
        if clean in APP_MAPPINGS and " " in cmd_str:
            parts = cmd_str.split(" ", 1)
            binary = parts[0]
            args = parts[1:]
        else:
            # Disallow arbitrary flags or paths when unmapped
            if not re.fullmatch(r"[a-z0-9._+-]+", cmd_str):
                return {"success": False, "app": clean, "error": f"Invalid application identifier '{clean}'."}
            binary = cmd_str
            args = []

        bin_path = shutil.which(binary)
        if not bin_path:
            return {
                "success": False,
                "app": clean,
                "error": f"Application '{clean}' is not installed on this system."
            }

        try:
            full_cmd = [bin_path] + args
            proc = subprocess.Popen(full_cmd, env=self.env, start_new_session=True)
            return {
                "success": True,
                "app": clean,
                "pid": proc.pid,
                "message": f"Launched {clean} successfully (PID {proc.pid})."
            }
        except Exception as e:
            return {"success": False, "app": clean, "error": str(e)}

    def close_app(self, app_name: str) -> Dict[str, Any]:
        """Closes a running desktop application safely."""
        clean = app_name.lower().strip()
        binary = APP_MAPPINGS.get(clean, clean).split()[0]
        binary_name = binary.split("/")[-1]

        killed_count = 0
        current_pid = os.getpid()
        parent_pid = os.getppid()

        protected = {
            "systemd", "init", "dbus-daemon", "pipewire", "pulseaudio",
            "xorg", "gnome-shell", "gdm", "lightdm", "sshd", "uvicorn", "python3", "python"
        }
        try:
            for p in psutil.process_iter(["pid", "name"]):
                try:
                    if p.pid == current_pid or p.pid == parent_pid:
                        continue
                    p_name = p.info["name"] or ""
                    p_low = p_name.lower()
                    if p_low in protected:
                        continue
                    if binary_name in p_low or (len(clean) >= 3 and clean in p_low):
                        p.terminate()
                        killed_count += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass

            if killed_count > 0:
                return {
                    "success": True,
                    "app": clean,
                    "message": f"Closed {clean} ({killed_count} instances terminated)."
                }
            else:
                return {
                    "success": False,
                    "app": clean,
                    "error": f"'{clean}' is not currently running."
                }
        except Exception as e:
            return {"success": False, "app": clean, "error": str(e)}

    # ==========================================
    # DEEP IN-APP AUTOMATION: YOUTUBE
    # ==========================================
    def play_youtube(self, query: str) -> Dict[str, Any]:
        """Scrapes YouTube search results, resolves video ID, and auto-plays without user click."""
        clean_query = query.strip()
        if not clean_query or clean_query.lower() in ["video", "youtube", "a video", "the video"]:
            return self.open_app("youtube")

        # Clean query for search
        search_query = re.sub(r"^(?:the\s+video\s+of|video\s+of|song\s+of|video\s+for|song\s+for)\s+", "", clean_query, flags=re.IGNORECASE).strip()

        video_id = None
        target_url = None
        duration_sec = 210

        try:
            url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(search_query)}"
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                html = resp.read().decode("utf-8", errors="ignore")

            vids = re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', html)
            if vids:
                video_id = vids[0]
                target_url = f"https://www.youtube.com/watch?v={video_id}&autoplay=1"
                # Quick fetch of video duration
                try:
                    w_req = urllib.request.Request(
                        f"https://www.youtube.com/watch?v={video_id}",
                        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}
                    )
                    with urllib.request.urlopen(w_req, timeout=3) as w_resp:
                        w_html = w_resp.read().decode("utf-8", errors="ignore")
                    sec_match = re.findall(r'"lengthSeconds":"(\d+)"', w_html)
                    if sec_match:
                        duration_sec = int(sec_match[0])
                except Exception:
                    pass
        except Exception as e:
            print(f"[TaskExecutor] YouTube scraping warning: {e}")

        if not target_url:
            # Fallback to direct YouTube search URL
            target_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(search_query)}"

        # Launch in Google Chrome (or default browser)
        chrome_path = shutil.which("google-chrome") or shutil.which("chromium-browser") or shutil.which("xdg-open")
        if chrome_path:
            subprocess.Popen([chrome_path, target_url], env=self.env, start_new_session=True)
        else:
            return {"success": False, "error": "No web browser found to open YouTube."}

        # Background thread to ensure autoplay without user click
        def _ensure_playback():
            time.sleep(2.0)
            try:
                # 1. Activate Chrome / YouTube window
                subprocess.run(["wmctrl", "-a", "YouTube"], env=self.env, check=False)
                time.sleep(0.3)
                # 2. Trigger YouTube play hotkey 'k' (dedicated play/pause toggle that doesn't scroll)
                subprocess.run(["xdotool", "key", "k"], env=self.env, check=False)
            except Exception as ex:
                print(f"[TaskExecutor] Autoplay hotkey dispatch notice: {ex}")

        threading.Thread(target=_ensure_playback, daemon=True).start()

        return {
            "success": True,
            "action": "play_youtube",
            "query": search_query,
            "video_id": video_id,
            "duration_sec": duration_sec,
            "url": target_url,
            "message": f"Playing '{search_query}' on YouTube."
        }

    # ==========================================
    # DEEP IN-APP AUTOMATION: SPOTIFY
    # ==========================================
    def play_spotify(self, query: str) -> Dict[str, Any]:
        """Launches Spotify and initiates music playback without manual clicks."""
        clean_query = query.strip()
        is_generic = not clean_query or clean_query.lower() in ["music", "a song", "some music", "spotify", "songs"]

        spotify_bin = shutil.which("spotify")

        if not spotify_bin:
            # Fallback to Spotify Web Player
            web_url = "https://open.spotify.com" if is_generic else f"https://open.spotify.com/search/{urllib.parse.quote(clean_query)}"
            chrome_bin = shutil.which("google-chrome") or shutil.which("xdg-open")
            if chrome_bin:
                subprocess.Popen([chrome_bin, web_url], env=self.env, start_new_session=True)
                return {
                    "success": True,
                    "action": "play_spotify",
                    "mode": "web",
                    "message": f"Opened Spotify Web Player for '{clean_query}'."
                }
            return {"success": False, "error": "Neither Spotify nor Google Chrome is installed."}

        # Spotify desktop is available
        if is_generic:
            # Just open Spotify and press play
            subprocess.Popen([spotify_bin], env=self.env, start_new_session=True)
            def _play_generic():
                time.sleep(1.8)
                try:
                    subprocess.run(["wmctrl", "-a", "Spotify"], env=self.env, check=False)
                    time.sleep(0.3)
                    # Try MPRIS Play first
                    subprocess.run([
                        "dbus-send", "--type=method_call",
                        "--dest=org.mpris.MediaPlayer2.spotify",
                        "/org/mpris/MediaPlayer2",
                        "org.mpris.MediaPlayer2.Player.Play"
                    ], env=self.env, check=False)
                    # Also send XF86AudioPlay / Space
                    subprocess.run(["xdotool", "key", "space"], env=self.env, check=False)
                except Exception:
                    pass

            threading.Thread(target=_play_generic, daemon=True).start()
            return {"success": True, "action": "play_spotify", "message": "Resuming music on Spotify."}

        # Specific track/artist query
        search_uri = f"spotify:search:{urllib.parse.quote(clean_query)}"
        subprocess.Popen([spotify_bin, f"--uri={search_uri}"], env=self.env, start_new_session=True)

        def _play_track():
            time.sleep(2.0)
            try:
                subprocess.run(["wmctrl", "-a", "Spotify"], env=self.env, check=False)
                time.sleep(0.4)
                # Press Return to select top hit in Spotify search, then Space/Play
                subprocess.run(["xdotool", "key", "Return"], env=self.env, check=False)
                time.sleep(0.2)
                subprocess.run(["xdotool", "key", "space"], env=self.env, check=False)
            except Exception:
                pass

        threading.Thread(target=_play_track, daemon=True).start()

        return {
            "success": True,
            "action": "play_spotify",
            "query": clean_query,
            "uri": search_uri,
            "message": f"Playing '{clean_query}' on Spotify."
        }

    # ==========================================
    # MEDIA & VOLUME CONTROLS
    # ==========================================
    def control_media(self, action: str) -> Dict[str, Any]:
        """Controls media playback and system volume."""
        act = action.lower().strip()

        if act in ["pause", "stop"]:
            # DBus pause for Spotify & Chrome
            subprocess.run([
                "dbus-send", "--type=method_call",
                "--dest=org.mpris.MediaPlayer2.spotify",
                "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player.Pause"
            ], env=self.env, check=False)
            # Universal media pause key
            subprocess.run(["xdotool", "key", "XF86AudioPause"], env=self.env, check=False)
            return {"success": True, "action": "pause", "message": "Paused playback."}

        elif act in ["resume", "play", "unpause"]:
            subprocess.run([
                "dbus-send", "--type=method_call",
                "--dest=org.mpris.MediaPlayer2.spotify",
                "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player.Play"
            ], env=self.env, check=False)
            subprocess.run(["xdotool", "key", "XF86AudioPlay"], env=self.env, check=False)
            return {"success": True, "action": "resume", "message": "Resumed playback."}

        elif act in ["next", "skip"]:
            subprocess.run([
                "dbus-send", "--type=method_call",
                "--dest=org.mpris.MediaPlayer2.spotify",
                "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player.Next"
            ], env=self.env, check=False)
            subprocess.run(["xdotool", "key", "XF86AudioNext"], env=self.env, check=False)
            return {"success": True, "action": "next", "message": "Skipped to next track."}

        elif act in ["previous", "prev", "back"]:
            subprocess.run([
                "dbus-send", "--type=method_call",
                "--dest=org.mpris.MediaPlayer2.spotify",
                "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player.Previous"
            ], env=self.env, check=False)
            subprocess.run(["xdotool", "key", "XF86AudioPrev"], env=self.env, check=False)
            return {"success": True, "action": "previous", "message": "Returned to previous track."}

        elif act in ["volume_up", "louder"]:
            subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+10%"], env=self.env, check=False)
            return {"success": True, "action": "volume_up", "message": "Increased volume by 10%."}

        elif act in ["volume_down", "quieter"]:
            subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-10%"], env=self.env, check=False)
            return {"success": True, "action": "volume_down", "message": "Decreased volume by 10%."}

        elif act in ["mute", "unmute"]:
            subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"], env=self.env, check=False)
            return {"success": True, "action": "mute", "message": "Toggled volume mute."}

        return {"success": False, "error": f"Unknown media action '{action}'."}

    # ==========================================
    # WINDOW & DESKTOP MANAGEMENT
    # ==========================================
    def window_action(self, action: str, target: Optional[str] = None) -> Dict[str, Any]:
        """Manages open windows, fullscreen, and desktop navigation."""
        act = action.lower().strip()

        if act in ["switch", "focus"] and target:
            clean_tgt = target.lower().strip()
            # Try wmctrl
            res = subprocess.run(["wmctrl", "-a", clean_tgt], env=self.env, capture_output=True, text=True)
            if res.returncode == 0:
                return {"success": True, "action": "switch", "message": f"Switched to {clean_tgt}."}
            # Fallback to xdotool search
            res = subprocess.run(["xdotool", "search", "--name", clean_tgt, "windowactivate"], env=self.env, capture_output=True, text=True)
            if res.returncode == 0:
                return {"success": True, "action": "switch", "message": f"Switched to {clean_tgt}."}
            return {"success": False, "error": f"Window '{clean_tgt}' was not found."}

        elif act in ["maximize"]:
            subprocess.run(["wmctrl", "-r", ":ACTIVE:", "-b", "add,maximized_vert,maximized_horz"], env=self.env, check=False)
            return {"success": True, "action": "maximize", "message": "Maximized active window."}

        elif act in ["minimize"]:
            subprocess.run(["xdotool", "getactivewindow", "windowminimize"], env=self.env, check=False)
            return {"success": True, "action": "minimize", "message": "Minimized active window."}

        elif act in ["fullscreen", "full_screen"]:
            subprocess.run(["xdotool", "key", "F11"], env=self.env, check=False)
            return {"success": True, "action": "fullscreen", "message": "Toggled full screen."}

        elif act in ["new_tab"]:
            subprocess.run(["xdotool", "key", "ctrl+t"], env=self.env, check=False)
            return {"success": True, "action": "new_tab", "message": "Opened new browser tab."}

        elif act in ["close_tab"]:
            subprocess.run(["xdotool", "key", "ctrl+w"], env=self.env, check=False)
            return {"success": True, "action": "close_tab", "message": "Closed active tab."}

        return {"success": False, "error": f"Unknown window action '{action}'."}

    # ==========================================
    # WEB SEARCH & SYSTEM TELEMETRY
    # ==========================================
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
