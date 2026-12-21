"""Unit 6 6b part 1 (U6-P3, R14): I-3 in-transaction fences across all 12 Allocator mutators and CLIs."""
from __future__ import annotations

import asyncio
import inspect
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from engine.alloc.store import Allocator  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_allocator_queue  # noqa: E402
import oc_allocator_statements  # noqa: E402


def _setup_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.program / Room.session read purges for purge_state.
    purge_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        for pid in ("[ap:PROG01]", "[ap:OTHER1]"):
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) VALUES (?, 'full', ?, 'open', '[]')",
                (pid, f"Program {pid}"),
            )
        # [ap:40QKKD] rev 5 §2.1: close_requested_at retired; seed live_state ('running' / 'stopped').
        sessions = [
            ("ses_primary", "opencode", None, "manager", "role:primary", 1, "running"),
            ("ses_alloc", "opencode", None, "allocator", "role:allocator", 1, "running"),
            ("ses_cond1", "opencode", "[ap:PROG01]", "conductor", "program:[ap:PROG01]", 1, "running"),
            ("ses_cond2", "opencode", "[ap:OTHER1]", "conductor", "program:[ap:OTHER1]", 1, "running"),
            ("ses_unseated", "opencode", "[ap:PROG01]", "worker", None, 0, "running"),
            ("ses_retired", "opencode", "[ap:PROG01]", "conductor", "program:[ap:PROG01]", 0, "running"),
            ("ses_stopped", "opencode", None, "manager", "role:primary", 0, "stopped"),
        ]
        for sid, engine, prog, role, seat, holds_seat, live_state in sessions:
            tx.execute(
                """
                INSERT INTO sessions
                    (id, engine, program, role, seat, holds_seat, covered_seq, live_state, close_on_done)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, 0)
                """,
                (sid, engine, prog, role, seat, holds_seat, live_state),
            )
    return store


def test_every_mutator_needs_its_seat_in_transaction():
    """All 12 Allocator mutators enforce I-3 check_caller + holds inside Store.write('alloc') and R14 uniqueness."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        empty_env: dict[str, str] = {}

        # 1. No identity -> StateRefused(no_identity)
        with pytest.raises(StateRefused) as err:
            alloc.create_queue_entry(
                row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
                env=empty_env,
            )
        assert err.value.code == "no_identity"

        # 2. Unknown session -> no_session_row; env/caller disagreement -> identity_mismatch;
        # stopped unseated session passes check_caller ([ap:40QKKD] rev 5 §1.1 B C1 / §2.1 / §4.1:
        # close_requested retired) and refuses no_authority at the seat-hold check.
        with pytest.raises(StateRefused) as err:
            alloc.create_queue_entry(
                row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
                caller="ses_missing",
                env=empty_env,
            )
        assert err.value.code == "no_session_row"

        with pytest.raises(StateRefused) as err:
            alloc.create_queue_entry(
                row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
                caller="ses_primary",
                env={"OPENCODE_SESSION_ID": "ses_alloc"},
            )
        assert err.value.code == "identity_mismatch"

        with pytest.raises(StateRefused) as err:
            alloc.create_queue_entry(
                row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
                caller="ses_stopped",
                env=empty_env,
            )
        assert err.value.code == "no_authority"

        # 3. Unseated / retired / other-program conductor -> no_authority on create_queue_entry
        for bad_caller in ("ses_unseated", "ses_retired", "ses_cond2"):
            with pytest.raises(StateRefused) as err:
                alloc.create_queue_entry(
                    row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
                    caller=bad_caller,
                    env=empty_env,
                )
            assert err.value.code == "no_authority"
        assert store.read("SELECT * FROM alloc_queue") == []

        # Malformed program handle refuses loudly
        with pytest.raises(ValueError, match="program AP handle"):
            alloc.create_queue_entry(
                row={"queue_key": "bad", "program": "not-an-ap", "class": "important", "care": "strict"},
                caller="ses_primary",
                env=empty_env,
            )

        # 4. Program's own Conductor succeeds on queue, hold, lift, spike, and own program ladder
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            caller="ses_cond1",
            env=empty_env,
        )
        # Other program's conductor refused on set_queue_entry and remove_queue_entry
        with pytest.raises(StateRefused) as err:
            alloc.set_queue_entry(queue_key="[ap:PROG01]", row={"class": "critical"}, caller="ses_cond2", env=empty_env)
        assert err.value.code == "no_authority"
        with pytest.raises(StateRefused) as err:
            alloc.remove_queue_entry(queue_key="[ap:PROG01]", caller="ses_cond2", env=empty_env)
        assert err.value.code == "no_authority"

        alloc.set_queue_entry(
            queue_key="[ap:PROG01]",
            row={"class": "critical"},
            expected_version=1,
            caller="ses_cond1",
            env=empty_env,
        )

        # Hold: create, set, lift fenced
        with pytest.raises(StateRefused) as err:
            alloc.create_hold(
                row={
                    "hold_id": "h-bad",
                    "queue_key": "[ap:PROG01]",
                    "program": "[ap:PROG01]",
                    "release_kind": "manual",
                    "reason_text": "nope",
                },
                caller="ses_cond2",
                env=empty_env,
            )
        assert err.value.code == "no_authority"

        alloc.create_hold(
            row={
                "hold_id": "h-1",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "manual",
                "reason_text": "paused",
            },
            caller="ses_cond1",
            env=empty_env,
        )
        with pytest.raises(StateRefused) as err:
            alloc.set_hold(hold_id="h-1", row={"reason_text": "tamper"}, caller="ses_cond2", env=empty_env)
        assert err.value.code == "no_authority"
        alloc.set_hold(
            hold_id="h-1",
            row={"reason_text": "still paused"},
            expected_version=1,
            caller="ses_cond1",
            env=empty_env,
        )
        with pytest.raises(StateRefused) as err:
            alloc.lift_hold(hold_id="h-1", reason="tamper", caller="ses_cond2", env=empty_env)
        assert err.value.code == "no_authority"
        lifted = alloc.lift_hold(hold_id="h-1", reason="resume now", expected_version=2, caller="ses_cond1", env=empty_env)
        assert lifted["released_by"] == "ses_cond1"
        assert lifted["updated_by"] == "ses_cond1"

        # Spike: create and set fenced
        with pytest.raises(StateRefused) as err:
            alloc.create_spike(
                row={
                    "spike_id": "spk-bad",
                    "label": "burst",
                    "starts_at": 1000.0,
                    "release_by": 2000.0,
                    "pace": 0.5,
                    "state": "pending",
                },
                programs=["[ap:PROG01]"],
                caller="ses_cond2",
                env=empty_env,
            )
        assert err.value.code == "no_authority"
        alloc.create_spike(
            row={
                "spike_id": "spk-1",
                "label": "burst",
                "starts_at": 1000.0,
                "release_by": 2000.0,
                "pace": 0.5,
                "state": "pending",
            },
            programs=["[ap:PROG01]"],
            families=["claude"],
            caller="ses_cond1",
            env=empty_env,
        )
        with pytest.raises(StateRefused) as err:
            alloc.set_spike(spike_id="spk-1", state="expired", caller="ses_cond2", env=empty_env)
        assert err.value.code == "no_authority"
        alloc.set_spike(spike_id="spk-1", state="expired", expected_version=1, caller="ses_cond1", env=empty_env)

        # Program-scoped ladder: own conductor admitted, R14 rejects duplicate role on second ladder
        alloc.create_ladder(
            row={
                "ladder_id": "prog:PROG01:a",
                "scope_kind": "program",
                "scope_key": "[ap:PROG01]",
                "ladder_name": "a",
                "roles_json": ["implementer"],
                "enabled": 1,
                "pinned": 0,
            },
            caller="ses_cond1",
            env=empty_env,
        )
        with pytest.raises(StateRefused) as err:
            alloc.create_ladder(
                row={
                    "ladder_id": "prog:PROG01:b",
                    "scope_kind": "program",
                    "scope_key": "[ap:PROG01]",
                    "ladder_name": "b",
                    "roles_json": ["Implementer"],
                    "enabled": 1,
                    "pinned": 0,
                },
                caller="ses_primary",
                env=empty_env,
            )
        assert err.value.code == "ladder_role_taken"

        # Second ladder for a different role succeeds; set_ladder adding the taken role refuses ladder_role_taken
        alloc.create_ladder(
            row={
                "ladder_id": "prog:PROG01:b",
                "scope_kind": "program",
                "scope_key": "[ap:PROG01]",
                "ladder_name": "b",
                "roles_json": ["auditor"],
                "enabled": 1,
                "pinned": 0,
            },
            caller="ses_cond1",
            env=empty_env,
        )
        with pytest.raises(StateRefused) as err:
            alloc.set_ladder(
                ladder_id="prog:PROG01:b",
                row={"roles_json": ["implementer"]},
                expected_version=1,
                caller="ses_cond1",
                env=empty_env,
            )
        assert err.value.code == "ladder_role_taken"

        # Rungs and remove_ladder fenced
        with pytest.raises(StateRefused) as err:
            alloc.set_ladder_rungs(
                ladder_id="prog:PROG01:a",
                rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-opus55-high"}],
                caller="ses_cond2",
                env=empty_env,
            )
        assert err.value.code == "no_authority"
        alloc.set_ladder_rungs(
            ladder_id="prog:PROG01:a",
            rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-opus55-high"}],
            expected_version=1,
            caller="ses_cond1",
            env=empty_env,
        )
        with pytest.raises(StateRefused) as err:
            alloc.remove_ladder(ladder_id="prog:PROG01:a", caller="ses_cond2", env=empty_env)
        assert err.value.code == "no_authority"
        alloc.remove_ladder(ladder_id="prog:PROG01:a", expected_version=2, caller="ses_cond1", env=empty_env)
        alloc.remove_ladder(ladder_id="prog:PROG01:b", expected_version=1, caller="ses_cond1", env=empty_env)
        alloc.remove_queue_entry(queue_key="[ap:PROG01]", expected_version=2, caller="ses_cond1", env=empty_env)
    finally:
        store.close()


def test_ladder_act_needs_primary():
    """Global ladders admit role:primary only (role:allocator and program seats refused); program ladders admit primary or own program seat."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        empty_env: dict[str, str] = {}

        # role:allocator and program conductor are refused on global ladder creation
        for caller in ("ses_alloc", "ses_cond1", "ses_unseated"):
            with pytest.raises(StateRefused) as err:
                alloc.create_ladder(
                    row={
                        "ladder_id": "global:core",
                        "scope_kind": "global",
                        "scope_key": "*",
                        "ladder_name": "core",
                        "roles_json": ["implementer"],
                        "enabled": 1,
                        "pinned": 0,
                    },
                    caller=caller,
                    env=empty_env,
                )
            assert err.value.code == "no_authority", caller

        # role:primary creates global ladder
        alloc.create_ladder(
            row={
                "ladder_id": "global:core",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "core",
                "roles_json": ["implementer"],
                "enabled": 1,
                "pinned": 0,
            },
            caller="ses_primary",
            env=empty_env,
        )

        # role:allocator and conductor refused on set_ladder, set_ladder_rungs, remove_ladder for global ladder
        for caller in ("ses_alloc", "ses_cond1"):
            with pytest.raises(StateRefused) as err:
                alloc.set_ladder(ladder_id="global:core", row={"pinned": 1}, caller=caller, env=empty_env)
            assert err.value.code == "no_authority"
            with pytest.raises(StateRefused) as err:
                alloc.set_ladder_rungs(
                    ladder_id="global:core",
                    rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-opus55-high"}],
                    caller=caller,
                    env=empty_env,
                )
            assert err.value.code == "no_authority"
            with pytest.raises(StateRefused) as err:
                alloc.remove_ladder(ladder_id="global:core", caller=caller, env=empty_env)
            assert err.value.code == "no_authority"

        # role:allocator is ALSO refused on program-scoped ladders (R14: only primary or own program seat)
        with pytest.raises(StateRefused) as err:
            alloc.create_ladder(
                row={
                    "ladder_id": "program:[ap:PROG01]:custom",
                    "scope_kind": "program",
                    "scope_key": "[ap:PROG01]",
                    "ladder_name": "custom",
                    "roles_json": ["implementer"],
                    "enabled": 1,
                    "pinned": 0,
                },
                caller="ses_alloc",
                env=empty_env,
            )
        assert err.value.code == "no_authority"

        # role:primary updates and removes global ladder cleanly
        alloc.set_ladder(ladder_id="global:core", row={"pinned": 1}, expected_version=1, caller="ses_primary", env=empty_env)
        alloc.set_ladder_rungs(
            ladder_id="global:core",
            rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-opus55-high"}],
            expected_version=2,
            caller="ses_primary",
            env=empty_env,
        )
        alloc.remove_ladder(ladder_id="global:core", expected_version=3, caller="ses_primary", env=empty_env)
    finally:
        store.close()


def test_no_dan_or_manager_default():
    """No Allocator mutator defaults actor to 'allocator'/'manager'/'dan', and legacy Conductor scrapers are deleted."""
    fenced_methods = (
        "create_queue_entry",
        "set_queue_entry",
        "remove_queue_entry",
        "create_hold",
        "set_hold",
        "lift_hold",
        "create_spike",
        "set_spike",
        "create_ladder",
        "set_ladder",
        "set_ladder_rungs",
        "remove_ladder",
    )
    for name in fenced_methods:
        sig = inspect.signature(getattr(Allocator, name))
        assert "caller_conductor_session" not in sig.parameters, name
        assert "owner_kind" not in sig.parameters, name
        assert "updated_by" not in sig.parameters, name
        assert "caller" in sig.parameters and "env" in sig.parameters, name

    dir_sig = inspect.signature(Allocator.commit_directive_and_notify)
    assert "updated_by" not in dir_sig.parameters
    assert "source" not in dir_sig.parameters
    assert "caller" in dir_sig.parameters
    assert "env" in dir_sig.parameters
    assert "expected_version" in dir_sig.parameters

    assert not hasattr(Allocator, "_require_live_conductor")
    assert not hasattr(Allocator, "_check_conductor_programs")
    assert not hasattr(oc_allocator_queue, "_calling_conductor_session")
    assert not hasattr(oc_allocator_queue, "_conductor_session_from_tables")

    # Actual stamped actor is the attested session id, never a literal default
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            env=env,
        )
        qrow = store.read("SELECT updated_by FROM alloc_queue WHERE queue_key='[ap:PROG01]'")[0]
        assert qrow["updated_by"] == "ses_primary"
    finally:
        store.close()


def test_unknown_release_refused():
    """create_hold and set_hold refuse missing or unknown release_kind without writing."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            env=env,
        )
        for bad_release in (None, "", "bogus", "dan", "never"):
            with pytest.raises(ValueError, match="unknown_release_kind"):
                alloc.create_hold(
                    row={
                        "hold_id": f"h-{bad_release}",
                        "queue_key": "[ap:PROG01]",
                        "program": "[ap:PROG01]",
                        "release_kind": bad_release,
                        "reason_text": "wait",
                    },
                    env=env,
                )
        assert store.read("SELECT * FROM alloc_holds") == []

        alloc.create_hold(
            row={
                "hold_id": "h-good",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "manual",
                "reason_text": "wait",
            },
            env=env,
        )
        with pytest.raises(ValueError, match="unknown_release_kind"):
            alloc.set_hold(hold_id="h-good", row={"release_kind": "bogus"}, expected_version=1, env=env)
        assert store.read("SELECT release_kind FROM alloc_holds WHERE hold_id='h-good'")[0]["release_kind"] == "manual"
    finally:
        store.close()


def test_pin_rejects_no_chinese_and_defaults(tmp_path, monkeypatch, capsys):
    """pin requires explicit enabled on creation, rejects no_chinese/source/defaults, and reports mirror errors visibly."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}

        for retired in ({"no_chinese": 0}, {"source": "dan"}):
            with pytest.raises(ValueError, match="unsupported field"):
                alloc.create_ladder(
                    row={
                        "ladder_id": "program:[ap:PROG01]:x",
                        "scope_kind": "program",
                        "scope_key": "[ap:PROG01]",
                        "ladder_name": "x",
                        "roles_json": [],
                        "enabled": 1,
                        "pinned": 1,
                        **retired,
                    },
                    env=env,
                )

        with pytest.raises(ValueError, match="enabled"):
            alloc.create_ladder(
                row={
                    "ladder_id": "program:[ap:PROG01]:x",
                    "scope_kind": "program",
                    "scope_key": "[ap:PROG01]",
                    "ladder_name": "x",
                    "roles_json": [],
                    "pinned": 1,
                },
                env=env,
            )
    finally:
        store.close()

    # Exercise oc_allocator_statements.pin against an isolated file store
    db_path = tmp_path / "engine.sqlite3"
    file_store = Store.open(db_path, create=True)
    try:
        state_schema.ensure(file_store)
        Allocator(file_store)
        with file_store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) VALUES ('[ap:PROG01]', 'full', 'P1', 'open', '[]')"
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, program, role, seat, holds_seat, covered_seq, close_on_done) "
                "VALUES ('ses_primary', 'opencode', NULL, 'manager', 'role:primary', 1, 0, 0)"
            )
    finally:
        file_store.close()

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_primary")

    # pin without explicit enabled refuses loudly
    with pytest.raises(ValueError, match="enabled"):
        asyncio.run(oc_allocator_statements.pin(None, "[ap:PROG01]", "builders"))

    # pin with explicit enabled=1 commits and stamps ses_primary, and failing mirror prints warning without rollback
    class _FailingWF:
        async def edit_note(self, handle, *, note):
            raise RuntimeError("workflowy unreachable")

    changed = asyncio.run(oc_allocator_statements.pin(_FailingWF(), "[ap:PROG01]", "builders", enabled=1))
    assert changed is True
    err_text = capsys.readouterr().err
    assert "not mirrored" in err_text and "workflowy unreachable" in err_text

    verify_store = Store.open(db_path)
    try:
        rows = verify_store.read("SELECT * FROM alloc_ladders WHERE ladder_id='program:[ap:PROG01]:builders'")
        assert len(rows) == 1
        assert rows[0]["enabled"] == 1
        assert rows[0]["pinned"] == 1
        assert rows[0]["updated_by"] == "ses_primary"
    finally:
        verify_store.close()


def test_hold_records_owner_seat_and_session_not_legacy_owner_kind():
    """create_hold refuses legacy owner_kind and records exact attested owner_seat + created_by."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        empty_env: dict[str, str] = {}
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            caller="ses_primary",
            env=empty_env,
        )

        # Passing legacy owner_kind refuses loudly
        with pytest.raises(ValueError, match="unsupported field"):
            alloc.create_hold(
                row={
                    "hold_id": "h-legacy",
                    "queue_key": "[ap:PROG01]",
                    "program": "[ap:PROG01]",
                    "owner_kind": "dan",
                    "release_kind": "manual",
                    "reason_text": "bad",
                },
                caller="ses_primary",
                env=empty_env,
            )

        for idx, (caller, expected_seat) in enumerate(
            [
                ("ses_primary", "role:primary"),
                ("ses_alloc", "role:allocator"),
                ("ses_cond1", "program:[ap:PROG01]"),
            ],
            start=1,
        ):
            hid = f"h-seat-{idx}"
            alloc.create_hold(
                row={
                    "hold_id": hid,
                    "queue_key": "[ap:PROG01]",
                    "program": "[ap:PROG01]",
                    "release_kind": "manual",
                    "reason_text": f"by {caller}",
                },
                caller=caller,
                env=empty_env,
            )
            row = store.read("SELECT owner_seat, created_by, updated_by FROM alloc_holds WHERE hold_id=?", (hid,))[0]
            assert row["owner_seat"] == expected_seat
            assert row["created_by"] == caller
            assert row["updated_by"] == caller
            alloc.lift_hold(hold_id=hid, reason="clear", expected_version=1, caller=caller, env=empty_env)
    finally:
        store.close()


def test_allocator_non_directive_mutators_remain_refused_for_active_desk_run():
    """Test #22 ([ap:5PS34L] Piece 6): ZERO blanket grant — all 13 _authorize_alloc_act mutators refuse active open desk-run with no_authority."""
    from engine.desk import schema as desk_schema

    store = _setup_store()
    try:
        desk_schema.ensure(store)
        alloc = Allocator(store)
        with store.write("state") as tx:
            # [ap:40QKKD] rev 5 §2.1/§5.2: active_desk_run requires live_state='running'.
            tx.execute(
                "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, covered_seq, live_state, close_on_done) "
                "VALUES ('ses_desk_disp', 'opencode', 'desk', 'role:desk', 1, 1, 0, 'running', 0)"
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, live_state, close_on_done) "
                "VALUES ('ses_dr_open', 'opencode', 'desk-run', 0, 0, 'running', 0)"
            )
        with store.write("desk") as dtx:
            dtx.execute(
                "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
                "VALUES ('DK-FENCE-1', 'Desk-1', 'ses_dr_open', 'ses_desk_disp', 'open', 1, 100.0, 0)"
            )

        prim_env = {"OPENCODE_SESSION_ID": "ses_primary"}
        dr_env = {"OPENCODE_SESSION_ID": "ses_dr_open"}

        # Seed existing queue entry, hold, spike, global ladder, and program ladder as role:primary so set/lift/remove paths are also exercised.
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict", "lines_fixed": 1},
            env=prim_env,
        )
        alloc.create_hold(
            row={"hold_id": "h-existing", "queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "release_kind": "manual", "reason_text": "seeded"},
            env=prim_env,
        )
        alloc.create_spike(
            row={
                "spike_id": "sp-existing",
                "label": "seeded",
                "starts_at": 100.0,
                "release_by": 200.0,
                "pace": 0.5,
                "state": "pending",
            },
            programs=["[ap:PROG01]"],
            env=prim_env,
        )
        alloc.create_ladder(
            row={
                "ladder_id": "global:*:impl",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "impl",
                "roles_json": ["impl"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-sol61-high"}],
            env=prim_env,
        )
        alloc.create_ladder(
            row={
                "ladder_id": "program:[ap:PROG01]:impl",
                "scope_kind": "program",
                "scope_key": "[ap:PROG01]",
                "ladder_name": "impl",
                "roles_json": ["impl"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-sol61-high"}],
            env=prim_env,
        )

        # ALL 13 _authorize_alloc_act-gated mutators MUST refuse active open desk-run with no_authority.
        calls = [
            ("create_queue_entry", lambda: alloc.create_queue_entry(
                row={"queue_key": "[ap:OTHER1]", "program": "[ap:OTHER1]", "class": "important", "care": "strict"}, env=dr_env)),
            ("set_queue_entry", lambda: alloc.set_queue_entry(
                queue_key="[ap:PROG01]", row={"class": "critical", "lines_fixed": 3}, env=dr_env)),
            ("remove_queue_entry", lambda: alloc.remove_queue_entry(queue_key="[ap:PROG01]", env=dr_env)),
            ("apply_queue_edit", lambda: alloc.apply_queue_edit(
                queue_update={"queue_key": "[ap:PROG01]", "row": {"care": "open"}}, env=dr_env)),
            ("create_hold", lambda: alloc.create_hold(
                row={"hold_id": "h-dr", "queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "release_kind": "manual", "reason_text": "nope"}, env=dr_env)),
            ("set_hold", lambda: alloc.set_hold(
                hold_id="h-existing", row={"reason_text": "hijack"}, expected_version=1, env=dr_env)),
            ("lift_hold", lambda: alloc.lift_hold(
                hold_id="h-existing", reason="hijack", expected_version=1, env=dr_env)),
            ("create_spike", lambda: alloc.create_spike(
                row={
                    "spike_id": "sp-dr",
                    "label": "nope",
                    "starts_at": 100.0,
                    "release_by": 200.0,
                    "pace": 0.5,
                    "state": "pending",
                },
                programs=["[ap:PROG01]"],
                env=dr_env)),
            ("set_spike", lambda: alloc.set_spike(
                spike_id="sp-existing", row={"label": "hijack"}, expected_version=1, env=dr_env)),
            ("create_ladder(global)", lambda: alloc.create_ladder(
                row={"ladder_id": "global:*:veto", "scope_kind": "global", "scope_key": "*", "ladder_name": "veto", "roles_json": ["veto"], "enabled": 1, "pinned": 0},
                rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-neon-xhigh"}], env=dr_env)),
            ("create_ladder(program)", lambda: alloc.create_ladder(
                row={"ladder_id": "program:[ap:OTHER1]:impl", "scope_kind": "program", "scope_key": "[ap:OTHER1]", "ladder_name": "impl", "roles_json": ["impl"], "enabled": 1, "pinned": 0},
                rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-sol61-high"}], env=dr_env)),
            ("set_ladder", lambda: alloc.set_ladder(
                ladder_id="global:*:impl", row={"enabled": 0}, expected_version=1, env=dr_env)),
            ("set_ladder_rungs", lambda: alloc.set_ladder_rungs(
                ladder_id="program:[ap:PROG01]:impl",
                rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-neon-xhigh"}],
                expected_version=1, env=dr_env)),
            ("remove_ladder", lambda: alloc.remove_ladder(ladder_id="global:*:impl", env=dr_env)),
        ]
        for label, fn in calls:
            with pytest.raises(StateRefused) as err:
                fn()
            assert err.value.code == "no_authority", (label, err.value.code)

        # Verify zero mutations occurred.
        qrow = store.read("SELECT class, care, lines_fixed FROM alloc_queue WHERE queue_key='[ap:PROG01]'")[0]
        assert (qrow["class"], qrow["care"], qrow["lines_fixed"]) == ("important", "strict", 1)
        assert store.read("SELECT state FROM alloc_holds WHERE hold_id='h-existing'")[0]["state"] == "active"
        assert store.read("SELECT enabled FROM alloc_ladders WHERE ladder_id='global:*:impl'")[0]["enabled"] == 1
    finally:
        store.close()
