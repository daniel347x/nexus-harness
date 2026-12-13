"""Scratch smoke coverage for the Phase 4c lifecycle-probe cutovers (no live probe, no live host).

The probes read the five typed Neon control tables and project native conversation through the shared
source-verified on-disk adapter; the retired ``agy_records`` body table and the deleted host ``events``
operation play no part. Every database here is scratch and every read is mode=ro.
"""
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

import lifecycle_probes.neon_probe as probe
import lifecycle_probes.neon_read_load as load_probe
from claude_headless import agy_control
import test_oc_telemetry_agy as A

TAIL = 65536
HOST = "6c50ccaa-ed05-4d9c-a81c-c4bb22493693"
NATIVE = "nat-smoke"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def host_db(tmp_path):
    path = tmp_path / "host.sqlite3"
    con = sqlite3.connect(path)
    con.executescript(A.CONTROL_SCHEMA)
    return con


def insert(con, kind, host, key, body, generation=None):
    """One typed control row through the production codec (the real column packing)."""
    item = agy_control.encode(kind, host, key, body, generation=generation)
    columns = agy_control.COLUMNS[kind]
    con.execute(f"INSERT OR REPLACE INTO {agy_control.TABLES[kind]} ({','.join(columns)}) "
                f"VALUES ({','.join('?' for _ in columns)})", [item.cols[column] for column in columns])
    return item


def transcript_fixture(tmp_path):
    """A complete-line native transcript and the typed source row that witnesses its committed prefix."""
    raw = b"".join(json.dumps(row).encode() + b"\n" for row in (
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
         "content": "<USER_REQUEST>\nhello\n</USER_REQUEST>", "created_at": "2026-12-12T00:00:00Z"},
        {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE",
         "content": "world", "created_at": "2026-12-12T00:00:02Z"},
        {"step_index": 3, "type": "SYSTEM_MESSAGE", "source": "SYSTEM", "status": "DONE",
         "content": "a system message", "created_at": "2026-12-12T00:00:03Z"},
    ))
    path = tmp_path / "brain" / NATIVE / ".system_generated/logs/transcript_full.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    stat = path.stat()
    source = {"generation": 1, "native_session_id": NATIVE, "path": str(path), "offset": len(raw),
              "prefix_sha256": sha(raw), "tail_sha256": sha(raw[-TAIL:]),
              "file_identity": [stat.st_dev, stat.st_ino]}
    return raw, path, source


def test_execution_rows_reads_only_the_five_typed_controls(tmp_path, monkeypatch):
    con = host_db(tmp_path)
    record = {**A.execution(HOST), "generation": 1, "native_session_id": NATIVE, "run_dir": str(tmp_path / "run")}
    insert(con, "execution", HOST, "", record)
    insert(con, "receipt", HOST, "mid-1", {"message_uuid": "mid-1", "generation": 1, "accepted_at": 1.0,
                                           "status": "responded", "original": "hello", "responded": True})
    _raw, _path, source = transcript_fixture(tmp_path)
    insert(con, "source", HOST, 1, source)
    insert(con, "result", HOST, "result-1", {"generation": 1})
    insert(con, "call", HOST, "call-1", {"generation": 1})
    con.commit()
    con.close()
    monkeypatch.setattr(probe, "STATE", tmp_path)
    selected, counts = probe.execution_rows("agy-" + HOST)
    assert set(counts) == {"execution", "receipt", "source", "call", "result"}
    assert {kind: row["rows"] for kind, row in counts.items()} == {
        "execution": 1, "receipt": 1, "source": 1, "call": 1, "result": 1}
    assert selected["run_dir"] == str(tmp_path / "run")
    assert selected["native_session_id"] == NATIVE
    assert selected["receipts"][0]["message_uuid"] == "mid-1"
    assert selected["receipts"][0]["status"] == "responded"


def test_native_projection_reads_the_verified_transcript(tmp_path, monkeypatch):
    con = host_db(tmp_path)
    _raw, _path, source = transcript_fixture(tmp_path)
    insert(con, "source", HOST, 1, source)
    con.commit()
    con.close()
    record = {"host_uuid": HOST, "generation": 1, "native_session_id": NATIVE}
    entries = load_probe.native_entries(tmp_path / "host.sqlite3", record)
    assert [entry["normalized"]["step_index"] for entry in entries] == [0, 2, 3]
    assert entries[1]["normalized"]["content_texts"] == ["world"]
    monkeypatch.setattr(probe, "STATE", tmp_path)
    assert [entry["normalized"]["step_index"] for entry in probe.native_entries("agy-" + HOST, record)] == [0, 2, 3]


def test_populate_makes_copied_typed_executions_inert(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    con = sqlite3.connect(source / "host.sqlite3")
    con.executescript(A.CONTROL_SCHEMA)
    insert(con, "execution", HOST, "", {**A.execution(HOST), "generation": 1,
                                        "run_dir": str(tmp_path / "live-run"), "pid": 4242,
                                        "process_witness": {"pid": 4242}, "channels": {"wire": "live"}})
    con.commit()
    con.close()
    copied = load_probe.populate(source / "host.sqlite3", tmp_path / "scratch")
    assert copied["tables"]["agy_sessions"] == 1
    assert copied["executions_made_inert"] == 1
    with sqlite3.connect(tmp_path / "scratch" / "host.sqlite3") as db:
        row = db.execute("SELECT * FROM agy_sessions").fetchone()
    record = agy_control.decode("execution", row)
    assert record["run_dir"] == str(tmp_path / "scratch" / "inert-runs") + "/" + HOST
    assert record["pid"] is None and record["process_witness"] is None and record["channels"] is None


class FakeHost:
    def __init__(self):
        self.asked = []

    def ask(self, kind, method, timeout=300, **params):
        self.asked.append({"kind": kind, "method": method, "op": params.get("operation"), "params": params})
        return True, {}


def test_app_reader_pairs_state_with_the_native_projection(tmp_path, monkeypatch):
    load = load_probe.Load(None, FakeHost(), tmp_path, {}, load_probe.Recorder())
    ticks = [True, False]
    monkeypatch.setattr(load, "due", lambda *args, **kwargs: ticks.pop(0) if ticks else False)
    reads = []
    monkeypatch.setattr(load, "native_read", lambda eid, tally=None: reads.append(eid))
    load.app_reader("agy-" + HOST, 0.0)
    assert [(row["op"], row["params"].get("execution_id")) for row in load.host.asked] == [
        ("state", "agy-" + HOST), ("state", "agy-" + HOST)]
    assert reads == ["agy-" + HOST]


def test_drain_reads_native_then_inputs_without_page_parameters(tmp_path, monkeypatch):
    load = load_probe.Load(None, FakeHost(), tmp_path, {}, load_probe.Recorder())
    reads = []
    monkeypatch.setattr(load, "native_read", lambda eid, tally=None: reads.append(eid))
    tally = {}
    load.drain("history", "agy-" + HOST, tally)
    assert reads == ["agy-" + HOST]
    (asked,) = load.host.asked
    assert asked["op"] == "inputs" and asked["params"] == {"operation": "inputs", "execution_id": "agy-" + HOST}
    assert tally == {"pages": 1}
