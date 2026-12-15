"""Unit 2 checkpoint 2c-hooks tests for X16 (CH-A), X17 (CH-P), ENGINE_SCHEMA step 11, and F8 Room readers.

Private temporary / in-memory SQLite stores only.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
import sys
import types
from typing import Any

import pytest

from engine import identity
from engine import store as store_mod
from engine.room import Room
from engine.state import StateRefused, programs, schema as state_schema, sessions
from engine.store import StaleBuildError, Store


_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-4-6": {"family": "claude"},
        "google/gemini-4-neon": {"family": "gemini"},
    },
    "rules": {"no_chinese": ["deepseek"]},
    "ladders": {"safe": ["anthropic/claude-opus-4-6"]},
}

_ARCHIVE_OPS_DDL: tuple[str, ...] = (
    "CREATE TABLE archive_operations ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "program TEXT NULL, "
    "kind TEXT NOT NULL, "
    "source_handle TEXT NOT NULL, "
    "target_handle TEXT NULL, "
    "phase TEXT NOT NULL, "
    "actor TEXT NOT NULL, "
    "owner_pid INTEGER NOT NULL, "
    "owner_start INTEGER NOT NULL, "
    "owner_boot TEXT NOT NULL, "
    "prepared_at REAL NOT NULL, "
    "observed_at REAL NULL, "
    "export_path TEXT NULL, "
    "export_sha256 TEXT NULL, "
    "confirmation_json TEXT NULL)",
    "CREATE INDEX archive_operations_active_program ON archive_operations(program, id) "
    "WHERE phase IN ('in_progress', 'not known')",
    "CREATE INDEX archive_operations_active_source ON archive_operations(source_handle, id) "
    "WHERE phase IN ('in_progress', 'not known')",
    "CREATE INDEX archive_operations_active_target ON archive_operations(target_handle, id) "
    "WHERE target_handle IS NOT NULL AND phase IN ('in_progress', 'not known')",
    "CREATE INDEX archive_operations_active_phase ON archive_operations(phase, id) "
    "WHERE phase IN ('in_progress', 'not known')",
    "CREATE TABLE program_archives ("
    "program TEXT PRIMARY KEY, "
    "archive_path TEXT NOT NULL, "
    "archive_sha256 TEXT NOT NULL, "
    "observed_by TEXT NOT NULL, "
    "observed_at REAL NOT NULL, "
    "basis TEXT NOT NULL CHECK(basis IN ('confirmed_delete', 'operator_observed')))",
)


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _reg_mod(monkeypatch: pytest.MonkeyPatch, name: str, attrs: dict[str, Any]) -> None:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)


def _write_ownership(tmp_path: Path, *, fillers_toml: str, name: str = "own.toml") -> Path:
    path = tmp_path / name
    actors = (
        '[[non_session_actors]]\n'
        'id = "app:oc-manager-app"\n'
        'kind = "app"\n'
        'unit = "oc-manager-app.service"\n'
        'acts = ["reopen", "seal", "close"]\n'
    )
    if fillers_toml.lstrip().startswith("[["):
        text = "message_key_families = []\n\n" + fillers_toml + "\n" + actors
    else:
        text = fillers_toml + "\nmessage_key_families = []\n\n" + actors
    path.write_text(text, encoding="utf-8")
    return path


def _seed_primary(tx: Any, sid: str = "mgr_primary") -> None:
    tx.execute(
        "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
        "VALUES (?, 'opencode', 'manager', 1, 'role:primary', 1, 0, 0, ?, 100.0)",
        (sid, _sha256("sec-" + sid)),
    )


def _seed_open_worker(tx: Any, sid: str, *, program: str | None = None, socket: str | None = None) -> None:
    tx.execute(
        "INSERT INTO sessions(id, engine, program, socket, role, generation, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
        "VALUES (?, 'opencode', ?, ?, 'worker', 1, 0, 0, 0, ?, 100.0)",
        (sid, program, socket, _sha256("sec-" + sid)),
    )


def test_x16_all_six_core_call_points_and_opencode_post_create_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    refuse_next: dict[str, str | None] = {"code": None}
    x6_calls: list[str] = []
    x12_calls: list[tuple[str, str | None]] = []

    def _x16(tx: Any, *, act: str, program: str | None, required_roots: frozenset[str], preflight: Any, now: float) -> None:
        calls.append({
            "act": act,
            "program": program,
            "required_roots": set(required_roots),
            "preflight": preflight,
        })
        if refuse_next["code"] is not None:
            raise StateRefused(refuse_next["code"], f"refused by x16: {refuse_next['code']}")

    def _x6(tx: Any, **kw: Any) -> None:
        x6_calls.append(kw["session"])

    def _x12(tx: Any, **kw: Any) -> None:
        x12_calls.append((kw.get("phase"), kw.get("outcome")))

    mod_name = "_test_2ch_x16_all6"
    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f8": lambda ctx: {"X16": _x16, "X17": lambda tx, **kw: None},
            "make_f2": lambda ctx: {"X12": _x12, "X6": _x6},
        },
    )
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F8"\nfactory = "{mod_name}:make_f8"\n'
            'interfaces = ["X16", "X17"]\nstore_modules = []\n\n'
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\n'
            'interfaces = ["X12", "X6"]\nstore_modules = []\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = Store.memory()
    state_schema.ensure(store)
    try:
        with store.write("state") as tx:
            _seed_primary(tx)

            # 1. programs.birth -> invokes X16; refusal prevents insert
            refuse_next["code"] = "archive_in_progress"
            with pytest.raises(StateRefused) as exc:
                programs.birth(
                    tx, id="[ap:PRG001]", kind="full", started_by="mgr_primary",
                    excluded_families=[], preflight={"tag": "b1"}, env={}, now=200.0,
                )
            assert exc.value.code == "archive_in_progress"
            assert tx.execute("SELECT 1 FROM programs WHERE id = '[ap:PRG001]'").fetchone() is None
            assert calls[-1] == {
                "act": "programs.birth",
                "program": "[ap:PRG001]",
                "required_roots": {"[ap:PRG001]"},
                "preflight": {"tag": "b1"},
            }

            refuse_next["code"] = None
            programs.birth(
                tx, id="[ap:PRG001]", kind="full", started_by="mgr_primary",
                excluded_families=[], preflight={"tag": "b2"}, env={}, now=201.0,
            )

            # 2. programs.reopen -> invokes X16 when sealed; refusal prevents reopen
            programs.seal(tx, id="[ap:PRG001]", caller="mgr_primary", env={}, now=205.0)
            refuse_next["code"] = "archive_in_progress"
            with pytest.raises(StateRefused) as exc:
                programs.reopen(tx, id="[ap:PRG001]", caller="mgr_primary", preflight={"tag": "r1"}, env={}, now=210.0)
            assert exc.value.code == "archive_in_progress"
            assert calls[-1]["act"] == "programs.reopen"
            assert calls[-1]["required_roots"] == {"[ap:PRG001]"}
            refuse_next["code"] = None
            assert programs.reopen(tx, id="[ap:PRG001]", caller="mgr_primary", env={}, now=211.0)["reopened"] is True

            # 3. sessions.pre_effect_start -> empty required_roots is a NO-OP; non-empty calls X16
            before_n = len(calls)
            sessions.pre_effect_start(
                tx, start_key="sk-empty", engine="opencode", native_source="new", start_args={}, now=220.0
            )
            assert len(calls) == before_n  # empty required_roots => zero X16 calls!

            sessions.pre_effect_start(
                tx, start_key="sk-prog", engine="opencode", native_source="new",
                start_args={"program": "[ap:PRG001]", "socket": "[ap:SKT001]"},
                preflight={"tag": "pe1"}, now=221.0,
            )
            assert calls[-1] == {
                "act": "sessions.pre_effect_start",
                "program": "[ap:PRG001]",
                "required_roots": {"[ap:PRG001]", "[ap:SKT001]"},
                "preflight": {"tag": "pe1"},
            }

            # 4a. sessions.start -> freestanding (empty required_roots) is a NO-OP
            before_n = len(calls)
            sessions.start(
                tx,
                core_row={
                    "id": "ses_free",
                    "engine": "opencode",
                    "program_kind": "freestanding",
                    "role": "worker",
                    "close_on_done": 0,
                    "requested_model": "anthropic/claude-opus-4-6",
                },
                catalog=_CATALOG,
                env={},
                now=230.0,
            )
            assert len(calls) == before_n

            # 4b. sessions.start -> OpenCode post_create_refusal_mode writes closed row + X6 + X12 refused:<code>
            refuse_next["code"] = "archive_preflight_unavailable"
            x6_calls.clear()
            x12_calls.clear()
            res_oc = sessions.start(
                tx,
                core_row={
                    "id": "ses_oc_ref",
                    "engine": "opencode",
                    "program": "[ap:PRG001]",
                    "program_kind": "program",
                    "socket": "[ap:SKT002]",
                    "role": "worker",
                    "close_on_done": 0,
                    "requested_model": "anthropic/claude-opus-4-6",
                },
                native_source="new",
                post_create_refusal_mode=True,
                catalog=_CATALOG,
                env={},
                now=235.0,
            )
            assert res_oc["refused"] is True
            assert res_oc["code"] == "archive_preflight_unavailable"
            assert calls[-1]["act"] == "sessions.start"
            assert calls[-1]["required_roots"] == {"[ap:PRG001]", "[ap:SKT002]"}
            row_oc = tx.execute(
                "SELECT close_requested_at, close_requested_by FROM sessions WHERE id = 'ses_oc_ref'"
            ).fetchone()
            assert row_oc is not None and row_oc["close_requested_at"] is not None
            assert row_oc["close_requested_by"] == "engine"
            assert "ses_oc_ref" in x6_calls
            assert any(outcome == "refused:archive_preflight_unavailable" for _, outcome in x12_calls)

            # 5. sessions.declare_socket -> calls X16 when socket IS NULL; already-set returns False BEFORE X16
            _seed_open_worker(tx, "ses_decl", program="[ap:PRG001]", socket=None)
            refuse_next["code"] = "archive_in_progress"
            with pytest.raises(StateRefused) as exc:
                sessions.declare_socket(
                    tx, session="ses_decl", socket="[ap:SKT003]", caller="ses_decl",
                    preflight={"tag": "d1"}, env={}, now=240.0,
                )
            assert exc.value.code == "archive_in_progress"
            assert calls[-1] == {
                "act": "sessions.declare_socket",
                "program": "[ap:PRG001]",
                "required_roots": {"[ap:PRG001]", "[ap:SKT003]"},
                "preflight": {"tag": "d1"},
            }
            refuse_next["code"] = None
            assert sessions.declare_socket(
                tx, session="ses_decl", socket="[ap:SKT003]", caller="ses_decl", env={}, now=241.0
            ) is True
            before_n = len(calls)
            assert sessions.declare_socket(
                tx, session="ses_decl", socket="[ap:SKT004]", caller="ses_decl", env={}, now=242.0
            ) is False
            assert len(calls) == before_n  # already-set no-op strictly BEFORE X16!

            # 6. sessions.seat -> program seat + socket calls X16; standing seat with socket IS NULL is a NO-OP
            _seed_open_worker(tx, "ses_stand", program=None, socket=None)
            before_n = len(calls)
            sessions.seat(
                tx, seat="role:inbox", session="ses_stand", expect_holder=None, number=1,
                first_input={"key": "fi-stand", "kind": "steer", "sender": "mgr_primary", "body": "go", "delivery": "steer"},
                caller="mgr_primary", env={}, now=250.0,
            )
            assert len(calls) == before_n  # empty required_roots => zero X16 calls!

            _seed_open_worker(tx, "ses_cond", program="[ap:PRG001]", socket="[ap:SKT005]")
            refuse_next["code"] = "archive_in_progress"
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:PRG001]", session="ses_cond", expect_holder=None,
                    first_input={"key": "fi-cond", "kind": "steer", "sender": "mgr_primary", "body": "go", "delivery": "steer"},
                    caller="mgr_primary", preflight={"tag": "s1"}, env={}, now=251.0,
                )
            assert exc.value.code == "archive_in_progress"
            assert calls[-1] == {
                "act": "sessions.seat",
                "program": "[ap:PRG001]",
                "required_roots": {"[ap:PRG001]", "[ap:SKT005]"},
                "preflight": {"tag": "s1"},
            }
    finally:
        store.close()


def test_x17_runs_strictly_first_in_programs_reopen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    seen_x17: list[dict[str, Any]] = []
    block_x17 = {"on": True}

    def _x17(tx: Any, *, program: str, current_lifecycle: str | None, caller: str) -> None:
        order.append("X17")
        seen_x17.append({"program": program, "current_lifecycle": current_lifecycle, "caller": caller})
        if block_x17["on"]:
            raise StateRefused("program_archived", f"{program} archived")

    mod_name = "_test_2ch_x17_order"
    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f8": lambda ctx: {"X16": lambda tx, **kw: order.append("X16"), "X17": _x17},
            "make_f2": lambda ctx: {"X12": lambda tx, **kw: order.append("X12")},
        },
    )
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F8"\nfactory = "{mod_name}:make_f8"\n'
            'interfaces = ["X16", "X17"]\nstore_modules = []\n\n'
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\n'
            'interfaces = ["X12"]\nstore_modules = []\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = Store.memory()
    state_schema.ensure(store)
    try:
        with store.write("state") as tx:
            _seed_primary(tx)
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:ARC001]', 'full', 'open')")

            # Already-open program STILL hits X17 strictly before lifecycle=='open' no-op, X16, and X12!
            order.clear()
            with pytest.raises(StateRefused) as exc:
                programs.reopen(tx, id="[ap:ARC001]", caller="mgr_primary", env={}, now=300.0)
            assert exc.value.code == "program_archived"
            assert order == ["X17"]
            assert seen_x17[-1] == {
                "program": "[ap:ARC001]",
                "current_lifecycle": "open",
                "caller": "mgr_primary",
            }

            # When X17 passes on an already-open program, early return fires before X16 and X12.
            block_x17["on"] = False
            order.clear()
            res = programs.reopen(tx, id="[ap:ARC001]", caller="mgr_primary", env={}, now=301.0)
            assert res == {"id": "[ap:ARC001]", "reopened": False}
            assert order == ["X17"]

            # On a sealed program, exact hook sequence is X17 -> X16 -> X12.
            programs.seal(tx, id="[ap:ARC001]", caller="mgr_primary", env={}, now=302.0)
            order.clear()
            res2 = programs.reopen(tx, id="[ap:ARC001]", caller="mgr_primary", env={}, now=303.0)
            assert res2 == {"id": "[ap:ARC001]", "reopened": True}
            assert order == ["X17", "X16", "X12"]
            assert seen_x17[-1]["current_lifecycle"] == "sealed"
    finally:
        store.close()


def test_rule7_f8_required_when_operations_kept_and_rule5_when_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty_cfg = _write_ownership(tmp_path, fillers_toml="extension_fillers = []\n", name="empty.toml")
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", empty_cfg)

    store = Store.memory()
    state_schema.ensure(store)
    try:
        # Rule 5: with 'operations' absent from SCHEMA_CODE_VERSIONS, empty extension_fillers passes.
        assert "operations" not in store_mod.SCHEMA_CODE_VERSIONS
        with store.write("state") as tx:
            _seed_primary(tx)
            programs.birth(tx, id="[ap:R50001]", kind="full", started_by="mgr_primary", excluded_families=[], env={}, now=100.0)
            programs.seal(tx, id="[ap:R50001]", caller="mgr_primary", env={}, now=101.0)
            assert programs.reopen(tx, id="[ap:R50001]", caller="mgr_primary", env={}, now=102.0)["reopened"] is True

        # Rule 7: with 'operations' statically kept, absent F8 fails closed on X16 and X17!
        kept_ops = dict(store_mod.SCHEMA_CODE_VERSIONS)
        kept_ops["operations"] = (1, "kept")
        monkeypatch.setattr(store_mod, "SCHEMA_CODE_VERSIONS", kept_ops)

        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc:
                programs.birth(tx, id="[ap:R70001]", kind="full", started_by="mgr_primary", excluded_families=[], env={}, now=200.0)
            assert exc.value.code == "required_piece_missing:F8"

            with pytest.raises(StateRefused) as exc:
                programs.reopen(tx, id="[ap:R50001]", caller="mgr_primary", env={}, now=201.0)
            assert exc.value.code == "required_piece_missing:F8"

            with pytest.raises(StateRefused) as exc:
                sessions.pre_effect_start(
                    tx, start_key="sk-r7", engine="opencode", native_source="new",
                    start_args={"program": "[ap:R50001]"}, now=202.0,
                )
            assert exc.value.code == "required_piece_missing:F8"

            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row={
                        "id": "ses_r7_start",
                        "engine": "opencode",
                        "program": "[ap:R50001]",
                        "program_kind": "program",
                        "role": "worker",
                        "close_on_done": 0,
                        "requested_model": "anthropic/claude-opus-4-6",
                    },
                    catalog=_CATALOG,
                    env={},
                    now=203.0,
                )
            assert exc.value.code == "required_piece_missing:F8"

            _seed_open_worker(tx, "ses_r7_w", program="[ap:R50001]", socket=None)
            with pytest.raises(StateRefused) as exc:
                sessions.declare_socket(tx, session="ses_r7_w", socket="[ap:SKTR71]", caller="ses_r7_w", env={}, now=204.0)
            assert exc.value.code == "required_piece_missing:F8"

            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:R50001]", session="ses_r7_w", expect_holder=None,
                    first_input={"key": "fi-r7", "kind": "steer", "sender": "mgr_primary", "body": "go", "delivery": "steer"},
                    caller="mgr_primary", env={}, now=205.0,
                )
            assert exc.value.code == "required_piece_missing:F8"
    finally:
        store.close()


def test_engine_schema_step_11_fences_engine_10_processes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ENGINE_SCHEMA step 11 (min_writer_version=11) fences every engine<=10 process on Store.open and Store.write."""
    db_path = tmp_path / "fenced.sqlite3"
    with Store.open(db_path) as store:
        state_schema.ensure(store)

    # Simulate an older engine<=10 build (even one declaring 'operations' kept).
    old_versions = dict(store_mod.SCHEMA_CODE_VERSIONS)
    old_versions["engine"] = (10, "kept")
    old_versions["operations"] = (1, "kept")
    monkeypatch.setattr(store_mod, "SCHEMA_CODE_VERSIONS", old_versions)

    with pytest.raises(StaleBuildError) as exc_open:
        Store.open(db_path)
    assert exc_open.value.schema_name == "engine"
    assert exc_open.value.disk_floor == 11
    assert exc_open.value.code_version == 10

    # Also prove an already-open engine<=10 connection is fenced on every Store.write (state AND mark) with zero writes.
    monkeypatch.undo()
    with Store.open(db_path) as live_store:
        monkeypatch.setattr(store_mod, "SCHEMA_CODE_VERSIONS", old_versions)
        for mod in ("state", "mark"):
            with pytest.raises(StaleBuildError) as exc_write:
                with live_store.write(mod) as tx:
                    tx.execute("INSERT INTO programs(id) VALUES ('[ap:STALE1]')")
            assert exc_write.value.schema_name == "engine"
            assert exc_write.value.disk_floor == 11
            assert exc_write.value.code_version == 10
        assert live_store.read("SELECT COUNT(*) FROM programs")[0][0] == 0


def _seed_archive_tables(db_path: Path, *, active_count: int, completed_count: int) -> None:
    conn = sqlite3.connect(db_path)
    try:
        for stmt in _ARCHIVE_OPS_DDL:
            conn.execute(stmt)
        rows = []
        for i in range(completed_count):
            rows.append((
                "[ap:PRG001]", "cut_move", f"00000000-0000-4000-8000-{i:012x}",
                None, "confirmed", "job:oc-archive-daily", 100, 10, "boot-1", 1000.0 + i,
            ))
        for i in range(active_count):
            prog = "[ap:PRG001]" if i % 2 == 0 else ("[ap:PRG002]" if i % 4 == 1 else None)
            phase = "in_progress" if i % 3 != 0 else "not known"
            src = f"11111111-1111-4111-8111-{i:012x}"
            tgt = f"22222222-2222-4222-8222-{i:012x}" if i % 5 == 0 else None
            rows.append((
                prog, "cut_move", src, tgt, phase, "job:oc-archive-daily", 200, 20, "boot-1", 5000.0 + i,
            ))
        conn.executemany(
            "INSERT INTO archive_operations("
            "program, kind, source_handle, target_handle, phase, actor, owner_pid, owner_start, owner_boot, prepared_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute(
            "INSERT INTO program_archives(program, archive_path, archive_sha256, observed_by, observed_at, basis) "
            "VALUES ('[ap:ARC999]', '/tmp/archive.json', ?, 'mgr_primary', 9000.0, 'confirmed_delete')",
            ("a" * 64,),
        )
        conn.commit()
    finally:
        conn.close()


def test_room_active_archive_operations_b3_bounded_and_unknown_coverage(tmp_path: Path) -> None:
    """Room archive readers return unknown_coverage when tables absent, enforce validation, and stay B3 O(limit) bounded."""
    # Absent tables -> native unknown_coverage with zero _has_table probes
    empty_db = tmp_path / "empty_ops.sqlite3"
    with Store.open(empty_db) as store:
        state_schema.ensure(store)
        room = Room(store)
        assert room.active_archive_operations()["code"] == "unknown_coverage"
        assert room.active_archive_operations_by_handles(["11111111-1111-4111-8111-000000000000"])["code"] == "unknown_coverage"
        assert room.program_archive("[ap:ARC999]")["code"] == "unknown_coverage"

        # Argument validation fires before SQL
        assert room.active_archive_operations(limit=0)["code"] == "invalid_argument"
        assert room.active_archive_operations(limit=201)["code"] == "invalid_argument"
        assert room.active_archive_operations(limit=True)["code"] == "invalid_argument"
        assert room.active_archive_operations(program="not-an-ap")["code"] == "invalid_argument"
        assert room.active_archive_operations_by_handles([])["code"] == "invalid_argument"
        assert room.active_archive_operations_by_handles(["[ap:PRG001]"])["code"] == "invalid_argument"
        assert room.active_archive_operations_by_handles(["11111111"])["code"] == "invalid_argument"
        assert room.active_archive_operations_by_handles(["11111111-1111-4111-8111-00000000000A"])["code"] == "invalid_argument"
        assert room.program_archive("bad-handle")["code"] == "invalid_argument"

    # B3 bounded visited work: small table vs large table (2000 completed + 1500 active)
    small_db = tmp_path / "small_ops.sqlite3"
    large_db = tmp_path / "large_ops.sqlite3"
    for p, act_n, comp_n in ((small_db, 50, 20), (large_db, 1500, 2000)):
        with Store.open(p) as s:
            state_schema.ensure(s)
        _seed_archive_tables(p, active_count=act_n, completed_count=comp_n)

    def _measure_steps(db_path: Path, fn_name: str, **kwargs: Any) -> tuple[dict[str, Any], int]:
        steps = 0

        def _cb() -> int:
            nonlocal steps
            steps += 1
            return 0

        with Store.open(db_path) as s:
            s.db.set_progress_handler(_cb, 1)
            try:
                res = getattr(Room(s), fn_name)(**kwargs)
            finally:
                s.db.set_progress_handler(None, 0)
        return res, steps

    small_all, steps_small_all = _measure_steps(small_db, "active_archive_operations", limit=5)
    large_all, steps_large_all = _measure_steps(large_db, "active_archive_operations", limit=5)
    assert small_all["ok"] is True and len(small_all["items"]) == 5
    assert large_all["ok"] is True and len(large_all["items"]) == 5
    assert [r["id"] for r in large_all["items"]] == sorted(r["id"] for r in large_all["items"])
    # Bounded work: 30x more rows must not scale step count linearly (must stay well under 2.5x).
    assert steps_large_all <= max(steps_small_all * 2.5, steps_small_all + 200)

    small_prog, steps_small_prog = _measure_steps(small_db, "active_archive_operations", program="[ap:PRG001]", limit=5)
    large_prog, steps_large_prog = _measure_steps(large_db, "active_archive_operations", program="[ap:PRG001]", limit=5)
    assert small_prog["ok"] is True and len(small_prog["items"]) == 5
    assert large_prog["ok"] is True and len(large_prog["items"]) == 5
    assert all(r["program"] == "[ap:PRG001]" for r in large_prog["items"])
    assert steps_large_prog <= max(steps_small_prog * 2.5, steps_small_prog + 200)

    # EXPLAIN QUERY PLAN verifies partial index use with zero table scan or temp B-tree
    conn = sqlite3.connect(large_db)
    try:
        plan_phase = " ".join(
            r[3] for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM archive_operations "
                "WHERE phase = 'in_progress' AND phase IN ('in_progress', 'not known') "
                "AND id > 0 ORDER BY id ASC LIMIT 5"
            )
        )
        assert "archive_operations_active_phase" in plan_phase
        assert "TEMP B-TREE" not in plan_phase.upper()
        plan_prog = " ".join(
            r[3] for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM archive_operations "
                "WHERE program = '[ap:PRG001]' AND phase IN ('in_progress', 'not known') "
                "AND id > 0 ORDER BY id ASC LIMIT 5"
            )
        )
        assert "archive_operations_active_program" in plan_prog
        assert "TEMP B-TREE" not in plan_prog.upper()
    finally:
        conn.close()

    # Handle lookup matches both source_handle and target_handle, deduplicated by id ASC, skipping confirmed rows.
    with Store.open(large_db) as s:
        room = Room(s)
        hit = room.active_archive_operations_by_handles([
            "11111111-1111-4111-8111-000000000000",  # source of active row 0
            "22222222-2222-4222-8222-000000000000",  # target of same active row 0 (dedup!)
            "22222222-2222-4222-8222-000000000005",  # target of active row 5
            "00000000-0000-4000-8000-000000000000",  # confirmed row (ignored)
        ])
        assert hit["ok"] is True
        assert len(hit["items"]) == 2
        assert hit["items"][0]["id"] < hit["items"][1]["id"]

        # Room.program_archive PK lookup + not_found
        arch = room.program_archive("[ap:ARC999]")
        assert arch["ok"] is True
        assert arch["data"] == {
            "program": "[ap:ARC999]",
            "archive_path": "/tmp/archive.json",
            "archive_sha256": "a" * 64,
            "observed_by": "mgr_primary",
            "observed_at": 9000.0,
            "basis": "confirmed_delete",
        }
        assert room.program_archive("[ap:NOARC1]")["code"] == "not_found"
