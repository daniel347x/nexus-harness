"""The locked Neon v2 wire contract through the real facade and unchanged HTTP consumers."""
import copy
import hashlib
import json
import re
import uuid
from unittest.mock import patch
from urllib.parse import urlencode

import pytest
import test_agy_manager_app as bridge
import claude_live
from test_agy_result_frame import non_frames
from claude_headless.agy_result_codec import partition_utf8, render_chunks
from claude_headless.lexical import parse_record, preview_data
from claude_reader import ReaderError

EXEC = bridge.AGY_EXEC
NATIVE = bridge.NATIVE_SID
INPUT = '{"node_handle":"fixture","verb":"read"}'
OUTPUT = "Stored fixture tool output é."
INPUT_PROVENANCE = ("original tool arguments from the retained PreToolUse callback, canonical JSON "
                    "(not native bytes or key order)")
ORIGINAL_PROVENANCE = ("retained original tool result; SHA-256 and size verified against its "
                       "retention record; model receipt is not asserted")
CALL_KEYS = {"block", "id", "name", "inputBytes", "previewData", "callRef",
             "outputBytes", "status", "time", "resultTime", "star"}


def injected_frame():
    raw = OUTPUT.encode()
    origin = dict(native_session_id=NATIVE, tool_call_id="native-call-2", result_id="fixture-result",
                  tool_name="mcp_workflowy_node", original_error=dict(state="not_error", native_error=None),
                  source_bytes=len(raw), source_sha256=hashlib.sha256(raw).hexdigest(), context_epoch=0)
    return "<USER_REQUEST>\n" + render_chunks(origin, partition_utf8(raw), version=1)[0] + "\n</USER_REQUEST>"


def host_row(step, *, kind="assistant", text="", native_type="PLANNER_RESPONSE", source="MODEL",
             calls=None, native_status="DONE"):
    return dict(seq=step, uuid=str(uuid.uuid5(uuid.UUID(bridge.AGY_UUID),
                    json.dumps([NATIVE, step], ensure_ascii=False, sort_keys=True, separators=(",", ":")))),
                kind=kind, scope="main", status="ok", text=text, textBytes=len(text.encode()),
                time="2026-12-06T03:00:01Z", generation=1, native_session_id=NATIVE, step_index=step,
                native_type=native_type, native_source=source, native_status=native_status,
                model="gemini-4-neon", isMeta=kind == "meta", partial=False, calls=calls or [])


def host_call(step, name="mcp_workflowy_node", status="stored", inp=INPUT):
    return dict(block=0, id=f"agy-step-{step}", name=name,
                nativeCallId=f"native-call-{step}" if name != "unknown tool" else None,
                inputBytes=len(inp.encode()) if inp is not None else None,
                previewData=preview_data(*parse_record(inp.encode())) if inp is not None else None,
                status=status, outputBytes=len(
                    ("Invalid native schema." if name == "unknown tool" else OUTPUT).encode()),
                outputSource="retained-original" if name == "mcp_workflowy_node" else "committed-step")


def fixture_rows():
    return [
        host_row(0, kind="user", text="Please inspect this fixture.", native_type="USER_INPUT",
                 source="USER_EXPLICIT"),
        host_row(1, text="I will inspect the fixture before answering."),
        host_row(2, native_type="GENERIC", calls=[host_call(2)]),
        host_row(3, kind="meta", text=injected_frame(), native_type="USER_INPUT", source="SYSTEM_SDK"),
        host_row(4, native_type="GENERIC", calls=[host_call(4, "run_command")], native_status="RUNNING"),
        host_row(5, native_type="GENERIC",
                 calls=[host_call(5, "unknown tool", "error", None)], native_status="INVALID"),
        host_row(6, text="The fixture inspection is complete."),
    ]


class ToolHost(bridge.AgyHostFixture):
    """Independent v2 page and tool_step producer; other inert bridge operations are reused."""
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.rows[EXEC] = fixture_rows()
        self.epoch = f"agy-rows/2:{self.store_id}:{bridge.AGY_UUID}"
        self.responses = {}
        self.body_limit = False
        self.missing = False

    def _antigravity(self, operation, **params):
        if operation == "events":
            rows = self.rows[params["execution_id"]]
            start, limit = params.get("offset", 0), params.get("limit", 100)
            batch = copy.deepcopy(rows[start:start + limit])
            more = start + len(batch) < len(rows)
            return dict(schema_version=2, store=self.store_id, execution_id=EXEC,
                        host_uuid=bridge.AGY_UUID, generation=1, epoch=self.epoch, offset=start,
                        total=len(rows), rows=batch, has_more=more,
                        next_offset=start + len(batch) if more else None)
        if operation == "tool_step":
            if self.missing:
                return None
            row = next(r for r in self.rows[EXEC] if
                       (r["native_session_id"], r["step_index"]) ==
                       (params["native_session_id"], params["step_index"]))
            assert params["block"] == 0
            call = row["calls"][0]
            inp = INPUT if call["inputBytes"] is not None else None
            out = OUTPUT if call["name"] != "unknown tool" else "Invalid native schema."
            response = dict(schema_version=2, epoch=self.epoch, execution_id=EXEC,
                host_uuid=bridge.AGY_UUID, execution_generation=1, uuid=row["uuid"], generation=1,
                native_session_id=NATIVE, step_index=row["step_index"], time=row["time"],
                recordSha256=hashlib.sha256(f"fixture row {row['step_index']}".encode()).hexdigest(),
                call=call, bodyLimit=self.body_limit, input=None if self.body_limit else inp,
                inputProvenance=INPUT_PROVENANCE,
                output=None if self.body_limit else out, outputProvenance=ORIGINAL_PROVENANCE if
                    call["outputSource"] == "retained-original" else "committed native tool step",
                outputFailure=None)
            return copy.deepcopy({**response, **self.responses})
        return super()._antigravity(operation, **params)


    def agy_session(self, execution_id, *, include_tool_bodies=False, **kwargs):
        """Serve the fixture rows through the shared adapter's snapshot shape, with tool bodies on demand."""
        snapshot = super().agy_session(execution_id, include_tool_bodies=False)
        if include_tool_bodies:
            for row in snapshot['rows']:
                bodies = []
                for block in range(len(row.get('calls') or [])):
                    response = self._antigravity('tool_step', execution_id=execution_id,
                                                 native_session_id=row['native_session_id'],
                                                 step_index=row['step_index'], block=block)
                    if response is None:
                        continue
                    bodies.append({key: response[key] for key in (
                        'call', 'bodyLimit', 'input', 'inputProvenance', 'output',
                        'outputProvenance', 'outputFailure')})
                row['_tool_bodies'] = bodies
        return snapshot


@pytest.fixture
def rig():
    # Reuse only the existing disposable HTTP harness, never inherit its protected test cases.
    harness = bridge.NeonManagerAppTests(methodName="runTest")
    with patch.object(bridge, "AgyHostFixture", ToolHost):
        harness.setUp()
    try:
        yield harness
    finally:
        harness.tearDown()


def call_at(page, step=2):
    return next(e for e in page["events"] if e["stepIndex"] == step)["calls"][0]


def validate_call_rules(event):
    """Python mirror of conversation.js validate: stable refs, nonnegative block and unique id/block."""
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,256}", event["recordRef"])
    seen = set()
    for call in event["calls"]:
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,256}", call["callRef"])
        assert type(call["block"]) is int and 0 <= call["block"] <= 2**53 - 1
        assert isinstance(call["id"], str)
        identity = (call["id"], call["block"])
        assert identity not in seen
        seen.add(identity)


def test_tool_step_event_uses_shared_call_grammar(rig):
    _, page = rig.open_agy_page()
    for event in page["events"]:
        validate_call_rules(event)
        assert event["thinking"] == event["orphanResults"] == []
        for call in event["calls"]:
            assert set(call) == CALL_KEYS
            assert call["status"] in {"ambiguous", "not-final-fragment", "pending-or-missing", "error", "stored"}
            assert call["time"] == event["time"]
            assert call["resultTime"] is None
            assert call["star"]["key"] == f"item:antigravity:{EXEC}@{event['uuid']}/{call['id']}"
            assert event["semanticKind"] == "toolCarrier"
            assert not event["prose"]["hasProse"]
            assert "star" not in event
            assert event["text"] == "" and event["textBytes"] == 0
    assert [c["name"] for e in page["events"] for c in e["calls"]] == [
        "mcp_workflowy_node", "run_command", "unknown tool"]


def test_keys_are_permanent_across_reads_restart_and_epoch(rig):
    _, first = rig.open_agy_page()
    first_keys = [c["star"]["key"] for e in first["events"] for c in e["calls"]]
    for event in first["events"]:
        if event["stepIndex"] in (0, 1, 6):
            assert event["star"]["key"] == f"item:antigravity:{EXEC}@{event['uuid']}"
    old = call_at(first)
    rig.host.rows[EXEC][2]["calls"][0].update(name="Enriched tool", inputBytes=None, previewData=None)
    rig.host.epoch = rig.host.epoch.replace("/2:", "/future:")
    with pytest.raises(ReaderError) as error:
        rig.facade.snapshot(old["callRef"], first["fileEpoch"])
    assert (error.value.code, error.value.status) == (409, "stale-epoch")
    _, later = rig.open_agy_page()
    assert [c["star"]["key"] for e in later["events"] for c in e["calls"]] == first_keys
    assert call_at(later)["callRef"] != old["callRef"]
    second = claude_live.ClaudeFacade(rig.facade.history, rig.host, names=rig.names)
    second.claude_list.autostart = False
    try:
        state = rig.host.agy[EXEC]
        with patch.object(second, "_state", return_value=state):
            page = second._agy_events(execution=EXEC, generation=1, scope="main", targetRef=None,
                        archived=False, leafRef=None, fileEpoch=None, cursor=None, fromSeq=0)
        assert [c["star"]["key"] for e in page["events"] for c in e["calls"]] == first_keys
        assert call_at(page)["callRef"] != call_at(later)["callRef"]
    finally:
        second.claude_list.close()


def test_inspect_witness_resolves_agy_call(rig):
    _, page = rig.open_agy_page()
    call = call_at(page)
    witness = rig.facade.witness(call["callRef"], page["fileEpoch"])
    identity = witness["identity"]
    assert identity["sessionRef"] == page["sessionRef"]
    assert identity["scopeRef"] == page["scopeRef"]
    event = page["events"][2]
    assert identity["recordRef"] == event["recordRef"]
    assert identity["recordUuid"] == identity["leafUuid"] == event["uuid"]
    assert identity["sessionUuid"] == bridge.AGY_UUID
    assert identity["recordHash"] == hashlib.sha256(b"fixture row 2").hexdigest()
    assert (identity["blockIndex"], identity["callId"]) == (0, "agy-step-2")
    assert witness["provenance"] == "host-agy-stored" and witness["rowSource"] == "host"
    # Actual unchanged desktop mailbox owner reaches exactly the same facade witness.
    mailbox = bridge.server.ToolMailbox()
    import time
    selected = mailbox.accept_claude(dict(schemaVersion=1, backend="claude", callRef=call["callRef"],
        fileEpoch=page["fileEpoch"], selectorId="fixture-selector", sequence=1,
        observedAt=int(time.time() * 1000)), rig.facade)
    assert selected["selection"]["identity"] == identity
    assert selected["selection"]["provenance"] == "host-agy-stored"
    # Desktop ToolMailbox.read_record preserves host-agy-stored provenance and antigravity snapshot backend.
    record = mailbox.read_record(selected["epoch"], selected["revision"], claude_reader=rig.facade)
    assert record["backend"] == "claude"
    assert record["provenance"] == "host-agy-stored"
    assert record["snapshot"]["backend"] == "antigravity"
    assert record["snapshot"]["provenance"] == "host-agy-stored"
    assert record["snapshot"]["output"] == OUTPUT


def test_tool_record_route_and_star_capture_use_agy_snapshot(rig):
    _, page = rig.open_agy_page()
    for step in (2, 4, 5):
        call = call_at(page, step)
        code, snapshot = rig.req("GET", "/api/claude/tool-record?" + urlencode({
            "callRef": call["callRef"], "fileEpoch": page["fileEpoch"]}))
        assert code == 200, snapshot
        assert snapshot["backend"] == "antigravity"
        assert snapshot["status"] == call["status"]
        assert snapshot["input"] == (INPUT if step != 5 else None)
        assert snapshot["inputAvailability"] == ("stored" if step != 5 else "missing")
        assert snapshot["output"] == (OUTPUT if step != 5 else "Invalid native schema.")
        assert snapshot["inputFinal"] and snapshot["live"] and snapshot["terminal"]
        assert snapshot["diff"] is None and snapshot["artifactRef"] is None
        assert snapshot["resultTime"] is None
        assert snapshot["provenance"] == "host-agy-stored"
        assert snapshot["outputBytes"] == len(snapshot["output"].encode())
        assert snapshot["inputBytes"] == (len(INPUT.encode()) if step != 5 else None)
        assert snapshot["liveState"] == page["targetInfo"]["liveState"]
        code, saved = rig.req("POST", "/api/item-stars", dict(schemaVersion=1,
             key=call["star"]["key"], ref=call["star"]["ref"], starred=True))
        assert code == 200, saved
        code, saved = rig.req("GET", "/api/item-stars?" + urlencode({"key": call["star"]["key"]}))
        assert code == 200, saved
        assert saved["body"]["input"] == snapshot["input"]
        assert saved["body"]["output"] == snapshot["output"]


def test_agy_call_refusals(rig):
    _, page = rig.open_agy_page()
    call = call_at(page)
    ref, epoch = call["callRef"], page["fileEpoch"]
    def refuses(code, status, given_epoch=epoch):
        with pytest.raises(ReaderError) as error:
            rig.facade.snapshot(ref, given_epoch)
        assert (error.value.code, error.value.status) == (code, status)
    refuses(409, "stale-epoch", "old-epoch")
    rig.host.missing = True
    refuses(404, "missing")
    rig.host.missing = False
    row = rig.host.rows[EXEC][2]
    original = copy.deepcopy(row)
    row['uuid'] = str(uuid.uuid4())
    refuses(409, "ambiguous")
    row.clear()
    row.update(original)
    row['calls'] = [host_call(999)]
    refuses(409, "ambiguous")
    row.clear()
    row.update(original)
    rig.host.body_limit = True
    refuses(413, "body-limit")
    rig.host.body_limit = False
    with rig.facade.maps_lock:
        rig.facade.handles.pop(ref)
    sentinel = object()
    with patch.object(rig.facade.history, "snapshot", return_value=sentinel) as fallback:
        assert rig.facade.snapshot(ref, epoch) is sentinel
        fallback.assert_called_once_with(ref, epoch)


def test_pages_keep_one_event_per_host_row(rig):
    rows = rig.host.rows[EXEC]
    # Enough byte-bearing metadata to make a byte-short page without cropping an individual row.
    for index in range(7, 14):
        rows.append(host_row(index, kind="meta", native_type="SYSTEM_MESSAGE", text="x" * 35000))
    with patch.object(claude_live, "PAGE_EVENTS", 5), patch.object(claude_live, "PAGE_LIMIT", 150000):
        _, tail = rig.open_agy_page()
        assert tail["events"][-1]["seq"] == 13
        session, scope = tail["sessionRef"], tail["scopeRef"]
        args = dict(sessionRef=session, scopeRef=scope, fromSeq=0)
        result = []
        while True:
            page = rig.facade.events(**args)
            result += page["events"]
            assert page["eventUpdates"] == []
            if not page["hasMore"]:
                break
            args = dict(sessionRef=session, scopeRef=scope, cursor=page["nextCursor"])
        assert [e["seq"] for e in result] == list(range(14))
        assert [e["uuid"] for e in result] == [r["uuid"] for r in rows]
        frozen = dict(sessionRef=session, scopeRef=scope, leafRef=page["leafRef"],
                      fileEpoch=page["fileEpoch"])
        delta_cursor = page["deltaCursor"]
        rows.append(host_row(14, text="Later prose."))
        fixed_rows = []
        while True:
            fixed = rig.facade.events(**frozen)
            fixed_rows += fixed["events"]
            if not fixed["hasMore"]:
                break
            frozen["cursor"] = fixed["nextCursor"]
        assert [e["seq"] for e in fixed_rows] == list(range(14))
        delta = rig.facade.events(sessionRef=session, scopeRef=scope, cursor=delta_cursor)
        assert [e["seq"] for e in delta["events"]] == [14]
        assert delta["eventUpdates"] == [] and delta["change"] == "append"


def browser_empty(event):
    """conversation-row.js projectEvent's empty-row rule, not a new painter."""
    return (event["kind"] == "task" or (event["kind"] != "result" and
        event.get("partial") is not True and isinstance(event.get("text"), str) and
        not event["text"].strip() and not event["calls"] and not event["thinking"] and
        not event["orphanResults"]))


def test_injected_frames_collapse_only_positively_identified_rows(rig):
    _, page = rig.open_agy_page()
    event, raw = page["events"][3], rig.host.rows[EXEC][3]
    assert event["text"] == "" and event["textBytes"] == 0 and browser_empty(event)
    assert event.get("toolResults") == 1
    for key in ("seq", "uuid", "isMeta"):
        assert event[key] == raw[key]
    assert event["kind"] == "metadata"
    assert (event["originKind"], event["nativeSource"]) == ("USER_INPUT", "SYSTEM_SDK")
    assert event["recordRef"] == rig.facade._ref("record", (EXEC, page["fileEpoch"], raw["uuid"]))
    bare = raw["text"][len("<USER_REQUEST>\n"):-len("\n</USER_REQUEST>")]
    bad = list(non_frames(bare)) + [
        raw["text"] + "\nTrailing prose.", raw["text"] + raw["text"],
        raw["text"].replace("tool_call_id: native-call-2", "tool_call_id: "),
        raw["text"].replace("source bytes:", "source size:"), "ordinary metadata"]
    for text in bad:
        changed = dict(raw, text=text, textBytes=len(text.encode()))
        projected = rig.facade._agy_event(EXEC, 1, page["fileEpoch"], changed)
        assert projected["text"] == text and not browser_empty(projected)
        assert "toolResults" not in projected
    for provenance in (dict(native_source="USER_EXPLICIT", kind="user", isMeta=False),
                       dict(native_type="SYSTEM_MESSAGE"), dict(kind="assistant", isMeta=False)):
        changed = dict(raw, **provenance)
        projected = rig.facade._agy_event(EXEC, 1, page["fileEpoch"], changed)
        assert projected["text"] == raw["text"]
        assert "toolResults" not in projected
    code, context = rig.req("GET", "/api/claude/context?" + urlencode({
        "targetRef": page["targetRef"], "targetRevision": 1, "historyMode": "whole"}))
    assert code == 200, context
    assert "BEGIN TOOL RESULT DATA" not in context["text"]
    assert OUTPUT not in context["text"]


def test_multi_chunk_btrd_and_tail_open_host_byte_cut(rig):
    """A 20-chunk BEGIN TOOL RESULT DATA burst folds every chunk silently and tail_open walks Host cuts to newest."""
    from claude_headless.agy_result_codec import partition_utf8, render_chunks
    big_text = ("Section heading\n" + "Detailed Workflowy line with UTF-8 café.\n" * 60) * 3
    raw_bytes = big_text.encode("utf-8")
    origin = dict(native_session_id=NATIVE, tool_call_id="native-call-2", result_id="result-multi",
                  tool_name="mcp_workflowy_node", original_error={"state": "not_error", "native_error": None},
                  source_bytes=len(raw_bytes), source_sha256=hashlib.sha256(raw_bytes).hexdigest(),
                  context_epoch=0)
    chunks = render_chunks(origin, partition_utf8(raw_bytes, 400))
    assert len(chunks) >= 15
    rows = [
        host_row(0, kind="user", text="Read the big node.", native_type="USER_INPUT", source="USER_EXPLICIT"),
        host_row(1, native_type="GENERIC", calls=[host_call(1)]),
    ]
    for idx, frame in enumerate(chunks, 2):
        rows.append(host_row(idx, kind="meta", text="<USER_REQUEST>\n" + frame + "\n</USER_REQUEST>",
                             native_type="USER_INPUT", source="SYSTEM_SDK"))
    final_step = 2 + len(chunks)
    rows.append(host_row(final_step, text="Final summary after reading all chunks."))
    rig.host.rows[EXEC] = rows
    # Simulate Host 1 MiB page cut returning at most 7 rows per Host events call during tail_open.
    orig_agy = rig.host._antigravity

    def cut_events(operation, **params):
        if operation == "events":
            params = {**params, "limit": min(params.get("limit", 100), 7)}
        return orig_agy(operation, **params)

    with patch.object(rig.host, "_antigravity", side_effect=cut_events):
        _, page = rig.open_agy_page()
    assert page["events"][-1]["seq"] == final_step
    assert page["events"][-1]["text"] == "Final summary after reading all chunks."
    assert page["hasMore"] is False
    btrd_events = [e for e in page["events"] if e["originKind"] == "USER_INPUT" and e.get("nativeSource") == "SYSTEM_SDK"]
    assert len(btrd_events) == len(chunks)
    assert all(e["text"] == "" and e["textBytes"] == 0 and e.get("toolResults") == 1 for e in btrd_events)


def test_real_cross_seam_store_to_app_and_inspect(tmp_path, monkeypatch):
    """Cross-seam proof: real Store + Transcript.observe + shared adapter -> ClaudeFacade -> ToolMailbox -> HTTP."""
    from pathlib import Path
    import sys
    scripts = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from claude_headless import agy_reads
    from test_neon_tool_steps import FINAL, HUMAN, build_tool_rig
    tool_rig = build_tool_rig(tmp_path)
    monkeypatch.setenv("OC_AGY_BRAIN_ROOT", str(Path(tool_rig.source["transcriptPath"]).parents[3]))
    run_dir = Path(tool_rig.record["run_dir"])
    host_root = run_dir.parent if run_dir.name.startswith("generation-") else run_dir
    generation = host_root / "generation-1"
    generation.mkdir(parents=True, exist_ok=True)
    (generation / "native-acp.log").write_text(f"front: session {tool_rig.native} served by worker\n")
    hooks = [{"hookEventName": "PreToolUse", "conversationId": tool_rig.native,
              "stepIdx": step, "toolCall": copy.deepcopy(tool_rig.calls[step])}
             for step in sorted(tool_rig.calls)]
    (generation / "hooks.bin").write_text("".join(json.dumps(hook) + "\n" for hook in hooks))
    if not (generation / "results").exists():
        (generation / "results").symlink_to(host_root / "results", target_is_directory=True)
    state_root = tmp_path / "state"
    antigravity = state_root / "antigravity"
    antigravity.mkdir(parents=True)
    (antigravity / tool_rig.sid).symlink_to(host_root, target_is_directory=True)
    monkeypatch.setenv("OC_CLAUDE_STATE_ROOT", str(state_root))
    try:
        card = agy_reads.card_body(agy_reads.StoredRecords(tool_rig.store.db), tool_rig.record)
        tool_rig.runtime.store_card(tool_rig.sid, agy_reads.version_of(tool_rig.store.db, tool_rig.sid)[0], card)

        import sqlite3
        db_file = tool_rig.store.db.execute("PRAGMA database_list").fetchone()[2]
        db_uri = f"file:{db_file}?mode=ro"
        real_read_session = claude_live.agy_transcript.read_session

        class RealStoreHost(bridge.AgyHostFixture):
            def _antigravity(self, operation, **params):
                conn = sqlite3.connect(db_uri, uri=True)
                try:
                    return agy_reads.answer(conn, operation, **params)
                finally:
                    conn.close()

            def agy_session(self, execution_id, *, include_tool_bodies=False, **kwargs):
                conn = sqlite3.connect(db_uri, uri=True)
                try:
                    record = agy_reads.answer(conn, "state", execution_id=execution_id)
                finally:
                    conn.close()
                return real_read_session(execution_id, record=record,
                                         include_tool_bodies=include_tool_bodies)

        harness = bridge.NeonManagerAppTests(methodName="runTest")
        state = agy_reads.answer(tool_rig.store.db, "state", execution_id=tool_rig.eid)
        with patch.object(bridge, "AgyHostFixture", lambda **kw: RealStoreHost(agy_records=[state])):
            harness.setUp()
        try:
            code, listing = harness.req("GET", "/api/claude/sessions?executionId=" + tool_rig.eid)
            assert code == 200, listing
            row = listing["sessions"][0]
            q = urlencode({"sessionRef": row["sessionRef"], "scopeRef": row["scopes"][0]["scopeRef"]})
            code, page = harness.req("GET", "/api/claude/events?" + q)
            assert code == 200, page
            assert page["events"][0]["text"] == HUMAN
            assert page["events"][13]["text"] == FINAL
            # All 7 tool steps appear as toolCarrier rows with shared call grammar.
            carriers = [e for e in page["events"] if e["calls"]]
            assert [e["stepIndex"] for e in carriers] == [2, 3, 4, 5, 6, 7, 12]
            # All 3 injected BEGIN TOOL RESULT DATA frames fold silently (text='', toolResults=1).
            for step in (8, 9, 10):
                ev = next(e for e in page["events"] if e["stepIndex"] == step)
                assert ev["kind"] == "metadata" and ev["text"] == "" and ev["textBytes"] == 0 and ev.get("toolResults") == 1
            # Step 2 (Workflowy read with retained original): both phone /api/claude/tool-record and desktop ToolMailbox work!
            call2 = carriers[0]["calls"][0]
            assert call2["name"] == "mcp_workflowy_node"
            code, snap = harness.req("GET", "/api/claude/tool-record?" + urlencode({
                "callRef": call2["callRef"], "fileEpoch": page["fileEpoch"]}))
            assert code == 200, snap
            assert snap["backend"] == "antigravity" and snap["provenance"] == "host-agy-stored"
            assert snap["output"] == tool_rig.original.decode("utf-8")
            import time
            mailbox = bridge.server.ToolMailbox()
            sel = mailbox.accept_claude(dict(schemaVersion=1, backend="claude", callRef=call2["callRef"],
                fileEpoch=page["fileEpoch"], selectorId="cross-seam", sequence=1,
                observedAt=int(time.time() * 1000)), harness.facade)
            rec = mailbox.read_record(sel["epoch"], sel["revision"], claude_reader=harness.facade)
            assert rec["provenance"] == "host-agy-stored" and rec["snapshot"]["output"] == tool_rig.original.decode("utf-8")
        finally:
            harness.tearDown()
    finally:
        tool_rig.store.db.close()


def test_intermediate_prose_and_tool_carrier_shapes(rig):
    _, page = rig.open_agy_page()
    assert [e["seq"] for e in page["events"]] == list(range(7))
    before, carrier, final = (page["events"][i] for i in (1, 2, 6))
    assert before["prose"]["hasProse"] and final["prose"]["hasProse"]
    assert before["kind"] == "assistant" and "before answering" in before["text"]
    assert carrier["semanticKind"] == "toolCarrier" and not carrier["prose"]["hasProse"]
    assert len(carrier["calls"]) == 1
