"""Real-owner failing-first and regression tests for Mail Range 1 ([ap:TDTYRZ] rev 4 / [ap:8YMOOA]).

Verifies operations.program_waits custody across F8 X5/X7, F6 X14 5-minute wake quantization,
Inbox carry-over, Desk.record_inbox_relay, oc_standing.wait_on, and oc_managers.read_dan_waits
using real private Store/Room/Mail/Desk/operations owners (zero mocked SQLite or fake doubles).
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from engine import identity
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import Desk
from engine.desk import schema as desk_schema
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.msg.worker import pass_one
from engine.operations import (
    clear_program_wait,
    create_opencode_restart_request,
    ensure as operations_ensure,
    fillers as ops_fillers,
    set_program_wait,
)
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import (
    StateRefused,
    programs,
    schema as state_schema,
    seal_write_modules,
    seat_write_modules,
    sessions,
)
from engine.store import Store
from engine.supervision import schema as supervision_schema
import oc_managers
import oc_standing

_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "anthropic", "provider": "anthropic"},
        "openai/gpt-6-sol": {"family": "openai", "provider": "openai"},
        "google/gemini-4-neon": {"family": "google", "provider": "google"},
    },
    "ladders": {},
}

_WITNESS = {"pid": 4242, "pid_start": 99001, "boot_id": "boot-r1-test"}


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _make_full_store() -> Store:
    scripts_dir = Path(__file__).resolve().parent
    assert Path(ops_fillers.__file__).resolve() == (scripts_dir / "engine" / "operations" / "fillers.py").resolve()
    assert identity.DEFAULT_OWNERSHIP_CONFIG.resolve() == (scripts_dir.parent / "config" / "field_ownership.toml").resolve()
    store = Store.memory()
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    operations_ensure(store)
    return store


def _seed_program(
    tx: Any,
    prog_id: str,
    *,
    kind: str = "full",
    lifecycle: str = "open",
) -> None:
    tx.execute(
        "INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle) "
        "VALUES (?, ?, 'Range 1 Test Prog', 100.0, 'mgr-1', '[]', ?)",
        (prog_id, kind, lifecycle),
    )


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    generation: int | None = None,
    close_on_done: int = 0,
    binding: str | None = None,
) -> None:
    if engine in ("claude", "antigravity"):
        if generation is None:
            generation = 1
        pid: int | None = 5001
        pid_start: int | None = 7001
        boot_id: str | None = "boot-r1-test"
    else:
        generation = None
        pid = None
        pid_start = None
        boot_id = None
    b_sha = _sha256(binding) if binding else None
    # [ap:40QKKD] rev 5 §2.1: live_state and last_activity_at replace retired close_requested_* columns.
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256,
            spool, read_offset, seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, live_state, last_activity_at,
            engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, ?, NULL, NULL, ?,
            'openai/gpt-6-sol', 'openai/gpt-6-sol', NULL, NULL,
            ?, ?, ?, ?, ?,
            NULL, NULL, ?, ?, ?, NULL,
            0, NULL, NULL,
            1000, 200000, 100.0,
            100.0, NULL, 'running', 100.0,
            NULL, ?, NULL, NULL, NULL, NULL, NULL,
            NULL, ?, NULL, '[]', NULL
        )""",
        (
            sid,
            engine,
            program,
            role,
            generation,
            pid,
            pid_start,
            boot_id,
            b_sha,
            seat,
            seat_number,
            holds_seat,
            None,
            close_on_done,
        ),
    )


def _seed_passed_message(tx: Any, *, key: str, to_sid: str, seq: int, sender: str = "mgr-1") -> int:
    return int(
        tx.execute(
            'INSERT INTO messages (key, kind, sender, "to", body, wake, delivery, created_at, '
            "state, claims, passed_to, passed_seq) "
            "VALUES (?, 'steer', ?, ?, 'go', 'now', 'steer', 100.0, 'passed', 1, ?, ?)",
            (key, sender, to_sid, to_sid, seq),
        ).lastrowid
    )


def _setup_app_cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str = "oc-manager-app") -> None:
    ns_link = tmp_path / f"ns_{unit}"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(identity.INIT_CGROUP_NS)
    cg = tmp_path / f"cg_{unit}"
    cg.write_text(f"0::/system.slice/{unit}.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)


# ------------------------------------------------------------------ R1.1


def test_quick_lead_done_auto_seal_preserves_program_waits_for_inbox() -> None:
    """R1.1: Quick-lead --done auto-seals and queues stop-done while preserving operations.program_waits."""
    store = _make_full_store()
    room = Room.over(store)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:QWAIT1]", kind="quick", lifecycle="open")
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1, seat_number=1)
            _seed_session(
                tx,
                "lead-q1",
                role="worker",
                program="[ap:QWAIT1]",
                seat="program:[ap:QWAIT1]",
                holds_seat=1,
                seat_number=1,
            )
            m_done = _seed_passed_message(tx, key="r1-q1-m1", to_sid="lead-q1", seq=1)

        primary_env = {"OPENCODE_SESSION_ID": "mgr-1"}
        set_program_wait(store, program="[ap:QWAIT1]", caller="mgr-1", env={}, now=200.0)

        stop_res = sessions.stop(store, caller="lead-q1", covers=m_done, kind="done", env={}, now=210.0)
        assert stop_res["changed"] is True
        assert stop_res["seal"] is not None and stop_res["seal"]["sealed"] is True

        # stop-done notice is queued to role:inbox on the 5-minute X14 boundary.
        notice = store.read("SELECT * FROM messages WHERE key = 'stop-done:[ap:QWAIT1]:lead-q1:1'")[0]
        assert notice["to"] == "role:inbox"
        assert notice["kind"] == "notice"
        assert notice["delivery"] == "steer"
        assert notice["state"] == "waiting"
        assert notice["wake"] == "at:300"

        # operations.program_waits stays intact across auto-seal for role:inbox and oc.sh managers.
        pw = room.program_wait("[ap:QWAIT1]")
        assert pw["ok"] is True
        assert pw["data"]["program"] == "[ap:QWAIT1]"
        listed = oc_standing.wait_on(None, store=store, room=room)
        assert [w["program"] for w in listed["waits"]] == ["[ap:QWAIT1]"]
        dan_waits = oc_managers.read_dan_waits(room)
        assert dan_waits["ok"] is True
        assert "[ap:QWAIT1]" in dan_waits["line"]
        assert "(at-once delivery deferred)" in dan_waits["line"]

        # [ap:40QKKD] rev 5 §2.1/§4.3/§8.1: close_requested is retired; auto-seal marks lead-q1 stopped
        # (ended_by_act=True, holds_seat=0), and a repeat stop on already-covered m_done is an idempotent
        # no-op that preserves operations.program_waits.
        lead_after = room.session("lead-q1", live=False)["data"]
        assert lead_after["live_state"] == "stopped"
        assert lead_after["ended_by_act"] is True
        assert lead_after["holds_seat"] == 0
        repeat_stop = sessions.stop(store, caller="lead-q1", covers=m_done, kind="done", env={}, now=211.0)
        assert repeat_stop == {"covered_seq": 1, "changed": False, "closes": [], "seal": None}
        assert room.program_wait("[ap:QWAIT1]")["ok"] is True

        # Explicit role:primary --clear removes the mark after relay.
        cleared = oc_standing.wait_on("[ap:QWAIT1]", clear=True, store=store, room=room, env=primary_env, now=220.0)
        assert cleared["action"] == {"program": "[ap:QWAIT1]", "cleared": True}
        assert cleared["waits"] == []
        assert room.program_wait("[ap:QWAIT1]")["code"] == "not_found"
    finally:
        store.close()


# ------------------------------------------------------------------ R1.2


def test_full_lead_done_and_lead_seal_preserve_program_waits() -> None:
    """R1.2: Full-lead --done (X5), kept quick-lead --done (X5), and lead seal (X7) all preserve program_waits, while X5 keeps restart transition."""
    store = _make_full_store()
    room = Room.over(store)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:FWAIT1]", kind="full", lifecycle="open")
            _seed_program(tx, "[ap:QKEPT1]", kind="quick", lifecycle="open")
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1, seat_number=1)
            _seed_session(
                tx,
                "lead-f1",
                engine="claude",
                role="conductor",
                program="[ap:FWAIT1]",
                seat="program:[ap:FWAIT1]",
                holds_seat=1,
                seat_number=1,
                generation=3,
                binding="bind-f1",
            )
            _seed_session(
                tx,
                "lead-qk",
                role="worker",
                program="[ap:QKEPT1]",
                seat="program:[ap:QKEPT1]",
                holds_seat=1,
                seat_number=1,
            )
            m_f_halted = _seed_passed_message(tx, key="r1-f1-h", to_sid="lead-f1", seq=1)
            m_f_done = _seed_passed_message(tx, key="r1-f1-d", to_sid="lead-f1", seq=2)
            m_qk_done = _seed_passed_message(tx, key="r1-qk-d", to_sid="lead-qk", seq=1)

        # Keep mark prevents quick-lead auto-seal so lead-qk exercises non-sealing X5.
        with store.write("mark") as tx:
            tx.execute(
                "INSERT INTO mark_marks (subject, kind, value, meta_json, set_at, cleared_at, version) "
                "VALUES ('program:[ap:QKEPT1]', 'keep', '', '{}', 150.0, NULL, 1)"
            )

        # Pre-existing wait row on [ap:FWAIT1] (older-cohort style) + primary-set row on [ap:QKEPT1].
        with store.write("operations") as tx:
            tx.execute(
                "INSERT INTO program_waits (program, waited_on_at, waited_on_by) "
                "VALUES ('[ap:FWAIT1]', 180.0, 'mgr-1')"
            )
        set_program_wait(store, program="[ap:QKEPT1]", caller="mgr-1", env={}, now=200.0)

        # Seed a waiting opencode_restart_request for mgr-1 to prove X5 still owns restart readiness.
        create_opencode_restart_request(store, request_id="req-r1-x5", caller="mgr-1", env={}, now=201.0)
        with store.write("state") as tx:
            m_mgr = _seed_passed_message(tx, key="r1-mgr-w", to_sid="mgr-1", seq=1, sender="lead-f1")

        lead_f1_env = {"CC_CONTEXT_GENERATION": "3", "CC_CONTEXT_BINDING": "bind-f1"}

        # Halted stop preserves program_waits.
        sessions.stop(store, caller="lead-f1", covers=m_f_halted, kind="halted", env=lead_f1_env, now=205.0)
        assert room.program_wait("[ap:FWAIT1]")["ok"] is True

        # Full-program lead --done (F8 X5) preserves program_waits and leaves program open.
        stop_f = sessions.stop(store, caller="lead-f1", covers=m_f_done, kind="done", env=lead_f1_env, now=210.0)
        assert stop_f["changed"] is True
        assert stop_f["seal"] is None
        assert room.program("[ap:FWAIT1]", live=False)["data"]["lifecycle"] == "open"
        assert room.program_wait("[ap:FWAIT1]")["ok"] is True

        # Repeated stop on already-covered input by still-open full lead is an idempotent no-op preserving the mark.
        repeat_f = sessions.stop(store, caller="lead-f1", covers=m_f_done, kind="done", env=lead_f1_env, now=210.5)
        assert repeat_f["changed"] is False
        assert room.program_wait("[ap:FWAIT1]")["ok"] is True

        # Kept quick-program lead --done (F8 X5, non-sealing) also preserves program_waits.
        stop_qk = sessions.stop(store, caller="lead-qk", covers=m_qk_done, kind="done", env={}, now=211.0)
        assert stop_qk["changed"] is True
        assert stop_qk["seal"] is None
        assert room.program_wait("[ap:QKEPT1]")["ok"] is True

        # Non-primary program lead calling programs.seal directly (F8 X7) seals program yet preserves program_waits.
        with store.write(seal_write_modules()) as tx:
            seal_res = programs.seal(tx, id="[ap:FWAIT1]", caller="lead-f1", env=lead_f1_env, now=215.0)
            assert seal_res["sealed"] is True
        assert room.program("[ap:FWAIT1]", live=False)["data"]["lifecycle"] == "sealed"
        assert room.program_wait("[ap:FWAIT1]")["ok"] is True

        # Unrelated X5 opencode_restart_requests waiting -> ready cleanup still operates untouched.
        sessions.stop(store, caller="mgr-1", covers=m_mgr, kind="waiting", env={}, now=220.0)
        req_row = room.opencode_restart_request("req-r1-x5")
        assert req_row["ok"] is True
        assert req_row["data"]["admission_state"] == "ready"
        assert req_row["data"]["ready_at"] == 220.0
    finally:
        store.close()


# ------------------------------------------------------------------ R1.3


def test_stop_done_preserves_x14_five_minute_wake_and_survives_inbox_carry() -> None:
    """R1.3: stop-done keeps F6 X14 5-min UTC wake, carries across Inbox handover, and relays --to primary with mark intact."""
    store = _make_full_store()
    room = Room.over(store)
    delivered: list[tuple[str, str]] = []

    def _fake_opencode_prompt(sid: str, text: str, *, delivery: str, id: str) -> tuple[int, dict[str, Any]]:
        delivered.append((sid, text))
        return (200, {"ok": True})

    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:CARRY1]", kind="quick", lifecycle="open")
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1, seat_number=1)
            _seed_session(tx, "inbox-1", role="inbox", seat="role:inbox", holds_seat=1, seat_number=1)
            _seed_session(tx, "inbox-2", role="inbox")
            _seed_session(
                tx,
                "lead-c1",
                role="worker",
                program="[ap:CARRY1]",
                seat="program:[ap:CARRY1]",
                holds_seat=1,
                seat_number=1,
            )
            m_inb1_first = _seed_passed_message(tx, key="seat-inbox-1", to_sid="inbox-1", seq=1)
            tx.execute(
                "UPDATE sessions SET seat_input = ?, covered_seq = 1 WHERE id = 'inbox-1'",
                (m_inb1_first,),
            )
            m_lead = _seed_passed_message(tx, key="r1-c1-m1", to_sid="lead-c1", seq=1)

        set_program_wait(store, program="[ap:CARRY1]", caller="mgr-1", env={}, now=1_700_000_100.0)

        # Non-boundary stop time: 1700000123.4 -> next 5-minute UTC boundary is 1700000400.
        stop_ts = 1_700_000_123.4
        expected_tick = (int(stop_ts) // 300 + 1) * 300
        assert expected_tick == 1_700_000_400

        stop_res = sessions.stop(store, caller="lead-c1", covers=m_lead, kind="done", env={}, now=stop_ts)
        assert stop_res["changed"] is True
        assert stop_res["seal"] is not None and stop_res["seal"]["sealed"] is True

        # Verify stop-done has untouched X14 5-minute wake and does not deliver early.
        stop_done_row = store.read("SELECT * FROM messages WHERE key = 'stop-done:[ap:CARRY1]:lead-c1:1'")[0]
        stop_done_id = int(stop_done_row["id"])
        assert stop_done_row["to"] == "role:inbox"
        assert stop_done_row["delivery"] == "steer"
        assert stop_done_row["wake"] == f"at:{expected_tick}"

        early = pass_one(
            store,
            stop_done_id,
            opencode_prompt=_fake_opencode_prompt,
            capture_self_witness=lambda _pid: dict(_WITNESS),
            catalog=_CATALOG,
            clock=lambda: float(expected_tick - 1),
        )
        assert early["claimed"] is False

        # At the 5-minute boundary, stop-done delivers to inbox-1.
        at_tick = pass_one(
            store,
            stop_done_id,
            opencode_prompt=_fake_opencode_prompt,
            capture_self_witness=lambda _pid: dict(_WITNESS),
            catalog=_CATALOG,
            clock=lambda: float(expected_tick),
        )
        assert at_tick["outcome"] == "passed"
        assert room.message(stop_done_id)["data"]["passed_to"] == "inbox-1"

        # inbox-1 closes without covering stop-done; role:primary seats inbox-2, carrying stop-done.
        with store.write(seat_write_modules()) as tx:
            seat_res = sessions.seat(
                tx,
                seat="role:inbox",
                session="inbox-2",
                expect_holder="inbox-1",
                first_input={
                    "key": "seat-inbox-2",
                    "kind": "steer",
                    "sender": "mgr-1",
                    "body": "Take over role:inbox",
                    "delivery": "steer",
                },
                caller="mgr-1",
                env={},
                handoff_close_outgoing=True,
                now=float(expected_tick + 5),
            )
        seat_input_id = int(seat_res["seat_input"])
        carry_rows = store.read("SELECT * FROM messages WHERE carry_of = ?", (stop_done_id,))
        assert len(carry_rows) == 1
        carry_id = int(carry_rows[0]["id"])
        assert carry_rows[0]["key"] == f"carry:{stop_done_id}"
        assert carry_rows[0]["to"] == "role:inbox"

        # Pass inbox-2's startup first_input, then pass the carried stop-done notice.
        pass_first = pass_one(
            store,
            seat_input_id,
            opencode_prompt=_fake_opencode_prompt,
            capture_self_witness=lambda _pid: dict(_WITNESS),
            catalog=_CATALOG,
            clock=lambda: float(expected_tick + 6),
        )
        assert pass_first["outcome"] == "passed"

        pass_carry = pass_one(
            store,
            carry_id,
            opencode_prompt=_fake_opencode_prompt,
            capture_self_witness=lambda _pid: dict(_WITNESS),
            catalog=_CATALOG,
            clock=lambda: float(expected_tick + 7),
        )
        assert pass_carry["outcome"] == "passed"
        assert room.message(carry_id)["data"]["passed_to"] == "inbox-2"

        # inbox-2 checks Room.program_wait / oc_standing.wait_on, sees [ap:CARRY1] active, and relays --to primary!
        assert room.program_wait("[ap:CARRY1]")["ok"] is True
        assert [w["program"] for w in oc_standing.wait_on(None, store=store, room=room)["waits"]] == ["[ap:CARRY1]"]

        relay_res = Desk(store).record_inbox_relay(
            "role:primary",
            [carry_id],
            key="wait-on-carry-relay",
            caller="inbox-2",
            env={},
            now=float(expected_tick + 10),
        )
        assert relay_res["created"] is True
        assert relay_res["roots"] == [stop_done_id]
        relayed_msg = room.message(relay_res["relay_message_id"])["data"]
        assert relayed_msg["to"] == "role:primary"

        # Desk.record_inbox_relay NEVER mutates operations.program_waits; mark remains for primary to clear after relay.
        assert room.program_wait("[ap:CARRY1]")["ok"] is True
    finally:
        store.close()


# ------------------------------------------------------------------ R1.4


def test_primary_seal_app_seal_and_explicit_clear_remove_program_waits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R1.4: Primary seal, attested App seal, and primary --clear remove program_waits; non-primary clear still refuses."""
    store = _make_full_store()
    room = Room.over(store)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:CLR001]", kind="full", lifecycle="open")
            _seed_program(tx, "[ap:CLR002]", kind="full", lifecycle="open")
            _seed_program(tx, "[ap:CLR003]", kind="quick", lifecycle="open")
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1, seat_number=1)
            _seed_session(tx, "wkr-1", role="worker", program="[ap:CLR003]")

        primary_env = {"OPENCODE_SESSION_ID": "mgr-1"}
        worker_env = {"OPENCODE_SESSION_ID": "wkr-1"}

        for pid in ("[ap:CLR001]", "[ap:CLR002]", "[ap:CLR003]"):
            set_program_wait(store, program=pid, caller="mgr-1", env={}, now=200.0)

        # 1. Manager (role:primary) programs.seal clears via F8 X7.
        with store.write(seal_write_modules()) as tx:
            s_pri = programs.seal(tx, id="[ap:CLR001]", caller="mgr-1", env={}, now=210.0)
            assert s_pri["sealed"] is True
        assert room.program_wait("[ap:CLR001]")["code"] == "not_found"
        # Repeat seal stays idempotent.
        with store.write(seal_write_modules()) as tx:
            s_pri_dup = programs.seal(tx, id="[ap:CLR001]", caller="mgr-1", env={}, now=211.0)
            assert s_pri_dup["already_sealed"] is True

        # 2. Dan's Manager App Seal press (attested app:oc-manager-app) clears via F8 X7.
        _setup_app_cgroup(tmp_path, monkeypatch, "oc-manager-app")
        with store.write(seal_write_modules()) as tx:
            s_app = programs.seal(
                tx,
                id="[ap:CLR002]",
                attested_actor=True,
                door="cloudflare_access:dan@example.com",
                env={},
                now=212.0,
            )
            assert s_app["sealed"] is True
        assert room.program_wait("[ap:CLR002]")["code"] == "not_found"

        # 3. Non-primary clear_program_wait and oc_standing.wait_on(--clear) refuse no_authority and keep mark.
        with pytest.raises(StateRefused) as exc_direct:
            clear_program_wait(store, program="[ap:CLR003]", caller="wkr-1", env={})
        assert exc_direct.value.code == "no_authority"
        with pytest.raises(oc_standing.StandingError) as exc_cli:
            oc_standing.wait_on("[ap:CLR003]", clear=True, store=store, room=room, env=worker_env, now=213.0)
        assert exc_cli.value.code == "no_authority"
        assert room.program_wait("[ap:CLR003]")["ok"] is True

        # 4. Primary explicit --clear removes [ap:CLR003], and repeat --clear is idempotent.
        clr1 = oc_standing.wait_on("[ap:CLR003]", clear=True, store=store, room=room, env=primary_env, now=214.0)
        assert clr1["action"] == {"program": "[ap:CLR003]", "cleared": True}
        assert clr1["waits"] == []
        assert room.program_wait("[ap:CLR003]")["code"] == "not_found"

        clr2 = oc_standing.wait_on("[ap:CLR003]", clear=True, store=store, room=room, env=primary_env, now=215.0)
        assert clr2["action"] == {"program": "[ap:CLR003]", "cleared": False}
    finally:
        store.close()


# ------------------------------------------------------------------ R1.5 (independent X7 lead-seal red proof)


def test_non_primary_lead_direct_seal_preserves_program_waits() -> None:
    """Direct programs.seal by a non-primary program lead (and non-string X7 caller) preserves program_waits."""
    store = _make_full_store()
    room = Room.over(store)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:LSEAL1]", kind="full", lifecycle="open")
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1, seat_number=1)
            _seed_session(
                tx,
                "lead-s1",
                role="conductor",
                program="[ap:LSEAL1]",
                seat="program:[ap:LSEAL1]",
                holds_seat=1,
                seat_number=1,
            )

        set_program_wait(store, program="[ap:LSEAL1]", caller="mgr-1", env={}, now=200.0)

        # Full-program lead calls programs.seal directly without holding role:primary -> seals, keeps mark.
        with store.write(seal_write_modules()) as tx:
            sres = programs.seal(tx, id="[ap:LSEAL1]", caller="lead-s1", env={}, now=210.0)
            assert sres["sealed"] is True
        assert room.program("[ap:LSEAL1]", live=False)["data"]["lifecycle"] == "sealed"
        assert room.program_wait("[ap:LSEAL1]")["ok"] is True

        # Direct F8 X7 hook rejects non-string / non-primary / non-app callers as a no-op.
        x7 = identity.load_extension_fillers().get_hook("F8", "X7")
        assert x7 is not None
        with store.write(("operations", "state")) as tx:
            x7(tx, program="[ap:LSEAL1]", caller=None, door=None, now=211.0)
            x7(tx, program="[ap:LSEAL1]", caller="lead-s1", door=None, now=212.0)
        assert room.program_wait("[ap:LSEAL1]")["ok"] is True
    finally:
        store.close()
