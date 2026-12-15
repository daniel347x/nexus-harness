"""Targeted tests for Manager App v2: schema, delta tailing, compaction, LRU reader, tool fetch, pruning, HTTP."""
from __future__ import annotations

import concurrent.futures
import gzip
import hashlib
import http.client
import importlib.util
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
import parsers as v2parsers
import reader as v2reader


def _load_v2_server():
    """Load manager-v2/server.py under a test-private module name.

    A plain ``import server`` claims the process-global ``server`` name, so a batched run with
    the transcription pane's tests hands them this V2 server (no LaunchRows/Handler/ItemStars)
    instead of their own. The unique name leaves their ``server`` binding untouched whichever
    file pytest imports first. Loading it here also keeps server.py's scripts-path setup ahead
    of the imports that rely on it (tool_fetch -> adapters).
    """
    name = "manager_v2_server_under_test"
    spec = importlib.util.spec_from_file_location(name, V2_DIR / "server.py")
    assert spec is not None and spec.loader is not None, f"cannot load {V2_DIR / 'server.py'}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


v2server = _load_v2_server()
import tool_fetch
import updater as v2updater
from claude_headless.agy_result_codec import partition_utf8, render_chunks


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

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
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

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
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
    payload_raw = huge_payload.encode("utf-8")
    frame = render_chunks({"native_session_id": brain_uuid, "tool_call_id": "call_1",
                           "result_id": "result-deadbeef-1111", "tool_name": "mcp_workflowy_node",
                           "original_error": {"state": "not_error", "native_error": None},
                           "source_bytes": len(payload_raw),
                           "source_sha256": hashlib.sha256(payload_raw).hexdigest(),
                           "context_epoch": 0},
                          partition_utf8(payload_raw, budget=len(payload_raw)), version=2)[0]
    steps = [
        {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-12T01:30:00Z", "content": "<USER_REQUEST>\nBuild V2 fast.\n</USER_REQUEST>"},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-12T01:30:01Z", "model": "gemini-4-neon-xhigh",
         "thinking": "Let me read the node.", "input_tokens": 500, "output_tokens": 50, "cache_read_tokens": 0,
         "tool_calls": [{"name": "mcp_workflowy_node", "args": {"verb": "read", "params": {"node_handle": "[ap:TEST01]"}}}]},
        {"step_index": 2, "type": "GENERIC", "created_at": "2026-12-12T01:30:02Z", "status": "DONE",
         "content": "[result-deadbeef-1111] retained, not yet delivered (20000 B, 1 chunk); auto-injecting next step."},
        {"step_index": 3, "type": "USER_INPUT", "created_at": "2026-12-12T01:30:02Z", "status": "DONE",
         "content": '<USER_REQUEST>\n' + frame + "\n</USER_REQUEST>"},
        {"step_index": 4, "type": "PLANNER_RESPONSE", "created_at": "2026-12-12T01:30:03Z", "model": "gemini-4-neon-xhigh",
         "content": "Read it! Ready to proceed."},
    ]
    tpath.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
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

    httpd = v2server.build_server(host="127.0.0.1", port=0, db_path=db_path, start_updater=False, quiet_logs=True)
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
        "start_updater=False, quiet_logs=False)\n"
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

    def _spy(path: Path, changed_seqs: dict[str, int], **kwargs) -> bool:
        ingest_calls.append(str(path))
        return orig_ingest(path, changed_seqs, **kwargs)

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

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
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

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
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
    programs_js = (V2_DIR / "static" / "v2-programs-pane.js").read_text(encoding="utf-8")
    conv_js = (V2_DIR / "static" / "v2-conversation-core.js").read_text(encoding="utf-8")
    rounds_js = (V2_DIR / "static" / "v2-rounds-pane.js").read_text(encoding="utf-8")
    filter_js = (V2_DIR.parent / "transcription-pane" / "static" / "tag-filter.js").read_text(encoding="utf-8")

    # Standalone index.html mounts the exact shared direct-mount modules; Stage B's Programs pane owns
    # the programs list, filters, detail view and the yellow turn-live legend inside v2-programs-pane.js.
    assert 'src="v2-programs-pane.js"' in html
    assert 'id="v2-programs-host"' in html
    assert "Yellow border = active turn right now" in programs_js
    assert 'href="v2-widgets.css"' in html
    assert 'src="v2-marks-client.js"' in html
    assert 'src="v2-conversation-core.js"' in html
    assert 'src="v2-rounds-pane.js"' in html
    assert 'id="v2-conv-host"' in html
    assert 'id="v2-rounds-host"' in html
    assert "v2-programs-list" in programs_js and "v2-program-detail-view" in programs_js
    assert "v2-prog-filters" in programs_js and "v2-back-btn" in programs_js
    assert 'id="v2-tag-popover"' not in html  # owned by v2-marks-client.js

    # ALLOWED_STATIC registers every universal /v2/<filename> direct-mount asset.
    for asset in ("v2-widgets.css", "v2-marks-client.js", "v2-programs-pane.js", "v2-conversation-core.js", "v2-rounds-pane.js", "markdown.js"):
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
            assert s.startswith((".v2-mount", ".v2-programs-mount", ".v2-conv-mount", ".v2-rounds-mount")), f"Unscoped rule in v2-widgets.css: {s!r}"
            assert not re.match(r"^(?::root|html|body|\*|a|button|input|select)\b", s)

    assert 'data-turn-live="true"' in widgets_css
    assert 'data-turn-live="true"' not in css
    assert 'data-running="true"' not in css
    assert "mountV2Programs" in app_js
    assert "mountV2Conversation" in app_js and "mountV2Rounds" in app_js
    assert "embed-conversation" not in app_js and "embed-rounds" not in app_js
    assert "openProgramDetail" in programs_js and "closeProgramDetail" in programs_js
    assert "card.dataset.turnLive" in programs_js
    assert "fmtMeasuredAt" in marks_js and "deskMessageEntries" in marks_js
    assert "patchTurnNode" in conv_js and "opc-glare" in conv_js
    assert "used · " in conv_js and "left (" in conv_js and "ctx.measured_at" in conv_js
    assert "v2-mark-btn" in conv_js and "v2-read-btn" in conv_js and "v2-reply-btn" in conv_js
    assert "dataset.excluded" in rounds_js and "dataset.required" in rounds_js
    assert "tag-filter.js" in rounds_js and "tagFilter.matches" in rounds_js and "tagFilter.wire" in rounds_js
    assert "matchesTagFilter" not in rounds_js and "wireTagChip" not in rounds_js
    assert "contextmenu" in filter_js and "pointerdown" in filter_js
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

    rdr = v2reader.V2Reader(v2_path, engine_db_path=None)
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
        # Leg 11 Item 7: one single Room.marks(subject="session:<sid>") drain supplies the name marks.
        assert sum(1 for kind, _, kw in room_calls if kind == "marks" and kw.get("subject") == f"session:{cc_sid}") == 1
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

    httpd = v2server.build_server(host="127.0.0.1", port=0, db_path=db_path, start_updater=False, quiet_logs=True)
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

    httpd = v2server.build_server(host="127.0.0.1", port=0, db_path=db_path, start_updater=False, quiet_logs=True)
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
  baseURI: 'http://fixture.invalid/',
  createElement(tag) { return new FakeNode(tag, fakeDoc); },
  createDocumentFragment() { return new FakeNode('#fragment', fakeDoc); },
  getSelection() { return activeSelection; },
};

const sandbox = {
  console,
  URL,
  globalThis: null,
  document: fakeDoc,
  window: { addEventListener() {}, removeEventListener() {} },
  setTimeout, clearTimeout, setInterval, clearInterval,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
for (const file of ['markdown.js', 'v2-marks-client.js', 'v2-conversation-core.js', 'v2-rounds-pane.js']) {
  vm.runInContext(fs.readFileSync(process.argv[1] + '/' + file, 'utf8'), sandbox, { filename: file,
    importModuleDynamically: () => import('data:text/javascript;base64,' +
      fs.readFileSync(require('path').join(process.argv[1], '../../transcription-pane/static/tag-filter.js')).toString('base64')) });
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
        ["node", "--experimental-vm-modules", "-e", script, str(V2_DIR / "static")],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert res.returncode == 0, f"Node JS test failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"
    assert "JS_OK" in res.stdout



# ---------------------------------------------------------------------------
# Leg 11 regression suite.
#
# Items 1-7 and 9 of the Leg 11 change set: jumpToTurn E2E Node integration, C8
# note editor Python + Node contracts, _sync_claude idle/pre-cutoff watchlist,
# operational seams (Room sync health, witness-only mark refresh, paged
# Room.sessions, lost-invalidation race, prune atomicity, delta window / reset
# convergence), D1 Manager-only read dots + stale RAM resurrection, Room.turns
# fallback, single _drain_room_marks, and Track 2 /m scroll + poll stability.
# Node tests share one fake DOM harness below.
# ---------------------------------------------------------------------------

_JS_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const STATIC_DIR = process.argv[1];
const REPO_ROOT = process.argv[2];

function ok(cond, msg) { if (!cond) throw new Error('ASSERT: ' + msg); }
function eq(actual, expected, msg) {
  if (actual !== expected) throw new Error('ASSERT ' + (msg || 'eq') + ': expected ' + JSON.stringify(expected) + ' got ' + JSON.stringify(actual));
}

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
    this.tagName = String(tag).toUpperCase();
    this.ownerDocument = doc;
    this.children = [];
    this.parentNode = null;
    this.dataset = {};
    this.style = {};
    this._attrs = {};
    this._listeners = new Map();
    this.classList = new FakeClassList();
    this.hidden = false;
    this.open = false;
    this.value = '';
    this.checked = false;
    this.selected = false;
    this.disabled = false;
    this.title = '';
    this.type = '';
    this.id = '';
    this.textContent = '';
    this.placeholder = '';
    this.maxLength = 0;
    this.spellcheck = true;
    this.autocomplete = '';
    this.tabIndex = 0;
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.scrollIntoViewCalls = 0;
    this.lastScrollIntoView = null;
    this.offsetWidth = 240;
    this.offsetHeight = 120;
    this._html = '';
    this._rect = { left: 10, top: 40, bottom: 60, right: 40, width: 30, height: 20 };
  }
  get className() { return [...this.classList._set].join(' '); }
  set className(v) { this.classList._set = new Set(String(v || '').split(/\s+/).filter(Boolean)); }
  get textContent() { return this._text || ''; }
  set textContent(v) { this._text = String(v ?? ''); this.children = []; }
  get innerHTML() { return this._html; }
  set innerHTML(v) { this._html = String(v ?? ''); }
  get firstChild() { return this.children[0] || null; }
  get clientHeight() { return 300; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const i = this.parentNode.children.indexOf(this);
    return i >= 0 ? (this.parentNode.children[i + 1] || null) : null;
  }
  get isConnected() {
    let n = this;
    while (n) { if (n === this.ownerDocument.body) return true; n = n.parentNode; }
    return false;
  }
  setAttribute(k, v) { this._attrs[k] = String(v); if (k === 'class') this.className = v; if (k === 'id') this.id = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  removeAttribute(k) { delete this._attrs[k]; }
  append(...nodes) {
    for (const n of nodes) {
      if (typeof n === 'string') { this._text = (this._text || '') + n; continue; }
      if (!n) continue;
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
    this._text = '';
    this.append(...nodes);
  }
  remove() {
    if (!this.parentNode) return;
    const i = this.parentNode.children.indexOf(this);
    if (i >= 0) this.parentNode.children.splice(i, 1);
    this.parentNode = null;
  }
  removeChild(n) { n.remove(); return n; }
  contains(other) { let cur = other; while (cur) { if (cur === this) return true; cur = cur.parentNode; } return false; }
  closest(sel) {
    const cls = sel.startsWith('.') ? sel.slice(1) : null;
    let cur = this;
    while (cur) { if (cls && cur.classList && cur.classList.contains(cls)) return cur; cur = cur.parentNode; }
    return null;
  }
  querySelectorAll(sel) {
    const wanted = String(sel).split(',').map(s => s.trim()).filter(Boolean);
    const out = [];
    const matches = node => wanted.some(w => {
      if (!w.startsWith('.')) return false;
      return node.classList && node.classList.contains(w.slice(1));
    });
    const walk = n => { for (const c of n.children || []) { if (matches(c)) out.push(c); walk(c); } };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  }
  removeEventListener(type, fn) {
    const arr = this._listeners.get(type) || [];
    this._listeners.set(type, arr.filter(x => x !== fn));
  }
  dispatch(type, ev) { for (const fn of [...(this._listeners.get(type) || [])]) fn(ev || { type }); }
  getBoundingClientRect() { return this._rect; }
  focus() { this.ownerDocument.activeElement = this; }
  select() {}
  setSelectionRange() {}
  scrollIntoView(opts) { this.scrollIntoViewCalls += 1; this.lastScrollIntoView = opts || null; }
}

const timers = { nextId: 1, timeouts: [], intervals: [] };
function runTimeouts(ms) {
  const run = timers.timeouts.filter(t => t.ms === ms);
  timers.timeouts = timers.timeouts.filter(t => t.ms !== ms);
  for (const t of run) t.fn();
}
function pendingTimeout(ms) { return timers.timeouts.some(t => t.ms === ms); }

const selection = { isCollapsed: true, anchorNode: null, focusNode: null };
const docListeners = new Map();
const doc = {
  hidden: false,
  activeElement: null,
  createElement(tag) { return new FakeNode(tag, doc); },
  createDocumentFragment() { return new FakeNode('#fragment', doc); },
  getSelection() { return selection; },
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
  removeEventListener(type, fn) {
    docListeners.set(type, (docListeners.get(type) || []).filter(x => x !== fn));
  },
  dispatch(type) { for (const fn of [...(docListeners.get(type) || [])]) fn({ type }); },
  defaultView: null,
};
const win = {
  innerWidth: 1200,
  innerHeight: 900,
  addEventListener() {},
  removeEventListener() {},
  setTimeout(fn, ms) { const id = timers.nextId++; timers.timeouts.push({ id, fn, ms }); return id; },
  clearTimeout(id) { timers.timeouts = timers.timeouts.filter(t => t.id !== id); },
  setInterval(fn, ms) { const id = timers.nextId++; timers.intervals.push({ id, fn, ms }); return id; },
  clearInterval(id) { timers.intervals = timers.intervals.filter(t => t.id !== id); },
  localStorage: {
    _m: new Map(),
    getItem(k) { return this._m.has(k) ? this._m.get(k) : null; },
    setItem(k, v) { this._m.set(k, String(v)); },
    removeItem(k) { this._m.delete(k); },
  },
  confirm() { return true; },
};
doc.defaultView = win;
doc.body = new FakeNode('body', doc);
doc.baseURI = 'http://fixture.invalid/';

const sandbox = {
  console,
  URL,
  globalThis: null,
  document: doc,
  window: win,
  setTimeout: win.setTimeout,
  clearTimeout: win.clearTimeout,
  setInterval: win.setInterval,
  clearInterval: win.clearInterval,
  URLSearchParams,
  crypto: (() => { let n = 0; return { randomUUID: () => 'uuid-' + (++n) }; })(),
  TextEncoder,
  TextDecoder,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
for (const f of ['markdown.js', 'v2-marks-client.js', 'v2-conversation-core.js', 'v2-rounds-pane.js']) {
  vm.runInContext(fs.readFileSync(path.join(STATIC_DIR, f), 'utf8'), sandbox, { filename: f,
    importModuleDynamically: () => import('data:text/javascript;base64,' +
      fs.readFileSync(path.join(REPO_ROOT, 'transcription-pane/static/tag-filter.js')).toString('base64')) });
}

const M = sandbox.opcV2Marks;
const C = sandbox.opcV2Conversation;
const R = sandbox.opcV2Rounds;

const flush = async (n) => { for (let i = 0; i < (n || 12); i++) await new Promise(r => setImmediate(r)); };
const jsonResp = (status, body) => ({ status, ok: status >= 200 && status < 300, json: async () => body });
function findAll(root, cls) {
  const out = [];
  const walk = n => { for (const c of n.children || []) { if (c.classList && c.classList.contains(cls)) out.push(c); walk(c); } };
  walk(root);
  return out;
}
function findOne(root, cls) { return findAll(root, cls)[0] || null; }
function buttonByText(root, text) {
  const out = [];
  const walk = n => { for (const c of n.children || []) { if (c.tagName === 'BUTTON' && c.textContent === text) out.push(c); walk(c); } };
  walk(root);
  return out[0] || null;
}
function newHost() { const h = doc.createElement('div'); doc.body.append(h); return h; }
function sessionMarksResp(sid, turns, extra) {
  return jsonResp(200, Object.assign({
    ok: true, available: true, session_id: sid, round_reads_since: null, tag_defs: [],
    session: { starred: false, pinned: false, name: null, manager_session: null, tags: [] },
    turns: turns || {},
  }, extra || {}));
}
function turnsResp(sid, turns, extra) {
  const sess = Object.assign({
    id: sid, runtime: 'claude', role: 'Manager', kind: 'manager', title: 'Session ' + sid,
    state: 'open', is_manager: true, context: null, marks: { starred: false, pinned: false, name: null, manager_session: null, tags: [] },
  }, (extra && extra.session) || {});
  return jsonResp(200, Object.assign({
    ok: true, changed: true, reset: false, reset_epoch: 0, session_id: sid, session: sess,
    context: null, rev: 1, turn_count: turns.length, turns, has_more: false,
  }, extra || {}));
}
function roundsResp(sid, items, extra) {
  return jsonResp(200, Object.assign({
    ok: true, available: true, scope: 'conversation', session_id: sid, session_name: 'Session ' + sid,
    program: null, is_manager: true, rev: '1:1', round_reads_since: null, tag_defs: [],
    unread_count: 0, items,
  }, extra || {}));
}
function mkTurn(seq, subject, role, text) {
  return { seq, subject, role, ts: 1000 + seq * 1000, text, thinking: null, tools: [] };
}
function mkRoundsItem(subject, sid, seq, extra) {
  return Object.assign({
    subject, session_id: sid, session_name: 'Session ' + sid, program: null, runtime: 'claude',
    role: 'assistant', seq, ts: 1000 + seq * 1000, excerpt: 'Round ' + seq, excerpt_tail: '',
    read: null, starred: false, note: '', noted_at: null, note_version: null, tags: [], set_at: null,
  }, extra || {});
}
function routeFetch(handler) {
  const calls = [];
  const impl = async (url, options) => {
    const u = String(url);
    const call = { url: u, options: options || {} };
    calls.push(call);
    return handler(u, options || {}, calls);
  };
  impl.calls = calls;
  return impl;
}
function postBodies(fetchImpl, needle) {
  return fetchImpl.calls.filter(c => c.options && c.options.method === 'POST' && c.url.includes(needle || '/api/v2/marks'))
    .map(c => JSON.parse(c.options.body));
}
"""


def _run_node_js(body: str, *, timeout: int = 25) -> str:
    """Run one Node assertion body against the shared fake-DOM harness (single shared marks client)."""
    script = (
        _JS_HARNESS
        + "\n(async () => {\n"
        + body
        + "\nconsole.log('JS_OK');\n"
        + "})().catch(err => { console.error((err && err.stack) || String(err)); process.exit(1); });\n"
    )
    res = subprocess.run(
        ["node", "--experimental-vm-modules", "-e", script, str(V2_DIR / "static"), str(V2_DIR.parent)],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    assert res.returncode == 0, f"Node JS test failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"
    assert "JS_OK" in res.stdout, res.stdout
    return res.stdout


def test_leg11_item1_jump_to_turn_e2e_same_and_cross_session():
    """Item 1: rounds card click -> onJumpTurn -> convCtrl.jumpToTurn for same-session and cross-session (pendingJump)."""
    body = r"""
    const SID_A = 'cc-11111111-1111-1111-1111-111111111111';
    const SID_B = 'cc-22222222-2222-2222-2222-222222222222';
    const turnA1 = mkTurn(1, 'turn:' + SID_A + '@m1', 'user', 'Hello from A');
    const turnA2 = mkTurn(2, 'turn:' + SID_A + '@m2', 'assistant', 'Assistant round two');
    const turnB1 = mkTurn(1, 'turn:' + SID_B + '@m9', 'assistant', 'B only round');

    const client = M.createMarksClient({
      doc,
      fetchImpl: routeFetch((u, o) => {
        if (u.includes('/api/v2/managers')) return jsonResp(200, { ok: true, available: true, managers: [] });
        if (u.includes('/api/v2/marks?session=' + SID_A)) return sessionMarksResp(SID_A, {});
        if (u.includes('/api/v2/marks?session=' + SID_B)) return sessionMarksResp(SID_B, {});
        if (u.includes('/api/v2/rounds?scope=all')) return roundsResp(null, [mkRoundsItem('turn:' + SID_B + '@m9', SID_B, 1)], { scope: 'all', session_id: null });
        if (u.includes('/api/v2/rounds')) return roundsResp(SID_A, [mkRoundsItem('turn:' + SID_A + '@m2', SID_A, 2)]);
        if (u.includes('/api/v2/sessions/' + SID_A + '/turns')) return turnsResp(SID_A, [turnA1, turnA2]);
        if (u.includes('/api/v2/sessions/' + SID_B + '/turns')) return turnsResp(SID_B, [turnB1]);
        if (u.includes('/api/v2/marks')) return jsonResp(200, { ok: true });
        return jsonResp(404, { ok: false, error: 'unrouted ' + u });
      }),
    });

    const convHost = newHost();
    const conv = C.mountV2Conversation(convHost, { marksClient: client, sessionId: SID_A, pollIntervalMs: 999999, callbacks: {} });
    await flush(24);
    eq(conv.getState().selectedId, SID_A, 'conversation selected A');
    eq(conv.getState().turnCount, 2, 'A turns rendered');

    const roundsHost = newHost();
    const jumps = [];
    const rounds = R.mountV2Rounds(roundsHost, {
      marksClient: client,
      sessionId: SID_A,
      pollIntervalMs: 999999,
      callbacks: { onJumpTurn: (payload) => { jumps.push(payload); conv.jumpToTurn(payload); } },
    });
    await flush(24);

    const bodyA = findOne(rounds.listEl, 'v2-round-body');
    ok(bodyA, 'round body button for A rendered');
    bodyA.onclick();
    await flush(8);
    eq(jumps.length, 1, 'one onJumpTurn for A');
    eq(jumps[0].sessionId, SID_A, 'jump payload session A');
    const nodeA = findAll(conv.turnsList, 'v2-turn').find(n => n.dataset.subject === 'turn:' + SID_A + '@m2');
    ok(nodeA, 'A assistant turn node exists');
    eq(nodeA.scrollIntoViewCalls, 1, 'scrollIntoView called for same-session jump');
    eq(conv.getState().follow, false, 'follow paused after jump');
    ok(nodeA.classList.contains('v2-turn-jump-flash'), 'v2-turn-jump-flash applied for same-session jump');

    // Cross-session: switch Rounds to All, click the B card, conversation must pendingJump into B.
    rounds.setScope('all');
    await flush(24);
    const bodyB = findAll(rounds.listEl, 'v2-round-body').find(b => (b.textContent || '').includes('Round 1'));
    ok(bodyB, 'round body button for B rendered in All scope');
    bodyB.onclick();
    await flush(32);
    eq(jumps.length, 2, 'second onJumpTurn for B');
    eq(jumps[1].sessionId, SID_B, 'jump payload session B');
    eq(conv.getState().selectedId, SID_B, 'conversation switched to B via pendingJump');
    const nodeB = findAll(conv.turnsList, 'v2-turn').find(n => n.dataset.subject === 'turn:' + SID_B + '@m9');
    ok(nodeB, 'B turn node exists after cross-session jump');
    eq(nodeB.scrollIntoViewCalls, 1, 'scrollIntoView called for cross-session jump');
    eq(conv.getState().follow, false, 'follow paused after cross-session jump');
    ok(nodeB.classList.contains('v2-turn-jump-flash'), 'v2-turn-jump-flash applied for cross-session jump');
    conv.destroy();
    rounds.destroy();
    client.closeTagPopover && client.closeTagPopover();
    """
    _run_node_js(body)


def test_reply_click_uses_core_wire_key_in_both_shells(tmp_path: Path, monkeypatch):
    """Keep the core key and clicked title/copy metadata through both shells, despite divergent selection."""
    import marks_bridge

    path = tmp_path / "reply.sqlite3"
    conn = v2db.open_rw(path)
    turns = []
    for runtime, sid in (
        ("claude", "cc-11111111-1111-4111-8111-111111111111"),
        ("antigravity", "agy-22222222-2222-4222-8222-222222222222"),
        ("opencode", "ses_replyregression"),
    ):
        v2db.upsert_session(conn, sid=sid, runtime=runtime, native_id=sid, title="Reply regression")
        v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=1793566300000,
                         native_turn_id="msg_reply", text="This exact assistant message.")
    conn.commit()
    conn.close()
    public_turn = v2reader._public_turn
    serialized = []

    def observed(turn, **kwargs):
        serialized.append(turn.get("subject"))
        return public_turn(turn, **kwargs)

    monkeypatch.setattr(v2reader, "_public_turn", observed)
    rdr = v2reader.V2Reader(path, engine_db_path=None)
    try:
        native_ids = ("cc-11111111-1111-4111-8111-111111111111",
                      "agy-22222222-2222-4222-8222-222222222222", "ses_replyregression")
        rdr.notify(set(), room_sessions={sid: {"id": sid, "state": "closed"} for sid in native_ids},
                   marks_snapshot={"available": True, "sessions": {
                       sid: {"name": "Clicked source " + sid} for sid in native_ids
                   }})
        for sid in ("cc-11111111-1111-4111-8111-111111111111",
                    "agy-22222222-2222-4222-8222-222222222222", "ses_replyregression"):
            turn = rdr.get_turns(sid, after_seq=-1, rev=0)["turns"][0]
            assert turn["item_key"] == marks_bridge.addresses.to_wire(turn["subject"])
            assert turn["reply_source"] == {
                "session_id": sid, "title": "Clicked source " + sid, "archived": False,
            }  # A closed native session is not an archive copy.
            assert rdr.get_turn_by_subject(sid, turn["subject"])[1]["reply_source"] == turn["reply_source"]
            turns.append({**turn, "session_id": sid})
            before = len(serialized)
            conv_round = rdr.get_rounds(session_id=sid)["items"][0]
            assert len(serialized) > before
            assert conv_round["item_key"] == turn["item_key"]
        rdr.notify(set(), turn_items_snapshot={"available": True, "items": {
            t["subject"]: {"session_id": t["session_id"], "starred": True} for t in turns
        }})
        before = len(serialized)
        all_rounds = rdr.get_rounds(scope="all")["items"]
        assert len(serialized) == before + len(turns)
        assert {r["item_key"] for r in all_rounds} == {t["item_key"] for t in turns}
        assert public_turn({"subject": None, "_raw_tools": ["private"]}) == {"subject": None, "item_key": None}

        from types import SimpleNamespace
        archived_sid = "cc-44444444-4444-4444-8444-444444444444"

        class RoomCopy:
            store = SimpleNamespace(close=lambda: None)
            copy_kind = "archive"

            def turns(self, sid, **kwargs):
                assert sid == archived_sid
                return {"ok": True, "data": {"session": sid, "label": "Selected Room copy",
                                           **({"copy": self.copy_kind} if self.copy_kind is not None else {})},
                        "items": [{"address": f"turn:{sid}@msg_archived", "message_id": "msg_archived",
                                   "role": "assistant", "text": "Archived source message.", "ts": 1793566300}],
                        "has_more": False}

            def session(self, sid, **kwargs):
                return {"ok": True, "data": {"id": sid, "backend": "claude", "state": "closed",
                                             "title": "Clicked archived source"}}

        monkeypatch.setattr(marks_bridge, "_open_room_for_path", lambda path: RoomCopy())
        archived_turn = rdr.get_turns(archived_sid)["turns"][0]
        assert archived_turn["reply_source"] == {
            "session_id": archived_sid, "title": "Clicked archived source", "archived": True,
        }  # Room's archive copy, not the closed lifecycle state, supplies this fact.
        assert rdr.get_turn_by_subject(archived_sid, archived_turn["subject"])[1]["reply_source"] == archived_turn["reply_source"]
        turns.append({**archived_turn, "session_id": archived_sid})
        RoomCopy.copy_kind = "live"
        room_live = rdr.get_turns(archived_sid)["turns"][0]
        assert room_live["reply_source"]["archived"] is False
        turns.append({**room_live, "session_id": archived_sid})
        RoomCopy.copy_kind = None
        room_unknown = rdr.get_turns(archived_sid)["turns"][0]
        assert room_unknown["reply_source"]["archived"] is None
        assert rdr.get_turn_by_subject(archived_sid, room_unknown["subject"])[1]["reply_source"]["archived"] is None
        turns.append({**room_unknown, "session_id": archived_sid})
    finally:
        rdr.close()

    body = "const replyTurns = " + json.dumps(turns) + r""";
    const {page} = require(process.argv[2] + '/transcription-pane/tests/dictation-scopes-fixture.cjs');
    const vm2 = require('node:vm'), fs2 = require('node:fs');
    for (const [file, name, indent, sheet] of [
      ['sessions.js', 'desktopV2Reply', '    ', false],
      ['m.js', 'phoneV2Reply', '  ', true],
    ]) {
      const source = fs2.readFileSync(process.argv[2] + '/transcription-pane/static/' + file, 'utf8');
      ok(!source.includes('v2SubjectToItemKey'), 'no browser copy of the core codec in ' + file);
      const get = fn => {
        const hit = source.match(new RegExp('function ' + fn + '\\([\\s\\S]*?\\n' + indent + '\\}'));
        ok(hit, 'actual callback found: ' + fn); return hit[0];
      };
      for (const turn of replyTurns) {
        const f = page(), ctx = f.ctx;
        ctx.opcReply.configure({sheet});
        ctx.state = {session:{title:'Wrong shell source'}, target:{title:'Wrong shell target'},
          viewing:{title:'Wrong shell view', backend:turn.reply_source.archived ? 'claude' : 'history'}};
        ctx.replyView = () => ctx.opcReply;
        ctx.archived = () => !turn.reply_source.archived;
        ctx.sessionName = () => 'Wrong shell source';
        vm2.runInContext(get(name), ctx);
        // Callback identity, not a potentially newer shell selection, belongs to this clicked message.
        const clicked = {...turn}; delete clicked.session_id;
        const noSource = {...clicked}; delete noSource.reply_source;
        eq(ctx[name](noSource), false, name + ' refuses absent source metadata without a shell fallback');
        ok(!ctx.opcReply.isOpen(), 'absent metadata never opens an unarchived Reply');
        if (turn.reply_source.archived === null) {
          eq(ctx[name](clicked), false, name + ' preserves unknown archive status');
          ok(!ctx.opcReply.isOpen(), 'unknown Room copy does not open an unarchived Reply');
          continue;
        }
        ok(ctx[name](clicked, {sessionId:'ses_differentshell'}), name + ' opens the real composer');
        ok(ctx.opcReply.isOpen(), name + ' opens a visible Reply view');
        const reply = ctx.opcReply.reply(turn.item_key);
        eq(reply.key, turn.item_key, 'exact core key reaches composer');
        eq(reply.turn.session, turn.item_key.slice(5, turn.item_key.lastIndexOf('@')), 'source conversation is preserved');
        eq(turn.reply_source.session_id, turn.session_id, 'source metadata uses the canonical clicked session');
        eq(reply.turn.title, turn.reply_source.title, 'title belongs to the clicked response, not shell selection');
        eq(!!reply.turn.archived, turn.reply_source.archived, 'archive status belongs to the selected copy');
        eq(reply.ref, null, 'no browser-made object is passed as an opaque reader reference');
        const contextRequests = [], fetchContext = ctx.fetch;
        ctx.fetch = (...args) => { contextRequests.push(String(args[0])); return fetchContext(...args); };
        const context = await ctx.opcNoteEditor.engine.noteConversation(
          {context:{item:turn.item_key, ref:reply.ref, whole:true}},
          {historyMode:'whole', budgetKb:50}, new AbortController().signal);
        ok(context.history, 'the existing context client reads surrounding history');
        const query = new URL(contextRequests.find(url => url.includes('/api/item-stars/note-context')), 'http://fixture').searchParams;
        eq(query.get('key'), turn.item_key, 'the context request preserves the exact core item key');
        eq(query.has('ref'), false, 'the context request omits a missing hint instead of encoding an object');
        ctx.opcReply.close();
      }
    }
    """
    _run_node_js(body)


def test_reply_unstarred_context_uses_existing_reader_without_ref_hint():
    """The real context methods and item reader resolve canonical unstarred keys without a new ref codec."""
    import ast
    from types import SimpleNamespace
    from urllib.parse import urlencode

    pane = V2_DIR.parent / "transcription-pane"
    if str(pane) not in sys.path:
        sys.path.insert(0, str(pane))
    import item_keys
    import item_stars
    import note_context
    from claude_reader import ReaderError

    # Compile only the two actual route methods: no server boot, live stores, credentials, or providers.
    source = ast.parse((pane / "server.py").read_text(encoding="utf-8"))
    handler = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "Handler")
    methods = [n for n in handler.body if isinstance(n, ast.FunctionDef)
               and n.name in ("_item_capture", "_item_note_context")]
    assert len(methods) == 2
    for method in methods:
        method.decorator_list = []
    route_class = ast.ClassDef(name="ReplyContextRoute", bases=[], keywords=[], body=methods, decorator_list=[])
    module = ast.fix_missing_locations(ast.Module(body=[route_class], type_ignores=[]))
    namespace = {
        "parse_qs": __import__("urllib.parse", fromlist=["parse_qs"]).parse_qs,
        "re": re, "item_keys": item_keys, "note_context": note_context,
        "capture_item": item_stars.capture_item, "live_snapshot": item_stars.live_snapshot,
        "locate_item": item_stars.locate_item,
        "CaptureError": item_stars.CaptureError, "ReaderError": ReaderError,
        "HistoryRequestGone": type("HistoryRequestGone", (Exception,), {}),
        "_claude_reader": None, "_opencode_conversation": None,
    }
    exec(compile(module, str(pane / "server.py"), "exec"), namespace)
    route_type = namespace["ReplyContextRoute"]

    for backend, sid, address in (
        ("claude", "cc-11111111-1111-4111-8111-111111111111", ["opaque-session", "opaque-scope"]),
        ("antigravity", "agy-22222222-2222-4222-8222-222222222222", ["opaque-session", "opaque-scope"]),
        ("opencode", "ses_replyregression", ["ses_replyregression"]),
    ):
        key = v2reader.marks_bridge.addresses.to_wire(f"turn:{sid}@msg_reply")
        rows = [
            {"seq": 0, "kind": "user", "text": "Before the clicked message.", "calls": []},
            {"seq": 1, "kind": "assistant", "text": "The clicked message.", "calls": [], "star": {"key": key}},
            {"seq": 2, "kind": "user", "text": "After the clicked message.", "calls": []},
        ]
        reads = []

        def read_page(got_backend, got_address, start=None, **kwargs):
            reads.append((got_backend, got_address))
            assert got_backend == backend and got_address == address
            return {"events": rows, "fileEpoch": "fixture", "hasMore": False, "rowsAhead": False}

        route = route_type()
        route.server = SimpleNamespace()
        route._item_live_reader = lambda got_key: (backend, address) if got_key == key else None
        route._item_read_page = read_page
        route._note_context_reply = lambda got_key, result: {"key": got_key, **result}
        store = SimpleNamespace(get=lambda got_key: (None, None))
        for whole_surroundings in (False, True):
            query = {"key": key, "subject": "whole", "historyMode": "whole", "budgetBytes": 51200}
            if whole_surroundings:
                query["surroundings"] = "whole"
            answer = route._item_note_context(store, urlencode(query))
            assert "The clicked message." in answer["item"]
            assert "Before the clicked message." in answer["history"]
            assert "After the clicked message." in answer["after"]
            assert not answer.get("unavailable")
        assert reads and all(b == backend and a == address for b, a in reads)
        with pytest.raises(ReaderError) as invalid:
            route._item_note_context(store, urlencode({"key": key, "ref": "[object Object]"}))
        assert invalid.value.code == 400


def test_leg11_item2_c8_note_http_merge_displaced_retry_and_base_clear(tmp_path: Path):
    """Item 2 Python: C8 3-way merge, displaced keep-both, repeat saves never 409, empty clear with base preserves history."""
    scripts_dir = str(V2_DIR.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from engine.mark.store import MarkStore, note_version_id  # type: ignore[import-not-found]

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)

    db_path = tmp_path / "v2.sqlite3"
    now = v2db.now_ms()
    sid = "cc-7a7a7a7a-1111-2222-3333-444444444401"
    conn = v2db.open_rw(db_path)
    try:
        v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], title="C8 Leg 11", state="open", created_at=now, updated_at=now)
        v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=now, text="C8 canonical reply", native_turn_id="m1")
        conn.commit()
    finally:
        conn.close()

    httpd = v2server.build_server(
        host="127.0.0.1",
        port=0,
        db_path=db_path,
        start_updater=False,
        updater_kwargs={"engine_db_path": engine_db},
        quiet_logs=True,
    )
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        def post_note(payload: dict) -> tuple[int, dict]:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                raw = json.dumps(payload).encode("utf-8")
                c.request("POST", "/api/v2/marks", body=raw, headers={"Content-Type": "application/json"})
                r = c.getresponse()
                return r.status, json.loads(r.read().decode("utf-8"))
            finally:
                c.close()

        subject = f"turn:{sid}@m1"
        base_line = "Line A\nLine B\nLine C"

        st, first = post_note({"action": "set", "subject": subject, "kind": "note", "value": base_line, "base": "", "operation_id": "op-c8-1"})
        assert st == 200 and first["outcome"] == "saved" and first["version"] == 1

        # Editor 1 saves against the fresh base: plain save.
        st, e1 = post_note({"action": "set", "subject": subject, "kind": "note", "value": "Edit one\nLine B\nLine C", "base": base_line, "operation_id": "op-c8-2"})
        assert st == 200 and e1["outcome"] == "saved" and e1["version"] == 2

        # Editor 2 started from the SAME base but edited a different line: C8 must merge.
        st, merged = post_note({"action": "set", "subject": subject, "kind": "note", "value": "Line A\nLine B\nEdit two", "base": base_line, "operation_id": "op-c8-3"})
        assert st == 200
        assert merged["outcome"] == "merged", merged
        assert merged["text"] == "Edit one\nLine B\nEdit two", merged
        assert merged["kept_version_id"], merged

        # Same line changed by both sides: C8 keeps both versions ('displaced').
        st, displaced = post_note({"action": "set", "subject": subject, "kind": "note", "value": "DIFFERENT EDIT\nLine B\nEdit two", "base": "Line A\nLine B\nEdit two", "operation_id": "op-c8-4"})
        assert st == 200
        assert displaced["outcome"] == "displaced", displaced
        assert displaced["kept_version_id"], displaced
        assert displaced["text"] == "DIFFERENT EDIT\nLine B\nEdit two"

        # Repeat saves WITHOUT expected_version never raise HTTP 409 (no blind CAS).
        repeat_payload = {"action": "set", "subject": subject, "kind": "note", "value": "Repeat save text", "operation_id": "op-c8-5"}
        st1, r1 = post_note(repeat_payload)
        st2, r2 = post_note(repeat_payload)
        assert st1 == 200 and st2 == 200, (st1, r1, st2, r2)
        assert "expected_version" not in repeat_payload
        assert r2["outcome"] in ("saved", "unchanged"), r2

        # Empty clear with base goes through put_note (honors base, keeps history) — never delete_note.
        st, cleared = post_note({"action": "set", "subject": subject, "kind": "note", "value": "", "base": "Repeat save text", "operation_id": "op-c8-6"})
        assert st == 200
        assert cleared["text"] == "" and cleared["active"] is False
        assert "outcome" in cleared and cleared["outcome"] == "saved", cleared
        assert cleared["version"] >= 3, cleared
    finally:
        httpd.shutdown()
        httpd.server_close()
        httpd.v2_reader.close()
        thread.join(timeout=2)

    # The cleared note is a live empty note; the previous text survives as a Room version.
    ms = MarkStore.open(engine_db)
    try:
        versions = ms.note_versions("turn", f"{sid}@m1")
        texts = {v["text"] for v in versions["versions"]}
        assert "Repeat save text" in texts, versions
        row = ms.get_note("turn", f"{sid}@m1", include_deleted=True)
        assert row is not None and row.text == "" and row.state == "live"
        assert note_version_id("Repeat save text") in {v["id"] for v in versions["versions"]}
    finally:
        ms.close()


def test_leg11_item2_c8_note_editor_node_error_classification_and_payloads():
    """Item 2 Node: received/status classification vs real replyReceived, and shared inline editor payload contract."""
    body = r"""
    // --- err.received / err.status classification from v2-marks-client.js ---
    const conflictClient = M.createMarksClient({ doc, fetchImpl: async () => jsonResp(409, { ok: false, error: 'stale version' }) });
    let conflictErr = null;
    try {
      await conflictClient.postMark({ subject: 'turn:cc-1@m1', kind: 'note', action: 'set', value: 'x' });
      throw new Error('expected 409 to throw');
    } catch (err) { conflictErr = err; }
    eq(conflictErr.received, true, 'HTTP 409 marks received=true');
    eq(conflictErr.status, 409, 'HTTP 409 keeps status');

    const networkClient = M.createMarksClient({ doc, fetchImpl: async () => { throw new TypeError('Failed to fetch'); } });
    let networkErr = null;
    try {
      await networkClient.postMark({ subject: 'turn:cc-1@m1', kind: 'note', action: 'set', value: 'x' });
      throw new Error('expected network error to throw');
    } catch (err) { networkErr = err; }
    eq(networkErr.received, false, 'fetch TypeError marks received=false');
    eq(networkErr.status, 0, 'fetch TypeError status 0');

    // --- Cross-check against the REAL replyReceived() logic from transcription-pane/static/note-editor.js ---
    const editorSrc = fs.readFileSync(path.join(REPO_ROOT, 'transcription-pane/static/note-editor.js'), 'utf8');
    const recvMatch = editorSrc.match(/function replyReceived\(error\) \{[\s\S]*?\n  \}/);
    ok(recvMatch, 'replyReceived() found in note-editor.js');
    const replyReceived = vm.runInContext('(' + recvMatch[0] + ')', sandbox);
    eq(replyReceived(conflictErr), true, 'real replyReceived() agrees a 409 reply was received');
    eq(replyReceived(networkErr), false, 'real replyReceived() agrees a network TypeError was not received');
    eq(replyReceived(null), true, 'no error counts as received');
    eq(replyReceived({ status: 409 }), true, 'status-only 409 counts as received');
    eq(replyReceived(new TypeError('Failed to fetch')), false, 'bare TypeError counts as not received');

    // --- Shared openInlineNoteEditor payload contract ---
    const container = doc.createElement('div');
    const wrapper = newHost();
    wrapper.append(container);
    const posts = [];
    let mode = 'network';
    const fakeClient = {
      postMark: async (payload) => {
        posts.push(JSON.parse(JSON.stringify(payload)));
        if (mode === 'network') {
          mode = 'ok';
          const err = new Error('Manager App V2 unavailable');
          err.received = false; err.status = 0; err.unavailable = true;
          throw err;
        }
        return { ok: true, outcome: 'saved', version: 2 };
      },
    };
    const errors = [];
    const editor = M.openInlineNoteEditor({
      doc, containerEl: container, marksClient: fakeClient, subject: 'turn:cc-1@m2',
      existingNote: 'old note text',
      onError: (err, label) => errors.push([label, err.received, err.status]),
    });
    ok(editor, 'editor mounted');
    const ta = editor.children.find(c => c.tagName === 'TEXTAREA');
    ok(ta, 'textarea present');
    eq(ta.value, 'old note text', 'textarea starts from existing note');
    ta.value = '';

    const saveBtn = buttonByText(editor, 'Save note');
    ok(saveBtn, 'Save note button present');
    saveBtn.onclick({ stopPropagation() {} });
    await flush(8);
    eq(posts.length, 1, 'first save posted');
    eq(posts[0].action, 'set', 'first save uses action set');
    eq(posts[0].value, '', 'first save sends the cleared empty value');
    eq(posts[0].base, 'old note text', 'first save carries base');
    ok(typeof posts[0].operation_id === 'string' && posts[0].operation_id.length > 0, 'operation_id present');
    ok(!('expected_version' in posts[0]), 'never sends expected_version');
    eq(posts[0].retry, undefined, 'first attempt has no retry flag');
    eq(errors.length, 1, 'network error surfaced to onError');
    eq(errors[0][1], false, 'onError sees received=false');

    saveBtn.onclick({ stopPropagation() {} });
    await flush(8);
    eq(posts.length, 2, 'second save posted after not-received error');
    eq(posts[1].retry, true, 'retry=true after a received=false network error');
    eq(posts[1].operation_id, posts[0].operation_id, 'operation_id is reused for the retry');
    ok(!('expected_version' in posts[1]), 'retry never sends expected_version');
    eq(posts[1].action, 'set', 'retry still uses action set');

    saveBtn.onclick({ stopPropagation() {} });
    await flush(8);
    eq(posts.length, 3, 'third save posted');
    for (const p of posts) {
      ok(p.action !== 'clear', 'editor never sends action clear');
      ok(!('expected_version' in p), 'editor never sends expected_version');
      ok(p.kind === 'note', 'editor always writes kind note');
    }
    eq(container.children.length, 0, 'editor closed after successful save');
    """
    _run_node_js(body)


def _claude_jsonl_line(kind: str, uid: str, ts: str, text: str) -> str:
    if kind == "user":
        obj = {"type": "user", "uuid": uid, "timestamp": ts, "message": {"role": "user", "content": text}}
    else:
        obj = {
            "type": "assistant",
            "uuid": uid,
            "timestamp": ts,
            "message": {"id": f"msg_{uid}", "role": "assistant", "model": "claude-opus-5-5", "content": [{"type": "text", "text": text}]},
        }
    return json.dumps(obj) + "\n"


def test_leg11_item3_sync_claude_idle_watchlist_room_and_lru_pinned(tmp_path: Path):
    """Item 3: >30 min idle and pre-cutoff-at-boot Claude files stay on the direct-stat watchlist via Room non-ended state
    and V2Reader._lru, so a new turn lands on the next tick even when the parent dir mtime never changes."""
    db_path = tmp_path / "v2.sqlite3"
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-leg11"
    proj.mkdir(parents=True)
    uid_room = "aaaa1111-2222-3333-4444-555555555501"
    uid_lru = "aaaa1111-2222-3333-4444-555555555502"
    f_room = proj / f"{uid_room}.jsonl"
    f_lru = proj / f"{uid_lru}.jsonl"
    f_room.write_text(_claude_jsonl_line("user", "u1", "2026-12-11T10:00:00Z", "room pinned hello"), encoding="utf-8")
    f_lru.write_text(_claude_jsonl_line("user", "u1", "2026-12-11T10:00:00Z", "lru pinned hello"), encoding="utf-8")
    old_room = time.time() - 2 * 3600  # > 30 min idle, inside the 6 h bootstrap window
    old_lru = time.time() - 48 * 3600  # pre-cutoff at boot
    os.utime(f_room, (old_room, old_room))
    os.utime(f_lru, (old_lru, old_lru))
    path_room = str(Path(os.path.realpath(str(f_room))))
    path_lru = str(Path(os.path.realpath(str(f_lru))))
    sid_room = f"cc-{uid_room}"
    sid_lru = f"cc-{uid_lru}"

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
    # V2Reader._lru pin for the pre-cutoff file (the LRU is the reader's own watchlist contract).
    rdr._lru[sid_lru] = {
        "meta": {"id": sid_lru},
        "rev": 1,
        "turns": [],
        "dirty": False,
        "dirty_from_seq": None,
        "meta_dirty": False,
        "source": "v2",
    }
    upd = v2updater.V2Updater(
        db_path,
        reader=rdr,
        claude_roots=(claude_root,),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=tmp_path / "no-brain",
        agy_runs_root=tmp_path / "no-runs",
        engine_db_path=None,
        bootstrap_hours=6.0,
    )
    # Room non-ended state pins the idle file even though its mtime is > 30 min old.
    upd._room_sessions[sid_room] = {"id": sid_room, "runtime": "claude", "state": "open"}
    upd._sync_room = lambda changed, meta_sids=None: False  # type: ignore[method-assign]
    try:
        upd.tick()
        assert path_room in upd._claude_open_paths, upd._claude_open_paths
        assert path_lru in upd._claude_open_paths, upd._claude_open_paths
        assert rdr.get_turns(sid_room)["turn_count"] == 1
        # Pre-cutoff file was not ingested at boot (the LRU stub itself is empty, so check the DB).
        assert upd._conn.execute("SELECT 1 FROM sessions WHERE id = ?", (sid_lru,)).fetchone() is None

        dir_mtime_ns = proj.stat().st_mtime_ns
        with f_room.open("a", encoding="utf-8") as fh:
            fh.write(_claude_jsonl_line("assistant", "a1", "2026-12-11T10:05:00Z", "room pinned appended"))
        with f_lru.open("a", encoding="utf-8") as fh:
            fh.write(_claude_jsonl_line("assistant", "a1", "2026-12-11T10:05:00Z", "lru pinned appended"))
        # Appending does not change the parent dir mtime (and restoring the file mtime keeps both files idle).
        os.utime(f_room, (old_room, old_room))
        os.utime(f_lru, (old_lru, old_lru))
        assert proj.stat().st_mtime_ns == dir_mtime_ns, "append must not move the parent dir mtime"

        upd.tick()
        res_room = rdr.get_turns(sid_room)
        assert res_room is not None and res_room["turn_count"] == 2, res_room
        assert res_room["turns"][1]["text"] == "room pinned appended"
        res_lru = rdr.get_turns(sid_lru)
        assert res_lru is not None and res_lru["turn_count"] == 2, res_lru
        assert res_lru["turns"][1]["text"] == "lru pinned appended"
    finally:
        upd.stop()
        rdr.close()


def test_leg11_item4a_room_sync_failure_surfaces_and_clears(tmp_path: Path, monkeypatch):
    """Item 4a: a Room sync failure reaches log_error and updater.metrics()['last_error'], then clears on a clean sync."""
    scripts_dir = str(V2_DIR.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from engine.room import Room  # type: ignore[import-not-found]

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)
    db_path = tmp_path / "v2.sqlite3"
    logged: list[tuple[str, dict]] = []

    def log_error(msg, *args, **kwargs):
        logged.append((str(msg), dict(kwargs)))

    upd = v2updater.V2Updater(
        db_path,
        claude_roots=(),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=tmp_path / "no-brain",
        agy_runs_root=tmp_path / "no-runs",
        engine_db_path=engine_db,
        log_error=log_error,
    )
    orig_open = Room.open

    def boom_open(self, *args, **kwargs):
        raise RuntimeError("boom-room")

    try:
        monkeypatch.setattr(Room, "open", boom_open)
        upd.tick()
        metrics = upd.metrics()
        assert metrics["last_error"] is not None
        assert "room_sync" in metrics["last_error"] and "boom-room" in metrics["last_error"], metrics
        room_logs = [entry for entry in logged if "room_sync failed" in entry[0]]
        assert room_logs, logged
        assert room_logs[0][1].get("exc_info") is True

        monkeypatch.setattr(Room, "open", orig_open)
        upd.tick()
        assert upd._room_initialized is True  # the clean sync really ran the full Room init path
        assert upd._room_error is None
        assert upd.metrics()["last_error"] is None, upd.metrics()
    finally:
        upd.stop()


def test_leg11_item4b_witness_only_marks_refresh(tmp_path: Path, monkeypatch):
    """Item 4b: _load_room_marks is NOT called on periodic/program events with an unchanged witness, and IS called on
    a witness change or reset=True."""
    import marks_bridge

    from engine.room import Room  # type: ignore[import-not-found]

    db_path = tmp_path / "v2.sqlite3"
    engine_db = tmp_path / "engine.sqlite3"
    engine_db.write_bytes(b"")  # Room.open is faked below; the file only satisfies the presence check.
    upd = v2updater.V2Updater(
        db_path,
        claude_roots=(),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=tmp_path / "no-brain",
        agy_runs_root=tmp_path / "no-runs",
        engine_db_path=engine_db,
    )

    class FakeStore:
        def close(self):
            return None

    class FakeRoom:
        def __init__(self, script):
            self.script = list(script)
            self.changes_calls: list[dict] = []
            self.programs_calls = 0
            self.sessions_calls = 0
            self.store = FakeStore()

        def changes(self, *, since=0, limit=100, kinds=None):
            self.changes_calls.append({"since": since, "limit": limit})
            return self.script.pop(0) if self.script else {"data": {"head": 1}, "items": [], "has_more": False}

        def programs(self, **kwargs):
            self.programs_calls += 1
            return {"items": [], "has_more": False}

        def sessions(self, **kwargs):
            self.sessions_calls += 1
            return {"items": [], "has_more": False}

    fake = FakeRoom([
        {"data": {"head": 0}, "items": [], "has_more": False},  # init head
        {"data": {"head": 5}, "items": [{"program": "[ap:LIVE01]", "kind": "program"}], "next_cursor": "5"},  # program event
        {"data": {"head": 9, "reset": True}, "items": [], "next_cursor": "9"},  # reset
        {"data": {"head": 10}, "items": [], "next_cursor": "10"},  # witness change
        {"data": {"head": 11}, "items": [], "next_cursor": "11"},  # periodic, witness unchanged
    ])
    marks_calls: list[float] = []
    witness = {"value": ("w1",)}

    def spy_load_marks(room):
        marks_calls.append(time.monotonic())
        upd._room_marks_witness = witness["value"]

    monkeypatch.setattr(Room, "open", lambda *a, **k: fake)
    monkeypatch.setattr(marks_bridge, "read_marks_witness", lambda room: witness["value"])
    monkeypatch.setattr(upd, "_load_room_marks", spy_load_marks)
    monkeypatch.setattr(upd, "_load_room_managers", lambda room: None)
    try:
        assert upd._sync_room({}) is True  # init
        assert len(marks_calls) == 1
        sessions_after_init = fake.sessions_calls

        # 2. Program event with unchanged witness: refreshes ONLY room.programs, NO full sessions dump and NO marks reload.
        assert upd._sync_room({}) is True
        assert len(marks_calls) == 1, "program event must not reload marks when witness is unchanged"
        assert fake.sessions_calls == sessions_after_init, "program event must not trigger full room.sessions dump"

        # 3. reset=True always reloads marks (even with an unchanged witness).
        assert upd._sync_room({}) is True
        assert len(marks_calls) == 2, "reset=True must reload marks"

        # 4. Witness change reloads marks.
        witness["value"] = ("w2",)
        upd._sync_room({})
        assert len(marks_calls) == 3, "witness change must reload marks"

        # 5. Periodic full refresh with unchanged witness must NOT reload marks.
        upd._room_last_full_refresh = time.monotonic() - 301.0
        assert upd._sync_room({}) is True
        assert len(marks_calls) == 3, "periodic refresh must not reload marks when witness is unchanged"
        assert fake.programs_calls >= 4
    finally:
        upd.stop()


def test_leg11_item4c_paged_room_sessions_drain_and_drop_stale(tmp_path: Path, monkeypatch):
    """Item 4c: >500 running Room sessions drain across pages via next_cursor, non-ended Claude sessions are
    captured for watchlist pinning, and a full load drops stale _room_sessions keys without scanning ended history."""
    db_path = tmp_path / "v2.sqlite3"
    upd = v2updater.V2Updater(
        db_path,
        claude_roots=(),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=tmp_path / "no-brain",
        agy_runs_root=tmp_path / "no-runs",
        engine_db_path=None,
    )
    upd._room_sessions = {"stale-sid": {"id": "stale-sid", "state": "open"}}
    monkeypatch.setattr(upd, "_load_room_managers", lambda room: None)

    def make_sess(i: int) -> dict:
        return {"id": f"ses_{i:04d}paged", "backend": "opencode", "state": "open", "title": f"T{i}", "recency": 100.0 + i}

    running_pages = [
        {"items": [make_sess(i) for i in range(500)], "has_more": True, "next_cursor": "page-2"},
        {"items": [make_sess(i) for i in range(500, 503)], "has_more": False},
    ]

    class FakeRoom:
        def __init__(self):
            self.running_cursors: list[str | None] = []
            self.claude_states: list[str] = []
            self.store = type("S", (), {"close": lambda self: None})()

        def programs(self, **kwargs):
            return {"items": [], "has_more": False}

        def sessions(self, *, limit=20, cursor=None, running=False, backend=None, state=None):
            if running:
                self.running_cursors.append(cursor)
                return running_pages.pop(0) if running_pages else {"items": [], "has_more": False}
            if backend == "claude" and state:
                self.claude_states.append(state)
                if state == "closed":
                    return {"items": [{"id": "cc-quiet-closed", "backend": "claude", "state": "closed", "title": "Quiet"}], "has_more": False}
                return {"items": [], "has_more": False}
            raise AssertionError(f"unexpected unfiltered sessions() scan: {limit=}, {cursor=}")

        def sessions_by_id(self, sids):
            return {}

    fake = FakeRoom()
    upd._load_room_full(fake)
    assert fake.running_cursors == [None, "page-2"], fake.running_cursors
    assert fake.claude_states == ["starting", "open", "closed"], fake.claude_states
    assert len(upd._room_sessions) == 504, len(upd._room_sessions)
    assert "stale-sid" not in upd._room_sessions
    assert upd._room_sessions["ses_0499paged"]["title"] == "T499"
    assert upd._room_sessions["ses_0502paged"]["state"] == "open"
    assert upd._room_sessions["cc-quiet-closed"]["state"] == "closed"


def test_leg11_item4d_lost_invalidation_race_keeps_dirty_and_loads_new_turn(tmp_path: Path):
    """Item 4d: notify() landing mid-SQLite-read is never lost — dirty stays True with dirty_from_seq and the next
    get_turns() loads the new turn."""
    db_path = tmp_path / "v2.sqlite3"
    sid = "cc-4d4d4d4d-1111-2222-3333-444444444401"
    conn = v2db.open_rw(db_path)
    v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], title="Race", state="open")
    v2db.upsert_turn(conn, session_id=sid, role="user", ts=1000, text="first", native_turn_id="m1")
    v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=2000, text="second", native_turn_id="m2")
    conn.commit()

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
    fired = {"n": 0}

    class HookedConn:
        def __init__(self, inner, hook):
            object.__setattr__(self, "_inner", inner)
            object.__setattr__(self, "_hook", hook)

        def execute(self, sql, params=()):
            cursor = self._inner.execute(sql, params)
            if "FROM turns" in sql:
                self._hook()
            return cursor

        def __getattr__(self, name):
            return getattr(self._inner, name)

    def hook():
        if fired["n"]:
            return
        fired["n"] += 1
        rdr.notify({sid: 2})  # invalidation lands while the read is in flight

    rdr._conn = HookedConn(v2db.open_ro(db_path), hook)
    try:
        first = rdr.get_turns(sid)
        assert first is not None and first["turn_count"] == 2
        assert fired["n"] == 1
        cached = rdr._lru[sid]
        assert cached["dirty"] is True, cached
        assert cached["dirty_from_seq"] == 2, cached

        # New turn arrives after the racy read; only the preserved invalidation can pull it in.
        v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=3000, text="third", native_turn_id="m3")
        conn.commit()
        second = rdr.get_turns(sid, after_seq=1, rev=first["rev"])
        assert second is not None and second["changed"] is True
        assert [t["seq"] for t in second["turns"]] == [2], second["turns"]
        assert second["turns"][0]["text"] == "third"
    finally:
        rdr.close()
        conn.close()


def test_leg11_item4e_prune_atomicity_cursors_caches_lru_and_reingest(tmp_path: Path):
    """Item 4e: prune deletes sessions (cascading turns), deletes the claude:<path> cursor, clears updater file caches,
    evicts the reader LRU, and request_ingest() re-ingests from byte 0."""
    db_path = tmp_path / "v2.sqlite3"
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-prune"
    proj.mkdir(parents=True)
    uid = "beefbeef-1111-2222-3333-444444444401"
    f = proj / f"{uid}.jsonl"
    f.write_text(
        _claude_jsonl_line("user", "u1", "2026-10-01T10:00:00Z", "old question")
        + _claude_jsonl_line("assistant", "a1", "2026-10-01T10:01:00Z", "old answer"),
        encoding="utf-8",
    )
    path_str = str(Path(os.path.realpath(str(f))))
    sid = f"cc-{uid}"
    old_ts = v2db.now_ms() - 40 * 86_400_000

    conn = v2db.open_rw(db_path)
    v2db.upsert_session(
        conn, sid=sid, runtime="claude", native_id=uid, source_path=path_str,
        title="Old prunable", state="ended", created_at=old_ts, updated_at=old_ts,
    )
    v2db.upsert_turn(conn, session_id=sid, role="user", ts=old_ts, text="old question", native_turn_id="m1")
    v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=old_ts + 1000, text="old answer", native_turn_id="m2")
    v2db.set_cursor(conn, f"claude:{path_str}", {"byte_offset": f.stat().st_size, "inode": f.stat().st_ino})
    conn.commit()

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
    rdr._lru[sid] = {"meta": {}, "rev": 1, "turns": [], "dirty": False, "dirty_from_seq": None, "meta_dirty": False, "source": "v2"}
    upd = v2updater.V2Updater(
        db_path,
        reader=rdr,
        claude_roots=(claude_root,),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=tmp_path / "no-brain",
        agy_runs_root=tmp_path / "no-runs",
        engine_db_path=None,
        archive_dir=tmp_path / "archive",
    )
    upd._claude_file_stats[path_str] = (int(f.stat().st_ino), int(f.stat().st_size), int(f.stat().st_mtime_ns))
    upd._claude_open_paths.add(path_str)
    upd._claude_sid_to_path[sid] = path_str
    try:
        upd.tick()
        assert sid not in {r[0] for r in conn.execute("SELECT id FROM sessions").fetchall()}
        assert conn.execute("SELECT COUNT(*) FROM turns WHERE session_id = ?", (sid,)).fetchone()[0] == 0
        assert v2db.get_cursor(conn, f"claude:{path_str}") is None
        assert path_str not in upd._claude_file_stats
        assert path_str not in upd._claude_open_paths
        assert sid not in rdr._lru
        assert upd.metrics()["last_prune"] is not None and upd.metrics()["last_prune"]["pruned"] == 1

        # On-demand ingest after the prune re-reads the whole file from byte 0.
        assert upd.request_ingest(sid) is True
        assert conn.execute("SELECT COUNT(*) FROM turns WHERE session_id = ?", (sid,)).fetchone()[0] == 2
        assert v2db.get_cursor(conn, f"claude:{path_str}") is not None
        res = rdr.get_turns(sid)
        assert res is not None and res["turn_count"] == 2
        assert [t["text"] for t in res["turns"]] == ["old question", "old answer"]
    finally:
        upd.stop()
        rdr.close()
        conn.close()


def test_leg11_item4f_delta_window_reaches_back_past_six_turns(tmp_path: Path):
    """Item 4f: an exact min_dirty_seq >6 turns back still resends seq 0 when the client polls after_seq=19."""
    db_path = tmp_path / "v2.sqlite3"
    sid = "cc-4f4f4f4f-1111-2222-3333-444444444401"
    conn = v2db.open_rw(db_path)
    v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], title="Delta window", state="open")
    tools = [{"id": "call-leg11", "name": "shell", "status": "running", "in_preview": "cmd", "in_bytes": 3, "out_preview": "", "out_bytes": 0}]
    for i in range(20):
        v2db.upsert_turn(
            conn,
            session_id=sid,
            role="assistant",
            ts=1000 + i,
            text=f"turn {i}",
            native_turn_id=f"m{i}",
            tools=tools if i == 0 else None,
        )
    conn.commit()

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
    try:
        first = rdr.get_turns(sid)
        assert first is not None and first["turn_count"] == 20
        old_rev = first["rev"]

        patched = v2db.patch_tool_result(
            conn, sid, "call-leg11", status="ok", out_preview="finished", out_bytes=8, result_offset=10
        )
        assert patched == 0
        conn.commit()
        rdr.notify({sid: 0})  # updater reports the exact min dirty seq (0, more than 6 turns back)

        res = rdr.get_turns(sid, after_seq=19, rev=old_rev)
        assert res is not None and res["changed"] is True
        assert res["turn_count"] == 20
        seq0 = res["turns"][0]
        assert seq0["seq"] == 0, res["turns"]
        assert seq0["tools"][0]["status"] == "ok"
    finally:
        rdr.close()
        conn.close()


def test_leg11_item4g_reset_epoch_on_truncation(tmp_path: Path):
    """Item 4g Python: truncation increments reset_epoch and get_turns(..., reset_epoch=old) answers reset=True."""
    db_path = tmp_path / "v2.sqlite3"
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-reset"
    proj.mkdir(parents=True)
    uid = "c0c0c0c0-1111-2222-3333-444444444401"
    f = proj / f"{uid}.jsonl"
    f.write_text(_claude_jsonl_line("user", "u1", "2026-12-12T10:00:00Z", "before reset long original content here"), encoding="utf-8")
    sid = f"cc-{uid}"

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
    upd = v2updater.V2Updater(
        db_path,
        reader=rdr,
        claude_roots=(claude_root,),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=tmp_path / "no-brain",
        agy_runs_root=tmp_path / "no-runs",
        engine_db_path=None,
    )
    try:
        upd.tick()
        first = rdr.get_turns(sid)
        assert first is not None and first["reset_epoch"] == 0
        assert first["turns"][0]["text"] == "before reset long original content here"

        f.write_text(_claude_jsonl_line("user", "u2", "2026-12-12T11:00:00Z", "x"), encoding="utf-8")
        upd.tick()

        res = rdr.get_turns(sid, reset_epoch=0)
        assert res is not None
        assert res["reset"] is True, res
        assert res["reset_epoch"] == 1, res
        assert res["turn_count"] == 1
        assert [t["text"] for t in res["turns"]] == ["x"]
        assert rdr.get_turns(sid)["reset_epoch"] == 1
    finally:
        upd.stop()
        rdr.close()


def test_leg11_item5_d1_manager_only_read_state_everywhere(tmp_path: Path):
    """Item 5 Python: worker/conductor/unknown sessions carry is_manager=False, read=None, unread_count=0;
    a Manager session carries is_manager=True, a boolean read, and a real unread_count."""
    db_path = tmp_path / "v2.sqlite3"
    conn = v2db.open_rw(db_path)
    now = v2db.now_ms()
    manager_sid = "cc-5a5a5a5a-1111-2222-3333-444444444401"
    worker_sid = "cc-5a5a5a5a-1111-2222-3333-444444444402"
    conductor_sid = "cc-5a5a5a5a-1111-2222-3333-444444444403"
    unknown_sid = "cc-5a5a5a5a-1111-2222-3333-444444444404"
    for sid, role, kind in (
        (manager_sid, "Manager", "manager"),
        (worker_sid, "worker", "worker"),
        (conductor_sid, "Conductor", None),
        (unknown_sid, None, None),
    ):
        v2db.upsert_session(
            conn, sid=sid, runtime="claude", native_id=sid[3:], role=role, kind=kind,
            title=f"T {sid[-3:]}", state="open", created_at=now, updated_at=now,
        )
        v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=now, text="Reply text", native_turn_id="m1")
    conn.commit()
    conn.close()

    def marks_for(sid: str) -> dict:
        subj = f"turn:{sid}@m1"
        return {
            "ok": True,
            "available": True,
            "session_id": sid,
            "round_reads_since": None,
            "tag_defs": [],
            "session": {"starred": False, "pinned": False, "name": None, "manager_session": None, "tags": []},
            "turns": {subj: {"read": False, "starred": False, "tags": []}},
        }

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
    try:
        for sid in (worker_sid, conductor_sid, unknown_sid):
            res = rdr.get_rounds(scope="conversation", session_id=sid, on_demand_session_marks=marks_for)
            assert res["is_manager"] is False, (sid, res["is_manager"])
            item = next(i for i in res["items"] if i["seq"] == 0)
            assert item["read"] is None, item
            assert res["unread_count"] == 0, res["unread_count"]

        mgr = rdr.get_rounds(scope="conversation", session_id=manager_sid, on_demand_session_marks=marks_for)
        assert mgr["is_manager"] is True
        mgr_item = next(i for i in mgr["items"] if i["seq"] == 0)
        assert mgr_item["read"] is False and isinstance(mgr_item["read"], bool)
        assert mgr["unread_count"] == 1
    finally:
        rdr.close()


def test_leg11_item5_fresh_session_marks_never_resurrect_stale_ram_ti_items(tmp_path: Path):
    """Item 5 Python: a stale RAM turn-items snapshot (starred=True, tags=['...']) must not resurrect a star/tag that
    fresh Room.marks for the session says is cleared."""
    db_path = tmp_path / "v2.sqlite3"
    conn = v2db.open_rw(db_path)
    now = v2db.now_ms()
    sid = "cc-5b5b5b5b-1111-2222-3333-444444444401"
    v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], role="Manager", kind="manager", title="Stale TI", state="open", created_at=now, updated_at=now)
    v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=now, text="Noted reply", native_turn_id="m1")
    conn.commit()
    conn.close()
    subject = f"turn:{sid}@m1"

    def fresh_marks(sid_arg: str) -> dict:
        return {
            "ok": True,
            "available": True,
            "session_id": sid_arg,
            "round_reads_since": None,
            "tag_defs": [],
            "session": {"starred": False, "pinned": False, "name": None, "manager_session": None, "tags": []},
            "turns": {subject: {"read": True, "starred": False, "tags": []}},
        }

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
    rdr._turn_items_snapshot = {
        "available": True,
        "tag_defs": [{"tag_id": "t1stale", "name": "Stale", "color": "gray", "created_at": 1.0}],
        "round_reads_since": None,
        "session_names": {},
        "items": {
            subject: {
                "subject": subject,
                "session_id": sid,
                "starred": True,
                "set_at": 1.0,
                "meta": {},
                "note": "",
                "noted_at": None,
                "note_version": None,
                "tags": ["t1stale"],
            }
        },
    }
    try:
        res = rdr.get_rounds(scope="conversation", session_id=sid, on_demand_session_marks=fresh_marks)
        item = next(i for i in res["items"] if i["subject"] == subject)
        assert item["starred"] is False, item
        assert item["tags"] == [], item
        assert res["unread_count"] == 0
    finally:
        rdr.close()


def test_leg11_item6_room_turns_fallback_serves_archived_turns(tmp_path: Path, monkeypatch):
    """Item 6: V2Reader.get_turns serves an unindexed/archived session via Room.turns (source='room_turns') with zero
    direct archive.sqlite3 SQL."""
    scripts_dir = str(V2_DIR.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from engine.room import Room  # type: ignore[import-not-found]

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)
    db_path = tmp_path / "v2.sqlite3"
    v2db.open_rw(db_path).close()
    sid = "cc-6b6b6b6b-1111-2222-3333-444444444401"
    calls: list[tuple[str, dict]] = []

    def fake_turns(self, raw_sid, **kwargs):
        calls.append((raw_sid, dict(kwargs)))
        return {
            "ok": True,
            "data": {"copy": "archive", "label": "Archived conversation"},
            "items": [
                {"message_id": "m1", "role": "user", "text": "archived question", "ts": 1700000000, "address": f"turn:{sid}@m1"},
                {"message_id": "m2", "role": "assistant", "text": "archived answer", "ts": 1700000060, "address": f"turn:{sid}@m2"},
            ],
            "has_more": False,
        }

    def fake_session(self, raw_sid, **kwargs):
        return {"ok": True, "data": {"id": raw_sid, "backend": "claude", "title": "Archived conversation", "state": "closed"}, "coverage": {"store": "ok"}}

    monkeypatch.setattr(Room, "turns", fake_turns)
    monkeypatch.setattr(Room, "session", fake_session)

    opened: list[str] = []
    real_connect = sqlite3.connect

    def spy_connect(*args, **kwargs):
        opened.append(str(args[0]) if args else str(kwargs.get("database") or ""))
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", spy_connect)

    rdr = v2reader.V2Reader(db_path, engine_db_path=engine_db)
    try:
        res = rdr.get_turns(sid)
        assert res is not None
        assert res["source"] == "room_turns", res
        assert res["turn_count"] == 2
        assert [t["text"] for t in res["turns"]] == ["archived question", "archived answer"]
        assert res["turns"][0]["subject"] == f"turn:{sid}@m1"
        assert calls and calls[0][0] == sid
        assert calls[0][1].get("body") is True
        assert calls[0][1].get("last") == 500 and calls[0][1].get("limit") == 500
        assert not any("archive.sqlite3" in p for p in opened), opened
    finally:
        rdr.close()


def test_leg11_item7_single_room_marks_drain_for_session_subject(tmp_path: Path, monkeypatch):
    """Item 7: read_session_marks and read_session_room_info issue exactly ONE Room.marks(subject='session:<sid>') drain."""
    scripts_dir = str(V2_DIR.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from engine.room import Room  # type: ignore[import-not-found]

    import marks_bridge

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)
    sid = "cc-7b7b7b7b-1111-2222-3333-444444444401"
    counts = {"session_subject": 0}
    orig_marks = Room.marks

    def spy_marks(self, **kwargs):
        if str(kwargs.get("subject") or "").startswith("session:"):
            counts["session_subject"] += 1
        return orig_marks(self, **kwargs)

    monkeypatch.setattr(Room, "marks", spy_marks)

    session_marks = marks_bridge.read_session_marks(engine_db, sid)
    assert session_marks["available"] is True
    assert counts["session_subject"] == 1, counts

    counts["session_subject"] = 0
    room_info = marks_bridge.read_session_room_info(engine_db, sid)
    assert room_info["available"] is True
    assert counts["session_subject"] == 1, counts


def test_leg11_item5_node_d1_read_controls_worker_unknown_vs_manager():
    """Item 5 Node: ZERO .v2-read-btn/unreadPill/markAllBtn for worker/unknown sessions; all three plus a 10 s inline
    Undo for Manager sessions."""
    body = r"""
    const SID_W = 'cc-5c5c5c5c-1111-2222-3333-444444444401';
    const SID_U = 'cc-5c5c5c5c-1111-2222-3333-444444444402';
    const SID_M = 'cc-5c5c5c5c-1111-2222-3333-444444444403';

    function clientFor(sid) {
      const fetchImpl = routeFetch((u) => {
        if (u.includes('/api/v2/managers')) return jsonResp(200, { ok: true, available: true, managers: [] });
        if (u.includes('/api/v2/marks?session=')) return sessionMarksResp(sid, {}, { round_reads_since: 0 });
        if (u.includes('/turns?')) {
          return turnsResp(sid, [
            mkTurn(1, 'turn:' + sid + '@m1', 'assistant', 'First reply'),
            mkTurn(2, 'turn:' + sid + '@m2', 'assistant', 'Second reply'),
          ], { session: JSON.parse(JSON.stringify(workerOrManagerSession(sid))) });
        }
        if (u.includes('/api/v2/marks')) return jsonResp(200, { ok: true });
        return jsonResp(404, { ok: false });
      });
      return { client: M.createMarksClient({ doc, fetchImpl }), fetchImpl };
    }
    function workerOrManagerSession(sid) {
      if (sid === SID_M) return { id: sid, runtime: 'claude', role: 'Manager', kind: 'manager', title: 'M', state: 'open', is_manager: true };
      if (sid === SID_W) return { id: sid, runtime: 'claude', role: 'worker', kind: 'worker', title: 'W', state: 'open', is_manager: false };
      return { id: sid, runtime: 'claude', role: '', kind: '', title: 'U', state: 'open', is_manager: false };
    }

    for (const sid of [SID_W, SID_U]) {
      const { client } = clientFor(sid);
      const conv = C.mountV2Conversation(newHost(), { marksClient: client, sessionId: sid, pollIntervalMs: 999999, callbacks: {} });
      await flush(24);
      eq(conv.getState().turnCount, 2, 'turn nodes rendered for ' + sid);
      eq(findAll(conv.root, 'v2-read-btn').length, 0, 'no read buttons for non-Manager ' + sid);
      const pill = findOne(conv.root, 'v2-unread-pill');
      const markAll = findOne(conv.root, 'v2-mark-all-btn');
      ok(pill && pill.hidden === true, 'unread pill hidden for non-Manager ' + sid);
      ok(markAll && markAll.hidden === true, 'Mark all read hidden for non-Manager ' + sid);
      conv.destroy();
    }

    const { client: mClient, fetchImpl: mFetch } = clientFor(SID_M);
    const mConv = C.mountV2Conversation(newHost(), { marksClient: mClient, sessionId: SID_M, pollIntervalMs: 999999, callbacks: {} });
    await flush(24);
    eq(findAll(mConv.root, 'v2-read-btn').length, 2, 'one read button per Manager prose round');
    const mPill = findOne(mConv.root, 'v2-unread-pill');
    const mMarkAll = findOne(mConv.root, 'v2-mark-all-btn');
    ok(mPill && mPill.hidden === false && (mPill.textContent || '').includes('2 unread'), 'unread pill shows 2 unread');
    ok(mMarkAll && mMarkAll.hidden === false, 'Mark all read visible for Manager');

    mMarkAll.onclick();
    await flush(16);
    const posts = postBodies(mFetch);
    eq(posts.length, 1, 'one batch_read write');
    eq(posts[0].action, 'batch_read', 'Mark all uses batch_read');
    eq(Object.keys(posts[0].items).length, 2, 'both unread rounds batched');
    const undo = findOne(mConv.root, 'v2-undo-inline');
    ok(undo && undo.hidden === false, 'inline Undo offer shown');
    const undoText = (undo.children.find(c => c.tagName === 'SPAN') || {}).textContent || '';
    ok(undoText.includes('Marked 2 read'), 'Undo offer names the count: ' + undoText);
    ok(buttonByText(undo, 'Undo'), 'inline Undo button present');
    ok(pendingTimeout(10000), 'Undo expires on a 10 s timer');
    mConv.destroy();
    """
    _run_node_js(body)


def test_leg11_item5_node_rounds_tag_popover_uses_live_item_tags():
    """Item 5 Node: v2-rounds-pane's tag popover reads live tags from state.data.items and updates after poll(true)."""
    body = r"""
    const SID = 'cc-5d5d5d5d-1111-2222-3333-444444444401';
    const SUBJ = 'turn:' + SID + '@m1';
    const tagDefs = [
      { tag_id: 't1aaaaaa', name: 'One', color: 'gray', created_at: 1 },
      { tag_id: 't2bbbbbb', name: 'Two', color: 'blue', created_at: 2 },
    ];
    let itemTags = ['t1aaaaaa'];
    const client = M.createMarksClient({
      doc,
      fetchImpl: routeFetch((u) => {
        if (u.includes('/api/v2/managers')) return jsonResp(200, { ok: true, available: true, managers: [] });
        if (u.includes('/api/v2/marks?session=')) {
          return sessionMarksResp(SID, { [SUBJ]: { read: null, starred: false, tags: ['t9zzzzzz'] } }, { tag_defs: tagDefs });
        }
        if (u.includes('/api/v2/rounds')) {
          return roundsResp(SID, [mkRoundsItem(SUBJ, SID, 1, { tags: [...itemTags] })], { tag_defs: tagDefs });
        }
        return jsonResp(200, { ok: true });
      }),
    });

    // Session-level turn marks say t9zzzzzz; the live item tags must win.
    await client.fetchSessionMarks(SID);
    const rounds = R.mountV2Rounds(newHost(), { marksClient: client, sessionId: SID, pollIntervalMs: 999999, callbacks: {} });
    await flush(24);

    let captured = null;
    const origOpen = client.openTagPopover;
    client.openTagPopover = (anchorEl, subject, label, opts) => {
      captured = { anchorEl, subject, label, opts };
      return origOpen(anchorEl, subject, label, opts);
    };
    const card = rounds.listEl.children[0];
    const tagBtn = buttonByText(card, '🏷');
    ok(tagBtn, 'turn tag button rendered');
    tagBtn.onclick({ stopPropagation() {} });
    ok(captured, 'openTagPopover called');
    eq(captured.subject, SUBJ, 'popover subject');
    eq(JSON.stringify(captured.opts.getTags()), JSON.stringify(['t1aaaaaa']), 'live item tags win over session marks');

    itemTags = ['t2bbbbbb'];
    await rounds.refresh(true);
    await flush(12);
    eq(JSON.stringify(captured.opts.getTags()), JSON.stringify(['t2bbbbbb']), 'getTags follows the refreshed item');
    rounds.destroy();
    """
    _run_node_js(body)


def test_leg11_item9_node_track2_scroll_afterpatch_setsession_and_pollseq():
    """Item 9a Node: programmatic scroll guards follow, afterPatch carries follow/followed after the bottom snap,
    double setSession fires one fetch, and monotonic pollSeq drops out-of-order responses."""
    body = r"""
    const SID_A = 'cc-9a9a9a9a-1111-2222-3333-444444444401';
    const SID_B = 'cc-9a9a9a9a-1111-2222-3333-444444444402';
    let extraTurn = false;
    const afterPatches = [];
    const client = M.createMarksClient({
      doc,
      fetchImpl: routeFetch((u) => {
        if (u.includes('/api/v2/managers')) return jsonResp(200, { ok: true, available: true, managers: [] });
        if (u.includes('/api/v2/marks?session=')) return sessionMarksResp(SID_A, {});
        if (u.includes('/turns?')) {
          const turns = [mkTurn(1, 'turn:' + SID_A + '@m1', 'assistant', 'One')];
          if (extraTurn) turns.push(mkTurn(2, 'turn:' + SID_A + '@m2', 'assistant', 'Two'));
          return turnsResp(SID_A, turns);
        }
        return jsonResp(200, { ok: true });
      }),
    });
    const conv = C.mountV2Conversation(newHost(), {
      marksClient: client,
      sessionId: SID_A,
      pollIntervalMs: 999999,
      callbacks: { afterPatch: (rec) => afterPatches.push(rec) },
    });
    await flush(24);
    const viewport = conv.viewport;
    viewport.scrollHeight = 1000;

    // 1. Programmatic scroll must not unpin Follow.
    conv.setFollow(true);
    await flush(2);
    eq(viewport.scrollTop, 1000, 'follow snaps to the bottom');
    viewport.scrollTop = 0;
    viewport.dispatch('scroll');
    eq(conv.getState().follow, true, 'scroll event inside programmatic scroll keeps follow=true');
    runTimeouts(80);
    viewport.scrollTop = 0;
    viewport.dispatch('scroll');
    eq(conv.getState().follow, false, 'a real scroll away from the bottom pauses follow');

    // 2. afterPatch receives follow/followed after the bottom snap.
    viewport.scrollHeight = 1000;
    conv.setFollow(true);
    runTimeouts(80);
    extraTurn = true;
    await conv.refresh(true);
    await flush(12);
    const rec = afterPatches[afterPatches.length - 1];
    ok(rec, 'afterPatch invoked');
    eq(rec.follow, true, 'afterPatch follow=true while following');
    eq(rec.followed, true, 'afterPatch followed=true after the snap');
    eq(rec.viewport.scrollTop, 1000, 'afterPatch runs after the bottom snap');

    // 3. Double setSession(sid) must fire exactly ONE turns fetch.
    let turnsFetches = 0;
    const client2 = M.createMarksClient({
      doc,
      fetchImpl: routeFetch((u) => {
        if (u.includes('/api/v2/managers')) return jsonResp(200, { ok: true, available: true, managers: [] });
        if (u.includes('/api/v2/marks?session=')) return sessionMarksResp(SID_A, {});
        if (u.includes('/turns?')) { turnsFetches += 1; return turnsResp(SID_A, [mkTurn(1, 'turn:' + SID_A + '@m1', 'assistant', 'One')]); }
        return jsonResp(200, { ok: true });
      }),
    });
    const conv2 = C.mountV2Conversation(newHost(), { marksClient: client2, pollIntervalMs: 999999, callbacks: {} });
    conv2.setSession(SID_A);
    conv2.setSession(SID_A);
    await flush(24);
    eq(turnsFetches, 1, 'double setSession fired one turns fetch');
    conv2.destroy();

    // 4. Monotonic pollSeq drops a stale out-of-order response.
    const deferred = [];
    const client3 = M.createMarksClient({
      doc,
      fetchImpl: (u) => {
        const url = String(u);
        if (url.includes('/api/v2/managers')) return Promise.resolve(jsonResp(200, { ok: true, available: true, managers: [] }));
        if (url.includes('/api/v2/marks?session=')) return Promise.resolve(sessionMarksResp(SID_A, {}));
        if (url.includes('/turns?')) {
          return new Promise((resolve) => deferred.push({ url, resolve }));
        }
        return Promise.resolve(jsonResp(200, { ok: true }));
      },
    });
    const conv3 = C.mountV2Conversation(newHost(), { marksClient: client3, pollIntervalMs: 999999, callbacks: {} });
    conv3.setSession(SID_A);
    conv3.setSession(SID_B);
    await flush(4);
    eq(deferred.length, 2, 'two turns polls in flight');
    deferred[1].resolve(turnsResp(SID_B, [mkTurn(1, 'turn:' + SID_B + '@m1', 'assistant', 'B TURN')]));
    await flush(16);
    deferred[0].resolve(turnsResp(SID_A, [mkTurn(1, 'turn:' + SID_A + '@m1', 'assistant', 'A TURN')]));
    await flush(16);
    eq(conv3.getState().selectedId, SID_B, 'second session stays selected');
    eq(conv3.turnsList.children.length, 1, 'stale response added no nodes');
    eq(conv3.turnsList.children[0]._v2TurnData.text, 'B TURN', 'stale out-of-order A response dropped');
    conv3.destroy();
    conv.destroy();
    """
    _run_node_js(body)


def test_leg11_item9_node_rounds_read_bit_sig_and_deferred_replacechildren():
    """Item 9b Node: a read-bit flip with an unchanged unread_count changes sig and repaints; an open note editor or
    active selection inside listEl defers replaceChildren during poll and flushes when closed."""
    body = r"""
    const SID = 'cc-9b9b9b9b-1111-2222-3333-444444444401';
    const SUBJ = 'turn:' + SID + '@m1';
    let readBit = false;
    let excerpt = 'Round one';
    let unreadCount = 1;
    const client = M.createMarksClient({
      doc,
      fetchImpl: routeFetch((u) => {
        if (u.includes('/api/v2/managers')) return jsonResp(200, { ok: true, available: true, managers: [] });
        if (u.includes('/api/v2/rounds')) {
          return roundsResp(SID, [mkRoundsItem(SUBJ, SID, 1, { read: readBit, excerpt })], { unread_count: unreadCount, rev: '1:1' });
        }
        if (u.includes('/api/v2/marks')) return jsonResp(200, { ok: true });
        return jsonResp(200, { ok: true });
      }),
    });
    const rounds = R.mountV2Rounds(newHost(), { marksClient: client, sessionId: SID, pollIntervalMs: 999999, callbacks: {} });
    await flush(24);
    const card1 = rounds.listEl.children[0];
    ok(card1, 'first card rendered');
    ok((findOne(card1, 'v2-read-btn') || {}).dataset.read === 'false', 'initial read bit false');

    // Identical response: sig unchanged, no repaint (same card identity).
    await rounds.refresh(false);
    await flush(6);
    eq(rounds.listEl.children[0], card1, 'identical poll did not repaint');

    // Read-bit flip with the SAME unread_count: sig changes, repaint happens.
    readBit = true;
    await rounds.refresh(false);
    await flush(6);
    const card2 = rounds.listEl.children[0];
    ok(card2 !== card1, 'read-bit flip repainted the list');
    eq((findOne(card2, 'v2-read-btn') || {}).dataset.read, 'true', 'repainted read bit true');

    // Open inline note editor defers replaceChildren during a background poll.
    const editor = doc.createElement('div');
    editor.className = 'v2-round-note-editor';
    card2.append(editor);
    excerpt = 'Round two (changed while editing)';
    unreadCount = 2;
    await rounds.refresh(false);
    await flush(6);
    eq(rounds.listEl.children[0], card2, 'open note editor deferred replaceChildren');
    editor.remove();
    doc.dispatch('selectionchange');
    await flush(6);
    ok(rounds.listEl.children[0] !== card2, 'closing the editor flushed the deferred render');
    ok((rounds.listEl.children[0].textContent || '').length >= 0, 'flushed card exists');

    // Active selection inside listEl defers too, and clears on the next selectionchange.
    const card3 = rounds.listEl.children[0];
    selection.isCollapsed = false;
    selection.anchorNode = card3;
    selection.focusNode = card3;
    excerpt = 'Round three (changed during selection)';
    unreadCount = 3;
    await rounds.refresh(false);
    await flush(6);
    eq(rounds.listEl.children[0], card3, 'active selection deferred replaceChildren');
    selection.isCollapsed = true;
    selection.anchorNode = null;
    selection.focusNode = null;
    doc.dispatch('selectionchange');
    await flush(6);
    ok(rounds.listEl.children[0] !== card3, 'collapsing the selection flushed the deferred render');
    rounds.destroy();
    """
    _run_node_js(body)


def test_leg11_item4g_node_reset_epoch_clears_stale_dom():
    """Item 4g Node: a reset_epoch bump / reset=True clears stale pre-reset DOM nodes and renders the post-reset turns."""
    body = r"""
    const SID = 'cc-4a4a4a4a-1111-2222-3333-444444444401';
    let resetNow = false;
    const client = M.createMarksClient({
      doc,
      fetchImpl: routeFetch((u) => {
        if (u.includes('/api/v2/managers')) return jsonResp(200, { ok: true, available: true, managers: [] });
        if (u.includes('/api/v2/marks?session=')) return sessionMarksResp(SID, {});
        if (u.includes('/turns?')) {
          if (!resetNow) {
            return turnsResp(SID, [
              mkTurn(1, 'turn:' + SID + '@m1', 'user', 'BEFORE RESET ONE'),
              mkTurn(2, 'turn:' + SID + '@m2', 'assistant', 'BEFORE RESET TWO'),
            ]);
          }
          return turnsResp(SID, [mkTurn(1, 'turn:' + SID + '@m1', 'user', 'AFTER RESET ONLY')], { reset: true, reset_epoch: 1 });
        }
        return jsonResp(200, { ok: true });
      }),
    });
    const conv = C.mountV2Conversation(newHost(), { marksClient: client, sessionId: SID, pollIntervalMs: 999999, callbacks: {} });
    await flush(24);
    eq(conv.turnsList.children.length, 2, 'pre-reset turns rendered');
    const stale = conv.turnsList.children.slice();

    resetNow = true;
    await conv.refresh(true);
    await flush(12);
    eq(conv.turnsList.children.length, 1, 'reset cleared the stale DOM nodes');
    for (const node of stale) {
      ok(!conv.turnsList.children.includes(node), 'stale pre-reset node removed from the DOM');
    }
    eq(conv.turnsList.children[0]._v2TurnData.text, 'AFTER RESET ONLY', 'post-reset turn rendered');
    conv.destroy();
    """
    _run_node_js(body)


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
        updater._load_room_full(FakeRoom())
    finally:
        updater.stop()

    by_handle = {p["handle"]: p for p in updater._room_programs}
    assert by_handle["[ap:KHCNY3]"]["card_summary"] == summary
    assert by_handle["[ap:NOSMRY]"]["card_summary"] is None
    assert calls[0] == "programs" and "program" not in calls and all(c == "sessions" for c in calls[1:]), (
        f"unexpected extra Room calls: {calls}"
    )

    rdr = v2reader.V2Reader(tmp_path / "v2.sqlite3")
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


# ---------------------------------------------------------------------------
# Stage B (Leg 13): Room-only Programs payload (capabilities, seat cards, time
# spark, fail-closed token spark), program card + universal reports endpoints,
# and the LG-343 explicit capture_meta proof.
# ---------------------------------------------------------------------------


def _assert_lg343_capture_meta(meta: dict, *, title: str = "Manager-Session-398") -> None:
    """Assert one explicit, allowlisted, <=1024-byte capture_meta carrying the full V1 label."""
    assert isinstance(meta, dict), "put_note must receive an explicit capture_meta dict"
    assert set(meta) <= {"role", "time", "excerpt", "seq", "backend", "label"}, set(meta)
    label = meta.get("label")
    assert isinstance(label, dict) and label, f"capture_meta.label missing: {meta!r}"
    assert label.get("title") == title
    assert label.get("role") == "manager"
    assert label.get("program") == "KHCNY3"
    assert label.get("managerSession") == "398"
    assert meta.get("role") == "assistant"
    assert meta.get("backend") == "claude"
    assert meta.get("seq") == 12
    encoded = json.dumps(meta, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    assert len(encoded) <= 1024, f"capture_meta exceeds 1024 UTF-8 bytes: {len(encoded)}"


def test_lg343_star_and_note_writers_persist_explicit_bounded_capture_meta(tmp_path: Path, monkeypatch):
    """LG-343 proof: both _star_turn (kind='star') and mutate_mark (kind='note') pass explicit bounded
    capture_meta into MarkStore.put_note, including label {title, role, program, managerSession}, and
    read_turn_items recovers that label on unstarred-but-noted turns from the note's capture_meta."""
    import marks_bridge

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)

    scripts_dir = V2_DIR.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from engine.mark import MarkStore  # type: ignore[import-not-found]
    from engine.room import Room  # type: ignore[import-not-found]

    sid = "cc-12345678-1234-1234-1234-1234567890ab"
    star_turn = f"turn:{sid}@msg_lg343_star"
    noted_turn = f"turn:{sid}@msg_lg343_noted"
    unstar_turn = f"turn:{sid}@msg_lg343_unstar"
    session_meta = {
        "display_name": "Manager-Session-398",
        "role": "manager",
        "kind": "manager",
        "program": "[ap:KHCNY3]",
        "manager_session": "398",
    }
    turn = {"role": "assistant", "text": "LG-343 captured answer", "ts": 1793566300000, "seq": 12, "model": "claude-opus-5-5"}

    class StubReader:
        def get_turn_by_subject(self, raw_id, subject):
            return dict(session_meta), dict(turn)

    calls: list[tuple[str, str, dict]] = []
    real_put_note = MarkStore.put_note

    def spy_put_note(store, subject_kind, subject_id, **kwargs):
        calls.append((subject_kind, subject_id, dict(kwargs)))
        return real_put_note(store, subject_kind, subject_id, **kwargs)

    monkeypatch.setattr(MarkStore, "put_note", spy_put_note)

    # 1) Turn star (_star_turn): the captured note write must carry explicit capture_meta.
    star_res = marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": star_turn, "kind": "star"}, reader=StubReader())
    assert star_res["saved"] == "captured"
    star_call = next(c for c in calls if c[1] == f"{sid}@msg_lg343_star")
    _assert_lg343_capture_meta(star_call[2]["capture_meta"])

    # 2) The C8 note writer (mutate_mark kind='note') must pass the same explicit bounded capture_meta.
    note_res = marks_bridge.mutate_mark(
        engine_db,
        {"action": "set", "subject": noted_turn, "kind": "note", "value": "Follow up after Tower"},
        reader=StubReader(),
    )
    assert note_res["ok"] is True and note_res["outcome"] == "saved" and note_res["active"] is True
    note_call = next(c for c in calls if c[1] == f"{sid}@msg_lg343_noted")
    note_meta = note_call[2]["capture_meta"]
    _assert_lg343_capture_meta(note_meta)

    # 3) Star -> text note -> unstar: the unstarred-but-noted turn recovers through the note path too.
    assert marks_bridge.mutate_mark(engine_db, {"action": "set", "subject": unstar_turn, "kind": "star"}, reader=StubReader())["saved"] == "captured"
    assert marks_bridge.mutate_mark(
        engine_db,
        {"action": "set", "subject": unstar_turn, "kind": "note", "value": "Retained note body"},
        reader=StubReader(),
    )["ok"] is True
    cleared = marks_bridge.mutate_mark(engine_db, {"action": "clear", "subject": unstar_turn, "kind": "star"}, reader=StubReader())
    assert cleared["active"] is False

    # The persisted rows themselves carry capture_meta (not merely the call kwargs).
    room = Room.open(engine_db)
    try:
        notes = room.notes(subject_kind="turn", include_empty=True, limit=100)
    finally:
        room.store.close()
    by_subject = {n["subject"]: n for n in notes["items"]}
    assert by_subject[star_turn]["capture_meta"]["label"]["managerSession"] == "398"
    assert by_subject[noted_turn]["capture_meta"]["label"]["program"] == "KHCNY3"
    assert by_subject[unstar_turn]["capture_meta"]["label"]["title"] == "Manager-Session-398"

    # read_turn_items recovers the label on unstarred-but-noted turns from the note's capture_meta.
    items = marks_bridge.read_turn_items(engine_db)["items"]
    noted = items[noted_turn]
    assert noted["starred"] is False and noted["note"] == "Follow up after Tower"
    assert noted["meta"]["label"] == {"title": "Manager-Session-398", "role": "manager", "program": "KHCNY3", "managerSession": "398"}
    unstarred = items[unstar_turn]
    assert unstarred["starred"] is False and unstarred["note"] == "Retained note body"
    assert unstarred["meta"]["label"]["managerSession"] == "398"
    assert unstarred["meta"]["label"]["title"] == "Manager-Session-398"

    # Defence in depth: the explicit builder trims an oversized label to the 1024-byte bound.
    oversized = marks_bridge._build_capture_meta(
        {"role": "assistant", "time": 1.0, "excerpt": "x" * 2000, "seq": 1, "backend": "claude", "label": {"title": "t" * 2000}}
    )
    assert len(json.dumps(oversized, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")) <= 1024
    assert v2server.inspect_process_fds(engine_db)["engine_fds"] == 0


def _v2_fetch(port: int, path: str):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        c.request("GET", path)
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read()
    finally:
        c.close()


def _stageb_programs_server(tmp_path: Path, engine_db: Path):
    db_path = tmp_path / "v2.sqlite3"
    httpd = v2server.build_server(
        host="127.0.0.1",
        port=0,
        db_path=db_path,
        start_updater=False,
        updater_kwargs={"engine_db_path": engine_db},
        quiet_logs=True,
    )
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return httpd, port, thread


def _stop_stageb_server(httpd, thread) -> None:
    httpd.shutdown()
    httpd.server_close()
    httpd.v2_reader.close()
    thread.join(timeout=2)


def test_stageb_programs_http_capabilities_seat_cards_time_spark_and_fail_closed_token(tmp_path: Path, monkeypatch):
    """GET /api/v2/programs adds capabilities, per-program seat_cards/time_spark/token_spark,
    reports_available, card_summary_available and programs[].card_summary, with token_spark strictly
    fail-closed (zero :9911 /api/tokens connections, zero open_meta) and 0 idle engine FDs."""
    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)

    now = v2db.now_ms()
    sid = "cc-11111111-2222-3333-4444-555555555555"
    summary = {"text": "Sealing the document", "source": "progress", "at": 1793566300.0}
    programs = [
        {
            "handle": "[ap:KHCNY3]",
            "name": "Manager App v2",
            "kind": "quick",
            "status": "running",
            "turn_live": True,
            "card_summary": dict(summary),
            "active_sessions": [sid],
            "open_count": 1,
            "session_count": 1,
            "updated_at": now,
        },
        {
            "handle": "[ap:NOSMRY]",
            "name": "Quiet program",
            "kind": "full",
            "status": "done",
            "turn_live": False,
            "active_sessions": [],
            "open_count": 0,
            "session_count": 0,
            "updated_at": now - 1000,
        },
    ]
    room_sessions = {
        sid: {
            "id": sid,
            "program": "[ap:KHCNY3]",
            "runtime": "claude",
            "role": "worker",
            "kind": "worker",
            "state": "open",
            "title": "Seat One",
            "turn_live": True,
            "created": (now - 60000) / 1000.0,
            "ended_at": None,
            "updated_at": now,
            "manager_session": "398",
        }
    }
    caps = {"card": True, "program_cards": True, "reports": True, "owed": False, "card_summary": False}

    connects: list[tuple] = []
    real_connect = socket.socket.connect

    def spy_connect(sock_self, address):
        connects.append(address)
        return real_connect(sock_self, address)

    monkeypatch.setattr(socket.socket, "connect", spy_connect)

    httpd, port, thread = _stageb_programs_server(tmp_path, engine_db)
    try:
        httpd.v2_reader.notify(set(), programs_snapshot=programs, room_sessions=room_sessions, room_caps=caps)

        st, _h, body = _v2_fetch(port, "/api/v2/programs")
        assert st == 200
        payload = json.loads(body)
        assert payload["capabilities"] == {**caps, "card_summary": True}, "a programs[].card_summary key must auto-light the flag"
        assert payload["reports_available"] is True
        assert payload["card_summary_available"] is True

        by_handle = {p["handle"]: p for p in payload["programs"]}
        prog = by_handle["[ap:KHCNY3]"]
        assert prog["card_summary"] == summary
        assert prog["seat_count"] == 1 and len(prog["seat_cards"]) == 1
        seat = prog["seat_cards"][0]
        assert seat["name"] == "Seat One" and seat["state"] == "open" and seat["turn_live"] is True
        assert seat["manager_session"] == "398" and seat["runtime"] == "claude"
        assert seat["since_ms"] == int((now - 60000) / 1000.0 * 1000)
        assert seat["last_ms"] == now
        spark = prog["time_spark"]
        assert spark["available"] is True and spark["seat_count"] == 1 and spark["active_count"] == 1
        assert spark["duration_ms"] == 60000 and spark["buckets"] == [1] * 16
        assert payload["time_spark"]["available"] is True and payload["time_spark"]["bins"] == 16
        assert payload["time_spark"]["by_program"]["[ap:KHCNY3]"] == spark
        assert payload["seat_cards"]["[ap:KHCNY3]"] == prog["seat_cards"]
        quiet = by_handle["[ap:NOSMRY]"]
        assert quiet["seat_cards"] == [] and quiet["seat_count"] == 0
        assert quiet["time_spark"]["available"] is False and quiet["time_spark"]["reason"] == "no Room.sessions window"

        expected_token = {"available": False, "reason": "D-63 · Ticket [ap:M89373] not served", "series": []}
        assert payload["token_spark"] == expected_token
        assert prog["token_spark"] == expected_token
        assert b"open_meta" not in body and b"/api/tokens" not in body

        # No Room.sessions window at all: the top-level time spark fails closed, never invents a window.
        httpd.v2_reader.notify(set(), programs_snapshot=programs, room_sessions={})
        st, _h, body = _v2_fetch(port, "/api/v2/programs")
        assert st == 200
        payload = json.loads(body)
        assert payload["time_spark"]["available"] is False
        assert payload["time_spark"]["reason"] == "no Room.sessions window"
        assert payload["time_spark"]["by_program"]["[ap:KHCNY3]"]["available"] is False
        assert payload["token_spark"] == expected_token
        assert b"open_meta" not in body and b"/api/tokens" not in body

        # The direct-mount pane is served through ALLOWED_STATIC.
        st, hdrs, pane = _v2_fetch(port, "/v2/v2-programs-pane.js")
        assert st == 200 and b"opcV2Programs" in pane
        assert hdrs.get("Cache-Control") == "no-cache"
        assert hdrs.get("X-Content-Type-Options") == "nosniff"
        assert "javascript" in (hdrs.get("Content-Type") or "")

        assert not [a for a in connects if isinstance(a, tuple) and len(a) > 1 and a[1] == 9911], (
            f"GET /api/v2/programs must make zero :9911 connections, saw {connects!r}"
        )
        assert v2server.inspect_process_fds(engine_db)["engine_fds"] == 0
    finally:
        _stop_stageb_server(httpd, thread)


def test_stageb_program_card_endpoint_fail_closed_and_handle_validation(tmp_path: Path):
    """GET /api/v2/programs/<handle>/card fails closed both when cards are unmigrated and when Room.card
    capability is absent (never 500), returns 400 for an invalid handle and 404 for an unknown sub-route."""
    import marks_bridge

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)

    httpd, port, thread = _stageb_programs_server(tmp_path, engine_db)
    try:
        httpd.v2_reader.notify(set(), programs_snapshot=[], room_sessions={})

        st, _h, body = _v2_fetch(port, "/api/v2/programs/KHCNY3/card")
        assert st == 200
        data = json.loads(body)
        assert data["ok"] is True and data["available"] is False
        assert data["card"] is None and data["owed"] == [] and data["reports"] == []
        assert data["program"] == "[ap:KHCNY3]"
        assert "cards_migration_pending" in data["reason"] or "Room.card" in data["reason"]

        absent = marks_bridge.read_program_card(engine_db, "KHCNY3", room_caps={"card": False})
        assert absent["ok"] is True and absent["available"] is False and "Room.card" in absent["reason"]

        st, _h, body = _v2_fetch(port, "/api/v2/programs/not-a-handle/card")
        assert st == 400 and json.loads(body)["ok"] is False

        st, _h, body = _v2_fetch(port, "/api/v2/programs/KHCNY3/other")
        assert st == 404 and json.loads(body)["ok"] is False

        assert v2server.inspect_process_fds(engine_db)["engine_fds"] == 0
    finally:
        _stop_stageb_server(httpd, thread)


def test_stageb_program_card_and_reports_autolight_when_room_methods_present(tmp_path: Path, monkeypatch):
    """The card/reports adapters auto-light through hasattr once Room.card/Room.reports exist:
    card splits owed/reports out of Room.card, not_found stays available with found=false, and
    Room.reports carries item['links'] through as the ONE HTML-reports interface."""
    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)

    import marks_bridge

    report_calls: list[dict] = []
    monkeypatch.setattr(
        marks_bridge.Room,
        "card",
        lambda self, program: {
            "ok": True,
            "data": {
                "program": program,
                "card_ap": "[ap:CARD01]",
                "kind": "full",
                "progress_text": "half way",
                "owed": {"items": [{"id": 7, "text": "owed row"}]},
                "reports": [{"report_ap": "RP-signal-1"}],
            },
        },
        raising=False,
    )

    def fake_reports(self, **kwargs):
        report_calls.append(dict(kwargs))
        return {
            "ok": True,
            "items": [
                {
                    "report_ap": "RP-signal-1",
                    "title": "Seal report",
                    "state": "landed",
                    "links": [{"target_ap": "[ap:KHCNY3]", "link_kind": "about"}],
                }
            ],
        }

    monkeypatch.setattr(marks_bridge.Room, "reports", fake_reports, raising=False)

    httpd, port, thread = _stageb_programs_server(tmp_path, engine_db)
    try:
        httpd.v2_reader.notify(set(), programs_snapshot=[], room_sessions={})

        st, _h, body = _v2_fetch(port, "/api/v2/programs/KHCNY3/card")
        assert st == 200
        card = json.loads(body)
        assert card["available"] is True and card["found"] is True
        assert card["card"]["card_ap"] == "[ap:CARD01]" and card["card"]["progress_text"] == "half way"
        assert "owed" not in card["card"] and "reports" not in card["card"]
        assert card["owed"] == [{"id": 7, "text": "owed row"}]
        assert card["reports"] == [{"report_ap": "RP-signal-1"}]

        st, _h, body = _v2_fetch(port, "/api/v2/reports")
        assert st == 200
        reports = json.loads(body)
        assert reports["available"] is True and reports["count"] == 1
        assert reports["items"][0]["links"] == [{"target_ap": "[ap:KHCNY3]", "link_kind": "about"}]
        assert report_calls[-1]["limit"] == 20 and report_calls[-1]["state"] is None

        st, _h, body = _v2_fetch(port, "/api/v2/reports?home_program=KHCNY3&state=landed&limit=5")
        assert st == 200 and json.loads(body)["count"] == 1
        assert report_calls[-1]["home_program"] == "[ap:KHCNY3]"
        assert report_calls[-1]["state"] == "landed" and report_calls[-1]["limit"] == 5

        # Room.card's not_found answer is a live capability result, never a hard error.
        monkeypatch.setattr(
            marks_bridge.Room,
            "card",
            lambda self, program: {"ok": False, "error": {"code": "not_found", "message": "no card"}},
            raising=False,
        )
        st, _h, body = _v2_fetch(port, "/api/v2/programs/KHCNY3/card")
        assert st == 200
        missing = json.loads(body)
        assert missing["available"] is True and missing["found"] is False and missing["card"] is None

        assert v2server.inspect_process_fds(engine_db)["engine_fds"] == 0
    finally:
        _stop_stageb_server(httpd, thread)


def test_stageb_reports_endpoint_fail_closed_and_invalid_state(tmp_path: Path):
    """GET /api/v2/reports returns {available:false, items:[]} both when cards are unmigrated and when
    Room.reports capability is absent, and 400 for a state outside open|writing|landed|archived."""
    import marks_bridge

    engine_db = tmp_path / "engine.sqlite3"
    _init_isolated_engine_marks_db(engine_db)

    httpd, port, thread = _stageb_programs_server(tmp_path, engine_db)
    try:
        httpd.v2_reader.notify(set(), programs_snapshot=[], room_sessions={})

        st, _h, body = _v2_fetch(port, "/api/v2/reports")
        assert st == 200
        data = json.loads(body)
        assert data["ok"] is True and data["available"] is False and data["items"] == []
        assert "cards_migration_pending" in data["reason"] or "Room.reports" in data["reason"]

        absent = marks_bridge.read_reports(engine_db, room_caps={"reports": False})
        assert absent["ok"] is True and absent["available"] is False and "Room.reports" in absent["reason"]

        st, _h, body = _v2_fetch(port, "/api/v2/reports?state=bogus")
        assert st == 400 and json.loads(body)["ok"] is False

        assert v2server.inspect_process_fds(engine_db)["engine_fds"] == 0
    finally:
        _stop_stageb_server(httpd, thread)


def test_c13_c15_meta_only_never_absorbs_rev_bump_in_commit_before_notify_window(tmp_path: Path):
    """C13/C15 Path 1 (production order commit() before notify()): a meta_dirty cache entry must never
    absorb a sessions.rev bump without loading turns; polling in the commit-before-notify window must
    deliver both in-place streaming prose on the last turn and an earlier patch_tool_result."""
    db_path = tmp_path / "v2.sqlite3"
    sid = "cc-c1315a01-1111-2222-3333-444444444401"
    conn = v2db.open_rw(db_path)
    v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], title="MetaDirtyRace", state="open")
    for i in range(21):
        tools = (
            [{"id": "call-5", "name": "shell", "status": "running", "in_preview": "ls", "in_bytes": 2, "out_preview": "", "out_bytes": 0}]
            if i == 5
            else None
        )
        v2db.upsert_turn(
            conn,
            session_id=sid,
            role="user" if i % 2 == 0 else "assistant",
            ts=1000 + i * 100,
            text=f"turn-{i}-initial",
            tools=tools,
            native_turn_id=f"m{i}",
        )
    conn.commit()

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
    try:
        init = rdr.get_turns(sid)
        assert init is not None and init["turn_count"] == 21
        r0 = init["rev"]
        assert init["turns"][5]["tools"][0]["status"] == "running"
        assert init["turns"][20]["text"] == "turn-20-initial"

        # 1. Room metadata notify marks cached entry meta_dirty=True, dirty=False.
        rdr.notify({}, meta_changed_sids={sid})
        assert rdr._lru[sid]["meta_dirty"] is True and rdr._lru[sid]["dirty"] is False

        # 2. Updater commits in-place updates (streaming prose on seq=20 + patch_tool_result on seq=5) BEFORE notify().
        seq20, mut20 = v2db.upsert_turn(
            conn,
            session_id=sid,
            role="user",
            ts=4000,
            text="streaming-tail-chunk",
            native_turn_id="m20",
            merge_existing=True,
        )
        assert seq20 == 20 and mut20 is True
        patched_seq = v2db.patch_tool_result(
            conn,
            sid,
            "call-5",
            status="ok",
            out_preview="tool-5-completed",
            out_bytes=16,
        )
        assert patched_seq == 5
        conn.commit()  # Production order: commit() happens BEFORE notify()

        # 3. Poll 1 lands inside the commit-before-notify window while entry is meta_dirty.
        p1 = rdr.get_turns(sid, after_seq=20, rev=r0)
        assert p1 is not None
        delivered_by_seq = {t["seq"]: t for t in p1["turns"]}

        # 4. Updater now calls notify() for the committed in-place changes.
        rdr.notify({sid: 5})

        # 5. Poll 2 after notify() with client's advanced rev from Poll 1.
        p2 = rdr.get_turns(sid, after_seq=20, rev=p1["rev"])
        assert p2 is not None
        for t in p2["turns"]:
            delivered_by_seq[t["seq"]] = t

        # Across Poll 1 + Poll 2 (and already on Poll 1 because meta_only falls through), the client MUST receive
        # both the patched seq=5 tool result and the updated seq=20 streaming prose (never stranded by changed: False).
        assert p1["changed"] is True
        assert 5 in {t["seq"] for t in p1["turns"]} and 20 in {t["seq"] for t in p1["turns"]}
        assert 5 in delivered_by_seq, f"seq=5 stranded! p1={p1['changed']}/{len(p1['turns'])}, p2={p2['changed']}/{len(p2['turns'])}"
        assert delivered_by_seq[5]["tools"][0]["status"] == "ok"
        assert delivered_by_seq[5]["tools"][0]["out_preview"] == "tool-5-completed"
        assert 20 in delivered_by_seq, f"seq=20 stranded! p1={p1['changed']}/{len(p1['turns'])}, p2={p2['changed']}/{len(p2['turns'])}"
        assert "streaming-tail-chunk" in delivered_by_seq[20]["text"]

        # 6. Steady-state Poll 3 converges cleanly to changed=False (no infinite resend loop).
        p3 = rdr.get_turns(sid, after_seq=20, rev=p2["rev"])
        assert p3 is not None and p3["changed"] is False and p3["turns"] == []

        # 7. Sub-case: get_session() lands in the commit-before-notify window while meta_dirty;
        #    subsequent client get_turns() with prior rev must still receive the updated turn.
        r_before = p2["rev"]
        rdr.notify({}, meta_changed_sids={sid})
        v2db.upsert_turn(
            conn,
            session_id=sid,
            role="user",
            ts=4500,
            text="second-streaming-chunk",
            native_turn_id="m20",
            merge_existing=True,
        )
        conn.commit()
        sess_res = rdr.get_session(sid)
        assert sess_res is not None and sess_res["rev"] > r_before
        rdr.notify({sid: 20})
        p4 = rdr.get_turns(sid, after_seq=20, rev=r_before)
        assert p4 is not None and p4["changed"] is True
        p4_by_seq = {t["seq"]: t for t in p4["turns"]}
        assert 20 in p4_by_seq and "second-streaming-chunk" in p4_by_seq[20]["text"]
    finally:
        rdr.close()
        conn.close()


def test_c13_c15_partial_dirty_from_commit_before_notify_delivers_earlier_patch_tool_result(tmp_path: Path):
    """C13/C15 Path 2 (production order commit() before notify()): when a cached entry already has
    dirty_from=18 and a concurrent patch_tool_result on seq=5 commits before notify({sid: 5}), Poll 1
    in the commit-before-notify window advances cached rev while loading only seq>=18; after notify({sid: 5}),
    Poll 2 must deliver seq=5 (not fast-path changed: False), while subsequent appends still resend only the append."""
    db_path = tmp_path / "v2.sqlite3"
    sid = "cc-c1315b02-1111-2222-3333-444444444402"
    conn = v2db.open_rw(db_path)
    v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], title="PartialDirtyRace", state="open")
    for i in range(21):
        tools = (
            [{"id": "call-5", "name": "shell", "status": "running", "in_preview": "rg", "in_bytes": 2, "out_preview": "", "out_bytes": 0}]
            if i == 5
            else None
        )
        v2db.upsert_turn(
            conn,
            session_id=sid,
            role="user" if i % 2 == 0 else "assistant",
            ts=2000 + i * 100,
            text=f"msg-{i}",
            tools=tools,
            native_turn_id=f"m{i}",
        )
    conn.commit()

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
    try:
        init = rdr.get_turns(sid)
        assert init is not None and init["turn_count"] == 21
        r0 = init["rev"]

        # 1. Earlier update on seq=18 commits and notifies, leaving cached entry dirty=True, dirty_from_seq=18.
        seq18, mut18 = v2db.upsert_turn(
            conn,
            session_id=sid,
            role="user",
            ts=5000,
            text="tail-update-18",
            native_turn_id="m18",
            merge_existing=True,
        )
        assert seq18 == 18 and mut18 is True
        conn.commit()
        rdr.notify({sid: 18})
        assert rdr._lru[sid]["dirty"] is True and rdr._lru[sid]["dirty_from_seq"] == 18

        # 2. Concurrent in-place patch_tool_result on seq=5 commits BEFORE notify({sid: 5}).
        patched_seq = v2db.patch_tool_result(
            conn,
            sid,
            "call-5",
            status="ok",
            out_preview="early-seq5-result",
            out_bytes=17,
        )
        assert patched_seq == 5
        conn.commit()  # Production order: commit() happens BEFORE notify()

        # 3. Poll 1 (Client A & Client B) lands in the commit-before-notify window:
        #    loads only seq>=18 and advances cached rev to include the committed rev bump.
        p1 = rdr.get_turns(sid, after_seq=20, rev=r0)
        assert p1 is not None and p1["changed"] is True
        p1_seqs = [t["seq"] for t in p1["turns"]]
        assert p1_seqs == [18, 19, 20], p1_seqs  # seq=5 was skipped by partial dirty_from=18
        client_rev = p1["rev"]

        # 4. Updater now finishes its tick and calls notify({sid: 5}).
        rdr.notify({sid: 5})

        # 5. Poll 2 (Client A at after_seq=20, rev=client_rev) MUST NOT fast-path changed=False;
        #    it must deliver the patched seq=5 (without resending seq 0..4).
        p2 = rdr.get_turns(sid, after_seq=20, rev=client_rev)
        assert p2 is not None and p2["changed"] is True, f"seq=5 stranded by changed=False: {p2}"
        assert p2["rev"] > client_rev
        p2_by_seq = {t["seq"]: t for t in p2["turns"]}
        assert min(p2_by_seq) == 5, sorted(p2_by_seq)
        assert p2_by_seq[5]["tools"][0]["status"] == "ok"
        assert p2_by_seq[5]["tools"][0]["out_preview"] == "early-seq5-result"

        # 5b. A second tab (Client B) that also held client_rev still gets seq=5 even after Client A cleared dirty.
        p2_tab_b = rdr.get_turns(sid, after_seq=20, rev=client_rev)
        assert p2_tab_b is not None and p2_tab_b["changed"] is True
        assert 5 in {t["seq"] for t in p2_tab_b["turns"]}

        # 6. Steady-state Poll 3 converges cleanly to changed=False (no infinite resend loop).
        p3 = rdr.get_turns(sid, after_seq=20, rev=p2["rev"])
        assert p3 is not None and p3["changed"] is False and p3["turns"] == []

        # 7. Subsequent normal append (seq=21) still uses exact-rev delta resend (ONLY seq=21, no full resend).
        seq21, mut21 = v2db.upsert_turn(
            conn,
            session_id=sid,
            role="assistant",
            ts=6000,
            text="fresh-append-21",
            native_turn_id="m21",
        )
        assert seq21 == 21 and mut21 is True
        conn.commit()
        rdr.notify({sid: 21})
        p4 = rdr.get_turns(sid, after_seq=20, rev=p2["rev"])
        assert p4 is not None and p4["changed"] is True
        assert [t["seq"] for t in p4["turns"]] == [21], [t["seq"] for t in p4["turns"]]
        assert p4["turns"][0]["text"] == "fresh-append-21"
    finally:
        rdr.close()
        conn.close()


def test_c11_room_sessions_drain_truncation_logs_loud_error_and_health_counter(tmp_path: Path):
    """C11 guard: _load_room_full counts pages per state drain, stops at the 20-page cap, logs one loud error
    when has_more remains True, and exposes updater.room_sessions_truncated (keyed by state) in metrics/health."""
    db_path = tmp_path / "v2.sqlite3"
    log_path = tmp_path / "c11.log"
    httpd = v2server.build_server(
        host="127.0.0.1",
        port=0,
        db_path=db_path,
        start_updater=False,
        quiet_logs=True,
        log_file=log_path,
        updater_kwargs={"engine_db_path": None},
    )
    logged_errors: list[str] = []
    upd = v2updater.V2Updater(
        db_path,
        reader=httpd.v2_reader,
        claude_roots=(),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=tmp_path / "no-brain",
        agy_runs_root=tmp_path / "no-runs",
        engine_db_path=None,
        log_error=lambda msg, **_kw: logged_errors.append(msg),
    )
    httpd.v2_updater = upd
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    closed_pages_called = {"n": 0}

    class FakeRoom:
        def programs(self, **_kw):
            return {"items": [], "has_more": False}

        def sessions(self, **kw):
            if kw.get("backend") == "claude" and kw.get("state") == "closed":
                closed_pages_called["n"] += 1
                page = closed_pages_called["n"]
                return {
                    "items": [{"id": f"cc-closed-p{page}", "backend": "claude", "state": "closed", "title": f"Closed {page}"}],
                    "has_more": True,
                    "next_cursor": f"cursor-{page + 1}",
                }
            return {"items": [], "has_more": False}

        def sessions_by_id(self, sids):
            return {}

        def tenures(self, *_a, **_kw):
            return {"items": [], "has_more": False}

        def marks(self, **_kw):
            return {"items": [], "has_more": False, "data": {}}

        def mark_revisions(self, **_kw):
            return {"ok": True, "data": {"round_reads_since": None, "revisions": {}}}

    try:
        # Clean baseline before truncation.
        base_m = upd.metrics()
        assert base_m["room_sessions_truncated"] == {}
        assert base_m["room_sessions_truncated_total"] == 0
        assert base_m["room_sessions_page_cap"] == v2updater.ROOM_SESSIONS_MAX_PAGES == 20

        upd._load_room_full(FakeRoom())
        assert closed_pages_called["n"] == 20
        assert len(logged_errors) == 1
        assert "claude:closed" in logged_errors[0]
        assert "20-page cap" in logged_errors[0]

        m = upd.metrics()
        assert m["room_sessions_truncated"] == {"claude:closed": 1}
        assert m["room_sessions_truncated_total"] == 1

        st, _h, body = _v2_fetch(port, "/api/v2/health")
        assert st == 200
        health = json.loads(body)
        assert health["updater"]["room_sessions_truncated"] == {"claude:closed": 1}
        assert health["updater"]["room_sessions_truncated_total"] == 1
        assert health["updater"]["room_sessions_page_cap"] == 20
    finally:
        upd.stop()
        httpd.shutdown()
        httpd.server_close()
        httpd.v2_reader.close()
        thread.join(timeout=2)


def test_server_aborted_client_pipes_count_as_client_disconnects_not_http_errors(tmp_path: Path, monkeypatch):
    """Aborted client sockets (BrokenPipeError / ConnectionResetError) escaping finish_request or handle_error
    classify as client_disconnects rather than inflating http_errors."""
    db_path = tmp_path / "v2.sqlite3"
    log_path = tmp_path / "pipes.log"
    httpd = v2server.build_server(
        host="127.0.0.1",
        port=0,
        db_path=db_path,
        start_updater=False,
        quiet_logs=True,
        log_file=log_path,
    )
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        orig_finish = httpd.finish_request
        faults = [BrokenPipeError("broken pipe on flush"), ConnectionResetError(104, "peer reset on keep-alive")]

        def pipe_finish(req, addr):
            if faults:
                raise faults.pop(0)
            return orig_finish(req, addr)

        monkeypatch.setattr(httpd, "finish_request", pipe_finish)
        for _ in range(2):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                c.request("GET", "/api/v2/health")
                with pytest.raises(http.client.HTTPException):
                    c.getresponse()
            finally:
                c.close()
        monkeypatch.setattr(httpd, "finish_request", orig_finish)

        st, _h, body = _v2_fetch(port, "/api/v2/health")
        assert st == 200
        h = json.loads(body)
        assert h["client_disconnects"] >= 2
        assert h["http_errors"] == 0
        assert h["last_http_error"] is None
    finally:
        httpd.shutdown()
        httpd.server_close()
        httpd.v2_reader.close()
        thread.join(timeout=2)


def test_v2_rounds_pane_clears_removed_last_tag_synchronously_without_touching_other_sessions():
    """Removing the last tag on an unstarred/unnoted turn omits it from session_marks.turns; v2-rounds-pane
    must clear it.tags synchronously in the subscriber before poll(true) resolves, while preserving other sessions' tags."""
    body = r"""
    const SID_A = 'cc-7a7a7a7a-1111-2222-3333-444444444401';
    const SID_B = 'cc-7b7b7b7b-1111-2222-3333-444444444402';
    const SUBJ_A = 'turn:' + SID_A + '@m1';
    const SUBJ_B = 'turn:' + SID_B + '@m1';
    const tagDefs = [
      { tag_id: 't1aaaaaa', name: 'One', color: 'gray', created_at: 1 },
    ];
    let holdNextPoll = false;
    let releasePoll = null;
    const client = M.createMarksClient({
      doc,
      fetchImpl: routeFetch((u, opts) => {
        if (u.includes('/api/v2/managers')) return jsonResp(200, { ok: true, available: true, managers: [] });
        if (u.includes('/api/v2/marks') && opts && opts.method === 'POST') {
          // Removing the last tag omits SUBJ_A from session_marks.turns.
          return jsonResp(200, {
            ok: true,
            scope: 'session',
            session: SID_A,
            subject: SUBJ_A,
            session_marks: {
              ok: true,
              available: true,
              session_id: SID_A,
              tag_defs: tagDefs,
              round_reads_since: null,
              session: { starred: false, pinned: false, name: null, manager_session: null, tags: [] },
              turns: {},
            },
          });
        }
        if (u.includes('/api/v2/rounds')) {
          if (holdNextPoll) {
            return new Promise(resolve => {
              releasePoll = () => resolve(jsonResp(200, {
                ok: true,
                available: true,
                scope: 'all',
                rev: 2,
                round_reads_since: null,
                tag_defs: tagDefs,
                unread_count: 0,
                items: [
                  mkRoundsItem(SUBJ_A, SID_A, 1, { tags: [] }),
                  mkRoundsItem(SUBJ_B, SID_B, 1, { tags: ['t1aaaaaa'] }),
                ],
              }));
            });
          }
          return jsonResp(200, {
            ok: true,
            available: true,
            scope: 'all',
            rev: 1,
            round_reads_since: null,
            tag_defs: tagDefs,
            unread_count: 0,
            items: [
              mkRoundsItem(SUBJ_A, SID_A, 1, { tags: ['t1aaaaaa'] }),
              mkRoundsItem(SUBJ_B, SID_B, 1, { tags: ['t1aaaaaa'] }),
            ],
          });
        }
        return jsonResp(200, { ok: true });
      }),
    });

    const rounds = R.mountV2Rounds(newHost(), { marksClient: client, defaultScope: 'all', pollIntervalMs: 999999, callbacks: {} });
    await flush(24);

    let capturedA = null;
    let capturedB = null;
    const origOpen = client.openTagPopover;
    client.openTagPopover = (anchorEl, subject, label, opts) => {
      if (subject === SUBJ_A) capturedA = opts;
      if (subject === SUBJ_B) capturedB = opts;
      return origOpen(anchorEl, subject, label, opts);
    };

    const tagBtns = [];
    const walkBtns = el => {
      if (!el) return;
      if (el.tagName === 'BUTTON' && String(el.textContent || '').includes('🏷')) tagBtns.push(el);
      for (const ch of (el.children || [])) walkBtns(ch);
    };
    walkBtns(rounds.listEl);
    eq(tagBtns.length, 2, 'two turn tag buttons in All scope');
    tagBtns[0].onclick({ stopPropagation() {} });
    tagBtns[1].onclick({ stopPropagation() {} });
    ok(capturedA && capturedB, 'captured tag getters for both sessions');
    eq(JSON.stringify(capturedA.getTags()), JSON.stringify(['t1aaaaaa']), 'initial tag on SID_A');
    eq(JSON.stringify(capturedB.getTags()), JSON.stringify(['t1aaaaaa']), 'initial tag on SID_B');

    // Hold the follow-up poll(true) so we prove the synchronous update happens BEFORE poll resolves.
    holdNextPoll = true;
    await client.postMark({ action: 'untag', subject: SUBJ_A, tag_id: 't1aaaaaa' });
    eq(JSON.stringify(capturedA.getTags()), JSON.stringify([]), 'SID_A removed tag clears synchronously before poll resolves');
    eq(JSON.stringify(capturedB.getTags()), JSON.stringify(['t1aaaaaa']), 'SID_B tag untouched by SID_A session_marks snapshot');

    if (releasePoll) releasePoll();
    await flush(12);
    rounds.destroy();
    """
    _run_node_js(body)


# --------------------------------------------------------------------------- Mid-turn queued messages (UnitSpec [ap:B4WU1H])


def _midturn_t1_lines(source_uuid: str, *, attachment_extra: dict | None = None, prompt: str = "mid-turn words") -> list[dict]:
    """Build T1's canonical Claude JSONL sequence: user u1, assistant m1 tool_use, user tool_result, queued_command attachment, assistant m2."""
    att = {
        "type": "queued_command",
        "prompt": prompt,
        "commandMode": "prompt",
    }
    if source_uuid:
        att["source_uuid"] = source_uuid
    if attachment_extra:
        att.update(attachment_extra)
    return [
        {"type": "user", "uuid": "u1", "timestamp": "2026-12-14T14:00:00Z", "message": {"role": "user", "content": "initial ask"}},
        {
            "type": "assistant",
            "uuid": "a1",
            "timestamp": "2026-12-14T14:00:01Z",
            "message": {
                "id": "msg_m1",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [{"type": "tool_use", "id": "toolu_m1", "name": "Bash", "input": {"command": "echo hi"}}],
            },
        },
        {
            "type": "user",
            "uuid": "u_tr1",
            "timestamp": "2026-12-14T14:00:02Z",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "toolu_m1", "content": "hi", "is_error": False}],
            },
        },
        {
            "type": "attachment",
            "uuid": "att-rec-0001",
            "timestamp": "2026-12-14T14:00:03Z",
            "isSidechain": False,
            "attachment": att,
        },
        {
            "type": "assistant",
            "uuid": "a2",
            "timestamp": "2026-12-14T14:00:04Z",
            "message": {
                "id": "msg_m2",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [{"type": "text", "text": "after mid-turn"}],
            },
        },
    ]


def _make_claude_updater_and_reader(tmp_path: Path, claude_root: Path, *, cache_max: int = 20, process_generation: int | None = None):
    db_path = tmp_path / "v2.sqlite3"
    rdr_kwargs: dict = {"cache_max": cache_max, "engine_db_path": None}
    if process_generation is not None:
        rdr_kwargs["process_generation"] = process_generation
    rdr = v2reader.V2Reader(db_path, **rdr_kwargs)
    upd = v2updater.V2Updater(
        db_path,
        reader=rdr,
        claude_roots=(claude_root,),
        opencode_db_path=tmp_path / "missing.db",
        agy_brain_root=tmp_path / "no-brain",
        agy_runs_root=tmp_path / "no-runs",
        engine_db_path=None,
    )
    return db_path, upd, rdr


def test_midturn_queued_attachment_becomes_user_turn_in_file_order(tmp_path: Path):
    """T1: delivered queued_command attachment becomes a user turn in file order keyed by source_uuid."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t1"
    proj.mkdir(parents=True)
    uid = "11111111-aaaa-4bbb-8ccc-000000000001"
    s1 = "aaaaaaaa-1111-4222-8333-000000000001"
    f = proj / f"{uid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in _midturn_t1_lines(s1)) + "\n", encoding="utf-8")

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        sid = f"cc-{uid}"
        ro = v2db.open_ro(db_path)
        try:
            rows = ro.execute(
                "SELECT seq, native_turn_id, role, ts, text, thinking, tools_json FROM turns WHERE session_id = ? ORDER BY seq ASC",
                (sid,),
            ).fetchall()
        finally:
            ro.close()
        assert [(r["seq"], r["native_turn_id"], r["role"]) for r in rows] == [
            (0, "u1", "user"),
            (1, "msg_m1", "assistant"),
            (2, s1, "user"),
            (3, "msg_m2", "assistant"),
        ]
        assert rows[2]["text"] == "mid-turn words"
        assert rows[2]["ts"] == v2parsers.iso_to_ms("2026-12-14T14:00:03Z")
        assert rows[2]["thinking"] is None
        assert rows[2]["tools_json"] == rows[0]["tools_json"] and rows[2]["tools_json"] is None
    finally:
        upd.stop()
        rdr.close()


def test_midturn_task_notification_attachment_is_a_user_turn(tmp_path: Path):
    """T2: task-notification queued_command attachment becomes a user turn (parity with between-turn notifications)."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t2"
    proj.mkdir(parents=True)
    uid = "11111111-aaaa-4bbb-8ccc-000000000002"
    s1 = "aaaaaaaa-1111-4222-8333-000000000002"
    f = proj / f"{uid}.jsonl"
    lines = _midturn_t1_lines(
        s1,
        attachment_extra={"commandMode": "task-notification", "origin": {"kind": "task-notification", "producer": "session-task"}},
        prompt="<task-notification>done</task-notification>",
    )
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        sid = f"cc-{uid}"
        ro = v2db.open_ro(db_path)
        try:
            rows = ro.execute(
                "SELECT seq, native_turn_id, role, text FROM turns WHERE session_id = ? ORDER BY seq ASC",
                (sid,),
            ).fetchall()
        finally:
            ro.close()
        assert [(r["seq"], r["native_turn_id"], r["role"]) for r in rows] == [
            (0, "u1", "user"),
            (1, "msg_m1", "assistant"),
            (2, s1, "user"),
            (3, "msg_m2", "assistant"),
        ]
        assert rows[2]["text"] == "<task-notification>done</task-notification>"
    finally:
        upd.stop()
        rdr.close()


def test_midturn_attachment_without_source_uuid_keys_on_record_uuid(tmp_path: Path):
    """T3: queued_command attachment without source_uuid keys native_turn_id on the record's uuid."""
    f = tmp_path / "t3.jsonl"
    r1 = "bbbbbbbb-1111-4222-8333-000000000003"
    rec = {
        "type": "attachment",
        "uuid": r1,
        "timestamp": "2026-12-14T14:00:05Z",
        "isSidechain": False,
        "attachment": {"type": "queued_command", "prompt": "no source uuid", "commandMode": "prompt"},
    }
    f.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    events, _, _, _ = v2parsers.parse_claude_delta(f, 0, None)
    assert len(events) == 1
    assert events[0]["kind"] == "turn"
    assert events[0]["role"] == "user"
    assert events[0]["native_turn_id"] == r1
    assert events[0]["text"] == "no source uuid"


def test_midturn_sidechain_meta_and_other_attachments_stay_dropped(tmp_path: Path):
    """T4: sidechain/meta/empty queued attachments, other attachment types, and queue-operation stay dropped."""
    f = tmp_path / "t4.jsonl"
    records = [
        {
            "type": "attachment",
            "uuid": "r-sidechain",
            "timestamp": "2026-12-14T14:01:00Z",
            "isSidechain": True,
            "attachment": {"type": "queued_command", "prompt": "sidechain msg", "source_uuid": "s-side"},
        },
        {
            "type": "attachment",
            "uuid": "r-meta",
            "timestamp": "2026-12-14T14:01:01Z",
            "isMeta": True,
            "attachment": {"type": "queued_command", "prompt": "meta msg", "source_uuid": "s-meta"},
        },
        {
            "type": "attachment",
            "uuid": "r-empty",
            "timestamp": "2026-12-14T14:01:02Z",
            "isSidechain": False,
            "attachment": {"type": "queued_command", "prompt": "", "source_uuid": "s-empty"},
        },
        {
            "type": "attachment",
            "uuid": "r-silent",
            "timestamp": "2026-12-14T14:01:03Z",
            "attachment": {"type": "silent_turn_reminder", "prompt": "reminder"},
        },
        {
            "type": "attachment",
            "uuid": "r-edited",
            "timestamp": "2026-12-14T14:01:04Z",
            "attachment": {"type": "edited_text_file", "filename": "foo.py"},
        },
        {
            "type": "queue-operation",
            "operation": "enqueue",
            "timestamp": "2026-12-14T14:01:05Z",
            "content": "queued text",
        },
    ]
    f.write_text("\n".join(json.dumps(x) for x in records) + "\n", encoding="utf-8")
    events, _, _, _ = v2parsers.parse_claude_delta(f, 0, None)
    assert events == []


def test_midturn_turn_served_in_order_by_reader(tmp_path: Path):
    """T5: V2Reader.get_turns serves the stored mid-turn user turn in order with canonical mark subject."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t5"
    proj.mkdir(parents=True)
    uid = "11111111-aaaa-4bbb-8ccc-000000000005"
    s1 = "aaaaaaaa-1111-4222-8333-000000000005"
    f = proj / f"{uid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in _midturn_t1_lines(s1)) + "\n", encoding="utf-8")

    _, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        sid = f"cc-{uid}"
        res = rdr.get_turns(sid)
        assert res is not None and res["turn_count"] == 4
        turns = res["turns"]
        assert [(t["seq"], t["native_turn_id"], t["role"]) for t in turns] == [
            (0, "u1", "user"),
            (1, "msg_m1", "assistant"),
            (2, s1, "user"),
            (3, "msg_m2", "assistant"),
        ]
        assert turns[2]["text"] == "mid-turn words"
        assert turns[2]["subject"] == f"turn:{sid}@{s1}"
        assert turns[2]["item_key"]
    finally:
        upd.stop()
        rdr.close()


def _seed_gen1_pre_rebuild_store(db_path: Path, jsonl_path: Path, uid: str, *, set_old_mtime: bool = False) -> tuple[str, str, int, int]:
    """Seed a store exactly as parser generation 1 left it for a T1 transcript (u1, msg_m1, msg_m2; no parser key)."""
    if set_old_mtime:
        old_ts = time.time() - 7200
        os.utime(jsonl_path, (old_ts, old_ts))
    real_path = os.path.realpath(str(jsonl_path))
    st = os.stat(real_path)
    sid = f"cc-{uid}"
    conn = v2db.open_rw(db_path)
    try:
        v2db.upsert_session(
            conn,
            sid=sid,
            runtime="claude",
            native_id=uid,
            source_path=real_path,
            title="Pre-rebuild session",
            state="closed",
            created_at=1_700_000_000_000,
            updated_at=int(st.st_mtime * 1000),
        )
        v2db.upsert_turn(conn, session_id=sid, role="user", ts=v2parsers.iso_to_ms("2026-12-14T14:00:00Z"), text="initial ask", native_turn_id="u1")
        v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=v2parsers.iso_to_ms("2026-12-14T14:00:01Z"), text="", native_turn_id="msg_m1")
        v2db.upsert_turn(conn, session_id=sid, role="assistant", ts=v2parsers.iso_to_ms("2026-12-14T14:00:04Z"), text="after mid-turn", native_turn_id="msg_m2")
        v2db.set_cursor(conn, f"claude:{real_path}", {"byte_offset": int(st.st_size), "inode": int(st.st_ino)})
        conn.commit()
    finally:
        conn.close()
    return sid, real_path, int(st.st_size), int(st.st_ino)


def test_old_parser_generation_cursor_rebuilds_session_in_file_order(tmp_path: Path):
    """T6: generation-1 cursor (missing parser key) rebuilds the session in file order via the reset branch."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t6"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000006"
    s1 = "aaaaaaaa-2222-4333-8444-000000000006"
    f = proj / f"{uid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in _midturn_t1_lines(s1)) + "\n", encoding="utf-8")

    db_path = tmp_path / "v2.sqlite3"
    sid, real_path, _, _ = _seed_gen1_pre_rebuild_store(db_path, f, uid)
    _, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        changed: dict[str, int] = {}
        resets: set[str] = set()
        assert upd._ingest_claude_file(Path(real_path), changed, reset_sids=resets) is True
        upd._conn.commit()
        assert sid in resets
        ro = v2db.open_ro(db_path)
        try:
            rows = ro.execute(
                "SELECT seq, native_turn_id, role FROM turns WHERE session_id = ? ORDER BY seq ASC",
                (sid,),
            ).fetchall()
            cur = v2db.get_cursor(ro, f"claude:{real_path}")
        finally:
            ro.close()
        assert [(r["seq"], r["native_turn_id"], r["role"]) for r in rows] == [
            (0, "u1", "user"),
            (1, "msg_m1", "assistant"),
            (2, s1, "user"),
            (3, "msg_m2", "assistant"),
        ]
        assert cur is not None and cur.get("parser") == 2
    finally:
        upd.stop()
        rdr.close()


def test_current_parser_generation_cursor_is_a_plain_delta(tmp_path: Path):
    """T7: a cursor at parser generation 2 takes a plain delta without reset and preserves parser=2."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t7"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000007"
    f = proj / f"{uid}.jsonl"
    f.write_text(_claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "first"), encoding="utf-8")

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        real_path = os.path.realpath(str(f))
        st0 = os.stat(real_path)
        sid = f"cc-{uid}"
        v2db.upsert_session(upd._conn, sid=sid, runtime="claude", native_id=uid, source_path=real_path, state="open")
        v2db.upsert_turn(upd._conn, session_id=sid, role="user", ts=1000, text="first", native_turn_id="u1")
        v2db.set_cursor(upd._conn, f"claude:{real_path}", {"byte_offset": int(st0.st_size), "inode": int(st0.st_ino), "parser": 2})
        upd._conn.commit()

        with f.open("a", encoding="utf-8") as fh:
            fh.write(_claude_jsonl_line("user", "u2", "2026-12-14T14:00:05Z", "second"))

        changed: dict[str, int] = {}
        resets: set[str] = set()
        assert upd._ingest_claude_file(Path(real_path), changed, reset_sids=resets) is True
        upd._conn.commit()
        assert sid not in resets
        cur = v2db.get_cursor(upd._conn, f"claude:{real_path}")
        assert cur is not None and cur.get("parser") == 2
        rows = upd._conn.execute(
            "SELECT seq, native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC",
            (sid,),
        ).fetchall()
        assert [(r["seq"], r["native_turn_id"]) for r in rows] == [(0, "u1"), (1, "u2")]
    finally:
        upd.stop()
        rdr.close()


def test_first_ingest_writes_current_parser_generation_without_reset(tmp_path: Path):
    """T8: first ingest (no cursor) stores turns in order, adds nothing to reset_sids, and writes parser=2."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t8"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000008"
    s1 = "aaaaaaaa-2222-4333-8444-000000000008"
    f = proj / f"{uid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in _midturn_t1_lines(s1)) + "\n", encoding="utf-8")

    _, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        real_path = os.path.realpath(str(f))
        sid = f"cc-{uid}"
        changed: dict[str, int] = {}
        resets: set[str] = set()
        assert upd._ingest_claude_file(Path(real_path), changed, reset_sids=resets) is True
        upd._conn.commit()
        assert sid not in resets
        cur = v2db.get_cursor(upd._conn, f"claude:{real_path}")
        assert cur is not None and cur.get("parser") == 2
        rows = upd._conn.execute(
            "SELECT seq, native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC",
            (sid,),
        ).fetchall()
        assert [(r["seq"], r["native_turn_id"]) for r in rows] == [
            (0, "u1"),
            (1, "msg_m1"),
            (2, s1),
            (3, "msg_m2"),
        ]
    finally:
        upd.stop()
        rdr.close()


def test_rebuild_parse_failure_is_retried_next_tick(tmp_path: Path, monkeypatch):
    """T9: parse OSError on tick 1 leaves turns and cursor intact and keeps the file selectable for tick 2."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t9"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000009"
    s1 = "aaaaaaaa-2222-4333-8444-000000000009"
    f = proj / f"{uid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in _midturn_t1_lines(s1)) + "\n", encoding="utf-8")

    db_path = tmp_path / "v2.sqlite3"
    sid, real_path, orig_size, orig_ino = _seed_gen1_pre_rebuild_store(db_path, f, uid, set_old_mtime=True)
    _, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        orig_parse = v2parsers.parse_claude_delta

        def _fail_parse(*args, **kwargs):
            raise OSError("transient read error")

        monkeypatch.setattr(v2parsers, "parse_claude_delta", _fail_parse)
        upd.tick()

        ro = v2db.open_ro(db_path)
        try:
            rows1 = ro.execute(
                "SELECT seq, native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC",
                (sid,),
            ).fetchall()
            cur1 = v2db.get_cursor(ro, f"claude:{real_path}")
        finally:
            ro.close()
        assert [(r["seq"], r["native_turn_id"]) for r in rows1] == [(0, "u1"), (1, "msg_m1"), (2, "msg_m2")]
        assert cur1 == {"byte_offset": orig_size, "inode": orig_ino}

        monkeypatch.setattr(v2parsers, "parse_claude_delta", orig_parse)
        upd.tick()

        ro = v2db.open_ro(db_path)
        try:
            rows2 = ro.execute(
                "SELECT seq, native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC",
                (sid,),
            ).fetchall()
            cur2 = v2db.get_cursor(ro, f"claude:{real_path}")
        finally:
            ro.close()
        assert [(r["seq"], r["native_turn_id"]) for r in rows2] == [
            (0, "u1"),
            (1, "msg_m1"),
            (2, s1),
            (3, "msg_m2"),
        ]
        assert cur2 is not None and cur2.get("parser") == 2
    finally:
        upd.stop()
        rdr.close()


def test_rebuild_runs_once_per_session(tmp_path: Path):
    """T10: after a session's rebuild sets parser=2, a second ingest with no file change does not reset or bump rev."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t10"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000010"
    s1 = "aaaaaaaa-2222-4333-8444-000000000010"
    f = proj / f"{uid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in _midturn_t1_lines(s1)) + "\n", encoding="utf-8")

    db_path = tmp_path / "v2.sqlite3"
    sid, real_path, _, _ = _seed_gen1_pre_rebuild_store(db_path, f, uid)
    _, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        resets1: set[str] = set()
        assert upd._ingest_claude_file(Path(real_path), {}, reset_sids=resets1) is True
        upd._conn.commit()
        assert sid in resets1
        rev_after_rebuild = int(upd._conn.execute("SELECT rev FROM sessions WHERE id = ?", (sid,)).fetchone()["rev"])

        resets2: set[str] = set()
        changed2: dict[str, int] = {}
        assert upd._ingest_claude_file(Path(real_path), changed2, reset_sids=resets2) is True
        upd._conn.commit()
        assert resets2 == set()
        assert changed2 == {}
        rev_after_second = int(upd._conn.execute("SELECT rev FROM sessions WHERE id = ?", (sid,)).fetchone()["rev"])
        assert rev_after_second == rev_after_rebuild
    finally:
        upd.stop()
        rdr.close()


def test_rolled_back_tick_reselects_its_files(tmp_path: Path):
    """T11: a tick whose commit raises discards staged skip records so the next tick rebuilds with no file change."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t11"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000011"
    s1 = "aaaaaaaa-2222-4333-8444-000000000011"
    f = proj / f"{uid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in _midturn_t1_lines(s1)) + "\n", encoding="utf-8")

    db_path = tmp_path / "v2.sqlite3"
    sid, real_path, _, _ = _seed_gen1_pre_rebuild_store(db_path, f, uid, set_old_mtime=True)
    _, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    real_conn = upd._conn

    class _FailCommitOnceConn:
        def __init__(self, inner):
            self._inner = inner
            self._failed = False

        def commit(self):
            if not self._failed:
                self._failed = True
                raise sqlite3.OperationalError("simulated commit failure")
            return self._inner.commit()

        def __getattr__(self, name):
            return getattr(self._inner, name)

    try:
        upd._conn = _FailCommitOnceConn(real_conn)
        with pytest.raises(sqlite3.OperationalError, match="simulated commit failure"):
            upd.tick()
        upd._conn = real_conn

        upd.tick()
        ro = v2db.open_ro(db_path)
        try:
            rows = ro.execute(
                "SELECT seq, native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC",
                (sid,),
            ).fetchall()
            cur = v2db.get_cursor(ro, f"claude:{real_path}")
        finally:
            ro.close()
        assert [(r["seq"], r["native_turn_id"]) for r in rows] == [
            (0, "u1"),
            (1, "msg_m1"),
            (2, s1),
            (3, "msg_m2"),
        ]
        assert cur is not None and cur.get("parser") == 2
    finally:
        upd._conn = real_conn
        upd.stop()
        rdr.close()


def test_rebuild_never_deletes_rows_another_file_contributed(tmp_path: Path):
    """T12: I10 refuses rebuild when a session has two Claude cursors, deleting nothing and keeping stored parser values."""
    claude_root = tmp_path / "claude"
    proj_a = claude_root / "proj-a"
    proj_b = claude_root / "proj-b"
    proj_a.mkdir(parents=True)
    proj_b.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000012"
    s1 = "aaaaaaaa-2222-4333-8444-000000000012"
    fa = proj_a / f"{uid}.jsonl"
    fb = proj_b / f"{uid}.jsonl"
    fa.write_text("\n".join(json.dumps(x) for x in _midturn_t1_lines(s1)) + "\n", encoding="utf-8")
    fb.write_text(_claude_jsonl_line("user", "u_from_b", "2026-12-14T14:05:00Z", "from second file"), encoding="utf-8")

    real_a = os.path.realpath(str(fa))
    real_b = os.path.realpath(str(fb))
    sta = os.stat(real_a)
    stb = os.stat(real_b)
    sid = f"cc-{uid}"

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        v2db.upsert_session(upd._conn, sid=sid, runtime="claude", native_id=uid, source_path=real_b, state="closed")
        v2db.upsert_turn(upd._conn, session_id=sid, role="user", ts=1000, text="initial ask", native_turn_id="u1")
        v2db.upsert_turn(upd._conn, session_id=sid, role="user", ts=2000, text="from second file", native_turn_id="u_from_b")
        v2db.set_cursor(upd._conn, f"claude:{real_a}", {"byte_offset": int(sta.st_size), "inode": int(sta.st_ino)})
        v2db.set_cursor(upd._conn, f"claude:{real_b}", {"byte_offset": int(stb.st_size), "inode": int(stb.st_ino)})
        upd._conn.commit()

        resets: set[str] = set()
        assert upd._ingest_claude_file(Path(real_a), {}, reset_sids=resets) is True
        assert upd._ingest_claude_file(Path(real_b), {}, reset_sids=resets) is True
        upd._conn.commit()

        assert resets == set()
        rows = upd._conn.execute(
            "SELECT seq, native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC",
            (sid,),
        ).fetchall()
        assert [(r["seq"], r["native_turn_id"]) for r in rows] == [(0, "u1"), (1, "u_from_b")]
        cur_a = v2db.get_cursor(upd._conn, f"claude:{real_a}")
        cur_b = v2db.get_cursor(upd._conn, f"claude:{real_b}")
        assert cur_a is not None and "parser" not in cur_a
        assert cur_b is not None and "parser" not in cur_b
    finally:
        upd.stop()
        rdr.close()


def test_on_demand_signature_is_taken_before_the_read(tmp_path: Path, monkeypatch):
    """T15: _ingest_single takes its file signature before parsing so a line appended after parse is read on the next tick."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t15"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000015"
    f = proj / f"{uid}.jsonl"
    f.write_text(_claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "first"), encoding="utf-8")

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        sid = f"cc-{uid}"
        with f.open("a", encoding="utf-8") as fh:
            fh.write(_claude_jsonl_line("user", "u2", "2026-12-14T14:00:01Z", "second"))

        orig_parse = v2parsers.parse_claude_delta
        appended = {"done": False}

        def _parse_then_append(path, byte_offset=0, prev_inode=None):
            res = orig_parse(path, byte_offset, prev_inode)
            if not appended["done"] and os.path.realpath(str(path)) == os.path.realpath(str(f)):
                appended["done"] = True
                with Path(path).open("a", encoding="utf-8") as fh:
                    fh.write(_claude_jsonl_line("user", "u9", "2026-12-14T14:00:02Z", "raced line"))
            return res

        monkeypatch.setattr(v2parsers, "parse_claude_delta", _parse_then_append)
        assert upd.request_ingest(sid) is True
        monkeypatch.setattr(v2parsers, "parse_claude_delta", orig_parse)

        upd.tick()
        ro = v2db.open_ro(db_path)
        try:
            nids = [r["native_turn_id"] for r in ro.execute("SELECT native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid,)).fetchall()]
        finally:
            ro.close()
        assert nids == ["u1", "u2", "u9"]
    finally:
        upd.stop()
        rdr.close()


def test_cursor_only_on_demand_ingest_commits_before_its_signature_publishes(tmp_path: Path):
    """T16: a cursor-only on-demand ingest commits its cursor advance and publishes its pre-read signature."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t16"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000016"
    f = proj / f"{uid}.jsonl"
    f.write_text(_claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "first"), encoding="utf-8")

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        sid = f"cc-{uid}"
        real_path = os.path.realpath(str(f))

        with f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "queue-operation", "operation": "enqueue", "timestamp": "2026-12-14T14:00:05Z"}) + "\n")
        st_before = os.stat(real_path)
        expected_sig = (int(st_before.st_ino), int(st_before.st_size), int(st_before.st_mtime_ns))

        assert upd.request_ingest(sid) is True
        ro = v2db.open_ro(db_path)
        try:
            cur = v2db.get_cursor(ro, f"claude:{real_path}")
        finally:
            ro.close()
        assert cur is not None and cur["byte_offset"] == int(st_before.st_size)
        assert upd._claude_file_stats.get(real_path) == expected_sig
    finally:
        upd.stop()
        rdr.close()


def test_failed_on_demand_ingest_leaves_nothing_for_a_later_commit(tmp_path: Path, monkeypatch):
    """T17: a RuntimeError after a reset delete on the synchronous on-demand route rolls back so a later commit saves nothing."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t17"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000017"
    f = proj / f"{uid}.jsonl"
    f.write_text(
        _claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "long original user text to allow shrink reset")
        + _claude_jsonl_line("assistant", "a1", "2026-12-14T14:00:01Z", "long original assistant text"),
        encoding="utf-8",
    )

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        sid = f"cc-{uid}"
        real_path = os.path.realpath(str(f))
        orig_cur = v2db.get_cursor(upd._conn, f"claude:{real_path}")

        f.write_text(_claude_jsonl_line("user", "u2", "2026-12-14T14:01:00Z", "short"), encoding="utf-8")

        def _boom(*args, **kwargs):
            raise RuntimeError("upsert boom")

        monkeypatch.setattr(v2db, "upsert_turn", _boom)
        with pytest.raises(RuntimeError, match="upsert boom"):
            upd.request_ingest(sid)
        upd._conn.commit()

        ro = v2db.open_ro(db_path)
        try:
            nids = [r["native_turn_id"] for r in ro.execute("SELECT native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid,)).fetchall()]
            cur = v2db.get_cursor(ro, f"claude:{real_path}")
        finally:
            ro.close()
        assert nids == ["u1", "msg_a1"]
        assert cur == orig_cur
    finally:
        upd.stop()
        rdr.close()


def test_committed_reset_reaches_cached_reader_when_prune_fails(tmp_path: Path, monkeypatch):
    """T18: tick notifies the reader immediately after commit, so a failing prune cannot strand a cached clean entry."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t18"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000018"
    f = proj / f"{uid}.jsonl"
    f.write_text(_claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "long original message before shrink"), encoding="utf-8")

    _, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        sid = f"cc-{uid}"
        first = rdr.get_turns(sid)
        assert first is not None and [t["text"] for t in first["turns"]] == ["long original message before shrink"]

        f.write_text(_claude_jsonl_line("user", "u2", "2026-12-14T14:01:00Z", "short"), encoding="utf-8")

        def _fail_prune():
            raise RuntimeError("prune exploded")

        monkeypatch.setattr(upd, "_maybe_prune", _fail_prune)
        with pytest.raises(RuntimeError, match="prune exploded"):
            upd.tick()

        res = rdr.get_turns(sid, reset_epoch=first["reset_epoch"], rev=first["rev"], after_seq=first["turns"][-1]["seq"])
        assert res is not None
        assert res["reset"] is True
        assert [t["text"] for t in res["turns"]] == ["short"]
    finally:
        upd.stop()
        rdr.close()


def test_failed_on_demand_stat_after_reset_commits_nothing(tmp_path: Path, monkeypatch):
    """T20: an OSError inside _ingest_claude_file after a reset delete propagates out of _ingest_single and rolls back."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t20"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000020"
    f = proj / f"{uid}.jsonl"
    f.write_text(
        _claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "long original user text for t20 shrink")
        + _claude_jsonl_line("assistant", "a1", "2026-12-14T14:00:01Z", "long original assistant text for t20"),
        encoding="utf-8",
    )

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        sid = f"cc-{uid}"
        real_path = os.path.realpath(str(f))
        orig_cur = v2db.get_cursor(upd._conn, f"claude:{real_path}")

        f.write_text(_claude_jsonl_line("user", "u2", "2026-12-14T14:01:00Z", "short"), encoding="utf-8")

        orig_parse = v2parsers.parse_claude_delta
        moved = tmp_path / "moved_away.jsonl"

        def _parse_then_move(path, byte_offset=0, prev_inode=None):
            res = orig_parse(path, byte_offset, prev_inode)
            if os.path.realpath(str(path)) == real_path and Path(path).exists():
                Path(path).rename(moved)
            return res

        monkeypatch.setattr(v2parsers, "parse_claude_delta", _parse_then_move)
        with pytest.raises(OSError):
            upd.request_ingest(sid)
        upd._conn.commit()

        ro = v2db.open_ro(db_path)
        try:
            nids = [r["native_turn_id"] for r in ro.execute("SELECT native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid,)).fetchall()]
            cur = v2db.get_cursor(ro, f"claude:{real_path}")
        finally:
            ro.close()
        assert nids == ["u1", "msg_a1"]
        assert cur == orig_cur
    finally:
        upd.stop()
        rdr.close()


def test_failed_pre_read_stat_keeps_listed_file_selectable(tmp_path: Path, monkeypatch):
    """T23: PermissionError on a listed file's pre-read stat keeps it on the watchlist so the next tick rebuilds it."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t23"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000023"
    s1 = "aaaaaaaa-2222-4333-8444-000000000023"
    f = proj / f"{uid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in _midturn_t1_lines(s1)) + "\n", encoding="utf-8")

    db_path = tmp_path / "v2.sqlite3"
    sid, real_path, orig_size, orig_ino = _seed_gen1_pre_rebuild_store(db_path, f, uid, set_old_mtime=True)
    _, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        orig_stat = Path.stat
        tripped = {"done": False}

        def _stat_fail_once(self, *args, **kwargs):
            if not tripped["done"] and str(self) == real_path:
                tripped["done"] = True
                raise PermissionError("temporary EACCES")
            return orig_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", _stat_fail_once)
        upd.tick()
        monkeypatch.setattr(Path, "stat", orig_stat)

        assert tripped["done"] is True
        ro = v2db.open_ro(db_path)
        try:
            rows1 = ro.execute("SELECT seq, native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid,)).fetchall()
            cur1 = v2db.get_cursor(ro, f"claude:{real_path}")
        finally:
            ro.close()
        assert [(r["seq"], r["native_turn_id"]) for r in rows1] == [(0, "u1"), (1, "msg_m1"), (2, "msg_m2")]
        assert cur1 == {"byte_offset": orig_size, "inode": orig_ino}

        upd.tick()
        ro = v2db.open_ro(db_path)
        try:
            rows2 = ro.execute("SELECT seq, native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid,)).fetchall()
            cur2 = v2db.get_cursor(ro, f"claude:{real_path}")
        finally:
            ro.close()
        assert [(r["seq"], r["native_turn_id"]) for r in rows2] == [
            (0, "u1"),
            (1, "msg_m1"),
            (2, s1),
            (3, "msg_m2"),
        ]
        assert cur2 is not None and cur2.get("parser") == 2
    finally:
        upd.stop()
        rdr.close()


def test_watched_file_stat_error_keeps_tick_and_file(tmp_path: Path, monkeypatch):
    """T24: a PermissionError statting one watched file neither rolls back the tick for another file nor drops the errored file."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t24"
    proj.mkdir(parents=True)
    uid_a = "22222222-aaaa-4bbb-8ccc-000000000024"
    uid_b = "22222222-aaaa-4bbb-8ccc-000000000124"
    fa = proj / f"{uid_a}.jsonl"
    fb = proj / f"{uid_b}.jsonl"
    fa.write_text(_claude_jsonl_line("user", "ua1", "2026-12-14T14:00:00Z", "a1"), encoding="utf-8")
    fb.write_text(_claude_jsonl_line("user", "ub1", "2026-12-14T14:00:00Z", "b1"), encoding="utf-8")

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        real_a = os.path.realpath(str(fa))
        sid_a = f"cc-{uid_a}"
        sid_b = f"cc-{uid_b}"
        assert real_a in upd._claude_open_paths

        with fa.open("a", encoding="utf-8") as fh:
            fh.write(_claude_jsonl_line("user", "ua2", "2026-12-14T14:00:05Z", "a2"))
        with fb.open("a", encoding="utf-8") as fh:
            fh.write(_claude_jsonl_line("user", "ub2", "2026-12-14T14:00:05Z", "b2"))

        orig_stat = Path.stat
        tripped = {"done": False}

        def _stat_fail_a_once(self, *args, **kwargs):
            if not tripped["done"] and str(self) == real_a:
                tripped["done"] = True
                raise PermissionError("temporary EACCES on A")
            return orig_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", _stat_fail_a_once)
        upd.tick()
        monkeypatch.setattr(Path, "stat", orig_stat)

        assert tripped["done"] is True
        assert real_a in upd._claude_open_paths
        ro = v2db.open_ro(db_path)
        try:
            b_nids = [r["native_turn_id"] for r in ro.execute("SELECT native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid_b,)).fetchall()]
        finally:
            ro.close()
        assert b_nids == ["ub1", "ub2"]

        upd.tick()
        ro = v2db.open_ro(db_path)
        try:
            a_nids = [r["native_turn_id"] for r in ro.execute("SELECT native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid_a,)).fetchall()]
        finally:
            ro.close()
        assert a_nids == ["ua1", "ua2"]
    finally:
        upd.stop()
        rdr.close()


def test_absent_watched_file_leaves_selection_and_returns_with_its_folder(tmp_path: Path):
    """T25: a watched file renamed out leaves selection on FileNotFoundError and is picked up again when renamed back."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t25"
    proj.mkdir(parents=True)
    uid = "22222222-aaaa-4bbb-8ccc-000000000025"
    f = proj / f"{uid}.jsonl"
    f.write_text(_claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "before rename"), encoding="utf-8")

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        sid = f"cc-{uid}"
        real_f = os.path.realpath(str(f))
        assert real_f in upd._claude_open_paths

        outside = tmp_path / f"{uid}.jsonl.out"
        f.rename(outside)
        upd.tick()
        assert real_f not in upd._claude_open_paths

        # Ensure directory mtime advances on rename back even on coarse filesystem ticks.
        prev_dir_mtime = os.stat(proj).st_mtime_ns
        outside.rename(f)
        with f.open("a", encoding="utf-8") as fh:
            fh.write(_claude_jsonl_line("user", "u_back", "2026-12-14T14:01:00Z", "returned"))
        if os.stat(proj).st_mtime_ns == prev_dir_mtime:
            os.utime(proj, ns=(prev_dir_mtime + 1_000_000, prev_dir_mtime + 1_000_000))

        upd.tick()
        ro = v2db.open_ro(db_path)
        try:
            nids = [r["native_turn_id"] for r in ro.execute("SELECT native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid,)).fetchall()]
        finally:
            ro.close()
        assert nids == ["u1", "u_back"]
    finally:
        upd.stop()
        rdr.close()


def test_exception_mid_pass_reselects_later_listed_files(tmp_path: Path, monkeypatch):
    """T26: an exception from the first candidate of a newly listed folder discards the staged folder mtime so tick 2 reads both."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t26"
    proj.mkdir(parents=True)
    uid1 = "22222222-aaaa-4bbb-8ccc-000000000026"
    uid2 = "22222222-aaaa-4bbb-8ccc-000000000126"
    f1 = proj / f"{uid1}.jsonl"
    f2 = proj / f"{uid2}.jsonl"
    f1.write_text(_claude_jsonl_line("user", "x1_old", "2026-12-14T12:00:00Z", "x1 old"), encoding="utf-8")
    f2.write_text(_claude_jsonl_line("user", "x2_old", "2026-12-14T12:00:00Z", "x2 old"), encoding="utf-8")

    db_path = tmp_path / "v2.sqlite3"
    real1 = os.path.realpath(str(f1))
    real2 = os.path.realpath(str(f2))
    st1 = os.stat(real1)
    st2 = os.stat(real2)
    sid1 = f"cc-{uid1}"
    sid2 = f"cc-{uid2}"
    conn = v2db.open_rw(db_path)
    try:
        for sid, uid, rp, st, tid, txt in (
            (sid1, uid1, real1, st1, "x1_old", "x1 old"),
            (sid2, uid2, real2, st2, "x2_old", "x2 old"),
        ):
            v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=uid, source_path=rp, state="closed")
            v2db.upsert_turn(conn, session_id=sid, role="user", ts=1000, text=txt, native_turn_id=tid)
            v2db.set_cursor(conn, f"claude:{rp}", {"byte_offset": int(st.st_size), "inode": int(st.st_ino), "parser": 2})
        conn.commit()
    finally:
        conn.close()

    with f1.open("a", encoding="utf-8") as fh:
        fh.write(_claude_jsonl_line("user", "x1_new", "2026-12-14T12:05:00Z", "x1 new"))
    with f2.open("a", encoding="utf-8") as fh:
        fh.write(_claude_jsonl_line("user", "x2_new", "2026-12-14T12:05:00Z", "x2 new"))
    old_ts = time.time() - 7200
    os.utime(f1, (old_ts, old_ts))
    os.utime(f2, (old_ts, old_ts))

    _, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        orig_parse = v2parsers.parse_claude_delta
        failed_once = {"done": False}

        def _fail_first_parse(*args, **kwargs):
            if not failed_once["done"]:
                failed_once["done"] = True
                raise RuntimeError("mid-pass failure")
            return orig_parse(*args, **kwargs)

        monkeypatch.setattr(v2parsers, "parse_claude_delta", _fail_first_parse)
        with pytest.raises(RuntimeError, match="mid-pass failure"):
            upd.tick()
        monkeypatch.setattr(v2parsers, "parse_claude_delta", orig_parse)

        ro = v2db.open_ro(db_path)
        try:
            n1_mid = [r["native_turn_id"] for r in ro.execute("SELECT native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid1,)).fetchall()]
            n2_mid = [r["native_turn_id"] for r in ro.execute("SELECT native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid2,)).fetchall()]
        finally:
            ro.close()
        assert n1_mid == ["x1_old"]
        assert n2_mid == ["x2_old"]

        upd.tick()
        ro = v2db.open_ro(db_path)
        try:
            n1_end = [r["native_turn_id"] for r in ro.execute("SELECT native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid1,)).fetchall()]
            n2_end = [r["native_turn_id"] for r in ro.execute("SELECT native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC", (sid2,)).fetchall()]
        finally:
            ro.close()
        assert n1_end == ["x1_old", "x1_new"]
        assert n2_end == ["x2_old", "x2_new"]
    finally:
        upd.stop()
        rdr.close()


def test_unaccounted_client_rev_is_answered_as_reset(tmp_path: Path):
    """T13: a client revision outside the reader's retained change floor..published rev answers reset=True from seq 0."""
    db_path = tmp_path / "v2.sqlite3"
    sid = "cc-33333333-aaaa-4bbb-8ccc-000000000013"
    conn = v2db.open_rw(db_path)
    try:
        v2db.upsert_session(conn, sid=sid, runtime="claude", native_id=sid[3:], title="Unaccounted rev", state="open")
        for i in range(12):
            v2db.upsert_turn(conn, session_id=sid, role="user", ts=1000 + i, text=f"turn {i}", native_turn_id=f"u{i}")
        conn.commit()
    finally:
        conn.close()

    rdr = v2reader.V2Reader(db_path, engine_db_path=None)
    try:
        first = rdr.get_turns(sid)
        assert first is not None and first["turn_count"] == 12
        old_rev = first["rev"]
        epoch = first["reset_epoch"]

        # Advance past the 64-entry _rev_changes collapse so floor > old_rev.
        for _ in range(70):
            rdr.notify({sid: 11})
            latest = rdr.get_turns(sid)
            assert latest is not None

        res = rdr.get_turns(sid, after_seq=11, rev=old_rev, reset_epoch=epoch)
        assert res is not None
        assert res["reset"] is True, res
        assert [t["seq"] for t in res["turns"]] == list(range(12))

        # Also check a client revision strictly newer than the reader's published rev.
        res_hi = rdr.get_turns(sid, after_seq=11, rev=latest["rev"] + 10, reset_epoch=epoch)
        assert res_hi is not None
        assert res_hi["reset"] is True, res_hi
        assert [t["seq"] for t in res_hi["turns"]] == list(range(12))
    finally:
        rdr.close()


def test_open_pane_converges_across_restart_rebuild(tmp_path: Path):
    """T14: a pane holding pre-restart reset_epoch=1 and equal rev/after_seq resets and receives S1 in place after restart+rebuild."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t14"
    proj.mkdir(parents=True)
    uid = "33333333-aaaa-4bbb-8ccc-000000000014"
    s1 = "aaaaaaaa-3333-4444-8555-000000000014"
    f = proj / f"{uid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in _midturn_t1_lines(s1)) + "\n", encoding="utf-8")

    db_path = tmp_path / "v2.sqlite3"
    sid, _, _, _ = _seed_gen1_pre_rebuild_store(db_path, f, uid)

    rdr0 = v2reader.V2Reader(db_path, engine_db_path=None, process_generation=0)
    try:
        rdr0.notify({sid: 0}, reset_sids={sid})
        pane_before = rdr0.get_turns(sid)
        assert pane_before is not None
        kept_epoch = pane_before["reset_epoch"]
        assert kept_epoch == 1
        kept_after_seq = pane_before["turns"][-1]["seq"]
    finally:
        rdr0.close()

    _, upd1, rdr1 = _make_claude_updater_and_reader(tmp_path, claude_root, process_generation=1)
    try:
        upd1.tick()
        fresh = rdr1.get_turns(sid)
        assert fresh is not None
        published_rev = fresh["rev"]

        # Poll with the new server's exact published rev, plus the pane's kept pre-restart epoch (1) and after_seq.
        res = rdr1.get_turns(sid, after_seq=kept_after_seq, rev=published_rev, reset_epoch=kept_epoch)
        assert res is not None
        assert res["reset"] is True, res
        assert res["reset_epoch"] == (1 << 32) + 1
        assert [(t["seq"], t["native_turn_id"], t["role"]) for t in res["turns"]] == [
            (0, "u1", "user"),
            (1, "msg_m1", "assistant"),
            (2, s1, "user"),
            (3, "msg_m2", "assistant"),
        ]
    finally:
        upd1.stop()
        rdr1.close()


def test_each_server_start_takes_a_new_generation(tmp_path: Path):
    """T19: build_server increments cursors['server:generation'] inside BEGIN IMMEDIATE and wires V2Reader(process_generation)."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t19"
    proj.mkdir(parents=True)
    uid = "33333333-aaaa-4bbb-8ccc-000000000019"
    f = proj / f"{uid}.jsonl"
    f.write_text(_claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "hello"), encoding="utf-8")

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
    finally:
        upd.stop()
        rdr.close()
    sid = f"cc-{uid}"

    srv1 = v2server.build_server(
        host="127.0.0.1",
        port=0,
        db_path=db_path,
        start_updater=False,
        updater_kwargs={"engine_db_path": None},
        quiet_logs=True,
    )
    try:
        r1 = srv1.v2_reader.get_turns(sid)
        assert r1 is not None and r1["reset_epoch"] == 1 * (2**32)
    finally:
        srv1.v2_reader.close()
        srv1.server_close()

    srv2 = v2server.build_server(
        host="127.0.0.1",
        port=0,
        db_path=db_path,
        start_updater=False,
        updater_kwargs={"engine_db_path": None},
        quiet_logs=True,
    )
    try:
        ro = v2db.open_ro(db_path)
        try:
            gen_cur = v2db.get_cursor(ro, "server:generation")
        finally:
            ro.close()
        assert gen_cur == {"generation": 2}
        r2 = srv2.v2_reader.get_turns(sid)
        assert r2 is not None and r2["reset_epoch"] == 2 * (2**32)
    finally:
        srv2.v2_reader.close()
        srv2.server_close()


def test_response_marker_is_never_newer_than_its_turns(tmp_path: Path, monkeypatch):
    """T21: get_turns samples reset_epoch before obtaining the entry, so a reset notified in between never stamps old turns."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t21"
    proj.mkdir(parents=True)
    uid = "33333333-aaaa-4bbb-8ccc-000000000021"
    f = proj / f"{uid}.jsonl"
    f.write_text(
        _claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "first")
        + _claude_jsonl_line("assistant", "a1", "2026-12-14T14:00:01Z", "reply"),
        encoding="utf-8",
    )

    _, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root)
    try:
        upd.tick()
        sid = f"cc-{uid}"
        first = rdr.get_turns(sid)
        assert first is not None and first["reset_epoch"] == 0
        pane_rev = first["rev"]
        pane_after = first["turns"][-1]["seq"]

        orig_load = rdr._load_or_refresh_entry
        fired = {"done": False}

        def _load_then_notify(*args, **kwargs):
            entry = orig_load(*args, **kwargs)
            if not fired["done"]:
                fired["done"] = True
                rdr.notify({sid: 0}, reset_sids={sid})
            return entry

        monkeypatch.setattr(rdr, "_load_or_refresh_entry", _load_then_notify)
        resp1 = rdr.get_turns(sid, after_seq=pane_after, rev=pane_rev, reset_epoch=first["reset_epoch"])
        monkeypatch.setattr(rdr, "_load_or_refresh_entry", orig_load)

        assert fired["done"] is True
        assert resp1 is not None
        assert resp1["reset_epoch"] == first["reset_epoch"]

        # Remove LRU and _last_rev entries so next load publishes sessions.rev (equal to pane_rev).
        with rdr._cache_lock:
            rdr._lru.pop(sid, None)
            rdr._last_rev.pop(sid, None)

        resp2 = rdr.get_turns(sid, after_seq=pane_after, rev=resp1["rev"], reset_epoch=resp1["reset_epoch"])
        assert resp2 is not None
        assert resp2["reset"] is True, resp2
        assert resp2["reset_epoch"] == first["reset_epoch"] + 1
    finally:
        upd.stop()
        rdr.close()


def test_pending_load_across_reset_and_capacity_eviction_keeps_no_old_prefix(tmp_path: Path, monkeypatch):
    """T22: capacity eviction preserves _dirty_history so a pending load across a reset installs dirty from seq 0."""
    claude_root = tmp_path / "claude"
    proj = claude_root / "proj-t22"
    proj.mkdir(parents=True)
    uid_a = "33333333-aaaa-4bbb-8ccc-000000000022"
    uid_b = "33333333-aaaa-4bbb-8ccc-000000000122"
    fa = proj / f"{uid_a}.jsonl"
    fb = proj / f"{uid_b}.jsonl"
    fa.write_text(
        _claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "u1 long text for shrink")
        + _claude_jsonl_line("assistant", "a1", "2026-12-14T14:00:01Z", "a1 long text for shrink")
        + _claude_jsonl_line("user", "u2", "2026-12-14T14:00:02Z", "u2 old turn to be replaced")
        + _claude_jsonl_line("assistant", "a2", "2026-12-14T14:00:03Z", "a2 long text for shrink")
        + _claude_jsonl_line("user", "u3", "2026-12-14T14:00:04Z", "u3 trailing turn")
        + _claude_jsonl_line("assistant", "a3", "2026-12-14T14:00:05Z", "a3 trailing turn"),
        encoding="utf-8",
    )
    fb.write_text(_claude_jsonl_line("user", "ub1", "2026-12-14T14:00:00Z", "session B"), encoding="utf-8")

    db_path, upd, rdr = _make_claude_updater_and_reader(tmp_path, claude_root, cache_max=1)
    try:
        upd.tick()
        sid_a = f"cc-{uid_a}"
        sid_b = f"cc-{uid_b}"
        real_a = os.path.realpath(str(fa))

        pane0 = rdr.get_turns(sid_a)
        assert pane0 is not None and pane0["turn_count"] == 6
        old_epoch = pane0["reset_epoch"]
        old_rev = pane0["rev"]
        old_after = pane0["turns"][-1]["seq"]

        # Mark A's cached entry dirty from seq 3 (keeps old prefix u1, a1, u2).
        rdr.notify({sid_a: 3})

        # Rewrite A shorter as u1, a1, uX, a2 (shrink reset) and commit without delivering notify yet.
        fa.write_text(
            _claude_jsonl_line("user", "u1", "2026-12-14T14:00:00Z", "u1")
            + _claude_jsonl_line("assistant", "a1", "2026-12-14T14:00:01Z", "a1")
            + _claude_jsonl_line("user", "uX", "2026-12-14T14:00:02Z", "uX")
            + _claude_jsonl_line("assistant", "a2", "2026-12-14T14:00:03Z", "a2"),
            encoding="utf-8",
        )
        changed: dict[str, int] = {}
        resets: set[str] = set()
        assert upd._ingest_claude_file(Path(real_a), changed, reset_sids=resets) is True
        upd._conn.commit()
        assert sid_a in resets

        orig_row_to_turn = v2reader._row_to_turn
        interleaved = {"done": False}

        def _row_to_turn_with_reset_and_eviction(*args, **kwargs):
            if not interleaved["done"] and kwargs.get("session_id") == sid_a:
                interleaved["done"] = True
                rdr.notify(changed, reset_sids=resets)
                # Serving B with cache_max=1 capacity-evicts A while A's load is pending.
                b_res = rdr.get_turns(sid_b)
                assert b_res is not None
            return orig_row_to_turn(*args, **kwargs)

        monkeypatch.setattr(v2reader, "_row_to_turn", _row_to_turn_with_reset_and_eviction)
        resp1 = rdr.get_turns(sid_a, after_seq=old_after, rev=old_rev, reset_epoch=old_epoch)
        monkeypatch.setattr(v2reader, "_row_to_turn", orig_row_to_turn)

        assert interleaved["done"] is True
        assert resp1 is not None
        assert resp1["reset_epoch"] == old_epoch

        resp1_tail = resp1["turns"][-1]["seq"] if resp1["turns"] else -1
        resp2 = rdr.get_turns(sid_a, after_seq=resp1_tail, rev=resp1["rev"], reset_epoch=resp1["reset_epoch"])
        assert resp2 is not None
        assert resp2["reset"] is True, resp2

        ro = v2db.open_ro(db_path)
        try:
            sql_rows = ro.execute(
                "SELECT seq, native_turn_id FROM turns WHERE session_id = ? ORDER BY seq ASC",
                (sid_a,),
            ).fetchall()
        finally:
            ro.close()
        expected = [(r["seq"], r["native_turn_id"]) for r in sql_rows]
        assert expected == [(0, "u1"), (1, "msg_a1"), (2, "uX"), (3, "msg_a2")]
        assert [(t["seq"], t["native_turn_id"]) for t in resp2["turns"]] == expected
    finally:
        upd.stop()
        rdr.close()
