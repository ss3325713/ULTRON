"""Tests verifying direct private-LAN HTTPS access without 6-digit PIN while keeping all security boundaries intact."""

import json
import os
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import server


class LanDirectAccessTests(unittest.TestCase):
    def test_pairing_code_removed_and_direct_private_lan_https_works(self):
        # 1. Verify pairing-code endpoint and PIN UI are completely removed
        with TestClient(server.app, base_url="https://127.0.0.1:8443", client=("127.0.0.1", 50000)) as local_client:
            home = local_client.get("/")
            self.assertEqual(home.status_code, 200)
            self.assertNotIn("Generate 6-Digit Pairing PIN", home.text)
            self.assertNotIn("generatePairingCode", home.text)
            self.assertEqual(local_client.post("/api/auth/pairing-code").status_code, 404)

        # 2. Private LAN IP (phone over home Wi-Fi) with ALLOW_LAN_ACCESS=true & HTTPS opens directly without PIN
        with patch.object(server, "ALLOW_LAN_ACCESS", True), patch.object(
            server, "_get_allowed_hostnames", return_value={"192.168.31.8", "localhost", "127.0.0.1"}
        ):
            with TestClient(server.app, base_url="https://192.168.31.8:8443", client=("192.168.31.42", 51000)) as phone:
                # Direct API call WITHOUT cookie/token first is STILL rejected (auth NOT disabled globally!)
                unauthed_api = phone.get("/api/study/dashboard")
                self.assertEqual(unauthed_api.status_code, 401)
                unauthed_status = phone.get("/api/status")
                self.assertEqual(unauthed_status.status_code, 401)

                # Direct navigation to GET / over private LAN HTTPS succeeds with zero PIN and issues HttpOnly Strict cookie
                page_resp = phone.get("/")
                self.assertEqual(page_resp.status_code, 200)
                set_cookie = page_resp.headers.get("set-cookie", "").lower()
                self.assertIn("ultron_session=", set_cookie)
                self.assertIn("httponly", set_cookie)
                self.assertIn("samesite=strict", set_cookie)
                self.assertIn("secure", set_cookie)

                # Phone session cookie now authorizes Companion Hub status, Study API, Voice diagnostics, and WebSocket
                self.assertEqual(phone.get("/api/status").status_code, 200)
                self.assertEqual(phone.get("/api/study/dashboard").status_code, 200)
                self.assertEqual(phone.get("/api/voice/diagnostics").status_code, 200)
                with phone.websocket_connect("wss://192.168.31.8:8443/ws") as ws_conn:
                    m1 = json.loads(ws_conn.receive_text())
                    m2 = json.loads(ws_conn.receive_text())
                    self.assertEqual(m1["type"], "mode_update")
                    self.assertEqual(m2["type"], "study_timer_update")

                # Security boundaries stay intact:
                # a) Token in URL rejected (400)
                self.assertEqual(phone.get("/?token=secret").status_code, 400)
                # b) Cross-origin & CSRF Sec-Fetch-Site blocked (403)
                self.assertEqual(phone.get("/", headers={"sec-fetch-site": "cross-site"}).status_code, 403)
                self.assertEqual(phone.get("/api/status", headers={"origin": "https://evil.example"}).status_code, 403)
                # c) Untrusted Host header rejected (403)
                self.assertEqual(phone.get("/", headers={"host": "evil.example"}).status_code, 403)

            # d) Plain HTTP from LAN rejected (403)
            with TestClient(server.app, base_url="http://192.168.31.8:8080", client=("192.168.31.42", 51001)) as phone_http:
                self.assertEqual(phone_http.get("/").status_code, 403)

            # e) Non-private public IP rejected (403)
            with TestClient(server.app, base_url="https://192.168.31.8:8443", client=("8.8.8.8", 51002)) as pub_client:
                self.assertEqual(pub_client.get("/").status_code, 403)

        # 3. With ALLOW_LAN_ACCESS=false (default), private LAN IP is blocked cleanly (403)
        with patch.object(server, "ALLOW_LAN_ACCESS", False):
            with TestClient(server.app, base_url="https://192.168.31.8:8443", client=("192.168.31.42", 51003)) as lan_off:
                self.assertEqual(lan_off.get("/").status_code, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
