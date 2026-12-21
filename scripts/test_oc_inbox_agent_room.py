"""Targeted tests for Unit 4 checkpoint 4d: rebuilt `scripts/oc_inbox_agent.py` (U4-P8, U4-P17).

Covers all locked contract test IDs (`11-s11-BVE3OL.md:178`), indexed `log --window T`
over `Room.messages(to=..., wake=...)` (`idx_messages_to_wake_id`), malformed-window
refusals, and AST/module proof of zero module-level live filesystem paths and zero
`engine.seats` imports.
"""
from __future__ import annotations

import ast
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
from typing import Any

import pytest

import oc_inbox_agent
from engine.desk import schema as desk_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import process as state_process
from engine.state import schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema


def _env_oc(sid: str) -> dict[str, str]:
    return {"OPENCODE_SESSION_ID": sid}


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "inbox.sqlite3", create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    desk_schema.ensure(store)
    return store


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "standing",
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    live_state: str = "running",
) -> None:
    generation = None if engine == "opencode" else 1
    model = None if engine == "opencode" else (
        "anthropic/claude-opus-5-5" if engine == "claude" else "google/gemini-4-neon"
    )
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
                seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, live_state, stop_act_generation,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, ?, NULL, NULL, NULL, ?,
                ?, ?, NULL, NULL,
                ?, ?, ?, ?, NULL, NULL, NULL,
                ?, ?, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                1000.0, NULL, ?, NULL,
                NULL, 'freestanding', NULL, NULL, NULL,
                NULL, 0, NULL, '[]', NULL
            )""",
            (
                sid,
                engine,
                role,
                model,
                model,
                generation,
                pid,
                pid_start,
                boot_id,
                seat,
                seat_number,
                holds_seat,
                live_state,  # Lifecycle §2.2: seed the real lifecycle fact.
            ),
        )


def _insert_message(
    store: Store,
    *,
    key: str,
    kind: str = "steer",
    sender: str = "ses_sender",
    to: str = "role:inbox",
    body: str = "inbox item",
    wake: str = "now",
    state: str = "waiting",
    passed_to: str | None = None,
    passed_seq: int | None = None,
    created_at: float = 1500.0,
) -> int:
    with store.write("state") as tx:
        cur = tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, record, reply_to, supersedes, carry_of,
                wake, delivery, created_at, state,
                passed_to, native_id, generation, claim_pid, claim_start, claim_boot,
                claims, rang_on, marked_at, passed_at, passed_seq,
                replied_at, reply_error, refused_at, refused_why, returned_why, body_dropped_at
            ) VALUES (
                ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL,
                ?, 'steer', ?, ?,
                ?, NULL, NULL, NULL, NULL, NULL,
                0, NULL, NULL, ?, ?,
                NULL, NULL, NULL, NULL, NULL, NULL
            )""",
            (
                key,
                kind,
                sender,
                to,
                body,
                wake,
                created_at,
                state,
                passed_to,
                created_at if state == "passed" else None,
                passed_seq,
            ),
        )
        return int(cur.lastrowid)


def test_items_are_role_inbox_messages_with_after_id_loop(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_sender", role="worker")
        _seed_session(store, "ses_inbox", role="standing", seat="role:inbox", seat_number=1, holds_seat=1)

        expected_ids: list[int] = []
        # 65 waiting (>50 to exercise after_id keyset pagination across pages)
        for idx in range(65):
            expected_ids.append(
                _insert_message(store, key=f"q:w:{idx}", state="waiting", created_at=1000.0 + idx)
            )
        # 10 passed
        for idx in range(10):
            expected_ids.append(
                _insert_message(
                    store,
                    key=f"q:p:{idx}",
                    state="passed",
                    passed_to="ses_inbox",
                    passed_seq=idx + 1,
                    created_at=1100.0 + idx,
                )
            )
        # 5 not known
        for idx in range(5):
            expected_ids.append(
                _insert_message(store, key=f"q:nk:{idx}", state="not known", created_at=1200.0 + idx)
            )
        # Excluded from queue: returned, passing, and non-inbox recipient.
        _insert_message(store, key="q:ret:0", state="returned", created_at=1300.0)
        _insert_message(store, key="q:passing:0", state="passing", passed_to="ses_inbox", created_at=1301.0)
        _insert_message(store, key="q:other:0", to="role:desk", state="waiting", created_at=1302.0)

        rc = oc_inbox_agent.main(["queue", "--json"], store=store)
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["seat"] == "role:inbox"
        assert payload["count"] == 80
        got_ids = [int(row["id"]) for row in payload["items"]]
        assert got_ids == sorted(expected_ids)
        assert len(set(got_ids)) == 80
    finally:
        store.close()


def test_status_from_seat_holder_process(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        # 1. No holder -> exit 5
        rc_none = oc_inbox_agent.main(["status", "--json"], store=store, live=False)
        assert rc_none == 5
        d_none = json.loads(capsys.readouterr().out)
        assert d_none["status"] == "no_holder"
        assert d_none["holder"] is None

        # 2. Live Claude holder (using our own live OS witness) -> exit 0
        witness = state_process.capture_witness(os.getpid())
        assert witness is not None
        _seed_session(
            store,
            "cc_alive",
            engine="claude",
            role="standing",
            seat="role:inbox",
            seat_number=1,
            holds_seat=1,
            pid=witness["pid"],
            pid_start=witness["pid_start"],
            boot_id=witness["boot_id"],
        )
        rc_alive = oc_inbox_agent.main(["status", "--json"], store=store, live=False)
        assert rc_alive == 0
        d_alive = json.loads(capsys.readouterr().out)
        assert d_alive["holder"] == "cc_alive"
        assert d_alive["seat_number"] == 1
        assert d_alive["process"] == "alive"
        assert d_alive["deadline"] == "not recorded"

        # Lifecycle §5.4: an act-stopped holder remains resumable, not crashed.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET live_state = 'stopped', stop_act_generation = 1 WHERE id = 'cc_alive'")
        rc_closing = oc_inbox_agent.main(["status"], store=store, live=False)
        assert rc_closing == 0
        text_closing = capsys.readouterr().out
        assert "live_state stopped" in text_closing

        # Lifecycle §5.4: purge still requires attention, even on that same witness.
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, state, members_json) "
                "VALUES ('cc_alive', 'claude', 'purged', '[]')"
            )
        assert oc_inbox_agent.main(["status", "--json"], store=store, live=False) == oc_inbox_agent.EXIT_ATTENTION
        capsys.readouterr()
        assert Room.over(store).purge("cc_alive")["data"]["state"] == "purged"

        # 4. Dead witness (different boot_id -> I-9 reads 'gone') -> exit 4
        with store.write("purge") as tx:
            tx.execute("DELETE FROM purges WHERE target = 'cc_alive'")
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET live_state = 'running', stop_act_generation = NULL, "
                "boot_id = 'dead-boot-id' WHERE id = 'cc_alive'"
            )
        rc_gone = oc_inbox_agent.main(["status", "--json"], store=store, live=False)
        assert rc_gone == 4
        assert json.loads(capsys.readouterr().out)["process"] == "gone"

        # 5. OpenCode holder -> I-9 ALWAYS reads 'not known' -> exit 3
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'cc_alive'")
        _seed_session(
            store,
            "ses_oc_inbox",
            engine="opencode",
            role="standing",
            seat="role:inbox",
            seat_number=2,
            holds_seat=1,
        )
        rc_nk = oc_inbox_agent.main(["status", "--json"], store=store, live=False)
        assert rc_nk == 3
        d_nk = json.loads(capsys.readouterr().out)
        assert d_nk["holder"] == "ses_oc_inbox"
        assert d_nk["engine"] == "opencode"
        assert d_nk["process"] == "not known"
    finally:
        store.close()


def test_beat_rejects_session_flag_and_uses_i3(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_inbox", role="standing", seat="role:inbox", seat_number=1, holds_seat=1)
        _seed_session(store, "ses_other", role="worker")

        # --session flag is deleted and rejected loudly with exit 2.
        rc_flag = oc_inbox_agent.main(["beat", "--session", "ses_inbox"], store=store, env=_env_oc("ses_inbox"))
        assert rc_flag == 2
        capsys.readouterr()

        # Attested role:inbox holder -> exit 0.
        rc_ok = oc_inbox_agent.main(["beat", "--json"], store=store, env=_env_oc("ses_inbox"))
        assert rc_ok == 0
        out_ok = json.loads(capsys.readouterr().out)
        assert out_ok == {"seat": "role:inbox", "holder": "ses_inbox", "holds": True}

        # Attested non-holder -> exit 4 with not_inbox_holder.
        rc_non = oc_inbox_agent.main(["beat"], store=store, env=_env_oc("ses_other"))
        assert rc_non == 4
        assert "not_inbox_holder" in capsys.readouterr().err

        # Missing I-3 env -> exit 4 with no_identity.
        rc_noenv = oc_inbox_agent.main(["beat"], store=store, env={})
        assert rc_noenv == 4
        assert "no_identity" in capsys.readouterr().err
    finally:
        store.close()


def test_relay_is_one_mail_send_with_declared_item_field(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_sender", role="worker")
        _seed_session(store, "ses_inbox", role="standing", seat="role:inbox", seat_number=1, holds_seat=1)
        _seed_session(store, "ses_other", role="worker")

        m1 = _insert_message(
            store,
            key="in:1",
            kind="ask",
            sender="ses_sender",
            to="role:inbox",
            state="passed",
            passed_to="ses_inbox",
            passed_seq=1,
        )
        m2 = _insert_message(
            store,
            key="in:2",
            kind="steer",
            sender="ses_sender",
            to="role:inbox",
            state="passed",
            passed_to="ses_inbox",
            passed_seq=2,
        )
        m3 = _insert_message(
            store,
            key="in:3",
            kind="ask",
            sender="ses_sender",
            to="role:inbox",
            state="passed",
            passed_to="ses_inbox",
            passed_seq=3,
        )
        m_ring = _insert_message(
            store,
            key="in:ring",
            kind="ring",
            sender="ses_sender",
            to="role:inbox",
            wake="at:1797354000",
            state="passed",
            passed_to="ses_inbox",
            passed_seq=4,
        )

        # Relay m1, m2 to desk.
        rc_desk = oc_inbox_agent.main(
            ["relay", "--to", "desk", "--items", f"M-{m1},M-{m2}", "--key", "k1", "--json"],
            store=store,
            env=_env_oc("ses_inbox"),
            now=1600.0,
        )
        assert rc_desk == 0
        out_desk = json.loads(capsys.readouterr().out)
        assert out_desk["created"] is True
        assert out_desk["roots"] == [m1, m2]

        room = Room.over(store)
        relay_msg = room.message(out_desk["relay_message_id"])["data"]
        assert relay_msg["kind"] == "steer"
        assert relay_msg["to"] == "role:desk"
        assert relay_msg["key"] == "inbox-relay:role:desk:k1"

        rel_rows = room.desk_relays_for_message(out_desk["relay_message_id"])["items"]
        assert [r["root_message_id"] for r in rel_rows] == [m1, m2]
        assert all(r["transfer_kind"] == "inbox_relay" for r in rel_rows)
        assert room.desk_relay_for_root(m1)["data"]["relay_message_id"] == out_desk["relay_message_id"]
        assert room.desk_relay_for_root(m2)["data"]["relay_message_id"] == out_desk["relay_message_id"]

        # Relay m3 to primary with --file body.
        body_file = tmp_path / "relay-body.txt"
        body_file.write_text("Urgent escalation to primary.\n", encoding="utf-8")
        rc_prim = oc_inbox_agent.main(
            ["relay", "--to", "primary", "--items", f"M-{m3}", "--file", str(body_file), "--key", "k2", "--json"],
            store=store,
            env=_env_oc("ses_inbox"),
            now=1601.0,
        )
        assert rc_prim == 0
        out_prim = json.loads(capsys.readouterr().out)
        prim_msg = room.message(out_prim["relay_message_id"])["data"]
        assert prim_msg["to"] == "role:primary"
        assert prim_msg["body"] == "Urgent escalation to primary."
        assert room.desk_relay_for_root(m3)["data"]["to_seat"] == "role:primary"

        # Non-holder refused with not_inbox_holder.
        rc_non = oc_inbox_agent.main(
            ["relay", "--to", "desk", "--items", f"M-{m1}", "--key", "k-non"],
            store=store,
            env=_env_oc("ses_other"),
            now=1602.0,
        )
        assert rc_non == 4
        assert "not_inbox_holder" in capsys.readouterr().err

        # Ring-rooted item refused with ring_not_relayable.
        rc_ring = oc_inbox_agent.main(
            ["relay", "--to", "desk", "--items", f"M-{m_ring}", "--key", "k-ring"],
            store=store,
            env=_env_oc("ses_inbox"),
            now=1603.0,
        )
        assert rc_ring == 4
        assert "ring_not_relayable" in capsys.readouterr().err
    finally:
        store.close()


def test_relay_retry_with_key_returns_existing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_sender", role="worker")
        _seed_session(store, "ses_inbox", role="standing", seat="role:inbox", seat_number=1, holds_seat=1)
        m1 = _insert_message(
            store, key="r:1", to="role:inbox", state="passed", passed_to="ses_inbox", passed_seq=1
        )
        m2 = _insert_message(
            store, key="r:2", to="role:inbox", state="passed", passed_to="ses_inbox", passed_seq=2
        )

        body_f1 = tmp_path / "b1.txt"
        body_f1.write_text("First body\n", encoding="utf-8")
        body_f2 = tmp_path / "b2.txt"
        body_f2.write_text("Different body\n", encoding="utf-8")

        rc1 = oc_inbox_agent.main(
            ["relay", "--to", "desk", "--items", f"M-{m1}", "--file", str(body_f1), "--key", "retry-k", "--json"],
            store=store,
            env=_env_oc("ses_inbox"),
            now=1700.0,
        )
        assert rc1 == 0
        out1 = json.loads(capsys.readouterr().out)
        assert out1["created"] is True

        # Exact retry returns existing row with created=False and zero duplicates.
        rc2 = oc_inbox_agent.main(
            ["relay", "--to", "desk", "--items", f"M-{m1}", "--file", str(body_f1), "--key", "retry-k", "--json"],
            store=store,
            env=_env_oc("ses_inbox"),
            now=1701.0,
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["created"] is False
        assert out2["relay_message_id"] == out1["relay_message_id"]
        assert len(Room.over(store).desk_relays_for_message(out1["relay_message_id"])["items"]) == 1

        # Different items under same key -> relay_key_mismatch (exit 4).
        rc_diff_items = oc_inbox_agent.main(
            ["relay", "--to", "desk", "--items", f"M-{m2}", "--file", str(body_f1), "--key", "retry-k"],
            store=store,
            env=_env_oc("ses_inbox"),
            now=1702.0,
        )
        assert rc_diff_items == 4
        assert "relay_key_mismatch" in capsys.readouterr().err

        # Different body under same key -> relay_key_mismatch (exit 4).
        rc_diff_body = oc_inbox_agent.main(
            ["relay", "--to", "desk", "--items", f"M-{m1}", "--file", str(body_f2), "--key", "retry-k"],
            store=store,
            env=_env_oc("ses_inbox"),
            now=1703.0,
        )
        assert rc_diff_body == 4
        assert "relay_key_mismatch" in capsys.readouterr().err
    finally:
        store.close()


def test_log_window_rejects_malformed_window(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    src = Path(oc_inbox_agent.__file__).read_text(encoding="utf-8")
    assert "pending_d4_12" not in src
    store = _open_store(tmp_path)
    try:
        for bad in ("", "   ", "not-a-timestamp", "at:", "at:not-a-timestamp"):
            rc = oc_inbox_agent.main(["log", "--window", bad], store=store)
            assert rc == 2
            assert "ERROR:" in capsys.readouterr().err
    finally:
        store.close()


def test_log_window_reads_one_window(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Faithful D4-12 contract test over indexed Room.messages(to=..., wake=...)."""
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_sender", role="worker")
        w1_a = _insert_message(
            store, key="win:1a", to="role:inbox", wake="at:1797370200", state="waiting", created_at=1797369950.0
        )
        w1_b = _insert_message(
            store, key="win:1b", to="role:inbox", wake="at:1797370200", state="passed", created_at=1797370050.0
        )
        _insert_message(
            store, key="win:2a", to="role:inbox", wake="at:1797370500", state="waiting", created_at=1797370250.0
        )

        rc = oc_inbox_agent.main(["log", "--window", "1797370200", "--json"], store=store)
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert [int(row["id"]) for row in payload["items"]] == [w1_b, w1_a]
    finally:
        store.close()


def _start_fake_workflowy_server(
    expected_token: str,
    *,
    capture_response: dict[str, Any],
    captured_calls: list[dict[str, Any]],
) -> tuple[ThreadingHTTPServer, str]:
    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_DELETE(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            auth = self.headers.get("Authorization")
            if auth != f"Bearer {expected_token}":
                err_raw = b'{"error":"unauthorized"}'
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err_raw)))
                self.end_headers()
                self.wfile.write(err_raw)
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            method = body.get("method")
            req_id = body.get("id")
            if method == "initialize":
                reply = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "serverInfo": {"name": "test-wf", "version": "1"},
                    },
                }
                raw = json.dumps(reply).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "sess-test-1")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if method == "notifications/initialized":
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if method == "tools/call":
                captured_calls.append(body["params"])
                reply = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(capture_response)},
                        ],
                    },
                }
                raw = json.dumps(reply).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/mcp"


def _capture_ack(title: str, *, missing_id: bool = False) -> dict[str, Any]:
    detail = {
        "success": True, "nodes_created": 1,
        "root_node_ids": ["2dcf692b-891d-43c4-9fe1-eccec342b640"],
        "_source": {"content": {"name": title, "note_chars": 0}},
    }
    if not missing_id:
        detail["ap_id"] = "[ap:LOGPUB]"
    detail["uuid"] = "2dcf692b-891d-43c4-9fe1-eccec342b640"
    return {
        "success": True, "operation": "anchor.point.capture",
        "changed": True, "warnings": [], "detail": detail,
    }


@pytest.mark.parametrize("use_seam", [False, True])
def test_inbox_publish_reads_detail_handle(
    monkeypatch: pytest.MonkeyPatch, use_seam: bool,
) -> None:
    import oc_view
    import workflowy_endpoint

    calls = []

    def capture(parent, title, content):
        calls.append((parent, title, content))
        reply = json.dumps(_capture_ack(title))
        assert reply.index("[ap:X36V6H]") < reply.index("[ap:LOGPUB]")
        return reply

    class Fake:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, tool, verb, params):
            assert (tool, verb) == ("anchor", "point.capture")
            assert params["ap_id"] == "auto"
            return capture(params["parent_handle"], params["name"], params["content"])

    monkeypatch.setattr(oc_view, "WorkflowyHTTP", Fake)
    monkeypatch.setattr(workflowy_endpoint, "endpoint", lambda _path: None)
    title = "Inbox log · relay of [ap:X36V6H]"
    assert oc_inbox_agent.publish_log(
        [], parent="[ap:INBX01]", title=title, capture=capture if use_seam else None,
    ) == "[ap:LOGPUB]"
    assert len(calls) == 1
    assert calls[0][:2] == ("[ap:INBX01]", title)


def test_inbox_publish_without_detail_handle_refuses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        reply = json.dumps(_capture_ack("Inbox log · relay of [ap:X36V6H]", missing_id=True))
        assert "[ap:X36V6H]" in reply
        rc = oc_inbox_agent.main(
            ["log", "--publish", "--parent", "[ap:INBX01]"], store=store,
            capture=lambda _p, _t, _c: reply,
        )
        assert rc == 4
        err = capsys.readouterr().err
        assert "publish_failed" in err and "is not known" in err
    finally:
        store.close()


def test_inbox_log_publish_captures_room_query_to_explicit_parent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_sender", role="worker")
        _seed_session(store, "ses_inbox", role="standing", seat="role:inbox", seat_number=1, holds_seat=1)
        now_ts = 1797370000.0

        # Seed messages across all 5 closed states (plus one older than 1h).
        _insert_message(store, key="log:old", state="passed", created_at=now_ts - 7200.0, body="too old")
        m_w = _insert_message(store, key="log:w", state="waiting", created_at=now_ts - 500.0, body="waiting body")
        m_pg = _insert_message(store, key="log:pg", state="passing", passed_to="ses_inbox", created_at=now_ts - 400.0)
        m_pd = _insert_message(store, key="log:pd", state="passed", passed_to="ses_inbox", created_at=now_ts - 300.0)
        m_nk = _insert_message(store, key="log:nk", state="not known", created_at=now_ts - 200.0)
        m_rt = _insert_message(store, key="log:rt", state="returned", created_at=now_ts - 100.0)

        # 1. Plain log --since 1h --limit 10 merges all 5 states newest-first.
        rc_log = oc_inbox_agent.main(["log", "--since", "1h", "--limit", "10", "--json"], store=store, now=now_ts)
        assert rc_log == 0
        log_out = json.loads(capsys.readouterr().out)
        assert [int(r["id"]) for r in log_out["items"]] == [m_rt, m_nk, m_pd, m_pg, m_w]

        # 2. --publish without --parent refuses exit 2 (zero fallback Dock).
        rc_noparent = oc_inbox_agent.main(["log", "--publish"], store=store, now=now_ts)
        assert rc_noparent == 2
        capsys.readouterr()

        # 3. --publish --parent [ap:INBX01] via real local loopback HTTP server over oc_view.WorkflowyHTTP.
        tok = "test-bearer-token-u4-m1"
        tok_file = tmp_path / "wf.token"
        tok_file.write_text(tok + "\n", encoding="utf-8")

        captured_calls: list[dict[str, Any]] = []
        server, url = _start_fake_workflowy_server(
            tok,
            capture_response=_capture_ack("Inbox log"),
            captured_calls=captured_calls,
        )
        cfg_path = tmp_path / "opencode.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "mcp": {
                        "servers": {
                            "workflowy": {
                                "url": url,
                                "headers": {"Authorization": f"Bearer {{file:{tok_file}}}"},
                            }
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        try:
            rc_pub = oc_inbox_agent.main(
                ["log", "--since", "1h", "--limit", "10", "--publish", "--parent", "[ap:INBX01]", "-v", "--json"],
                store=store,
                now=now_ts,
                config_path=cfg_path,
            )
            assert rc_pub == 0
            pub_out = json.loads(capsys.readouterr().out)
            assert pub_out["anchor"] == "[ap:LOGPUB]"
            assert pub_out["parent"] == "[ap:INBX01]"
            assert pub_out["count"] == 5

            assert len(captured_calls) == 1
            call = captured_calls[0]
            assert call["name"] == "anchor"
            assert call["arguments"]["verb"] == "point.capture"
            params = call["arguments"]["params"]
            assert set(params) == {"parent_handle", "name", "content", "ap_id"}
            assert params["parent_handle"] == "[ap:INBX01]"
            assert params["ap_id"] == "auto"
            assert f"M-{m_rt}" in params["content"]
            assert "waiting body" in params["content"]
        finally:
            server.shutdown()
            server.server_close()

        # 4. Undeclared Workflowy endpoint fails loudly (exit 4), never silently.
        rc_undecl = oc_inbox_agent.main(
            ["log", "--publish", "--parent", "[ap:INBX01]"],
            store=store,
            now=now_ts,
            config_path=tmp_path / "absent-opencode.json",
        )
        assert rc_undecl == 4
        assert "publish_failed" in capsys.readouterr().err

        # 5. Capture error (no AP returned / failure) exits 4, never swallowed.
        rc_fail = oc_inbox_agent.main(
            ["log", "--publish", "--parent", "[ap:INBX01]"],
            store=store,
            now=now_ts,
            capture=lambda _p, _t, _c: json.dumps({"success": False, "error": "boom"}),
        )
        assert rc_fail == 4
        assert "publish_failed" in capsys.readouterr().err
    finally:
        store.close()


def test_cut_verbs_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        # Verify show verb works on an existing row and refuses not_found cleanly.
        m_id = _insert_message(store, key="show:1", body="visible message")
        rc_show = oc_inbox_agent.main(["show", f"M-{m_id}", "--json"], store=store)
        assert rc_show == 0
        assert json.loads(capsys.readouterr().out)["body"] == "visible message"
        rc_missing = oc_inbox_agent.main(["show", "M-999999"], store=store)
        assert rc_missing == 4
        assert "not_found" in capsys.readouterr().err

        # Every cut legacy verb and cut flag exits non-zero (exit 2).
        cut_invocations = (
            ["start"],
            ["stop"],
            ["hold"],
            ["done"],
            ["reply"],
            ["rule"],
            ["finding"],
            ["dismiss"],
            ["requeue"],
            ["tick"],
            ["watch"],
            ["unwatch"],
            ["watches"],
            ["publish"],
            ["log", "--batch", "1"],
        )
        for argv in cut_invocations:
            rc = oc_inbox_agent.main(list(argv), store=store)
            assert rc != 0, f"cut invocation {argv!r} unexpectedly succeeded"
            capsys.readouterr()
    finally:
        store.close()

    # Check the module's design, not scratch attributes injected by claude_rig.host_main.isolate.
    src = Path(oc_inbox_agent.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not ({"STATE_DIR", "_SEATS", "seats"} & names)
    defined = {
        target.id
        for node in tree.body if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    for attr_name in defined:
        val = getattr(oc_inbox_agent, attr_name)
        assert not isinstance(val, Path), f"module attribute {attr_name!r} holds a Path: {val!r}"
        if isinstance(val, str):
            for forbidden_frag in (".local/state", ".config/opencode", "/mnt/c", "inbox-agent"):
                assert forbidden_frag not in val, f"module attribute {attr_name!r} holds live path fragment: {val!r}"

    # The capture reader is imported locally; it must not add module-level live paths.
    for node in tree.body:
        if isinstance(node, ast.Import):
            assert all(alias.name != "oc_common" for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "oc_common"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("engine.seats"), f"forbidden import {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("engine.seats"), f"forbidden import-from {mod}"
        elif isinstance(node, ast.Attribute) and node.attr == "home":
            raise AssertionError("oc_inbox_agent.py must not reference Path.home()")
