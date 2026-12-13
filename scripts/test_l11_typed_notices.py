"""Targeted tests for wording-removal P6 Leg L11: one test per typed decision."""
from __future__ import annotations

import asyncio
import errno
import json
import sqlite3
import sys
import urllib.error
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent
PANE = SCRIPTS.parent / "transcription-pane"
for p in (str(SCRIPTS), str(PANE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import sqlite_errors as SE


def _make_sqlite_err(cls, msg, code):
    err = cls(msg)
    err.sqlite_errorcode = code
    return err


def test_sqlite_error_code_predicates_ignore_message_text():
    assert SE.is_sqlite_locked(_make_sqlite_err(sqlite3.OperationalError, "reworded", sqlite3.SQLITE_BUSY))
    assert SE.is_sqlite_locked(_make_sqlite_err(sqlite3.OperationalError, "reworded", sqlite3.SQLITE_LOCKED))
    assert SE.is_sqlite_locked(_make_sqlite_err(sqlite3.OperationalError, "reworded", sqlite3.SQLITE_BUSY_SNAPSHOT))
    assert not SE.is_sqlite_locked(_make_sqlite_err(sqlite3.OperationalError, "database is locked", sqlite3.SQLITE_ERROR))
    assert SE.is_sqlite_notadb(_make_sqlite_err(sqlite3.DatabaseError, "reworded", sqlite3.SQLITE_NOTADB))
    assert not SE.is_sqlite_notadb(_make_sqlite_err(sqlite3.DatabaseError, "file is not a database", sqlite3.SQLITE_ERROR))


def test_l1_history_retries_only_on_typed_sqlite_lock(monkeypatch, tmp_path):
    from memory import l1_history

    db_path = tmp_path / "archive.sqlite3"
    db_path.touch()
    monkeypatch.setattr(l1_history.time, "sleep", lambda _: None)

    calls = 0
    real_connect = sqlite3.connect

    def busy_then_ok(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _make_sqlite_err(sqlite3.OperationalError, "completely reworded", sqlite3.SQLITE_BUSY)
        con = real_connect(":memory:")
        con.execute("CREATE TABLE sessions (key TEXT, role TEXT, archived_at INT, source TEXT)")
        con.execute("CREATE TABLE bodies (key TEXT, codec TEXT, body BLOB)")
        return con

    monkeypatch.setattr(l1_history.sqlite3, "connect", busy_then_ok)
    assert l1_history.history_rows(archive_path=db_path) == []
    assert calls == 2

    def generic_with_word(*args, **kwargs):
        raise _make_sqlite_err(sqlite3.OperationalError, "database is locked (unrelated)", sqlite3.SQLITE_ERROR)

    monkeypatch.setattr(l1_history.sqlite3, "connect", generic_with_word)
    with pytest.raises(sqlite3.OperationalError):
        l1_history.history_rows(archive_path=db_path)


def test_oc_archive_read_db_part_uses_sqlite_notadb(tmp_path):
    import oc_archive

    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"not sqlite bytes at all")
    res = oc_archive.read_db_part(bad, lambda con: {}, {})
    assert res["status"] == "malformed"


def test_usage_db_exits_typed_locked_code_and_relay_retries(monkeypatch, tmp_path):
    import oc_usage_db

    def locked_connect(_path):
        raise _make_sqlite_err(sqlite3.OperationalError, "reworded lock", sqlite3.SQLITE_BUSY)

    monkeypatch.setattr(oc_usage_db, "connect", locked_connect)
    assert oc_usage_db.main(["--db", str(tmp_path / "u.sqlite"), "build"]) == oc_usage_db.EXIT_LOCKED

    def generic_connect(_path):
        raise _make_sqlite_err(sqlite3.OperationalError, "database is locked", sqlite3.SQLITE_ERROR)

    monkeypatch.setattr(oc_usage_db, "connect", generic_connect)
    assert oc_usage_db.main(["--db", str(tmp_path / "u.sqlite"), "build"]) == 1


def test_dictation_timeout_uses_exception_type_and_errno():
    import dictation

    assert dictation._is_timeout(TimeoutError("whatever"))
    assert dictation._is_timeout(urllib.error.URLError(TimeoutError("whatever")))
    assert dictation._is_timeout(OSError(errno.ETIMEDOUT, "custom platform text"))
    assert not dictation._is_timeout(OSError(errno.ECONNRESET, "timed out in message only"))


def test_oc_strands_typed_held_notices_and_connection_refused(tmp_path):
    import oc_strands as S

    db = tmp_path / "opencode.db"
    now_ms = 1_800_000_000_000.0
    with sqlite3.connect(db) as con:
        con.execute("create table session_inbox (id text primary key, session_id text not null, type text not null, "
                    "payload text not null, delivery text not null, enqueued_seq integer not null, time_created integer not null)")
        shell_payload = json.dumps({
            "text": "completely reworded wrapper without XML tags",
            "description": "bash oc_seat.sh wait ses_W",
            "metadata": {"source": "shell", "jobID": "job_1", "shellID": "sh_1", "state": "cancelled"},
        })
        sub_payload = json.dumps({
            "text": '<shell id="sh_fake" state="cancelled" command="echo hi">\nbody\n</shell>',
            "metadata": {"source": "subagent", "state": "cancelled"},
        })
        con.execute("insert into session_inbox values (?,?,?,?,?,?,?)",
                    ("m1", "ses_A", "synthetic", shell_payload, "steer", 1, int(now_ms - 60_000)))
        con.execute("insert into session_inbox values (?,?,?,?,?,?,?)",
                    ("m2", "ses_B", "synthetic", sub_payload, "steer", 2, int(now_ms - 60_000)))
    got = S.held_notices(db, now_ms)
    assert [(l.key, l.session, l.command, l.state) for l in got] == [
        ("job_1", "ses_A", "bash oc_seat.sh wait ses_W", "cancelled")]

    try:
        try:
            raise urllib.error.URLError(ConnectionRefusedError(errno.ECONNREFUSED, "reworded"))
        except Exception as e:
            raise S.Unreadable("down") from e
    except S.Unreadable as err:
        assert S._is_connection_refused(err)
    assert not S._is_connection_refused(S.Unreadable("Connection refused in prose only"))


def test_claude_session_resolver_typed_ambiguity_and_miss():
    import oc_claude_view as cv

    sessions = [
        {"id": "cc-11111111-0000-4000-8000-000000000001", "title": "a"},
        {"id": "cc-11111111-0000-4000-8000-000000000002", "title": "b"},
    ]
    with pytest.raises(cv.ClaudeSessionAmbiguous):
        cv.resolve_claude_session("cc-11111111", sessions)
    with pytest.raises(cv.ClaudeSessionNotFound):
        cv.resolve_claude_session("cc-99999999", sessions)


def test_oc_peek_live_note_uses_shared_archive_framing():
    import oc_peek

    class FakeWF:
        def __init__(self, text):
            self.text = text

        async def read_note_text(self, handle):
            return self.text

    with pytest.raises(RuntimeError):
        asyncio.run(oc_peek._live_note(FakeWF("⚠️⚠️⚠️ ARCHIVED NODE · file.json\nTitle\nbody"), "[ap:AAAAAA]"))
    name, body = asyncio.run(oc_peek._live_note(FakeWF("Title\nmentions ARCHIVED NODE in note"), "[ap:AAAAAA]"))
    assert name == "Title" and "ARCHIVED NODE" in body


def test_oc_backup_syncback_window_is_typed_guard_subclass():
    import oc_backup

    inside = datetime(2026, 12, 5, 9, 0).astimezone()
    with pytest.raises(oc_backup.SyncBackWindowError) as exc:
        oc_backup.refuse_in_syncback_window(inside)
    assert isinstance(exc.value, oc_backup.GuardError)


def test_export_failed_code_and_empty_export_in_l2_sessions(tmp_path):
    from memory import l2_sessions
    import oc_export

    class FakeWF:
        def __init__(self, payload):
            self.payload = payload

        async def call(self, family, verb, params):
            return json.dumps(self.payload)

    src_miss = oc_export.Source(FakeWF({"success": False, "error": {"code": "root_not_in_cache", "message": "reworded"}}), tmp_path)
    assert asyncio.run(l2_sessions.snapshot(src_miss, "[ap:AAAAAA]")) is None

    src_empty = oc_export.Source(FakeWF({"success": True, "nodes": []}), tmp_path)
    assert asyncio.run(l2_sessions.snapshot(src_empty, "[ap:AAAAAA]")) is None

    src_other = oc_export.Source(FakeWF({"success": False, "error": {"code": "operation_failed", "message": "root_not_in_cache in text"}}), tmp_path)
    with pytest.raises(oc_export.ExportFailed):
        asyncio.run(l2_sessions.snapshot(src_other, "[ap:AAAAAA]"))


def test_archive_states_reads_structured_full_json():
    import workflowy_read

    class FakeWF:
        async def call(self, family, verb, params):
            assert (family, verb, params) == ("system", "archives.list", {"detail": "full"})
            return json.dumps({"success": True, "files": [
                {"file": "a.json", "state": "active"},
                {"file": "b.json", "state": "superseded"},
            ]})

    assert asyncio.run(workflowy_read.archive_states(FakeWF())) == {"a.json": "active", "b.json": "superseded"}


def test_allocator_queue_retries_on_noop_and_concurrent_edit_code_only():
    import oc_allocator_queue as Q

    note = "```yaml\nallocator_queue:\n  - program: \"[ap:MDQ6N8]\"\n    words: \"orig\"\n```\n"

    class FakePage:
        def __init__(self, first_reply):
            self.note = note
            self.first_reply = first_reply
            self.calls = 0

        async def read_note(self, _handle):
            return "Page", self.note

        async def call(self, family, verb, params):
            self.calls += 1
            if self.calls == 1:
                return json.dumps(self.first_reply)
            self.note = self.note.replace(params["note_search"], params["note_replace"], 1)
            return json.dumps({"success": True, "no_op": False, "note_changed": True})

    p1 = FakePage({"success": True, "no_op": True, "edit_results": [{"ordinal": 1, "matched": False}]})
    assert asyncio.run(Q.edit(p1, "[ap:MDQ6N8]", {"care": "open"}, page="[ap:P]")) is True
    assert p1.calls == 2

    p2 = FakePage({"success": False, "error": {"code": "concurrent_edit_detected", "message": "reworded"}})
    assert asyncio.run(Q.edit(p2, "[ap:MDQ6N8]", {"care": "open"}, page="[ap:P]")) is True
    assert p2.calls == 2

    p3 = FakePage({"success": False, "error": {"code": "operation_failed", "message": "conflict match not found"}})
    assert asyncio.run(Q.edit(p3, "[ap:MDQ6N8]", {"care": "open"}, page="[ap:P]")) is False
    assert p3.calls == 1


def test_records_check_known_repair_ignores_reworded_pyyaml_problem():
    import oc_records_check as R

    for sample, expected in (
        ('a: "C:\\temp\\work"\n', "backslash"),
        ("a: 'it's fine'\n", "apostrophe"),
        ("a: foo: bar\n", "': '"),
    ):
        with pytest.raises(yaml.YAMLError) as exc:
            yaml.safe_load(sample)
        err = exc.value
        err.problem = "completely reworded parser text"
        _, cause, _ = R.known_repair(sample.strip("\n"), err)
        assert expected in cause


def test_permission_preflight_survives_reworded_tool_prose():
    import oc_permission_preflight as P
    import test_oc_permission_preflight as TP

    msgs = [
        TP.tool("shell", {"command": P.LOCAL_COMMAND, "workdir": TP.LOCATION, "timeout": 10000},
                "LOCAL_PERMISSION_SENTINEL\n", 1, {"exit": 0}),
        TP.tool("read", {"path": P.README_PATH, "limit": 5},
                "REWORDED HEADER\n# opencode-companion\n", 2, {"truncated": True}),
        TP.tool("patch", {"patchText": "*** Begin Patch\n*** Add File: " + TP.PATH + "\n+" + P.EDIT_MARKER + "\n*** End Patch"},
                "REWORDED PATCH REPLY", 3, {"files": [{"file": TP.PATH, "status": "added"}]}),
        TP.tool("read", {"path": TP.PATH}, "REWORDED HEADER\n" + P.EDIT_MARKER, 4),
        TP.tool("patch", {"patchText": "*** Begin Patch\n*** Delete File: " + TP.PATH + "\n*** End Patch"},
                "REWORDED DELETE REPLY", 5, {"files": [{"file": TP.PATH, "status": "deleted"}]}),
        TP.tool("shell", {"command": "rmdir " + str(Path(TP.PATH).parent), "timeout": 10000},
                "REWORDED EMPTY OUTPUT", 6, {"exit": 0}),
        TP.tool(P.SSH_TOOL, {"command": P.SSH_COMMAND}, "SSH_INLINE_SENTINEL\n", 7),
    ]
    rows = TP.verify(msgs)
    assert all(r["status"] == "PASS" for r in rows), rows


def test_oc_view_lift_sse_limit_handles_reworded_overlimit_and_keeps_wrong_content_type():
    import httpx2
    import oc_view
    from mcp.client import streamable_http

    oc_view._lift_sse_limit()

    # Over-limit event still turns into reply_too_large even if error message is reworded.
    class FakeResponse:
        headers = {"content-type": "text/event-stream"}
        request = None

        async def aiter_text(self):
            yield "data: " + ("x" * 200) + "\n\n"

    src = streamable_http.EventSource(FakeResponse(), max_event_size=64)
    events = []

    async def collect():
        async for ev in src:
            events.append(ev)

    asyncio.run(collect())
    assert len(events) == 1
    payload = json.loads(events[0].data)
    assert payload["error"]["data"]["code"] == oc_view.REPLY_TOO_LARGE

    # Wrong content-type raises SSEError untouched.
    class BadContentType:
        headers = {"content-type": "application/json"}
        request = None

    async def bad():
        async for _ in streamable_http.EventSource(BadContentType(), max_event_size=64):
            pass

    with pytest.raises(httpx2.SSEError):
        asyncio.run(bad())


def test_workflowy_invocation_prefers_typed_sdk_codes():
    import workflowy_invocation as I

    typed_term = SimpleNamespace(error={"code": -32600, "message": "reworded", "data": {"code": "session_terminated"}})
    assert I._not_sent_one(typed_term) is True

    typed_end = SimpleNamespace(error={"code": -32000, "message": "reworded", "data": {"code": "sse_stream_ended"}})
    assert I._stream_ended(typed_end) is True


def test_claude_shared_lexical_prose_and_origin():
    from claude_headless import lexical

    assert not lexical.permitted_prose("<system-reminder>x")
    assert lexical.permitted_prose("/mnt/e/file.py", user=True)
    assert not lexical.permitted_prose("/compact", user=True)
    assert lexical.is_system_reminder("  <system-reminder>hi")
    assert lexical.claude_user_origin({"turnOrigin": "interrupt"}, "reworded") == "interrupt"
    assert lexical.claude_user_origin({"origin": {"kind": "interrupt"}}, "reworded") == "interrupt"
    assert lexical.claude_user_origin({}, "[Request interrupted by user]") == "interrupt"


def test_call_receipt_notice_task_id_prefers_typed_field():
    import oc_call_receipt as CR

    assert CR._notice_task_id({"taskId": "typed_123"}, "no xml tag here") == "typed_123"
    assert CR._notice_task_id({}, "<task-notification><task-id>xml_456</task-id></task-notification>") == "xml_456"


def test_opencode_server_logfmt_foreign_plugin(tmp_path):
    import opencode_server as OS

    plugin = tmp_path / "extra.ts"
    plugin.write_text("export default {}", encoding="utf-8")
    line = f'level=WARN target="/x/plugins/extra.ts" message="failed to load plugin"'
    assert OS._foreign_plugin_file(line, tmp_path, {"mcp-fetch-timeout.ts"}) == plugin


def test_history_restore_proof_structured_missing_field():
    import history_restore_proof as HRP

    original = {"info": {"location": {"directory": "/x"}}, "messages": []}
    body = {"issues": [{"path": ["info", "tokens"]}]}
    assert HRP.lacking_field(body, original) == "info.tokens"


def test_opencode_conversation_emits_typed_wake_metadata():
    import opencode_conversation as OC

    shell_msg = SimpleNamespace(
        data={"id": "m1", "type": "shell", "time": {"created": 1000}, "command": "echo hi", "status": "completed"},
        wire='{"id":"m1","type":"shell","command":"echo hi"}',
    )
    (row,) = OC.message_rows("ses_1", shell_msg)
    assert row["wake"] == {"kind": "shell", "command": "echo hi"}

    sub_msg = SimpleNamespace(
        data={"id": "m2", "type": "synthetic", "time": {"created": 2000}, "description": "Audit pass",
              "text": "reworded body", "metadata": {"source": "subagent"}},
        wire='{"id":"m2","type":"synthetic"}',
    )
    (sub_row,) = OC.message_rows("ses_1", sub_msg)
    assert sub_row["wake"] == {"kind": "subagent", "description": "Audit pass"}

    skill_msg = SimpleNamespace(
        data={"id": "m3", "type": "skill", "time": {"created": 3000}, "name": "review-skill", "text": "body"},
        wire='{"id":"m3","type":"skill"}',
    )
    (skill_row,) = OC.message_rows("ses_1", skill_msg)
    assert skill_row["wake"] == {"kind": "skill", "name": "review-skill"}
