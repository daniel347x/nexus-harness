"""Guarded NEXUS boundary, with mock tools and exact snapshot-file fixtures only."""
import scratch_settings
import contextlib
import datetime
import http.client
import io
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from browser_scratch import scratch_dir

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import server
from glimpse_client import GlimpseError

TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-0123456789abcdef"
EMAIL = "dan@example.test"  # fixture only, never Dan's configuration
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-1"


def access_token():
    """One locally signed RS256 Access token for the configured Dan identity, with no network."""
    now = int(time.time())
    payload = {"aud": [AUD], "iss": "https://" + TEAM, "email": EMAIL, "iat": now, "nbf": now,
               "exp": now + 600, "type": "app", "sub": "fixture-user"}
    return jwt.encode(payload, RSA_KEY, algorithm="RS256", headers={"kid": KID})


def verifier():
    """The real Cloudflare verifier over the fixture's own published key, no network."""
    from cloudflare_access import AccessVerifier
    jwks = {"keys": [{**json.loads(RSAAlgorithm.to_jwk(RSA_KEY.public_key())), "kid": KID,
                      "alg": "RS256", "use": "sig"}]}
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda url: jwks)


def dan_door():
    return {"Cf-Access-Jwt-Assertion": access_token()}

RENDER = "/api/glimpse/render"
CATALOG = "/api/glimpse/catalog"
REFRESH = "/api/glimpse/cache-refresh"
DOCKS = "/api/glimpse/docks"
ANCESTORS = "/api/glimpse/ancestors"
ASSETS = ("glimpse-md-render.js", "glimpse-md-render.css", "marked.min.js", "marked-katex-init.js",
          "katex-overrides.css", "katex/katex.min.js", "katex/katex.min.css", "katex/fonts/KaTeX_Main-Regular.woff2")
# The daemon's real include_rows replies (S1's code, in-process MCP) and the pre-S1 daemon's refusals.
ROWS_FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "glimpse-rows"
ENVELOPES = json.loads((ROWS_FIXTURES / "envelopes.json").read_text(encoding="utf-8"))["records"]
PRE_S1 = json.loads((ROWS_FIXTURES / "pre_s1_forbidden.json").read_text(encoding="utf-8"))


def daemon_fault(reply):
    """GlimpseError as GlimpseClient raises it for a structured daemon fault."""
    error = reply["error"]
    structured = {"code": error["code"], "message": error["message"]}
    if isinstance(error.get("extra"), dict):
        structured["extra"] = error["extra"]
    return GlimpseError(str(error), structured)


class FakeClient:
    def __init__(self):
        self.calls = []
        self.markdown = ' \n# 雪\n<div>raw</div>\n"quoted"\n(empty)\n '
        self.failure = None
        self.script = []  # replies (or exceptions) for the next render calls, in order
        self.groups = {"success": True, "slice_groups": [{"id": "grp-b", "name": "Category | B [2]"}, {"id": "grp-a", "name": "A"}]}
        self.docks = {"success": True, "docks": [{"id": "uuid-b", "dock_handle": "uuid-b", "name": "⭐ B #dock--fav"}, {"id": "uuid-a", "name": "A #dock"}]}

    def call(self, family, verb, params):
        self.calls.append((family, verb, json.loads(json.dumps(params))))
        if self.script:
            reply = self.script.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        if self.failure and self.failure(family, verb, params):
            raise GlimpseError("No live Workflowy tab connected; cannot read browser storage",
                               {"code": "no_live_workflowy_tab", "message": "No live Workflowy tab connected; cannot read browser storage"})
        if (family, verb) == ("slice_group", "list"):
            return json.dumps(self.groups)
        if (family, verb) == ("anchor", "dock.list"):
            return self.docks
        return self.markdown


class FakeSourceStore:
    """materialized_root's read-only lookup: only commits whose snapshot already exists on disk."""

    def __init__(self, roots=None):
        self.roots = dict(roots or {})

    def materialized_root(self, repository, commit):
        return self.roots.get((repository, commit))


class RouteTests(unittest.TestCase):
    COMPANION_COMMIT = "c" * 40
    NEXUS_COMMIT = "a" * 40
    RETAINED_COMMIT = "b" * 40

    def test_refresh_activity_guard_method_and_query_precede_client_construction(self):
        path = "/api/glimpse/refresh-activity"
        with patch.object(self.httpd, "glimpse_client_factory", side_effect=AssertionError("Must not construct client")):
            # Unclassified write methods are not routes (404), and glimpse routes reject a query (400) first.
            self.assertEqual(self.request(path, method="POST", data={})[0], 404)
            self.assertEqual(self.request(path + "?x=1", method="GET")[0], 400)
            code, headers, data = self.request(path, method="OPTIONS")
            self.assertEqual((code, data["status"]), (403, "preflight_not_admitted"))
            self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_refresh_activity_route_is_stateless_and_construction_failure_is_unavailable(self):
        from test_glimpse_client import REFRESH_SAMPLE
        with patch.object(self.client, "read_refresh_activity", create=True,
                          side_effect=lambda: dict(REFRESH_SAMPLE)):
            first = self.request("/api/glimpse/refresh-activity", method="GET")
            second = self.request("/api/glimpse/refresh-activity", method="GET")
        self.assertEqual(first[0], 200)
        self.assertEqual(first[2]["source"], REFRESH_SAMPLE["source"])
        self.assertEqual(second[2]["source"], REFRESH_SAMPLE["source"])
        self.assertEqual(self.client.calls, [])
        with patch.object(self.httpd, "glimpse_client_factory", side_effect=GlimpseError("Private settings unavailable")):
            data = self.request("/api/glimpse/refresh-activity", method="GET")[2]
        self.assertEqual(data["availability"], "unavailable")
        self.assertNotIn("Private", json.dumps(data))

    def test_refresh_activity_real_app_response_precedes_release_of_inert_mcp_initialize(self):
        """Two actual App request threads, one held initialize and one direct broker GET."""
        from test_glimpse_client import Stub
        from glimpse_client import GlimpseClient
        stub = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        stub.mode, stub.seen, stub.markdown, stub.result, stub.lost = "json", [], "# Fixture page", None, False
        stub.hold_initialize, stub.release_initialize = threading.Event(), threading.Event()
        peer = threading.Thread(target=stub.serve_forever, daemon=True)
        peer.start()
        result = []
        try:
            with patch("glimpse_client.broker_url",
                       return_value=f"http://127.0.0.1:{stub.server_port}/_nexus/refresh-activity"), \
                    patch.object(self.httpd, "glimpse_client_factory", side_effect=lambda: GlimpseClient(
                        url=f"http://127.0.0.1:{stub.server_port}/mcp", token="fixture-token")):
                render = threading.Thread(target=lambda: result.append(self.render({"node": "abcd1234"})), daemon=True)
                render.start()
                self.assertTrue(stub.hold_initialize.wait(5))
                code, _, data = self.request("/api/glimpse/refresh-activity", method="GET")
                self.assertEqual(code, 200)
                self.assertEqual(data["facts"]["mapJobs"], 1)
                self.assertEqual(result, [])
                self.assertFalse(stub.release_initialize.is_set())
                self.assertEqual([row[0]["method"] for row in stub.seen], ["initialize", "GET"])
                stub.release_initialize.set()
                render.join(5)
                self.assertEqual(result[0][0], 200)
                self.assertEqual(result[0][2]["markdown"], "# Fixture page")
        finally:
            stub.release_initialize.set()
            stub.shutdown(); stub.server_close(); peer.join(5)

    def setUp(self):
        # Unique snapshot fixtures outside every checkout and separate from live config.
        self.temp = tempfile.TemporaryDirectory(dir=scratch_dir('fixtures/glimpse-routes'))
        self.checkout = pathlib.Path(self.temp.name)
        self.assets = self.checkout / "workflowy-glimpse-cache"
        self.assets.mkdir()
        for name in ASSETS:
            path = self.assets / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(("/*! marked v15.0.12 */\n" + name + "\n雪").encode() if name == "marked.min.js" else b"fixture\x00\xff\r\n" + name.encode())
        self.retained = self.checkout / "retained-snapshot"
        retained_assets = self.retained / "workflowy-glimpse-cache"
        retained_assets.mkdir(parents=True)
        (retained_assets / "marked.min.js").write_bytes(b"retained commit bytes")
        self.client = FakeClient()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.glimpse_client_factory = lambda: self.client
        self.httpd.access_verifier = verifier()
        self.httpd.nexus_source = {"schema": 1, "repository": "workflowy-nexus-mcp-tools",
                                   "commit": self.NEXUS_COMMIT, "root": str(self.checkout)}
        self.httpd.companion_source = {"schema": 1, "repository": "opencode-companion",
                                       "commit": self.COMPANION_COMMIT, "root": str(self.checkout)}
        self.httpd.source_store = FakeSourceStore({
            ("workflowy-nexus-mcp-tools", self.RETAINED_COMMIT): self.retained,
        })
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def nexus(self, name, commit=None):
        return f"/src/nexus/{commit or self.NEXUS_COMMIT}/{name}"

    def companion(self, name, commit=None):
        return f"/src/companion/{commit or self.COMPANION_COMMIT}/{name}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path=RENDER, *, method="POST", data=None, headers=None, door=False, port=None):
        connection = http.client.HTTPConnection("127.0.0.1", port or self.httpd.server_port, timeout=10)
        body = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
        all_headers = {"Content-Type": "application/json", **(headers or {})}
        if door:
            all_headers.update(dan_door())
        connection.request(method, path, body, all_headers)
        response = connection.getresponse()
        raw = response.read()
        code, rh = response.status, dict(response.getheaders())
        connection.close()
        return code, rh, json.loads(raw) if "application/json" in rh.get("Content-Type", "") else raw

    def render(self, value, options=None, kind="parcel", door=False):
        data = {"kind": kind, "value": value}
        if options is not None:
            data["options"] = options
        return self.request(data=data, door=door)

    def test_app_metadata_conditionals_and_guard_order(self):
        path = "/api/app/metadata"
        code, headers, payload = self.request(path, method="GET")
        self.assertEqual(code, 200)
        self.assertEqual(payload["commit"], self.COMPANION_COMMIT)
        self.assertEqual(headers["Cache-Control"], "no-cache")
        etag = headers["ETag"]
        for condition in (etag, "W/" + etag, '"other", W/' + etag, "*"):
            with self.subTest(condition=condition):
                # request() decodes JSON; a conditional response intentionally has no JSON body.
                connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=10)
                try:
                    connection.request("GET", path, headers={"If-None-Match": condition})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 304)
                    self.assertEqual(response.getheader("ETag"), etag)
                    self.assertEqual(response.getheader("Cache-Control"), "no-cache")
                    self.assertEqual(response.read(), b"")
                finally:
                    connection.close()
        with patch.object(server.app_metadata, "build_metadata", side_effect=AssertionError("guard must run first")):
            self.assertEqual(self.request(path, method="POST", data={})[0], 404)
            self.assertEqual(self.request(path + "?x=1", method="GET")[0], 400)
            code, headers, data = self.request(path, method="OPTIONS")
            self.assertEqual((code, data["status"]), (403, "preflight_not_admitted"))
            self.assertNotIn("Access-Control-Allow-Origin", headers)
        code, headers, _ = self.request(path, method="GET", headers={"Origin": "https://foreign.invalid"})
        self.assertEqual(code, 200)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_app_metadata_config_failure_is_structured_and_never_304(self):
        failure = server.app_metadata.MetadataUnavailableError("config/models.json", "invalid registry")
        with patch.object(server.app_metadata, "build_metadata", side_effect=failure):
            code, headers, body = self.request("/api/app/metadata", method="GET", headers={"If-None-Match": "*"})
        self.assertEqual(code, 500)
        self.assertNotIn("ETag", headers)
        self.assertEqual(body, {"ok": False, "error": {
            "code": "metadata_unavailable", "severity": "error", "message": str(failure),
            "details": {"source": "config/models.json", "reason": "invalid registry"}}})

    def test_discriminated_render_factory_and_catalog_contract(self):
        requests = [
            {"kind": "node", "ref": "abcd1234"}, {"kind": "subtree", "ref": "abcd1234"},
            {"kind": "dock", "ref": "abcd1234"}, {"kind": "group", "ref": "Category | G"},
            {"kind": "tags", "tags": ["opc-pane"], "root": "abcd1234"},
            {"kind": "symbols", "symbols": ["Handler"], "root": "abcd1234"},
            {"kind": "estate", "ref": "[ap:ESTATE1]"}, {"kind": "modal"},
        ]
        for request in requests:
            with self.subTest(request=request):
                code, _, body = self.request(data={"render_request": request})
                self.assertEqual(code, 200, body)
                self.assertTrue(body["ok"])
                self.assertEqual(body["view_resolution"]["kind"], request["kind"])
                self.assertEqual(body["markdown"], self.client.markdown)
                self.assertIsInstance(body["notices"], list)
                self.assertIn("rows", body)
                self.assertIn("root_summary", body)
                self.assertEqual(body["archives_left_out"], 0)
        code, _, catalog = self.request(CATALOG, method="GET")
        self.assertEqual(code, 200)
        self.assertTrue(catalog["ok"])
        self.assertEqual(catalog["notices"], [])
        with patch.object(self.httpd, "glimpse", create=True) as owner:
            owner.catalog.return_value = {"ok": True, "groups": [], "docks": [], "notices": []}
            self.assertEqual(self.request(CATALOG, method="GET")[2], owner.catalog.return_value)

    def test_discriminated_formal_single_parcel_keeps_focused_rows(self):
        reply = {"markdown": "# Focus", "rows": [{"uuid": "abcd1234", "name": "Focus"}],
                 "render_spec": {"kind": "raw_root", "root_uuid": "abcd1234",
                                 "focus": {"mode": "row", "row_id": "row-one"}}}
        self.client.script = [reply]
        spec = {"kind": "raw_root", "root_uuid": "abcd1234", "focus": {"mode": "row", "row_id": "row-one"}}
        code, _, body = self.request(data={"render_request": {
            "kind": "estate", "ref": json.dumps(spec), "options": {"include_rows": True}}})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["rows"], reply["rows"])
        self.assertEqual(body["view_resolution"]["render_scope"], reply["render_spec"])
        self.assertEqual(self.client.calls[-1][0:2], ("glimpse", "run"))

    def test_typed_failure_envelopes_on_backup_boom_and_send(self):
        for path, method, expected in (("/api/backup/status?invalid=1", "GET", 400),
                                       ("/api/boom", "GET", 405),
                                       ("/api/send", "POST", 400)):
            with self.subTest(path=path):
                code, _, body = self.request(path, method=method, data={} if method == "POST" else None, door=True)
                self.assertEqual(code, expected)
                self.assertEqual(body["schemaVersion"], 1)
                self.assertIsInstance(body["error"], str)
                self.assertNotIn("Traceback", body["error"])

    def test_typed_render_preserves_explicit_notices_and_root_summary(self):
        notice = {"code": "archive_read", "severity": "warning", "message": "Archived source"}
        self.client.script = [{"markdown": "# Root\nBody", "rows": [], "notices": [notice],
                               "root_summary": {"title": "Root"}, "archives_left_out": 4}]
        code, _, body = self.request(data={"render_request": {
            "kind": "node", "ref": "abcd1234", "options": {"include_rows": True}}})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["notices"], [notice])
        self.assertEqual(body["root_summary"], {"title": "Root"})
        self.assertEqual(body["archives_left_out"], 4)

    def test_real_route_returns_a_generated_trace_without_changing_the_document(self):
        import glimpse_client

        events = []
        record = lambda phase, **fields: events.append({
            **glimpse_client._VIEW_TRACE.get(), "phase": phase, **fields,
        })
        with patch.object(glimpse_client, "_view_timing_event", side_effect=record):
            code, headers, result = self.render({"node": "abcd1234"})
        self.assertEqual(code, 200)
        self.assertEqual(result["markdown"], self.client.markdown)
        trace = headers["X-View-Trace"]
        self.assertRegex(trace, r"^[0-9a-f]{32}$")
        self.assertEqual({row["trace"] for row in events}, {trace})
        self.assertEqual(events[0]["phase"], "route start")
        self.assertEqual(events[-1]["phase"], "route end")
        self.assertIn("App response encoding end", [row["phase"] for row in events])
        self.assertIsNone(glimpse_client._VIEW_TRACE.get())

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
        self.assertEqual(code, 503)
        self.assertIn(server.NO_GLIMPSE_TAB, result["error"]["message"])

    def test_glimpse_tab_absence_vs_target_mismatch_uses_typed_codes(self):
        for code in ("no_live_workflowy_tab", "no_browser_connected"):
            with self.subTest(absence_code=code):
                self.client.script = [GlimpseError("absent", {"code": code, "message": "absent"})]
                status, _, body = self.render({"group": "G"})
                self.assertEqual(status, 503)
                self.assertIn(server.NO_GLIMPSE_TAB, body["error"]["message"])
                self.assertNotIn(server.UNKNOWN_GLIMPSE_TARGET, body["error"]["message"])
        # unknown_target_tab is target mismatch, never conflated with tab absence (NO_GLIMPSE_TAB).
        self.client.script = [GlimpseError("target alias missing", {"code": "unknown_target_tab", "message": "target alias missing"})]
        status, _, body = self.render({"group": "G"})
        self.assertEqual(status, 503)
        self.assertIn(server.UNKNOWN_GLIMPSE_TARGET, body["error"]["message"])
        self.assertNotIn(server.NO_GLIMPSE_TAB, body["error"]["message"])
        # Prose mentioning "no live workflowy tab" with generic operation_failed gets neither prefix.
        self.client.script = [GlimpseError("No live Workflowy tab connected", {"code": "operation_failed", "message": "No live Workflowy tab connected"})]
        status, _, body = self.render({"group": "G"})
        self.assertEqual(status, 503)
        self.assertNotIn(server.NO_GLIMPSE_TAB, body["error"]["message"])
        self.assertNotIn(server.UNKNOWN_GLIMPSE_TARGET, body["error"]["message"])

    def test_catalog_order_names_partial_failure_and_exact_envelopes(self):
        code, _, result = self.request(CATALOG, method="GET")
        self.assertEqual(code, 200, result)
        self.assertEqual(result["groups"], [{"handle": "grp-b", "name": "Category | B [2]"}, {"handle": "grp-a", "name": "A"}])
        self.assertEqual(result["docks"], [{"handle": "uuid-b", "name": "⭐ B #dock--fav", "depth": 0}, {"handle": "uuid-a", "name": "A #dock", "depth": 0}])
        self.assertEqual(self.client.calls, [("slice_group", "list", {"detail": "full"}), ("anchor", "dock.list", {"detail": "full", "favorites_only": True})])
        self.client.groups = {"success": False, "error": "No live Workflowy tab connected"}
        result = self.request(CATALOG, method="GET")[2]
        self.assertEqual(result["groups"], [])
        self.assertEqual(len(result["docks"]), 2)
        self.assertEqual(result["errors"][0]["source"], "groups")

    def test_catalog_docks_carry_their_depth_among_the_listed_docks(self):
        # dock.list's visual (depth-first) order with each row's ancestor path ending in its own name: a Dock nests under
        # the nearest earlier listed Dock whose path is a proper prefix of its own; plain ancestors in between add nothing.
        root, maps = "🗡️ Workflowy Root", "🛰️ Project Maps #wfy-ns--fav "
        rows = [("maps", [root, maps]),
                ("nexus", [root, maps, "[ap:ECOT1S] 🗺️ NEXUS map #wfy-ns--fav"]),
                ("companion", [root, maps, "🗺️ COMPANION map #wfy-ns--fav"]),
                ("pane", [root, maps, "🗺️ COMPANION map #wfy-ns--fav", "🗺️ PANE map #wfy-ns--fav"]),
                ("deep", [root, "📜 COMPONENTS", "MARKDOWN", "Architecture #wfy-ns--fav"]),
                ("deeper", [root, "📜 COMPONENTS", "MARKDOWN", "Architecture #wfy-ns--fav", "🔥 OpenCode", "🎙️ MANAGER APP"]),
                ("same-name", [root, "📜 COMPONENTS", "MARKDOWN", "Architecture #wfy-ns--fav "]),
                ("pathless", None),
                ("after", [root, "WORK #wfy-ns--fav"])]
        self.client.docks = {"success": True, "docks": [{"id": i, "name": i, **({"path": path} if path else {})} for i, path in rows]}
        result = self.request(CATALOG, method="GET")[2]
        self.assertEqual([(d["handle"], d["depth"]) for d in result["docks"]],
                         [("maps", 0), ("nexus", 1), ("companion", 1), ("pane", 2), ("deep", 0), ("deeper", 1), ("same-name", 0), ("pathless", 0), ("after", 0)])
        self.assertEqual(server.dock_depths([]), [])

    def test_row_envelope_status_lines_are_notices_never_markdown(self):
        envelope = dict(ENVELOPES["node_parcel"]["structuredContent"])
        decorated = {**envelope, "archive_warning": "⚠️⚠️⚠️ ARCHIVED NODE · a.json\n⚠️⚠️⚠️ ARCHIVED NODE · b.json",
                     "archived": [{"handle": "x"}],
                     "resolved_corrections": [{"short": "abcd1234", "name": "Doc", "supplied": "abcd12345"}, "not a record"],
                     "archives_left_out": {"count": 2, "line": "📦 2 archived subtree(s) under this scope were left out"}}
        self.client.script = [decorated]
        code, _, result = self.render({"node": "abcd1234"}, {"include_rows": True})
        self.assertEqual(code, 200, result)
        self.assertEqual(result["notices"], ["⚠️⚠️⚠️ ARCHIVED NODE · a.json", "⚠️⚠️⚠️ ARCHIVED NODE · b.json",
                                             "resolved: abcd1234 Doc (corrected from abcd12345)",
                                             "📦 2 archived subtree(s) under this scope were left out"])
        self.assertEqual(result["markdown"], envelope["markdown"])
        self.assertEqual(result["rows"], envelope["rows"])
        self.assertEqual(result["archivesLeftOut"], 2, "the footer's count: View offers include_archives from it")
        self.client.script = [envelope]
        self.assertNotIn("notices", self.render({"node": "abcd1234"}, {"include_rows": True})[2])
        self.client.script = [{**envelope, "archives_left_out": {"count": 0, "line": " "}, "resolved_corrections": "x"}]
        result = self.render({"node": "abcd1234"}, {"include_rows": True})[2]
        self.assertNotIn("notices", result)
        self.assertNotIn("archivesLeftOut", result)

    def test_include_archives_is_a_boolean_option_forwarded_to_every_render(self):
        on = {"include_archives": True}
        self.assertEqual(self.render({"node": "abcd1234"}, on)[0], 200)
        self.assertEqual(self.client.calls[-1], ("glimpse", "run", {"render_spec": {"node": "abcd1234"}, "as_markdown": True, "include_archives": True}))
        self.assertEqual(self.render({"dock": "abcd1234"}, {**on, "include_rows": True})[0], 200)
        self.assertEqual(self.client.calls[-1], ("anchor", "dock.render", {"dock_handle": "abcd1234", "as_markdown": True,
                                                                         "descend_policy": "stop_at_child_anchors", "include_archives": True, "include_rows": True}))
        self.assertEqual(self.render("[ap:ESTATE1]", on, kind="estate")[0], 200)
        self.assertEqual(self.client.calls[-1], ("glimpse", "estate", {"handle": "[ap:ESTATE1]", "mode": "output", "as_markdown": True, "include_archives": True}))
        self.client.calls.clear()
        for bad in ({"include_archives": "yes"}, {"include_archives": 1}, {"include_archives": None}):
            self.assertEqual(self.render({"node": "abcd1234"}, bad)[0], 400)
        self.assertEqual(self.client.calls, [])

    def test_docks_route_reads_all_and_local_inventories(self):
        self.client.docks = {"success": True, "docks": [
            {"id": "fav", "name": "Fav", "is_favorite": True, "is_local": False, "path": ["Root", "Fav #d--fav"]},
            {"id": "loc", "name": "Loc", "is_favorite": False, "is_local": True, "path": ["Root", "Fav #d--fav", "Loc #d--local"]},
            {"id": "plain", "name": "Plain", "path": ["Root", "Plain #d"]}]}
        for data, params in (({}, {"detail": "full", "favorites_only": True}),
                             ({"all": True}, {"detail": "full", "favorites_only": False}),
                             ({"local": True}, {"detail": "full", "favorites_only": True, "include_local": True}),
                             ({"all": True, "local": True}, {"detail": "full", "favorites_only": False, "include_local": True}),
                             ({"all": False, "local": False}, {"detail": "full", "favorites_only": True})):
            with self.subTest(data=data):
                self.client.calls.clear()
                code, _, result = self.request(DOCKS, data=data)
                self.assertEqual(code, 200, result)
                self.assertEqual(self.client.calls, [("anchor", "dock.list", params)])
                self.assertEqual((result["all"], result["local"]), (data.get("all", False), data.get("local", False)))
                self.assertEqual(result["errors"], [])
                self.assertEqual(result["docks"], [{"handle": "fav", "name": "Fav", "favorite": True, "local": False, "depth": 0},
                                                   {"handle": "loc", "name": "Loc", "favorite": False, "local": True, "depth": 1},
                                                   {"handle": "plain", "name": "Plain", "depth": 0}])
        self.client.calls.clear()
        for bad in ({"all": 1}, {"favorites_only": False}, [], {"local": "true"}):
            self.assertEqual(self.request(DOCKS, data=bad)[0], 400)
        self.assertEqual(self.request(DOCKS, method="GET")[0], 405)
        self.assertEqual(self.request(DOCKS + "?all=1", data={})[0], 400)
        self.assertEqual(self.client.calls, [])
        self.client.failure = lambda family, verb, p: verb == "dock.list"
        code, _, result = self.request(DOCKS, data={"all": True})
        self.assertEqual(code, 200)
        self.assertEqual(result["docks"], [])
        self.assertEqual(result["errors"][0]["source"], "docks")
        self.assertIn(server.NO_GLIMPSE_TAB, result["errors"][0]["error"])

    def test_ancestors_route_returns_the_daemons_f3_markdown(self):
        self.client.markdown = "Key: ⚓ Dock\n\n# ⦿ 🗡️ Workflowy Root\n## ⦿ Shelf ⚓ ⭐\n### • [ap:LEAF01] Leaf\n\n→ `f149bfe4-68b2-460a-9a6c-b9acaafd80bd`"
        code, headers, result = self.request(ANCESTORS, data={"handle": " [ap:LEAF01] "})
        self.assertEqual(code, 200, result)
        self.assertEqual(self.client.calls, [("node", "ancestors", {"node_handle": "[ap:LEAF01]", "uuids": "leaf"})])
        self.assertEqual(result["markdown"], self.client.markdown)
        self.assertEqual(result["bytes"], len(self.client.markdown.encode()))
        self.assertEqual((result["handle"], result["uuids"]), ("[ap:LEAF01]", "leaf"))
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.request(ANCESTORS, data={"handle": "f149bfe4", "uuids": "every-level"})[0], 200)
        self.assertEqual(self.client.calls[-1], ("node", "ancestors", {"node_handle": "f149bfe4", "uuids": "every-level"}))
        self.client.calls.clear()
        for bad in ({}, {"handle": ""}, {"handle": "a\nb"}, {"handle": "x" * 201}, {"handle": "abcd1234", "uuids": "all"},
                    {"handle": "abcd1234", "metrics": False}, {"handle": 3}):
            with self.subTest(bad=bad):
                self.assertEqual(self.request(ANCESTORS, data=bad)[0], 400)
        self.assertEqual(self.request(ANCESTORS, method="GET")[0], 405)
        self.assertEqual(self.client.calls, [])
        self.client.script = [GlimpseError("Node not found: abcd1234")]
        code, _, result = self.request(ANCESTORS, data={"handle": "abcd1234"})
        self.assertEqual((code, result["status"], result["error"]["message"]), (503, "daemon", "Node not found: abcd1234"))
        self.client.script = [{"not": "markdown"}]
        self.assertEqual(self.request(ANCESTORS, data={"handle": "abcd1234"})[0], 503)

    def test_refresh_is_explicit_throttled_including_failure(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                self.httpd.glimpse_refresh_attempt = None
                self.client.calls.clear()
                self.client.failure = (lambda f, v, p: v == "cache.refresh") if failure else None
                with patch("server.time.monotonic", return_value=100):
                    code, _, result = self.request(REFRESH, data={}, door=True)
                self.assertEqual(code, 503 if failure else 200)
                self.assertIn("attemptedAt", result)
                self.assertEqual(self.client.calls, [("system", "cache.refresh", {})])
                with patch("server.time.monotonic", return_value=101):
                    code, _, result = self.request(REFRESH, data={}, door=True)
                self.assertEqual(code, 429)
                self.assertEqual(result["retryAfterSeconds"], 29)
                self.assertIn("30 seconds", result["error"]["message"])
                self.assertEqual(len(self.client.calls), 1)
                with patch("server.time.monotonic", return_value=130):
                    self.request(REFRESH, data={}, door=True)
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
        self.assertEqual(self.request(REFRESH, data={"force": True}, door=True)[0], 400)

    def test_wrong_options_schema_methods_and_content_type(self):
        for options in ({"unknown": True}, {"headings_only": 1}, {"sort_direction": "desc"}, {"sort_by": "none", "sort_direction": "asc"}, [], {"recent": 3}):
            self.assertEqual(self.render({"node": "abcd1234"}, options)[0], 400)
        self.assertEqual(self.request(data={"kind": "parcel", "value": {"node": "abcd1234"}, "tool": "node"})[0], 400)
        for path, method, expected in ((RENDER, "GET", 405), (CATALOG, "POST", 404), (REFRESH, "GET", 405)):
            self.assertEqual(self.request(path, method=method, data={})[0], expected, (path, method))
        self.assertEqual(self.request(RENDER + "?refresh=1", data={})[0], 400)
        self.assertEqual(self.request(data={}, headers={"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(self.client.calls, [])

    def test_guard_before_client_and_file_reads_and_no_preflight(self):
        class RemotePeerHandler(server.Handler):
            """The same Handler from a non-loopback peer: no declared header is an identity."""
            @property
            def client_address(self):
                return ("198.51.100.7", 51234)

            @client_address.setter
            def client_address(self, value):
                pass

        remote = ThreadingHTTPServer(("127.0.0.1", 0), RemotePeerHandler)
        remote.glimpse_client_factory = lambda: self.client
        remote.access_verifier = verifier()
        remote.nexus_source, remote.companion_source, remote.source_store = (
            self.httpd.nexus_source, self.httpd.companion_source, self.httpd.source_store)
        remote_thread = threading.Thread(target=remote.serve_forever, daemon=True)
        remote_thread.start()
        self.addCleanup(remote_thread.join)
        self.addCleanup(remote.server_close)
        self.addCleanup(remote.shutdown)
        methods_paths = ((RENDER, "POST", {"kind": "parcel", "value": {"node": "abcd1234"}}),
                         (CATALOG, "GET", None), (REFRESH, "POST", {}), (DOCKS, "POST", {"all": True}),
                         (ANCESTORS, "POST", {"handle": "abcd1234"}),
                         ("/api/glimpse/writer", "POST", {"handle": "abcd1234"}),
                         (self.nexus("marked.min.js"), "GET", None), ("/glimpse.html", "GET", None),
                         (self.companion("glimpse.js"), "GET", None), (self.companion("glimpse.css"), "GET", None))
        for path, method, data in methods_paths:
            with self.subTest(peer="remote", path=path):
                with patch.object(pathlib.Path, "read_bytes", side_effect=AssertionError("unguarded file read")):
                    code, _, body = self.request(path, method=method, data=data, port=remote.server_port,
                                                 headers={"Origin": "https://foreign.invalid",
                                                          "Tailscale-User-Login": "dan@example.test"})
                self.assertEqual((code, body["status"]), (403, "verified_door_required"))
                code, headers, body = self.request(path, method="OPTIONS")
                self.assertEqual((code, body["status"]), (403, "preflight_not_admitted"))
                self.assertNotIn("Access-Control-Allow-Origin", headers)
        # Class A writes (/api/glimpse/cache-refresh and /api/glimpse/writer) need a verified Dan door on loopback too.
        for path, data in ((REFRESH, {}), ("/api/glimpse/writer", {"handle": "abcd1234"})):
            with self.subTest(peer="loopback", path=path):
                with patch.object(pathlib.Path, "read_bytes", side_effect=AssertionError("unguarded file read")):
                    code, _, body = self.request(path, method="POST", data=data)
                self.assertEqual((code, body["status"]), (403, "dan_door_required"))
        # A GET with declared Host/Origin headers is still an ordinary loopback read (no identity from headers).
        self.assertEqual(self.client.calls, [], "no remote or door-refused request reached the client")
        self.assertEqual(self.request(CATALOG, method="GET", headers={"Origin": "https://foreign.invalid"})[0], 200)
        self.assertEqual([c[:2] for c in self.client.calls], [("slice_group", "list"), ("anchor", "dock.list")])

    def test_commit_addressed_assets_exact_bytes_mime_and_retained_lookup(self):
        for name in ASSETS:
            with self.subTest(name=name):
                code, headers, data = self.request(self.nexus(name), method="GET")
                self.assertEqual(code, 200)
                self.assertEqual(data, (self.assets / name).read_bytes())
                self.assertEqual(headers["Cache-Control"], "public, max-age=31536000, immutable")
                if name.endswith(".js"):
                    self.assertIn("javascript", headers["Content-Type"])
                elif name.endswith(".css"):
                    self.assertIn("text/css", headers["Content-Type"])
                else:
                    self.assertIn("font/woff2", headers["Content-Type"])
        marked = self.assets / "marked.min.js"
        self.assertIn(b"v15.0.12", self.request(self.nexus("marked.min.js"), method="GET")[2])
        # A retained prior commit's materialized snapshot serves its own immutable bytes, never the pinned commit's.
        code, headers, data = self.request(self.nexus("marked.min.js", self.RETAINED_COMMIT), method="GET")
        self.assertEqual((code, data), (200, b"retained commit bytes"))
        self.assertEqual(headers["Cache-Control"], "public, max-age=31536000, immutable")
        # Unknown or unmaterialized commits are 404: the pinned snapshot is never substituted for another URL.
        for commit in ("0" * 40, self.NEXUS_COMMIT[:-1], "g" * 40, "local"):
            with self.subTest(commit=commit):
                code, _, result = self.request(f"/src/nexus/{commit}/marked.min.js", method="GET")
                self.assertEqual(code, 404, result)
                self.assertEqual(result["schemaVersion"], 1)
        # The removed unversioned /nexus-md/* route is gone.
        for path in ("/nexus-md/marked.min.js", "/nexus-md/katex/fonts/KaTeX_Main-Regular.woff2"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path, method="GET")[0], 404)
        # A pinned snapshot that lacks the file is still a 404 naming the commit.
        marked.unlink()
        code, _, result = self.request(self.nexus("marked.min.js"), method="GET")
        self.assertEqual(code, 404)
        self.assertIn(self.NEXUS_COMMIT, result["error"])

    def test_asset_allowlist_nested_font_and_symlink_escape(self):
        (self.assets / "private.txt").write_text("not served")
        (self.checkout / "outside").write_text("outside")
        (self.assets / "glimpse-md-render.js").unlink()
        (self.assets / "glimpse-md-render.js").symlink_to(self.checkout / "outside")
        for name in ("private.txt", "../outside", "katex/fonts/../katex.min.js", "katex/fonts/sub/a.woff2", "katex/fonts/%2e%2e", "glimpse-md-render.js"):
            self.assertEqual(self.request(self.nexus(name), method="GET")[0], 404, name)
        # The same names under an unknown commit stay 404 before any file is read.
        for name in ("marked.min.js", "katex/fonts/../katex.min.js"):
            self.assertEqual(self.request(self.nexus(name, "0" * 40), method="GET")[0], 404, name)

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

    def test_actual_nexus_renderer_bytes_when_present(self):
        actual = pathlib.Path("/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools-wt-paneviews")
        if not (actual / "workflowy-glimpse-cache/glimpse-md-render.js").is_file():
            self.skipTest("B1 renderer not delivered yet")
        self.httpd.nexus_source = {**self.httpd.nexus_source, "root": str(actual)}
        for name in ASSETS:
            code, _, data = self.request(self.nexus(name), method="GET")
            self.assertEqual(code, 200)
            self.assertEqual(data, (actual / "workflowy-glimpse-cache" / name).read_bytes())
        self.assertIn(b"v15.0.12", self.request(self.nexus("marked.min.js"), method="GET")[2])

    # ---- the row list (UnitSpec S §§5.1, 6.3, 6.4): include_rows, the envelope and the old-daemon retry

    def test_include_rows_is_a_boolean_option_for_parcels_only(self):
        for flag in (True, False):
            with self.subTest(flag=flag):
                self.client.calls.clear()
                code, _, result = self.render({"node": "abcd1234"}, {"include_rows": flag})
                self.assertEqual(code, 200, result)
                self.assertEqual(self.client.calls, [("glimpse", "run", {"render_spec": {"node": "abcd1234"}, "as_markdown": True, "include_rows": flag})])
                self.assertEqual(result["request"]["options"], {"include_rows": flag})
        self.client.calls.clear()
        for options in ({"include_rows": 1}, {"include_rows": "true"}, {"include_rows": None}):
            self.assertEqual(self.render({"node": "abcd1234"}, options)[0], 400, options)
        code, _, result = self.render("[ap:ESTATE1]", {"include_rows": True}, kind="estate")
        self.assertEqual(code, 400)
        self.assertIn("never an estate", result["error"]["message"])
        self.assertEqual(self.client.calls, [])

    def test_run_and_dock_forward_the_real_envelope_unchanged(self):
        for name, value, expected in (
                ("anchor_dock", {"dock": "20000000"}, ("anchor", "dock.render", {"dock_handle": "20000000", "as_markdown": True,
                                                                                "descend_policy": "stop_at_child_anchors", "include_rows": True})),
                ("slice_group", {"group": "Architecture"}, ("glimpse", "run", {"render_spec": {"group": "Architecture"}, "as_markdown": True, "include_rows": True})),
                ("raw_root_created_asc", {"subtree": "10000000"}, ("glimpse", "run", {"render_spec": {"subtree": "10000000"}, "as_markdown": True, "include_rows": True}))):
            with self.subTest(name=name):
                envelope = ENVELOPES[name]["structuredContent"]
                self.client.calls.clear()
                self.client.script = [json.loads(json.dumps(envelope))]
                code, _, result = self.render(value, {"include_rows": True})
                self.assertEqual(code, 200, result)
                self.assertEqual(self.client.calls, [expected])
                self.assertEqual(result["markdown"], envelope["markdown"])
                self.assertEqual(result["bytes"], len(envelope["markdown"].encode("utf-8")))  # Markdown only, never the rows
                self.assertEqual(result["rows"], envelope["rows"])
                self.assertEqual(result["render_spec"], envelope["render_spec"])
                self.assertEqual(set(result), {"schemaVersion", "markdown", "bytes", "renderedAt", "request", "rows", "render_spec"})

    def test_empty_rows_and_missing_spec_are_kept_as_given(self):
        self.client.script = [{"markdown": "(empty)", "rows": []}]
        result = self.render({"node": "abcd1234"}, {"include_rows": True})[2]
        self.assertEqual((result["markdown"], result["rows"]), ("(empty)", []))
        self.assertNotIn("render_spec", result)
        self.client.script = [{"markdown": "# x", "rows": [], "render_spec": None}]
        result = self.render({"node": "abcd1234"}, {"include_rows": True})[2]
        self.assertEqual(result["rows"], [])
        self.assertNotIn("render_spec", result)

    def test_plain_markdown_reply_is_document_only_without_warning(self):
        # An old daemon or an old shape: Markdown text, even with include_rows asked, and even if it looks like JSON.
        for markdown in (self.client.markdown, '{"markdown": "x", "rows": []}'):
            with self.subTest(markdown=markdown):
                self.client.script = [markdown]
                code, _, result = self.render({"node": "abcd1234"}, {"include_rows": True})
                self.assertEqual(code, 200, result)
                self.assertEqual(result["markdown"], markdown)
                self.assertNotIn("rows", result)
                self.assertNotIn("render_spec", result)
                self.assertNotIn("warning", json.dumps(result).lower())
        # A row envelope that was not asked for is not taken as Markdown.
        self.client.script = [ENVELOPES["node_parcel"]["structuredContent"]]
        self.assertEqual(self.render({"node": "abcd1234"})[0], 503)

    def test_malformed_envelope_is_an_error_not_a_document(self):
        for reply in ({"markdown": "# x", "rows": "nope"}, {"markdown": 3, "rows": []}, {"markdown": "# x", "rows": [], "render_spec": "x"}, {"rows": []}):
            with self.subTest(reply=reply):
                self.client.script = [reply]
                code, _, result = self.render({"node": "abcd1234"}, {"include_rows": True})
                self.assertEqual(code, 503, result)
                self.assertEqual(result["status"], "daemon")

    def test_pre_s1_daemon_refusal_retries_once_without_only_include_rows(self):
        typed_run = {**PRE_S1["forbidden_run"], "error": {**PRE_S1["forbidden_run"]["error"], "message": "unknown key",
                                                          "extra": {"parameters": ["include_rows"]}}}
        typed_dock = {**PRE_S1["forbidden_dock"], "error": {**PRE_S1["forbidden_dock"]["error"],
                                                            "extra": {"parameters": ["include_rows"]}}}
        for refusal, value, family, verb in ((typed_run, {"group": "Architecture"}, "glimpse", "run"),
                                             (typed_dock, {"dock": "abcd1234", "recursive": False}, "anchor", "dock.render")):
            with self.subTest(operation=refusal["operation"]):
                options = {"headings_only": True, "sort_by": "created", "sort_direction": "asc", "include_rows": True}
                self.client.calls.clear()
                self.client.script = [daemon_fault(refusal), "# Old daemon\n\nbody"]
                code, _, result = self.render(value, options)
                self.assertEqual(code, 200, result)
                self.assertEqual(len(self.client.calls), 2)
                first, second = self.client.calls
                self.assertEqual(first[:2], (family, verb))
                self.assertEqual(second[:2], (family, verb))
                self.assertIs(first[2]["include_rows"], True)
                self.assertEqual(second[2], {k: v for k, v in first[2].items() if k != "include_rows"})
                self.assertEqual(result["markdown"], "# Old daemon\n\nbody")
                self.assertNotIn("rows", result)
                self.assertNotIn("render_spec", result)
                self.assertEqual(result["request"]["options"], options)  # Refresh repeats the same request

    def test_retry_has_no_capability_memory_old_then_new_daemon(self):
        typed_run = {**PRE_S1["forbidden_run"], "error": {**PRE_S1["forbidden_run"]["error"],
                                                          "extra": {"parameters": ["include_rows"]}}}
        self.client.script = [daemon_fault(typed_run), "# old"]
        self.assertNotIn("rows", self.render({"node": "abcd1234"}, {"include_rows": True})[2])
        envelope = ENVELOPES["node_parcel"]["structuredContent"]
        self.client.calls.clear()
        self.client.script = [envelope]
        result = self.render({"node": "abcd1234"}, {"include_rows": True})[2]
        self.assertEqual(result["rows"], envelope["rows"])
        self.assertEqual(len(self.client.calls), 1)
        self.assertIs(self.client.calls[0][2]["include_rows"], True)

    def test_other_errors_are_not_retried(self):
        stale = ENVELOPES["stale_focus"]["structuredContent"]
        unknown = ENVELOPES["unknown_parameter"]["structuredContent"]
        typed_run = {**PRE_S1["forbidden_run"], "error": {**PRE_S1["forbidden_run"]["error"],
                                                          "extra": {"parameters": ["include_rows"]}}}
        cases = (daemon_fault(stale), daemon_fault(unknown),
                 daemon_fault(PRE_S1["forbidden_run"]),  # prose only, no typed extra.parameters
                 GlimpseError("forbidden parameter 'include_rows'; allowed parameters: []"),  # text only, no structured code
                 GlimpseError("x", {"code": "forbidden_parameter", "message": "forbidden parameter 'output_file'; allowed parameters: []"}),
                 GlimpseError("x", {"code": "forbidden_parameter", "message": "forbidden parameter 'include_rows'; allowed parameters: []",
                                    "extra": {"parameters": ["output_file"]}}),
                 GlimpseError("No live Workflowy tab connected; cannot read browser storage"))
        for error in cases:
            with self.subTest(error=str(error)[:60]):
                self.client.calls.clear()
                self.client.script = [error, "# must not be fetched"]
                code, _, result = self.render({"node": "abcd1234"}, {"include_rows": True})
                self.assertEqual(code, 503, result)
                self.assertEqual(len(self.client.calls), 1)
                self.assertNotIn("markdown", result)
        self.client.script = []
        # The stale-focus message stays visible, exactly as the daemon said it.
        self.client.script = [daemon_fault(stale)]
        result = self.render({"node": "abcd1234"}, {"include_rows": True})[2]
        self.assertIn("could not be resolved occurrence-exactly", result["error"]["message"])
        # Without include_rows a forbidden_parameter is never retried either.
        self.client.calls.clear()
        self.client.script = [daemon_fault(typed_run), "# no"]
        self.assertEqual(self.render({"node": "abcd1234"})[0], 503)
        self.assertEqual(len(self.client.calls), 1)

    def test_serialized_spec_with_a_row_focus_round_trips_to_run(self):
        # The daemon's own echoed blobs (all 19 serializer fields) with only focus replaced, as a View tap sends them.
        for name in ("anchor_dock", "slice_group", "raw_root_created_asc", "node_parcel", "tags_parcel"):
            with self.subTest(name=name):
                envelope = ENVELOPES[name]["structuredContent"]
                spec = json.loads(json.dumps(envelope["render_spec"]))
                self.assertEqual(len(spec), 19)
                row = envelope["rows"][-1]
                spec["focus"] = {"mode": "row", "uuid": row["uuid"], "ancestor_path": row["ancestor_path"], "occurrence": row["occurrence"]}
                self.client.calls.clear()
                self.client.script = [envelope]
                code, _, result = self.render(spec, {"include_rows": True})
                self.assertEqual(code, 200, result)
                self.assertEqual(self.client.calls, [("glimpse", "run", {"render_spec": spec, "as_markdown": True, "include_rows": True})])
                self.assertEqual(result["request"]["value"], spec)
        tap = ENVELOPES["anchor_dock_tap"]["params"]["render_spec"]
        self.client.script = [ENVELOPES["anchor_dock_tap"]["structuredContent"]]
        self.assertEqual(self.render(tap, {"include_rows": True})[0], 200)
        self.assertEqual(self.client.calls[-1][2]["render_spec"]["focus"]["occurrence"], 0)

    def test_serialized_spec_keeps_read_only_directive_rejection(self):
        spec = json.loads(json.dumps(ENVELOPES["anchor_dock"]["structuredContent"]["render_spec"]))
        for extra in ({"output_file": "x"}, {"push_to_modal": True}, {"target_tab": 1}, {"kind": "live_dom"}, {"verb": "delete"}, {"unknown_field": 1}):
            with self.subTest(extra=extra):
                self.client.calls.clear()
                self.assertEqual(self.render({**spec, **extra}, {"include_rows": True})[0], 400)
                self.assertEqual(self.client.calls, [])

    def test_wire_limit_counts_rows_too(self):
        row = {"uuid": "u", "ancestor_path": [], "occurrence": 0, "depth": 0, "name": "x" * 1024}
        self.client.script = [{"markdown": "# small", "rows": [row] * (17 * 1024)}]
        code, _, result = self.render({"node": "abcd1234"}, {"include_rows": True})
        self.assertEqual(code, 413)
        self.assertEqual(result["status"], "size")
        self.assertIn("16 MiB", result["error"])


class StartupBindingTests(unittest.TestCase):
    def test_main_refuses_unbound_startup_before_binding_any_source(self):
        class NeverServed:
            def __init__(self, address, handler):
                raise AssertionError("no server is built outside a published snapshot")

        with patch.object(server.published_source, "identity_from_file", return_value=None), \
                patch.object(server, "ThreadingHTTPServer", NeverServed):
            with self.assertRaises(SystemExit) as caught:
                server.main([])
        message = str(caught.exception)
        self.assertIn("published source identity not recorded", message)
        self.assertIn("transcription-pane/start.sh", message)


if __name__ == "__main__":
    unittest.main()
