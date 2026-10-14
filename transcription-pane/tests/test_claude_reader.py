import json
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_reader as cr

SESSION = "00000000-0000-4000-8000-000000000001"


def uid(n):
    return str(uuid.UUID(int=n))


def record(n, parent=None, kind="user", content="hello", **extra):
    return {"sessionId": SESSION, "uuid": uid(n), "parentUuid": uid(parent) if parent else None,
            "type": kind, "version": "synthetic-v1", "isSidechain": False, "cwd": "/fixture",
            "origin": {"kind": "human"}, "message": {"role": kind, "content": content}, **extra}


def saturation_records(count=400):
    """Audit2's unscaled ~5.7MiB / 400-call descriptor-heavy history."""
    return [record(n, n-1 if n > 1 else None, "assistant", [{"type": "tool_use", "id": "call-"+str(n),
        "name": "mcp__workflowy__anchor", "input": {"verb": "point.capture",
        "params": {"field"+str(k): "x"*129 for k in range(100)}}}]) for n in range(1, count+1)]


class ReaderTests(unittest.TestCase):
    def test_summary_cap_is_256mib_and_other_source_body_page_record_bounds_unchanged(self):
        self.assertEqual(cr.INDEX_SUMMARY_BYTES,256*1024*1024)
        self.assertEqual((cr.SOURCE_LIMIT,cr.BODY_LIMIT,cr.PAGE_LIMIT,cr.PAGE_EVENTS,cr.INDEX_RECORDS),
                         (16*1024*1024,8*1024*1024,8*1024*1024,100,100000))

    def test_saturation_during_append_retains_frozen_pages_and_refuses_stale_witnesses(self):
        self.reader = cr.ClaudeReader([{"id":"test", "root":str(self.root)}], summary_limit=16*1024*1024)
        rows = saturation_records()
        self.write(rows[:200])
        for _ in range(20):
            first = self.events()
            if first["status"] == "complete": break
        self.assertEqual(len(first["events"]), 100)
        held = first["events"][0]["calls"][0]
        self.assertEqual(self.reader.snapshot(held["callRef"], first["fileEpoch"])["inputBytes"], held["inputBytes"])
        with self.path.open("a") as stream:
            stream.write("".join(json.dumps(r)+"\n" for r in rows[200:]))
        for _ in range(30):
            current = self.reader.events(sessionRef=first["sessionRef"], scopeRef=first["scopeRef"])
            if current["status"] == "index-limit": break
        self.assertEqual(current["status"], "index-limit")
        self.assertGreater(current["indexLimit"]["indexedRecords"], 200)
        self.assertEqual(current["fileEpoch"], first["fileEpoch"])
        frozen = self.reader.events(sessionRef=first["sessionRef"], scopeRef=first["scopeRef"], cursor=first["nextCursor"])
        self.assertEqual([e["uuid"] for e in frozen["events"]], [uid(n) for n in range(101,201)])
        self.assertFalse(frozen["hasMore"])
        # Selection/full-context refuses incomplete indexes just as before.
        with self.assertRaises(cr.ReaderError): self.reader.snapshot(held["callRef"], first["fileEpoch"])
        with self.assertRaises(cr.ReaderError): self.reader.validate_target(first["targetRef"])
        for shape in ("rewrite", "truncate", "replace", "evict"):
            with self.subTest(shape=shape):
                if shape == "rewrite":
                    raw=self.path.read_bytes(); self.path.write_bytes(raw.replace(b'point.capture', b'point.extract', 1))
                elif shape == "truncate": self.path.write_bytes(self.path.read_bytes()[:100])
                elif shape == "replace":
                    replacement=self.path.with_suffix(".new");replacement.write_bytes(self.path.read_bytes());replacement.replace(self.path)
                else: self.reader.files.clear()
                with self.assertRaises(cr.ReaderError):
                    self.reader.events(sessionRef=first["sessionRef"], scopeRef=first["scopeRef"], fileEpoch=first["fileEpoch"], cursor=first["nextCursor"])

    def test_controller_version_promotion_is_exact_source_epoch_and_preserves_general_bounds(self):
        import claude_reader as cr
        rows=[record(1,content="observed native user",cwd=str(self.root)),
              record(2,1,"assistant",[{"type":"text","text":"observed native answer"}],cwd=str(self.root))]
        for row in rows:row["version"]="2.1.296"
        self.write(rows)
        reader=cr.ClaudeReader([{"id":"native","root":str(self.root),"native":True}],probe_version="2.1.296")
        cp=reader.native_checkpoint(str(self.path),SESSION,None)
        reader.qualify_native_source(cp,"2.1.296")
        session=reader.sessions()["sessions"][0]
        scope=next(s["scopeRef"] for s in session["scopes"] if s["label"]=="main")
        events=reader.events(sessionRef=session["sessionRef"],scopeRef=scope)
        target=events["targetRef"]
        self.assertEqual(reader.operation_checkpoint(target,str(self.path),SESSION)["count"],2)
        # General operation witnesses do not inherit the SMALL smoke's 8KiB prose limit.
        row=record(3,2,content="x"*200000,cwd=str(self.root));row["version"]="2.1.296"
        with self.path.open("a") as stream:stream.write(json.dumps(row)+"\n")
        reader.qualify_native_source(cp,"2.1.296")
        self.assertEqual(len(reader.operation_checkpoint(target,str(self.path),SESSION)["eligible"]),2)
        self.assertNotIn("2.1.296",cr.SUPPORTED_VERSIONS)
        replacement=self.path.with_suffix(".replacement");replacement.write_bytes(self.path.read_bytes());replacement.replace(self.path)
        with self.assertRaises(cr.ReaderError):reader.qualify_native_source(cp,"2.1.296")

    def test_qualified_native_build_cannot_promote_a_different_supported_record_version(self):
        import claude_reader as cr
        rows=[record(1,content="old supported native format",cwd=str(self.root))]
        rows[0]["version"]="2.1.185"
        self.write(rows)
        reader=cr.ClaudeReader([{"id":"native","root":str(self.root),"native":True}],probe_version="2.1.296")
        cp=reader.native_checkpoint(str(self.path),SESSION,None)
        with self.assertRaises(cr.ReaderError):reader.qualify_native_source(cp,"2.1.296")

    def test_operation_checkpoint_last_activity_ignores_trailing_system_records(self):
        """Run 10: Claude Code appends stop_hook_summary and turn_duration after the reply, so the
        browser Send's Stop never matched the chain's last record and the cockpit stayed busy."""
        self.reader=cr.ClaudeReader([{"id":"test","root":str(self.root),"native":True}])
        system=lambda n,p,sub:{"sessionId":SESSION,"uuid":uid(n),"parentUuid":uid(p),"type":"system","subtype":sub,
                               "version":"synthetic-v1","isSidechain":False,"cwd":"/fixture"}
        reply=record(2,1,"assistant",[{"type":"text","text":"answer"}]);reply["message"]["stop_reason"]="end_turn"
        self.write([record(1,content="prompt"),reply,system(3,2,"stop_hook_summary"),system(4,3,"turn_duration")])
        cp=self.reader.operation_checkpoint(self.events()["targetRef"],str(self.path),SESSION)
        self.assertEqual(cp["count"],4)
        self.assertEqual(cp["lastActivityPosition"],1)
        self.assertEqual(cp["assistants"][-1]["position"],1)

    def test_operation_checkpoint_full_new_prose_logical_prefix_and_private_recovery(self):
        self.reader=cr.ClaudeReader([{"id":"test","root":str(self.root),"native":True}])
        rows=[record(1,content="old"),record(2,1,"assistant",[{"type":"text","text":"answer"}])]
        self.write(rows);target=self.events()["targetRef"]
        initial=self.reader.operation_checkpoint(target,str(self.path),SESSION)
        text="🌈\n"*60000+"TAIL"
        rows.extend([record(3,2,content=[{"type":"text","text":text},{"type":"tool_result","tool_use_id":"c","content":"not prose"}]),
                     record(4,3,content=text,promptSource="queued"),record(5,4,content=text)])
        with self.path.open("a") as f:f.write("".join(json.dumps(r,ensure_ascii=False)+"\n" for r in rows[2:]))
        current=self.reader.operation_checkpoint(target,str(self.path),SESSION,initial,text)
        self.assertEqual([r["uuid"] for r in current["eligible"]],[uid(1),uid(5)])
        self.assertTrue(current["eligible"][-1]["exactText"])
        self.assertEqual(current["eligible"][-1]["textHash"],cr.digest(text.encode()))
        self.assertEqual(current["chain"][:2],initial["chain"])
        restarted=cr.ClaudeReader([{"id":"test","root":str(self.root),"native":True}])
        recovered=restarted.operation_checkpoint(target,str(self.path),SESSION,initial,text)
        self.assertEqual(recovered["fileEpoch"],initial["fileEpoch"])
        self.assertTrue(recovered["eligible"][-1]["exactText"])
        wrong={**initial,"sourceWitness":{**initial["sourceWitness"],"prefixHash":"0"*64}}
        with self.assertRaises(cr.ReaderError):
            cr.ClaudeReader([{"id":"test","root":str(self.root),"native":True}]).operation_checkpoint(target,str(self.path),SESSION,wrong,text)

    def test_operation_checkpoint_source_change_inside_projection_never_returns_witness(self):
        self.reader=cr.ClaudeReader([{"id":"test","root":str(self.root),"native":True}])
        self.write([record(1,content="intended")]);target=self.events()["targetRef"]
        original=self.reader._read
        def inside(index,record_ref):
            value=original(index,record_ref)
            replacement=self.path.with_suffix(".replacement");replacement.write_bytes(self.path.read_bytes());os.replace(replacement,self.path)
            return value
        with patch.object(self.reader,"_read",side_effect=inside):
            with self.assertRaises(cr.ReaderError):self.reader.operation_checkpoint(target,str(self.path),SESSION)

    def test_preview_data_preserves_transport_edges_original_lengths_and_raw(self):
        values = []
        for tail in ("TAIL-A😀", "TAIL-B😀"):
            inp = {"params": {"content": "a" * 200000 + tail, "target": "[ap:ABC123]"}, "verb": "point.capture"}
            self.write(self.pair(inp, "PRIVATE-OUTPUT-NOT-IN-ROWS"))
            self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root)}])
            page = self.events()
            call = page["events"][0]["calls"][0]
            data = call["previewData"]
            self.assertEqual(data["status"], "available")
            self.assertNotIn("preview", call)  # no reachable arbitrary first512 fallback
            self.assertNotIn("PRIVATE-OUTPUT-NOT-IN-ROWS", json.dumps(page))
            self.assertLess(len(json.dumps(data).encode()), 4096)
            params = dict(dict(data["value"]["entries"])["params"]["entries"])
            self.assertEqual(params["content"]["head"], "a" * 128)
            self.assertTrue(params["content"]["tail"].endswith(tail))
            self.assertEqual(params["content"]["jsonCharacters"], len(inp["params"]["content"]) + 2)
            snap = self.reader.snapshot(call["callRef"], page["fileEpoch"])
            self.assertEqual(json.loads(snap["input"]), inp)
            self.assertEqual(call["inputBytes"], snap["inputBytes"])
            self.assertEqual(call["outputBytes"], len("PRIVATE-OUTPUT-NOT-IN-ROWS"))
            values.append(data)
        self.assertNotEqual(values[0], values[1])

    def test_preview_data_limits_duplicates_and_opaque_numbers_do_not_change_raw(self):
        for inp, reason in (([None] * (cr.PREVIEW_DATA_NODES + 1), "structure limit"),
                            ({str(i): "😀" * 200 for i in range(500)}, "byte limit"),
                            (2**80, "numeric precision")):
            self.write(self.pair(inp))
            self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root)}])
            page = self.events(); call = page["events"][0]["calls"][0]
            data = call["previewData"]
            self.assertEqual(data["status"], "unavailable")
            self.assertIn(reason, data["reason"])
            self.assertLess(len(json.dumps(data).encode()), cr.PREVIEW_DATA_LIMIT)
            snap = self.reader.snapshot(call["callRef"], page["fileEpoch"])
            self.assertEqual(json.loads(snap["input"]), inp)
        wire = json.dumps(self.pair({"a": 1})[0]).replace('{"a": 1}', '{"a":1,"a":2}')
        self.path.write_text(wire + "\n")
        self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root)}])
        page = self.events(); call = page["events"][0]["calls"][0]
        self.assertEqual(call["previewData"]["status"], "unavailable")
        self.assertEqual(self.reader.snapshot(call["callRef"], page["fileEpoch"])["input"], '{"a":1,"a":2}')

    def setUp(self):
        base = Path.home() / ".local/state/opencode-companion/claude-cockpit-tests"
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.temp = tempfile.TemporaryDirectory(dir=base)
        self.root = Path(self.temp.name)
        self.path = self.root / "project" / (SESSION + ".jsonl")
        self.path.parent.mkdir()
        self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root), "native": False}])

    def tearDown(self):
        self.temp.cleanup()

    def write(self, rows):
        self.path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    def address(self):
        for _ in range(20):
            rows = self.reader.sessions()["sessions"]
            if rows and rows[0]["status"] in ("complete", "incomplete-tail"):
                main = next(s for s in rows[0]["scopes"] if s["label"] == "main")
                return {"sessionRef": rows[0]["sessionRef"], "scopeRef": main["scopeRef"]}
        self.fail("index did not finish")

    def events(self):
        return self.reader.events(**self.address())

    def snapshot(self, rows=None):
        if rows:
            self.write(rows)
        page = self.events()
        calls = [c for row in page["events"] for c in row["calls"]]
        return self.reader.snapshot(calls[0]["callRef"], page["fileEpoch"])

    def pair(self, inp=False, out="", **extra):
        return [record(1, kind="assistant", content=[{"type": "tool_use", "id": "tool", "name": "same", "input": inp}]),
                record(2, 1, content=[{"type": "tool_result", "tool_use_id": "tool", "content": out, **extra}], sourceToolAssistantUUID=uid(1))]

    def native_reader(self, **kwargs):
        return cr.ClaudeReader([{"id": "native-test", "root": str(self.root), "native": True}], **kwargs)

    def test_native_checkpoint_exact_new_ancestry_and_full_prose(self):
        self.write([record(1, content="old"), record(2, 1, kind="assistant", content="old response")])
        reader = self.native_reader()
        cp = reader.native_checkpoint(str(self.path), SESSION)
        boundary = {k: cp[k] for k in ("session", "transcript", "fileEpoch", "count", "chainHash")}
        with self.path.open("a") as f:
            f.write(json.dumps(record(3, 2, content="full 🌈\n\ntail")) + "\n")
        updated = reader.native_checkpoint(str(self.path), SESSION, boundary)
        self.assertEqual(updated["fileEpoch"], cp["fileEpoch"])
        self.assertEqual(updated["prose"][-1]["text"], "full 🌈\n\ntail")
        self.assertGreaterEqual(updated["prose"][-1]["position"], boundary["count"])
        # Distinguish witness rejection from the transient reindexing refusal
        # below; otherwise a omitted-witness mutation can hide behind indexing.
        with self.assertRaises(cr.ReaderError):
            reader.native_checkpoint(str(self.path), SESSION, {**boundary, "fileEpoch": "wrong-epoch"})
        with self.assertRaises(cr.ReaderError):
            reader.native_checkpoint(str(self.path), SESSION, {**boundary, "chainHash": "wrong-prefix"})
        self.path.write_text(self.path.read_text().replace('"old"', '"OLD"'))
        with self.assertRaises(cr.ReaderError):
            reader.native_checkpoint(str(self.path), SESSION, boundary)

    def test_native_checkpoint_filtered_mixed_user_is_not_full_acceptance(self):
        self.write([record(1, content=[{"type": "text", "text": "intended"},
                                      {"type": "text", "text": "<system-reminder>excluded but stored"}])])
        cp = self.native_reader().native_checkpoint(str(self.path), SESSION)
        self.assertEqual(cp["prose"], [])
        self.assertEqual(cp["lastActivityPosition"], 0)

    def test_native_checkpoint_unknown_version_is_candidate_only(self):
        self.write([record(1, version="2.1.296")])
        with self.assertRaises(cr.ReaderError):
            self.native_reader().native_checkpoint(str(self.path), SESSION)
        candidate = self.native_reader(probe_version="2.1.296")
        self.assertEqual(candidate.native_checkpoint(str(self.path), SESSION)["prose"][0]["text"], "hello")
        page = candidate.sessions()["sessions"][0]
        events = candidate.events(sessionRef=page["sessionRef"], scopeRef=page["scopes"][0]["scopeRef"])
        self.assertEqual(candidate.context(events["targetRef"], 0)["text"], "")
        self.assertNotIn("2.1.296", cr.SUPPORTED_VERSIONS)

    def test_native_checkpoint_branch_trace_containment_and_wrong_session_refused(self):
        self.write([record(1), record(2, 1), record(3, 1)])
        with self.assertRaises(cr.ReaderError):
            self.native_reader().native_checkpoint(str(self.path), SESSION)
        with self.assertRaises(cr.ReaderError):
            self.native_reader().native_checkpoint(str(self.path), uid(999))
        outside = self.root.parent / (uid(888) + ".jsonl")
        with self.assertRaises(cr.ReaderError):
            self.native_reader().native_checkpoint(str(outside), uid(888))

    def test_native_checkpoint_tool_pair_and_endturn_keep_real_positions(self):
        rows = [record(1, content="probe"),
                record(2, 1, kind="assistant", content=[{"type": "tool_use", "id": "ping", "name": "mcp__workflowy__system", "input": {"verb": "ping", "params": {}}}]),
                record(3, 2, content=[{"type": "tool_result", "tool_use_id": "ping", "content": "safe health"}], sourceToolAssistantUUID=uid(2)),
                record(4, 3, kind="assistant", content=[{"type": "text", "text": "small reply"}])]
        rows[-1]["message"]["stop_reason"] = "end_turn"
        self.write(rows)
        cp = self.native_reader().native_checkpoint(str(self.path), SESSION)
        self.assertEqual(cp["lastActivityPosition"], 3)
        self.assertTrue(cp["prose"][-1]["endTurn"])
        self.assertEqual(cp["calls"][0]["resultUuid"], uid(3))
        self.assertEqual(cp["calls"][0]["status"], "stored")
        self.assertEqual(cp["calls"][0]["verb"], "ping")
        self.assertTrue(cp["calls"][0]["emptyParams"])
        self.assertEqual(cp["calls"][0]["inputBytes"], len('{"verb": "ping", "params": {}}'.encode()))
        self.assertEqual(cp["calls"][0]["outputHash"], cr.digest(b"safe health"))

    def rejected_turn(self):
        """Claude Code 2.1.296's shape when the human answers No to a permission dialog."""
        call = record(2, 1, kind="assistant", content=[{"type": "tool_use", "id": "write", "name": "Write", "input": {"file_path": "x"}}])
        call["message"]["stop_reason"] = "tool_use"
        result = record(3, 2, content=[{"type": "tool_result", "tool_use_id": "write", "content": "rejected", "is_error": True}],
                        sourceToolAssistantUUID=uid(2), toolUseResult="User rejected tool use", toolDenialKind="user-rejected")
        marker = record(4, 3, content=[{"type": "text", "text": "[Request interrupted by user for tool use]"}])
        end = {"sessionId": SESSION, "uuid": uid(5), "parentUuid": uid(4), "type": "system", "subtype": "turn_duration",
               "isMeta": False, "version": "synthetic-v1", "isSidechain": False, "cwd": "/fixture"}
        del result["origin"], marker["origin"]
        return [record(1, content="write it"), call, result, marker, end]

    def test_native_checkpoint_rejected_tool_turn_end(self):
        rows = self.rejected_turn()
        self.write(rows)
        cp = self.native_reader().native_checkpoint(str(self.path), SESSION)
        self.assertEqual(cp["interrupt"], {"callPosition": 1, "resultPosition": 2, "markerPosition": 3, "endPosition": 4,
                                           "callId": "write", "callUuid": uid(2), "endUuid": uid(5)})
        self.assertEqual([r["kind"] for r in cp["prose"]], ["user"])  # the marker is never human prose
        # Live 2.1.296 chains an attachment between the tool_result and the marker.
        rows = self.rejected_turn()
        rows[3]["parentUuid"] = uid(7)
        rows.insert(3, {"sessionId": SESSION, "uuid": uid(7), "parentUuid": uid(3), "type": "attachment",
                        "attachment": {"type": "reminder"}, "version": "synthetic-v1", "isSidechain": False, "cwd": "/fixture"})
        self.write(rows)
        self.assertEqual(self.native_reader().native_checkpoint(str(self.path), SESSION)["interrupt"]["markerPosition"], 4)
        # Every piece is required: no turn_duration yet, an approval, a human-typed lookalike, a later record.
        for mutate in (lambda r: r.pop(),
                       lambda r: r[2].update(toolDenialKind="user-approved"),
                       lambda r: r[3].update(origin={"kind": "human"}),
                       lambda r: r[3]["message"].update(content="[Request interrupted by user]"),
                       lambda r: r[1]["message"].update(stop_reason="end_turn"),
                       lambda r: r.append(record(6, 5, content="next"))):
            with self.subTest(mutate=mutate):
                rows = self.rejected_turn()
                mutate(rows)
                self.write(rows)
                self.assertIsNone(self.native_reader().native_checkpoint(str(self.path), SESSION)["interrupt"])

    def test_native_fresh_missing_file_boundary_survives_first_creation(self):
        reader = self.native_reader()
        cp = reader.native_checkpoint(str(self.path), SESSION)
        self.assertEqual(cp["count"], 0)
        boundary = {k: cp[k] for k in ("session", "transcript", "fileEpoch", "count", "chainHash")}
        self.write([record(1, content="first")])
        created = reader.native_checkpoint(str(self.path), SESSION, boundary)
        self.assertEqual(created["fileEpoch"], cp["fileEpoch"])
        self.assertEqual(created["prose"][0]["text"], "first")
        self.path.unlink()
        with self.assertRaises(cr.ReaderError):
            reader.native_checkpoint(str(self.path), SESSION, boundary)

    def test_checkpoint_probe_metadata_never_reinterprets_opaque_duplicates(self):
        rows = self.pair(inp={"verb": "ping", "params": {}}, out="stored result")
        wire = json.dumps(rows[0]).replace('"verb": "ping"', '"verb": "ping", "verb": "edit"')
        self.path.write_text(wire + "\n" + json.dumps(rows[1]) + "\n")
        cp = self.native_reader().native_checkpoint(str(self.path), SESSION)
        self.assertIsNone(cp["calls"][0]["verb"])
        self.assertFalse(cp["calls"][0]["emptyParams"])
        self.assertIn('"verb": "ping", "verb": "edit"', self.snapshot()["input"])

    def test_native_acquired_fixture_is_sanitized_layout_not_original_body(self):
        rows = [record(1, content="PRIVATE HUMAN CONTENT"), *self.pair(inp={"private": "PRIVATE INPUT"}, out="PRIVATE OUTPUT")]
        rows[1]["parentUuid"] = uid(1)
        rows[1]["uuid"] = uid(2)
        rows[2]["uuid"] = uid(3)
        rows[2]["parentUuid"] = rows[2]["sourceToolAssistantUUID"] = uid(2)
        self.write(rows)
        reader = self.native_reader()
        fixture = reader.native_fixture(str(self.path), SESSION)
        raw = json.dumps(fixture)
        for private in ("PRIVATE HUMAN CONTENT", "PRIVATE INPUT", "PRIVATE OUTPUT", str(self.path)):
            self.assertNotIn(private, raw)
        self.assertEqual(fixture["sourceHash"], cr.digest(self.path.read_bytes()))
        self.assertIn("NOT original bytes", fixture["origin"])
        self.assertEqual(len(fixture["rawSnapshotEvidence"]), 2)
        self.assertEqual(fixture["records"][2]["sourceToolAssistantUUID"], fixture["records"][1]["uuid"])

    def test_lexical_payload_duplicates_and_numbers(self):
        wire = json.dumps(self.pair()[0])
        wire = wire.replace('"input": false', '"input": { "x":90071992547409931234567890,"x":-0,"e":1.230e+500,"s":"\\u0041" }')
        self.path.write_text(wire + "\n" + json.dumps(self.pair()[1]) + "\n")
        snap = self.snapshot()
        expected = '{ "x":90071992547409931234567890,"x":-0,"e":1.230e+500,"s":"\\u0041" }'
        self.assertEqual(snap["input"], expected)
        self.assertEqual(snap["inputBytes"], len(expected.encode()))

    def test_structural_duplicates_and_malformed_visible(self):
        self.path.write_text('{"type":"user","type":"assistant"}\nnot-json\n' + json.dumps(record(1)) + "\n")
        page = self.events()
        self.assertEqual(len(page["events"]), 1)
        self.assertEqual(len(page["diagnostics"]), 2)
        self.assertIn("duplicate structural", page["diagnostics"][0]["status"])

    def test_claude_code_paste_wrapper_and_new_bookkeeping_records(self):
        self.assertEqual(cr.unwrap_paste('\n\n<pasted_content id="f0ea">\nline one\n\nTail\n</pasted_content id="f0ea">\n'),
                         "line one\n\nTail")
        for unchanged in ("plain prompt", 'see <pasted_content id="a">\nx\n</pasted_content id="a">',
                          '<pasted_content id="a">\nx\n</pasted_content id="b">'):
            self.assertEqual(cr.unwrap_paste(unchanged), unchanged)
        row = record(1, content='\n\n<pasted_content id="f0ea">\nhello\nworld\n</pasted_content id="f0ea">\n')
        bookkeeping = [{"type": kind, "sessionId": SESSION} for kind in ("agent-name", "atis-latch", "cost-state")]
        self.path.write_text("".join(json.dumps(r) + "\n" for r in bookkeeping + [row]))
        page = self.reader.events(**self.address())
        self.assertEqual(page["diagnostics"], [])
        self.assertEqual([e.get("text") for e in page["events"] if e.get("kind") == "user"], ["hello\nworld"])

    def test_bookkeeping_only_file_is_an_empty_conversation_then_the_prompt_confirms(self):
        path = self.path
        bookkeeping = "".join(json.dumps({"type": k, "sessionId": SESSION}) + "\n"
                              for k in ("custom-title", "agent-name", "mode", "permission-mode", "atis-latch"))
        path.unlink(missing_ok=True)
        reader = self.native_reader()
        before = reader.native_checkpoint(str(path), SESSION)
        boundary = {k: before[k] for k in ("session", "transcript", "fileEpoch", "count", "chainHash")}
        path.write_text(bookkeeping)
        during = reader.native_checkpoint(str(path), SESSION, boundary)
        self.assertEqual((during["count"], during["prose"]), (0, []))
        with path.open("a") as stream:
            stream.write(json.dumps(record(1, content="hello")) + "\n")
        after = reader.native_checkpoint(str(path), SESSION, boundary)
        self.assertEqual([p["text"] for p in after["prose"] if p["kind"] == "user"], ["hello"])

    def test_all_diagnostic_boundaries_page_even_without_main_leaf(self):
        # Unknown kinds that carry conversation identity stay diagnostics (bookkeeping is ignored).
        self.path.write_text("not-json\n" * 205 + '{"type":"future-metadata","message":{}}\n' * 5)
        address = self.address()
        cursor, seen, pages = None, [], 0
        while True:
            page = self.reader.events(**address, cursor=cursor)
            seen.extend(d["offset"] for d in page["diagnostics"])
            self.assertIsNone(page["targetRef"])
            self.assertEqual(page["events"], [])
            pages += 1
            self.assertLessEqual(pages, 3)
            if not page["hasMore"]:
                break
            cursor = page["nextCursor"]
        self.assertEqual(pages, 3)
        self.assertEqual(len(seen), 210)
        self.assertEqual(len(set(seen)), 210)

    def test_diagnostic_snapshot_freezes_append_and_delta_includes_new_boundary(self):
        self.path.write_text("not-json\n" * 205 + json.dumps(record(1)) + "\n")
        page = self.events()
        revision = page["snapshotRevision"]
        target = page["targetRef"]
        with self.path.open("a") as f:
            f.write("new-corrupt-boundary\n" + json.dumps(record(2, 1, content="appended")) + "\n")
        found = list(page["diagnostics"])
        while page["hasMore"]:
            page = self.reader.events(targetRef=target, cursor=page["nextCursor"])
            self.assertEqual(page["snapshotRevision"], revision)
            found.extend(page["diagnostics"])
        self.assertEqual(len(found), 205)
        delta = self.reader.events(targetRef=target, cursor=page["deltaCursor"])
        self.assertEqual(delta["change"], "append")
        self.assertEqual([r["text"] for r in delta["events"]], ["appended"])
        self.assertEqual(len(delta["diagnostics"]), 1)

    def test_unknown_version_excluded_context(self):
        self.write([record(1, version="future")])
        page = self.events()
        context = self.reader.context(page["targetRef"], 0)
        self.assertEqual(context["text"], "")
        self.assertIn("unsupported-version", str(context["exclusions"]))

    def test_provider_id_not_dedupe_replay_is(self):
        a = record(1, kind="assistant", content=[{"type": "text", "text": "A"}])
        b = record(2, 1, kind="assistant", content=[{"type": "text", "text": "B"}])
        a["message"]["id"] = b["message"]["id"] = "same-provider"
        self.write([a, a, b])
        page = self.events()
        self.assertEqual([r["text"] for r in page["events"]], ["A", "B"])
        self.assertEqual(page["events"][0]["replays"], 1)

    def test_conflicting_uuid_ambiguous(self):
        self.write([record(1), record(1, content="changed")])
        with self.assertRaises(cr.ReaderError) as error:
            self.events()
        self.assertEqual(error.exception.status, "ambiguous")

    def test_parallel_out_of_order_unique_id_join(self):
        self.write([record(1, kind="assistant", content=[{"type": "tool_use", "id": x, "name": "same", "input": x} for x in ("a", "b")]),
                    record(2, 1, content=[{"type": "tool_result", "tool_use_id": "b", "content": "B"}]),
                    record(3, 2, content=[{"type": "tool_result", "tool_use_id": "a", "content": "A"}])])
        page = self.events()
        calls = page["events"][0]["calls"]
        self.assertEqual([self.reader.snapshot(c["callRef"], page["fileEpoch"])["output"] for c in calls], ["A", "B"])

    def test_reused_tool_id_across_branches_not_global_join(self):
        rows = [record(1), record(2, 1, "assistant", [{"type": "tool_use", "id": "same", "name": "tool", "input": "A"}]),
                record(3, 2, content=[{"type": "tool_result", "tool_use_id": "same", "content": "A result"}]),
                record(4, 1, "assistant", [{"type": "tool_use", "id": "same", "name": "tool", "input": "B"}]),
                record(5, 4, content=[{"type": "tool_result", "tool_use_id": "same", "content": "B result"}])]
        self.write(rows)
        address = self.address()
        branches = self.reader.events(**address)["branches"]
        for branch, expected in zip(branches, ("A result", "B result")):
            page = self.reader.events(**address, leafRef=branch["leafRef"])
            call = next(c for row in page["events"] for c in row["calls"])
            self.assertEqual(self.reader.snapshot(call["callRef"], page["fileEpoch"])["output"], expected)

    def test_mismatched_source_and_duplicate_result(self):
        rows = self.pair()
        rows[1]["sourceToolAssistantUUID"] = uid(99)
        self.assertEqual(self.snapshot(rows)["status"], "ambiguous")
        rows = self.pair()
        rows.append(record(3, 2, content=rows[1]["message"]["content"]))
        self.assertEqual(self.snapshot(rows)["status"], "ambiguous")

    def test_empty_falsy_null_missing_and_error(self):
        for inp, expected in ((False, "false"), (None, "null"), (0, "0"), ("", "")):
            with self.subTest(inp=inp):
                snap = self.snapshot(self.pair(inp, [], is_error=True))
                self.assertEqual(snap["input"], expected)
                self.assertEqual(snap["outputBytes"], 0)
                self.assertEqual(snap["status"], "error")
        rows = self.pair()
        del rows[0]["message"]["content"][0]["input"]
        del rows[1]["message"]["content"][0]["content"]
        snap = self.snapshot(rows)
        self.assertIsNone(snap["inputBytes"])
        self.assertIsNone(snap["outputBytes"])

    def test_result_blocks_order_raw_nontext(self):
        snap = self.snapshot(self.pair("x", [{"type": "text", "text": "one\n"}, {"type": "image", "data": "AA"}, {"type": "text", "text": "🌈"}]))
        expected = 'one\n\n\n{"type": "image", "data": "AA"}\n\n🌈'
        self.assertEqual(snap["output"], expected)
        self.assertEqual(snap["outputBytes"], len(expected.encode()))

    def test_large_prose_and_bodies_complete(self):
        for size in (25_000, 200_000):
            text = "🌈" * size
            snap = self.snapshot(self.pair(text, text))
            self.assertEqual(snap["input"], text)
            self.assertEqual(snap["output"], text)
            self.write([record(1, content=text)])
            self.assertEqual(self.events()["events"][0]["text"], text)

    def test_utf8_crlf_incomplete_tail_append(self):
        line = (json.dumps(record(1, content="é🌈"), ensure_ascii=False) + "\r\n").encode()
        self.path.write_bytes(line[:-3])
        rows = self.reader.sessions()["sessions"]
        self.assertEqual(rows[0]["status"], "incomplete-tail")
        with self.path.open("ab") as f:
            f.write(line[-3:])
        page = self.events()
        self.assertEqual(page["events"][0]["text"], "é🌈")

    def test_same_length_rewrite_replace_truncate_stale(self):
        for change in ("rewrite", "replace", "truncate"):
            with self.subTest(change=change):
                self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root), "native": False}])
                self.write(self.pair())
                page = self.events()
                cref = page["events"][0]["calls"][0]["callRef"]
                if change == "rewrite":
                    self.path.write_bytes(self.path.read_bytes().replace(b'same', b'evil'))
                elif change == "replace":
                    other = self.path.with_suffix(".new")
                    other.write_bytes(self.path.read_bytes())
                    other.replace(self.path)
                else:
                    self.path.write_bytes(b"")
                with self.assertRaises(cr.ReaderError) as error:
                    self.reader.snapshot(cref, page["fileEpoch"])
                self.assertEqual(error.exception.code, 409)

    def test_after_refresh_rewrite_before_record_open(self):
        self.write(self.pair())
        page = self.events()
        original = self.reader._read
        mutated = False

        def read(index, row):
            nonlocal mutated
            if not mutated:
                mutated = True
                self.path.write_bytes(self.path.read_bytes().replace(b'same', b'evil'))
            return original(index, row)
        with patch.object(self.reader, "_read", read), self.assertRaises(cr.ReaderError):
            self.reader.snapshot(page["events"][0]["calls"][0]["callRef"], page["fileEpoch"])

    def test_eviction_invalidates_epoch(self):
        self.write(self.pair())
        page = self.events()
        self.reader.files.clear()
        with self.assertRaises(cr.ReaderError):
            self.reader.snapshot(page["events"][0]["calls"][0]["callRef"], page["fileEpoch"])

    def test_multiple_leaves_explicit_selection_hidden_parent(self):
        control = {k: v for k, v in record(2, 1, "system").items() if k != "message"}
        self.write([record(1), control, record(3, 2, content="branch A"), record(4, 2, content="branch B")])
        address = self.address()
        page = self.reader.events(**address)
        self.assertEqual(page["status"], "ambiguous")
        self.assertEqual(len(page["branches"]), 2)
        chosen = self.reader.events(**address, leafRef=page["branches"][0]["leafRef"])
        self.assertEqual([row["uuid"] for row in chosen["events"]], [uid(1), uid(2), uid(3)])

    def test_context_excludes_tools_sidechain_unknown_origin(self):
        rows = [record(1, content="main"), record(2, 1, content="unknown", origin={"kind": "unknown"}),
                record(3, 2, kind="assistant", content=[{"type": "thinking", "thinking": "SECRET"}, {"type": "text", "text": "answer"}]),
                record(4, 3, content=[{"type": "tool_result", "tool_use_id": "x", "content": "TOOL"}]),
                record(5, content="AGENT", agentId="other", isSidechain=True)]
        self.write(rows)
        page = self.events()
        context = self.reader.context(page["targetRef"], 2)
        self.assertEqual(context["text"], "[USER]\nmain\n\n---\n\n[ASSISTANT]\nanswer")
        self.assertEqual(context["bytes"], len(context["text"].encode()))
        self.assertEqual(page["traces"], ["agent:other"])

    def test_budget_tail_utf8_and_invalid_budget(self):
        self.write([record(1, content="🌈" * 3000)])
        page = self.events()
        context = self.reader.context(page["targetRef"], 1, 5120)
        self.assertTrue(context["text"].startswith("[USER]\n…"))
        self.assertLessEqual(context["bytes"], 5120)
        for budget in (0, 5119, 409601, True):
            with self.assertRaises(cr.ReaderError):
                self.reader.context(page["targetRef"], 1, budget)

    def test_exhaustive_event_paging(self):
        self.write([record(i, i - 1 if i > 1 else None, content=str(i)) for i in range(1, 206)])
        address, all_rows, cursor = self.address(), [], None
        while True:
            page = self.reader.events(**address, cursor=cursor)
            all_rows.extend(page["events"])
            if not page["hasMore"]:
                break
            cursor = page["nextCursor"]
        self.assertEqual(len(all_rows), 205)
        self.assertEqual(len({r["recordRef"] for r in all_rows}), 205)

    def test_exhaustive_session_paging(self):
        for n in range(1, 122):
            session = uid(1000 + n)
            row = record(1, sessionId=session)
            (self.path.parent / (session + ".jsonl")).write_text(json.dumps(row) + "\n")
        all_rows, cursor = [], None
        while True:
            page = self.reader.sessions(cursor=cursor)
            all_rows.extend(page["sessions"])
            if not page["hasMore"]:
                break
            cursor = page["nextCursor"]
        self.assertEqual(len(all_rows), 121)

    def test_containment_symlink_special_and_browser_handle(self):
        self.write([record(1)])
        outside = self.root.parent / ("claude-outside-" + str(uuid.uuid4()))
        outside.write_text("secret")
        try:
            link = self.root / "link"
            link.symlink_to(outside)
            for path in (link, self.root / "../" / outside.name, self.root / "%2e%2e" / "x"):
                with self.assertRaises(cr.ReaderError):
                    cr.open_contained(self.root, path)
            fifo = self.root / "fifo"
            os.mkfifo(fifo)
            with self.assertRaises(cr.ReaderError):
                cr.open_contained(self.root, fifo)
            with self.assertRaises(cr.ReaderError):
                self.reader.events(sessionRef=str(self.path), scopeRef="no")
        finally:
            outside.unlink()

    def test_artifact_separate_stub_and_limited(self):
        rows = self.pair("x", "recorded stub", savedArtifact={"relativePath": "out.txt", "completeness": "limited"})
        self.write(rows)
        saved = self.path.parent / "tool-results"
        saved.mkdir()
        (saved / "out.txt").write_text("saved text")
        snap = self.snapshot()
        artifact = self.reader.artifact(snap["artifactRef"], snap["callRef"], snap["fileEpoch"])
        self.assertEqual(artifact["text"], "saved text")
        self.assertEqual(artifact["completeness"], "limited")
        self.assertEqual(self.reader.snapshot(snap["callRef"], snap["fileEpoch"])["output"], "recorded stub")
        (saved / "out.txt").unlink()
        with self.assertRaises(cr.ReaderError) as error:
            self.reader.artifact(snap["artifactRef"], snap["callRef"], snap["fileEpoch"])
        self.assertEqual(error.exception.code, 404)

    def test_body_limits_no_prefix(self):
        with patch.object(cr, "BODY_LIMIT", 32):
            with self.assertRaises(cr.ReaderError) as error:
                self.snapshot(self.pair("x" * 20, "y" * 20))
            self.assertEqual(error.exception.code, 413)
            self.write([record(1, content="z" * 33)])
            self.assertIsNone(self.events()["events"][0]["text"])

    def test_committed_golden_fixtures(self):
        fixtures = Path(__file__).parent / "fixtures/claude"
        for name in ("windows-2.1.185.jsonl", "synthetic-v1.jsonl"):
            with self.subTest(fixture=name):
                self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root), "native": False}])
                self.path.write_bytes((fixtures / name).read_bytes())
                page = self.events()
                calls = [c for row in page["events"] for c in row["calls"]]
                self.assertEqual(len(calls), 1)
                snap = self.reader.snapshot(calls[0]["callRef"], page["fileEpoch"])
                self.assertEqual(snap["status"], "stored")
                context = self.reader.context(page["targetRef"], 1)
                self.assertNotIn("Sanitized stored result", context["text"])
                self.assertNotIn("recorded stub", context["text"])

    def test_bounded_inventory_exhaustive_beyond_eviction_limit(self):
        for n in range(1, 30):
            session = uid(4000 + n)
            (self.path.parent / (session + ".jsonl")).write_text(json.dumps(record(1, sessionId=session)) + "\n")
        cursor, seen = None, []
        with patch.object(cr, "INVENTORY_FILES", 4), patch.object(cr, "SUMMARY_FILES_PER_PAGE", 3):
            for _ in range(40):
                page = self.reader.sessions(cursor=cursor)
                seen.extend(r["uuid"] for r in page["sessions"])
                self.assertLessEqual(len(self.reader.inventory), 4)
                if not page["hasMore"]:
                    break
                cursor = page["nextCursor"]
            else:
                self.fail("inventory continuation did not exhaust")
        self.assertEqual(len(seen), 29)
        self.assertEqual(len(set(seen)), 29)

    def test_inventory_cursor_restarted_scan_is_stale(self):
        for n in range(12):
            session = uid(5000 + n)
            (self.path.parent / (session + ".jsonl")).write_text(json.dumps(record(1, sessionId=session)) + "\n")
        cursor = self.reader.sessions()["nextCursor"]
        self.reader.sessions()
        with self.assertRaises(cr.ReaderError) as error:
            self.reader.sessions(cursor=cursor)
        self.assertEqual(error.exception.status, "stale")

    def test_discovery_suspends_before_unreturned_summary_cap(self):
        for n in range(20):
            session = uid(9000 + n)
            (self.path.parent / (session + ".jsonl")).write_text(json.dumps(record(1, sessionId=session)) + "\n")
        with patch.object(cr, "SUMMARY_FILES_PER_PAGE", 3):
            _, complete = self.reader._discover()
        self.assertFalse(complete)
        self.assertLessEqual(len(self.reader.inventory), 3)

    def test_aggregate_summary_memory_and_cwd_bounded(self):
        self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root)}], summary_limit=8000)
        for n in range(12):
            session = uid(6000 + n)
            (self.path.parent / (session + ".jsonl")).write_text(json.dumps(record(1, sessionId=session)) + "\n")
        cursor = None
        while True:
            page = self.reader.sessions(cursor=cursor)
            self.assertLessEqual(sum(i.summary_bytes for i in self.reader.files.values()), 8000)
            if not page["hasMore"]:
                break
            cursor = page["nextCursor"]
        self.write([record(n, n - 1 if n > 1 else None, cwd="/cwd/" + str(n)) for n in range(1, 6)])
        self.reader.summary_limit = cr.INDEX_SUMMARY_BYTES
        reference = self.reader._ref("session", ("test", self.path))
        selected = self.reader._session(reference)
        self.assertEqual(len(selected.cwds), 2)
        for index in self.reader.files.values():
            self.assertLessEqual(len(index.cwds), 2)

    def test_unchanged_target_validation_does_not_reread_all_bodies(self):
        self.write([record(n, n - 1 if n > 1 else None) for n in range(1, 205)])
        page = self.events()
        with patch.object(self.reader, "_read", wraps=self.reader._read) as body:
            self.reader.validate_target(page["targetRef"])
            self.assertEqual(body.call_count, 0)

    def test_append_delta_snapshot_boundary_and_key_stability(self):
        self.write([record(1), record(2, 1)])
        page = self.events()
        old_epoch = page["fileEpoch"]
        with self.path.open("a") as f:
            f.write(json.dumps(record(3, 2, content="new")) + "\n")
        delta = self.reader.events(targetRef=page["targetRef"], cursor=page["deltaCursor"])
        self.assertEqual(delta["change"], "append")
        self.assertEqual([r["text"] for r in delta["events"]], ["new"])
        self.assertEqual(delta["fileEpoch"], old_epoch)
        self.assertNotEqual(delta["targetRef"], page["targetRef"])
        old = self.reader.events(targetRef=page["targetRef"])
        self.assertEqual(len(old["events"]), 2)  # old target never silently retargeted
        self.assertEqual(old["events"][0]["recordRef"], page["events"][0]["recordRef"])
        empty = self.reader.events(targetRef=delta["targetRef"], cursor=delta["deltaCursor"])
        self.assertEqual(empty["events"], [])

    def test_delta_new_branch_never_guesses_leaf(self):
        self.write([record(1)])
        page = self.events()
        with self.path.open("a") as f:
            f.write(json.dumps(record(2, 1)) + "\n" + json.dumps(record(3, 1)) + "\n")
        with self.assertRaises(cr.ReaderError) as error:
            self.reader.events(targetRef=page["targetRef"], cursor=page["deltaCursor"])
        self.assertEqual(error.exception.status, "ambiguous")

    def test_paged_snapshot_append_does_not_splice_new_leaf(self):
        self.write([record(n, n - 1 if n > 1 else None) for n in range(1, 103)])
        address = self.address()
        first = self.reader.events(**address)
        with self.path.open("a") as f:
            f.write(json.dumps(record(103, 102)) + "\n")
        second = self.reader.events(**address, cursor=first["nextCursor"])
        self.assertEqual([r["uuid"] for r in second["events"]], [uid(101), uid(102)])
        self.assertEqual(first["leafRef"], second["leafRef"])

    def test_held_call_refresh_follows_only_unique_descendants(self):
        self.write(self.pair()[:1])
        page = self.events()
        call = page["events"][0]["calls"][0]["callRef"]
        self.assertEqual(self.reader.snapshot(call, page["fileEpoch"])["status"], "pending-or-missing")
        with self.path.open("a") as f:
            f.write(json.dumps(self.pair(out="completed")[1]) + "\n")
        self.assertEqual(self.reader.snapshot(call, page["fileEpoch"])["output"], "completed")

    def test_real_layout_subagent_is_separate_scope(self):
        self.write([record(1, content="main")])
        sub = self.path.parent / SESSION / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-other.jsonl").write_text(json.dumps(record(1, content="AGENT", agentId="other", isSidechain=True)) + "\n")
        page = self.reader.sessions()
        rows = page["sessions"]
        self.assertEqual(len(rows), 2)
        agent = next(r for r in rows if r["scopes"][0]["label"] != "main")
        events = self.reader.events(sessionRef=agent["sessionRef"], scopeRef=agent["scopes"][0]["scopeRef"])
        self.assertIsNone(events["targetRef"])
        self.assertEqual(events["events"][0]["text"], "AGENT")
        main = next(r for r in rows if r is not agent)
        events = self.reader.events(sessionRef=main["sessionRef"], scopeRef=main["scopes"][0]["scopeRef"])
        self.assertEqual(self.reader.context(events["targetRef"], 0)["text"], "[USER]\nmain")

    def test_oversize_line_continuation_preserves_next_framed_record(self):
        self.reader.scan_bytes = 64
        self.path.write_bytes(b'"' + b'x' * 900 + b'"\n' + (json.dumps(record(1)) + '\n').encode())
        with patch.object(cr, "SOURCE_LIMIT", 512):
            for _ in range(20):
                rows = self.reader.sessions()["sessions"]
                if rows[0]["status"] == "complete":
                    break
            else:
                self.fail("oversize framing did not continue")
            page = self.reader.events(sessionRef=rows[0]["sessionRef"], scopeRef=rows[0]["scopes"][0]["scopeRef"])
            self.assertEqual(page["events"][0]["text"], "hello")
            self.assertIn("source-limit", str(page["diagnostics"]))

    def test_internal_text_blocks_filtered_independently(self):
        self.write([record(1, content=[{"type": "text", "text": "genuine"},
                                     {"type": "text", "text": "<local-command-stdout>internal"},
                                     {"type": "tool_result", "tool_use_id": "orphan", "content": "TOOL"}])])
        page = self.events()
        context = self.reader.context(page["targetRef"], 0)
        self.assertEqual(context["text"], "[USER]\ngenuine")

    def test_uncommitted_large_summary_not_retained_past_limit(self):
        self.write(self.pair("large", "result"))
        self.reader.summary_limit = 64
        rows = self.reader.sessions()["sessions"]
        self.assertEqual(rows[0]["status"], "index-limit")
        index = next(iter(self.reader.files.values()))
        self.assertEqual(index.by_uuid, {})
        self.assertEqual(index.records, [])

    def test_actual_source_record_exact_16mib_and_over_framed_continuation(self):
        row = record(1, padding="")
        base = json.dumps(row) + "\n"
        wire = base.replace('"padding": ""', '"padding": "' + "x" * (cr.SOURCE_LIMIT - len(base.encode())) + '"')
        self.assertEqual(len(wire.encode()), 16 * 1024 * 1024)
        self.path.write_text(wire)
        self.assertEqual(self.events()["events"][0]["text"], "hello")
        self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root)}])
        self.path.write_text(wire[:-1] + " \n" + json.dumps(record(2, content="after oversized line")) + "\n")
        page = self.events()
        self.assertEqual([e["text"] for e in page["events"]], ["after oversized line"])
        self.assertIn("source-limit", str(page["diagnostics"]))

    def test_actual_combined_snapshot_exact_8mib_and_one_byte_over(self):
        size = cr.BODY_LIMIT // 2
        snap = self.snapshot(self.pair("x" * size, "y" * size))
        self.assertEqual(snap["inputBytes"] + snap["outputBytes"], 8 * 1024 * 1024)
        self.assertEqual(snap["input"], "x" * size)
        self.assertEqual(snap["output"], "y" * size)
        self.write(self.pair("x" * size, "y" * (size + 1)))
        # Refresh/rebuild the rewritten index, then select its new explicit epoch.
        self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root)}])
        with self.assertRaises(cr.ReaderError) as error:
            self.snapshot()
        self.assertEqual((error.exception.code, error.exception.status), (413, "body-limit"))

    def test_actual_prose_body_and_whole_page_limits_are_not_prefixes(self):
        for size in (cr.BODY_LIMIT, cr.BODY_LIMIT + 1):
            with self.subTest(size=size):
                self.write([record(1, content="z" * size)])
                self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root)}])
                page = self.events()
                row = page["events"][0]
                self.assertIsNone(row["text"])
                self.assertEqual(row["status"], "response-limit" if size == cr.BODY_LIMIT else "body-limit")
                self.assertLessEqual(len(json.dumps(page).encode()), cr.PAGE_LIMIT)
        self.write([record(n, n - 1 if n > 1 else None, content="x" * 100_000) for n in range(1, 102)])
        self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root)}], scan_bytes=32 * 1024 * 1024)
        address, cursor, seen = self.address(), None, []
        while True:
            page = self.reader.events(**address, cursor=cursor)
            self.assertLessEqual(len(page["events"]), 100)
            self.assertLessEqual(len(json.dumps(page).encode()), 8 * 1024 * 1024)
            self.assertTrue(all(e["text"] == "x" * 100_000 for e in page["events"]))
            seen.extend(e["uuid"] for e in page["events"])
            if not page["hasMore"]:
                break
            cursor = page["nextCursor"]
        self.assertEqual(len(set(seen)), 101)

    def test_actual_artifact_body_source_bounds_and_stub_independence(self):
        self.write(self.pair("in", "stub", savedArtifact={"relativePath": "out.txt", "completeness": "full"}))
        saved = self.path.parent / "tool-results"
        saved.mkdir()
        path = saved / "out.txt"
        snap = self.snapshot()
        path.write_bytes(b"x" * cr.BODY_LIMIT)
        art = self.reader.artifact(snap["artifactRef"], snap["callRef"], snap["fileEpoch"])
        self.assertEqual(art["bytes"], 8 * 1024 * 1024)
        self.assertEqual(art["text"], "x" * cr.BODY_LIMIT)
        for size, status in ((cr.BODY_LIMIT + 1, "body-limit"), (cr.SOURCE_LIMIT, "body-limit"),
                             (cr.SOURCE_LIMIT + 1, "source-limit")):
            with self.subTest(size=size):
                with path.open("wb") as f:
                    f.truncate(size)
                with self.assertRaises(cr.ReaderError) as error:
                    self.reader.artifact(snap["artifactRef"], snap["callRef"], snap["fileEpoch"])
                self.assertEqual((error.exception.code, error.exception.status), (413, status))
                self.assertEqual(self.reader.snapshot(snap["callRef"], snap["fileEpoch"])["output"], "stub")

    def test_artifact_replaced_with_symlink_at_actual_open_is_refused(self):
        self.write(self.pair("in", "stub", savedArtifact={"relativePath": "out.txt", "completeness": "full"}))
        saved = self.path.parent / "tool-results"
        saved.mkdir()
        path = saved / "out.txt"
        path.write_text("approved")
        outside = self.root / "unapproved.txt"
        outside.write_text("not an approved tool artifact")
        snap = self.snapshot()
        original = cr.os.open
        def replace_at_open(name, flags, *args, **kwargs):
            if name == "out.txt":
                path.unlink()
                path.symlink_to(outside)
            return original(name, flags, *args, **kwargs)
        with patch.object(cr.os, "open", replace_at_open), self.assertRaises(cr.ReaderError) as error:
            self.reader.artifact(snap["artifactRef"], snap["callRef"], snap["fileEpoch"])
        self.assertEqual(error.exception.code, 403)

    def test_fork_sessions_and_agents_reused_record_tool_ids_stay_separate(self):
        self.write(self.pair("main", "main result"))
        other = uid(8000)
        copy = [{**r, "sessionId": other} for r in self.pair("fork", "fork result")]
        (self.path.parent / (other + ".jsonl")).write_text("".join(json.dumps(r) + "\n" for r in copy))
        agent = [{**r, "agentId": "separate", "isSidechain": True} for r in self.pair("agent", "agent result")]
        with self.path.open("a") as f:
            f.write("".join(json.dumps(r) + "\n" for r in agent))
        sessions = self.reader.sessions()["sessions"]
        found = []
        for session in sessions:
            for scope in session["scopes"]:
                page = self.reader.events(sessionRef=session["sessionRef"], scopeRef=scope["scopeRef"])
                call = page["events"][0]["calls"][0]
                snap = self.reader.snapshot(call["callRef"], page["fileEpoch"])
                found.append((snap["input"], snap["output"]))
                if scope["label"] != "main":
                    self.assertIsNone(page["targetRef"])
        self.assertCountEqual(found, [("main", "main result"), ("fork", "fork result"), ("agent", "agent result")])

    def test_all_supported_provenance_exclusions_and_absent_origin(self):
        excluded = [" /effort max", " !echo hidden", "<command-name>/help</command-name>",
                    "<local-command-stdout>output", "<system-reminder>internal", "<bash-input>ls", "<bash-stdout>shell"]
        rows = [record(1, content="genuine")]
        for n, text in enumerate(excluded, 2):
            rows.append(record(n, n - 1, content=text))
        rows.append(record(9, 8, content="unknown provenance", origin={}))
        rows.append(record(10, 9, content="metadata", isMeta=True))
        missing = record(11, 10, content="absent origin")
        del missing["origin"]
        rows.append(missing)
        self.write(rows)
        context = self.reader.context(self.events()["targetRef"], 0)
        self.assertEqual(context["text"], "[USER]\ngenuine")
        self.assertEqual(len(context["exclusions"]), 10)

    def test_structural_routing_type_and_duplicate_matrix(self):
        cases = []
        for field, value in (("parentUuid", {}), ("parentUuid", 1), ("parentUuid", False),
                             ("uuid", 3), ("sessionId", []), ("isSidechain", 0),
                             ("origin", []), ("origin", {"kind": 1}), ("sourceToolAssistantUUID", "not-uuid")):
            cases.append(record(1, **{field: value}))
        cases += [record(1, message={"role": "assistant", "content": "wrong"}),
                  record(1, origin={"kind": "unknown"}, content=[{"type": "text", "text": 1}]),
                  record(1, origin={"kind": "unknown"}, content=[{"type": "text"}]),
                  record(1, content=[{"type": "tool_result", "tool_use_id": "tool", "is_error": 0}]),
                  record(1, content=[{"type": "tool_result", "tool_use_id": "tool", "content": [{"type": "text", "text": 1}]}]),
                  record(1, content=[{"type": "tool_result", "tool_use_id": "tool", "savedArtifact": {"relativePath": 1, "completeness": "full"}}])]
        for row in cases:
            with self.subTest(row=row):
                index = cr.FileIndex(self.path, self.root, SESSION, "test")
                summary = self.reader._summarize(index, json.dumps(row).encode(), 0)
                self.assertEqual(summary.kind, "diagnostic")
                self.assertTrue(summary.reason.startswith("malformed:"))
        # Duplicate routing keys at every traversed structural level, never payload keys.
        raw = json.dumps(record(1))
        for old, new in [('"type": "user"', '"type": "user", "type": "assistant"'),
                         ('"role": "user"', '"role": "user", "role": "assistant"'),
                         ('"kind": "human"', '"kind": "human", "kind": "unknown"')]:
            summary = self.reader._summarize(cr.FileIndex(self.path, self.root, SESSION, "test"), raw.replace(old, new).encode(), 0)
            self.assertEqual(summary.kind, "diagnostic")
        for content in ('[{"type":"text","type":"thinking","text":"x"}]',
                        '[{"type":"tool_result","tool_use_id":"tool","content":[{"type":"text","type":"image","text":"x"}]}]'):
            wire = raw.replace('"content": "hello"', '"content":' + content)
            summary = self.reader._summarize(cr.FileIndex(self.path, self.root, SESSION, "test"), wire.encode(), 0)
            self.assertEqual(summary.kind, "diagnostic")

    def test_orphan_missing_unknown_trace_and_missing_root_are_visible(self):
        self.write([record(1, content=[{"type": "tool_result", "tool_use_id": "orphan", "content": "stored orphan"}]),
                    record(2, 1, kind="assistant", content=[{"type": "tool_use", "id": "pending", "name": "same", "input": {}}])])
        page = self.events()
        self.assertEqual(page["events"][0]["orphanResults"], ["orphan"])
        call = page["events"][1]["calls"][0]
        snap = self.reader.snapshot(call["callRef"], page["fileEpoch"])
        self.assertEqual(snap["status"], "pending-or-missing")
        self.assertIsNone(snap["outputBytes"])
        bad = self.root / "project" / "unknown-owner" / "subagents" / "agent-x.jsonl"
        bad.parent.mkdir(parents=True)
        bad.write_text(json.dumps(record(3)) + "\n")
        diagnostics, cursor = [], None
        while True:
            result = self.reader.sessions(cursor=cursor)
            diagnostics += result["diagnostics"]
            if not result["hasMore"]:
                break
            cursor = result["nextCursor"]
        self.assertTrue(any(d["status"] == "unsupported-trace" for d in diagnostics))
        absent = cr.ClaudeReader([{"id": "absent", "root": str(self.root / "absent")}]).sessions()
        self.assertEqual(absent["sessions"], [])
        self.assertEqual(absent["diagnostics"][0]["status"], "no-history")

    def test_selected_source_outage_and_special_replacement_never_serves_cached_body(self):
        self.write(self.pair("input", "output"))
        page = self.events()
        call = page["events"][0]["calls"][0]["callRef"]
        self.path.unlink()
        with self.assertRaises(cr.ReaderError) as missing:
            self.reader.snapshot(call, page["fileEpoch"])
        self.assertEqual(missing.exception.code, 404)
        os.mkfifo(self.path)
        with self.assertRaises(cr.ReaderError) as special:
            self.reader.snapshot(call, page["fileEpoch"])
        self.assertEqual(special.exception.code, 403)

    def test_source_symlink_swap_inside_actual_record_open_is_refused(self):
        self.write(self.pair("input", "output"))
        page = self.events()
        call = page["events"][0]["calls"][0]["callRef"]
        outside = self.root / "other.jsonl"
        outside.write_bytes(self.path.read_bytes())
        original = cr.os.open
        swapped = False
        def replace_at_open(path, flags, *args, **kwargs):
            nonlocal swapped
            if str(path) == self.path.name and not swapped:
                swapped = True
                self.path.unlink()
                self.path.symlink_to(outside)
            return original(path, flags, *args, **kwargs)
        with patch.object(cr.os, "open", side_effect=replace_at_open), self.assertRaises(cr.ReaderError) as blocked:
            self.reader.snapshot(call, page["fileEpoch"])
        self.assertTrue(swapped)
        self.assertEqual(blocked.exception.code, 403)

    def test_artifact_witness_missing_invalid_utf8_and_special_file(self):
        snap = self.snapshot(self.pair("input", "stub", savedArtifact={"relativePath": "out.txt", "completeness": "full"}))
        args = {k: snap[k] for k in ("artifactRef", "callRef", "fileEpoch")}
        for field in ("callRef", "fileEpoch"):
            with self.subTest(field=field), self.assertRaises(cr.ReaderError) as error:
                self.reader.artifact(**{**args, field: "wrong"})
            self.assertEqual(error.exception.code, 409)
        with self.assertRaises(cr.ReaderError) as error:
            self.reader.artifact(**args)
        self.assertEqual(error.exception.code, 404)
        path = self.path.parent / "tool-results" / "out.txt"
        path.parent.mkdir()
        path.write_bytes(b"\xff")
        with self.assertRaises(cr.ReaderError) as error:
            self.reader.artifact(**args)
        self.assertEqual(error.exception.status, "unsupported")
        path.unlink()
        os.mkfifo(path)
        with self.assertRaises(cr.ReaderError) as error:
            self.reader.artifact(**args)
        self.assertEqual(error.exception.code, 403)

    def test_native_artifact_reference_or_prose_path_never_opens_arbitrary_file(self):
        rows = self.pair("input", "cat /etc/passwd", savedArtifact={"relativePath": "out.txt", "completeness": "full"})
        rows = [{**r, "version": "2.1.185"} for r in rows]
        self.write(rows)
        snap = self.snapshot()
        self.assertIsNone(snap["artifactRef"])
        self.assertEqual(snap["output"], "cat /etc/passwd")
        self.assertIn("unsupported-artifact-reference", str(self.events()["diagnostics"]))


if __name__ == "__main__":
    unittest.main()
