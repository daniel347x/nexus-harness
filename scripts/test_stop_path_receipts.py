"""Locked stop-path rev 3: real Core, Room, native output and actuator seams."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import signal
import socket
from types import SimpleNamespace
import uuid

import pytest

import oc_card
import oc_seat
from claude_headless import antigravity, close_task, host as host_mod
from engine.room import Room
from engine.state import park_write_modules, schema, sessions
from engine.store import Store
from test_dblock_durable_output import _EndedProcess, _Output
from test_lifecycle_mail_wake import MANAGER, MANAGER_ENV, _StopHost, _seed, world
from test_lifecycle_core import _message


def _receipt(store, stop_id):
    answer = Room.over(store).stop_receipt(stop_id)
    assert answer["ok"], answer
    return answer["data"]


def _history(store, sid):
    answer = Room.over(store).stop_receipts(sid)
    assert answer["ok"], answer
    return answer["items"]


def _native(world, engine):
    key = str(uuid.uuid4())
    sid = ("cc-" if engine == "claude" else "agy-") + key
    env = _seed(world.store, sid, engine=engine)
    spool = world.tmp / f"{key}.stdout.bin"
    spool.touch()
    with world.store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET spool = ?, read_offset = 0, drained_generation = NULL WHERE id = ?",
            (str(spool), sid),
        )
    args = dict(
        sid=key, execution_id=sid, generation=1,
        process=_EndedProcess(_Output()), spool_path=str(spool), run_dir=str(world.tmp),
    )
    if engine == "claude":
        native = host_mod.NativeSession(world.projection_host, **args)
        world.projection_host.sessions[key] = native
    else:
        native = antigravity.Native(world.projection_host.antigravity, **args)
        world.projection_host.antigravity.sessions[key] = native
    return sid, env, spool, native


def _prompt(store, sid, native_id, seq):
    with store.write("state") as tx:
        return _message(
            tx, f"stop-proof:{sid}:{native_id}", sid, state="passed",
            passed_to=sid, passed_seq=seq, generation=1, native_id=native_id,
            marked_at=20.0, passed_at=21.0,
        )


def _record_reply(store, sid, spool, native_id, offset, *, error=None):
    with store.write("state") as tx:
        return sessions.record_output(
            tx, session=sid, spool_generation=1, spool_path=str(spool),
            read_offset=offset, neon_replies=((native_id, 40.0, error),),
        )


def test_p8_additive_receipt_schema_preserves_part_c_and_old_geometry():
    with Store.memory() as store:
        store.schema("state", schema.STATE_SCHEMA[:17], min_writer_version=17, min_reader_version=17)
        before = {
            name: [tuple(row) for row in store.read(f"PRAGMA table_xinfo({name})")]
            for name in ("sessions", "messages", "programs")
        }
        indexes = [tuple(row) for row in store.read(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name != 'session_stop_receipts' ORDER BY name"
        )]
        assert schema.ensure(store) == 20
        assert tuple(store.read(
            "SELECT version, min_reader_version, min_writer_version FROM engine_schema WHERE name = 'state'"
        )[0]) == (20, 19, 20)
        for name in ("sessions", "messages"):
            assert [tuple(row) for row in store.read(f"PRAGMA table_xinfo({name})")] == before[name]
        prog_after = [tuple(row) for row in store.read("PRAGMA table_xinfo(programs)")]
        assert len(prog_after) == 23
        assert prog_after[:-1] == before["programs"]
        assert prog_after[-1] == (22, "folder_name", "TEXT", 0, None, 0, 0)
        assert [tuple(row) for row in store.read(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name != 'session_stop_receipts' ORDER BY name"
        )] == sorted(indexes + [(
            "idx_programs_folder_name",
            "CREATE UNIQUE INDEX idx_programs_folder_name ON programs(folder_name) WHERE folder_name IS NOT NULL",
        )])
        tables = {row[0] for row in store.read("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert "session_stop_receipts" in tables
        assert "neon_prompt_state" not in {row["name"] for row in store.read("PRAGMA table_xinfo(sessions)")}
        assert store.read("PRAGMA integrity_check")[0][0] == "ok"
        assert schema.ensure(store) == 20


@pytest.mark.parametrize("engine", ["claude", "antigravity", "opencode"])
def test_p1_admitted_receipts_retain_actor_target_and_covering_record(world, engine):
    world.monkeypatch.setattr(oc_seat.oc_client, "oc_interrupt", lambda sid: (200, {"interrupted": True}))
    sid = f"{engine}-history"
    _seed(world.store, sid, engine=engine)
    other_env = _seed(world.store, "ses_other_stop_actor", engine="opencode")
    with world.store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET stop_kind = 'partial', stopped_at = 12, stop_note = 'Retained covering note.', "
            "covered_seq = 7 WHERE id = ?", (sid,),
        )
    first = oc_seat.stop_session(
        sid, store=world.store, host=_StopHost(world), env=MANAGER_ENV, explicit_close=True,
    )
    first_id = first["stop_id"]
    with world.store.write(park_write_modules()) as tx:
        second = sessions.mark_stopped(
            tx, session=sid, cause="act", by="ses_other_stop_actor", env=other_env,
        )
    assert second["stop_id"] != first_id
    rows = _history(world.store, sid)
    assert {row["actor"] for row in rows} == {MANAGER, "ses_other_stop_actor"}
    assert all(row["session_id"] == sid and row["engine"] == engine for row in rows)
    assert {row["entry_point"] for row in rows} == {"oc_seat.stop_session", "sessions.mark_stopped"}
    assert _receipt(world.store, first_id)["finish_mode"] == "immediate"
    with world.store.write("state") as tx:
        if engine != "opencode":
            tx.execute("UPDATE sessions SET generation = 2, stop_act_generation = NULL WHERE id = ?", (sid,))
        tx.execute("UPDATE sessions SET live_state = 'running' WHERE id = ?", (sid,))
    assert len(_history(world.store, sid)) == 2
    row = world.store.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0]
    assert (row["covered_seq"], row["stop_kind"], row["stopped_at"], row["stop_note"]) == (
        7, "partial", 12, "Retained covering note.",
    )
    assert row["explicit_closed"] == 1


def test_p1_gone_reconciliation_is_not_an_admitted_stop(world):
    _seed(world.store, "cc-gone")
    with world.store.write("state") as tx:
        sessions.mark_stopped(tx, session="cc-gone", cause="gone", actor="job:oc-lifecycle")
    assert _history(world.store, "cc-gone") == []


def test_p2_opencode_explicit_self_close_never_aborts(world, monkeypatch):
    env = _seed(world.store, "ses_self_close", engine="opencode")
    aborts = []
    monkeypatch.setattr(oc_seat.oc_client, "oc_interrupt", lambda sid: aborts.append(sid) or (200, {}))
    result = oc_seat.stop_session(
        "ses_self_close", store=world.store, env=env, explicit_close=True,
    )
    assert aborts == [], "The final native turn must not be aborted by its own close tool."
    receipt = _receipt(world.store, result["stop_id"])
    assert receipt["finish_mode"] == "after_turn"
    assert receipt["result"]["status"] == "no_abort"
    assert receipt["completion"] is None
    assert result["explicit_closed"] == 1


@pytest.mark.parametrize("close_flag,close_on_done,quick", [
    (True, False, False), (False, True, False), (False, False, True),
])
def test_p2_closing_card_and_quick_seal_keep_final_opencode_turn(world, monkeypatch, close_flag, close_on_done, quick):
    import oc_seal

    sid = "ses_card_close"
    env = _seed(world.store, sid, engine="opencode")
    with world.store.write("state") as tx:
        tx.execute("UPDATE sessions SET close_on_done = ? WHERE id = ?", (int(close_on_done), sid))
        if quick:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:STOPQUICK]', 'quick', 'open')")
            tx.execute(
                "UPDATE sessions SET program = '[ap:STOPQUICK]', seat = 'program:[ap:STOPQUICK]', "
                "seat_number = 2, holds_seat = 1 WHERE id = ?", (sid,),
            )
    mid = _prompt(world.store, sid, "native-card", 1)
    aborts = []
    monkeypatch.setattr(oc_seat.oc_client, "oc_interrupt", lambda target: aborts.append(target) or (200, {}))
    monkeypatch.setattr(oc_seal, "strip_board_row", lambda *args, **kwargs: None)
    args = argparse.Namespace(stop_kind="done", covers=f"M-{mid}", until=None, note=None,
                              close=close_flag, db=None, json=True)
    if quick:
        result = sessions.stop(world.store, caller=sid, covers=mid, kind="done", env=env)
        assert result["seal"]["sealed"] is True
        oc_seal.stop_cohort(
            world.store, result["seal"]["closed"], caller=sid,
            stop_receipts=result["seal"]["stop_receipts"],
        )
    else:
        assert asyncio.run(oc_card.run_stop(args, store=world.store, env=env)) == 0
    assert aborts == [], "A closing card must not consume its own final turn."
    receipts = _history(world.store, sid)
    assert len(receipts) == 1 and receipts[0]["finish_mode"] == "after_turn"
    assert world.store.read("SELECT explicit_closed FROM sessions WHERE id = ?", (sid,))[0][0] is None


def test_p3_neon_arm_is_atomic_and_counts_raw_errors_before_semantic_suppression(world):
    sid, env, spool, _ = _native(world, "antigravity")
    old = _prompt(world.store, sid, "rpc-old", 1)
    current = _prompt(world.store, sid, "rpc-current", 2)
    _prompt(world.store, sid, "rpc-already-ended", 3)
    _record_reply(world.store, sid, spool, "rpc-already-ended", 10)
    with world.store.write(park_write_modules()) as tx:
        admitted = sessions.mark_stopped(tx, session=sid, cause="act", by=sid, env=env)
        receipt = Room.over(world.store).stop_receipt(admitted["stop_id"], tx=tx)["data"]
        assert set(receipt["boundary"]["native_ids"]) == {"rpc-old", "rpc-current"}
        assert receipt["finish_mode"] == "after_turn"
    first = _record_reply(world.store, sid, spool, "rpc-old", 20)
    assert first["ready_stops"] == []
    ended = _record_reply(world.store, sid, spool, "rpc-current", 30, error="Native prompt failed.")
    assert [row["stop_id"] for row in ended["ready_stops"]] == [admitted["stop_id"]]
    receipt = _receipt(world.store, admitted["stop_id"])
    assert receipt["completion"]["state"] == "ended"
    assert set(receipt["completion"]["replies"]) == {"rpc-old", "rpc-current"}
    assert receipt["completion"]["replies"]["rpc-current"]["error"] == "Native prompt failed."
    assert world.store.read("SELECT read_offset FROM sessions WHERE id = ?", (sid,))[0][0] == 30
    assert world.store.read("SELECT replied_at FROM messages WHERE id = ?", (current,))[0][0] is None
    assert world.store.read("SELECT replied_at FROM messages WHERE id = ?", (old,))[0][0] is not None
    assert _record_reply(world.store, sid, spool, "rpc-current", 30)["ready_stops"] == []


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
def test_p2_p3_p6_real_close_rpc_and_output_defer_signal_until_final_text(world, monkeypatch, engine):
    sid, env, spool, native = _native(world, engine)
    _prompt(world.store, sid, "rpc-current", 1)
    earlier = (
        {"type": "result"} if engine == "claude" else
        {"jsonrpc": "2.0", "id": "rpc-earlier", "result": {"stopReason": "end_turn"}}
    )
    if engine == "antigravity":
        _prompt(world.store, sid, "rpc-earlier", 2)
    earlier_bytes = (json.dumps(earlier) + "\n").encode()
    spool.write_bytes(earlier_bytes)
    effects = []

    async def scenario():
        loop = asyncio.get_running_loop()
        reader_done = asyncio.Event()
        effect_done = asyncio.Event()

        async def effect(owner, target, generation, **kwargs):
            effects.append((target, generation, kwargs))
            assert "Final confirmation." in spool.read_text()
            assert world.store.read("SELECT read_offset FROM sessions WHERE id = ?", (sid,))[0][0] == spool.stat().st_size
            await reader_done.wait()
            effect_done.set()
            return {
                "status": "already_absent", "code": None, "reason": "close", "pids": [],
                "scope": "identity_carrying_only", "detail": "Private target ended.", "unknown_proc_entries": [],
            }

        monkeypatch.setattr(close_task, "stop_generation", effect)

        class Bridge:
            def call(self, method, **params):
                return asyncio.run_coroutine_threadsafe(
                    world.projection_host.dispatch({"method": method, "params": params}), loop,
                ).result(timeout=2)

        result = await asyncio.to_thread(
            oc_seat.stop_session, sid, store=world.store, host=Bridge(), env=env, explicit_close=True,
        )
        assert effects == [], "The close RPC must return before signalling its own current turn."
        assert native.closing is False
        receipt = _receipt(world.store, result["stop_id"])
        assert receipt["finish_mode"] == "after_turn"
        assert result["stop_result"]["status"] == "deferred"
        final = (
            [
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "Final confirmation."}]}},
                {"type": "result"},
            ] if engine == "claude" else
            [
                {"method": "session/update", "params": {"update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Final confirmation."},
                }}},
                {"jsonrpc": "2.0", "id": "rpc-current", "result": {"stopReason": "end_turn"}},
            ]
        )
        pieces = [earlier_bytes, *[(json.dumps(frame) + "\n").encode() for frame in final]]
        spool.write_bytes(b"".join(pieces))
        native.process.stdout = _Output(pieces)
        await asyncio.wait_for(native.stdout(), timeout=2)
        reader_done.set()
        await asyncio.wait_for(effect_done.wait(), timeout=2)
        assert len(effects) == 1
        assert effects[0][2]["stop_id"] == result["stop_id"]
        assert _receipt(world.store, result["stop_id"])["completion"]["state"] == "ended"

    asyncio.run(scenario())


def test_p4_real_pidfd_signal_retains_attempt_and_observed_outcome(world, monkeypatch, request):
    from test_claude_host_census_close import _spawn_sleeper
    from engine.state import process as process_state

    sid = "cc-" + str(uuid.uuid4())
    _seed(world.store, sid)
    child = _spawn_sleeper(env={"CC_CONTEXT_EXECUTION_ID": sid, "CC_CONTEXT_GENERATION": "1"})

    def clean_child():
        if child.poll() is None:
            child.kill()
        child.wait(timeout=3)

    request.addfinalizer(clean_child)
    proc = world.tmp / "actuator-proc"
    proc.mkdir()
    entry = proc / str(child.pid)
    entry.mkdir()
    (entry / "stat").write_text(Path(f"/proc/{child.pid}/stat").read_text())
    (entry / "environ").write_bytes(Path(f"/proc/{child.pid}/environ").read_bytes())
    witness = process_state.capture_witness(
        child.pid, proc=Path("/proc"), boot_id_path=Path("/proc/sys/kernel/random/boot_id"),
    )
    assert witness is not None
    boot = world.tmp / "actuator-boot"
    boot.write_text(witness["boot_id"] + "\n")
    with world.store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET pid = ?, pid_start = ?, boot_id = ?, drained_generation = NULL WHERE id = ?",
            (child.pid, witness["pid_start"], witness["boot_id"], sid),
        )
    with world.store.write(park_write_modules()) as tx:
        admitted = sessions.mark_stopped(tx, session=sid, cause="act", by=MANAGER, env=MANAGER_ENV)
    stop_id = admitted["stop_id"]
    native_send = signal.pidfd_send_signal
    seen = []

    def sent(fd, sig):
        receipt = _receipt(world.store, stop_id)
        assert receipt["actuation"][-1]["state"] == "attempted"
        assert receipt["actuation"][-1]["signal"] == signal.Signals(sig).name
        assert receipt["actuation"][-1]["target"]["pid"] == child.pid
        seen.append(sig)
        return native_send(fd, sig)

    def population(*args, **kwargs):
        return {
            "processes": [witness] if child.poll() is None else [],
            "unknown_proc_entries": [],
        }

    monkeypatch.setattr(signal, "pidfd_send_signal", sent)
    monkeypatch.setattr(close_task.census, "by_binding", population)
    try:
        result = asyncio.run(close_task.stop_generation(
            world.projection_host, sid, 1, witness=witness, reason="close", stop_id=stop_id,
            proc=proc, boot_id_path=boot, stop_grace_s=1, kill_grace_s=1,
        ))
        assert signal.SIGTERM in seen
        receipt = _receipt(world.store, stop_id)
        assert receipt["actor"] == MANAGER
        assert receipt["result"] == result
        assert any(event["state"] == "observed" and event["outcome"] == "sent" for event in receipt["actuation"])
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=3)


def test_p5_old_neon_receipt_never_fills_witness_from_successor(world, monkeypatch):
    sid, _, _, _ = _native(world, "antigravity")
    with world.store.write(park_write_modules()) as tx:
        admitted = sessions.mark_stopped(tx, session=sid, cause="act", by=MANAGER, env=MANAGER_ENV)
    original = _receipt(world.store, admitted["stop_id"])["target_witness"]
    with world.store.write("state") as tx:
        tx.execute("UPDATE sessions SET generation = 2, pid = 99999, pid_start = 999, run_scope = '/new-g2.scope' WHERE id = ?", (sid,))
    seen = []

    async def actual(owner, target, generation, **kwargs):
        seen.append((target, generation, kwargs))
        return {
            "status": "already_absent", "code": None, "reason": "close", "pids": [],
            "scope": "identity_carrying_only", "detail": "Original target absent.", "unknown_proc_entries": [],
        }

    monkeypatch.setattr(close_task, "stop_generation", actual)
    asyncio.run(world.projection_host.antigravity.close(
        session_id=sid, generation=1, stop_id=admitted["stop_id"],
    ))
    assert seen[0][1] == 1
    assert seen[0][2]["witness"]["pid"] == original["pid"] != 99999
    assert seen[0][2]["run_scope"] != "/new-g2.scope"


def test_p4_unrowed_opencode_cleanup_records_real_native_owner(world, monkeypatch):
    calls = []
    monkeypatch.setattr(oc_seat.oc_client, "oc_interrupt", lambda sid: calls.append(sid) or (200, {"interrupted": True}))
    oc_seat._stop_session_engine(
        "opencode", "ses_unrowed_cleanup", None, store=world.store,
        entry_point="oc_launch.refused_cleanup",
    )
    assert calls == ["ses_unrowed_cleanup"]
    rows = _history(world.store, "ses_unrowed_cleanup")
    assert len(rows) == 1
    assert rows[0]["intent_kind"] == "native_act"
    assert rows[0]["actor"] != MANAGER
    assert rows[0]["entry_point"] == "oc_launch.refused_cleanup"
    assert rows[0]["result"]["http_status"] == 200


def test_p4_named_host_drain_does_not_promote_diagnostic_caller(world, monkeypatch):
    sid, _, _, _ = _native(world, "antigravity")

    async def absent(owner, target, generation, **kwargs):
        return {
            "status": "already_absent", "code": None, "reason": "close", "pids": [],
            "scope": "identity_carrying_only", "detail": "Private drain target absent.", "unknown_proc_entries": [],
        }

    monkeypatch.setattr(close_task, "stop_generation", absent)
    result = asyncio.run(world.projection_host.dispatch({
        "method": "drain", "params": {"sessions": [sid], "caller": MANAGER, "runtime": "neon"},
    }))
    assert result["closed"][0]["session_id"] == sid
    rows = _history(world.store, sid)
    assert len(rows) == 1
    assert rows[0]["intent_kind"] == "native_act" and rows[0]["actor"] != MANAGER
    assert rows[0]["entry_point"] == "host.drain"


def test_p4_phone_close_keeps_verified_app_actor_and_dan_door(world):
    _seed(world.store, "cc-phone-close")
    (world.tmp / "self_cgroup").write_text("0::/system.slice/oc-manager-app.service\n")
    result = oc_seat.stop_session(
        "cc-phone-close", store=world.store, host=_StopHost(world),
        env={}, attested_actor=True, door="paired:private", explicit_close=True,
    )
    receipt = _receipt(world.store, result["stop_id"])
    assert receipt["actor"] == "app:oc-manager-app"
    assert receipt["door"] == "paired:private"
    assert receipt["finish_mode"] == "immediate"
    assert world.store.read("SELECT explicit_closed FROM sessions WHERE id = 'cc-phone-close'")[0][0] == 1


def test_p2_external_opencode_close_still_aborts_and_records_http_result(world, monkeypatch):
    _seed(world.store, "ses_ext_target", engine="opencode")
    aborts = []
    monkeypatch.setattr(
        oc_seat.oc_client, "oc_interrupt",
        lambda sid: aborts.append(sid) or (200, {"interrupted": True}),
    )
    result = oc_seat.stop_session(
        "ses_ext_target", store=world.store, env=MANAGER_ENV, explicit_close=True,
    )
    assert aborts == ["ses_ext_target"]
    receipt = _receipt(world.store, result["stop_id"])
    assert receipt["intent_kind"] == "core_act"
    assert receipt["actor"] == MANAGER
    assert receipt["finish_mode"] == "immediate"
    assert receipt["result"] == {"http_status": 200, "body": {"interrupted": True}}


def test_p3_claude_rejects_straddling_sidechain_tool_message_stop_and_missing_spool(world, monkeypatch):
    sid, env, spool, native = _native(world, "claude")
    prefix = b'{"type":'
    spool.write_bytes(prefix)
    effects = []

    async def scenario():
        loop = asyncio.get_running_loop()
        effect_done = asyncio.Event()

        async def effect(owner, target, generation, **kwargs):
            effects.append((target, generation, kwargs))
            effect_done.set()
            return {
                "status": "already_absent", "code": None, "reason": "close", "pids": [],
                "scope": "identity_carrying_only", "detail": "Ended.", "unknown_proc_entries": [],
            }

        monkeypatch.setattr(close_task, "stop_generation", effect)

        class Bridge:
            def call(self, method, **params):
                return asyncio.run_coroutine_threadsafe(
                    world.projection_host.dispatch({"method": method, "params": params}), loop,
                ).result(timeout=2)

        res = await asyncio.to_thread(
            oc_seat.stop_session, sid, store=world.store, host=Bridge(), env=env, explicit_close=True,
        )
        assert res["stop_result"]["status"] == "deferred"
        assert _receipt(world.store, res["stop_id"])["boundary"]["byte_offset"] == len(prefix)

        non_qualifying = [
            prefix + b' "result"}\n',
            (json.dumps({"type": "result", "isSidechain": True}) + "\n").encode(),
            (json.dumps({"type": "result", "parent_tool_use_id": "toolu_1"}) + "\n").encode(),
            (json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1"}]}}) + "\n").encode(),
            (json.dumps({"type": "stream_event", "event": {"type": "message_stop"}}) + "\n").encode(),
        ]
        spool.write_bytes(b"".join(non_qualifying))
        native.process.stdout = _Output(non_qualifying)
        await asyncio.wait_for(native.stdout(), timeout=2)
        await asyncio.sleep(0)
        assert effects == []
        assert _receipt(world.store, res["stop_id"])["completion"]["state"] == "collecting"

        final_frame = (json.dumps({"type": "result", "subtype": "success"}) + "\n").encode()
        offset_before = spool.stat().st_size
        spool.write_bytes(b"".join(non_qualifying) + final_frame)
        out = _Output([final_frame])
        out.offset = offset_before
        out.checkpoint = offset_before
        native.process.stdout = out
        await asyncio.wait_for(native.stdout(), timeout=2)
        await asyncio.wait_for(effect_done.wait(), timeout=2)
        assert len(effects) == 1
        assert effects[0][2]["stop_id"] == res["stop_id"]
        assert _receipt(world.store, res["stop_id"])["completion"]["state"] == "ended"

        # Unavailable spool boundary is arming not_known, never deferred or synchronous self-signal.
        sid2, env2, spool2, native2 = _native(world, "claude")
        spool2.unlink()
        with world.store.write(park_write_modules()) as tx:
            admitted2 = sessions.mark_stopped(tx, session=sid2, cause="act", by=sid2, env=env2)
        reply2 = await world.projection_host.dispatch({
            "method": "close_session",
            "params": {"session_id": sid2, "generation": 1, "stop_id": admitted2["stop_id"]},
        })
        assert reply2["status"] == "not_known"
        assert native2.closing is False
        assert len(effects) == 1
        rec2 = _receipt(world.store, admitted2["stop_id"])
        assert rec2["boundary"]["state"] == "not_known"
        assert rec2["completion"] is None

    asyncio.run(scenario())


def test_p3_neon_empty_arm_is_unproved_and_never_vacuously_completes(world, monkeypatch):
    sid, env, _, native = _native(world, "antigravity")
    effects = []

    async def effect(owner, target, generation, **kwargs):
        effects.append((target, generation, kwargs))
        return {
            "status": "already_absent", "code": None, "reason": "close", "pids": [],
            "scope": "identity_carrying_only", "detail": "Ended.", "unknown_proc_entries": [],
        }

    monkeypatch.setattr(close_task, "stop_generation", effect)
    with world.store.write(park_write_modules()) as tx:
        admitted = sessions.mark_stopped(tx, session=sid, cause="act", by=sid, env=env)
    rec = _receipt(world.store, admitted["stop_id"])
    assert rec["boundary"]["state"] == "unproved"
    assert rec["boundary"]["native_ids"] == []
    assert rec["completion"] is None
    reply = asyncio.run(world.projection_host.dispatch({
        "method": "antigravity",
        "params": {"operation": "close", "session_id": sid, "generation": 1, "stop_id": admitted["stop_id"]},
    }))
    assert reply["status"] == "not_known"
    assert native.closing is False
    assert effects == []


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
def test_p6_passing_delivery_never_deadlocks_self_close_and_settles_in_actuator(world, monkeypatch, engine):
    sid, env, spool, native = _native(world, engine)
    with world.store.write("state") as tx:
        mid = _message(
            tx, f"stop-passing:{sid}", sid, state="passing",
            passed_to=sid, passed_seq=1, generation=1, native_id="rpc-passing",
            marked_at=20.0, passed_at=None,
        )
    effects = []

    async def scenario():
        loop = asyncio.get_running_loop()
        effect_done = asyncio.Event()

        async def effect(owner, target, generation, **kwargs):
            effects.append((target, generation, kwargs))
            effect_done.set()
            return {
                "status": "already_absent", "code": None, "reason": "close", "pids": [],
                "scope": "identity_carrying_only", "detail": "Settled.", "unknown_proc_entries": [],
            }

        monkeypatch.setattr(close_task, "stop_generation", effect)

        class Bridge:
            def call(self, method, **params):
                return asyncio.run_coroutine_threadsafe(
                    world.projection_host.dispatch({"method": method, "params": params}), loop,
                ).result(timeout=2)

        # Must return deferred immediately without blocking on the active passing row.
        result = await asyncio.wait_for(
            asyncio.to_thread(
                oc_seat.stop_session, sid, store=world.store, host=Bridge(), env=env, explicit_close=True,
            ),
            timeout=2,
        )
        assert result["stop_result"]["status"] == "deferred"
        assert native.closing is False

        frame = (
            {"type": "result", "subtype": "success"} if engine == "claude" else
            {"jsonrpc": "2.0", "id": "rpc-passing", "result": {"stopReason": "end_turn"}}
        )
        raw = (json.dumps(frame) + "\n").encode()
        spool.write_bytes(raw)
        native.process.stdout = _Output([raw])
        # stdout() finishes immediately without blocking on passing settlement.
        await asyncio.wait_for(native.stdout(), timeout=2)
        await asyncio.sleep(0.05)
        assert effects == [], "Independent actuator must wait for passing delivery to settle before signalling."

        with world.store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed', passed_at = 25.0 WHERE id = ?", (mid,))
        await asyncio.wait_for(effect_done.wait(), timeout=2)
        assert native.closing is True
        assert len(effects) == 1
        assert effects[0][2]["stop_id"] == result["stop_id"]

    asyncio.run(scenario())


def test_p4_ipc_rejects_spoofed_origin_and_captures_real_peer_evidence(world, monkeypatch):
    sid, _, _, _ = _native(world, "antigravity")
    cc_sid, _, _, _ = _native(world, "claude")

    async def absent(owner, target, generation, **kwargs):
        return {
            "status": "already_absent", "code": None, "reason": "close", "pids": [],
            "scope": "identity_carrying_only", "detail": "Absent.", "unknown_proc_entries": [],
        }

    monkeypatch.setattr(close_task, "stop_generation", absent)

    async def scenario():
        for packet in (
            {"method": "close_session", "params": {"session_id": cc_sid, "generation": 1, "actor": MANAGER}},
            {"method": "close_session", "params": {"session_id": cc_sid, "generation": 1, "entry_point": "spoofed"}},
            {"method": "antigravity", "params": {"operation": "close", "session_id": sid, "generation": 1, "origin": "spoofed"}},
            {"method": "drain", "params": {"sessions": [sid], "requester": {"kind": "verified_actor", "actor": MANAGER}}},
            {"method": "antigravity", "params": {"operation": "drain", "sessions": [sid], "attested": True}},
        ):
            with pytest.raises(host_mod.SendBusy) as exc:
                await world.projection_host.dispatch(packet)
            assert exc.value.code == "invalid_argument"

        sock_a, sock_b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            res = await world.projection_host.dispatch(
                {"method": "drain", "params": {"sessions": [sid], "caller": MANAGER, "runtime": "neon"}},
                peer_sock=sock_a,
            )
            assert res["closed"][0]["session_id"] == sid
        finally:
            sock_a.close()
            sock_b.close()

    asyncio.run(scenario())
    rows = _history(world.store, sid)
    assert len(rows) == 1
    assert rows[0]["intent_kind"] == "native_act"
    assert rows[0]["actor"] != MANAGER
    assert rows[0]["entry_point"] == "host.drain"
    assert rows[0]["requester"]["kind"] == "rpc_peer"
    assert rows[0]["requester"]["pid"] == os.getpid()
    assert rows[0]["requester"]["uid"] == os.getuid()


def test_p4_resume_stop_guard_creates_distinct_native_receipt_with_requester(world):
    sid = "cc-" + str(uuid.uuid4())
    _seed(world.store, sid, engine="claude", stopped=True)
    with world.store.write(park_write_modules()) as tx:
        earlier = sessions.mark_stopped(tx, session=sid, cause="act", by=MANAGER, env=MANAGER_ENV)
    calls = []

    class FakeConn:
        def call(self, method, **params):
            calls.append((method, params))
            return {
                "status": "already_absent", "code": None, "reason": "close", "pids": [],
                "scope": "identity_carrying_only", "detail": "Guard retry absent.", "unknown_proc_entries": [],
            }

    oc_seat._stopped_stop_guard(
        sid,
        {"engine": "claude", "process": "alive", "generation": 1},
        FakeConn(),
        store=world.store,
        requester={"kind": "verified_actor", "actor": MANAGER},
    )
    assert len(calls) == 1
    guard_stop_id = calls[0][1]["stop_id"]
    assert guard_stop_id != earlier["stop_id"]
    rec = _receipt(world.store, guard_stop_id)
    assert rec["intent_kind"] == "native_act"
    assert rec["entry_point"] == "oc_seat.resume_stop_guard"
    assert rec["requester"] == {"kind": "verified_actor", "actor": MANAGER}


def test_p5_neon_unreceipted_fallback_and_delayed_deferred_task_never_acquire_successor(world, monkeypatch):
    # A: Generation-qualified fallback without a receipt never fills g=1 from g=2.
    sid_a, _, _, _ = _native(world, "antigravity")
    with world.store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET generation = 2, pid = 99999, pid_start = 999, run_scope = '/new-g2.scope' WHERE id = ?",
            (sid_a,),
        )
    seen_a = []

    async def capture_a(owner, target, generation, **kwargs):
        seen_a.append((target, generation, kwargs))
        return {
            "status": "already_absent", "code": None, "reason": "close", "pids": [],
            "scope": "identity_carrying_only", "detail": "Absent.", "unknown_proc_entries": [],
        }

    monkeypatch.setattr(close_task, "stop_generation", capture_a)
    asyncio.run(world.projection_host.antigravity.close(session_id=sid_a, generation=1))
    assert seen_a[0][1] == 1
    assert seen_a[0][2]["witness"] is None
    assert seen_a[0][2]["run_scope"] is None

    # B: Delayed deferred self-close actuator across replacement keeps original g=1 witness and leaves g=2 resident alone.
    sid_b, env_b, spool_b, native_b = _native(world, "claude")
    with world.store.write("state") as tx:
        mid = _message(
            tx, f"p5-delay:{sid_b}", sid_b, state="passing",
            passed_to=sid_b, passed_seq=1, generation=1, native_id="rpc-delay",
            marked_at=20.0, passed_at=None,
        )
    seen_b = []

    async def scenario_b():
        loop = asyncio.get_running_loop()
        done_b = asyncio.Event()

        async def capture_b(owner, target, generation, **kwargs):
            seen_b.append((target, generation, kwargs))
            done_b.set()
            return {
                "status": "already_absent", "code": None, "reason": "close", "pids": [],
                "scope": "identity_carrying_only", "detail": "Old absent.", "unknown_proc_entries": [],
            }

        monkeypatch.setattr(close_task, "stop_generation", capture_b)

        class Bridge:
            def call(self, method, **params):
                return asyncio.run_coroutine_threadsafe(
                    world.projection_host.dispatch({"method": method, "params": params}), loop,
                ).result(timeout=2)

        res = await asyncio.to_thread(
            oc_seat.stop_session, sid_b, store=world.store, host=Bridge(), env=env_b, explicit_close=True,
        )
        orig_witness = _receipt(world.store, res["stop_id"])["target_witness"]
        frame = (json.dumps({"type": "result", "subtype": "success"}) + "\n").encode()
        spool_b.write_bytes(frame)
        native_b.process.stdout = _Output([frame])
        await asyncio.wait_for(native_b.stdout(), timeout=2)
        # Advance row and resident to generation 2 BEFORE releasing the delayed actuator.
        with world.store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET generation = 2, pid = 88888, pid_start = 888, run_scope = '/new-g2.scope' WHERE id = ?",
                (sid_b,),
            )
            tx.execute("UPDATE messages SET state = 'passed', passed_at = 25.0 WHERE id = ?", (mid,))
        native_b.generation = 2
        native_b.closing = False
        await asyncio.wait_for(done_b.wait(), timeout=2)
        assert native_b.closing is False, "Old g=1 actuator must not mark a g=2 resident closing."
        assert seen_b[0][1] == 1
        assert seen_b[0][2]["witness"]["pid"] == orig_witness["pid"] != 88888
        assert seen_b[0][2]["run_scope"] != "/new-g2.scope"

    asyncio.run(scenario_b())
