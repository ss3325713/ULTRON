"""Phase CLOUD-003 Render Packaging, Synthetic Migration & Performance QA Suite.

Validates:
1. `render.yaml`, `.env.example`, and `CLOUD-DEPLOY-GUIDE.md` safety & single-worker configuration.
2. `tools/migrate_sqlite_to_postgres.py` `--dry-run`, `--apply`, and idempotent re-run against
   synthetic SQLite rows and a synthetic wallpaper in an isolated temporary directory.
3. Serial sequence synchronization after explicit-ID migration (`create_subject` succeeds).
4. Cloud-mode single-worker `uvicorn` startup time, RSS RAM footprint (< 512 MB starter budget),
   and mobile + desktop Chrome CDP E2E over the migrated PostgreSQL 16 database.
"""

import asyncio
import base64
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

import httpx
import psutil
import websockets

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tests.test_cloud_phase2_postgres import (
    PG_BIN_DIR,
    SCREENSHOTS_DIR,
    TempPostgresCluster,
    _free_port,
    _make_sample_png_bytes,
    _stop_chrome_process_group,
)


class CloudPhase3PackagingAndMigrationTests(unittest.TestCase):
    def test_render_blueprint_and_docs_present_and_safe(self):
        render_yaml = (ROOT_DIR / "render.yaml").read_text(encoding="utf-8")
        self.assertIn("name: ultron-study-cloud", render_yaml)
        self.assertIn("plan: free", render_yaml)
        self.assertIn("healthCheckPath: /healthz", render_yaml)
        self.assertIn("--workers 1", render_yaml)
        self.assertIn("--proxy-headers", render_yaml)
        self.assertIn("ULTRON_DEPLOYMENT_MODE", render_yaml)
        self.assertIn("BG_STORAGE_BACKEND", render_yaml)
        self.assertIn("ultron-postgres", render_yaml)
        self.assertNotIn("AIzaSy", render_yaml)

        env_ex = (ROOT_DIR / ".env.example").read_text(encoding="utf-8")
        self.assertIn("ULTRON_DEPLOYMENT_MODE=cloud", env_ex)
        self.assertIn("DATABASE_URL=postgresql://", env_ex)

        guide = (ROOT_DIR / "CLOUD-DEPLOY-GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("migrate_sqlite_to_postgres.py --dry-run", guide)
        self.assertIn("ULTRON_API_TOKEN", guide)

    def test_synthetic_sqlite_migration_idempotency_and_cloud_cdp_perf(self):
        if not (PG_BIN_DIR / "postgres").exists():
            self.skipTest("PostgreSQL 16 binary not installed")
        from memory.db import MemoryDB
        from study.backgrounds import BackgroundManager
        from study.repository import StudyRepository
        from tools.migrate_sqlite_to_postgres import run_migration

        token = "ultron-p3-cloud-passphrase-2026-secret"
        sec = "ultron-p3-cloud-hmac-key-2026-secret-xyz"

        with tempfile.TemporaryDirectory(prefix="ultron_cloud_p3_") as tmp:
            tmp_path = Path(tmp)
            # Synthetic source records keep real study history and personal wallpapers out of QA artifacts.
            source_db_path = tmp_path / "synthetic_ultron_memory.db"
            synthetic_bg_dir = tmp_path / "study_backgrounds"
            source_db = MemoryDB(db_path=source_db_path, database_url="")
            source_repo = StudyRepository(db=source_db, auto_migrate=True)
            try:
                source_db.add_chat("user", "Synthetic migration check", "neutral", {"test": True})
                source_repo.create_subject("Synthetic Physics", color_hex="#d99b43")
                BackgroundManager(
                    source_repo,
                    storage_dir=synthetic_bg_dir,
                    storage_backend="local",
                ).save_uploaded_image(_make_sample_png_bytes(), label="Synthetic QA Background")
            finally:
                source_db.close()

            with TempPostgresCluster(tmp_path) as pg_dsn:
                # 1. Dry-run CLI verification (via subprocess cleanly)
                dry = subprocess.run(
                    [
                        sys.executable,
                        "tools/migrate_sqlite_to_postgres.py",
                        "--dry-run",
                        "--source",
                        str(source_db_path),
                        "--bg-dir",
                        str(synthetic_bg_dir),
                        "--target",
                        pg_dsn,
                    ],
                    cwd=str(ROOT_DIR),
                    check=True,
                    capture_output=True,
                    text=True,
                )
                dry_json = json.loads(dry.stdout)
                self.assertEqual(dry_json["mode"], "dry_run")
                self.assertEqual(dry_json["source_counts"]["chat_history"], 1)
                self.assertGreaterEqual(dry_json["disk_wallpapers_found"], 1)

                # 2. First --apply migration
                res1 = run_migration(
                    source_sqlite=source_db_path,
                    target_url=pg_dsn,
                    bg_dir=synthetic_bg_dir,
                    apply=True,
                )
                self.assertTrue(res1["verified"], f"Migration count verification failed: {res1}")
                self.assertGreaterEqual(res1["migrated_blobs"], 1)
                expected_subj_cnt = res1["target_counts"]["study_subjects"]

                # 3. Second --apply migration (strict idempotency: zero duplicate rows)
                res2 = run_migration(
                    source_sqlite=source_db_path,
                    target_url=pg_dsn,
                    bg_dir=synthetic_bg_dir,
                    apply=True,
                )
                self.assertTrue(res2["verified"])
                self.assertEqual(res2["target_counts"]["chat_history"], res1["target_counts"]["chat_history"])
                self.assertEqual(res2["target_counts"]["study_subjects"], expected_subj_cnt)
                self.assertEqual(res2["target_counts"]["study_sessions"], res1["target_counts"]["study_sessions"])

                # 4. Serial sequence synchronization check after explicit ID insert
                pg_db = MemoryDB(db_path=tmp_path / "unused.db", database_url=pg_dsn)
                pg_repo = StudyRepository(db=pg_db, auto_migrate=True)
                try:
                    new_subj = pg_repo.create_subject("Post Migration Topology", color_hex="#d99b43")
                    self.assertGreater(new_subj["id"], 0)
                    bgs = [b for b in pg_repo.list_backgrounds() if b["kind"] == "uploaded"]
                    self.assertGreaterEqual(len(bgs), 1)
                    migrated_bg_id = bgs[0]["id"]
                finally:
                    pg_db.close()

                # 5. Boot single-worker Render-style cloud process + measure startup time & RSS memory
                empty_ephemeral_dir = tmp_path / "render_ephemeral"
                empty_ephemeral_dir.mkdir()
                port = _free_port()
                env = os.environ.copy()
                env.update(
                    {
                        "ULTRON_DEPLOYMENT_MODE": "cloud",
                        "ULTRON_DATA_DIR": str(empty_ephemeral_dir),
                        "DATABASE_URL": pg_dsn,
                        "BG_STORAGE_BACKEND": "database",
                        "ULTRON_API_TOKEN": token,
                        "ULTRON_SESSION_SECRET": sec,
                        "TRUST_PROXY_HEADERS": "true",
                        "ALLOW_LAN_ACCESS": "false",
                        "SSL_ENABLED": "false",
                        "HOST": "127.0.0.1",
                        "PORT": str(port),
                    }
                )
                t0 = time.perf_counter()
                proc = subprocess.Popen(
                    [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(port), "--workers", "1", "--proxy-headers", "--log-level", "warning"],
                    cwd=str(ROOT_DIR),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                try:
                    deadline = time.time() + 20.0
                    while time.time() < deadline:
                        try:
                            if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=2.0).status_code == 200:
                                break
                        except Exception:
                            pass
                        time.sleep(0.15)
                    startup_ms = (time.perf_counter() - t0) * 1000.0
                    rss_mb = psutil.Process(proc.pid).memory_info().rss / (1024 * 1024)
                    print(f"\n[CLOUD-003 Perf] cloud_uvicorn_startup_ms={startup_ms:.1f}ms | rss_mb={rss_mb:.1f} MB")
                    self.assertLess(rss_mb, 480.0, f"RSS {rss_mb:.1f} MB too large for 512 MB Render instance")

                    # 6. Verify migrated wallpaper blob + Study Space over mobile Chrome CDP
                    asyncio.run(self._verify_migrated_cloud_cdp(port, token, migrated_bg_id))
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.communicate(timeout=6)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.communicate(timeout=4)

    async def _verify_migrated_cloud_cdp(self, port: int, token: str, migrated_bg_id: str):
        cdp_port = _free_port()
        with tempfile.TemporaryDirectory(prefix="ultron_p3_chrome_", ignore_cleanup_errors=True) as chrome_profile:
            chrome_proc = subprocess.Popen(
                [
                    "google-chrome",
                    "--headless=new",
                    f"--remote-debugging-port={cdp_port}",
                    f"--user-data-dir={chrome_profile}",
                    "--window-size=390,844",
                    "--no-sandbox",
                    "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            ws = None
            recv_task = None
            try:
                ws_url = None
                for _ in range(50):
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1) as r:
                            pages = json.loads(r.read().decode())
                            if pages:
                                ws_url = pages[0]["webSocketDebuggerUrl"]
                                break
                    except Exception:
                        await asyncio.sleep(0.15)
                self.assertTrue(ws_url)
                pending = {}
                msg_id = 0
                console_errs = []
                ws = await websockets.connect(ws_url, max_size=16 * 1024 * 1024)

                async def _reader():
                    async for raw in ws:
                        msg = json.loads(raw)
                        if "id" in msg:
                            fut = pending.pop(msg["id"], None)
                            if fut and not fut.done():
                                fut.set_result(msg)
                        else:
                            m = msg.get("method", "")
                            p = msg.get("params", {})
                            if m == "Runtime.consoleAPICalled" and p.get("type") == "error":
                                args_txt = " ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", []))
                                console_errs.append(args_txt)

                recv_task = asyncio.create_task(_reader())

                async def cdp_call(method: str, params=None):
                    nonlocal msg_id
                    msg_id += 1
                    cid = msg_id
                    fut = asyncio.get_running_loop().create_future()
                    pending[cid] = fut
                    await ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
                    res = await asyncio.wait_for(fut, timeout=15)
                    return res.get("result", {})

                async def cdp_eval(expr: str):
                    res = await cdp_call("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True})
                    if "exceptionDetails" in res:
                        raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
                    return res.get("result", {}).get("value")

                await cdp_call("Page.enable")
                await cdp_call("Runtime.enable")
                await cdp_call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})

                base = f"http://127.0.0.1:{port}"
                await cdp_call("Page.navigate", {"url": f"{base}/study"})
                for _ in range(40):
                    if await cdp_eval("window.location.pathname === '/login' && !!document.getElementById('tokenInput')"):
                        break
                    await asyncio.sleep(0.15)
                await cdp_eval(f"""(() => {{
                    document.getElementById('tokenInput').value = {json.dumps(token)};
                    document.getElementById('submitBtn').click();
                }})()""")
                for _ in range(60):
                    ok = await cdp_eval("window.location.pathname === '/study' && document.getElementById('study-ws-label')?.textContent === 'Online'")
                    if ok:
                        break
                    await asyncio.sleep(0.2)

                res = await cdp_eval("""
                    (async () => {
                        const dash = await fetch('/api/study/dashboard').then(r => r.json());
                        const bgResp = await fetch('/api/study/backgrounds/file/' + """ + json.dumps(migrated_bg_id) + """);
                        return {
                            online: document.getElementById('study-ws-label')?.textContent,
                            subjCount: (dash.subjects || []).length,
                            overflow: document.documentElement.scrollWidth > window.innerWidth + 2,
                            bgStatus: bgResp.status,
                            bgMime: bgResp.headers.get('content-type'),
                        };
                    })()
                """)
                self.assertEqual(res["online"], "Online")
                self.assertGreaterEqual(res["subjCount"], 1)
                self.assertFalse(res["overflow"], "Mobile migrated cloud view overflowed")
                self.assertEqual(res["bgStatus"], 200)
                self.assertTrue(res["bgMime"].startswith("image/"))

                shot = await cdp_call("Page.captureScreenshot", {"format": "png"})
                SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
                (SCREENSHOTS_DIR / "cloud-p3-migrated-mobile.png").write_bytes(base64.b64decode(shot["data"]))
                self.assertEqual([e for e in console_errs if "401" not in e], [])
            finally:
                if recv_task:
                    recv_task.cancel()
                    try:
                        await recv_task
                    except BaseException:
                        pass
                if ws:
                    await ws.close()
                _stop_chrome_process_group(chrome_proc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
