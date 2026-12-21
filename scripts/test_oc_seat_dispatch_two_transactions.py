"""Unit 2 checkpoint 2d tests for two-tx dispatch, exclusions, cmd_state, and Desk D-648 pt 2 delivery watch.

Honestly pending integration leg (recorded, never stubbed green):
- Live `Store.write` post-COMMIT `state.wake` inotify wakeup via `Room.open_state_watch()` (owned by `2c-hooks`).
"""
from __future__ import annotations

import argparse
import json
import os
import threading

import pytest

import oc_backend
import oc_client
import oc_seat
from engine.alloc import schema as alloc_schema
from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.room import Room
from engine.state import programs, schema
from engine.store import Store
from engine.supervision import schema as supervision_schema


_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "openai/gpt-6-sol": {"family": "openai"},
        "deepseek/deepseek-4.1": {"family": "deepseek"},
        "antigravity/gemini-4-neon": {"family": "gemini"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
}


class _PipeWatch:
    """Selectable OS pipe watch matching CH-F3-1's fileno/drain/close interface (zero timer, zero sleep)."""

    def __init__(self, read_fd: int):
        self._rfd = read_fd
        self.closed = False

    def fileno(self) -> int:
        return self._rfd

    def drain(self) -> None:
        os.read(self._rfd, 4096)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            os.close(self._rfd)


class _WatchableRoom:
    """Thin delegate over a real core Room adding an OS-pipe-backed open_state_watch() for unit tests."""

    def __init__(self, room: Room, watch_factory):
        self._room = room
        self._watch_factory = watch_factory
        self.armed_before_read = False
        self._seen_message_read = False

    def open_state_watch(self):
        if not self._seen_message_read:
            self.armed_before_read = True
        return self._watch_factory()

    def message(self, *args, **kwargs):
        self._seen_message_read = True
        return self._room.message(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._room, name)


def _setup_store():
    store = Store.memory()
    schema.ensure(store)
    supervision_schema.ensure(store)
    alloc_schema.ensure(store)
    operations_schema.ensure(store)
    purge_schema.ensure(store)
    refusals_schema.ensure(store)
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at)
               VALUES ('ses_disp_caller', 'opencode', 'conductor', 'freestanding', 0, 0, 0, 100.0)"""
        )
        programs.birth(
            tx,
            id="[ap:PRG301]",
            kind="full",
            title="Open program",
            started_by="ses_disp_caller",
            excluded_families=[],
            env={"OPENCODE_SESSION_ID": "ses_disp_caller"},
            now=100.0,
        )
        programs.birth(
            tx,
            id="[ap:PRG302]",
            kind="full",
            title="Protected program",
            started_by="ses_disp_caller",
            excluded_families=["rule:no_chinese"],
            env={"OPENCODE_SESSION_ID": "ses_disp_caller"},
            now=100.0,
        )
        tx.execute(
            "INSERT INTO programs (id, kind, lifecycle, excluded_families) VALUES ('[ap:PRG303]', 'full', 'open', NULL)"
        )
    return store, Room.over(store)


def test_session_row_then_m1_and_ring(monkeypatch):
    store, room = _setup_store()
    try:
        created_count = 0

        def fake_create(**kw):
            nonlocal created_count
            created_count += 1
            return {"id": f"ses_w_{created_count}"}

        monkeypatch.setattr(oc_client, "oc_create_session", fake_create)
        env = {"OPENCODE_SESSION_ID": "ses_disp_caller"}

        res1 = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="opencode",
            role="worker",
            program="[ap:PRG301]",
            socket="[ap:SCK301]",
            body="Do work",
            m1_key="dispatch:[ap:PRG301]:[ap:SCK301]",
            requested_model="openai/gpt-6-sol",
            no_wait=True,
            env=env,
            catalog=_CATALOG,
        )
        assert res1["deduped"] is False
        assert res1["session"] == "ses_w_1"
        assert res1["ring_id"] is not None

        # Session row committed (Tx 1) and M1 + I-10 ring committed (Tx 2).
        s_row = room.session("ses_w_1", live=False)["data"]
        assert s_row["engine"] == "opencode"
        assert s_row["program"] == "[ap:PRG301]"
        assert s_row["socket"] == "[ap:SCK301]"
        assert s_row["requested_model"] == "openai/gpt-6-sol"

        m1 = room.message(res1["message_id"])["data"]
        assert m1["to"] == "ses_w_1"
        assert m1["delivery"] == "steer"
        assert m1["state"] == "waiting"

        ring = room.message(res1["ring_id"])["data"]
        assert ring["kind"] == "ring"
        assert ring["to"] == "ses_disp_caller"
        assert ring["key"] == f"ring:ses_disp_caller:{res1['message_id']}"
        assert ring["wake"] == f"covered:{res1['message_id']}"

        # Duplicate key starts NOTHING and returns existing M1.
        res2 = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="opencode",
            role="worker",
            program="[ap:PRG301]",
            socket="[ap:SCK301]",
            body="Do work",
            m1_key="dispatch:[ap:PRG301]:[ap:SCK301]",
            requested_model="openai/gpt-6-sol",
            no_wait=True,
            env=env,
            catalog=_CATALOG,
        )
        assert res2["deduped"] is True
        assert res2["message_id"] == res1["message_id"]
        assert created_count == 1
    finally:
        store.close()


def test_seat_start_refuses_excluded_and_not_recorded(monkeypatch):
    store, room = _setup_store()
    try:
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (_ for _ in ()).throw(AssertionError("no effect")))
        env = {"OPENCODE_SESSION_ID": "ses_disp_caller"}

        # Program with excluded_families=NULL refuses not_recorded before any effect.
        with pytest.raises(oc_backend.SeatError) as exc1:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="worker",
                program="[ap:PRG303]",
                socket="[ap:SCK303]",
                body="work",
                m1_key="k:not_rec",
                requested_model="openai/gpt-6-sol",
                no_wait=True,
                env=env,
                catalog=_CATALOG,
            )
        assert exc1.value.code == "not_recorded"

        # Protected program refuses excluded deepseek model before any effect.
        with pytest.raises(oc_backend.SeatError) as exc2:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="worker",
                program="[ap:PRG302]",
                socket="[ap:SCK302]",
                body="work",
                m1_key="k:excl",
                requested_model="deepseek/deepseek-4.1",
                no_wait=True,
                env=env,
                catalog=_CATALOG,
            )
        assert exc2.value.code == "not_proved"
        assert "deepseek" in str(exc2.value)
    finally:
        store.close()


def test_rule_expanded_at_admission(monkeypatch):
    store, room = _setup_store()
    try:
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_gpt_prot"})
        env = {"OPENCODE_SESSION_ID": "ses_disp_caller"}

        # Program stores literal rule:no_chinese; OpenCode GPT (openai) IS admitted via Core X11.
        res = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="opencode",
            role="worker",
            program="[ap:PRG302]",
            socket="[ap:SCK304]",
            body="work",
            m1_key="k:rule_ok",
            requested_model="openai/gpt-6-sol",
            no_wait=True,
            env=env,
            catalog=_CATALOG,
        )
        assert res["session"] == "ses_gpt_prot"

        # Unknown rule fails closed (not_proved) when catalog omits it.
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="worker",
                program="[ap:PRG302]",
                socket="[ap:SCK305]",
                body="work",
                m1_key="k:rule_missing",
                requested_model="openai/gpt-6-sol",
                no_wait=True,
                env=env,
                catalog={"models": {"openai/gpt-6-sol": {"family": "openai"}}, "rules": {}},
            )
        assert exc.value.code == "not_proved"
    finally:
        store.close()


def test_cmd_state_from_room(capsys):
    store, room = _setup_store()
    try:
        rc = oc_seat.cmd_state(
            argparse.Namespace(sid="ses_disp_caller", json=True),
            store=store,
            room=room,
            live=False,
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["id"] == "ses_disp_caller"
        assert payload["engine"] == "opencode"
        assert payload["role"] == "conductor"
        assert payload["process"] == "not known"
    finally:
        store.close()


def test_first_input_delivery_watch_reports_passed_without_timer():
    store, room = _setup_store()
    try:
        # Insert a waiting M1 targeting ses_disp_caller
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO messages (id, key, kind, sender, "to", body, delivery, wake, state, claims, created_at)
                   VALUES (10, 'm1:pass', 'steer', 'ses_disp_caller', 'ses_disp_caller', 'hi', 'steer', 'now', 'waiting', 0, 100.0)"""
            )

        rfd, wfd = os.pipe()
        wroom = _WatchableRoom(room, lambda: _PipeWatch(rfd))
        result_box: list[dict] = []

        def _worker():
            result_box.append(oc_seat.await_first_input_delivery(wroom, 10, "ses_disp_caller"))

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

        # Commit transition to passed and signal OS pipe wake (zero timer, zero sleep).
        with store.write("state") as tx:
            tx.execute(
                """UPDATE messages
                   SET state = 'passed', passed_to = 'ses_disp_caller', native_id = 'msg_1', passed_seq = 1
                   WHERE id = 10"""
            )
        os.write(wfd, b"w")
        t.join(timeout=5.0)
        os.close(wfd)
        assert not t.is_alive()
        assert wroom.armed_before_read is True
        assert result_box[0] == {
            "ok": True,
            "state": "passed",
            "id": 10,
            "passed_to": "ses_disp_caller",
            "native_id": "msg_1",
            "passed_seq": 1,
        }

        # Returned & not known are reported truthfully, never coerced.
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO messages (id, key, kind, sender, "to", body, delivery, wake, state, claims, returned_why, created_at)
                   VALUES (11, 'm1:ret', 'steer', 'ses_disp_caller', 'ses_disp_caller', 'hi', 'steer', 'now', 'returned', 0, 'sealed', 101.0)"""
            )
            tx.execute(
                """INSERT INTO messages (id, key, kind, sender, "to", body, delivery, wake, state, claims, created_at)
                   VALUES (12, 'm1:nk', 'steer', 'ses_disp_caller', 'ses_disp_caller', 'hi', 'steer', 'now', 'not known', 0, 102.0)"""
            )
        for mid, expected_state in ((11, "returned"), (12, "not known")):
            r2, w2 = os.pipe()
            try:
                out = oc_seat.await_first_input_delivery(_WatchableRoom(room, lambda fd=r2: _PipeWatch(fd)), mid, "ses_disp_caller")
                assert out["ok"] is False
                assert out["state"] == expected_state
            finally:
                os.close(w2)

        # Purged target while waiting exits immediately with session_deleted (never hangs; [ap:40QKKD] rev 4 §§2.1, 5.1).
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at, live_state)
                   VALUES ('ses_closed_target', 'opencode', 'worker', 'freestanding', 0, 0, 0, 100.0, 'stopped')"""
            )
            tx.execute(
                """INSERT INTO messages (id, key, kind, sender, "to", body, delivery, wake, state, claims, created_at)
                   VALUES (13, 'm1:wait_closed', 'steer', 'ses_disp_caller', 'ses_closed_target', 'hi', 'steer', 'now', 'waiting', 0, 106.0)"""
            )
        with store.write("purge") as tx:
            tx.execute(
                """INSERT INTO purges (target, engine, state, members_json)
                   VALUES ('ses_closed_target', 'opencode', 'purged', '[]')"""
            )
        r3, w3 = os.pipe()
        try:
            out_closed = oc_seat.await_first_input_delivery(
                _WatchableRoom(room, lambda: _PipeWatch(r3)), 13, "ses_closed_target"
            )
            assert out_closed["ok"] is False
            assert out_closed["state"] == "waiting"
            assert out_closed["reason"] == "session_deleted"
        finally:
            os.close(w3)

        # Watch error (RoomWatchError) refuses loudly naming last observed state, zero poll fallback, zero resend.
        class RoomWatchError(RuntimeError):
            pass

        class _BrokenWatch:
            def fileno(self):
                raise RoomWatchError("inotify descriptor lost")

            def close(self):
                pass

        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO messages (id, key, kind, sender, "to", body, delivery, wake, state, claims, created_at)
                   VALUES (14, 'm1:broken', 'steer', 'ses_disp_caller', 'ses_disp_caller', 'hi', 'steer', 'now', 'waiting', 0, 107.0)"""
            )
        with pytest.raises(oc_backend.SeatError) as exc_w:
            oc_seat.await_first_input_delivery(_WatchableRoom(room, _BrokenWatch), 14, "ses_disp_caller")
        assert exc_w.value.code == "watch_error"
        assert "waiting" in str(exc_w.value)
        assert "NOT resent" in str(exc_w.value)
    finally:
        store.close()


def test_dispatch_two_tx_invokes_x8_with_filler_modules_and_ring_target(monkeypatch):
    """CQ-3 U2-P5 carry: Tx2 opens registered X8 filler store_modules, sets ring_to/ring_key, and invokes X8 atomically."""
    from engine.desk import schema as desk_schema

    store, room = _setup_store()
    try:
        desk_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, seat, holds_seat, close_on_done, covered_seq, started_at)
                   VALUES ('ses_desk_disp', 'opencode', 'desk', 'freestanding', 'role:desk', 1, 0, 0, 100.0)"""
            )
            tx.execute(
                """INSERT INTO messages (id, key, kind, sender, "to", body, delivery, wake, state, passed_to, passed_seq, claims, created_at)
                   VALUES (50, 'ask:50', 'ask', 'ses_disp_caller', 'role:desk', 'Q?', 'queue', 'now', 'passed', 'ses_desk_disp', 1, 1, 100.0)"""
            )

        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_desk_run_1"})
        env = {"OPENCODE_SESSION_ID": "ses_desk_disp"}

        res = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="opencode",
            role="desk-run",
            program=None,
            socket="[ap:DGIFE2]",
            body=lambda sid: f"Desk run session {sid}",
            m1_key="desk-run:DK-20261215-000001",
            ring_to="role:desk",
            ring_key="desk-run-ring:DK-20261215-000001",
            dispatch_args={
                "run_id": "DK-20261215-000001",
                "from_messages": [50],
                "expected_items": [(50, 50, None)],
                "desk_label": "Desk-001",
            },
            requested_model="openai/gpt-6-sol",
            no_wait=True,
            env=env,
            catalog=_CATALOG,
            now=200.0,
        )
        assert res["deduped"] is False
        assert res["session"] == "ses_desk_run_1"
        assert res["x8"]["F6"]["run_id"] == "DK-20261215-000001"

        m1 = room.message(res["message_id"])["data"]
        assert m1["to"] == "ses_desk_run_1"
        assert m1["body"] == "Desk run session ses_desk_run_1"

        ring = room.message(res["ring_id"])["data"]
        assert ring["to"] == "role:desk"
        assert ring["key"] == "desk-run-ring:DK-20261215-000001"
        assert ring["wake"] == f"covered:{res['message_id']}"

        run_row = room.desk_run("DK-20261215-000001")["data"]
        assert run_row["state"] == "open"
        assert run_row["desk_session"] == "ses_desk_run_1"
        assert run_row["m1_message_id"] == res["message_id"]
        assert room.desk_open_item_for_root(50)["data"]["run_id"] == "DK-20261215-000001"
    finally:
        store.close()


def test_dispatch_two_tx_refusal_rolls_back_tx2_and_closes_session_via_i8(monkeypatch):
    """CQ-3 U2-P5 carry: any Tx2 StateRefused (e.g. X8 batch_changed_before_dispatch) rolls back Tx2 and closes W via I-8."""
    from engine.desk import schema as desk_schema

    store, room = _setup_store()
    try:
        desk_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, seat, holds_seat, close_on_done, covered_seq, started_at)
                   VALUES ('ses_desk_disp', 'opencode', 'desk', 'freestanding', 'role:desk', 1, 0, 0, 100.0)"""
            )
            tx.execute(
                """INSERT INTO messages (id, key, kind, sender, "to", body, delivery, wake, state, passed_to, passed_seq, claims, created_at)
                   VALUES (60, 'ask:60', 'ask', 'ses_disp_caller', 'role:desk', 'Q?', 'queue', 'now', 'passed', 'ses_desk_disp', 1, 1, 100.0)"""
            )

        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_desk_run_refused"})
        stopped = []
        monkeypatch.setattr(oc_seat, "_stop_session_engine",
                            lambda engine, sid, generation, **kw: stopped.append((engine, sid, generation)))
        env = {"OPENCODE_SESSION_ID": "ses_desk_disp"}

        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="desk-run",
                program=None,
                socket="[ap:DGIFE2]",
                body="Desk run",
                m1_key="desk-run:DK-20261215-000002",
                ring_to="role:desk",
                ring_key="desk-run-ring:DK-20261215-000002",
                dispatch_args={
                    "run_id": "DK-20261215-000002",
                    "from_messages": [60],
                    # Stale expected_items forces X8 batch_changed_before_dispatch inside Tx2.
                    "expected_items": [(999, 999, None)],
                    "desk_label": "Desk-002",
                },
                requested_model="openai/gpt-6-sol",
                no_wait=True,
                env=env,
                catalog=_CATALOG,
                now=250.0,
            )
        assert exc.value.code == "batch_changed_before_dispatch"

        # Tx2 rolled back completely: no M1, no ring, no desk_runs row.
        assert room.message_by_key("desk-run:DK-20261215-000002")["code"] == "not_found"
        assert room.message_by_key("desk-run-ring:DK-20261215-000002")["code"] == "not_found"
        assert room.desk_run("DK-20261215-000002")["data"] is None

        # [ap:40QKKD] rev 5 §§2.1, 2.2, 4.1: I-8 act-stops W with activity, not retired close fields.
        w_row = room.session("ses_desk_run_refused", live=False)["data"]
        assert w_row["live_state"] == "stopped"
        assert w_row["last_activity_at"] == 250.0
        assert w_row["ended_by_act"] is True
        assert stopped == [("opencode", "ses_desk_run_refused", None)]
    finally:
        store.close()


def test_standing_role_relaunch_uses_next_historical_number(monkeypatch):
    """A stopped first holder does not make an established standing seat a first bind again."""
    from engine.state import park_write_modules, sessions

    store, room = _setup_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET role='manager', seat='role:primary', seat_number=1, holds_seat=1 "
                "WHERE id='ses_disp_caller'"
            )
        created = iter(("ses_inbox_first", "ses_inbox_second"))
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": next(created)})
        env = {"OPENCODE_SESSION_ID": "ses_disp_caller"}

        def dispatch(key):
            return oc_seat.dispatch_two_tx(
                store=store, room=room, engine="opencode", role="inbox",
                program=None, socket=None, body="Read the inbox", m1_key=key,
                standing_role="inbox", requested_model="openai/gpt-6-sol",
                no_wait=True, env=env, catalog=_CATALOG,
            )

        first = dispatch("standing:first")
        assert room.session(first["session"], live=False)["data"]["seat_number"] == 1
        # [ap:40QKKD] rev 5 §§4.1, 5.5: the act-stop uses X22's module selector.
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(tx, session=first["session"], cause="act", by="ses_disp_caller", env=env)
        second = dispatch("standing:second")
        assert room.session(second["session"], live=False)["data"]["seat_number"] == 2
        assert room.seat("role:inbox")["data"]["holder"] == second["session"]
    finally:
        store.close()


def test_dispatch_two_tx_and_self_fork_auto_ring_use_waiter_address_for_and_dedup_with_oc_ring(monkeypatch, tmp_path):
    """Test #17 ([ap:5PS34L] Piece 5 · ONE canonical ring-parity proof shared with Launch [ap:X7XMQ5] §6.4): Cases A–F."""
    import inspect
    import oc_ring
    from engine.state import seat_write_modules, sessions as state_sessions

    cfg = tmp_path / "oc_config.json"
    cfg.write_text(json.dumps({"fork_context_limit": 0.8, "max_live_manager_forks": 5}), encoding="utf-8")
    store, room = _setup_store()
    try:
        prog = "[ap:PRG301]"
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, program, role, seat, seat_number, holds_seat, covered_seq, close_on_done, started_at) "
                "VALUES ('ses_cond_a1', 'opencode', ?, 'conductor', ?, 1, 1, 0, 0, 100.0)",
                (prog, f"program:{prog}"),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, program, role, holds_seat, covered_seq, close_on_done, started_at) "
                "VALUES ('ses_cond_a2', 'opencode', ?, 'conductor', 0, 0, 0, 101.0)",
                (prog,),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done, started_at) "
                "VALUES ('ses_prim_b1', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0, 100.0)"
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done, started_at) "
                "VALUES ('ses_prim_sup', 'opencode', 'manager', 'role:primary', 0, 0, 0, 0, 99.0)"
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, started_at) "
                "VALUES ('ses_prim_b2', 'opencode', 'manager', 0, 0, 0, 101.0)"
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, started_at) "
                "VALUES ('ses_dr_d1', 'opencode', 'desk-run', 0, 0, 0, 102.0)"
            )

        counter = {"n": 0}

        def fake_create(**kw):
            counter["n"] += 1
            return {"id": f"ses_p17_w_{counter['n']}"}

        monkeypatch.setattr(oc_client, "oc_create_session", fake_create)
        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda _sid, n=20, type=None: [
                {"id": "msg_now", "time": {}},
                {
                    "id": "msg_prev",
                    "time": {"completed": 1000},
                    "model": {"providerID": "openai", "id": "gpt-6-sol"},
                    "tokens": {"input": 10000, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                },
            ],
        )
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "openai", "id": "gpt-6-sol", "limit": {"context": 200000, "input": 100000}}],
        )
        monkeypatch.setattr(oc_client, "oc_session", lambda sid: {
            "id": sid, "location": {"directory": "/native/dispatch-context"},
        })
        monkeypatch.setattr(oc_client, "oc_fork", lambda _sid, before=None: {"id": f"ses_p17_fork_{counter['n'] + 1}"})

        # --- Case A: Seated Conductor holding program:[ap:P] -> auto-ring targets program:[ap:P], dedups with oc_ring, survives handover ---
        c1_env = {"OPENCODE_SESSION_ID": "ses_cond_a1"}
        res_a = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="opencode", role="worker", program=prog,
            socket="[ap:P17A1]", body="Work A", m1_key="p17:caseA:1",
            requested_model="openai/gpt-6-sol", no_wait=True, env=c1_env, catalog=_CATALOG,
        )
        assert res_a["ring_to"] == f"program:{prog}"
        ring_a = room.message(res_a["ring_id"])["data"]
        assert ring_a["to"] == f"program:{prog}"
        assert ring_a["key"] == f"ring:program:{prog}:{res_a['message_id']}"
        assert ring_a["wake"] == f"covered:{res_a['message_id']}"
        # Manual oc_ring.ring_on deduplicates cleanly (created=False, exact same id).
        dedup_a = oc_ring.ring_on(store, res_a["message_id"], env=c1_env)
        assert dedup_a["created"] is False and dedup_a["id"] == res_a["ring_id"] and dedup_a["to"] == f"program:{prog}"

        # Conductor self-fork (_run_opencode_self_fork) also targets program:[ap:P] and returns ring_to.
        counter["n"] += 1
        res_cf = oc_seat.start_conductor_self_fork(
            note="fork A", before="msg_now", no_wait=True, environ=c1_env, store=store, room=room, config_path=cfg, catalog=_CATALOG,
        )
        assert res_cf["ring_to"] == f"program:{prog}"
        ring_cf = room.message(res_cf["ring_id"])["data"]
        assert ring_cf["to"] == f"program:{prog}"
        assert ring_cf["key"] == f"ring:program:{prog}:{res_cf['message_id']}"
        assert oc_ring.ring_on(store, res_cf["message_id"], env=c1_env)["created"] is False

        # Handover from ses_cond_a1 -> ses_cond_a2: waiting ring stays addressed to program:[ap:P] (reaches successor)!
        with store.write(seat_write_modules()) as tx:
            state_sessions.seat(
                tx, seat=f"program:{prog}", session="ses_cond_a2", expect_holder="ses_cond_a1",
                first_input={"key": "p17:ho:cond", "kind": "steer", "sender": "ses_cond_a1", "body": "ho", "delivery": "steer"},
                caller="ses_cond_a1", env=c1_env, now=200.0,
            )
        assert room.message(res_a["ring_id"])["data"]["to"] == f"program:{prog}"
        assert oc_ring.ring_on(store, res_a["message_id"], env={"OPENCODE_SESSION_ID": "ses_cond_a2"})["created"] is False

        # --- Case B: Seated Manager holding role:primary -> auto-rings role:primary & deduplicates ---
        p1_env = {"OPENCODE_SESSION_ID": "ses_prim_b1"}
        res_b = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="opencode", role="worker", program=prog,
            socket="[ap:P17B1]", body="Work B", m1_key="p17:caseB:1",
            requested_model="openai/gpt-6-sol", no_wait=True, env=p1_env, catalog=_CATALOG,
        )
        assert res_b["ring_to"] == "role:primary"
        assert room.message(res_b["ring_id"])["data"]["to"] == "role:primary"
        assert oc_ring.ring_on(store, res_b["message_id"], env=p1_env)["created"] is False

        # --- Case C: Superseded primary (seat='role:primary', holds_seat=0) routes self-fork ring to raw caller_id ---
        counter["n"] += 1
        sup_env = {"OPENCODE_SESSION_ID": "ses_prim_sup"}
        res_c = oc_seat.start_manager_fork(
            title="superseded fork", before="msg_now", no_wait=True, environ=sup_env, store=store, room=room, config_path=cfg, catalog=_CATALOG,
        )
        assert res_c["ring_to"] == "ses_prim_sup"
        assert room.message(res_c["ring_id"])["data"]["to"] == "ses_prim_sup"

        # --- Case D: Unseated desk-run (holds_seat=0) + dedupe + seat_addr!=None return clean ring_to (no UnboundLocalError) ---
        dr_env = {"OPENCODE_SESSION_ID": "ses_dr_d1"}
        res_d = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="opencode", role="worker", program=prog,
            socket="[ap:P17D1]", body="Work D", m1_key="p17:caseD:1",
            requested_model="openai/gpt-6-sol", no_wait=True, env=dr_env, catalog=_CATALOG,
        )
        assert res_d["ring_to"] == "ses_dr_d1"
        assert room.message(res_d["ring_id"])["data"]["to"] == "ses_dr_d1"

        res_d_dup = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="opencode", role="worker", program=prog,
            socket="[ap:P17D1]", body="Work D", m1_key="p17:caseD:1",
            requested_model="openai/gpt-6-sol", no_wait=True, env=dr_env, catalog=_CATALOG,
        )
        assert res_d_dup["deduped"] is True and res_d_dup["ring_id"] is None and res_d_dup["ring_to"] is None

        res_stand = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="opencode", role="inbox", program=None,
            socket=None, body="Inbox boot", m1_key="p17:caseD:stand",
            standing_role="inbox", requested_model="openai/gpt-6-sol",
            no_wait=True, env=p1_env, catalog=_CATALOG,
        )
        assert res_stand["ring_id"] is None and res_stand["ring_to"] is None

        # --- Case E: Explicit ring_to="role:desk" preserved verbatim ---
        res_e = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="opencode", role="worker", program=prog,
            socket="[ap:P17E1]", body="Work E", m1_key="p17:caseE:1",
            requested_model="openai/gpt-6-sol", ring_to="role:desk",
            no_wait=True, env=p1_env, catalog=_CATALOG,
        )
        assert res_e["ring_to"] == "role:desk"
        assert room.message(res_e["ring_id"])["data"]["to"] == "role:desk"

        # --- Case F: Mechanical single-owner check ---
        seat_src = inspect.getsource(oc_seat)
        assert "_waiter_for_ring" not in seat_src
        sf_src = inspect.getsource(oc_seat._start_self_fork)
        assert '== "role:primary"' not in sf_src
        ring_waiter_src = inspect.getsource(oc_ring._waiter_for)
        assert "waiter_address_for" in ring_waiter_src
    finally:
        store.close()
