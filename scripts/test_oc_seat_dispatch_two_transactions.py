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
from engine.room import Room
from engine.state import programs, schema
from engine.store import Store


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

        # Target session close while waiting exits immediately with close fact (never hangs).
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at, close_requested_at, close_requested_by)
                   VALUES ('ses_closed_target', 'opencode', 'worker', 'freestanding', 0, 0, 0, 100.0, 105.0, 'ses_disp_caller')"""
            )
            tx.execute(
                """INSERT INTO messages (id, key, kind, sender, "to", body, delivery, wake, state, claims, created_at)
                   VALUES (13, 'm1:wait_closed', 'steer', 'ses_disp_caller', 'ses_closed_target', 'hi', 'steer', 'now', 'waiting', 0, 106.0)"""
            )
        r3, w3 = os.pipe()
        try:
            out_closed = oc_seat.await_first_input_delivery(
                _WatchableRoom(room, lambda: _PipeWatch(r3)), 13, "ses_closed_target"
            )
            assert out_closed["ok"] is False
            assert out_closed["state"] == "waiting"
            assert out_closed["close_requested_at"] == 105.0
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
