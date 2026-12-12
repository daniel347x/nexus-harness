"""Targeted tests for V1's thin /v2 + /api/v2 reverse proxy, auth gate, 503 handling, and V1/V2 toggle markup."""
from __future__ import annotations

import http.client
import json
import subprocess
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

            def _do_write(self):
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length else b""
                test.upstream_hits.append((self.command, self.path, raw.decode("utf-8", errors="replace")))
                if self.path == "/api/v2/marks":
                    parsed = json.loads(raw.decode("utf-8")) if raw else {}
                    body = json.dumps({
                        "ok": True,
                        "method": self.command,
                        "body": parsed,
                        "ct": self.headers.get("Content-Type"),
                    }).encode()
                    self.send_response(200)
                else:
                    body = json.dumps({"ok": False, "error": "method not allowed"}).encode()
                    self.send_response(405)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_PUT = do_DELETE = _do_write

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

    def _req(self, method: str, path: str, headers: dict | None = None, body: bytes | None = None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            hdrs = dict(headers) if headers is not None else {"Host": f"127.0.0.1:{self.port}"}
            if "Host" not in hdrs:
                hdrs["Host"] = f"127.0.0.1:{self.port}"
            if body is not None and "Content-Length" not in hdrs:
                hdrs["Content-Length"] = str(len(body))
            c.request(method, path, body=body, headers=hdrs)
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

        # Non-/api/v2 writes refused (405); OPTIONS preflight refused (403).
        st, _h, _ = self._req("POST", "/v2/", headers={"Content-Type": "application/json"}, body=b"{}")
        self.assertEqual(st, 405)
        st, _h, _ = self._req("OPTIONS", "/api/v2/health")
        self.assertEqual(st, 403)
        st, _h, _ = self._req("OPTIONS", "/api/v2/marks")
        self.assertEqual(st, 403)

        # /api/v2/* writes require Content-Type: application/json and same-origin!
        before = len(self.upstream_hits)
        st, _h, _ = self._req("POST", "/api/v2/marks", headers={"Content-Type": "text/plain"}, body=b'{"action":"toggle"}')
        self.assertEqual(st, 403)
        self.assertEqual(len(self.upstream_hits), before)

        st, _h, _ = self._req(
            "POST", "/api/v2/marks",
            headers={"Host": f"127.0.0.1:{self.port}", "Origin": "https://evil.example", "Content-Type": "application/json"},
            body=b'{"action":"toggle"}',
        )
        self.assertEqual(st, 403)
        self.assertEqual(len(self.upstream_hits), before)

        # Valid loopback JSON POST/PUT/DELETE on /api/v2/marks forward cleanly with body & Content-Type.
        payload = json.dumps({"action": "set", "subject": "program:[ap:KHCNY3]", "kind": "star"}).encode()
        for method in ("POST", "PUT", "DELETE"):
            st, _h, body = self._req(method, "/api/v2/marks", headers={"Content-Type": "application/json"}, body=payload)
            self.assertEqual(st, 200)
            ans = json.loads(body)
            self.assertEqual(ans["method"], method)
            self.assertEqual(ans["body"]["subject"], "program:[ap:KHCNY3]")

        # V2's own 405 on POST /api/v2/health passes through cleanly.
        st, _h, _ = self._req("POST", "/api/v2/health", headers={"Content-Type": "application/json"}, body=b"{}")
        self.assertEqual(st, 405)

        # Cross-origin GET blocked on loopback.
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

        # Missing Cloudflare JWT on /api/v2/health or POST /api/v2/marks -> 403, never forwarded to V2.
        before = len(self.upstream_hits)
        st, _h, _ = self._req("GET", "/api/v2/health", headers={"Host": CF_AUTHORITY})
        self.assertEqual(st, 403)
        st, _h, _ = self._req(
            "POST", "/api/v2/marks",
            headers={"Host": CF_AUTHORITY, "Content-Type": "application/json"},
            body=b'{"action":"toggle","subject":"program:[ap:KHCNY3]","kind":"star"}',
        )
        self.assertEqual(st, 403)
        self.assertEqual(len(self.upstream_hits), before)

        # Cloudflare edge header spoofed on loopback Host -> 403.
        st, _h, _ = self._req("GET", "/api/v2/health", headers={"Host": f"127.0.0.1:{self.port}", "Cf-Ray": "abc"})
        self.assertEqual(st, 403)

        # Valid signed Cloudflare Access JWT -> GET and JSON POST forwarded cleanly; non-JSON POST still refused!
        tok = _cf_token()
        st, _h, body = self._req("GET", "/api/v2/health", headers={"Host": CF_AUTHORITY, "Cf-Access-Jwt-Assertion": tok})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(body)["ok"])

        before_bad = len(self.upstream_hits)
        st, _h, _ = self._req(
            "POST", "/api/v2/marks",
            headers={"Host": CF_AUTHORITY, "Cf-Access-Jwt-Assertion": tok, "Content-Type": "text/plain"},
            body=b'{"action":"toggle"}',
        )
        self.assertEqual(st, 403)
        self.assertEqual(len(self.upstream_hits), before_bad)

        st, _h, body = self._req(
            "POST", "/api/v2/marks",
            headers={
                "Host": CF_AUTHORITY,
                "Cf-Access-Jwt-Assertion": tok,
                "Origin": CF_ORIGIN,
                "Sec-Fetch-Site": "same-origin",
                "Content-Type": "application/json",
            },
            body=b'{"action":"toggle","subject":"program:[ap:KHCNY3]","kind":"star"}',
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["body"]["kind"], "star")

        st, _h, body = self._req("GET", "/v2/", headers={
            "Host": CF_AUTHORITY, "Cf-Access-Jwt-Assertion": tok,
            "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document",
        })
        self.assertEqual(st, 200)
        self.assertIn(b"v2-app", body)

    def test_programs_pane_is_direct_mounted_on_desktop_and_phone(self):
        sessions_html = (PANE_DIR / "static" / "sessions.html").read_text(encoding="utf-8")
        self.assertIn('<div class="pane-title">Programs</div>', sessions_html)
        self.assertIn('<div class="pane-title">Conversation</div>', sessions_html)
        self.assertIn('<div class="pane-title">Rounds</div>', sessions_html)
        # Stage B: Programs direct-mounts the shared V2 pane module; the V1/V2 toggle + iframe are retired.
        # Desktop #sessions-notice, quota bar, and Standing Agents remain above #v2-programs-host.
        self.assertIn('id="v2-programs-host"', sessions_html)
        self.assertIn('src="/v2/v2-programs-pane.js"', sessions_html)
        host_idx = sessions_html.index('id="v2-programs-host"')
        for kept_above in ('<p id="sessions-notice" role="status" hidden></p>', 'id="quota-bar"', 'href="/standing-agents.css"', 'id="standing-agents"'):
            idx = sessions_html.find(kept_above)
            self.assertGreater(idx, 0, f"Missing desktop sidebar widget in sessions.html: {kept_above}")
            self.assertLess(idx, host_idx, f"{kept_above} must sit above #v2-programs-host")
        self.assertIn('src="/sessions-quota.js"', sessions_html)
        self.assertIn('src="/standing-agents.js"', sessions_html)
        for gone in (
            'id="v2-programs-toggle"',
            'id="v2-programs-frame"',
            'id="item-stars"',
            'src="/marks.js"',
            'src="/item-stars.js"',
            'src="/item-tags.js"',
            'src="/seen-latest.js"',
            'src="/quota-halt.js"',
        ):
            self.assertNotIn(gone, sessions_html)
        sessions_css = (PANE_DIR / "static" / "sessions.css").read_text(encoding="utf-8")
        self.assertIn("aside > #quota-bar, aside > #standing-agents { flex:none; }", sessions_css)
        # Desktop Conversation & Rounds direct-mount V2 shared core with zero iframes.
        self.assertIn('href="/v2/v2-widgets.css"', sessions_html)
        for src in ('/v2/markdown.js', '/v2/v2-marks-client.js', '/v2/v2-conversation-core.js', '/v2/v2-rounds-pane.js'):
            self.assertIn(f'src="{src}"', sessions_html)
        self.assertIn('id="v2-conv-host"', sessions_html)
        self.assertIn('id="v2-rounds-host"', sessions_html)
        for removed in (
            'id="v2-conversation-toggle"',
            'id="v2-conversation-frame"',
            'id="v2-rounds-toggle"',
            'id="v2-rounds-frame"',
            'id="history-events"',
            'id="history-ribbon"',
            'id="history-more-info"',
            'id="history-rounds"',
        ):
            self.assertNotIn(removed, sessions_html)

        # Phone /m direct-mounts the same shared Programs pane into #m-programs-host; m-programs.html is retired.
        m_html = (PANE_DIR / "static" / "m.html").read_text(encoding="utf-8")
        self.assertIn('id="m-programs-host"', m_html)
        self.assertIn('src="/v2/v2-programs-pane.js"', m_html)
        self.assertNotIn("m-programs-frame", m_html)
        self.assertNotIn("/m-programs.html", m_html)
        self.assertFalse((PANE_DIR / "static" / "m-programs.html").exists(), "m-programs.html must be deleted in Stage B")
        self.assertFalse((PANE_DIR / "static" / "m-programs.css").exists(), "m-programs.css must be deleted in Stage B")

    def test_m_programs_route_is_retired_from_every_server_registry(self):
        self.assertNotIn("m-programs.html", server.NAVIGATION_PAGES)
        self.assertNotIn("m-programs.html", server.HTML_ROUTE_MAP)
        self.assertNotIn("m-programs.html", server.GUARDED_HTML_ROUTES)
        # The /m page the phone actually loads is still a guarded navigation route.
        self.assertIn("m", server.NAVIGATION_PAGES)
        self.assertIn("m", server.GUARDED_HTML_ROUTES)

    def test_desktop_direct_mount_callbacks_503_loader_and_v1_conv_removal(self):
        sessions_js = (PANE_DIR / "static" / "sessions.js").read_text(encoding="utf-8")
        sessions_css = (PANE_DIR / "static" / "sessions.css").read_text(encoding="utf-8")

        # Direct-mount wiring + desktop callbacks + :9912-down HTTP 503 retry loader.
        self.assertIn("function wireV2Direct()", sessions_js)
        self.assertIn("mountV2Conversation", sessions_js)
        self.assertIn("mountV2Rounds", sessions_js)
        self.assertIn("desktopV2EditNote", sessions_js)
        self.assertIn("desktopV2Reply", sessions_js)
        self.assertIn("desktopV2ReadAloud", sessions_js)
        self.assertIn("desktopV2InspectTool", sessions_js)
        self.assertIn("v2-boot-unavail", sessions_js)
        self.assertIn("/api/v2/health", sessions_js)
        self.assertIn("'history-new-sub':'history-new-manager'", sessions_js)

        # Superseded desktop iframe / V1 conversation resume plumbing deleted cleanly.
        self.assertNotIn("function resumeV1Conversation()", sessions_js)
        self.assertNotIn("v2-conversation-frame", sessions_js)
        self.assertNotIn("v2-rounds-frame", sessions_js)
        self.assertNotIn("event.data.type==='v2-jump-turn'", sessions_js)
        self.assertNotIn("event.data.type==='v2-jump-latest'", sessions_js)

        # Overlay CSS lets V1's existing New Manager / Sub-session dialog render cleanly above direct-mounted V2 Conversation.
        self.assertIn("#history > #history-topbar:has(#history-new-slot", sessions_css)
        self.assertIn(".v2-host", sessions_css)
        self.assertNotIn("#v2-conversation-frame", sessions_css)
        self.assertNotIn("#v2-rounds-frame", sessions_css)
        self.assertNotIn("#history-ribbon", sessions_css)

        # Desktop Tool Inspector exposes minimal showV2Tool on-demand V2 reader with calm 503 handling and zero /m touch.
        tool_insp_js = (PANE_DIR / "static" / "tool-inspector.js").read_text(encoding="utf-8")
        self.assertIn("function showV2Tool(", tool_insp_js)
        self.assertIn("showV2Tool,", tool_insp_js)
        self.assertIn("if (selected?.v2) return;", tool_insp_js)
        self.assertIn("if (selected.v2) { unhold(); return; }", tool_insp_js)
        self.assertIn("Manager App V2 unavailable (restarting?)", tool_insp_js)
        m_html = (PANE_DIR / "static" / "m.html").read_text(encoding="utf-8")
        self.assertNotIn("tool-inspector.js", m_html)

    def test_stage_a_and_track_2_direct_mount_rounds_and_phone_adoption(self):
        """Leg 9 Stage A + Leg 10 Track 2 + Stage B: BOTH desktop and phone /m direct-mount unified V2
        Conversation, Rounds AND Programs with zero iframes, retiring desktop ★ Starred, phone
        #m-starred/#m-view-starred, V1 /m chat polling and the V1 Running tab."""
        index_html = (PANE_DIR / "static" / "index.html").read_text(encoding="utf-8")
        app_js = (PANE_DIR / "static" / "app.js").read_text(encoding="utf-8")
        style_css = (PANE_DIR / "static" / "style.css").read_text(encoding="utf-8")
        sessions_html = (PANE_DIR / "static" / "sessions.html").read_text(encoding="utf-8")
        sessions_js = (PANE_DIR / "static" / "sessions.js").read_text(encoding="utf-8")
        sessions_css = (PANE_DIR / "static" / "sessions.css").read_text(encoding="utf-8")
        m_html = (PANE_DIR / "static" / "m.html").read_text(encoding="utf-8")
        m_js = (PANE_DIR / "static" / "m.js").read_text(encoding="utf-8")
        m_css = (PANE_DIR / "static" / "m.css").read_text(encoding="utf-8")
        glare_css = (PANE_DIR / "static" / "glare.css").read_text(encoding="utf-8")

        # Superseded desktop ★ Starred panel & toggle stay removed.
        self.assertNotIn('data-pane-toggle="stars"', index_html)
        self.assertNotIn("'stars'", app_js)
        self.assertNotIn("stars-on", app_js)
        self.assertNotIn("hide-stars", style_css)
        for dead in ('id="stars-pane"', 'id="stars-divider"', 'id="pane-stars"', 'id="ribbon-stars"'):
            self.assertNotIn(dead, sessions_html)
        self.assertNotIn("function starsChanged(", sessions_js)
        self.assertNotIn("function showStar(", sessions_js)
        self.assertNotIn("#stars-pane", sessions_css)
        self.assertNotIn("#ribbon-stars", sessions_css)

        # Track 2: phone /m direct-mounts V2 Conversation (#m-messages) and unified Rounds (#m-rounds-host), zero iframes.
        v2_css_idx = m_html.find('href="/v2/v2-widgets.css"')
        glare_css_idx = m_html.find('href="/glare.css"')
        self.assertGreater(v2_css_idx, 0, "m.html must load /v2/v2-widgets.css")
        self.assertGreater(glare_css_idx, v2_css_idx, "/v2/v2-widgets.css MUST load before /glare.css")
        for src in ('/v2/markdown.js', '/v2/v2-marks-client.js', '/v2/v2-conversation-core.js', '/v2/v2-rounds-pane.js'):
            self.assertIn(f'src="{src}"', m_html)
        self.assertIn('id="m-rounds-host"', m_html)
        # No V2 conversation or rounds iframes in /m.
        self.assertNotIn("/v2/?embed=", m_html)
        self.assertNotIn("v2-conversation-frame", m_html)
        self.assertNotIn("v2-rounds-frame", m_html)

        # Track 2 C7 deletion: #m-starred, #m-view-starred, #m-stars, and V1 chat/rounds/starred script tags removed from /m.
        for removed_m in (
            'id="m-starred"',
            'id="m-view-starred"',
            'id="m-stars"',
            'id="m-rounds-list"',
            'id="m-thinking-mode"',
            'id="m-thinking-height"',
            'src="/item-stars.js"',
            'src="/item-tags.js"',
            'src="/seen-latest.js"',
            'src="/conversation-reader.js"',
            'src="/conversation.js"',
            'src="/conversation-selection.js"',
            'src="/rounds-timing.js"',
        ):
            self.assertNotIn(removed_m, m_html, f"Superseded V1 markup/script still present in m.html: {removed_m}")

        # Track 2 m.js wiring: direct-mount V2, /api/v2/managers, on-demand /api/claude/target?executionId=, 503 & keyboard shell.
        for expected in (
            "function wirePhoneV2Direct()",
            "mountV2Conversation",
            "mountV2Rounds",
            "showManagersDropdown:false",
            "function ensureHostAuthority(",
            "/api/claude/target?",
            "/api/v2/managers",
            "/api/v2/health",
            "phoneV2InspectTool",
            "v2-phone-tool-details",
            "phoneV2EditNote",
            "phoneV2Reply",
            "phoneV2ReadAloud",
            "phoneV2OpenDecision",
            ".v2-mark-btn, .v2-read-btn, .v2-reply-btn",
            "beforePatch:",
            "afterPatch:",
            "attachViewport",
            "v2-boot-unavail",
        ):
            self.assertIn(expected, m_js, f"Missing Track 2 wiring in m.js: {expected}")

        # Track 2 C7 deletion in m.js: zero V1 list polling, zero V1 chat reader/model/cardsLoop/item-stars callers.
        for dead_js in (
            "function phoneReadChat(",
            "function phoneOutline(",
            "function paintFromModel(",
            "function makeRow(",
            "function paintRoundsSheet(",
            "function renewBinding(",
            "function cardsLoop(",
            "request('/api/claude/sessions?",
            "programs?role=Manager",
            "opcItemStars",
            "opcSeenLatest",
            "opcConversationSelection",
            "opcConversationReader",
            "opcConversation.",
        ):
            self.assertNotIn(dead_js, m_js, f"Superseded V1 code still present in m.js: {dead_js}")

        # Outdoor glare mode lifts .v2-mount small-print sizes on phone and drops dead #m-starred/#m-rounds-list rules.
        self.assertIn(':root[data-glare="on"] .v2-mount', glare_css)
        self.assertNotIn("#m-starred", glare_css)
        self.assertNotIn("#m-rounds-list", glare_css)
        self.assertNotIn("#m-starred", m_css)
        self.assertNotIn("#m-view-starred", m_css)
        self.assertIn("#m-rounds-host", m_css)
        self.assertIn(".v2-phone-tool-details", m_css)

        # Stage B: Programs is direct-mounted on both surfaces; the V1 Running tab, its strip, and unused
        # desktop V1 marks/stars/tags/seen-latest scripts are retired from sessions.html.
        self.assertNotIn('id="item-stars"', sessions_html)
        self.assertIn('id="sessions-notice"', sessions_html)
        self.assertIn('id="v2-programs-host"', sessions_html)
        self.assertNotIn("sidebarOnly", sessions_js)
        self.assertIn('id="m-programs-host"', m_html)
        for retired in ('id="m-programs-frame"', 'id="m-view-running"', 'id="m-running-strip"', 'id="m-running"'):
            self.assertNotIn(retired, m_html)
        self.assertIn('id="m-view-context"', m_html)
        self.assertIn('id="m-view-glimpse"', m_html)
        self.assertIn('id="m-composer"', m_html)
        for shared_after_stage_b in ("m.js", "glare.css", "conversation-reader.js", "item-stars.js", "item-tags.js", "seen-latest.js"):
            self.assertTrue((PANE_DIR / "static" / shared_after_stage_b).is_file(), f"Shared file missing: {shared_after_stage_b}")
        for retired_asset in ("conversation.js", "conversation-row.js", "conversation-selection.js", "conversation-rounds.js", "conversation-presenter.js", "conversation-presenter.css", "m-programs.html", "m-programs.css"):
            self.assertFalse((PANE_DIR / "static" / retired_asset).exists(), f"Retired V1 asset still on disk: {retired_asset}")

    def test_claude_target_authority_by_execution_id_live_archived_agy_and_errors(self):
        """Track 2 Seam C: GET /api/claude/target?executionId=<id> mints targetRef/sessionRef/scopeRef under
        control_lock only (zero history lock, zero list scan) for live/terminal Claude and Neon Managers."""
        import claude_live

        facade = claude_live.ClaudeFacade.__new__(claude_live.ClaudeFacade)
        facade.control_lock = threading.RLock()
        facade._operation = claude_live._OperationState()
        facade.store_ref = "store-ref-test"
        facade.names = None
        facade.clock = lambda: 1700000000.0
        facade._refs = {}
        facade._rev_refs = {}

        def fake_ref(kind, key):
            token_key = (kind, key)
            if token_key not in facade._refs:
                tok = f"{kind}_{len(facade._refs) + 1:024d}"
                facade._refs[token_key] = tok
                facade._rev_refs[tok] = (kind, key)
            return facade._refs[token_key]

        facade._ref = fake_ref
        facade._has_live = lambda r: r in facade._rev_refs
        facade._get_target = lambda r: facade._rev_refs[r]
        facade._successor_for = lambda st: (None, True)
        facade._label = lambda st, ex: st.get("label") or ex
        facade._live_state = lambda st: {"state": st.get("state"), "backend": st.get("backend", "claude")}
        facade._capabilities = lambda st: {"nativeInput": not st.get("archived"), "controls": st.get("backend") != "antigravity", "reconnect": bool(st.get("archived"))}
        facade._authority = lambda archived: "archived" if archived else "live"
        facade._lifecycle_word = lambda st: "sleeping" if st.get("archived") else "live"
        facade._reconnect_blockers = lambda st: []
        facade._terminal = lambda st: bool(st.get("archived"))

        uid_live = "11111111-2222-3333-4444-555555555555"
        uid_arch = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        uid_agy = "99999999-8888-7777-6666-555555555555"
        cc_live = f"cc-{uid_live}"
        cc_arch = f"cc-{uid_arch}"
        agy_live = f"agy-{uid_agy}"

        cards = {
            cc_live: {"execution_id": cc_live, "generation": 3, "role": "Manager", "state": "idle", "cwd": "/tmp", "label": "Manager-Session-318", "archived": False},
            cc_arch: {"execution_id": cc_arch, "generation": 2, "role": "Manager", "state": "sleeping", "cwd": "/tmp", "label": "Manager-Session-310", "archived": True},
            agy_live: {"execution_id": agy_live, "generation": 1, "role": "Manager", "backend": "antigravity", "state": "idle", "cwd": "/tmp", "label": "Manager-Session-319", "archived": False},
        }
        lookups = []

        def fake_card_state(ex):
            lookups.append(ex)
            return cards.get(ex)

        facade._card_state = fake_card_state

        # Live Claude Manager mints targetRef of kind 'target'.
        res_live = facade.target_authority(executionId=cc_live)
        self.assertEqual(res_live["status"], "authority")
        self.assertEqual(res_live["backend"], "claude")
        self.assertEqual(res_live["executionId"], cc_live)
        self.assertEqual(res_live["generation"], 3)
        self.assertTrue(res_live["targetRef"].startswith("target_"))
        self.assertEqual(res_live["targetInfo"]["uuid"], uid_live)
        self.assertEqual(res_live["targetInfo"]["lifecycle"], "live")
        self.assertIsNone(res_live["targetInfo"]["leafRef"])
        self.assertEqual(lookups, [cc_live])

        # Terminal/sleeping Claude Manager mints targetRef of kind 'archive' with reconnect capability.
        res_arch = facade.target_authority(executionId=cc_arch)
        self.assertEqual(res_arch["executionId"], cc_arch)
        self.assertEqual(res_arch["generation"], 2)
        self.assertTrue(res_arch["targetRef"].startswith("archive_"))
        self.assertTrue(res_arch["targetInfo"]["archived"])
        self.assertTrue(res_arch["targetInfo"]["capabilities"]["reconnect"])

        # Antigravity/Neon Manager resolves backend='antigravity' cleanly.
        res_agy = facade.target_authority(executionId=agy_live)
        self.assertEqual(res_agy["backend"], "antigravity")
        self.assertEqual(res_agy["executionId"], agy_live)
        self.assertEqual(res_agy["targetInfo"]["backend"], "antigravity")

        # Invalid executionId -> 400 schema; mixed params -> 400 schema; unknown executionId -> 409 stale.
        with self.assertRaises(claude_live.ReaderError) as bad_id:
            facade.target_authority(executionId="ses_notahostid")
        self.assertEqual(bad_id.exception.code, 400)
        self.assertEqual(bad_id.exception.status, "schema")

        with self.assertRaises(claude_live.ReaderError) as mixed:
            facade.target_authority(targetRef=res_live["targetRef"], executionId=cc_live)
        self.assertEqual(mixed.exception.code, 400)
        self.assertEqual(mixed.exception.status, "schema")

        with self.assertRaises(claude_live.ReaderError) as missing:
            facade.target_authority(executionId="cc-00000000-0000-0000-0000-000000000000")
        self.assertEqual(missing.exception.code, 409)
        self.assertEqual(missing.exception.status, "stale")

        # HTTP route /api/claude/target?executionId=<id> validates query param & forwards to facade.target_authority.
        self.httpd.claude_reader = facade
        try:
            st, _h, body = self._req("GET", f"/api/claude/target?executionId={cc_live}")
            self.assertEqual(st, 200)
            payload = json.loads(body)
            self.assertEqual(payload["executionId"], cc_live)
            self.assertEqual(payload["generation"], 3)
            self.assertEqual(payload["targetRef"], res_live["targetRef"])

            st_bad, _h, _ = self._req("GET", "/api/claude/target?executionId=not-a-valid-id")
            self.assertEqual(st_bad, 400)

            st_mix, _h, _ = self._req("GET", f"/api/claude/target?executionId={cc_live}&targetRef={res_live['targetRef']}")
            self.assertEqual(st_mix, 400)
        finally:
            del self.httpd.claude_reader

    def test_compute_server_python_closure_singleflight_and_warm_precompute(self):
        """Concurrent post-push requests must compute _compute_server_python_closure once (zero ast.parse stampede)."""
        root0 = Path(self.temp.name) / "c0"
        root1 = Path(self.temp.name) / "c1"
        for r in (root0, root1):
            (r / "transcription-pane" / "static").mkdir(parents=True)
            (r / "transcription-pane" / "server.py").write_text("x = 1\n", encoding="utf-8")
            (r / "transcription-pane" / "static" / "app.js").write_text("console.log(1);\n", encoding="utf-8")

        c0 = {"commit": "a" * 40, "root": str(root0)}
        c1 = {"commit": "b" * 40, "root": str(root1)}

        class FakeServer:
            pass

        srv = FakeServer()
        call_count = 0
        count_lock = threading.Lock()
        barrier = threading.Barrier(8)

        def slow_closure(c0_root):
            nonlocal call_count
            with count_lock:
                call_count += 1
            time.sleep(0.08)
            return frozenset({"transcription-pane/server.py"})

        results = []
        errors = []

        def worker():
            try:
                barrier.wait(timeout=5)
                results.append(server._server_compat(srv, c0, c1))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with patch.object(server, "_compute_server_python_closure", side_effect=slow_closure):
            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        self.assertTrue(all(r.compatible for r in results))
        self.assertEqual(call_count, 1, f"expected singleflight closure computation, got {call_count}")

        # Startup precomputation warms closure cache before any post-push request arrives.
        srv2 = FakeServer()
        warm_calls = 0

        def count_closure(c0_root):
            nonlocal warm_calls
            warm_calls += 1
            return frozenset({"transcription-pane/server.py"})

        with patch.object(server, "_compute_server_python_closure", side_effect=count_closure):
            server._warm_server_python_closure(srv2, c0)
            self.assertEqual(warm_calls, 1)
            res = server._server_compat(srv2, c0, c1)
            self.assertTrue(res.compatible)
            self.assertEqual(warm_calls, 1, "post-push _server_compat should reuse startup-warmed closure")

    def test_leg11_desktop_v1_script_removal_sessions_boot_and_c8_jump_seams(self):
        """Leg 11 remediation + Stage B: sessions.html loads ZERO desktop V1 conversation*.js/css tags, the six
        V1 conversation* files are deleted from disk (conversation-reader.js stays for index.html/app.js/m.js),
        sessions.js boots cleanly with zero conversation*.js globals and direct-mounts V2 Programs, passes
        object {sessionId, subject, seq} to jumpToTurn, omits expected_version on C8 base saves, uses afterSave
        for merged/displaced without hallucinated versions hooks, and restores opc-v2-toggle beacons."""
        sessions_html = (PANE_DIR / "static" / "sessions.html").read_text(encoding="utf-8")
        sessions_js = (PANE_DIR / "static" / "sessions.js").read_text(encoding="utf-8")

        for deleted_asset in (
            "conversation-presenter.css",
            "conversation-row.js",
            "conversation.js",
            "conversation-selection.js",
            "conversation-rounds.js",
            "conversation-presenter.js",
        ):
            self.assertNotIn(deleted_asset, sessions_html, f"Dead desktop V1 tag still in sessions.html: {deleted_asset}")
            self.assertFalse((PANE_DIR / "static" / deleted_asset).exists(), f"Stage B retired V1 file still on disk: {deleted_asset}")
        self.assertNotIn("conversation-reader.js", sessions_html)
        self.assertTrue((PANE_DIR / "static" / "conversation-reader.js").is_file(), "conversation-reader.js must stay for index.html/app.js/m.js")
        self.assertFalse((PANE_DIR / "static" / "m-programs.html").exists(), "m-programs.html is retired in Stage B")

        # Dead desktop V1 conversation and sidebar/inventory/marks/cards functions excised cleanly; beacons intact.
        for dead_fn in (
            "function desktopPresenter(",
            "function makeRow(",
            "function updateRow(",
            "function paintRoundsPanel(",
            "function latestBadge(",
            "function reconnect(",
            "function loadManagerFamily(",
            "function positionWhenReady(",
            "function programPosition(",
            "function inventory(",
            "function lineageTree(",
            "function list(",
            "function ocList(",
            "function poll(",
            "function startCards(",
            "opcMarks.kind(",
            "opcProgramPosition",
        ):
            self.assertNotIn(dead_fn, sessions_js)
        self.assertIn("id=opc-pane@roundsHost,\n    //   slice_labels=opc-rounds,opc-pane,opc-v2,opc-v2-toggle,", sessions_js)
        self.assertIn("id=opc-v2@wireV2Direct,\n    //   slice_labels=opc-pane,opc-v2,opc-v2-toggle,opc-v2-programs,opc-v2-conversation,opc-v2-rounds,", sessions_js)

        # Execute real sessions.js inside Node VM against sessions.html (ZERO conversation*.js globals).
        static_dir = str(PANE_DIR / "static")
        node_script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const staticDir = process.argv[1];
const sessionsHtml = fs.readFileSync(path.join(staticDir, 'sessions.html'), 'utf8');
const sessionsJs = fs.readFileSync(path.join(staticDir, 'sessions.js'), 'utf8');

function makeEl(id, tag='div') {
  const classes = new Set();
  const flatten = ns => ns.flatMap(n => (n && n._isFrag) ? n.children : [n]);
  return {
    id, tagName: tag.toUpperCase(), dataset: {}, style: {}, hidden: false, textContent: '', innerHTML: '', value: '',
    checked: false, disabled: false, children: [],
    classList: {
      add: (...cs) => cs.forEach(c => classes.add(c)),
      remove: (...cs) => cs.forEach(c => classes.delete(c)),
      toggle: (c, v) => v === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (v ? classes.add(c) : classes.delete(c)),
      contains: c => classes.has(c),
    },
    setAttribute(k, v) { this[k] = v; },
    getAttribute(k) { return this[k] ?? null; },
    addEventListener() {},
    removeEventListener() {},
    append(...ns) { this.children.push(...flatten(ns)); },
    replaceChildren(...ns) { this.children = flatten(ns); },
    querySelector: () => null,
    querySelectorAll: () => [],
    closest: () => null,
    getBoundingClientRect: () => ({ top: 0, bottom: 100, left: 0, right: 100, width: 100, height: 100 }),
    focus() {},
  };
}

function boot(pageHtml, pageUrl, withV2) {
  const byId = new Map();
  for (const m of pageHtml.matchAll(/\bid="([^"]+)"/g)) byId.set(m[1], makeEl(m[1]));
  const st = { noteOpts: null, jumpArgs: [], posted: [], programsOpts: null, convOpts: null, roundsOpts: null, nextRes: null, convSessions: [], progSessions: [] };
  const doc = {
    readyState: 'complete',
    documentElement: makeEl('html', 'html'),
    body: makeEl('body', 'body'),
    getElementById: id => byId.get(id) || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: tag => makeEl('', tag),
    createDocumentFragment: () => ({ _isFrag: true, children: [], append(...ns) { this.children.push(...ns); } }),
    addEventListener() {},
    removeEventListener() {},
  };
  if (pageHtml.includes('data-sidebar-only="1"')) doc.body.dataset.sidebarOnly = '1';
  const sandbox = {
    console, setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {}, URL, URLSearchParams,
    AbortController, TextDecoder, TextEncoder, Map, Set, Promise, Date, Math, JSON, Error, RegExp, Object, Array, Number, String, Boolean,
    fetch: async () => ({
      ok: true, status: 200,
      text: async () => JSON.stringify({ ok: true, schemaVersion: 1, backend: 'claude', rows: [], sessions: [], groups: [], revision: 1 }),
      json: async () => ({ ok: true }),
    }),
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { search: '', pathname: pageUrl, origin: 'http://127.0.0.1:9911', href: 'http://127.0.0.1:9911' + pageUrl },
    document: doc,
    window: null,
    opcNoteEditor: { open(opts) { st.noteOpts = opts; return true; } },
  };
  if (withV2) {
    sandbox.opcV2Marks = {
      createMarksClient() {
        return {
          fetchJson: async () => ({ ok: true, note: 'old', note_version: 4 }),
          fetchManagers: async () => ({ ok: true, managers: [] }),
          postMark: async (payload) => { st.posted.push(payload); return st.nextRes || { ok: true, outcome: 'saved', note_version: 5 }; },
          subscribe: () => () => {},
          destroy() {},
        };
      },
    };
    sandbox.opcV2Programs = {
      mountV2Programs(_h, opts) {
        st.programsOpts = opts;
        return { setActiveSession(id) { st.progSessions.push(id); }, setVisible() {}, revealSession() { return true; }, refresh() {}, getState() { return {}; }, destroy() {} };
      },
    };
    sandbox.opcV2Conversation = {
      mountV2Conversation(_h, opts) {
        st.convOpts = opts;
        return { setSession(id) { st.convSessions.push(id); }, setStatus() {}, jumpToTurn(arg) { st.jumpArgs.push(arg); }, jumpLatest() {}, destroy() {} };
      },
    };
    sandbox.opcV2Rounds = {
      mountV2Rounds(_h, opts) {
        st.roundsOpts = opts;
        return { setSession() {}, setVisible() {}, destroy() {} };
      },
    };
  }
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  doc.defaultView = sandbox;
  vm.runInNewContext(sessionsJs, sandbox, { filename: 'sessions.js' });
  return { sandbox, byId, st };
}

(async () => {
  // Desktop sessions.html boots with ZERO opcConversation* globals and direct-mounts Programs, Conversation and Rounds.
  const desk = boot(sessionsHtml, '/sessions.html', true);
  if (!desk.st.programsOpts || !desk.st.convOpts || !desk.st.roundsOpts) throw new Error('V2 direct modules did not mount');
  if (desk.st.programsOpts.mode !== 'desktop' || desk.st.programsOpts.showNewButtons !== true) {
    throw new Error('Programs mount options wrong: ' + JSON.stringify(desk.st.programsOpts));
  }

  // 1. showTurn passes object { sessionId, subject, seq }.
  await desk.sandbox.opcShowTurn({ session: { descriptor: { backend: 'claude', uuid: 'abc' } }, key: 'turn:cc-abc@m1', seq: 7 });
  if (desk.st.jumpArgs[0]?.sessionId !== 'cc-abc' || desk.st.jumpArgs[0]?.subject !== 'turn:cc-abc@m1' || desk.st.jumpArgs[0]?.seq !== 7) {
    throw new Error('showTurn bad jump arg: ' + JSON.stringify(desk.st.jumpArgs[0]));
  }

  // 2. Rounds onJumpTurn passes object { sessionId, subject, seq }.
  desk.st.roundsOpts.callbacks.onJumpTurn({ sessionId: 'cc-abc', subject: 'turn:cc-abc@m2', seq: 9 });
  if (desk.st.jumpArgs[1]?.sessionId !== 'cc-abc' || desk.st.jumpArgs[1]?.subject !== 'turn:cc-abc@m2' || desk.st.jumpArgs[1]?.seq !== 9) {
    throw new Error('onJumpTurn bad jump arg: ' + JSON.stringify(desk.st.jumpArgs[1]));
  }

  // 3. desktopV2EditNote omits expected_version when base is supplied, has no hallucinated versions option,
  // sends action:'set' on empty clear with base, and surfaces 'displaced' / 'merged' via afterSave.
  desk.st.nextRes = { ok: true, outcome: 'displaced', kept_version_id: 'kv-1', note_version: 5 };
  desk.st.convOpts.callbacks.onEditNote({ subject: 'turn:cc-abc@m1', note: 'base text', note_version: 4, session_id: 'cc-abc' });
  if (!desk.st.noteOpts) throw new Error('opcNoteEditor.open not called');
  if ('versions' in desk.st.noteOpts) throw new Error('hallucinated versions option present');
  const res1 = await desk.st.noteOpts.save('new text', { text: 'new text', base: 'base text', operationId: 'op-1', retry: false });
  if ('expected_version' in desk.st.posted[0]) throw new Error('expected_version must be omitted when base supplied');
  if (desk.st.posted[0].base !== 'base text' || desk.st.posted[0].operation_id !== 'op-1') throw new Error('missing C8 base/op');
  desk.st.noteOpts.afterSave(res1);
  if (!desk.byId.get('sessions-notice').textContent.includes('version')) throw new Error('displaced notice missing');
  if (desk.byId.get('sessions-notice').hidden !== false) throw new Error('displaced notice stayed hidden');

  // Empty clear with base sends action:'set' (not 'clear') so MarkStore.put_note enforces base.
  desk.st.nextRes = { ok: true, outcome: 'merged', note_version: 6 };
  const res2 = await desk.st.noteOpts.save('', { text: '', base: 'new text', operationId: 'op-2', retry: true });
  if (desk.st.posted[1].action !== 'set' || desk.st.posted[1].value !== '' || desk.st.posted[1].base !== 'new text' || desk.st.posted[1].retry !== true) {
    throw new Error('empty clear with base failed: ' + JSON.stringify(desk.st.posted[1]));
  }
  if ('expected_version' in desk.st.posted[1]) throw new Error('expected_version leaked on repeat save');
  desk.st.noteOpts.afterSave(res2);
  if (!desk.byId.get('sessions-notice').textContent.includes('merged')) throw new Error('merged notice missing');

  // 4. opcSidebar.shown() returns boolean visibility (standing-agents.js checks === false).
  if (desk.sandbox.opcSidebar.shown() !== true) throw new Error('opcSidebar.shown() must return true initially');
  if (desk.sandbox.opcSidebar.shown(false) !== false) throw new Error('opcSidebar.shown(false) must return false');
  if (desk.sandbox.opcSidebar.shown() !== false) throw new Error('opcSidebar.shown() must stay false while hidden');
  if (desk.sandbox.opcSidebar.shown(true) !== true) throw new Error('opcSidebar.shown(true) must return true');

  // 5. opcSidebar.openRunning routes 's:' + sid (Allocator / Inbox Standing Agents) straight to selectFromV2(sid).
  const openedInbox = desk.sandbox.opcSidebar.openRunning('s:ses_inbox0001abcd');
  if (!openedInbox || openedInbox.key !== 's:ses_inbox0001abcd') throw new Error('openRunning inbox failed: ' + JSON.stringify(openedInbox));
  if (!desk.st.convSessions.includes('ses_inbox0001abcd') || !desk.st.progSessions.includes('ses_inbox0001abcd')) {
    throw new Error('openRunning did not select inbox in V2: ' + JSON.stringify({ conv: desk.st.convSessions, prog: desk.st.progSessions }));
  }
  const openedAlloc = desk.sandbox.opcSidebar.openRunning('s:cc-24c06f08-958c-4225-ae2b-9bc83632d943');
  if (!openedAlloc || !desk.st.convSessions.includes('cc-24c06f08-958c-4225-ae2b-9bc83632d943')) {
    throw new Error('openRunning allocator failed: ' + JSON.stringify(openedAlloc));
  }
  if (desk.sandbox.opcSidebar.openRunning('p:NOPE00') !== null || desk.sandbox.opcSidebar.openRunning('s:') !== null) {
    throw new Error('openRunning should return null for non-session keys');
  }

  process.stdout.write('OK\n');
})().catch(e => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(["node", "-e", node_script, static_dir], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, f"Node VM check failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("OK", proc.stdout)

    def test_leg15_v2_desktop_excision_composer_watch_and_current_manager_handoff(self):
        """Leg 15 (Dual Tower #2 Seat A/B blockers 1-3):
        1. Negative proof with #v2-programs-host present: zero /api/marks/*, zero opcMarks.kind,
           zero /api/claude/sessions?role=Manager, zero /api/opencode/programs, zero 25 s positionWhenReady
           spinning (opcProgramPosition absent), and zero V1 capture-phase click/change/keydown/pointerdown listeners.
        2. Production-path Blocker 2: composer-only opcDesktopView.watchComposer holds strictly one
           /api/cards?ids=<id>&since=V&hold=25 request when app.js registers a Manager, delivers
           busy/idle/closedResumable/gone transitions into real app.js applyClaudeCard, and stops cleanly
           on watchComposer(null) and pagehide.
        3. Production-path Blocker 3: opcCurrentManager.open(id) sets app.js state.pendingTarget
           synchronously before returning true (satisfying app.js:1354-1356 for Claude & OpenCode),
           returns false cleanly when Claude host authority is uncached, and supports forReply."""
        tests_dir = str(PANE_DIR / "tests")
        static_dir = str(PANE_DIR / "static")
        node_script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = process.argv[1];
const testsDir = process.argv[2];
const { pane } = require(path.join(testsDir, 'pane-fixture.cjs'));
const sessionsHtml = fs.readFileSync(path.join(staticDir, 'sessions.html'), 'utf8');
const sessionsJs = fs.readFileSync(path.join(staticDir, 'sessions.js'), 'utf8');

function makeEl(id, tag = 'div') {
  const classes = new Set();
  const listeners = new Map();
  const flatten = ns => ns.flatMap(n => (n && n._isFrag) ? n.children : [n]);
  return {
    id, tagName: tag.toUpperCase(), dataset: {}, style: {}, hidden: false, textContent: '', innerHTML: '', value: '',
    checked: false, disabled: false, children: [],
    classList: {
      add: (...cs) => cs.forEach(c => classes.add(c)),
      remove: (...cs) => cs.forEach(c => classes.delete(c)),
      toggle: (c, v) => v === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (v ? classes.add(c) : classes.delete(c)),
      contains: c => classes.has(c),
    },
    setAttribute(k, v) { this[k] = v; },
    getAttribute(k) { return this[k] ?? null; },
    addEventListener(type, fn, opts) { (listeners.get(type) || listeners.set(type, []).get(type)).push({ fn, opts }); },
    removeEventListener() {},
    append(...ns) { this.children.push(...flatten(ns)); },
    replaceChildren(...ns) { this.children = flatten(ns); },
    querySelector: () => null,
    querySelectorAll: () => [],
    closest: () => null,
    getBoundingClientRect: () => ({ top: 0, bottom: 100, left: 0, right: 100, width: 100, height: 100 }),
    focus() {},
  };
}

const flush = () => new Promise(r => setImmediate(r));
async function settle(cond, limit = 60) {
  for (let i = 0; i < limit; i++) {
    if (cond()) return;
    await flush();
  }
  throw new Error('condition not reached');
}

(async () => {
  // Real app.js fixture (parent editor frame).
  const app = pane();
  const ref = c => c.repeat(32);
  const oldUuid = '11111111-1111-4111-8111-111111111111';
  const curUuid = '22222222-2222-4222-8222-222222222222';
  const curExec = 'cc-' + curUuid;
  const oldExec = 'cc-' + oldUuid;
  const ocMgrId = 'ses_mgr00000001';
  const curTargetRef = ref('C');
  const oldTargetRef = ref('O');

  app.api.state.backend = 'claude';
  app.api.state.claudeTarget = {
    schemaVersion: 1, backend: 'claude', targetRef: oldTargetRef, storeRef: ref('S'), sessionRef: ref('J'),
    scopeRef: ref('M'), leafRef: ref('L'), fileEpoch: ref('E'), uuid: oldUuid, leafUuid: null, source: 'host',
    scope: 'main', title: 'Manager-Session-402', executionId: oldExec, generation: 1, role: 'Manager',
    lifecycle: 'live', state: 'ready', capabilities: { nativeInput: true, controls: true, reconnect: false },
  };
  app.api.state.claudeTargetHint = app.api.state.claudeTarget;

  // Sessions iframe sandbox with instrumented fetch, timers, listeners, and a trap opcMarks global.
  const byId = new Map();
  for (const m of sessionsHtml.matchAll(/\bid="([^"]+)"/g)) byId.set(m[1], makeEl(m[1]));
  const docListeners = [];
  const winListeners = new Map();
  const intervals = [];
  const timeouts = [];
  const fetched = [];
  const cardsQueue = [];
  let cardsInFlight = 0;
  let maxCardsInFlight = 0;
  let cardsAborted = 0;
  let marksKindCalls = 0;
  let managers = [];
  let managerListeners = [];
  let allowTargetAuthority = false;
  const postedToParent = [];

  const doc = {
    readyState: 'complete',
    hidden: false,
    documentElement: makeEl('html', 'html'),
    body: makeEl('body', 'body'),
    getElementById: id => byId.get(id) || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: tag => makeEl('', tag),
    createDocumentFragment: () => ({ _isFrag: true, children: [], append(...ns) { this.children.push(...ns); } }),
    addEventListener(type, fn, opts) { docListeners.push({ type, fn, opts }); },
    removeEventListener() {},
  };

  function emitManagers(next) {
    managers = next;
    for (const fn of managerListeners) fn({ type: 'managers', managers });
  }

  let stConvOpts = null;
  let stProgOpts = null;
  const parentProxy = {
    opcTargetIntent: intent => app.ctx.opcTargetIntent(intent),
    postMessage: msg => postedToParent.push(msg),
    opcToolInspector: { held: () => null },
  };

  const sandbox = {
    console, URL, URLSearchParams, AbortController, TextDecoder, TextEncoder, Map, Set, Promise, Date, Math, JSON, Error, RegExp, Object, Array, Number, String, Boolean,
    setTimeout(fn, ms) { const t = setTimeout(fn, ms); timeouts.push(ms); return t; },
    clearTimeout,
    setInterval(fn, ms) { intervals.push(ms); return 1; },
    clearInterval() {},
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { search: '', pathname: '/sessions.html', origin: 'http://127.0.0.1:9911', href: 'http://127.0.0.1:9911/sessions.html' },
    origin: 'http://127.0.0.1:9911',
    document: doc,
    frameElement: { id: 'claude-sessions-frame', closest: () => null },
    parent: parentProxy,
    addEventListener(type, fn, opts) { (winListeners.get(type) || winListeners.set(type, []).get(type)).push({ fn, opts }); },
    removeEventListener() {},
    // Deliberate trap: even if opcMarks somehow existed, excised sessions.js must NEVER call opcMarks.kind().
    opcMarks: { kind(name) { marksKindCalls++; throw new Error('opcMarks.kind called: ' + name); } },
    opcNoteEditor: { configure() {}, open() { return true; } },
    opcV2Marks: {
      createMarksClient() {
        return {
          fetchJson: async () => ({ ok: true }),
          fetchManagers: async () => ({ ok: true, managers }),
          getManagers: () => managers,
          postMark: async () => ({ ok: true }),
          subscribe(fn) { managerListeners.push(fn); return () => {}; },
          destroy() {},
        };
      },
    },
    opcV2Programs: {
      mountV2Programs(_h, opts) {
        stProgOpts = opts;
        return { setActiveSession() {}, setVisible() {}, revealSession() { return true; }, refresh() {}, getState() { return { programs: [] }; }, destroy() {} };
      },
    },
    opcV2Conversation: {
      mountV2Conversation(_h, opts) {
        stConvOpts = opts;
        return { setSession() {}, setStatus() {}, jumpToTurn() {}, jumpLatest() {}, destroy() {} };
      },
    },
    opcV2Rounds: {
      mountV2Rounds() { return { setSession() {}, setVisible() {}, destroy() {} }; },
    },
    fetch(url, options = {}) {
      const u = String(url);
      fetched.push(u);
      if (u.startsWith('/api/marks/')) throw new Error('Forbidden V1 marks fetch: ' + u);
      if (u.startsWith('/api/claude/sessions')) throw new Error('Forbidden V1 claude sessions fetch: ' + u);
      if (u.startsWith('/api/opencode/programs')) throw new Error('Forbidden V1 opencode programs fetch: ' + u);
      if (u.startsWith('/api/claude/target?')) {
        const execId = new URLSearchParams(u.split('?')[1]).get('executionId');
        if (!allowTargetAuthority) return Promise.resolve({ ok: false, status: 409, text: async () => JSON.stringify({ error: 'stale', status: 'stale' }) });
        const tref = execId === curExec ? curTargetRef : oldTargetRef;
        const uid = execId === curExec ? curUuid : oldUuid;
        return Promise.resolve({
          ok: true, status: 200,
          text: async () => JSON.stringify({
            status: 'authority', backend: 'claude', executionId: execId, generation: 2,
            targetRef: tref, sessionRef: ref('R'), scopeRef: ref('P'),
            targetInfo: { uuid: uid, role: 'Manager', title: execId === curExec ? 'Manager-Session-403' : 'Manager-Session-402', lifecycle: 'live', archived: false, capabilities: { nativeInput: true, controls: true, reconnect: false } },
          }),
        });
      }
      if (u.startsWith('/api/opencode/manager?')) {
        const sid = new URLSearchParams(u.split('?')[1]).get('id');
        return Promise.resolve({
          ok: true, status: 200,
          text: async () => JSON.stringify({
            schemaVersion: 1, backend: 'opencode', sessionId: sid, title: 'Manager-Session-404',
            target: { backend: 'opencode', sessionId: sid, witness: 'a'.repeat(64) },
            capabilities: { send: true, control: true, context: true },
          }),
        });
      }
      if (u.startsWith('/api/cards?')) {
        cardsInFlight++;
        if (cardsInFlight > maxCardsInFlight) maxCardsInFlight = cardsInFlight;
        return new Promise((resolve, reject) => {
          const entry = { url: u, resolve, reject, signal: options.signal };
          if (options.signal) {
            options.signal.addEventListener('abort', () => {
              cardsAborted++;
              cardsInFlight = Math.max(0, cardsInFlight - 1);
              reject(Object.assign(new Error('Aborted'), { name: 'AbortError' }));
            }, { once: true });
          }
          cardsQueue.push(entry);
        });
      }
      return Promise.resolve({ ok: true, status: 200, text: async () => JSON.stringify({ ok: true }) });
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  doc.defaultView = sandbox;

  vm.runInNewContext(sessionsJs, sandbox, { filename: 'sessions.js' });
  await flush();

  // ---- 1. Negative assertions with #v2-programs-host present
  assert.equal(marksKindCalls, 0, 'opcMarks.kind must never run');
  assert.equal(intervals.length, 0, 'no setInterval should run when V2 modules mounted cleanly');
  assert.equal(sandbox.opcProgramPosition, undefined, 'opcProgramPosition must be removed');
  assert.equal(sandbox.opcSidebar.positionWhenReady, undefined, 'opcSidebar.positionWhenReady must be removed');
  const captureEvents = docListeners.filter(l => l.opts === true || l.opts?.capture === true);
  assert.equal(captureEvents.length, 0, 'no V1 capture-phase document listeners allowed: ' + JSON.stringify(captureEvents.map(e => e.type)));
  assert.equal(fetched.filter(u => u.startsWith('/api/cards?')).length, 0, 'no /api/cards before watchComposer');

  // Selecting a numbered Manager or non-Manager worker fires ZERO V1 list walks.
  allowTargetAuthority = true;
  emitManagers([
    { id: curExec, runtime: 'claude', is_primary: true, state: 'open', display_name: 'Manager-Session-403' },
    { id: oldExec, runtime: 'claude', is_primary: false, state: 'open', display_name: 'Manager-Session-402' },
  ]);
  await settle(() => fetched.some(u => u.includes('/api/claude/target?executionId=' + curExec)));
  stConvOpts.callbacks.onSelectSession(curExec);
  stProgOpts.callbacks.onSelectSession('cc-33333333-3333-4333-8333-333333333333');
  await flush();
  assert.equal(fetched.filter(u => u.startsWith('/api/marks/')).length, 0);
  assert.equal(fetched.filter(u => u.startsWith('/api/claude/sessions')).length, 0);
  assert.equal(fetched.filter(u => u.startsWith('/api/opencode/programs')).length, 0);

  // ---- 2. Blocker 2 production-path test: real app.js syncComposerCardWatch + applyClaudeCard
  app.el('claude-sessions-frame').contentWindow = sandbox;
  app.api.syncComposerCardWatch();
  assert.equal(app.api.state.composerCardWatched, true, 'app.js must attach composer card watch');
  await settle(() => cardsQueue.length === 1);
  assert.equal(maxCardsInFlight, 1, 'strictly one /api/cards request at a time');
  assert.equal(cardsQueue[0].url, '/api/cards?ids=' + encodeURIComponent(oldExec));

  function deliverCard(version, cardState) {
    const req = cardsQueue.shift();
    cardsInFlight = Math.max(0, cardsInFlight - 1);
    const payload = {
      version,
      cards: { [oldExec]: { id: oldExec, turn: { state: cardState.turnInProgress ? 'in_progress' : 'idle' } } },
      states: { [oldExec]: cardState },
    };
    req.resolve({ ok: true, status: 200, text: async () => JSON.stringify(payload) });
  }

  // (a) busy
  deliverCard('i1.1', {
    generation: 1, role: 'Manager', lifecycle: 'live', state: 'ready', turnInProgress: true,
    liveState: { state: 'ready', native_session_state: 'running', primary_turn_open: true, pending_message_uuids: [] },
    capabilities: { nativeInput: true, controls: true, reconnect: false },
  });
  await settle(() => cardsQueue.length === 1);
  assert.equal(maxCardsInFlight, 1, 'still strictly one parked /api/cards hold');
  assert.ok(cardsQueue[0].url.includes('since=i1.1') && cardsQueue[0].url.includes('hold=25'), 'must park with since & hold=25: ' + cardsQueue[0].url);
  assert.equal(app.api.state.claudeManager?.liveState?.primary_turn_open, true, 'app.js must receive busy state');

  // (b) idle — and repeated syncComposerCardWatch() with a fresh arrow closure must NOT abort/re-park same-id hold!
  deliverCard('i1.2', {
    generation: 1, role: 'Manager', lifecycle: 'live', state: 'ready', turnInProgress: false,
    liveState: { state: 'ready', native_session_state: 'idle', primary_turn_open: false, pending_message_uuids: [] },
    capabilities: { nativeInput: true, controls: true, reconnect: false },
  });
  await settle(() => cardsQueue.length === 1);
  assert.equal(app.api.state.claudeManager?.liveState?.primary_turn_open, false, 'app.js must receive idle state');
  const abortsBeforeSameIdSync = cardsAborted;
  app.api.syncComposerCardWatch();
  app.api.syncComposerCardWatch();
  await flush();
  assert.equal(cardsAborted, abortsBeforeSameIdSync, 'fresh listener closure for same executionId must not abort parked /api/cards hold');
  assert.equal(cardsQueue.length, 1, 'same-id syncComposerCardWatch must keep the single parked /api/cards hold');

  // (c) closedResumable
  deliverCard('i1.3', {
    generation: 1, role: 'Manager', lifecycle: 'sleeping', state: 'collected', closedResumable: true, gone: false,
    capabilities: { nativeInput: false, controls: false, reconnect: true },
  });
  await settle(() => cardsQueue.length === 1);
  assert.equal(app.api.state.claudeTarget.closedResumable, true, 'app.js must receive closedResumable');
  assert.equal(app.api.reconnectableManager(), true, 'closedResumable Manager must remain reconnectable');
  assert.ok(app.api.state.nativeTargetStatus.includes('closed · resumable'), 'status text must reflect closedResumable');

  // (d) gone
  deliverCard('i1.4', {
    generation: 1, role: 'Manager', lifecycle: 'ended', state: 'exited', closedResumable: false, gone: true,
    capabilities: { nativeInput: false, controls: false, reconnect: false },
  });
  await settle(() => cardsQueue.length === 1);
  assert.equal(app.api.state.claudeTarget.gone, true, 'app.js must receive gone');
  assert.equal(app.api.reconnectableManager(), false, 'gone Manager must not be reconnectable');
  assert.ok(app.api.state.nativeTargetStatus.includes('gone'), 'status text must reflect gone');

  // (e) pagehide aborts the parked hold cleanly
  const abortsBeforePagehide = cardsAborted;
  for (const h of (winListeners.get('pagehide') || [])) h.fn();
  await flush();
  assert.equal(cardsAborted, abortsBeforePagehide + 1, 'pagehide must abort active /api/cards hold');
  assert.equal(cardsQueue.length, 1); cardsQueue.shift();

  // pageshow re-parks, then watchComposer(null) stops cleanly
  for (const h of (winListeners.get('pageshow') || [])) h.fn();
  await settle(() => cardsQueue.length === 1);
  const abortsBeforeNull = cardsAborted;
  sandbox.opcDesktopView.watchComposer(null, null);
  await flush();
  assert.equal(cardsAborted, abortsBeforeNull + 1, 'watchComposer(null) must abort active hold');
  cardsQueue.shift();
  await flush();
  assert.equal(cardsQueue.length, 0, 'watchComposer(null) must not re-park');

  // ---- 3. Blocker 3 production-path test: app.js:1354-1356 (Move draft to current Manager)
  // (a) Claude cached authority: open(info.id) sets app.js state.pendingTarget synchronously before returning true!
  app.api.state.pendingTarget = null;
  const infoClaude = sandbox.opcCurrentManager.read({ executionId: oldExec });
  assert.equal(infoClaude?.id, curExec);
  assert.equal(infoClaude?.sendable, true);
  const openedClaude = sandbox.opcCurrentManager.open(infoClaude.id);
  assert.equal(openedClaude, true, 'app.js:1354 open(info.id) must return true when host authority cached');
  assert.ok(app.api.state.pendingTarget, 'app.js:1355 state.pendingTarget must be set synchronously');
  assert.equal(app.api.state.pendingTarget.target.targetRef, curTargetRef);

  // (b) Reply forReply=true returns { here, current } once both authorities are cached.
  assert.equal(sandbox.opcCurrentManager.read({ executionId: oldExec }, true), null, 'first forReply read warms missing older authority');
  await settle(() => sandbox.opcCurrentManager.read({ executionId: oldExec }, true) !== null);
  const pair = sandbox.opcCurrentManager.read({ executionId: oldExec }, true);
  assert.equal(pair?.here?.row?.targetRef, oldTargetRef);
  assert.equal(pair?.current?.row?.targetRef, curTargetRef);

  // (c) Uncached Claude Manager: open(id) returns false synchronously (app.js keeps error path, never false-true).
  allowTargetAuthority = false;
  const coldExec = 'cc-44444444-4444-4444-8444-444444444444';
  emitManagers([{ id: coldExec, runtime: 'claude', is_primary: true, state: 'open', display_name: 'Manager-Session-405' }]);
  await flush();
  app.api.state.pendingTarget = null;
  assert.equal(sandbox.opcCurrentManager.open(coldExec), false, 'uncached host Manager must return false, never true with null pendingTarget');
  assert.equal(app.api.state.pendingTarget, null);

  // (d) OpenCode current Manager: open(id) sets state.pendingTarget synchronously before returning true!
  emitManagers([{ id: ocMgrId, runtime: 'opencode', is_primary: true, state: 'open', display_name: 'Manager-Session-404' }]);
  app.api.state.pendingTarget = null;
  const infoOc = sandbox.opcCurrentManager.read({ executionId: oldExec });
  assert.equal(infoOc?.id, ocMgrId);
  assert.equal(sandbox.opcCurrentManager.open(infoOc.id), true, 'OpenCode open(info.id) must return true');
  assert.ok(app.api.state.pendingTarget, 'OpenCode state.pendingTarget must be set synchronously');
  assert.equal(app.api.state.pendingTarget.target.sessionId, ocMgrId);

  // Final negative check: ZERO V1 sidebar fetches throughout the entire run.
  assert.equal(fetched.filter(u => u.startsWith('/api/marks/')).length, 0);
  assert.equal(fetched.filter(u => u.startsWith('/api/claude/sessions')).length, 0);
  assert.equal(fetched.filter(u => u.startsWith('/api/opencode/programs')).length, 0);

  process.stdout.write('OK\n');
})().catch(e => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(["node", "-e", node_script, static_dir, tests_dir], capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, f"Leg 15 Node VM check failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("OK", proc.stdout)

    def test_leg16_desktop_target_handoff_selection_fences_staleness_and_reply_warm(self):
        """Leg 16 (Dual Tower #3 Seat A + Seat B production-path proofs):
        Routes sessions.js <-> real app.js through an async bidirectional postMessage bridge into real
        app.js handleTargetMessage / opcTargetIntent / acceptClaudeTarget / acceptOpenCodeManager:
        1. onSelectSession(managerId) & opcCurrentManager.open(managerId) deliver hello -> presence ->
           {type:'target'} -> ack(applied:true), advance monotonic selectionRevision >= 1, update app.js
           target authority, and resolve state.pendingTarget to null for Claude, Neon, AND OpenCode.
        2. Worker and Standing Agent clicks supersede a pending Manager ensureV2HostAuthority lookup,
           leave app.js target untouched, clear state.target, and pass contextQuery: null to Read Aloud.
        3. Stale v2HostAuthority on reconnect / :9911 restart receives ack(applied:false, pending:true),
           evicts the cached authority, and the next Manager click retries with fresh authority even if
           sessionRef matches.
        4. Warm completion of forReply host authority refreshes an open desktop Reply destination."""
        tests_dir = str(PANE_DIR / "tests")
        static_dir = str(PANE_DIR / "static")
        node_script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = process.argv[1];
const testsDir = process.argv[2];
const { pane } = require(path.join(testsDir, 'pane-fixture.cjs'));
const sessionsHtml = fs.readFileSync(path.join(staticDir, 'sessions.html'), 'utf8');
const sessionsJs = fs.readFileSync(path.join(staticDir, 'sessions.js'), 'utf8');

function makeEl(id, tag = 'div') {
  const classes = new Set();
  const flatten = ns => ns.flatMap(n => (n && n._isFrag) ? n.children : [n]);
  return {
    id, tagName: tag.toUpperCase(), dataset: {}, style: {}, hidden: false, textContent: '', innerHTML: '', value: '',
    checked: false, disabled: false, children: [],
    classList: {
      add: (...cs) => cs.forEach(c => classes.add(c)),
      remove: (...cs) => cs.forEach(c => classes.delete(c)),
      toggle: (c, v) => v === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (v ? classes.add(c) : classes.delete(c)),
      contains: c => classes.has(c),
    },
    setAttribute(k, v) { this[k] = v; },
    getAttribute(k) { return this[k] ?? null; },
    addEventListener() {},
    removeEventListener() {},
    append(...ns) { this.children.push(...flatten(ns)); },
    replaceChildren(...ns) { this.children = flatten(ns); },
    querySelector: () => null,
    querySelectorAll: () => [],
    closest: () => null,
    getBoundingClientRect: () => ({ top: 0, bottom: 100, left: 0, right: 100, width: 100, height: 100 }),
    focus() {},
  };
}

const flush = () => new Promise(r => setImmediate(r));
async function settle(cond, label = 'condition', limit = 120) {
  for (let i = 0; i < limit; i++) {
    if (cond()) return;
    await flush();
  }
  throw new Error('condition not reached: ' + label);
}

(async () => {
  const ORIGIN = 'http://127.0.0.1:9911';
  const ref = c => c.repeat(32);

  const claudeOldUuid = '11111111-1111-4111-8111-111111111111';
  const claudeCurUuid = '22222222-2222-4222-8222-222222222222';
  const neonUuid = '33333333-3333-4333-8333-333333333333';
  const slowMgrUuid = '44444444-4444-4444-8444-444444444444';
  const workerUuid = '55555555-5555-4555-8555-555555555555';
  const standingNeonUuid = '66666666-6666-4666-8666-666666666666';

  const claudeOldExec = 'cc-' + claudeOldUuid;
  const claudeCurExec = 'cc-' + claudeCurUuid;
  const neonExec = 'agy-' + neonUuid;
  const slowMgrExec = 'cc-' + slowMgrUuid;
  const workerExec = 'cc-' + workerUuid;
  const standingNeonExec = 'agy-' + standingNeonUuid;
  const ocMgrId = 'ses_mgr00000001';

  const claudeOldRef = ref('A');
  const claudeCurRefV1 = ref('B');
  const claudeCurRefV2 = ref('C');
  const neonRef = ref('N');
  const slowMgrRef = ref('W');
  const sharedSessRef = ref('R');

  const storeRef = ref('S');
  const scopeRef = ref('P');

  const hostRecords = new Map([
    [claudeOldExec, { backend: 'claude', executionId: claudeOldExec, uuid: claudeOldUuid, generation: 1, title: 'Manager-Session-402', targetRef: claudeOldRef, sessionRef: ref('J'), scopeRef }],
    [claudeCurExec, { backend: 'claude', executionId: claudeCurExec, uuid: claudeCurUuid, generation: 2, title: 'Manager-Session-403', targetRef: claudeCurRefV1, sessionRef: sharedSessRef, scopeRef }],
    [neonExec, { backend: 'antigravity', executionId: neonExec, uuid: neonUuid, generation: 1, title: 'Manager-Session-404', targetRef: neonRef, sessionRef: ref('K'), scopeRef }],
    [slowMgrExec, { backend: 'claude', executionId: slowMgrExec, uuid: slowMgrUuid, generation: 1, title: 'Manager-Session-405', targetRef: slowMgrRef, sessionRef: ref('Q'), scopeRef }],
  ]);

  function makeAuthorityPayload(rec) {
    const isAgy = rec.backend === 'antigravity';
    return {
      schemaVersion: 1,
      status: 'authority',
      backend: rec.backend,
      executionId: rec.executionId,
      generation: rec.generation,
      targetRef: rec.targetRef,
      storeRef,
      sessionRef: rec.sessionRef,
      scopeRef: rec.scopeRef,
      targetInfo: {
        schemaVersion: 1,
        backend: rec.backend,
        targetRef: rec.targetRef,
        storeRef,
        sessionRef: rec.sessionRef,
        scopeRef: rec.scopeRef,
        leafRef: null,
        fileEpoch: null,
        uuid: rec.uuid,
        leafUuid: null,
        contextIdentity: null,
        status: 'authority',
        scope: 'main',
        source: 'host',
        executionId: rec.executionId,
        generation: rec.generation,
        role: 'Manager',
        cwd: '/tmp',
        title: rec.title,
        lifecycle: 'live',
        archived: false,
        successor: null,
        capabilities: { nativeInput: true, controls: !isAgy, reconnect: false },
      },
    };
  }

  function makeOpenCodePayload(sid) {
    return {
      schemaVersion: 1,
      backend: 'opencode',
      sessionId: sid,
      title: 'Manager-Session-406',
      directory: '/tmp',
      target: { backend: 'opencode', sessionId: sid, witness: 'a'.repeat(64) },
      capabilities: { send: true, control: true, context: true },
    };
  }

  const staleTargetRefs = new Set();
  const deferredByExec = new Map(); // execId -> [{ resolve }]

  // Real parent app.js fixture with live /api/claude/target and /api/opencode/manager validation.
  const app = pane();
  app.ctx.origin = ORIGIN;
  app.ctx.location = { origin: ORIGIN };
  app.api.state.editorId = 'editor-leg16-1';
  app.api.state.backend = 'claude';
  app.api.state.claudeTarget = makeAuthorityPayload(hostRecords.get(claudeOldExec)).targetInfo;
  app.api.state.claudeTargetHint = app.api.state.claudeTarget;

  app.ctx.fetch = async (url) => {
    const u = String(url);
    if (u.startsWith('/api/claude/target?')) {
      const q = new URLSearchParams(u.split('?')[1]);
      const tref = q.get('targetRef');
      if (tref) {
        if (staleTargetRefs.has(tref)) {
          return { ok: false, status: 409, text: async () => JSON.stringify({ status: 'stale', error: 'stale handle' }) };
        }
        const rec = [...hostRecords.values()].find(r => r.targetRef === tref);
        if (!rec) return { ok: false, status: 409, text: async () => JSON.stringify({ status: 'stale', error: 'unknown targetRef' }) };
        return { ok: true, status: 200, text: async () => JSON.stringify(makeAuthorityPayload(rec)) };
      }
    }
    if (u.startsWith('/api/opencode/manager?')) {
      const sid = new URLSearchParams(u.split('?')[1]).get('id');
      return { ok: true, status: 200, json: async () => makeOpenCodePayload(sid) };
    }
    if (u.startsWith('/api/opencode/manager-models?')) {
      return { ok: true, status: 200, json: async () => ({ schemaVersion: 1, backend: 'opencode', models: [] }) };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true }), text: async () => JSON.stringify({ ok: true }) };
  };

  // Real sessions.js sandbox wired bidirectionally to app.js via async postMessage.
  const byId = new Map();
  for (const m of sessionsHtml.matchAll(/\bid="([^"]+)"/g)) byId.set(m[1], makeEl(m[1]));
  const winListeners = new Map();
  const childToParent = [];
  const parentToChild = [];
  const intentLog = [];
  const readAloudCalls = [];
  const targetExecFetches = [];
  let managers = [];
  const managerListeners = [];
  let replyRefreshes = 0;
  let replyPairOnRefresh = null;
  let replyWatchTarget = null;
  let convSessions = [];
  let stConvOpts = null;
  let stProgOpts = null;

  function emitManagers(next) {
    managers = next;
    for (const fn of managerListeners) fn({ type: 'managers', managers });
  }

  let sandbox;
  const parentProxy = {
    opcTargetIntent(intent) {
      const ok = app.ctx.opcTargetIntent(intent);
      intentLog.push({ ...intent, ok });
      return ok;
    },
    postMessage(msg, targetOrigin) {
      childToParent.push(msg);
      setImmediate(() => {
        void app.api.handleTargetMessage({ data: msg, source: sandbox, origin: targetOrigin || ORIGIN });
      });
    },
    opcToolInspector: { held: () => null },
    opcReply: {
      refreshDestination() {
        replyRefreshes++;
        if (replyWatchTarget) replyPairOnRefresh = sandbox.opcCurrentManager.read(replyWatchTarget, true);
      },
    },
  };

  const doc = {
    readyState: 'complete',
    hidden: false,
    documentElement: makeEl('html', 'html'),
    body: makeEl('body', 'body'),
    getElementById: id => byId.get(id) || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: tag => makeEl('', tag),
    createDocumentFragment: () => ({ _isFrag: true, children: [], append(...ns) { this.children.push(...ns); } }),
    addEventListener() {},
    removeEventListener() {},
  };

  sandbox = {
    console, URL, URLSearchParams, AbortController, TextDecoder, TextEncoder, Map, Set, Promise, Date, Math, JSON, Error, RegExp, Object, Array, Number, String, Boolean,
    setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {},
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { search: '', pathname: '/sessions.html', origin: ORIGIN, href: ORIGIN + '/sessions.html' },
    origin: ORIGIN,
    document: doc,
    frameElement: { id: 'claude-sessions-frame', closest: () => null },
    parent: parentProxy,
    addEventListener(type, fn, opts) { (winListeners.get(type) || winListeners.set(type, []).get(type)).push({ fn, opts }); },
    removeEventListener() {},
    postMessage(msg, targetOrigin) {
      parentToChild.push(msg);
      setImmediate(() => {
        for (const h of (winListeners.get('message') || [])) {
          h.fn({ data: msg, source: parentProxy, origin: targetOrigin || ORIGIN });
        }
      });
    },
    opcNoteEditor: { configure() {}, open() { return true; } },
    opcReadAloud: { open(opts) { readAloudCalls.push(opts); return true; } },
    opcV2Marks: {
      createMarksClient() {
        return {
          fetchJson: async () => ({ ok: true }),
          fetchManagers: async () => ({ ok: true, managers }),
          getManagers: () => managers,
          postMark: async () => ({ ok: true }),
          subscribe(fn) { managerListeners.push(fn); return () => {}; },
          destroy() {},
        };
      },
    },
    opcV2Programs: {
      mountV2Programs(_h, opts) {
        stProgOpts = opts;
        return { setActiveSession() {}, setVisible() {}, revealSession() { return true; }, refresh() {}, getState() { return { programs: [] }; }, destroy() {} };
      },
    },
    opcV2Conversation: {
      mountV2Conversation(_h, opts) {
        stConvOpts = opts;
        return { setSession(id) { convSessions.push(id); }, setStatus() {}, jumpToTurn() {}, jumpLatest() {}, destroy() {} };
      },
    },
    opcV2Rounds: {
      mountV2Rounds() { return { setSession() {}, setVisible() {}, destroy() {} }; },
    },
    fetch(url, options = {}) {
      const u = String(url);
      if (u.startsWith('/api/claude/target?')) {
        const execId = new URLSearchParams(u.split('?')[1]).get('executionId');
        targetExecFetches.push(execId);
        if (deferredByExec.has(execId)) {
          return new Promise(resolve => {
            deferredByExec.get(execId).push(() => {
              const rec = hostRecords.get(execId);
              resolve(rec
                ? { ok: true, status: 200, text: async () => JSON.stringify(makeAuthorityPayload(rec)) }
                : { ok: false, status: 409, text: async () => JSON.stringify({ status: 'stale', error: 'stale' }) });
            });
          });
        }
        const rec = hostRecords.get(execId);
        if (!rec) return Promise.resolve({ ok: false, status: 409, text: async () => JSON.stringify({ status: 'stale', error: 'stale' }) });
        return Promise.resolve({ ok: true, status: 200, text: async () => JSON.stringify(makeAuthorityPayload(rec)) });
      }
      if (u.startsWith('/api/opencode/manager?')) {
        const sid = new URLSearchParams(u.split('?')[1]).get('id');
        return Promise.resolve({ ok: true, status: 200, text: async () => JSON.stringify(makeOpenCodePayload(sid)) });
      }
      if (u.startsWith('/api/cards?')) {
        return new Promise((_resolve, reject) => {
          options.signal?.addEventListener('abort', () => reject(Object.assign(new Error('Aborted'), { name: 'AbortError' })), { once: true });
        });
      }
      return Promise.resolve({ ok: true, status: 200, text: async () => JSON.stringify({ ok: true }) });
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  doc.defaultView = sandbox;
  app.el('claude-sessions-frame').contentWindow = sandbox;

  vm.runInNewContext(sessionsJs, sandbox, { filename: 'sessions.js' });
  await flush();

  emitManagers([
    { id: claudeCurExec, runtime: 'claude', is_primary: true, state: 'open', generation: 2, display_name: 'Manager-Session-403' },
    { id: claudeOldExec, runtime: 'claude', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-402' },
    { id: neonExec, runtime: 'antigravity', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-404' },
    { id: slowMgrExec, runtime: 'claude', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-405' },
    { id: ocMgrId, runtime: 'opencode', is_primary: false, state: 'open', display_name: 'Manager-Session-406' },
  ]);
  await settle(() => targetExecFetches.includes(claudeCurExec), 'prefetch claudeCurExec');

  let prevRev = 0;
  function assertHandshake(c2pStart, p2cStart, intentStart, expectedTargetCheck, label) {
    const intents = intentLog.slice(intentStart);
    assert.ok(intents.length >= 1, label + ': opcTargetIntent must be called');
    const lastIntent = intents.at(-1);
    assert.equal(lastIntent.ok, true, label + ': opcTargetIntent must return true');
    assert.ok(lastIntent.selectionRevision >= 1 && lastIntent.selectionRevision > prevRev,
      `${label}: selectionRevision must advance monotonically (${prevRev} -> ${lastIntent.selectionRevision})`);
    prevRev = lastIntent.selectionRevision;

    const sent = childToParent.slice(c2pStart);
    const recvd = parentToChild.slice(p2cStart);
    assert.ok(sent.some(m => m.type === 'hello'), label + ': must post hello');
    assert.ok(recvd.some(m => m.type === 'presence'), label + ': must receive presence');
    const targetMsg = sent.find(m => m.type === 'target');
    assert.ok(targetMsg, label + ': must post {type:"target"} after presence');
    expectedTargetCheck(targetMsg);
    const ackMsg = recvd.find(m => m.type === 'ack' && m.actionId === targetMsg.actionId);
    assert.ok(ackMsg && ackMsg.applied === true, label + ': must receive ack(applied:true), got ' + JSON.stringify(ackMsg));
    assert.equal(app.api.state.pendingTarget, null, label + ': app.js state.pendingTarget must resolve to null');
  }

  // ---- 1a. onSelectSession: Claude Manager
  let c2p = childToParent.length, p2c = parentToChild.length, il = intentLog.length;
  stConvOpts.callbacks.onSelectSession(claudeCurExec);
  await settle(() => app.api.state.claudeTarget?.targetRef === claudeCurRefV1 && app.api.state.pendingTarget === null &&
    parentToChild.slice(p2c).some(m => m.type === 'ack' && m.applied === true), 'onSelectSession claude');
  assertHandshake(c2p, p2c, il, m => assert.equal(m.targetRef, claudeCurRefV1), 'onSelectSession(claude)');
  assert.equal(app.api.state.claudeTarget.executionId, claudeCurExec);

  // ---- 1b. onSelectSession: Neon Manager
  c2p = childToParent.length; p2c = parentToChild.length; il = intentLog.length;
  stProgOpts.callbacks.onSelectSession(neonExec);
  await settle(() => app.api.state.claudeTarget?.targetRef === neonRef && app.api.state.pendingTarget === null &&
    parentToChild.slice(p2c).some(m => m.type === 'ack' && m.applied === true), 'onSelectSession neon');
  assertHandshake(c2p, p2c, il, m => { assert.equal(m.targetRef, neonRef); assert.equal(m.backend, 'antigravity'); }, 'onSelectSession(neon)');
  assert.equal(app.api.state.claudeTarget.backend, 'antigravity');
  assert.equal(app.api.state.claudeTarget.executionId, neonExec);

  // ---- 1c. onSelectSession: OpenCode Manager
  c2p = childToParent.length; p2c = parentToChild.length; il = intentLog.length;
  stConvOpts.callbacks.onSelectSession(ocMgrId);
  await settle(() => app.api.state.ocManagerTarget?.sessionId === ocMgrId && app.api.state.pendingTarget === null &&
    parentToChild.slice(p2c).some(m => m.type === 'ack' && m.applied === true), 'onSelectSession opencode');
  assertHandshake(c2p, p2c, il, m => { assert.equal(m.backend, 'opencode'); assert.equal(m.sessionId, ocMgrId); }, 'onSelectSession(opencode)');

  // ---- 2a. opcCurrentManager.open: Claude Manager
  c2p = childToParent.length; p2c = parentToChild.length; il = intentLog.length;
  assert.equal(sandbox.opcCurrentManager.open(claudeCurExec), true, 'openCurrentManager(claude) must return true synchronously');
  assert.equal(app.api.state.pendingTarget?.target?.targetRef, claudeCurRefV1, 'pendingTarget must be set synchronously for claude');
  await settle(() => app.api.state.claudeTarget?.targetRef === claudeCurRefV1 && app.api.state.pendingTarget === null &&
    parentToChild.slice(p2c).some(m => m.type === 'ack' && m.applied === true), 'openCurrentManager claude');
  assertHandshake(c2p, p2c, il, m => assert.equal(m.targetRef, claudeCurRefV1), 'opcCurrentManager.open(claude)');

  // ---- 2b. opcCurrentManager.open: Neon Manager
  emitManagers([
    { id: neonExec, runtime: 'antigravity', is_primary: true, state: 'open', generation: 1, display_name: 'Manager-Session-404' },
    { id: claudeCurExec, runtime: 'claude', is_primary: false, state: 'open', generation: 2, display_name: 'Manager-Session-403' },
    { id: claudeOldExec, runtime: 'claude', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-402' },
    { id: slowMgrExec, runtime: 'claude', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-405' },
    { id: ocMgrId, runtime: 'opencode', is_primary: false, state: 'open', display_name: 'Manager-Session-406' },
  ]);
  c2p = childToParent.length; p2c = parentToChild.length; il = intentLog.length;
  assert.equal(sandbox.opcCurrentManager.open(neonExec), true, 'openCurrentManager(neon) must return true synchronously');
  assert.equal(app.api.state.pendingTarget?.target?.targetRef, neonRef, 'pendingTarget must be set synchronously for neon');
  await settle(() => app.api.state.claudeTarget?.targetRef === neonRef && app.api.state.pendingTarget === null &&
    parentToChild.slice(p2c).some(m => m.type === 'ack' && m.applied === true), 'openCurrentManager neon');
  assertHandshake(c2p, p2c, il, m => { assert.equal(m.targetRef, neonRef); assert.equal(m.backend, 'antigravity'); }, 'opcCurrentManager.open(neon)');

  // ---- 2c. opcCurrentManager.open: OpenCode Manager
  emitManagers([
    { id: ocMgrId, runtime: 'opencode', is_primary: true, state: 'open', display_name: 'Manager-Session-406' },
    { id: claudeCurExec, runtime: 'claude', is_primary: false, state: 'open', generation: 2, display_name: 'Manager-Session-403' },
    { id: claudeOldExec, runtime: 'claude', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-402' },
    { id: neonExec, runtime: 'antigravity', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-404' },
    { id: slowMgrExec, runtime: 'claude', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-405' },
  ]);
  c2p = childToParent.length; p2c = parentToChild.length; il = intentLog.length;
  assert.equal(sandbox.opcCurrentManager.open(ocMgrId), true, 'openCurrentManager(opencode) must return true synchronously');
  assert.equal(app.api.state.pendingTarget?.target?.sessionId, ocMgrId, 'pendingTarget must be set synchronously for opencode');
  await settle(() => app.api.state.ocManagerTarget?.sessionId === ocMgrId && app.api.state.pendingTarget === null &&
    parentToChild.slice(p2c).some(m => m.type === 'ack' && m.applied === true), 'openCurrentManager opencode');
  assertHandshake(c2p, p2c, il, m => { assert.equal(m.backend, 'opencode'); assert.equal(m.sessionId, ocMgrId); }, 'opcCurrentManager.open(opencode)');

  // Restore Claude Manager as active so state.target is populated before worker/Standing Agent fence checks.
  emitManagers([
    { id: claudeCurExec, runtime: 'claude', is_primary: true, state: 'open', generation: 2, display_name: 'Manager-Session-403' },
    { id: claudeOldExec, runtime: 'claude', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-402' },
    { id: neonExec, runtime: 'antigravity', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-404' },
    { id: slowMgrExec, runtime: 'claude', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-405' },
  ]);
  c2p = childToParent.length; p2c = parentToChild.length; il = intentLog.length;
  stConvOpts.callbacks.onSelectSession(claudeCurExec);
  await settle(() => app.api.state.claudeTarget?.targetRef === claudeCurRefV1 && app.api.state.pendingTarget === null &&
    parentToChild.slice(p2c).some(m => m.type === 'ack' && m.applied === true), 'reselect claude before worker race');
  assertHandshake(c2p, p2c, il, m => assert.equal(m.targetRef, claudeCurRefV1), 'reselect claude');

  // Read aloud on the active Claude Manager's OWN turn forwards its targetRef; a turn from another session gets null.
  stConvOpts.callbacks.onReadAloud({ session_id: claudeCurExec, subject: 'turn:' + claudeCurExec + '@m1', role: 'assistant', text: 'Manager own reply' });
  assert.deepEqual({ ...readAloudCalls.at(-1).contextQuery }, { backend: 'claude', targetRef: claudeCurRefV1 });
  stConvOpts.callbacks.onReadAloud({ session_id: claudeOldExec, subject: 'turn:' + claudeOldExec + '@m1', role: 'assistant', text: 'Other Manager turn from Rounds All' });
  assert.equal(readAloudCalls.at(-1).contextQuery, null, 'read-aloud for another session must not borrow current Manager targetRef');

  // ---- 3a. Worker click after a pending Manager click wins; late Manager resolution ignored; Read Aloud carries no targetRef
  deferredByExec.set(slowMgrExec, []);
  const intentsBeforeRace = intentLog.length, c2pBeforeRace = childToParent.length;
  stProgOpts.callbacks.onSelectSession(slowMgrExec);
  await settle(() => deferredByExec.get(slowMgrExec).length === 1, 'slowMgr fetch in flight');
  stProgOpts.callbacks.onSelectSession(workerExec);
  assert.equal(convSessions.at(-1), workerExec);
  // Resolve the earlier Manager authority fetch late.
  deferredByExec.get(slowMgrExec).shift()();
  await flush(); await flush();
  assert.equal(intentLog.length, intentsBeforeRace, 'late Manager resolution must not call opcTargetIntent after worker click');
  assert.equal(childToParent.length, c2pBeforeRace, 'late Manager resolution must not post hello/target after worker click');
  assert.equal(app.api.state.claudeTarget.targetRef, claudeCurRefV1, 'app.js target must stay untouched by superseded Manager click');
  assert.equal(convSessions.at(-1), workerExec, 'V2 selection must stay on worker');
  stConvOpts.callbacks.onReadAloud({ session_id: workerExec, subject: 'turn:' + workerExec + '@m1', role: 'assistant', text: 'Worker turn text' });
  assert.equal(readAloudCalls.at(-1).contextQuery, null, 'worker read-aloud must carry no prior Manager targetRef');

  // ---- 3b. Standing Agent (readOnly:true) click after a pending Manager click wins; Read Aloud carries no targetRef
  const intentsBeforeSA = intentLog.length, c2pBeforeSA = childToParent.length;
  const slowMgr2Uuid = '77777777-7777-4777-8777-777777777777';
  const slowMgr2Exec = 'cc-' + slowMgr2Uuid;
  hostRecords.set(slowMgr2Exec, { backend: 'claude', executionId: slowMgr2Exec, uuid: slowMgr2Uuid, generation: 1, title: 'Manager-Session-407', targetRef: ref('Z'), sessionRef: ref('Y'), scopeRef });
  emitManagers([
    ...managers,
    { id: slowMgr2Exec, runtime: 'claude', is_primary: false, state: 'open', generation: 1, display_name: 'Manager-Session-407' },
  ]);
  deferredByExec.set(slowMgr2Exec, []);
  stProgOpts.callbacks.onSelectSession(slowMgr2Exec);
  await settle(() => deferredByExec.get(slowMgr2Exec).length === 1, 'slowMgr2 fetch in flight');
  sandbox.opcSidebar.openRunning('s:' + standingNeonExec);
  assert.equal(convSessions.at(-1), standingNeonExec);
  deferredByExec.get(slowMgr2Exec).shift()();
  await flush(); await flush();
  assert.equal(intentLog.length, intentsBeforeSA, 'late Manager resolution must not call opcTargetIntent after Standing Agent click');
  assert.equal(childToParent.length, c2pBeforeSA, 'late Manager resolution must not post hello/target after Standing Agent click');
  assert.equal(convSessions.at(-1), standingNeonExec, 'V2 selection must stay on Standing Agent');
  stConvOpts.callbacks.onReadAloud({ session_id: standingNeonExec, subject: 'turn:' + standingNeonExec + '@m1', role: 'assistant', text: 'Standing Agent turn text' });
  assert.equal(readAloudCalls.at(-1).contextQuery, null, 'Standing Agent read-aloud must never leak prior Claude targetRef');

  // ---- 4. Seat B Q3a: reconnect / :9911 restart -> stale targetRef -> ack(applied:false, pending:true) -> next click retries with fresh authority (even with same sessionRef)
  // First click claudeCurExec while its cached targetRef (claudeCurRefV1) has just become stale on :9911,
  // and the server has minted claudeCurRefV2 (same sessionRef, generation 3) for the next authority lookup.
  staleTargetRefs.add(claudeCurRefV1);
  hostRecords.set(claudeCurExec, {
    backend: 'claude', executionId: claudeCurExec, uuid: claudeCurUuid, generation: 3,
    title: 'Manager-Session-403', targetRef: claudeCurRefV2, sessionRef: sharedSessRef, scopeRef,
  });
  // Click claudeCurExec (cache still holds claudeCurRefV1, state.session is standingNeonExec so cache is used initially) -> app.js rejects claudeCurRefV1 with ack(applied:false, pending:true).
  c2p = childToParent.length; p2c = parentToChild.length; il = intentLog.length;
  stConvOpts.callbacks.onSelectSession(claudeCurExec);
  await settle(() => parentToChild.slice(p2c).some(m => m.type === 'ack' && m.applied === false && m.pending === true), 'pending:true ack on stale targetRef');
  assert.ok(app.api.state.pendingTarget?.retry, 'app.js must hold retry on automatic stale target');

  // Re-click the SAME Manager: cache was deleted on pending:true ack (and re-click forces refresh),
  // browse runs even though sessionRef matches sharedSessRef, and fresh claudeCurRefV2 is applied cleanly!
  const fetchesBeforeRetry = targetExecFetches.filter(id => id === claudeCurExec).length;
  c2p = childToParent.length; p2c = parentToChild.length; il = intentLog.length;
  stConvOpts.callbacks.onSelectSession(claudeCurExec);
  await settle(() => app.api.state.claudeTarget?.targetRef === claudeCurRefV2 && app.api.state.pendingTarget === null &&
    parentToChild.slice(p2c).some(m => m.type === 'ack' && m.applied === true), 'fresh authority applied on retry click');
  assert.ok(targetExecFetches.filter(id => id === claudeCurExec).length > fetchesBeforeRetry, 'retry click must re-fetch /api/claude/target?executionId=');
  assertHandshake(c2p, p2c, il, m => assert.equal(m.targetRef, claudeCurRefV2), 'retry after stale pending ack');
  assert.equal(app.api.state.claudeTarget.generation, 3);

  // ---- 5. Seat B Q3b: warm completion of forReply lookup refreshes an open desktop Reply destination
  deferredByExec.set(claudeOldExec, []);
  replyWatchTarget = { executionId: claudeOldExec };
  replyPairOnRefresh = null;
  const refreshesBeforeWarm = replyRefreshes;
  assert.equal(sandbox.opcCurrentManager.read({ executionId: claudeOldExec }, true), null, 'cold forReply read returns null while warming');
  await settle(() => deferredByExec.get(claudeOldExec).length === 1, 'forReply warm fetch in flight');
  assert.equal(replyRefreshes, refreshesBeforeWarm, 'refreshDestination must not fire before warm resolves');
  deferredByExec.get(claudeOldExec).shift()();
  await settle(() => replyRefreshes > refreshesBeforeWarm, 'refreshDestination fired on warm completion');
  assert.equal(replyPairOnRefresh?.here?.row?.targetRef, claudeOldRef, 'open Reply must see warmed older Manager on refresh');
  assert.equal(replyPairOnRefresh?.current?.row?.targetRef, claudeCurRefV2, 'open Reply must see fresh current Manager on refresh');

  sandbox.opcDesktopView.watchComposer(null, null);
  await flush();
  process.stdout.write('OK\n');
})().catch(e => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(["node", "-e", node_script, static_dir, tests_dir], capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, f"Leg 16 Node VM check failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
