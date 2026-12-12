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
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE agy_records(kind TEXT, host_uuid TEXT, body TEXT, record_key TEXT DEFAULT '')")
    db.executemany("INSERT INTO agy_records(kind,host_uuid,body) VALUES ('receipt',?,?)",
                   [(HOST, json.dumps(row)) for row in rows])
    db.commit()
    db.close()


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
    with sqlite3.connect(database) as db:
        db.executemany("INSERT INTO agy_records(kind,host_uuid,record_key,body) VALUES ('source',?,?,?)",
                       [(HOST, str(gen), json.dumps({"native_session_id": native}))
                        for gen, native in ((1, NATIVE), (2, other))])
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
        store.db.execute("UPDATE agy_records SET body=? WHERE kind='native'", ('{"dead":"Do not read or migrate"}',))
        store.db.commit()
    finally:
        store.db.close()
    reopened = Store(root)
    try:
        source = reopened.agy_get("source", HOST, 1)
        assert source["last_model_invocation_json"]["input_tokens"] == 10
        assert source["last_model_invocation_json"]["normalized"]["content_texts"] == []
        assert reopened.db.execute("SELECT COUNT(*) FROM agy_records WHERE kind='native' AND body=?",
                                   ('{"dead":"Do not read or migrate"}',)).fetchone()[0] == 2
        assert reopened.db.execute("SELECT COUNT(*) FROM agy_event_order WHERE type IS NOT NULL").fetchone()[0] == 2
    finally:
        reopened.db.close()
