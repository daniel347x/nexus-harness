"""Unit 2 checkpoint 2c tests for `programs.kind` declaring and promotion acts (Design §2.1.1 & §2.1.4).

Private temporary / in-memory SQLite stores only; zero live-store touches.

Honestly pending tests (omitted here; never faked or skipped):
- `test_typed_refusals`: pending parallel `2b` merge (`Room.program_kind`).
- `test_seeded_needs_equal_recorded_kind`: pending `2e`/`2f`.
- `test_no_room_answer_carries_a_copy`: pending `2e`/`2f`.
"""
from __future__ import annotations

import hashlib
from typing import Any

import pytest

from engine.state import StateRefused, programs, schema, sessions
from engine.store import StaleBuildError, Store, WriteRefused


def _open_store() -> Store:
    store = Store.memory()
    schema.ensure(store)
    return store


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    holds_seat: int = 0,
    generation: int | None = None,
    binding_secret: str | None = None,
    close_requested_at: float | None = None,
) -> None:
    binding_sha = hashlib.sha256(binding_secret.encode("utf-8")).hexdigest() if binding_secret else None
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256,
            spool, read_offset, seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, close_requested_at, close_requested_by,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, ?, NULL, NULL, ?,
            NULL, NULL, NULL, NULL,
            ?, NULL, NULL, ?, ?,
            NULL, NULL, ?, ?, ?, NULL,
            0, NULL, NULL,
            NULL, NULL, NULL,
            100.0, NULL, ?, NULL,
            NULL, ?, NULL, ?, NULL,
            NULL, 0, NULL, NULL, NULL
        )""",
        (
            sid,
            engine,
            program,
            role,
            generation,
            "boot-1" if engine != "opencode" else None,
            binding_sha,
            seat,
            1 if seat is not None else None,
            holds_seat,
            close_requested_at,
            "program" if program is not None else "freestanding",
            "/tmp/run" if engine != "opencode" else None,
        ),
    )


def _seed_null_kind_program(tx: Any, prog_id: str) -> None:
    tx.execute(
        """INSERT INTO programs (
            id, kind, title, started_at, started_by, excluded_families, lifecycle
        ) VALUES (?, NULL, 'Carried program', 100.0, 'ses_mgr', '[]', 'open')""",
        (prog_id,),
    )


def test_declare_only_from_null_by_primary(tmp_path):
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                "cc-mgr",
                engine="claude",
                role="manager",
                seat="role:primary",
                holds_seat=1,
                generation=2,
                binding_secret="mgr-secret",
            )
            _seed_session(
                tx,
                "ses_lead",
                engine="opencode",
                role="conductor",
                program="[ap:PRG101]",
                seat="program:[ap:PRG101]",
                holds_seat=1,
            )
            _seed_session(tx, "ses_free", engine="opencode", role="worker")
            _seed_session(
                tx,
                "ses_closed_mgr",
                engine="opencode",
                role="manager",
                close_requested_at=150.0,
            )
            _seed_null_kind_program(tx, "[ap:PRG101]")
            _seed_null_kind_program(tx, "[ap:PRG102]")

            mgr_env = {
                "CC_CONTEXT_EXECUTION_ID": "cc-mgr",
                "CC_CONTEXT_GENERATION": "2",
                "CC_CONTEXT_BINDING": "mgr-secret",
            }

            # Refusal 1: caller identity, generation, binding, and close checks (Design §2.1.1 refusal 1).
            with pytest.raises(StateRefused) as exc:
                programs.declare_kind(tx, id="[ap:PRG101]", kind="quick", env={})
            assert exc.value.code == "no_identity"

            with pytest.raises(StateRefused) as exc:
                programs.declare_kind(
                    tx,
                    id="[ap:PRG101]",
                    kind="quick",
                    env={"CC_CONTEXT_EXECUTION_ID": "cc-mgr", "OPENCODE_SESSION_ID": "ses_free"},
                )
            assert exc.value.code == "several_identities"

            with pytest.raises(StateRefused) as exc:
                programs.declare_kind(
                    tx,
                    id="[ap:PRG101]",
                    kind="quick",
                    caller="cc-mgr",
                    env={"CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "mgr-secret"},
                )
            assert exc.value.code == "stale_generation"

            with pytest.raises(StateRefused) as exc:
                programs.declare_kind(
                    tx,
                    id="[ap:PRG101]",
                    kind="quick",
                    caller="cc-mgr",
                    env={"CC_CONTEXT_GENERATION": "2", "CC_CONTEXT_BINDING": "wrong"},
                )
            assert exc.value.code == "binding_mismatch"

            with pytest.raises(StateRefused) as exc:
                programs.declare_kind(
                    tx,
                    id="[ap:PRG101]",
                    kind="quick",
                    caller="ses_closed_mgr",
                    env={},
                )
            assert exc.value.code == "close_requested"

            # Refusal 2: non-primary caller refused with seat named (program lead and unseated worker).
            with pytest.raises(StateRefused) as exc:
                programs.declare_kind(tx, id="[ap:PRG101]", kind="quick", caller="ses_lead", env={})
            assert exc.value.code == "no_authority"
            assert "program:[ap:PRG101]" in exc.value.message

            with pytest.raises(StateRefused) as exc:
                programs.declare_kind(tx, id="[ap:PRG101]", kind="quick", caller="ses_free", env={})
            assert exc.value.code == "no_authority"
            assert "none" in exc.value.message

            # Refusal 3: invalid [ap:CORE] program handle (unbracketed, UUID, short, empty).
            for bad_id in ("ap:PRG101", "12345678-1234-1234-1234-1234567890ab", "[ap:AB]", ""):
                with pytest.raises(StateRefused) as exc:
                    programs.declare_kind(tx, id=bad_id, kind="quick", caller="cc-mgr", env=mgr_env)
                assert exc.value.code == "invalid_argument"

            # Refusal 4: invalid kind outside {'quick', 'full'}.
            for bad_kind in ("other", "", None):
                with pytest.raises(StateRefused) as exc:
                    programs.declare_kind(tx, id="[ap:PRG101]", kind=bad_kind, caller="cc-mgr", env=mgr_env)  # type: ignore[arg-type]
                assert exc.value.code == "invalid_argument"

            # Refusal 5: absent program row refuses not_found and creates no row.
            with pytest.raises(StateRefused) as exc:
                programs.declare_kind(tx, id="[ap:NOPE99]", kind="quick", caller="cc-mgr", env=mgr_env)
            assert exc.value.code == "not_found"
            assert tx.execute("SELECT 1 FROM programs WHERE id = '[ap:NOPE99]'").fetchone() is None

            # Happy path: NULL -> quick sets kind once and returns declared=True.
            res = programs.declare_kind(tx, id="[ap:PRG101]", kind="quick", caller="cc-mgr", env=mgr_env)
            assert res == {"id": "[ap:PRG101]", "kind": "quick", "declared": True}
            assert tx.execute("SELECT kind FROM programs WHERE id = '[ap:PRG101]'").fetchone()["kind"] == "quick"

            # Idempotent retry on identical kind returns declared=False.
            retry = programs.declare_kind(tx, id="[ap:PRG101]", kind="quick", caller="cc-mgr", env=mgr_env)
            assert retry == {"id": "[ap:PRG101]", "kind": "quick", "declared": False}

            # Refusal 6: conflicting recorded kind refuses conflict without mutating stored kind.
            with pytest.raises(StateRefused) as exc:
                programs.declare_kind(tx, id="[ap:PRG101]", kind="full", caller="cc-mgr", env=mgr_env)
            assert exc.value.code == "conflict"
            assert tx.execute("SELECT kind FROM programs WHERE id = '[ap:PRG101]'").fetchone()["kind"] == "quick"

            # Holder check is live inside the write transaction: losing role:primary immediately refuses.
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'cc-mgr'")
            with pytest.raises(StateRefused) as exc:
                programs.declare_kind(tx, id="[ap:PRG102]", kind="full", caller="cc-mgr", env=mgr_env)
            assert exc.value.code == "no_authority"
            assert tx.execute("SELECT kind FROM programs WHERE id = '[ap:PRG102]'").fetchone()["kind"] is None
    finally:
        store.close()

    # Refusal 7: store's own refusals (read-only store and StaleBuildError floor refusal).
    db_path = tmp_path / "kind_store.sqlite3"
    disk_store = Store.open(db_path)
    try:
        schema.ensure(disk_store)
        with disk_store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", holds_seat=1)
            _seed_null_kind_program(tx, "[ap:PRG200]")
    finally:
        disk_store.close()

    ro_store = Store.reader(db_path)
    try:
        with pytest.raises(WriteRefused):
            with ro_store.write("state") as tx:
                programs.declare_kind(tx, id="[ap:PRG200]", kind="quick", caller="ses_mgr", env={})
    finally:
        ro_store.close()

    stale_store = Store.open(db_path)
    try:
        with stale_store._own():
            stale_store._run("UPDATE engine_schema SET min_writer_version = 99 WHERE name = 'state'")
        with pytest.raises(StaleBuildError):
            with stale_store.write("state") as tx:
                programs.declare_kind(tx, id="[ap:PRG200]", kind="quick", caller="ses_mgr", env={})
    finally:
        stale_store.close()


def test_promote_quick_to_full_by_lead_only():
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(
                tx,
                "ses_lead_null",
                role="conductor",
                program="[ap:PRG301]",
                seat="program:[ap:PRG301]",
                holds_seat=1,
            )
            _seed_session(
                tx,
                "ses_lead_quick",
                role="conductor",
                program="[ap:PRG302]",
                seat="program:[ap:PRG302]",
                holds_seat=1,
            )
            _seed_session(
                tx,
                "ses_worker",
                role="worker",
                program="[ap:PRG302]",
            )
            _seed_null_kind_program(tx, "[ap:PRG301]")
            programs.birth(
                tx,
                id="[ap:PRG302]",
                kind="quick",
                title="Quick start",
                started_by="ses_mgr",
                excluded_families=[],
                env={},
                now=110.0,
            )

            # Even role:primary and a non-holder worker in the same program are refused no_authority.
            for unauthorized in ("ses_mgr", "ses_worker"):
                with pytest.raises(StateRefused) as exc:
                    programs.promote(tx, id="[ap:PRG302]", caller=unauthorized, env={})
                assert exc.value.code == "no_authority"

            # NULL kind refuses not_recorded and names the declaring act.
            with pytest.raises(StateRefused) as exc:
                programs.promote(tx, id="[ap:PRG301]", caller="ses_lead_null", env={})
            assert exc.value.code == "not_recorded"
            assert "program-meta set" in exc.value.message
            assert tx.execute("SELECT kind FROM programs WHERE id = '[ap:PRG301]'").fetchone()["kind"] is None

            # Quick program promoted to full by its program:P holder, optionally updating title.
            promoted = programs.promote(
                tx,
                id="[ap:PRG302]",
                title="Promoted Full Program",
                caller="ses_lead_quick",
                env={},
            )
            assert promoted == {"id": "[ap:PRG302]", "kind": "full", "promoted": True}
            row = tx.execute("SELECT kind, title FROM programs WHERE id = '[ap:PRG302]'").fetchone()
            assert row["kind"] == "full"
            assert row["title"] == "Promoted Full Program"

            # Promoting an already-full program is an idempotent no-op returning promoted=False.
            again = programs.promote(
                tx,
                id="[ap:PRG302]",
                title="Ignored Second Title",
                caller="ses_lead_quick",
                env={},
            )
            assert again == {"id": "[ap:PRG302]", "kind": "full", "promoted": False}
            assert tx.execute("SELECT title FROM programs WHERE id = '[ap:PRG302]'").fetchone()["title"] == "Promoted Full Program"

            # Missing program row refuses not_found when caller holds its seat.
            _seed_session(
                tx,
                "ses_ghost_lead",
                role="conductor",
                program="[ap:GHOST1]",
                seat="program:[ap:GHOST1]",
                holds_seat=1,
            )
            with pytest.raises(StateRefused) as exc:
                programs.promote(tx, id="[ap:GHOST1]", caller="ses_ghost_lead", env={})
            assert exc.value.code == "not_found"

            # Live tenure drop inside tx immediately blocks promote.
            programs.birth(
                tx,
                id="[ap:PRG303]",
                kind="quick",
                started_by="ses_mgr",
                excluded_families=[],
                env={},
                now=120.0,
            )
            _seed_session(
                tx,
                "ses_lead_303",
                role="conductor",
                program="[ap:PRG303]",
                seat="program:[ap:PRG303]",
                holds_seat=1,
            )
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_lead_303'")
            with pytest.raises(StateRefused) as exc:
                programs.promote(tx, id="[ap:PRG303]", caller="ses_lead_303", env={})
            assert exc.value.code == "no_authority"
    finally:
        store.close()
