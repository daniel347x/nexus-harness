"""Targeted tests for V1's thin /v2 + /api/v2 reverse proxy, auth gate, 503 handling, and V1/V2 toggle markup."""
from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

PANE_DIR = Path(__file__).resolve().parents[1]
if str(PANE_DIR) not in sys.path:
    sys.path.insert(0, str(PANE_DIR))

import server  # noqa: E402

CF_ORIGIN, CF_AUTHORITY = "https://mgr.example.test", "mgr.example.test"
TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-v2-test"
EMAIL = "dan@example.test"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _cf_token():
    now = int(time.time())
    return jwt.encode(
        {"aud": [AUD], "iss": "https://" + TEAM, "email": EMAIL, "iat": now, "nbf": now, "exp": now + 600, "type": "app", "sub": "u1"},
        KEY,
        algorithm="RS256",
        headers={"kid": "k1"},
    )


class V2ProxyAndToggleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.upstream_hits = []
        test = self

        class FakeV2(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                test.upstream_hits.append(("GET", self.path))
                if self.path == "/api/v2/health":
                    body = json.dumps({"ok": True, "service": "v2-fake"}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                elif self.path.startswith("/v2/"):
                    body = b"<!doctype html><div id='v2-app'></div>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                else:
                    body = b'{"ok":false}'
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class FakeCerts(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                jwk = {**json.loads(RSAAlgorithm.to_jwk(KEY.public_key())), "kid": "k1", "alg": "RS256", "use": "sig"}
                body = json.dumps({"keys": [jwk]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def start(handler):
            h = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            t = threading.Thread(target=h.serve_forever, daemon=True)
            t.start()
            self.addCleanup(lambda: (h.shutdown(), h.server_close(), t.join(timeout=2)))
            return h

        self.v2_srv = start(FakeV2)
        self.certs_srv = start(FakeCerts)
        mock = patch.object(server, "_tools", server.ToolMailbox())
        mock.start()
        self.addCleanup(mock.stop)

        self.httpd = start(server.Handler)
        self.httpd.v2_base = f"http://127.0.0.1:{self.v2_srv.server_port}"
        self.port = self.httpd.server_port

    def _req(self, method: str, path: str, headers: dict | None = None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.request(method, path, headers=headers or {"Host": f"127.0.0.1:{self.port}"})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def test_loopback_forward_redirect_methods_and_503_when_down(self):
        st, hdrs, _ = self._req("GET", "/v2?embed=conversation")
        self.assertEqual(st, 302)
        self.assertEqual(hdrs.get("Location"), "/v2/?embed=conversation")

        st, _h, body = self._req("GET", "/v2/?embed=conversation")
        self.assertEqual(st, 200)
        self.assertIn(b"v2-app", body)

        st, _h, body = self._req("GET", "/api/v2/health")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body), {"ok": True, "service": "v2-fake"})

        # Non-GET/HEAD refused; OPTIONS preflight refused.
        st, _h, _ = self._req("POST", "/api/v2/health")
        self.assertEqual(st, 405)
        st, _h, _ = self._req("OPTIONS", "/api/v2/health")
        self.assertEqual(st, 403)

        # Cross-origin blocked on loopback.
        st, _h, _ = self._req("GET", "/api/v2/health", headers={"Host": f"127.0.0.1:{self.port}", "Origin": "https://evil.example"})
        self.assertEqual(st, 403)

        # Clean 503 JSON when V2 is stopped / unreachable.
        self.httpd.v2_base = "http://127.0.0.1:1"
        st, _h, body = self._req("GET", "/api/v2/health")
        self.assertEqual(st, 503)
        self.assertFalse(json.loads(body)["ok"])

    def test_cloudflare_access_gate_protects_v2_routes(self):
        cfg_path = Path(self.temp.name) / "pane-remote.json"
        cfg_path.write_text(json.dumps({
            "origin": "https://pane.example.ts.net",
            "login": "dan@example.test",
            "cloudflare": {
                "origin": CF_ORIGIN,
                "team_domain": TEAM,
                "aud": AUD,
                "email": EMAIL,
            },
        }), encoding="utf-8")
        policy = server.load_remote_policy(cfg_path)
        policy.cloudflare.verifier.certs_url = f"http://127.0.0.1:{self.certs_srv.server_port}/cdn-cgi/access/certs"
        self.httpd.remote_origin_policy = policy

        # Missing Cloudflare JWT on /api/v2/health -> 403, never forwarded to V2.
        before = len(self.upstream_hits)
        st, _h, _ = self._req("GET", "/api/v2/health", headers={"Host": CF_AUTHORITY})
        self.assertEqual(st, 403)
        self.assertEqual(len(self.upstream_hits), before)

        # Cloudflare edge header spoofed on loopback Host -> 403.
        st, _h, _ = self._req("GET", "/api/v2/health", headers={"Host": f"127.0.0.1:{self.port}", "Cf-Ray": "abc"})
        self.assertEqual(st, 403)

        # Valid signed Cloudflare Access JWT -> 200 forwarded cleanly!
        tok = _cf_token()
        st, _h, body = self._req("GET", "/api/v2/health", headers={"Host": CF_AUTHORITY, "Cf-Access-Jwt-Assertion": tok})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(body)["ok"])

        st, _h, body = self._req("GET", "/v2/", headers={
            "Host": CF_AUTHORITY, "Cf-Access-Jwt-Assertion": tok,
            "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document",
        })
        self.assertEqual(st, 200)
        self.assertIn(b"v2-app", body)

    def test_v1_toggle_markup_preserves_pane_titles_and_phone_programs(self):
        sessions_html = (PANE_DIR / "static" / "sessions.html").read_text(encoding="utf-8")
        self.assertIn('<div class="pane-title">Programs</div>', sessions_html)
        self.assertIn('<div class="pane-title">Conversation</div>', sessions_html)
        self.assertIn('id="v2-programs-toggle"', sessions_html)
        self.assertIn('id="v2-conversation-toggle"', sessions_html)
        self.assertIn('id="v2-programs-frame"', sessions_html)
        self.assertIn('id="v2-conversation-frame"', sessions_html)

        m_programs_html = (PANE_DIR / "static" / "m-programs.html").read_text(encoding="utf-8")
        self.assertNotIn("v2-programs-toggle", m_programs_html)
        self.assertNotIn("v2-conversation-toggle", m_programs_html)


if __name__ == "__main__":
    unittest.main()
