"""Unit 3 3k (K2 / act 8 / CH-R / Desk D-711) tests for job:oc-session-recover and its systemd unit templates."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import types
from typing import Any
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import oc_seat
import oc_session_recover
from claude_headless import accounts, channels, client as host_client, host as host_mod
from engine import identity
from engine.identity import INIT_CGROUP_NS
from engine.login import schema as login_schema
from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused, messages, schema as state_schema, sessions as session_writers
from engine.store import Store as EngineStore
from engine.supervision import schema as supervision_schema


def _sha256(val: str) -> str:
    return hashlib.sha256(val.encode("utf-8")).hexdigest()


def _open_engine(tmp_path: Path) -> EngineStore:
    store = EngineStore.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    operations_schema.ensure(store)
    return store


def _seed_purged(eng: EngineStore, sid: str, *, engine: str = "claude") -> None:
    with eng.write("purge") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO purges (target, engine, state, members_json) VALUES (?, ?, 'purged', '[]')",
            (sid, engine),
        )


def _setup_fake_proc(
    tmp_path: Path,
    *,
    boot_id: str = "boot-now",
    live_pids: dict[int, int] | None = None,
) -> tuple[Path, Path]:
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir(exist_ok=True)
    boot_file = tmp_path / "boot_id"
    boot_file.write_text(boot_id + "\n", encoding="utf-8")
    for pid, ticks in (live_pids or {}).items():
        pdir = fake_proc / str(pid)
        pdir.mkdir(exist_ok=True)
        (pdir / "stat").write_text(f"{pid} (worker) S " + "0 " * 18 + f"{ticks}\n", encoding="utf-8")
    return fake_proc, boot_file


def _seed_session(
    eng: EngineStore,
    *,
    sid: str,
    engine: str = "claude",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    holds_seat: int = 0,
    generation: int = 1,
    pid: int | None = 99999,
    pid_start: int | None = 111,
    boot_id: str | None = "boot-now",
    live_state: str = "running",
    stop_act_generation: int | None = None,
    covered_seq: int = 0,
) -> None:
    eff_stop_gen = (
        stop_act_generation
        if stop_act_generation is not None
        else (generation if live_state == "stopped" and engine in ("claude", "antigravity") else None)
    )
    with eng.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions(
                   id, engine, program, role, model, requested_model, generation,
                   pid, pid_start, boot_id, binding_sha256, run_dir, cwd, effort,
                   seat, holds_seat, covered_seq, program_kind, close_on_done,
                   started_at, live_state, stop_act_generation, last_activity_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 100.0, ?, ?, 100.0)""",
            (
                sid,
                engine,
                program,
                role,
                "anthropic/claude-opus-4-6" if engine == "claude" else "antigravity/gemini-4-neon",
                "anthropic/claude-opus-4-6" if engine == "claude" else "antigravity/gemini-4-neon",
                generation,
                pid,
                pid_start,
                boot_id,
                _sha256(sid),
                f"/tmp/run/{sid}",
                "/tmp",
                "high" if engine == "claude" else "xhigh",
                seat,
                holds_seat,
                covered_seq,
                "program" if program else "freestanding",
                live_state,
                eff_stop_gen,
            ),
        )


def _bind_attested_job_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, cfg_path: Path | None = None) -> None:
    if cfg_path is None:
        cfg = tmp_path / "ownership_recover.toml"
        cfg.write_text(
            "message_key_families = []\n\n"
            "[[extension_fillers]]\n"
            'piece = "F4"\n'
            'factory = "engine.app.fillers:build_f4_fillers"\n'
            'interfaces = ["X14"]\n'
            "store_modules = []\n\n"
            "[[non_session_actors]]\n"
            'id = "job:oc-session-recover"\n'
            'kind = "job"\n'
            'unit = "oc-session-recover.service"\n'
            'acts = ["own_failure", "notice", "session_recover", "desk_escalate"]\n',
            encoding="utf-8",
        )
    else:
        cfg = cfg_path
    cg = tmp_path / "self_cgroup"
    cg.write_text("0::/system.slice/oc-session-recover.service\n", encoding="utf-8")
    ns = tmp_path / "self_ns_cgroup"
    if ns.exists() or ns.is_symlink():
        ns.unlink()
    os.symlink(INIT_CGROUP_NS, ns)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


class _RecordingClient:
    def __init__(self, handler: Any = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._handler = handler

    def request(self, method: str, **params: Any) -> Any:
        self.calls.append((method, dict(params)))
        if method == "health":
            return {"input_not_known": []}
        if self._handler is not None:
            return self._handler(method, params)
        return {"execution_id": params["execution_id"], "generation": params["expect_generation"] + 1}


def test_resumes_only_owed_work_never_standing_or_finished(tmp_path: Path) -> None:
    eng = _open_engine(tmp_path)
    fake_proc, boot_file = _setup_fake_proc(tmp_path, boot_id="boot-now", live_pids={5555: 222})
    try:
        with eng.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:POPEN]', 'full', 'open')")
        # 1. Gone Claude session with owed passed message -> MUST resume with exact 3-field RPC!
        _seed_session(eng, sid="cc-owed", engine="claude", program="[ap:POPEN]", generation=1, pid=9001, pid_start=10)
        # 2. Gone Neon session with due waiting message -> MUST resume with exact 4-key antigravity RPC!
        _seed_session(eng, sid="agy-due", engine="antigravity", program="[ap:POPEN]", generation=2, pid=9002, pid_start=11)
        # 3. Gone standing seat (role:inbox) with waiting message -> MUST skip!
        _seed_session(eng, sid="cc-inbox", engine="claude", seat="role:inbox", holds_seat=1, pid=9003, pid_start=12)
        # 4. Gone finished session (covered_seq >= passed_seq, no waiting) -> MUST skip!
        _seed_session(eng, sid="cc-finished", engine="claude", program="[ap:POPEN]", covered_seq=3, pid=9004, pid_start=13)
        # 5. Live session with owed work -> MUST skip!
        _seed_session(eng, sid="cc-alive", engine="claude", program="[ap:POPEN]", pid=5555, pid_start=222)

        with eng.write("state") as tx:
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                "VALUES ('m-owed', 'steer', 'cc-inbox', 'cc-owed', 'go', 'now', 'steer', 100.0, 'passed', 1, 'cc-owed', 1)"
            )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('m-due', 'steer', 'cc-inbox', 'agy-due', 'go', 'now', 'steer', 101.0, 'waiting', 0)"
            )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('m-inbox', 'steer', 'cc-owed', 'cc-inbox', 'hi', 'now', 'steer', 102.0, 'waiting', 0)"
            )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                "VALUES ('m-fin', 'steer', 'cc-inbox', 'cc-finished', 'done', 'now', 'steer', 103.0, 'passed', 1, 'cc-finished', 3)"
            )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                "VALUES ('m-alive', 'steer', 'cc-inbox', 'cc-alive', 'go', 'now', 'steer', 104.0, 'passed', 1, 'cc-alive', 1)"
            )

        client = _RecordingClient()
        buf = io.StringIO()
        rc, results = oc_session_recover.run_once(
            store=eng, client=client, proc=fake_proc, boot_id_path=boot_file, out=buf
        )
        assert rc == 0
        assert client.calls == [
            ("health", {}),
            ("antigravity", {"operation": "resume", "execution_id": "agy-due", "expect_generation": 2, "recovery": True}),
            ("resume", {"execution_id": "cc-owed", "expect_generation": 1, "recovery": True}),
        ]
        assert [r["session"] for r in results] == ["agy-due", "cc-owed"]
        assert all(r["status"] == "resumed" for r in results)
        assert "agy-due g2: resumed" in buf.getvalue()
        assert "cc-owed g1: resumed" in buf.getvalue()
    finally:
        eng.close()


def test_recovery_started_generation_dying_again_reported_not_resumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind_attested_job_env(tmp_path, monkeypatch)
    eng = _open_engine(tmp_path)
    fake_proc, boot_file = _setup_fake_proc(tmp_path, boot_id="boot-now")
    try:
        _seed_session(eng, sid="cc-loop", engine="claude", generation=2, pid=9101, pid_start=20)
        with eng.write("state") as tx:
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('m-loop', 'steer', 'job:oc-boom', 'cc-loop', 'go', 'now', 'steer', 100.0, 'waiting', 0)"
            )

        def refuse_loop(method: str, params: dict[str, Any]) -> Any:
            raise host_client.HostError("generation 2 already started by recovery", code="already_auto_recovered")

        client = _RecordingClient(refuse_loop)
        buf = io.StringIO()
        rc, results = oc_session_recover.run_once(
            store=eng, client=client, proc=fake_proc, boot_id_path=boot_file, env={}, out=buf
        )
        assert rc == 0
        assert client.calls == [
            ("health", {}),
            ("resume", {"execution_id": "cc-loop", "expect_generation": 2, "recovery": True}),
        ]
        assert results == [
            {
                "session": "cc-loop",
                "generation": 2,
                "status": "refused",
                "code": "already_auto_recovered",
                "desk_item": "lifecycle-unsettled:cc-loop:2:crash_loop",
            }
        ]
        assert "cc-loop g2: refused already_auto_recovered" in buf.getvalue()

        # Verify one keyed Desk notice sent to role:desk as job:oc-session-recover (§5.4 / §5.6).
        asks = eng.read("SELECT key, kind, sender, \"to\" FROM messages WHERE kind = 'notice'")
        assert len(asks) == 1
        assert dict(asks[0]) == {
            "key": "lifecycle-unsettled:cc-loop:2:crash_loop",
            "kind": "notice",
            "sender": "job:oc-session-recover",
            "to": "role:desk",
        }

        # Re-running the pass is idempotent on the keyed Desk notice (still exactly 1 notice row).
        rc2, _ = oc_session_recover.run_once(
            store=eng, client=client, proc=fake_proc, boot_id_path=boot_file, env={}, out=io.StringIO()
        )
        assert rc2 == 0
        assert eng.read("SELECT COUNT(*) AS n FROM messages WHERE kind = 'notice'")[0]["n"] == 1
    finally:
        eng.close()


def test_never_resumes_manager_closed_or_sealed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Locked ID (lifecycle §5.4): purged, act-stopped owed-only, and sealed skipped; Manager born with oc_seat.auto_resume_default('manager')==0 refused by X20 (zero role filter in oc_session_recover.py)."""
    assert oc_seat.auto_resume_default("manager", engine="claude") == 0
    assert oc_seat.auto_resume_default("manager", engine="antigravity") == 0
    assert oc_seat.auto_resume_default("worker", engine="claude") == 1

    eng = _open_engine(tmp_path)
    fake_proc, boot_file = _setup_fake_proc(tmp_path, boot_id="boot-now")
    try:
        with eng.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:PSEALED]', 'full', 'sealed')")
        # 1a. Purged session -> skipped before host RPC.
        _seed_session(eng, sid="cc-purged", engine="claude", live_state="stopped", pid=9201, pid_start=30)
        _seed_purged(eng, "cc-purged", engine="claude")
        # 1b. Act-stopped session with owed passed work only (no due mail) -> skipped before host RPC.
        _seed_session(eng, sid="cc-act-owed", engine="claude", live_state="stopped", pid=9204, pid_start=34)
        # 2. Session in sealed program -> skipped before host RPC.
        _seed_session(eng, sid="cc-sealed", engine="claude", program="[ap:PSEALED]", pid=9202, pid_start=31)
        # 3. Manager session born with auto_resume_on_mail=0 (Desk D-711) -> oc_session_recover sends the 3-field RPC
        #    (ZERO role filter in oc_session_recover.py) and core/X20 refuses auto_resume_not_enabled!
        _seed_session(
            eng,
            sid="cc-mgr",
            engine="claude",
            role="manager",
            seat="role:primary",
            holds_seat=1,
            pid=9203,
            pid_start=32,
        )
        with eng.write("supervision") as tx:
            tx.execute(
                "INSERT OR REPLACE INTO session_supervision(session, deadline_n, auto_resume_on_mail) VALUES ('cc-mgr', 0, ?)",
                (oc_seat.auto_resume_default("manager", engine="claude"),),
            )
        with eng.write("state") as tx:
            for sid in ("cc-purged", "cc-sealed", "cc-mgr"):
                tx.execute(
                    "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                    "VALUES (?, 'steer', 'job:oc-boom', ?, 'go', 'now', 'steer', 100.0, 'waiting', 0)",
                    (f"m-{sid}", sid),
                )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                "VALUES ('m-act-owed', 'steer', 'job:oc-boom', 'cc-act-owed', 'go', 'now', 'steer', 100.0, 'passed', 1, 'cc-act-owed', 1)"
            )

        # Simulate X20 checking F5 supervision auto_resume_on_mail == 1 in core.
        def x20_enforcing_client(method: str, params: dict[str, Any]) -> Any:
            row = eng.read(
                "SELECT auto_resume_on_mail FROM session_supervision WHERE session = ?",
                (params["execution_id"],),
            )[0]
            if row["auto_resume_on_mail"] != 1:
                raise host_client.HostError("auto_resume_on_mail is not 1", code="auto_resume_not_enabled")
            return {"execution_id": params["execution_id"], "generation": params["expect_generation"] + 1}

        client = _RecordingClient(x20_enforcing_client)
        buf = io.StringIO()
        rc, results = oc_session_recover.run_once(
            store=eng, client=client, proc=fake_proc, boot_id_path=boot_file, out=buf
        )
        assert rc == 0
        # Closed and sealed never reached host; Manager was refused by X20 auto_resume_not_enabled!
        assert client.calls == [
            ("health", {}),
            ("resume", {"execution_id": "cc-mgr", "expect_generation": 1, "recovery": True}),
        ]
        assert results == [{"session": "cc-mgr", "generation": 1, "status": "refused", "code": "auto_resume_not_enabled"}]
        assert eng.read("SELECT generation FROM sessions WHERE id = 'cc-mgr'")[0]["generation"] == 1
        # Confirm oc_session_recover.py recovery pass contains ZERO manager role filter
        # (X-12 installer helpers read systemd registry key row["manager"], never session role).
        import inspect

        for fn in (
            oc_session_recover.run_once,
            oc_session_recover._check_process_state,
            oc_session_recover._send_resume_rpc,
        ):
            fn_src = inspect.getsource(fn)
            assert '"manager"' not in fn_src and "'manager'" not in fn_src
            assert '"role"' not in fn_src and "'role'" not in fn_src
    finally:
        eng.close()


def test_not_known_process_held(tmp_path: Path) -> None:
    eng = _open_engine(tmp_path)
    missing_boot = tmp_path / "missing_boot_id"
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    try:
        # 1. Unreadable boot_id -> read_process answers 'not known' -> held, zero RPC.
        _seed_session(eng, sid="cc-nk-boot", engine="claude", pid=9301, pid_start=40, boot_id="boot-x")
        # 2. Missing pid witness on a stopped candidate -> held, zero RPC.
        _seed_session(
            eng, sid="cc-nk-pid", engine="claude", pid=None, pid_start=None, boot_id="boot-x", live_state="stopped"
        )
        # 3. Missing pid witness on a running row -> not a wake candidate, zero RPC.
        _seed_session(eng, sid="cc-nk-running", engine="claude", pid=None, pid_start=None, boot_id="boot-x")
        with eng.write("state") as tx:
            for sid in ("cc-nk-boot", "cc-nk-pid", "cc-nk-running"):
                tx.execute(
                    "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                    "VALUES (?, 'steer', 'job:oc-boom', ?, 'go', 'now', 'steer', 100.0, 'waiting', 0)",
                    (f"m-{sid}", sid),
                )
        client = _RecordingClient()
        buf = io.StringIO()
        rc, results = oc_session_recover.run_once(
            store=eng, client=client, proc=fake_proc, boot_id_path=missing_boot, out=buf
        )
        assert rc == 0
        assert client.calls == [("health", {})]
        assert results == [
            {"session": "cc-nk-boot", "generation": 1, "status": "held", "reason": "not known"},
            {"session": "cc-nk-pid", "generation": 1, "status": "held", "reason": "not known"},
        ]
        assert "cc-nk-boot g1: held not known" in buf.getvalue()
        assert "cc-nk-pid g1: held not known" in buf.getvalue()
    finally:
        eng.close()


def test_unit_files_hung_run_literal_and_stop_report() -> None:
    systemd_dir = Path(__file__).resolve().parent / "systemd"
    svc = (systemd_dir / "oc-session-recover.service").read_text(encoding="utf-8")
    tmr = (systemd_dir / "oc-session-recover.timer").read_text(encoding="utf-8")

    for forbidden in ("RuntimeMaxSec=", "WatchdogSec=", "/usr/bin/timeout", "ExecStart=-", "|| true"):
        assert forbidden not in svc
        assert forbidden not in tmr

    assert "Type=oneshot" in svc
    assert "User=@USER@" in svc and "Group=@USER@" in svc
    assert "Environment=HOME=@HOME@" in svc
    assert "Environment=PATH=@PATH@" in svc
    assert 'ExecStart=/bin/bash "@OC_SH@" session_recover run' in svc
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in svc
    assert re.search(r"^TimeoutStartSec=3600$", svc, re.M)
    assert re.search(r"^TimeoutStopSec=3600$", svc, re.M)
    assert "0 healthy systemd runs" in svc
    assert "[ap:ERSQ0A]" in svc
    assert "M-6065" in svc and "M-6069" in svc
    assert "D-460" in svc and "D-481" in svc and "D-504" in svc
    assert "2026-12-15" in svc

    assert "OnBootSec=60s" in tmr
    assert "OnUnitActiveSec=60s" in tmr
    assert "Persistent=false" in tmr
    assert "WantedBy=timers.target" in tmr

    # Verify config/field_ownership.toml registers job:oc-session-recover and oc-session-recover.service.
    import tomllib

    cfg = tomllib.loads((Path(__file__).resolve().parent.parent / "config" / "field_ownership.toml").read_text(encoding="utf-8"))
    actors = {row["id"]: row for row in cfg["non_session_actors"]}
    assert "job:oc-session-recover" in actors
    assert actors["job:oc-session-recover"]["unit"] == "oc-session-recover.service"
    assert set(actors["job:oc-session-recover"]["acts"]) == {"own_failure", "notice", "session_recover", "desk_escalate"}
    units = {row["unit"]: row for row in cfg["units"]}
    assert units["oc-session-recover.service"] == {
        "unit": "oc-session-recover.service",
        "owner_unit": "unit3",
        "manager": "system",
        "class": "timer_job",
        "timer": "oc-session-recover.timer",
        "halt_class": "pause",
    }


def test_program_room_error_is_loud_and_stops_before_resume(tmp_path, monkeypatch):
    eng = _open_engine(tmp_path)
    try:
        _seed_session(eng, sid="cc-private-read-failure", program="[ap:PRIVATE]")
        with eng.write("state") as tx:
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('m-priv', 'steer', 'job:oc-boom', 'cc-private-read-failure', 'go', 'now', 'steer', 100.0, 'waiting', 0)"
            )
        monkeypatch.setattr(Room, "program", lambda *args, **kwargs: {
            "ok": False, "code": "unknown_coverage", "message": "Private program read failed.",
        })
        client = _RecordingClient()
        output = io.StringIO()
        rc, results = oc_session_recover.run_once(store=eng, client=client, out=output)
        assert rc == 1 and results == [] and client.calls == [("health", {})]
        assert "unknown_coverage" in output.getvalue()
        assert "Private program read failed." in output.getvalue()
    finally:
        eng.close()


@pytest.mark.parametrize("config_text", [
    None,
    "[path\n",
    "schema = 1\n",
    'schema = 1\n[path]\nbase_posix_path = []\n',
    'schema = 1\n[path]\nbase_posix_path = [""]\n',
    'schema = 1\n[path]\nbase_posix_path = ["relative/bin"]\n',
    'schema = 1\n[path]\nbase_posix_path = "/usr/bin"\n',
])
def test_default_service_path_fails_on_missing_or_malformed_inventory(tmp_path, monkeypatch, config_text):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    if config_text is not None:
        (config / "native_surface.toml").write_text(config_text, encoding="utf-8")
    monkeypatch.setattr(oc_session_recover, "HERE", scripts)
    with pytest.raises(RuntimeError, match="native_surface.toml"):
        oc_session_recover._default_service_path("/home/private")


def test_default_service_path_uses_inventory_and_both_user_bins(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    (config / "native_surface.toml").write_text(
        'schema = 1\n[path]\nbase_posix_path = ["/usr/bin", "/bin", "/usr/bin"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(oc_session_recover, "HERE", scripts)
    assert oc_session_recover._default_service_path("/home/private") == (
        "/home/private/.local/bin:/home/private/.opencode/bin:/usr/bin:/bin"
    )


def test_install_renders_system_units_with_injected_runner(tmp_path: Path) -> None:
    seen: list[tuple[list[str], str | None]] = []

    def fake_runner(cmd: list[str], *, input: str | None = None, capture_output: bool = True, text: bool = True):
        seen.append((list(cmd), input))
        if cmd[:3] == ["sudo", "-n", "tee"] and input is not None:
            Path(cmd[3]).write_text(input, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    unit_dir = tmp_path / "systemd-system"
    unit_dir.mkdir()
    buf = io.StringIO()
    rc = oc_session_recover.install(
        dry_run=False,
        run=fake_runner,
        unit_dir=unit_dir,
        user="testuser",
        home="/home/testuser",
        out=buf,
    )
    assert rc == 0
    assert [cmd for cmd, _ in seen] == [
        ["sudo", "-n", "tee", str(unit_dir / "oc-session-recover.service")],
        ["sudo", "-n", "chmod", "0644", str(unit_dir / "oc-session-recover.service")],
        ["sudo", "-n", "tee", str(unit_dir / "oc-session-recover.timer")],
        ["sudo", "-n", "chmod", "0644", str(unit_dir / "oc-session-recover.timer")],
        ["sudo", "-n", "systemctl", "daemon-reload"],
        ["sudo", "-n", "systemctl", "enable", "--now", "oc-session-recover.timer"],
    ]
    rendered_svc = (unit_dir / "oc-session-recover.service").read_text(encoding="utf-8")
    assert "User=testuser" in rendered_svc and "Group=testuser" in rendered_svc
    assert "Environment=HOME=/home/testuser" in rendered_svc
    assert "Environment=PATH=/home/testuser/.local/bin:" in rendered_svc
    assert "@USER@" not in rendered_svc and "@HOME@" not in rendered_svc and "@PATH@" not in rendered_svc and "@OC_SH@" not in rendered_svc


def test_install_x12_registry_driven_manager_and_fail_closed_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """X-12: install derives system/user manager solely from ONE unit registry and refuses fail-closed before running."""
    # 1. Default config/field_ownership.toml declares system -> /etc/systemd/system + sudo -n systemctl.
    default_cmds = oc_session_recover.install_commands()
    assert default_cmds[0] == ["sudo", "-n", "tee", "/etc/systemd/system/oc-session-recover.service"]
    assert default_cmds[-2:] == [
        ["sudo", "-n", "systemctl", "daemon-reload"],
        ["sudo", "-n", "systemctl", "enable", "--now", "oc-session-recover.timer"],
    ]

    # 2. Synthetic user-manager registry routes default unit_dir to ~/.config/systemd/user with zero sudo -n.
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    user_reg = tmp_path / "user-registry.toml"
    user_reg.write_text(
        '[[units]]\n'
        'unit = "oc-session-recover.service"\n'
        'owner_unit = "unit3"\n'
        'manager = "user"\n'
        'class = "timer_job"\n'
        'timer = "oc-session-recover.timer"\n'
        'halt_class = "pause"\n',
        encoding="utf-8",
    )
    expected_user_dir = fake_home / ".config" / "systemd" / "user"
    calls: list[list[str]] = []
    written: dict[str, str] = {}

    def fake_runner(cmd: list[str], *, input: str | None = None, capture_output: bool = True, text: bool = True):
        calls.append(list(cmd))
        if len(cmd) >= 2 and cmd[-2] == "tee":
            assert isinstance(input, str) and input
            written[Path(cmd[-1]).name] = input
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    buf = io.StringIO()
    rc = oc_session_recover.install(
        dry_run=False,
        run=fake_runner,
        user="testuser",
        home=str(fake_home),
        out=buf,
        registry_path=user_reg,
    )
    assert rc == 0
    assert not any("sudo" in c for c in calls)
    assert calls == [
        ["mkdir", "-p", str(expected_user_dir)],
        ["tee", str(expected_user_dir / "oc-session-recover.service")],
        ["chmod", "0644", str(expected_user_dir / "oc-session-recover.service")],
        ["tee", str(expected_user_dir / "oc-session-recover.timer")],
        ["chmod", "0644", str(expected_user_dir / "oc-session-recover.timer")],
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", "oc-session-recover.timer"],
    ]
    svc_text = written["oc-session-recover.service"]
    assert re.search(r"^TimeoutStartSec=3600$", svc_text, re.M)
    assert re.search(r"^TimeoutStopSec=3600$", svc_text, re.M)
    assert "[ap:ERSQ0A]" in svc_text
    assert 'ExecStopPost=/bin/bash "' in svc_text and "engine stopped" in svc_text

    # Dry-run resolves default unit_dir from registry without raising or invoking runner.
    dry_buf = io.StringIO()
    assert oc_session_recover.install(
        dry_run=True,
        user="testuser",
        home=str(fake_home),
        out=dry_buf,
        registry_path=user_reg,
    ) == 0
    assert f"# {expected_user_dir / 'oc-session-recover.timer'}" in dry_buf.getvalue()
    assert "systemctl --user enable --now oc-session-recover.timer" in dry_buf.getvalue()

    # 3. Missing timer row refuses with ValueError BEFORE any command runs.
    other_reg = tmp_path / "other-registry.toml"
    other_reg.write_text(
        '[[units]]\n'
        'unit = "oc-other.service"\n'
        'owner_unit = "unit3"\n'
        'manager = "system"\n'
        'class = "timer_job"\n'
        'timer = "oc-other.timer"\n'
        'halt_class = "pause"\n',
        encoding="utf-8",
    )
    calls.clear()
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        oc_session_recover.install(run=fake_runner, registry_path=other_reg)
    assert calls == []

    # 4. Unreadable (missing file and corrupt TOML) registry refuses with ValueError BEFORE any command runs.
    with pytest.raises(ValueError, match="registry_unreadable"):
        oc_session_recover.install(run=fake_runner, registry_path=tmp_path / "missing-registry.toml")
    assert calls == []

    corrupt_reg = tmp_path / "corrupt-registry.toml"
    corrupt_reg.write_text("[[units]\nbroken = \n", encoding="utf-8")
    with pytest.raises(ValueError):
        oc_session_recover.install(run=fake_runner, registry_path=corrupt_reg)
    assert calls == []

    # 5. Mismatched destination unit_dir refuses BEFORE any command runs.
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        oc_session_recover.install(run=fake_runner, unit_dir=tmp_path / "systemd" / "user")
    assert calls == []
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        oc_session_recover.install(run=fake_runner, unit_dir=tmp_path / "systemd" / "system", registry_path=user_reg)
    assert calls == []

    # 6. Mismatched .timer template content (WantedBy=default.target vs registry manager=system) refuses BEFORE any command runs.
    fake_here = tmp_path / "fake_scripts"
    (fake_here / "systemd").mkdir(parents=True)
    (fake_here / "systemd" / "oc-session-recover.service").write_text(
        (Path(__file__).resolve().parent / "systemd" / "oc-session-recover.service").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (fake_here / "systemd" / "oc-session-recover.timer").write_text(
        "[Unit]\n[Timer]\nOnBootSec=60s\n[Install]\nWantedBy=default.target\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(oc_session_recover, "HERE", fake_here)
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        oc_session_recover.install(run=fake_runner, unit_dir=tmp_path / "neutral")
    assert calls == []


def test_end_to_end_three_field_host_resume_with_f5_x20_double(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end act 8 pass against real Host.connection (SO_PEERPIDFD 77) + temporary field_ownership.toml F5 X20 double."""
    eng = _open_engine(tmp_path)
    login_schema.ensure(eng)
    rec_email = "recover@example.invalid"
    rec_id = accounts.email_identity(rec_email)
    rec_scope = "acct-uuid-rec/org-uuid-rec"
    with eng.write("login") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO login_selection "
            "(engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', 'rec-login', 'default', ?, ?, 1, '2026-12-16T00:00:00Z')",
            (rec_id, rec_scope),
        )

    def _rec_auth_reader(_config_dir: str | None) -> dict[str, Any]:
        return {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "apiProvider": "firstParty",
            "email": rec_email,
            "accountId": "acct-uuid-rec",
            "subscriptionType": "max",
            "loginExpiresAt": None,
        }

    def _rec_bound_usage_reader(_config_dir: str | None, *, login_expires_at) -> dict[str, Any]:
        return {
            "ok": True,
            "auth_refused": False,
            "profile_ok": True,
            "usage_ok": True,
            "scope": rec_scope,
            "profile_email": rec_email,
            "profile_identity": rec_id,
            "usage": {"seven_day": {"utilization": 12.0}, "five_hour": {"utilization": 5.0}},
            "profile_error": None,
            "usage_error": None,
        }

    x20_seen: list[dict[str, Any]] = []
    mod_name = "_test_k2_e2e_f5"
    mod = types.ModuleType(mod_name)

    def _x20(tx: Any, *, session: str, expected_generation: int, attested_peer: str) -> None:
        x20_seen.append({"session": session, "expected_generation": expected_generation, "attested_peer": attested_peer})
        row = tx.execute(
            "SELECT auto_resume_on_mail FROM session_supervision WHERE session = ?", (session,)
        ).fetchone()
        if row is None or row["auto_resume_on_mail"] != 1:
            raise StateRefused("auto_resume_not_enabled", "auto_resume_on_mail != 1")

    mod.make_f1 = lambda ctx: {"X1": lambda tx, **kw: None}
    mod.make_f5 = lambda ctx: {"X20": _x20}
    monkeypatch.setitem(sys.modules, mod_name, mod)
    cfg = tmp_path / "k2_e2e.toml"
    cfg.write_text(
        "message_key_families = []\n\n"
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{mod_name}:make_f1"\ninterfaces = ["X1"]\nstore_modules = []\n\n'
        f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X20"]\nstore_modules = ["supervision"]\n\n'
        "[[non_session_actors]]\n"
        'id = "job:oc-session-recover"\n'
        'kind = "job"\n'
        'unit = "oc-session-recover.service"\n'
        'acts = ["own_failure", "notice", "session_recover", "desk_escalate"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    # Attest our own process via real kernel SO_PEERPIDFD (77) + fake _PROC_ROOT for peer cgroup/ns/environ.
    fake_proc = tmp_path / "attested_proc"
    (fake_proc / "self").mkdir(parents=True)
    (fake_proc / "self" / "fdinfo").symlink_to("/proc/self/fdinfo")
    pdir = fake_proc / str(os.getpid())
    (pdir / "ns").mkdir(parents=True)
    (pdir / "ns" / "cgroup").symlink_to(INIT_CGROUP_NS)
    (pdir / "cgroup").write_text("0::/system.slice/oc-session-recover.service\n", encoding="utf-8")
    (pdir / "environ").write_bytes(b"PATH=/usr/bin\x00")
    monkeypatch.setattr(identity, "_PROC_ROOT", fake_proc)

    script = tmp_path / "e2e_claude.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':{}}}), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            body = {'applied':{'model':'claude-opus-4-6','effort':'high'},'errors':[],'withheld':False,'apiProvider':'firstParty'}\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':body}}), flush=True)\n",
        encoding="utf-8",
    )

    with tempfile.TemporaryDirectory(prefix="oc-k2-e2e-") as sock_dir:
        sock_path = Path(sock_dir) / "h.sock"
        h = host_mod.Host(
            root=tmp_path / "host",
            socket_path=sock_path,
            engine_store=eng,
            auth_reader=_rec_auth_reader,
            bound_usage_reader=_rec_bound_usage_reader,
            launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
        )

        async def scenario() -> None:
            tail_task = asyncio.create_task(channels.tail_tick(h))
            server = await asyncio.start_unix_server(h.connection, path=str(sock_path))
            try:
                uid_w = str(uuid.uuid4())
                res_w = await h.launch(
                    native_uuid=uid_w,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="worker prompt",
                    role="worker",
                    auto_initialize=False,
                )
                exec_w = res_w["execution_id"]
                with eng.write("state") as tx:
                    session_writers.confirm_model(tx, session=exec_w, generation=1, model="anthropic/claude-opus-4-6")
                    tx.execute(
                        "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                        "VALUES ('e2e-due-w', 'steer', 'job:oc-boom', ?, 'go', 'now', 'steer', 100.0, 'waiting', 0)",
                        (exec_w,),
                    )
                with eng.write("supervision") as tx:
                    tx.execute(
                        "INSERT OR REPLACE INTO session_supervision(session, deadline_n, auto_resume_on_mail) VALUES (?, 0, ?)",
                        (exec_w, oc_seat.auto_resume_default("worker", engine="claude")),
                    )
                sess_w1 = h.sessions.get(uid_w)
                await h.stop_session(exec_w, 1, stop_grace_s=1.0, kill_grace_s=1.0)
                if sess_w1 is not None:
                    await asyncio.wait_for(sess_w1.drained_event.wait(), timeout=5.0)

                # Run oc_session_recover.run_once in a worker thread so the asyncio Host server serves the real Unix socket!
                buf = io.StringIO()
                rc, results = await asyncio.to_thread(
                    oc_session_recover.run_once,
                    store=eng,
                    socket_path=sock_path,
                    out=buf,
                )
                assert rc == 0
                assert results == [{"session": exec_w, "generation": 1, "status": "resumed", "new_generation": 2}]
                assert x20_seen == [{"session": exec_w, "expected_generation": 1, "attested_peer": "job:oc-session-recover"}]
                assert eng.read("SELECT generation FROM sessions WHERE id = ?", (exec_w,))[0]["generation"] == 2

                # Clean up g=2.
                sess_w2 = h.sessions.get(uid_w)
                await h.stop_session(exec_w, 2, stop_grace_s=1.0, kill_grace_s=1.0)
                if sess_w2 is not None:
                    await asyncio.wait_for(sess_w2.drained_event.wait(), timeout=5.0)
            finally:
                server.close()
                await server.wait_closed()
                tail_task.cancel()
                await asyncio.gather(tail_task, return_exceptions=True)

        try:
            asyncio.run(scenario())
        finally:
            h.close_stores()

        # Unreachable host socket exits non-zero as host_unreachable!
        fake_proc_u, boot_u = _setup_fake_proc(tmp_path, boot_id="boot-u")
        _seed_session(eng, sid="cc-unreach", engine="claude", pid=98765, pid_start=1, boot_id="boot-u")
        with eng.write("state") as tx:
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('m-unreach', 'steer', 'job:oc-boom', 'cc-unreach', 'go', 'now', 'steer', 100.0, 'waiting', 0)"
            )
        buf_u = io.StringIO()
        rc_u, res_u = oc_session_recover.run_once(
            store=eng,
            socket_path=Path(sock_dir) / "does-not-exist.sock",
            proc=fake_proc_u,
            boot_id_path=boot_u,
            out=buf_u,
        )
        assert rc_u == 1
        assert res_u[0]["status"] == "host_unreachable"
        assert "host_unreachable" in buf_u.getvalue()
        eng.close()


def test_p23_late_answers_to_displaced_conductor_route_to_seat_and_never_wake_predecessor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P23 ([ap:40QKKD] rev 8 §11): late Mail + Desk answers (and CQ-2 revision) route to recorded seat and never wake displaced predecessor."""
    import oc_ask
    import oc_client
    from engine.desk import Desk
    from engine.msg.store import Mail
    from engine.msg.worker import pass_one
    from engine.state import VALID_EXTENSION_INTERFACES, cutover, seat_write_modules

    eng = EngineStore.open(tmp_path / "p23-recover.sqlite3", create=True)
    exts = identity.load_extension_fillers()
    required_schemas = {"state", "desk", "purge", "supervision", "operations"}
    for iface in VALID_EXTENSION_INTERFACES:
        for piece, _hook in exts.hooks_for(iface):
            required_schemas.update(exts.store_modules_for(piece, iface))
    for schema_name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        if schema_name in required_schemas:
            ensure_fn(eng)

    fake_proc, boot_file = _setup_fake_proc(tmp_path, boot_id="boot-now", live_pids={7202: 202})
    try:
        with eng.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, title, lifecycle, excluded_families) VALUES ('[ap:P23PRG]', 'full', 'P23', 'open', '[]')")
        _seed_session(eng, sid="ses-primary", engine="opencode", role="manager", seat="role:primary", holds_seat=1, pid=None, pid_start=None, boot_id=None)
        _seed_session(eng, sid="ses-desk", engine="opencode", role="desk", seat="role:desk", holds_seat=1, pid=None, pid_start=None, boot_id=None)
        _seed_session(eng, sid="cc-c1", engine="claude", role="conductor", program="[ap:P23PRG]", pid=7201, pid_start=201, boot_id="boot-now")
        _seed_session(eng, sid="cc-c2", engine="claude", role="conductor", program="[ap:P23PRG]", pid=7202, pid_start=202, boot_id="boot-now")
        with eng.write("state") as tx:
            tx.execute("UPDATE sessions SET seat_number = 1 WHERE id IN ('ses-primary', 'ses-desk')")

        with eng.write(seat_write_modules()) as tx:
            r1 = session_writers.seat(
                tx,
                seat="program:[ap:P23PRG]",
                session="cc-c1",
                expect_holder=None,
                number=1,
                first_input={"key": "p23:c1:m1", "kind": "steer", "sender": "ses-primary", "body": "boot c1", "delivery": "steer"},
                caller="ses-primary",
                env={"OPENCODE_SESSION_ID": "ses-primary"},
                now=100.0,
            )
        with eng.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'cc-c1', passed_seq = 1, passed_at = 101.0 WHERE id = ?",
                (r1["seat_input"],),
            )
            tx.execute("UPDATE sessions SET covered_seq = 1 WHERE id = 'cc-c1'")

        c1_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-c1",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "cc-c1",
        }
        mail = Mail(eng, clock=lambda: 110.0)
        ask1, _ = mail.send(kind="ask", body="Question for Manager", key="p23:ask1", to="role:primary", env=c1_env)
        ask2, _ = mail.send(kind="ask", body="Question for Desk", key="p23:ask2", to="role:desk", env=c1_env)
        with eng.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'ses-desk', passed_seq = 1, passed_at = 111.0 WHERE id = ?",
                (ask2["id"],),
            )

        # Hand off program:[ap:P23PRG] from cc-c1 to cc-c2 (cc-c1 is now stopped/displaced, cc-c2 alive).
        with eng.write(seat_write_modules()) as tx:
            r2 = session_writers.seat(
                tx,
                seat="program:[ap:P23PRG]",
                session="cc-c2",
                expect_holder="cc-c1",
                first_input={"key": "p23:c2:m1", "kind": "steer", "sender": "ses-primary", "body": "boot c2", "delivery": "steer"},
                caller="ses-primary",
                env={"OPENCODE_SESSION_ID": "ses-primary"},
                handoff_close_outgoing=True,
                now=120.0,
            )
        with eng.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'cc-c2', passed_seq = 1, passed_at = 121.0 WHERE id = ?",
                (r2["seat_input"],),
            )

        # Manager answers ask1 via Mail.send(kind='answer').
        ans1, created1 = mail.send(
            kind="answer", reply_to=ask1["id"], body="Manager answer", env={"OPENCODE_SESSION_ID": "ses-primary"}
        )
        assert created1 is True
        assert ans1["to"] == "program:[ap:P23PRG]"
        assert ans1["key"] == f"answer:{ask1['id']}"

        # Desk answers ask2 via Desk.commit_ruling(..., deliver='answer') plus a CQ-2 revision.
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "ses-desk-run-p23"})
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))
        desk = Desk(eng, ensure_schema=False)
        desk.set_mode("default", bar=[1, 2], grill_mode="auto", caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"}, now_ms=100_000)
        run_info = desk.start_run(
            "ses-desk",
            [ask2["id"]],
            run_id="DK-20261221-002301",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env={"OPENCODE_SESSION_ID": "ses-desk"},
            catalog={"models": {"openai/gpt-6-sol": {"family": "openai"}}, "rules": {}},
            now=125.0,
        )
        w_sid = run_info["desk_session"]
        ruling_doc = {
            "item": f"M-{ask2['id']}",
            "outcome": "decided",
            "title": "P23 Desk ruling",
            "question": "Question for Desk",
            "waiting": {"what": "conductor", "critical": False},
            "gate1": {"hard_to_reverse": False, "surprising_without_context": False, "real_tradeoff": False, "why": "routine"},
            "undoable": True,
            "ruling": "Initial Desk answer",
            "program": "[ap:P23PRG]",
            "root_message_id": ask2["id"],
            "notes": [{"n": 1, "basis": "fact", "load_bearing": True, "q": "q", "a": "a", "pointer": "p"}],
        }
        ruling1, ans2, _ = desk.commit_ruling(
            "DK-20261221-002301", ask2["id"], ruling_doc, deliver="answer", caller=w_sid, env={"OPENCODE_SESSION_ID": w_sid}, now=130.0
        )
        assert ans2 is not None and ans2["to"] == "program:[ap:P23PRG]"
        assert ans2["key"] == f"answer:{ask2['id']}"

        # CQ-2 revision runs through finish_run -> relay_from_primary -> new Desk run (revises=ruling1["id"]).
        desk.finish_run("DK-20261221-002301", caller=w_sid, env={"OPENCODE_SESSION_ID": w_sid}, now=131.0)
        rel_rev = desk.relay_from_primary(
            [ask2["id"]],
            key="p23-rev-relay",
            revises=ruling1["id"],
            caller="ses-primary",
            env={"OPENCODE_SESSION_ID": "ses-primary"},
            now=132.0,
        )
        with eng.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses-desk', passed_seq=2, passed_at=132.5 WHERE id=?",
                (rel_rev["relay_message_id"],),
            )
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "ses-desk-run-p23-rev"})
        run_info2 = desk.start_run(
            "ses-desk",
            [rel_rev["relay_message_id"]],
            run_id="DK-20261221-002301B",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env={"OPENCODE_SESSION_ID": "ses-desk"},
            catalog={"models": {"openai/gpt-6-sol": {"family": "openai"}}, "rules": {}},
            now=133.0,
        )
        w_sid2 = run_info2["desk_session"]
        ruling_doc_rev = dict(ruling_doc, ruling="Revised Desk answer")
        _ruling2, ans2_rev, _ = desk.commit_ruling(
            "DK-20261221-002301B", ask2["id"], ruling_doc_rev, deliver="answer", revises=ruling1["id"],
            caller=w_sid2, env={"OPENCODE_SESSION_ID": w_sid2}, now=135.0,
        )
        assert ans2_rev is not None and ans2_rev["to"] == "program:[ap:P23PRG]"
        assert ans2_rev["supersedes"] == ans2["id"]

        # Room.active_answer_for and oc_ask.observe_answer resolve both normally.
        room = Room.over(eng)
        assert room.active_answer_for(ask1["id"])["data"]["id"] == ans1["id"]
        assert room.active_answer_for(ask2["id"])["data"]["id"] == ans2_rev["id"]
        out_lines: list[str] = []
        rc_obs1, obs1 = oc_ask.observe_answer(room, ask1["id"], 5.0, out=out_lines.append, sleep=lambda _s: None)
        rc_obs2, obs2 = oc_ask.observe_answer(room, ask2["id"], 5.0, out=out_lines.append, sleep=lambda _s: None)
        assert rc_obs1 == 0 and obs1["id"] == ans1["id"]
        assert rc_obs2 == 0 and obs2["id"] == ans2_rev["id"]

        # oc_session_recover.run_once excludes cc-c1 and emits ZERO resume RPCs for cc-c1.
        assert "cc-c1" not in {item["id"] for item in room.wake_candidates()["items"]}
        client = _RecordingClient()
        rc, results = oc_session_recover.run_once(
            store=eng, client=client, proc=fake_proc, boot_id_path=boot_file, out=io.StringIO()
        )
        assert rc == 0
        assert client.calls == [("health", {})]
        assert results == []

        # Mail delivers ans1 and ans2_rev directly to current Conductor cc-c2.
        for mid in (ans1["id"], ans2_rev["id"]):
            res = pass_one(
                eng,
                mid,
                halt_lock_path=tmp_path / "no-halt.lock",
                host_send=lambda *_a, **_kw: {"status": "written"},
                read_proc=lambda pid, start, boot: "alive" if (pid == 7202 and start == 202) else "gone",
                capture_self_witness=lambda _c: {"pid": 777, "pid_start": 77, "boot_id": "boot-now"},
                catalog={"models": {"anthropic/claude-opus-4-6": {"family": "claude"}}, "rules": {}},
                clock=lambda: 140.0,
            )
            assert res["outcome"] == "passed", res
            assert room.message(mid)["data"]["passed_to"] == "cc-c2"
    finally:
        eng.close()
