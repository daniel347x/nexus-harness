"""Targeted tests for Manager App v2: schema, delta tailing, compaction, LRU reader, tool fetch, pruning, HTTP."""
from __future__ import annotations

import concurrent.futures
import gzip
import http.client
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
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


def test_http_server_survives_broken_stderr_pipe_without_dropping_responses(tmp_path):
    """Exact live Defect 2 repro: closing the server's stderr pipe must NEVER break HTTP responses."""
    db_path = tmp_path / "v2.sqlite3"
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(V2_DIR)!r})\n"
        "import server\n"
        f"httpd = server.build_server(host='127.0.0.1', port=0, db_path={str(db_path)!r}, "
        "start_updater=False, history_db_path=None, quiet_logs=False)\n"
        "sys.stdout.write(f'PORT={httpd.server_address[1]}\\n')\n"
        "sys.stdout.flush()\n"
        "httpd.serve_forever(poll_interval=0.05)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stderr is not None
        line = proc.stdout.readline().strip()
        assert line.startswith("PORT="), f"unexpected startup output: {line!r}"
        port = int(line.split("=", 1)[1])

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v2/health", timeout=3) as r1:
            assert r1.status == 200
            d1 = json.loads(r1.read().decode("utf-8"))
            assert d1["ok"] is True
        first_err_line = proc.stderr.readline()
        assert "/api/v2/health" in first_err_line

        # Simulate a dead log consumer pipe (closing read end of stderr).
        proc.stderr.close()
        time.sleep(0.05)

        # Subsequent requests MUST still answer 200 (never RemoteDisconnected / empty reply)!
        last_health = None
        for path in ("/api/v2/programs", "/v2/", "/api/v2/health"):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as resp:
                assert resp.status == 200
                body = resp.read()
                if path == "/api/v2/health":
                    last_health = json.loads(body.decode("utf-8"))
        assert last_health is not None
        assert last_health["ok"] is True
        assert last_health["request_queue_size"] >= 64
        assert last_health["log_errors"]["stderr_errors"] >= 2
        assert proc.poll() is None
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


def test_http_server_logs_loudly_on_handler_accept_and_malformed_faults(tmp_path, monkeypatch):
    """Faulting request, finish_request/handle_error, accept, and malformed paths log loudly to --log-file."""
    db_path = tmp_path / "v2.sqlite3"
    log_path = tmp_path / "manager-v2.log"
    httpd = v2server.build_server(
        host="127.0.0.1",
        port=0,
        db_path=db_path,
        start_updater=False,
        history_db_path=None,
        quiet_logs=True,  # Errors must STILL log loudly even when routine access logs are quiet!
        log_file=log_path,
    )
    assert httpd.request_queue_size >= 64
    assert v2server.V2Handler.timeout is not None and v2server.V2Handler.timeout > 0
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        # 1. Handler exception returns explicit 500 JSON (not silent close) and logs full traceback.
        orig_get_programs = httpd.v2_reader.get_programs
        monkeypatch.setattr(httpd.v2_reader, "get_programs", lambda: (_ for _ in ()).throw(RuntimeError("boom-programs")))
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            c.request("GET", "/api/v2/programs")
            resp = c.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 500
            assert body["ok"] is False
        finally:
            c.close()
        monkeypatch.setattr(httpd.v2_reader, "get_programs", orig_get_programs)

        # 2. Uncaught finish_request exception routes through V2HTTPServer.handle_error and logs loudly.
        orig_finish = httpd.finish_request
        called_once = {"done": False}

        def flaky_finish(req, addr):
            if not called_once["done"]:
                called_once["done"] = True
                raise RuntimeError("boom-finish-request")
            return orig_finish(req, addr)

        monkeypatch.setattr(httpd, "finish_request", flaky_finish)
        c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            c2.request("GET", "/api/v2/health")
            with pytest.raises(http.client.HTTPException):
                c2.getresponse()
        finally:
            c2.close()
        monkeypatch.setattr(httpd, "finish_request", orig_finish)

        # 3. Malformed raw HTTP line (before command/path exist) returns 400 cleanly without AttributeError.
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(b"BADREQUESTLINE\r\n\r\n")
            raw = sock.recv(4096)
            assert b"400" in raw

        # 4. Accept OSError (normally silently swallowed by stdlib BaseServer) logs loudly & increments counter.
        class _FailingAcceptSocket:
            def accept(self):
                raise OSError(24, "Too many open files (simulated)")

        orig_sock = httpd.socket
        httpd.socket = _FailingAcceptSocket()
        try:
            with pytest.raises(OSError, match="Too many open files"):
                httpd.get_request()
        finally:
            httpd.socket = orig_sock

        # 5. Server stays alive and healthy; /api/v2/health reports all fault counters accurately.
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v2/health", timeout=5) as r_ok:
            assert r_ok.status == 200
            h = json.loads(r_ok.read().decode("utf-8"))
            assert h["ok"] is True
            assert h["http_errors"] >= 2
            assert h["accept_errors"] >= 1
            assert h["last_http_error"] is not None
            assert h["last_accept_error"] is not None

        log_text = log_path.read_text(encoding="utf-8")
        assert "boom-programs" in log_text
        assert "boom-finish-request" in log_text
        assert "Too many open files (simulated)" in log_text
        assert "Traceback (most recent call last):" in log_text
    finally:
        httpd.shutdown()
        httpd.server_close()
        httpd.v2_reader.close()
        thread.join(timeout=2)


def test_detached_launch_strips_session_binding_env_and_closes_inherited_fds(tmp_path):
    """Detached server launch via service_env --child + close_fds=True leaks zero binding env vars or caller FDs."""
    repo_root = V2_DIR.parent
    service_env = repo_root / "scripts" / "service_env.py"
    log_path = tmp_path / "detached.log"
    db_path = tmp_path / "v2.sqlite3"
    lock_file = tmp_path / "caller-owner.lock"
    lock_file.write_text("lock", encoding="utf-8")

    # Open an inheritable caller FD (simulating Antigravity's owner.lock FD).
    raw_fd = os.open(str(lock_file), os.O_RDWR)
    os.set_inheritable(raw_fd, True)
    env = dict(os.environ)
    env["AGY_CONTEXT_BINDING"] = "fake-agy-binding-token"
    env["CC_CONTEXT_BINDING"] = "fake-cc-binding-token"

    proc = None
    try:
        with open(log_path, "ab") as log_fh:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    str(service_env),
                    "--child",
                    sys.executable,
                    str(V2_DIR / "server.py"),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "0",
                    "--db",
                    str(db_path),
                    "--no-updater",
                    "--log-file",
                    str(log_path),
                ],
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=True,
                env=env,
            )
        # Wait briefly for server.py to finish exec and emit its listening line into log_path.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if log_path.is_file() and "listening on http://127.0.0.1:" in log_path.read_text(encoding="utf-8", errors="replace"):
                break
            time.sleep(0.05)
        assert proc.poll() is None, log_path.read_text(encoding="utf-8", errors="replace")

        # Inspect /proc/<pid>/environ and /proc/<pid>/fd on Linux.
        proc_env = Path(f"/proc/{proc.pid}/environ").read_bytes()
        assert b"AGY_CONTEXT_BINDING=" not in proc_env
        assert b"CC_CONTEXT_BINDING=" not in proc_env

        fd_targets = [os.readlink(e.path) for e in os.scandir(f"/proc/{proc.pid}/fd")]
        assert not any("caller-owner.lock" in t for t in fd_targets), fd_targets
        assert not any(t.startswith("pipe:") for t in fd_targets), fd_targets
    finally:
        os.close(raw_fd)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)


def test_bootstrap_floor_cutoff_persists_across_restart_and_prevents_backfill(tmp_path: Path):
    """Restarting V2 must keep the persisted bootstrap:v1 cutoff_ms floor and never backfill older files."""
    db_path = tmp_path / "v2.sqlite3"
    claude_root = tmp_path / "claude_projects"
    proj_dir = claude_root / "-proj-hist"
    proj_dir.mkdir(parents=True)

    old_uuid = "11111111-2222-3333-4444-555555555551"
    new_uuid = "11111111-2222-3333-4444-555555555552"
    old_file = proj_dir / f"{old_uuid}.jsonl"
    new_file = proj_dir / f"{new_uuid}.jsonl"
    line = json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-12-11T10:00:00Z", "message": {"role": "user", "content": "hello"}}) + "\n"
    old_file.write_text(line, encoding="utf-8")
    new_file.write_text(line, encoding="utf-8")

    # Set old_file mtime to 48 hours ago, new_file mtime to now.
    old_ts = time.time() - 48 * 3600
    os.utime(old_file, (old_ts, old_ts))

    # Also create an old and a new Antigravity brain transcript.
    agy_brain = tmp_path / "brain"
    old_brain_id = "aaaaaaaa-0000-0000-0000-000000000001"
    new_brain_id = "aaaaaaaa-0000-0000-0000-000000000002"
    for bid, is_old in ((old_brain_id, True), (new_brain_id, False)):
        tp = agy_brain / bid / ".system_generated/logs/transcript_full.jsonl"
        tp.parent.mkdir(parents=True)
        tp.write_text(
            json.dumps({"step_index": 0, "type": "USER_INPUT", "timestamp": "2026-12-11T10:00:00Z", "user_input": {"user_response": "hi"}}) + "\n",
            encoding="utf-8",
        )
        if is_old:
            os.utime(tp, (old_ts, old_ts))

    # First startup (fresh DB): only new_file and new_brain_id should be ingested.
    upd1 = v2updater.V2Updater(
        db_path,
        claude_roots=(claude_root,),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=agy_brain,
        agy_runs_root=tmp_path / "runs",
        engine_db_path=None,
        bootstrap_hours=6.0,
    )
    try:
        upd1.tick()
        boot_cur = v2db.get_cursor(upd1._conn, "bootstrap:v1")
        assert boot_cur is not None and isinstance(boot_cur.get("cutoff_ms"), int)
        sids1 = {r["id"] for r in upd1._conn.execute("SELECT id FROM sessions").fetchall()}
        assert f"cc-{new_uuid}" in sids1
        assert f"cc-{old_uuid}" not in sids1
        assert f"agy-native:{new_brain_id}" in sids1
        assert f"agy-native:{old_brain_id}" not in sids1
    finally:
        upd1.stop()

    # Second startup (simulated restart with fresh empty in-memory stat caches): STILL must NOT backfill old files!
    upd2 = v2updater.V2Updater(
        db_path,
        claude_roots=(claude_root,),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=agy_brain,
        agy_runs_root=tmp_path / "runs",
        engine_db_path=None,
        bootstrap_hours=6.0,
    )
    try:
        upd2.tick()
        sids2 = {r["id"] for r in upd2._conn.execute("SELECT id FROM sessions").fetchall()}
        assert sids2 == sids1
        # Explicit on-demand ingest of the pre-cutoff session still succeeds when requested!
        assert upd2.request_ingest(f"cc-{old_uuid}") is True
        sids3 = {r["id"] for r in upd2._conn.execute("SELECT id FROM sessions").fetchall()}
        assert f"cc-{old_uuid}" in sids3
    finally:
        upd2.stop()


def test_claude_symlink_roots_deduplicated_by_realpath(tmp_path: Path):
    """Symlinked .claude-third/projects and .claude-work/projects roots must be scanned once, never 3x."""
    db_path = tmp_path / "v2.sqlite3"
    real_root = tmp_path / "claude" / "projects"
    proj = real_root / "-proj-sym"
    proj.mkdir(parents=True)
    uid = "22222222-3333-4444-5555-666666666661"
    f = proj / f"{uid}.jsonl"
    f.write_text(
        json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-12-11T10:00:00Z", "message": {"role": "user", "content": "symlink test"}}) + "\n",
        encoding="utf-8",
    )

    sym_third = tmp_path / "claude-third"
    sym_work = tmp_path / "claude-work"
    sym_third.mkdir()
    sym_work.mkdir()
    (sym_third / "projects").symlink_to(real_root)
    (sym_work / "projects").symlink_to(real_root)

    upd = v2updater.V2Updater(
        db_path,
        claude_roots=(real_root, sym_third / "projects", sym_work / "projects"),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=tmp_path / "missing-brain",
        agy_runs_root=tmp_path / "missing-runs",
        engine_db_path=None,
        bootstrap_hours=6.0,
    )
    ingest_calls: list[str] = []
    orig_ingest = upd._ingest_claude_file

    def _spy(path: Path, changed_seqs: dict[str, int]) -> bool:
        ingest_calls.append(str(path))
        return orig_ingest(path, changed_seqs)

    upd._ingest_claude_file = _spy  # type: ignore[method-assign]
    try:
        upd.tick()
        assert len(ingest_calls) == 1, f"expected 1 scan across 3 symlinked roots, got {ingest_calls}"
        cursors = [r["source"] for r in upd._conn.execute("SELECT source FROM cursors WHERE source LIKE 'claude:%'").fetchall()]
        assert len(cursors) == 1
        assert cursors[0] == f"claude:{os.path.realpath(str(f))}"
    finally:
        upd.stop()


def test_programs_filter_archived_and_sealed_and_use_canonical_room_state(tmp_path: Path):
    """V2 programs view must exclude archived/sealed programs, never fabricate phantom programs, and pass Room status + turn_live directly."""
    db_path = tmp_path / "v2.sqlite3"
    conn = v2db.open_rw(db_path)
    # Seed a session belonging to a sealed program that Room omitted (must NOT resurrect a phantom program card).
    v2db.upsert_session(
        conn,
        sid="cc-33333333-4444-5555-6666-777777777771",
        runtime="claude",
        native_id="33333333-4444-5555-6666-777777777771",
        program="[ap:SEAL01]",
        state="open",
        title="Old sealed program session",
    )
    v2db.upsert_session(
        conn,
        sid="cc-33333333-4444-5555-6666-777777777772",
        runtime="claude",
        native_id="33333333-4444-5555-6666-777777777772",
        program="[ap:MOU3W0]",
        state="closed",
        title="Closed session in running-but-quiet program",
    )
    conn.commit()
    conn.close()

    rdr = v2reader.V2Reader(db_path, history_db_path=None)
    try:
        rdr.notify(
            set(),
            programs_snapshot=[
                {
                    "handle": "[ap:LIVE01]",
                    "name": "Active live program",
                    "status": "running",
                    "turn_live": True,
                    "active_sessions": ["cc-a"],
                    "open_count": 1,
                    "session_count": 2,
                    "updated_at": 1000,
                },
                {
                    # Matches [ap:MOU3W0]: Room says status=running, turn_live=False (must NOT get turn_live=True or workaround).
                    "handle": "[ap:MOU3W0]",
                    "name": "Quiet running program",
                    "status": "running",
                    "turn_live": False,
                    "active_sessions": [],
                    "open_count": 0,
                    "session_count": 5,
                    "updated_at": 2000,
                },
                {
                    "handle": "[ap:ARCH01]",
                    "name": "⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY. Served read-only from export file x.json.",
                    "status": "done",
                    "turn_live": False,
                    "active_sessions": [],
                    "open_count": 0,
                    "session_count": 1,
                    "updated_at": 3000,
                },
                {
                    "handle": "[ap:SEAL02]",
                    "name": "Sealed program",
                    "status": "sealed",
                    "turn_live": False,
                    "lifecycle": {"sealed": "completed"},
                    "active_sessions": [],
                    "open_count": 0,
                    "session_count": 1,
                    "updated_at": 4000,
                },
            ],
            room_sessions={},
        )
        payload = rdr.get_programs()
        handles = [p["handle"] for p in payload["programs"]]
        assert handles == ["[ap:LIVE01]", "[ap:MOU3W0]"], f"unexpected programs: {handles}"
        by_h = {p["handle"]: p for p in payload["programs"]}
        assert by_h["[ap:LIVE01]"]["turn_live"] is True
        assert by_h["[ap:LIVE01]"]["status"] == "running"
        assert by_h["[ap:MOU3W0]"]["turn_live"] is False
        assert by_h["[ap:MOU3W0]"]["status"] == "running"
        # Sealed/archived programs and phantom [ap:SEAL01] must not appear.
        assert "[ap:SEAL01]" not in by_h
        assert "[ap:SEAL02]" not in by_h
        assert "[ap:ARCH01]" not in by_h
    finally:
        rdr.close()


def test_room_context_returned_on_session_and_turns_polls(tmp_path: Path):
    """Room session context figures must flow onto /api/v2/sessions/<id> and both changed/unchanged /turns polls."""
    db_path = tmp_path / "v2.sqlite3"
    sid = "cc-44444444-5555-6666-7777-888888888881"
    conn = v2db.open_rw(db_path)
    v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], title="Manager-Session-398", state="open")
    v2db.upsert_turn(conn, session_id=sid, role="user", ts=1000, text="hi", native_turn_id="t1")
    conn.commit()
    conn.close()

    ctx1 = {"state": "measured", "occupancy_tokens": 526277, "window_tokens": 1000000, "model": "claude-opus-5-5", "source": "claude_host"}
    ctx2 = {"state": "measured", "occupancy_tokens": 600000, "window_tokens": 1000000, "model": "claude-opus-5-5", "source": "claude_host"}

    rdr = v2reader.V2Reader(db_path, history_db_path=None)
    try:
        rdr.notify(set(), room_sessions={sid: {"id": sid, "runtime": "claude", "state": "open", "context": ctx1}})
        s_res = rdr.get_session(sid)
        assert s_res is not None
        assert s_res["context"]["occupancy_tokens"] == 526277
        assert s_res["session"]["context"]["window_tokens"] == 1000000

        t1 = rdr.get_turns(sid, after_seq=-1, rev=0)
        assert t1 is not None and t1["changed"] is True
        assert t1["context"]["occupancy_tokens"] == 526277

        # Update Room context in RAM without modifying turns; unchanged fast-path must return fresh context!
        rdr.notify(set(), room_sessions={sid: {"id": sid, "runtime": "claude", "state": "open", "context": ctx2}})
        t2 = rdr.get_turns(sid, after_seq=0, rev=t1["rev"])
        assert t2 is not None and t2["changed"] is False
        assert t2["context"]["occupancy_tokens"] == 600000
    finally:
        rdr.close()


def test_v2_static_ui_includes_legend_context_and_new_session_buttons():
    html = (V2_DIR / "static" / "index.html").read_text(encoding="utf-8")
    css = (V2_DIR / "static" / "style.css").read_text(encoding="utf-8")
    widgets_css = (V2_DIR / "static" / "v2-widgets.css").read_text(encoding="utf-8")
    app_js = (V2_DIR / "static" / "app.js").read_text(encoding="utf-8")
    marks_js = (V2_DIR / "static" / "v2-marks-client.js").read_text(encoding="utf-8")
    conv_js = (V2_DIR / "static" / "v2-conversation-core.js").read_text(encoding="utf-8")
    rounds_js = (V2_DIR / "static" / "v2-rounds-pane.js").read_text(encoding="utf-8")

    # Standalone index.html mounts the exact shared direct-mount modules.
    assert "Yellow border = active turn right now" in html
    assert 'href="v2-widgets.css"' in html
    assert 'src="v2-marks-client.js"' in html
    assert 'src="v2-conversation-core.js"' in html
    assert 'src="v2-rounds-pane.js"' in html
    assert 'id="v2-conv-host"' in html
    assert 'id="v2-rounds-host"' in html
    assert 'id="v2-program-detail-view"' in html
    assert 'id="v2-program-back"' in html
    assert 'id="v2-prog-filters"' in html
    assert 'id="v2-tag-popover"' not in html  # owned by v2-marks-client.js

    # ALLOWED_STATIC registers every universal /v2/<filename> direct-mount asset.
    for asset in ("v2-widgets.css", "v2-marks-client.js", "v2-conversation-core.js", "v2-rounds-pane.js", "markdown.js"):
        assert asset in v2server.ALLOWED_STATIC

    # Strictly scoped v2-widgets.css: ZERO top-level element resets outside .v2-mount!
    stripped_css = re.sub(r"/\*[\s\S]*?\*/", "", widgets_css)
    for raw_line in stripped_css.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("@", "}", "from", "to")) or "{" not in line:
            continue
        selector_part = line.split("{", 1)[0].strip()
        for sel in selector_part.split(","):
            s = sel.strip()
            assert s.startswith((".v2-mount", ".v2-conv-mount", ".v2-rounds-mount")), f"Unscoped rule in v2-widgets.css: {s!r}"
            assert not re.match(r"^(?::root|html|body|\*|a|button|input|select)\b", s)

    assert 'data-turn-live="true"' in css
    assert 'data-running="true"' not in css
    assert "mountV2Conversation" in app_js and "mountV2Rounds" in app_js
    assert "embed-conversation" not in app_js and "embed-rounds" not in app_js
    assert "openProgramDetail" in app_js and "closeProgramDetail" in app_js
    assert "card.dataset.turnLive" in app_js
    assert "fmtMeasuredAt" in marks_js and "deskMessageEntries" in marks_js
    assert "patchTurnNode" in conv_js and "opc-glare" in conv_js
    assert "used · " in conv_js and "left (" in conv_js and "ctx.measured_at" in conv_js
    assert "v2-mark-btn" in conv_js and "v2-read-btn" in conv_js and "v2-reply-btn" in conv_js
    assert "dataset.excluded" in rounds_js and "contextmenu" in rounds_js and "pointerdown" in rounds_js
    assert "fetchDecision" in rounds_js and "fetchNote" in rounds_js
    assert "v2-undo-inline" in rounds_js


def _init_isolated_engine_marks_db(path: Path) -> None:
    """Create a fresh isolated engine.sqlite3 initialized with migrated MarkStore tables."""
    scripts_dir = V2_DIR.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from engine.mark import MarkStore  # type: ignore[import-not-found]

    store = MarkStore.open(path)
    try:
        store.mark_migrated_for_test()
        store.set_meta("round_reads_since", "1793566384.424836")
    finally:
        store.close()


def test_marks_bridge_v1_parity_neon_uuidv5_and_zero_idle_engine_fds(tmp_path: Path):
    """V2 marks read via Room.marks and write via MarkStore with exact V1 subjects (incl. Neon UUIDv5) and 0 idle FDs."""
    import uuid as _uuid

    import marks_bridge

    scripts_dir = V2_DIR.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from engine.mark import MarkStore  # type: ignore[import-not-found]
    from engine.mark import addresses as mark_addresses  # type: ignore[import-not-found]

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)

    v2_path = tmp_path / "v2.sqlite3"
    cc_uid = "11111111-2222-3333-4444-555555555501"
    cc_sid = f"cc-{cc_uid}"
    oc_sid = "ses_abcdef0123456789"
    agy_host = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeee1"
    agy_brain = "99999999-8888-7777-6666-555555555501"
    agy_sid = f"agy-{agy_host}"
    now = v2db.now_ms()

    conn = v2db.open_rw(v2_path)
    try:
        v2db.upsert_session(conn, sid=cc_sid, runtime="claude", native_id=cc_uid, program="[ap:KHCNY3]", role="Manager", title="Manager-Session-398", state="open", created_at=now, updated_at=now)
        v2db.upsert_turn(conn, session_id=cc_sid, role="assistant", ts=now, text="Claude canonical reply", native_turn_id="msg_cc_1", model="claude-opus-5-5")
        v2db.upsert_session(conn, sid=oc_sid, runtime="opencode", native_id=oc_sid, program="[ap:KHCNY3]", role="worker", title="OC worker", state="open", created_at=now, updated_at=now)
        v2db.upsert_turn(conn, session_id=oc_sid, role="assistant", ts=now, text="OpenCode canonical reply", native_turn_id="msg_oc_1", model="deepseek-v4.1")
        v2db.upsert_session(conn, sid=agy_sid, runtime="antigravity", native_id=agy_brain, program="[ap:KHCNY3]", role="quick", title="Neon worker", state="open", created_at=now, updated_at=now)
        v2db.upsert_turn(conn, session_id=agy_sid, role="assistant", ts=now, text="Neon deterministic reply", native_turn_id="step-4", model="gemini-4-neon-xhigh")
        conn.commit()
    finally:
        conn.close()

    # Exact V1 subject verification across all 3 runtimes (Neon matches agy_reads.py:766 with ZERO host.sqlite3 reads!).
    expected_agy_row = str(
        _uuid.uuid5(
            _uuid.UUID(agy_host),
            json.dumps([agy_brain, 4], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        )
    )
    cc_subj = marks_bridge.turn_subject(cc_sid, "claude", cc_uid, "msg_cc_1")
    oc_subj = marks_bridge.turn_subject(oc_sid, "opencode", oc_sid, "msg_oc_1")
    agy_subj = marks_bridge.turn_subject(agy_sid, "antigravity", agy_brain, "step-4")
    assert cc_subj == f"turn:{cc_sid}@msg_cc_1"
    assert oc_subj == f"turn:{oc_sid}@msg_oc_1"
    assert agy_subj == f"turn:{agy_sid}@{expected_agy_row}"
    assert marks_bridge.turn_subject(f"agy-native:{agy_brain}", "antigravity", agy_brain, "step-4") is None
    assert marks_bridge.turn_subject(cc_sid, "claude", cc_uid, "hist-0") is None

    rdr = v2reader.V2Reader(v2_path, history_db_path=None)
    try:
        # Reader stamps exact canonical subjects onto all turns.
        assert rdr.get_turns(cc_sid)["turns"][0]["subject"] == cc_subj
        assert rdr.get_turns(oc_sid)["turns"][0]["subject"] == oc_subj
        assert rdr.get_turns(agy_sid)["turns"][0]["subject"] == agy_subj

        # 1. Create shared tag definition.
        created = marks_bridge.mutate_mark(engine_db, {"action": "create_tag", "name": "Follow up", "color": "amber"})
        assert created["ok"] is True and created["scope"] == "global"
        tag_id = created["tag_def"]["tag_id"]

        # 2. Turn marks: read/unread, batch_read, star (with V1 ItemStars captured note + retain/restore), tag.
        r1 = marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": cc_subj, "kind": "read", "value": True})
        assert r1["value"] is True
        r2 = marks_bridge.mutate_mark(engine_db, {"action": "toggle", "subject": cc_subj, "kind": "read"})
        assert r2["value"] is False
        b1 = marks_bridge.mutate_mark(engine_db, {"action": "batch_read", "session": cc_sid, "items": {cc_subj: True}})
        assert b1["updated"] == 1

        st_cc = marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": cc_subj, "kind": "star"}, reader=rdr)
        assert st_cc["active"] is True and st_cc["saved"] == "captured"
        st_agy = marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": agy_subj, "kind": "star"}, reader=rdr)
        assert st_agy["active"] is True and st_agy["saved"] == "captured"
        marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": agy_subj, "kind": "tag", "value": tag_id})

        # Verify V1 ItemStars captured note in engine.sqlite3 (schemaVersion 1, wire key, exact text, sha256).
        ms = MarkStore.open(engine_db)
        try:
            note = ms.get_note("turn", agy_subj[len("turn:"):])
            assert note is not None and note.captured is not None and note.captured_sha256
            body = json.loads(note.captured)
            assert body["schemaVersion"] == 1
            assert body["key"] == mark_addresses.to_wire(agy_subj)
            assert body["text"] == "Neon deterministic reply"
            assert body["source"]["backend"] == "antigravity"
            # Seed manager_session metadata on cc_sid name mark to verify rename preserves it!
            ms.set_mark(f"session:{cc_sid}", "name", value="", meta={"manager_session": "Manager-Session-398"})
        finally:
            ms.close()

        # Unstar retains note; re-star restores without re-capturing.
        un_cc = marks_bridge.mutate_mark(engine_db, {"action": "clear", "subject": cc_subj, "kind": "star"})
        assert un_cc["active"] is False
        re_cc = marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": cc_subj, "kind": "star"}, reader=rdr)
        assert re_cc["active"] is True and re_cc["saved"] == "restored"

        # 3. Program marks: star, keep, showcase (pin), bookmark, tag.
        prog_subj = "program:[ap:KHCNY3]"
        marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": prog_subj, "kind": "star"})
        marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": prog_subj, "kind": "keep"})
        marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": prog_subj, "kind": "showcase"})
        marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": prog_subj, "kind": "bookmark"})
        marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": prog_subj, "kind": "tag", "value": tag_id})

        # 4. Session marks: star, showcase, tag, and name (preserving manager_session on set & clear).
        sess_subj = f"session:{cc_sid}"
        marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": sess_subj, "kind": "star"})
        marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": sess_subj, "kind": "showcase"})
        marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": sess_subj, "kind": "tag", "value": tag_id})
        marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": sess_subj, "kind": "name", "value": "Renamed Manager"})

        # Read back strictly through Room.marks!
        g = marks_bridge.read_global_marks(engine_db)
        assert g["available"] is True
        assert g["round_reads_since"] == pytest.approx(1793566384.424836)
        assert any(d["tag_id"] == tag_id and d["name"] == "Follow up" for d in g["tag_defs"])
        assert g["programs"]["[ap:KHCNY3]"] == {
            "starred": True,
            "keep": True,
            "pinned": True,
            "bookmarked": True,
            "tags": [tag_id],
        }
        assert g["sessions"][cc_sid] == {
            "starred": True,
            "pinned": True,
            "name": "Renamed Manager",
            "manager_session": "Manager-Session-398",
            "tags": [tag_id],
        }

        # Clearing display name must preserve manager_session metadata.
        marks_bridge.mutate_mark(engine_db, {"action": "clear", "subject": sess_subj, "kind": "name"})
        g2 = marks_bridge.read_global_marks(engine_db)
        assert g2["sessions"][cc_sid]["name"] is None
        assert g2["sessions"][cc_sid]["manager_session"] == "Manager-Session-398"

        # Session-scoped turn marks readback via Room.marks.
        sm_cc = marks_bridge.read_session_marks(engine_db, cc_sid)
        assert sm_cc["turns"][cc_subj]["read"] is True
        assert sm_cc["turns"][cc_subj]["starred"] is True
        sm_agy = marks_bridge.read_session_marks(engine_db, agy_sid)
        assert sm_agy["turns"][agy_subj]["starred"] is True
        assert sm_agy["turns"][agy_subj]["tags"] == [tag_id]

        # 0 idle engine.sqlite3 FDs after all reads & writes!
        assert v2server.inspect_process_fds()["engine_fds"] == 0
    finally:
        rdr.close()


def test_marks_http_endpoints_program_sessions_and_no_card_sentence_fetch(tmp_path: Path):
    """HTTP GET/POST /api/v2/marks enforces same-origin JSON, updates /api/v2/programs immediately, and keeps 0 engine FDs."""
    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)

    db_path = tmp_path / "v2.sqlite3"
    now = v2db.now_ms()
    sid = "cc-55555555-6666-7777-8888-999999999901"
    conn = v2db.open_rw(db_path)
    try:
        v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], program="[ap:KHCNY3]", role="worker", title="Leg 6 Worker", state="open", created_at=now, updated_at=now)
        v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=now, text="Ready for marks", native_turn_id="msg_http_1")
        conn.commit()
    finally:
        conn.close()

    httpd = v2server.build_server(
        host="127.0.0.1",
        port=0,
        db_path=db_path,
        start_updater=False,
        updater_kwargs={"engine_db_path": engine_db},
        history_db_path=None,
        quiet_logs=True,
    )
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        httpd.v2_reader.notify(
            set(),
            programs_snapshot=[{
                "handle": "[ap:KHCNY3]",
                "name": "Manager App version two",
                "kind": "quick",
                "status": "running",
                "turn_live": True,
                "active_sessions": [sid],
                "open_count": 1,
                "session_count": 1,
                "updated_at": now,
            }],
            room_sessions={
                sid: {
                    "id": sid,
                    "runtime": "claude",
                    "program": "[ap:KHCNY3]",
                    "role": "worker",
                    "state": "open",
                    "title": "Leg 6 Worker",
                    "updated_at": now,
                }
            },
        )

        def req(method: str, path: str, body: dict | None = None, headers: dict[str, str] | None = None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                raw = json.dumps(body).encode("utf-8") if body is not None else None
                hdrs = dict(headers or {})
                if raw is not None and "Content-Type" not in hdrs:
                    hdrs["Content-Type"] = "application/json"
                c.request(method, path, body=raw, headers=hdrs)
                r = c.getresponse()
                return r.status, json.loads(r.read().decode("utf-8"))
            finally:
                c.close()

        # CSRF & method guards.
        st, _ = req("POST", "/api/v2/health", {"x": 1})
        assert st == 405
        st, _ = req("POST", "/api/v2/marks", {"action": "toggle", "subject": "program:[ap:KHCNY3]", "kind": "star"}, headers={"Content-Type": "text/plain"})
        assert st == 403
        st, _ = req("POST", "/api/v2/marks", {"action": "toggle", "subject": "program:[ap:KHCNY3]", "kind": "star"}, headers={"Content-Type": "application/json", "Origin": "https://evil.example"})
        assert st == 403
        st, _ = req("POST", "/api/v2/marks", {"action": "toggle", "subject": "program:[ap:KHCNY3]", "kind": "star"}, headers={"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"})
        assert st == 403

        # Valid same-origin POSTs update program & session marks immediately in /api/v2/programs.
        st, res = req("POST", "/api/v2/marks", {"action": "set", "subject": "program:[ap:KHCNY3]", "kind": "star"})
        assert st == 200 and res["ok"] is True and res["active"] is True
        st, res = req("POST", "/api/v2/marks", {"action": "set", "subject": "program:[ap:KHCNY3]", "kind": "bookmark"})
        assert st == 200 and res["active"] is True
        st, res = req("POST", "/api/v2/marks", {"action": "set", "subject": f"session:{sid}", "kind": "name", "value": "Custom Worker Name"})
        assert st == 200 and res["value"] == "Custom Worker Name"

        st, progs = req("GET", "/api/v2/programs")
        assert st == 200
        prog = progs["programs"][0]
        assert prog["marks"]["starred"] is True
        assert prog["marks"]["bookmarked"] is True
        assert prog["sessions"][0]["display_name"] == "Custom Worker Name"
        assert prog["sessions"][0]["marks"]["name"] == "Custom Worker Name"
        # Item 3 hard rule: Room.programs() carries no card sentence; V2 must not fabricate one.
        assert "card_sentence" not in prog and "progress" not in prog

        # Turn read + star over HTTP.
        turn_subj = f"turn:{sid}@msg_http_1"
        st, res = req("POST", "/api/v2/marks", {"action": "set", "subject": turn_subj, "kind": "read", "value": True})
        assert st == 200 and res["session_marks"]["turns"][turn_subj]["read"] is True
        st, res = req("POST", "/api/v2/marks", {"action": "set", "subject": turn_subj, "kind": "star"})
        assert st == 200 and res["saved"] == "captured"
        st, sm = req("GET", f"/api/v2/marks?session={sid}")
        assert st == 200 and sm["turns"][turn_subj]["starred"] is True and sm["turns"][turn_subj]["read"] is True

        # Zero idle engine store FDs confirmed via /api/v2/health!
        st, health = req("GET", "/api/v2/health")
        assert st == 200 and health["engine_fds"] == 0
    finally:
        httpd.shutdown()
        httpd.server_close()
        httpd.v2_reader.close()
        thread.join(timeout=2)


def test_inspect_process_fds_detects_open_engine_store_via_default_path(tmp_path: Path, monkeypatch):
    """inspect_process_fds() uses engine.store.default_path() (zero hardcoded filename literals) and detects open engine FDs."""
    scripts_dir = V2_DIR.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from engine.room import Room  # type: ignore[import-not-found]
    from engine.store import Store, default_path  # type: ignore[import-not-found]

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    engine_db = default_path()
    assert engine_db.parent == tmp_path

    # Confirm zero hardcoded store filename literals remain in production manager-v2 Python files.
    forbidden = "engine" + ".sqlite3"
    for py in V2_DIR.rglob("*.py"):
        if "/tests/" in "/" + py.relative_to(V2_DIR).as_posix() or py.name.startswith("test_"):
            continue
        assert forbidden not in py.read_text(encoding="utf-8"), f"{py} must not hardcode {forbidden}"

    assert v2server.inspect_process_fds()["engine_fds"] == 0

    # Open the store through Store.open() (which creates main DB + WAL/SHM) and verify engine_fds > 0 while open.
    store = Store.open()
    try:
        during_rw = v2server.inspect_process_fds()
        assert during_rw["engine_fds"] >= 1, f"expected open engine FD count >= 1, got {during_rw}"
    finally:
        store.close()
    assert v2server.inspect_process_fds()["engine_fds"] == 0

    # Also verify read-only Room.open() is detected while open and returns to 0 immediately on close.
    room = Room.open()
    try:
        during_ro = v2server.inspect_process_fds()
        assert during_ro["engine_fds"] >= 1, f"expected open Room FD count >= 1, got {during_ro}"
    finally:
        room.store.close()
    assert v2server.inspect_process_fds()["engine_fds"] == 0


def test_direct_session_open_reads_room_name_and_context_on_demand(tmp_path: Path, monkeypatch):
    """GET /api/v2/sessions/<id> and /turns return Room.marks(kind='name') and Room.session(sid) context even outside initial 500 snapshot."""
    scripts_dir = V2_DIR.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from engine.mark import MarkStore  # type: ignore[import-not-found]
    from engine.meta import index as meta_index  # type: ignore[import-not-found]
    from engine.room import Room  # type: ignore[import-not-found]
    from engine.store import Store, default_path  # type: ignore[import-not-found]

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    engine_db = default_path()
    cc_sid = "cc-8b56fd85-5402-426a-a37e-4dfac5fbba17"
    agy_sid = "agy-ed45fc0e-aaf2-4e34-a587-3134abf2918a"
    room_only_sid = "cc-99999999-1111-2222-3333-444444444444"
    now_s = time.time()

    with Store.open(engine_db) as store:
        meta_index.ensure(store)
        with store.write("meta") as tx:
            meta_index.set_cursor(tx, "claude", "1", now=now_s)
            meta_index.set_cursor(tx, "antigravity", "1", now=now_s)
            meta_index.put_sessions(
                tx,
                [
                    {
                        "id": cc_sid,
                        "backend": "claude",
                        "kind": "manager",
                        "role": "Manager",
                        "title": "Claude Manager conversation",
                        "state": "open",
                        "phase": "done",
                        "created": now_s - 600,
                        "recency": now_s - 5,
                        "updated_at": now_s,
                        "facts": {
                            "card1": {
                                "schema_version": 1,
                                "lifecycle": {"state": "open", "process_state": "alive"},
                                "work": {"phase": "done", "turn_live": False},
                                "context": {
                                    "state": "measured",
                                    "occupancy_tokens": 579888,
                                    "window_tokens": 1000000,
                                    "measured_at": 1797047464.21,
                                    "model": "claude-opus-5-5",
                                    "source": "claude_host",
                                },
                            }
                        },
                    },
                    {
                        "id": agy_sid,
                        "backend": "antigravity",
                        "kind": "seat",
                        "role": "worker",
                        "title": "Neon Worker",
                        "state": "open",
                        "phase": "running",
                        "created": now_s - 300,
                        "recency": now_s - 2,
                        "updated_at": now_s,
                        "facts": {
                            "card1": {
                                "schema_version": 1,
                                "lifecycle": {"state": "open", "process_state": "alive"},
                                "work": {"phase": "running", "turn_live": True},
                                "context": {
                                    "state": "measured",
                                    "occupancy_tokens": 318080,
                                    "window_tokens": 1048576,
                                    "planning_reference": {"tokens": 498303},
                                    "measured_at": 1797047507.25,
                                    "model": "gemini-4-neon-xhigh",
                                    "source": "neon_host",
                                },
                            }
                        },
                    },
                    {
                        "id": room_only_sid,
                        "backend": "claude",
                        "kind": "manager",
                        "role": "Manager",
                        "title": "Brand New Room Session",
                        "state": "open",
                        "phase": "done",
                        "created": now_s - 10,
                        "recency": now_s - 1,
                        "updated_at": now_s,
                        "facts": {
                            "card1": {
                                "schema_version": 1,
                                "lifecycle": {"state": "open", "process_state": "alive"},
                                "work": {"phase": "done", "turn_live": False},
                                "context": {
                                    "state": "measured",
                                    "occupancy_tokens": 42000,
                                    "window_tokens": 1000000,
                                    "measured_at": 1797047600.5,
                                    "model": "claude-opus-5-5",
                                    "source": "claude_host",
                                },
                            }
                        },
                    },
                ],
            )

    ms = MarkStore.open(engine_db)
    try:
        ms.mark_migrated_for_test()
        ms.set_mark(f"session:{cc_sid}", "name", value="Manager-Session-398", meta={"manager_session": "398"})
        ms.set_mark(f"session:{room_only_sid}", "name", value="Manager-Session-399", meta={"manager_session": "399"})
    finally:
        ms.close()

    # Seed v2.sqlite3 with cc_sid and agy_sid (deliberately different raw title & turn tokens — neither may substitute for Room!).
    db_path = tmp_path / "v2.sqlite3"
    now_ms = v2db.now_ms()
    conn = v2db.open_rw(db_path)
    try:
        v2db.upsert_session(conn, sid=cc_sid, runtime="claude", native_id=cc_sid[3:], title="Raw DB Title Should Lose", state="open", created_at=now_ms, updated_at=now_ms)
        v2db.upsert_turn(conn, session_id=cc_sid, role="assistant", ts=now_ms, text="Hello", native_turn_id="m1", input_tokens=999, output_tokens=111)
        v2db.upsert_session(conn, sid=agy_sid, runtime="antigravity", native_id="93d706b3-3c53-43e0-94ad-f80784b19a50", title="Neon Worker", state="open", created_at=now_ms, updated_at=now_ms)
        v2db.upsert_turn(conn, session_id=agy_sid, role="assistant", ts=now_ms, text="Neon reply", native_turn_id="step-1")
        conn.commit()
    finally:
        conn.close()

    # Spy on Room.session and Room.marks to prove exact Room calls are issued!
    room_calls: list[tuple[str, tuple, dict]] = []
    orig_session = Room.session
    orig_marks = Room.marks

    def spy_session(self, sid, *args, **kwargs):
        room_calls.append(("session", (sid, *args), dict(kwargs)))
        return orig_session(self, sid, *args, **kwargs)

    def spy_marks(self, *args, **kwargs):
        room_calls.append(("marks", args, dict(kwargs)))
        return orig_marks(self, *args, **kwargs)

    monkeypatch.setattr(Room, "session", spy_session)
    monkeypatch.setattr(Room, "marks", spy_marks)

    # Start server with start_updater=False (so _room_sessions and _marks_snapshot are EMPTY, simulating a session outside top-500!).
    httpd = v2server.build_server(
        host="127.0.0.1",
        port=0,
        db_path=db_path,
        start_updater=False,
        history_db_path=None,
        quiet_logs=True,
    )
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        def get_json(path: str):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                c.request("GET", path)
                r = c.getresponse()
                return r.status, json.loads(r.read().decode("utf-8"))
            finally:
                c.close()

        # 1. Direct GET /api/v2/sessions/<cc_sid> fetches Room name & Room context on demand!
        st, body = get_json(f"/api/v2/sessions/{cc_sid}")
        assert st == 200 and body["ok"] is True
        assert body["session"]["marks"]["name"] == "Manager-Session-398"
        assert body["session"]["marks"]["manager_session"] == "398"
        assert body["session"]["display_name"] == "Manager-Session-398"
        ctx = body["context"]
        assert ctx["occupancy_tokens"] == 579888
        assert ctx["window_tokens"] == 1000000
        assert ctx["measured_at"] == pytest.approx(1797047464.21)
        assert ctx["model"] == "claude-opus-5-5"
        assert any(kind == "marks" and kw.get("kind") == "name" and kw.get("subject") == f"session:{cc_sid}" for kind, _, kw in room_calls)
        assert any(kind == "session" and args == (cc_sid,) for kind, args, _ in room_calls)

        # 2. Direct /turns on a Neon session outside the initial 500 snapshot enriches Room.session context incl. planning_reference!
        st, t_agy = get_json(f"/api/v2/sessions/{agy_sid}/turns")
        assert st == 200 and t_agy["ok"] is True
        assert t_agy["context"]["occupancy_tokens"] == 318080
        assert t_agy["context"]["window_tokens"] == 1048576
        assert t_agy["context"]["planning_reference"]["tokens"] == 498303
        assert t_agy["context"]["measured_at"] == pytest.approx(1797047507.25)
        assert t_agy["context"]["model"] == "gemini-4-neon-xhigh"

        # 3. Direct GET /api/v2/sessions/<room_only_sid> even when absent from v2.sqlite3 still returns Room name & context!
        st, r_only = get_json(f"/api/v2/sessions/{room_only_sid}")
        assert st == 200 and r_only["source"] == "room"
        assert r_only["session"]["display_name"] == "Manager-Session-399"
        assert r_only["context"]["occupancy_tokens"] == 42000
        assert r_only["context"]["window_tokens"] == 1000000

        # 4. Zero idle engine store FDs after all on-demand Room lookups!
        st, health = get_json("/api/v2/health")
        assert st == 200 and health["engine_fds"] == 0
    finally:
        httpd.shutdown()
        httpd.server_close()
        httpd.v2_reader.close()
        thread.join(timeout=2)


def test_stage_a_recent_managers_room_only_filtering(tmp_path: Path, monkeypatch):
    """Part A1: GET /api/v2/managers reads 100% from Room (tenures + sessions + name marks),
    keeps only legitimate states (starting/open/closed), excludes ended/unknown, and keeps 0 idle FDs."""
    scripts_dir = str(V2_DIR.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from engine.mark import MarkStore  # type: ignore[import-not-found]
    from engine.meta import index as meta_index  # type: ignore[import-not-found]
    from engine.room import Room  # type: ignore[import-not-found]
    from engine.seats import roles as seat_roles, tenures as seat_tenures  # type: ignore[import-not-found]
    from engine.store import Store, default_path  # type: ignore[import-not-found]

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    engine_db = default_path()
    mgr_open = "cc-11111111-1111-1111-1111-111111111111"
    mgr_closed = "cc-22222222-2222-2222-2222-222222222222"
    mgr_starting = "cc-33333333-3333-3333-3333-333333333333"
    mgr_ended = "cc-44444444-4444-4444-4444-444444444444"
    mgr_unknown = "cc-55555555-5555-5555-5555-555555555555"
    now_s = time.time()

    with Store.open(engine_db) as store:
        meta_index.ensure(store)
        seat_tenures.ensure(store)
        rset = seat_roles.load()
        seat_tenures.bind(store, rset, scope="", role="primary", to=mgr_ended, number=396, title="Manager-Session-396", now=now_s - 4000)
        seat_tenures.bind(store, rset, scope="", role="primary", to=mgr_closed, number=398, title="Manager-Session-398", now=now_s - 2000)
        seat_tenures.bind(store, rset, scope="", role="primary", to=mgr_open, number=399, title="Manager-Session-399", now=now_s - 60)
        with store.write("meta") as tx:
            meta_index.set_cursor(tx, "claude", "1", now=now_s)
            meta_index.put_sessions(
                tx,
                [
                    {"id": mgr_open, "backend": "claude", "kind": "manager", "role": "Manager", "title": "Raw 399", "state": "open", "phase": "done", "created": now_s - 60, "recency": now_s - 2, "updated_at": now_s, "facts": {"card1": {"format": "card/1", "runtime": "claude", "generation": 4, "process": {"state": "alive"}, "turn": {"state": "idle"}, "display": {"actual_model": "claude-opus-5-5", "actual_effort": "xhigh", "cwd": "/tmp/mgr", "workflowy_ready": True}, "context": {"state": "measured", "occupancy_tokens": 210000, "window_tokens": 1000000, "measured_at": now_s - 5, "model": "claude-opus-5-5"}, "account": {"label": "dan-personal", "identity": "acct-1", "epoch": 2}}}},
                    {"id": mgr_closed, "backend": "claude", "kind": "manager", "role": "Manager", "title": "Raw 398", "state": "closed", "phase": "done", "created": now_s - 2000, "recency": now_s - 100, "updated_at": now_s, "facts": {"card1": {"format": "card/1", "runtime": "claude", "generation": 2, "process": {"state": "absent"}, "turn": {"state": "idle"}}}},
                    {"id": mgr_starting, "backend": "claude", "kind": "manager", "role": "Manager", "title": "Non-primary starting", "state": "starting", "phase": "starting", "created": now_s - 30, "recency": now_s - 5, "updated_at": now_s, "facts": {"card1": {"format": "card/1", "runtime": "claude", "process": {"state": "starting"}, "turn": {"state": "starting"}}}},
                    {"id": mgr_ended, "backend": "claude", "kind": "manager", "role": "Manager", "title": "Ended 396", "state": "ended", "phase": "done", "created": now_s - 4000, "recency": now_s - 3000, "updated_at": now_s, "facts": {"card1": {"format": "card/1", "runtime": "claude", "operator_force_closed": True, "process": {"state": "absent"}}}},
                    {"id": mgr_unknown, "backend": "claude", "kind": "manager", "role": "Manager", "title": "Unknown Mgr", "state": "unknown", "phase": "unknown", "created": now_s - 10, "recency": now_s - 1, "updated_at": now_s, "facts": {"card1": {"format": "card/1", "runtime": "claude", "process": {"state": "unknown"}}}},
                ],
            )

    ms = MarkStore.open(engine_db)
    try:
        ms.mark_migrated_for_test()
        ms.set_mark(f"session:{mgr_open}", "name", value="Manager-Session-399", meta={"manager_session": "399"})
        ms.set_mark(f"session:{mgr_closed}", "name", value="Manager-Session-398", meta={"manager_session": "398"})
        ms.set_mark(f"session:{mgr_starting}", "name", value="Manager-Session-399-b", meta={"manager_session": "399-b"})
    finally:
        ms.close()

    spy_log: list[str] = []
    orig_tenures = Room.tenures
    orig_sessions = Room.sessions
    orig_marks = Room.marks
    monkeypatch.setattr(Room, "tenures", lambda self, *a, **kw: (spy_log.append("tenures"), orig_tenures(self, *a, **kw))[1])
    monkeypatch.setattr(Room, "sessions", lambda self, *a, **kw: (spy_log.append("sessions"), orig_sessions(self, *a, **kw))[1])
    monkeypatch.setattr(Room, "marks", lambda self, *a, **kw: (spy_log.append("marks"), orig_marks(self, *a, **kw))[1])

    db_path = tmp_path / "v2.sqlite3"
    conn = v2db.open_rw(db_path)
    conn.close()

    httpd = v2server.build_server(host="127.0.0.1", port=0, db_path=db_path, start_updater=False, history_db_path=None, quiet_logs=True)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        def get_json(path: str):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                c.request("GET", path)
                r = c.getresponse()
                return r.status, json.loads(r.read().decode("utf-8"))
            finally:
                c.close()

        st, body = get_json("/api/v2/managers")
        assert st == 200 and body["ok"] is True and body["available"] is True
        ids = [m["id"] for m in body["managers"]]
        assert ids == [mgr_open, mgr_starting, mgr_closed]
        assert mgr_ended not in ids and mgr_unknown not in ids
        assert body["managers"][0]["is_primary"] is True
        assert body["managers"][0]["tenure_state"] == "open"
        assert body["managers"][0]["display_name"] == "Manager-Session-399"
        assert body["managers"][0]["manager_session"] == "399"
        assert body["managers"][0]["display"]["actual_model"] == "claude-opus-5-5"
        assert body["managers"][0]["display"]["actual_effort"] == "xhigh"
        assert body["managers"][0]["display"]["workflowy_ready"] is True
        assert body["managers"][0]["context"]["occupancy_tokens"] == 210000
        assert body["managers"][0]["account"]["label"] == "dan-personal"
        assert "resumable" in body["managers"][0] and "can_receive_now" in body["managers"][0]
        assert body["managers"][1]["is_primary"] is False
        assert body["managers"][1]["state"] == "starting"
        assert body["managers"][2]["tenure_state"] == "ended"
        assert body["managers"][2]["state"] == "closed"
        assert "tenures" in spy_log and "sessions" in spy_log and "marks" in spy_log

        st, health = get_json("/api/v2/health")
        assert st == 200 and health["engine_fds"] == 0
    finally:
        httpd.shutdown()
        httpd.server_close()
        httpd.v2_reader.close()
        thread.join(timeout=2)


@pytest.mark.parametrize("shared_session_number", [398, 400])
def test_recent_managers_only_root_primary_with_open_subsessions(tmp_path: Path, monkeypatch, shared_session_number):
    """Only the root is primary; newer and conversation-less sub-sessions cannot displace its tenure."""
    from engine.meta import index as meta_index
    from engine.seats import roles as seat_roles, tenures as seat_tenures
    from engine.store import Store, default_path
    from marks_bridge import read_recent_managers

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    engine_db = default_path()
    root_sid = "cc-11111111-1111-1111-1111-111111111111"
    sub_sid = "cc-22222222-2222-2222-2222-222222222222"
    now_s = time.time()
    with Store.open(engine_db) as store:
        meta_index.ensure(store)
        rset = seat_roles.load()
        root = seat_tenures.bind(store, rset, scope="", role="primary", to=root_sid, number=399,
                                title="Manager-Session-399", now=now_s - 100)
        sub = seat_tenures.bind(store, rset, scope="", role="primary", to=sub_sid, number=399,
                               sub_ordinal="a", title="Manager-Session-399-a",
                               source="workflowy_adopted", now=now_s - 5)
        unattached = seat_tenures.bind(store, rset, scope="", role="primary", to=None, number=399,
                                      sub_ordinal="b", title="Manager-Session-399-b",
                                      source="workflowy_adopted", now=now_s - 3)
        # Exercise merging a shared session both before and after the root in Room's composite order.
        shared = seat_tenures.bind(store, rset, scope="", role="primary", to=root_sid,
                                  number=shared_session_number, sub_ordinal="c",
                                  title=f"Manager-Session-{shared_session_number}-c",
                                  source="workflowy_adopted", now=now_s - 2)
        assert root.sub_ordinal == "" and unattached.session is None
        assert all(tenure.open for tenure in (root, sub, unattached, shared))
        with store.write("meta") as tx:
            meta_index.set_cursor(tx, "claude", "1", now=now_s)
            meta_index.put_sessions(tx, [
                {"id": sid, "backend": "claude", "kind": "manager", "role": "Manager",
                 "title": title, "state": "open", "phase": "done", "created": now_s - age,
                 "recency": now_s - age, "updated_at": now_s,
                 "facts": {"card1": {"format": "card/1", "runtime": "claude",
                                     "process": {"state": "alive"}, "turn": {"state": "idle"}}}}
                for sid, title, age in ((root_sid, "Raw root Manager", 80), (sub_sid, "Raw sub-session", 1))
            ])

    answer = read_recent_managers(engine_db, session_names={})
    assert answer["available"] is True
    managers = answer["managers"]
    assert [row["id"] for row in managers] == [root_sid, sub_sid]
    assert [row["id"] for row in managers if row["is_primary"]] == [root_sid]
    root_entry, sub_entry = managers
    assert root_entry["is_primary"] is True
    assert sub_entry["is_primary"] is False
    assert sub_entry["recency"] > root_entry["recency"]
    fields = ("tenure_state", "tenure_number", "tenure_title", "started_at", "ended_at")
    assert tuple(root_entry[key] for key in fields) == ("open", root.number, root.title, root.started_at, None)
    assert tuple(sub_entry[key] for key in fields) == ("open", sub.number, sub.title, sub.started_at, None)
    assert root_entry["display_name"] == root.title
    assert sub_entry["display_name"] == sub.title


def test_stage_a_unified_rounds_notes_tags_decisions_and_ui_wiring(tmp_path: Path, monkeypatch):
    """Leg 9 Stage A alignment: unified Rounds+Starred (/api/v2/rounds?scope=conversation|all),
    include_cleared=True unstarred-but-noted recovery (without leaking unnoted/untagged cleared stars),
    tag meta on never-starred turns, full C8 note fields via MarkStore.put_note, on-demand
    GET /api/v2/notes/<kind>/<id> (Room.note include_captured=True) and GET /api/v2/decisions/<ruling_id>
    (Room.decision), deletion of unused GET /api/v2/decisions list, and zero idle engine FDs."""
    scripts_dir = str(V2_DIR.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from engine.desk import schema as desk_schema  # type: ignore[import-not-found]
    from engine.dk.store import Docket  # type: ignore[import-not-found]
    from engine.mark import MarkStore  # type: ignore[import-not-found]
    from engine.meta import index as meta_index  # type: ignore[import-not-found]
    from engine.msg.store import Mail  # type: ignore[import-not-found]
    from engine.room import Room  # type: ignore[import-not-found]
    from engine.store import Store, default_path  # type: ignore[import-not-found]

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    engine_db = default_path()
    sid = "cc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    other_sid = "cc-ffffffff-1111-2222-3333-444444444444"
    now_ms = v2db.now_ms()

    with Store.open(engine_db) as store:
        meta_index.ensure(store)
        Mail.ensure(store)
        Docket.ensure(store)
        desk_schema.ensure(store)
        docket = Docket(store)
        opened = docket.open(asker="program:[ap:KHCNY3]", decider="dan", program="[ap:KHCNY3]", refs=[{"kind": "page", "ref": "[ap:OEGSMU]"}])
        dec_id = opened["id"]

    ms = MarkStore.open(engine_db)
    try:
        ms.mark_migrated_for_test()
        ms.set_meta("round_reads_since", str(int(now_ms / 1000) - 60))
        ms.put_tag_def("tbug1", name="Bug", color="red")
        ms.put_tag_def("tarch1", name="Arch", color="blue")
        ms.set_mark(f"session:{sid}", "name", value="Manager-Session-399", meta={"manager_session": "399"})
        ms.set_mark(f"session:{other_sid}", "name", value="Other-Session", meta={})
        ms.set_mark(f"turn:{sid}@m2", "star", value="1", meta={"excerpt": "Assistant answer text", "speaker": "Assistant"})
        ms.set_mark(f"turn:{sid}@m2", "tag", value="tbug1")
        cap_json = json.dumps({"schemaVersion": 1, "text": "Full captured body for m2", "kind": "message"})
        ms.put_note("turn", f"{sid}@m2", text="Existing note body", captured=cap_json)
        ms.set_mark(f"turn:{other_sid}@m9", "star", value="1", meta={"excerpt": "Cross-conv starred item", "speaker": "Assistant"})
        ms.set_mark(f"turn:{other_sid}@m9", "tag", value="tarch1")

        # Unstarred-but-noted turn: star was set with rich meta, note added, then star cleared (retain=True)!
        ms.set_mark(
            f"turn:{other_sid}@m_unstarred_noted",
            "star",
            value="1",
            meta={
                "excerpt": "[desk:DR-20261212-001]\nTitle: Keep shared core\nProgram: [ap:KHCNY3]\n[/desk:DR-20261212-001]",
                "speaker": "Assistant",
                "role": "assistant",
                "seq": 14,
                "backend": "claude",
            },
        )
        ms.put_note("turn", f"{other_sid}@m_unstarred_noted", text="Follow up after Tower")
        ms.clear_mark(f"turn:{other_sid}@m_unstarred_noted", "star", retain=True)

        # Cleared star with NO note and NO tag: MUST NOT appear in All scope!
        ms.set_mark(f"turn:{other_sid}@m_cleared_only", "star", value="1", meta={"excerpt": "Should stay hidden"})
        ms.clear_mark(f"turn:{other_sid}@m_cleared_only", "star", retain=True)
    finally:
        ms.close()

    db_path = tmp_path / "v2.sqlite3"
    conn = v2db.open_rw(db_path)
    try:
        v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], title="Manager 399", state="open", created_at=now_ms - 5000, updated_at=now_ms)
        v2db.upsert_turn(conn, session_id=sid, role="user", ts=now_ms - 3000, text="Please check architecture", native_turn_id="m1")
        v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=now_ms - 1000, text="Assistant answer text", native_turn_id="m2")
        conn.commit()
    finally:
        conn.close()

    room_spy: list[str] = []
    orig_decision = Room.decision
    orig_note = Room.note
    monkeypatch.setattr(Room, "decision", lambda self, *a, **kw: (room_spy.append("decision"), orig_decision(self, *a, **kw))[1])
    monkeypatch.setattr(Room, "note", lambda self, *a, **kw: (room_spy.append("note"), orig_note(self, *a, **kw))[1])

    httpd = v2server.build_server(host="127.0.0.1", port=0, db_path=db_path, start_updater=False, history_db_path=None, quiet_logs=True)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        def req_json(method: str, path: str, payload: dict | None = None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                body = json.dumps(payload).encode("utf-8") if payload is not None else None
                hdrs = {"Content-Type": "application/json"} if payload is not None else {}
                c.request(method, path, body=body, headers=hdrs)
                r = c.getresponse()
                raw = r.read().decode("utf-8")
                return r.status, json.loads(raw) if raw.startswith("{") else {"raw": raw}
            finally:
                c.close()

        # 0. Universal /v2/<filename> static serving + Cache-Control: no-cache + nosniff.
        c_static = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            for asset in ("/v2/v2-widgets.css", "/v2/v2-marks-client.js", "/v2/v2-conversation-core.js", "/v2/v2-rounds-pane.js"):
                c_static.request("GET", asset)
                r_s = c_static.getresponse()
                _ = r_s.read()
                assert r_s.status == 200, f"expected 200 for {asset}, got {r_s.status}"
                assert r_s.getheader("Cache-Control") == "no-cache"
                assert r_s.getheader("X-Content-Type-Options") == "nosniff"
        finally:
            c_static.close()

        # 1. Conversation scope returns turns joined with Room stars, notes, tags, read state, and session marks overlay.
        st, conv_r = req_json("GET", f"/api/v2/rounds?scope=conversation&session={sid}")
        assert st == 200 and conv_r["ok"] is True and conv_r["scope"] == "conversation"
        assert len(conv_r["items"]) == 2
        asst = next(it for it in conv_r["items"] if it["subject"] == f"turn:{sid}@m2")
        assert asst["starred"] is True
        assert asst["note"] == "Existing note body"
        assert asst["tags"] == ["tbug1"]
        assert isinstance(asst["read"], bool) and asst["read"] is False
        assert conv_r["unread_count"] == 1
        tag_ids = {td["tag_id"] for td in conv_r["tag_defs"]}
        assert "tbug1" in tag_ids and "tarch1" in tag_ids

        # GET /api/v2/marks?session=<sid> overlays inline turn notes from RAM snapshot!
        st, sm_r = req_json("GET", f"/api/v2/marks?session={sid}")
        assert st == 200 and sm_r["turns"][f"turn:{sid}@m2"]["note"] == "Existing note body"

        # 2. All scope restores unstarred-but-noted metadata via include_cleared=True and NEVER leaks unnoted/untagged cleared stars!
        st, all_r = req_json("GET", "/api/v2/rounds?scope=all")
        assert st == 200 and all_r["ok"] is True and all_r["scope"] == "all"
        all_subs = {it["subject"]: it for it in all_r["items"]}
        assert f"turn:{sid}@m2" in all_subs and f"turn:{other_sid}@m9" in all_subs
        assert f"turn:{other_sid}@m_unstarred_noted" in all_subs
        assert f"turn:{other_sid}@m_cleared_only" not in all_subs
        unstarred_noted = all_subs[f"turn:{other_sid}@m_unstarred_noted"]
        assert unstarred_noted["starred"] is False
        assert unstarred_noted["note"] == "Follow up after Tower"
        assert "DR-20261212-001" in unstarred_noted["excerpt"]
        assert unstarred_noted["seq"] == 14
        assert unstarred_noted["role"] == "assistant"
        assert all_subs[f"turn:{other_sid}@m9"]["session_name"] == "Other-Session"
        assert all_subs[f"turn:{other_sid}@m9"]["tags"] == ["tarch1"]
        assert all_subs[f"turn:{other_sid}@m9"]["read"] is None

        # 3. Tagging a never-starred turn persists compact turn metadata so All scope displays its excerpt.
        st, t_tag = req_json("POST", "/api/v2/marks", {
            "action": "set",
            "subject": f"turn:{sid}@m1",
            "kind": "tag",
            "value": "tarch1",
        })
        assert st == 200 and t_tag["ok"] is True
        st, all_after_tag = req_json("GET", "/api/v2/rounds?scope=all")
        m1_all = next(it for it in all_after_tag["items"] if it["subject"] == f"turn:{sid}@m1")
        assert m1_all["starred"] is False and m1_all["tags"] == ["tarch1"]
        assert "Please check architecture" in m1_all["excerpt"]

        # 4. Full C8 note writes: base, operation_id, retry, parts, expected_version forwarded to MarkStore.put_note!
        st, w_note = req_json("POST", "/api/v2/marks", {
            "action": "set",
            "subject": f"turn:{sid}@m1",
            "kind": "note",
            "value": "Line A\nLine B",
            "base": "",
            "operation_id": "op-leg9-1",
            "parts": [{"kind": "dan", "authorship_source": "human_typed", "text": "Line A\nLine B", "source_refs": []}],
        })
        assert st == 200 and w_note["ok"] is True and w_note["outcome"] == "saved"
        v1 = w_note["version"]
        assert isinstance(v1, int) and v1 >= 1

        # Stale expected_version returns HTTP 409 conflict!
        st, bad_cas = req_json("POST", "/api/v2/marks", {
            "action": "set",
            "subject": f"turn:{sid}@m1",
            "kind": "note",
            "value": "Stale edit",
            "expected_version": v1 + 99,
        })
        assert st == 409 and bad_cas["ok"] is False

        # Concurrent edit with stale base triggers C8 displaced/merged outcome with kept_version_id!
        st, c8_conflict = req_json("POST", "/api/v2/marks", {
            "action": "set",
            "subject": f"turn:{sid}@m1",
            "kind": "note",
            "value": "Different line",
            "base": "Old divergent base",
            "operation_id": "op-leg9-2",
            "retry": True,
        })
        assert st == 200 and c8_conflict["outcome"] == "displaced" and c8_conflict["kept_version_id"]

        # Clear note cleanly.
        st, d_note = req_json("POST", "/api/v2/marks", {
            "action": "clear",
            "subject": f"turn:{sid}@m1",
            "kind": "note",
        })
        assert st == 200 and d_note["ok"] is True and d_note["text"] == "" and d_note["active"] is False

        # 5. On-demand saved note body via GET /api/v2/notes/<kind>/<id> -> Room.note(..., include_captured=True).
        st, note_r = req_json("GET", f"/api/v2/notes/turn/{sid}@m2?include_captured=1")
        assert st == 200 and note_r["ok"] is True and note_r["available"] is True
        assert "note" in room_spy
        assert note_r["note"]["text"] == "Existing note body"
        assert note_r["note"]["captured_body"]["text"] == "Full captured body for m2"

        # 6. Mark turn read via POST /api/v2/marks kind="read" updates unread_count cleanly.
        st, w_read = req_json("POST", "/api/v2/marks", {
            "action": "set",
            "subject": f"turn:{sid}@m2",
            "kind": "read",
            "value": True,
        })
        assert st == 200 and w_read["ok"] is True
        st, conv_r4 = req_json("GET", f"/api/v2/rounds?scope=conversation&session={sid}")
        assert conv_r4["unread_count"] == 0

        # 7. On-demand GET /api/v2/decisions/<ruling_id> calls Room.decision; old list /api/v2/decisions deleted (404)!
        st_old, _ = req_json("GET", "/api/v2/decisions")
        assert st_old == 404
        st_dec, dec_r = req_json("GET", f"/api/v2/decisions/{dec_id}")
        assert st_dec == 200 and dec_r["ok"] is True and dec_r["available"] is True
        assert "decision" in room_spy
        assert dec_r["decision"]["id"] == dec_id

        # 8. Zero idle engine FDs after all reads and writes!
        st, health = req_json("GET", "/api/v2/health")
        assert st == 200 and health["engine_fds"] == 0
    finally:
        httpd.shutdown()
        httpd.server_close()
        httpd.v2_reader.close()
        thread.join(timeout=2)

    forbidden = "engine" + ".sqlite3"
    for py_file in V2_DIR.glob("*.py"):
        assert forbidden not in py_file.read_text(encoding="utf-8"), f"hardcoded engine DB name in {py_file.name}"


def test_v2_js_in_place_turn_patcher_and_desk_filter():
    """Node unit test: patchTurnNode patches turns in place (preserving node identity, open thinking <details>,
    open tool drawers, and active text selection), and deskEntriesFor parses Desk stamps in both scopes."""
    import subprocess

    script = r"""
const fs = require('fs');
const vm = require('vm');

class FakeClassList {
  constructor() { this._set = new Set(); }
  add(...xs) { xs.forEach(x => x && this._set.add(x)); }
  remove(...xs) { xs.forEach(x => this._set.delete(x)); }
  contains(x) { return this._set.has(x); }
  toggle(x, force) {
    if (force === undefined) { if (this._set.has(x)) { this._set.delete(x); return false; } this._set.add(x); return true; }
    if (force) { this._set.add(x); return true; }
    this._set.delete(x); return false;
  }
}

class FakeNode {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase();
    this.ownerDocument = doc;
    this.children = [];
    this.parentNode = null;
    this.dataset = {};
    this.style = {};
    this.hidden = false;
    this.open = false;
    this.classList = new FakeClassList();
    this._attrs = {};
    this._text = '';
    this._html = '';
  }
  get className() { return [...this.classList._set].join(' '); }
  set className(v) { this.classList._set = new Set(String(v || '').split(/\s+/).filter(Boolean)); }
  get textContent() { return this._text; }
  set textContent(v) { this._text = String(v ?? ''); this.children = []; }
  get innerHTML() { return this._html; }
  set innerHTML(v) { this._html = String(v ?? ''); }
  get firstChild() { return this.children[0] || null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const i = this.parentNode.children.indexOf(this);
    return i >= 0 ? (this.parentNode.children[i + 1] || null) : null;
  }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return this._attrs[k] ?? null; }
  append(...nodes) {
    for (const n of nodes) {
      if (typeof n === 'string') { this._text += n; continue; }
      if (n.tagName === '#FRAGMENT') { this.append(...n.children); continue; }
      if (n.parentNode) n.remove();
      n.parentNode = this;
      this.children.push(n);
    }
  }
  insertBefore(n, ref) {
    if (n.parentNode) n.remove();
    n.parentNode = this;
    const idx = ref ? this.children.indexOf(ref) : -1;
    if (idx < 0) this.children.push(n);
    else this.children.splice(idx, 0, n);
  }
  replaceChildren(...nodes) {
    for (const c of this.children) c.parentNode = null;
    this.children = [];
    this.append(...nodes);
  }
  remove() {
    if (!this.parentNode) return;
    const i = this.parentNode.children.indexOf(this);
    if (i >= 0) this.parentNode.children.splice(i, 1);
    this.parentNode = null;
  }
  contains(other) {
    let cur = other;
    while (cur) { if (cur === this) return true; cur = cur.parentNode; }
    return false;
  }
  closest(sel) {
    const cls = sel.startsWith('.') ? sel.slice(1) : null;
    let cur = this;
    while (cur) { if (cls && cur.classList.contains(cls)) return cur; cur = cur.parentNode; }
    return null;
  }
  querySelector(sel) {
    const cls = sel.startsWith('.') ? sel.slice(1) : null;
    for (const c of this.children) {
      if (cls && c.classList.contains(cls)) return c;
      const deep = c.querySelector(sel);
      if (deep) return deep;
    }
    return null;
  }
}

let activeSelection = { isCollapsed: true, anchorNode: null, focusNode: null };
const fakeDoc = {
  createElement(tag) { return new FakeNode(tag, fakeDoc); },
  createDocumentFragment() { return new FakeNode('#fragment', fakeDoc); },
  getSelection() { return activeSelection; },
};

const sandbox = {
  console,
  globalThis: null,
  document: fakeDoc,
  window: { addEventListener() {}, removeEventListener() {} },
  setTimeout, clearTimeout, setInterval, clearInterval,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
for (const file of ['markdown.js', 'v2-marks-client.js', 'v2-conversation-core.js', 'v2-rounds-pane.js']) {
  vm.runInContext(fs.readFileSync(process.argv[1] + '/' + file, 'utf8'), sandbox, { filename: file });
}

// 1. Test patchTurnNode in-place preservation of DOM node identity, open thinking <details>, open tool drawer, and selection!
const ctx = {
  doc: fakeDoc,
  thinkingAllOpen: () => false,
  isMarkableTurn: () => true,
  isProseRound: t => t.role === 'assistant',
  isTurnRead: () => false,
  postMark: async () => ({}),
  setStatus: () => {},
  openNoteForTurn: () => {},
  openTagPopover: () => {},
  toggleInlineToolDetail: async () => {},
  paintTurnMarkControls: () => {},
};
const turn1 = {
  seq: 1, role: 'assistant', subject: 'turn:cc-1@m1', ts: 1000,
  text: 'Initial streaming text', thinking: 'Thought 1',
  tools: [{ id: 'call-1', name: 'read_file', status: 'running', in_preview: 'a.py', in_bytes: 10, out_bytes: 0 }],
};
const node = sandbox.opcV2Conversation.patchTurnNode(null, 'cc-1', turn1, ctx);
// Simulate user opening thinking <details> and opening inline tool detail drawer:
node._v2Slots.thinkDet.open = true;
const toolCard = node._v2Slots.toolCards.get('call-1');
const fakeDrawer = fakeDoc.createElement('div');
fakeDrawer.className = 'v2-tool-detail';
toolCard.append(fakeDrawer);

// Patch streaming update in place:
const turn2 = {
  ...turn1,
  text: 'Updated final text',
  thinking: 'Thought 1 + more',
  tools: [{ id: 'call-1', name: 'read_file', status: 'ok', in_preview: 'a.py', in_bytes: 10, out_bytes: 42 }],
};
const patched = sandbox.opcV2Conversation.patchTurnNode(node, 'cc-1', turn2, ctx);
if (patched !== node) throw new Error('Expected exact same turn DOM node (in-place patch)');
if (node._v2Slots.thinkDet.open !== true) throw new Error('Thinking <details> open state was destroyed');
if (node._v2Slots.toolCards.get('call-1') !== toolCard) throw new Error('Tool card node was replaced');
if (!toolCard.querySelector('.v2-tool-detail')) throw new Error('Open tool detail drawer was destroyed');
if (node._v2Slots.proseEl._v2RawText !== 'Updated final text') throw new Error('Prose text did not update');

// Simulate active selection inside proseEl: patchTurnNode MUST defer prose replacement!
activeSelection = { isCollapsed: false, anchorNode: node._v2Slots.proseEl, focusNode: node._v2Slots.proseEl };
const turn3 = { ...turn2, text: 'Third update while selected' };
sandbox.opcV2Conversation.patchTurnNode(node, 'cc-1', turn3, ctx);
if (node._v2Slots.proseEl._v2RawText !== 'Updated final text') throw new Error('Prose was clobbered during active selection');
if (node._v2Slots.proseEl._v2DeferredText !== 'Third update while selected') throw new Error('Deferred prose text not recorded');

// 2. Test Desk-stamped turn filter (deskEntriesFor) on stamped, legacy, and incidental mentions!
const stamped = sandbox.opcV2Rounds.deskEntriesFor({
  desk_source: 'Desk-030 writes:\n[desk:DR-20261212-001]\nTitle: Adopt direct-mount V2\nProgram: [ap:KHCNY3]\nOutcome: to-dan\nState: active\n[/desk:DR-20261212-001]',
});
if (stamped.length !== 1 || stamped[0].id !== 'DR-20261212-001' || stamped[0].program !== '[ap:KHCNY3]') {
  throw new Error('Failed to parse stamped Desk entry: ' + JSON.stringify(stamped));
}
const incidental = sandbox.opcV2Rounds.deskEntriesFor({ excerpt: 'Dan mentioned DR-20261212-001 in plain prose' });
if (incidental.length !== 0) {
  throw new Error('Incidental DR mention must not match Desk filter: ' + JSON.stringify(incidental));
}
console.log('JS_OK');
"""
    res = subprocess.run(
        ["node", "-e", script, str(V2_DIR / "static")],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert res.returncode == 0, f"Node JS test failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"
    assert "JS_OK" in res.stdout


_MARKSTORE_READ_METHODS = (
    "get_meta",
    "revision",
    "list_marks",
    "list_notes",
    "note_versions",
    "get_mark",
    "get_note",
    "get_view",
    "list_views",
    "list_tag_defs",
)


def _spy_markstore_reads(monkeypatch, calls: list[str]) -> None:
    """Record (and delegate) every MarkStore read-method call; production manager-v2 must make none."""
    from engine.mark import MarkStore  # type: ignore[import-not-found]

    for name in _MARKSTORE_READ_METHODS:
        original = getattr(MarkStore, name)

        def spy(self, *args, _name=name, _original=original, **kwargs):
            calls.append(_name)
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(MarkStore, name, spy)


def test_marks_bridge_room_only_prestate_zero_markstore_reads(tmp_path: Path, monkeypatch):
    """Every V2 bridge read and POST pre-state goes through Room only; zero MarkStore read methods fire; 0 idle engine FDs."""
    import marks_bridge

    scripts_dir = V2_DIR.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from engine.mark import MarkStore  # type: ignore[import-not-found]

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)

    calls: list[str] = []
    _spy_markstore_reads(monkeypatch, calls)
    sid = "ses_abcdef0123456789"
    turn_subj = f"turn:{sid}@msg_room_prestate"
    prog_subj = "program:[ap:KHCNY3]"
    sess_subj = f"session:{sid}"
    capture = {"text": "Room-only pre-state reply", "role": "assistant", "ts": 1793566300000, "seq": 3}

    def mut(payload: dict) -> dict:
        return marks_bridge.mutate_mark(engine_db, payload)

    try:
        # Read paths: Room.marks / Room.notes / Room.mark_revisions only.
        assert marks_bridge.read_global_marks(engine_db)["available"] is True
        assert marks_bridge.read_session_marks(engine_db, sid)["available"] is True
        assert marks_bridge.read_turn_items(engine_db)["available"] is True

        # Write paths: pre-state must come from Room, mutation from MarkStore.
        tag_id = mut({"action": "create_tag", "name": "Room only", "color": "green"})["tag_def"]["tag_id"]
        assert mut({"action": "set", "subject": turn_subj, "kind": "read", "value": True})["value"] is True
        assert mut({"action": "toggle", "subject": turn_subj, "kind": "read"})["value"] is False
        first = mut({"action": "set", "subject": turn_subj, "kind": "star", "capture": capture})
        assert first["saved"] == "captured"
        assert mut({"action": "set", "subject": turn_subj, "kind": "star", "capture": capture})["saved"] == "existing"
        assert mut({"action": "toggle", "subject": turn_subj, "kind": "star"})["active"] is False
        restored = mut({"action": "toggle", "subject": turn_subj, "kind": "star"})
        assert (restored["active"], restored["saved"]) == (True, "restored")
        assert mut({"action": "toggle", "subject": prog_subj, "kind": "star"})["active"] is True
        assert mut({"action": "set", "subject": prog_subj, "kind": "keep"})["active"] is True
        assert mut({"action": "toggle", "subject": prog_subj, "kind": "showcase"})["active"] is True
        assert mut({"action": "toggle", "subject": prog_subj, "kind": "bookmark"})["active"] is True
        assert mut({"action": "set", "subject": prog_subj, "kind": "tag", "value": tag_id})["active"] is True
        assert mut({"action": "set", "subject": sess_subj, "kind": "name", "value": "Room Only Name"})["value"] == "Room Only Name"
        assert mut({"action": "set", "subject": turn_subj, "kind": "note", "value": "typed note"})["text"] == "typed note"
    finally:
        monkeypatch.undo()

    assert calls == [], f"manager-v2 must never call MarkStore read methods, saw: {calls}"
    assert v2server.inspect_process_fds()["engine_fds"] == 0

    # Verified with MarkStore reads only after the spied window closed.
    ms = MarkStore.open(engine_db)
    try:
        assert ms.get_mark(turn_subj, "star") is not None
        assert ms.get_mark(turn_subj, "star").cleared_at is None
        assert ms.get_mark(prog_subj, "keep") is not None
        assert ms.get_mark(prog_subj, "showcase") is not None
        assert ms.get_mark(prog_subj, "bookmark") is not None
        assert ms.get_mark(prog_subj, "tag", value=tag_id) is not None
        assert ms.get_mark(f"session:{sid}", "name").value == "Room Only Name"
        assert ms.get_note("turn", turn_subj[len("turn:"):]).text == "typed note"
    finally:
        ms.close()


def test_marks_bridge_room_failure_never_falls_back_to_markstore(tmp_path: Path, monkeypatch):
    """A Room read failure fails the bridge loudly: no MarkStore read fallback, no write on unknown pre-state, 0 leaked FDs."""
    import marks_bridge

    scripts_dir = V2_DIR.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from engine.mark import MarkStore  # type: ignore[import-not-found]
    from engine.room import Room  # type: ignore[import-not-found]

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)
    prog_subj = "program:[ap:KHCNY3]"

    reads: list[str] = []
    _spy_markstore_reads(monkeypatch, reads)

    def broken_marks(self, *args, **kwargs):
        return {
            "ok": False,
            "data": None,
            "items": [],
            "has_more": False,
            "next_cursor": None,
            "error": {"code": "unknown_coverage", "message": "store silent"},
        }

    monkeypatch.setattr(Room, "marks", broken_marks)
    try:
        with pytest.raises(marks_bridge.MarkBridgeError) as read_fail:
            marks_bridge.read_global_marks(engine_db)
        assert read_fail.value.code == 502
        with pytest.raises(marks_bridge.MarkBridgeError) as write_fail:
            marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": prog_subj, "kind": "star"})
        assert write_fail.value.code == 502
    finally:
        monkeypatch.undo()

    assert reads == [], f"Room failure must never fall back to MarkStore reads, saw: {reads}"
    assert v2server.inspect_process_fds()["engine_fds"] == 0
    ms = MarkStore.open(engine_db)
    try:
        assert ms.get_mark(prog_subj, "star") is None, "unknown pre-state must never be written blind"
    finally:
        ms.close()


def test_marks_post_room_prestate_preserves_v1_toggle_restore_semantics(tmp_path: Path):
    """POST toggle/restore/keep/tag/name behavior stays exactly V1 while its pre-state is read through Room."""
    import marks_bridge

    scripts_dir = V2_DIR.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from engine.mark import MarkStore  # type: ignore[import-not-found]

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)
    sid = "ses_abcdef0123456789"
    sess_subj = f"session:{sid}"
    turn_subj = f"turn:{sid}@msg_toggle"
    prog_subj = "program:[ap:KHCNY3]"
    capture = {"text": "toggle reply", "role": "assistant", "ts": 1793566300000, "seq": 1}

    def mut(payload: dict) -> dict:
        return marks_bridge.mutate_mark(engine_db, payload)

    # read: absent → True → False → True; set/clear; non-bool set refused.
    assert mut({"action": "toggle", "subject": turn_subj, "kind": "read"})["value"] is True
    assert mut({"action": "toggle", "subject": turn_subj, "kind": "read"})["value"] is False
    assert mut({"action": "toggle", "subject": turn_subj, "kind": "read"})["value"] is True
    assert mut({"action": "clear", "subject": turn_subj, "kind": "read"})["value"] is None
    assert mut({"action": "set", "subject": turn_subj, "kind": "read", "value": True})["value"] is True
    with pytest.raises(marks_bridge.MarkBridgeError) as bad_read:
        mut({"action": "set", "subject": turn_subj, "kind": "read", "value": "yes"})
    assert bad_read.value.code == 400

    # turn star: captured → existing → cleared → restored.
    first = mut({"action": "set", "subject": turn_subj, "kind": "star", "capture": capture})
    assert (first["active"], first["saved"]) == (True, "captured")
    assert mut({"action": "set", "subject": turn_subj, "kind": "star", "capture": capture})["saved"] == "existing"
    assert mut({"action": "toggle", "subject": turn_subj, "kind": "star"})["active"] is False
    restored = mut({"action": "toggle", "subject": turn_subj, "kind": "star"})
    assert (restored["active"], restored["saved"]) == (True, "restored")

    # keep requires an active star (V1 invariant) and clears only alongside one.
    with pytest.raises(marks_bridge.MarkBridgeError) as no_star:
        mut({"action": "set", "subject": prog_subj, "kind": "keep"})
    assert no_star.value.code == 404
    assert mut({"action": "toggle", "subject": prog_subj, "kind": "star"})["active"] is True
    assert mut({"action": "set", "subject": prog_subj, "kind": "keep"})["active"] is True
    assert mut({"action": "clear", "subject": prog_subj, "kind": "keep"})["active"] is False
    assert mut({"action": "toggle", "subject": prog_subj, "kind": "star"})["active"] is False

    # showcase and bookmark toggles.
    assert mut({"action": "toggle", "subject": prog_subj, "kind": "showcase"})["active"] is True
    assert mut({"action": "toggle", "subject": prog_subj, "kind": "showcase"})["active"] is False
    assert mut({"action": "set", "subject": sess_subj, "kind": "showcase"})["active"] is True
    assert mut({"action": "toggle", "subject": prog_subj, "kind": "bookmark"})["active"] is True
    assert mut({"action": "toggle", "subject": prog_subj, "kind": "bookmark"})["active"] is False

    # shared tags: unknown id is 404; set/toggle round-trips.
    tag_id = mut({"action": "create_tag", "name": "Toggle tag", "color": "blue"})["tag_def"]["tag_id"]
    with pytest.raises(marks_bridge.MarkBridgeError) as unknown_tag:
        mut({"action": "set", "subject": prog_subj, "kind": "tag", "value": "zzzz"})
    assert unknown_tag.value.code == 404
    assert mut({"action": "set", "subject": prog_subj, "kind": "tag", "value": tag_id})["active"] is True
    assert mut({"action": "toggle", "subject": prog_subj, "kind": "tag", "value": tag_id})["active"] is False
    assert mut({"action": "toggle", "subject": prog_subj, "kind": "tag", "value": tag_id})["active"] is True

    # session name: set/clear preserves manager_session metadata seeded out-of-band (as V1 stores it).
    ms = MarkStore.open(engine_db)
    try:
        ms.set_mark(sess_subj, "name", value="", meta={"manager_session": "399"})
    finally:
        ms.close()
    assert mut({"action": "set", "subject": sess_subj, "kind": "name", "value": "Named Once"})["value"] == "Named Once"
    assert mut({"action": "clear", "subject": sess_subj, "kind": "name"})["value"] is None
    g = marks_bridge.read_global_marks(engine_db)
    assert g["sessions"][sid]["manager_session"] == "399"
    assert g["sessions"][sid]["name"] is None

    assert v2server.inspect_process_fds()["engine_fds"] == 0


def test_updater_forwards_room_card_summary_without_extra_room_calls(tmp_path: Path, monkeypatch):
    """V2Updater forwards Room.programs() card_summary straight into RAM (one programs read, zero per-program N+1 calls)."""
    summary = {"text": "Waiting on the seal, then done", "source": "progress", "at": 1793566300.0}
    calls: list[str] = []

    class FakeRoom:
        def programs(self, **kwargs):
            calls.append("programs")
            return {
                "ok": True,
                "items": [
                    {
                        "program": "[ap:KHCNY3]",
                        "name": "Manager App v2",
                        "kind": "quick",
                        "status": "running",
                        "turn_live": True,
                        "card_summary": dict(summary),
                        "active_sessions": [],
                        "counts": {"sessions": 1},
                    },
                    {
                        "program": "[ap:NOSMRY]",
                        "name": "No summary program",
                        "kind": "full",
                        "status": "done",
                        "turn_live": False,
                        "active_sessions": [],
                        "counts": {"sessions": 0},
                    },
                ],
                "has_more": False,
                "next_cursor": None,
            }

        def sessions(self, **kwargs):
            calls.append("sessions")
            return {"ok": True, "items": [], "has_more": False, "next_cursor": None}

        def program(self, *args, **kwargs):  # a per-program re-read would be the N+1 this test forbids
            calls.append("program")
            raise AssertionError("V2Updater must not re-read each program")

    monkeypatch.setattr(v2updater.marks_bridge, "read_recent_managers", lambda *a, **kw: {"available": False})
    updater = v2updater.V2Updater(db_path=tmp_path / "v2.sqlite3", reader=None, engine_db_path=tmp_path / "engine.sqlite3")
    try:
        updater._load_room_full(FakeRoom(), {})
    finally:
        updater.stop()

    by_handle = {p["handle"]: p for p in updater._room_programs}
    assert by_handle["[ap:KHCNY3]"]["card_summary"] == summary
    assert by_handle["[ap:NOSMRY]"]["card_summary"] is None
    assert calls == ["programs", "sessions"], f"unexpected extra Room calls: {calls}"

    rdr = v2reader.V2Reader(tmp_path / "v2.sqlite3", history_db_path=None)
    try:
        rdr.notify(set(), programs_snapshot=list(updater._room_programs), room_sessions={})
        payload = rdr.get_programs()
        got = {p["handle"]: p for p in payload["programs"]}
        assert got["[ap:KHCNY3]"]["card_summary"] == summary
        assert "card_sentence" not in got["[ap:KHCNY3]"]
    finally:
        rdr.close()


def test_marks_witness_reads_room_mark_revisions_only(tmp_path: Path):
    """The witness and round_reads_since come from Room.mark_revisions (rev:round-reads; the dead round-reads-since spelling is gone)."""
    import marks_bridge

    scripts_dir = V2_DIR.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from engine.mark import MarkStore  # type: ignore[import-not-found]
    from engine.room import Room  # type: ignore[import-not-found]

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)
    ms = MarkStore.open(engine_db)
    try:
        ms.set_meta("round_reads_since", "1793566384.5")
        ms.set_meta("rev:stars", "4")
        ms.set_meta("rev:item-favorites", "2")
        ms.set_meta("rev:turn", "9")
        ms.set_meta("rev:round-reads:opencode:ses_abc", "7")
    finally:
        ms.close()

    assert hasattr(Room, "mark_revisions"), "Room.mark_revisions (T1) must be landed before the V2 witness can read it"
    room = Room.open(engine_db)
    try:
        witness = dict(marks_bridge.read_marks_witness(room))
        assert witness["round_reads_since"] == "1793566384.5"
        assert witness["rev:stars"] == "4"
        assert witness["rev:item-favorites"] == "2"
        assert witness["rev:turn"] == "9"
        assert witness["rev:round-reads"] == "0"
        assert "rev:round-reads-since" not in witness
        assert marks_bridge._read_round_reads_since(room) == pytest.approx(1793566384.5)
        snap = marks_bridge.read_global_marks(engine_db, room=room)
        assert snap["round_reads_since"] == pytest.approx(1793566384.5)
        assert dict(snap["witness"]) == witness
    finally:
        room.store.close()
    assert v2server.inspect_process_fds()["engine_fds"] == 0


def test_create_tag_never_revives_a_cleared_tag_id(tmp_path: Path, monkeypatch):
    """create_tag allocation sees cleared definitions through Room (include_cleared=True): a colliding id is skipped, never revived."""
    import marks_bridge

    scripts_dir = V2_DIR.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from engine.mark import MarkStore  # type: ignore[import-not-found]

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)

    # A cleared definition holding the exact id the allocator will try first.
    ms = MarkStore.open(engine_db)
    try:
        ms.put_tag_def("aaaaaaaa", name="Retired tag", color="gray")
        ms.delete_tag_def("aaaaaaaa")
    finally:
        ms.close()

    # Deterministic allocation: candidate 1 "aaaaaaaa" collides with the cleared def, candidate 2 "bbbbbbbb" is free.
    chars = iter(["a"] * 8 + ["b"] * 8)
    monkeypatch.setattr(marks_bridge.secrets, "choice", lambda alphabet: next(chars))

    created = marks_bridge.mutate_mark(engine_db, {"action": "create_tag", "name": "Fresh tag", "color": "green"})
    assert created["ok"] is True
    assert created["tag_def"]["tag_id"] == "bbbbbbbb"

    ms = MarkStore.open(engine_db)
    try:
        defs = {d.tag_id: d for d in ms.list_tag_defs(include_cleared=True)}
        assert defs["aaaaaaaa"].cleared_at is not None, "the cleared tag id must stay cleared"
        assert defs["aaaaaaaa"].name == "Retired tag"
        assert defs["bbbbbbbb"].cleared_at is None
        assert defs["bbbbbbbb"].name == "Fresh tag"
    finally:
        ms.close()
    assert v2server.inspect_process_fds()["engine_fds"] == 0
