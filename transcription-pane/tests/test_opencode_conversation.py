"""Whole V2 conversation, raw-size authority, cursor/topology and byte-bound contracts (stateless 9g)."""
import scratch_settings
import json
import pathlib
import subprocess
import sys
import unittest
from urllib.parse import parse_qs, urlsplit

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
import opencode_conversation as oc
import opencode_records
from opencode_programs import Unavailable

SID = "ses_fixture0001"


def fixture():
    text = (HERE / "opencode-conversation-wire.json").read_text(encoding="utf-8")
    fields = oc.raw_members(text)
    return json.loads(fields["session"]), list(oc.raw_members(fields["messages"]).values())


def node_snapshots(corpus):
    js = """require(process.argv[1]); const fs=require('fs');
    const rows=JSON.parse(fs.readFileSync(0,'utf8'));
    console.log(JSON.stringify(rows.map(raw=>{const v=opcToolText.toolSnapshotText(JSON.parse(raw),opcToolText.rawMembers(raw));
    return Object.fromEntries(['input','output','status','pending','hasInput','hasOutput','hasError','inputBytes','outputBytes'].map(k=>[k,v[k]]));})));"""
    path = HERE.parents[1] / "transcription-pane/static/tool-record-text.js"
    result = subprocess.run(["node", "-e", js, str(path)], input=json.dumps(corpus), text=True, capture_output=True, timeout=15, check=True)
    return json.loads(result.stdout)


def message(n, kind="user", **extra):
    return {"id": "msg_" + str(n), "type": kind, "text": "row " + str(n), "time": {"created": 1792390000000 + n}, **extra}


def surrogate_cases(cut="\ud83d"):
    """The eight WO-1 faces, plus each recorded-detail encoding branch."""
    text = "before 汉😀 " + cut + " after\nliteral \\ud83d"
    states = {
        "i-output": {"status": "completed", "input": {"command": "ls"}, "output": text},
        "ii-input": {"status": "completed", "input": text, "output": "done"},
        "iii-content": {"status": "completed", "input": {}, "content": [{"type": "text", "text": text}]},
        "iv-error": {"status": "error", "input": {}, "error": text, "output": "partial"},
    }
    cases = {name: message(1, "assistant", text="", finish="tool-calls", content=[{
        "type": "tool", "id": "prt_cut", "name": "shell", "state": state}]) for name, state in states.items()}
    for name, typ in (("v-text", "text"), ("vi-reasoning", "reasoning"), ("unknown-part", "future-part")):
        cases[name] = message(1, "assistant", text="", finish="tool-calls", content=[{"type": typ, "text": text}])
    cases["vii-user"] = message(1, text=text)
    cases["viii-flag"] = message(1, "compaction", summary=text)
    cases["viii-unknown"] = message(1, "future-message", detail=text)
    cases["viii-shell"] = message(1, "shell", output={"output": text})
    cases["assistant-state"] = message(1, "assistant", text="", finish="tool-calls", content=[], error=text)
    return cases


class Wire:
    """Opaque returned-cursor API double supporting both opencode_records.Transport and legacy request()."""

    def __init__(self, messages=None):
        self.session, initial = fixture()
        self.messages = initial if messages is None else [json.dumps(m) if isinstance(m, dict) else m for m in messages]
        self.calls, self.active, self.fail, self.hook = [], {SID: {"type": "running"}}, None, None
        self.cursors, self.serial = {}, 0

    def request(self, path, timeout=10, *, raw=False):
        self.calls.append(path)
        if self.hook:
            self.hook(path)
        if self.fail and self.fail(path):
            raise Unavailable("offline")
        parsed = urlsplit(path)
        if parsed.path == "/api/session/active":
            data = json.dumps({"data": self.active}, separators=(",", ":")).encode()
        elif parsed.path.endswith("/message"):
            q = parse_qs(parsed.query)
            limit = int(q["limit"][0])
            if "cursor" in q:
                assert set(q) == {"cursor", "limit"}, "opaque continuation must not repeat order"
                order, start = self.cursors[q["cursor"][0]]
            else:
                order, start = q["order"][0], 0
            items = self.messages if order == "asc" else list(reversed(self.messages))
            page = items[start:start + limit]
            nxt = None
            if page:
                self.serial += 1
                nxt = "opaque:" + str(self.serial)
                self.cursors[nxt] = order, start + len(page)
            data = ('{"data":[' + ",".join(page) + '],"cursor":{"next":' + json.dumps(nxt) + '}}').encode()
        elif "/message/" in parsed.path:
            mid = parsed.path.rsplit("/", 1)[1]
            m = next((m for m in self.messages if json.loads(m)["id"] == mid), None)
            if m is None:
                raise Unavailable("missing", code=404, status="missing")
            data = ('{"data":' + m + '}').encode()
        else:
            session = {**self.session, "id": parsed.path.rsplit("/", 1)[1]}
            data = json.dumps({"data": session}, separators=(",", ":")).encode()
        return data if raw else json.loads(data)

    def transport(self, path):
        """opencode_records.Transport adapter: (path) -> (status, payload)."""
        try:
            body = self.request(path, raw=True)
        except Unavailable as error:
            if getattr(error, "code", None) == 404:
                return 404, {"error": str(error)}
            raise opencode_records.OpenCodeReadError(str(error)) from error
        return 200, body

    def set(self, index, **changes):
        obj = json.loads(self.messages[index])
        obj.update(changes)
        self.messages[index] = json.dumps(obj)


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.wire = Wire()
        self.reader = oc.OpenCodeConversation(self.wire.transport)
        self.page = self.reader.events(id=SID, fromSeq=0)
        self.rows = self.page["events"]

    def row(self, ref):
        return next(r for r in self.rows if r["uuid"] == ref)

    def test_complete_envelope_and_every_source_slot(self):
        expected = ["msg_user_m"] + ["msg_work_p" + str(i) for i in range(7)] + [
            "msg_empty_user_m", "msg_synthetic_m", "msg_system_m", "msg_skill_m", "msg_shell_m", "msg_compact_m",
            "msg_agent_m", "msg_model_m", "msg_location_m", "msg_final_p0", "msg_idle_m", "msg_unknown_m",
            "msg_error_p0", "msg_error_state", "msg_interrupted_m", "msg_started_p0", "msg_started_p1", "msg_started_p2"]
        self.assertEqual([r["uuid"] for r in self.rows], expected)
        self.assertEqual([r["seq"] for r in self.rows], list(range(len(expected))))
        for r in self.rows:
            self.assertEqual(r["recordRef"], r["uuid"])
            self.assertEqual(type(r["toolResults"]), int)
            self.assertEqual(r["toolResults"], 0)
            self.assertTrue(oc.safe_ref(r["recordRef"]))
        self.assertEqual(self.row("msg_empty_user_m")["text"], "")
        self.assertEqual(self.page["backend"], "opencode")
        self.assertEqual(self.page["copy"], "live")
        self.assertEqual(self.page["sessionRef"], SID)
        self.assertEqual(self.page["scopeRef"], "main")
        self.assertIsNone(self.page["sessionInfo"])
        for k in ("branches", "traces", "subagentActivity", "summaryUpdates", "diagnostics", "eventUpdates"):
            self.assertEqual(self.page[k], [])
        for k in ("leafRef", "targetRef", "indexLimit"):
            self.assertIsNone(self.page[k])
        for k in ("contextReadout", "indexingContinuation", "targetInfo", "executionId", "generation", "liveState",
                  "incidents", "subagents", "indexRevision", "snapshotRevision", "sourceProgress", "busy", "runningCalls"):
            self.assertNotIn(k, self.page)

    def test_reasoning_empty_encrypted_unfinished_and_no_provider_envelopes(self):
        self.assertEqual(self.row("msg_work_p0")["thinking"][0]["text"], "Recorded reasoning.")
        self.assertEqual(self.row("msg_work_p1")["thinking"][0]["availability"], "redacted")
        self.assertIsNone(self.row("msg_work_p1")["thinking"][0]["text"])
        self.assertEqual(self.row("msg_work_p2")["thinking"][0]["text"], "")
        live = self.row("msg_started_p0")
        self.assertTrue(live["partial"])
        self.assertEqual(live["thinking"], [{"blockIndex": 0, "availability": "stored", "streaming": True,
                                             "text": "", "textBytes": 0}])
        self.assertNotIn("TEST_SENTINEL", json.dumps(self.page))
        self.assertIn("ordinary input key", json.dumps(self.page))

    def test_per_block_metadata_time_and_call_child(self):
        row = self.row("msg_work_p4")
        call = row["calls"][0]
        self.assertEqual(row["time"], 1792390003)
        self.assertEqual(self.row("msg_work_p3")["time"], 1792390002)
        self.assertEqual((row["model"], row["effort"], row["agent"]), ("block-model", "xhigh", "quick-worker"))
        self.assertEqual(call["childSessionId"], "ses_child000001")
        self.assertEqual(call["status"], "stored")
        self.assertEqual((call["messageId"], call["partIndex"], call["block"], call["id"]), ("msg_work", 4, 4, "prt_real"))
        snap = self.reader.snapshot(id=SID, callRef=call["callRef"], fileEpoch=self.page["fileEpoch"])
        self.assertEqual(call["inputBytes"], snap["inputBytes"])
        self.assertEqual(self.row("msg_started_p2")["calls"][0]["status"], "pending-or-missing")
        self.assertIsNone(self.row("msg_started_p2")["calls"][0]["outputBytes"])

    def test_labelled_meta_shell_unknown_error_and_malformed_tool(self):
        for kind in ("synthetic", "system", "skill"):
            r = self.row("msg_" + kind + "_m")
            self.assertEqual(r["kind"], kind)
            self.assertTrue(r["isMeta"])
            self.assertIn("Full " + kind + " text", r["text"])
        shell = self.row("msg_shell_m")
        self.assertEqual(shell["kind"], "shell")
        self.assertEqual(shell["calls"], [])
        for text in ("printf hello", "hello\nall stored output", '"truncated": false', '"cursor": 23', 'exit: 0'):
            self.assertIn(text, shell["text"])
        self.assertIn("future-message", self.row("msg_unknown_m")["text"])
        self.assertIn("Unknown parts stay readable", self.row("msg_work_p5")["text"])
        self.assertEqual(self.row("msg_work_p6")["calls"], [])
        self.assertIn("no unique part id", self.row("msg_work_p6")["text"])
        self.assertIn('"attempt": 2', self.row("msg_error_state")["text"])
        self.assertIn("failed step", self.row("msg_error_state")["text"])
        for mid, kind in (("compact", "compaction"), ("agent", "agent-switched"),
                          ("model", "model-switched"), ("location", "location-switched")):
            row = self.row("msg_" + mid + "_m")
            self.assertEqual(row["kind"], "task")
            self.assertEqual(row["originKind"], kind)
            self.assertTrue(row["text"].startswith("description: OpenCode · " + kind))

    def test_receipt_idle_cost_and_last_step_tokens_not_summed(self):
        r = self.row("msg_idle_m")["receipt"]
        self.assertEqual(r["total_cost_usd"], .75)
        self.assertEqual(r["usage"], {"input_tokens": 99, "output_tokens": 8, "reasoning_tokens": 7,
                                      "cache_read_input_tokens": 6, "cache_creation_input_tokens": 5})
        self.assertFalse(r["is_error"])
        self.assertNotIn("origin", r)
        self.assertIsNone(self.row("msg_interrupted_m")["receipt"]["is_error"])
        self.assertNotIn("msg_final_r", [r["uuid"] for r in self.rows])
        for steps, cost in (([{"type": "assistant", "cost": 0}], 0), ([{"type": "assistant"}], None),
                            ([{"type": "assistant", "cost": 1}, {"type": "assistant"}], None)):
            self.assertEqual(oc.receipt(steps, "failed")["total_cost_usd"], cost)
        self.assertTrue(oc.receipt([], "failed")["is_error"])
        self.assertIsNone(oc.receipt([], "future-outcome")["is_error"])

    def test_tool_states_duplicates_and_unusual_values_do_not_drop_parts(self):
        parts = [{"type": "tool", "id": "p" + str(i), "state": {"status": status, "input": False, "content": []}}
                 for i, status in enumerate(("streaming", "running", "completed", "error", "future", None))]
        parts.extend([{"type": "tool", "id": "dup"}, {"type": "tool", "id": "dup"}])
        source = oc.Message.read(json.dumps(message(1, "assistant", content=parts, text="")))
        rows = oc.build_rows(SID, [source])
        self.assertEqual(len(rows), 8)
        self.assertEqual([r["calls"][0]["status"] for r in rows[:4]], ["not-final-fragment", "pending-or-missing", "stored", "error"])
        self.assertIn("unknown", rows[4]["calls"][0]["status"])
        self.assertEqual([r["calls"] for r in rows[-2:]], [[], []])

    def test_empty_user_immediately_after_tool_is_never_a_folded_carrier(self):
        sources = [oc.Message.read(json.dumps(message(0, "assistant", content=[{
            "type": "tool", "id": "p", "name": "shell", "state": {"status": "completed", "input": {}, "content": []}}]))),
            oc.Message.read(json.dumps(message(1, text="")))]
        rows = oc.build_rows(SID, sources)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(rows[0]["calls"]), 1)
        self.assertEqual(rows[1]["kind"], "user")
        self.assertEqual(rows[1]["text"], "")
        self.assertEqual(rows[1]["toolResults"], 0)
        self.assertIs(type(rows[1]["toolResults"]), int)

    def test_preview_refusal_does_not_change_raw_snapshot_size(self):
        for payload in ('{"a":1,"a":2}', "[" * 140 + "0" + "]" * 140, '{"big":900719925474099312345}'):
            state = '{"input":' + payload + ',"content":[]}'
            self.assertEqual(oc.input_preview(state)["status"], "unavailable")
            self.assertEqual(oc.snapshot_text(state)["inputBytes"], len(payload.encode()))

    def test_ref_digest_and_worst_case_cursor_length(self):
        mid = "unsafe identifier/" * 30
        rows = oc.build_rows(SID, [oc.Message.read(json.dumps(message(1, id=mid)))])
        self.assertTrue(oc.safe_ref(rows[0]["uuid"]))
        cursor = self.reader._cursor("ses_" + "z" * 64, "oc_" + "f" * 16, oc.SAFE_INTEGER)
        self.assertTrue(oc.safe_ref(cursor))
        self.assertLessEqual(len(cursor), 256)
        self.assertEqual(self.reader._decode("ses_" + "z" * 64, cursor, "oc_" + "f" * 16), oc.SAFE_INTEGER)


class SnapshotTests(unittest.TestCase):
    def test_direct_snapshot_normalizes_recorded_files_without_changing_raw_contract(self):
        from test_tool_diff import opencode_fixture
        from tool_diff import opencode_diff
        f = opencode_fixture()
        for status in ("completed", "pending", "error"):
            with self.subTest(status=status):
                state = {**f["state"], "status": status}
                if status == "error":
                    state["error"] = "failure"
                part = {"type": "tool", "id": "prt_diff", "name": "patch", "state": state}
                wire = Wire([message(1, "assistant", text="", content=[part])])
                reader = oc.OpenCodeConversation(wire.transport)
                page = reader.events(id=SID)
                call = page["events"][0]["calls"][0]
                snap = reader.snapshot(id=SID, callRef=call["callRef"], fileEpoch=page["fileEpoch"])
                self.assertEqual(snap["diff"], opencode_diff("patch", state))
                raw_state = oc.raw_members(oc.raw_members(oc._wire(json.loads(wire.messages[0])))["content"])[0]
                raw_state = oc.raw_members(raw_state)["state"]
                raw = oc.snapshot_text(raw_state)
                self.assertEqual([snap[k] for k in ("input", "inputBytes", "outputBytes")],
                                 [raw[k] for k in ("input", "inputBytes", "outputBytes")])
                self.assertEqual(snap["output"], raw["output"])
                self.assertNotIn("diff", raw)
                self.assertNotIn("diff", call)
                if status == "completed":
                    self.assertEqual(snap["diff"]["files"][0]["hunks"][1]["newStart"], 900)
                else:
                    self.assertFalse(snap["diff"]["complete"])

    def test_actual_packaged_js_differential_corpus(self):
        corpus = (HERE / "opencode-snapshot-corpus.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([oc.snapshot_text(raw) for raw in corpus], node_snapshots(corpus))

    def test_witness_refuses_honestly_until_read_session_exists(self):
        wire = Wire()
        reader = oc.OpenCodeConversation(wire.transport)
        page = reader.events(id=SID, fromSeq=0)
        call = next(r["calls"][0] for r in page["events"] if r["calls"])
        with self.assertRaises(oc.ReaderError) as caught:
            reader.witness(id=SID, messageId=call["messageId"], partIndex=call["partIndex"],
                           callRef=call["callRef"], fileEpoch=page["fileEpoch"])
        self.assertEqual((caught.exception.code, caught.exception.status), (503, "unknown_coverage"))


class SurrogateTests(unittest.TestCase):
    def test_every_face_cold_tail_and_first_preserves_dense_row_identities(self):
        for cut in ("\ud83d", "\ude00"):
            controls = surrogate_cases("\ud83d\ude00")
            for face, source in surrogate_cases(cut).items():
                with self.subTest(face=face, cut=ascii(cut)):
                    messages = [message(0), source, message(2)]
                    wire = Wire(messages)
                    reader = oc.OpenCodeConversation(wire.transport)
                    control = oc.OpenCodeConversation(Wire([message(0), controls[face], message(2)]).transport)
                    expected = control.events(id=SID)["events"]
                    tail = reader.events(id=SID)
                    first = reader.events(id=SID, fromSeq=0)
                    for page in (tail, first):
                        self.assertEqual([r["uuid"] for r in page["events"]], [r["uuid"] for r in expected])
                        self.assertEqual([r["seq"] for r in page["events"]], list(range(len(expected))))
                        self.assertTrue(all(r["status"] == "stored" for r in page["events"]))
                        self.assertEqual(json.loads(oc.encoded(page)), page)
                        for row in page["events"]:
                            self.assertEqual(row["textBytes"], len(row["text"].replace(cut, "\ufffd").encode()))
                    self.assertEqual(tail["events"], first["events"])
                    if face in ("i-output", "ii-input", "iii-content", "iv-error"):
                        state_wire = oc.raw_members(oc.raw_members(oc._wire(source))["content"])[0]
                        state_wire = oc.raw_members(state_wire)["state"]
                        snapshot = node_snapshots([state_wire])[0]
                        call = first["events"][1]["calls"][0]
                        self.assertEqual((call["inputBytes"], call["outputBytes"]),
                                         (snapshot["inputBytes"], snapshot["outputBytes"]))
                    # Stateless epoch witnesses the read: appending a message yields 409 stale-epoch.
                    wire.messages.append(json.dumps(message(3)))
                    with self.assertRaises(oc.ReaderError) as stale:
                        reader.events(id=SID, fileEpoch=tail["fileEpoch"], cursor=tail["deltaCursor"])
                    self.assertEqual((stale.exception.code, stale.exception.status), (409, "stale-epoch"))

    def test_metadata_and_non_ref_message_id_keep_stored_strings(self):
        wire = Wire([message(0, id="msg_\ud83d", text="cut \ude00", agent="agent \ud83d",
                             model={"id": "model \ude00", "variant": "effort \ud83d"})])
        reader = oc.OpenCodeConversation(wire.transport)
        page = reader.events(id=SID)
        self.assertIsNone(page["sessionInfo"])
        self.assertEqual(page["events"][0]["text"], "cut \ude00\n\nOpenCode · recorded facts\n" + oc.detail({
            "agent": "agent \ud83d", "model": {"id": "model \ude00", "variant": "effort \ud83d"}}))
        self.assertEqual(json.loads(oc.encoded(page)), page)
        self.assertTrue(oc.safe_ref(page["events"][0]["uuid"]))
        self.assertNotEqual(page["events"][0]["uuid"], oc.row_ref("msg_\\ud83d", "m"))


class PagingTests(unittest.TestCase):
    def setup_reader(self, messages, **limits):
        self.wire = Wire(messages)
        self.reader = oc.OpenCodeConversation(self.wire.transport, **limits)
        return self.reader.events(id=SID)

    def error(self, status, **query):
        with self.assertRaises(oc.ReaderError) as e:
            self.reader.events(id=SID, **query)
        self.assertEqual(e.exception.status, status)
        return e.exception

    def test_cold_tail_and_all_older_rows_no_first_n_limit(self):
        page = self.setup_reader([message(i, "assistant", content=[{"type": "text", "text": str(i)},
                                                                   {"type": "reasoning", "text": "r"}],
                                          finish="tool-calls") for i in range(437)])
        self.assertEqual([r["seq"] for r in page["events"]], list(range(774, 874)))
        self.assertFalse(page["hasMore"])
        self.assertEqual(page["rowsAhead"], 0)
        rows, p = [], self.reader.events(id=SID, fromSeq=0)
        while True:
            self.assertLessEqual(len(p["events"]), 100)
            rows.extend(p["events"])
            if not p["hasMore"]:
                break
            p = self.reader.events(id=SID, fileEpoch=p["fileEpoch"], cursor=p["nextCursor"])
        self.assertEqual([r["seq"] for r in rows], list(range(874)))
        self.assertEqual(len(set(r["uuid"] for r in rows)), 874)
        self.assertEqual(self.reader.events(id=SID, fromSeq=9999)["events"], [])

    def test_missing_middle_changes_epoch_not_union(self):
        page = self.setup_reader([message(i) for i in range(30)])
        del self.wire.messages[22]
        self.error("stale-epoch", fileEpoch=page["fileEpoch"], cursor=page["deltaCursor"])
        fresh = self.reader.events(id=SID, fromSeq=0)
        self.assertNotEqual(fresh["fileEpoch"], page["fileEpoch"])
        self.assertNotIn("msg_22_m", [r["uuid"] for r in fresh["events"]])
        self.error("stale-epoch", fileEpoch=page["fileEpoch"], fromSeq=0)

    def test_suffix_revert_reorder_and_part_slots_require_resync(self):
        for action in ("revert", "reorder", "insert", "remove", "state"):
            with self.subTest(action=action):
                page = self.setup_reader([
                    message(0, "assistant", content=[{"type": "text", "text": "x"}, {"type": "tool", "id": "p", "state": {}}]),
                    message(1),
                ])
                if action == "revert":
                    self.wire.messages.pop()
                if action == "reorder":
                    self.wire.messages.reverse()
                if action in ("insert", "remove"):
                    m = json.loads(self.wire.messages[0])
                    parts = m["content"]
                    if action == "insert":
                        parts.insert(0, {"type": "reasoning", "text": "new"})
                    else:
                        parts.pop()
                    self.wire.set(0, content=parts)
                if action == "state":
                    self.wire.set(0, error="new observed state")
                self.error("stale-epoch", fileEpoch=page["fileEpoch"], cursor=page["deltaCursor"])

    def test_idle_replaces_provisional_legacy_receipt_via_epoch(self):
        page = self.setup_reader([message(0, "assistant", content=[{"type": "text", "text": "answer"}], finish="stop", cost=0)])
        self.assertEqual([r["uuid"] for r in page["events"]], ["msg_0_p0", "msg_0_r"])
        self.wire.messages.append(json.dumps(message(1, "idle", outcome="succeeded")))
        self.error("stale-epoch", fileEpoch=page["fileEpoch"], cursor=page["deltaCursor"])
        fresh = self.reader.events(id=SID)
        self.assertEqual(sum(r["kind"] == "result" for r in fresh["events"]), 1)

    def test_schema_cursors_and_session_identity(self):
        page = self.setup_reader([])
        for query in ({"fromSeq": True}, {"fromSeq": -1}, {"fromSeq": oc.SAFE_INTEGER + 1}, {"cursor": "bad"},
                      {"fileEpoch": "bad/epoch"}, {"fileEpoch": page["fileEpoch"], "cursor": "bad"},
                      {"fileEpoch": page["fileEpoch"], "cursor": page["deltaCursor"], "fromSeq": 0}):
            with self.subTest(query=query):
                self.error("schema", **query)
        other = self.reader._cursor("ses_other00001", page["fileEpoch"], 0)
        self.error("schema", fileEpoch=page["fileEpoch"], cursor=other)

    def test_row_and_page_bounds_are_visible_not_cropped(self):
        self.setup_reader([message(0, text="汉" * 6000), message(1)], response_limit=6000)
        limited = self.reader.events(id=SID, fromSeq=0)
        self.assertEqual(limited["events"][0]["status"], "response-limit")
        self.assertEqual(limited["events"][0]["uuid"], "msg_0_m")
        self.assertIsNone(limited["events"][0]["text"])
        self.assertEqual(limited["events"][0]["toolResults"], 0)
        self.assertLessEqual(len(oc.encoded(limited)), 6000)
        self.setup_reader([message(i, text="x" * 1000) for i in range(10)], response_limit=70000)
        page = self.reader.events(id=SID, fromSeq=0)
        self.assertLess(len(page["events"]), 10)
        self.assertTrue(page["hasMore"])
        self.assertEqual(page["events"][0]["text"], "x" * 1000)

    def test_the_limit_row_keeps_identity_call_star_and_semantic_facts(self):
        tools = {"type": "tool", "id": "prt_cut", "name": "shell",
                 "state": {"status": "completed", "input": {"k%d" % i: "v" * 20 for i in range(120)},
                           "output": "done"}}
        self.setup_reader([
            message(0, text="汉" * 6000),
            message(1, "assistant", text="", finish="tool-calls", content=[
                {"type": "text", "text": "the answer"}, tools]),
            message(2, "idle", outcome="succeeded")], response_limit=3000)
        page = self.reader.events(id=SID, fromSeq=0)
        # First row exceeds budget and becomes a response-limit placeholder while keeping identity/semantics.
        first = page["events"][0]
        self.assertEqual((first["uuid"], first["status"], first["semanticKind"]), ("msg_0_m", "response-limit", "user"))
        self.assertEqual(first["textBytes"], oc.text_bytes("汉" * 6000))
        self.assertEqual(first["prose"], {"availability": "unavailable", "hasProse": True})
        # Advancing to the oversized tool row preserves call identity, star key, and semantic facts.
        tool_page = self.reader.events(id=SID, fromSeq=2)
        tool = tool_page["events"][0]
        self.assertEqual((tool["uuid"], tool["status"], tool["semanticKind"], tool["textBytes"], tool["text"]),
                         ("msg_1_p1", "response-limit", "toolCarrier", 0, None))
        self.assertEqual(len(tool["calls"]), 1)
        call = tool["calls"][0]
        self.assertEqual((call["id"], call["name"], call["status"]), ("prt_cut", "shell", "stored"))
        self.assertEqual(call["star"]["key"], "item:opencode:" + SID + "@msg_1/prt_cut")
        self.assertNotIn("previewData", call)
        for key in ("uuid", "kind", "scope", "time", "model", "rowId", "receipt", "bodyBytes", "limitBytes"):
            self.assertIn(key, tool, key)

    def test_upstream_failure_propagates_loudly(self):
        self.setup_reader([message(i) for i in range(5)])
        self.wire.fail = lambda p: "/message" in p
        with self.assertRaises(opencode_records.OpenCodeReadError):
            self.reader.events(id=SID, fromSeq=0)


if __name__ == "__main__":
    unittest.main()
