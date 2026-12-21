"""Unit 2 checkpoint 2e tests for Design §10.2 C7 Conductor handoff, Core X11, Author note 35, and Desk D-648 pt 2.

Private temporary / in-memory SQLite stores only; zero live-store touches.

Honestly pending integration legs (recorded, never stubbed green):
- Live `Store.write` post-COMMIT `state.wake` inotify wakeup via `Room.open_state_watch()` (owned by `2c-hooks`).
- Live Claude/Neon host `start_session` + `I-12` first-generation confirmation & route readback + `close_session`/`antigravity(operation='close')` (owned by Unit 3 `U3-P1`; unit-tested here with injected host replies over real Core `sessions.seat` + `x11_prove_protected_seating`).
- Live first-input gate enforcement by the pass loop (owned by Unit 4 `U4-P3`).
"""
from __future__ import annotations

import hashlib
import os
import threading
from typing import Any

import pytest

import oc_backend
import oc_client
import oc_handoff
from engine.room import Room
from engine.state import process as state_process, schema
from engine.store import Store


_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "openai/gpt-6.1-sol": {"family": "openai"},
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


def _live_witness() -> tuple[int, int, str]:
    w = state_process.capture_witness(os.getpid())
    assert w is not None
    return w["pid"], w["pid_start"], w["boot_id"]


def _seed_program_and_conductor(
    *,
    prog_id: str = "[ap:HND001]",
    kind: str | None = "full",
    lifecycle: str | None = "open",
    exclusions_json: str | None = "[]",
    outgoing_id: str = "ses_out_1",
    outgoing_engine: str = "opencode",
    outgoing_binding: str | None = None,
    seat_number: int = 1,
) -> tuple[Store, Room, dict[str, str]]:
    store = Store.memory()
    schema.ensure(store)
    from engine.login import schema as login_schema
    from engine.operations import schema as operations_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    operations_schema.ensure(store)
    binding_sha = hashlib.sha256(outgoing_binding.encode("utf-8")).hexdigest() if outgoing_binding else None
    gen = 1 if outgoing_engine != "opencode" else None
    boot_id = "boot-out" if outgoing_engine != "opencode" else None
    run_dir = "/tmp/run-out" if outgoing_engine != "opencode" else None
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle)
               VALUES (?, ?, 'Handoff Prog', 100.0, ?, ?, ?)""",
            (prog_id, kind, outgoing_id, exclusions_json, lifecycle),
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, generation, boot_id, binding_sha256,
                seat, seat_number, holds_seat, covered_seq, started_at, live_state,
                program_kind, run_dir, close_on_done
            ) VALUES (
                ?, ?, ?, NULL, NULL, 'conductor',
                NULL, 'openai/gpt-6.1-sol', ?, ?, ?,
                ?, ?, 1, 0, 100.0, 'running',
                'program', ?, 0
            )""",
            (
                outgoing_id,
                outgoing_engine,
                prog_id,
                gen,
                boot_id,
                binding_sha,
                f"program:{prog_id}",
                seat_number,
                run_dir,
            ),
        )
        # Seed passed message M-10 (covered by handoff) and M-11 (uncovered seat message to be carried).
        tx.execute(
            """INSERT INTO messages (id, key, kind, sender, "to", body, delivery, wake, state, passed_to, native_id, passed_seq, claims, created_at)
               VALUES (10, 'in:10', 'steer', 'ses_mgr', ?, 'first work', 'steer', 'now', 'passed', ?, 'nat10', 1, 1, 101.0)""",
            (f"program:{prog_id}", outgoing_id),
        )
        tx.execute(
            """INSERT INTO messages (id, key, kind, sender, "to", body, delivery, wake, state, passed_to, native_id, passed_seq, claims, created_at)
               VALUES (11, 'in:11', 'steer', 'ses_mgr', ?, 'carry me', 'steer', 'now', 'passed', ?, 'nat11', 2, 1, 102.0)""",
            (f"program:{prog_id}", outgoing_id),
        )
    if outgoing_engine == "claude":
        env = {
            "CC_CONTEXT_EXECUTION_ID": outgoing_id,
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": outgoing_binding or "",
        }
    elif outgoing_engine == "antigravity":
        env = {
            "AGY_CONTEXT_EXECUTION_ID": outgoing_id,
            "AGY_CONTEXT_GENERATION": "1",
            "AGY_CONTEXT_BINDING": outgoing_binding or "",
        }
    else:
        env = {"OPENCODE_SESSION_ID": outgoing_id}
    return store, Room.over(store), env


class _FakeHost:
    """In-memory host stub simulating U3-P1 launch/close (with I-12 confirmation)."""

    def __init__(
        self,
        store: Store,
        *,
        succ_id: str,
        engine: str,
        confirmed_model: str | None,
        route_supported: bool = True,
        alive: bool = True,
        generation: int = 1,
        after_insert=None,
    ):
        self.store = store
        self.succ_id = succ_id
        self.engine = engine
        self.confirmed_model = confirmed_model
        self.route_supported = route_supported
        self.alive = alive
        self.generation = generation
        self.after_insert = after_insert
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, **params):
        self.calls.append((method, dict(params)))
        if method == "launch" or (method == "antigravity" and params.get("operation") == "launch"):
            pid, pid_start, boot_id = _live_witness() if self.alive else (999999999, 1, "dead-boot-xyz")
            with self.store.write("state") as tx:
                tx.execute(
                    """INSERT INTO sessions (
                        id, engine, program, parent, role,
                        model, requested_model, generation, pid, pid_start, boot_id, binding_sha256,
                        seat, holds_seat, covered_seq, started_at, live_state, program_kind, run_dir, cwd, effort, close_on_done
                    ) VALUES (
                        ?, ?, ?, ?, 'conductor',
                        ?, ?, ?, ?, ?, ?, 'sha-succ',
                        ?, 0, 0, 200.0, 'running', 'program', '/tmp/run-succ', ?, ?, 0
                    )""",
                    (
                        self.succ_id,
                        self.engine,
                        params["program"],
                        params["parent"],
                        self.confirmed_model,
                        params["model"],
                        self.generation,
                        pid,
                        pid_start,
                        boot_id,
                        params["seat"],
                        params.get("cwd") or "/tmp/run-succ/workspace",
                        params["effort"],
                    ),
                )
            if self.after_insert is not None:
                self.after_insert()
            return {
                "session": self.succ_id,
                "generation": self.generation,
                "route_supported": self.route_supported,
            }
        if method == "close_session" or (method == "antigravity" and params.get("operation") == "close"):
            return {
                "status": "already_absent",
                "code": None,
                "reason": "close",
                "pids": [],
                "scope": "identity_carrying_only",
                "detail": "already_absent (test fixture)",
                "unknown_proc_entries": [],
            }
        raise AssertionError(f"unexpected host method {method!r}")


def test_stop_then_seat_with_carries_and_m1(monkeypatch):
    store, room, env = _seed_program_and_conductor()
    try:
        interrupted: list[str] = []
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_succ_2"})
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: interrupted.append(sid))

        res = oc_handoff.execute_handoff(
            program="[ap:HND001]",
            covers="M-10",
            model="openai/gpt-6.1-sol",
            variant="high",
            note_text="Handing off cleanly.",
            no_wait=True,
            store=store,
            room=room,
            catalog=_CATALOG,
            env=env,
            now=300.0,
        )
        assert res["ok"] is True
        assert res["covered_seq"] == 1
        assert res["successor"] == "ses_succ_2"
        assert res["seat_number"] == 2
        assert len(res["carries"]) == 1
        assert res["carries"][0]["carry_of"] == 11
        assert interrupted == []
        receipt = room.stop_receipts("ses_out_1")["items"][0]
        assert (receipt["finish_mode"], receipt["result"]) == ("after_turn", {"status": "no_abort", "engine": "opencode"})

        out_row = room.session("ses_out_1", live=False)["data"]
        assert out_row["stop_kind"] == "handoff"
        assert out_row["covered_seq"] == 1
        assert out_row["holds_seat"] is False
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.3: handoff_close_outgoing records act-stop (live_state/ended_by_act); close_requested_at retired.
        assert out_row["live_state"] == "stopped"
        assert out_row["ended_by_act"] is True
        assert out_row["stop_act_generation"] is None

        seat = room.seat("program:[ap:HND001]")["data"]
        assert seat["holder"] == "ses_succ_2"
        assert seat["seat_number"] == 2
        m1 = room.message(res["message_id"])["data"]
        body = m1["body"]
        assert "You are Conductor -002 of [ap:HND001]." in body
        assert "Handing off cleanly." in body
        expected_opening = oc_handoff._handoff_m1_body("[ap:HND001]", 2, None)
        assert body == f"{expected_opening}\n\nHanding off cleanly."
        assert body.startswith("You are Conductor -002 of [ap:HND001]. ")
        assert "[ap:QE4RXD]" in expected_opening
        assert "[ap:XUWU84]" in expected_opening
        assert "before any default memory read or fixture creation" in expected_opening
        assert 'oc.sh room program "[ap:HND001]"' in expected_opening
        assert expected_opening.index("[ap:QE4RXD]") < expected_opening.index('oc.sh room program "[ap:HND001]"')
        assert body.index(expected_opening) < body.index("\n\nHanding off cleanly.")
        assert "Resuming from" not in expected_opening
        assert "read it first" not in expected_opening
    finally:
        store.close()


@pytest.mark.parametrize(
    ("note_text", "expected_suffix"),
    [
        (None, None),
        ("", None),
        ("  Line 1: keep exact note.\nLine 2: preserve spaces.  ", "  Line 1: keep exact note.\nLine 2: preserve spaces.  "),
    ],
)
def test_handoff_m1_body_authority_first_note_variants(monkeypatch, note_text, expected_suffix):
    store, room, env = _seed_program_and_conductor()
    try:
        interrupted: list[str] = []
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_succ_m1"})
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: interrupted.append(sid))

        res = oc_handoff.execute_handoff(
            program="[ap:HND001]",
            covers="M-10",
            model="openai/gpt-6.1-sol",
            variant="high",
            note_text=note_text,
            no_wait=True,
            store=store,
            room=room,
            catalog=_CATALOG,
            env=env,
            now=300.0,
        )
        assert res["ok"] is True
        assert res["covered_seq"] == 1
        assert res["successor"] == "ses_succ_m1"
        assert res["seat_number"] == 2
        assert len(res["carries"]) == 1
        assert res["carries"][0]["carry_of"] == 11
        assert interrupted == []
        receipt = room.stop_receipts("ses_out_1")["items"][0]
        assert (receipt["finish_mode"], receipt["result"]) == ("after_turn", {"status": "no_abort", "engine": "opencode"})

        out_row = room.session("ses_out_1", live=False)["data"]
        assert out_row["stop_kind"] == "handoff"
        assert out_row["holds_seat"] is False
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.3: handoff_close_outgoing records act-stop; close_requested_at retired.
        assert out_row["live_state"] == "stopped"
        assert out_row["ended_by_act"] is True
        assert out_row["stop_act_generation"] is None

        seat = room.seat("program:[ap:HND001]")["data"]
        assert seat["holder"] == "ses_succ_m1"
        assert seat["seat_number"] == 2

        m1 = room.message(res["message_id"])["data"]
        body = m1["body"]
        opening = oc_handoff._handoff_m1_body("[ap:HND001]", 2, None)
        assert opening.startswith("You are Conductor -002 of [ap:HND001]. ")
        assert "[ap:QE4RXD]" in opening
        assert "[ap:XUWU84]" in opening
        assert "before any default memory read or fixture creation" in opening
        assert 'oc.sh room program "[ap:HND001]"' in opening
        assert "Resuming from" not in opening
        assert "ConductorState page" not in opening
        assert "read it first" not in opening
        assert opening.index("You are Conductor -002 of [ap:HND001].") < opening.index("[ap:QE4RXD]")
        assert opening.index("[ap:QE4RXD]") < opening.index('oc.sh room program "[ap:HND001]"')

        if expected_suffix is None:
            assert body == opening
            assert "\n\n" not in body
        else:
            assert body == f"{opening}\n\n{expected_suffix}"
            assert body.endswith(f"\n\n{expected_suffix}")
    finally:
        store.close()


def test_model_and_variant_required():
    store, room, env = _seed_program_and_conductor()
    try:
        with pytest.raises(oc_backend.SeatError) as exc_m:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model=None, variant="high",
                no_wait=True, store=store, room=room, catalog=_CATALOG, env=env,
            )
        assert exc_m.value.code == "model_required"

        with pytest.raises(oc_backend.SeatError) as exc_v:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="openai/gpt-6.1-sol", variant=None,
                no_wait=True, store=store, room=room, catalog=_CATALOG, env=env,
            )
        assert exc_v.value.code == "variant_required"
    finally:
        store.close()


def test_close_request_in_the_seating(monkeypatch):
    store, room, env = _seed_program_and_conductor()
    try:
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_succ_close"})
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: None)
        oc_handoff.execute_handoff(
            program="[ap:HND001]", covers="M-10", model="openai/gpt-6.1-sol", variant="high",
            no_wait=True, store=store, room=room, catalog=_CATALOG, env=env, now=300.0,
        )
        out_row = room.session("ses_out_1", live=False)["data"]
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.3: seating's handoff_close_outgoing records act-stop (live_state/ended_by_act) and stop records last_activity_at; close_requested_* retired.
        assert out_row["live_state"] == "stopped"
        assert out_row["ended_by_act"] is True
        assert out_row["stop_act_generation"] is None
        assert out_row["last_activity_at"] == 300.0
        assert "close_requested_at" not in out_row
        assert "close_requested_by" not in out_row
    finally:
        store.close()


def test_refuses_sealed_or_excluded_family_before_any_effect(monkeypatch):
    # Sealed program refuses before stop or successor create.
    store_s, room_s, env_s = _seed_program_and_conductor(lifecycle="sealed")
    try:
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (_ for _ in ()).throw(AssertionError("no effect")))
        with pytest.raises(oc_backend.SeatError) as exc_s:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="openai/gpt-6.1-sol", variant="high",
                no_wait=True, store=store_s, room=room_s, catalog=_CATALOG, env=env_s,
            )
        assert exc_s.value.code == "sealed"
        assert room_s.session("ses_out_1", live=False)["data"]["covered_seq"] == 0
    finally:
        store_s.close()

    # Excluded family refuses via Core X11 before stop or successor create.
    store_e, room_e, env_e = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        with pytest.raises(oc_backend.SeatError) as exc_e:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="deepseek/deepseek-4.1", variant="high",
                no_wait=True, store=store_e, room=room_e, catalog=_CATALOG, env=env_e,
            )
        assert exc_e.value.code == "not_proved"
        assert room_e.session("ses_out_1", live=False)["data"]["covered_seq"] == 0
    finally:
        store_e.close()


def test_losing_act_closes_its_successor(monkeypatch):
    """When another act takes the seat before step 4, the losing handoff closes its started successor via I-8."""
    store, room, env = _seed_program_and_conductor()
    try:
        interrupted: list[str] = []

        def fake_create(**kw):
            # Simulate concurrent holder swap before step 4 commits (outgoing loses seat while still open).
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_out_1'")
                tx.execute(
                    """INSERT INTO sessions (id, engine, program, role, program_kind, close_on_done, seat, seat_number, holds_seat, covered_seq, started_at)
                       VALUES ('ses_winner', 'opencode', '[ap:HND001]', 'conductor', 'program', 0, 'program:[ap:HND001]', 2, 1, 0, 250.0)"""
                )
            return {"id": "ses_loser_succ"}

        monkeypatch.setattr(oc_client, "oc_create_session", fake_create)
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: interrupted.append(sid))

        with pytest.raises(oc_backend.SeatError) as exc:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="openai/gpt-6.1-sol", variant="high",
                no_wait=True, store=store, room=room, catalog=_CATALOG, env=env, now=300.0,
            )
        assert exc.value.code == "holder_changed"
        # Losing successor is stopped via stop_session (act-stop) and interrupted; winner keeps seat.
        loser_row = room.session("ses_loser_succ", live=False)["data"]
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.1: stop_session writes live_state='stopped'/ended_by_act; close_requested_* retired.
        assert loser_row["live_state"] == "stopped"
        assert loser_row["ended_by_act"] is True
        assert loser_row["stop_act_generation"] is None
        assert loser_row["holds_seat"] is False
        assert "ses_loser_succ" in interrupted
        assert room.seat("program:[ap:HND001]")["data"]["holder"] == "ses_winner"
    finally:
        store.close()


def test_reads_no_kind(monkeypatch):
    """Handoff succeeds with programs.kind IS NULL and never invokes Room.program_kind."""
    store, room, env = _seed_program_and_conductor(kind=None)
    try:
        monkeypatch.setattr(room, "program_kind", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not read kind")))
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_nokind_succ"})
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: None)

        res = oc_handoff.execute_handoff(
            program="[ap:HND001]", covers="M-10", model="openai/gpt-6.1-sol", variant="high",
            no_wait=True, store=store, room=room, catalog=_CATALOG, env=env,
        )
        assert res["ok"] is True
        assert res["successor"] == "ses_nokind_succ"
    finally:
        store.close()


def test_m1_key_is_successor_id_and_seat_input(monkeypatch):
    store, room, env = _seed_program_and_conductor()
    try:
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_key_check"})
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: None)
        res = oc_handoff.execute_handoff(
            program="[ap:HND001]", covers="M-10", model="openai/gpt-6.1-sol", variant="high",
            no_wait=True, store=store, room=room, catalog=_CATALOG, env=env,
        )
        assert res["m1_key"] == "handoff:ses_key_check"
        succ_row = room.session("ses_key_check", live=False)["data"]
        assert succ_row["seat_input"] == res["message_id"]
        m1 = room.message_by_key("handoff:ses_key_check")["data"]
        assert m1["id"] == succ_row["seat_input"]
        assert m1["to"] == "ses_key_check"
    finally:
        store.close()


def test_protected_handoff_x11_all_three_engines(monkeypatch):
    """Protected program (`rule:no_chinese`) admits Claude, Neon, AND OpenCode GPT via Core X11 (Dan [ap:JN7YK8])."""
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: None)

    # 1. OpenCode GPT successor on protected program.
    store_oc, room_oc, env_oc = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_prot_oc"})
        res_oc = oc_handoff.execute_handoff(
            program="[ap:HND001]", covers="M-10", model="openai/gpt-6.1-sol", variant="high",
            no_wait=True, store=store_oc, room=room_oc, catalog=_CATALOG, env=env_oc,
        )
        assert res_oc["successor"] == "ses_prot_oc"
        assert res_oc["successor_engine"] == "opencode"
    finally:
        store_oc.close()

    # 2. Claude successor on protected program (I-12 confirmation + route_supported + alive).
    store_cc, room_cc, env_cc = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        fake_cc = _FakeHost(
            store_cc,
            succ_id="cc-prot-succ",
            engine="claude",
            confirmed_model="anthropic/claude-opus-5-5",
            route_supported=True,
            alive=True,
        )
        res_cc = oc_handoff.execute_handoff(
            program="[ap:HND001]", covers="M-10", model="anthropic/claude-opus-5-5", variant="xhigh",
            no_wait=True, store=store_cc, room=room_cc, host=fake_cc, catalog=_CATALOG, env=env_cc,
        )
        assert res_cc["successor"] == "cc-prot-succ"
        assert res_cc["successor_engine"] == "claude"
    finally:
        store_cc.close()

    # 3. Neon (Antigravity) successor on protected program (immutable setup receipt + alive).
    store_ag, room_ag, env_ag = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        fake_ag = _FakeHost(
            store_ag,
            succ_id="agy-prot-succ",
            engine="antigravity",
            confirmed_model="antigravity/gemini-4-neon",
            alive=True,
        )
        res_ag = oc_handoff.execute_handoff(
            program="[ap:HND001]", covers="M-10", model="antigravity/gemini-4-neon", variant="xhigh",
            no_wait=True, store=store_ag, room=room_ag, host=fake_ag, catalog=_CATALOG, env=env_ag,
        )
        assert res_ag["successor"] == "agy-prot-succ"
        assert res_ag["successor_engine"] == "antigravity"
    finally:
        store_ag.close()


def test_refuses_none_or_several_identities():
    store, room, _env = _seed_program_and_conductor()
    try:
        with pytest.raises(oc_backend.SeatError) as exc_none:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="openai/gpt-6.1-sol", variant="high",
                no_wait=True, store=store, room=room, catalog=_CATALOG, env={},
            )
        assert exc_none.value.code == "no_identity"

        with pytest.raises(oc_backend.SeatError) as exc_sev:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="openai/gpt-6.1-sol", variant="high",
                no_wait=True, store=store, room=room, catalog=_CATALOG,
                env={"OPENCODE_SESSION_ID": "ses_out_1", "CC_CONTEXT_EXECUTION_ID": "cc-other"},
            )
        assert exc_sev.value.code == "several_identities"
    finally:
        store.close()


# ---- Author note 35: five Claude protected-program cases (live I-12 host leg pending U3-P1) ----

def test_claude_protected_confirmation_names_no_model_refuses():
    """Author note 35 case 1: confirmation naming no model closes successor and leaves outgoing seated."""
    store, room, env = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        host = _FakeHost(store, succ_id="cc-nomodel", engine="claude", confirmed_model=None, route_supported=True)
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="anthropic/claude-opus-5-5", variant="xhigh",
                no_wait=True, store=store, room=room, host=host, catalog=_CATALOG, env=env,
            )
        assert exc.value.code == "not_proved"
        assert room.seat("program:[ap:HND001]")["data"]["holder"] == "ses_out_1"
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.1: failed Claude successor stopped via stop_session; close_requested_at retired.
        succ = room.session("cc-nomodel", live=False)["data"]
        assert succ["live_state"] == "stopped"
        assert succ["stop_act_generation"] == 1
        assert succ["ended_by_act"] is True
    finally:
        store.close()


def test_claude_protected_confirmed_model_excluded_refuses():
    """Author note 35 case 2: confirmed model excluded by program exclusions closes successor; outgoing keeps seat."""
    store, room, env = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        host = _FakeHost(store, succ_id="cc-exclm", engine="claude", confirmed_model="deepseek/deepseek-4.1", route_supported=True)
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="anthropic/claude-opus-5-5", variant="xhigh",
                no_wait=True, store=store, room=room, host=host, catalog=_CATALOG, env=env,
            )
        assert exc.value.code == "not_proved"
        assert room.seat("program:[ap:HND001]")["data"]["holder"] == "ses_out_1"
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.1: failed Claude successor stopped via stop_session; close_requested_at retired.
        succ = room.session("cc-exclm", live=False)["data"]
        assert succ["live_state"] == "stopped"
        assert succ["stop_act_generation"] == 1
        assert succ["ended_by_act"] is True
    finally:
        store.close()


def test_claude_protected_confirmation_other_route_refuses():
    """Author note 35 case 3: confirmation reporting unsupported route closes successor; outgoing keeps seat."""
    store, room, env = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        host = _FakeHost(store, succ_id="cc-badroute", engine="claude", confirmed_model="anthropic/claude-opus-5-5", route_supported=False)
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="anthropic/claude-opus-5-5", variant="xhigh",
                no_wait=True, store=store, room=room, host=host, catalog=_CATALOG, env=env,
            )
        assert exc.value.code == "not_proved"
        assert room.seat("program:[ap:HND001]")["data"]["holder"] == "ses_out_1"
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.1: failed Claude successor stopped via stop_session; close_requested_at retired.
        succ = room.session("cc-badroute", live=False)["data"]
        assert succ["live_state"] == "stopped"
        assert succ["stop_act_generation"] == 1
        assert succ["ended_by_act"] is True
    finally:
        store.close()


def test_claude_protected_successor_gone_before_answer_refuses():
    """Author note 35 case 4: successor process gone before step 3 check closes successor; outgoing keeps seat."""
    store, room, env = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        host = _FakeHost(store, succ_id="cc-gone", engine="claude", confirmed_model="anthropic/claude-opus-5-5", route_supported=True, alive=False)
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="anthropic/claude-opus-5-5", variant="xhigh",
                no_wait=True, store=store, room=room, host=host, catalog=_CATALOG, env=env,
            )
        assert exc.value.code == "not_proved"
        assert room.seat("program:[ap:HND001]")["data"]["holder"] == "ses_out_1"
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.1: failed Claude successor stopped via stop_session; close_requested_at retired.
        succ = room.session("cc-gone", live=False)["data"]
        assert succ["live_state"] == "stopped"
        assert succ["stop_act_generation"] == 1
        assert succ["ended_by_act"] is True
    finally:
        store.close()


def test_claude_protected_exclusion_committed_between_steps_3_and_4_refuses(monkeypatch):
    """Author note 35 case 5: exclusion forbidding confirmed model committed between steps 3 and 4 refuses at step 4."""
    store, room, env = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        host = _FakeHost(store, succ_id="cc-tighten", engine="claude", confirmed_model="anthropic/claude-opus-5-5", route_supported=True)
        orig_session = room.session
        injected = False

        def session_then_tighten(sid, **kw):
            nonlocal injected
            ans = orig_session(sid, **kw)
            if sid == "cc-tighten" and kw.get("live") is True and not injected:
                injected = True
                with store.write("state") as tx:
                    tx.execute("UPDATE programs SET excluded_families = '[\"claude\"]' WHERE id = '[ap:HND001]'")
            return ans

        monkeypatch.setattr(room, "session", session_then_tighten)
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="anthropic/claude-opus-5-5", variant="xhigh",
                no_wait=True, store=store, room=room, host=host, catalog=_CATALOG, env=env,
            )
        assert exc.value.code == "not_proved"
        assert room.seat("program:[ap:HND001]")["data"]["holder"] == "ses_out_1"
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.1: failed Claude successor stopped via stop_session; close_requested_at retired.
        succ = room.session("cc-tighten", live=False)["data"]
        assert succ["live_state"] == "stopped"
        assert succ["stop_act_generation"] == 1
        assert succ["ended_by_act"] is True
    finally:
        store.close()


# ---- Step 3 -> Step 4 compare-and-set race checks (rev 16) ----

def test_new_generation_between_steps_3_and_4_refuses(monkeypatch):
    store, room, env = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        host = _FakeHost(store, succ_id="cc-genrace", engine="claude", confirmed_model="anthropic/claude-opus-5-5", route_supported=True)
        orig_session = room.session
        injected = False

        def session_then_advance(sid, **kw):
            nonlocal injected
            ans = orig_session(sid, **kw)
            if sid == "cc-genrace" and kw.get("live") is True and not injected:
                injected = True
                with store.write("state") as tx:
                    tx.execute("UPDATE sessions SET generation = 2 WHERE id = 'cc-genrace'")
            return ans

        monkeypatch.setattr(room, "session", session_then_advance)
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="anthropic/claude-opus-5-5", variant="xhigh",
                no_wait=True, store=store, room=room, host=host, catalog=_CATALOG, env=env,
            )
        assert exc.value.code == "not_proved"
        assert room.seat("program:[ap:HND001]")["data"]["holder"] == "ses_out_1"
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.1: failed Claude successor stopped via stop_session (generation 2); close_requested_at retired.
        succ = room.session("cc-genrace", live=False)["data"]
        assert succ["live_state"] == "stopped"
        assert succ["stop_act_generation"] == 2
        assert succ["ended_by_act"] is True
    finally:
        store.close()


def test_model_set_null_between_steps_3_and_4_refuses(monkeypatch):
    store, room, env = _seed_program_and_conductor(exclusions_json='["rule:no_chinese"]')
    try:
        host = _FakeHost(store, succ_id="cc-nullrace", engine="claude", confirmed_model="anthropic/claude-opus-5-5", route_supported=True)
        orig_session = room.session
        injected = False

        def session_then_null_model(sid, **kw):
            nonlocal injected
            ans = orig_session(sid, **kw)
            if sid == "cc-nullrace" and kw.get("live") is True and not injected:
                injected = True
                with store.write("state") as tx:
                    tx.execute("UPDATE sessions SET model = NULL WHERE id = 'cc-nullrace'")
            return ans

        monkeypatch.setattr(room, "session", session_then_null_model)
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="anthropic/claude-opus-5-5", variant="xhigh",
                no_wait=True, store=store, room=room, host=host, catalog=_CATALOG, env=env,
            )
        assert exc.value.code == "not_proved"
        assert room.seat("program:[ap:HND001]")["data"]["holder"] == "ses_out_1"
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.1: failed Claude successor stopped via stop_session; close_requested_at retired.
        succ = room.session("cc-nullrace", live=False)["data"]
        assert succ["live_state"] == "stopped"
        assert succ["stop_act_generation"] == 1
        assert succ["ended_by_act"] is True
    finally:
        store.close()


def test_exclusions_turning_not_empty_between_steps_3_and_4_refuses():
    """Program starts unprotected ([]), so step 3 holds no g/proof; turning exclusions non-empty before step 4 refuses."""
    store, room, env = _seed_program_and_conductor(exclusions_json="[]")
    try:
        def flip_exclusions():
            with store.write("state") as tx:
                tx.execute("UPDATE programs SET excluded_families = '[\"rule:no_chinese\"]' WHERE id = '[ap:HND001]'")

        host = _FakeHost(
            store,
            succ_id="cc-fliprace",
            engine="claude",
            confirmed_model="anthropic/claude-opus-5-5",
            route_supported=True,
            after_insert=flip_exclusions,
        )
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_handoff.execute_handoff(
                program="[ap:HND001]", covers="M-10", model="anthropic/claude-opus-5-5", variant="xhigh",
                no_wait=True, store=store, room=room, host=host, catalog=_CATALOG, env=env,
            )
        assert exc.value.code == "not_proved"
        assert room.seat("program:[ap:HND001]")["data"]["holder"] == "ses_out_1"
        # [ap:40QKKD] rev 5 §2.1/§2.2/§4.1: failed Claude successor stopped via stop_session; close_requested_at retired.
        succ = room.session("cc-fliprace", live=False)["data"]
        assert succ["live_state"] == "stopped"
        assert succ["stop_act_generation"] == 1
        assert succ["ended_by_act"] is True
        assert ("close_session", {
            "session_id": "cc-fliprace", "generation": 1,
            "stop_id": room.stop_receipts("cc-fliprace")["items"][0]["stop_id"],
        }) in host.calls
    finally:
        store.close()


def test_handoff_close_routes_claude_and_neon_with_closed_generation(monkeypatch):
    """[ap:A38GSN]: Claude close calls close_session(session_id, generation); Neon calls antigravity(operation='close')."""
    store_cc, room_cc, env_cc = _seed_program_and_conductor(
        outgoing_id="cc-out-gen3", outgoing_engine="claude", outgoing_binding="tok-1", exclusions_json="[]",
    )
    try:
        with store_cc.write("state") as tx:
            tx.execute("UPDATE sessions SET generation = 3 WHERE id = 'cc-out-gen3'")
        env_cc["CC_CONTEXT_GENERATION"] = "3"
        host_cc = _FakeHost(store_cc, succ_id="cc-succ-1", engine="claude", confirmed_model="anthropic/claude-opus-5-5")
        res_cc = oc_handoff.execute_handoff(
            program="[ap:HND001]", covers="M-10", model="anthropic/claude-opus-5-5", variant="high",
            no_wait=True, store=store_cc, room=room_cc, host=host_cc, catalog=_CATALOG, env=env_cc,
        )
        assert res_cc["ok"] is True
        assert ("close_session", {
            "session_id": "cc-out-gen3", "generation": 3,
            "stop_id": room_cc.stop_receipts("cc-out-gen3")["items"][0]["stop_id"],
        }) in host_cc.calls
    finally:
        store_cc.close()

    store_ag, room_ag, env_ag = _seed_program_and_conductor(
        outgoing_id="agy-out-gen4", outgoing_engine="antigravity", outgoing_binding="tok-1", exclusions_json="[]",
    )
    try:
        with store_ag.write("state") as tx:
            tx.execute("UPDATE sessions SET generation = 4 WHERE id = 'agy-out-gen4'")
        env_ag["AGY_CONTEXT_GENERATION"] = "4"
        host_ag = _FakeHost(
            store_ag, succ_id="agy-succ-1", engine="antigravity",
            confirmed_model="antigravity/gemini-4-neon", generation=2,
        )
        res_ag = oc_handoff.execute_handoff(
            program="[ap:HND001]", covers="M-10", model="antigravity/gemini-4-neon", variant="xhigh",
            no_wait=True, store=store_ag, room=room_ag, host=host_ag, catalog=_CATALOG, env=env_ag,
        )
        assert res_ag["ok"] is True
        assert (
            "antigravity",
            {"operation": "close", "session_id": "agy-out-gen4", "generation": 4,
             "stop_id": room_ag.stop_receipts("agy-out-gen4")["items"][0]["stop_id"]},
        ) in host_ag.calls
    finally:
        store_ag.close()


def test_handoff_m1_delivery_watch_reports_passed_without_timer(monkeypatch):
    """Desk D-648 pt 2: step 5 arms Room.open_state_watch() before reading M1 and confirms passed before step 6."""
    store, room, env = _seed_program_and_conductor()
    try:
        interrupted: list[str] = []
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_watch_succ"})
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: interrupted.append(sid))

        rfd, wfd = os.pipe()
        wroom = _WatchableRoom(room, lambda: _PipeWatch(rfd))
        result_box: list[dict] = []

        def _run():
            result_box.append(
                oc_handoff.execute_handoff(
                    program="[ap:HND001]",
                    covers="M-10",
                    model="openai/gpt-6.1-sol",
                    variant="high",
                    no_wait=False,
                    store=store,
                    room=wroom,
                    catalog=_CATALOG,
                    env=env,
                    now=400.0,
                )
            )

        t = threading.Thread(target=_run, daemon=True)
        t.start()

        while True:
            rows = store.read("SELECT id FROM messages WHERE key = 'handoff:ses_watch_succ'")
            if rows:
                m1_id = rows[0]["id"]
                break
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_watch_succ', native_id='nat_h1', passed_seq=1 WHERE id=?",
                (m1_id,),
            )
        os.write(wfd, b"x")
        t.join(timeout=5.0)
        os.close(wfd)
        assert not t.is_alive()
        assert wroom.armed_before_read is True
        assert result_box[0]["delivery"] == {
            "ok": True,
            "state": "passed",
            "id": m1_id,
            "passed_to": "ses_watch_succ",
            "native_id": "nat_h1",
            "passed_seq": 1,
        }
        assert interrupted == []
        receipt = room.stop_receipts("ses_out_1")["items"][0]
        assert (receipt["finish_mode"], receipt["result"]) == ("after_turn", {"status": "no_abort", "engine": "opencode"})
    finally:
        store.close()
