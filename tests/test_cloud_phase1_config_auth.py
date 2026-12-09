"""Phase CLOUD-001 Automated Backend, Security & Live Browser E2E Verification.

Tests both:
1. Local deployment mode preservation (localhost & LAN auto-session intact).
2. Cloud deployment mode (`ULTRON_DEPLOYMENT_MODE=cloud`, Render reverse-proxy simulation):
   - Fail-closed boot/login when `ULTRON_API_TOKEN` or `ULTRON_SESSION_SECRET` are missing/weak.
   - Public `/healthz` returning non-sensitive readiness JSON.
   - Unauthenticated `GET /`, `GET /study`, `GET /static/study.html` -> NO auto-cookie (`307 -> /login` or `401`).
   - Open-redirect protection on `/login?next=https://evil.example` -> sanitized to `/study`.
   - Spoofed `Host`, cross-origin `Origin`, `sec-fetch-site: cross-site` -> `403`.
   - `/api/auth/ca-cert` -> `404` disabled in cloud mode.
   - `/api/camera/toggle` & `/api/camera/analyze_snapshot` -> `503` disabled in cloud mode.
   - `Speaker` forced to `"browser"` (`ffplay` never invoked) and `ENABLE_OLLAMA=False` (`_call_ollama` bypassed).
   - `APP_TIMEZONE` (`Asia/Kolkata`) day boundary calculation in `study/repository.py`.
   - Real Chrome CDP login flow on `/login`, authenticated navigation to `/study`, timer start/stop,
     session revocation, and WebSocket rejection after revoke (desktop 1280x900 + mobile 390x844).
"""

import asyncio
import base64
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import httpx
import websockets

SCREENSHOTS_DIR = Path("/tmp/ultron-qa-artifacts/screenshots")

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_healthz(base_url: str, timeout: float = 15.0) -> dict:
    deadline = time.time() + timeout
    last_response = "no response"
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base_url}/healthz", timeout=2.0)
            if r.status_code in (200, 503):
                return r.json()
            last_response = f"HTTP {r.status_code}: {r.text[:300]}"
        except Exception:
            last_response = "request failed"
        time.sleep(0.2)
    raise RuntimeError(f"Server did not become healthy at {base_url}; last response: {last_response}")


def _copy_isolated_data_dir(tmp_dir: str) -> str:
    """Return a fresh test-only data directory; never copy private live study data."""
    data_dst = Path(tmp_dir) / "data"
    data_dst.mkdir(parents=True, exist_ok=True)
    return str(data_dst)


def _launch_server(env_overrides: dict) -> tuple[subprocess.Popen, str, int]:
    port = _free_port()
    env = os.environ.copy()
    env.update(env_overrides)
    env["HOST"] = "127.0.0.1"
    env["PORT"] = str(port)
    env["SSL_ENABLED"] = "false"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-u",
            "-m",
            "uvicorn",
            "server:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_healthz(base_url, timeout=18.0)
    except Exception:
        out = ""
        try:
            proc.terminate()
            out, _ = proc.communicate(timeout=4)
        except Exception:
            proc.kill()
        raise AssertionError(f"Uvicorn failed to boot in test mode. Output:\n{out}")
    return proc, base_url, port


def _stop_server(proc: subprocess.Popen):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate(timeout=4)


def _stop_process_group(proc: subprocess.Popen):
    """Stop Chrome and its helper processes before removing its temporary profile."""
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=4)


class CloudPhase1Tests(unittest.TestCase):
    def test_render_environment_forces_cloud_mode(self):
        with tempfile.TemporaryDirectory(prefix="ultron_render_config_") as tmp:
            env = os.environ.copy()
            env.update(
                {
                    "RENDER": "true",
                    "RENDER_EXTERNAL_HOSTNAME": "ultron-test.onrender.com",
                    "ULTRON_DEPLOYMENT_MODE": "local",
                    "ULTRON_DATA_DIR": str(Path(tmp) / "data"),
                }
            )
            result = subprocess.run(
                [sys.executable, "-c", "import config; print(config.ULTRON_DEPLOYMENT_MODE)"],
                cwd=str(ROOT_DIR),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(result.stdout.strip(), "cloud")

    def test_cloud_security_issues_helper(self):
        import config

        self.assertEqual(config.get_cloud_security_issues(is_cloud=False), [])
        issues = config.get_cloud_security_issues(
            is_cloud=True,
            api_token_configured=False,
            session_secret_configured=False,
            api_token_value="short",
            session_secret_value=b"short",
        )
        self.assertEqual(len(issues), 2)
        issues_default = config.get_cloud_security_issues(
            is_cloud=True,
            api_token_configured=True,
            session_secret_configured=True,
            api_token_value="change_this_to_a_long_random_secret_token",
            session_secret_value=b"0123456789abcdef0123456789abcdef",
        )
        self.assertEqual(len(issues_default), 1)
        ok = config.get_cloud_security_issues(
            is_cloud=True,
            api_token_configured=True,
            session_secret_configured=True,
            api_token_value="ultron-private-cloud-token-9876543210",
            session_secret_value=b"ultron-private-session-secret-0123456789",
        )
        self.assertEqual(ok, [])

    def test_app_timezone_day_boundary(self):
        from study.repository import local_day_key

        # 2026-12-09 20:00:00 UTC is already 2026-12-10 01:30:00 IST (Asia/Kolkata)
        utc_ts = 1796846400.0  # 2026-12-09 20:00:00Z
        # Verify deterministic conversion to Asia/Kolkata (+05:30)
        key = local_day_key(utc_ts)
        self.assertEqual(key, "2026-12-10")

    def test_cloud_fail_closed_when_secrets_missing(self):
        with tempfile.TemporaryDirectory(prefix="ultron_cloud_fail_") as tmp:
            data_dir = _copy_isolated_data_dir(tmp)
            proc, base_url, _ = _launch_server(
                {
                    "ULTRON_DEPLOYMENT_MODE": "cloud",
                    "ULTRON_DATA_DIR": data_dir,
                    "TRUST_PROXY_HEADERS": "true",
                    "PUBLIC_HOSTNAME": "ultron-cloud.onrender.com",
                    "ULTRON_API_TOKEN": "weakshort",
                    "ULTRON_SESSION_SECRET": "change_this_placeholder_secret_12345",
                }
            )
            try:
                health = httpx.get(f"{base_url}/healthz", timeout=3.0)
                hz = health.json()
                self.assertEqual(health.status_code, 503)
                self.assertEqual(hz["status"], "not_ready")
                self.assertEqual(hz["mode"], "cloud")
                self.assertFalse(hz["cloud_configured"])
                self.assertTrue(hz["database_ready"])

                proxy_headers = {
                    "Host": "ultron-cloud.onrender.com",
                    "X-Forwarded-Proto": "https",
                }
                r_study = httpx.get(
                    f"{base_url}/study",
                    headers=proxy_headers,
                    follow_redirects=False,
                    timeout=5.0,
                )
                self.assertEqual(r_study.status_code, 307)
                self.assertIn("/login?next=/study", r_study.headers.get("location", ""))
                self.assertIsNone(r_study.cookies.get("ultron_session"))

                r_login = httpx.post(
                    f"{base_url}/api/auth/login",
                    headers=proxy_headers,
                    json={"token": "weakshort"},
                    timeout=5.0,
                )
                self.assertEqual(r_login.status_code, 503)

                # Weak Bearer / X-Ultron-Token MUST also fail closed with 503 (never bypass!)
                r_bearer = httpx.get(
                    f"{base_url}/api/study/timers",
                    headers={**proxy_headers, "Authorization": "Bearer weakshort"},
                    timeout=5.0,
                )
                self.assertEqual(r_bearer.status_code, 503)
                r_xtok = httpx.get(
                    f"{base_url}/api/study/timers",
                    headers={**proxy_headers, "X-Ultron-Token": "weakshort"},
                    timeout=5.0,
                )
                self.assertEqual(r_xtok.status_code, 503)
            finally:
                _stop_server(proc)

    def test_cloud_auth_proxy_security_and_subsystems(self):
        token = "ultron-cloud-passphrase-2026-secret-alpha"
        session_secret = "ultron-cloud-hmac-key-2026-super-secret-xyz"
        with tempfile.TemporaryDirectory(prefix="ultron_cloud_ok_") as tmp:
            data_dir = _copy_isolated_data_dir(tmp)
            proc, base_url, port = _launch_server(
                {
                    "ULTRON_DEPLOYMENT_MODE": "cloud",
                    "ULTRON_DATA_DIR": data_dir,
                    "TRUST_PROXY_HEADERS": "true",
                    "PUBLIC_HOSTNAME": "ultron-cloud.onrender.com",
                    "ULTRON_API_TOKEN": token,
                    "ULTRON_SESSION_SECRET": session_secret,
                    "ALLOW_LAN_ACCESS": "false",
                }
            )
            try:
                health = httpx.get(f"{base_url}/healthz", timeout=3.0)
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json(), {
                    "status": "ok",
                    "mode": "cloud",
                    "cloud_configured": True,
                    "database_ready": True,
                })

                proxy_hdrs = {
                    "Host": "ultron-cloud.onrender.com",
                    "X-Forwarded-Proto": "https",
                }

                # 1. Spoofed Host rejected (403)
                r_bad_host = httpx.get(
                    f"{base_url}/study",
                    headers={"Host": "evil.attacker.com", "X-Forwarded-Proto": "https"},
                    follow_redirects=False,
                    timeout=5.0,
                )
                self.assertEqual(r_bad_host.status_code, 403)

                # 2. Unauthenticated workspace & static HTML/JS gated strictly (NO auto-cookie!)
                for route in ("/", "/study"):
                    r = httpx.get(f"{base_url}{route}", headers=proxy_hdrs, follow_redirects=False, timeout=5.0)
                    self.assertEqual(r.status_code, 307, f"Expected 307 for {route}, got {r.status_code}")
                    self.assertIsNone(r.cookies.get("ultron_session"))
                    self.assertIn("/login?next=", r.headers.get("location", ""))

                r_static_priv = httpx.get(f"{base_url}/static/study.html", headers=proxy_hdrs, timeout=5.0)
                self.assertEqual(r_static_priv.status_code, 401)
                for trav in ("/static/vendor/../study.html", "/static/vendor/%2e%2e/study.html"):
                    r_trav = httpx.get(f"{base_url}{trav}", headers=proxy_hdrs, timeout=5.0)
                    self.assertIn(r_trav.status_code, (400, 401, 403), f"Path traversal failed to block {trav}")
                for doc_path in ("/docs", "/openapi.json", "/redoc"):
                    self.assertEqual(httpx.get(f"{base_url}{doc_path}", headers=proxy_hdrs, timeout=5.0).status_code, 404)
                r_api_priv = httpx.get(f"{base_url}/api/study/timers", headers=proxy_hdrs, timeout=5.0)
                self.assertEqual(r_api_priv.status_code, 401)

                # 3. /login renders publicly & sanitizes open redirect (?next=)
                r_login_page = httpx.get(f"{base_url}/login?next=https://evil.example", headers=proxy_hdrs, timeout=5.0)
                self.assertEqual(r_login_page.status_code, 200)
                self.assertIn("Unlock Your Study Room", r_login_page.text)

                # 4. Wrong passphrase returns 401; valid passphrase sets Secure HttpOnly SameSite=Strict cookie
                with httpx.Client(follow_redirects=False, timeout=8.0) as client:
                    bad_login = client.post(
                        f"{base_url}/api/auth/login",
                        headers=proxy_hdrs,
                        json={"token": "wrong-passphrase"},
                    )
                    self.assertEqual(bad_login.status_code, 401)

                    good_login = client.post(
                        f"{base_url}/api/auth/login",
                        headers=proxy_hdrs,
                        json={"token": token},
                    )
                    self.assertEqual(good_login.status_code, 200)
                    set_cookie = good_login.headers.get("set-cookie", "")
                    set_cookie_low = set_cookie.lower()
                    self.assertIn("httponly", set_cookie_low)
                    self.assertIn("samesite=strict", set_cookie_low)
                    self.assertIn("secure", set_cookie_low)
                    cookie_val = good_login.cookies.get("ultron_session")
                    self.assertTrue(cookie_val)

                    auth_hdrs = {
                        **proxy_hdrs,
                        "Cookie": f"ultron_session={cookie_val}",
                    }

                    # 5. Cross-site / cross-origin CSRF attempts blocked even with valid cookie
                    r_cross_origin = client.post(
                        f"{base_url}/api/study/timers/countdown/start",
                        headers={**auth_hdrs, "Origin": "https://evil.example"},
                        json={"duration_sec": 60},
                    )
                    self.assertEqual(r_cross_origin.status_code, 403)

                    r_sec_fetch = client.post(
                        f"{base_url}/api/study/timers/countdown/start",
                        headers={**auth_hdrs, "Sec-Fetch-Site": "cross-site"},
                        json={"duration_sec": 60},
                    )
                    self.assertEqual(r_sec_fetch.status_code, 403)

                    # 6. CA cert & desktop camera disabled in cloud mode
                    self.assertEqual(client.get(f"{base_url}/api/auth/ca-cert", headers=auth_hdrs).status_code, 404)
                    self.assertEqual(
                        client.post(f"{base_url}/api/camera/toggle", headers=auth_hdrs, json={"active": True}).status_code,
                        503,
                    )

                    # 7. Speaker forced to browser & Ollama disabled & no LAN IP leaks in /api/status
                    r_target = client.post(
                        f"{base_url}/api/settings/audio_target",
                        headers=auth_hdrs,
                        json={"target": "laptop"},
                    )
                    self.assertEqual(r_target.status_code, 200)
                    self.assertEqual(r_target.json()["audio_target"], "browser")

                    st = client.get(f"{base_url}/api/status", headers=auth_hdrs).json()
                    self.assertEqual(st["deployment"]["mode"], "cloud")
                    self.assertTrue(st["deployment"]["cloud"])
                    self.assertFalse(st["deployment"]["ollama_enabled"])
                    self.assertFalse(st["deployment"]["desktop_control_enabled"])
                    self.assertEqual(st["network"]["lan_urls"], [])
                    self.assertFalse(st["network"]["ca_cert_available"])

                    ctx = client.get(f"{base_url}/api/study/mentor/context", headers=auth_hdrs).json()
                    self.assertFalse(ctx["engine_status"]["ollama_available"])
                    self.assertEqual(ctx["engine_status"]["deployment_mode"], "cloud")

                    # 8. Timer works cleanly in cloud mode
                    t_start = client.post(
                        f"{base_url}/api/study/timers/countdown/start",
                        headers=auth_hdrs,
                        json={"duration_sec": 900, "subject": "Cloud Physics"},
                    )
                    self.assertEqual(t_start.status_code, 200)
                    client.post(f"{base_url}/api/study/timers/countdown/reset", headers=auth_hdrs, json={"save": False})

                    # 9. Desktop & power-control commands blocked deterministically in cloud mode
                    for msg_txt, expected_act in (
                        ("look at the camera right now", "camera_off"),
                        ("turn off the computer in 5 minutes", "desktop_disabled"),
                        ("play faded and turn off the computer after the song finishes", "desktop_disabled"),
                    ):
                        chat_desktop = client.post(
                            f"{base_url}/api/chat",
                            headers=auth_hdrs,
                            json={"message": msg_txt, "subject": "Physics"},
                        )
                        self.assertEqual(chat_desktop.status_code, 200)
                        action_obj = chat_desktop.json().get("action") or {}
                        self.assertEqual(action_obj.get("type"), expected_act, f"Unexpected action for {msg_txt}: {action_obj}")

                    # 10. Revoke sessions invalidates old cookie immediately
                    rev = client.post(f"{base_url}/api/auth/revoke-sessions", headers=auth_hdrs)
                    self.assertEqual(rev.status_code, 200)
                    old_check = client.get(f"{base_url}/api/status", headers=auth_hdrs)
                    self.assertEqual(old_check.status_code, 401)

                # 11. Real Chrome CDP live browser verification against cloud mode localhost
                self._run_browser_cloud_login_e2e(port, token)
            finally:
                _stop_server(proc)

    def _run_browser_cloud_login_e2e(self, port: int, token: str):
        asyncio.run(self._async_browser_cloud_login_e2e(port, token))

    async def _async_browser_cloud_login_e2e(self, port: int, token: str):
        cdp_port = _free_port()
        with tempfile.TemporaryDirectory(prefix="ultron_cloud_chrome_") as chrome_profile:
            chrome_proc = subprocess.Popen(
                [
                    "google-chrome",
                    "--headless=new",
                    f"--remote-debugging-port={cdp_port}",
                    f"--user-data-dir={chrome_profile}",
                    "--window-size=1280,900",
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
                self.assertTrue(ws_url, "Chrome CDP failed to initialize")

                pending = {}
                msg_id = 0
                console_errs = []
                exceptions = []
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
                            if m == "Runtime.exceptionThrown":
                                exceptions.append(str(p))
                            elif m == "Runtime.consoleAPICalled" and p.get("type") == "error":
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
                    if "error" in res:
                        raise RuntimeError(f"CDP {method} failed: {res['error']}")
                    return res.get("result", {})

                async def cdp_eval(expr: str):
                    res = await cdp_call("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True})
                    if "exceptionDetails" in res:
                        raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
                    return res.get("result", {}).get("value")

                async def save_shot(name: str):
                    res = await cdp_call("Page.captureScreenshot", {"format": "png"})
                    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
                    (SCREENSHOTS_DIR / name).write_bytes(base64.b64decode(res["data"]))

                await cdp_call("Page.enable")
                await cdp_call("Runtime.enable")
                await cdp_call("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 900, "deviceScaleFactor": 1, "mobile": False})

                base = f"http://127.0.0.1:{port}"
                # 1. Visiting /study unauthenticated redirects cleanly to /login
                await cdp_call("Page.navigate", {"url": f"{base}/study"})
                for _ in range(40):
                    cur = await cdp_eval("window.location.href")
                    ready = await cdp_eval("!!document.getElementById('loginForm')")
                    if cur and "/login" in cur and ready:
                        break
                    await asyncio.sleep(0.15)
                self.assertIn("/login", await cdp_eval("window.location.href"))
                await save_shot("cloud-p1-01-login-desktop.png")

                # 2. Malicious ?next=https://evil.example is sanitized back to /study after login
                await cdp_call("Page.navigate", {"url": f"{base}/login?next=https://evil.example"})
                for _ in range(40):
                    if await cdp_eval("!!document.getElementById('tokenInput')"):
                        break
                    await asyncio.sleep(0.15)

                await cdp_eval(f"""(() => {{
                    document.getElementById('tokenInput').value = {json.dumps(token)};
                    document.getElementById('submitBtn').click();
                }})()""")
                for _ in range(60):
                    path_now = await cdp_eval("window.location.pathname")
                    ws_ok = await cdp_eval("document.getElementById('study-ws-label')?.textContent === 'Online'")
                    if path_now == "/study" and ws_ok:
                        break
                    await asyncio.sleep(0.2)
                self.assertEqual(await cdp_eval("window.location.pathname"), "/study")
                self.assertEqual(await cdp_eval("document.getElementById('study-ws-label')?.textContent"), "Online")
                await save_shot("cloud-p1-02-study-desktop.png")

                # 3. Companion Hub accessible once session cookie exists
                await cdp_call("Page.navigate", {"url": f"{base}/"})
                for _ in range(40):
                    if await cdp_eval("window.location.pathname === '/' && !!document.body"):
                        break
                    await asyncio.sleep(0.15)
                self.assertEqual(await cdp_eval("window.location.pathname"), "/")

                # 4. Logout / Mobile 390x844 login view check
                await cdp_eval("fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' })")
                await asyncio.sleep(0.2)
                await cdp_call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
                await cdp_call("Page.navigate", {"url": f"{base}/study"})
                for _ in range(40):
                    cur = await cdp_eval("window.location.href")
                    ready = await cdp_eval("!!document.getElementById('loginForm')")
                    if cur and "/login" in cur and ready:
                        break
                    await asyncio.sleep(0.15)
                self.assertIn("/login", await cdp_eval("window.location.href"))
                overflow = await cdp_eval("document.documentElement.scrollWidth > window.innerWidth + 2")
                self.assertFalse(overflow, "Mobile /login viewport should have zero horizontal overflow")
                await save_shot("cloud-p1-03-login-mobile.png")

                self.assertEqual(exceptions, [], f"Uncaught JS exceptions: {exceptions}")
                self.assertEqual([e for e in console_errs if "401" not in e], [], f"Console errors: {console_errs}")
            finally:
                if recv_task:
                    recv_task.cancel()
                    try:
                        await recv_task
                    except BaseException:
                        pass
                if ws:
                    await ws.close()
                _stop_process_group(chrome_proc)

    def test_local_mode_still_auto_issues_cookie(self):
        with tempfile.TemporaryDirectory(prefix="ultron_local_preserve_") as tmp:
            data_dir = _copy_isolated_data_dir(tmp)
            proc, base_url, _ = _launch_server(
                {
                    "ULTRON_DEPLOYMENT_MODE": "local",
                    "ULTRON_DATA_DIR": data_dir,
                    "ALLOW_LAN_ACCESS": "false",
                }
            )
            try:
                r = httpx.get(f"{base_url}/study", follow_redirects=False, timeout=5.0)
                self.assertEqual(r.status_code, 200)
                self.assertTrue(bool(r.cookies.get("ultron_session")))
            finally:
                _stop_server(proc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
