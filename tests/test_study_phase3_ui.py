"""Headless Chrome CDP end-to-end QA suite for ULTRON Study Space (Phase 3 UI).

Runs against an isolated HTTPS Uvicorn instance (temporary SQLite DB + temporary
background directory; never modifies data/ultron_memory.db or data/study_backgrounds/).
Tests:
  1. Companion Hub (/) single navigation link -> Study Space (/study) & back link
  2. Dual Countdown/Pomodoro & Stopwatch tab independence + live secondary pill
  3. Custom cycle preset persistence across 1s WebSocket broadcasts
  4. Full page reload persistence for BOTH active timers + laps + tab selection
  5. Browser Fullscreen API, denied-Fullscreen CSS fallback (.immersive-fallback), F/Esc/Space shortcuts
  6. Custom PNG upload -> client blob preview -> Apply & Save -> reload persistence -> Reset & Delete
  7. Ambient Web Audio Rain/Fireplace/Brown soundscape (explicit user-gesture activation only)
  8. Mobile 390x844 responsiveness + direct LAN HTTPS access without 6-digit PIN
"""

import asyncio
import base64
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from unittest.mock import patch

import cv2
import numpy as np
import uvicorn
import websockets

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def detect_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return ""


def make_test_png(path: str, width: int = 800, height: int = 600) -> str:
    img = np.zeros((height, width, 3), dtype=np.uint8)
    for y in range(height):
        img[y, :, 0] = int(20 + 40 * (y / height))
        img[y, :, 1] = int(35 + 60 * (y / height))
        img[y, :, 2] = int(75 + 90 * (y / height))
    cv2.putText(img, "ULTRON STUDY SPACE TEST", (90, height // 2), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (217, 155, 67), 3)
    ok = cv2.imwrite(path, img)
    assert ok, "Failed to encode synthetic PNG"
    return path


class CDPClient:
    def __init__(self, ws_url: str):
        self.ws_url = ws_url
        self.ws = None
        self._id = 0
        self._pending = {}
        self.console_errors = []
        self.exceptions = []
        self.http_errors = []
        self._recv_task = None

    async def connect(self):
        self.ws = await websockets.connect(self.ws_url, max_size=16 * 1024 * 1024)
        self._recv_task = asyncio.create_task(self._reader())

    async def close(self):
        if self._recv_task:
            self._recv_task.cancel()
            try:
                await self._recv_task
            except BaseException:
                pass
        if self.ws:
            await self.ws.close()

    async def _reader(self):
        async for raw in self.ws:
            msg = json.loads(raw)
            if "id" in msg:
                fut = self._pending.pop(msg["id"], None)
                if fut and not fut.done():
                    fut.set_result(msg)
            else:
                method = msg.get("method", "")
                params = msg.get("params", {})
                if method == "Runtime.exceptionThrown":
                    self.exceptions.append(params.get("exceptionDetails", {}).get("text", str(params)))
                elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
                    args_txt = " ".join(str(a.get("value", a.get("description", ""))) for a in params.get("args", []))
                    self.console_errors.append(args_txt)
                elif method == "Network.responseReceived":
                    resp = params.get("response", {})
                    url_str = str(resp.get("url", ""))
                    if int(resp.get("status", 200)) >= 400 and not url_str.endswith("/favicon.ico"):
                        self.http_errors.append(f"{resp.get('status')} {url_str}")

    async def call(self, method: str, params=None):
        self._id += 1
        cid = self._id
        fut = asyncio.get_running_loop().create_future()
        self._pending[cid] = fut
        await self.ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
        res = await asyncio.wait_for(fut, timeout=15)
        if "error" in res:
            raise RuntimeError(f"CDP {method} failed: {res['error']}")
        return res.get("result", {})

    async def eval(self, expr: str):
        res = await self.call(
            "Runtime.evaluate",
            {"expression": expr, "awaitPromise": True, "returnByValue": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    async def screenshot(self, path: str):
        res = await self.call("Page.captureScreenshot", {"format": "png"})
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(base64.b64decode(res["data"]))


def start_isolated_study_server(port: int, db_path: str, bg_dir: str, lan_ip: str = ""):
    import server
    from memory.db import MemoryDB

    temp_db = MemoryDB(db_path=db_path)
    server.db = temp_db
    server.study_repo.db = temp_db
    server.study_repo.apply_migrations()
    server.brain.study_engine.db = temp_db
    server.study_gamification.repo.db = temp_db
    server.study_bg_manager.storage_dir = Path(bg_dir).resolve()
    server.study_bg_manager.storage_dir.mkdir(parents=True, exist_ok=True)

    mm = server.brain.mode_manager
    with mm.lock:
        mm._countdown = mm._default_countdown_slot()
        mm._stopwatch = mm._default_stopwatch_slot()

    from config import SSL_CERT_PATH, SSL_KEY_PATH

    allowed_hosts = {"127.0.0.1", "localhost"}
    if lan_ip:
        allowed_hosts.add(lan_ip)

    patch_lan = patch.object(server, "ALLOW_LAN_ACCESS", True)
    patch_hosts = patch.object(server, "_get_allowed_hostnames", return_value=allowed_hosts)
    patch_lan.start()
    patch_hosts.start()

    cfg = uvicorn.Config(
        server.app,
        host="0.0.0.0" if lan_ip else "127.0.0.1",
        port=port,
        ssl_keyfile=str(SSL_KEY_PATH),
        ssl_certfile=str(SSL_CERT_PATH),
        log_level="warning",
    )
    uv_server = uvicorn.Server(cfg)
    th = threading.Thread(target=uv_server.run, daemon=True)
    th.start()

    ctx = ssl._create_unverified_context()
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"https://127.0.0.1:{port}/", context=ctx, timeout=1) as r:
                if r.status == 200:
                    return uv_server, th, _server_mod_ref(server), [patch_lan, patch_hosts]
        except Exception:
            time.sleep(0.15)
    patch_lan.stop()
    patch_hosts.stop()
    raise RuntimeError("Isolated Study HTTPS server failed to start")


def _server_mod_ref(mod):
    return mod


async def run_phase3_e2e(screenshots_dir: str):
    tmp_dir = tempfile.mkdtemp(prefix="ultron_study_p3_e2e_")
    chrome_profile = os.path.join(tmp_dir, "chrome-profile")
    bg_dir = os.path.join(tmp_dir, "study_backgrounds")
    db_path = os.path.join(tmp_dir, "p3_e2e.db")
    png_path = os.path.join(tmp_dir, "custom_academia.png")
    os.makedirs(chrome_profile, exist_ok=True)
    make_test_png(png_path)

    lan_ip = detect_lan_ip()
    srv_port = find_free_port()
    cdp_port = find_free_port()
    uv_server, srv_thread, _server_mod, patches = start_isolated_study_server(srv_port, db_path, bg_dir, lan_ip=lan_ip)
    chrome_proc = None
    cdp = None

    try:
        chrome_proc = subprocess.Popen(
            [
                "google-chrome",
                "--headless=new",
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={chrome_profile}",
                "--ignore-certificate-errors",
                "--autoplay-policy=no-user-gesture-required",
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
        assert ws_url, "Chrome CDP did not initialize"

        cdp = CDPClient(ws_url)
        await cdp.connect()
        await cdp.call("Page.enable")
        await cdp.call("Runtime.enable")
        await cdp.call("Network.enable")
        await cdp.call("DOM.enable")
        await cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 1280, "height": 900, "deviceScaleFactor": 1, "mobile": False
        })

        # -------------------------------------------------------
        # 1. Companion Hub (/) preserves core UI & links to /study
        # -------------------------------------------------------
        await cdp.call("Page.navigate", {"url": f"https://127.0.0.1:{srv_port}/"})
        for _ in range(40):
            if await cdp.eval("document.readyState === 'complete' && !!document.getElementById('study-space-nav-link')"):
                break
            await asyncio.sleep(0.15)
        has_nav = await cdp.eval("document.getElementById('study-space-nav-link')?.getAttribute('href')")
        has_orb = await cdp.eval("!!document.getElementById('orb-voice-btn')")
        assert has_nav == "/study" and has_orb, f"Companion Hub nav check failed: nav={has_nav}, orb={has_orb}"

        await cdp.eval("document.getElementById('study-space-nav-link').click()")
        for _ in range(40):
            ok = await cdp.eval(
                "window.location.pathname === '/study' && document.getElementById('study-ws-label')?.textContent === 'Online'"
            )
            if ok:
                break
            await asyncio.sleep(0.15)
        assert await cdp.eval("window.location.pathname === '/study'"), "Failed to navigate to /study"
        assert await cdp.eval("document.getElementById('study-ws-label')?.textContent === 'Online'"), "Study WebSocket did not reach Online"
        overflow_desktop = await cdp.eval("document.documentElement.scrollWidth > window.innerWidth")
        assert not overflow_desktop, "Desktop 1280x900 horizontal overflow detected"
        await cdp.screenshot(os.path.join(screenshots_dir, "study-01-desktop-dark-academia.png"))

        # -------------------------------------------------------
        # 2. Custom Cycle Stability, Dual Independent Timers & Reload Persistence
        # -------------------------------------------------------
        await cdp.eval("document.querySelector('[data-preset=\"custom\"]').click()")
        await asyncio.sleep(1.35)  # Crosses 1s server study_timer_update WS tick!
        custom_visible = await cdp.eval("!document.getElementById('custom-cycle-panel').classList.contains('hidden')")
        assert custom_visible, "Custom Duration panel collapsed during WebSocket broadcast!"

        # Switch back to Pomodoro 25/5 and start Countdown
        await cdp.eval("document.querySelector('[data-preset=\"pomodoro_25_5\"]').click()")
        await cdp.eval("document.getElementById('session-subject-input').value = 'Thermodynamics'")
        await cdp.eval("document.getElementById('btn-timer-primary').click()")
        for _ in range(25):
            if await cdp.eval("document.getElementById('btn-primary-label').textContent === 'Pause'"):
                break
            await asyncio.sleep(0.1)
        assert await cdp.eval("document.getElementById('btn-primary-label').textContent === 'Pause'"), "Countdown failed to start"

        # Switch to Stopwatch tab -> verify secondary Countdown pill stays visible & ticking
        await cdp.eval("document.getElementById('tab-stopwatch').click()")
        sec_pill = await cdp.eval("(!document.getElementById('secondary-timer-pill').classList.contains('hidden')) ? document.getElementById('secondary-timer-pill').textContent : ''")
        assert ("Pomodoro" in sec_pill or "Countdown" in sec_pill) and "running" in sec_pill, (
            f"Expected active Countdown/Pomodoro pill when on Stopwatch tab, got: {sec_pill!r}"
        )

        # Start Stopwatch & record a Lap after >1s
        await cdp.eval("document.getElementById('btn-timer-primary').click()")
        for _ in range(25):
            if await cdp.eval("!document.getElementById('btn-timer-lap').classList.contains('hidden')"):
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(1.2)
        await cdp.eval("document.getElementById('btn-timer-lap').click()")
        for _ in range(25):
            if await cdp.eval("document.querySelectorAll('#stopwatch-laps-list .lap-row').length >= 1"):
                break
            await asyncio.sleep(0.1)
        assert await cdp.eval("document.querySelectorAll('#stopwatch-laps-list .lap-row').length >= 1"), "Lap row did not appear"

        # Full page reload -> BOTH timers + Lap + active tab MUST persist seamlessly!
        await cdp.eval("window.__beforeReload = true")
        await cdp.call("Page.reload")
        for _ in range(50):
            ok = await cdp.eval(
                "!window.__beforeReload && Boolean(window.__ultronStudy) "
                "&& document.getElementById('study-ws-label')?.textContent === 'Online' "
                "&& document.querySelectorAll('#stopwatch-laps-list .lap-row').length >= 1"
            )
            if ok:
                break
            await asyncio.sleep(0.15)
        sw_clock = await cdp.eval("document.getElementById('study-clock-display').textContent")
        sec_after = await cdp.eval("document.getElementById('secondary-timer-pill').textContent")
        assert sw_clock != "00:00", f"Stopwatch did not survive reload: {sw_clock}"
        assert ("Pomodoro" in sec_after or "Countdown" in sec_after) and "running" in sec_after, (
            f"Countdown did not survive reload: {sec_after!r}"
        )

        # -------------------------------------------------------
        # 3. Fullscreen API + Denied CSS Fallback + Keyboard Shortcuts (F, Esc, Space)
        # -------------------------------------------------------
        # First force denied requestFullscreen to verify CSS fallback directly
        await cdp.eval("Element.prototype.requestFullscreen = () => Promise.reject(new DOMException('Denied in test', 'NotAllowedError'));")
        await cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "f", "code": "KeyF"})
        await asyncio.sleep(0.25)
        in_fallback = await cdp.eval("document.getElementById('focus-room-stage').classList.contains('immersive-fallback')")
        exit_visible = await cdp.eval("getComputedStyle(document.getElementById('exit-fullscreen-btn')).display !== 'none'")
        assert in_fallback and exit_visible, f"CSS fallback failed: in_fallback={in_fallback}, exit_visible={exit_visible}"
        await cdp.screenshot(os.path.join(screenshots_dir, "study-02-fullscreen-stopwatch.png"))

        # Esc exits fallback cleanly
        await cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape"})
        await asyncio.sleep(0.2)
        still_fallback = await cdp.eval("document.getElementById('focus-room-stage').classList.contains('immersive-fallback')")
        assert not still_fallback, "Escape did not exit .immersive-fallback"

        # Space toggles Pause while focused outside inputs, and does NOT hijack inside input
        await cdp.eval("document.activeElement && document.activeElement.blur && document.activeElement.blur()")
        await cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": " ", "code": "Space", "windowsVirtualKeyCode": 32})
        await cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": " ", "code": "Space", "windowsVirtualKeyCode": 32})
        for _ in range(25):
            if await cdp.eval("document.getElementById('btn-primary-label').textContent === 'Resume'"):
                break
            await asyncio.sleep(0.1)
        lbl_after_space = await cdp.eval("document.getElementById('btn-primary-label').textContent")
        assert lbl_after_space == "Resume", f"Space did not pause running stopwatch (got {lbl_after_space})"

        await cdp.eval("document.getElementById('session-subject-input').focus()")
        await cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": " ", "code": "Space", "windowsVirtualKeyCode": 32})
        await cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": " ", "code": "Space", "windowsVirtualKeyCode": 32})
        await asyncio.sleep(0.25)
        assert await cdp.eval("document.getElementById('btn-primary-label').textContent === 'Resume'"), "Space inside input wrongly toggled timer!"
        await cdp.eval("document.getElementById('session-subject-input').blur()")

        # Resume stopwatch briefly to pass >= 5s total elapsed & commit session -> check Today's Merged Study updates!
        await cdp.eval("document.getElementById('btn-timer-primary').click()")
        await asyncio.sleep(4.2)
        commit_visible = await cdp.eval("!document.getElementById('btn-timer-commit').classList.contains('hidden')")
        assert commit_visible, "Finish & Log button did not appear after >=5s stopwatch elapsed"
        await cdp.eval("document.getElementById('btn-timer-commit').click()")
        for _ in range(25):
            if await cdp.eval("document.getElementById('study-clock-display').textContent === '00:00'"):
                break
            await asyncio.sleep(0.1)

        # Also test Countdown skip phase & reset
        await cdp.eval("document.getElementById('tab-countdown').click()")
        await cdp.eval("document.getElementById('btn-timer-skip').click()")
        for _ in range(25):
            if "Break" in (await cdp.eval("document.getElementById('timer-phase-heading').textContent") or ""):
                break
            await asyncio.sleep(0.1)
        phase_txt = await cdp.eval("document.getElementById('timer-phase-heading').textContent")
        assert "Break" in phase_txt, (
            f"Expected Break phase after Skip Phase, got {phase_txt!r}; "
            f"toast={await cdp.eval('document.getElementById(\"study-toast\").textContent')!r}; "
            f"http_errors={cdp.http_errors}"
        )
        await cdp.eval("document.getElementById('btn-timer-reset').click()")
        await asyncio.sleep(0.25)

        # -------------------------------------------------------
        # 4. Custom Background Upload, Live Client Preview, Sliders, Reload Persistence & Reset
        # -------------------------------------------------------
        doc_root = await cdp.call("DOM.getDocument", {"depth": -1})
        node_res = await cdp.call("DOM.querySelector", {"nodeId": doc_root["root"]["nodeId"], "selector": "#bg-file-input"})
        await cdp.call("DOM.setFileInputFiles", {"nodeId": node_res["nodeId"], "files": [png_path]})
        await asyncio.sleep(0.35)

        preview_state = await cdp.eval(
            "({ barVisible: !document.getElementById('bg-preview-bar').classList.contains('hidden'), "
            "bgStyle: document.getElementById('bg-image-layer').style.backgroundImage, "
            "badgeVisible: !document.getElementById('preview-mode-badge').classList.contains('hidden') })"
        )
        assert preview_state["barVisible"] and preview_state["badgeVisible"], f"Preview bar/badge missing: {preview_state}"
        assert "blob:" in preview_state["bgStyle"], f"Expected local blob: live preview before upload, got: {preview_state}"

        # Adjust personalization controls BEFORE Apply & Save (brightness slider uses 20..120%)
        await cdp.eval("""(() => {
            const b = document.getElementById('ctrl-bg-brightness'); b.value = '90'; b.dispatchEvent(new Event('input'));
            const f = document.getElementById('ctrl-bg-fit'); f.value = 'contain'; f.dispatchEvent(new Event('change'));
        })()""")
        await cdp.screenshot(os.path.join(screenshots_dir, "study-03-custom-bg-preview.png"))

        await cdp.eval("document.getElementById('bg-preview-apply-btn').click()")
        for _ in range(30):
            saved = await cdp.eval(
                "document.getElementById('bg-preview-bar').classList.contains('hidden') && document.querySelectorAll('.bg-delete-btn').length === 1"
            )
            if saved:
                break
            await asyncio.sleep(0.15)
        assert await cdp.eval("document.querySelectorAll('.bg-delete-btn').length === 1"), "Uploaded background thumbnail card not rendered"

        # Reload and assert uploaded background + sliders persist
        await cdp.eval("window.__beforeReload = true")
        await cdp.call("Page.reload")
        for _ in range(50):
            if await cdp.eval(
                "!window.__beforeReload && Boolean(window.__ultronStudy) "
                "&& document.getElementById('study-ws-label')?.textContent === 'Online' "
                "&& document.querySelectorAll('.bg-delete-btn').length === 1 "
                "&& document.querySelector('.bg-thumb-img')?.complete "
                "&& document.querySelector('.bg-thumb-img')?.naturalWidth > 0 "
                "&& document.getElementById('bg-image-layer').style.backgroundImage.includes('blob:')"
            ):
                break
            await asyncio.sleep(0.15)
        persisted_prefs = await cdp.eval(
            "({ fit: document.getElementById('ctrl-bg-fit').value, bright: document.getElementById('ctrl-bg-brightness').value })"
        )
        assert persisted_prefs["fit"] == "contain" and float(persisted_prefs["bright"]) == 90.0, f"Prefs lost on reload: {persisted_prefs}"

        # Delete custom background and Reset Default
        await cdp.eval("document.querySelector('.bg-delete-btn').click()")
        for _ in range(30):
            if await cdp.eval("document.querySelectorAll('.bg-delete-btn').length === 0"):
                break
            await asyncio.sleep(0.1)
        await cdp.eval("document.getElementById('bg-reset-btn').click()")
        for _ in range(30):
            if await cdp.eval("document.getElementById('ctrl-bg-fit').value === 'cover'"):
                break
            await asyncio.sleep(0.1)
        reset_fit = await cdp.eval("document.getElementById('ctrl-bg-fit').value")
        assert reset_fit == "cover", f"Reset default did not restore bg_fit=cover: {reset_fit}"

        # -------------------------------------------------------
        # 5. Ambient Soundscape (Explicit User Gesture Only)
        # -------------------------------------------------------
        init_amb = await cdp.eval("document.getElementById('ambient-status-label').textContent")
        assert "Muted" in init_amb, f"Ambient sound should start muted: {init_amb}"
        await cdp.eval("document.querySelector('[data-sound=\"rain\"]').click()")
        await asyncio.sleep(0.25)
        rain_amb = await cdp.eval("document.getElementById('ambient-status-label').textContent")
        assert "Playing: rain" in rain_amb, f"Ambient rain failed to activate: {rain_amb}"
        await cdp.eval("document.querySelector('[data-sound=\"none\"]').click()")
        await asyncio.sleep(0.2)

        # -------------------------------------------------------
        # 6. Mobile 390x844 Layout + Direct LAN Access Without PIN
        # -------------------------------------------------------
        target_host = lan_ip or "127.0.0.1"
        await cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True
        })
        await cdp.call("Page.navigate", {"url": f"https://{target_host}:{srv_port}/study"})
        for _ in range(40):
            if await cdp.eval("document.getElementById('study-ws-label')?.textContent === 'Online' && document.getElementById('study-clock-display')?.textContent"):
                break
            await asyncio.sleep(0.15)
        mobile_check = await cdp.eval(
            "({ overflow: document.documentElement.scrollWidth > window.innerWidth, "
            "ws: document.getElementById('study-ws-label').textContent, "
            "hasClock: !!document.getElementById('study-clock-display').textContent, "
            "noPin: !document.body.innerText.includes('Pairing PIN') })"
        )
        assert not mobile_check["overflow"], f"Mobile 390x844 overflow detected: {mobile_check}"
        assert mobile_check["ws"] == "Online" and mobile_check["hasClock"] and mobile_check["noPin"], f"Mobile LAN open check failed: {mobile_check}"
        await cdp.screenshot(os.path.join(screenshots_dir, "study-04-mobile-390x844.png"))

        # Confirm unauthenticated /api/study/dashboard STILL fails with 401 when no cookie is sent
        ctx = ssl._create_unverified_context()
        anon_req = urllib.request.Request(f"https://{target_host}:{srv_port}/api/study/dashboard")
        try:
            urllib.request.urlopen(anon_req, context=ctx, timeout=3)
            raise AssertionError("Unauthenticated /api/study/dashboard unexpectedly succeeded!")
        except urllib.error.HTTPError as he:
            assert he.code == 401, f"Expected 401 on unauthenticated API call, got {he.code}"

        assert not cdp.exceptions, f"Browser JS exceptions recorded: {cdp.exceptions}"
        assert not cdp.console_errors, f"Browser console errors recorded: {cdp.console_errors}"
        assert not cdp.http_errors, f"Unexpected HTTP >= 400 responses: {cdp.http_errors}"

        return {
            "lan_host_tested": f"https://{target_host}:{srv_port}/study",
            "desktop_overflow": overflow_desktop,
            "mobile_overflow": mobile_check["overflow"],
            "stopwatch_after_reload": sw_clock,
            "console_errors": len(cdp.console_errors),
            "http_errors": len(cdp.http_errors),
        }
    finally:
        if cdp:
            await cdp.close()
        if chrome_proc:
            chrome_proc.terminate()
            try:
                chrome_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                chrome_proc.kill()
        uv_server.should_exit = True
        srv_thread.join(timeout=5)
        for p in patches:
            p.stop()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    out_dir = "/home/sumit/.gemini/antigravity/brain/7bdedd2f-85e9-4dc0-8e2e-2c50f295a4da/qa-audit/screenshots"
    metrics = asyncio.run(run_phase3_e2e(out_dir))
    print("PHASE3_E2E_PASS", json.dumps(metrics))
