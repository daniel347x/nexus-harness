"""Unit 2 checkpoint 2c core tests for `sessions.start`, `pre_effect_start`, `next_generation`, and `close_failed_start`.

Private temporary / in-memory SQLite stores only; zero live-store touches.

Honestly pending tests (omitted here; never faked or skipped):
- F1's 5 cap/fork-limit filler tests (`test_cap_counts_open_counted_rows_in_the_start_transaction`,
  `test_idle_open_seat_counts`, `test_conductor_fork_never_counted`,
  `test_fork_limit_counts_open_manager_forks_of_the_caller`,
  `test_values_come_from_the_act_never_a_default`): pending F1.
- Unit 6 `U6-P8` live-catalog integration test: pending `U6-P8`.
"""
from __future__ import annotations

import hashlib
import inspect
from pathlib import Path
import sys
import types
from typing import Any

import pytest

from engine import identity
from engine.identity import INIT_CGROUP_NS
from engine.state import FillerLoadError, StateRefused, programs, schema, sessions
from engine.store import Store


_SAMPLE_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-4-6": {"family": "claude"},
        "google/gemini-4-neon": {"family": "gemini"},
        "openai/gpt-6-sol": {"family": "openai"},
        "deepseek/deepseek-4.1": {"family": "deepseek"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
    "ladders": {
        "safe_ladder": ["openai/gpt-6-sol", "google/gemini-4-neon"],
        "mixed_ladder": ["openai/gpt-6-sol", "deepseek/deepseek-4.1"],
        "empty_ladder": [],
    },
}


def _open_store() -> Store:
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
    return store


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _write_ownership_toml(
    tmp_path: Path,
    *,
    name: str = "ownership.toml",
    fillers_toml: str = "extension_fillers = []\n",
    families_toml: str = "message_key_families = []\n",
    extra_actors_toml: str = "",
) -> Path:
    path = tmp_path / name
    base_actors = (
        '[[non_session_actors]]\n'
        'id = "job:oc-engine-daily"\n'
        'kind = "job"\n'
        'unit = "oc-engine-daily.service"\n'
        'acts = ["own_failure", "scheduled_start", "close"]\n\n'
        '[[non_session_actors]]\n'
        'id = "job:oc-boom"\n'
        'kind = "job"\n'
        'unit = "oc-boom.service"\n'
        'acts = ["own_failure", "notice"]\n\n'
        '[[non_session_actors]]\n'
        'id = "app:oc-manager-app"\n'
        'kind = "app"\n'
        'unit = "oc-manager-app.service"\n'
        'acts = ["mail_send", "pause", "close", "seal", "reopen"]\n\n'
    )
    root_lines = ""
    table_blocks = ""
    for block in (fillers_toml, families_toml):
        if block.lstrip().startswith("[["):
            table_blocks += block + "\n"
        else:
            root_lines += block
    path.write_text(root_lines + "\n" + table_blocks + base_actors + extra_actors_toml, encoding="utf-8")
    return path


def _setup_cgroup_attestation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str) -> None:
    ns_link = tmp_path / f"ns_{unit}"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / f"cg_{unit}"
    cg.write_text(f"0::/system.slice/{unit}.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)


def _register_filler_module(monkeypatch: pytest.MonkeyPatch, mod_name: str, attrs: dict[str, Any]) -> None:
    mod = types.ModuleType(mod_name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, mod_name, mod)


def _base_core_row(
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    requested_model: str | None = "openai/gpt-6-sol",
    requested_ladder: str | None = None,
    requested_rung: str | None = None,
    parent: str | None = None,
    close_on_done: int = 0,
    boot_id: str | None = None,
    binding_secret: str | None = None,
    run_dir: str | None = None,
    cwd: str | None = None,
    effort: str | None = None,
    label: str | None = None,
    excluded_families: list[str] | str | None = None,
    prompt_source: str | None = None,
) -> dict[str, Any]:
    is_host = engine in ("claude", "antigravity")
    return {
        "id": sid,
        "engine": engine,
        "program": program,
        "program_kind": "program" if program is not None else "freestanding",
        "parent": parent,
        "role": role,
        "model": None,
        "requested_model": requested_model,
        "requested_ladder": requested_ladder,
        "requested_rung": requested_rung,
        "generation": 1 if is_host else None,
        "boot_id": (boot_id or "boot-1") if is_host else None,
        "binding_sha256": _sha256(binding_secret or "bind-1") if is_host else None,
        "run_dir": (run_dir or f"/tmp/run/{sid}") if is_host else None,
        "cwd": (cwd or "/tmp/cwd") if is_host else cwd,
        "effort": (effort or "high") if is_host else effort,
        "close_on_done": close_on_done,
        "label": label,
        "excluded_families": excluded_families,
        "prompt_source": prompt_source,
    }


def test_start_writes_core_columns_only_null_model_requested_fields_and_started_by_job(tmp_path, monkeypatch):
    store = _open_store()
    try:
        cfg = _write_ownership_toml(tmp_path)
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

        with store.write("state") as tx:
            # OpenCode freestanding start writes core columns with model=NULL, requested_* set, started_by_job=NULL.
            res = sessions.start(
                tx,
                core_row=_base_core_row(
                    "ses_oc1",
                    engine="opencode",
                    role="worker",
                    requested_model="openai/gpt-6-sol",
                    requested_ladder="safe_ladder",
                    requested_rung="rung-0",
                    label="oc-label-1",
                    prompt_source="socket",
                    close_on_done=1,
                ),
                now=200.0,
            )
            assert res == {"session": "ses_oc1", "generation": None, "refused": False}
            row = dict(tx.execute("SELECT * FROM sessions WHERE id = 'ses_oc1'").fetchone())
            assert len(row) == 60
            assert row["explicit_closed"] is None
            for f1f3_col in ("row", "context_target", "login", "login_dir", "login_scope", "pool", "pool_read"):
                assert row[f1f3_col] is None
            assert row["model"] is None
            assert row["requested_model"] == "openai/gpt-6-sol"
            assert row["requested_ladder"] == "safe_ladder"
            assert row["requested_rung"] == "rung-0"
            assert row["started_by_job"] is None
            assert row["generation"] is None
            assert row["boot_id"] is None
            assert row["binding_sha256"] is None
            assert row["run_dir"] is None
            assert row["spool"] is None
            assert row["read_offset"] is None
            assert row["covered_seq"] == 0
            assert row["holds_seat"] == 0
            assert row["close_on_done"] == 1
            assert row["label"] == "oc-label-1"

            # Duplicate open label refuses label_in_use.
            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row=_base_core_row("ses_oc_dup", label="oc-label-1"),
                    now=201.0,
                )
            assert exc.value.code == "label_in_use"

            # Non-core / piece columns and caller-supplied started_by_job in core_row are refused.
            bad_piece_row = _base_core_row("ses_bad1")
            bad_piece_row["login"] = "max-1"
            with pytest.raises(StateRefused) as exc:
                sessions.start(tx, core_row=bad_piece_row)
            assert exc.value.code == "invalid_argument"

            bad_job_row = _base_core_row("ses_bad2")
            bad_job_row["started_by_job"] = "job:oc-engine-daily"
            with pytest.raises(StateRefused) as exc:
                sessions.start(tx, core_row=bad_job_row)
            assert exc.value.code == "invalid_argument"

            bad_model_row = _base_core_row("ses_bad3")
            bad_model_row["model"] = "openai/gpt-6-sol"
            with pytest.raises(StateRefused) as exc:
                sessions.start(tx, core_row=bad_model_row)
            assert exc.value.code == "invalid_argument"

            # Listed job start via I-3 attested_unit writes immutable started_by_job='job:oc-engine-daily'.
            _setup_cgroup_attestation(tmp_path, monkeypatch, "oc-engine-daily")
            job_res = sessions.start(
                tx,
                core_row=_base_core_row("agy_daily_1", engine="antigravity", role="job", parent=None),
                attested_job_start=True,
                env={},
                now=210.0,
            )
            assert job_res == {"session": "agy_daily_1", "generation": 1, "refused": False}
            jrow = tx.execute("SELECT started_by_job, parent FROM sessions WHERE id = 'agy_daily_1'").fetchone()
            assert jrow["started_by_job"] == "job:oc-engine-daily"
            assert jrow["parent"] is None

            # Listed job start with parent != None is refused invalid_argument.
            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row=_base_core_row("agy_daily_bad", engine="antigravity", role="job", parent="ses_oc1"),
                    attested_job_start=True,
                    env={},
                )
            assert exc.value.code == "invalid_argument"

            # Listed job without scheduled_start/standing_recover refuses act_not_listed.
            _setup_cgroup_attestation(tmp_path, monkeypatch, "oc-boom")
            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row=_base_core_row("agy_boom_1", engine="antigravity", role="job"),
                    attested_job_start=True,
                    env={},
                )
            assert exc.value.code == "act_not_listed"

            # Attested app unit cannot use attested_job_start -> no_authority.
            _setup_cgroup_attestation(tmp_path, monkeypatch, "oc-manager-app")
            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row=_base_core_row("agy_app_1", engine="antigravity", role="job"),
                    attested_job_start=True,
                    env={},
                )
            assert exc.value.code == "no_authority"
    finally:
        store.close()


def test_start_writes_boot_id_with_generation_on_claude_and_neon(tmp_path, monkeypatch):
    store = _open_store()
    try:
        mod_name = "_test_2c_sc_f1_boot"
        _register_filler_module(monkeypatch, mod_name, {"make_f1": lambda ctx: {"X1": lambda tx, **kw: None}})
        cfg = _write_ownership_toml(
            tmp_path,
            fillers_toml=(
                f'[[extension_fillers]]\n'
                f'piece = "F1"\n'
                f'factory = "{mod_name}:make_f1"\n'
                f'interfaces = ["X1"]\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

        with store.write("state") as tx:
            cc_row = _base_core_row(
                "cc-boot-1",
                engine="claude",
                role="worker",
                requested_model="anthropic/claude-opus-4-6",
                boot_id="boot-cc-A",
                binding_secret="cc-bind",
                run_dir="/tmp/cc-boot-1",
            )
            sessions.start(tx, core_row=cc_row, now=300.0)
            stored_cc = tx.execute(
                "SELECT generation, boot_id, binding_sha256, run_dir, pid, pid_start, spool, read_offset "
                "FROM sessions WHERE id = 'cc-boot-1'"
            ).fetchone()
            assert stored_cc["generation"] == 1
            assert stored_cc["boot_id"] == "boot-cc-A"
            assert stored_cc["binding_sha256"] == _sha256("cc-bind")
            assert stored_cc["run_dir"] == "/tmp/cc-boot-1"
            assert stored_cc["pid"] is None
            assert stored_cc["pid_start"] is None
            assert stored_cc["spool"] is None
            assert stored_cc["read_offset"] is None

            agy_row = _base_core_row(
                "agy-boot-1",
                engine="antigravity",
                role="worker",
                requested_model="google/gemini-4-neon",
                boot_id="boot-agy-A",
                binding_secret="agy-bind",
                run_dir="/tmp/agy-boot-1",
            )
            sessions.start(tx, core_row=agy_row, now=301.0)
            stored_agy = tx.execute(
                "SELECT generation, boot_id, binding_sha256, run_dir, pid, spool, read_offset "
                "FROM sessions WHERE id = 'agy-boot-1'"
            ).fetchone()
            assert stored_agy["generation"] == 1
            assert stored_agy["boot_id"] == "boot-agy-A"
            assert stored_agy["binding_sha256"] == _sha256("agy-bind")
            assert stored_agy["run_dir"] == "/tmp/agy-boot-1"
            assert stored_agy["pid"] is None
            assert stored_agy["spool"] is None
            assert stored_agy["read_offset"] is None

            # Missing boot_id or generation != 1 on Claude/Neon refuses invalid_argument.
            bad_boot = _base_core_row("agy-no-boot", engine="antigravity")
            bad_boot["boot_id"] = None
            with pytest.raises(StateRefused) as exc:
                sessions.start(tx, core_row=bad_boot)
            assert exc.value.code == "invalid_argument"

            bad_gen = _base_core_row("cc-gen2", engine="claude")
            bad_gen["generation"] = 2
            with pytest.raises(StateRefused) as exc:
                sessions.start(tx, core_row=bad_gen)
            assert exc.value.code == "invalid_argument"

            # OpenCode forbids non-null boot_id / generation.
            bad_oc = _base_core_row("ses_oc_boot", engine="opencode")
            bad_oc["boot_id"] = "boot-nope"
            with pytest.raises(StateRefused) as exc:
                sessions.start(tx, core_row=bad_oc)
            assert exc.value.code == "invalid_argument"
    finally:
        store.close()


def test_start_and_resume_refuse_required_piece_missing_f1_when_undeclared_or_unbound(tmp_path, monkeypatch):
    # Confirm zero extensions= / config_path= parameter on start / next_generation / pre_effect_start.
    for fn in (sessions.start, sessions.next_generation, sessions.pre_effect_start):
        params = set(inspect.signature(fn).parameters.keys())
        assert not ({"extensions", "piece", "config_path", "cgroup_file", "ns_link"} & params)

    store = _open_store()
    try:
        # 1. Empty core TOML (F1 undeclared): Claude start, manager_fork on every engine, and Claude resume refuse required_piece_missing:F1.
        empty_cfg = _write_ownership_toml(tmp_path, name="empty.toml")
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", empty_cfg)

        with store.write("state") as tx:
            for sid, engine, role in (
                ("cc-nof1", "claude", "worker"),
                ("cc-mfork-nof1", "claude", "manager_fork"),
                ("agy-mfork-nof1", "antigravity", "manager_fork"),
                ("oc-mfork-nof1", "opencode", "manager_fork"),
            ):
                with pytest.raises(StateRefused) as exc:
                    sessions.start(tx, core_row=_base_core_row(sid, engine=engine, role=role))
                assert exc.value.code == "required_piece_missing:F1"
                assert tx.execute("SELECT 1 FROM sessions WHERE id = ?", (sid,)).fetchone() is None

            # pre_effect_start for OpenCode manager_fork also requires F1.
            with pytest.raises(StateRefused) as exc:
                sessions.pre_effect_start(
                    tx,
                    start_key="sk-mfork",
                    engine="opencode",
                    native_source="ses_src",
                    start_args={"role": "manager_fork"},
                )
            assert exc.value.code == "required_piece_missing:F1"

            # Neon ordinary worker start succeeds with empty TOML (F1 not required).
            sessions.start(tx, core_row=_base_core_row("agy-ok-nof1", engine="antigravity", role="worker"))
            assert tx.execute("SELECT 1 FROM sessions WHERE id = 'agy-ok-nof1'").fetchone() is not None

        # 2. Declared F1 with broken factory OR missing X1 interface STILL refuses required_piece_missing:F1.
        mod_name = "_test_2c_sc_f1_states"
        x1_calls: list[dict[str, Any]] = []
        _register_filler_module(
            monkeypatch,
            mod_name,
            {
                "make_f1_x15_only": lambda ctx: {"X15": lambda tx, **kw: None},
                "make_f1_good": lambda ctx: {
                    "X1": lambda tx, **kw: x1_calls.append({"phase": kw["phase"], "mode": kw["mode"], "session": kw["session"]})
                },
            },
        )
        f1_broken_cfg = _write_ownership_toml(
            tmp_path,
            name="f1_broken.toml",
            fillers_toml=(
                '[[extension_fillers]]\n'
                'piece = "F1"\n'
                'factory = "no_such_f1_module:build"\n'
                'interfaces = ["X1"]\n'
            ),
        )
        f1_wrong_iface_cfg = _write_ownership_toml(
            tmp_path,
            name="f1_x15_only.toml",
            fillers_toml=(
                f'[[extension_fillers]]\n'
                f'piece = "F1"\n'
                f'factory = "{mod_name}:make_f1_x15_only"\n'
                f'interfaces = ["X15"]\n'
            ),
        )
        f1_good_cfg = _write_ownership_toml(
            tmp_path,
            name="f1_good.toml",
            fillers_toml=(
                f'[[extension_fillers]]\n'
                f'piece = "F1"\n'
                f'factory = "{mod_name}:make_f1_good"\n'
                f'interfaces = ["X1"]\n'
            ),
        )

        # Seed a Claude session using valid F1 so we can also test Claude next_generation refusal.
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", f1_good_cfg)
        with store.write("state") as tx:
            sessions.start(tx, core_row=_base_core_row("cc-res-1", engine="claude", role="worker"))
            sessions.confirm_model(tx, session="cc-res-1", generation=1, model="anthropic/claude-opus-4-6")
            sessions.record_drained(tx, session="cc-res-1", generation=1)
        assert ("gate", "start", "cc-res-1") in [(c["phase"], c["mode"], c["session"]) for c in x1_calls]
        assert ("record", "start", "cc-res-1") in [(c["phase"], c["mode"], c["session"]) for c in x1_calls]

        for bad_cfg in (empty_cfg, f1_broken_cfg, f1_wrong_iface_cfg):
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", bad_cfg)
            with store.write("state") as tx:
                with pytest.raises(StateRefused) as exc:
                    sessions.start(tx, core_row=_base_core_row("cc-blocked", engine="claude", role="worker"))
                assert exc.value.code == "required_piece_missing:F1"

                with pytest.raises(StateRefused) as exc:
                    sessions.start(tx, core_row=_base_core_row("oc-mf-blocked", engine="opencode", role="manager_fork"))
                assert exc.value.code == "required_piece_missing:F1"

                with pytest.raises(StateRefused) as exc:
                    sessions.next_generation(
                        tx,
                        session="cc-res-1",
                        expected_generation=1,
                        boot_id="boot-1",
                        binding_sha256=_sha256("bind-2"),
                    )
                assert exc.value.code == "required_piece_missing:F1"

        # With valid F1 config back, Claude next_generation succeeds and invokes X1 mode='resume'.
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", f1_good_cfg)
        x1_calls.clear()
        with store.write("state") as tx:
            res = sessions.next_generation(
                tx,
                session="cc-res-1",
                expected_generation=1,
                boot_id="boot-1",
                binding_sha256=_sha256("bind-2"),
            )
            assert res["generation"] == 2
        assert [(c["phase"], c["mode"]) for c in x1_calls] == [("gate", "resume"), ("record", "resume")]
    finally:
        store.close()


def test_start_invokes_x1_gates_and_records_in_one_tx_rollback_on_refusal_or_raise(tmp_path, monkeypatch):
    store = _open_store()
    try:
        mod_name = "_test_2c_sc_x1_tx"
        events: list[tuple[str, str, bool]] = []
        mode_flag = {"action": "ok"}

        def x1_hook(tx, *, phase, mode, session, **kw):
            row_exists = tx.execute("SELECT 1 FROM sessions WHERE id = ?", (session,)).fetchone() is not None
            events.append((phase, mode, row_exists))
            if phase == "gate" and mode_flag["action"] == "refuse":
                raise StateRefused("seat_cap_reached", "cap hit")
            if phase == "record" and mode_flag["action"] == "raise":
                raise RuntimeError("unexpected record crash")

        _register_filler_module(monkeypatch, mod_name, {"make_f1": lambda ctx: {"X1": x1_hook}})
        cfg = _write_ownership_toml(
            tmp_path,
            fillers_toml=(
                f'[[extension_fillers]]\n'
                f'piece = "F1"\n'
                f'factory = "{mod_name}:make_f1"\n'
                f'interfaces = ["X1"]\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

        # Normal path: gate runs BEFORE INSERT (row_exists=False), record runs AFTER INSERT (row_exists=True) in same tx.
        with store.write("state") as tx:
            sessions.start(tx, core_row=_base_core_row("cc-tx-ok", engine="claude", role="worker"))
        assert events == [("gate", "start", False), ("record", "start", True)]
        assert store.read("SELECT id FROM sessions WHERE id = 'cc-tx-ok'")

        # Refusal in X1 gate rolls back tx -> zero rows written.
        events.clear()
        mode_flag["action"] = "refuse"
        with pytest.raises(StateRefused) as exc:
            with store.write("state") as tx:
                sessions.start(tx, core_row=_base_core_row("cc-tx-refuse", engine="claude", role="worker"))
        assert exc.value.code == "seat_cap_reached"
        assert events == [("gate", "start", False)]
        assert not store.read("SELECT id FROM sessions WHERE id = 'cc-tx-refuse'")

        # Unexpected exception in X1 record rolls back the INSERT too (Rule 3).
        events.clear()
        mode_flag["action"] = "raise"
        with pytest.raises(RuntimeError, match="unexpected record crash"):
            with store.write("state") as tx:
                sessions.start(tx, core_row=_base_core_row("cc-tx-crash", engine="claude", role="worker"))
        assert events == [("gate", "start", False), ("record", "start", True)]
        assert not store.read("SELECT id FROM sessions WHERE id = 'cc-tx-crash'")
    finally:
        store.close()


def test_start_invokes_x12_before_native_effect_and_opencode_pre_effect_tx(tmp_path, monkeypatch):
    store = _open_store()
    try:
        mod_name = "_test_2c_sc_x12"
        calls: list[tuple[str, str, Any]] = []
        block_x12 = {"purge": False}

        def x12_hook(tx, *, phase, session, source, start_key, engine, outcome, **kw):
            calls.append(("X12", phase, (session, source, start_key, engine, outcome)))
            if block_x12["purge"]:
                raise StateRefused("purge_in_progress", "source is deleting")

        def x1_hook(tx, *, phase, mode, session, start_key, native_source, **kw):
            calls.append(("X1", f"{phase}:{mode}", (session, native_source, start_key)))

        _register_filler_module(
            monkeypatch,
            mod_name,
            {
                "make_f1": lambda ctx: {"X1": x1_hook},
                "make_f2": lambda ctx: {"X12": x12_hook},
            },
        )
        cfg = _write_ownership_toml(
            tmp_path,
            fillers_toml=(
                f'[[extension_fillers]]\n'
                f'piece = "F1"\n'
                f'factory = "{mod_name}:make_f1"\n'
                f'interfaces = ["X1"]\n\n'
                f'[[extension_fillers]]\n'
                f'piece = "F2"\n'
                f'factory = "{mod_name}:make_f2"\n'
                f'interfaces = ["X12"]\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

        # 1. OpenCode pre_effect_start runs X12(phase='pre_effect') + X1(mode='pre_effect') with session=None.
        with store.write("state") as tx:
            pre = sessions.pre_effect_start(
                tx,
                start_key="sk-1",
                engine="opencode",
                native_source="ses_src_1",
                start_args={"role": "worker", "requested_model": "openai/gpt-6-sol"},
                now=400.0,
            )
            assert pre == {"start_key": "sk-1", "engine": "opencode", "native_source": "ses_src_1"}
        assert calls == [
            ("X12", "pre_effect", (None, "ses_src_1", "sk-1", "opencode", None)),
            ("X1", "gate:pre_effect", (None, "ses_src_1", "sk-1")),
            ("X1", "record:pre_effect", (None, "ses_src_1", "sk-1")),
        ]

        # Non-OpenCode pre_effect_start is refused invalid_argument.
        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc:
                sessions.pre_effect_start(tx, start_key="sk-2", engine="claude", native_source="cc-src")
            assert exc.value.code == "invalid_argument"

        # 2. OpenCode start with native_source records X12(phase='outcome', outcome='created') AFTER INSERT.
        calls.clear()
        with store.write("state") as tx:
            sessions.start(
                tx,
                core_row=_base_core_row("ses_oc_fork", engine="opencode", role="worker"),
                native_source="ses_src_1",
                now=401.0,
            )
        assert calls == [
            ("X1", "gate:start", ("ses_oc_fork", "ses_src_1", None)),
            ("X1", "record:start", ("ses_oc_fork", "ses_src_1", None)),
            ("X12", "outcome", ("ses_oc_fork", "ses_src_1", None, "opencode", "created")),
        ]

        # 3. Claude/Neon start with native_source invokes X12(phase='start') BEFORE X1 gate & INSERT.
        calls.clear()
        with store.write("state") as tx:
            sessions.start(
                tx,
                core_row=_base_core_row("cc-fork-1", engine="claude", role="worker"),
                native_source="cc-src-1",
                now=402.0,
            )
        assert calls == [
            ("X12", "start", ("cc-fork-1", "cc-src-1", None, "claude", None)),
            ("X1", "gate:start", ("cc-fork-1", "cc-src-1", None)),
            ("X1", "record:start", ("cc-fork-1", "cc-src-1", None)),
        ]

        # 4. Without native_source, X12 is NOT invoked.
        calls.clear()
        with store.write("state") as tx:
            sessions.start(tx, core_row=_base_core_row("agy-fresh-1", engine="antigravity", role="worker"))
        assert [c[0] for c in calls] == ["X1", "X1"]

        # 5. X12 purge_in_progress refusal blocks start with zero rows written.
        block_x12["purge"] = True
        with pytest.raises(StateRefused) as exc:
            with store.write("state") as tx:
                sessions.start(
                    tx,
                    core_row=_base_core_row("cc-blocked-purge", engine="claude", role="worker"),
                    native_source="cc-deleting",
                )
        assert exc.value.code == "purge_in_progress"
        assert not store.read("SELECT 1 FROM sessions WHERE id = 'cc-blocked-purge'")
    finally:
        store.close()


def test_opencode_post_create_refusal_writes_closed_row_and_calls_x6(tmp_path, monkeypatch):
    store = _open_store()
    try:
        mod_name = "_test_2c_sc_oc_refusal"
        x6_calls: list[dict[str, Any]] = []
        x12_outcomes: list[str] = []
        gate_mode = {"kind": "refuse"}

        def x1_hook(tx, *, phase, **kw):
            if phase == "gate":
                if gate_mode["kind"] == "refuse":
                    raise StateRefused("fork_limit_reached", "limit 12 reached")
                if gate_mode["kind"] == "crash":
                    raise RuntimeError("boom unexpected")

        def x6_hook(tx, *, session, closer, door, now):
            x6_calls.append({"session": session, "closer": closer, "door": door, "now": now})

        def x12_hook(tx, *, phase, outcome, **kw):
            if phase == "outcome":
                x12_outcomes.append(outcome)

        _register_filler_module(
            monkeypatch,
            mod_name,
            {
                "make_f1": lambda ctx: {"X1": x1_hook},
                "make_f2": lambda ctx: {"X6": x6_hook, "X12": x12_hook},
            },
        )
        cfg = _write_ownership_toml(
            tmp_path,
            fillers_toml=(
                f'[[extension_fillers]]\n'
                f'piece = "F1"\n'
                f'factory = "{mod_name}:make_f1"\n'
                f'interfaces = ["X1"]\n\n'
                f'[[extension_fillers]]\n'
                f'piece = "F2"\n'
                f'factory = "{mod_name}:make_f2"\n'
                f'interfaces = ["X6", "X12"]\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

        # Rule 2: StateRefused under post_create_refusal_mode=True commits stopped row + X12 outcome (no retired close_requested_at or deleted X6; [ap:40QKKD] rev 5 §2.1/§4.1/§5.5).
        with store.write("state") as tx:
            res = sessions.start(
                tx,
                core_row=_base_core_row("ses_oc_refused", engine="opencode", role="worker", parent="ses_parent"),
                native_source="ses_src",
                post_create_refusal_mode=True,
                now=500.0,
            )
        assert res == {
            "session": "ses_oc_refused",
            "generation": None,
            "refused": True,
            "code": "fork_limit_reached",
            "message": "limit 12 reached",
            "live_state": "stopped",  # [ap:40QKKD] rev 5 §2.1
        }
        stored = store.read(
            "SELECT live_state, last_activity_at, close_requested_at, close_requested_by FROM sessions WHERE id = 'ses_oc_refused'"
        )[0]
        assert stored["live_state"] == "stopped"  # [ap:40QKKD] rev 5 §2.1
        assert stored["last_activity_at"] == 500.0  # [ap:40QKKD] rev 5 §2.1
        assert stored["close_requested_at"] is None  # [ap:40QKKD] rev 5 §2.1
        assert stored["close_requested_by"] is None  # [ap:40QKKD] rev 5 §2.1
        assert x6_calls == []  # [ap:40QKKD] rev 5 §5.5: X6 deleted
        assert x12_outcomes == ["refused:fork_limit_reached"]

        # Rule 3: unexpected non-StateRefused exception STILL rolls back (writes nothing, calls no X6).
        x6_calls.clear()
        gate_mode["kind"] = "crash"
        with pytest.raises(RuntimeError, match="boom unexpected"):
            with store.write("state") as tx:
                sessions.start(
                    tx,
                    core_row=_base_core_row("ses_oc_crash", engine="opencode", role="worker"),
                    post_create_refusal_mode=True,
                    now=501.0,
                )
        assert not store.read("SELECT 1 FROM sessions WHERE id = 'ses_oc_crash'")
        assert x6_calls == []
    finally:
        store.close()


def test_self_fork_caller_reread_refuses_a_closed_or_regenerated_caller(tmp_path, monkeypatch):
    store = _open_store()
    try:
        mod_name = "_test_2c_sc_selffork"
        _register_filler_module(monkeypatch, mod_name, {"make_f1": lambda ctx: {"X1": lambda tx, **kw: None}})
        cfg = _write_ownership_toml(
            tmp_path,
            fillers_toml=(
                f'[[extension_fillers]]\n'
                f'piece = "F1"\n'
                f'factory = "{mod_name}:make_f1"\n'
                f'interfaces = ["X1"]\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

        with store.write("state") as tx:
            # Seed manager, conductor, and worker callers.
            sessions.start(
                tx,
                core_row=_base_core_row("cc-mgr", engine="claude", role="manager", binding_secret="mgr-tok"),
            )
            sessions.start(
                tx,
                core_row=_base_core_row("cc-cond", engine="claude", role="conductor", binding_secret="cond-tok"),
            )
            sessions.start(
                tx,
                core_row=_base_core_row("ses-wrk", engine="opencode", role="worker"),
            )

            mgr_env = {"CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "mgr-tok"}
            cond_env = {"CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "cond-tok"}

            # Valid manager self-fork and conductor self-fork succeed.
            res_m = sessions.start(
                tx,
                core_row=_base_core_row("cc-mf-1", engine="claude", role="manager_fork", parent="cc-mgr"),
                caller_check={"caller": "cc-mgr", "env": mgr_env},
            )
            assert res_m["refused"] is False

            res_c = sessions.start(
                tx,
                core_row=_base_core_row("agy-cf-1", engine="antigravity", role="conductor_fork", parent="cc-cond"),
                caller_check={"caller": "cc-cond", "env": cond_env},
            )
            assert res_c["refused"] is False

            # Wrong caller role refuses not_a_forking_role.
            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row=_base_core_row("cc-mf-wrong", engine="claude", role="manager_fork", parent="cc-cond"),
                    caller_check={"caller": "cc-cond", "env": cond_env},
                )
            assert exc.value.code == "not_a_forking_role"

            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row=_base_core_row("agy-cf-wrong", engine="antigravity", role="conductor_fork", parent="ses-wrk"),
                    caller_check={"caller": "ses-wrk", "env": {}},
                )
            assert exc.value.code == "not_a_forking_role"

            # Advance conductor to generation 2 -> stale generation-1 caller refuses stale_generation.
            sessions.confirm_model(tx, session="cc-cond", generation=1, model="anthropic/claude-opus-4-6")
            sessions.record_drained(tx, session="cc-cond", generation=1)
            sessions.next_generation(
                tx,
                session="cc-cond",
                expected_generation=1,
                boot_id="boot-1",
                binding_sha256=_sha256("cond-tok-2"),
            )
            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row=_base_core_row("agy-cf-stale", engine="antigravity", role="conductor_fork", parent="cc-cond"),
                    caller_check={"caller": "cc-cond", "env": cond_env},
                )
            assert exc.value.code == "stale_generation"

            # Stop manager by act -> check_caller no longer refuses close_requested; matching generation & binding remain admitted ([ap:40QKKD] rev 5 §2.1/§4.1/§5.1/§8.1).
            sessions.mark_stopped(tx, session="cc-mgr", cause="act", by="cc-mgr", env=mgr_env, now=600.0)
            res_stopped = sessions.start(
                tx,
                core_row=_base_core_row("cc-mf-stopped", engine="claude", role="manager_fork", parent="cc-mgr"),
                caller_check={"caller": "cc-mgr", "env": mgr_env},
            )
            assert res_stopped["refused"] is False  # [ap:40QKKD] rev 5 §2.1/§8.1
    finally:
        store.close()


def test_failed_start_closes_its_own_row_and_calls_x6(tmp_path, monkeypatch):
    store = _open_store()
    try:
        mod_name = "_test_2c_sc_failed_start"
        x22_calls: list[dict[str, Any]] = []
        _register_filler_module(
            monkeypatch,
            mod_name,
            {
                "make_f1": lambda ctx: {"X1": lambda tx, **kw: None},
                # [ap:40QKKD] rev 5 §4.1/§5.5: close_failed_start calls _mark_stopped_attested -> F5 X22 (X6 deleted).
                "make_f5": lambda ctx: {
                    "X22": lambda tx, *, session, parker, now: x22_calls.append(
                        {"session": session, "parker": parker, "now": now}
                    )
                },
            },
        )
        cfg = _write_ownership_toml(
            tmp_path,
            fillers_toml=(
                f'[[extension_fillers]]\n'
                f'piece = "F1"\n'
                f'factory = "{mod_name}:make_f1"\n'
                f'interfaces = ["X1"]\n\n'
                f'[[extension_fillers]]\n'
                f'piece = "F5"\n'
                f'factory = "{mod_name}:make_f5"\n'
                f'interfaces = ["X22"]\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

        with store.write("state") as tx:
            sessions.start(tx, core_row=_base_core_row("cc-fail-1", engine="claude", role="worker"))
            closed_at = sessions.close_failed_start(tx, session="cc-fail-1", now=700.0)
            assert closed_at == 700.0
            assert isinstance(closed_at, float)

            row = tx.execute(
                "SELECT live_state, stop_act_generation, close_requested_at, close_requested_by FROM sessions WHERE id = 'cc-fail-1'"
            ).fetchone()
            assert row["live_state"] == "stopped"  # [ap:40QKKD] rev 5 §2.1/§4.1
            assert row["stop_act_generation"] == 1  # [ap:40QKKD] rev 5 §2.1/§4.1
            assert row["close_requested_at"] is None  # [ap:40QKKD] rev 5 §2.1
            assert row["close_requested_by"] is None  # [ap:40QKKD] rev 5 §2.1
            assert x22_calls == [{"session": "cc-fail-1", "parker": "claude-host", "now": 700.0}]  # [ap:40QKKD] rev 5 §5.5

            # The state mark is idempotent; each actual act still runs X22 and retains its own receipt.
            again = sessions.close_failed_start(tx, session="cc-fail-1", now=750.0)
            assert again == 750.0
            assert x22_calls == [
                {"session": "cc-fail-1", "parker": "claude-host", "now": 700.0},
                {"session": "cc-fail-1", "parker": "claude-host", "now": 750.0},
            ]

            # Missing session refuses no_session_row.
            with pytest.raises(StateRefused) as exc:
                sessions.close_failed_start(tx, session="cc-missing", now=760.0)
            assert exc.value.code == "no_session_row"
    finally:
        store.close()


def test_start_x11_admission_all_three_engines_fails_closed_on_missing_catalog(tmp_path, monkeypatch):
    store = _open_store()
    try:
        mod_name = "_test_2c_sc_x11"
        _register_filler_module(
            monkeypatch, mod_name,
            {"make_f1": lambda ctx: {"X1": lambda tx, **kw: None},
             "make_f8": lambda ctx: {"X7": lambda tx, **kw: None}},
        )
        cfg = _write_ownership_toml(
            tmp_path,
            fillers_toml=(
                f'[[extension_fillers]]\n'
                f'piece = "F1"\n'
                f'factory = "{mod_name}:make_f1"\n'
                f'interfaces = ["X1"]\n'
                f'[[extension_fillers]]\n'
                f'piece = "F8"\n'
                f'factory = "{mod_name}:make_f8"\n'
                f'interfaces = ["X7"]\n'
                f'store_modules = []\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

        with store.write("state") as tx:
            # Seed manager and a protected program with ["rule:no_chinese"] exclusions.
            sessions.start(tx, core_row=_base_core_row("ses_mgr", engine="opencode", role="manager"))
            tx.execute("UPDATE sessions SET seat = 'role:primary', seat_number = 1, holds_seat = 1 WHERE id = 'ses_mgr'")
            programs.birth(
                tx,
                id="[ap:PRT001]",
                kind="full",
                started_by="ses_mgr",
                excluded_families=["rule:no_chinese"],
                env={},
                now=800.0,
            )

            # All three engines admitted with safe models / safe ladder and explicit catalog (zero engine-name ban!).
            sessions.start(
                tx,
                core_row=_base_core_row(
                    "cc-prot-ok",
                    engine="claude",
                    program="[ap:PRT001]",
                    requested_model="anthropic/claude-opus-4-6",
                ),
                catalog=_SAMPLE_CATALOG,
            )
            sessions.start(
                tx,
                core_row=_base_core_row(
                    "agy-prot-ok",
                    engine="antigravity",
                    program="[ap:PRT001]",
                    requested_model="google/gemini-4-neon",
                ),
                catalog=_SAMPLE_CATALOG,
            )
            sessions.start(
                tx,
                core_row=_base_core_row(
                    "oc-prot-ok",
                    engine="opencode",
                    program="[ap:PRT001]",
                    requested_model="openai/gpt-6-sol",
                    requested_ladder="safe_ladder",
                ),
                catalog=_SAMPLE_CATALOG,
            )

            # Missing catalog fails closed (not_proved) across ALL three engines (never substring fallback).
            for sid, eng, req_m in (
                ("cc-nocat", "claude", "anthropic/claude-opus-4-6"),
                ("agy-nocat", "antigravity", "google/gemini-4-neon"),
                ("oc-nocat", "opencode", "openai/gpt-6-sol"),
            ):
                with pytest.raises(StateRefused) as exc:
                    sessions.start(
                        tx,
                        core_row=_base_core_row(sid, engine=eng, program="[ap:PRT001]", requested_model=req_m),
                        catalog=None,
                    )
                assert exc.value.code == "not_proved"

            # Excluded family (deepseek via rule:no_chinese), D-2 ladder-only (null requested_model), unknown model, and missing request all fail closed.
            for sid, req_m, req_l in (
                ("oc-excl", "deepseek/deepseek-4.1", None),
                ("oc-safe-ladder-only", None, "safe_ladder"),
                ("oc-mixed", None, "mixed_ladder"),
                ("oc-empty-l", None, "empty_ladder"),
                ("oc-unknown", "openai/unlisted-model", None),
                ("oc-none", None, None),
            ):
                with pytest.raises(StateRefused) as exc:
                    sessions.start(
                        tx,
                        core_row=_base_core_row(
                            sid,
                            engine="opencode",
                            program="[ap:PRT001]",
                            requested_model=req_m,
                            requested_ladder=req_l,
                        ),
                        catalog=_SAMPLE_CATALOG,
                    )
                assert exc.value.code == "not_proved"

            # Program with NULL excluded_families refuses not_recorded; missing program refuses no_program; sealed program refuses program_not_open.
            tx.execute(
                "INSERT INTO programs (id, kind, started_at, started_by, excluded_families, lifecycle) "
                "VALUES ('[ap:NUL001]', 'full', 800.0, 'ses_mgr', NULL, 'open')"
            )
            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row=_base_core_row("oc-null-ex", engine="opencode", program="[ap:NUL001]"),
                    catalog=_SAMPLE_CATALOG,
                )
            assert exc.value.code == "not_recorded"

            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row=_base_core_row("oc-no-prog", engine="opencode", program="[ap:ABSENT]"),
                    catalog=_SAMPLE_CATALOG,
                )
            assert exc.value.code == "no_program"

            programs.seal(tx, id="[ap:PRT001]", caller="ses_mgr", env={}, now=810.0)
            with pytest.raises(StateRefused) as exc:
                sessions.start(
                    tx,
                    core_row=_base_core_row("oc-sealed-p", engine="opencode", program="[ap:PRT001]"),
                    catalog=_SAMPLE_CATALOG,
                )
            assert exc.value.code == "program_not_open"
    finally:
        store.close()
