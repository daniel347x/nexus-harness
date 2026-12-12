"""Targeted tests for Manager App v2: schema, delta tailing, compaction, LRU reader, tool fetch, pruning, HTTP."""
from __future__ import annotations

import concurrent.futures
import gzip
import http.client
import json
import sqlite3
import sys
import threading
import time
import zlib
from pathlib import Path

import pytest

V2_DIR = Path(__file__).resolve().parents[1]
if str(V2_DIR) not in sys.path:
    sys.path.insert(0, str(V2_DIR))

import db as v2db
import reader as v2reader
import server as v2server
import tool_fetch
import updater as v2updater


def _make_opencode_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE session_v2 (
          id TEXT PRIMARY KEY, parent_id TEXT, title TEXT, agent TEXT, model TEXT,
          time_created INTEGER, time_updated INTEGER, time_busy INTEGER, time_idle INTEGER, time_archived INTEGER
        );
        CREATE TABLE session_message (
          id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER,
          time_created INTEGER, time_updated INTEGER, data TEXT
        );
        CREATE TABLE session_part (
          message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT, call_id TEXT,
          time_created INTEGER, time_updated INTEGER, data TEXT,
          PRIMARY KEY (message_id, ordinal)
        );
        CREATE INDEX session_part_session_message_idx ON session_part(session_id, message_id, ordinal);
        """
    )
    con.commit()
    return con


def test_schema_three_tables_only_and_thinking_compression(tmp_path):
    db_path = tmp_path / "v2.sqlite3"
    conn = v2db.open_rw(db_path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert tables == {"sessions", "turns", "cursors"}
        assert "programs" not in tables

        assert v2db.extract_session_id("Manager-Session-398\nID: cc-8B56FD85-5402-426A-A37E-4DFAC5FBBA17\nRole: Manager") == "cc-8b56fd85-5402-426a-a37e-4dfac5fbba17"
        assert v2db.extract_session_id("ses_d983fb942ffeQjZIlmUya25apQ") == "ses_d983fb942ffeQjZIlmUya25apQ"
        assert v2db.extract_session_id("agy-b62d4408-9b1b-4531-babd-4685aa9ed65f") == "agy-b62d4408-9b1b-4531-babd-4685aa9ed65f"
        assert v2db.extract_session_id("8b56fd85-5402-426a-a37e-4dfac5fbba17") == "cc-8b56fd85-5402-426a-a37e-4dfac5fbba17"

        small_p, small_z = v2db.encode_thinking("short thought")
        assert small_p == "short thought" and small_z is None
        assert v2db.decode_thinking(small_p, small_z) == "short thought"

        big_text = "deep reasoning line\n" * 60
        big_p, big_z = v2db.encode_thinking(big_text)
        assert big_p is None and isinstance(big_z, bytes) and len(big_z) < len(big_text)
        assert v2db.decode_thinking(big_p, big_z) == big_text
    finally:
        conn.close()


def test_claude_delta_merge_tool_result_and_ondemand_fetch(tmp_path):
    db_path = tmp_path / "v2.sqlite3"
    claude_proj = tmp_path / "claude" / "proj-a"
    claude_proj.mkdir(parents=True)
    uid = "11111111-2222-3333-4444-555555555555"
    jsonl = claude_proj / f"{uid}.jsonl"

    lines = [
        {"type": "user", "uuid": "u1", "timestamp": "2026-12-12T01:00:00Z", "message": {"role": "user", "content": "Hello Claude"}},
        {"type": "assistant", "uuid": "a1", "timestamp": "2026-12-12T01:00:01Z", "message": {
            "id": "msg_1", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "thinking", "thinking": "Step one reasoning " * 40}],
            "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 50},
        }},
        {"type": "assistant", "uuid": "a2", "timestamp": "2026-12-12T01:00:02Z", "message": {
            "id": "msg_1", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "tool_use", "id": "toolu_abc", "name": "Bash", "input": {"command": "echo " + ("x" * 200)}}],
        }},
    ]
    jsonl.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    rdr = v2reader.V2Reader(db_path, history_db_path=None)
    upd = v2updater.V2Updater(
        db_path, reader=rdr, claude_roots=(tmp_path / "claude",),
        opencode_db_path=tmp_path / "none.db", agy_brain_root=tmp_path / "no-brain",
        agy_runs_root=tmp_path / "no-runs", engine_db_path=None,
    )
    try:
        upd.tick()
        sid = f"cc-{uid}"
        res = rdr.get_turns(sid)
        assert res is not None and res["turn_count"] == 2
        asst = res["turns"][1]
        assert "Step one reasoning" in asst["thinking"]
        assert len(asst["tools"]) == 1 and asst["tools"][0]["status"] == "running"
        assert len(asst["tools"][0]["in_preview"]) <= 120

        # Append a tool_result and final text block for msg_1, plus an incomplete trailing line.
        big_out = "OUTPUT_LINE_" + ("Z" * 400)
        extra = [
            {"type": "user", "uuid": "u2", "timestamp": "2026-12-12T01:00:03Z", "message": {
                "role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_abc", "content": big_out, "is_error": False}],
            }},
            {"type": "assistant", "uuid": "a3", "timestamp": "2026-12-12T01:00:04Z", "message": {
                "id": "msg_1", "role": "assistant", "model": "claude-opus-5-5",
                "content": [{"type": "text", "text": "Done!"}],
            }},
        ]
        with jsonl.open("a", encoding="utf-8") as fh:
            for item in extra:
                fh.write(json.dumps(item) + "\n")
            fh.write('{"type":"user","partial":true')  # incomplete line: must not break or advance past it

        upd.tick()
        res2 = rdr.get_turns(sid, after_seq=-1, rev=0)
        assert res2["turn_count"] == 2  # tool_result did NOT create an empty user turn; msg_1 merged cleanly!
        asst2 = res2["turns"][1]
        assert asst2["text"] == "Done!"
        assert asst2["tools"][0]["status"] == "ok"
        assert asst2["tools"][0]["out_bytes"] == len(big_out)
        assert len(asst2["tools"][0]["out_preview"]) <= 120

        # O(1) native tool fetch returns full input and full output without touching v2.sqlite3.
        found = rdr.get_tool_ref(sid, "toolu_abc")
        assert found is not None
        detail = tool_fetch.fetch_tool_detail(found[1])
        assert detail["available"] is True
        assert ("x" * 200) in detail["input"]
        assert detail["output"] == big_out
    finally:
        upd.stop()
        rdr.close()


def test_opencode_delta_settlement_and_tool_fetch(tmp_path):
    db_path = tmp_path / "v2.sqlite3"
    oc_path = tmp_path / "opencode.db"
    oc = _make_opencode_db(oc_path)
    now = v2db.now_ms()
    sid = "ses_test1234567890"
    oc.execute("INSERT INTO session_v2 VALUES(?,?,?,?,?,?,?,?,?,?)", (sid, None, "OC Test", "worker", "ds41", now, now, now, None, None))
    oc.execute("INSERT INTO session_message VALUES(?,?,?,?,?,?,?)", ("m1", sid, "user", 1, now, now, json.dumps({"text": "Run check"})))
    oc.execute("INSERT INTO session_message VALUES(?,?,?,?,?,?,?)", ("m2", sid, "assistant", 2, now + 10, now + 10, json.dumps({"model": {"id": "deepseek-v4.1-flash", "variant": "max"}})))
    oc.execute("INSERT INTO session_part VALUES(?,?,?,?,?,?,?,?)", ("m2", sid, 0, "reasoning", None, now + 10, now + 10, json.dumps({"type": "reasoning", "text": "Thinking in OC"})))
    oc.execute("INSERT INTO session_part VALUES(?,?,?,?,?,?,?,?)", ("m2", sid, 1, "tool", "call_oc_1", now + 11, now + 11, json.dumps({"type": "tool", "id": "call_oc_1", "name": "shell", "state": {"status": "running", "input": {"command": "pytest"}}})))
    oc.commit()

    rdr = v2reader.V2Reader(db_path, history_db_path=None)
    upd = v2updater.V2Updater(
        db_path, reader=rdr, claude_roots=(), opencode_db_path=oc_path,
        agy_brain_root=tmp_path / "no-brain", agy_runs_root=tmp_path / "no-runs", engine_db_path=None,
    )
    try:
        upd.tick()
        res = rdr.get_turns(sid)
        assert res["turn_count"] == 2
        assert res["turns"][1]["tools"][0]["status"] == "running"

        # Mutate part in place (streaming settlement) + append text part.
        full_output = "ALL 42 TESTS PASSED\n" * 20
        oc.execute(
            "UPDATE session_part SET time_updated=?, data=? WHERE message_id=? AND ordinal=?",
            (now + 200, json.dumps({"type": "tool", "id": "call_oc_1", "name": "shell", "state": {"status": "completed", "input": {"command": "pytest"}, "content": [{"type": "text", "text": full_output}]}}), "m2", 1),
        )
        oc.execute("INSERT INTO session_part VALUES(?,?,?,?,?,?,?,?)", ("m2", sid, 2, "text", None, now + 210, now + 210, json.dumps({"type": "text", "text": "Tests are green."})))
        oc.execute("UPDATE session_v2 SET time_updated=? WHERE id=?", (now + 210, sid))
        oc.commit()

        upd.tick()
        res2 = rdr.get_turns(sid)
        assert res2["turn_count"] == 2
        assert res2["turns"][1]["text"] == "Tests are green."
        assert res2["turns"][1]["tools"][0]["status"] == "ok"
        assert res2["turns"][1]["tools"][0]["out_bytes"] == len(full_output)

        found = rdr.get_tool_ref(sid, "call_oc_1")
        assert found is not None
        detail = tool_fetch.fetch_tool_detail(found[1], opencode_db_path=oc_path)
        assert detail["available"] is True
        assert detail["output"] == full_output
    finally:
        upd.stop()
        rdr.close()
        oc.close()


def test_antigravity_acp_mapping_btrd_compaction_and_tool_fetch(tmp_path):
    db_path = tmp_path / "v2.sqlite3"
    host_uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    brain_uuid = "99999999-8888-7777-6666-555555555555"

    # Zero host.sqlite3: map via generation-1/native-acp.log!
    acp_dir = tmp_path / "runs" / host_uuid / "generation-1"
    acp_dir.mkdir(parents=True)
    (acp_dir / "native-acp.log").write_text(
        f"I1211 20:33:01.640008 207 router.go:947] front: session {brain_uuid} served by worker 1\n",
        encoding="utf-8",
    )

    log_dir = tmp_path / "brain" / brain_uuid / ".system_generated" / "logs"
    log_dir.mkdir(parents=True)
    tpath = log_dir / "transcript_full.jsonl"
    huge_payload = "# BIG WORKFLOWY NODE\n" + ("payload line " * 1500)
    steps = [
        {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-12T01:30:00Z", "content": "<USER_REQUEST>\nBuild V2 fast.\n</USER_REQUEST>"},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-12T01:30:01Z", "model": "gemini-4-neon-xhigh",
         "thinking": "Let me read the node.", "input_tokens": 500, "output_tokens": 50, "cache_read_tokens": 0,
         "tool_calls": [{"name": "mcp_workflowy_node", "args": {"verb": "read", "params": {"node_handle": "[ap:TEST01]"}}}]},
        {"step_index": 2, "type": "GENERIC", "created_at": "2026-12-12T01:30:02Z", "status": "DONE",
         "content": "[result-deadbeef-1111] retained, not yet delivered (20000 B, 1 chunk); auto-injecting next step."},
        {"step_index": 3, "type": "USER_INPUT", "created_at": "2026-12-12T01:30:02Z", "status": "DONE",
         "content": '<USER_REQUEST>\nBEGIN TOOL RESULT DATA v2\n{"r":"result-deadbeef-1111","t":"mcp_workflowy_node","c":"call_1","i":0,"n":1}\n' + huge_payload + "\n</USER_REQUEST>"},
        {"step_index": 4, "type": "PLANNER_RESPONSE", "created_at": "2026-12-12T01:30:03Z", "model": "gemini-4-neon-xhigh",
         "content": "Read it! Ready to proceed."},
    ]
    tpath.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")

    rdr = v2reader.V2Reader(db_path, history_db_path=None)
    upd = v2updater.V2Updater(
        db_path, reader=rdr, claude_roots=(), opencode_db_path=tmp_path / "none.db",
        agy_brain_root=tmp_path / "brain", agy_runs_root=tmp_path / "runs", engine_db_path=None,
    )
    try:
        upd.tick()
        sid = f"agy-{host_uuid}"
        res = rdr.get_turns(sid)
        assert res is not None
        assert res["turn_count"] == 3  # USER_INPUT + PLANNER_RESPONSE(tool) + PLANNER_RESPONSE(final); BTRD was compacted!
        assert res["turns"][0]["text"] == "Build V2 fast."
        # Verify huge_payload is NOT stored anywhere in v2.sqlite3!
        con = v2db.open_ro(db_path)
        raw_texts = "".join(r[0] for r in con.execute("SELECT text FROM turns").fetchall())
        con.close()
        assert "BIG WORKFLOWY NODE" not in raw_texts

        # Tool card carries compacted preview + O(1) fetch retrieves full BTRD chunk!
        tool_card = res["turns"][1]["tools"][0]
        assert tool_card["status"] == "ok"
        assert "BIG WORKFLOWY NODE" in tool_card["out_preview"]
        found = rdr.get_tool_ref(sid, tool_card["id"])
        assert found is not None
        detail = tool_fetch.fetch_tool_detail(found[1])
        assert detail["available"] is True
        assert "BIG WORKFLOWY NODE" in detail["output"]
        assert len(detail["output"]) > 15000
    finally:
        upd.stop()
        rdr.close()


def test_prune_verified_archive_export_and_open_protection(tmp_path):
    db_path = tmp_path / "v2.sqlite3"
    arch_dir = tmp_path / "archive"
    conn = v2db.open_rw(db_path)
    now = v2db.now_ms()
    old_ts = now - 40 * 86_400_000
    try:
        v2db.upsert_session(conn, sid="cc-00000000-0000-0000-0000-000000000001", runtime="claude", native_id="00000000-0000-0000-0000-000000000001", state="ended", created_at=old_ts, updated_at=old_ts)
        v2db.upsert_turn(conn, session_id="cc-00000000-0000-0000-0000-000000000001", role="assistant", ts=old_ts, text="old answer", thinking="preserved full thinking " * 40)
        v2db.upsert_session(conn, sid="cc-00000000-0000-0000-0000-000000000002", runtime="claude", native_id="00000000-0000-0000-0000-000000000002", state="open", created_at=old_ts, updated_at=old_ts)
        v2db.upsert_session(conn, sid="cc-00000000-0000-0000-0000-000000000003", runtime="claude", native_id="00000000-0000-0000-0000-000000000003", state="ended", created_at=now, updated_at=now)
        conn.commit()

        res = v2db.prune_old_sessions(conn, archive_dir=arch_dir, max_age_days=30, current_ms=now)
        assert res["pruned"] == 1
        assert len(res["archived_files"]) == 1
        remaining = {r[0] for r in conn.execute("SELECT id FROM sessions").fetchall()}
        assert remaining == {"cc-00000000-0000-0000-0000-000000000002", "cc-00000000-0000-0000-0000-000000000003"}

        # Verify archived jsonl.gz preserved full thinking!
        with gzip.open(res["archived_files"][0], "rt", encoding="utf-8") as fh:
            rec = json.loads(fh.readline())
        assert rec["session"]["id"] == "cc-00000000-0000-0000-0000-000000000001"
        assert "preserved full thinking" in rec["turns"][0]["thinking"]
    finally:
        conn.close()


def test_http_server_serialized_reader_lru_and_ram_programs(tmp_path):
    db_path = tmp_path / "v2.sqlite3"
    conn = v2db.open_rw(db_path)
    now = v2db.now_ms()
    sid = "cc-12345678-1234-1234-1234-1234567890ab"
    v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], program="[ap:KHCNY3]", title="Test Chat", state="open", created_at=now, updated_at=now)
    v2db.upsert_turn(conn, session_id=sid, role="user", ts=now, text="Hi V2")
    conn.commit()
    conn.close()

    httpd = v2server.build_server(host="127.0.0.1", port=0, db_path=db_path, start_updater=False, history_db_path=None, quiet_logs=True)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        # Push in-memory Room programs snapshot via notify (no programs table in SQLite!).
        httpd.v2_reader.notify(
            {},
            programs_snapshot=[{"handle": "[ap:KHCNY3]", "name": "Manager App v2", "kind": "quick", "status": "running", "open_count": 1, "session_count": 1, "updated_at": now}],
            room_sessions={sid: {"id": sid, "runtime": "claude", "program": "[ap:KHCNY3]", "role": "worker", "state": "open", "title": "Test Chat", "updated_at": now}},
        )

        def fetch(path: str):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                c.request("GET", path)
                r = c.getresponse()
                return r.status, r.getheader("Content-Type"), r.read()
            finally:
                c.close()

        st, _ct, body = fetch("/api/v2/health")
        assert st == 200
        h = json.loads(body)
        assert h["ok"] is True and h["engine_fds"] == 0 and h["session_count"] == 1

        st, _ct, body = fetch("/api/v2/programs")
        assert st == 200
        progs = json.loads(body)
        assert progs["programs"][0]["handle"] == "[ap:KHCNY3]"
        assert progs["programs"][0]["sessions"][0]["id"] == sid

        st, _ct, body = fetch(f"/api/v2/sessions/{sid}/turns")
        assert st == 200
        turns = json.loads(body)
        assert turns["changed"] is True and turns["turn_count"] == 1
        rev = turns["rev"]

        # Unchanged fast-path served from RAM concurrently across 12 threads without GIL/SQLite contention!
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            futs = [pool.submit(fetch, f"/api/v2/sessions/{sid}/turns?after_seq=0&rev={rev}") for _ in range(24)]
            for f in futs:
                s, _, b = f.result()
                assert s == 200
                d = json.loads(b)
                assert d["changed"] is False and d["rev"] == rev

        # Static UI works at both / and /v2/.
        st1, _, b1 = fetch("/")
        st2, _, b2 = fetch("/v2/")
        assert st1 == 200 and st2 == 200 and b"v2-app" in b1 and b1 == b2
    finally:
        httpd.shutdown()
        httpd.server_close()
        httpd.v2_reader.close()
        thread.join(timeout=2)
