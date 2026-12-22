"""Production adapters and G4 recovery through real Room/Mail on private file-backed stores."""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import subprocess

import pytest

from engine import identity
from engine.msg.away import ManagerAway
from engine.room import Room
from engine.state import StateRefused, cutover, messages
from engine.store import Store
from test_manager_away import OP, _hold, _insert, _release, _row, _session


@pytest.fixture
def product():
    return importlib.import_module("oc_away")


PRIMARY_SOCKET = "[ap:MGRSOC]"


def _set_socket(store, sid, socket):
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET socket=? WHERE id=?", (socket, sid))


@pytest.fixture
def world(tmp_path, monkeypatch):
    with Store.open(tmp_path / "engine.sqlite3", create=True) as store:
        for _, ensure in cutover.KEPT_SCHEMA_ENSURERS:
            ensure(store)
        _session(store, "ses-primary", primary=True)
        _set_socket(store, "ses-primary", PRIMARY_SOCKET)
        _session(store, "ses-sender")
        _hold(store)
        original = _insert(store, "held", body="Original <text> with literal &amp; characters.")
        _release(store)
        monkeypatch.setattr(identity, "attested_unit", lambda **k: ("job", "oc-catch-up"))
        yield store, Room.over(store), original


def _m1(store, product, *, revision=2, phase="m1", engine="antigravity", writer="agy-writer"):
    if not Room.over(store).session(writer, live=False)["ok"]:
        _session(store, writer, engine=engine)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET role='catch-up' WHERE id=?", (writer,))
    key = f"hold-manager-writer:{OP}:{revision}:0:{phase}"
    with store.write("state") as tx:
        row, _ = messages.send_message(
            tx, kind="steer", to=writer, key=key, body="Write the exact chunk.",
            attested_actor=True, act="scheduled_start" if phase == "m1" else "mail", env={},
        )
        tx.execute("UPDATE messages SET state='passed', passed_to=?, passed_seq=?, native_id=?, generation=? WHERE id=?",
                   (writer, 2 if phase == "m1" else 3, f"native:{row['id']}",
                    1 if engine == "antigravity" else None, row["id"]))
    return _row(store, row["id"])


def test_packet_rebuild_is_stable_and_whole_message_chunks(world, product):
    store, room, original = world
    packet, manifest = product.build_packet(room, OP)
    raw = product.canonical(packet)
    assert packet["members"][0]["body"] == original["body"]
    assert list(packet["members"][0]) == list(product.STABLE_FIELDS)
    with store.write("state") as tx:
        tx.execute("UPDATE messages SET refused_why='Actual transient outcome' WHERE id=?", (original["id"],))
    assert product.canonical(product.build_packet(room, OP)[0]) == raw
    rows = [dict(packet["members"][0], id=n, body="漢" * n) for n in range(1, 9)]
    packet["members"] = rows
    chunks = product.partition_packet(packet, max_bytes=1200)
    assert [m for chunk in chunks for m in chunk["members"]] == rows
    assert all(len(product.canonical(chunk)) <= 1200 or len(chunk["members"]) == 1 for chunk in chunks)
    assert manifest[0]["id"] == original["id"]


def test_report_readback_requires_exact_complete_text(product, monkeypatch):
    import html
    import oc_common
    captured = []
    class Workflowy:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def call(self, family, verb, params):
            if verb == "point.capture":
                captured.append(params["content"])
                assert params["ap_id"] == "auto" and params["parent_handle"] == PRIMARY_SOCKET
                return json.dumps({"success": True, "detail": {"ap_id": "[ap:REPORT]"}})
            assert family == "node" and verb == "read" and params["as_raw_node"] is False
            return json.dumps({"note": html.escape(captured[-1], quote=False)})
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", Workflowy)
    text = "Exact <text> and literal &amp;.\nSecond line.\n"
    assert product._capture_report(text, OP, PRIMARY_SOCKET) == "[ap:REPORT]"
    class Truncated(Workflowy):
        async def call(self, family, verb, params):
            if verb == "read":
                return json.dumps({"note": html.escape(captured[-1][:-2], quote=False)})
            return await super().call(family, verb, params)
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", Truncated)
    with pytest.raises(ValueError, match="readback"):
        product._capture_report(text, OP, PRIMARY_SOCKET)


def test_report_parent_uses_current_primary_socket_after_stable_rebuild(world, product, monkeypatch, tmp_path):
    store, room, original = world
    _set_socket(store, "ses-primary", "[ap:OLD001]")
    events = []
    real_build = product.build_packet
    real_seat = Room.seat
    real_session = Room.session
    build_count = 0

    def tracked_build(room_arg, operation):
        nonlocal build_count
        build_count += 1
        events.append(("build_packet", build_count))
        return real_build(room_arg, operation)

    def tracked_seat(self, seat_name, **kw):
        events.append(("seat", seat_name))
        return real_seat(self, seat_name, **kw)

    def tracked_session(self, sid, **kw):
        if sid == "ses-primary":
            events.append(("session", sid, kw.get("live", True)))
        return real_session(self, sid, **kw)

    monkeypatch.setattr(product, "build_packet", tracked_build)
    monkeypatch.setattr(Room, "seat", tracked_seat)
    monkeypatch.setattr(Room, "session", tracked_session)

    def start(store_arg, room_arg, **kw):
        m1 = _m1(store_arg, product)
        (tmp_path / OP / "2" / "0" / "digest.md").write_text(f"Digest for M-{original['id']}.\n")
        with store_arg.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))
        # Rotate the declared socket after packet build so a stale packet-time value would fail.
        _set_socket(store_arg, "ses-primary", "  [ap:SWFPVX]  ")

    def capture(text, operation, parent_handle):
        events.append(("capture", operation, parent_handle))
        assert original["body"] in text
        return "[ap:REPORT]"

    result = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start,
        live_input=lambda *a: {}, capture_report=capture,
    )
    assert result["ok"] is True and result["code"] == 0
    rebuild_idx = events.index(("build_packet", 2))
    assert events[rebuild_idx:] == [
        ("build_packet", 2),
        ("seat", "role:primary"),
        ("session", "ses-primary", False),
        ("capture", OP, "[ap:SWFPVX]"),
        ("build_packet", 3),
    ]
    assert room.message_by_key(f"catch-up:{OP}")["data"]["ref"] == "[ap:REPORT]"
    assert not hasattr(product, "REPORT_PARENT")


@pytest.mark.parametrize(
    "case,expected_detail",
    [
        ("no_holder", "no_holder"),
        ("seat_reader_error", "Exact seat reader refusal"),
        ("session_not_found", "not_found"),
        ("session_reader_error", "Exact session reader refusal"),
        ("socket_none", "socket"),
        ("socket_absent", "socket"),
        ("socket_empty", "socket"),
        ("socket_whitespace", "socket"),
        ("socket_non_string", "socket"),
    ],
)
def test_report_parent_unavailable_is_terminal_without_capture(
    world, product, monkeypatch, tmp_path, case, expected_detail,
):
    store, room, original = world
    captures = []
    real_session = Room.session

    def start(store_arg, room_arg, **kw):
        m1 = _m1(store_arg, product)
        (tmp_path / OP / "2" / "0" / "digest.md").write_text(f"Digest for M-{original['id']}.\n")
        with store_arg.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))
        if case == "no_holder":
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET holds_seat=0 WHERE id='ses-primary'")
        elif case == "seat_reader_error":
            monkeypatch.setattr(
                Room, "seat",
                lambda self, seat_name, **k: {"ok": False, "code": "unknown_coverage", "message": "Exact seat reader refusal"},
            )
        elif case == "session_not_found":
            def missing_session(self, sid, **k):
                if sid == "ses-primary":
                    return {"ok": False, "code": "not_found", "message": f"session not found: {sid}"}
                return real_session(self, sid, **k)
            monkeypatch.setattr(Room, "session", missing_session)
        elif case == "session_reader_error":
            def failed_session(self, sid, **k):
                if sid == "ses-primary":
                    return {"ok": False, "code": "unknown_coverage", "message": "Exact session reader refusal"}
                return real_session(self, sid, **k)
            monkeypatch.setattr(Room, "session", failed_session)
        elif case == "socket_none":
            _set_socket(store_arg, "ses-primary", None)
        elif case == "socket_absent":
            def no_socket_key(self, sid, **k):
                ans = real_session(self, sid, **k)
                if sid == "ses-primary" and ans["ok"]:
                    ans["data"].pop("socket", None)
                return ans
            monkeypatch.setattr(Room, "session", no_socket_key)
        elif case == "socket_empty":
            _set_socket(store_arg, "ses-primary", "")
        elif case == "socket_whitespace":
            _set_socket(store_arg, "ses-primary", "   \t\n  ")
        elif case == "socket_non_string":
            def bad_socket_type(self, sid, **k):
                ans = real_session(self, sid, **k)
                if sid == "ses-primary" and ans["ok"]:
                    ans["data"]["socket"] = 12345
                return ans
            monkeypatch.setattr(Room, "session", bad_socket_type)

    result = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start, live_input=lambda *a: {},
        capture_report=lambda *a: captures.append(a) or "[ap:SHOULDNOT]",
    )
    assert result["ok"] is False
    assert result["code"] == 2
    assert result["reason"] == "report_parent_unavailable"
    assert isinstance(result.get("detail"), str) and expected_detail in result["detail"]
    assert captures == []
    assert room.message_by_key(f"catch-up:{OP}")["code"] == "not_found"
    assert _row(store, original["id"])["state"] == "waiting"


@pytest.mark.parametrize(
    "error_code,error_message",
    [
        ("frozen_target", "anchor.point.capture: [ap:MGRSOC] is frozen"),
        ("target_not_found", "anchor.point.capture: [ap:MGRSOC] could not be resolved"),
        ("upstream_outcome_unknown", "anchor.point.capture: upstream outcome unknown after disconnect"),
    ],
)
def test_report_capture_frozen_target_is_terminal_without_insert_or_retry(
    world, product, monkeypatch, tmp_path, error_code, error_message,
):
    import oc_common
    store, room, original = world
    calls = []

    def start(store_arg, room_arg, **kw):
        m1 = _m1(store_arg, product)
        (tmp_path / OP / "2" / "0" / "digest.md").write_text(f"Digest for M-{original['id']}.\n")
        with store_arg.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))

    class RefusingWorkflowy:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def call(self, family, verb, params):
            assert family == "anchor" and verb == "point.capture"
            assert params["parent_handle"] == PRIMARY_SOCKET and params["ap_id"] == "auto"
            calls.append(params)
            return json.dumps({
                "success": False,
                "operation": "anchor.point.capture",
                "error": {"code": error_code, "message": error_message},
            })

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", RefusingWorkflowy)
    result = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start, live_input=lambda *a: {},
    )
    assert result["ok"] is False
    assert result["code"] == 2
    assert result["reason"] == "report_capture_not_acknowledged"
    assert result["refusal"]["code"] == error_code
    assert result["refusal"]["message"] == error_message
    assert len(calls) == 1
    assert room.message_by_key(f"catch-up:{OP}")["code"] == "not_found"
    assert _row(store, original["id"])["state"] == "waiting"
    assert (tmp_path / OP / "2").exists()


@pytest.mark.parametrize(
    "mode",
    ["unreadable_reply", "missing_ap_id", "readback_mismatch", "readback_structured_tool_error"],
)
def test_report_capture_unstructured_and_readback_failures_retain_existing_behavior(
    world, product, monkeypatch, tmp_path, mode,
):
    import html
    import oc_common
    store, room, original = world
    capture_calls = []

    def start(store_arg, room_arg, **kw):
        m1 = _m1(store_arg, product)
        (tmp_path / OP / "2" / "0" / "digest.md").write_text(f"Digest for M-{original['id']}.\n")
        with store_arg.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))

    class FailingWorkflowy:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def call(self, family, verb, params):
            if verb == "point.capture":
                assert params["parent_handle"] == PRIMARY_SOCKET
                capture_calls.append(params)
                if mode == "unreadable_reply":
                    return "not-json-at-all"
                if mode == "missing_ap_id":
                    return json.dumps({"success": True, "detail": {}})
                return json.dumps({"success": True, "detail": {"ap_id": "[ap:REPORT]"}})
            assert family == "node" and verb == "read"
            if mode == "readback_mismatch":
                return json.dumps({"note": html.escape(capture_calls[-1]["content"][:-4], quote=False)})
            raise oc_common.WorkflowyToolError(
                "node.read failed", error={"code": "frozen_target", "message": "read error"},
            )

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", FailingWorkflowy)
    result = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start, live_input=lambda *a: {},
    )
    assert result["ok"] is False
    assert result["code"] == 1
    assert result["reason"] != "report_capture_not_acknowledged"
    assert "refusal" not in result
    if mode == "readback_mismatch":
        assert result["error_type"] == "ValueError" and "readback" in result["reason"]
    else:
        assert result["error_type"] == "WorkflowyToolError"
    assert len(capture_calls) == 1
    assert room.message_by_key(f"catch-up:{OP}")["code"] == "not_found"
    assert _row(store, original["id"])["state"] == "waiting"


def test_live_packet_omits_reading_pages_as_not_recorded(world, product, monkeypatch):
    import oc_common
    import oc_managers
    store, room, _ = world
    monkeypatch.setattr(
        product, "_command_input",
        lambda args: {"ok": True, "command": args, "code": 0, "text": "", "error": None},
    )
    monkeypatch.setattr(oc_managers, "collect_view", lambda **kw: {"dan_waits": []})

    class ForbiddenWorkflowy:
        def __init__(self, *args, **kwargs):
            pytest.fail("_live_packet must make zero WorkflowyHTTP reading-page calls")

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", ForbiddenWorkflowy)
    before_messages = store.read("SELECT id, key, state FROM messages ORDER BY id")
    before_sessions = store.read("SELECT id, socket FROM sessions ORDER BY id")

    live = product._live_packet(room, {})
    assert live["reading_pages"] == {
        "program_phrases": "not_recorded",
        "doorbells": "not_recorded",
    }
    serialized = json.dumps(live)
    for forbidden in ("5VFGUZ", "KROCB1", "3J7T4A"):
        assert forbidden not in serialized
    assert store.read("SELECT id, key, state FROM messages ORDER BY id") == before_messages
    assert store.read("SELECT id, socket FROM sessions ORDER BY id") == before_sessions


def test_single_oversized_message_stays_whole_and_is_not_truncated(product):
    huge = {"id": 1, "body": "漢" * product.CHUNK_BYTES}
    small = {"id": 2, "body": "A second complete message."}
    packet = {"v": 1, "operation": OP, "through": 2, "members": [huge, small]}
    chunks = product.partition_packet(packet)
    assert len(chunks) == 2 and chunks[0]["members"] == [huge]
    assert len(product.canonical(chunks[0])) > product.CHUNK_BYTES
    assert chunks[1]["members"] == [small]
    assert [member for chunk in chunks for member in chunk["members"]] == packet["members"]


@pytest.mark.parametrize("terminal", ["returned", "purged"])
def test_terminal_writer_keeps_actual_reason_and_never_continues(world, product, monkeypatch, tmp_path, terminal):
    store, room, _ = world
    m1 = _m1(store, product)
    if terminal == "returned":
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state='returned', returned_why='session_deleted' WHERE id=?", (m1["id"],))
    else:
        read = Room.session
        def session(room, *a, **kw):
            result = read(room, *a, **kw)
            if result["ok"] and result["data"]["id"] == m1["to"]:
                result["data"]["purge_state"] = "purged"
            return result
        monkeypatch.setattr(Room, "session", session)
    monkeypatch.setattr(Room, "neon_input_turn", lambda *a: pytest.fail("terminal lifecycle/Mail fact wins"))
    result = product.run(store, env={}, scratch_root=tmp_path, live_input=lambda *a: {})
    assert result["code"] == 2
    assert len(room.messages(sender=product.ACTOR)["items"]) == 1
    if terminal == "returned":
        assert result["input"]["returned_why"] == "session_deleted"
    else:
        assert result["session"]["purge_state"] == "purged"


def test_packet_change_before_capture_never_inserts_report(world, product, monkeypatch, tmp_path):
    store, room, original = world
    def start(store, room, **kw):
        m1 = _m1(store, product)
        (tmp_path / OP / "2" / "0" / "digest.md").write_text("Digest")
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))
    real_build = product.build_packet
    reads = []
    def build(room, operation):
        packet, manifest = real_build(room, operation)
        reads.append(operation)
        if len(reads) > 1:
            packet["members"][0]["body"] = "Altered source"
        return packet, manifest
    monkeypatch.setattr(product, "build_packet", build)
    result = product.run(
        store, env={}, scratch_root=tmp_path, live_input=lambda *a: {}, start_writer=start,
        capture_report=lambda *a: pytest.fail("changed packet must not be captured"),
    )
    assert result["code"] == 1 and result["reason"] == "stable packet changed before report capture"
    assert room.message_by_key(f"catch-up:{OP}")["code"] == "not_found"
    assert _row(store, original["id"])["state"] == "waiting"


def test_launch_uses_declared_order_and_exact_existing_dispatch_arguments(world, product, monkeypatch):
    import background_seat_policy
    import oc_backend
    import oc_seat
    import oc_seat_posture
    from types import SimpleNamespace
    store, room, _ = world
    choices = []
    calls = []
    def choose(**kw):
        choices.append(kw)
        assert kw["role"] == "catch-up" and kw["program"] is None and kw["exclusions"] == []
        if kw["agent"] == "quick-neon-xhigh":
            assert not kw["neon_allowed"]
            raise oc_seat_posture.SeatChoiceError("Background Neon is not admitted", code="neon_forbidden_for_background")
        return SimpleNamespace(agent="quick-sol61-xhigh", model="openai/gpt-6.1-sol",
                               variant="xhigh", ladder=None, rung=None)
    monkeypatch.setattr(oc_seat_posture, "choose_seat", choose)
    # The real input composition still reads the maintained catalog and prompt profiles.
    monkeypatch.setattr(oc_seat, "dispatch_two_tx", lambda **kw: calls.append(kw))
    product.launch_writer(store, room, key=f"hold-manager-writer:{OP}:2:0:m1", body="Exact M1", env={})
    assert [choice["agent"] for choice in choices] == ["quick-neon-xhigh", "quick-sol61-xhigh"]
    assert len(calls) == 1
    call = calls[0]
    assert call["attested_job_start"] and call["role"] == "catch-up" and call["row"] == "MGR_TOOL.catch_up"
    assert call["check_in_s"] == 3600 and call["close_on_done"] == 1
    assert "ring_to" not in call and "ring_key" not in call
    assert call["body"] == "Exact M1" and call["requested_model"] == "openai/gpt-6.1-sol"


def test_selected_live_install_has_no_pin_enable_or_start(product, monkeypatch):
    import oc_engine
    calls = []
    monkeypatch.setattr(oc_engine.os, "getuid", lambda: 1000)
    monkeypatch.setattr(identity, "pinned_init_cgroup_ns", lambda: pytest.fail("selected install must not read a pin"))
    def execute(command, **kw):
        calls.append((command, kw))
        return subprocess.CompletedProcess(command, 0, "", "")
    monkeypatch.setattr(oc_engine.subprocess, "run", execute)
    assert oc_engine.main(["install", "--unit", "oc-catch-up.service"]) == 0
    assert [command for command, _ in calls] == oc_engine.install_commands(unit_names=["oc-catch-up.service"])
    assert "ExecStart=/bin/bash" in calls[0][1]["input"]
    assert all("enable" not in command and "start" not in command for command, _ in calls)


@pytest.mark.parametrize("state", ["waiting", "passing", "passed", "not known", "returned"])
def test_reconcile_never_restarts_failed_current_revision_with_recorded_m1(world, product, state):
    store, room, _ = world
    m1 = _m1(store, product)
    with store.write("state") as tx:
        tx.execute("UPDATE messages SET state=? WHERE id=?", (state, m1["id"]))
    commands = []
    result = product.reconcile_catch_up(
        store, room=room, unit_reader=lambda: {"ok": True, "load_state": "loaded",
                                             "active_state": "failed", "sub_state": "failed"},
        launch_unit=lambda cmd: commands.append(cmd),
    )
    assert result["ok"] and result["action"] == "none" and not commands


@pytest.mark.parametrize("active,sub,start", [
    ("inactive", "dead", True), ("failed", "failed", True),
    ("active", "running", False), ("activating", "start", False),
    ("failed", "auto-restart", False),
])
def test_reconcile_exact_new_revision_absence_and_unit_states(world, product, active, sub, start):
    store, room, _ = world
    _m1(store, product, revision=1)
    commands = []
    # The old revision's M1 is deliberately present; the current revision is 2.
    result = product.reconcile_catch_up(
        store, room=room, unit_reader=lambda: {"ok": True, "load_state": "loaded",
                                             "active_state": active, "sub_state": sub},
        launch_unit=lambda cmd: commands.append(cmd) or subprocess.CompletedProcess(cmd, 0),
    )
    assert bool(commands) == start
    if start:
        assert commands == [["sudo", "-n", "systemctl", "start", "--no-block", "oc-catch-up.service"]]
    assert result["ok"]


def test_reconcile_room_error_is_not_absence_and_never_scans_writers(world, product, monkeypatch):
    store, room, _ = world
    original = room.message_by_key
    def by_key(key):
        if key.endswith(":0:m1"):
            return {"ok": False, "code": "unknown_coverage", "message": "Exact reader failed"}
        return original(key)
    monkeypatch.setattr(room, "message_by_key", by_key)
    monkeypatch.setattr(room, "messages", lambda **k: pytest.fail("reconciliation must not scan writer history"))
    result = product.reconcile_catch_up(
        store, room=room, unit_reader=lambda: {"ok": True, "load_state": "loaded",
                                             "active_state": "failed", "sub_state": "failed"},
        launch_unit=lambda cmd: pytest.fail("error is not not_found"),
    )
    assert not result["ok"] and result["attempt"]["message"] == "Exact reader failed"


@pytest.mark.parametrize("source,outcome,error", [
    ("generation_drained", "ended_without_reply", None),
    ("neon_reply", "succeeded", None),
    ("neon_reply", "failed", {"type": "neon_reply_error", "message": "Exact failure"}),
    ("opencode_message", "failed", {"type": "provider", "message": "Exact OpenCode failure"}),
])
def test_run_ended_m1_continues_once_then_ended_continuation_is_terminal_partial(
    world, product, monkeypatch, tmp_path, source, outcome, error,
):
    store, room, original = world
    engine = "opencode" if source == "opencode_message" else "antigravity"
    called = []
    launched = []
    def start(store, room, **kw):
        launched.append(kw)
        _m1(store, product, engine=engine)
    def turn(room, mid):
        assert store._tx is None and store._read_tx is None
        called.append(mid)
        return {"ok": True, "data": {"state": "turn_ended", "source": source, "outcome": outcome,
                                    "error": error, "reason": None, "replied_at": None}}
    monkeypatch.setattr(Room, "opencode_input_turn" if engine == "opencode" else "neon_input_turn", turn)
    # Model Mail's later delivery at the existing send boundary; the continuation itself is a real insert.
    real_send = product.Mail.send
    def send(mail, **kw):
        row, created = real_send(mail, **kw)
        if ":continue:" in kw["key"]:
            with store.write("state") as tx:
                tx.execute("UPDATE messages SET state='passed', passed_to=?, passed_seq=3, native_id=?, generation=? WHERE id=?",
                           (kw["to"], f"native:{row['id']}", 1 if engine == "antigravity" else None, row["id"]))
        return row, created
    monkeypatch.setattr(product.Mail, "send", send)
    result = product.run(store, env={}, scratch_root=tmp_path / "transport",
                         live_input=lambda *a: {}, start_writer=start)
    assert result["code"] == 2 and result["input_turn"]["outcome"] == outcome
    assert result["input_turn"]["error"] == error and len(launched) == 1
    rows = Room.over(store).messages(sender=product.ACTOR)["items"]
    assert len(rows) == 2 and len(called) == 2
    assert product.parse_writer_key(rows[-1]["key"])["phase"] == "continue"
    assert _row(store, original["id"])["state"] == "waiting"
    # A restart recovers the full stored continuation key even after coverage advanced.
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET covered_seq=99 WHERE id='agy-writer'")
    again = product.run(store, env={}, scratch_root=tmp_path / "transport",
                        live_input=lambda *a: {}, start_writer=lambda *a, **k: pytest.fail("duplicate writer"))
    assert again["code"] == 2
    assert len(Room.over(store).messages(sender=product.ACTOR)["items"]) == 2


def test_run_unknown_preserves_exact_public_reason_and_sends_nothing(world, product, monkeypatch, tmp_path):
    store, room, _ = world
    m1 = _m1(store, product)
    def turn(room, mid):
        assert mid == m1["id"] and store._read_tx is None and store._tx is None
        return {"ok": True, "data": {"state": "not_known", "source": "neon_live",
                                    "outcome": None, "reason": "Exact shared uncertainty", "error": None}}
    monkeypatch.setattr(Room, "neon_input_turn", turn)
    result = product.run(store, env={}, scratch_root=tmp_path, live_input=lambda *a: {})
    assert result["code"] == 1 and result["reason"] == "Exact shared uncertainty"
    assert len(room.messages(sender=product.ACTOR)["items"]) == 1


def test_run_open_waits_with_watch_armed_and_rechecks_after_wake(world, product, monkeypatch, tmp_path):
    store, room, _ = world
    m1 = _m1(store, product)
    events = []
    class Watch:
        def __enter__(self):
            events.append("armed")
            return self
        def __exit__(self, *a):
            pass
        def drain(self):
            pass
        def wait(self):
            events.append("woke")
    monkeypatch.setattr(Room, "open_state_watch", lambda room: Watch())
    def turn(room, mid):
        assert events[0] == "armed"
        assert store._read_tx is None and store._tx is None and mid == m1["id"]
        if "woke" not in events:
            return {"ok": True, "data": {"state": "turn_open"}}
        return {"ok": True, "data": {"state": "not_known", "reason": "Exact later observation"}}
    monkeypatch.setattr(Room, "neon_input_turn", turn)
    result = product.run(store, env={}, scratch_root=tmp_path, live_input=lambda *a: {})
    assert events == ["armed", "woke"]
    assert result["code"] == 1 and result["reason"] == "Exact later observation"


def test_complete_digest_report_is_lossless_and_never_settles_original(world, product, tmp_path, record_property):
    store, room, original = world
    captures = []
    def start(store, room, **kw):
        m1 = _m1(store, product)
        path = tmp_path / OP / "2" / "0" / "digest.md"
        tmp = path.with_suffix(".md.tmp-publish")
        tmp.write_text(f"An organized digest of M-{original['id']}.\n")
        tmp.replace(path)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))
    def capture(text, operation, parent_handle):
        captures.append(text)
        assert operation == OP and parent_handle == PRIMARY_SOCKET and original["body"] in text
        assert f'"id":{original["id"]}' in text and "Immutable verbatim packet" in text
        return "[ap:REPORT]"
    result = product.run(store, env={}, scratch_root=tmp_path, start_writer=start,
                         live_input=lambda *a: {"ok": False, "reason": "Live input unavailable"},
                         capture_report=capture)
    assert result["code"] == 0 and len(captures) == 1
    report = room.message_by_key(f"catch-up:{OP}")["data"]
    assert report["ref"] == "[ap:REPORT]" and report["state"] == "waiting"
    assert _row(store, original["id"])["state"] == "waiting"
    assert not (tmp_path / OP / "2").exists()
    # The receipt retains this real isolated production example after runner scratch is removed.
    record_property("away_operation", OP)
    record_property("away_member_ids", json.dumps([original["id"]]))
    record_property("away_chunk_count", 1)
    record_property("away_packet_sha256", result["packet_hash"])
    record_property("away_captured_report", captures[0])
    record_property("away_writer_inputs", json.dumps(room.messages(sender=product.ACTOR)["items"]))
    record_property("away_writer_session", json.dumps(room.session("agy-writer", live=False)["data"]))
    again = product.run(store, env={}, scratch_root=tmp_path,
                        start_writer=lambda *a, **k: pytest.fail("report already exists"))
    assert again["code"] == 0 and len(captures) == 1


def test_retry_adapter_commits_real_revision_and_preserves_stale_refusal(world, product, monkeypatch):
    store, room, _ = world
    monkeypatch.setattr(product, "_unit_read", lambda: {"ok": False, "error": "Unit read unavailable"})
    result = product.retry(store, operation=OP, expected_revision=2, caller="ses-primary",
                           env={"OPENCODE_SESSION_ID": "ses-primary"})
    assert result["control"]["revision"] == 3
    assert result["status"]["data"]["revision"] == 3
    assert not result["status"]["data"]["unit"]["ok"]
    with pytest.raises(StateRefused, match="away_moved"):
        product.retry(store, operation=OP, expected_revision=2, caller="ses-primary",
                      env={"OPENCODE_SESSION_ID": "ses-primary"})


def test_status_labels_public_turn_result_and_keeps_diagnostic_failures(world, product, monkeypatch):
    store, room, _ = world
    m1 = _m1(store, product)
    seen = []
    def turn(room, mid):
        assert store._read_tx is None and store._tx is None
        seen.append(mid)
        return {"ok": True, "data": {"state": "turn_ended", "source": "generation_drained",
                                    "outcome": "ended_without_reply", "replied_at": None,
                                    "error": None, "reason": None}}
    monkeypatch.setattr(Room, "neon_input_turn", turn)
    result = product.status(room, unit_reader=lambda: {"ok": False, "error": "Exact unit error"})
    assert result["ok"] and result["data"]["mode"] == "catching_up"
    assert result["data"]["unit"]["error"] == "Exact unit error"
    writer = result["data"]["writers"]["data"][0]
    assert writer["input_turn"]["data"]["outcome"] == "ended_without_reply"
    assert seen == [m1["id"]]


def test_prompt_and_unit_declare_no_extra_retry_owner(product):
    text = (product.REPO / "scripts/systemd/oc-catch-up.service").read_text()
    for line in ("Type=oneshot", "Restart=on-failure", "RestartSec=300", "RestartPreventExitStatus=2",
                 "TimeoutStartSec=3600", "ExecStopPost=/bin/bash @OC_SH@ engine stopped"):
        assert line in text
    assert not (product.REPO / "scripts/systemd/oc-catch-up.timer").exists()


def _clear_session_env(monkeypatch):
    for name in (*identity.SESSION_ENV_VARS,
                 "CC_CONTEXT_GENERATION", "CC_CONTEXT_BINDING",
                 "AGY_CONTEXT_GENERATION", "AGY_CONTEXT_BINDING"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "raw_operation,expected_operation",
    [
        pytest.param(OP, OP, id="hyphenated"),
        pytest.param(OP.replace("-", ""), OP, id="compact_32_hex"),
        pytest.param("{" + OP + "}", OP, id="braced"),
        pytest.param(f"urn:uuid:{OP}", OP, id="urn_uuid"),
        pytest.param("ABCDEF1234564789ABCDEF0123456789", "abcdef12-3456-4789-abcd-ef0123456789", id="uppercase_hex"),
        pytest.param("ABCDEF12-3456-4789-ABCD-EF0123456789", "abcdef12-3456-4789-abcd-ef0123456789", id="uppercase_hyphenated"),
    ],
)
def test_cli_hold_canonicalizes_admitted_uuid_forms_through_real_catch_up(
    tmp_path, monkeypatch, capsys, product, raw_operation, expected_operation,
):
    db_path = tmp_path / "engine.sqlite3"
    with Store.open(db_path, create=True) as db:
        for _, ensure in cutover.KEPT_SCHEMA_ENSURERS:
            ensure(db)
        _session(db, "ses-primary", primary=True)
        _set_socket(db, "ses-primary", PRIMARY_SOCKET)
        _session(db, "ses-sender")

    inert_unit = lambda: {"ok": True, "unit": product.UNIT, "load_state": "loaded",
                          "active_state": "inactive", "sub_state": "dead"}
    _clear_session_env(monkeypatch)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses-primary")
    monkeypatch.setattr(product, "_unit_read", inert_unit)

    hold_code = product.main(["hold", "--operation", raw_operation])
    held = json.loads(capsys.readouterr().out)
    assert hold_code == 0 and held["ok"] is True

    with Store.open(db_path) as db:
        original = _insert(db, "cli-uuid-form-held")

    release_code = product.main(["release"])
    released = json.loads(capsys.readouterr().out)
    assert release_code == 0 and released["ok"] is True

    stored_op = released["control"]["operation"]
    release_rev = released["control"]["revision"]
    starts: list[str] = []
    captures: list[tuple[str, str]] = []
    status_during_run: dict[str, object] = {}

    with Store.open(db_path) as db:
        room = Room.over(db)
        monkeypatch.setattr(identity, "attested_unit", lambda **k: ("job", "oc-catch-up"))

        def start(store_arg, room_arg, *, key, body, env):
            starts.append(key)
            _session(store_arg, "agy-uuid-writer", engine="antigravity")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET role='catch-up' WHERE id='agy-uuid-writer'")
            row, _ = product.Mail(store_arg).send(
                kind="steer", to="agy-uuid-writer", key=key, body=body,
                attested_actor=True, act="scheduled_start", env=env,
            )
            with store_arg.write("state") as tx:
                tx.execute(
                    "UPDATE messages SET state='passed', passed_to='agy-uuid-writer', "
                    "passed_seq=2, native_id='uuid-cli-native', generation=1 WHERE id=?",
                    (row["id"],),
                )
                tx.execute(
                    "UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='agy-uuid-writer'"
                )
            digest_path = tmp_path / "transport" / stored_op / str(release_rev) / "0" / "digest.md"
            tmp_digest = digest_path.with_suffix(".md.tmp-publish")
            tmp_digest.write_text(f"Complete digest for M-{original['id']}.\n", encoding="utf-8")
            tmp_digest.replace(digest_path)
            status_during_run.update(product.status(room_arg, unit_reader=inert_unit))

        def capture(text, operation, parent_handle):
            captures.append((operation, parent_handle))
            assert parent_handle == PRIMARY_SOCKET
            assert original["body"] in text
            return "[ap:REPORT]"

        result = product.run(
            db, env={}, scratch_root=tmp_path / "transport", start_writer=start,
            live_input=lambda *a: {}, capture_report=capture,
        )
        status_after_run = product.status(room, unit_reader=inert_unit)
        report_row = room.message_by_key(f"catch-up:{expected_operation}")
        descriptor_row = room.message_by_key(f"away-batch:{expected_operation}")
        original_after = _row(db, original["id"])

    parsed = [product.parse_writer_key(key) for key in starts]
    print(json.dumps({
        "door": "cli",
        "raw_operation": raw_operation,
        "expected_operation": expected_operation,
        "held_operation": held["control"]["operation"],
        "released_operation": released["control"]["operation"],
        "writer_keys": starts,
        "parsed": parsed,
        "status_during_writers": len(status_during_run.get("data", {}).get("writers", {}).get("data", [])),
        "result": result,
        "captures": captures,
    }, ensure_ascii=False, default=str))

    assert held["control"]["operation"] == expected_operation
    assert held["control"]["sender"] == "ses-primary"
    assert held["control"]["door"] is None
    assert held["status"]["data"]["operation"] == expected_operation
    assert released["control"]["mode"] == "catching_up"
    assert released["control"]["operation"] == expected_operation
    assert descriptor_row["ok"] is True
    assert starts == [f"hold-manager-writer:{expected_operation}:{release_rev}:0:m1"]
    assert parsed == [{
        "operation": expected_operation, "revision": release_rev, "chunk": 0,
        "phase": "m1", "covered_seq": None,
    }]
    assert status_during_run["ok"] is True
    writers_during = status_during_run["data"]["writers"]["data"]
    assert len(writers_during) == 1
    assert writers_during[0]["operation"] == expected_operation
    assert writers_during[0]["revision"] == release_rev
    assert writers_during[0]["chunk"] == 0
    assert writers_during[0]["m1"]["key"] == starts[0]
    assert result["ok"] is True and result["code"] == 0 and result["created"] is True
    assert captures == [(expected_operation, PRIMARY_SOCKET)]
    assert report_row["ok"] is True and report_row["data"]["ref"] == "[ap:REPORT]"
    assert report_row["data"]["state"] == "waiting"
    assert status_after_run["ok"] is True and len(status_after_run["data"]["writers"]["data"]) == 1
    assert status_after_run["data"]["report_message"]["data"]["key"] == f"catch-up:{expected_operation}"
    assert original_after["state"] == "waiting"


@pytest.mark.parametrize(
    "bad_operation",
    ["not-a-uuid", "", "11111111-1111-4111-8111-11111111111z", f" {OP} "],
    ids=["plain_text", "empty", "bad_hex", "whitespace"],
)
def test_cli_hold_rejects_invalid_operation_and_preserves_authority(
    tmp_path, monkeypatch, capsys, product, bad_operation,
):
    db_path = tmp_path / "engine.sqlite3"
    with Store.open(db_path, create=True) as db:
        for _, ensure in cutover.KEPT_SCHEMA_ENSURERS:
            ensure(db)
        _session(db, "ses-primary", primary=True)
        _set_socket(db, "ses-primary", PRIMARY_SOCKET)
        _session(db, "ses-sender")

    _clear_session_env(monkeypatch)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses-primary")

    code = product.main(["hold", "--operation", bad_operation])
    answer = json.loads(capsys.readouterr().out)
    assert code == 1
    assert answer == {"ok": False, "code": "invalid_argument", "message": "operation must be UUID text"}
    with Store.open(db_path) as db:
        assert Room.over(db).manager_away()["data"]["revision"] is None
        assert db.read("SELECT id FROM messages WHERE kind='away'") == []

    # Non-primary caller with a valid compact UUID still refuses no_authority and writes nothing.
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses-sender")
    unauth_code = product.main(["hold", "--operation", OP.replace("-", "")])
    unauth = json.loads(capsys.readouterr().out)
    assert unauth_code == 1 and unauth["code"] == "no_authority"
    with Store.open(db_path) as db:
        assert Room.over(db).manager_away()["data"]["revision"] is None
        assert db.read("SELECT id FROM messages WHERE kind='away'") == []
