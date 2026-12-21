"""Unit 2 checkpoint 2c-hooks tests for CH-W (generalized *_write_modules, 16-tuple Store.write, F8 X7 Rule 7, quick-lead stop).

Private temporary / in-memory SQLite stores only.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import types
from typing import Any

import pytest

from engine import identity
from engine import store as store_mod
from engine.mark import schema as mark_schema
from engine.state import (
    StateRefused,
    close_write_modules,
    programs,
    reopen_write_modules,
    resume_write_modules,
    schema as state_schema,
    seal_write_modules,
    seat_write_modules,
    sessions,
    start_write_modules,
    stop_write_modules,
)
from engine.store import ALLOWED_MODULE_COMPOSITIONS, Store, StoreError, WriteRefused


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _reg_mod(monkeypatch: pytest.MonkeyPatch, name: str, attrs: dict[str, Any]) -> None:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)


def _write_ownership(tmp_path: Path, *, fillers_toml: str, name: str = "own.toml") -> Path:
    path = tmp_path / name
    if fillers_toml.lstrip().startswith("[["):
        text = "message_key_families = []\n\n" + fillers_toml
    else:
        text = fillers_toml + "\nmessage_key_families = []\n"
    path.write_text(text, encoding="utf-8")
    return path


def test_generalized_write_modules_helpers_and_16_tuple_compositions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All 7 *_write_modules() helpers resolve dynamically from bound fillers and validate against 16-tuple Store.write."""
    empty_cfg = _write_ownership(tmp_path, fillers_toml="extension_fillers = []\n", name="empty.toml")
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", empty_cfg)
    assert seal_write_modules() == "state"
    assert stop_write_modules(kind="done") == "state"
    assert stop_write_modules(kind="pause") == "state"
    assert start_write_modules() == "state"
    assert seat_write_modules() == "state"
    assert close_write_modules() == "state"
    assert resume_write_modules() == "state"
    assert reopen_write_modules() == "state"

    mod_name = "_test_2ch_chw_multi"
    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "f3": lambda ctx: {"X1": lambda tx, **k: None, "X6": lambda tx, **k: None, "X7": lambda tx, **k: None},
            "f8": lambda ctx: {"X1": lambda tx, **k: None, "X5": lambda tx, **k: None, "X7": lambda tx, **k: None},
            "f5": lambda ctx: {"X1": lambda tx, **k: None, "X2": lambda tx, **k: None, "X5": lambda tx, **k: None, "X20": lambda tx, **k: None},
            "f2": lambda ctx: {"X12": lambda tx, **k: None},
        },
    )
    multi_cfg = _write_ownership(
        tmp_path,
        name="multi.toml",
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F3"\nfactory = "{mod_name}:f3"\ninterfaces = ["X1", "X6", "X7"]\nstore_modules = ["alloc"]\n\n'
            f'[[extension_fillers]]\npiece = "F8"\nfactory = "{mod_name}:f8"\ninterfaces = ["X1", "X5", "X7"]\nstore_modules = ["operations"]\n\n'
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:f5"\ninterfaces = ["X1", "X2", "X5", "X20"]\nstore_modules = ["supervision"]\n\n'
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:f2"\ninterfaces = ["X12"]\nstore_modules = ["purge"]\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", multi_cfg)

    assert seal_write_modules() == ("alloc", "operations", "state")
    assert stop_write_modules(kind="done") == ("alloc", "operations", "state", "supervision")
    assert stop_write_modules(kind="pause") == ("operations", "state", "supervision")
    # A closing stop is an everyday park (X5 + X22), not an X6 close, so F3's X6 'alloc' is not needed.
    assert stop_write_modules(kind="pause", close=True) == ("operations", "state", "supervision")
    assert start_write_modules() == ("alloc", "operations", "purge", "state", "supervision")
    assert seat_write_modules() == ("purge", "state", "supervision")  # Locked §5.5: no X6.
    assert close_write_modules() == "state"
    assert resume_write_modules() == ("alloc", "operations", "state", "supervision")
    assert reopen_write_modules() == ("purge", "state")

    # Verify all 16 static compositions open cleanly, while warm/desk-3-tuple/unsorted refuse loudly,
    # and backup_watch_health is NOT in operations's exact table set.
    assert len(ALLOWED_MODULE_COMPOSITIONS) == 17
    store = Store.memory()
    state_schema.ensure(store)
    try:
        for comp in sorted(ALLOWED_MODULE_COMPOSITIONS):
            with store.write(comp) as tx:
                assert tx.modules == frozenset(comp)

        for bad in (
            ("supervision", "state"),          # unsorted
            ("state", "warm"),                 # warm strictly single-module
            ("alloc", "desk", "state"),        # desk is 2-tuple-only
            ["alloc", "state"],                # list, not tuple
            ("alloc", "mark", "state"),        # unadmitted module
        ):
            with pytest.raises(StoreError):
                with store.write(bad):  # type: ignore[arg-type]
                    pass

        with pytest.raises(WriteRefused):
            with store.write("operations") as tx:
                tx.execute("CREATE TABLE backup_watch_health(id INTEGER PRIMARY KEY)")
    finally:
        store.close()

    # Combining desk + alloc on the same interface produces an unadmitted 3-tuple -> invalid_store_composition.
    bad_cfg = _write_ownership(
        tmp_path,
        name="bad_desk_combo.toml",
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F6"\nfactory = "{mod_name}:f2"\ninterfaces = ["X12"]\nstore_modules = ["desk"]\n\n'
            f'[[extension_fillers]]\npiece = "F3"\nfactory = "{mod_name}:f2"\ninterfaces = ["X12"]\nstore_modules = ["alloc"]\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", bad_cfg)
    with pytest.raises(StateRefused) as exc_comp:
        reopen_write_modules()
    assert exc_comp.value.code == "invalid_store_composition"


def test_seal_attested_tx_modules_check_and_f8_x7_rule7(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """programs.seal checks generalized tx.modules (missing_store_module) and enforces Rule 7 F8/X7 when operations kept."""
    x7_seen: list[str] = []
    mod_name = "_test_2ch_chw_seal"
    _reg_mod(
        monkeypatch,
        mod_name,
        {"make_f8": lambda ctx: {"X7": lambda tx, **kw: x7_seen.append(kw["program"])}},
    )
    cfg_f8 = _write_ownership(
        tmp_path,
        name="f8_seal.toml",
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F8"\nfactory = "{mod_name}:make_f8"\n'
            'interfaces = ["X7"]\nstore_modules = ["operations"]\n'
        ),
    )
    cfg_empty = _write_ownership(tmp_path, fillers_toml="extension_fillers = []\n", name="empty_seal.toml")

    store = Store.memory()
    state_schema.ensure(store)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('mgr', 'opencode', 'manager', 1, 'role:primary', 1, 0, 0, ?, 100.0)",
                (_sha256("m"),),
            )
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:SL0001]', 'full', 'open')")
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:SL0002]', 'full', 'open')")

        # Bound F8 X7 requires 'operations' in tx.modules -> plain Store.write('state') refuses missing_store_module!
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_f8)
        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc_mod:
                programs.seal(tx, id="[ap:SL0001]", caller="mgr", env={}, now=200.0)
            assert exc_mod.value.code == "missing_store_module"

        # Opening Store.write(seal_write_modules()) admits ('operations', 'state') and invokes X7.
        assert seal_write_modules() == ("operations", "state")
        with store.write(seal_write_modules()) as tx:
            res = programs.seal(tx, id="[ap:SL0001]", caller="mgr", env={}, now=201.0)
            assert res["sealed"] is True
        assert x7_seen == ["[ap:SL0001]"]

        # Rule 7: when 'operations' is statically kept and F8 X7 is absent -> required_piece_missing:F8.
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_empty)
        kept_ops = dict(store_mod.SCHEMA_CODE_VERSIONS)
        kept_ops["operations"] = (1, "kept")
        monkeypatch.setattr(store_mod, "SCHEMA_CODE_VERSIONS", kept_ops)
        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc_r7:
                programs.seal(tx, id="[ap:SL0002]", caller="mgr", env={}, now=202.0)
            assert exc_r7.value.code == "required_piece_missing:F8"
    finally:
        store.close()


def test_stop_quick_lead_auto_seal_x7_before_x5_and_non_sealing_done_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Quick-lead done stop runs X7 before X5 (holds_seat==0 at X5); non-sealing done stop admits operations for X5."""
    order: list[tuple[str, Any]] = []

    def _x7(tx: Any, *, program: str, **kw: Any) -> None:
        assert "operations" in tx.modules
        tx.execute("INSERT INTO program_waits(program, event) VALUES (?, 'x7_seal')", (program,))
        order.append(("X7", program))

    def _x5(tx: Any, *, caller: str, kind: str, **kw: Any) -> None:
        assert "operations" in tx.modules
        row = tx.execute("SELECT holds_seat, program FROM sessions WHERE id = ?", (caller,)).fetchone()
        tx.execute("INSERT INTO program_waits(program, event) VALUES (?, ?)", (row["program"], f"x5_{kind}"))
        order.append(("X5", {"session": caller, "kind": kind, "holds_seat": row["holds_seat"]}))

    def _x6(tx: Any, *, session: str, **kw: Any) -> None:
        order.append(("X6", session))

    mod_name = "_test_2ch_chw_stop"
    _reg_mod(monkeypatch, mod_name, {"make_f8": lambda ctx: {"X7": _x7, "X5": _x5, "X6": _x6}})
    cfg = _write_ownership(
        tmp_path,
        name="stop_f8.toml",
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F8"\nfactory = "{mod_name}:make_f8"\n'
            'interfaces = ["X7", "X5", "X6"]\nstore_modules = ["operations"]\n\n'
            '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\n'
            'interfaces = ["X14"]\nstore_modules = []\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = Store.memory()
    state_schema.ensure(store)
    store.schema(mark_schema.SCHEMA_NAME, mark_schema.SCHEMA)
    with store.write("operations") as tx:
        tx.execute("CREATE TABLE program_waits(id INTEGER PRIMARY KEY AUTOINCREMENT, program TEXT, event TEXT)")
    try:
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:QPRG1]', 'quick', 'open')")
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:FPRG1]', 'full', 'open')")
            tx.execute(
                "INSERT INTO sessions(id, engine, program, role, generation, seat, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_qlead', 'opencode', '[ap:QPRG1]', 'worker', 1, 'program:[ap:QPRG1]', 1, 0, 0, ?, 100.0)",
                (_sha256("ql"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, program, role, generation, seat, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_flead', 'opencode', '[ap:FPRG1]', 'conductor', 1, 'program:[ap:FPRG1]', 1, 0, 0, ?, 100.0)",
                (_sha256("fl"),),
            )
            q_mid = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                "VALUES ('qm1', 'steer', 'ses_flead', 'program:[ap:QPRG1]', 'run', 'now', 'steer', 100.0, 'passed', 1, 'ses_qlead', 1)"
            ).lastrowid
            f_mid = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                "VALUES ('fm1', 'steer', 'ses_qlead', 'program:[ap:FPRG1]', 'run', 'now', 'steer', 100.0, 'passed', 1, 'ses_flead', 1)"
            ).lastrowid

        # Quick program lead done stop: auto-seals -> X7 runs before X5, and holds_seat == 0 when X5 runs!
        order.clear()
        res_q = sessions.stop(store, caller="ses_qlead", covers=q_mid, kind="done", env={}, now=300.0)
        assert res_q["changed"] is True
        assert store.read("SELECT lifecycle FROM programs WHERE id = '[ap:QPRG1]'")[0]["lifecycle"] == "sealed"
        assert ("X7", "[ap:QPRG1]") in order
        x5_entry = [e for e in order if e[0] == "X5"][0]
        assert order.index(x5_entry) > order.index(("X7", "[ap:QPRG1]"))
        assert x5_entry[1]["holds_seat"] == 0

        # Full program lead done stop (non-sealing): operations admitted for X5, X7 not called, holds_seat == 1 at X5!
        order.clear()
        res_f = sessions.stop(store, caller="ses_flead", covers=f_mid, kind="done", close=False, env={}, now=310.0)
        assert res_f["changed"] is True
        assert store.read("SELECT lifecycle FROM programs WHERE id = '[ap:FPRG1]'")[0]["lifecycle"] == "open"
        assert all(tag != "X7" for tag, _ in order)
        assert order == [("X5", {"session": "ses_flead", "kind": "done", "holds_seat": 1})]
        waits_rows = store.read("SELECT program, event FROM program_waits ORDER BY id ASC")
        assert [(r["program"], r["event"]) for r in waits_rows] == [
            ("[ap:QPRG1]", "x7_seal"),
            ("[ap:QPRG1]", "x5_done"),
            ("[ap:FPRG1]", "x5_done"),
        ]
    finally:
        store.close()
