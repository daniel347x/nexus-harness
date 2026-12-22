"""K1 locked central residuals boundary tests (C1-C3).

Runs strictly on tmp_path and Store.memory() with zero live store or OS unit contact:
  - C1: final X-12 [[units]] timer rows, Unit 9 I-13 actors, and usage-db-sample halt_class='run'
  - C2: exact 1-to-1 PRAGMA table_info match for all 11 kept step-4 engine.alloc.* tables (117 cols)
  - C3: real write-module unions (close_write_modules X6+X19, pre_effect_write_modules X1+X12,
        claim_write_modules X3) and sessions.request_close Cohort A X19 tx.modules enforcement
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import tomllib
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
PROD_OWNERSHIP = REPO_ROOT / "config" / "field_ownership.toml"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oc_engine  # noqa: E402
import oc_tripwire  # noqa: E402
from engine import identity, store as engine_store  # noqa: E402
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.alloc.store import Allocator  # noqa: E402
from engine.identity import INIT_CGROUP_NS  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.state import (  # noqa: E402
    StateRefused,
    __all__ as STATE_ALL,
    claim_write_modules,
    close_write_modules,
    drain_write_modules,
    failed_start_write_modules,
    pre_effect_write_modules,
    park_write_modules,
    reopen_write_modules,
    resume_write_modules,
    schema as state_schema,
    seal_write_modules,
    seat_write_modules,
    sessions as state_sessions,
    start_write_modules,
    stop_write_modules,
)
from engine.store import Store  # noqa: E402

# Module-level event collector for real importable synthetic filler factories (zero fake sys.modules).
_CALL_LOG: list[tuple[str, dict[str, Any]]] = []


def _factory_x19_only(_ctx: Any) -> dict[str, Any]:
    def _x19(tx: Any, **kwargs: Any) -> None:
        _CALL_LOG.append(("X19", dict(kwargs)))

    return {"X19": _x19}


def _factory_x6_only(_ctx: Any) -> dict[str, Any]:
    def _x6(tx: Any, **kwargs: Any) -> None:
        _CALL_LOG.append(("X6", dict(kwargs)))

    return {"X6": _x6}


def _factory_x22_only(_ctx: Any) -> dict[str, Any]:
    def _x22(tx: Any, **kwargs: Any) -> None:
        _CALL_LOG.append(("X22", dict(kwargs)))

    return {"X22": _x22}


def _factory_x1_only(_ctx: Any) -> dict[str, Any]:
    def _x1(tx: Any, **kwargs: Any) -> None:
        _CALL_LOG.append(("X1", dict(kwargs)))

    return {"X1": _x1}


def _factory_x12_only(_ctx: Any) -> dict[str, Any]:
    def _x12(tx: Any, **kwargs: Any) -> None:
        _CALL_LOG.append(("X12", dict(kwargs)))

    return {"X12": _x12}


def _factory_x3_only(_ctx: Any) -> dict[str, Any]:
    def _x3(tx: Any, **kwargs: Any) -> None:
        _CALL_LOG.append(("X3", dict(kwargs)))

    return {"X3": _x3}


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _setup_cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str) -> None:
    ns_link = tmp_path / f"ns_{unit}"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / f"cg_{unit}"
    cg.write_text(f"0::/system.slice/{unit}.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)


def _write_ownership(tmp_path: Path, *, fillers_toml: str, actors_toml: str = "", name: str = "own.toml") -> Path:
    path = tmp_path / name
    parts = ["message_key_families = []"]
    if fillers_toml.strip():
        parts.append(fillers_toml.strip())
    else:
        parts.append("extension_fillers = []")
    if actors_toml.strip():
        parts.append(actors_toml.strip())
    else:
        parts.append("non_session_actors = []")
    path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    return path


# --------------------------------------------------------------------------- C2: 11-table engine.alloc.* ownership


def test_alloc_step4_field_ownership_matches_pragma_table_info_1_to_1() -> None:
    """All 117 columns across all 11 kept step-4 alloc tables match config/field_ownership.toml 1-to-1."""
    raw_text = PROD_OWNERSHIP.read_text(encoding="utf-8")
    # Negative assertion: zero transitional placeholder marker in field_ownership.toml.
    assert "MOVING" not in raw_text

    parsed = tomllib.loads(raw_text)
    fields = parsed["fields"]

    store = Store.memory()
    try:
        alloc_schema.ensure(store)
        live_columns: dict[str, list[str]] = {}
        for table in alloc_schema.ALLOC_TABLES:
            cols = [row["name"] for row in store.read(f"PRAGMA table_info({table})")]
            assert cols, f"PRAGMA table_info returned no columns for {table}"
            live_columns[table] = cols
    finally:
        store.close()

    assert len(live_columns) == 11
    assert sum(len(cols) for cols in live_columns.values()) == 117

    alloc_rows = [row for row in fields if str(row.get("block", "")).startswith("engine.alloc.")]
    assert len(alloc_rows) == 117

    required_keys = ("block", "field", "plane", "table", "column", "owner_script", "moment")
    seen_alloc_pairs: set[tuple[str, str]] = set()
    declared_by_table: dict[str, list[str]] = {}
    for row in alloc_rows:
        for key in required_keys:
            val = row.get(key)
            assert isinstance(val, str) and val.strip(), f"missing or empty {key!r} in {row!r}"
        assert row["plane"] == "managed"
        assert row["field"] == row["column"]
        tbl = row["table"]
        assert row["block"] == f"engine.alloc.{tbl}"
        pair = (tbl, row["column"])
        assert pair not in seen_alloc_pairs, f"duplicate engine.alloc.* field {pair!r}"
        seen_alloc_pairs.add(pair)
        declared_by_table.setdefault(tbl, []).append(row["column"])

        for writer in row["owner_script"].split(";"):
            writer_clean = writer.strip()
            prefix = "engine.alloc.store.Allocator."
            assert writer_clean.startswith(prefix), f"unexpected owner_script {writer_clean!r}"
            method_name = writer_clean[len(prefix) :]
            assert hasattr(Allocator, method_name), f"Allocator.{method_name} does not exist"

    assert set(declared_by_table.keys()) == set(alloc_schema.ALLOC_TABLES)
    for tbl, cols in live_columns.items():
        assert declared_by_table[tbl] == cols, f"column mismatch on {tbl}"

    # Global uniqueness across all managed (table, column) entries in field_ownership.toml.
    global_pairs: set[tuple[str, str]] = set()
    for row in fields:
        tbl = row.get("table")
        col = row.get("column")
        if tbl and col:
            pair = (tbl, col)
            assert pair not in global_pairs, f"duplicate global (table, column) {pair!r}"
            global_pairs.add(pair)


# --------------------------------------------------------------------------- C1: Unit 9 I-13 actors & X-12 units


def test_unit9_i13_non_session_actors_load_with_exact_acts() -> None:
    """All 4 newly registered Unit 9 system job actors load via engine.identity.load_non_session_actors."""
    actors = identity.load_non_session_actors()

    expected = {
        "oc-census.service": ("job:oc-census", "job", ("own_failure", "notice")),
        "oc-export.service": ("job:oc-export", "job", ("own_failure", "notice")),
        "oc-vitals.service": ("job:oc-vitals", "job", ("own_failure",)),
        "oc-wfsize.service": ("job:oc-wfsize", "job", ("own_failure", "notice")),
    }
    for unit_name, (actor_id, kind, acts) in expected.items():
        row = actors.get(unit_name)
        assert row is not None, f"missing actor for {unit_name}"
        assert row["id"] == actor_id
        assert row["kind"] == kind
        assert row["unit"] == unit_name
        assert tuple(row["acts"]) == acts

    # Negative assertion: cut O12 handoff-line timer actor must not exist.
    assert "oc-context-line.service" not in actors


def test_x12_unit_registry_and_watched_units_c1_rows_and_halt_classes() -> None:
    """All 11 new timer_job rows + usage-db-sample/oc-upgrade-watch halt_class='run' validate in both loaders."""
    # U6-P15 precondition for usage-db-sample halt_class='run': legacy wake/login scripts are deleted.
    assert not (SCRIPTS_DIR / "oc_usage_wake.py").exists()
    assert not (SCRIPTS_DIR / "codex_login.py").exists()

    reg_rows = oc_tripwire.load_unit_registry(PROD_OWNERSHIP)
    by_unit = {row["unit"]: row for row in reg_rows}
    timers = {row["timer"] for row in reg_rows if row.get("timer")}

    expected_new_units = {
        "usage-db-build.service": ("unit9", "usage-db-build.timer"),
        "oc-allocator-loop.service": ("unit6", "oc-allocator-loop.timer"),
        "oc-archive-daily.service": ("unit7", "oc-archive-daily.timer"),
        "oc-census.service": ("unit9", "oc-census.timer"),
        "oc-export.service": ("unit9", "oc-export.timer"),
        "oc-history-capture.service": ("unit7", "oc-history-capture.timer"),
        "oc-history-sweep.service": ("unit7", "oc-history-sweep.timer"),
        "oc-mem-claims.service": ("unit9", "oc-mem-claims.timer"),
        "oc-mem-ingest.service": ("unit9", "oc-mem-ingest.timer"),
        "oc-vitals.service": ("unit9", "oc-vitals.timer"),
        "oc-wfsize.service": ("unit9", "oc-wfsize.timer"),
    }
    for unit_name, (owner_unit, timer_name) in expected_new_units.items():
        row = by_unit.get(unit_name)
        assert row is not None, f"missing [[units]] row for {unit_name}"
        assert row["owner_unit"] == owner_unit
        assert row["manager"] == "system"
        assert row["class"] == "timer_job"
        assert row["timer"] == timer_name
        assert row["halt_class"] == "pause"

    assert by_unit["usage-db-sample.service"]["halt_class"] == "run"
    assert by_unit["oc-upgrade-watch.service"]["halt_class"] == "run"

    # Negative assertions: zero cut O12 unit/timer and zero retired timers.
    assert "oc-context-line.service" not in by_unit
    assert "oc-context-line.timer" not in timers
    retired = {
        "oc-desk-sweep.timer",
        "oc-engine.timer",
        "oc-engine-check.timer",
        "oc-strands.timer",
        "oc-marks.timer",
    }
    assert not (timers & retired)
    assert not any(t.startswith("oc-mail-") for t in timers)

    watched = oc_engine.load_watched_units(PROD_OWNERSHIP)
    watched_by_name = {u.name: u for u in watched}
    for unit_name, (_owner_unit, timer_name) in expected_new_units.items():
        assert unit_name in watched_by_name
        assert watched_by_name[unit_name].manager == "system"
        assert watched_by_name[unit_name].kind == "timer_service"
        assert timer_name in watched_by_name
        assert watched_by_name[timer_name].manager == "system"
        assert watched_by_name[timer_name].kind == "timer"


# --------------------------------------------------------------------------- C3: real write-module unions


def test_all_write_module_selectors_canonical_against_production_toml() -> None:
    """Every *_write_modules() selector resolves to one of the 16 locked ALLOWED_MODULE_COMPOSITIONS."""
    assert len(engine_store.ALLOWED_MODULE_COMPOSITIONS) == 17
    assert "pre_effect_write_modules" in STATE_ALL
    assert "claim_write_modules" in STATE_ALL

    # [ap:40QKKD] rev 5 §5.5: F2 X6 deleted; seal/stop_done/close resolve over X7/X22/X19 without purge.
    expected_prod = {
        "seal": (seal_write_modules(), ("alloc", "operations", "state", "supervision")),
        "stop_done": (stop_write_modules(kind="done"), ("alloc", "operations", "state", "supervision")),
        "stop_close": (stop_write_modules(kind="blocked", close=True), ("operations", "state", "supervision")),
        "park": (park_write_modules(), ("state", "supervision")),
        "stop_plain": (stop_write_modules(kind="blocked", close=False), ("operations", "state", "supervision")),
        "start": (start_write_modules(), ("alloc", "operations", "purge", "state", "supervision")),
        "seat": (seat_write_modules(), ("purge", "state", "supervision")),
        "close": (close_write_modules(), ("state", "supervision")),
        "resume": (resume_write_modules(), ("alloc", "operations", "state", "supervision")),
        "reopen": (reopen_write_modules(), ("purge", "state")),
        "drain": (drain_write_modules(), ("purge", "state")),
        "failed_start": (failed_start_write_modules(), ("purge", "state", "supervision")),
        "pre_effect": (pre_effect_write_modules(), ("alloc", "operations", "purge", "state", "supervision")),
        "claim": (claim_write_modules(), ("state", "supervision")),
    }
    for name, (actual, expected) in expected_prod.items():
        assert actual == expected, f"{name}: expected {expected!r}, got {actual!r}"
        assert actual in engine_store.ALLOWED_MODULE_COMPOSITIONS, f"{name}: {actual!r} not in ALLOWED_MODULE_COMPOSITIONS"


def test_write_module_selectors_under_synthetic_toml_isolating_x19_x12_x1_x3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Synthetic tmp_path TOMLs prove close(X6,X19), pre_effect(X1,X12), and claim(X3) track each interface."""
    # 1. No fillers -> all three collapse to single-module 'state'.
    cfg_empty = _write_ownership(tmp_path, fillers_toml="", name="empty.toml")
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_empty)
    assert close_write_modules() == "state"
    assert pre_effect_write_modules() == "state"
    assert claim_write_modules() == "state"

    # 2. X19-only filler declaring 'supervision' (zero X6 filler) -> close_write_modules() widens to ('state', 'supervision').
    cfg_x19 = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{__name__}:_factory_x19_only"\n'
            'interfaces = ["X19"]\nstore_modules = ["supervision"]\n'
        ),
        name="x19_only.toml",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_x19)
    assert close_write_modules() == ("state", "supervision")
    assert close_write_modules() in engine_store.ALLOWED_MODULE_COMPOSITIONS
    assert pre_effect_write_modules() == "state"
    assert claim_write_modules() == "state"

    # 3. Separate X1 ('alloc'), X12 ('purge'), and X3 ('supervision') fillers.
    cfg_split = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F3"\nfactory = "{__name__}:_factory_x1_only"\n'
            'interfaces = ["X1"]\nstore_modules = ["alloc"]\n\n'
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{__name__}:_factory_x12_only"\n'
            'interfaces = ["X12"]\nstore_modules = ["purge"]\n\n'
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{__name__}:_factory_x3_only"\n'
            'interfaces = ["X3"]\nstore_modules = ["supervision"]\n'
        ),
        name="split_x1_x12_x3.toml",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_split)
    assert pre_effect_write_modules() == ("alloc", "purge", "state")
    assert pre_effect_write_modules() in engine_store.ALLOWED_MODULE_COMPOSITIONS
    assert reopen_write_modules() == ("purge", "state")
    assert claim_write_modules() == ("state", "supervision")
    assert claim_write_modules() in engine_store.ALLOWED_MODULE_COMPOSITIONS
    assert close_write_modules() == "state"


def test_request_close_cohort_a_refuses_missing_x19_module_and_admits_close_write_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[ap:40QKKD] rev 5 §3.1/§3.3/§4.1/§5.5: Cohort A seat_cutoff_due refuses missing_store_module when X19's module is omitted and passes with close_write_modules(); oc-lifecycle mark_stopped invokes X22."""
    _CALL_LOG.clear()
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{__name__}:_factory_x19_only"\n'
            'interfaces = ["X19"]\nstore_modules = ["supervision"]\n\n'
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{__name__}:_factory_x22_only"\n'
            'interfaces = ["X22"]\nstore_modules = []\n'
        ),
        actors_toml=(
            '[[non_session_actors]]\n'
            'id = "job:oc-lifecycle"\n'
            'kind = "job"\n'
            'unit = "oc-lifecycle.service"\n'
            'acts = ["own_failure", "notice", "lifecycle_stop", "seat_cutoff_replace"]\n'
        ),
        name="cutoff_x19_mod.toml",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")

    store = Store.memory()
    state_schema.ensure(store)
    purge_schema.ensure(store)  # [ap:40QKKD] rev 5 §2.2: mark_stopped reads Room.purge
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, stopped_at, started_at, live_state, binding_sha256) "
                "VALUES ('ses_inbox', 'claude', 'inbox', 1, 'role:inbox', 1, 0, 0, NULL, 100.0, 'running', ?)",
                (_sha256("inb"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, started_at, live_state, binding_sha256) "
                "VALUES ('ses_deskrun', 'claude', 'desk-run', 1, NULL, 0, 0, 0, 1000.0, 'running', ?)",
                (_sha256("dr"),),
            )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_at, passed_seq) "
                "VALUES ('inb-1', 'steer', 'ses_primary', 'role:inbox', 'work', 'now', 'steer', 100.0, 'passed', 1, 'ses_inbox', 1000.0, 1)"
            )

        # Cohort A under store.write('state') omits X19's 'supervision' module -> missing_store_module ([ap:40QKKD] rev 5 §3.3/§5.5).
        with pytest.raises(StateRefused) as err:
            with store.write("state") as tx:
                state_sessions.seat_cutoff_due(tx, "ses_inbox", 6000.0)
        assert err.value.code == "missing_store_module"
        assert "supervision" in err.value.details.get("missing_modules", [])
        assert _CALL_LOG == []

        # Cohort A under store.write(close_write_modules()) includes ('state', 'supervision') -> seat_cutoff_due calls X19 and mark_stopped calls X22 ([ap:40QKKD] rev 5 §3.3/§4.1/§5.5).
        assert close_write_modules() == ("state", "supervision")
        with store.write(close_write_modules()) as tx:
            assert state_sessions.seat_cutoff_due(tx, "ses_inbox", 6000.0) is True
            res_a = state_sessions.mark_stopped(
                tx,
                session="ses_inbox",
                cause="act",
                attested_actor=True,
                env={},
                now=6000.0,
            )
        assert res_a == {"session": "ses_inbox", "changed": True, "status": "stopped",
                         "explicit_closed": None, "explicit_close_recorded": False}
        assert [iface for iface, _ in _CALL_LOG] == ["X19", "X22"]

        # Cohort B (desk-run) does not invoke X19 -> succeeds under store.write('state') without 'supervision' ([ap:40QKKD] rev 5 §3.3/§4.1).
        _CALL_LOG.clear()
        with store.write("state") as tx:
            assert state_sessions.seat_cutoff_due(tx, "ses_deskrun", 6000.0) is True
            res_b = state_sessions.mark_stopped(
                tx,
                session="ses_deskrun",
                cause="act",
                attested_actor=True,
                env={},
                now=6000.0,
            )
        assert res_b == {"session": "ses_deskrun", "changed": True, "status": "stopped",
                         "explicit_closed": None, "explicit_close_recorded": False}
        assert [iface for iface, _ in _CALL_LOG] == ["X22"]
    finally:
        store.close()


def test_pre_effect_start_aligns_with_pre_effect_write_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """sessions.pre_effect_start refuses missing_store_module on 'state' and runs X12+X1 under pre_effect_write_modules()."""
    _CALL_LOG.clear()
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F3"\nfactory = "{__name__}:_factory_x1_only"\n'
            'interfaces = ["X1"]\nstore_modules = ["alloc"]\n\n'
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{__name__}:_factory_x12_only"\n'
            'interfaces = ["X12"]\nstore_modules = ["purge"]\n'
        ),
        name="pre_effect_x1_x12.toml",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = Store.memory()
    state_schema.ensure(store)
    try:
        with pytest.raises(StateRefused) as err:
            with store.write("state") as tx:
                state_sessions.pre_effect_start(
                    tx,
                    start_key="start:k1:1",
                    engine="opencode",
                    native_source="ses_src_1",
                    now=1234.0,
                )
        assert err.value.code == "missing_store_module"
        assert sorted(err.value.details.get("missing_modules", [])) == ["alloc", "purge"]

        assert pre_effect_write_modules() == ("alloc", "purge", "state")
        with store.write(pre_effect_write_modules()) as tx:
            out = state_sessions.pre_effect_start(
                tx,
                start_key="start:k1:1",
                engine="opencode",
                native_source="ses_src_1",
                now=1234.0,
            )
        assert out == {"start_key": "start:k1:1", "engine": "opencode", "native_source": "ses_src_1"}
        assert [iface for iface, _ in _CALL_LOG] == ["X12", "X1", "X1"]
    finally:
        store.close()
