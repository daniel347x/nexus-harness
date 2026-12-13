"""Direct Sol acceptance tests for the Neon control-only store cutover.

Fixtures are local scratch files and databases, never the running host.
"""
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tarfile
from types import SimpleNamespace
import uuid

import pytest

from adapters import agy_transcript as agy
from claude_headless.agy_result_codec import partition_utf8, render_chunks

HOST = "11111111-2222-4333-8444-555555555555"
NATIVE = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
EID = "agy-" + HOST


def native(step=0, kind="USER_INPUT", text="Hello", **fields):
    return {"step_index": step, "type": kind,
            "source": "USER_EXPLICIT" if kind == "USER_INPUT" else "MODEL",
            "status": "DONE", "content": text, "created_at": "2026-12-12T10:00:00Z", **fields}


def files(tmp_path, rows):
    brains = tmp_path / "brain"
    path = brains / NATIVE / ".system_generated/logs/transcript_full.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"".join((json.dumps(row, ensure_ascii=False) + "\n").encode() for row in rows))
    runs = tmp_path / "antigravity"
    directory = runs / HOST / "generation-1"
    directory.mkdir(parents=True)
    (directory / "native-acp.log").write_text(f"front: session {NATIVE} served by worker\n")
    return path, runs, brains, directory


def read(tmp_path, rows, **kwargs):
    path, runs, brains, directory = files(tmp_path, rows)
    return agy.read_session(EID, runs_root=runs, brain_root=brains, **kwargs), path, directory


def frames(raw=b"First\nsecond\r\n", *, version=2):
    origin = {"native_session_id": NATIVE, "tool_call_id": "call-1", "result_id": "result-1234",
              "tool_name": "workflowy_node", "original_error": {"state": "not_error", "native_error": None},
              "source_bytes": len(raw), "source_sha256": agy.sha(raw), "context_epoch": 0}
    chunks = partition_utf8(raw, budget=8)
    return origin, chunks, render_chunks(origin, chunks, version=version)


def test_complete_prefix_witness_ignores_torn_tail(tmp_path):
    path, _, _, _ = files(tmp_path, [native()])
    committed = path.read_bytes()
    path.write_bytes(committed + b'{"step_index":')
    snapshot = agy.read_transcript(path)
    assert snapshot["offset"] == len(committed)
    assert snapshot["prefix_sha256"] == agy.sha(committed)
    assert len(snapshot["entries"]) == 1
    assert snapshot["file_identity"] == [path.stat().st_ino, path.stat().st_size, path.stat().st_mtime_ns]


def test_delta_and_replacement_reset(tmp_path):
    path, _, _, _ = files(tmp_path, [native()])
    first = agy.read_transcript(path)
    with path.open("ab") as stream:
        stream.write((json.dumps(native(1, "PLANNER_RESPONSE", "Reply")) + "\n").encode())
    next_read = agy.read_transcript(path, byte_offset=first["offset"], prev_inode=first["inode"])
    assert [entry[2]["step_index"] for entry in next_read["entries"]] == [1]
    replacement = path.with_suffix(".new")
    replacement.write_text(json.dumps(native()) + "\n")
    replacement.replace(path)
    assert agy.read_transcript(path, byte_offset=first["offset"], prev_inode=first["inode"])["reset"]


@pytest.mark.parametrize("suffix", ["", "\n<ADDITIONAL_METADATA>\nRuntime data\n</ADDITIONAL_METADATA>"])
def test_unwrap_and_uuid5_exact_identity(tmp_path, suffix):
    snapshot, path, _ = read(tmp_path, [native(text="<USER_REQUEST>\nExact words\n</USER_REQUEST>" + suffix)])
    row = snapshot["rows"][0]
    assert row["text"] == "Exact words"
    assert row["uuid"] == str(uuid.uuid5(uuid.UUID(HOST), agy.canonical([NATIVE, 0])))
    assert row["recordSha256"] == agy.sha(path.read_bytes())


def test_native_identity_from_room_facts(tmp_path):
    path, runs, brains, _ = files(tmp_path, [native()])
    (runs / HOST / "generation-1/native-acp.log").unlink()
    class Room:
        def session(self, sid, **kwargs):
            assert sid == EID and kwargs == {"index_only": True}
            return {"data": {"facts": {"native_session_id": NATIVE}}}
    assert agy.read_session(EID, room=Room(), runs_root=runs, brain_root=brains)["rows"][0]["text"] == "Hello"


def test_public_room_native_identity_resolves_a_brain_without_logs_or_line_zero(tmp_path):
    from engine.meta import Meta
    from engine.room import Room
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store
    _, runs, brains, directory = files(tmp_path, [native(text="No embedded host identifier")])
    (directory / "native-acp.log").unlink()
    store = make_meta_store(sessions=[{
        "id": EID, "backend": "antigravity", "kind": "manager", "role": "Manager",
        "facts": {"native_session_id": NATIVE, "card1": make_card1(EID, runtime="neon")}}])
    try:
        room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
        statements = []
        store.db.set_trace_callback(statements.append)
        assert room.session(EID, index_only=True)["data"]["native_session_id"] == NATIVE
        assert room.session(EID)["data"]["native_session_id"] == NATIVE
        page = room.sessions(backend="antigravity", kind="manager")
        assert page["items"][0]["native_session_id"] == NATIVE
        snapshot = agy.read_session(EID, room=room, runs_root=runs, brain_root=brains)
        assert snapshot["rows"][0]["text"] == "No embedded host identifier"
        assert not any(sql.lstrip().upper().startswith(("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE"))
                       for sql in statements)
    finally:
        store.close()


def test_line_zero_identity_fallback(tmp_path):
    path, runs, brains, _ = files(tmp_path, [native(text=EID)])
    (runs / HOST / "generation-1/native-acp.log").unlink()
    assert agy.resolve_sources(EID, runs_root=runs, brain_root=brains)[1][0]["native_session_id"] == NATIVE
    assert agy.extract_agy_host_id_from_line0(path) == EID


def test_acp_log_append_is_seen_without_directory_mtime_change(tmp_path):
    _, runs, _, directory = files(tmp_path, [native()])
    mtimes, mapping = {}, {}
    agy.scan_agy_acp_logs(runs, mtimes, mapping)
    other = "99999999-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    with (directory / "native-acp.log").open("a") as stream:
        stream.write(f"front: session {other} served by worker\n")
    agy.scan_agy_acp_logs(runs, mtimes, mapping)
    assert mapping == {NATIVE: EID, other: EID}


def receipt_db(path, rows):
    from claude_headless.store import Store
    store = Store(path.parent)
    try:
        for index, row in enumerate(rows):
            mid = str(uuid.UUID(int=index + 1))
            store.agy_put("receipt", HOST, {**row, "message_uuid": mid}, mid)
    finally:
        store.db.close()


def test_synthetic_attribution_is_read_only_and_cross_generation(tmp_path):
    path = tmp_path / "host.sqlite3"
    other = "99999999-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    receipt_db(path, [
        {"generation": 1, "native_session_id": NATIVE, "consumed": True, "consumption_step": 0,
         "stamp": {"sender_kind": "engine"}, "original": "Automation"},
        {"generation": 2, "native_session_id": other, "consumed": True, "consumption_step": 0,
         "stamp_sender_kind": "worker", "original": "<USER_REQUEST>\nOther\n</USER_REQUEST>"},
        {"generation": 3, "native_session_id": other, "stamp_sender_kind": "inbox", "original": "Pending"},
        {"generation": 3, "stamp_sender_kind": "dan", "original": "Dan"}])
    before = path.read_bytes()
    attribution = agy.read_synthetic_steps(path, HOST)
    assert attribution["steps"] == {(NATIVE, 0), (other, 0)}
    assert attribution["step_index"] == set()
    assert attribution["hashes"] == {agy.sha(b"Pending")}
    assert path.read_bytes() == before


def test_legacy_receipts_take_native_identity_from_generation_keyed_sources(tmp_path):
    database = tmp_path / "host.sqlite3"
    other = "99999999-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    receipt_db(database, [{"generation": gen, "consumed": True, "consumption_step": 0,
                           "stamp": {"sender_kind": "engine"}, "original": f"Generation {gen}"}
                          for gen in (1, 2)])
    from claude_headless.store import Store
    store = Store(database.parent)
    try:
        for generation, identity in ((1, NATIVE), (2, other)):
            store.agy_put("source", HOST, {"native_session_id": identity}, generation)
    finally:
        store.db.close()
    result = agy.read_synthetic_steps(database, HOST)
    assert result["steps"] == {(NATIVE, 0), (other, 0)}
    assert not result["step_index"] and not result["hashes"]


@pytest.mark.parametrize("sender", sorted(agy.AUTOMATED_SENDERS))
def test_every_automated_sender_is_synthetic(tmp_path, sender):
    path = tmp_path / "host.sqlite3"
    receipt_db(path, [{"generation": 1, "consumed": True, "consumption_step": 1,
                       "stamp": {"sender_kind": sender}, "original": "Automated words"},
                      {"generation": 1, "consumed": False,
                       "stamp": {"sender_kind": sender}, "original": "Pending words"}])
    attr = agy.read_synthetic_steps(path, HOST)
    assert agy.synthetic({"native_type": "USER_INPUT", "step_index": 1, "text": ""}, attr, single_brain=True)
    assert not agy.synthetic({"native_type": "USER_INPUT", "step_index": 99, "text": "Automated words"}, attr)
    assert agy.synthetic({"native_type": "USER_INPUT", "step_index": 99, "text": "Pending words"}, attr)


def test_tool_input_from_native_args(tmp_path):
    snapshot, _, _ = read(tmp_path, [native(0, "GENERIC", "output",
                                           tool_calls=[{"id": "call-1", "name": "tool", "args": {"z": 1, "a": 2}}])],
                          include_tool_bodies=True)
    body = snapshot["rows"][0]["_tool_bodies"][0]
    assert body["input"] == '{"a":2,"z":1}'
    assert body["output"] == "output" and body["outputFailure"] is None


def test_tool_input_from_retained_hook_and_missing_hook_annotation(tmp_path):
    path, runs, brains, directory = files(tmp_path, [native(0, "GENERIC", "output")])
    (directory / "hooks.bin").write_text(json.dumps({"hookEventName": "PreToolUse", "conversationId": NATIVE,
        "stepIdx": 0, "toolCall": {"id": "call-1", "name": "tool", "args": {"answer": 42}}}) + "\n")
    body = agy.read_session(EID, runs_root=runs, brain_root=brains,
                            include_tool_bodies=True)["rows"][0]["_tool_bodies"][0]
    assert body["input"] == '{"answer":42}' and body["call"]["name"] == "tool"
    (directory / "hooks.bin").unlink()
    body = agy.read_session(EID, runs_root=runs, brain_root=brains,
                            include_tool_bodies=True)["rows"][0]["_tool_bodies"][0]
    assert body["call"]["hookEvidence"]["code"] == "event_not_retained"


def test_conflicting_pre_tool_arguments_are_not_arbitrarily_selected(tmp_path):
    _, runs, brains, directory = files(tmp_path, [native(0, "GENERIC", "output")])
    hooks = [{"hookEventName": "PreToolUse", "conversationId": NATIVE, "stepIdx": 0,
              "toolCall": {"id": "call-1", "name": "tool", "args": {"value": value}}} for value in (1, 2)]
    (directory / "hooks.bin").write_text("".join(json.dumps(hook) + "\n" for hook in hooks))
    body = agy.read_session(EID, runs_root=runs, brain_root=brains,
                            include_tool_bodies=True)["rows"][0]["_tool_bodies"][0]
    assert body["call"]["name"] == "tool" and body["input"] is None


@pytest.mark.parametrize("version", [1, 2])
def test_btrd_reconstruction_preserves_chunk_order_and_bytes(tmp_path, version):
    origin, chunks, encoded = frames(version=version)
    rows = [native(0, "GENERIC", "[result-1234]",
                   tool_calls=[{"id": "call-1", "name": "workflowy_node", "args": {}}])]
    rows += [native(i + 1, text=frame, source="SYSTEM_SDK") for i, frame in enumerate(encoded)]
    snapshot, _, _ = read(tmp_path, rows, include_tool_bodies=True)
    body = snapshot["rows"][0]["_tool_bodies"][0]
    assert body["output"].encode() == b"First\nsecond\r\n"
    assert body["call"]["outputSource"] == "transcript-chunks" and body["outputFailure"] is None
    assert all(row["result_frame"] for row in snapshot["rows"][1:])


def test_original_sha_and_length_are_verified_with_explicit_failure(tmp_path):
    path, runs, brains, directory = files(tmp_path, [
        native(0, "GENERIC", "[result-1234]", tool_calls=[{"id": "call-1", "name": "tool", "args": {}}])])
    result = directory / "results/result-1234"
    result.mkdir(parents=True)
    original = b"Exact original\n"
    (result / "manifest.json").write_text(json.dumps({"result_id": "result-1234", "source_bytes": len(original),
                                                     "source_sha256": agy.sha(original)}))
    (result / "original.bin").write_bytes(original)
    kwargs = {"runs_root": runs, "brain_root": brains, "include_tool_bodies": True}
    body = agy.read_session(EID, **kwargs)["rows"][0]["_tool_bodies"][0]
    assert body["output"] == original.decode() and body["call"]["outputSource"] == "retained-original"
    (result / "original.bin").write_bytes(b"Wrong original\n")
    body = agy.read_session(EID, **kwargs)["rows"][0]["_tool_bodies"][0]
    assert "mismatch" in body["outputFailure"]
    assert body["output"] == "[result-1234]" and body["call"]["outputSource"] == "committed-step"


def test_duplicate_chunks_are_not_hydrated(tmp_path):
    _, _, encoded = frames()
    rows = [native(0, "GENERIC", "[result-1234]", tool_calls=[{"id": "call-1", "name": "tool", "args": {}}])]
    rows += [native(i + 1, text=frame, source="SYSTEM_SDK") for i, frame in enumerate(encoded + encoded[:1])]
    snapshot, _, _ = read(tmp_path, rows, include_tool_bodies=True)
    assert "duplicated" in snapshot["rows"][0]["_tool_bodies"][0]["outputFailure"]


def test_chunk_size_summary_does_not_materialize_a_combined_body(tmp_path, monkeypatch):
    _, _, encoded = frames()
    rows = [native(0, "GENERIC", "[result-1234]",
                   tool_calls=[{"id": "call-1", "name": "tool", "args": {}}])]
    rows += [native(i + 1, text=frame, source="SYSTEM_SDK") for i, frame in enumerate(encoded)]
    def forbidden(*args, **kwargs):
        raise AssertionError("A summary must not join complete tool bodies")
    monkeypatch.setattr(agy, "_reconstruct", forbidden)
    snapshot, _, _ = read(tmp_path, rows)
    call = snapshot["rows"][0]["calls"][0]
    assert call["outputBytes"] == len(b"First\nsecond\r\n") and call["outputSource"] == "transcript-chunks"


def test_unknown_sdk_frame_stays_visible_without_becoming_human_prose(tmp_path):
    path, _, _, _ = files(tmp_path, [native(text="BEGIN TOOL RESULT DATA unknown\nVisible data", source="SYSTEM_SDK")])
    events, _, _, _ = agy.parse_antigravity_delta(path)
    assert events[0]["role"] == "system" and "Visible data" in events[0]["text"]


def test_combined_tool_body_limit_is_exact(tmp_path):
    snapshot, _, _ = read(tmp_path, [native(0, "GENERIC", "a" * agy.BODY_LIMIT,
                          tool_calls=[{"id": "call-1", "name": "tool", "args": {}}])],
                          include_tool_bodies=True)
    body = snapshot["rows"][0]["_tool_bodies"][0]
    assert body["bodyLimit"] is True and body["input"] is None and body["output"] is None


def test_tool_step_identity_and_line_digest(tmp_path):
    path, runs, brains, _ = files(tmp_path, [native(0, "GENERIC", "output")])
    step = agy.tool_step(EID, NATIVE, 0, runs_root=runs, brain_root=brains)
    assert step["recordSha256"] == agy.sha(path.read_bytes())
    assert step["uuid"] == str(uuid.uuid5(uuid.UUID(HOST), agy.canonical([NATIVE, 0])))


def test_manager_delta_uses_shared_decoder_and_unwrap(tmp_path):
    path, _, _, _ = files(tmp_path, [native(text="<USER_REQUEST>\nHello\n</USER_REQUEST>"
        "\n<ADDITIONAL_METADATA>\nNot user text\n</ADDITIONAL_METADATA>")])
    events, offset, _, reset = agy.parse_antigravity_delta(path)
    assert events[0]["text"] == "Hello" and events[0]["role"] == "user"
    assert offset == path.stat().st_size and not reset


def test_history_reads_while_cards_are_unpublished_and_host_refuses_forgotten(tmp_path):
    import oc_history
    path, runs, brains, _ = files(tmp_path, [
        native(text="Real human words"), native(1, text="Automated opener"),
        native(2, "PLANNER_RESPONSE", "A useful answer")])
    database = tmp_path / "host.sqlite3"
    receipt_db(database, [{"generation": 1, "native_session_id": NATIVE, "consumed": True,
                           "consumption_step": 1, "stamp": {"sender_kind": "script"},
                           "original": "Automated opener"}])
    def forbidden(*args, **kwargs):
        raise AssertionError("No host IPC is permitted, even for a forgotten execution")
    record = {"execution_id": EID, "native_session_id": NATIVE, "forgotten": {"pending": False}}
    reduced = oc_history.reduce_antigravity(forbidden, EID, record=record, host_db_path=database,
                                            runs_root=runs, brain_root=brains)
    assert [turn["text"] for turn in reduced.turns] == ["Real human words", "Automated opener", "A useful answer"]
    assert reduced.turns[1]["origin"] == "synthetic"
    witness = json.loads(reduced.witness)
    assert witness["files"][0]["prefix_sha256"] == agy.sha(path.read_bytes())
    assert "card" not in witness and "store" not in witness


def test_history_memory_l1_preserves_synthetic_exclusion(tmp_path):
    import oc_history
    from memory import l1_history, manager_turns, store
    path, runs, brains, _ = files(tmp_path, [native(text="My actual words"),
        native(1, text="Automated words"), native(2, "PLANNER_RESPONSE", "Manager answer")])
    database = tmp_path / "host.sqlite3"
    receipt_db(database, [{"generation": 1, "native_session_id": NATIVE, "consumed": True,
                           "consumption_step": 1, "stamp_sender_kind": "engine", "original": "Automated words"}])
    class Sources:
        def antigravity_reduce(self, record):
            return oc_history.reduce_antigravity(None, EID, record=record, host_db_path=database,
                                                 runs_root=runs, brain_root=brains)
    class Room:
        def sessions(self, **params):
            assert params == {"backend": "antigravity", "kind": "manager", "limit": 200, "cursor": None}
            return {"items": [{"id": EID, "role": "Manager", "created": 1797069600,
                               "recency": 1797069600, "title": "Manager-Session-999"}], "more": False}
    live = manager_turns.AntigravityLive(Sources(), room=Room())
    conversations = live.conversations()
    assert conversations[0].id == EID
    turns = live.turns(conversations[0])
    assert turns[1]["origin"] == "synthetic"
    index = store.open_index(tmp_path / "memory.sqlite3")
    try:
        docs = l1_history.live_turns(index, sessions=[], projects=tmp_path / "no-claude", agy=live,
                                     now_ms=agy.iso_to_ms("2026-12-12T10:01:00Z"))
        assert len(docs) == 1 and any("My actual words" in chunk["text"] for chunk in docs[0]["chunks"])
        assert "Automated words" not in json.dumps(docs)
    finally:
        index.close()


def test_cli_tool_bodies_use_adapter_without_host_ipc(tmp_path):
    from oc_claude_view import agy_events_to_messages
    snapshot, _, _ = read(tmp_path, [native(0, "GENERIC", "Exact output",
                          tool_calls=[{"id": "call-1", "name": "tool", "args": {"key": "value"}}])],
                          include_tool_bodies=True)
    projected = agy_events_to_messages(snapshot["rows"], include_tool_bodies=True)
    state = projected[0]["content"][0]["state"]
    assert state["input"] == {"key": "value"}
    assert state["content"] == [{"type": "text", "text": "Exact output"}]


def test_cli_body_limit_and_output_failure_are_explicit(tmp_path):
    from oc_claude_view import agy_events_to_messages
    snapshot, _, _ = read(tmp_path, [native(0, "GENERIC", "output",
                          tool_calls=[{"id": "call-1", "name": "tool", "args": {}}])],
                          include_tool_bodies=True)
    body = snapshot["rows"][0]["_tool_bodies"][0]
    body["bodyLimit"], body["outputFailure"] = True, "Retained original was reclaimed"
    state = agy_events_to_messages(snapshot["rows"], include_tool_bodies=True)[0]["content"][0]["state"]
    assert agy.BODY_LIMIT_MARKER in state["content"][0]["text"]
    assert "Retained original was reclaimed" in state["content"][0]["text"]
    body["bodyLimit"] = False
    state = agy_events_to_messages(snapshot["rows"], include_tool_bodies=True)[0]["content"][0]["state"]
    assert "[outputFailure:" in state["content"][0]["text"]


def test_settled_trim_host_verbs_are_deleted():
    from claude_headless import agy_reads, reader
    from claude_headless.host import Host
    from claude_headless.store import Store
    assert "export_original" not in agy_reads.OPERATIONS
    assert "export_original" not in reader.NEON_READER_OPERATIONS
    assert not hasattr(agy_reads, "export_original_page")
    assert not hasattr(Host, "reinstate_neon")
    assert not hasattr(Store, "agy_reinstate_page")
    assert not hasattr(Store, "agy_reinstate_commit")
    assert not hasattr(Store, "agy_reinstating")


def original_file(tmp_path, version):
    """Build the actual archived format, with no host bodies in format 2."""
    meta = {"execution_id": EID, "host_uuid": HOST, "native_session_id": NATIVE,
            "run_dir": "/old/run", "cwd": "/old/workspace", "labels": {"title": "Fixture"}}
    members = {f"run/{HOST}/generation-1/hooks.bin": b"Retained hooks\n",
               f"native/brain/{NATIVE}/note.txt": b"Retained native data\n"}
    if version == 2:
        members["agy-meta.json"] = json.dumps(meta).encode()
    else:
        members["agy-records.json"] = json.dumps([{"kind": "execution", "record_key": "", "body": meta}]).encode()
        members["agy-events.json"] = b"[]"
        members["agy-cut.json"] = b'{"records_version":1,"events_through":0}'
    key = "antigravity:" + EID
    manifest = {"format": "session-history-original", "format_version": version, "backend": "antigravity",
                "key": key, "id": EID, "witnesses": {key: {"kind": "antigravity-native"}},
                "files": [{"name": name, "source": "Fixture", "bytes": len(data), "sha256": agy.sha(data)}
                          for name, data in members.items()]}
    members["manifest.json"] = json.dumps(manifest).encode()
    path = tmp_path / ("antigravity-" + EID + ".tar.gz")
    with tarfile.open(path, "w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path, members, meta


@pytest.mark.parametrize("version", [1, 2])
def test_format_two_original_and_read_only_format_one_decode(tmp_path, version):
    import oc_history
    path, _, meta = original_file(tmp_path, version)
    before = path.read_bytes()
    original = oc_history.read_original(path)
    assert original["record"] == meta
    assert original["manifest"]["format_version"] == version
    if version == 2:
        assert original["records"] == original["events"] == []
        assert not {"agy-records.json", "agy-events.json", "agy-cut.json"} & original["members"].keys()
    else:
        assert original["records"][0]["kind"] == "execution"
    assert path.read_bytes() == before


@pytest.mark.parametrize("version", [1, 2])
def test_execution_restore_is_file_only_for_both_original_formats(tmp_path, version):
    import history_trim
    import oc_history
    path, members, _ = original_file(tmp_path, version)
    original = oc_history.read_original(path)
    class Host:
        def call(self, method, **params):
            if method == "health":
                return {"state_root": str(tmp_path / "restored"), "antigravity_operations": []}
            assert method == "antigravity" and params["operation"] == "state"
            return {"forgotten": {"pending": False}}  # Control status only, never a host body restore.
    sources = SimpleNamespace(antigravity_root=tmp_path / "restored-native")
    item = {"differences": [], "not_imported": []}
    assert history_trim.NeonTrim._restore_antigravity(original, sources, Host(), item) == []
    assert item["outcome"] == "restored"
    assert item["detail"] == ("readable, not resumable: native and run-folder files restored on disk; "
                              "host rows are not reinstated")
    target = tmp_path / "restored/antigravity" / HOST / "generation-1/hooks.bin"
    assert target.read_bytes() == members[f"run/{HOST}/generation-1/hooks.bin"]
    native = sources.antigravity_root / "brain" / NATIVE / "note.txt"
    assert native.read_bytes() == members[f"native/brain/{NATIVE}/note.txt"]
    target.write_bytes(b"Different retained bytes")
    item = {"differences": [], "not_imported": []}
    history_trim.NeonTrim._restore_antigravity(original, sources, Host(), item)
    assert item["outcome"] == "conflict" and target.read_bytes() == b"Different retained bytes"


def test_native_restore_owner_has_no_managed_execution_branch():
    import ast
    import inspect
    import textwrap
    import history_trim
    function = history_trim.NeonTrim._restore_managed
    assert "native_only" not in inspect.signature(function).parameters
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    calls = [call for call in ast.walk(tree) if isinstance(call, ast.Call)
             and isinstance(call.func, ast.Attribute) and call.func.attr == "call"]
    for call in calls:
        if call.args and isinstance(call.args[0], ast.Constant) and call.args[0].value == "health":
            continue
        assert call.args[0].value == "antigravity"
        assert next(keyword.value.value for keyword in call.keywords if keyword.arg == "operation") == "restore_native"


def observed_host(tmp_path, rows):
    """A real host source observation over scratch native files."""
    from claude_headless.agy_context import Transcript
    from claude_headless.store import Store
    path, runs, brains, directory = files(tmp_path, rows)
    store = Store(tmp_path / "host")
    record = {"execution_id": EID, "host_uuid": HOST, "native_session_id": NATIVE, "generation": 1,
              "run_dir": str(directory), "state": "ready", "owner": "owned", "context_epoch": 0}
    store.agy_put("execution", HOST, record)
    transcript = Transcript(store, record)
    payload = {"conversationId": NATIVE, "transcriptPath": str(path),
               "artifactDirectoryPath": str(brains / NATIVE)}
    source = transcript.observe(payload)
    assert source["prefix_ok"] is True and source["offset"] == path.stat().st_size
    return store, record, transcript, path


def test_phase_four_b_byte_index_has_no_body_or_legacy_record_keys(tmp_path):
    store, record, transcript, path = observed_host(tmp_path, [
        native(), native(1, "PLANNER_RESPONSE", "Answer", input_tokens=10, cache_read_tokens=20, output_tokens=3)])
    try:
        columns = {row[1] for row in store.db.execute("PRAGMA table_info(agy_event_order)")}
        assert {"host_uuid", "ord", "generation", "native_session_id", "step_index",
                "offset", "end", "type", "source", "status"} <= columns
        assert not {"body", "body_json", "text", "cursor", "record_key"} & columns
        raw = path.read_bytes()
        rows = store.db.execute("SELECT step_index,offset,end,type,source,status FROM agy_event_order ORDER BY ord").fetchall()
        assert len(rows) == 2
        for step, offset, end, kind, source, status in rows:
            original = json.loads(raw[offset:end])
            assert (step, kind, source, status) == tuple(original[key] for key in ("step_index", "type", "source", "status"))
    finally:
        store.db.close()


def test_phase_four_b_order_rebuild_and_sweep_use_only_byte_metadata(tmp_path):
    from claude_headless import agy_reads
    from claude_headless.agy_context import native_entries_range
    from claude_headless.store import agy_order_facts
    store, record, transcript, path = observed_host(tmp_path, [native(), native(1, "PLANNER_RESPONSE", "Answer")])
    try:
        statements = []
        store.db.set_trace_callback(statements.append)
        # An earlier source can arrive after an identity was first indexed.
        store.db.execute("UPDATE agy_event_order SET generation=2")
        with store.batch(defer_sync=True):
            for entry in native_entries_range(store, record):
                store._agy_order_put(HOST, entry["normalized"]["cursor"], agy_order_facts(entry))
        plan = agy_reads.order_plan(store.db, HOST)
        assert all(fact.generation == 1 for fact in plan["rows"])
        result = store.agy_order_rebuild(HOST, plan)
        for _ in range(10):
            if result != "building":
                break
            result = store.agy_order_rebuild(HOST)
        assert result == "flipped"
        while store.agy_order_sweep():
            pass
        epoch = agy_reads.order_state(store.db, HOST)[1]
        assert store.db.execute("SELECT COUNT(*) FROM agy_event_order WHERE epoch != ?", (epoch,)).fetchone()[0] == 0
        assert not any("kind='native'" in statement and statement.lstrip().upper().startswith("SELECT")
                       for statement in statements)
    finally:
        store.db.close()


def test_phase_four_b_invocation_cache_is_scalar_and_context_lookup_does_no_file_io(tmp_path, monkeypatch):
    from claude_headless import agy_context
    store, record, transcript, path = observed_host(tmp_path, [
        native(), native(1, "PLANNER_RESPONSE", "Private planner body", input_tokens=10, cache_read_tokens=20, output_tokens=3,
                         tool_calls=[{"id": "call-1", "name": "tool", "args": {"secret": "Not persisted here"}}])])
    try:
        source = store.agy_get("source", HOST, 1)
        cache = source["last_model_invocation_json"]
        assert "Private planner body" not in json.dumps(cache) and "Not persisted here" not in json.dumps(cache)
        def forbidden(*args, **kwargs):
            raise AssertionError("O(1) context metadata must not scan files or native bodies")
        monkeypatch.setattr(Path, "open", forbidden)
        monkeypatch.setattr(store, "agy_records", forbidden)
        latest = agy_context.latest_model_invocation(store, HOST, 1, native_session_id=NATIVE)
        assert latest["input_tokens"] == 10 and latest["cache_read_tokens"] == 20
        assert latest["normalized"]["content_texts"] == []
    finally:
        store.db.close()


def test_phase_four_b_schedule_and_turn_reply_refuse_tampered_source_bytes(tmp_path):
    from claude_headless import agy_reads
    from claude_headless.antigravity import _scan_schedule_prefix
    store, record, transcript, path = observed_host(tmp_path, [
        native(), native(1, "PLANNER_RESPONSE", "Verified answer",
                         tool_calls=[{"id": "schedule-1", "name": "schedule", "args": {}}])])
    try:
        mid = "99999999-2222-4333-8444-555555555555"
        store.agy_put("receipt", HOST, {"message_uuid": mid, "generation": 1, "native_session_id": NATIVE,
                                      "accepted_at": 1, "completed": True, "consumed": True, "responded": True,
                                      "consumption_step": 0, "status": "responded"}, mid)
        assert agy_reads.turn_reply_page(store.db, EID, mid)["text"] == "Verified answer"
        assert _scan_schedule_prefix(store.root / "host.sqlite3", HOST)["requests"] == {"1": 1}
        raw = path.read_bytes()
        path.write_bytes(raw.replace(b"Hello", b"Jello", 1))
        assert agy_reads.turn_reply_page(store.db, EID, mid)["text"] != "Verified answer"
        assert _scan_schedule_prefix(store.root / "host.sqlite3", HOST)["lost"] == [1]
    finally:
        store.db.close()


def test_phase_four_b_unhooked_result_ignores_a_stale_call_body_copy(tmp_path):
    from claude_headless.agy_context import native_rows_range
    from claude_headless.agy_delivery import Delivery
    store, record, transcript, path = observed_host(tmp_path, [
        native(), native(1, "GENERIC", "Verified native output"), native(2, "PLANNER_RESPONSE", "Answer")])
    try:
        class Binding(dict):
            def get(self, key, *args):
                if key == "native_update":
                    raise AssertionError("A proof may not read a duplicated ACP body")
                return super().get(key, *args)
        binding = Binding(tool_call_id="call-1", tool_name="mcp_workflowy_node",
                          native_step_index=1, native_update={"rawOutput": "Stale body"})
        delivery = Delivery(store, record)
        assert delivery.verify_without_post_hook(binding, native_rows_range(store, record), 1)
        result = store.agy_records("result", HOST)[0]
        assert Path(result["artifact_path"]).read_bytes() == b"Verified native output"
    finally:
        store.db.close()


def test_phase_four_b_v1_byte_index_migration_seeds_idle_scalar_cache_without_native_bodies(tmp_path):
    from claude_headless.agy_context import native_entries_range
    from claude_headless.store import Store
    store, record, transcript, path = observed_host(tmp_path, [
        native(), native(1, "PLANNER_RESPONSE", "Old retained answer",
                         input_tokens=10, cache_read_tokens=20, output_tokens=3)])
    root = store.root
    try:
        entries = native_entries_range(store, record)
        source = store.agy_get("source", HOST, 1)
        source.pop("last_model_invocation_json", None)
        store.agy_put("source", HOST, source, 1)
        store.db.execute("DELETE FROM agy_meta WHERE key='byte_order'")
        store.db.execute("DROP TABLE agy_event_order")
        store.db.execute("CREATE TABLE agy_event_order(host_uuid TEXT,epoch INTEGER,ord INTEGER,conversation INTEGER,"
                         "native_session_id TEXT,step_index INTEGER,generation INTEGER,cursor TEXT,record_key TEXT,"
                         "PRIMARY KEY(host_uuid,epoch,ord),UNIQUE(host_uuid,epoch,native_session_id,step_index))")
        for index, entry in enumerate(entries):
            cursor = entry["normalized"]["cursor"]
            store.db.execute("INSERT INTO agy_event_order VALUES (?,?,?,?,?,?,?,?,?)",
                             (HOST, 1, index, 0, NATIVE, entry["normalized"]["step_index"], 1, cursor, cursor))
        store.db.commit()
    finally:
        store.db.close()
    reopened = Store(root)
    try:
        source = reopened.agy_get("source", HOST, 1)
        assert source["last_model_invocation_json"]["input_tokens"] == 10
        assert source["last_model_invocation_json"]["normalized"]["content_texts"] == []
        assert not reopened.db.execute("SELECT 1 FROM sqlite_master WHERE name='agy_records'").fetchone()
        assert reopened.db.execute("SELECT COUNT(*) FROM agy_event_order WHERE type IS NOT NULL").fetchone()[0] == 2
    finally:
        reopened.db.close()


def legacy_controls(root, rows, *, dead_bytes=0):
    """A genuine v1 database, including its globally named receipt acceptance index."""
    root.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(root / "host.sqlite3") as db:
        db.execute("CREATE TABLE agy_records(kind TEXT NOT NULL,host_uuid TEXT NOT NULL,record_key TEXT NOT NULL,"
                   "body TEXT NOT NULL,PRIMARY KEY(kind,host_uuid,record_key))")
        db.execute("CREATE INDEX agy_receipts_by_acceptance ON agy_records("
                   "host_uuid,COALESCE(json_extract(body,'$.accepted_at'),0),record_key) WHERE kind='receipt'")
        db.execute("CREATE TABLE agy_versions(host_uuid TEXT PRIMARY KEY,version INTEGER NOT NULL,updated_at REAL,"
                   "program TEXT,socket TEXT,parent TEXT,records_version INTEGER NOT NULL DEFAULT 0)")
        db.execute("INSERT INTO agy_versions(host_uuid,version) VALUES (?,1)", (HOST,))
        for suffix, action in (("insert", "INSERT"), ("update", "UPDATE"), ("delete", "DELETE")):
            db.execute(f"CREATE TRIGGER agy_records_version_{suffix} AFTER {action} ON agy_records "
                       "BEGIN UPDATE agy_versions SET records_version=records_version+1; END")
        for kind, owner, key, body in rows:
            db.execute("INSERT INTO agy_records VALUES (?,?,?,?)",
                       (kind, owner, str(key), body if isinstance(body, str) else json.dumps(body)))
        for index in range(dead_bytes // 32768):
            db.execute("INSERT INTO agy_records VALUES ('native',?,?,?)", (HOST, str(index), "X" * 32768))


def transfer_rows():
    session = {"host_uuid": HOST, "execution_id": EID, "generation": 2, "state": "ready", "owner": "owned",
               "system_prompt": "Large immutable prompt " * 2500, "labels": {"kind": "quick"},
               "run_dir": "/scratch/generation-2", "role": "worker", "first_launched_at": 100}
    rows = [("execution", HOST, "", session),
            ("receipt", HOST, "send-1", {"message_uuid": "send-1", "generation": 1, "accepted_at": 1,
                "original": "Original exact words", "submitted": "Original exact words", "status": "written",
                "write_intent": True, "consumed": True, "completed": False}),
            ("source", HOST, "1", {"generation": 1, "native_session_id": NATIVE, "offset": 0, "prefix_ok": True,
                                  "last_model_invocation_json": {"input_tokens": 10}}),
            ("result", HOST, "result-1", {"result_id": "result-1", "generation": 1, "state": "delivered",
                "native_step_index": 4, "completion_cursor": 11, "tool_args": {"large": "Not retained"},
                "artifact_path": "/scratch/results/result-1/original.bin", "source_bytes": 20,
                "source_sha256": "a" * 64}),
            ("native", HOST, "broken", "This dead row is not even JSON"),
            ("call.native_update", HOST, "broken", "Nor is this dead row")]
    for kind in ("control", "hook", "hook_sha", "batch", "call"):
        body = {"generation": 2, "state": "prepared", "status": "pending"}
        if kind == "batch":
            body["callback"] = {"transcript": "Discard this callback"}
        if kind == "call":
            body["native_update"] = {"raw": "Discard native copy"}
        rows.extend([(kind, HOST, f"2:{kind}", body),
                     (kind, HOST, f"1:{kind}", {**body, "generation": 1})])
    return rows


@pytest.mark.parametrize("legacy", [True, False], ids=["first-v1-open", "fresh"])
def test_receipt_acceptance_index_serves_both_readers_on_first_open(tmp_path, monkeypatch, legacy):
    """No reopen may repair the index before either actual indexed reader is exercised."""
    import ast
    import inspect
    import textwrap
    from claude_headless import agy_reads
    from claude_headless.antigravity import Native
    from claude_headless.store import Store
    root = tmp_path / "host"
    if legacy:
        legacy_controls(root, transfer_rows())
    original, statements = sqlite3.connect, []
    def connect(*args, **kwargs):
        db = original(*args, **kwargs)
        db.set_trace_callback(statements.append)
        return db
    monkeypatch.setattr(sqlite3, "connect", connect)
    store = Store(root)
    try:
        if not legacy:
            store.agy_put("execution", HOST, {"host_uuid": HOST, "execution_id": EID, "state": "ready"})
            store.agy_put("receipt", HOST, {"message_uuid": "send-1", "generation": 1, "accepted_at": 1,
                                          "original": "Exact input", "completed": False}, "send-1")
        assert tuple(store.db.execute(
            "SELECT type,name,tbl_name FROM sqlite_master WHERE name='agy_receipts_by_acceptance'").fetchone()) == (
                "index", "agy_receipts_by_acceptance", "agy_sends")
        assert [row["name"] for row in store.db.execute(
            "PRAGMA index_info(agy_receipts_by_acceptance)")] == ["host_uuid", "accepted_at", "message_uuid"]
        page = agy_reads.inputs_page(store.db, EID)
        assert page["complete"] and [row["id"] for row in page["inputs"]] == ["send-1"]
        tree = ast.parse(textwrap.dedent(inspect.getsource(Native.reconcile_receipts)))
        queries = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                   and isinstance(node.value, str) and node.value.startswith(
                       "SELECT message_uuid FROM agy_sends INDEXED BY agy_receipts_by_acceptance")]
        assert len(queries) == 1
        assert [row[0] for row in store.db.execute(queries[0], (HOST, 1))] == ["send-1"]
        if legacy:
            drop = statements.index("DROP TABLE agy_records")
            create = next(index for index, sql in enumerate(statements)
                          if sql.startswith("CREATE INDEX IF NOT EXISTS agy_receipts_by_acceptance"))
            begin = max(index for index, sql in enumerate(statements[:drop]) if sql == "BEGIN")
            commit = next(index for index in range(drop + 1, len(statements)) if statements[index] == "COMMIT")
            assert begin < drop < create < commit
    finally:
        store.db.close()
    # Idempotence is a separate assertion, never a prerequisite for the first-open checks above.
    reopened = Store(root)
    try:
        assert reopened.db.execute(
            "SELECT tbl_name FROM sqlite_master WHERE name='agy_receipts_by_acceptance'").fetchone()[0] == "agy_sends"
    finally:
        reopened.db.close()


def test_phase_four_c_atomic_transfer_only_control_kinds_and_direct_drop(tmp_path, monkeypatch):
    from claude_headless.store import Store
    root = tmp_path / "legacy"
    legacy_controls(root, transfer_rows())
    original_connect, statements = sqlite3.connect, []
    def connect(*args, **kwargs):
        db = original_connect(*args, **kwargs)
        db.set_trace_callback(statements.append)
        return db
    monkeypatch.setattr(sqlite3, "connect", connect)
    store = Store(root)
    try:
        tables = {row[0] for row in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "agy_records" not in tables
        for table in ("agy_sessions", "agy_sends", "agy_sources", "agy_delivery"):
            assert store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1
        assert store.db.execute("SELECT COUNT(*) FROM agy_live").fetchone()[0] == 5
        assert {row[0] for row in store.db.execute("SELECT DISTINCT generation FROM agy_live")} == {2}
        assert not store.db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'agy_records_version_%'").fetchall()
        for table in ("agy_sessions", "agy_sends", "agy_sources", "agy_delivery", "agy_live"):
            raw = "\n".join(str(tuple(row)) for row in store.db.execute(f"SELECT * FROM {table}"))
            assert "Large immutable prompt" not in raw
        assert "tool_args" not in store.agy_get("result", HOST, "result-1")
        assert store.agy_get("result", HOST, "result-1")["tool_args_sha256"] == agy.sha(
            agy.canonical({"large": "Not retained"}).encode())
        assert "callback" not in store.agy_get("batch", HOST, "2:batch")
        assert "native_update" not in store.agy_get("call", HOST, "2:call")
        assert store.agy_get("result", HOST, "result-1")["completion_cursor"] == 11
        drop = next(index for index, sql in enumerate(statements) if sql == "DROP TABLE agy_records")
        begin = max(index for index, sql in enumerate(statements[:drop]) if sql == "BEGIN")
        assert "COMMIT" not in statements[begin:drop]
        assert any(sql.startswith("SELECT COUNT(*) FROM agy_sends") for sql in statements[begin:drop])
        assert not any("FROM agy_records WHERE kind='native'" in sql for sql in statements)
        assert not any("FROM agy_records WHERE kind='call.native_update'" in sql for sql in statements)
    finally:
        store.db.close()


def test_phase_four_c_transfer_keeps_only_an_existing_open_active_generation(tmp_path):
    from claude_headless.store import Store
    root = tmp_path / "legacy"
    rows = [("execution", HOST, "", {"host_uuid": HOST, "generation": 2, "state": "ready", "owner": "owned"}),
            ("execution", NATIVE, "", {"host_uuid": NATIVE, "generation": 1, "state": "closed", "owner": "gone"}),
            ("hook_sha", HOST, "1:prior", {"callback_id": "old"}),
            ("hook_sha", HOST, "2:current", {"callback_id": "current"}),
            ("call", NATIVE, "closed", {"generation": 1, "native_update": {"dead": True}}),
            ("hook", "orphan", "missing", {"generation": 1})]
    legacy_controls(root, rows)
    store = Store(root)
    try:
        assert [(row[0], row[1], row[2]) for row in store.db.execute(
            "SELECT host_uuid,generation,record_key FROM agy_live")] == [(HOST, 2, "2:current")]
    finally:
        store.db.close()


@pytest.mark.parametrize("legacy,canonical", [
    ("setup failed", "setup_failed"), ("closing failed start", "closing_failed_start"),
    ("observer gap", "observer_gap"), ("unknown native boundary", "unknown_native_boundary")])
def test_phase_four_c_legacy_states_normalize_into_strict_typed_checks(tmp_path, legacy, canonical):
    from claude_headless.store import Store
    root = tmp_path / "legacy"
    legacy_controls(root, [("execution", HOST, "", {"host_uuid": HOST, "execution_id": EID, "state": legacy})])
    store = Store(root)
    try:
        assert store.agy_get("execution", HOST)["state"] == canonical
        assert store.db.execute("SELECT state FROM agy_sessions").fetchone()[0] == canonical
        with pytest.raises(sqlite3.IntegrityError):
            store.db.execute("UPDATE agy_sessions SET state=?", (legacy,))
        store.db.rollback()
        sql = "\n".join(row[0] for row in store.db.execute(
            "SELECT sql FROM sqlite_master WHERE name LIKE 'agy_%' AND sql IS NOT NULL"))
        assert "json_extract" not in sql
        assert "state IN ('closing','setup_failed')" in sql
    finally:
        store.db.close()


def test_phase_four_c_count_mismatch_rolls_back_transfer_and_keeps_v1(tmp_path, monkeypatch):
    from claude_headless.store import Store
    root = tmp_path / "legacy"
    legacy_controls(root, transfer_rows())
    original = Store._agy_insert
    def lose_receipt(self, item):
        if item.kind != "receipt":
            original(self, item)
    monkeypatch.setattr(Store, "_agy_insert", lose_receipt)
    with pytest.raises(ValueError, match="count mismatch for receipt"):
        Store(root)
    with sqlite3.connect(root / "host.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM agy_records").fetchone()[0] == len(transfer_rows())
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='agy_sessions'").fetchone()
        assert len(db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'agy_records_version_%'").fetchall()) == 3


def test_phase_four_c_failure_at_drop_rolls_back_every_transferred_control(tmp_path, monkeypatch):
    from claude_headless.store import Store
    root = tmp_path / "legacy"
    legacy_controls(root, transfer_rows())
    original = sqlite3.connect
    def connect(*args, **kwargs):
        db = original(*args, **kwargs)
        db.set_authorizer(lambda action, name, *_: sqlite3.SQLITE_DENY
                          if action == sqlite3.SQLITE_DROP_TABLE and name == "agy_records" else sqlite3.SQLITE_OK)
        return db
    monkeypatch.setattr(sqlite3, "connect", connect)
    with pytest.raises(sqlite3.DatabaseError):
        Store(root)
    with original(root / "host.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM agy_records").fetchone()[0] == len(transfer_rows())
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='agy_sessions'").fetchone()
        assert len(db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'agy_records_version_%'").fetchall()) == 3


@pytest.mark.parametrize("distinct", [False, True])
def test_phase_four_c_exact_send_ipc_rehydration_and_all_desk_flags(tmp_path, distinct):
    from claude_headless import agy_reads
    from claude_headless.store import Store
    store = Store(tmp_path / "host")
    original = "Exact $ words\nUnicode: café 😃\r\n"
    submitted = original + " changed" if distinct else original
    body = {"message_uuid": "send-1", "generation": 1, "accepted_at": 1, "status": "cancelled",
            "original": original, "submitted": submitted, "write_intent": True, "withheld": True,
            "acknowledged": True, "delivered": True, "started": True, "completed": True,
            "admitted": True, "written": True, "possible_write": True, "responded": True,
            "consumed": True, "consumption_unknown": False, "stamp": {"sender_kind": "desk"}}
    try:
        store.agy_put("receipt", HOST, body, "send-1")
        raw = store.db.execute("SELECT original,submitted,body_sha256,body_json FROM agy_sends").fetchone()
        assert raw["original"] == original
        assert raw["submitted"] == (submitted if distinct else None)
        assert original not in raw["body_json"] and submitted not in raw["body_json"]
        result = agy_reads.answer(store.db, "receipt", execution_id=EID, message_uuid="send-1")
        assert result == {**body, "body_sha256": hashlib.sha256(original.encode()).hexdigest()}
        assert store.agy_records("receipt", HOST) == [result]
        before = store.commit_seq, store.agy_version(), store.agy_records_version(HOST)
        store.agy_put("receipt", HOST, result, "send-1")
        assert (store.commit_seq, store.agy_version(), store.agy_records_version(HOST)) == before
    finally:
        store.db.close()


@pytest.mark.parametrize("flag,expected", [
    (None, "absent"), ("acknowledged", "accepted"), ("delivered", "accepted"),
    ("started", "accepted"), ("completed", "accepted")])
def test_phase_four_c_each_desk_acceptance_flag_survives_the_receipt_boundary(tmp_path, monkeypatch, flag, expected):
    import oc_claude
    from engine.seats.batch import _host_receipt
    from claude_headless import agy_reads
    from claude_headless.store import Store
    store = Store(tmp_path / "host")
    body = {"message_uuid": "send", "original": "Exact Desk offer", "submitted": "Exact Desk offer",
            "generation": 1, "status": "withheld", "withheld": True}
    if flag:
        body[flag] = True
    try:
        store.agy_put("receipt", HOST, body, "send")
        class Host:
            def call(self, method, **params):
                assert method == "receipt" and params.pop("wait") is False
                return agy_reads.answer(store.db, "receipt", **params)
        monkeypatch.setattr(oc_claude, "connect", lambda **kwargs: Host())
        assert _host_receipt(EID, "send") == expected
    finally:
        store.db.close()


def test_phase_four_c_prompt_is_an_immutable_file_not_a_per_frame_sqlite_copy(tmp_path):
    from claude_headless.antigravity import system_prompt_for
    from claude_headless.store import Store
    run = tmp_path / "antigravity" / HOST / "generation-1"
    run.mkdir(parents=True)
    prompt = "Immutable prompt words " * 3000
    (run / "system-prompt.txt").write_text(prompt, encoding="utf-8")
    store = Store(tmp_path / "host")
    record = {"execution_id": EID, "host_uuid": HOST, "generation": 1, "state": "ready",
              "owner": "owned", "run_dir": str(run), "system_prompt": prompt}
    try:
        store.agy_put("execution", HOST, record)
        persisted = store.agy_get("execution", HOST)
        assert "system_prompt" not in persisted and system_prompt_for(persisted) == prompt
        for index in range(3):
            store.agy_put("execution", HOST, {**persisted, "stdout_offset": index})
        body = store.db.execute("SELECT body_json FROM agy_sessions").fetchone()[0]
        assert len(body) < 2000 and "Immutable prompt words" not in body
    finally:
        store.db.close()


def test_phase_four_c_argument_digest_preserves_existing_json_value_equality():
    from claude_headless.agy_control import argument_digest
    assert argument_digest({"limit": 1, "nested": [False, 2.0]}) == argument_digest(
        {"nested": [0.0, 2], "limit": True})
    assert argument_digest({"limit": 1}) != argument_digest({"limit": 2})
    assert argument_digest([]) != argument_digest({})


def test_phase_four_c_synthetic_attribution_does_not_refuse_a_forgotten_session(tmp_path, monkeypatch):
    from claude_headless import agy_reads
    from claude_headless.store import Store
    store = Store(tmp_path / "host")
    try:
        store.agy_put("execution", HOST, {"host_uuid": HOST, "state": "closed", "owner": "gone",
                                        "generation": 2, "forgotten": {"pending": False}})
        store.agy_put("receipt", HOST, {"generation": 2, "original": "Engine input",
            "native_session_id": NATIVE, "consumed": True, "consumption_step": 1,
            "stamp": {"sender_kind": "engine"}}, "send")
        def forbidden(*args, **kwargs):
            raise AssertionError("Native attribution may not enter a host forgotten-session refusal")
        monkeypatch.setattr(agy_reads, "refuse_forgotten", forbidden)
        assert agy.read_synthetic_steps(store.root / "host.sqlite3", HOST)["steps"] == {(NATIVE, 1)}
    finally:
        store.db.close()


def test_phase_four_c_all_named_sql_consumers_have_no_runtime_body_table_fallback():
    import ast
    import inspect
    import re
    import oc_vitals
    from claude_headless import agy_reads, reader
    from claude_headless.store import Store
    root = Path(__file__).resolve().parents[1]
    paths = [
        "scripts/adapters/agy_transcript.py", "scripts/oc_usage_neon.py",
        "scripts/claude_headless/agy_reads.py", "scripts/claude_headless/agy_shadow.py",
        "scripts/claude_headless/agy_observer_worker.py", "scripts/claude_headless/agy_lifecycle.py",
        "scripts/claude_headless/agy_delivery.py", "scripts/claude_headless/antigravity.py",
        "scripts/oc_telemetry.py", "scripts/engine/mark/migrate.py", "transcription-pane/server.py",
        "scripts/lifecycle_probes/neon_read_load.py", "scripts/lifecycle_probes/neon_probe.py",
        "scripts/lifecycle_probes/claude_probe.py",
    ]
    pattern = re.compile(r"\b(?:FROM|JOIN|UPDATE|INTO)\s+agy_records\b", re.IGNORECASE)
    for relative in paths:
        tree = ast.parse((root / relative).read_text(encoding="utf-8"))
        assert not [(node.lineno, node.value) for node in ast.walk(tree)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and pattern.search(node.value)], relative
    assert "agy_sources" in inspect.getsource(Store.agy_order_schema)
    assert "agy_records" not in inspect.getsource(Store.agy_order_schema)
    assert not {"events", "tool_step"} & set(agy_reads.OPERATIONS)
    assert not {"events", "tool_step"} & set(reader.NEON_READER_OPERATIONS)
    assert not {"antigravity.events", "antigravity.tool_step"} & oc_vitals.STORED_NEON_READ_OPS
    for name in ("events_page", "tool_step_read", "_step_evidence", "_step_call", "_event_row"):
        assert not hasattr(agy_reads, name)


def test_phase_four_c_typed_json_boolean_and_live_kind_checks_are_enforced(tmp_path):
    from claude_headless.store import Store
    store = Store(tmp_path / "host")
    try:
        store.agy_put("execution", HOST, {"host_uuid": HOST, "generation": 1, "state": "ready"})
        for kind, key in (("receipt", "send"), ("source", "1"), ("result", "result"), ("call", "call")):
            store.agy_put(kind, HOST, {"generation": 1}, key)
        for table in ("agy_sessions", "agy_sends", "agy_sources", "agy_delivery", "agy_live"):
            with pytest.raises(sqlite3.IntegrityError):
                store.db.execute(f"UPDATE {table} SET body_json='not JSON'")
            store.db.rollback()
        for table, column in (("agy_sessions", "forgotten"), ("agy_sends", "write_intent"),
                              ("agy_sends", "consumed"), ("agy_sends", "completed")):
            with pytest.raises(sqlite3.IntegrityError):
                store.db.execute(f"UPDATE {table} SET {column}=2")
            store.db.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            store.db.execute("UPDATE agy_sources SET last_model_invocation_json='not JSON'")
        store.db.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            store.db.execute("UPDATE agy_live SET kind='native'")
        store.db.rollback()
    finally:
        store.db.close()


def test_phase_four_c_zero_commit_noop_and_plus_k_versions_without_triggers(tmp_path):
    from claude_headless import agy_control
    from claude_headless.store import Store
    store = Store(tmp_path / "host")
    try:
        items = [agy_control.encode("execution", sid, "", {"host_uuid": sid, "state": "ready", "generation": 1})
                 for sid in (HOST, NATIVE)]
        before = store.commit_seq, store.agy_version()
        assert store.agy_put_encoded(items) == 2
        assert store.commit_seq == before[0] + 1 and store.agy_version() == before[1] + 2
        assert [store.agy_records_version(sid) for sid in (HOST, NATIVE)] == [1, 1]
        committed = store.commit_seq, store.agy_version()
        assert store.agy_put_encoded(items) == 0
        assert (store.commit_seq, store.agy_version()) == committed
        changed = agy_control.encode("execution", HOST, "", {"host_uuid": HOST, "state": "closing", "generation": 1})
        assert store.agy_put_encoded([changed, items[0]]) == 2
        assert store.agy_records_version(HOST) == 3
        assert store.agy_get("execution", HOST)["state"] == "ready"
    finally:
        store.db.close()


@pytest.mark.parametrize("kind,key,column", [
    ("execution", "", "first_launched_at"), ("receipt", "send", "accepted_at")])
@pytest.mark.parametrize("timestamp", [10, 10.25])
def test_phase_four_c_real_affinity_preserves_zero_commit_noops(tmp_path, kind, key, column, timestamp):
    """The codec comparison must match SQLite REAL affinity, including integer input timestamps."""
    from claude_headless import agy_control
    from claude_headless.store import Store
    store = Store(tmp_path / "host")
    try:
        body = {"host_uuid": HOST, "generation": 1, "state": "ready", column: timestamp}
        if kind == "receipt":
            body = {"message_uuid": key, "generation": 1, "original": "Exact Send", column: timestamp}
        store.agy_put(kind, HOST, body, key)
        before = store.commit_seq, store.agy_version(), store.agy_records_version(HOST)
        assert store.agy_put(kind, HOST, dict(body), key) == 0
        prepared = agy_control.encode(kind, HOST, key, body, generation=1)
        assert store.agy_put_encoded([prepared]) == 0
        assert (store.commit_seq, store.agy_version(), store.agy_records_version(HOST)) == before
        assert store.agy_get(kind, HOST, key)[column] == timestamp
    finally:
        store.db.close()


def test_phase_four_c_live_generation_exit_wipe_and_forget_ownership(tmp_path):
    from claude_headless.store import Store, NEON_FORGET_TABLES
    store = Store(tmp_path / "host")
    record = {"execution_id": EID, "host_uuid": HOST, "generation": 1, "state": "ready", "owner": "owned"}
    try:
        store.agy_put("execution", HOST, record)
        for kind in ("control", "hook", "hook_sha", "batch", "call"):
            store.agy_put(kind, HOST, {"generation": 1, "native_update": {"body": "Never copied"},
                                      "callback": {"body": "Never copied"}}, f"1:{kind}")
        assert store.db.execute("SELECT COUNT(*) FROM agy_live").fetchone()[0] == 5
        store.agy_put("execution", HOST, {**record, "owner": "gone", "state": "closed"})
        assert store.db.execute("SELECT COUNT(*) FROM agy_live").fetchone()[0] == 0
        store.agy_put("call", HOST, {"generation": 1}, "late")
        assert store.db.execute("SELECT COUNT(*) FROM agy_live").fetchone()[0] == 0
        store.agy_put("execution", HOST, {**record, "generation": 2})
        store.agy_put("call", HOST, {"generation": 2}, "active")
        assert store.db.execute("SELECT COUNT(*) FROM agy_live").fetchone()[0] == 1
        store.agy_put("execution", HOST, {**record, "generation": 3})
        assert store.db.execute("SELECT COUNT(*) FROM agy_live").fetchone()[0] == 0
        assert NEON_FORGET_TABLES == ("agy_sends", "agy_sources", "agy_delivery", "agy_live",
                                     "agy_events", "agy_event_order")
        assert store.agy_get("execution", HOST) and store.agy_records_version(HOST) > 0
    finally:
        store.db.close()


def test_phase_four_c_send_ttl_is_thirty_days_after_close_not_admission(tmp_path):
    from claude_headless.store import Store
    store = Store(tmp_path / "host")
    day, now = 86400, 100 * 86400
    cases = [(HOST, now - 30 * day, "gone"), (NATIVE, now - 29 * day, "gone"),
             ("99999999-2222-4333-8444-555555555555", now - 50 * day, "owned")]
    try:
        for sid, closed, owner in cases:
            store.agy_put("execution", sid, {"host_uuid": sid, "generation": 1, "owner": owner,
                "state": "closed" if owner == "gone" else "ready", "close": {"closed_at": closed}})
            store.agy_put("receipt", sid, {"generation": 1, "accepted_at": 1, "original": "Retained Send"}, "send")
        for _ in range(4):
            store.expire_control_step(now)
        assert store.agy_get("receipt", HOST, "send") is None
        assert store.agy_get("receipt", NATIVE, "send") is not None
        assert store.agy_get("receipt", cases[2][0], "send") is not None
        assert store.agy_get("execution", HOST) is not None
    finally:
        store.db.close()


def test_phase_four_c_guarded_compact_store_vacuums_a_post_transfer_scratch_database(tmp_path, monkeypatch):
    from claude_headless import restart_state
    from test_claude_working_store_compaction import _make_guarded_harness, _invoke_guarded
    h = _make_guarded_harness(tmp_path, monkeypatch, "neon-control")
    path = Path(h.state_root) / "host.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE agy_records(kind TEXT,host_uuid TEXT,record_key TEXT,body TEXT)")
        db.executemany("INSERT INTO agy_records VALUES ('native',?,?,?)",
                       [(HOST, str(index), "Dead body " * 4000) for index in range(64)])
    with restart_state.journal(h.state_root) as owner:
        assert not owner.store.db.execute("SELECT 1 FROM sqlite_master WHERE name='agy_records'").fetchone()
        owner.store.agy_put("receipt", HOST, {"generation": 1, "original": "One compact Send",
                                            "submitted": "One compact Send"}, "send")
        owner.store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert owner.store.db.execute("PRAGMA freelist_count").fetchone()[0] > 0
        before = path.stat().st_size
    result = _invoke_guarded(h, compact_store=True)
    assert result["request"]["compact_store"] is True
    assert result["service"]["state"] == "ready" and result["requested_transition"] == "succeeded"
    compact = result["compaction"]
    assert compact["state"] == "completed" and compact["host"]["after"]["integrity_ok"]
    assert compact["host"]["after"]["db_bytes"] < before
    with restart_state.journal(h.state_root) as owner:
        assert not owner.store.db.execute("SELECT 1 FROM sqlite_master WHERE name='agy_records'").fetchone()
        assert owner.store.agy_get("receipt", HOST, "send")["submitted"] == "One compact Send"
