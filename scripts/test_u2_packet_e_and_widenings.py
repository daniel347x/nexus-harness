"""Focused acceptance tests for Unit 2 repairs (C1a, C1) and packet-e producer (C2: D-2, D-3, B2, U1/CQ-7i-2)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import types
from typing import Any

import pytest

from claude_headless import client as claude_client
from claude_headless import host as claude_host
from engine import identity, state as state_pkg
from engine.identity import INIT_CGROUP_NS
from engine.room import Room
from engine.state import StateRefused, programs, schema, sessions
from engine.store import Store
import oc_backend
import oc_client
import oc_launch
import oc_quick
import oc_seat


_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "anthropic"},
        "anthropic/claude-sonnet-5-5": {"family": "anthropic"},
        "antigravity/gemini-4-neon": {"family": "google"},
        "openai/gpt-6.1-sol": {"family": "openai"},
        "deepseek/deepseek-v4.1": {"family": "deepseek"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
    "ladders": {
        "safe_only": ["openai/gpt-6.1-sol", "antigravity/gemini-4-neon"],
    },
}


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _open_store() -> tuple[Store, Room]:
    store = Store.memory()
    schema.ensure(store)
    return store, Room.over(store)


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


def test_client_default_socket_path_reads_host_socket_path_at_instantiation(tmp_path, monkeypatch):
    """Q&A [ap:2NH49M]: top-level import of claude_headless.client must still honor later host.SOCKET_PATH patches."""
    live_default = Path.home() / ".local" / "state" / "opencode-companion" / "claude-headless" / "host.sock"
    patched = tmp_path / "isolated-host.sock"
    monkeypatch.setattr(claude_host, "SOCKET_PATH", patched)

    default_client = claude_client.Client()
    assert Path(default_client.socket_path) == patched
    assert Path(default_client.socket_path) != live_default

    explicit = tmp_path / "explicit-host.sock"
    explicit_client = claude_client.Client(explicit)
    assert Path(explicit_client.socket_path) == explicit


def test_u2_receipt_populated_from_start_and_resume_acts(tmp_path, monkeypatch):
    """C1(b) [ap:I61D53]: oc_seat.main writes Contract C v2 receipt directly from start/resume results (never stdout, row=None)."""
    store, room = _open_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    seat, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'cc-mgr-r', 'claude', 'manager', 'anthropic/claude-opus-5-5', 1, 'boot-1', ?, '/tmp/r', '/tmp/cwd', 'high',
                    'role:primary', 1, 0, 'freestanding', 0, 100.0
                )""",
                (_sha256("sec-1"),),
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'cc-wrk-r', 'claude', NULL, 'worker', 'anthropic/claude-opus-5-5', 2, 'boot-1', ?, '/tmp/rw', '/tmp/cwd', 'high',
                    0, 0, 'freestanding', 1, 101.0
                )""",
                (_sha256("sec-2"),),
            )

        receipt_quick = tmp_path / "quick_receipt.json"
        monkeypatch.setattr(oc_seat, "load_provider_catalog", lambda path=None: _CATALOG)
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_rcpt_1"})
        # Direct _open_store_and_room override pointing at our in-memory store/room for main()
        monkeypatch.setattr(oc_seat, "_open_store_and_room", lambda **kw: (store, room, False))
        monkeypatch.setenv("OC_RECEIPT_FILE", str(receipt_quick))
        monkeypatch.setenv("OC_RECEIPT_PID", str(os.getpid()))
        monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-mgr-r")
        monkeypatch.setenv("CC_CONTEXT_GENERATION", "1")
        monkeypatch.setenv("CC_CONTEXT_BINDING", "sec-1")

        rc = oc_seat.main([
            "quick",
            "--model", "openai/gpt-6.1-sol",
            "--variant", "high",
            "--socket", "[ap:RCP001]",
            "--row", "ANALYST.wallclock",
            "--no-wait",
        ])
        assert rc == 0
        data_q = json.loads(receipt_quick.read_text(encoding="utf-8"))
        assert data_q["session"] == "ses_rcpt_1"
        assert data_q["socket"] == "[ap:RCP001]"
        assert data_q["allocation"] == "created"
        assert data_q["ignited"] is True
        assert data_q["row"] is None

        # Second call with same default key adopts existing M1 -> allocation == 'adopted'
        receipt_adopt = tmp_path / "adopt_receipt.json"
        monkeypatch.setenv("OC_RECEIPT_FILE", str(receipt_adopt))
        rc2 = oc_seat.main([
            "quick",
            "--model", "openai/gpt-6.1-sol",
            "--variant", "high",
            "--socket", "[ap:RCP001]",
            "--no-wait",
        ])
        assert rc2 == 0
        data_a = json.loads(receipt_adopt.read_text(encoding="utf-8"))
        assert data_a["session"] == "ses_rcpt_1"
        assert data_a["allocation"] == "adopted"

        # Resume populates session & root without socket/ignited/allocation
        class _ResumeHost:
            def call(self, method: str, **params):
                assert method == "resume"
                return {"generation": 3}

        monkeypatch.setattr(oc_backend, "connect", lambda **kw: _ResumeHost())
        receipt_res = tmp_path / "resume_receipt.json"
        monkeypatch.setenv("OC_RECEIPT_FILE", str(receipt_res))
        rc3 = oc_seat.main(["resume", "cc-wrk-r"])
        assert rc3 == 0
        data_r = json.loads(receipt_res.read_text(encoding="utf-8"))
        assert data_r["session"] == "cc-wrk-r"
        assert data_r["socket"] is None
        assert data_r["allocation"] is None
        assert data_r["ignited"] is None
    finally:
        store.close()


def test_close_on_done_keep_open_and_oc_quick_fork_effort(monkeypatch):
    """C1(d) [ap:VT71R3] item 5 & C2 SE-D2D3-39: close_on_done=1 unless --keep-open/--lead/--standing-role; oc_quick fork reads base.effort."""
    store, room = _open_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, program_kind, close_on_done, seat, holds_seat, covered_seq, started_at
                ) VALUES ('ses_mgr_c', 'opencode', 'manager', 'openai/gpt-6.1-sol', 'freestanding', 0, 'role:primary', 1, 0, 100.0)"""
            )
            programs.birth(
                tx, id="[ap:COD001]", kind="full", title="COD", started_by="ses_mgr_c",
                excluded_families=[], env={"OPENCODE_SESSION_ID": "ses_mgr_c"}, now=100.0,
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, role, model, requested_model, generation, boot_id, binding_sha256,
                    run_dir, cwd, effort, program_kind, close_on_done, holds_seat, covered_seq, started_at
                ) VALUES (
                    'cc-base-cod', 'claude', '[ap:COD001]', 'base', 'anthropic/claude-opus-5-5', 'anthropic/claude-opus-5-5',
                    1, 'boot-1', ?, '/tmp/r', '/tmp/cwd', 'medium', 'program', 0, 0, 0, 100.0
                )""",
                (_sha256("sec-b"),),
            )

        seq = {"n": 0}
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": f"ses_oc_{(seq.__setitem__('n', seq['n'] + 1) or seq['n'])}"})
        env = {"OPENCODE_SESSION_ID": "ses_mgr_c"}

        # quick default -> close_on_done=1; quick --keep-open -> 0; quick --standing-role -> 0
        ap = oc_seat.build_parser()
        a1 = ap.parse_args(["quick", "--model", "openai/gpt-6.1-sol", "--variant", "high", "--socket", "[ap:SKC001]", "--no-wait"])
        assert oc_seat.cmd_quick(a1, store=store, room=room, catalog=_CATALOG, env=env) == 0
        assert room.session("ses_oc_1", live=False)["data"]["close_on_done"] is True

        a2 = ap.parse_args(["quick", "--model", "openai/gpt-6.1-sol", "--variant", "high", "--socket", "[ap:SKC002]", "--keep-open", "--no-wait"])
        assert oc_seat.cmd_quick(a2, store=store, room=room, catalog=_CATALOG, env=env) == 0
        assert room.session("ses_oc_2", live=False)["data"]["close_on_done"] is False

        a3 = ap.parse_args(["quick", "--model", "openai/gpt-6.1-sol", "--variant", "high", "--socket", "[ap:SKC003]", "--standing-role", "inbox", "--no-wait"])
        assert oc_seat.cmd_quick(a3, store=store, room=room, catalog=_CATALOG, env=env) == 0
        assert room.session("ses_oc_3", live=False)["data"]["close_on_done"] is False

        # dispatch worker -> 1; dispatch --keep-open -> 0; dispatch --lead -> 0
        d1 = ap.parse_args(["dispatch", "--agent", "worker", "--model", "openai/gpt-6.1-sol", "--variant", "high", "--program", "[ap:COD001]", "--socket", "[ap:SKD001]", "--no-wait"])
        assert oc_seat.cmd_dispatch(d1, store=store, room=room, catalog=_CATALOG, env=env) == 0
        assert room.session("ses_oc_4", live=False)["data"]["close_on_done"] is True

        d2 = ap.parse_args(["dispatch", "--agent", "worker", "--model", "openai/gpt-6.1-sol", "--variant", "high", "--program", "[ap:COD001]", "--socket", "[ap:SKD002]", "--keep-open", "--no-wait"])
        assert oc_seat.cmd_dispatch(d2, store=store, room=room, catalog=_CATALOG, env=env) == 0
        assert room.session("ses_oc_5", live=False)["data"]["close_on_done"] is False

        d3 = ap.parse_args(["dispatch", "--agent", "worker", "--model", "openai/gpt-6.1-sol", "--variant", "high", "--program", "[ap:COD001]", "--socket", "[ap:SKD003]", "--lead", "--no-wait"])
        assert oc_seat.cmd_dispatch(d3, store=store, room=room, catalog=_CATALOG, env=env) == 0
        assert room.session("ses_oc_6", live=False)["data"]["close_on_done"] is False

        # fork --base default -> close_on_done=1; fork --base --keep-open -> 0; inherits base effort 'medium'
        host_calls: list[tuple[str, dict[str, Any]]] = []

        class _ForkHost:
            def __init__(self) -> None:
                self.n = 0

            def call(self, method: str, **params):
                self.n += 1
                host_calls.append((method, dict(params)))
                sid = f"cc-fk-{self.n}"
                with store.write("state") as tx:
                    tx.execute(
                        """INSERT INTO sessions (
                            id, engine, program, socket, parent, role, model, requested_model,
                            generation, boot_id, binding_sha256, run_dir, cwd, effort,
                            program_kind, close_on_done, holds_seat, covered_seq, started_at
                        ) VALUES (?, 'claude', ?, ?, ?, ?, ?, ?, 1, 'boot-1', 'sha', '/tmp/r', '/tmp/cwd', ?, 'program', ?, 0, 0, 105.0)""",
                        (
                            sid, params["program"], params["socket_handle"], params["parent"],
                            params["role"], params["model"], params["model"], params["effort"], params["close_on_done"],
                        ),
                    )
                return {"session": sid}

        fk_host = _ForkHost()
        f1 = ap.parse_args(["fork", "--base", "cc-base-cod", "--socket", "[ap:SKF001]", "--no-wait"])
        assert oc_seat.cmd_fork(f1, store=store, room=room, host=fk_host, catalog=_CATALOG, env=env) == 0
        assert host_calls[-1][0] == "fork"
        assert host_calls[-1][1]["close_on_done"] == 1
        assert host_calls[-1][1]["effort"] == "medium"
        assert host_calls[-1][1]["source_execution_id"] == "cc-base-cod"

        f2 = ap.parse_args(["fork", "--base", "cc-base-cod", "--socket", "[ap:SKF002]", "--keep-open", "--no-wait"])
        assert oc_seat.cmd_fork(f2, store=store, room=room, host=fk_host, catalog=_CATALOG, env=env) == 0
        assert host_calls[-1][1]["close_on_done"] == 0
    finally:
        store.close()


def test_oc_backend_canonical_model_id_and_native_model_arg():
    """C2 B2(a) SE-D2D3-15: ONE normalization owner between canonical <provider>/<model> and bare native arg."""
    assert oc_backend.canonical_model_id("claude", "claude-opus-5-5") == "anthropic/claude-opus-5-5"
    assert oc_backend.canonical_model_id("claude", "anthropic/claude-opus-5-5") == "anthropic/claude-opus-5-5"
    assert oc_backend.canonical_model_id("claude", "opus") == "anthropic/opus"
    assert oc_backend.canonical_model_id("antigravity", "gemini-4-neon") == "antigravity/gemini-4-neon"
    assert oc_backend.canonical_model_id("antigravity", "antigravity/gemini-4-neon") == "antigravity/gemini-4-neon"
    assert oc_backend.canonical_model_id("opencode", "openai/gpt-6.1-sol") == "openai/gpt-6.1-sol"

    for eng, bad in (
        ("claude", "openai/gpt-6.1-sol"),
        ("claude", "anthropic/claude-opus-5-5#high"),
        ("claude", "anthropic/claude-opus-5-5[1m]"),
        ("claude", "anthropic/not-a-claude-model"),
        ("antigravity", "anthropic/claude-opus-5-5"),
        ("antigravity", "antigravity/gemini-4-neon#xhigh"),
        ("antigravity", "antigravity/unknown-neon"),
        ("opencode", "gpt-6.1-sol"),
        ("opencode", "openai/gpt-6.1-sol#high"),
        ("bogus", "openai/gpt-6.1-sol"),
    ):
        with pytest.raises(oc_backend.SeatError):
            oc_backend.canonical_model_id(eng, bad)

    assert oc_backend.native_model_arg("claude", "anthropic/claude-opus-5-5") == "claude-opus-5-5"
    assert oc_backend.native_model_arg("antigravity", "antigravity/gemini-4-neon") == "gemini-4-neon"
    for eng, bad in (
        ("claude", "claude-opus-5-5"),
        ("claude", "antigravity/gemini-4-neon"),
        ("claude", "anthropic/claude-opus-5-5#high"),
        ("claude", "anthropic/claude-opus-5-5[1m]"),
        ("antigravity", "gemini-4-neon"),
        ("antigravity", "anthropic/claude-opus-5-5"),
        ("opencode", "openai/gpt-6.1-sol"),
    ):
        with pytest.raises(oc_backend.SeatError):
            oc_backend.native_model_arg(eng, bad)

    c_choice = oc_backend.claude_launch_choice(model="anthropic/claude-opus-5-5", variant="high")
    assert c_choice["model"] == "claude-opus-5-5"
    assert c_choice["canonical_model"] == "anthropic/claude-opus-5-5"
    assert c_choice["effort"] == "high"

    a_choice = oc_backend.agy_launch_choice("antigravity/gemini-4-neon", variant="xhigh")
    assert a_choice["model"] == "gemini-4-neon"
    assert a_choice["canonical_model"] == "antigravity/gemini-4-neon"
    assert a_choice["effort"] == "xhigh"


def test_d2_x11_proves_requested_model_only_no_catalog_ladders():
    """C2 D-2 SE-D2D3-12: _check_catalog_ladder deleted; null requested_model fails closed even with requested_ladder."""
    assert not hasattr(sessions, "_check_catalog_ladder")
    ans = sessions.x11_admit_request(
        ["rule:no_chinese"],
        requested_model=None,
        requested_ladder="safe_only",
        catalog=_CATALOG,
    )
    assert ans["proved"] is False
    assert ans["code"] == "not_proved"
    assert sessions.x11_admit_request(
        ["rule:no_chinese"],
        requested_model="antigravity/gemini-4-neon",
        requested_ladder="safe_only",
        catalog=_CATALOG,
    )["proved"] is True

    claim_fail = sessions.x11_prove_claim(
        ["rule:no_chinese"],
        engine="antigravity",
        model="antigravity/gemini-4-neon",
        requested_model=None,
        requested_ladder="safe_only",
        catalog=_CATALOG,
    )
    assert claim_fail["proved"] is False and claim_fail["code"] == "not_proved"


def test_d3_sessions_start_and_next_generation_cwd_effort(tmp_path, monkeypatch):
    """C2 D-3 SE-D2D3-08, 09, 13, 14: start validates cwd/effort; next_generation validates before advancing and returns launch facts."""
    mod_name = "_test_u2_d3_f1"
    _register_filler_module(monkeypatch, mod_name, {"make_f1": lambda ctx: {"X1": lambda tx, **kw: None}})
    cfg = tmp_path / "ownership.toml"
    cfg.write_text(
        "message_key_families = []\nnon_session_actors = []\n\n"
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{mod_name}:make_f1"\ninterfaces = ["X1"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store, room = _open_store()
    try:
        with store.write("state") as tx:
            base_cc = {
                "id": "cc-d3-1",
                "engine": "claude",
                "program": None,
                "program_kind": "freestanding",
                "role": "worker",
                "model": None,
                "requested_model": "anthropic/claude-opus-5-5",
                "generation": 1,
                "boot_id": "boot-1",
                "binding_sha256": _sha256("b1"),
                "run_dir": "/tmp/run/cc-d3-1",
                "cwd": "/tmp/work",
                "effort": "high",
                "close_on_done": 1,
            }
            # Missing / relative cwd and missing / bad effort refuse invalid_argument on Claude/Neon
            for bad_patch in (
                {"cwd": None},
                {"cwd": "relative/path"},
                {"effort": None},
                {"effort": "turbo"},
            ):
                bad = dict(base_cc, **bad_patch)
                with pytest.raises(StateRefused) as exc:
                    sessions.start(tx, core_row=bad)
                assert exc.value.code == "invalid_argument"

            # OpenCode refuses non-null cwd or effort
            for bad_patch in ({"cwd": "/tmp/work"}, {"effort": "high"}):
                bad_oc = {
                    "id": "ses-oc-bad",
                    "engine": "opencode",
                    "program": None,
                    "program_kind": "freestanding",
                    "role": "worker",
                    "close_on_done": 1,
                    **bad_patch,
                }
                with pytest.raises(StateRefused) as exc:
                    sessions.start(tx, core_row=bad_oc)
                assert exc.value.code == "invalid_argument"

            # Valid Claude start persists cwd & effort and Room.session projects both
            sessions.start(tx, core_row=base_cc)
            sessions.confirm_model(tx, session="cc-d3-1", generation=1, model="anthropic/claude-opus-5-5")
            sessions.record_drained(tx, session="cc-d3-1", generation=1)

            proj = room.session("cc-d3-1", tx=tx, live=False)["data"]
            assert proj["cwd"] == "/tmp/work"
            assert proj["effort"] == "high"

            # Null cwd refuses cwd_not_recorded without advancing generation
            tx.execute("UPDATE sessions SET cwd = NULL WHERE id = 'cc-d3-1'")
            with pytest.raises(StateRefused) as exc_cwd:
                sessions.next_generation(
                    tx, session="cc-d3-1", expected_generation=1, boot_id="boot-1", binding_sha256=_sha256("b2"),
                )
            assert exc_cwd.value.code == "cwd_not_recorded"
            assert tx.execute("SELECT generation FROM sessions WHERE id = 'cc-d3-1'").fetchone()["generation"] == 1
            tx.execute("UPDATE sessions SET cwd = '/tmp/work' WHERE id = 'cc-d3-1'")

            # Null effort without override refuses effort_not_recorded without advancing generation
            tx.execute("UPDATE sessions SET effort = NULL WHERE id = 'cc-d3-1'")
            with pytest.raises(StateRefused) as exc_eff:
                sessions.next_generation(
                    tx, session="cc-d3-1", expected_generation=1, boot_id="boot-1", binding_sha256=_sha256("b2"),
                )
            assert exc_eff.value.code == "effort_not_recorded"
            assert tx.execute("SELECT generation FROM sessions WHERE id = 'cc-d3-1'").fetchone()["generation"] == 1
            tx.execute("UPDATE sessions SET effort = 'high' WHERE id = 'cc-d3-1'")

            # Recovery forbids explicit requested_model or effort overrides
            with pytest.raises(StateRefused) as exc_rec_ov:
                sessions.next_generation(
                    tx, session="cc-d3-1", expected_generation=1, boot_id="boot-1",
                    binding_sha256=_sha256("b2"), effort="xhigh", attested_peer="job:oc-session-recover",
                )
            assert exc_rec_ov.value.code == "invalid_argument"

            # Manual resume without effort preserves stored 'high' and returns {requested_model, cwd, effort, run_dir}
            ng1 = sessions.next_generation(
                tx, session="cc-d3-1", expected_generation=1, boot_id="boot-1", binding_sha256=_sha256("b2"),
            )
            assert ng1["generation"] == 2
            assert ng1["requested_model"] == "anthropic/claude-opus-5-5"
            assert ng1["cwd"] == "/tmp/work"
            assert ng1["effort"] == "high"
            assert ng1["run_dir"] == "/tmp/run/cc-d3-1"

            # Explicit effort override updates sessions.effort and returns new effort
            sessions.confirm_model(tx, session="cc-d3-1", generation=2, model="anthropic/claude-opus-5-5")
            sessions.record_drained(tx, session="cc-d3-1", generation=2)
            ng2 = sessions.next_generation(
                tx, session="cc-d3-1", expected_generation=2, boot_id="boot-1",
                binding_sha256=_sha256("b3"), effort="xhigh",
            )
            assert ng2["generation"] == 3
            assert ng2["effort"] == "xhigh"
            assert tx.execute("SELECT effort FROM sessions WHERE id = 'cc-d3-1'").fetchone()["effort"] == "xhigh"
    finally:
        store.close()


def test_u1_close_failed_start_and_cq7i2_record_drained_and_start_key(tmp_path, monkeypatch):
    """C2 U1 & CQ-7i-2 SE-D2D3-34, 44: fail-closed close_failed_start, explicit before_process_ran=True, record_drained X12, start_key."""
    assert "drain_write_modules" in state_pkg.__all__
    assert "failed_start_write_modules" in state_pkg.__all__

    mod_name = "_test_u2_u1_x12"
    events: list[tuple[str, dict[str, Any]]] = []
    _register_filler_module(
        monkeypatch,
        mod_name,
        {
            "make_f1": lambda ctx: {"X1": lambda tx, **kw: events.append(("X1", kw))},
            "make_f2": lambda ctx: {
                "X6": lambda tx, **kw: events.append(("X6", kw)),
                "X12": lambda tx, **kw: events.append(("X12", kw)),
            },
        },
    )
    cfg = tmp_path / "ownership.toml"
    cfg.write_text(
        "message_key_families = []\nnon_session_actors = []\n\n"
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{mod_name}:make_f1"\ninterfaces = ["X1"]\nstore_modules = []\n\n'
        f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X6", "X12"]\nstore_modules = ["purge"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    assert state_pkg.drain_write_modules() == ("purge", "state")
    assert state_pkg.failed_start_write_modules() == ("purge", "state")

    store, _room = _open_store()
    try:
        # 1. sessions.start forwards generation to X12(start) and start_key to X1(gate|record) and X12(outcome)
        with store.write(state_pkg.start_write_modules()) as tx:
            sessions.start(
                tx,
                core_row={
                    "id": "cc-u1-post",
                    "engine": "claude",
                    "program": None,
                    "program_kind": "freestanding",
                    "role": "worker",
                    "requested_model": "anthropic/claude-opus-5-5",
                    "generation": 1,
                    "boot_id": "boot-1",
                    "binding_sha256": _sha256("u1"),
                    "run_dir": "/tmp/run/u1",
                    "cwd": "/tmp/cwd",
                    "effort": "high",
                    "close_on_done": 1,
                },
                native_source="cc-src",
                start_key="sk-claude-1",
                now=100.0,
            )
            sessions.start(
                tx,
                core_row={
                    "id": "cc-u1-pre",
                    "engine": "claude",
                    "program": None,
                    "program_kind": "freestanding",
                    "role": "worker",
                    "requested_model": "anthropic/claude-opus-5-5",
                    "generation": 1,
                    "boot_id": "boot-1",
                    "binding_sha256": _sha256("u2"),
                    "run_dir": "/tmp/run/u2",
                    "cwd": "/tmp/cwd",
                    "effort": "high",
                    "close_on_done": 1,
                },
                native_source="cc-src",
                start_key="sk-claude-2",
                now=101.0,
            )
        x12_starts = [kw for name, kw in events if name == "X12" and kw["phase"] == "start"]
        assert len(x12_starts) == 2 and all(kw["generation"] == 1 for kw in x12_starts)
        x1_keys = [kw["start_key"] for name, kw in events if name == "X1"]
        assert x1_keys == ["sk-claude-1", "sk-claude-1", "sk-claude-2", "sk-claude-2"]

        # 2. U1 fail-closed default before_process_ran=False: X6 only, ZERO X12 release (even though pid IS NULL!)
        events.clear()
        with store.write(state_pkg.close_write_modules()) as tx:
            assert tx.execute("SELECT pid FROM sessions WHERE id = 'cc-u1-post'").fetchone()["pid"] is None
            with pytest.raises(StateRefused) as exc_nonbool:
                sessions.close_failed_start(tx, session="cc-u1-post", before_process_ran=1)  # type: ignore[arg-type]
            assert exc_nonbool.value.code == "invalid_argument"
            sessions.close_failed_start(tx, session="cc-u1-post", now=200.0)
        assert [name for name, _ in events] == ["X6"]

        # 3. U1 explicit before_process_ran=True: enforces ("X6", "X12") modules and emits X12(outcome="failed_start") once
        events.clear()
        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc_mod:
                sessions.close_failed_start(tx, session="cc-u1-pre", before_process_ran=True, now=201.0)
            assert exc_mod.value.code == "missing_store_module"

        with store.write(state_pkg.failed_start_write_modules()) as tx:
            sessions.close_failed_start(tx, session="cc-u1-pre", before_process_ran=True, now=201.0)
            # Repeat is idempotent no-op (zero second X6/X12)
            sessions.close_failed_start(tx, session="cc-u1-pre", before_process_ran=True, now=202.0)
        assert [name for name, _ in events] == ["X6", "X12"]
        assert events[1][1]["phase"] == "outcome"
        assert events[1][1]["outcome"] == "failed_start"
        assert events[1][1]["session"] == "cc-u1-pre"

        # 4. CQ-7i-2 record_drained enforces X12 modules and emits X12(outcome="drained", generation=g) only on rowcount==1
        events.clear()
        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc_dmod:
                sessions.record_drained(tx, session="cc-u1-post", generation=1, now=300.0)
            assert exc_dmod.value.code == "missing_store_module"

        with store.write(state_pkg.drain_write_modules()) as tx:
            assert sessions.record_drained(tx, session="cc-u1-post", generation=1, now=300.0) is True
            assert sessions.record_drained(tx, session="cc-u1-post", generation=1, now=301.0) is False
        assert len(events) == 1 and events[0][0] == "X12"
        assert events[0][1]["outcome"] == "drained"
        assert events[0][1]["generation"] == 1
        assert events[0][1]["session"] == "cc-u1-post"
    finally:
        store.close()


def test_resume_session_three_caller_authority_and_narrow_wire(tmp_path, monkeypatch):
    """C2 SE-D2D3-10, 16: resume_session 3-caller authority (session hold, app+door, login-watch) and narrow wire."""
    cfg = tmp_path / "ownership.toml"
    cfg.write_text(
        "extension_fillers = []\nmessage_key_families = []\n\n"
        '[[non_session_actors]]\nid = "app:oc-manager-app"\nkind = "app"\nunit = "oc-manager-app.service"\nacts = ["resume"]\n\n'
        '[[non_session_actors]]\nid = "job:oc-login-watch"\nkind = "job"\nunit = "oc-login-watch.service"\nacts = ["login_resume"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store, room = _open_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES
                    ('cc-w-1', 'claude', 'worker', 'anthropic/claude-opus-5-5', 2, 'b', 'sha', '/tmp/r', '/tmp/cwd', 'high', 0, 0, 'freestanding', 1, 100.0),
                    ('cc-m-1', 'claude', 'manager', 'anthropic/claude-opus-5-5', 1, 'b', 'sha', '/tmp/r', '/tmp/cwd', 'high', 1, 0, 'freestanding', 0, 100.0),
                    ('agy-w-1', 'antigravity', 'worker', 'antigravity/gemini-4-neon', 3, 'b', 'sha', '/tmp/r', '/tmp/cwd', 'xhigh', 0, 0, 'freestanding', 1, 100.0)"""
            )

        calls: list[tuple[str, dict[str, Any]]] = []

        class _Host:
            def call(self, method: str, **params):
                calls.append((method, dict(params)))
                return {"generation": (params.get("expect_generation") or 1) + 1}

        host = _Host()

        # 1. Attested app:oc-manager-app without Dan door refuses door_required
        _setup_cgroup_attestation(tmp_path, monkeypatch, "oc-manager-app")
        with pytest.raises(oc_backend.SeatError) as exc_door:
            oc_seat.resume_session("agy-w-1", attested_actor=True, door=None, store=store, room=room, host=host, catalog=_CATALOG)
        assert exc_door.value.code == "door_required"
        assert calls == []

        # With door1 on Neon -> dispatches antigravity(operation='resume') with NO model/effort/cwd/system_prompt
        res_app = oc_seat.resume_session(
            "agy-w-1", attested_actor=True, door="door1", live_replacement=True,
            store=store, room=room, host=host, catalog=_CATALOG,
        )
        assert res_app["generation"] == 4
        assert calls[-1] == (
            "antigravity",
            {"operation": "resume", "execution_id": "agy-w-1", "expect_generation": 3, "live_replacement": True},
        )

        # 2. Attested job:oc-login-watch allowed on Claude non-Manager, refused on Manager and Neon
        _setup_cgroup_attestation(tmp_path, monkeypatch, "oc-login-watch")
        for bad_sid in ("cc-m-1", "agy-w-1"):
            with pytest.raises(oc_backend.SeatError) as exc_lw:
                oc_seat.resume_session(bad_sid, attested_actor=True, store=store, room=room, host=host, catalog=_CATALOG)
            assert exc_lw.value.code == "no_authority"

        res_lw = oc_seat.resume_session(
            "cc-w-1", attested_actor=True, expect_login="dan2",
            store=store, room=room, host=host, catalog=_CATALOG,
        )
        assert res_lw["generation"] == 3
        assert calls[-1] == (
            "resume",
            {"execution_id": "cc-w-1", "expect_generation": 2, "expect_login": "dan2"},
        )
    finally:
        store.close()
