"""Offline ChatGPT usage seam and Claude account-switch route proofs on server.py.

All provider/account I/O is injected; zero live stores, sockets, or network calls.
"""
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

import app_metadata  # noqa: E402
import chatgpt_accounts as ca  # noqa: E402
import oc_usage  # noqa: E402
import server  # noqa: E402


class AppMetadataRolesTests(unittest.TestCase):
    _STANDING_FIXTURE = (
        '[role.allocator]\n'
        'title = "Allocator"\ndock = "[ap:5HJ140]"\ntemplate = "[ap:S9M5VD]"\n'
        'ladder = "allocator_agent"\nrow = "MGR_TOOL.allocator"\ntarget = "role:allocator"\ngrace = 300\n'
        '[role.inbox]\n'
        'title = "Inbox"\ndock = "5d596123"\ntemplate = "[ap:MUYUJ9]"\n'
        'ladder = "inbox_agent"\nrow = "MGR_TOOL.inbox"\ntarget = "role:inbox"\ngrace = 300\n'
    )

    def _copy_config(self, dest: Path, *, omit: str | None = None) -> None:
        for name in ("models.json", "allocator-providers.json", "seat_roles.toml",
                     "actors.toml", "workflowy_pointers.toml", "native_surface.toml"):
            if name != omit:
                (dest / name).write_bytes((app_metadata.REPO / "config" / name).read_bytes())
        (dest / "standing_roles.toml").write_text(self._STANDING_FIXTURE, encoding="utf-8")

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


class ChatGptUsageSeamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)

    def test_chatgpt_usage_calls_oc_usage_without_force_refresh(self):
        registry = {
            "quota-a": ca.Account("quota-a", self.home / "a", "cred_a"),
            "quota-b": ca.Account("quota-b", self.home / "b", "cred_b"),
        }
        seen = []

        # Strict single-arg signature fails loudly with TypeError if force_refresh is passed.
        def strict_usage(label):
            seen.append(label)
            return {"ok": True, "label": label, "windows": [{"label": "weekly", "percent": 42}]}

        with patch.object(ca, "load_registry", return_value=registry), \
                patch.object(oc_usage, "chatgpt_account_usage", side_effect=strict_usage):
            got = server.chatgpt_usage("cred_b")
        self.assertEqual(seen, ["quota-b"])
        self.assertEqual(got, {"ok": True, "label": "quota-b", "windows": [{"label": "weekly", "percent": 42}]})

    def test_chatgpt_usage_refuses_unrecorded_and_ambiguous_credentials(self):
        with patch.object(ca, "load_registry", return_value=None):
            with self.assertRaises(server.ReaderError) as caught:
                server.chatgpt_usage("cred_missing")
            self.assertEqual((caught.exception.code, caught.exception.status), (404, "credential_not_recorded"))

        ambiguous = {
            "quota-a": ca.Account("quota-a", self.home / "a", "cred_dup"),
            "quota-b": ca.Account("quota-b", self.home / "b", "cred_dup"),
        }
        with patch.object(ca, "load_registry", return_value=ambiguous):
            with self.assertRaises(server.ReaderError) as caught:
                server.chatgpt_usage("cred_dup")
            self.assertEqual((caught.exception.code, caught.exception.status), (409, "credential_ambiguous"))


class AccountAndUsageRouteTests(unittest.TestCase):
    def setUp(self):
        self.usage_calls = []
        self.switch_calls = []

        class FakeAccounts:
            def __init__(self, sink):
                self.sink = sink

            def switch(self, account, operation_id):
                self.sink.append((account, operation_id))
                return {"schemaVersion": 1, "backend": "claude-accounts", "operation": {"id": operation_id, "account": account}}, 200

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.chatgpt_usage = lambda cid: self.usage_calls.append(cid) or {
            "schemaVersion": 1, "backend": "chatgpt-usage", "credentialId": cid, "ok": True,
        }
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

    def test_chatgpt_usage_route_query_and_method_guards(self):
        code, body = self._request("GET", "/api/chatgpt/usage?credentialId=cred_b&refresh=1")
        self.assertEqual(code, 200)
        self.assertEqual(body["credentialId"], "cred_b")
        code2, _ = self._request("GET", "/api/chatgpt/usage?credentialId=cred_a")
        self.assertEqual(code2, 200)
        self.assertEqual(self.usage_calls, ["cred_b", "cred_a"])

        for bad_q in ("", "?account=work", "?credentialId=cred_b&refresh=0",
                      "?credentialId=cred_b&credentialId=cred_a", "?credentialId=cred_b&provider=claude"):
            status, _ = self._request("GET", "/api/chatgpt/usage" + bad_q)
            self.assertEqual(status, 400, bad_q)

        status_post, _ = self._request("POST", "/api/chatgpt/usage?credentialId=cred_a", body={})
        self.assertEqual(status_post, 404)
        self.assertEqual(self.usage_calls, ["cred_b", "cred_a"])

    def test_claude_account_switch_cancel_cut_and_switch_intact(self):
        self.assertNotIn("/api/claude/account-switch/cancel", server.CLASS_A)
        self.assertIn("/api/claude/account-switch", server.CLASS_A)

        cancel_payload = {"schemaVersion": 1, "backend": "claude", "operationId": "op-000001"}
        # Cut route returns 404 on POST (even with Dan door) and GET.
        with patch.object(server.Handler, "_request_door", return_value="cloudflare_access:dan@example.test"):
            post_code, post_body = self._request("POST", "/api/claude/account-switch/cancel", body=cancel_payload)
            get_code, get_body = self._request("GET", "/api/claude/account-switch/cancel")
        self.assertEqual(post_code, 404)
        self.assertEqual(post_body["status"], "not_found")
        self.assertEqual(get_code, 404)
        self.assertEqual(get_body["status"], "not_found")

        # Retained /api/claude/account-switch still enforces Dan door and forwards to accounts.switch.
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


if __name__ == "__main__":
    unittest.main()
