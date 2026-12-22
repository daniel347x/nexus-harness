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
        if kw["key"].endswith(":dan:m1"):
            dm1 = _dan_m1(store_arg)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Nothing needs you right now.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dm1["to"],))
            return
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
        if kw["key"].endswith(":dan:m1"):
            dm1 = _dan_m1(store_arg)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Nothing needs you right now.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dm1["to"],))
            return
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
        if kw["key"].endswith(":dan:m1"):
            dm1 = _dan_m1(store_arg)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Nothing needs you right now.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dm1["to"],))
            return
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
        if kw["key"].endswith(":dan:m1"):
            dm1 = _dan_m1(store_arg)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Nothing needs you right now.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dm1["to"],))
            return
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
    result = product.run(
        store, env={}, scratch_root=tmp_path, live_input=lambda *a: {},
        start_writer=lambda *a, **k: (_ for _ in ()).throw(StateRefused("no_authority", "dan writer stub")),
    )
    assert result["code"] == 2
    assert len([r for r in room.messages(sender=product.ACTOR)["items"] if r["key"].startswith("hold-manager-writer:")]) == 1
    if terminal == "returned":
        assert result["input"]["returned_why"] == "session_deleted"
    else:
        assert result["session"]["purge_state"] == "purged"


def test_packet_change_before_capture_never_inserts_report(world, product, monkeypatch, tmp_path):
    store, room, original = world
    def start(store, room, **kw):
        if kw["key"].endswith(":dan:m1"):
            dm1 = _dan_m1(store)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Nothing needs you right now.**\n", encoding="utf-8")
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dm1["to"],))
            return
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
        assert "neon_allowed" not in kw
        if kw["agent"] == "quick-neon-xhigh":
            raise oc_seat_posture.SeatChoiceError("Neon pool unavailable", code="pool_closed")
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
        if kw["key"].endswith(":dan:m1"):
            raise StateRefused("no_authority", "single-writer continuation test")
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
    rows = [r for r in Room.over(store).messages(sender=product.ACTOR)["items"] if r["key"].startswith("hold-manager-writer:")]
    assert len(rows) == 2 and len(called) == 2
    assert product.parse_writer_key(rows[-1]["key"])["phase"] == "continue"
    assert _row(store, original["id"])["state"] == "waiting"
    # A restart recovers the full stored continuation key even after coverage advanced.
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET covered_seq=99 WHERE id='agy-writer'")
    def no_record_dup(*a, **k):
        if k["key"].endswith(":dan:m1"):
            raise StateRefused("no_authority", "single-writer continuation test")
        pytest.fail("duplicate writer")
    again = product.run(store, env={}, scratch_root=tmp_path / "transport",
                        live_input=lambda *a: {}, start_writer=no_record_dup)
    assert again["code"] == 2
    assert len([r for r in Room.over(store).messages(sender=product.ACTOR)["items"] if r["key"].startswith("hold-manager-writer:")]) == 2


def test_run_unknown_preserves_exact_public_reason_and_sends_nothing(world, product, monkeypatch, tmp_path):
    store, room, _ = world
    m1 = _m1(store, product)
    def turn(room, mid):
        assert mid == m1["id"] and store._read_tx is None and store._tx is None
        return {"ok": True, "data": {"state": "not_known", "source": "neon_live",
                                    "outcome": None, "reason": "Exact shared uncertainty", "error": None}}
    monkeypatch.setattr(Room, "neon_input_turn", turn)
    result = product.run(
        store, env={}, scratch_root=tmp_path, live_input=lambda *a: {},
        start_writer=lambda *a, **k: (_ for _ in ()).throw(StateRefused("no_authority", "dan writer stub")),
    )
    assert result["code"] == 1 and result["reason"] == "Exact shared uncertainty"
    assert len([r for r in room.messages(sender=product.ACTOR)["items"] if r["key"].startswith("hold-manager-writer:")]) == 1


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
    result = product.run(
        store, env={}, scratch_root=tmp_path, live_input=lambda *a: {},
        start_writer=lambda *a, **k: (_ for _ in ()).throw(StateRefused("no_authority", "dan writer stub")),
    )
    assert events == ["armed", "woke"]
    assert result["code"] == 1 and result["reason"] == "Exact later observation"


def test_complete_digest_report_is_lossless_and_never_settles_original(world, product, tmp_path, record_property):
    store, room, original = world
    captures = []
    def start(store, room, **kw):
        if kw["key"].endswith(":dan:m1"):
            dm1 = _dan_m1(store)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_tmp = dan_path.with_suffix(".md.tmp-publish")
            dan_tmp.write_text("**Nothing needs you right now.**\n", encoding="utf-8")
            dan_tmp.replace(dan_path)
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dm1["to"],))
            return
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

        def start(store_arg, room_arg, *, key, body, env, **kw):
            starts.append(key)
            if key.endswith(":dan:m1"):
                _session(store_arg, "cc-uuid-dan-writer", engine="claude")
                with store_arg.write("state") as tx:
                    tx.execute("UPDATE sessions SET role='catch-up' WHERE id='cc-uuid-dan-writer'")
                row, _ = product.Mail(store_arg).send(
                    kind="steer", to="cc-uuid-dan-writer", key=key, body=body,
                    attested_actor=True, act="scheduled_start", env=env,
                )
                with store_arg.write("state") as tx:
                    tx.execute(
                        "UPDATE messages SET state='passed', passed_to='cc-uuid-dan-writer', "
                        "passed_seq=2, native_id='uuid-cli-dan-native', generation=1 WHERE id=?",
                        (row["id"],),
                    )
                    tx.execute(
                        "UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='cc-uuid-dan-writer'"
                    )
                dan_path = tmp_path / "transport" / stored_op / str(release_rev) / "dan" / "report.md"
                dan_path.parent.mkdir(parents=True, exist_ok=True)
                dan_tmp = dan_path.with_suffix(".md.tmp-publish")
                dan_tmp.write_text("**Nothing needs you right now.**\n", encoding="utf-8")
                dan_tmp.replace(dan_path)
                return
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
    assert starts == [
        f"hold-manager-writer:{expected_operation}:{release_rev}:dan:m1",
        f"hold-manager-writer:{expected_operation}:{release_rev}:0:m1",
    ]
    assert parsed == [
        {
            "operation": expected_operation, "revision": release_rev, "chunk": "dan",
            "phase": "m1", "covered_seq": None,
        },
        {
            "operation": expected_operation, "revision": release_rev, "chunk": 0,
            "phase": "m1", "covered_seq": None,
        },
    ]
    assert status_during_run["ok"] is True
    writers_during = status_during_run["data"]["writers"]["data"]
    assert len(writers_during) == 2
    assert [w["chunk"] for w in writers_during] == [0, "dan"]
    assert writers_during[0]["operation"] == expected_operation
    assert writers_during[0]["revision"] == release_rev
    assert writers_during[0]["m1"]["key"] == starts[1]
    assert writers_during[1]["m1"]["key"] == starts[0]
    assert result["ok"] is True and result["code"] == 0 and result["created"] is True
    assert captures == [(expected_operation, PRIMARY_SOCKET)]
    assert report_row["ok"] is True and report_row["data"]["ref"] == "[ap:REPORT]"
    assert report_row["data"]["state"] == "waiting"
    assert status_after_run["ok"] is True and len(status_after_run["data"]["writers"]["data"]) == 2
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


# ------------------------------------------------------------------------------------ rev 12 tests (Dan's report, BH-01, admission-refusal move-on)


def _dan_m1(store, *, revision=2, phase="m1", engine="claude", writer="cc-dan-writer", passed_seq=2):
    if not Room.over(store).session(writer, live=False)["ok"]:
        _session(store, writer, engine=engine)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET role='catch-up' WHERE id=?", (writer,))
    key = f"hold-manager-writer:{OP}:{revision}:dan:{phase}"
    with store.write("state") as tx:
        row, _ = messages.send_message(
            tx, kind="steer", to=writer, key=key, body="Write Dan's report.",
            attested_actor=True, act="scheduled_start" if phase == "m1" else "mail", env={},
        )
        tx.execute(
            "UPDATE messages SET state='passed', passed_to=?, passed_seq=?, native_id=?, generation=? WHERE id=?",
            (writer, passed_seq, f"native:{row['id']}", 1 if engine in ("antigravity", "claude") else None, row["id"]),
        )
    return _row(store, row["id"])


def test_dan_report_is_sent_before_any_part_is_waited_for(three_part_world, product, monkeypatch, tmp_path):
    store, room, originals, _packet, _chunks = three_part_world
    scratch = tmp_path / "rev13-order"
    events: list[tuple[str, object]] = []
    dan_bodies: list[str] = []
    dan_report_text = "**Nothing needs you right now.**\n\nEverything is on track.\n"
    dan_existed_at_first_part_wait: list[bool] = []

    def start(store_arg, room_arg, **kw):
        key = kw["key"]
        events.append(("start", key))
        if key.endswith(":dan:m1"):
            dan_bodies.append(kw["body"])
            dm1 = _dan_m1(store_arg)
            dan_path = scratch / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text(dan_report_text, encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dm1["to"],))
        else:
            chunk = product.parse_writer_key(key)["chunk"]
            m1 = _chunk_m1(store_arg, chunk)
            (scratch / OP / "2" / str(chunk) / "digest.md").write_text(
                f"Digest {chunk} for M-{originals[chunk]['id']}.\n", encoding="utf-8",
            )
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))

    real_wait = product.wait_for_digest

    def tracked_wait(*args, **kw):
        events.append(("wait", kw["chunk"]))
        if kw["chunk"] == 0:
            dan_existed_at_first_part_wait.append(room.message_by_key(f"catch-up:{OP}:dan")["ok"])
        return real_wait(*args, **kw)

    monkeypatch.setattr(product, "wait_for_digest", tracked_wait)
    result = product.run(
        store, env={}, scratch_root=scratch, start_writer=start,
        live_input=lambda *a: {}, capture_report=lambda text, op, parent: "[ap:RECR13]",
    )
    assert result["ok"] is True and result["code"] == 0
    assert events == [
        ("start", f"hold-manager-writer:{OP}:2:dan:m1"),
        ("start", f"hold-manager-writer:{OP}:2:0:m1"),
        ("start", f"hold-manager-writer:{OP}:2:1:m1"),
        ("start", f"hold-manager-writer:{OP}:2:2:m1"),
        ("wait", "dan"),
        ("wait", 0),
        ("wait", 1),
        ("wait", 2),
    ]
    assert dan_existed_at_first_part_wait == [True]
    expected_prompt = (product.REPO / "agents/prompts/catch_up_dan.md").read_text(encoding="utf-8")
    assert dan_bodies[0].startswith(expected_prompt)
    assert "A line after your text tells him that the full record is still being written and will follow." in expected_prompt

    dan_msg = room.message_by_key(f"catch-up:{OP}:dan")["data"]
    assert dan_msg["ref"] is None
    body = dan_msg["body"]
    assert body.startswith(dan_report_text)
    assert "\n---\n\nThe full record is still being written and will follow by itself.\n\n" in body
    assert body.endswith(
        "Manager: the held messages (3) come with the full record, under their own M-numbers. Answer and cover them then."
    )
    assert "[ap:RECR13]" not in body
    assert result["packet_hash"] not in body
    for orig in originals:
        assert f"M-{orig['id']}" not in body


def test_dan_ladder_is_opus_then_neon_and_never_gpt(world, product, monkeypatch):
    import oc_backend
    import oc_seat
    import oc_seat_posture
    from types import SimpleNamespace

    store, room, _ = world
    assert product.DAN_WRITER_LADDER == ("quick-opus56-xhigh", "quick-neon-xhigh")
    assert all("gpt" not in a and "sol" not in a for a in product.DAN_WRITER_LADDER)
    monkeypatch.setattr(oc_seat, "prepare_launch_inputs", lambda *a, **k: {"requested_model": k["model"]})

    def choose(**kw):
        assert kw["role"] == "catch-up" and kw["program"] is None
        return SimpleNamespace(agent=kw["agent"], model=kw["model"], variant="xhigh", ladder=None, rung=None)

    monkeypatch.setattr(oc_seat_posture, "choose_seat", choose)

    # 1. Opus refused pre-M1 with quota_exhausted -> moves on to Neon with exact same key.
    tried = []

    def dispatch_fallback(**kw):
        tried.append((kw["engine"], kw["m1_key"], kw["title"], kw["requested_model"]))
        if kw["engine"] == "claude":
            raise oc_backend.SeatError("Opus at quota limit", oc_backend.EXIT_ERROR, code="quota_exhausted")
        return {"session": "agy-dan-1", "message_id": 99}

    monkeypatch.setattr(oc_seat, "dispatch_two_tx", dispatch_fallback)
    key = f"hold-manager-writer:{OP}:2:dan:m1"
    product.launch_writer(
        store, room, key=key, body="Dan M1", env={},
        agents=product.DAN_WRITER_LADDER, title="Dan's catch-up report writer",
    )
    assert [(e, k, t) for e, k, t, _ in tried] == [
        ("claude", key, "Dan's catch-up report writer"),
        ("antigravity", key, "Dan's catch-up report writer"),
    ]

    # 2. Start error outside _WALK_ADMISSION_REFUSAL_CODES (or post-M1) does NOT ask Neon.
    for code, after_m1 in ((None, False), ("host_unreachable", False), ("quota_exhausted", True)):
        tried.clear()

        def dispatch_non_walk(**kw):
            tried.append(kw["engine"])
            err = oc_backend.SeatError("non-walk error", oc_backend.EXIT_ERROR, code=code)
            if after_m1:
                err._after_m1 = True
            raise err

        monkeypatch.setattr(oc_seat, "dispatch_two_tx", dispatch_non_walk)
        with pytest.raises(oc_backend.SeatError):
            product.launch_writer(
                store, room, key=key, body="Dan M1", env={},
                agents=product.DAN_WRITER_LADDER, title="Dan's catch-up report writer",
            )
        assert tried == ["claude"]

    # 3. Both refused -> raises StateRefused("no_authority") with both reasons and asks nothing else.
    tried.clear()

    def dispatch_both_refused(**kw):
        tried.append(kw["engine"])
        if kw["engine"] == "claude":
            raise oc_backend.SeatError("Opus cap", oc_backend.EXIT_ERROR, code="claude_seat_cap_reached")
        raise oc_backend.SeatError("Neon gate closed", oc_backend.EXIT_ERROR, code="neon_gate_closed")

    monkeypatch.setattr(oc_seat, "dispatch_two_tx", dispatch_both_refused)
    with pytest.raises(StateRefused) as caught:
        product.launch_writer(
            store, room, key=key, body="Dan M1", env={},
            agents=product.DAN_WRITER_LADDER, title="Dan's catch-up report writer",
        )
    assert caught.value.code == "no_authority"
    assert tried == ["claude", "antigravity"]
    assert "Opus cap" in caught.value.message and "Neon gate closed" in caught.value.message


def test_record_ladder_moves_on_when_a_start_is_refused(world, product, monkeypatch):
    import oc_backend
    import oc_seat
    import oc_seat_posture
    from types import SimpleNamespace

    store, room, _ = world
    assert product.RECORD_WRITER_LADDER == ("quick-neon-xhigh", "quick-sol61-xhigh")
    monkeypatch.setattr(oc_seat, "prepare_launch_inputs", lambda *a, **k: {"requested_model": k["model"]})
    monkeypatch.setattr(
        oc_seat_posture, "choose_seat",
        lambda **kw: SimpleNamespace(agent=kw["agent"], model=kw["model"], variant="xhigh", ladder=None, rung=None),
    )

    tried = []
    key = f"hold-manager-writer:{OP}:2:0:m1"

    def dispatch_gate_closed(**kw):
        tried.append((kw["engine"], kw["m1_key"]))
        if kw["engine"] == "antigravity":
            raise oc_backend.SeatError("Neon gate closed", oc_backend.EXIT_ERROR, code="neon_gate_closed")
        return {"session": "ses-sol-1", "message_id": 88}

    monkeypatch.setattr(oc_seat, "dispatch_two_tx", dispatch_gate_closed)
    product.launch_writer(store, room, key=key, body="Record M1", env={})
    assert tried == [("antigravity", key), ("opencode", key)]

    # Start error outside _WALK_ADMISSION_REFUSAL_CODES does not ask Sol.
    tried.clear()

    def dispatch_other_error(**kw):
        tried.append(kw["engine"])
        raise oc_backend.SeatError("Lost host reply", oc_backend.EXIT_ERROR, code=None)

    monkeypatch.setattr(oc_seat, "dispatch_two_tx", dispatch_other_error)
    with pytest.raises(oc_backend.SeatError):
        product.launch_writer(store, room, key=key, body="Record M1", env={})
    assert tried == ["antigravity"]


def test_record_message_is_one_line_and_the_record_is_unchanged(world, product, tmp_path):
    store, room, original = world
    digest_text = f"Lossless chunk digest for M-{original['id']} with technical ledger details.\n"
    dan_report_text = "**Nothing needs you right now.**\n\n**Holding your messages.** Everything looks good.\n"
    captured = []

    def start(store_arg, room_arg, **kw):
        if kw["key"].endswith(":0:m1"):
            m1 = _m1(store_arg, product)
            (tmp_path / OP / "2" / "0" / "digest.md").write_text(digest_text, encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))
        else:
            m1 = _dan_m1(store_arg)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text(dan_report_text, encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))

    packet, manifest = product.build_packet(room, OP)
    raw_packet = product.canonical(packet)
    live = {"reading_pages": {"program_phrases": "not_recorded", "doorbells": "not_recorded"}}
    expected_rev12_record = (
        "# Manager Mail catch-up\n\n"
        + digest_text
        + "\n\n## Complete manifest and chunk hashes\n\n```json\n"
        + product.canonical({"manifest": manifest, "chunks": [
            {"chunk": 0, "packet_hash": product._hash(raw_packet),
             "digest_hash": product._hash(digest_text.encode("utf-8"))},
        ]}).decode("utf-8")
        + "```\n\n## Immutable verbatim packet\n\n"
        + f"SHA-256: {product._hash(raw_packet)}\n\n```json\n" + raw_packet.decode("utf-8")
        + "```\n\n## Live inputs and bypass outcomes\n\n```json\n"
        + product.canonical({"live": live, "bypass": []}).decode("utf-8") + "```\n"
    )

    result = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start,
        live_input=lambda *a: live,
        capture_report=lambda text, op, parent: captured.append(text) or "[ap:REC001]",
    )
    assert result["ok"] is True and result["code"] == 0
    assert result["dan_report"] == {"ok": True, "sha256": product._hash(dan_report_text.encode("utf-8"))}
    assert len(captured) == 1
    assert captured[0] == expected_rev12_record
    assert dan_report_text not in captured[0]

    msg = room.message_by_key(f"catch-up:{OP}")["data"]
    assert msg["ref"] == "[ap:REC001]"
    assert msg["body"] == "Full record of the held messages (1): [ap:REC001]"


@pytest.mark.parametrize(
    "failure_case,expected_reason",
    [
        ("launch_refusal", "opus quota_exhausted; neon refused"),
        ("input_error", "Exact Dan key read failure"),
        ("purged", "writer input cannot complete"),
        ("returned", "writer input cannot complete"),
        ("not_known_input", "writer input is not known"),
        ("not_known_reading", "Exact Claude uncertainty"),
        ("ended_continuation", "continuation ended without a verified digest and covering done stop"),
    ],
)
def test_failed_dan_half_is_told_at_once(
    world, product, monkeypatch, tmp_path, failure_case, expected_reason,
):
    store, room, original = world
    captures = []
    dan_existed_before_part_wait = []

    def start(store_arg, room_arg, **kw):
        if kw["key"].endswith(":0:m1"):
            m1 = _m1(store_arg, product)
            (tmp_path / OP / "2" / "0" / "digest.md").write_text(f"Digest for M-{original['id']}.\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))
            return
        if failure_case == "launch_refusal":
            raise StateRefused("no_authority", expected_reason)
        m1 = _dan_m1(store_arg)
        if failure_case == "returned":
            with store_arg.write("state") as tx:
                tx.execute("UPDATE messages SET state='returned', returned_why='session_deleted' WHERE id=?", (m1["id"],))
        elif failure_case == "not_known_input":
            with store_arg.write("state") as tx:
                tx.execute("UPDATE messages SET state='not known' WHERE id=?", (m1["id"],))

    if failure_case == "input_error":
        real_by_key = Room.message_by_key

        def failing_dan_key(self, key, **kw):
            if key.endswith(":dan:m1"):
                return {"ok": False, "code": "unknown_coverage", "message": expected_reason}
            return real_by_key(self, key, **kw)

        monkeypatch.setattr(Room, "message_by_key", failing_dan_key)
    elif failure_case == "purged":
        real_session = Room.session

        def purged_dan(self, sid, **kw):
            ans = real_session(self, sid, **kw)
            if sid == "cc-dan-writer" and ans["ok"]:
                ans["data"]["purge_state"] = "purged"
            return ans

        monkeypatch.setattr(Room, "session", purged_dan)
    elif failure_case == "not_known_reading":
        monkeypatch.setattr(
            Room, "claude_input_turn",
            lambda self, mid: {"ok": True, "data": {
                "message_id": mid, "session_id": "cc-dan-writer", "native_id": f"native:{mid}",
                "generation": 1, "message_state": "passed",
                "state": "not_known", "source": "claude_live",
                "outcome": None, "replied_at": None, "error": None, "reason": expected_reason,
            }},
        )
    elif failure_case == "ended_continuation":
        monkeypatch.setattr(
            Room, "claude_input_turn",
            lambda self, mid: {"ok": True, "data": {
                "message_id": mid, "session_id": "cc-dan-writer", "native_id": f"native:{mid}",
                "generation": 1, "message_state": "passed",
                "state": "turn_ended", "source": "claude_transcript",
                "outcome": "end_turn", "replied_at": 1797901200.0, "error": None, "reason": None,
            }},
        )
        real_send = product.Mail.send

        def send_pass(mail, **kw):
            row, created = real_send(mail, **kw)
            if ":dan:continue:" in kw["key"]:
                with store.write("state") as tx:
                    tx.execute(
                        "UPDATE messages SET state='passed', passed_to=?, passed_seq=3, native_id=?, generation=1 WHERE id=?",
                        (kw["to"], f"native:{row['id']}", row["id"]),
                    )
            return row, created

        monkeypatch.setattr(product.Mail, "send", send_pass)

    real_wait = product.wait_for_digest

    def tracked_wait(*args, **kw):
        if kw["chunk"] == 0:
            dan_existed_before_part_wait.append(room.message_by_key(f"catch-up:{OP}:dan")["ok"])
        return real_wait(*args, **kw)

    monkeypatch.setattr(product, "wait_for_digest", tracked_wait)

    result = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start, live_input=lambda *a: {},
        capture_report=lambda text, op, parent: captures.append(text) or "[ap:REC002]",
    )
    assert result["ok"] is True and result["code"] == 0
    assert result["dan_report"]["ok"] is False
    assert expected_reason in result["dan_report"]["reason"]
    assert dan_existed_before_part_wait == [True]
    assert len(captures) == 1

    dan_msg = room.message_by_key(f"catch-up:{OP}:dan")["data"]
    assert dan_msg["ref"] is None
    assert dan_msg["body"].startswith("Dan, your own report is missing this time.\n\n---\n\nThe full record is still being written and will follow by itself.")
    assert f"Dan's report is missing because: {result['dan_report']['reason']}" in dan_msg["body"]
    rec_msg = room.message_by_key(f"catch-up:{OP}")["data"]
    assert rec_msg["ref"] == "[ap:REC002]" and rec_msg["state"] == "waiting"
    assert rec_msg["body"] == "Full record of the held messages (1): [ap:REC002]"
    assert _row(store, original["id"])["state"] == "waiting"


def test_record_start_refusal_does_not_delay_dan_report(world, product, tmp_path):
    store, room, original = world
    dan_report_text = "**Dan's report arrived despite record refusal.**\n"

    def start_run1(store_arg, room_arg, **kw):
        if kw["key"].endswith(":dan:m1"):
            dm1 = _dan_m1(store_arg)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text(dan_report_text, encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dm1["to"],))
            return
        raise StateRefused("no_authority", "all record models refused")

    res1 = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start_run1, live_input=lambda *a: {},
        capture_report=lambda *a: pytest.fail("must not capture when record failed to start"),
    )
    assert res1["ok"] is False and res1["code"] == 1
    assert "all record models refused" in res1["reason"]
    dan_msg = room.message_by_key(f"catch-up:{OP}:dan")
    assert dan_msg["ok"] is True and dan_msg["data"]["body"].startswith(dan_report_text)
    assert room.message_by_key(f"catch-up:{OP}")["code"] == "not_found"

    # Next run starts NO dan writer and finishes the record.
    run2_starts = []

    def start_run2(store_arg, room_arg, **kw):
        run2_starts.append(kw["key"])
        assert not kw["key"].endswith(":dan:m1"), "must not start dan writer once catch-up:<op>:dan exists"
        m1 = _m1(store_arg, product)
        (tmp_path / OP / "2" / "0" / "digest.md").write_text(f"Digest for M-{original['id']}.\n", encoding="utf-8")
        with store_arg.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))

    res2 = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start_run2, live_input=lambda *a: {},
        capture_report=lambda text, op, parent: "[ap:RECAFTER]",
    )
    assert res2["ok"] is True and res2["code"] == 0
    assert run2_starts == [f"hold-manager-writer:{OP}:2:0:m1"]
    assert room.message_by_key(f"catch-up:{OP}")["data"]["body"] == "Full record of the held messages (1): [ap:RECAFTER]"


def test_record_failure_after_dan_report(world, product, monkeypatch, tmp_path):
    import oc_engine
    from test_manager_away import _claim, _pass, OP2

    store, room, original = world

    def start(store_arg, room_arg, **kw):
        if kw["key"].endswith(":0:m1"):
            m1 = _m1(store_arg, product)
            with store_arg.write("state") as tx:
                tx.execute("UPDATE messages SET state='returned', returned_why='session_deleted' WHERE id=?", (m1["id"],))
        else:
            m1 = _dan_m1(store_arg)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Dan's report is ready.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))

    result = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start, live_input=lambda *a: {},
        capture_report=lambda *a: pytest.fail("record failure must never capture"),
    )
    assert result["ok"] is False and result["code"] == 2
    dan_msg = room.message_by_key(f"catch-up:{OP}:dan")["data"]
    assert dan_msg["body"].startswith("**Dan's report is ready.**")
    assert room.message_by_key(f"catch-up:{OP}")["code"] == "not_found"
    assert _row(store, original["id"])["state"] == "waiting"

    # Real oc_engine.stopped fault notice for that run: claimable once Dan's message passes, held under a new hold.
    monkeypatch.setattr(oc_engine, "_attest_stopped_unit", lambda **kw: ("job:oc-catch-up", "oc-catch-up.service"))
    stop_res = oc_engine.stopped(
        store,
        env={"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited", "EXIT_STATUS": "2", "INVOCATION_ID": "inv-rev13-1"},
        launch_unit=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
        halt_lock_path=tmp_path / "absent.lock",
        clock=lambda: 2050.0,
    )
    assert stop_res["ok"] is True and stop_res["action"] == "fault"
    notice_id = stop_res["message_id"]
    assert _claim(store, notice_id, now=2060.0)[1] == "manager_away"
    assert _pass(store, dan_msg["id"], tmp_path)["outcome"] == "passed"
    assert _claim(store, notice_id, now=2060.0)[0]

    # Under a new hold, a subsequent fault notice is held.
    ManagerAway(store, clock=lambda: 2070.0).set_hold(
        OP2, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
    )
    stop_res2 = oc_engine.stopped(
        store,
        env={"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited", "EXIT_STATUS": "2", "INVOCATION_ID": "inv-rev13-2"},
        launch_unit=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
        halt_lock_path=tmp_path / "absent.lock",
        clock=lambda: 2080.0,
    )
    assert _claim(store, stop_res2["message_id"], now=2090.0)[1] == "manager_away"


def test_rerun_and_retry_never_send_dan_report_again(world, product, tmp_path):
    store, room, original = world
    dan_starts = []

    # 1. Stop after Dan's message was inserted (transient capture error): rerun starts record only.
    def start_first(store_arg, room_arg, **kw):
        if kw["key"].endswith(":dan:m1"):
            dan_starts.append(kw["key"])
            dm1 = _dan_m1(store_arg)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**First Dan report.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dm1["to"],))
            return
        m1 = _m1(store_arg, product)
        (tmp_path / OP / "2" / "0" / "digest.md").write_text(f"Digest for M-{original['id']}.\n", encoding="utf-8")
        with store_arg.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))

    r1 = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start_first, live_input=lambda *a: {},
        capture_report=lambda *a: (_ for _ in ()).throw(RuntimeError("transient capture failure")),
    )
    assert r1["code"] == 1
    dan_row = room.message_by_key(f"catch-up:{OP}:dan")["data"]

    # Rerun at same revision starts NO writer at all (dan message exists, chunk 0 M1 exists).
    r2 = product.run(
        store, env={}, scratch_root=tmp_path,
        start_writer=lambda *a, **k: pytest.fail(f"unexpected start on rerun: {k['key']}"),
        live_input=lambda *a: {},
        capture_report=lambda *a: (_ for _ in ()).throw(RuntimeError("still failing")),
    )
    assert r2["code"] == 1

    # Retry AFTER Dan's message exists -> rev 3 starts ONLY chunk 0, never Dan!
    ManagerAway(store, clock=lambda: 2100.0).retry_catch_up(
        OP, 2, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
    )
    rev3_starts = []

    def start_rev3(store_arg, room_arg, **kw):
        rev3_starts.append(kw["key"])
        assert not kw["key"].endswith(":dan:m1")
        m1 = _m1(store_arg, product, revision=3, writer="agy-writer-r3")
        (tmp_path / OP / "3" / "0" / "digest.md").write_text(f"Rev 3 digest for M-{original['id']}.\n", encoding="utf-8")
        with store_arg.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))

    r3 = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start_rev3, live_input=lambda *a: {},
        capture_report=lambda text, op, parent: "[ap:RECR3]",
    )
    assert r3["ok"] is True and r3["code"] == 0
    assert rev3_starts == [f"hold-manager-writer:{OP}:3:0:m1"]
    assert room.message_by_key(f"catch-up:{OP}:dan")["data"]["id"] == dan_row["id"]

    # 2. Retry BEFORE Dan's message exists starts BOTH Dan and record at the new revision.
    from test_manager_away import OP2
    ManagerAway(store, clock=lambda: 2200.0).set_hold(
        OP2, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
    )
    _insert(store, "retry-before-dan-held")
    rel2 = ManagerAway(store, clock=lambda: 2250.0).begin_catch_up(
        OP2, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
    )
    ret2 = ManagerAway(store, clock=lambda: 2260.0).retry_catch_up(
        OP2, rel2["revision"], caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
    )
    op2_starts = []

    def start_op2(store_arg, room_arg, **kw):
        op2_starts.append(kw["key"])
        rev = ret2["revision"]
        if kw["key"].endswith(":dan:m1"):
            _session(store_arg, "cc-dan-op2", engine="claude")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET role='catch-up' WHERE id='cc-dan-op2'")
                row, _ = messages.send_message(
                    tx, kind="steer", to="cc-dan-op2", key=kw["key"], body=kw["body"],
                    attested_actor=True, act="scheduled_start", env={},
                )
                tx.execute("UPDATE messages SET state='passed', passed_to='cc-dan-op2', passed_seq=2, native_id='n-d2', generation=1 WHERE id=?", (row["id"],))
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='cc-dan-op2'")
            p = tmp_path / OP2 / str(rev) / "dan" / "report.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("**OP2 Dan report.**\n", encoding="utf-8")
            return
        _session(store_arg, "agy-rec-op2", engine="antigravity")
        with store_arg.write("state") as tx:
            tx.execute("UPDATE sessions SET role='catch-up' WHERE id='agy-rec-op2'")
            row, _ = messages.send_message(
                tx, kind="steer", to="agy-rec-op2", key=kw["key"], body=kw["body"],
                attested_actor=True, act="scheduled_start", env={},
            )
            tx.execute("UPDATE messages SET state='passed', passed_to='agy-rec-op2', passed_seq=2, native_id='n-r2', generation=1 WHERE id=?", (row["id"],))
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='agy-rec-op2'")
        (tmp_path / OP2 / str(rev) / "0" / "digest.md").write_text("OP2 digest.\n", encoding="utf-8")

    r_op2 = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start_op2, live_input=lambda *a: {},
        capture_report=lambda text, op, parent: "[ap:RECOP2]",
    )
    assert r_op2["ok"] is True and r_op2["code"] == 0
    assert op2_starts == [
        f"hold-manager-writer:{OP2}:{ret2['revision']}:dan:m1",
        f"hold-manager-writer:{OP2}:{ret2['revision']}:0:m1",
    ]


def test_finished_record_waits_for_dan_report(world, product, monkeypatch, tmp_path):
    store, room, original = world
    events = []
    dan_report_text = "**Here is your delayed report.**\n"

    def start(store_arg, room_arg, **kw):
        if kw["key"].endswith(":0:m1"):
            m1 = _m1(store_arg, product)
            (tmp_path / OP / "2" / "0" / "digest.md").write_text(f"Digest for M-{original['id']}.\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))
        else:
            _dan_m1(store_arg)

    class Watch:
        def __enter__(self):
            events.append("armed")
            return self

        def __exit__(self, *a):
            pass

        def drain(self):
            pass

        def wait(self):
            events.append("waited")
            assert room.message_by_key(f"catch-up:{OP}:dan")["code"] == "not_found"
            assert room.message_by_key(f"catch-up:{OP}")["code"] == "not_found"
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text(dan_report_text, encoding="utf-8")
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='cc-dan-writer'")

    monkeypatch.setattr(Room, "open_state_watch", lambda self: Watch())
    monkeypatch.setattr(
        Room, "claude_input_turn",
        lambda self, mid: (
            events.append(("claude_turn", mid)) or
            {"ok": True, "data": {
                "message_id": mid, "session_id": "cc-dan-writer", "native_id": f"native:{mid}",
                "generation": 1, "message_state": "passed",
                "state": "turn_open", "source": "claude_live",
                "outcome": None, "replied_at": None, "error": None, "reason": None,
            }}
        ),
    )

    result = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start, live_input=lambda *a: {},
        capture_report=lambda text, op, parent: events.append("captured") or "[ap:REC003]",
    )
    assert result["ok"] is True and result["code"] == 0
    assert events[0] == "armed"
    assert "waited" in events and events.index("waited") < events.index("captured")
    dan_msg = room.message_by_key(f"catch-up:{OP}:dan")["data"]
    rec_msg = room.message_by_key(f"catch-up:{OP}")["data"]
    assert dan_msg["id"] < rec_msg["id"]
    assert dan_msg["body"].startswith(dan_report_text)
    assert rec_msg["body"] == "Full record of the held messages (1): [ap:REC003]"


def test_run_goes_on_under_a_new_hold_and_serves_the_newest_release_first(world, product, tmp_path):
    from test_manager_away import OP2

    store, room, _original = world
    env = {"OPENCODE_SESSION_ID": "ses-primary"}

    # Start a new hold OP2, hold a second message, and release OP2 -> both OP and OP2 are pending.
    ManagerAway(store, clock=lambda: 2100.0).set_hold(OP2, caller="ses-primary", env=env)
    _insert(store, "op2-held-msg")
    rel2 = ManagerAway(store, clock=lambda: 2200.0).begin_catch_up(OP2, caller="ses-primary", env=env)
    # Start a third hold OP3 so current mode is 'holding' while both OP and OP2 are pending.
    op3 = "33333333-3333-4333-8333-333333333333"
    ManagerAway(store, clock=lambda: 2300.0).set_hold(op3, caller="ses-primary", env=env)

    served_ops = []

    def start(store_arg, room_arg, **kw):
        parsed = product.parse_writer_key(kw["key"])
        op, rev, chunk = parsed["operation"], parsed["revision"], parsed["chunk"]
        sid = f"{'cc-d' if chunk == 'dan' else 'agy-r'}-{op[:4]}-{rev}"
        eng = "claude" if chunk == "dan" else "antigravity"
        if not Room.over(store_arg).session(sid, live=False)["ok"]:
            _session(store_arg, sid, engine=eng)
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET role='catch-up' WHERE id=?", (sid,))
        with store_arg.write("state") as tx:
            row, _ = messages.send_message(
                tx, kind="steer", to=sid, key=kw["key"], body=kw["body"],
                attested_actor=True, act="scheduled_start", env={},
            )
            tx.execute("UPDATE messages SET state='passed', passed_to=?, passed_seq=2, native_id=?, generation=1 WHERE id=?",
                       (sid, f"nat:{row['id']}", row["id"]))
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (sid,))
        out = tmp_path / op / str(rev) / ("dan/report.md" if chunk == "dan" else f"{chunk}/digest.md")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(f"Output for {op} {chunk}\n", encoding="utf-8")

    # Run 1 serves OP2 (newest release) while mode stays 'holding' on OP3.
    r1 = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start, live_input=lambda *a: {},
        capture_report=lambda text, op, parent: served_ops.append(op) or f"[ap:REC{op[:4]}]",
    )
    assert r1["ok"] is True and r1["code"] == 0
    assert served_ops == [OP2]
    assert room.message_by_key(f"catch-up:{OP2}:dan")["ok"] is True
    assert room.message_by_key(f"catch-up:{OP2}")["ok"] is True
    assert room.manager_away()["data"]["mode"] == "holding"
    assert room.manager_away()["data"]["operation"] == op3

    # Run 2 now serves OP (the older pending release).
    r2 = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start, live_input=lambda *a: {},
        capture_report=lambda text, op, parent: served_ops.append(op) or f"[ap:REC{op[:4]}]",
    )
    assert r2["ok"] is True and r2["code"] == 0
    assert served_ops == [OP2, OP]
    assert room.manager_away()["data"]["record"] is None


def test_reconcile_starts_for_a_pending_release_in_every_mode(world, product, tmp_path):
    from test_manager_away import OP2, _pass

    store, room, _ = world
    env = {"OPENCODE_SESSION_ID": "ses-primary"}

    # 1. catching_up: inactive starts; active/auto-restart does not; failed starts only when M1 not_found.
    for active, sub, expect in (
        ("inactive", "dead", "start"),
        ("failed", "failed", "start"),
        ("active", "running", "none"),
        ("activating", "start", "none"),
        ("failed", "auto-restart", "none"),
    ):
        cmds = []
        res = product.reconcile_catch_up(
            store, room=room,
            unit_reader=lambda a=active, s=sub: {"ok": True, "load_state": "loaded", "active_state": a, "sub_state": s},
            launch_unit=lambda cmd: cmds.append(cmd) or subprocess.CompletedProcess(cmd, 0),
        )
        assert res["ok"] and res["action"] == expect and bool(cmds) == (expect == "start")

    # 2. not_holding (after Dan's report passed): STILL starts because record is pending!
    dan_msg, _ = ManagerAway(store, clock=lambda: 2010.0).insert_dan_report(
        OP, "Dan's report.", caller="ses-primary", env=env,
    )
    assert _pass(store, dan_msg["id"], tmp_path)["outcome"] == "passed"
    assert room.manager_away()["data"]["mode"] == "not_holding"
    cmds = []
    res_nh = product.reconcile_catch_up(
        store, room=room,
        unit_reader=lambda: {"ok": True, "load_state": "loaded", "active_state": "inactive", "sub_state": "dead"},
        launch_unit=lambda cmd: cmds.append(cmd) or subprocess.CompletedProcess(cmd, 0),
    )
    assert res_nh["ok"] and res_nh["action"] == "start" and res_nh["operation"] == OP and len(cmds) == 1

    # 3. holding a newer operation OP2: STILL starts for pending OP!
    ManagerAway(store, clock=lambda: 2020.0).set_hold(OP2, caller="ses-primary", env=env)
    assert room.manager_away()["data"]["mode"] == "holding"
    cmds.clear()
    res_h = product.reconcile_catch_up(
        store, room=room,
        unit_reader=lambda: {"ok": True, "load_state": "loaded", "active_state": "inactive", "sub_state": "dead"},
        launch_unit=lambda cmd: cmds.append(cmd) or subprocess.CompletedProcess(cmd, 0),
    )
    assert res_h["ok"] and res_h["action"] == "start" and res_h["operation"] == OP and len(cmds) == 1

    # 4. Once catch-up:<OP> exists, nothing is pending -> returns action='none' (no 'mail' answer, zero unit reads).
    ManagerAway(store, clock=lambda: 2030.0).insert_report(
        OP, "[ap:RECREC]", "Full record of the held messages (1): [ap:RECREC]",
        caller="ses-primary", env=env,
    )
    res_done = product.reconcile_catch_up(
        store, room=room,
        unit_reader=lambda: pytest.fail("must not read unit when nothing is pending"),
        launch_unit=lambda cmd: pytest.fail("must not start unit when nothing is pending"),
    )
    assert res_done == {"ok": True, "action": "none"}


def test_primary_conversations_come_from_the_seat_record(world, product, tmp_path):
    store, room, _ = world
    # Seat 10 (previous primary): real Neon transcript_full.jsonl
    prev_sid = "agy-6c50ccaa-ed05-4d9c-a81c-c4bb22493693"
    prev_native = "7ab29230-d1b4-43d0-b016-2fd0cc434618"
    prev_transcript = tmp_path / "prev_neon.jsonl"
    prev_rows = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
         "content": "<USER_REQUEST>\nEarlier Dan message in session 10\n</USER_REQUEST>",
         "created_at": "2026-12-21T20:00:00Z"},
        {"step_index": 1, "type": "USER_INPUT", "source": "SYSTEM_SDK", "status": "DONE",
         "content": "Synthetic SDK notice must be excluded", "created_at": "2026-12-21T20:00:30Z"},
        {"step_index": 2, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE",
         "content": "Session 10 assistant answer",
         "thinking": "Secret Neon thinking must be excluded",
         "tool_calls": [{"id": "c1", "name": "run_command", "args": {"CommandLine": "echo hidden"}}],
         "created_at": "2026-12-21T20:01:00Z"},
        {"step_index": 3, "type": "GENERIC", "source": "MODEL", "status": "DONE",
         "content": "Hidden Neon tool output", "created_at": "2026-12-21T20:01:05Z",
         "tool_calls": [{"id": "c1", "name": "run_command", "args": {"CommandLine": "echo hidden"}}]},
    ]
    prev_transcript.write_text("\n".join(json.dumps(r) for r in prev_rows) + "\n", encoding="utf-8")

    # Seat 11 (current primary): real Claude JSONL including an earlier catch-up report
    curr_transcript = tmp_path / "curr_claude.jsonl"
    curr_rows = [
        {"uuid": "u-1", "type": "user", "timestamp": "2026-12-22T01:00:00Z",
         "message": {"content": "Earlier catch-up report for Dan: Nothing needs you right now."}},
        {"uuid": "a-1", "type": "assistant", "timestamp": "2026-12-22T01:00:10Z",
         "message": {"id": "m-1", "stop_reason": "tool_use", "content": [
             {"type": "thinking", "thinking": "Hidden Claude thinking"},
             {"type": "tool_use", "id": "tu-1", "name": "Bash", "input": {"command": "echo secret-tool-input"}},
             {"type": "text", "text": "Current primary assistant reply"},
         ]}},
        {"uuid": "u-tr", "type": "user", "timestamp": "2026-12-22T01:00:12Z",
         "message": {"content": [{"type": "tool_result", "tool_use_id": "tu-1", "content": "Hidden tool result"}]}},
        {"uuid": "u-tn", "type": "user", "timestamp": "2026-12-22T01:00:15Z",
         "origin": {"kind": "task-notification"},
         "message": {"content": "Synthetic task notification must be excluded"}},
    ]
    curr_transcript.write_text("\n".join(json.dumps(r) for r in curr_rows) + "\n", encoding="utf-8")

    # A third, more recently active non-seat session that must NEVER be read.
    decoy_path = tmp_path / "decoy_unreadable.jsonl"
    decoy_path.write_text("{invalid json decoy}\n", encoding="utf-8")

    _session(store, prev_sid, engine="antigravity")
    _session(store, "cc-decoy", engine="claude")
    with store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET seat='role:primary', seat_number=10, holds_seat=0, live_state='running', "
            "transcript_path=?, engine_session_id=?, last_activity_at=1000 WHERE id=?",
            (str(prev_transcript), prev_native, prev_sid),
        )
        tx.execute(
            "UPDATE sessions SET engine='claude', seat='role:primary', seat_number=11, holds_seat=1, "
            "live_state='running', transcript_path=?, last_activity_at=2000 WHERE id='ses-primary'",
            (str(curr_transcript),),
        )
        tx.execute(
            "UPDATE sessions SET transcript_path=?, last_activity_at=9999999999 WHERE id='cc-decoy'",
            (str(decoy_path),),
        )

    convs = product._primary_conversations(room)
    assert convs["previous"]["ok"] is True and convs["current"]["ok"] is True
    prev_md = convs["previous"]["markdown"]
    curr_md = convs["current"]["markdown"]

    assert "10" in prev_md and prev_sid in prev_md and "live" in prev_md
    assert "Earlier Dan message in session 10" in prev_md
    assert "Session 10 assistant answer" in prev_md
    assert prev_md.index("Earlier Dan message in session 10") < prev_md.index("Session 10 assistant answer")
    assert "2026-12-21 15:00:00 EST" in prev_md and "user" in prev_md and "assistant" in prev_md
    assert "Secret Neon thinking" not in prev_md
    assert "Hidden Neon tool output" not in prev_md
    assert "Synthetic SDK notice" not in prev_md

    assert "11" in curr_md and "ses-primary" in curr_md and "live" in curr_md
    assert "Earlier catch-up report for Dan: Nothing needs you right now." in curr_md
    assert "Current primary assistant reply" in curr_md
    assert "2026-12-21 20:00:00 EST" in curr_md
    assert "Hidden Claude thinking" not in curr_md
    assert "secret-tool-input" not in curr_md
    assert "Hidden tool result" not in curr_md
    assert "Synthetic task notification" not in curr_md

    # With unreadable transcript on current and no N-1, both carry exact errors and run still completes.
    bad_curr = tmp_path / "missing_curr.jsonl"
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET seat_number=1, transcript_path=? WHERE id='ses-primary'", (str(bad_curr),))
    convs_missing = product._primary_conversations(room)
    assert convs_missing["previous"]["ok"] is False and "Unavailable:" in convs_missing["previous"]["markdown"]
    assert convs_missing["current"]["ok"] is False
    assert str(bad_curr) in convs_missing["current"]["error"]
    assert f"Unavailable: {convs_missing['current']['error']}" in convs_missing["current"]["markdown"]

    dan_m1_bodies = []

    def start(store_arg, room_arg, **kw):
        if kw["key"].endswith(":0:m1"):
            m1 = _m1(store_arg, product)
            (tmp_path / OP / "2" / "0" / "digest.md").write_text("Digest.\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))
        else:
            dan_m1_bodies.append(kw["body"])
            m1 = _dan_m1(store_arg)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Report without conversation.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))

    run_res = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start,
        live_input=lambda *a: {}, capture_report=lambda text, op, parent: "[ap:REC004]",
    )
    assert run_res["ok"] is True and run_res["code"] == 0
    assert "Unavailable:" in dan_m1_bodies[0] and str(bad_curr) in dan_m1_bodies[0]


@pytest.mark.parametrize(
    "arrivals,other_op_current,expected_suffix",
    [
        (0, False, None),
        (1, False, "The full record is still being written and will follow by itself. 1 more message came in meanwhile and comes next."),
        (2, False, "The full record is still being written and will follow by itself. 2 more messages came in meanwhile and come next."),
        (2, True, None),
    ],
)
def test_first_message_counts_arrivals(world, product, tmp_path, arrivals, other_op_current, expected_suffix):
    from test_manager_away import OP2

    store, room, original = world
    for idx in range(arrivals):
        _insert(store, f"later-arrival-{idx}", body=f"Arrived while catching up #{idx}")
    if other_op_current:
        ManagerAway(store, clock=lambda: 2100.0).set_hold(
            OP2, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
        )

    def start(store_arg, room_arg, **kw):
        if kw["key"].endswith(":0:m1"):
            m1 = _m1(store_arg, product)
            (tmp_path / OP / "2" / "0" / "digest.md").write_text(f"Digest for M-{original['id']}.\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))
        else:
            m1 = _dan_m1(store_arg)
            dan_path = tmp_path / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Quick report.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))

    result = product.run(
        store, env={}, scratch_root=tmp_path, start_writer=start,
        live_input=lambda *a: {}, capture_report=lambda text, op, parent: "[ap:REC005]",
    )
    assert result["ok"] is True and result["code"] == 0
    body = room.message_by_key(f"catch-up:{OP}:dan")["data"]["body"]
    if expected_suffix is None:
        assert "The full record is still being written and will follow by itself.\n\n" in body
        assert "more message" not in body
    else:
        assert expected_suffix in body


@pytest.mark.parametrize("stage", ["m1s_only", "dan_written", "combined_waiting"])
def test_release_started_under_rev12_finishes(tmp_path, monkeypatch, product, stage):
    from test_manager_away import _pass

    with Store.open(tmp_path / f"rev12-{stage}.sqlite3", create=True) as store:
        for _, ensure in cutover.KEPT_SCHEMA_ENSURERS:
            ensure(store)
        _session(store, "ses-primary", primary=True)
        _set_socket(store, "ses-primary", PRIMARY_SOCKET)
        _session(store, "ses-sender")
        monkeypatch.setattr(identity, "attested_unit", lambda **k: ("job", "oc-catch-up"))

        _hold(store)
        original = _insert(store, "rev12-compat-held", body="Held before rev 13 published.")
        _release(store)
        room = Room.over(store)

        if stage == "combined_waiting":
            # Pre-rev-13 combined message already inserted under catch-up:<OP>.
            combined, _ = ManagerAway(store, clock=lambda: 2050.0).insert_report(
                OP, "[ap:REV12COMB]", "**Old combined report**\n\n---\n\nFull record for the Manager: [ap:REV12COMB].",
                attested_actor=True, env={},
            )
            res = product.run(
                store, env={}, scratch_root=tmp_path / "run",
                start_writer=lambda *a, **k: pytest.fail("combined rev 12 message means nothing is pending"),
                live_input=lambda *a: {},
                capture_report=lambda *a: pytest.fail("must not capture when rev 12 combined message exists"),
            )
            assert res["ok"] is True and res["code"] == 0
            assert room.message_by_key(f"catch-up:{OP}:dan")["code"] == "not_found"
            assert _pass(store, combined["id"], tmp_path)["outcome"] == "passed"
            assert _row(store, original["id"])["state"] == "passed"
            assert room.manager_away()["data"]["mode"] == "not_holding"
            return

        # Seed existing rev 12 M1s for chunk 0 and dan.
        chunk0_m1 = _m1(store, product)
        dan_m1 = _dan_m1(store)
        (tmp_path / "run" / OP / "2" / "0").mkdir(parents=True, exist_ok=True)
        (tmp_path / "run" / OP / "2" / "0" / "digest.md").write_text("Rev 12 chunk 0 digest.\n", encoding="utf-8")
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (chunk0_m1["to"],))

        if stage == "dan_written":
            dan_path = tmp_path / "run" / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Rev 12 Dan report already on disk.**\n", encoding="utf-8")
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dan_m1["to"],))
        else:
            # M1s recorded only: Dan finishes after watch wakes.
            class Watch:
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    pass
                def drain(self):
                    pass
                def wait(self):
                    dan_path = tmp_path / "run" / OP / "2" / "dan" / "report.md"
                    dan_path.parent.mkdir(parents=True, exist_ok=True)
                    dan_path.write_text("**Dan finished under rev 13.**\n", encoding="utf-8")
                    with store.write("state") as tx:
                        tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dan_m1["to"],))

            monkeypatch.setattr(Room, "open_state_watch", lambda self: Watch())
            monkeypatch.setattr(
                Room, "claude_input_turn",
                lambda self, mid: {"ok": True, "data": {
                    "message_id": mid, "session_id": "cc-dan-writer", "native_id": f"native:{mid}",
                    "generation": 1, "message_state": "passed",
                    "state": "turn_open", "source": "claude_live",
                    "outcome": None, "replied_at": None, "error": None, "reason": None,
                }},
            )

        res = product.run(
            store, env={}, scratch_root=tmp_path / "run",
            start_writer=lambda *a, **k: pytest.fail(f"existing rev 12 M1 must be reused: {k['key']}"),
            live_input=lambda *a: {},
            capture_report=lambda text, op, parent: "[ap:RECREV12]",
        )
        assert res["ok"] is True and res["code"] == 0
        dan_msg = room.message_by_key(f"catch-up:{OP}:dan")["data"]
        rec_msg = room.message_by_key(f"catch-up:{OP}")["data"]
        assert dan_msg["id"] < rec_msg["id"]
        assert rec_msg["body"] == "Full record of the held messages (1): [ap:RECREV12]"


@pytest.mark.parametrize("engine", ["antigravity", "claude"])
@pytest.mark.parametrize("carry_outcome", ["finishes", "record_ends_empty", "dan_ends_empty"])
def test_carried_input_is_the_writers_newest_input(world, product, monkeypatch, tmp_path, engine, carry_outcome):
    """BH-01: real sessions.next_generation creates carry:<id> beside the continuation."""
    from claude_headless import accounts as claude_accounts
    from engine.login import fillers as login_fillers
    from engine.state import resume_write_modules, sessions as state_sessions

    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(json.dumps({"claude_max_seats": 10, "claude_quota_seven_day": 0.9}), encoding="utf-8")
    monkeypatch.setattr(login_fillers, "DEFAULT_OC_CONFIG_PATH", cfg)
    monkeypatch.setattr(claude_accounts, "evaluate_admission_result", lambda *a, **k: {"admitted": True})

    store, room, original = world
    if engine == "antigravity":
        with store.write("neon_gate") as tx:
            tx.execute(
                "INSERT OR IGNORE INTO neon_gate (id, state, set_at, set_by, version) "
                "VALUES (1, 'open', '2026-12-15T00:00:00Z', 'cc-test-seed', 1)"
            )
    is_dan_case = carry_outcome == "dan_ends_empty"
    writer = "cc-carry-writer" if engine == "claude" else "agy-carry-writer"
    req_model = "anthropic/claude-opus-5-6" if engine == "claude" else "antigravity/gemini-4-neon"
    chunk = "dan" if is_dan_case else 0

    _session(store, writer, engine=engine)
    with store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET role='catch-up', generation=1, drained_generation=1, "
            "model=?, requested_model=?, cwd=?, effort='xhigh', covered_seq=1, boot_id='boot-1' WHERE id=?",
            (req_model, req_model, str(tmp_path), writer),
        )

    # Seed M1 passed on generation 1 (uncovered: passed_seq=2 > covered_seq=0) and a keyed continuation.
    m1_key = f"hold-manager-writer:{OP}:2:{chunk}:m1"
    cont_key = f"hold-manager-writer:{OP}:2:{chunk}:continue:0"
    with store.write("state") as tx:
        m1_row, _ = messages.send_message(
            tx, kind="steer", to=writer, key=m1_key, body="M1 prompt",
            attested_actor=True, act="scheduled_start", env={},
        )
        tx.execute(
            "UPDATE messages SET state='passed', passed_to=?, passed_seq=2, native_id='nat-m1', generation=1 WHERE id=?",
            (writer, m1_row["id"]),
        )
        cont_row, _ = messages.send_message(
            tx, kind="steer", to=writer, key=cont_key, body="Continuation prompt",
            attested_actor=True, act="mail", env={},
        )
        tx.execute(
            "UPDATE messages SET state='passed', passed_to=?, passed_seq=3, native_id='nat-cont', generation=2 WHERE id=?",
            (writer, cont_row["id"]),
        )

    # Run REAL sessions.next_generation so messages._carry_impl inserts carry:<m1_id>.
    with store.write(resume_write_modules()) as tx:
        resumed = state_sessions.next_generation(
            tx, session=writer, expected_generation=1,
            boot_id="boot-2", binding_sha256="bind-2",
            requested_model=req_model, effort="xhigh",
            preflight={"login": "acct-test", "login_dir": str(tmp_path / "acct"), "login_scope": "acct/org"}
            if engine == "claude" else None,
        )
    assert len(resumed["carries"]) == 1
    carry_id = resumed["carries"][0]["id"]
    assert resumed["carries"][0]["key"] == f"carry:{m1_row['id']}"
    with store.write("state") as tx:
        tx.execute(
            "UPDATE messages SET state='passed', passed_to=?, passed_seq=4, native_id='nat-carry', generation=2 WHERE id=?",
            (writer, carry_id),
        )

    # For the companion writer (whichever isn't under test), pre-complete it so run reaches completion cleanly.
    if is_dan_case:
        rec_m1 = _m1(store, product)
        rec_path = tmp_path / OP / "2" / "0" / "digest.md"
        rec_path.parent.mkdir(parents=True, exist_ok=True)
        rec_path.write_text(f"Digest for M-{original['id']}.\n", encoding="utf-8")
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (rec_m1["to"],))
    else:
        dan_m1 = _dan_m1(store)
        dan_path = tmp_path / OP / "2" / "dan" / "report.md"
        dan_path.parent.mkdir(parents=True, exist_ok=True)
        dan_path.write_text("**Dan report ready.**\n", encoding="utf-8")
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dan_m1["to"],))

    waited = []
    seen_mids = []

    class Watch:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def drain(self):
            pass

        def wait(self):
            waited.append("woke")
            if carry_outcome == "finishes":
                target_path = (tmp_path / OP / "2" / "0" / "digest.md")
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text(f"Finished on carried input for M-{original['id']}.\n", encoding="utf-8")
                with store.write("state") as tx:
                    tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=4 WHERE id=?", (writer,))

    monkeypatch.setattr(Room, "open_state_watch", lambda self: Watch())
    reader_name = "claude_input_turn" if engine == "claude" else "neon_input_turn"

    def fake_turn(self, mid):
        seen_mids.append(mid)
        if mid == cont_row["id"]:
            return {"ok": True, "data": {
                "message_id": mid, "session_id": writer, "native_id": "nat-cont",
                "generation": 2, "message_state": "passed",
                "state": "turn_ended", "source": "generation_drained",
                "outcome": "ended_without_reply", "replied_at": None, "error": None, "reason": None,
            }}
        assert mid == carry_id, f"expected carry M-{carry_id}, got M-{mid}"
        if carry_outcome == "finishes" and not waited:
            return {"ok": True, "data": {
                "message_id": mid, "session_id": writer, "native_id": "nat-carry",
                "generation": 2, "message_state": "passed",
                "state": "turn_open", "source": "claude_live" if engine == "claude" else "neon_live",
                "outcome": None, "replied_at": None, "error": None, "reason": None,
            }}
        return {"ok": True, "data": {
            "message_id": mid, "session_id": writer, "native_id": "nat-carry",
            "generation": 2, "message_state": "passed",
            "state": "turn_ended", "source": "generation_drained",
            "outcome": "ended_without_reply", "replied_at": None, "error": None, "reason": None,
        }}

    monkeypatch.setattr(Room, reader_name, fake_turn)
    result = product.run(
        store, env={}, scratch_root=tmp_path,
        start_writer=lambda *a, **k: pytest.fail("existing M1s must not relaunch"),
        live_input=lambda *a: {},
        capture_report=lambda text, op, parent: "[ap:RECBH01]",
    )
    assert seen_mids == [carry_id]
    # No second continuation is ever sent.
    cont_rows = [
        r for r in room.messages(sender=product.ACTOR)["items"]
        if ":continue:" in r["key"]
    ]
    assert len(cont_rows) == 1
    if carry_outcome == "finishes":
        assert waited == ["woke"]
        assert result["ok"] is True and result["code"] == 0
    elif carry_outcome == "record_ends_empty":
        assert result["ok"] is False and result["code"] == 2
        assert result["input"]["id"] == carry_id
    else:
        assert result["ok"] is True and result["code"] == 0
        assert result["dan_report"]["ok"] is False
        assert "continuation ended" in result["dan_report"]["reason"]


def test_dan_part_parses_and_lists(world, product, monkeypatch):
    store, room, _ = world
    assert product.parse_writer_key(f"hold-manager-writer:{OP}:2:dan:m1") == {
        "operation": OP, "revision": 2, "chunk": "dan", "phase": "m1", "covered_seq": None,
    }
    assert product.parse_writer_key(f"hold-manager-writer:{OP}:2:dan:continue:7") == {
        "operation": OP, "revision": 2, "chunk": "dan", "phase": "continue", "covered_seq": 7,
    }
    for bad in (
        f"hold-manager-writer:{OP}:2:DAN:m1",
        f"hold-manager-writer:{OP}:2:dan0:m1",
        f"hold-manager-writer:{OP}:2:other:m1",
        f"hold-manager-writer:{OP}:2:-1:m1",
        f"hold-manager-writer:{OP}:2:01:m1",
    ):
        assert product.parse_writer_key(bad) is None

    # Create dan first and chunks 1 and 0 after, then assert status orders 0, 1, 'dan' and calls claude_input_turn.
    dan_m1 = _dan_m1(store, engine="claude", writer="cc-dan-list")
    chunk1 = _m1(store, product, engine="antigravity", writer="agy-c1")
    with store.write("state") as tx:
        tx.execute("UPDATE messages SET key=? WHERE id=?", (f"hold-manager-writer:{OP}:2:1:m1", chunk1["id"]))
    chunk0 = _m1(store, product, engine="antigravity", writer="agy-c0")

    claude_seen = []
    monkeypatch.setattr(
        Room, "claude_input_turn",
        lambda self, mid: (
            claude_seen.append(mid) or
            {"ok": True, "data": {
                "message_id": mid, "session_id": "cc-dan-list", "native_id": f"native:{mid}",
                "generation": 1, "message_state": "passed",
                "state": "turn_open", "source": "claude_live",
                "outcome": None, "replied_at": None, "error": None, "reason": None,
            }}
        ),
    )
    monkeypatch.setattr(
        Room, "neon_input_turn",
        lambda self, mid: {"ok": True, "data": {
            "message_id": mid, "session_id": "agy-c0", "native_id": f"native:{mid}",
            "generation": 1, "message_state": "passed",
            "state": "turn_open", "source": "neon_live",
            "outcome": None, "replied_at": None, "error": None, "reason": None,
        }},
    )

    st = product.status(room, unit_reader=lambda: {"ok": True, "load_state": "loaded", "active_state": "inactive"})
    assert st["ok"] is True
    writers = st["data"]["writers"]["data"]
    assert [w["chunk"] for w in writers] == [0, 1, "dan"]
    assert writers[0]["m1"]["id"] == chunk0["id"]
    assert writers[2]["m1"]["id"] == dan_m1["id"]
    assert writers[2]["input_turn"]["data"]["source"] == "claude_live"
    assert claude_seen == [dan_m1["id"]]


def test_pre_publication_hold_and_catching_up_compatibility(tmp_path, monkeypatch, product):
    """Compatibility across publication: an earlier hold releases normally, and an already catching_up
    operation with chunk-0 M1 recovers chunk-0 and starts Dan's writer."""
    with Store.open(tmp_path / "compat.sqlite3", create=True) as store:
        for _, ensure in cutover.KEPT_SCHEMA_ENSURERS:
            ensure(store)
        _session(store, "ses-primary", primary=True)
        _set_socket(store, "ses-primary", PRIMARY_SOCKET)
        _session(store, "ses-sender")
        monkeypatch.setattr(identity, "attested_unit", lambda **k: ("job", "oc-catch-up"))

        # (a) Hold started before publication (plain existing away:1 control + held row), released after publication.
        _hold(store)
        original = _insert(store, "compat-held", body="Held overnight before rev 12 published.")
        _release(store)
        room = Room.over(store)

        # (b) Simulate an already catching_up release where pre-rev-12 code created chunk-0 M1 only.
        chunk0_m1 = _m1(store, product)
        (tmp_path / "run" / OP / "2" / "0").mkdir(parents=True, exist_ok=True)
        (tmp_path / "run" / OP / "2" / "0" / "digest.md").write_text("Pre-rev-12 chunk 0 digest.\n", encoding="utf-8")
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (chunk0_m1["to"],))

        started_keys = []

        def start(store_arg, room_arg, **kw):
            started_keys.append(kw["key"])
            assert kw["key"] == f"hold-manager-writer:{OP}:2:dan:m1"
            dan_m1 = _dan_m1(store_arg)
            dan_path = tmp_path / "run" / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Overnight hold released cleanly.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dan_m1["to"],))

        res = product.run(
            store, env={}, scratch_root=tmp_path / "run", start_writer=start,
            live_input=lambda *a: {}, capture_report=lambda text, op, parent: "[ap:RECCOMPAT]",
        )
        assert res["ok"] is True and res["code"] == 0
        # Chunk 0 was reused without restarting; Dan's writer was started once.
        assert started_keys == [f"hold-manager-writer:{OP}:2:dan:m1"]
        dan_msg = room.message_by_key(f"catch-up:{OP}:dan")["data"]
        assert dan_msg["body"].startswith("**Overnight hold released cleanly.**")
        msg = room.message_by_key(f"catch-up:{OP}")["data"]
        assert msg["body"] == "Full record of the held messages (1): [ap:RECCOMPAT]"
        assert _row(store, original["id"])["state"] == "waiting"


def _chunk_m1(store, chunk, *, revision=2, phase="m1", engine="antigravity", writer=None):
    writer = writer or f"agy-writer-{chunk}"
    if not Room.over(store).session(writer, live=False)["ok"]:
        _session(store, writer, engine=engine)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET role='catch-up' WHERE id=?", (writer,))
    key = f"hold-manager-writer:{OP}:{revision}:{chunk}:{phase}"
    with store.write("state") as tx:
        row, _ = messages.send_message(
            tx, kind="steer", to=writer, key=key, body=f"Write chunk {chunk}.",
            attested_actor=True, act="scheduled_start" if phase == "m1" else "mail", env={},
        )
        tx.execute(
            "UPDATE messages SET state='passed', passed_to=?, passed_seq=?, native_id=?, generation=? WHERE id=?",
            (writer, 2 if phase == "m1" else 3, f"native:{row['id']}",
             1 if engine in ("antigravity", "claude") else None, row["id"]),
        )
    return _row(store, row["id"])


@pytest.fixture
def three_part_world(tmp_path, monkeypatch, product):
    with Store.open(tmp_path / "multi.sqlite3", create=True) as store:
        for _, ensure in cutover.KEPT_SCHEMA_ENSURERS:
            ensure(store)
        _session(store, "ses-primary", primary=True)
        _set_socket(store, "ses-primary", PRIMARY_SOCKET)
        _session(store, "ses-sender")
        _hold(store)
        originals = [
            _insert(
                store, f"held-part-{idx}",
                body=f"Part {idx} literal <tag> &amp; body.\n" + (chr(ord("A") + idx) * 60_000),
            )
            for idx in range(3)
        ]
        _release(store)
        monkeypatch.setattr(identity, "attested_unit", lambda **k: ("job", "oc-catch-up"))
        room = Room.over(store)
        packet, _ = product.build_packet(room, OP)
        chunks = product.partition_packet(packet)
        assert len(chunks) == 3
        yield store, room, originals, packet, chunks


def test_multi_part_starts_every_writer_before_waiting_and_preserves_record(
    three_part_world, product, monkeypatch, tmp_path,
):
    store, room, originals, packet, chunks = three_part_world
    scratch = tmp_path / "run"
    expected_starts = [
        f"hold-manager-writer:{OP}:2:dan:m1",
        f"hold-manager-writer:{OP}:2:0:m1",
        f"hold-manager-writer:{OP}:2:1:m1",
        f"hold-manager-writer:{OP}:2:2:m1",
    ]
    digest_texts = [f"Digest for part {idx} covering M-{originals[idx]['id']}.\n" for idx in range(3)]
    dan_report_text = "**Nothing needs you right now.**\n\nAll three parts are filed.\n"
    live = {"reading_pages": {"program_phrases": "not_recorded", "doorbells": "not_recorded"}}

    events: list[tuple[str, object]] = []
    started_before_first_wait: list[str] | None = None
    m1_bodies: dict[str, str] = {}
    turn_checks: dict[int, int] = {}

    def start(store_arg, room_arg, **kw):
        key = kw["key"]
        events.append(("start", key))
        m1_bodies[key] = kw["body"]
        if key.endswith(":dan:m1"):
            _dan_m1(store_arg)
            return
        chunk = product.parse_writer_key(key)["chunk"]
        assert (scratch / OP / "2" / str(chunk) / "packet.json").is_file()
        _chunk_m1(store_arg, chunk)

    real_wait = product.wait_for_digest

    def tracked_wait(*args, **kw):
        nonlocal started_before_first_wait
        if started_before_first_wait is None:
            started_before_first_wait = [k for kind, k in events if kind == "start"]
            for idx in range(3):
                assert not (scratch / OP / "2" / str(idx) / "digest.md").exists()
            assert not (scratch / OP / "2" / "dan" / "report.md").exists()
        events.append(("wait", kw["chunk"]))
        return real_wait(*args, **kw)

    class Watch:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def drain(self):
            pass

        def wait(self):
            started = [k for kind, k in events if kind == "start"]
            if len(started) < len(expected_starts):
                # On sequential base, parts 1 and 2 have not started yet; leave digests absent
                # so the next turn check fails fast instead of blocking.
                return
            # Finish parts out of order (2, 1, 0) plus Dan to prove record order stays 0, 1, 2.
            for idx in (2, 1, 0):
                p = scratch / OP / "2" / str(idx) / "digest.md"
                p.write_text(digest_texts[idx], encoding="utf-8")
                with store.write("state") as tx:
                    tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (f"agy-writer-{idx}",))
            dan_path = scratch / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text(dan_report_text, encoding="utf-8")
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='cc-dan-writer'")

    def fake_neon_turn(self, mid):
        turn_checks[mid] = turn_checks.get(mid, 0) + 1
        if turn_checks[mid] == 1:
            return {"ok": True, "data": {
                "message_id": mid, "session_id": "agy-writer-0", "native_id": f"native:{mid}",
                "generation": 1, "message_state": "passed",
                "state": "turn_open", "source": "neon_live",
                "outcome": None, "replied_at": None, "error": None, "reason": None,
            }}
        return {"ok": True, "data": {
            "message_id": mid, "session_id": "agy-writer-0", "native_id": f"native:{mid}",
            "generation": 1, "message_state": "passed",
            "state": "not_known", "source": "neon_live",
            "outcome": None, "replied_at": None, "error": None,
            "reason": "later part writers were not started before waiting on part 0",
        }}

    monkeypatch.setattr(product, "wait_for_digest", tracked_wait)
    monkeypatch.setattr(Room, "open_state_watch", lambda self: Watch())
    monkeypatch.setattr(Room, "neon_input_turn", fake_neon_turn)
    monkeypatch.setattr(
        Room, "claude_input_turn",
        lambda self, mid: {"ok": True, "data": {
            "message_id": mid, "session_id": "cc-dan-writer", "native_id": f"native:{mid}",
            "generation": 1, "message_state": "passed",
            "state": "turn_open", "source": "claude_live",
            "outcome": None, "replied_at": None, "error": None, "reason": None,
        }},
    )

    _, manifest = product.build_packet(room, OP)
    raw_packet = product.canonical(packet)
    expected_record = (
        "# Manager Mail catch-up\n\n"
        + "\n\n".join(digest_texts)
        + "\n\n## Complete manifest and chunk hashes\n\n```json\n"
        + product.canonical({"manifest": manifest, "chunks": [
            {
                "chunk": idx,
                "packet_hash": product._hash(product.canonical(chunks[idx])),
                "digest_hash": product._hash(digest_texts[idx].encode("utf-8")),
            }
            for idx in range(3)
        ]}).decode("utf-8")
        + "```\n\n## Immutable verbatim packet\n\n"
        + f"SHA-256: {product._hash(raw_packet)}\n\n```json\n" + raw_packet.decode("utf-8")
        + "```\n\n## Live inputs and bypass outcomes\n\n```json\n"
        + product.canonical({"live": live, "bypass": []}).decode("utf-8") + "```\n"
    )

    captured = []
    result = product.run(
        store, env={}, scratch_root=scratch, start_writer=start,
        live_input=lambda *a: live,
        capture_report=lambda text, op, parent: captured.append(text) or "[ap:RECMULTI]",
    )

    assert started_before_first_wait == expected_starts
    assert events == [("start", k) for k in expected_starts] + [
        ("wait", "dan"), ("wait", 0), ("wait", 1), ("wait", 2),
    ]
    assert result["ok"] is True and result["code"] == 0
    assert result["dan_report"] == {"ok": True, "sha256": product._hash(dan_report_text.encode("utf-8"))}
    assert len(captured) == 1 and captured[0] == expected_record
    for idx in range(3):
        key = f"hold-manager-writer:{OP}:2:{idx}:m1"
        assert f"Chunk: {idx} of 3" in m1_bodies[key]
        assert f"Packet SHA-256: {product._hash(product.canonical(chunks[idx]))}" in m1_bodies[key]
    dan_msg = room.message_by_key(f"catch-up:{OP}:dan")["data"]
    assert dan_msg["body"].startswith(dan_report_text)
    msg = room.message_by_key(f"catch-up:{OP}")["data"]
    assert msg["ref"] == "[ap:RECMULTI]"
    assert msg["body"] == "Full record of the held messages (3): [ap:RECMULTI]"
    assert not (scratch / OP / "2").exists()
    assert all(_row(store, orig["id"])["state"] == "waiting" for orig in originals)


def test_multi_part_recovery_reuses_all_keyed_m1s_without_duplicate_writers(
    three_part_world, product, monkeypatch, tmp_path,
):
    store, room, originals, _, _ = three_part_world
    scratch = tmp_path / "recover"
    run1_started = []

    def start_run1(store_arg, room_arg, **kw):
        key = kw["key"]
        run1_started.append(key)
        if key.endswith(":dan:m1"):
            _dan_m1(store_arg)
            dan_path = scratch / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Recovered Dan report.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='cc-dan-writer'")
        else:
            _chunk_m1(store_arg, product.parse_writer_key(key)["chunk"])

    # Run 1 starts every writer, sends Dan's report, then stops transiently before digests arrive.
    monkeypatch.setattr(
        Room, "neon_input_turn",
        lambda self, mid: {"ok": True, "data": {
            "message_id": mid, "session_id": "agy-writer-0", "native_id": f"native:{mid}",
            "generation": 1, "message_state": "passed",
            "state": "not_known", "source": "neon_live",
            "outcome": None, "replied_at": None, "error": None,
            "reason": "stopped after starting all writers",
        }},
    )
    first = product.run(
        store, env={}, scratch_root=scratch, start_writer=start_run1,
        live_input=lambda *a: {},
        capture_report=lambda *a: pytest.fail("run 1 must not capture"),
    )
    assert first["ok"] is False and first["code"] == 1
    assert run1_started == [
        f"hold-manager-writer:{OP}:2:dan:m1",
        f"hold-manager-writer:{OP}:2:0:m1",
        f"hold-manager-writer:{OP}:2:1:m1",
        f"hold-manager-writer:{OP}:2:2:m1",
    ]
    assert room.message_by_key(f"catch-up:{OP}:dan")["ok"] is True
    assert room.message_by_key(f"catch-up:{OP}")["code"] == "not_found"
    m1_ids_before = {
        k: room.message_by_key(k)["data"]["id"] for k in run1_started
    }

    # Every record writer finishes before run 2 of the same revision runs.
    for idx in range(3):
        (scratch / OP / "2" / str(idx) / "digest.md").write_text(
            f"Recovered digest {idx} for M-{originals[idx]['id']}.\n", encoding="utf-8",
        )
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (f"agy-writer-{idx}",))

    captured = []
    second = product.run(
        store, env={}, scratch_root=scratch,
        start_writer=lambda *a, **k: pytest.fail(f"recovery must not start a second writer: {k.get('key')}"),
        live_input=lambda *a: {},
        capture_report=lambda text, op, parent: captured.append(text) or "[ap:RECRECOV]",
    )
    assert second["ok"] is True and second["code"] == 0
    assert len(captured) == 1
    assert captured[0].index("Recovered digest 0") < captured[0].index("Recovered digest 1") < captured[0].index("Recovered digest 2")
    actor_rows = room.messages(sender=product.ACTOR)["items"]
    assert {r["key"]: r["id"] for r in actor_rows if r["key"].startswith("hold-manager-writer:")} == m1_ids_before
    assert room.message_by_key(f"catch-up:{OP}")["data"]["ref"] == "[ap:RECRECOV]"


def test_multi_part_refusal_part_way_exits_transient_and_reuses_started_writers(
    three_part_world, product, monkeypatch, tmp_path,
):
    import oc_backend
    import oc_seat
    import oc_seat_posture
    from types import SimpleNamespace

    store, room, originals, _, _ = three_part_world
    scratch = tmp_path / "refusal"

    monkeypatch.setattr(oc_seat, "prepare_launch_inputs", lambda *a, **k: {"requested_model": k["model"]})
    monkeypatch.setattr(
        oc_seat_posture, "choose_seat",
        lambda **kw: SimpleNamespace(agent=kw["agent"], model=kw["model"], variant="xhigh", ladder=None, rung=None),
    )

    refused_engines = []

    def refuse_all_models(**kw):
        refused_engines.append(kw["engine"])
        if kw["engine"] == "antigravity":
            raise oc_backend.SeatError("Neon gate closed", oc_backend.EXIT_ERROR, code="neon_gate_closed")
        raise oc_backend.SeatError("OpenCode pool capped", oc_backend.EXIT_ERROR, code="pool_at_limit")

    monkeypatch.setattr(oc_seat, "dispatch_two_tx", refuse_all_models)

    run1_started = []
    wait_calls = []
    real_wait = product.wait_for_digest

    def tracked_wait(*args, **kw):
        wait_calls.append(kw["chunk"])
        return real_wait(*args, **kw)

    monkeypatch.setattr(product, "wait_for_digest", tracked_wait)
    monkeypatch.setattr(
        Room, "neon_input_turn",
        lambda self, mid: {"ok": True, "data": {
            "message_id": mid, "session_id": "agy-writer-0", "native_id": f"native:{mid}",
            "generation": 1, "message_state": "passed",
            "state": "not_known", "source": "neon_live",
            "outcome": None, "replied_at": None, "error": None,
            "reason": "waited on part 0 before part 2 refusal",
        }},
    )

    def start_run1(store_arg, room_arg, **kw):
        key = kw["key"]
        run1_started.append(key)
        if key.endswith(":2:m1"):
            product.launch_writer(store_arg, room_arg, **kw)
            return
        if key.endswith(":dan:m1"):
            _dan_m1(store_arg)
            dan_path = scratch / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Dan report sent before part 2 retry.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='cc-dan-writer'")
            return
        _chunk_m1(store_arg, product.parse_writer_key(key)["chunk"])

    first = product.run(
        store, env={}, scratch_root=scratch, start_writer=start_run1,
        live_input=lambda *a: {},
        capture_report=lambda *a: pytest.fail("run 1 must not capture after part 2 refusal"),
    )
    # Rev 13: Dan's half settles and sends before run exits 1 with the part 2 refusal.
    assert wait_calls == ["dan"]
    assert first["ok"] is False and first["code"] == 1
    assert first["error_type"] == "StateRefused"
    assert "Neon gate closed" in first["reason"] and "OpenCode pool capped" in first["reason"]
    assert refused_engines == ["antigravity", "opencode"]
    assert run1_started == [
        f"hold-manager-writer:{OP}:2:dan:m1",
        f"hold-manager-writer:{OP}:2:0:m1",
        f"hold-manager-writer:{OP}:2:1:m1",
        f"hold-manager-writer:{OP}:2:2:m1",
    ]
    assert room.message_by_key(f"catch-up:{OP}:dan")["ok"] is True
    for existing_key in run1_started[:3]:
        assert room.message_by_key(existing_key)["ok"] is True
    assert room.message_by_key(f"hold-manager-writer:{OP}:2:2:m1")["code"] == "not_found"
    assert room.message_by_key(f"catch-up:{OP}")["code"] == "not_found"
    reused_ids = {k: room.message_by_key(k)["data"]["id"] for k in run1_started[:3]}

    # Five minutes later, parts 0 and 1 have finished; run 2 reuses them, skips Dan (already sent), and starts only part 2.
    for idx in (0, 1):
        (scratch / OP / "2" / str(idx) / "digest.md").write_text(
            f"Digest {idx} for M-{originals[idx]['id']}.\n", encoding="utf-8",
        )
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (f"agy-writer-{idx}",))

    run2_started = []

    def start_run2(store_arg, room_arg, **kw):
        key = kw["key"]
        run2_started.append(key)
        assert key == f"hold-manager-writer:{OP}:2:2:m1"
        _chunk_m1(store_arg, 2)
        (scratch / OP / "2" / "2" / "digest.md").write_text(
            f"Digest 2 for M-{originals[2]['id']}.\n", encoding="utf-8",
        )
        with store_arg.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='agy-writer-2'")

    captured = []
    second = product.run(
        store, env={}, scratch_root=scratch, start_writer=start_run2,
        live_input=lambda *a: {},
        capture_report=lambda text, op, parent: captured.append(text) or "[ap:RECRETRY]",
    )
    assert second["ok"] is True and second["code"] == 0
    assert run2_started == [f"hold-manager-writer:{OP}:2:2:m1"]
    assert wait_calls == ["dan", 0, 1, 2]
    for existing_key, mid in reused_ids.items():
        assert room.message_by_key(existing_key)["data"]["id"] == mid
    assert len(captured) == 1
    assert captured[0].index("Digest 0") < captured[0].index("Digest 1") < captured[0].index("Digest 2")
    assert room.message_by_key(f"catch-up:{OP}")["data"]["ref"] == "[ap:RECRETRY]"


def test_multi_part_one_partial_exits_terminal_without_touching_other_writers(
    three_part_world, product, tmp_path,
):
    store, room, originals, _, _ = three_part_world
    scratch = tmp_path / "partial"
    started = []

    def start(store_arg, room_arg, **kw):
        key = kw["key"]
        started.append(key)
        if key.endswith(":dan:m1"):
            dm1 = _dan_m1(store_arg)
            dan_path = scratch / OP / "2" / "dan" / "report.md"
            dan_path.parent.mkdir(parents=True, exist_ok=True)
            dan_path.write_text("**Dan report ready before part 1 fails.**\n", encoding="utf-8")
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (dm1["to"],))
            return
        chunk = product.parse_writer_key(key)["chunk"]
        m1 = _chunk_m1(store_arg, chunk)
        if chunk == 0:
            (scratch / OP / "2" / "0" / "digest.md").write_text(
                f"Digest 0 for M-{originals[0]['id']}.\n", encoding="utf-8",
            )
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id=?", (m1["to"],))
        elif chunk == 1:
            with store_arg.write("state") as tx:
                tx.execute(
                    "UPDATE messages SET state='returned', returned_why='session_deleted' WHERE id=?",
                    (m1["id"],),
                )
        else:
            with store_arg.write("state") as tx:
                tx.execute("UPDATE sessions SET live_state='running' WHERE id=?", (m1["to"],))

    result = product.run(
        store, env={}, scratch_root=scratch, start_writer=start,
        live_input=lambda *a: {},
        capture_report=lambda *a: pytest.fail("terminal PARTIAL on part 1 must never capture"),
    )
    assert started == [
        f"hold-manager-writer:{OP}:2:dan:m1",
        f"hold-manager-writer:{OP}:2:0:m1",
        f"hold-manager-writer:{OP}:2:1:m1",
        f"hold-manager-writer:{OP}:2:2:m1",
    ]
    assert result["ok"] is False and result["code"] == 2
    assert result["reason"] == "writer input cannot complete"
    assert room.message_by_key(f"catch-up:{OP}:dan")["ok"] is True
    assert room.message_by_key(f"catch-up:{OP}")["code"] == "not_found"
    assert all(_row(store, orig["id"])["state"] == "waiting" for orig in originals)
    # Other writer (part 2) stays running untouched; no stop, cancel, close or cleanup is sent.
    sess = room.session("agy-writer-2", live=False)["data"]
    assert sess["live_state"] == "running"
    assert sess["stop_kind"] is None
    assert sess["explicit_closed"] is None
    actor_keys = [r["key"] for r in room.messages(sender=product.ACTOR)["items"] if r["key"].startswith("hold-manager-writer:")]
    assert sorted(actor_keys) == sorted(started)
    reconcile = product.reconcile_catch_up(
        store, room=room,
        unit_reader=lambda: {"ok": True, "load_state": "loaded", "active_state": "failed", "sub_state": "failed"},
        launch_unit=lambda cmd: pytest.fail("failed unit with chunk-0 M1 waits for explicit Retry"),
    )
    assert reconcile["ok"] is True and reconcile["action"] == "none"


