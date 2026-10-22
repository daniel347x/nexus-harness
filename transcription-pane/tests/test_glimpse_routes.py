"""Guarded NEXUS boundary, with mock tools and exact live-file fixtures only."""
import contextlib
import datetime
import http.client
import io
import json
import pathlib
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import server
from glimpse_client import GlimpseError

RENDER = "/api/glimpse/render"
CATALOG = "/api/glimpse/catalog"
REFRESH = "/api/glimpse/cache-refresh"
ASSETS = ("glimpse-md-render.js", "glimpse-md-render.css", "marked.min.js", "marked-katex-init.js",
          "katex-overrides.css", "katex/katex.min.js", "katex/katex.min.css", "katex/fonts/KaTeX_Main-Regular.woff2")


class FakeClient:
    def __init__(self):
        self.calls = []
        self.markdown = ' \n# 雪\n<div>raw</div>\n"quoted"\n(empty)\n '
        self.failure = None
        self.groups = {"success": True, "slice_groups": [{"id": "grp-b", "name": "Category | B [2]"}, {"id": "grp-a", "name": "A"}]}
        self.docks = {"success": True, "docks": [{"id": "uuid-b", "dock_handle": "uuid-b", "name": "⭐ B #dock--fav"}, {"id": "uuid-a", "name": "A #dock"}]}

    def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if self.failure and self.failure(family, verb, params):
            raise GlimpseError("No live Workflowy tab connected; cannot read browser storage")
        if (family, verb) == ("slice_group", "list"):
            return json.dumps(self.groups)
        if (family, verb) == ("anchor", "dock.list"):
            return self.docks
        return self.markdown


class RouteTests(unittest.TestCase):
    def setUp(self):
        # Scratch belongs to this worktree, not the shared checkout or live config.
        tmp = pathlib.Path(__file__).resolve().parents[2] / "tmp"
        tmp.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=tmp)
        self.checkout = pathlib.Path(self.temp.name)
        self.assets = self.checkout / "workflowy-glimpse-cache"
        self.assets.mkdir()
        for name in ASSETS:
            path = self.assets / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(("/*! marked v15.0.12 */\n" + name + "\n雪").encode() if name == "marked.min.js" else b"fixture\x00\xff\r\n" + name.encode())
        self.client = FakeClient()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.glimpse_client_factory = lambda: self.client
        self.httpd.nexus_checkout = self.checkout
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path=RENDER, *, method="POST", data=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=10)
        body = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
        all_headers = {"Content-Type": "application/json", **(headers or {})}
        connection.request(method, path, body, all_headers)
        response = connection.getresponse()
        raw = response.read()
        code, rh = response.status, dict(response.getheaders())
        connection.close()
        return code, rh, json.loads(raw) if "application/json" in rh.get("Content-Type", "") else raw

    def render(self, value, options=None, kind="parcel"):
        data = {"kind": kind, "value": value}
        if options is not None:
            data["options"] = options
        return self.request(data=data)

    def test_parcels_all_go_to_existing_run_unchanged(self):
        lens = {"kind": "merge", "operation": "union", "inputs": [{"kind": "group", "group_handle": "G"}, {"kind": "subtree", "root_handle": "abcd1234"}]}
        # 'operation' is part of the read-only LensSpec set algebra, not a tool write.
        values = ["Category | G", "[ap:POINT1]", {"group": "G"}, {"node": "abcd1234"}, {"subtree": "abcd1234"},
                  {"tags": ["opc-pane"], "root": "abcd1234"}, {"symbols": ["Handler"], "root": "abcd1234"},
                  {"kind": "raw_root", "root_uuid": "abcd1234", "content_format": "raw_text", "focus": {"mode": "row", "row_id": "R"}},
                  {"spec": {"kind": "lightning_rod", "lightning": {"mode": "render_search", "root_uuid": "abcd1234", "query": "needle"}}},
                  {"spec": {"kind": "lightning_rod", "lightning": {"mode": "render_search", "root_uuid": "abcd1234", "query": "modal"}}},
                  {"spec": {"kind": "lightning_rod", "lightning": {"mode": "render_search", "root_uuid": "abcd1234", "query": '{"output_file":"literal search text"}'}}},
                  {"lens": lens}, {"spec": {"lightning": {"mode": "render_lens", "lens": lens}}}]
        for value in values:
            with self.subTest(value=value):
                self.client.calls.clear()
                code, headers, result = self.render(value)
                self.assertEqual(code, 200, result)
                self.assertEqual(self.client.calls, [("glimpse", "run", {"render_spec": value, "as_markdown": True})])
                self.assertEqual(result["markdown"], self.client.markdown)
                self.assertEqual(result["bytes"], len(self.client.markdown.encode()))
                self.assertEqual(result["request"], {"kind": "parcel", "value": value, "options": {}})
                datetime.datetime.fromisoformat(result["renderedAt"].replace("Z", "+00:00"))
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_dock_short_long_and_json_string_use_anchor(self):
        for value in ({"dock": "abcd1234"}, {"dock": "abcd1234", "descend": True},
                      {"kind": "dock", "ref": "abcd1234", "descend": True}, '{"dock":"abcd1234","descend":true}'):
            with self.subTest(value=value):
                options = {"headings_only": False, "sort_by": "modified", "sort_direction": "desc", "recent": "newest 4", "recent_by": "created", "ancestor_notes": True}
                self.assertEqual(self.render(value, options)[0], 200)
                parsed = json.loads(value) if isinstance(value, str) else value
                self.assertEqual(self.client.calls[-1], ("anchor", "dock.render", {"dock_handle": "abcd1234", "as_markdown": True,
                                 "descend_policy": "all" if parsed.get("descend") else "stop_at_child_anchors", **options}))

    def test_named_and_formal_estates_keep_daemon_headers(self):
        self.client.markdown = "# 🏛️ ESTATE\n> render_scope: kept\n"
        for value in ("[ap:ESTATE1]", {"spec": {"kind": "raw_root", "root_uuid": "abcd1234"}},
                      '[{"node":"abcd1234"},{"dock":"ffff1234"}]'):
            with self.subTest(value=value):
                code, _, result = self.render(value, kind="estate")
                self.assertEqual(code, 200, result)
                self.assertEqual(result["markdown"], self.client.markdown)
                self.assertEqual(self.client.calls[-1], ("glimpse", "estate", {"handle": value, "mode": "output", "as_markdown": True}))

    def test_no_tab_is_explained_but_raw_has_no_catalog_precondition(self):
        self.client.failure = lambda family, verb, p: verb in ("list", "dock.list") or "group" in p.get("render_spec", {})
        code, _, result = self.request(CATALOG, method="GET")
        self.assertEqual(code, 200)
        self.assertEqual(len(result["errors"]), 2)
        for value in ({"node": "abcd1234"}, {"subtree": "abcd1234"}):
            self.client.calls.clear()
            self.assertEqual(self.render(value)[0], 200)
            self.assertEqual([c[:2] for c in self.client.calls], [("glimpse", "run")])
        code, _, result = self.render({"group": "G"})
        self.assertEqual(code, 502)
        self.assertIn(server.NO_GLIMPSE_TAB, result["error"])

    def test_catalog_order_names_partial_failure_and_exact_envelopes(self):
        code, _, result = self.request(CATALOG, method="GET")
        self.assertEqual(code, 200, result)
        self.assertEqual(result["groups"], [{"handle": "grp-b", "name": "Category | B [2]"}, {"handle": "grp-a", "name": "A"}])
        self.assertEqual(result["docks"], [{"handle": "uuid-b", "name": "⭐ B #dock--fav"}, {"handle": "uuid-a", "name": "A #dock"}])
        self.assertEqual(self.client.calls, [("slice_group", "list", {"detail": "full"}), ("anchor", "dock.list", {"detail": "full", "favorites_only": True})])
        self.client.groups = {"success": False, "error": "No live Workflowy tab connected"}
        result = self.request(CATALOG, method="GET")[2]
        self.assertEqual(result["groups"], [])
        self.assertEqual(len(result["docks"]), 2)
        self.assertEqual(result["errors"][0]["source"], "groups")

    def test_refresh_is_explicit_throttled_including_failure(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                self.httpd.glimpse_refresh_attempt = None
                self.client.calls.clear()
                self.client.failure = (lambda f, v, p: v == "cache.refresh") if failure else None
                with patch("server.time.monotonic", return_value=100):
                    code, _, result = self.request(REFRESH, data={})
                self.assertEqual(code, 502 if failure else 200)
                self.assertIn("attemptedAt", result)
                self.assertEqual(self.client.calls, [("system", "cache.refresh", {})])
                with patch("server.time.monotonic", return_value=101):
                    code, _, result = self.request(REFRESH, data={})
                self.assertEqual(code, 429)
                self.assertEqual(result["retryAfterSeconds"], 29)
                self.assertIn("30 seconds", result["error"])
                self.assertEqual(len(self.client.calls), 1)
                with patch("server.time.monotonic", return_value=130):
                    self.request(REFRESH, data={})
                self.assertEqual(len(self.client.calls), 2)

    def test_no_hidden_refresh_in_repeated_render_or_catalog(self):
        for _ in range(3):
            self.assertEqual(self.render({"node": "abcd1234"})[0], 200)
            self.assertEqual(self.request(CATALOG, method="GET")[0], 200)
        self.assertNotIn(("system", "cache.refresh"), [c[:2] for c in self.client.calls])

    def test_write_directives_nested_json_and_modal_rejected_without_calls(self):
        values = [{"node": "abcd1234", "output_file": "x"}, {"node": "abcd1234", "push_to_modal": False}, "modal", {},
                  {"spec": {"root_uuid": "abcd1234", "focus": {"output_file": "x"}}},
                  '{"spec":{"root_uuid":"abcd1234","lightning":{"push_to_modal":true}}}',
                  {"spec": {"root_uuid": "abcd1234", "lightning": {"mode": "tabs"}}},
                  {"spec": {"root_uuid": "abcd1234", "lightning": {"verb": "delete"}}},
                  {"spec": {"root_uuid": "abcd1234", "lightning": {"operation": "delete"}}},
                  {"kind": "dom"}, {"kind": "raw_root"}, {"node": ""}, {"tags": ["x"]}]
        for value in values:
            with self.subTest(value=value):
                self.client.calls.clear()
                code, _, result = self.render(value)
                self.assertEqual(code, 400, result)
                self.assertEqual(self.client.calls, [])
        self.assertEqual(self.request(REFRESH, data={"force": True})[0], 400)

    def test_wrong_options_schema_methods_and_content_type(self):
        for options in ({"unknown": True}, {"headings_only": 1}, {"sort_direction": "desc"}, {"sort_by": "none", "sort_direction": "asc"}, [], {"recent": 3}):
            self.assertEqual(self.render({"node": "abcd1234"}, options)[0], 400)
        self.assertEqual(self.request(data={"kind": "parcel", "value": {"node": "abcd1234"}, "tool": "node"})[0], 400)
        for path, method in ((RENDER, "GET"), (CATALOG, "POST"), (REFRESH, "GET")):
            self.assertEqual(self.request(path, method=method, data={})[0], 405)
        self.assertEqual(self.request(RENDER + "?refresh=1", data={})[0], 400)
        self.assertEqual(self.request(data={}, headers={"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(self.client.calls, [])

    def test_guard_before_client_and_file_reads_and_no_preflight(self):
        for path, method, data in ((RENDER, "POST", {"kind": "parcel", "value": {"node": "abcd1234"}}),
                                   (CATALOG, "GET", None), (REFRESH, "POST", {}),
                                   ("/nexus-md/marked.min.js", "GET", None), ("/glimpse.html", "GET", None),
                                   ("/glimpse.js", "GET", None), ("/glimpse.css", "GET", None)):
            with self.subTest(path=path):
                with patch.object(pathlib.Path, "read_bytes", side_effect=AssertionError("unguarded file read")):
                    self.assertEqual(self.request(path, method=method, data=data, headers={"Origin": "https://foreign.invalid"})[0], 403)
                code, headers, _ = self.request(path, method="OPTIONS")
                self.assertEqual(code, 403)
                self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.assertEqual(self.client.calls, [])

    def test_assets_exact_bytes_mime_and_no_copy_fallback(self):
        for name in ASSETS:
            with self.subTest(name=name):
                code, headers, data = self.request("/nexus-md/" + name, method="GET")
                self.assertEqual(code, 200)
                self.assertEqual(data, (self.assets / name).read_bytes())
                self.assertEqual(headers["Cache-Control"], "no-store")
                if name.endswith(".js"):
                    self.assertIn("javascript", headers["Content-Type"])
                elif name.endswith(".css"):
                    self.assertIn("text/css", headers["Content-Type"])
                else:
                    self.assertIn("font/woff2", headers["Content-Type"])
        marked = self.assets / "marked.min.js"
        self.assertIn(b"v15.0.12", self.request("/nexus-md/marked.min.js", method="GET")[2])
        marked.write_bytes(b"changed-live-source")
        self.assertEqual(self.request("/nexus-md/marked.min.js", method="GET")[2], b"changed-live-source")
        marked.unlink()
        code, _, result = self.request("/nexus-md/marked.min.js", method="GET")
        self.assertEqual(code, 404)
        self.assertIn(str(self.checkout), result["error"])
        self.assertIn("set nexus_checkout in ~/.config/opencode-companion/pane-glimpse.json, then restart pane", result["error"])

    def test_asset_allowlist_nested_font_and_symlink_escape(self):
        (self.assets / "private.txt").write_text("not served")
        (self.checkout / "outside").write_text("outside")
        (self.assets / "glimpse-md-render.js").unlink()
        (self.assets / "glimpse-md-render.js").symlink_to(self.checkout / "outside")
        for name in ("private.txt", "../outside", "katex/fonts/../katex.min.js", "katex/fonts/sub/a.woff2", "katex/fonts/%2e%2e", "glimpse-md-render.js"):
            self.assertEqual(self.request("/nexus-md/" + name, method="GET")[0], 404, name)

    def test_invalid_startup_setting_disables_only_renderer_files(self):
        reason = (f"{self.checkout / 'pane-glimpse.json'}: invalid pane glimpse configuration; "
                  "expected only nexus_checkout with an absolute path")
        phone_before = self.request("/m", method="GET")
        self.httpd.nexus_checkout_error = reason
        # Both the configured checkout and a would-be default contain real fixture bytes.
        with patch.object(server, "DEFAULT_NEXUS_CHECKOUT", self.checkout):
            for checkout in (self.checkout, None):
                self.httpd.nexus_checkout = checkout
                for path, method in (("marked.min.js", "GET"),
                                     ("katex/fonts/KaTeX_Main-Regular.woff2", "GET"),
                                     ("not-allowlisted", "GET"), ("marked.min.js", "POST")):
                    with self.subTest(checkout=checkout, path=path, method=method):
                        code, _, result = self.request("/nexus-md/" + path, method=method)
                        self.assertGreaterEqual(code, 400)
                        self.assertIsInstance(result, dict)
                        self.assertEqual(result["schemaVersion"], 1)
                        self.assertTrue(result["status"])
                        self.assertIn(reason, result["error"])
                        self.assertIn("fix it and restart the pane", result["error"])
                        self.assertNotIn("fixture", result["error"])
            self.assertEqual(self.request("/nexus-md/marked.min.js", method="GET",
                                          headers={"Origin": "https://foreign.invalid"})[0], 403)
        self.assertEqual(phone_before[0], 200)
        self.assertEqual(self.request("/m", method="GET"), phone_before)

    def test_large_document_not_cropped_or_refused_below_existing_limits(self):
        self.client.markdown = "雪" * (1024 * 1024)
        code, _, result = self.render({"node": "abcd1234"})
        self.assertEqual(code, 200)
        self.assertEqual(result["markdown"], self.client.markdown)
        self.assertEqual(result["bytes"], 3 * 1024 * 1024)
        self.client.markdown = "x" * (9 * 1024 * 1024)
        code, _, result = self.render({"node": "abcd1234"})
        self.assertEqual(code, 200)
        self.assertEqual(result["markdown"], self.client.markdown)
        self.client.markdown = "x" * (16 * 1024 * 1024)
        self.assertEqual(self.render({"node": "abcd1234"})[0], 413)

    def test_actual_b1_checkout_bytes_when_present(self):
        actual = pathlib.Path("/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools-wt-paneviews")
        if not (actual / "workflowy-glimpse-cache/glimpse-md-render.js").is_file():
            self.skipTest("B1 renderer not delivered yet")
        self.httpd.nexus_checkout = actual
        for name in ASSETS:
            code, _, data = self.request("/nexus-md/" + name, method="GET")
            self.assertEqual(code, 200)
            self.assertEqual(data, (actual / "workflowy-glimpse-cache" / name).read_bytes())
        self.assertIn(b"v15.0.12", self.request("/nexus-md/marked.min.js", method="GET")[2])


class ConfigTests(unittest.TestCase):
    def test_main_starts_with_invalid_glimpse_settings(self):
        scratch = pathlib.Path(__file__).resolve().parents[2] / "tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as temp:
            home = pathlib.Path(temp)
            path = home / ".config/opencode-companion/pane-glimpse.json"
            path.parent.mkdir(parents=True)
            for text in ('{', '[]', '{}', '{"nexus_checkout":null}', '{"nexus_checkout":""}',
                         '{"nexus_checkout":"relative"}', '{"nexus_checkout":"/a","extra":"PRIVATE-CONTENTS"}'):
                with self.subTest(text=text):
                    path.write_text(text)
                    stderr = io.StringIO()
                    with patch.object(pathlib.Path, "home", return_value=home), \
                            patch.object(server, "ThreadingHTTPServer") as constructor, \
                            contextlib.redirect_stderr(stderr):
                        result = server.main()
                    constructor.assert_called_once_with((server.HOST, server.PORT), server.Handler)
                    self.assertNotEqual(result, 1)
                    httpd = constructor.return_value
                    httpd.serve_forever.assert_called_once_with()
                    reason = (f"{path}: invalid pane glimpse configuration; "
                              "expected only nexus_checkout with an absolute path")
                    self.assertEqual(httpd.nexus_checkout_error, reason)
                    self.assertIsNone(httpd.nexus_checkout)
                    self.assertEqual(stderr.getvalue(), reason + "\n")
                    self.assertNotIn("PRIVATE-CONTENTS", stderr.getvalue())

    def test_missing_valid_and_invalid_settings(self):
        scratch = pathlib.Path(__file__).resolve().parents[2] / "tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as temp:
            path = pathlib.Path(temp) / "pane-glimpse.json"
            self.assertEqual(server.load_glimpse_settings(path), server.DEFAULT_NEXUS_CHECKOUT)
            path.write_text(json.dumps({"nexus_checkout": temp}))
            self.assertEqual(server.load_glimpse_settings(path), pathlib.Path(temp).resolve())
            for text in ("", "{}", "[]", '{"nexus_checkout":"relative"}', '{"nexus_checkout":null}', '{"nexus_checkout":"/a","nexus_checkout":"/b"}', '{"nexus_checkout":"/a","extra":1}'):
                path.write_text(text)
                with self.assertRaises(ValueError) as caught:
                    server.load_glimpse_settings(path)
                self.assertIn(str(path), str(caught.exception))


if __name__ == "__main__":
    unittest.main()
