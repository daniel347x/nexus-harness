"""Unit 3 H2 (F3 §3.11) real-boundary tests for the Neon start gate on engine.sqlite3.

Proves:
- Store module `neon_gate`: locked 5-column singleton DDL, CHECK constraints, exact-table Store
  isolation, `cutover.apply_7a` installation, and 4 `config/field_ownership.toml` rows.
- Sole read path `Room.neon_gate(*, tx=None)`: `unknown_coverage` when absent, `None` when empty,
  4-field dict when present, in-tx read inside `Store.write('state')`, and PK `SEARCH` query plan.
- Single writer `engine.neon_gate.store.set_gate` & `Runtime.neon_gate`: §3.1 caller attestation,
  `role:primary` / `role:allocator` holds, strict CAS `expected_version`, read-only `status`
  without auto-creating a row, rejection of cut legacy kwargs (`account`, `reason`, `decider`),
  and `Runtime.health` / `Host.health` / `metrics.py` capability advertisement.
- Atomic fail-closed `Runtime.launch` (incl. `fork`) and `Runtime._attach` (`resume` / `load`),
  including concurrent `BEGIN IMMEDIATE` serialization against a closing gate.
- Real scratch `Host` process `SIGKILL` survival on `tmp_path/engine.sqlite3` via `ready_fd` pipe
  (zero sleeps, zero poll loops, zero timeouts) and Dan's Neon background ban intact.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import tomllib
from typing import Any
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
_REPO = Path(__file__).resolve().parent.parent
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import background_seat_policy  # noqa: E402
from background_seat_policy import BackgroundSeatError, Classification  # noqa: E402
from claude_headless import antigravity, channels, host as host_mod  # noqa: E402
from claude_headless.client import Client, HostError  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.login import schema as login_schema  # noqa: E402
from engine.neon_gate import (  # noqa: E402
    NEON_GATE_SCHEMA,
    SCHEMA_NAME,
    ensure as ensure_neon_gate,
    require_open,
    set_gate,
)
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, cutover, schema as state_schema  # noqa: E402
from engine.store import SCHEMA_CODE_VERSIONS, Store, WriteRefused  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402
from engine.warm import schema as warm_schema  # noqa: E402
import oc_neon_switch  # noqa: E402

_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

_HOST_BOOT = r'''
import asyncio, os, sys
from pathlib import Path

sys.path.insert(0, os.environ["OC_TEST_SCRIPTS_DIR"])
from claude_headless.host import Host


async def main() -> None:
    host = Host(
        Path(os.environ["OC_TEST_STATE_ROOT"]),
        Path(os.environ["OC_TEST_SOCKET_PATH"]),
        engine_path=Path(os.environ["OC_TEST_ENGINE_PATH"]),
        ready_fd=int(os.environ["OC_TEST_READY_FD"]),
        launch_builder=lambda **kw: None,
        agy_launch_builder=lambda **kw: {
            "argv": [sys.executable, "-c", "pass"],
            "env": {},
            "mcp_servers": [],
        },
    )
    await host.serve()


asyncio.run(main())
'''


def _sha256_hex(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "manager",
    seat: str | None = None,
    holds_seat: int = 0,
    generation: int | None = 1,
    binding_token: str | None = None,
    live_state: str = "running",
) -> dict[str, str]:
    binding_sha = _sha256_hex(binding_token) if binding_token is not None else None
    with store.write("state") as tx:
        tx.execute(
            # [ap:40QKKD] rev 5 §§2.1, 4.1: an act-stop records state and its native generation.
            """INSERT INTO sessions (
                   id, engine, role, generation, binding_sha256,
                   seat, holds_seat, covered_seq, live_state, stop_act_generation, close_on_done
               ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 0)""",
            (sid, engine, role, generation, binding_sha, seat, holds_seat, live_state,
             generation if live_state == "stopped" and engine != "opencode" else None),
        )
    if engine == "claude":
        env = {"CC_CONTEXT_EXECUTION_ID": sid}
        if generation is not None:
            env["CC_CONTEXT_GENERATION"] = str(generation)
        if binding_token is not None:
            env["CC_CONTEXT_BINDING"] = binding_token
        return env
    if engine == "antigravity":
        env = {"AGY_CONTEXT_EXECUTION_ID": sid}
        if generation is not None:
            env["AGY_CONTEXT_GENERATION"] = str(generation)
        if binding_token is not None:
            env["AGY_CONTEXT_BINDING"] = binding_token
        return env
    return {"OPENCODE_SESSION_ID": sid}


def _open_full_engine(tmp_path: Path, *, with_neon_gate: bool = True) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    desk_schema.ensure(store)
    if with_neon_gate:
        ensure_neon_gate(store)
    return store


def _fake_neon_script(
    tmp_path: Path,
    *,
    model: str = "gemini-4-neon",
    effort: str = "xhigh",
    filename: str = "fake_neon_gate_acp.py",
) -> Path:
    script = tmp_path / filename
    script.write_text(
        "import json, sys\n"
        f"MODEL = {model!r}\n"
        f"EFFORT = {effort!r}\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    rid = msg.get('id')\n"
        "    m = msg.get('method')\n"
        "    opts = [\n"
        "        {'id': 'model', 'currentValue': MODEL, 'options': [{'value': MODEL}]},\n"
        "        {'id': 'thought_level', 'currentValue': EFFORT, 'options': [{'value': EFFORT}]},\n"
        "    ]\n"
        "    if m == 'initialize':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': {'agentCapabilities': {}}}), flush=True)\n"
        "    elif m == 'session/new':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': {'sessionId': 'conv-ng-root', 'configOptions': opts}}), flush=True)\n"
        "    elif m == 'session/fork':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': {'sessionId': 'conv-ng-fork', 'configOptions': opts}}), flush=True)\n"
        "    elif m in ('session/resume', 'session/load'):\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': {'sessionId': 'conv-ng-root', 'configOptions': opts}}), flush=True)\n"
        "    elif m == 'session/set_config_option':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': {'configOptions': opts}}), flush=True)\n",
        encoding="utf-8",
    )
    return script


def _plain_scope_spawner(argv, *, scope_unit, cwd, env, stdin, stdout, stderr, pass_fds=()):
    child = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        start_new_session=True,
        close_fds=True,
        pass_fds=pass_fds,
    )
    return (child, None)


def _start_scratch_host(
    *,
    state_root: Path,
    sock: Path,
    engine_db: Path,
) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    r_fd, w_fd = os.pipe()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CLAUDE", "CC_CONTEXT_", "AGY_CONTEXT_"))
        and k not in ("OPENCODE_SESSION_ID", "OPENCODE_API_URL")
    }
    env.update(
        OC_TEST_SCRIPTS_DIR=_SCRIPTS,
        OC_TEST_STATE_ROOT=str(state_root),
        OC_TEST_SOCKET_PATH=str(sock),
        OC_TEST_ENGINE_PATH=str(engine_db),
        OC_TEST_READY_FD=str(w_fd),
        PYTHONDONTWRITEBYTECODE="1",
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", _HOST_BOOT],
        env=env,
        pass_fds=(w_fd,),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    os.close(w_fd)
    chunks: list[bytes] = []
    try:
        while True:
            chunk = os.read(r_fd, 4096)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(r_fd)
    raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
    if not raw:
        out, err = proc.communicate()
        raise AssertionError(f"scratch host exited without ready payload (rc={proc.returncode}): stdout={out!r} stderr={err!r}")
    return proc, json.loads(raw)


# ------------------------------------------------------------------ 1. Schema, constraints, isolation, cutover, ownership


def test_schema_constraints_store_isolation_cutover_and_ownership(tmp_path: Path) -> None:
    store = Store.memory()
    try:
        assert SCHEMA_NAME == "neon_gate"
        assert len(NEON_GATE_SCHEMA) == 1 == SCHEMA_CODE_VERSIONS["neon_gate"][0]
        assert SCHEMA_CODE_VERSIONS["neon_gate"] == (1, "kept")
        assert ensure_neon_gate(store) == 1
        assert ensure_neon_gate(store) == 1  # idempotent

        info = store.read("PRAGMA table_info(neon_gate)")
        assert [r["name"] for r in info] == ["id", "state", "set_at", "set_by", "version"]
        assert [r["name"] for r in info if r["pk"] > 0] == ["id"]
        assert [r["name"] for r in info if r["dflt_value"] is not None] == []
        assert store.read("PRAGMA foreign_key_list(neon_gate)") == []
        assert store.read("PRAGMA index_list(neon_gate)") == []
        assert store.read("SELECT name FROM sqlite_schema WHERE type = 'trigger' AND tbl_name = 'neon_gate'") == []

        ddl = store.table_sql("neon_gate")
        assert ddl is not None
        assert "DEFAULT" not in ddl.upper()
        assert "FOREIGN KEY" not in ddl.upper()
        assert "REFERENCES" not in ddl.upper()
        for cut_col in ("account", "reason", "epoch"):
            assert cut_col not in [r["name"] for r in info]

        # CHECK constraints refuse invalid singleton id, state, version, set_at, set_by.
        bad_inserts = (
            (2, "open", "2026-12-15T00:00:00Z", "cc-1", 1),
            (1, "paused", "2026-12-15T00:00:00Z", "cc-1", 1),
            (1, "open", "2026-12-15T00:00:00Z", "cc-1", 0),
            (1, "open", "   ", "cc-1", 1),
            (1, "open", "2026-12-15T00:00:00Z", "", 1),
        )
        for params in bad_inserts:
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("neon_gate") as tx:
                    tx.execute(
                        "INSERT INTO neon_gate (id, state, set_at, set_by, version) VALUES (?, ?, ?, ?, ?)",
                        params,
                    )

        # Single-module exact-table isolation.
        state_schema.ensure(store)
        warm_schema.ensure(store)
        with store.write("neon_gate") as tx:
            tx.execute(
                "INSERT INTO neon_gate (id, state, set_at, set_by, version) "
                "VALUES (1, 'open', '2026-12-15T00:00:00Z', 'cc-1', 1)"
            )
        with pytest.raises(WriteRefused):
            with store.write("neon_gate") as tx:
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done) "
                    "VALUES ('s-bad', 'claude', 'worker', 0, 0, 0)"
                )
        with pytest.raises(WriteRefused):
            with store.write("neon_gate") as tx:
                tx.execute(
                    "INSERT INTO warm_bases (session, until, max_age, set_by) VALUES ('s-1', 1.0, 1.0, 'cc-1')"
                )
        with pytest.raises(WriteRefused):
            with store.write("state") as tx:
                tx.execute("UPDATE neon_gate SET state = 'closed' WHERE id = 1")
    finally:
        store.close()

    # cutover.apply_7a installs neon_gate at v1 idempotently.
    c7a_path = tmp_path / "c7a.sqlite3"
    r1 = cutover.apply_7a(c7a_path)
    r2 = cutover.apply_7a(c7a_path)
    assert "neon_gate" in r1["kept_schemas"]
    assert r1["versions"]["neon_gate"] == 1
    assert r2["versions"]["neon_gate"] == 1

    # config/field_ownership.toml declares the 4 neon_gate domain columns (never structural id).
    ownership = tomllib.loads((_REPO / "config" / "field_ownership.toml").read_text(encoding="utf-8"))
    ng_rows = [row for row in ownership["fields"] if row["block"] == "engine.neon_gate.neon_gate"]
    assert {row["field"] for row in ng_rows} == {"state", "set_at", "set_by", "version"}
    assert len(ng_rows) == 4
    for row in ng_rows:
        assert row["plane"] == "managed"
        assert row["table"] == "neon_gate"
        assert row["column"] == row["field"]
        assert row["owner_script"] == "engine.neon_gate.store.set_gate"
        assert row["moment"].strip()


# ------------------------------------------------------------------ 2. Room.neon_gate sole reader


def test_room_neon_gate_pk_lookup_absent_empty_and_in_tx() -> None:
    store = Store.memory()
    try:
        state_schema.ensure(store)
        room = Room.over(store)

        # Absent table refuses unknown_coverage.
        missing = room.neon_gate()
        assert missing["ok"] is False
        assert missing["code"] == "unknown_coverage"

        # Empty table answers data=None.
        ensure_neon_gate(store)
        empty = room.neon_gate()
        assert empty["ok"] is True
        assert empty["data"] is None

        # Populated row answers exact 4-field dict.
        with store.write("neon_gate") as tx:
            tx.execute(
                "INSERT INTO neon_gate (id, state, set_at, set_by, version) "
                "VALUES (1, 'open', '2026-12-15T12:00:00Z', 'cc-mgr', 1)"
            )
        present = room.neon_gate()
        assert present["ok"] is True
        assert present["data"] == {
            "state": "open",
            "set_at": "2026-12-15T12:00:00Z",
            "set_by": "cc-mgr",
            "version": 1,
        }

        # Works inside Store.write("state") via explicit tx=tx (zero multi-module write pair).
        with store.write("state") as tx:
            in_tx = room.neon_gate(tx=tx)
            assert in_tx["ok"] is True
            assert in_tx["data"] == present["data"]
            assert require_open(room, tx=tx) == present["data"]

        # EXPLAIN QUERY PLAN proves INTEGER PRIMARY KEY seek with zero SCAN.
        plans = [
            r[3]
            for r in store.read("EXPLAIN QUERY PLAN SELECT state, set_at, set_by, version FROM neon_gate WHERE id = 1")
        ]
        assert any("SEARCH neon_gate USING INTEGER PRIMARY KEY" in p for p in plans), f"unexpected plan: {plans}"
        assert all("SCAN neon_gate" not in p for p in plans), f"table scan found: {plans}"
    finally:
        store.close()


# ------------------------------------------------------------------ 3. set_gate attestation, roles, and strict CAS


def test_set_gate_attestation_roles_and_strict_cas() -> None:
    store = Store.memory()
    try:
        state_schema.ensure(store)
        ensure_neon_gate(store)

        primary_cc_env = _seed_session(
            store, "cc-primary", engine="claude", role="manager", seat="role:primary", holds_seat=1,
            generation=2, binding_token="tok-cc-primary",
        )
        alloc_agy_env = _seed_session(
            store, "agy-alloc", engine="antigravity", role="allocator", seat="role:allocator", holds_seat=1,
            generation=1, binding_token="tok-agy-alloc",
        )
        worker_env = _seed_session(
            store, "cc-worker", engine="claude", role="worker", generation=1, binding_token="tok-worker",
        )
        cond_env = _seed_session(
            store, "cc-cond", engine="claude", role="conductor", seat="program:[ap:P00001]", holds_seat=1,
            generation=1, binding_token="tok-cond",
        )
        inbox_env = _seed_session(
            store, "cc-inbox", engine="claude", role="inbox", seat="role:inbox", holds_seat=1,
            generation=1, binding_token="tok-inbox",
        )
        desk_env = _seed_session(
            store, "cc-desk", engine="claude", role="desk", seat="role:desk", holds_seat=1,
            generation=1, binding_token="tok-desk",
        )
        stopped_env = _seed_session(
            store, "cc-closed-primary", engine="claude", role="manager", generation=1,
            binding_token="tok-closed", live_state="stopped",
        )

        # Invalid arguments refuse before write.
        for kw in (
            {"state": "paused", "expected_version": 0, "env": primary_cc_env},
            {"state": "open", "expected_version": -1, "env": primary_cc_env},
            {"state": "open", "expected_version": True, "env": primary_cc_env},
            {"state": "open", "expected_version": 0, "caller": "   ", "env": primary_cc_env},
            {"state": "open", "expected_version": 0, "env": primary_cc_env, "now": float("nan")},
        ):
            with pytest.raises(StateRefused) as exc:
                set_gate(store, **kw)
            assert exc.value.code == "invalid_argument"

        # §3.1 caller attestation refusals.
        attestation_cases = [
            (None, {}, "no_identity"),
            (None, {"CC_CONTEXT_EXECUTION_ID": "cc-primary", "OPENCODE_SESSION_ID": "ses_x"}, "several_identities"),
            ("cc-other", primary_cc_env, "identity_mismatch"),
            ("cc-unknown", {"CC_CONTEXT_EXECUTION_ID": "cc-unknown", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "x"}, "no_session_row"),
            ("cc-primary", {**primary_cc_env, "CC_CONTEXT_GENERATION": "1"}, "stale_generation"),
            ("cc-primary", {**primary_cc_env, "CC_CONTEXT_BINDING": "wrong-token"}, "binding_mismatch"),
            ("agy-alloc", {**alloc_agy_env, "AGY_CONTEXT_GENERATION": "9"}, "stale_generation"),
            ("agy-alloc", {**alloc_agy_env, "AGY_CONTEXT_BINDING": "wrong-token"}, "binding_mismatch"),
        ]
        for caller_arg, env_arg, expected_code in attestation_cases:
            with pytest.raises(StateRefused) as exc:
                set_gate(store, state="open", expected_version=0, caller=caller_arg, env=env_arg)
            assert exc.value.code == expected_code, f"expected {expected_code}, got {exc.value.code}"

        # Non-authorized roles refuse no_authority.
        # [ap:40QKKD] rev 5 §§2.1, 4.1, 5.1: stopped callers authenticate; this one holds no seat.
        for bad_env in (worker_env, cond_env, inbox_env, desk_env, stopped_env):
            with pytest.raises(StateRefused) as exc:
                set_gate(store, state="open", expected_version=0, env=bad_env)
            assert exc.value.code == "no_authority"

        # Still empty after all refusals.
        assert Room.over(store).neon_gate()["data"] is None

        # First write by role:primary (Claude) requires expected_version=0 -> creates v1.
        with pytest.raises(StateRefused) as mismatch_empty:
            set_gate(store, state="open", expected_version=1, env=primary_cc_env)
        assert mismatch_empty.value.code == "gate_version_mismatch"
        assert mismatch_empty.value.details["version"] == 0

        v1 = set_gate(store, state="open", expected_version=0, env=primary_cc_env, now=1765800000.0)
        assert v1 == {
            "state": "open",
            "set_at": "2025-12-15T12:00:00Z",
            "set_by": "cc-primary",
            "version": 1,
        }
        assert _ISO_UTC_RE.match(v1["set_at"])

        # Second write by role:allocator (Neon) transitions v1 -> v2.
        v2 = set_gate(store, state="closed", expected_version=1, env=alloc_agy_env, now=1765800060.0)
        assert v2 == {
            "state": "closed",
            "set_at": "2025-12-15T12:01:00Z",
            "set_by": "agy-alloc",
            "version": 2,
        }

        # Stale expected_version refuses gate_version_mismatch and leaves row unchanged.
        for stale_ver in (0, 1, 99):
            with pytest.raises(StateRefused) as exc:
                set_gate(store, state="open", expected_version=stale_ver, env=primary_cc_env)
            assert exc.value.code == "gate_version_mismatch"
            assert exc.value.details["version"] == 2
        assert Room.over(store).neon_gate()["data"] == v2

        # OpenCode session holding role:primary also admitted (after releasing cc-primary's seat).
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'cc-primary'")
        oc_primary_env = _seed_session(
            store, "ses_primary_oc", engine="opencode", role="manager",
            seat="role:primary", holds_seat=1, generation=None,
        )
        v3 = set_gate(store, state="open", expected_version=2, env=oc_primary_env)
        assert v3["state"] == "open"
        assert v3["version"] == 3
        assert v3["set_by"] == "ses_primary_oc"
        assert _ISO_UTC_RE.match(v3["set_at"])
    finally:
        store.close()


# ------------------------------------------------------------------ 4. Runtime.neon_gate, cut args, and Runtime.health


def test_runtime_neon_gate_status_open_close_cut_args_and_health(tmp_path: Path) -> None:
    eng = _open_full_engine(tmp_path, with_neon_gate=False)
    h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)
    try:
        # Runtime.health and Host.health advertise antigravity_operations including neon_gate; metrics.health works.
        rt_health = h.antigravity.health()
        assert rt_health == {
            "antigravity_interface": 1,
            "antigravity_operations": list(antigravity.ANTIGRAVITY_OPERATIONS),
        }
        assert "neon_gate" in rt_health["antigravity_operations"]

        host_health = h.health()
        assert host_health["antigravity_interface"] == 1
        assert host_health["antigravity_operations"] == list(antigravity.ANTIGRAVITY_OPERATIONS)
        assert "verbs" in h.metrics.health()

        # status on unensured store fails closed with unknown_coverage (never auto-creates table).
        with pytest.raises(host_mod.SendBusy) as exc_absent:
            asyncio.run(h.dispatch({"method": "antigravity", "params": {"operation": "neon_gate", "action": "status"}}))
        assert exc_absent.value.code == "unknown_coverage"
        assert "neon_gate" not in eng.tables()

        # status on ensured empty table succeeds with zero caller env and never auto-creates a row.
        ensure_neon_gate(eng)
        st0 = asyncio.run(h.dispatch({"method": "antigravity", "params": {"operation": "neon_gate", "action": "status"}}))
        assert st0 == {"ok": True, "action": "status", "recorded": False, "gate": None}
        assert Room.over(eng).neon_gate()["data"] is None

        # Cut legacy kwargs rejected loudly by TypeError (and structured failure envelope over dispatch/connection).
        for cut_kw in ({"account": "neon:primary"}, {"reason": "operator"}, {"decider": {"kind": "dan"}}):
            with pytest.raises(TypeError):
                h.antigravity.neon_gate(action="open", **cut_kw)  # type: ignore[call-arg]

        # Open and close through Host.dispatch("antigravity", operation="neon_gate").
        mgr_env = _seed_session(
            eng, "cc-mgr-rt", engine="claude", role="manager", seat="role:primary", holds_seat=1,
            generation=1, binding_token="tok-rt",
        )
        res_open = asyncio.run(
            h.dispatch({
                "method": "antigravity",
                "params": {"operation": "neon_gate", "action": "open", "caller": "cc-mgr-rt", "env": mgr_env},
            })
        )
        assert res_open["ok"] is True
        assert res_open["action"] == "open"
        assert res_open["recorded"] is True
        assert res_open["gate"]["state"] == "open"
        assert res_open["gate"]["version"] == 1
        assert res_open["gate"]["set_by"] == "cc-mgr-rt"

        res_close = asyncio.run(
            h.dispatch({
                "method": "antigravity",
                "params": {
                    "operation": "neon_gate",
                    "action": "close",
                    "expected_version": 1,
                    "caller": "cc-mgr-rt",
                    "env": mgr_env,
                },
            })
        )
        assert res_close["gate"]["state"] == "closed"
        assert res_close["gate"]["version"] == 2

        st2 = asyncio.run(h.dispatch({"method": "antigravity", "params": {"operation": "neon_gate", "action": "status"}}))
        assert st2 == {"ok": True, "action": "status", "recorded": True, "gate": res_close["gate"]}
    finally:
        h.close_stores()
        eng.close()


# ------------------------------------------------------------------ 5. Fail-closed launch/fork/resume/load & open success


def test_fail_closed_launch_fork_resume_load_and_open_success(tmp_path: Path) -> None:
    script = _fake_neon_script(tmp_path)
    spawn_count = 0

    def _counting_spawner(argv, **kw):
        nonlocal spawn_count
        spawn_count += 1
        return _plain_scope_spawner(argv, **kw)

    def _builder(**kw):
        return {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ), "mcp_servers": []}

    # (a) Unensured store -> unknown_coverage, zero session row created, zero spawn.
    (tmp_path / "m").mkdir()
    eng_missing = _open_full_engine(tmp_path / "m", with_neon_gate=False)
    h_missing = host_mod.Host(
        root=tmp_path / "m" / "host",
        socket_path=tmp_path / "m" / "h.sock",
        engine_store=eng_missing,
        agy_launch_builder=_builder,
        agy_scope_spawner=_counting_spawner,
    )
    try:
        with pytest.raises(StateRefused) as exc:
            asyncio.run(
                h_missing.antigravity.launch(
                    model="antigravity/gemini-4-neon",
                    effort="xhigh",
                    system_prompt="hi",
                )
            )
        assert exc.value.code == "unknown_coverage"
        assert eng_missing.read("SELECT id FROM sessions") == []
        assert spawn_count == 0
    finally:
        h_missing.close_stores()
        eng_missing.close()

    # (b) Empty table -> no_neon_gate_recorded; open -> launch/fork/resume succeed; closed -> launch/fork/resume/load refuse.
    (tmp_path / "main").mkdir()
    eng = _open_full_engine(tmp_path / "main", with_neon_gate=True)
    h = host_mod.Host(
        root=tmp_path / "main" / "host",
        socket_path=tmp_path / "main" / "h.sock",
        engine_store=eng,
        agy_launch_builder=_builder,
        agy_scope_spawner=_counting_spawner,
    )
    try:
        mgr_env = _seed_session(
            eng, "cc-mgr-gate", engine="claude", role="manager", seat="role:primary", holds_seat=1,
            generation=1, binding_token="tok-mgr-gate",
        )

        # Empty table refuses no_neon_gate_recorded with zero row & zero spawn.
        with pytest.raises(StateRefused) as exc_empty:
            asyncio.run(
                h.antigravity.launch(
                    model="antigravity/gemini-4-neon",
                    effort="xhigh",
                    system_prompt="hi",
                )
            )
        assert exc_empty.value.code == "no_neon_gate_recorded"
        assert [r["id"] for r in eng.read("SELECT id FROM sessions")] == ["cc-mgr-gate"]
        assert spawn_count == 0

        # Open gate -> launch, fork, and resume succeed.
        set_gate(eng, state="open", expected_version=0, env=mgr_env)

        async def _run_open_then_closed() -> None:
            tail_task = asyncio.create_task(channels.tail_tick(h))
            try:
                launched = await h.antigravity.launch(
                    model="antigravity/gemini-4-neon",
                    effort="xhigh",
                    system_prompt="root prompt",
                )
                root_id = launched["execution_id"]
                assert launched["generation"] == 1
                assert launched["model"] == "antigravity/gemini-4-neon"

                forked = await h.antigravity.fork(source_execution_id=root_id)
                fork_id = forked["execution_id"]
                assert forked["generation"] == 1
                assert forked["engine_session_id"] == "conv-ng-fork"

                # Stop root gen 1 cleanly so resume gen 1 -> gen 2 runs on open gate.
                root_sess = h.antigravity.sessions[root_id.removeprefix("agy-")]
                await h.antigravity.close(session_id=root_id)
                await root_sess.drained_event.wait()

                resumed = await h.antigravity.resume(execution_id=root_id, expect_generation=1)
                assert resumed["generation"] == 2

                # Drain root gen 2 and fork gen 1 cleanly, then CLOSE the gate.
                root_sess_2 = h.antigravity.sessions[root_id.removeprefix("agy-")]
                fork_sess = h.antigravity.sessions[fork_id.removeprefix("agy-")]
                await h.antigravity.close(session_id=root_id)
                await h.antigravity.close(session_id=fork_id)
                await root_sess_2.drained_event.wait()
                await fork_sess.drained_event.wait()

                set_gate(eng, state="closed", expected_version=1, env=mgr_env)
                before_spawns = spawn_count
                before_sessions = [(r["id"], r["generation"]) for r in eng.read("SELECT id, generation FROM sessions ORDER BY id")]

                # launch refused neon_gate_closed.
                with pytest.raises(StateRefused) as exc_l:
                    await h.antigravity.launch(
                        model="antigravity/gemini-4-neon",
                        effort="xhigh",
                        system_prompt="blocked",
                    )
                assert exc_l.value.code == "neon_gate_closed"

                # fork refused neon_gate_closed.
                with pytest.raises(StateRefused) as exc_f:
                    await h.antigravity.fork(source_execution_id=root_id)
                assert exc_f.value.code == "neon_gate_closed"

                # resume refused neon_gate_closed.
                with pytest.raises(StateRefused) as exc_r:
                    await h.antigravity.resume(execution_id=root_id, expect_generation=2)
                assert exc_r.value.code == "neon_gate_closed"

                # load refused neon_gate_closed.
                with pytest.raises(StateRefused) as exc_ld:
                    await h.antigravity.load(execution_id=root_id, expect_generation=2)
                assert exc_ld.value.code == "neon_gate_closed"

                # Zero new session row, generation unadvanced, zero child spawned, gate still v2 closed.
                after_sessions = [(r["id"], r["generation"]) for r in eng.read("SELECT id, generation FROM sessions ORDER BY id")]
                assert after_sessions == before_sessions
                assert spawn_count == before_spawns
                assert Room.over(eng).neon_gate()["data"]["version"] == 2
            finally:
                tail_task.cancel()
                await asyncio.gather(tail_task, return_exceptions=True)

        asyncio.run(_run_open_then_closed())
    finally:
        h.close_stores()
        eng.close()


# ------------------------------------------------------------------ 6. Atomic BEGIN IMMEDIATE serialization


def test_atomic_serialization_concurrent_close_blocks_launch(tmp_path: Path) -> None:
    db_path = tmp_path / "engine.sqlite3"
    eng1 = Store.open(db_path, create=True)
    state_schema.ensure(eng1)
    purge_schema.ensure(eng1)
    supervision_schema.ensure(eng1)
    login_schema.ensure(eng1)
    desk_schema.ensure(eng1)
    ensure_neon_gate(eng1)

    mgr_env = _seed_session(
        eng1, "cc-mgr-ser", engine="claude", role="manager", seat="role:primary", holds_seat=1,
        generation=1, binding_token="tok-ser",
    )
    set_gate(eng1, state="open", expected_version=0, env=mgr_env)

    gate_locked = threading.Event()
    launch_entering_write = threading.Event()

    class _SignallingStore(Store):
        def write(self, modules):
            launch_entering_write.set()
            return super().write(modules)

    eng2 = _SignallingStore.open(db_path)
    h2 = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng2,
        agy_launch_builder=lambda **kw: {"argv": [sys.executable, "-c", "pass"], "env": {}, "mcp_servers": []},
        agy_scope_spawner=_plain_scope_spawner,
    )

    def _closer() -> None:
        with eng1.write("neon_gate") as tx:
            tx.execute(
                "UPDATE neon_gate SET state = 'closed', set_at = '2026-12-15T12:05:00Z', "
                "set_by = 'cc-mgr-ser', version = 2 WHERE id = 1 AND version = 1"
            )
            gate_locked.set()
            launch_entering_write.wait()

    outcome: dict[str, Any] = {}

    def _launcher() -> None:
        gate_locked.wait()
        try:
            asyncio.run(
                h2.antigravity.launch(
                    model="antigravity/gemini-4-neon",
                    effort="xhigh",
                    system_prompt="race",
                )
            )
            outcome["ok"] = True
        except StateRefused as exc:
            outcome["code"] = exc.code

    t_close = threading.Thread(target=_closer)
    t_launch = threading.Thread(target=_launcher)
    try:
        t_close.start()
        t_launch.start()
        t_close.join()
        t_launch.join()
        assert outcome == {"code": "neon_gate_closed"}
        assert [r["id"] for r in eng1.read("SELECT id FROM sessions")] == ["cc-mgr-ser"]
    finally:
        h2.close_stores()
        eng2.close()
        eng1.close()


# ------------------------------------------------------------------ 7. Real scratch host process SIGKILL survival


def test_closed_gate_survives_real_host_sigkill(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    short_dir = Path(tempfile.mkdtemp(prefix="ng-", dir="/tmp"))
    proc1: subprocess.Popen[str] | None = None
    proc2: subprocess.Popen[str] | None = None
    try:
        state_root = short_dir / "host"
        sock = short_dir / "h.sock"
        engine_db = tmp_path / "engine.sqlite3"

        seed = Store.open(engine_db, create=True)
        try:
            state_schema.ensure(seed)
            purge_schema.ensure(seed)
            supervision_schema.ensure(seed)
            login_schema.ensure(seed)
            desk_schema.ensure(seed)
            ensure_neon_gate(seed)
            primary_env = _seed_session(
                seed,
                "cc-mgr-sigkill",
                engine="claude",
                role="manager",
                seat="role:primary",
                holds_seat=1,
                generation=1,
                binding_token="tok-sigkill",
            )
            set_gate(seed, state="open", expected_version=0, env=primary_env)
        finally:
            seed.close()

        # Start scratch Host #1 and wait on its ready_fd pipe (zero sleep/poll/timeout).
        proc1, ready1 = _start_scratch_host(state_root=state_root, sock=sock, engine_db=engine_db)
        assert ready1["host_pid"] == proc1.pid

        cli = Client(sock)
        health1 = cli.request("health", connect_wait=False)
        assert "neon_gate" in health1["antigravity_operations"]

        # Close gate via real oc_neon_switch CLI over Unix socket.
        rc_close = oc_neon_switch.main(
            ["gate", "close", "--expected-version", "1", "--socket", str(sock), "--json"],
            env=primary_env,
        )
        assert rc_close == 0
        closed_payload = json.loads(capsys.readouterr().out)
        assert closed_payload["ok"] is True
        assert closed_payload["gate"]["state"] == "closed"
        assert closed_payload["gate"]["version"] == 2
        assert closed_payload["gate"]["set_by"] == "cc-mgr-sigkill"

        # SIGKILL Host #1 and reap it synchronously.
        os.kill(proc1.pid, signal.SIGKILL)
        proc1.wait()
        proc1 = None

        # Start scratch Host #2 on the SAME engine.sqlite3 and state_root.
        proc2, ready2 = _start_scratch_host(state_root=state_root, sock=sock, engine_db=engine_db)
        assert ready2["host_pid"] == proc2.pid

        # Status after SIGKILL still reads closed v2 by cc-mgr-sigkill with zero caller env.
        rc_status = oc_neon_switch.main(["gate", "status", "--socket", str(sock), "--json"], env={})
        assert rc_status == 0
        status_payload = json.loads(capsys.readouterr().out)
        assert status_payload["ok"] is True
        assert status_payload["recorded"] is True
        assert status_payload["gate"]["state"] == "closed"
        assert status_payload["gate"]["version"] == 2
        assert status_payload["gate"]["set_by"] == "cc-mgr-sigkill"

        # Real IPC launch against Host #2 refuses neon_gate_closed.
        with pytest.raises(HostError) as exc_launch:
            Client(sock).request(
                "antigravity",
                connect_wait=False,
                operation="launch",
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                system_prompt="after-sigkill",
            )
        assert exc_launch.value.code == "neon_gate_closed"

        # Verify host.sqlite3 holds ZERO legacy meta table (via PRAGMA table_list).
        host_conn = sqlite3.connect(state_root / "host.sqlite3")
        try:
            host_tables = {row[1] for row in host_conn.execute("PRAGMA table_list").fetchall()}
            assert "meta" not in host_tables
        finally:
            host_conn.close()
    finally:
        for proc in (proc1, proc2):
            if proc is not None and proc.poll() is None:
                os.kill(proc.pid, signal.SIGKILL)
                proc.wait()
        shutil.rmtree(short_dir, ignore_errors=True)


# ------------------------------------------------------------------ 8. Dan's Neon background ban intact


def test_dan_neon_background_ban_intact() -> None:
    for own in (
        Classification(standing_role="role:inbox", row="MGR_TOOL.inbox", launcher="oc_standing.start"),
        Classification(standing_role="role:allocator", row="MGR_TOOL.allocator", launcher="oc_standing.start"),
        Classification(row="MGR_TOOL", launcher="memory.claim-writer"),
        Classification(launcher="oc_standing.watch"),
    ):
        with pytest.raises(BackgroundSeatError) as exc:
            background_seat_policy.check_launch(backend="antigravity", own=own)
        assert exc.value.code == "neon_forbidden_for_background"

    for own in (
        Classification(standing_role="role:desk", row="MGR_TOOL.desk", launcher="oc_standing.start"),
        Classification(row="MGR_TOOL.desk", launcher="oc_desk.run"),
        Classification(row="MGR_TOOL.desk_report", launcher="oc_desk.explain"),
        Classification(row="MGR_TOOL.desk_report", launcher="memory.desk_report"),
        Classification(row="MGR_TOOL.desk", launcher="oc_desk.grill"),
        Classification(row="MGR_TOOL.desk", launcher="memory.proxy"),
    ):
        assert background_seat_policy.check_launch(backend="antigravity", own=own) == "foreground"
