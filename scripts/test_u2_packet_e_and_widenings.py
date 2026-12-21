"""Focused acceptance tests for Unit 2 repairs (C1a, C1), packet-e producer (C2), and Unit 5 / F4 widenings (C3)."""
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
    from engine.alloc.store import Allocator
    from engine.login import schema as login_schema
    from engine.operations import schema as operations_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    operations_schema.ensure(store)
    Allocator(store)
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
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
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
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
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
        s3 = room.session("ses_oc_3", live=False)["data"]
        assert s3["close_on_done"] is False
        assert s3["role"] == "standing"
        assert s3["seat"] == "role:inbox"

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
    # [ap:40QKKD] rev 5 §4.1/§5.5: F2 X6 deleted; close_failed_start invokes F5 X22 (and X12 only on before_process_ran=True).
    _register_filler_module(
        monkeypatch,
        mod_name,
        {
            "make_f1": lambda ctx: {"X1": lambda tx, **kw: events.append(("X1", kw))},
            "make_f2": lambda ctx: {
                "X12": lambda tx, **kw: events.append(("X12", kw)),
            },
            "make_f5": lambda ctx: {
                "X22": lambda tx, **kw: events.append(("X22", kw)),
            },
        },
    )
    cfg = tmp_path / "ownership.toml"
    cfg.write_text(
        "message_key_families = []\nnon_session_actors = []\n\n"
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{mod_name}:make_f1"\ninterfaces = ["X1"]\nstore_modules = []\n\n'
        f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X12"]\nstore_modules = ["purge"]\n\n'
        f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X22"]\nstore_modules = ["supervision"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    assert state_pkg.drain_write_modules() == ("purge", "state")
    assert state_pkg.failed_start_write_modules() == ("purge", "state", "supervision")  # [ap:40QKKD] rev 5 §5.5: X22+X12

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

        # 2. U1 fail-closed default before_process_ran=False: X22 only, ZERO X12 release (even though pid IS NULL!; [ap:40QKKD] rev 5 §4.1/§5.5)
        events.clear()
        with store.write(state_pkg.park_write_modules()) as tx:
            assert tx.execute("SELECT pid FROM sessions WHERE id = 'cc-u1-post'").fetchone()["pid"] is None
            with pytest.raises(StateRefused) as exc_nonbool:
                sessions.close_failed_start(tx, session="cc-u1-post", before_process_ran=1)  # type: ignore[arg-type]
            assert exc_nonbool.value.code == "invalid_argument"
            sessions.close_failed_start(tx, session="cc-u1-post", now=200.0)
        assert [name for name, _ in events] == ["X22"]  # [ap:40QKKD] rev 5 §5.5

        # 3. U1 explicit before_process_ran=True: enforces ("X22", "X12") modules and emits X12(outcome="failed_start") once ([ap:40QKKD] rev 5 §4.1/§5.5)
        events.clear()
        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc_mod:
                sessions.close_failed_start(tx, session="cc-u1-pre", before_process_ran=True, now=201.0)
            assert exc_mod.value.code == "missing_store_module"

        with store.write(state_pkg.failed_start_write_modules()) as tx:
            sessions.close_failed_start(tx, session="cc-u1-pre", before_process_ran=True, now=201.0)
            # Repeat is idempotent no-op (zero second X22/X12)
            sessions.close_failed_start(tx, session="cc-u1-pre", before_process_ran=True, now=202.0)
        assert [name for name, _ in events] == ["X22", "X12"]  # [ap:40QKKD] rev 5 §5.5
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

        # 1. Attested app:oc-manager-app requires F4 Dan door 1 or 2 (dan_door_required on missing/loopback/legacy)
        _setup_cgroup_attestation(tmp_path, monkeypatch, "oc-manager-app")
        for bad_door in (None, "loopback", "door1", "door2", "cloudflare_access", "paired_device"):
            with pytest.raises(oc_backend.SeatError) as exc_door:
                oc_seat.resume_session(
                    "agy-w-1", attested_actor=True, door=bad_door, store=store, room=room, host=host, catalog=_CATALOG
                )
            assert exc_door.value.code == "dan_door_required"
        assert calls == []

        # With F4 Dan door 1 (cloudflare_access:<email>) on Neon -> dispatches antigravity(operation='resume')
        res_app = oc_seat.resume_session(
            "agy-w-1", attested_actor=True, door="cloudflare_access:dan@example.com", live_replacement=True,
            store=store, room=room, host=host, catalog=_CATALOG,
        )
        assert res_app["generation"] == 4
        assert calls[-1] == (
            "antigravity",
            {"operation": "resume", "execution_id": "agy-w-1", "expect_generation": 3, "live_replacement": True},
        )

        # With F4 Dan door 2 (paired:<credential_id>) on Neon -> admitted identically
        res_app_paired = oc_seat.resume_session(
            "agy-w-1", attested_actor=True, door="paired:cred-1", live_replacement=True,
            store=store, room=room, host=host, catalog=_CATALOG,
        )
        assert res_app_paired["generation"] == 4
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


# ------------------------------------------------------------------ C3 · Unit 5 seal/stop widenings & F4 export_opt_out


def test_c3_programs_seal_locked_seal_answer_and_idempotent_repeat():
    """C3 Unit 5 B2 [ap:Q1O3A5]: programs.seal returns exact SealAnswer (sorted M-<n> returned, (sid, gen) closed, tenures_ended, already_sealed)."""
    from engine.state import messages

    store, _room = _open_store()
    try:
        with store.write(state_pkg.seal_write_modules()) as tx:
            # [ap:40QKKD] rev 5 §2.1/§4.3: programs.seal stops live_state='running' members and leaves already-'stopped' members unchanged.
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, live_state, started_at
                ) VALUES (
                    'cc-mgr-s', 'claude', 'manager', 'anthropic/claude-opus-5-5', 1, 'boot-1', ?, '/tmp/r', '/tmp/cwd', 'high',
                    'role:primary', 1, 1, 0, 'freestanding', 0, 'running', 100.0
                )""",
                (_sha256("sec-s"),),
            )
            programs.birth(
                tx, id="[ap:SEAL91]", kind="full", title="Seal Answer",
                started_by="cc-mgr-s", excluded_families=[],
                env={"CC_CONTEXT_EXECUTION_ID": "cc-mgr-s", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "sec-s"},
                now=100.0,
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, live_state, started_at
                ) VALUES
                    ('cc-lead-s', 'claude', '[ap:SEAL91]', 'conductor', 'anthropic/claude-opus-5-5', 3, 'boot-1', ?, '/tmp/r', '/tmp/cwd', 'high',
                     'program:[ap:SEAL91]', 1, 1, 0, 'program', 0, 'running', 101.0),
                    ('ses-wrk-s', 'opencode', '[ap:SEAL91]', 'worker', NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                     NULL, NULL, 0, 0, 'program', 1, 'running', 102.0),
                    ('ses-old-s', 'opencode', '[ap:SEAL91]', 'worker', NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                     NULL, NULL, 0, 0, 'program', 1, 'stopped', 103.0)""",
                (_sha256("sec-l"),),
            )

            m_gone, _ = messages.insert_message(
                tx, key="gone:program:[ap:SEAL91]:cc-lead-s", kind="ring", sender="cc-mgr-s",
                to="role:primary", body="gone", wake="gone:cc-lead-s", delivery="steer", now=105.0,
            )
            m_seat, _ = messages.insert_message(
                tx, key="k-seat-wait", kind="steer", sender="cc-mgr-s",
                to="program:[ap:SEAL91]", body="seat", delivery="steer", now=106.0,
            )
            m_sess, _ = messages.insert_message(
                tx, key="k-sess-wait", kind="ask", sender="cc-mgr-s",
                to="ses-wrk-s", body="sess", delivery="queue", now=107.0,
            )

            mgr_env = {"CC_CONTEXT_EXECUTION_ID": "cc-mgr-s", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "sec-s"}
            ans = programs.seal(tx, id="[ap:SEAL91]", caller="cc-mgr-s", env=mgr_env, now=200.0)
            assert ans == {
                "id": "[ap:SEAL91]",
                "sealed": True,
                "already_sealed": False,
                "returned": [f"M-{mid}" for mid in sorted((m_gone["id"], m_seat["id"], m_sess["id"]))],
                "closed": [("cc-lead-s", 3), ("ses-wrk-s", None)],
                "tenures_ended": ["program:[ap:SEAL91]"],
            }

            repeat = programs.seal(tx, id="[ap:SEAL91]", caller="cc-mgr-s", env=mgr_env, now=210.0)
            assert repeat == {
                "id": "[ap:SEAL91]",
                "sealed": False,
                "already_sealed": True,
                "returned": [],
                "closed": [],
                "tenures_ended": [],
            }
    finally:
        store.close()


def test_c3_sessions_stop_locked_shape_done_notice_paused_lifecycle_and_x5_order(tmp_path, monkeypatch):
    """C3 Unit 5 B8/D1/D3 & Conductor -046 [ap:Q8P3XA]: locked {covered_seq, changed, closes, seal}, --done inbox notice, lifecycle=='open' + paused_until gate, single-consumer pairs, X7+X6 before X5."""
    from engine.mark import schema as mark_schema
    from engine.state import messages

    events: list[tuple[str, Any]] = []
    mod_name = "_test_c3_stop_order"

    def make_hooks(ctx: Any) -> dict[str, Any]:
        return {
            "X6": lambda tx, **kw: events.append(("X6", kw["session"])),
            "X7": lambda tx, **kw: events.append(("X7", kw["program"])),
            "X5": lambda tx, **kw: events.append((
                "X5",
                tx.execute(
                    "SELECT holds_seat, close_requested_at FROM sessions WHERE id = ?",
                    (kw["caller"],),
                ).fetchone()["close_requested_at"] is not None,
                tx.execute(
                    "SELECT holds_seat FROM sessions WHERE id = ?",
                    (kw["caller"],),
                ).fetchone()["holds_seat"],
            )),
        }

    _register_filler_module(monkeypatch, mod_name, {"make_hooks": make_hooks})
    cfg = tmp_path / "c3_stop.toml"
    cfg.write_text(
        'message_key_families = []\n\n'
        f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_hooks"\ninterfaces = ["X5", "X6", "X7"]\n\n'
        '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\ninterfaces = ["X14"]\nstore_modules = []\n\n'
        '[[extension_fillers]]\npiece = "F8"\nfactory = "engine.operations.fillers:build_f8_fillers"\ninterfaces = ["X1", "X5", "X7", "X21"]\nstore_modules = ["operations"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store, _room = _open_store()
    mark_schema.ensure(store)
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES ('ses_mgr_st', 'opencode', 'manager', 'role:primary', 1, 1, 0, 'freestanding', 0, 100.0)"""
            )
            # 1. Quick program with lifecycle IS NULL -> must NOT auto-seal on --done.
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, excluded_families) VALUES ('[ap:QNUL01]', 'quick', NULL, '[]')"
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, role, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES ('ses_qnul', 'opencode', '[ap:QNUL01]', 'conductor', 'program:[ap:QNUL01]', 1, 1, 0, 'program', 0, 100.0)"""
            )
            m_nul, _ = messages.insert_message(
                tx, key="k-qnul", kind="steer", sender="ses_mgr_st", to="program:[ap:QNUL01]", body="go", delivery="steer", now=100.0
            )
            tx.execute("UPDATE messages SET state='passed', passed_to='ses_qnul', passed_seq=1, passed_at=101.0 WHERE id=?", (m_nul["id"],))

            # 2. Quick program paused in the future -> must NOT auto-seal on --done.
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, paused_until, excluded_families) VALUES ('[ap:QPAU01]', 'quick', 'open', '500.0', '[]')"
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, role, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES ('ses_qpau', 'opencode', '[ap:QPAU01]', 'conductor', 'program:[ap:QPAU01]', 1, 1, 0, 'program', 0, 100.0)"""
            )
            m_pau, _ = messages.insert_message(
                tx, key="k-qpau", kind="steer", sender="ses_mgr_st", to="program:[ap:QPAU01]", body="go", delivery="steer", now=100.0
            )
            tx.execute("UPDATE messages SET state='passed', passed_to='ses_qpau', passed_seq=1, passed_at=101.0 WHERE id=?", (m_pau["id"],))

            # 3. Quick program whose paused_until is PAST -> MUST auto-seal, emit inbox notice, single-consumer pairs, X7+X6 before X5.
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, paused_until, excluded_families) VALUES ('[ap:QOK001]', 'quick', 'open', '150.0', '[]')"
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, role, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES
                    ('cc-qok-lead', 'claude', '[ap:QOK001]', 'conductor', 2, 'boot-1', ?, '/tmp/r', '/tmp/cwd', 'high',
                     'program:[ap:QOK001]', 1, 1, 0, 'program', 1, 100.0),
                    ('cc-qok-wrk', 'claude', '[ap:QOK001]', 'worker', 1, 'boot-1', ?, '/tmp/r', '/tmp/cwd', 'high',
                     NULL, NULL, 0, 0, 'program', 1, 101.0)""",
                (_sha256("sec-qok-l"), _sha256("sec-qok-w")),
            )
            m_ok, _ = messages.insert_message(
                tx, key="k-qok", kind="steer", sender="ses_mgr_st", to="program:[ap:QOK001]", body="go", delivery="steer", now=100.0
            )
            tx.execute("UPDATE messages SET state='passed', passed_to='cc-qok-lead', passed_seq=1, passed_at=101.0 WHERE id=?", (m_ok["id"],))

        # Case 1: lifecycle IS NULL -> no seal, still sends ONE role:inbox finish notice.
        r_nul = sessions.stop(store, caller="ses_qnul", covers=m_nul["id"], kind="done", env={}, now=200.0)
        assert r_nul == {"covered_seq": 1, "changed": True, "closes": [], "seal": None}
        assert store.read("SELECT lifecycle FROM programs WHERE id='[ap:QNUL01]'")[0]["lifecycle"] is None
        notices_nul = store.read("SELECT key, kind, delivery, \"to\", state FROM messages WHERE key = 'stop-done:[ap:QNUL01]:ses_qnul:1'")
        assert len(notices_nul) == 1
        assert (notices_nul[0]["kind"], notices_nul[0]["delivery"], notices_nul[0]["to"], notices_nul[0]["state"]) == ("notice", "queue", "role:inbox", "waiting")

        # Already-covered repeat returns locked no-op shape with zero duplicate notice.
        r_nul_dup = sessions.stop(store, caller="ses_qnul", covers=m_nul["id"], kind="done", env={}, now=205.0)
        assert r_nul_dup == {"covered_seq": 1, "changed": False, "closes": [], "seal": None}

        # Case 2: future paused_until -> no seal.
        r_pau = sessions.stop(store, caller="ses_qpau", covers=m_pau["id"], kind="done", env={}, now=200.0)
        assert r_pau == {"covered_seq": 1, "changed": True, "closes": [], "seal": None}
        assert store.read("SELECT lifecycle FROM programs WHERE id='[ap:QPAU01]'")[0]["lifecycle"] == "open"

        # Case 3: past paused_until -> auto-seals, single-consumer pairs, inbox notice stays waiting, X7+X6 before X5.
        events.clear()
        lead_env = {"CC_CONTEXT_EXECUTION_ID": "cc-qok-lead", "CC_CONTEXT_GENERATION": "2", "CC_CONTEXT_BINDING": "sec-qok-l"}
        r_ok = sessions.stop(store, caller="cc-qok-lead", covers=m_ok["id"], kind="done", close=True, env=lead_env, now=200.0)
        assert r_ok["covered_seq"] == 1
        assert r_ok["changed"] is True
        assert r_ok["closes"] == []
        assert r_ok["seal"] == {
            "id": "[ap:QOK001]",
            "sealed": True,
            "already_sealed": False,
            "returned": [],
            "closed": [("cc-qok-lead", 2), ("cc-qok-wrk", 1)],
            "tenures_ended": ["program:[ap:QOK001]"],
        }
        # Finish notice to role:inbox stays waiting (not returned by seal).
        notices_ok = store.read("SELECT state FROM messages WHERE key = 'stop-done:[ap:QOK001]:cc-qok-lead:1'")
        assert len(notices_ok) == 1 and notices_ok[0]["state"] == "waiting"
        # Confirmed order (Conductor -046 [ap:Q8P3XA]): X6+X7 run before X5, and X5 observes closed=True and holds_seat=0.
        assert ("X7", "[ap:QOK001]") in events
        x5_idx = next(i for i, e in enumerate(events) if e[0] == "X5")
        x7_idx = events.index(("X7", "[ap:QOK001]"))
        assert x7_idx < x5_idx
        assert events[x5_idx] == ("X5", True, 0)
    finally:
        store.close()


def test_c3_room_sessions_bounded_keyset_pagination_and_index():
    """C3 Unit 5 B7 [ap:Q1O3A5] / [ap:40QKKD] rev 5 §2.1/§2.2: Room.sessions(program=P, live_state='running'|'stopped') uses idx_sessions_program_live_state, keyset cursor, limit 1..500, projects process."""
    store, room = _open_store()
    try:
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle, excluded_families) VALUES ('[ap:RMS001]', 'full', 'sealed', '[]')")
            tx.execute("INSERT INTO programs(id, kind, lifecycle, excluded_families) VALUES ('[ap:RMS002]', 'full', 'open', '[]')")
            for sid, prog, live_state in (
                ("s-c1", "[ap:RMS001]", "stopped"),
                ("s-c2", "[ap:RMS001]", "stopped"),
                ("s-c3", "[ap:RMS001]", "stopped"),
                ("s-open", "[ap:RMS001]", "running"),
                ("s-other", "[ap:RMS002]", "stopped"),
            ):
                # [ap:40QKKD] rev 5 §2.1/§2.2: live_state replaces retired close_requested_at/by.
                tx.execute(
                    """INSERT INTO sessions (
                        id, engine, program, role, holds_seat, covered_seq, program_kind, close_on_done,
                        live_state, started_at
                    ) VALUES (?, 'opencode', ?, 'worker', 0, 0, 'program', 0, ?, 50.0)""",
                    (sid, prog, live_state),
                )

        # Validation: bad handle, invalid live_state, limit out of 1..500 ([ap:40QKKD] rev 5 §2.2)
        assert room.sessions(program="bad-handle")["code"] == "invalid_argument"
        assert room.sessions(program="[ap:RMS001]", live_state="yes")["code"] == "invalid_argument"  # [ap:40QKKD] rev 5 §2.2
        assert room.sessions(program="[ap:RMS001]", limit=0)["code"] == "invalid_argument"
        assert room.sessions(program="[ap:RMS001]", limit=501)["code"] == "invalid_argument"

        # Keyset pagination over live_state='stopped' ([ap:40QKKD] rev 5 §2.2)
        p1 = room.sessions(program="[ap:rms001]", live_state="stopped", limit=2, live=False)
        assert p1["ok"] is True
        assert [r["id"] for r in p1["items"]] == ["s-c1", "s-c2"]
        assert p1["has_more"] is True
        assert p1["next_cursor"] is not None
        assert all("process" in r for r in p1["items"])

        p2 = room.sessions(program="[ap:RMS001]", live_state="stopped", limit=2, cursor=p1["next_cursor"], live=False)
        assert p2["ok"] is True
        assert [r["id"] for r in p2["items"]] == ["s-c3"]
        assert p2["has_more"] is False
        assert p2["next_cursor"] is None

        # live_state='running' returns only running rows of that program ([ap:40QKKD] rev 5 §2.2)
        p_open = room.sessions(program="[ap:RMS001]", live_state="running", live=False)
        assert p_open["ok"] is True
        assert [r["id"] for r in p_open["items"]] == ["s-open"]

        # Verify SQLite uses idx_sessions_program_live_state (zero SCAN sessions; [ap:40QKKD] rev 5 §2.1)
        plan_stopped = [
            r[3]
            for r in store.read(
                "EXPLAIN QUERY PLAN SELECT * FROM sessions INDEXED BY idx_sessions_program_live_state "
                "WHERE program = '[ap:RMS001]' AND live_state = 'stopped' ORDER BY id ASC LIMIT 201"
            )
        ]
        assert any("idx_sessions_program_live_state" in p for p in plan_stopped)
        assert all("SCAN sessions" not in p for p in plan_stopped)
    finally:
        store.close()


def test_c3_programs_export_opt_out_writer_and_room_projection():
    """C3 F4 LOCK [ap:Q3ACVR] §3.14.6: programs.set_export_opt_out hold checks, strict bool, and Room.program/Room.programs projection."""
    store, room = _open_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES
                    ('ses_mgr_e', 'opencode', 'manager', 'role:primary', 1, 1, 0, 'freestanding', 0, 100.0),
                    ('ses_lead_e', 'opencode', 'conductor', 'program:[ap:EXP001]', 1, 1, 0, 'program', 0, 100.0),
                    ('ses_wrk_e', 'opencode', 'worker', NULL, NULL, 0, 0, 'program', 1, 100.0)"""
            )
            programs.birth(
                tx, id="[ap:EXP001]", kind="full", title="Export Test",
                started_by="ses_mgr_e", excluded_families=[], env={}, now=100.0,
            )

            # NULL at birth in Room.program and Room.programs
            assert room.program("[ap:EXP001]", tx=tx, live=False)["data"]["export_opt_out"] is None
            listed0 = [p for p in room.programs(tx=tx, live=False)["items"] if p["id"] == "[ap:EXP001]"]
            assert len(listed0) == 1 and listed0[0]["export_opt_out"] is None

            # Non-bool opt_out refuses invalid_argument
            for bad_val in (1, 0, None, "true"):
                with pytest.raises(StateRefused) as exc_bad:
                    programs.set_export_opt_out(tx, id="[ap:EXP001]", opt_out=bad_val, caller="ses_mgr_e", env={})  # type: ignore[arg-type]
                assert exc_bad.value.code == "invalid_argument"

            # Unseated worker refuses no_authority
            with pytest.raises(StateRefused) as exc_auth:
                programs.set_export_opt_out(tx, id="[ap:EXP001]", opt_out=True, caller="ses_wrk_e", env={})
            assert exc_auth.value.code == "no_authority"

            # Absent program refuses not_found
            with pytest.raises(StateRefused) as exc_nf:
                programs.set_export_opt_out(tx, id="[ap:NOPE01]", opt_out=True, caller="ses_mgr_e", env={})
            assert exc_nf.value.code == "not_found"

            # Program lead sets opt_out=True -> 1
            r1 = programs.set_export_opt_out(tx, id="[ap:EXP001]", opt_out=True, caller="ses_lead_e", env={})
            assert r1 == {"id": "[ap:EXP001]", "export_opt_out": 1}
            assert room.program("[ap:EXP001]", tx=tx, live=False)["data"]["export_opt_out"] == 1
            assert room.programs(tx=tx, live=False)["items"][0]["export_opt_out"] == 1

            # Primary manager clears opt_out=False -> 0
            r2 = programs.set_export_opt_out(tx, id="[ap:EXP001]", opt_out=False, caller="ses_mgr_e", env={})
            assert r2 == {"id": "[ap:EXP001]", "export_opt_out": 0}
            assert room.program("[ap:EXP001]", tx=tx, live=False)["data"]["export_opt_out"] == 0
            assert room.programs(tx=tx, live=False)["items"][0]["export_opt_out"] == 0
    finally:
        store.close()
