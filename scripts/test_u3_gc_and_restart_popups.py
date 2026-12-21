"""Unit 3 pre-C7 GC closure and terminal restart pop-up tests (private tmp_path only, zero live touches).

Covers:
1. Stream-native & stream-epochs production retention wiring in ``scripts/oc_engine_retention.py``
   and ``scripts/systemd/oc-engine-retention.service`` (Design §3.9.7 lines 13-14):
   - Fail-closed ``RetentionConfigError`` when keys are absent/invalid (zero code default, zero env override).
   - Happy-path pruning of both ``stream-epochs/`` and ``stream-native/`` with pruned/kept counts reported.
   - Attested actor refusal when invoked outside ``job:oc-engine-retention``.
2. OpenCode native log offline rotation in ``scripts/opencode_server.py`` (Design §3.9.7 line 20):
   - Rotates ``opencode.log`` -> ``opencode.log.1`` (keeping 1 prior log) ONLY while stopped,
     never while running, never by ``st_mtime``, no-op when absent or 0-byte, and reports outcome.
   - Planned stops (warm, guarded, compact-store) and stopped C7 restarts run rotation strictly while stopped.
3. Terminal-outcome topmost Windows pop-ups in ``scripts/opencode_server.py`` and
   ``scripts/claude_headless/restart.py`` / ``scripts/oc_claude_restart.py``:
   - Non-blocking ``powershell.exe`` ``WScript.Shell.Popup`` (0x1000 + 0x40), quote escaping, OSError resilience.
   - Strict no-op under ``OC_TEST_ISOLATION=1`` / ``PYTEST_CURRENT_TEST``.
   - Terminal outcome dispatch (DONE, DONE NO WORKFLOWY, NOT RUN, TIMED OUT, FAILED) and zero pop-ups on
     read-only / noop / utility modes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(REPO_ROOT / "scripts"), str(REPO_ROOT / "proxy")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import oc_claude_restart  # noqa: E402
import oc_engine_retention  # noqa: E402
import oc_payload_proxy as proxy  # noqa: E402
import opencode_server as server  # noqa: E402
import service_env as service_env_module  # noqa: E402
import stream_observation as obs  # noqa: E402
from claude_headless import restart as claude_restart  # noqa: E402
from claude_headless import restart_record  # noqa: E402
from claude_headless.store import Store as HostStore  # noqa: E402
from engine import identity  # noqa: E402
from engine.operations import schema as ops_schema  # noqa: E402
from engine.proxy import schema as proxy_schema  # noqa: E402
from engine.proxy.store import ProxyStore  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.refusals.store import record_refusal  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402

EMPTY_BUILD = service_env_module.Built(
    env={},
    record={
        "service": "opencode",
        "inventory": "fixture",
        "manager": [],
        "starter": [],
        "built": ["PATH"],
        "set": [],
        "fallback": False,
        "path_skipped": [],
    },
)


def _make_attested_cgroup(tmp_path: Path, unit_name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ns_link = tmp_path / f"ns_{unit_name}"
    if not ns_link.exists() and not ns_link.is_symlink():
        os.symlink(identity.INIT_CGROUP_NS, ns_link)
    cg_file = tmp_path / f"cg_{unit_name}"
    cg_file.write_text(f"0::/system.slice/{unit_name}\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg_file)


def _seed_engine_store(tmp_path: Path) -> Store:
    db_path = tmp_path / "engine.sqlite3"
    store = Store.open(db_path, create=True)
    state_schema.ensure(store)
    proxy_schema.ensure(store)
    refusals_schema.ensure(store)
    ops_schema.ensure(store)
    return store


def _write_supervisor(state_dir: Path, invocation_id: str, workers: list[dict[str, Any]]) -> None:
    proxy.write_supervisor_record(
        state_dir,
        {
            "schema": 1,
            "invocation_id": invocation_id,
            "reload_seq": 0,
            "last_reload": None,
            "reloads": {},
            "workers": workers,
        },
    )


def _write_epoch_snapshot(
    state_dir: Path,
    epoch: str,
    *,
    created_at: str,
    pid: int,
    final: bool = True,
    streams: list[dict[str, Any]] | None = None,
) -> Path:
    epoch_dir = state_dir / "stream-epochs"
    epoch_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "schema": 2,
        "persistence": 3,
        "source": "proxy",
        "proxy_epoch": epoch,
        "created_at": created_at,
        "writer": {
            "pid": pid,
            "pid_start": 1000,
            "boot_id": "boot-u3",
            "witness": {"pid": pid, "pid_start": 1000, "boot_id": "boot-u3"},
            "state": "retired" if final else "observing",
        },
        "final": final,
        "streams": streams or [],
        "resolutions": [],
        "acknowledgements": [],
        "native_checkpoint": {"version": 3, "files": [], "events": [], "needs": [], "generations": []},
    }
    path = epoch_dir / f"{epoch}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_native_folder(
    native_root: Path,
    native_epoch: str,
    *,
    owner: dict[str, Any] | None,
) -> Path:
    folder = native_root / native_epoch
    folder.mkdir(parents=True, exist_ok=True)
    if owner is not None:
        (folder / "owner.json").write_text(json.dumps(owner) + "\n", encoding="utf-8")
    (folder / "gen-1.jsonl").write_text('{"schema":2,"type":"observation.generation.started"}\n', encoding="utf-8")
    return folder


# ==============================================================================
# Item 1: Stream-native & stream-epochs production retention wiring
# ==============================================================================


def test_engine_retention_stream_stores_fail_closed_zero_default_zero_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Missing stream_*_keep_closed keys fail closed with exit 4 (zero default/env) while engine steps still run."""
    _make_attested_cgroup(tmp_path, "oc-engine-retention.service", monkeypatch)
    monkeypatch.setenv("STREAM_EPOCHS_KEEP_CLOSED", "9")
    monkeypatch.setenv("STREAM_NATIVE_KEEP_CLOSED", "9")

    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(
        json.dumps({"message_body_retention_days": 7, "proxy_exchange_retention_days": 14}),
        encoding="utf-8",
    )
    state_dir = tmp_path / "proxy-state"
    native_root = tmp_path / "stream-native"
    _write_supervisor(state_dir, "inv-1", workers=[])
    p_epoch = _write_epoch_snapshot(state_dir, "e-old", created_at="2026-12-10T00:00:00Z", pid=501)
    f_native = _write_native_folder(
        native_root,
        "ne-old",
        owner={"schema": 1, "native_epoch": "ne-old", "pid": 502, "pid_start": 1000, "boot_id": "boot-u3", "created_at": "2026-12-10T00:00:00Z"},
    )

    now = 1_800_000_000.0
    very_old = now - 40 * 86400.0
    store = _seed_engine_store(tmp_path)
    try:
        ProxyStore.record_forwarded(store, exchange_id="px:old", route="openai", forwarded_at=very_old)
        record_refusal(store, act="start", code="old", at=very_old)

        rc = oc_engine_retention.main(
            [
                "--config", str(cfg),
                "--include-stream-stores",
                "--stream-state-dir", str(state_dir),
                "--stream-native-root", str(native_root),
                "--json",
            ],
            store=store,
            env={},
            now=now,
            stream_invocation_id="inv-1",
            stream_process_reader=lambda _p, _s, _b: "gone",
        )
        assert rc == oc_engine_retention.EXIT_REFUSED
        captured = capsys.readouterr()
        payload = json.loads(captured.out)
        assert payload["ok"] is False
        assert payload["steps"]["message_bodies"]["ok"] is True
        assert payload["steps"]["proxy_exchanges"]["ok"] is True and payload["steps"]["proxy_exchanges"]["deleted"] == 1
        assert payload["steps"]["refusals_events"]["ok"] is True and payload["steps"]["refusals_events"]["deleted"] == 1
        assert payload["steps"]["stream_epochs"]["ok"] is False
        assert payload["steps"]["stream_epochs"]["code"] == "config_key_missing"
        assert payload["steps"]["stream_native"]["ok"] is False
        assert payload["steps"]["stream_native"]["code"] == "config_key_missing"
        assert "REFUSED: stream_epochs: config_key_missing:" in captured.err
        assert "REFUSED: stream_native: config_key_missing:" in captured.err
        # Nothing deleted from either stream store when unconfigured.
        assert p_epoch.exists()
        assert f_native.exists()
    finally:
        store.close()


def test_engine_retention_prunes_both_stream_stores_and_reports_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """oc_engine_retention prunes closed stream-epochs/ and stream-native/ by created_at (never mtime) and reports counts."""
    _make_attested_cgroup(tmp_path, "oc-engine-retention.service", monkeypatch)
    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(
        json.dumps(
            {
                "message_body_retention_days": 7,
                "proxy_exchange_retention_days": 14,
                "stream_epochs_keep_closed": 1,
                "stream_native_keep_closed": 1,
            }
        ),
        encoding="utf-8",
    )
    state_dir = tmp_path / "proxy-state"
    native_root = tmp_path / "stream-native"
    _write_supervisor(
        state_dir,
        "inv-live",
        workers=[
            {
                "epoch": "e-live",
                "witness": {"pid": 100, "pid_start": 1000, "boot_id": "boot-u3"},
                "state": "accepting",
            }
        ],
    )
    p_live = _write_epoch_snapshot(
        state_dir,
        "e-live",
        created_at="2026-12-15T00:00:00Z",
        pid=100,
        final=False,
        streams=[{"exchange_id": "e-live:1", "proxy_attempt": 1, "native_epoch": "ne-ref", "unresolved": True}],
    )
    p_old = _write_epoch_snapshot(state_dir, "e-closed-old", created_at="2026-12-10T00:00:00Z", pid=201)
    p_mid = _write_epoch_snapshot(state_dir, "e-closed-mid", created_at="2026-12-11T00:00:00Z", pid=202)
    p_new = _write_epoch_snapshot(state_dir, "e-closed-new", created_at="2026-12-12T00:00:00Z", pid=203)
    os.utime(p_old, (2_000_000_000, 2_000_000_000))
    os.utime(p_new, (1_500_000_000, 1_500_000_000))

    f_ref = _write_native_folder(
        native_root,
        "ne-ref",
        owner={"schema": 1, "native_epoch": "ne-ref", "pid": 300, "pid_start": 1000, "boot_id": "boot-u3", "created_at": "2026-12-09T00:00:00Z"},
    )
    f_missing = _write_native_folder(native_root, "ne-no-owner", owner=None)
    f_old = _write_native_folder(
        native_root,
        "ne-closed-old",
        owner={"schema": 1, "native_epoch": "ne-closed-old", "pid": 301, "pid_start": 1000, "boot_id": "boot-u3", "created_at": "2026-12-10T00:00:00Z"},
    )
    f_mid = _write_native_folder(
        native_root,
        "ne-closed-mid",
        owner={"schema": 1, "native_epoch": "ne-closed-mid", "pid": 302, "pid_start": 1000, "boot_id": "boot-u3", "created_at": "2026-12-11T00:00:00Z"},
    )
    f_new = _write_native_folder(
        native_root,
        "ne-closed-new",
        owner={"schema": 1, "native_epoch": "ne-closed-new", "pid": 303, "pid_start": 1000, "boot_id": "boot-u3", "created_at": "2026-12-12T00:00:00Z"},
    )
    os.utime(f_old, (2_000_000_000, 2_000_000_000))
    os.utime(f_new, (1_500_000_000, 1_500_000_000))

    proc_states = {100: "alive", 201: "gone", 202: "gone", 203: "gone", 300: "gone", 301: "gone", 302: "gone", 303: "gone"}
    store = _seed_engine_store(tmp_path)
    try:
        rc = oc_engine_retention.main(
            [
                "--config", str(cfg),
                "--include-stream-stores",
                "--stream-state-dir", str(state_dir),
                "--stream-native-root", str(native_root),
                "--json",
            ],
            store=store,
            env={},
            now=1_800_000_000.0,
            stream_invocation_id="inv-live",
            stream_process_reader=lambda pid, _s, _b: proc_states[pid],
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        se = out["steps"]["stream_epochs"]
        sn = out["steps"]["stream_native"]
        assert se["status"] == "ok" and se["keep_closed"] == 1 and se["deleted"] == 2 and se["kept_closed"] == 1
        assert set(se["deleted_epochs"]) == {"e-closed-old", "e-closed-mid"}
        assert sn["status"] == "ok" and sn["keep_closed"] == 1 and sn["deleted"] == 2 and sn["kept_closed"] == 1
        assert sn["kept_referenced"] == 1 and sn["held_missing_owner"] == 1
        assert set(sn["deleted_epochs"]) == {"ne-closed-old", "ne-closed-mid"}
        assert not p_old.exists() and not p_mid.exists() and p_new.exists() and p_live.exists()
        assert not f_old.exists() and not f_mid.exists() and f_new.exists() and f_ref.exists() and f_missing.exists()

        # Human-readable text output also reports both stream steps with counts.
        rc_text = oc_engine_retention.main(
            [
                "--config", str(cfg),
                "--include-stream-stores",
                "--stream-state-dir", str(state_dir),
                "--stream-native-root", str(native_root),
            ],
            store=store,
            env={},
            now=1_800_000_000.0,
            stream_invocation_id="inv-live",
            stream_process_reader=lambda pid, _s, _b: proc_states[pid],
        )
        assert rc_text == 0
        text_out = capsys.readouterr().out
        assert "stream_epochs: ok · keep_closed=1 deleted=0" in text_out
        assert "stream_native: ok · keep_closed=1 deleted=0" in text_out
        assert "held_missing_owner=1" in text_out
    finally:
        store.close()


def test_engine_retention_stream_stores_refuse_wrong_actor_and_unit_wires_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Wrong systemd unit cgroup refuses stream retention steps without touching disk, and service template wires --include-stream-stores."""
    _make_attested_cgroup(tmp_path, "oc-engine-daily.service", monkeypatch)
    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(
        json.dumps(
            {
                "message_body_retention_days": 7,
                "proxy_exchange_retention_days": 14,
                "stream_epochs_keep_closed": 0,
                "stream_native_keep_closed": 0,
            }
        ),
        encoding="utf-8",
    )
    state_dir = tmp_path / "proxy-state"
    native_root = tmp_path / "stream-native"
    _write_supervisor(state_dir, "inv-1", workers=[])
    p_epoch = _write_epoch_snapshot(state_dir, "e-1", created_at="2026-12-10T00:00:00Z", pid=201)
    f_native = _write_native_folder(
        native_root,
        "ne-1",
        owner={"schema": 1, "native_epoch": "ne-1", "pid": 202, "pid_start": 1000, "boot_id": "boot-u3", "created_at": "2026-12-10T00:00:00Z"},
    )
    store = _seed_engine_store(tmp_path)
    try:
        rc = oc_engine_retention.main(
            [
                "--config", str(cfg),
                "--include-stream-stores",
                "--stream-state-dir", str(state_dir),
                "--stream-native-root", str(native_root),
                "--json",
            ],
            store=store,
            env={},
            now=1_800_000_000.0,
            stream_invocation_id="inv-1",
            stream_process_reader=lambda _p, _s, _b: "gone",
        )
        assert rc == oc_engine_retention.EXIT_REFUSED
        out = json.loads(capsys.readouterr().out)
        assert out["steps"]["stream_epochs"]["ok"] is False and out["steps"]["stream_epochs"]["code"] == "no_authority"
        assert out["steps"]["stream_native"]["ok"] is False and out["steps"]["stream_native"]["code"] == "no_authority"
        assert p_epoch.exists() and f_native.exists()
    finally:
        store.close()

    svc = (REPO_ROOT / "scripts" / "systemd" / "oc-engine-retention.service").read_text(encoding="utf-8")
    assert 'ExecStart=/bin/bash "@OC_SH@" engine_retention --include-stream-stores' in svc
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in svc
    assert "ConditionPathExists=!/var/lib/oc-tripwire/halt.lock" in svc


# ==============================================================================
# Item 2: OpenCode native log offline rotation (only while stopped)
# ==============================================================================


def test_rotate_stopped_opencode_log_keeps_one_prior_and_handles_absent_and_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Offline log rotation moves opencode.log -> opencode.log.1 keeping 1 prior log, no-op when absent or 0-byte."""
    monkeypatch.setattr(server, "HOME", tmp_path)
    log_dir = tmp_path / ".local/share/opencode/log"
    current = log_dir / "opencode.log"
    prior = log_dir / "opencode.log.1"

    # Absent log -> clean no-op.
    res_absent = server.maintain_stopped_store({"snapshots": True})
    assert res_absent["log_rotation"]["rotated"] is False
    assert res_absent["log_rotation"]["reason"] == "absent"
    assert not prior.exists()

    # First rotation: opencode.log -> opencode.log.1 and reports outcome on stdout.
    log_dir.mkdir(parents=True, exist_ok=True)
    current.write_text("first run log payload\n", encoding="utf-8")
    other = log_dir / "other.txt"
    other.write_text("untouched\n", encoding="utf-8")
    os.utime(current, (2_000_000_000, 2_000_000_000))  # mtime irrelevant

    res_first = server.maintain_stopped_store({"snapshots": True})
    assert res_first["log_rotation"]["rotated"] is True
    assert not current.exists()
    assert prior.read_text(encoding="utf-8") == "first run log payload\n"
    assert other.read_text(encoding="utf-8") == "untouched\n"
    assert "OpenCode offline log rotation: opencode.log → opencode.log.1" in capsys.readouterr().out

    # Empty (0-byte) current log -> no-op, preserving existing non-empty opencode.log.1!
    current.write_bytes(b"")
    res_empty = server.maintain_stopped_store({"snapshots": True})
    assert res_empty["log_rotation"]["rotated"] is False
    assert res_empty["log_rotation"]["reason"] == "empty"
    assert prior.read_text(encoding="utf-8") == "first run log payload\n"

    # Second rotation: replaces opencode.log.1 so exactly 1 prior log is kept (no .2 created).
    current.write_text("second run log payload\n", encoding="utf-8")
    res_second = server.maintain_stopped_store({"snapshots": True})
    assert res_second["log_rotation"]["rotated"] is True
    assert not current.exists()
    assert prior.read_text(encoding="utf-8") == "second run log payload\n"
    assert not (log_dir / "opencode.log.2").exists()


def test_replace_service_rotates_log_only_after_verified_stop_and_on_cold_c7_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """replace_service stops running OpenCode BEFORE rotating opencode.log (both warm=False/True) and rotates when already stopped (C7)."""
    monkeypatch.setattr(server, "HOME", tmp_path)
    monkeypatch.setattr(server, "service_built", lambda: EMPTY_BUILD)
    monkeypatch.setattr(server, "restart_proxy", lambda _cfg: None)
    monkeypatch.setattr(server, "request_pty_handoff", lambda _pid: (None, "fixture"))
    monkeypatch.setattr(server, "running_shell_jobs", lambda: set())
    monkeypatch.setattr(server, "ensure_service_settings", lambda: None)
    monkeypatch.setattr(server, "service_pid", lambda: 900)
    monkeypatch.setattr(server, "_install_opencode_unit", lambda: None)
    group = "/engine-room.slice/oc-opencode.service"
    monkeypatch.setattr(server.oc_engine, "unit_state", lambda *_a, **_kw: {
        "ok": True, "active_state": "active", "main_pid": 900, "result": "success",
        "control_group": group, "exec_main_status": None,
    })
    monkeypatch.setattr(server.memory_cap_exec, "cgroup", lambda _pid: group)
    unit_start = ["sudo", "-n", "systemctl", "start", "oc-opencode.service"]

    log_dir = tmp_path / ".local/share/opencode/log"
    log_dir.mkdir(parents=True)
    current = log_dir / "opencode.log"
    prior = log_dir / "opencode.log.1"

    # Planned restart while running (warm=False, no handoff, no compact_store):
    # presence of opencode.log forces stop_service_warm BEFORE rotation and the unit start AFTER.
    orig_maintain = server.maintain_stopped_store
    for warm in (False, True):
        current.write_text(f"payload warm={warm}\n", encoding="utf-8")
        events: list[str] = []
        monkeypatch.setattr(
            server,
            "stop_service_warm",
            lambda _pid, _label: (assert_log_not_rotated(current), events.append("stop")),
        )

        def _track_maintain(cfg: dict, **kw: Any) -> dict[str, Any]:
            assert "stop" in events, "log rotation ran before OpenCode stopped!"
            events.append("maintain")
            return orig_maintain(cfg, **kw)

        monkeypatch.setattr(server, "maintain_stopped_store", _track_maintain)

        def _fake_run(argv: list[str], **_kw: Any) -> Mock:
            assert argv == unit_start, f"expected unit start after offline rotation, got {argv}"
            assert not current.exists() and prior.is_file()
            events.append("start")
            return Mock(returncode=0, stdout="ok", stderr="")

        monkeypatch.setattr(server.subprocess, "run", _fake_run)
        new_pid, _ = server.replace_service(123, warm=warm, cfg={}, compact_store=False)
        assert new_pid == 900
        assert events == ["stop", "maintain", "start"]
        assert prior.read_text(encoding="utf-8") == f"payload warm={warm}\n"

    # Already-stopped OpenCode (old_pid=None, e.g. C7 stop -> restart_oc_server.sh):
    # rotates offline BEFORE the unit start without calling stop_service_warm.
    current.write_text("pre-c7 log bytes\n", encoding="utf-8")
    events_cold: list[str] = []
    monkeypatch.setattr(
        server,
        "stop_service_warm",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("no stop when already stopped")),
    )
    monkeypatch.setattr(server, "maintain_stopped_store", orig_maintain)

    def _cold_run(argv: list[str], **_kw: Any) -> Mock:
        assert argv == unit_start
        assert not current.exists() and prior.read_text(encoding="utf-8") == "pre-c7 log bytes\n"
        events_cold.append("start")
        return Mock(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(server.subprocess, "run", _cold_run)
    new_pid, _ = server.replace_service(None, warm=False, cfg={}, compact_store=False)
    assert new_pid == 900 and events_cold == ["start"]


def assert_log_not_rotated(current: Path) -> None:
    assert current.is_file(), "opencode.log must still exist until OpenCode is stopped!"


# ==============================================================================
# Item 3: Non-blocking topmost Windows pop-ups on terminal restart outcomes
# ==============================================================================


@pytest.mark.parametrize("mod", [server, claude_restart])
def test_show_restart_popup_isolated_in_tests_and_non_blocking_when_enabled(mod: Any) -> None:
    """Popup helper is a strict no-op under OC_TEST_ISOLATION=1 or pytest, and builds non-blocking PowerShell Popup otherwise."""
    def _fail_popen(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("subprocess.Popen must never run under test isolation!")

    assert mod.show_restart_popup("Title", "Body", env={"OC_TEST_ISOLATION": "1"}, popen=_fail_popen) is False
    assert mod.show_restart_popup("Title", "Body", env={"PYTEST_CURRENT_TEST": "x"}, popen=_fail_popen) is False
    # Ambient pytest env also blocks automatically.
    assert mod.show_restart_popup("Title", "Body", popen=_fail_popen) is False

    calls: list[tuple[list[str], dict[str, Any]]] = []

    def _rec_popen(argv: list[str], **kw: Any) -> object:
        calls.append((list(argv), dict(kw)))
        return object()

    assert mod.show_restart_popup("OpenCode's restart: DONE", "It's ready\nline 2", env={}, popen=_rec_popen) is True
    assert len(calls) == 1
    argv, kw = calls[0]
    assert argv[0].lower().endswith("powershell.exe")
    assert argv[1:5] == ["-NoProfile", "-WindowStyle", "Hidden", "-Command"]
    assert "WScript.Shell" in argv[5] and "0x1000 + 0x40" in argv[5]
    assert "OpenCode''s restart: DONE" in argv[5]
    assert "It''s ready\nline 2" in argv[5]
    assert kw["start_new_session"] is True
    assert kw["stdin"] == subprocess.DEVNULL
    assert kw["stdout"] == subprocess.DEVNULL
    assert kw["stderr"] == subprocess.DEVNULL

    # Missing powershell.exe (OSError) degrades gracefully without raising.
    def _enoent(*_a: Any, **_kw: Any) -> Any:
        raise FileNotFoundError("powershell.exe not found")

    assert mod.show_restart_popup("Title", "Body", env={}, popen=_enoent) is False


def test_opencode_drain_ready_and_cli_terminal_popups(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenCode restart fires exactly one pop-up on terminal outcomes and zero pop-ups on noop/read-only/check/activate."""
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-pop-1\n", encoding="utf-8")
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()

    store = _seed_engine_store(tmp_path)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, covered_seq, started_at, close_on_done) "
                "VALUES ('cc-primary', 'claude', 'manager', 'role:primary', 430, 1, 0, 90.0, 0)"
            )
        # 1. drain_ready noop -> 0 pop-ups.
        popups: list[tuple[str, str]] = []
        res_noop = server.drain_ready_opencode_restarts(
            invocation_id="inv-noop",
            store=store,
            boot_id_path=boot_file,
            proc_root=fake_proc,
            now=100.0,
            notifier=lambda t, b: popups.append((t, b)),
        )
        assert res_noop["status"] == "noop" and popups == []

        def _seed_ready(req_id: str) -> None:
            with store.write("operations") as tx:
                tx.execute(
                    "INSERT INTO opencode_restart_requests (id, requested_by, requested_at, admission_state) "
                    "VALUES (?, 'cc-primary', 100.0, 'ready')",
                    (req_id,),
                )

        # 2. completed ok -> DONE
        _seed_ready("rq-ok")
        popups.clear()
        r_ok = server.drain_ready_opencode_restarts(
            invocation_id="inv-ok",
            store=store,
            boot_id_path=boot_file,
            proc_root=fake_proc,
            now=101.0,
            restart_runner=lambda: {"exit_code": 0, "receipt": {"outcome": "ok"}},
            notifier=lambda t, b: popups.append((t, b)),
        )
        assert r_ok["status"] == "completed"
        assert len(popups) == 1 and popups[0][0] == "OpenCode restart: DONE"
        assert "inv-ok" in popups[0][1]

        # 3. completed degraded (no Workflowy MCP) -> DONE, NO WORKFLOWY
        _seed_ready("rq-deg")
        popups.clear()
        r_deg = server.drain_ready_opencode_restarts(
            invocation_id="inv-deg",
            store=store,
            boot_id_path=boot_file,
            proc_root=fake_proc,
            now=102.0,
            restart_runner=lambda: {"exit_code": 0, "receipt": {"outcome": "degraded"}},
            notifier=lambda t, b: popups.append((t, b)),
        )
        assert r_deg["status"] == "completed"
        assert len(popups) == 1 and popups[0][0] == "OpenCode restart: DONE, NO WORKFLOWY"

        # 4. lock held -> NOT RUN
        _seed_ready("rq-lock")
        popups.clear()
        r_lock = server.drain_ready_opencode_restarts(
            invocation_id="inv-lock",
            store=store,
            boot_id_path=boot_file,
            proc_root=fake_proc,
            now=103.0,
            restart_runner=lambda: (_ for _ in ()).throw(BlockingIOError("busy")),
            notifier=lambda t, b: popups.append((t, b)),
        )
        assert r_lock["status"] == "refused"
        assert len(popups) == 1 and popups[0][0] == "OpenCode restart: NOT RUN"

        # 5. timeout -> TIMED OUT
        _seed_ready("rq-to")
        popups.clear()
        r_to = server.drain_ready_opencode_restarts(
            invocation_id="inv-to",
            store=store,
            boot_id_path=boot_file,
            proc_root=fake_proc,
            now=104.0,
            restart_runner=lambda: (_ for _ in ()).throw(subprocess.TimeoutExpired(["opencode"], 120)),
            notifier=lambda t, b: popups.append((t, b)),
        )
        assert r_to["status"] == "not known"
        assert len(popups) == 1 and popups[0][0] == "OpenCode restart: TIMED OUT"

        # 6. failure -> FAILED
        _seed_ready("rq-fail")
        popups.clear()
        r_fail = server.drain_ready_opencode_restarts(
            invocation_id="inv-fail",
            store=store,
            boot_id_path=boot_file,
            proc_root=fake_proc,
            now=105.0,
            restart_runner=lambda: (_ for _ in ()).throw(RuntimeError("candidate config rejected")),
            notifier=lambda t, b: popups.append((t, b)),
        )
        assert r_fail["status"] == "refused"
        assert len(popups) == 1 and popups[0][0] == "OpenCode restart: FAILED"
        assert "candidate config rejected" in popups[0][1]
    finally:
        store.close()

    # 7. cli_main direct restart paths (ok, degraded, lock, timeout, failure) vs non-restart modes (--check, --activate, --request-status).
    popups = []
    monkeypatch.setattr(server, "_run_service_operation", lambda args, on_outcome=None, **_kw: (on_outcome("ok") if on_outcome else None) or 0)
    assert server.cli_main(["--warm"], notifier=lambda t, b: popups.append((t, b))) == 0
    assert [p[0] for p in popups] == ["OpenCode restart: DONE"]

    popups.clear()
    monkeypatch.setattr(server, "_run_service_operation", lambda args, on_outcome=None, **_kw: (on_outcome("degraded") if on_outcome else None) or 0)
    assert server.cli_main([], notifier=lambda t, b: popups.append((t, b))) == 0
    assert [p[0] for p in popups] == ["OpenCode restart: DONE, NO WORKFLOWY"]

    popups.clear()
    monkeypatch.setattr(server, "_run_service_operation", lambda *_a, **_kw: (_ for _ in ()).throw(BlockingIOError()))
    assert server.cli_main(["--warm"], notifier=lambda t, b: popups.append((t, b))) == 1
    assert [p[0] for p in popups] == ["OpenCode restart: NOT RUN"]

    popups.clear()
    monkeypatch.setattr(server, "_run_service_operation", lambda *_a, **_kw: (_ for _ in ()).throw(TimeoutError("wait timed out")))
    assert server.cli_main(["--warm"], notifier=lambda t, b: popups.append((t, b))) == 1
    assert [p[0] for p in popups] == ["OpenCode restart: TIMED OUT"]

    popups.clear()
    monkeypatch.setattr(server, "_run_service_operation", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")))
    assert server.cli_main(["--warm"], notifier=lambda t, b: popups.append((t, b))) == 1
    assert [p[0] for p in popups] == ["OpenCode restart: FAILED"]

    # Non-restart modes never pop up (even on error).
    popups.clear()
    monkeypatch.setattr(server, "_run_service_operation", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("bad check")))
    assert server.cli_main(["--check"], notifier=lambda t, b: popups.append((t, b))) == 1
    assert server.cli_main(["--activate"], notifier=lambda t, b: popups.append((t, b))) == 1
    assert popups == []

    # --drain-ready via cli_main fires at most once (never double-fires).
    popups.clear()
    monkeypatch.setattr(
        server,
        "drain_ready_opencode_restarts",
        lambda *, notifier=None, **_kw: (
            notifier("OpenCode restart: DONE", "single") if notifier else None,
            {"status": "completed", "run_id": "r1", "request_ids": ["k1"]},
        )[1],
    )
    assert server.cli_main(["--drain-ready", "--invocation-id", "r1"], notifier=lambda t, b: popups.append((t, b))) == 0
    assert len(popups) == 1


def test_claude_restart_terminal_popups_and_docs_updated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claude restart CLI fires one terminal pop-up for DONE/NOT RUN/TIMED OUT/FAILED and zero for --status/--operations/--close-covered."""
    root = tmp_path / "host"
    restart_record.ensure_schema(root)
    with HostStore(root) as hstore:
        restart_record.create_operation(hstore, operation_id="op-1", kind="warm", target_commit="a" * 40, now=1.0)
        restart_record.set_phase(hstore, "op-1", "completed", now=2.0)

    # Read-only modes never pop up.
    popups: list[tuple[str, str]] = []
    assert oc_claude_restart.main(["--state-root", str(root), "--operations", "--json"], notifier=lambda t, b: popups.append((t, b))) == 0
    assert oc_claude_restart.main(["--state-root", str(root), "--status", "op-1"], notifier=lambda t, b: popups.append((t, b))) == 0
    assert popups == []

    # --close-covered never pops up.
    monkeypatch.setattr(oc_claude_restart, "close_covered", lambda **_kw: {"closed": [], "kept": [], "failed": []})
    assert oc_claude_restart.main(["--close-covered"], notifier=lambda t, b: popups.append((t, b))) == 0
    assert popups == []

    # Terminal completed warm restart -> DONE.
    completed_report = {
        "schema": "claude-restart/1",
        "operation_id": "op-done",
        "kind": "warm",
        "target_commit": "b" * 40,
        "warm_after_compact": False,
        "account_target": None,
        "selection_answer": None,
        "old_host": {"pid": 10, "pid_start": 1, "boot_id": "b"},
        "old_host_drained": True,
        "drained_streams": [],
        "new_host": {"pid": 20, "pid_start": 2, "boot_id": "b"},
        "phase": "completed",
        "error": None,
        "created_at": 1.0,
        "updated_at": 2.0,
        "commands": {"status": "bash scripts/claude_restart.sh --status op-done"},
    }
    monkeypatch.setattr(claude_restart, "run_restart", lambda *_a, **_kw: completed_report)
    assert oc_claude_restart.main(["--state-root", str(root), "--warm"], notifier=lambda t, b: popups.append((t, b))) == 0
    assert len(popups) == 1 and popups[0][0] == "Claude host restart: DONE"
    assert "op-done" in popups[0][1]

    # Pre-stop lock refusal -> NOT RUN.
    popups.clear()
    monkeypatch.setattr(
        claude_restart,
        "run_restart",
        lambda *_a, **_kw: (_ for _ in ()).throw(claude_restart.RestartRefused("another restart holds lock", code="restart_in_progress")),
    )
    assert oc_claude_restart.main(["--state-root", str(root), "--warm"], notifier=lambda t, b: popups.append((t, b))) == claude_restart.REFUSED_EXIT
    assert len(popups) == 1 and popups[0][0] == "Claude host restart: NOT RUN"

    # Post-stop aborted refusal (e.g. selection_moved with report) -> FAILED.
    popups.clear()
    aborted_report = {**completed_report, "operation_id": "op-abort", "kind": "account", "phase": "aborted", "error": "selection_moved"}
    monkeypatch.setattr(
        claude_restart,
        "run_restart",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            claude_restart.RestartRefused("selection_moved", code="selection_moved", report=aborted_report)
        ),
    )
    assert oc_claude_restart.main(["--state-root", str(root), "--account", "work"], notifier=lambda t, b: popups.append((t, b))) == claude_restart.REFUSED_EXIT
    assert len(popups) == 1 and popups[0][0] == "Claude host restart: FAILED"

    # Timeout error -> TIMED OUT.
    popups.clear()
    monkeypatch.setattr(
        claude_restart,
        "run_restart",
        lambda *_a, **_kw: (_ for _ in ()).throw(claude_restart.RestartError("ready timed out", code="ready_timeout")),
    )
    assert oc_claude_restart.main(["--state-root", str(root), "--warm"], notifier=lambda t, b: popups.append((t, b))) == claude_restart.ERROR_EXIT
    assert len(popups) == 1 and popups[0][0] == "Claude host restart: TIMED OUT"

    # Generic RestartError -> FAILED.
    popups.clear()
    monkeypatch.setattr(
        claude_restart,
        "run_restart",
        lambda *_a, **_kw: (_ for _ in ()).throw(claude_restart.RestartError("spawn failed", code="spawn_failed")),
    )
    assert oc_claude_restart.main(["--state-root", str(root), "--warm"], notifier=lambda t, b: popups.append((t, b))) == claude_restart.ERROR_EXIT
    assert len(popups) == 1 and popups[0][0] == "Claude host restart: FAILED"

    # Docs updated to no longer claim "zero popups".
    doc_text = (REPO_ROOT / "docs" / "claude-headless-host.md").read_text(encoding="utf-8")
    assert "zero popups" not in doc_text
    assert "WScript.Shell.Popup" in doc_text
