"""Authenticated ephemeral upstream -> production Handler -> one mailbox -> unchanged inspector."""
import copy
import importlib.util
import json
import pathlib
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlencode

from test_opencode_conversation import SID, Wire, fixture, message, node_snapshots
import opencode_conversation as oc
import opencode_programs
import oc_client

spec = importlib.util.spec_from_file_location("opencode_api_pane", pathlib.Path(__file__).resolve().parents[1] / "server.py")
pane = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pane)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.wire = Wire()
        self.upstream_calls = []
        owner = self
        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                owner.upstream_calls.append((self.command, self.path, self.headers.get("Authorization")))
                if self.headers.get("Authorization") != "Basic fixture-auth":
                    self.send_error(401); return
                try:
                    body = owner.wire.request(self.path, 10, raw=True)
                    code = 200
                except opencode_programs.Unavailable as e:
                    code, body = e.code, b'{"error":"fixture unavailable"}'
                self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        class QuietHandler(pane.Handler):
            def log_message(self, *args): pass
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.server.opencode_conversation = oc.OpenCodeConversation()
        for server in (self.upstream, self.server):
            thread=threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        self.origin = "http://127.0.0.1:" + str(self.server.server_address[1])
        upstream = "http://127.0.0.1:" + str(self.upstream.server_address[1])
        for target, name, value in ((oc_client,"OPENCODE_BASE",upstream), (oc_client,"auth_header",lambda: "Basic fixture-auth"),
                                    (pane,"OPENCODE_BASE",upstream), (pane,"auth_header",lambda: "Basic fixture-auth"),
                                    (pane,"_tools",pane.ToolMailbox())):
            p=patch.object(target, name, value); p.start(); self.addCleanup(p.stop)

    def http(self, path, *, method="GET", data=None, origin=True, content_type="application/json"):
        body = None if data is None else data if isinstance(data, bytes) else json.dumps(data).encode()
        headers = {"Content-Type": content_type}
        if origin: headers["Origin"] = self.origin if origin is True else origin
        req = urllib.request.Request(self.origin + path, data=body, method=method, headers=headers)
        try:
            response = urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as e:
            response=e
        with response:
            body=response.read(); headers=response.headers; code=response.code
        return code, json.loads(body), body, headers

    def page(self):
        code, page, _, headers = self.http("/api/opencode/events?" + urlencode({"id":SID,"fromSeq":0}))
        self.assertEqual(code, 200); self.assertEqual(headers["Cache-Control"], "no-store")
        return page

    def click(self, page, **extra):
        row = next(r for r in page["events"] if r["calls"])
        call = row["calls"][0]
        return {"schemaVersion":1, "backend":"opencode", "id":SID, "messageId":call["messageId"],
                "partIndex":call["partIndex"], "callRef":call["callRef"], "fileEpoch":page["fileEpoch"],
                "selectorId":"opencode-page", "sequence":1, "observedAt":int(time.time()*1000)-10, **extra}

    def test_production_events_inspect_unchanged_read_record_preserves_wire_state(self):
        page = self.page(); click = self.click(page)
        code, ack, _, _ = self.http("/api/opencode/inspect", method="POST", data=click)
        self.assertEqual(code, 200); self.assertTrue(ack["ok"]); self.assertEqual(ack["backend"], "opencode")
        selected = ack["selection"]
        self.assertEqual(selected["origin"], "pane"); self.assertEqual(selected["instanceId"], "opencode-local")
        self.assertEqual(selected["association"], {"sessionCreated":1792390000000, "directory":"/fixture/workspace",
                                                  "messageCreated":1792390002000, "toolName":"subagent", "callId":None})
        self.assertNotIn("state", selected); self.assertNotIn("input", selected)
        code, mail, _, _ = self.http("/api/tool-selection", origin=False)
        self.assertEqual(mail, {k:ack[k] for k in ("epoch","revision","selection")})
        code, part, raw, _ = self.http("/api/tool-record?" + urlencode({k:ack[k] for k in ("epoch","revision")}), origin=False)
        self.assertEqual(code, 200)
        self.assertEqual(part["part"]["id"], "prt_real")
        part_wire = pane.wire_members(raw.decode())["part"]
        state_wire = pane.wire_members(part_wire)["state"]
        _, source = fixture()
        original = pane.wire_members(pane.wire_members(source[1])["content"])[4]
        self.assertEqual(state_wire, pane.wire_members(original)["state"])
        self.assertNotIn("providerState", pane.wire_members(part_wire))
        self.assertNotIn("providerResultState", pane.wire_members(part_wire))
        self.assertIn("ordinary input key", state_wire)
        self.assertIn("1e+02", state_wire); self.assertIn("-0", state_wire)
        self.assertNotIn(b"TEST_SENTINEL", raw)
        call = next(r["calls"][0] for r in page["events"] if r["calls"])
        snap = node_snapshots([state_wire])[0]  # the actual inspector helper on these exact HTTP state bytes
        self.assertEqual((call["inputBytes"], call["outputBytes"]), (snap["inputBytes"], snap["outputBytes"]))
        self.assertTrue(all(method == "GET" and auth == "Basic fixture-auth" for method, _, auth in self.upstream_calls))
        self.assertFalse(any(any(word in path for word in ("/prompt", "/control", "/credential")) for _, path, _ in self.upstream_calls))
        self.assertNotIn("fixture-auth", json.dumps(page) + json.dumps(ack) + raw.decode())

    def test_default_transport_parsed_callers_unchanged_and_one_fetch_raw(self):
        path = "/api/session/" + SID
        before=len(self.upstream_calls)
        parsed=opencode_programs.default_request(path,10)
        raw=opencode_programs.default_request(path,10,raw=True)
        self.assertEqual(parsed,json.loads(raw))
        self.assertEqual(len(self.upstream_calls)-before,2)
        self.assertIsInstance(raw,bytes)

    def test_route_methods_origins_strict_queries_and_json_fields(self):
        for path, method, expected in (("/api/opencode/events?id="+SID,"POST",405), ("/api/opencode/inspect","GET",405),
                                        ("/api/opencode/inspect","OPTIONS",403), ("/api/opencode/control","POST",405)):
            with self.subTest(path=path,method=method):
                self.assertEqual(self.http(path,method=method,data={} if method=="POST" else None)[0],expected)
        for query in ("", "id=", "id="+SID+"&id="+SID, "id="+SID+"&bogus=1", "id="+SID+"&fromSeq=-1",
                      "id="+SID+"&fromSeq=9007199254740992", "id="+SID+"&fileEpoch=", "id=../bad"):
            with self.subTest(query=query):
                code, obj, _, _=self.http("/api/opencode/events?"+query)
                self.assertEqual((code,obj["status"]),(400,"schema"))
        self.assertEqual(self.http("/api/opencode/events?id="+SID,origin="http://evil.invalid")[0],403)
        page=self.page(); click=self.click(page)
        for changes in ({"association":{}},{"input":"forbidden"},{"partIndex":True},{"messageId":"bad/ref"},
                        {"selectorId":"x"*257},{"schemaVersion":True},{"sequence":0},{"observedAt":True},{"fileEpoch":"bad/ref"}):
            with self.subTest(changes=changes):
                code,obj,_,_=self.http("/api/opencode/inspect",method="POST",data={**click,**changes})
                self.assertEqual((code,obj["status"]),(400,"schema"))
        self.assertEqual(self.http("/api/opencode/inspect",method="POST",data=click,content_type="text/plain")[0],403)
        self.assertEqual(self.http("/api/opencode/inspect?x=1",method="POST",data=click)[0],403)
        self.assertEqual(self.http("/api/opencode/inspect",method="POST",data=b"x"*32769)[0],413)

    def test_unknown_non_tool_stays_in_events_but_cannot_inspect_and_bad_witness(self):
        page=self.page(); click=self.click(page)
        for changes in ({"partIndex":3},{"partIndex":6},{"partIndex":99},{"messageId":"msg_missing"},{"callRef":"wrong"}):
            code,obj,_,_=self.http("/api/opencode/inspect",method="POST",data={**click,**changes})
            self.assertEqual((code,obj["status"]),(404,"missing"))
        self.assertIn("msg_work_p5",[r["uuid"] for r in page["events"]])
        m=json.loads(self.wire.messages[1]); del m["time"]["created"]; self.wire.messages[1]=json.dumps(m)
        code,obj,_,_=self.http("/api/opencode/inspect",method="POST",data=click)
        self.assertEqual((code,obj["status"]),(502,"read-failure"))
        self.assertIsNone(pane._tools.selection)

    def test_unlisted_child_restart_and_visible_upstream_failures(self):
        code,page,_,_=self.http("/api/opencode/events?id=ses_child000001")
        self.assertEqual(code,200); self.assertEqual(page["sessionInfo"]["id"],"ses_child000001")
        self.server.opencode_conversation=oc.OpenCodeConversation()
        code,obj,_,_=self.http("/api/opencode/events?"+urlencode({"id":"ses_child000001","fileEpoch":page["fileEpoch"],"cursor":page["deltaCursor"]}))
        self.assertEqual((code,obj["status"]),(409,"stale-epoch"))
        self.wire.fail=lambda p: "/message" in p
        code,obj,_,_=self.http("/api/opencode/events?id="+SID)
        self.assertEqual((code,obj["status"]),(502,"read-failure")); self.assertNotIn("events",obj)
        self.wire.fail=None
        with patch.object(opencode_programs,"READ_LIMIT",200):
            code,obj,_,_=self.http("/api/opencode/events?id="+SID)
        self.assertEqual((code,obj["status"]),(413,"response-limit")); self.assertIn("not cropped",obj["error"])

    def test_missing_session_invalid_envelope_and_busy_failure_are_distinct(self):
        def missing(path):
            if path=="/api/session/"+SID:
                raise opencode_programs.Unavailable("missing",code=404,status="missing")
        self.wire.hook=missing
        code,obj,_,_=self.http("/api/opencode/events?id="+SID)
        self.assertEqual((code,obj["status"]),(404,"missing"))
        self.wire.hook=None
        with patch.object(self.wire,"request",return_value=b'{"unexpected":[]}'):
            code,obj,_,_=self.http("/api/opencode/events?id="+SID)
        self.assertEqual((code,obj["status"]),(502,"read-failure")); self.assertNotIn("events",obj)
        self.wire.fail=lambda path: path=="/api/session/active"
        page=self.page()
        self.assertIsNone(page["busy"]); self.assertGreater(len(page["events"]),0)


if __name__ == "__main__": unittest.main()
