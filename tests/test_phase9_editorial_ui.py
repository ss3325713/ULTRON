"""Phase 9 Editorial Modular Workspace — End-to-End Browser Verification."""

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
from pathlib import Path
from unittest.mock import patch

import uvicorn
import websockets

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _CDPClient:
    def __init__(self, ws_url: str):
        self.ws_url = ws_url
        self.ws = None
        self._seq = 0
        self._pending = {}
        self.console_errors = []
        self._reader_task = None

    async def connect(self):
        self.ws = await websockets.connect(self.ws_url, max_size=8_000_000)
        self._reader_task = asyncio.create_task(self._reader())
        await self.call("Runtime.enable")
        await self.call("Page.enable")
        await self.call("Emulation.setDeviceMetricsOverride", {
            "width": 1366, "height": 860, "deviceScaleFactor": 1, "mobile": False
        })

    async def _reader(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if "id" in msg and msg["id"] in self._pending:
                    fut = self._pending.pop(msg["id"])
                    if not fut.done():
                        fut.set_result(msg)
                elif msg.get("method") == "Runtime.exceptionThrown":
                    self.console_errors.append(msg.get("params"))
        except Exception:
            pass

    async def call(self, method: str, params: dict | None = None):
        self._seq += 1
        cid = self._seq
        fut = asyncio.get_running_loop().create_future()
        self._pending[cid] = fut
        await self.ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
        res = await asyncio.wait_for(fut, timeout=15)
        if "error" in res:
            raise RuntimeError(res["error"])
        return res.get("result", {})

    async def eval(self, expr: str):
        res = await self.call("Runtime.evaluate", {
            "expression": expr, "awaitPromise": True, "returnByValue": True
        })
        if "exceptionDetails" in res:
            raise RuntimeError(res["exceptionDetails"])
        return res.get("result", {}).get("value")

    async def close(self):
        if self._reader_task:
            self._reader_task.cancel()
        if self.ws:
            await self.ws.close()


async def run_phase9_e2e() -> dict:
    from memory.db import MemoryDB
    from study.repository import StudyRepository
    import server as srv_mod

    tmp_dir = Path(tempfile.mkdtemp(prefix="ultron_p9_"))
    tmp_db = MemoryDB(db_path=tmp_dir / "p9.db", database_url="")
    tmp_repo = StudyRepository(db=tmp_db, auto_migrate=True)

    patches = [
        patch.object(srv_mod, "db", tmp_db),
        patch.object(srv_mod, "study_repo", tmp_repo),
        patch.object(srv_mod.brain, "db", tmp_db),
        patch.object(srv_mod.brain.mode_manager, "study_repo", tmp_repo),
        patch.object(srv_mod.brain.mode_manager, "stop", lambda: None),
        patch.object(srv_mod.unified_dashboard, "repo", tmp_repo),
        patch.object(srv_mod.knowledge_library, "repo", tmp_repo),
        patch.object(srv_mod.youtube_service, "repo", tmp_repo),
        patch.object(srv_mod.youtube_service, "fetch_video_metadata", lambda vid, url: {
            "title": "Phase 9 E2E Mock Lecture",
            "channel_title": "ULTRON Test Channel",
            "description": "00:00 Intro\n01:00 Core Law",
            "thumbnail_url": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            "duration_sec": 300,
            "embed_allowed": True,
            "availability_status": "available",
            "chapters": [{"timestamp_sec": 0, "title": "Intro"}, {"timestamp_sec": 60, "title": "Core Law"}],
            "transcript_text": "",
            "transcript_status": "unavailable",
        }),
    ]
    for p in patches:
        p.start()

    port = _find_free_port()
    cdp_port = _find_free_port()
    config = uvicorn.Config(srv_mod.app, host="127.0.0.1", port=port, log_level="warning")
    uv_server = uvicorn.Server(config)
    srv_thread = threading.Thread(target=uv_server.run, daemon=True)
    srv_thread.start()

    for _ in range(50):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                break
        except OSError:
            await asyncio.sleep(0.1)

    chrome_proc = subprocess.Popen(
        [
            "google-chrome", "--headless", "--disable-gpu", "--no-sandbox",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={tmp_dir / 'chrome'}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    cdp = None
    try:
        ws_url = None
        import urllib.request
        for _ in range(40):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json", timeout=0.5) as r:
                    targets = json.loads(r.read().decode())
                    pages = [t for t in targets if t.get("type") == "page"]
                    if pages:
                        ws_url = pages[0]["webSocketDebuggerUrl"]
                        break
            except Exception:
                await asyncio.sleep(0.1)
        assert ws_url, "Chrome CDP did not start"

        cdp = _CDPClient(ws_url)
        await cdp.connect()

        # 1. Verify Main ULTRON (/) Editorial Modular Shell
        await cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/"})
        for _ in range(60):
            if await cdp.eval("document.readyState === 'complete' && !!document.querySelector('.emw-rail')"):
                break
            await asyncio.sleep(0.15)
        await asyncio.sleep(0.5)

        main_ok = await cdp.eval("""({
            hasShell: !!document.querySelector('.emw-shell'),
            hasRail: !!document.querySelector('.emw-rail'),
            hasResizer: !!document.getElementById('emw-resizer'),
            hasInspector: !!document.querySelector('.emw-inspector'),
            overflow: document.documentElement.scrollWidth > window.innerWidth,
        })""")
        assert main_ok["hasShell"] and main_ok["hasRail"] and main_ok["hasResizer"] and main_ok["hasInspector"]
        assert not main_ok["overflow"], "Desktop overflow on /"

        # 2. Customize Workspace persistence (Accent + Density + Reset)
        await cdp.eval("document.getElementById('emw-customize-btn').click()")
        await cdp.eval("""(() => {
            const acc = document.getElementById('emw-accent-select');
            acc.value = 'sage'; acc.dispatchEvent(new Event('change'));
            const den = document.getElementById('emw-density-select');
            den.value = 'compact'; den.dispatchEvent(new Event('change'));
        })()""")
        await cdp.call("Page.reload", {})
        await asyncio.sleep(0.4)
        for _ in range(50):
            if await cdp.eval("document.readyState === 'complete' && !!document.documentElement.getAttribute('data-emw-accent')"):
                break
            await asyncio.sleep(0.15)
        persisted = await cdp.eval("""({
            accent: document.documentElement.getAttribute('data-emw-accent'),
            density: document.documentElement.getAttribute('data-emw-density'),
            lsAccent: localStorage.getItem('emw_accent'),
            errors: window.__p9_errors || []
        })""")
        assert len(cdp.console_errors) == 0, f"Console errors: {cdp.console_errors}"
        assert persisted["accent"] == "sage", persisted
        assert persisted["density"] == "compact", persisted

        # Reset layout
        await cdp.eval("document.getElementById('emw-customize-btn').click()")
        await cdp.eval("document.getElementById('emw-reset-layout-btn').click()")
        reset_vals = await cdp.eval("document.documentElement.getAttribute('data-emw-accent')")
        assert reset_vals == "gold"

        # 3. Command Palette opens, filters, and supports ArrowDown/Enter
        await cdp.eval("document.getElementById('emw-cmdk-btn').click()")
        cmdk_open = await cdp.eval("!document.getElementById('emw-cmdk-modal').classList.contains('hidden')")
        assert cmdk_open
        await cdp.eval("document.getElementById('emw-cmdk-input').value = 'youtube'; document.getElementById('emw-cmdk-input').dispatchEvent(new Event('input'));")
        cmdk_hits = await cdp.eval("document.querySelectorAll('#emw-cmdk-list .emw-cmdk-item').length")
        assert cmdk_hits >= 1
        await cdp.eval("document.getElementById('emw-cmdk-input').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")

        # 3b. Direct Mode Switcher API (/api/mode) without polluting chat
        for _ in range(30):
            if await cdp.eval("document.querySelectorAll('#messages-container > .emw-msg').length >= 1"):
                break
            await asyncio.sleep(0.1)
        msg_count_before = await cdp.eval("document.querySelectorAll('#messages-container > .emw-msg').length")
        await cdp.eval("document.querySelector('[data-mode-btn=\"coding\"]').click()")
        mode_pill_txt = ""
        for _ in range(30):
            mode_pill_txt = await cdp.eval("document.getElementById('mode-pill').textContent")
            if "CODING" in (mode_pill_txt or ""):
                break
            await asyncio.sleep(0.1)
        assert "CODING" in mode_pill_txt, mode_pill_txt
        msg_count_after = await cdp.eval("document.querySelectorAll('#messages-container > .emw-msg').length")
        assert msg_count_after == msg_count_before, f"Mode toggle changed message count: {msg_count_before} -> {msg_count_after}"
        await cdp.eval("document.querySelector('[data-mode-btn=\"normal\"]').click()")
        for _ in range(20):
            if "ASSISTANT" in (await cdp.eval("document.getElementById('mode-pill').textContent") or ""):
                break
            await asyncio.sleep(0.1)

        # 3c. Long Conversation Independent Scrolling + Smart Scroll + Jump to Latest
        scroll_check = await cdp.eval("""(() => {
            const mc = document.getElementById('messages-container');
            for (let i = 0; i < 36; i++) {
                appendMessage(i % 2 === 0 ? 'user' : 'ultron',
                    `Message #${i}: ` + 'Detailed explanation '.repeat(8) + '```\\n' + 'x'.repeat(160) + '\\n```');
            }
            const docOverflowY = document.documentElement.scrollHeight > window.innerHeight + 2;
            const docOverflowX = document.documentElement.scrollWidth > window.innerWidth;
            const mcScrollable = mc.scrollHeight > mc.clientHeight + 100;
            const composerRect = document.getElementById('text-input-bar').getBoundingClientRect();
            const composerPinned = composerRect.bottom <= window.innerHeight + 2 && composerRect.top > 200;

            // User scrolls up to read older messages
            mc.scrollTop = 0;
            mc.dispatchEvent(new Event('scroll'));
            const jumpVisible = !document.getElementById('emw-jump-latest-btn').classList.contains('hidden');

            // Append streaming chunk while user is scrolled up -> must NOT yank user back to bottom
            const row = createStreamingUltronBubble();
            updateStreamingBubble(row, 'New incoming streaming answer while user reads history...');
            const stayedAtTop = mc.scrollTop < 60;

            return { docOverflowY, docOverflowX, mcScrollable, composerPinned, jumpVisible, stayedAtTop };
        })()""")
        assert not scroll_check["docOverflowY"], f"Page extended vertically: {scroll_check}"
        assert not scroll_check["docOverflowX"], f"Horizontal overflow on long msg: {scroll_check}"
        assert scroll_check["mcScrollable"], "Messages container must scroll independently"
        assert scroll_check["composerPinned"], "Composer must stay pinned at bottom"
        assert scroll_check["jumpVisible"], "Jump to Latest button did not appear when scrolled up"
        assert scroll_check["stayedAtTop"], "Streaming update yanked scrolled-up user back to bottom"

        # Click Jump to Latest -> smooth scroll finishes back to bottom and hides button
        await cdp.eval("document.getElementById('emw-jump-latest-btn').click()")
        await asyncio.sleep(0.55)
        jumped = await cdp.eval("""(() => {
            const mc = document.getElementById('messages-container');
            return {
                atBottom: (mc.scrollHeight - mc.scrollTop - mc.clientHeight) < 80,
                jumpHidden: document.getElementById('emw-jump-latest-btn').classList.contains('hidden'),
            };
        })()""")
        assert jumped["atBottom"], f"Jump to Latest did not return to bottom: {jumped}"
        assert jumped["jumpHidden"], "Jump to Latest button did not hide at bottom"

        # 3d. Futuristic Audio Wave 6 States
        wave_states = await cdp.eval("""(() => {
            const out = {};
            setVoiceState('LISTENING', 'test'); out.listening = document.getElementById('emw-wave-state-badge').textContent;
            setVoiceState('PROCESSING', 'test'); out.processing = document.getElementById('emw-wave-state-badge').textContent;
            setVoiceState('RESPONDING', 'test'); out.speaking = document.getElementById('emw-wave-state-badge').textContent;
            toggleVoiceMute(); out.muted = document.getElementById('emw-wave-state-badge').textContent;
            toggleVoiceMute();
            setVoiceState('ERROR', 'test'); out.error = document.getElementById('emw-wave-state-badge').textContent;
            setVoiceState('IDLE', 'test'); out.idle = document.getElementById('emw-wave-state-badge').textContent;
            return out;
        })()""")
        assert wave_states == {
            "listening": "LISTENING",
            "processing": "PROCESSING",
            "speaking": "SPEAKING",
            "muted": "MUTED",
            "error": "ERROR",
            "idle": "IDLE",
        }, wave_states

        # 4. Verify Study Space (/study) Editorial Shell & All 12 Rail Tabs
        await cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/study"})
        for _ in range(60):
            if await cdp.eval("document.readyState === 'complete' && !!document.getElementById('emw-study-page-title')"):
                break
            await asyncio.sleep(0.15)
        await asyncio.sleep(0.5)

        for tab in ("subjects", "academic", "tasks", "planner", "notes", "flashcards", "library", "assessments", "mentor", "analytics", "focus", "videos"):
            await cdp.eval(f"document.querySelector('[data-desk-tab=\"{tab}\"]').click()")
            vis = await cdp.eval(f"!document.getElementById('desk-pane-{tab}').classList.contains('hidden')")
            assert vis, f"Tab {tab} did not become visible"

        yt_ui = await cdp.eval("""({
            hasHost: !!document.getElementById('yt-player-host'),
            hasWatched: !!document.getElementById('yt-watched-badge'),
            hasAvail: !!document.getElementById('yt-availability-badge'),
            hasNewTopic: !!document.getElementById('yt-new-topic-input'),
            openExtHiddenInitially: document.getElementById('yt-open-external').classList.contains('hidden'),
        })""")
        assert all(yt_ui.values()), f"YouTube UI elements check failed: {yt_ui}"

        # 4b. Test Add Video, Layout Switching, Zero-Reload Mini Player Across Tabs, Unified Notes, and Main ULTRON Handoff
        await cdp.eval("""(async () => {
            const resp = await fetch('/api/study/youtube', {
                method: 'POST',
                credentials: 'same-origin',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({url: 'https://www.youtube.com/watch?v=Phase9E2eVd'})
            });
            const d = await resp.json();
            if (d.video && window.__ultronOpenVideo) {
                await window.__ultronOpenVideo(d.video.id);
            }
            return d.video;
        })()""")
        for _ in range(40):
            settled = await cdp.eval(
                "(document.getElementById('yt-player-host') && document.getElementById('yt-player-host').tagName === 'IFRAME') "
                "|| !document.getElementById('yt-iframe').classList.contains('hidden')"
            )
            if settled:
                break
            await asyncio.sleep(0.15)
        await cdp.eval("""(() => {
            window.__ultronTestHostRef = document.getElementById('yt-player-host');
            window.__ultronTestStageRef = document.getElementById('yt-player-stage');
        })()""")

        # Verify layout switcher persists ('below' and 'theatre') without replacing yt-player-host DOM node
        await cdp.eval("document.querySelector('[data-yt-layout=\"below\"]').click()")
        await asyncio.sleep(0.2)
        layout_ok = await cdp.eval("""({
            isBelow: document.getElementById('yt-workspace-grid').classList.contains('yt-layout-below'),
            sameHostNode: window.__ultronTestHostRef === document.getElementById('yt-player-host'),
            sameStageNode: window.__ultronTestStageRef === document.getElementById('yt-player-stage'),
        })""")
        assert layout_ok["isBelow"] and layout_ok["sameHostNode"] and layout_ok["sameStageNode"], f"Layout check failed: {layout_ok}"

        # Add unified note in Video tab -> verify it appears in Notes & Journal tab while mini-player docks cleanly without reloading
        await cdp.eval("""(async () => {
            document.getElementById('yt-note-ts').value = '42';
            document.getElementById('yt-note-text').value = 'E2E unified lecture note';
            document.getElementById('yt-note-form').dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}));
        })()""")
        await asyncio.sleep(0.45)

        await cdp.eval("document.querySelector('[data-desk-tab=\"notes\"]').click()")
        cross_tab = {}
        for _ in range(30):
            cross_tab = await cdp.eval("""({
                stageMini: document.getElementById('yt-player-stage').classList.contains('yt-stage--mini') || !document.getElementById('yt-player-stage').classList.contains('hidden'),
                sameHostNode: window.__ultronTestHostRef === document.getElementById('yt-player-host'),
                unifiedNotesHasText: (document.getElementById('yt-unified-notes-list').textContent || '').includes('E2E unified lecture note'),
            })""")
            if cross_tab["unifiedNotesHasText"]:
                break
            await asyncio.sleep(0.15)
        assert cross_tab["sameHostNode"], "Switching tabs recreated yt-player-host iframe!"
        assert cross_tab["unifiedNotesHasText"], f"Unified note missing in Notes tab: {cross_tab}"

        # Restore to workspace via Mini Player button or switch back
        await cdp.eval("document.querySelector('[data-desk-tab=\"videos\"]').click()")
        await asyncio.sleep(0.25)

        # Offline sync queue unit check inside browser
        offline_ok = await cdp.eval("""(async () => {
            if (!window.__ultronYouTube || !window.__ultronYouTube.syncQueue) return false;
            const q = window.__ultronYouTube.syncQueue;
            const vid = window.__ultronYouTube.getState().activeVideoId;
            if (!vid) return false;
            await q.enqueue('progress', `/api/study/youtube/${vid}/progress`, 'POST', {
                last_position_sec: 88, watched_delta_sec: 12, duration_sec: 300,
                watch_token: 'e2e-offline-tok-1', segments: [[76, 88]], position_updated_at: Date.now()/1000
            });
            const res = await q.flushQueue();
            return res.flushed >= 1 && (await q.pendingCount()) === 0;
        })()""")
        assert offline_ok, "Browser offline sync queue flush check failed"

        # 4c. Navigate to Main ULTRON (/) -> verify Persistent Mini Player dock hydrates active lecture state
        await cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/"})
        for _ in range(40):
            if await cdp.eval("document.readyState === 'complete' && !document.getElementById('emw-yt-mini-dock').classList.contains('hidden')"):
                break
            await asyncio.sleep(0.15)
        main_mini_visible = await cdp.eval("!document.getElementById('emw-yt-mini-dock').classList.contains('hidden')")
        assert main_mini_visible, "Main ULTRON cross-page mini player dock did not restore lecture"
        # Close mini-player so mobile overflow check tests cleanly back on /study
        await cdp.eval("document.getElementById('emw-yt-mini-close').click()")
        await cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/study"})
        for _ in range(40):
            if await cdp.eval("document.readyState === 'complete' && !!document.getElementById('emw-study-page-title')"):
                break
            await asyncio.sleep(0.15)

        # 5. Mobile 390x844 overflow check
        await cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True
        })
        await asyncio.sleep(0.3)
        mob_overflow = await cdp.eval("document.documentElement.scrollWidth > window.innerWidth")
        assert not mob_overflow, "Mobile overflow on /study"

        assert len(cdp.console_errors) == 0, f"Console errors: {cdp.console_errors}"
        return {"ok": True, "console_errors": len(cdp.console_errors)}
    finally:
        if cdp:
            await cdp.close()
        if chrome_proc:
            chrome_proc.terminate()
            try:
                chrome_proc.wait(timeout=4)
            except Exception:
                chrome_proc.kill()
        uv_server.should_exit = True
        srv_thread.join(timeout=4)
        for p in patches:
            p.stop()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    print("PHASE9_E2E_PASS", json.dumps(asyncio.run(run_phase9_e2e())))
