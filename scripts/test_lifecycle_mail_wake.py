"""Locked lifecycle rev 3, L1 proofs: P1, P2, P4a/b, P7, P9c and P11b.

Every managed transition uses production Core, Room and Mail with private stores.
The native RPC bridge replaces process creation, not generation, carry, cause or
recovery SQL. Only unrelated F1 resource admission is a named extension double;
the F5 gate is the real gate, wrapped to observe ordinary versus crash wakes.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
from datetime import datetime
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from claude_headless import host as host_mod
import engine.state as state
from engine import identity
from engine.msg.store import Mail, _ReadOnlyTxView
from engine.msg import worker
from engine.operations import store as operations
from engine.room import Room
from engine.state import cutover, messages, process, schema, sessions
from engine.store import Store
from engine.supervision import hooks as supervision_hooks


BOOT = "private-lifecycle-boot"
MANAGER = "ses_lifecycle_primary"
MANAGER_ENV = {"OPENCODE_SESSION_ID": MANAGER}
MODELS = {
    "claude": "anthropic/claude-opus-4-6",
    "antigravity": "antigravity/gemini-4-neon",
    "opencode": "openai/gpt-6.1-sol",
}
CATALOG = {
    "models": {
        model: {"family": engine, "provider": model.split("/")[0]}
        for engine, model in MODELS.items()
    },
    "ladders": {},
}
WITNESS = {"pid": 771, "pid_start": 88, "boot_id": BOOT}


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _line(frame):
    return (json.dumps(frame) + "\n").encode("utf-8")


def _row(store, sid):
    return dict(store.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0])


def _message(store, mid):
    return dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0])


def _seed(store, sid, *, engine="claude", role="worker", seat=None, stopped=False):
    """Seed recorded starting facts only; acts under test use production writers."""
    native = engine != "opencode"
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, model, requested_model, generation, "
            "pid, pid_start, boot_id, binding_sha256, run_dir, cwd, effort, "
            "seat, seat_number, holds_seat, covered_seq, close_on_done, program_kind, "
            "started_at, live_state, last_activity_at, stop_act_generation, drained_generation) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '/private/run', '/private', 'high', "
            "?, ?, ?, 0, 0, 'freestanding', 1, ?, 1, ?, ?)",
            (
                sid, engine, role, MODELS[engine], MODELS[engine],
                1 if native else None, 9001 if native else None,
                22 if native else None, BOOT if native else None,
                _hash(sid) if native else None, seat, 1 if seat else None, int(bool(seat)),
                "stopped" if stopped else "running",
                1 if stopped and native else None, 1 if native else None,
            ),
        )
    return (
        {"CC_CONTEXT_EXECUTION_ID": sid, "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": sid}
        if engine == "claude" else
        {"AGY_CONTEXT_EXECUTION_ID": sid, "AGY_CONTEXT_GENERATION": "1", "AGY_CONTEXT_BINDING": sid}
        if engine == "antigravity" else {"OPENCODE_SESSION_ID": sid}
    )


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Private union store, real F5, private process witnesses and job attestation."""
    x20 = []
    module = ModuleType("_test_lifecycle_resource_admission")
    module.build_f1 = lambda ctx: {"X1": lambda tx, **kwargs: None}

    def build_f5(ctx):
        fillers = supervision_hooks.build_f5_fillers(ctx)
        real_gate = fillers["X20"]

        def observed_gate(tx, **kwargs):
            x20.append(dict(kwargs))
            return real_gate(tx, **kwargs)

        fillers["X20"] = observed_gate
        return fillers

    module.build_f5 = build_f5
    monkeypatch.setitem(sys.modules, module.__name__, module)
    text = (Path(__file__).resolve().parent.parent / "config/field_ownership.toml").read_text()
    text = text.replace(
        'factory = "engine.login.fillers:build_fillers"',
        'factory = "_test_lifecycle_resource_admission:build_f1"',
    ).replace(
        'interfaces = ["X1", "X3", "X4", "X13", "X15"]', 'interfaces = ["X1"]',
    ).replace(
        'factory = "engine.supervision.hooks:build_f5_fillers"',
        'factory = "_test_lifecycle_resource_admission:build_f5"',
    )
    config = tmp_path / "ownership.toml"
    config.write_text(text)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", config)
    cgroup = tmp_path / "self_cgroup"
    cgroup.write_text("0::/system.slice/oc-session-recover.service\n")
    namespace = tmp_path / "cgroup_namespace"
    namespace.symlink_to(identity.INIT_CGROUP_NS)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cgroup)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", namespace)
    for name in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    proc = tmp_path / "proc"
    proc.mkdir()
    boot = tmp_path / "boot_id"
    boot.write_text(BOOT + "\n")
    monkeypatch.setattr(process, "PROC", proc)
    monkeypatch.setattr(process, "BOOT_ID_PATH", boot)
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    for _, ensure in cutover.KEPT_SCHEMA_ENSURERS:
        ensure(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', '2026-12-21T00:00:00Z', 'private-test', 1)"
        )
    _seed(store, MANAGER, engine="opencode", role="manager", seat="role:primary")
    projection_host = host_mod.Host(
        root=tmp_path / "projection-host", socket_path=tmp_path / "projection.sock",
        engine_store=store,
    )
    try:
        yield SimpleNamespace(
            store=store, room=Room(store), proc=proc, boot=boot,
            tmp=tmp_path, x20=x20, monkeypatch=monkeypatch, projection_host=projection_host,
        )
    finally:
        projection_host.antigravity._hook_executor.shutdown(wait=True)
        projection_host.close_stores()
        store.close()


def _send(world, sid, *, key="private-steer", kind="steer"):
    row, _ = Mail(world.store).send(
        key=key, kind=kind, to=sid, body="Take the next input.",
        env=MANAGER_ENV, now=100.0,
    )
    return int(row["id"])


def _live(world, sid):
    """Install a private I-9 witness, standing in for native process creation."""
    pid_dir = world.proc / "9001"
    pid_dir.mkdir(exist_ok=True)
    (pid_dir / "stat").write_text("9001 (private worker) S " + "0 " * 18 + "22\n")
    with world.store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET pid = 9001, pid_start = 22, boot_id = ?, model = requested_model "
            "WHERE id = ?", (BOOT, sid),
        )


class _StopHost:
    def __init__(self, world, status="already_absent"):
        self.world = world
        self.status = status
        self.calls = []

    def call(self, method, **kwargs):
        sid = kwargs["session_id"]
        assert _row(self.world.store, sid)["live_state"] == "stopped"
        self.calls.append((method, kwargs))
        return {"status": self.status, "generation": kwargs["generation"]}


class _ResumeRPC:
    """Native effect adapter; the generation and recovery owners are not doubled."""
    def __init__(self, world):
        self.world = world
        self.calls = []

    def request(self, method, **kwargs):
        if method == "health":
            return {"input_not_known": []}
        sid = kwargs["execution_id"]
        self.calls.append((method, dict(kwargs)))
        assert kwargs.get("recovery") is True
        try:
            with self.world.store.write(state.resume_write_modules()) as tx:
                result = sessions.next_generation(
                    tx, session=sid, expected_generation=kwargs["expect_generation"],
                    boot_id=BOOT, binding_sha256=_hash(sid),
                    attested_peer="job:oc-session-recover", now=200.0,
                )
        except state.StateRefused as exc:
            from claude_headless.client import HostError
            raise HostError(exc.message, code=exc.code) from None
        _live(self.world, sid)
        return {"execution_id": sid, "generation": result["generation"]}


def _recover(world, rpc):
    import oc_session_recover
    output = io.StringIO()
    code, results = oc_session_recover.run_once(
        store=world.store, client=rpc, proc=world.proc, boot_id_path=world.boot,
        env={}, out=output,
    )
    assert code == 0, output.getvalue()
    return results


def _pass(world, mid, *, opencode_status=200):
    calls = []

    def prompt(sid, text, **kwargs):
        assert _row(world.store, sid)["live_state"] == "running"
        calls.append((sid, text, kwargs))
        return opencode_status, {"id": "private-native-input"}

    def native(engine, payload):
        calls.append((engine, payload))
        return {"status": "written"}

    result = worker.pass_one(
        world.store, mid, halt_lock_path=world.tmp / "absent-halt.lock",
        opencode_prompt=prompt, host_send=native,
        read_proc=lambda *args, **kwargs: "alive",
        capture_self_witness=lambda *args, **kwargs: dict(WITNESS),
        boot_id_path=world.boot, catalog=CATALOG, clock=lambda: 300.0,
    )
    return result, calls


@pytest.mark.parametrize("engine,sid", [
    ("claude", "cc-stopped"), ("antigravity", "agy-stopped"), ("opencode", "ses_stopped"),
])
def test_p1_stop_then_direct_steer_wakes_and_delivers(world, engine, sid):
    import oc_seat
    _seed(world.store, sid, engine=engine)
    interrupts = []
    world.monkeypatch.setattr(
        oc_seat.oc_client, "oc_interrupt",
        lambda target: interrupts.append(target) or (200, {"interrupted": True}),
    )
    oc_seat.stop_session(sid, store=world.store, host=_StopHost(world), env=MANAGER_ENV)
    mid = _send(world, sid)
    with world.store.read_snapshot() as tx:
        disposition = worker.inspect_recipient(_ReadOnlyTxView(tx), sid, boot_id_path=world.boot)
    assert disposition["disposition"] == ("deliverable" if engine == "opencode" else "stopped")
    if engine != "opencode":
        assert disposition["deliverable_now"] is False and disposition["action_needed"] == "wake"
        rpc = _ResumeRPC(world)
        assert any(row["status"] == "resumed" for row in _recover(world, rpc))
        assert len(rpc.calls) == 1
        assert _row(world.store, sid)["generation"] == 2
        assert world.x20 == [], "An ordinary wake must not call the crash gate."
        assert world.store.read("SELECT * FROM recovered_generations WHERE session = ?", (sid,)) == []
    result, calls = _pass(world, mid)
    assert result["claimed"] is True and result["outcome"] == "passed"
    assert len(calls) == 1
    assert _message(world.store, mid)["state"] == "passed"
    assert _message(world.store, mid)["returned_why"] is None
    assert _row(world.store, sid)["live_state"] == "running"
    assert _row(world.store, sid)["last_activity_at"] == 300.0


def test_p1_migrated_flag_closed_claude_takes_a_direct_steer(world):
    """Use the kept carrier schema, not a hand-made approximation of the backfill."""
    path = world.tmp / "floor13.sqlite3"
    with Store.open(path, create=True) as legacy:
        legacy.schema("state", schema.STATE_SCHEMA[:13], min_reader_version=13, min_writer_version=13)
        with legacy.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, model, requested_model, generation, "
                "binding_sha256, run_dir, cwd, effort, holds_seat, covered_seq, close_on_done, "
                "program_kind, started_at, close_requested_at, drained_generation, boot_id, pid, pid_start) "
                "VALUES ('cc-migrated', 'claude', 'worker', ?, ?, 1, ?, '/private/run', '/private', "
                "'high', 0, 0, 0, 'freestanding', 1, 10, 1, ?, 9001, 22)",
                (MODELS["claude"], MODELS["claude"], _hash("cc-migrated"), BOOT),
            )
        for _, ensure in cutover.KEPT_SCHEMA_ENSURERS:
            ensure(legacy)
        _seed(legacy, MANAGER, engine="opencode", role="manager", seat="role:primary")
        migrated = SimpleNamespace(**{**vars(world), "store": legacy, "room": Room(legacy)})
        assert _row(legacy, "cc-migrated")["live_state"] == "stopped"
        mid = _send(migrated, "cc-migrated")
        rpc = _ResumeRPC(migrated)
        _recover(migrated, rpc)
        assert _row(legacy, "cc-migrated")["generation"] == 2
        assert migrated.x20 == []
        assert _pass(migrated, mid)[0]["outcome"] == "passed"


@pytest.mark.parametrize("engine,sid", [
    ("claude", "cc-twice"), ("antigravity", "agy-twice"), ("opencode", "ses_twice"),
])
def test_p2_stop_is_idempotent_and_always_calls_the_engine(world, capsys, engine, sid):
    import oc_seat
    _seed(world.store, sid, engine=engine)
    host = _StopHost(world)
    interrupts = []
    world.monkeypatch.setattr(
        oc_seat.oc_client, "oc_interrupt",
        lambda target: interrupts.append(target) or (200, {"interrupted": True}),
    )
    first = oc_seat.stop_session(sid, store=world.store, host=host, env=MANAGER_ENV)
    before = _row(world.store, sid)
    second = oc_seat.stop_session(sid, store=world.store, host=host, env=MANAGER_ENV)
    assert first["changed"] is True and second["changed"] is False
    assert second["status"] == "already_stopped"
    assert first["status"] == "stopped"
    assert first["stop_result"] == (
        (200, {"interrupted": True}) if engine == "opencode" else {"status": "already_absent", "generation": 1}
    )
    assert second["stop_result"] == first["stop_result"]
    assert "desk_item" not in first and "desk_item" not in second
    assert _row(world.store, sid) == before
    assert len(interrupts if engine == "opencode" else host.calls) == 2
    assert not capsys.readouterr().err


def test_p2_unsettled_stop_commits_and_files_one_desk_ask_without_a_retry(world):
    import oc_seat
    _seed(world.store, "cc-stuck")
    host = _StopHost(world, status="close_stuck")
    for _ in range(2):
        result = oc_seat.stop_session("cc-stuck", store=world.store, host=host, env=MANAGER_ENV)
        assert result["status"] in ("stopped", "already_stopped")
        assert result["stop_result"] == {"status": "close_stuck", "generation": 1}
        assert result["desk_item"] == "lifecycle-unsettled:cc-stuck:1:stop_close_stuck"
    assert len(host.calls) == 2, "Each stop act calls the engine once, without a retry loop."
    assert _row(world.store, "cc-stuck")["live_state"] == "stopped"
    rows = world.store.read(
        'SELECT key, kind, sender, "to" FROM messages WHERE key = ?',
        ("lifecycle-unsettled:cc-stuck:1:stop_close_stuck",),
    )
    assert [tuple(row) for row in rows] == [
        ("lifecycle-unsettled:cc-stuck:1:stop_close_stuck", "ask", MANAGER, "role:desk"),
    ]


def test_p2_unknown_process_does_not_restore_the_old_stop_refusal(world):
    import oc_seat
    _seed(world.store, "cc-unknown")
    with world.store.write("state") as tx:
        tx.execute("UPDATE sessions SET boot_id = NULL WHERE id = 'cc-unknown'")
    host = _StopHost(world, status="not_known")
    oc_seat.stop_session("cc-unknown", store=world.store, host=host, env=MANAGER_ENV)
    assert len(host.calls) == 1
    assert _row(world.store, "cc-unknown")["live_state"] == "stopped"
    rows = world.store.read(
        'SELECT kind, "to" FROM messages WHERE key = ?',
        ("lifecycle-unsettled:cc-unknown:1:stop_not_known",),
    )
    assert [tuple(row) for row in rows] == [("ask", "role:desk")]


def test_p4a_act_stopped_owed_work_alone_does_not_wake(world):
    _seed(world.store, "cc-owing", stopped=True)
    with world.store.write("state") as tx:
        row, _ = messages.insert_message(
            tx, key="private-owed", kind="steer", sender=MANAGER, to="cc-owing",
            body="Previously delivered work.", delivery="steer", wake="now", now=100.0,
        )
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = 'cc-owing', generation = 1, "
            "passed_seq = 1, passed_at = 100 WHERE id = ?", (row["id"],),
        )
    rpc = _ResumeRPC(world)
    _recover(world, rpc)
    assert rpc.calls == [] and world.x20 == []
    assert _row(world.store, "cc-owing")["generation"] == 1


def test_p4b_crash_recovers_once_then_files_one_crash_loop_desk_notice(world):
    _seed(world.store, "cc-crash")
    with world.store.write("supervision") as tx:
        tx.execute(
            "INSERT INTO session_supervision (session, deadline_n, auto_resume_on_mail) VALUES ('cc-crash', 0, 1)"
        )
    _send(world, "cc-crash")
    rpc = _ResumeRPC(world)
    _recover(world, rpc)
    assert len(rpc.calls) == 1 and len(world.x20) == 1
    assert _row(world.store, "cc-crash")["generation"] == 2
    assert len(world.store.read(
        "SELECT * FROM recovered_generations WHERE session = 'cc-crash' AND generation = 2",
    )) == 1
    (world.proc / "9001/stat").unlink()
    with world.store.write("state") as tx:
        tx.execute("UPDATE sessions SET drained_generation = 2, model = requested_model WHERE id = 'cc-crash'")
    _recover(world, rpc)
    _recover(world, rpc)
    assert _row(world.store, "cc-crash")["generation"] == 2
    rows = world.store.read(
        'SELECT key, kind, sender, "to" FROM messages WHERE key = ?',
        ("lifecycle-unsettled:cc-crash:2:crash_loop",),
    )
    assert [tuple(row) for row in rows] == [
        ("lifecycle-unsettled:cc-crash:2:crash_loop", "notice", "job:oc-session-recover", "role:desk"),
    ]


@pytest.mark.parametrize("purge_state", ["pending", "planned", "deleting", "purged"])
def test_p9c_only_purged_mail_returns_session_deleted(world, purge_state):
    _seed(world.store, "cc-deletion", stopped=True)
    with world.store.write("purge") as tx:
        tx.execute(
            "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, plan_notice_key, members_json) "
            "VALUES ('cc-deletion', 'claude', 'private-native', ?, 0, 'private-plan', '[]')", (purge_state,),
        )
    mid = _send(world, "cc-deletion")
    result = Mail(world.store).step(
        now=150.0, halt_lock_path=world.tmp / "absent-halt.lock",
        launch_unit=lambda argv: SimpleNamespace(returncode=0),
        boot_id_path=world.boot, catalog=CATALOG,
    )
    assert result["errors"] == []
    if purge_state != "purged":
        assert _message(world.store, mid)["state"] == "waiting"
        assert _message(world.store, mid)["returned_why"] is None
        assert _row(world.store, "cc-deletion")["generation"] == 1
    else:
        assert _message(world.store, mid)["returned_why"] == "session_deleted"
        assert _message(world.store, mid)["state"] == "returned"
        notices = world.store.read(
            'SELECT key, "to" FROM messages WHERE key = ?',
            (f"session-deleted:{mid}:role:primary",),
        )
        assert [tuple(row) for row in notices] == [(f"session-deleted:{mid}:role:primary", "role:primary")]
        rpc = _ResumeRPC(world)
        _recover(world, rpc)
        assert rpc.calls == []


def test_p9c_opencode_404_returns_deleted_and_not_closed(world):
    _seed(world.store, "ses_native_deleted", engine="opencode", stopped=True)
    mid = _send(world, "ses_native_deleted")
    _, calls = _pass(world, mid, opencode_status=404)
    assert len(calls) == 1
    row = _message(world.store, mid)
    assert row["state"] == "returned" and row["returned_why"] == "session_deleted"
    notices = world.store.read(
        'SELECT key, "to" FROM messages WHERE key = ?',
        (f"session-deleted:{mid}:role:primary",),
    )
    assert [tuple(row) for row in notices] == [(f"session-deleted:{mid}:role:primary", "role:primary")]


@pytest.mark.parametrize("engine,sid", [
    ("claude", "cc-inbox"), ("antigravity", "agy-inbox"), ("opencode", "ses_inbox"),
])
@pytest.mark.parametrize("live_state", ["running", "stopped"])
def test_p11b_stand_down_holds_seat_mail_before_either_engine_branch(world, engine, sid, live_state):
    _seed(world.store, sid, engine=engine, role="standing", seat="role:inbox")
    operations.stand_down_standing_seat(
        world.store, seat="role:inbox", expected_holder=sid,
        env=MANAGER_ENV, now=50.0,
    )
    # Reconciliation may report a live holder; the Operations fact still owns seat mail.
    with world.store.write("state") as tx:
        tx.execute("UPDATE sessions SET live_state = ? WHERE id = ?", (live_state, sid))
    _send(world, "role:inbox", key="private-seat-ask", kind="ask")
    with world.store.read_snapshot() as tx:
        answer = worker.inspect_recipient(
            _ReadOnlyTxView(tx), "role:inbox", read_proc=lambda *args, **kwargs: "alive", boot_id_path=world.boot,
        )
    assert answer["disposition"] == "stood_down" and answer["deliverable_now"] is False
    rpc = _ResumeRPC(world)
    _recover(world, rpc)
    assert rpc.calls == []
    if engine != "opencode":
        with world.store.write("state") as tx:
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = ?", (sid,))
        _send(world, sid, key="private-direct-steer")
        _recover(world, rpc)
        assert len(rpc.calls) == 1 and _row(world.store, sid)["generation"] == 2
        assert world.x20 == [], "A direct steer wakes the stood-down holder ordinarily."


def _projector(world, *, neon=False):
    from claude_headless import antigravity, host as host_mod
    sid = "agy-projector" if neon else "cc-projector"
    _seed(world.store, sid, engine="antigravity" if neon else "claude")
    spool = world.tmp / f"{sid}.bin"
    spool.touch()
    with world.store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET spool = ?, read_offset = 0, drained_generation = NULL WHERE id = ?",
            (str(spool), sid),
        )
    host = world.projection_host
    kwargs = dict(
        sid=sid, execution_id=sid, generation=1, process=object(),
        spool_path=str(spool), run_dir=str(world.tmp),
    )
    return (
        antigravity.Native(SimpleNamespace(host=host), **kwargs) if neon else
        host_mod.NativeSession(host, applied_model="claude-opus-4-6", **kwargs)
    )


def _version(store):
    return store.read("PRAGMA data_version")[0][0]


def test_p7_claude_engine_times_and_fact_free_frames_keep_the_dblock_predicate(world):
    session = _projector(world)
    frames = [
        {"type": "stream_event", "event": {"type": "message_start"}},
        *[{"type": "stream_event", "event": {"type": "content_block_delta",
           "delta": {"type": "text_delta", "text": "x"}}} for _ in range(50)],
        *[{"type": "system", "subtype": "thinking_tokens", "thinking_tokens": 1} for _ in range(20)],
    ]
    offset = 0
    with Store.open(world.store.path) as observer:
        before = _version(observer)
        for frame in frames:
            data = _line(frame)
            offset += len(data)
            assert session._project_output_frame(data, offset) is False
            assert _version(observer) == before
        assert _row(observer, session.execution_id)["last_activity_at"] == 1.0
        for frame, stamp in [
            ({"type": "assistant", "parent_tool_use_id": "sidechain-tool", "message": {
                "content": [{"type": "tool_use", "id": "tool-1", "name": "Read", "input": {}}],
            }}, "2026-12-20T01:00:01Z"),
            ({"type": "user", "message": {
                "content": [{"type": "tool_result", "tool_use_id": "tool-1", "content": "Done."}],
            }}, "2026-12-20T01:00:02Z"),
            ({"type": "result"}, "2026-12-20T01:00:03Z"),
        ]:
            frame["written_at" if frame["type"] == "result" else "timestamp"] = stamp
            data = _line(frame)
            offset += len(data)
            assert session._project_output_frame(data, offset) is True
            assert _version(observer) != before
            before = _version(observer)
            assert _row(observer, session.execution_id)["last_activity_at"] == datetime.fromisoformat(
                stamp.replace("Z", "+00:00"),
            ).timestamp()
        # Missing, invalid and older timestamps never become the host's receipt time.
        activity = _row(observer, session.execution_id)["last_activity_at"]
        for stamp in (None, "not a timestamp", "2026-12-19T00:00:00Z"):
            frame = {"type": "user", "timestamp": stamp, "message": {"content": []}}
            data = _line(frame)
            offset += len(data)
            session._project_output_frame(data, offset)
            assert _row(observer, session.execution_id)["last_activity_at"] == activity


def test_p7_ended_claude_spool_replay_writes_no_activity(world):
    from claude_headless import host as host_mod
    session = _projector(world)
    frames = [
        {"type": "assistant", "timestamp": "2026-12-20T01:00:01Z", "message": {"content": []}},
        {"type": "user", "timestamp": "2026-12-20T01:00:02Z", "message": {"content": []}},
        {"type": "result", "written_at": "2026-12-20T01:00:03Z"},
    ]
    spool = b"".join(map(_line, frames))
    Path(session.spool_path).write_bytes(spool)
    assert host_mod._drain_spool_file_to_eof(
        session.host, session.execution_id, 1, session.spool_path, 0,
    ) == len(spool)
    row = _row(world.store, session.execution_id)
    assert row["read_offset"] == len(spool) and row["last_activity_at"] == 1.0


def test_p7_neon_live_activity_excludes_chunks_usage_controls_and_replayed_load(world):
    from claude_headless import antigravity
    session = _projector(world, neon=True)
    clock = {"now": 1000.0}
    world.monkeypatch.setattr(antigravity.time, "time", lambda: clock["now"])
    offset = 0

    def project(frame):
        nonlocal offset
        offset += len(_line(frame))
        return session._project_frame(frame, offset)

    def update(kind):
        return {"method": "session/update", "params": {"update": {"sessionUpdate": kind}}}

    with Store.open(world.store.path) as observer:
        before = _version(observer)
        for kind in ("agent_message_chunk", "agent_thought_chunk"):
            assert project(update(kind)) is False
            assert _version(observer) == before
        for kind in ("tool_call", "tool_call_update"):
            clock["now"] += 1
            assert project(update(kind)) is True
            assert _row(observer, session.execution_id)["last_activity_at"] == clock["now"]
        clock["now"] += 1
        permission = {"method": "session/request_permission", "id": "permission-1", "params": {"options": []}}
        assert project(permission) is True
        assert _row(observer, session.execution_id)["last_activity_at"] == clock["now"]
        clock["now"] += 1
        assert project({"id": "private-prompt", "result": {"stopReason": "end_turn"}}) is True
        activity = _row(observer, session.execution_id)["last_activity_at"]
        assert activity == clock["now"]
        usage = update("usage_update")
        usage["params"]["update"].update(used=123, size=200000)
        assert project(usage) is True
        assert _row(observer, session.execution_id)["last_activity_at"] == activity
        session._replaying_load = True
        clock["now"] += 100
        for frame in (
            update("tool_call"), update("tool_call_update"), permission,
            {"id": "replayed-prompt", "result": {"stopReason": "end_turn"}},
        ):
            project(frame)
            assert _row(observer, session.execution_id)["last_activity_at"] == activity


class _Output:
    """Private resident output channel with observations before each reader step."""
    def __init__(self, pieces, observe):
        self.pieces = iter(pieces)
        self.observe = observe
        self.offset = 0
        self.checkpoint = 0

    async def read(self, size):
        self.observe()
        piece = next(self.pieces, b"")
        self.offset += len(piece)
        return piece

    def retained(self):
        pass


def test_dblock_p1_real_claude_reader_keeps_fact_free_frames_uncommitted(world):
    """Revalidate D6Q8XM P1 without reading or writing its retired idle column."""
    session = _projector(world)
    noise = {"type": "system", "subtype": "thinking_tokens", "thinking_tokens": 1}
    frames = [
        {"type": "stream_event", "event": {"type": "message_start", "message": {
            "model": "claude-opus-4-6", "usage": {"input_tokens": 17},
        }}},
        *[{"type": "stream_event", "event": {"type": "content_block_delta",
           "delta": {"type": "text_delta", "text": "x"}}} for _ in range(50)],
        *[noise for _ in range(20)],
        {"type": "stream_event", "event": {"type": "message_stop"}},
        {"type": "assistant", "message": {"model": "claude-opus-4-6", "usage": {"input_tokens": 23}}},
        {"type": "result", "modelUsage": {"claude-opus-4-6": {"contextWindow": 1000000}}},
        noise, noise,
    ]
    pieces = list(map(_line, frames))
    versions, cursors = [], []
    with Store.open(world.store.path) as observer:
        def observe():
            versions.append(_version(observer))
            cursors.append(_row(observer, session.execution_id)["read_offset"])
            if len(versions) == 2:
                with observer.write("state") as tx:
                    tx.execute(
                        "UPDATE sessions SET label = 'Private second writer' WHERE id = ?",
                        (session.execution_id,),
                    )

        session.process = SimpleNamespace(stdout=_Output(pieces, observe))
        asyncio.run(session.stdout())
        assert len(set(versions[:72])) == 1
        assert versions[72] != versions[71] and versions[73] != versions[72]
        assert versions[74] == versions[75] == versions[76]
        assert cursors[74:] == [sum(map(len, pieces[:74]))] * 3
        assert _version(observer) != versions[-1], "Successful EOF commits one skipped tail."
        row = _row(observer, session.execution_id)
        assert row["read_offset"] == sum(map(len, pieces))
        assert row["context_tokens"] == 23 and row["context_window"] == 1000000
        assert row["context_at"] is not None
        assert row["last_activity_at"] == 1, "Missing engine times must have no activity fallback."
        assert row["drained_generation"] is None


@pytest.mark.parametrize("trailing_newline", [False, True])
def test_dblock_p2_real_neon_reader_keeps_chunks_uncommitted(world, trailing_newline):
    """Revalidate D6Q8XM P2, including the activity-bearing prompt reply and EOF."""
    session = _projector(world, neon=True)
    chunk = _line({"method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "x"},
    }}})
    usage = _line({"method": "session/update", "params": {"update": {
        "sessionUpdate": "usage_update", "used": 321, "size": 200000,
    }}})
    reply = _line({"id": "prompt-1", "result": {"stopReason": "end_turn"}})
    pieces = [chunk, chunk, b"not JSON\n", usage, reply, chunk if trailing_newline else chunk.rstrip(b"\n")]
    mid = _send(world, session.execution_id)
    with world.store.write("state") as tx:
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = ?, native_id = 'prompt-1', "
            "generation = 1, passed_seq = 1 WHERE id = ?", (session.execution_id, mid),
        )
    versions = []
    with Store.open(world.store.path) as observer:
        session.process = SimpleNamespace(
            stdout=_Output(pieces, lambda: versions.append(_version(observer))),
        )
        asyncio.run(session.stdout())
        assert len(set(versions[:4])) == 1
        assert versions[4] != versions[3] and versions[5] != versions[4]
        assert _version(observer) != versions[-1]
        row = _row(observer, session.execution_id)
        assert row["read_offset"] == sum(map(len, pieces))
        assert row["context_tokens"] == 321 and row["context_window"] == 200000
        assert row["last_activity_at"] > 1
        assert _message(world.store, mid)["replied_at"] is not None
        assert _message(world.store, mid)["reply_error"] is None
