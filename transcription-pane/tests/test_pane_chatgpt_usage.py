"""Offline account-route controls, metadata and the retired GPT usage route."""
from __future__ import annotations
import scratch_settings  # noqa: F401
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

PANE_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PANE_DIR.parent / "scripts"
for _p in (str(PANE_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import app_metadata
import server


class AppMetadataRolesTests(unittest.TestCase):
    def _copy_config(self, dest: Path, *, omit: str | None = None) -> None:
        for name in ("models.json", "allocator-providers.json", "seat_roles.toml", "actors.toml",
                     "standing_roles.toml", "workflowy_pointers.toml", "native_surface.toml"):
            if name != omit:
                (dest / name).write_bytes((app_metadata.REPO / "config" / name).read_bytes())

    def test_build_metadata_projects_roles_from_seat_roles_and_actors_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td)
            self._copy_config(cfg)
            payload = app_metadata.build_metadata(config_dir=cfg, commit="a" * 40)
        roles = payload["stamp_rows"]["roles"]
        self.assertTrue(all(set(row) == {"seat_role_id", "display_label"} for row in roles))
        by_id = {row["seat_role_id"]: row["display_label"] for row in roles}
        self.assertEqual(by_id["manager"], "Manager")
        self.assertEqual(by_id["conductor"], "Conductor")
        self.assertEqual(by_id["worker"], "Worker")
        self.assertEqual(by_id["dan"], "Dan")
        self.assertEqual(by_id["desk"], "Desk")
        self.assertIn("helper", by_id)
        self.assertIsNone(by_id["helper"])
        for missing in ("seat_roles.toml", "actors.toml"):
            with self.subTest(missing=missing):
                with tempfile.TemporaryDirectory() as td:
                    cfg = Path(td)
                    self._copy_config(cfg, omit=missing)
                    with self.assertRaises(app_metadata.MetadataUnavailableError) as caught:
                        app_metadata.build_metadata(config_dir=cfg, commit="a" * 40)
                    self.assertEqual(Path(caught.exception.source).name, missing)


class AccountAndUsageRouteTests(unittest.TestCase):
    def setUp(self):
        self.switch_calls = []
        class FakeAccounts:
            def __init__(self, sink):
                self.sink = sink
            def switch(self, account, operation_id):
                self.sink.append((account, operation_id))
                return {"schemaVersion": 1, "backend": "claude-accounts", "operation": {"id": operation_id, "account": account}}, 200
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.chatgpt_usage = lambda credential_id: {"fixture": True}
        self.httpd.claude_accounts = FakeAccounts(self.switch_calls)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()

    def _request(self, method, target, *, body=None, headers=None):
        conn = http.client.HTTPConnection(*self.httpd.server_address, timeout=5)
        try:
            hdrs = dict(headers or {})
            payload = None
            if body is not None:
                payload = json.dumps(body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
            conn.request(method, target, body=payload, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8")) if raw else None
        finally:
            conn.close()

    def test_retired_chatgpt_usage_route_is_404(self):
        with patch.object(server.Handler, "_request_door", return_value="cloudflare_access:dan@example.test"):
            for target in ("/api/chatgpt/usage", "/api/chatgpt/usage?credentialId=cred_b"):
                self.assertEqual(self._request("GET", target)[0], 404)

    def test_claude_account_switch_cancel_cut_and_switch_intact(self):
        self.assertNotIn("/api/claude/account-switch/cancel", server.CLASS_A)
        self.assertIn("/api/claude/account-switch", server.CLASS_A)
        cancel_payload = {"schemaVersion": 1, "backend": "claude", "operationId": "op-000001"}
        with patch.object(server.Handler, "_request_door", return_value="cloudflare_access:dan@example.test"):
            post_code, post_body = self._request("POST", "/api/claude/account-switch/cancel", body=cancel_payload)
            get_code, get_body = self._request("GET", "/api/claude/account-switch/cancel")
        self.assertEqual(post_code, 404)
        self.assertEqual(post_body["status"], "not_found")
        self.assertEqual(get_code, 404)
        self.assertEqual(get_body["status"], "not_found")
        switch_payload = {"schemaVersion": 1, "backend": "claude", "account": "work", "operationId": "op-000002"}
        loopback_code, loopback_body = self._request("POST", "/api/claude/account-switch", body=switch_payload)
        self.assertEqual(loopback_code, 403)
        self.assertEqual(loopback_body["status"], "dan_door_required")
        self.assertEqual(self.switch_calls, [])
        with patch.object(server.Handler, "_request_door", return_value="cloudflare_access:dan@example.test"):
            ok_code, ok_body = self._request("POST", "/api/claude/account-switch", body=switch_payload)
        self.assertEqual(ok_code, 200)
        self.assertEqual(self.switch_calls, [("work", "op-000002")])
        self.assertEqual(ok_body["operation"], {"id": "op-000002", "account": "work"})
