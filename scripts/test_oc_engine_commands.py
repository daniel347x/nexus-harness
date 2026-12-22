"""Targeted tests for Unit 4 4c U4-P10 & U4-P17 (`oc_engine.py`, units, stop-pass, alert, stopped, infra-watch)."""
from __future__ import annotations

import errno
import hashlib
import json
from pathlib import Path
import signal
import socket
import subprocess
from typing import Any

import pytest

import oc_engine
from engine import identity
from engine.msg.worker import pass_one, settle_one
from engine.purge import schema as purge_schema
from engine.state import CoreExtensions
from engine.state import messages as state_messages
from engine.state import schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)  # [ap:40QKKD] rev 5 §2.2: inspect_recipient/Room.purge reads purges
    return store


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "worker",
    seat: str | None = None,
    holds_seat: int = 0,
    generation: int | None = 1,
    pid: int | None = 5001,
    pid_start: int | None = 7001,
    boot_id: str | None = "boot-test-1",
    binding: str | None = None,
) -> None:
    if engine == "opencode":
        generation = None
        pid = None
        pid_start = None
        boot_id = None
    b_sha = hashlib.sha256(binding.encode("utf-8")).hexdigest() if binding else None
    # [ap:40QKKD] rev 5 §2.1: seed live_state='running' on active sessions.
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
            seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, live_state,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, NULL, NULL, NULL, ?,
            'anthropic/claude-opus-5-5', 'anthropic/claude-opus-5-5', NULL, NULL,
            ?, ?, ?, ?, ?, NULL, NULL,
            ?, NULL, ?, NULL,
            0, NULL, NULL,
            NULL, NULL, NULL,
            1000.0, NULL, 'running',
            NULL, 'freestanding', NULL, NULL, NULL,
            NULL, 0, NULL, NULL, NULL
        )""",
        (sid, engine, role, generation, pid, pid_start, boot_id, b_sha, seat, holds_seat),
    )


def _seed_passing_msg(
    tx: Any,
    *,
    key: str,
    to: str,
    claim_pid: int = 4444,
    claim_start: int = 88888,
    claim_boot: str = "boot-test-1",
    claims: int = 1,
    marked_at: float | None = 1005.0,
    native_id: str = "nid-pass-1",
) -> int:
    row, _ = state_messages.insert_message(
        tx,
        key=key,
        kind="steer",
        sender="cc-primary",
        to=to,
        body="work",
        delivery="steer",
        wake="now",
        now=1000.0,
    )
    mid = int(row["id"])
    tx.execute(
        """UPDATE messages
              SET state = 'passing', claims = ?, passed_to = ?, generation = 1,
                  native_id = ?, claim_pid = ?, claim_start = ?, claim_boot = ?, marked_at = ?
            WHERE id = ?""",
        (claims, to, native_id, claim_pid, claim_start, claim_boot, marked_at, mid),
    )
    return mid


def _make_cgroup_files(tmp_path: Path, unit_name: str) -> tuple[Path, Path]:
    ns = tmp_path / "ns_cgroup"
    ns.symlink_to(identity.INIT_CGROUP_NS)
    cg = tmp_path / "cgroup"
    cg.write_text(f"0::/system.slice/{unit_name}\n", encoding="utf-8")
    return cg, ns


def _make_proc(tmp_path: Path, pid: int, start_ticks: int, *, state_char: str = "S", boot_id: str = "boot-test-1") -> tuple[Path, Path]:
    proc_root = tmp_path / "proc"
    pdir = proc_root / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    # 20 fields after ') ': field[0]=state, field[19]=starttime (field 22 overall).
    tail = [state_char] + ["0"] * 18 + [str(start_ticks)]
    (pdir / "stat").write_text(f"{pid} (python3) " + " ".join(tail) + "\n", encoding="utf-8")
    boot_path = tmp_path / "boot_id"
    boot_path.write_text(boot_id + "\n", encoding="utf-8")
    return proc_root, boot_path


class _RecordingNotices:
    """Test-named collaborator double for F5 UnitNotices (shadows no real repository module)."""

    def __init__(self, *, next_id: int = 700) -> None:
        self.observed: list[dict[str, Any]] = []
        self.finals: list[dict[str, Any]] = []
        self.stopped_calls: list[dict[str, Any]] = []
        self.completed_calls: list[dict[str, Any]] = []
        self._next_id = next_id

    def observe(self, _tx: Any, fact: dict[str, Any]) -> dict[str, Any]:
        self.observed.append(dict(fact))
        mid = self._next_id
        self._next_id += 1
        return {"published": True, "message_id": mid}

    def final_failure(self, _tx: Any, fact: dict[str, Any]) -> dict[str, Any]:
        self.finals.append(dict(fact))
        mid = self._next_id
        self._next_id += 1
        return {"published": True, "message_id": mid}

    def stopped(self, _tx: Any, fact: dict[str, Any]) -> dict[str, Any]:
        self.stopped_calls.append(dict(fact))
        mid = self._next_id
        self._next_id += 1
        return {"published": True, "message_id": mid}

    def completed_run(self, _tx: Any, fact: dict[str, Any]) -> dict[str, Any]:
        self.completed_calls.append(dict(fact))
        mid = self._next_id
        self._next_id += 1
        return {"published": True, "message_id": mid}


# ---------------------------------------------------------------------------------------------- install & unit templates

def test_install_writes_only_declared_engine_units(tmp_path: Path) -> None:
    # [ap:40QKKD] rev 5 §3.1/§8.2: oc-lifecycle.{service,timer} replaces retired oc-seat-cutoff.{service,timer}.
    assert oc_engine.UNITS == (
        "oc-engine.service",
        "oc-engine-alert.service",
        "oc-infra-watch.service",
        "oc-infra-watch.timer",
        "oc-engine-daily.service",
        "oc-engine-daily.timer",
        "oc-lifecycle.service",
        "oc-lifecycle.timer",
        "oc-access-heal.service",
        "oc-access-heal.timer",
        "oc-workflowy-tab.service",
        "oc-workflowy-tab.timer",
        "oc-windows-watch.service",
        "oc-windows-watch.timer",
        "oc-cgroup-ns-pin.service",
        "oc-claude-host@.service",
        "oc-opencode.service",
        "oc-catch-up.service",
    )
    cmds = oc_engine.install_commands(unit_dir=tmp_path)
    joined = [" ".join(c) for c in cmds]
    # Zero sudoers preflight, zero oc-engine-check, zero oc-mail-*, zero oc-desk-sweep.
    assert not any("sudo -n -l" in line for line in joined)
    assert not any("oc-engine-check" in line for line in joined)
    assert not any("oc-mail-" in line for line in joined)
    assert not any("oc-desk-sweep" in line for line in joined)
    written_targets = [Path(c[3]).name for c in cmds if len(c) > 3 and c[2] == "tee"]
    assert written_targets == list(oc_engine.UNITS)
    assert ["sudo", "-n", "systemctl", "daemon-reload"] in cmds
    assert ["sudo", "-n", "systemctl", "enable", "oc-engine.service"] in cmds
    assert not any("enable" in command and "oc-claude-host@.service" in command for command in cmds)
    assert not any("enable" in command and "oc-opencode.service" in command for command in cmds)
    for timer_name in (
        "oc-infra-watch.timer",
        "oc-engine-daily.timer",
        "oc-lifecycle.timer",
        "oc-access-heal.timer",
        "oc-workflowy-tab.timer",
        "oc-windows-watch.timer",
    ):
        assert ["sudo", "-n", "systemctl", "enable", timer_name] in cmds
        assert ["sudo", "-n", "systemctl", "enable", "--now", timer_name] not in cmds
    # The root cgroup-namespace boot pin rides the one install path: tee + chmod, then enable --now after daemon-reload.
    pin = str(tmp_path / "oc-cgroup-ns-pin.service")
    assert ["sudo", "-n", "tee", pin] in cmds and ["sudo", "-n", "chmod", "0644", pin] in cmds
    pin_enable = ["sudo", "-n", "systemctl", "enable", "--now", "oc-cgroup-ns-pin.service"]
    assert cmds.index(pin_enable) > cmds.index(["sudo", "-n", "systemctl", "daemon-reload"])
    assert not any("restart" in line for line in joined)


def _run_install(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], pinned: Any) -> tuple[int, list[list[str]], str]:
    """Drive `oc.sh engine install` with every sudo command succeeding and the pin readback answering `pinned`."""
    ran: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        ran.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def _readback(*_a: Any, **_kw: Any) -> str:
        if isinstance(pinned, Exception):
            raise pinned
        return pinned

    monkeypatch.setattr(oc_engine, "unit_text", lambda name="": f"# {name}\n")
    monkeypatch.setattr(oc_engine.subprocess, "run", _fake_run)
    monkeypatch.setattr(identity, "pinned_init_cgroup_ns", _readback)
    monkeypatch.setattr(oc_engine.os, "getuid", lambda: 1000)
    rc = oc_engine.main(["install"])
    return rc, ran, capsys.readouterr().err


def test_install_reads_the_pin_back_and_exits_two_on_refusal(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc, ran, _err = _run_install(monkeypatch, capsys, "cgroup:[4026532210]")
    assert rc == 0
    assert ["sudo", "-n", "systemctl", "enable", "--now", "oc-cgroup-ns-pin.service"] in ran

    refused = identity.IdentityRefused("not_attested", "cannot open cgroup namespace pin")
    rc, ran, err = _run_install(monkeypatch, capsys, refused)
    assert rc == 2
    assert ran == oc_engine.install_commands()
    assert "pin unreadable" in err and "cannot open cgroup namespace pin" in err


def test_install_ns_pin_verb_is_gone() -> None:
    assert not hasattr(oc_engine, "ns_pin_install_commands")
    with pytest.raises(SystemExit) as exc:
        oc_engine.main(["install-ns-pin"])
    assert exc.value.code == 2


def test_unit_text_type_notify_watchdogsec_3600_restart_always_onfailure_and_explicit_start_stop_abort_deadlines() -> None:
    text = oc_engine.unit_text("oc-engine.service", user="daniel347x", home="/home/daniel347x", uid=1000)
    assert "Type=notify" in text
    assert "NotifyAccess=main" in text
    assert "WatchdogSec=3600" in text
    assert "TimeoutStartSec=3600" in text
    assert "TimeoutStopSec=3600" in text
    assert "TimeoutAbortSec=3600" in text
    assert "Restart=always" in text
    assert "RestartSec=10" in text
    assert "RestartPreventExitStatus=75" in text
    assert "OnFailure=oc-engine-alert.service" in text
    assert "ExecStopPost=/bin/bash" in text
    assert "engine stopped" in text
    assert "Environment=XDG_RUNTIME_DIR=/run/user/1000" in text
    assert "[ap:GFLHZS]" in text


def test_timer_job_units_carry_per_run_deadline_with_measured_basis_and_own_hook() -> None:
    # [ap:40QKKD] rev 5 §3.1/§8.2: oc-seat-cutoff.service retired; replacement oc-lifecycle.service carries Type=oneshot + ExecStopPost hook.
    for unit_name in (
        "oc-engine-daily.service",
        "oc-infra-watch.service",
        "oc-access-heal.service",
        "oc-workflowy-tab.service",
        "oc-windows-watch.service",
    ):
        text = oc_engine.unit_text(unit_name, user="daniel347x", home="/home/daniel347x", uid=1000)
        assert "Type=oneshot" in text
        assert "TimeoutStartSec=3600" in text
        assert "TimeoutStopSec=3600" in text
        assert "ExecStopPost=/bin/bash" in text
        assert "engine stopped" in text
        assert "[ap:ERSQ0A]" in text
    lifecycle_text = oc_engine.unit_text("oc-lifecycle.service", user="daniel347x", home="/home/daniel347x", uid=1000)
    assert "Type=oneshot" in lifecycle_text
    assert "ExecStopPost=/bin/bash" in lifecycle_text
    assert "engine stopped" in lifecycle_text


def test_infra_watch_unit_carries_its_one_hour_floor_beside_its_basis() -> None:
    text = oc_engine.unit_text("oc-infra-watch.service", user="daniel347x", home="/home/daniel347x", uid=1000)
    assert "TimeoutStartSec=3600" in text
    assert "TimeoutStopSec=3600" in text
    assert "Desk D-504" in text
    assert "zero prior healthy" in text
    timer_text = oc_engine.unit_text("oc-infra-watch.timer", user="daniel347x", home="/home/daniel347x", uid=1000)
    assert "OnCalendar=*:0/5" in timer_text


def test_alert_and_watch_units_carry_xdg_runtime_dir_written_at_install() -> None:
    # [ap:40QKKD] rev 5 §3.1/§8.2: oc-lifecycle.service replaces retired oc-seat-cutoff.service.
    for name in (
        "oc-engine.service",
        "oc-engine-alert.service",
        "oc-infra-watch.service",
        "oc-engine-daily.service",
        "oc-lifecycle.service",
        "oc-access-heal.service",
        "oc-workflowy-tab.service",
        "oc-windows-watch.service",
    ):
        raw = (oc_engine.HERE / "systemd" / name).read_text(encoding="utf-8")
        assert "Environment=XDG_RUNTIME_DIR=/run/user/@UID@" in raw
        rendered = oc_engine.unit_text(name, user="daniel347x", home="/home/daniel347x", uid=1042)
        assert "Environment=XDG_RUNTIME_DIR=/run/user/1042" in rendered
    alert_raw = (oc_engine.HERE / "systemd" / "oc-engine-alert.service").read_text(encoding="utf-8")
    assert "TimeoutStartSec=" not in alert_raw


# ---------------------------------------------------------------------------------------------- alert & launch failure

def test_failed_pass_launch_exits_nonzero_so_its_unit_reads_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-alert"))

        def _refuse_launch(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 1, "", "systemd-run refused")

        res = oc_engine.alert(
            store,
            env={
                "MONITOR_UNIT": "oc-engine.service",
                "MONITOR_INVOCATION_ID": "inv-fail-launch-1",
                "MONITOR_SERVICE_RESULT": "watchdog",
                "MONITOR_EXIT_CODE": "killed",
                "MONITOR_EXIT_STATUS": "6",
            },
            launch_unit=_refuse_launch,
            halt_lock_path=tmp_path / "no-halt.lock",
        )
        assert res["ok"] is False
        assert res["code"] != 0
        # The durable Mail row is still committed even though the launch failed (W1 Tolerated).
        assert store.read("SELECT id FROM messages WHERE key = ?", (res["key"],))
    finally:
        store.close()


def test_engine_alert_keys_by_monitor_invocation_id_from_its_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-alert"))
        launched: list[list[str]] = []
        res = oc_engine.alert(
            store,
            env={
                "MONITOR_UNIT": "oc-engine.service",
                "MONITOR_INVOCATION_ID": "abc123def456",
                "MONITOR_SERVICE_RESULT": "watchdog",
                "MONITOR_EXIT_CODE": "killed",
                "MONITOR_EXIT_STATUS": "6",
                "INVOCATION_ID": "own-inv-999",
            },
            launch_unit=lambda cmd: launched.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
            halt_lock_path=tmp_path / "no-halt.lock",
        )
        assert res["ok"] is True
        assert res["code"] == 0
        assert res["key"] == "emergency:job:oc-engine-alert:unit-final:system:oc-engine.service:abc123def456"
        row = store.read("SELECT sender, \"to\", kind, body FROM messages WHERE id = ?", (res["message_id"],))[0]
        assert row["sender"] == "job:oc-engine-alert"
        assert row["to"] == "role:primary"
        assert "abc123def456" in row["body"]
        assert "watchdog" in row["body"]
    finally:
        store.close()


def test_engine_alert_never_reads_systemctl_show_for_failed_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-alert"))
        monkeypatch.setattr(oc_engine, "unit_state", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("alert must never call systemctl show")))
        res = oc_engine.alert(
            store,
            env={
                "MONITOR_UNIT": "oc-engine.service",
                "MONITOR_INVOCATION_ID": "inv-no-show",
                "MONITOR_SERVICE_RESULT": "exit-code",
            },
            launch_unit=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
            halt_lock_path=tmp_path / "no-halt.lock",
        )
        assert res["ok"] is True
    finally:
        store.close()


def test_engine_alert_without_monitor_vars_says_failed_run_not_known(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-alert"))
        # Missing own INVOCATION_ID too -> loud failure, never a timestamp key.
        missing_both = oc_engine.alert(store, env={}, launch_unit=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""))
        assert missing_both["ok"] is False
        assert missing_both["code"] != 0
        assert missing_both["error"] == "missing_own_invocation_id"

        # With own INVOCATION_ID but no MONITOR_* vars -> truthful not known under unit-final-unknown:<own_inv>.
        res = oc_engine.alert(
            store,
            env={"INVOCATION_ID": "alert-self-inv-1"},
            launch_unit=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
            halt_lock_path=tmp_path / "no-halt.lock",
        )
        assert res["ok"] is True
        assert res["key"] == "emergency:job:oc-engine-alert:unit-final-unknown:alert-self-inv-1"
        assert "not known" in res["body"]
        assert "alert-self-inv-1" not in res["body"]
    finally:
        store.close()


def test_engine_alert_launches_its_notices_own_pass_unit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-alert"))
        launched: list[list[str]] = []
        res = oc_engine.alert(
            store,
            env={"MONITOR_UNIT": "oc-engine.service", "MONITOR_INVOCATION_ID": "inv-launch-pass"},
            launch_unit=lambda cmd: launched.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
            halt_lock_path=tmp_path / "no-halt.lock",
        )
        assert len(launched) == 1
        assert f"oc-pass-{res['message_id']}-1" in launched[0]
        assert "pass-one" in launched[0]
        assert str(res["message_id"]) in launched[0]
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- stopped (ExecStopPost)

def test_engine_stopped_hook_offers_non_success_through_d4_22_and_launches_its_own_pass(tmp_path: Path) -> None:
    """Live UnitNotices persistence check — named expected-red owned by next checkpoint 4c-f5 (scripts/engine/supervision/)."""
    store = _open_store(tmp_path)
    cg, ns = _make_cgroup_files(tmp_path, "oc-engine.service")
    try:
        launched: list[list[str]] = []
        res = oc_engine.stopped(
            store,
            env={
                "SERVICE_RESULT": "watchdog",
                "EXIT_CODE": "2",
                "EXIT_STATUS": "6",
                "INVOCATION_ID": "inv-stop-1",
            },
            cgroup_file=cg,
            ns_link=ns,
            launch_unit=lambda cmd: launched.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
            halt_lock_path=tmp_path / "no-halt.lock",
        )
        assert res["ok"] is True
        assert res["action"] == "fault"
        assert len(launched) == 1
    finally:
        store.close()


def test_timer_job_all_clear_written_by_its_own_exit_zero_stop_report_never_state_reads(tmp_path: Path) -> None:
    """WO 11 (F17): timer-job exit-0 returns noop when no fault is open, and all_clear when clearing an open fault."""
    store = _open_store(tmp_path)
    cg, ns = _make_cgroup_files(tmp_path, "oc-engine-daily.service")
    try:
        # 1. No open fault -> completed_run publishes nothing -> stopped() reports action="noop" (never "all_clear").
        r_noop = oc_engine.stopped(
            store,
            env={
                "SERVICE_RESULT": "success",
                "EXIT_CODE": "exited",
                "EXIT_STATUS": "0",
                "INVOCATION_ID": "inv-daily-ok-1",
            },
            cgroup_file=cg,
            ns_link=ns,
        )
        assert r_noop["ok"] is True
        assert r_noop["action"] == "noop"
        assert r_noop["result"]["published"] is False

        # 2. Open a fault via non-success stop, then clean exit-0 publishes all_clear.
        r_fault = oc_engine.stopped(
            store,
            env={
                "SERVICE_RESULT": "exit-code",
                "EXIT_CODE": "1",
                "EXIT_STATUS": "1",
                "INVOCATION_ID": "inv-daily-fail-1",
            },
            cgroup_file=cg,
            ns_link=ns,
        )
        assert r_fault["ok"] is True and r_fault["action"] == "fault"

        r_clear = oc_engine.stopped(
            store,
            env={
                "SERVICE_RESULT": "success",
                "EXIT_CODE": "exited",
                "EXIT_STATUS": "0",
                "INVOCATION_ID": "inv-daily-ok-2",
            },
            cgroup_file=cg,
            ns_link=ns,
        )
        assert r_clear["ok"] is True
        assert r_clear["action"] == "all_clear"
        assert r_clear["result"]["published"] is True
        assert r_clear["result"]["meaning"] == "all_clear"
    finally:
        store.close()


def test_stopped_continuous_service_exit_zero_never_clears_fault_and_cli_prints_noop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """WO 11 (F17): continuous_service (oc-phone-links.service) clean exit-0 returns noop leaving open faults intact;
    timer_job including oc-infra-watch.service clears open faults; CLI prints noop when completed_run does not publish."""
    from engine.room import Room

    store = _open_store(tmp_path)
    cg_pl, ns = _make_cgroup_files(tmp_path, "oc-phone-links.service")
    cg_iw = tmp_path / "cgroup_iw"
    cg_iw.write_text("0::/system.slice/oc-infra-watch.service\n", encoding="utf-8")
    cg_daily = tmp_path / "cgroup_daily"
    cg_daily.write_text("0::/system.slice/oc-engine-daily.service\n", encoding="utf-8")
    try:
        # 1. Open fault on continuous_service oc-phone-links.service.
        r_pl_fault = oc_engine.stopped(
            store,
            env={"SERVICE_RESULT": "exit-code", "EXIT_CODE": "1", "EXIT_STATUS": "1", "INVOCATION_ID": "inv-pl-f1"},
            cgroup_file=cg_pl,
            ns_link=ns,
        )
        assert r_pl_fault["ok"] is True and r_pl_fault["action"] == "fault"
        assert Room.over(store).unit_notice("system", "oc-phone-links.service")["data"]["meaning"] == "fault"

        # 2. Clean exit-0 on continuous_service MUST return noop and MUST NOT clear the open fault!
        notices = _RecordingNotices()
        r_pl_stop0_spy = oc_engine.stopped(
            store,
            env={"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0", "INVOCATION_ID": "inv-pl-s0"},
            cgroup_file=cg_pl,
            ns_link=ns,
            unit_notices=notices,
        )
        assert r_pl_stop0_spy["action"] == "noop"
        assert notices.completed_calls == []

        r_pl_stop0_real = oc_engine.stopped(
            store,
            env={"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0", "INVOCATION_ID": "inv-pl-s1"},
            cgroup_file=cg_pl,
            ns_link=ns,
        )
        assert r_pl_stop0_real["action"] == "noop"
        assert Room.over(store).unit_notice("system", "oc-phone-links.service")["data"]["meaning"] == "fault"

        # 3. oc-infra-watch.service (class="timer_job" in config/field_ownership.toml, excluded from load_watched_units)
        #    DOES clear its own open fault on clean exit-0 and returns noop when no fault is open.
        assert oc_engine.stopped(
            store,
            env={"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0", "INVOCATION_ID": "inv-iw-0"},
            cgroup_file=cg_iw,
            ns_link=ns,
        )["action"] == "noop"
        assert oc_engine.stopped(
            store,
            env={"SERVICE_RESULT": "exit-code", "EXIT_CODE": "1", "EXIT_STATUS": "1", "INVOCATION_ID": "inv-iw-f"},
            cgroup_file=cg_iw,
            ns_link=ns,
        )["action"] == "fault"
        r_iw_clear = oc_engine.stopped(
            store,
            env={"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0", "INVOCATION_ID": "inv-iw-ok"},
            cgroup_file=cg_iw,
            ns_link=ns,
        )
        assert r_iw_clear["action"] == "all_clear"
        assert r_iw_clear["result"]["published"] is True
        assert Room.over(store).unit_notice("system", "oc-infra-watch.service")["data"]["meaning"] == "all_clear"

        # 4. Production CLI `oc_engine.main(["stopped"])` prints `noop` (never `all_clear`) when no fault is open.
        monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg_daily)
        monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)
        monkeypatch.setenv("SERVICE_RESULT", "success")
        monkeypatch.setenv("EXIT_CODE", "exited")
        monkeypatch.setenv("EXIT_STATUS", "0")
        monkeypatch.setenv("INVOCATION_ID", "inv-cli-noop")
        for var in identity.SESSION_ENV_VARS:
            monkeypatch.delenv(var, raising=False)
        orig_store_open = Store.open
        monkeypatch.setattr(Store, "open", classmethod(lambda cls, *a, **k: orig_store_open(tmp_path / "engine.sqlite3")))

        rc = oc_engine.main(["stopped"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "stopped oc-engine-daily.service: noop (ok=True)" in out
        assert "all_clear" not in out
    finally:
        store.close()


def test_stopped_non_success_and_exit_zero_behavior_with_collaborator_double(tmp_path: Path) -> None:
    """Verifies stopped() unconditionally publishes non-success (no boot_id), launches pass for oc-engine, and clears timer jobs on exit 0."""
    store = _open_store(tmp_path)
    cg_engine, ns = _make_cgroup_files(tmp_path, "oc-engine.service")
    cg_daily = tmp_path / "cgroup_daily"
    cg_daily.write_text("0::/system.slice/oc-engine-daily.service\n", encoding="utf-8")
    notices = _RecordingNotices(next_id=801)
    launched: list[list[str]] = []
    try:
        r1 = oc_engine.stopped(
            store,
            env={"SERVICE_RESULT": "watchdog", "EXIT_CODE": "2", "EXIT_STATUS": "6", "INVOCATION_ID": "inv-e1"},
            cgroup_file=cg_engine,
            ns_link=ns,
            unit_notices=notices,
            launch_unit=lambda cmd: launched.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
            halt_lock_path=tmp_path / "no-halt.lock",
        )
        assert r1["ok"] is True and r1["action"] == "fault"
        assert notices.stopped_calls[0]["exit_code"] == "killed"
        assert notices.stopped_calls[0]["exit_status"] == 6
        assert "boot_id" not in notices.stopped_calls[0]
        assert len(launched) == 1 and "oc-pass-801-1" in launched[0]

        # Timer job clean exit 0 writes all_clear; watchdog daemon exit 0 does NOT.
        r_eng_ok = oc_engine.stopped(
            store,
            env={"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0", "INVOCATION_ID": "inv-e2"},
            cgroup_file=cg_engine,
            ns_link=ns,
            unit_notices=notices,
        )
        assert r_eng_ok["action"] == "noop"
        assert notices.completed_calls == []

        r_daily_ok = oc_engine.stopped(
            store,
            env={"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0", "INVOCATION_ID": "inv-d1"},
            cgroup_file=cg_daily,
            ns_link=ns,
            unit_notices=notices,
        )
        assert r_daily_ok["action"] == "all_clear"
        assert len(notices.completed_calls) == 1
        assert "boot_id" not in notices.completed_calls[0]
    finally:
        store.close()


def test_signal_kill_or_no_main_process_stop_never_writes_an_all_clear(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    cg, ns = _make_cgroup_files(tmp_path, "oc-engine-daily.service")
    notices = _RecordingNotices()
    try:
        for env in (
            {"SERVICE_RESULT": "success", "EXIT_CODE": "killed", "EXIT_STATUS": "15", "INVOCATION_ID": "inv-sig"},
            {"SERVICE_RESULT": "success", "INVOCATION_ID": "inv-no-main"},
        ):
            res = oc_engine.stopped(store, env=env, cgroup_file=cg, ns_link=ns, unit_notices=notices)
            assert res["action"] == "noop"
        assert notices.completed_calls == []
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- infra-watch

def test_infra_watch_reads_declared_list_only_each_on_its_owners_manager(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    seen: list[tuple[str, bool]] = []
    try:
        def _reader(name: str, is_user: bool) -> dict[str, Any]:
            seen.append((name, is_user))
            return {
                "ok": True,
                "unit": name,
                "manager": "user" if is_user else "system",
                "load_state": "loaded",
                "unit_file_state": "enabled",
                "active_state": "active",
                "sub_state": "running",
                "result": "success",
                "invocation_id": "inv-ok",
            }

        res = oc_engine.infra_watch(store, read_unit=_reader, unit_notices=notices)
        assert res["ok"] is True
        expected = [(u.name, u.manager == "user") for u in oc_engine.load_watched_units()]
        assert seen == expected
        # Registry-driven [[units]] declarations: oc-phone-links, usage-db-sample, usage-db-backup are all system.
        assert ("oc-phone-links.service", False) in seen
        assert ("usage-db-sample.timer", False) in seen
        assert ("usage-db-backup.service", False) in seen
        assert ("oc-engine.service", False) in seen
        # [ap:40QKKD] rev 5 §3.1/§8.2: oc-lifecycle.{timer,service} replaces retired oc-seat-cutoff.
        assert ("oc-lifecycle.timer", False) in seen
        assert ("oc-lifecycle.service", False) in seen
        assert ("oc-access-heal.service", False) in seen
        assert ("oc-workflowy-tab.service", False) in seen
        assert ("oc-windows-watch.service", False) in seen
        assert all(name not in oc_engine.SELF_INFRA_UNITS for name, _ in seen)
    finally:
        store.close()


def test_infra_watch_reads_no_unit_of_its_own(tmp_path: Path) -> None:
    names = {u.name for u in oc_engine.WATCHED_UNITS}
    assert "oc-infra-watch.service" not in names
    assert "oc-infra-watch.timer" not in names
    store = _open_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="never read its own unit"):
            oc_engine.infra_watch(
                store,
                units=(oc_engine.WatchedUnit("oc-infra-watch.service", "system", "timer_service"),),
                unit_notices=_RecordingNotices(),
            )
    finally:
        store.close()


def test_infra_watch_transitional_states_shown_never_judged(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        units = (oc_engine.WatchedUnit("oc-payload-proxy.service", "system", "continuous_service"),)
        for tstate in ("activating", "deactivating", "reloading"):
            res = oc_engine.infra_watch(
                store,
                units=units,
                read_unit=lambda name, _u, _s=tstate: {
                    "ok": True, "unit": name, "manager": "system", "load_state": "loaded",
                    "active_state": _s, "sub_state": _s, "result": "success", "invocation_id": "inv-t",
                },
                unit_notices=notices,
            )
            assert res["observations"][0]["action"] == "transitional"
        assert notices.observed == []
        assert notices.finals == []
    finally:
        store.close()


def test_infra_watch_timer_oneshot_inactive_between_runs_not_reported(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        units = (oc_engine.WatchedUnit("oc-export.service", "system", "timer_service"),)
        res = oc_engine.infra_watch(
            store,
            units=units,
            read_unit=lambda name, _u: {
                "ok": True, "unit": name, "manager": "system", "load_state": "loaded",
                "active_state": "inactive", "sub_state": "dead", "result": "success", "invocation_id": "inv-1",
            },
            unit_notices=notices,
        )
        assert res["observations"][0]["action"] == "noop"
        assert notices.observed == []
    finally:
        store.close()


def test_infra_watch_killed_run_told_from_result_timeout(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        units = (oc_engine.WatchedUnit("oc-export.service", "system", "timer_service"),)
        oc_engine.infra_watch(
            store,
            units=units,
            read_unit=lambda name, _u: {
                "ok": True, "unit": name, "manager": "system", "load_state": "loaded",
                "active_state": "failed", "sub_state": "failed", "result": "timeout", "invocation_id": "inv-to",
            },
            unit_notices=notices,
        )
        assert len(notices.observed) == 1
        assert notices.observed[0]["service_result"] == "timeout"
        assert notices.observed[0]["detail"] == "killed at its deadline"
    finally:
        store.close()


def test_infra_watch_timer_finding_names_the_unit_whose_state_it_read(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        units = (
            oc_engine.WatchedUnit("oc-export.timer", "system", "timer"),
            oc_engine.WatchedUnit("oc-export.service", "system", "timer_service"),
        )
        oc_engine.infra_watch(
            store,
            units=units,
            read_unit=lambda name, _u: {
                "ok": True, "unit": name, "manager": "system", "load_state": "loaded",
                "active_state": "inactive" if name.endswith(".timer") else "failed",
                "sub_state": "dead" if name.endswith(".timer") else "failed",
                "result": "success" if name.endswith(".timer") else "exit-code",
                "invocation_id": "inv-pair",
            },
            unit_notices=notices,
        )
        assert [f["unit"] for f in notices.observed] == ["oc-export.timer", "oc-export.service"]
        assert notices.observed[0]["reason"] == "timer_inactive"
        assert notices.observed[1]["reason"] == "execution_failed"
    finally:
        store.close()


def test_infra_watch_missing_distinct_from_failed(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        units = (
            oc_engine.WatchedUnit("oc-export.service", "system", "timer_service"),
            oc_engine.WatchedUnit("oc-vitals.service", "system", "timer_service"),
        )
        oc_engine.infra_watch(
            store,
            units=units,
            read_unit=lambda name, _u: {
                "ok": True, "unit": name, "manager": "system",
                "load_state": "not-found" if name == "oc-export.service" else "loaded",
                "active_state": "inactive" if name == "oc-export.service" else "failed",
                "sub_state": "dead" if name == "oc-export.service" else "failed",
                "result": "exit-code",
                "invocation_id": None,
            },
            unit_notices=notices,
        )
        assert notices.observed[0]["reason"] == "unit_missing"
        assert notices.observed[1]["reason"] == "execution_failed"
    finally:
        store.close()


def test_infra_watch_failed_read_is_its_own_act1_failure_never_a_state(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        units = (oc_engine.WatchedUnit("oc-payload-proxy.service", "system", "continuous_service"),)
        res = oc_engine.infra_watch(
            store,
            units=units,
            read_unit=lambda name, _u: {"ok": False, "unit": name, "manager": "system", "error": "dbus refused"},
            unit_notices=notices,
        )
        assert res["observations"][0]["action"] == "read_unavailable"
        assert notices.observed[0]["reason"] == "read_unavailable"
        assert notices.observed[0]["active_state"] is None
        assert "dbus refused" in notices.observed[0]["error_code"]
    finally:
        store.close()


def test_infra_watch_empty_invocation_recorded_absent(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        def _run_show(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                "LoadState=loaded\nUnitFileState=enabled\nActiveState=failed\nSubState=failed\nResult=exit-code\nInvocationID=\n",
                "",
            )

        obs = oc_engine.unit_state("oc-export.service", properties=oc_engine.INFRA_WATCH_PROPERTIES, run=_run_show)
        assert obs["invocation_id"] is None
        oc_engine.infra_watch(
            store,
            units=(oc_engine.WatchedUnit("oc-export.service", "system", "timer_service"),),
            read_unit=lambda _n, _u: obs,
            unit_notices=notices,
        )
        assert notices.observed[0]["invocation_id"] is None
        assert "boot_id" not in notices.observed[0]
    finally:
        store.close()


def test_timer_job_service_activating_or_inactive_opens_and_closes_nothing(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        units = (oc_engine.WatchedUnit("oc-export.service", "system", "timer_service"),)
        for state in ("activating", "inactive"):
            oc_engine.infra_watch(
                store,
                units=units,
                read_unit=lambda name, _u, _s=state: {
                    "ok": True, "unit": name, "manager": "system", "load_state": "loaded",
                    "active_state": _s, "sub_state": "start" if _s == "activating" else "dead",
                    "result": "success", "invocation_id": "inv-x",
                },
                unit_notices=notices,
            )
        assert notices.observed == []
    finally:
        store.close()


def test_reset_failed_or_post_reboot_result_success_never_clears_a_fault(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        units = (oc_engine.WatchedUnit("oc-vitals.service", "system", "timer_service"),)
        oc_engine.infra_watch(
            store,
            units=units,
            read_unit=lambda name, _u: {
                "ok": True, "unit": name, "manager": "system", "load_state": "loaded",
                "active_state": "inactive", "sub_state": "dead", "result": "success", "invocation_id": None,
            },
            unit_notices=notices,
        )
        assert notices.observed == []
    finally:
        store.close()


def test_infra_watch_systemctl_reads_carry_no_timeout_of_their_own() -> None:
    captured_kwargs: list[dict[str, Any]] = []

    def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_kwargs.append(dict(kwargs))
        return subprocess.CompletedProcess(
            cmd, 0, "LoadState=loaded\nActiveState=active\nSubState=running\nResult=success\nInvocationID=inv1\n", ""
        )

    oc_engine.unit_state("oc-engine.service", properties=oc_engine.INFRA_WATCH_PROPERTIES, run=_run)
    assert len(captured_kwargs) == 1
    assert "timeout" not in captured_kwargs[0]


def test_infra_watch_writes_no_all_clear_from_active_or_watchdog_timestamp_for_any_watchdog_supervised_daemon(
    tmp_path: Path,
) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        registry_watchdogs = {u.name for u in oc_engine.load_watched_units() if u.kind == "continuous_watchdog"}
        assert "oc-engine.service" in registry_watchdogs
        # Include Unit 8 watchdog daemons explicitly until O6/O9 land their [[units]] rows in config/field_ownership.toml.
        units = (
            oc_engine.WatchedUnit("oc-engine.service", "system", "continuous_watchdog"),
            oc_engine.WatchedUnit("oc-tripwire.service", "system", "continuous_watchdog"),
            oc_engine.WatchedUnit("oc-memory-cap-watch.service", "system", "continuous_watchdog"),
        )
        res = oc_engine.infra_watch(
            store,
            units=units,
            read_unit=lambda name, _u: {
                "ok": True, "unit": name, "manager": "system", "load_state": "loaded",
                "active_state": "active", "sub_state": "running", "result": "success", "invocation_id": "inv-wd",
            },
            unit_notices=notices,
        )
        assert all(obs["action"] == "noop" for obs in res["observations"])
        assert notices.observed == []
    finally:
        store.close()


def test_infra_watch_emits_active_all_clear_only_for_non_watchdog_continuous_services_and_timers(
    tmp_path: Path,
) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices()
    try:
        units = (
            oc_engine.WatchedUnit("oc-engine.service", "system", "continuous_watchdog"),
            oc_engine.WatchedUnit("oc-payload-proxy.service", "system", "continuous_service"),
            oc_engine.WatchedUnit("oc-export.timer", "system", "timer"),
            oc_engine.WatchedUnit("oc-export.service", "system", "timer_service"),
        )
        oc_engine.infra_watch(
            store,
            units=units,
            read_unit=lambda name, _u: {
                "ok": True, "unit": name, "manager": "system", "load_state": "loaded",
                "active_state": "active", "sub_state": "running", "result": "success", "invocation_id": "inv-ac",
            },
            unit_notices=notices,
        )
        assert [f["unit"] for f in notices.observed] == ["oc-payload-proxy.service", "oc-export.timer"]
        assert all(f["meaning"] == "all_clear" for f in notices.observed)
    finally:
        store.close()


def test_infra_watch_engine_notice_launches_its_own_pass_unit(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    notices = _RecordingNotices(next_id=900)
    launched: list[list[str]] = []
    try:
        units = (oc_engine.WatchedUnit("oc-engine.service", "system", "continuous_watchdog"),)
        res = oc_engine.infra_watch(
            store,
            units=units,
            read_unit=lambda name, _u: {
                "ok": True, "unit": name, "manager": "system", "load_state": "loaded",
                "active_state": "failed", "sub_state": "failed", "result": "watchdog", "invocation_id": "inv-eng-fail",
            },
            unit_notices=notices,
            launch_unit=lambda cmd: launched.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
            halt_lock_path=tmp_path / "no-halt.lock",
        )
        assert res["ok"] is True
        # Both current-head fault (900) and final_failure (901) for oc-engine.service launch their own pass units.
        assert len(launched) == 2
        assert "oc-pass-900-1" in launched[0]
        assert "oc-pass-901-1" in launched[1]
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- stop-pass

def test_stop_pass_admits_only_primary_holder_or_its_close(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    proc_root, boot_path = _make_proc(tmp_path, 4444, 88888, boot_id="boot-test-1")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1, binding="b-prim")
            _seed_session(tx, "cc-worker", role="worker", binding="b-work")
            mid = _seed_passing_msg(tx, key="k-sp1", to="cc-worker", claim_pid=4444, claim_start=88888)

        signals_sent: list[tuple[int, int]] = []
        # Non-primary worker is refused not_admitted and signals nothing.
        r_denied = oc_engine.stop_pass(
            store,
            mid,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-worker", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "b-work"},
            proc=proc_root,
            boot_id_path=boot_path,
            pidfd_open=lambda _p: 99,
            pidfd_send_signal=lambda fd, sig: signals_sent.append((fd, sig)),
            close_fd=lambda _fd: None,
            read_unit_state=lambda u: {"unit": u, "active_state": "active", "sub_state": "running"},
        )
        assert r_denied["outcome"] == "not_admitted"
        assert signals_sent == []

        # Primary holder is admitted and sends SIGKILL to the bound pidfd.
        r_ok = oc_engine.stop_pass(
            store,
            mid,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-primary", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "b-prim"},
            proc=proc_root,
            boot_id_path=boot_path,
            pidfd_open=lambda _p: 99,
            pidfd_send_signal=lambda fd, sig: signals_sent.append((fd, sig)),
            close_fd=lambda _fd: None,
            read_unit_state=lambda u: {"unit": u, "active_state": "active", "sub_state": "running"},
        )
        assert r_ok["ok"] is True
        assert r_ok["outcome"] == "signalled"
        assert signals_sent == [(99, signal.SIGKILL)]
    finally:
        store.close()


def test_stop_pass_refuses_not_passing_and_claim_changed(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    proc_root, boot_path = _make_proc(tmp_path, 4444, 88888, boot_id="boot-test-1")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1, binding="b-prim")
            _seed_session(tx, "cc-worker", role="worker")
            row_wait, _ = state_messages.insert_message(
                tx, key="k-wait", kind="steer", sender="cc-primary", to="cc-worker", body="hi", delivery="steer", now=1000.0
            )
            mid_wait = int(row_wait["id"])
            mid_pass = _seed_passing_msg(tx, key="k-chg", to="cc-worker", claim_pid=4444, claim_start=88888)

        r_np = oc_engine.stop_pass(store, mid_wait, env={})
        assert r_np["outcome"] == "not_passing"

        # Mutate the claim witness right when pidfd_open runs (before BEGIN IMMEDIATE) -> claim_changed.
        signals_sent: list[Any] = []

        def _mutating_open(_pid: int) -> int:
            with store.write("state") as tx:
                tx.execute("UPDATE messages SET claim_pid = 5555, claims = 2 WHERE id = ?", (mid_pass,))
            return 77

        r_chg = oc_engine.stop_pass(
            store,
            mid_pass,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-primary", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "b-prim"},
            proc=proc_root,
            boot_id_path=boot_path,
            pidfd_open=_mutating_open,
            pidfd_send_signal=lambda fd, sig: signals_sent.append((fd, sig)),
            close_fd=lambda _fd: None,
            read_unit_state=lambda u: {"unit": u, "active_state": "active", "sub_state": "running"},
        )
        assert r_chg["outcome"] == "claim_changed"
        assert signals_sent == []
    finally:
        store.close()


def test_stop_pass_witness_gone_only_on_positive_os_answers(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1, binding="b-prim")
            _seed_session(tx, "cc-worker", role="worker")
            mid = _seed_passing_msg(tx, key="k-gone", to="cc-worker", claim_pid=4444, claim_start=88888, claim_boot="boot-old")

        # 1. Boot id differs -> positive witness_gone.
        proc_root, boot_path = _make_proc(tmp_path, 4444, 88888, boot_id="boot-new")
        r_boot = oc_engine.stop_pass(
            store, mid, proc=proc_root, boot_id_path=boot_path,
            read_unit_state=lambda u: {"unit": u, "active_state": "inactive", "sub_state": "dead"},
        )
        assert r_boot["outcome"] == "witness_gone"

        # 2. pidfd_open ESRCH -> positive witness_gone.
        boot_path.write_text("boot-old\n", encoding="utf-8")
        r_esrch = oc_engine.stop_pass(
            store, mid, proc=proc_root, boot_id_path=boot_path,
            pidfd_open=lambda _p: (_ for _ in ()).throw(OSError(errno.ESRCH, "no such process")),
            read_unit_state=lambda u: {"unit": u, "active_state": "inactive", "sub_state": "dead"},
        )
        assert r_esrch["outcome"] == "witness_gone"

        # 3. Different start ticks -> positive witness_gone.
        proc_root2, _ = _make_proc(tmp_path / "p2", 4444, 99999, boot_id="boot-old")
        r_start = oc_engine.stop_pass(
            store, mid, proc=proc_root2, boot_id_path=boot_path,
            pidfd_open=lambda _p: 88, close_fd=lambda _fd: None,
            read_unit_state=lambda u: {"unit": u, "active_state": "inactive", "sub_state": "dead"},
        )
        assert r_start["outcome"] == "witness_gone"
    finally:
        store.close()


def test_stop_pass_unreadable_or_refused_read_is_witness_not_known_signalling_nothing(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1, binding="b-prim")
            _seed_session(tx, "cc-worker", role="worker")
            mid = _seed_passing_msg(tx, key="k-unk-w", to="cc-worker", claim_pid=4444, claim_start=88888)

        signals_sent: list[Any] = []
        # Missing boot_id file -> witness_not_known.
        r1 = oc_engine.stop_pass(
            store, mid, boot_id_path=tmp_path / "no-boot-id",
            pidfd_send_signal=lambda fd, sig: signals_sent.append((fd, sig)),
            read_unit_state=lambda u: {"unit": u, "active_state": "active", "sub_state": "running"},
        )
        assert r1["outcome"] == "witness_not_known"

        # pidfd_open EPERM -> witness_not_known (never witness_gone!).
        proc_root, boot_path = _make_proc(tmp_path, 4444, 88888, boot_id="boot-test-1")
        r2 = oc_engine.stop_pass(
            store, mid, proc=proc_root, boot_id_path=boot_path,
            pidfd_open=lambda _p: (_ for _ in ()).throw(OSError(errno.EPERM, "perm denied")),
            pidfd_send_signal=lambda fd, sig: signals_sent.append((fd, sig)),
            read_unit_state=lambda u: {"unit": u, "active_state": "active", "sub_state": "running"},
        )
        assert r2["outcome"] == "witness_not_known"
        assert "EPERM" in (r2["error"] or "")
        assert signals_sent == []
    finally:
        store.close()


def test_stop_pass_kernel_refused_signal_reports_signal_refused(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    proc_root, boot_path = _make_proc(tmp_path, 4444, 88888, boot_id="boot-test-1")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1, binding="b-prim")
            _seed_session(tx, "cc-worker", role="worker")
            mid = _seed_passing_msg(tx, key="k-sigref", to="cc-worker", claim_pid=4444, claim_start=88888)

        res = oc_engine.stop_pass(
            store,
            mid,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-primary", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "b-prim"},
            proc=proc_root,
            boot_id_path=boot_path,
            pidfd_open=lambda _p: 55,
            pidfd_send_signal=lambda _fd, _sig: (_ for _ in ()).throw(OSError(errno.EPERM, "signal refused")),
            close_fd=lambda _fd: None,
            read_unit_state=lambda u: {"unit": u, "active_state": "active", "sub_state": "running"},
        )
        assert res["ok"] is False
        assert res["outcome"] == "signal_refused"
        assert "EPERM" in (res["error"] or "")
    finally:
        store.close()


def test_stop_pass_admits_and_signals_in_one_write_transaction_writing_nothing(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    proc_root, boot_path = _make_proc(tmp_path, 4444, 88888, boot_id="boot-test-1")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1, binding="b-prim")
            _seed_session(tx, "cc-worker", role="worker")
            mid = _seed_passing_msg(tx, key="k-one-tx", to="cc-worker", claim_pid=4444, claim_start=88888)

        before_row = dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0])
        in_tx_when_signalled: list[bool] = []

        def _send(_fd: int, _sig: int) -> None:
            in_tx_when_signalled.append(store._tx is not None)

        res = oc_engine.stop_pass(
            store,
            mid,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-primary", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "b-prim"},
            proc=proc_root,
            boot_id_path=boot_path,
            pidfd_open=lambda _p: 66,
            pidfd_send_signal=_send,
            close_fd=lambda _fd: None,
            read_unit_state=lambda u: {"unit": u, "active_state": "active", "sub_state": "running"},
        )
        assert res["ok"] is True
        assert in_tx_when_signalled == [True]
        after_row = dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0])
        assert after_row == before_row
    finally:
        store.close()


def test_stop_pass_signals_only_the_pidfd_bound_witness_never_a_new_claim_under_the_same_unit_name(
    tmp_path: Path,
) -> None:
    store = _open_store(tmp_path)
    proc_root, boot_path = _make_proc(tmp_path, 4444, 88888, boot_id="boot-test-1")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1, binding="b-prim")
            _seed_session(tx, "cc-worker", role="worker")
            mid = _seed_passing_msg(tx, key="k-pidfd", to="cc-worker", claim_pid=4444, claim_start=88888)

        closed_fds: list[int] = []
        signalled_fds: list[tuple[int, int]] = []
        res = oc_engine.stop_pass(
            store,
            mid,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-primary", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "b-prim"},
            proc=proc_root,
            boot_id_path=boot_path,
            pidfd_open=lambda pid: 1000 + pid,
            pidfd_send_signal=lambda fd, sig: signalled_fds.append((fd, sig)),
            close_fd=closed_fds.append,
            read_unit_state=lambda u: {"unit": u, "active_state": "active", "sub_state": "running"},
        )
        assert res["ok"] is True
        assert signalled_fds == [(5444, signal.SIGKILL)]
        assert closed_fds == [5444]
    finally:
        store.close()


def test_stop_pass_prints_unit_state_and_i9_reading_deciding_nothing_from_the_unit(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    proc_root, boot_path = _make_proc(tmp_path, 4444, 88888, boot_id="boot-test-1")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1, binding="b-prim")
            _seed_session(tx, "cc-worker", role="worker")
            mid = _seed_passing_msg(tx, key="k-disp", to="cc-worker", claim_pid=4444, claim_start=88888)

        # Even if display unit says inactive/dead, stop_pass decides purely from the pidfd witness.
        res = oc_engine.stop_pass(
            store,
            mid,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-primary", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "b-prim"},
            proc=proc_root,
            boot_id_path=boot_path,
            pidfd_open=lambda _p: 42,
            pidfd_send_signal=lambda _fd, _sig: None,
            close_fd=lambda _fd: None,
            read_unit_state=lambda u: {"unit": u, "active_state": "inactive", "sub_state": "dead"},
        )
        assert res["outcome"] == "signalled"
        assert res["unit"]["active_state"] == "inactive"
        assert res["i9_process"] == "alive"
    finally:
        store.close()


def test_stop_pass_releases_sqlite_writer_before_finish_on_all_refusal_paths(tmp_path: Path) -> None:
    """WO 9 (F4): stop_pass never calls _finish, unit_reader, unit_state, or subprocess inside with store.write(...)."""
    import ast
    import inspect
    import textwrap

    # 1. Static AST proof: zero _finish/unit_reader/unit_state/subprocess references inside any store.write with-block.
    src = textwrap.dedent(inspect.getsource(oc_engine.stop_pass))
    tree = ast.parse(src)
    write_withs = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.With)
        and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Attribute)
            and item.context_expr.func.attr == "write"
            for item in node.items
        )
    ]
    assert len(write_withs) == 1
    forbidden_in_tx = {"_finish", "unit_reader", "unit_state", "subprocess", "_display_pass_unit_state"}
    for sub in ast.walk(write_withs[0]):
        if isinstance(sub, ast.Name):
            assert sub.id not in forbidden_in_tx, f"forbidden name {sub.id!r} inside store.write"
        elif isinstance(sub, ast.Attribute):
            assert sub.attr not in forbidden_in_tx, f"forbidden attr {sub.attr!r} inside store.write"

    # 2. Runtime proofs across every refusal path inside store.write("state"):
    #    check_caller StateRefused, non-primary not_admitted, claim_changed, ESRCH_at_signal, signal_refused.
    store = _open_store(tmp_path)
    proc_root, boot_path = _make_proc(tmp_path, 4444, 88888, boot_id="boot-test-1")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1, binding="b-prim")
            _seed_session(tx, "cc-worker", role="worker", binding="b-work")
            _seed_session(tx, "cc-worker-2", role="worker", binding="b-work-2")
            mid = _seed_passing_msg(tx, key="k-f4-lock", to="cc-worker", claim_pid=4444, claim_start=88888)
            mid_chg = _seed_passing_msg(tx, key="k-f4-chg", to="cc-worker-2", claim_pid=4444, claim_start=88888)

        prim_env = {"CC_CONTEXT_EXECUTION_ID": "cc-primary", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "b-prim"}
        work_env = {"CC_CONTEXT_EXECUTION_ID": "cc-worker", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "b-work"}

        def _mutate_claim_open(_p: int) -> int:
            with store.write("state") as tx:
                tx.execute("UPDATE messages SET claim_pid = 9999 WHERE id = ?", (mid_chg,))
            return 43

        cases: list[tuple[str, int, dict[str, str], Any, Any, str]] = [
            ("check_caller_refused", mid, {}, lambda _p: 41, lambda _fd, _sig: None, "not_admitted"),
            ("non_primary_refused", mid, work_env, lambda _p: 42, lambda _fd, _sig: None, "not_admitted"),
            ("claim_changed", mid_chg, prim_env, _mutate_claim_open, lambda _fd, _sig: None, "claim_changed"),
            (
                "esrch_at_signal",
                mid,
                prim_env,
                lambda _p: 44,
                lambda _fd, _sig: (_ for _ in ()).throw(OSError(errno.ESRCH, "gone")),
                "witness_gone",
            ),
            (
                "signal_refused",
                mid,
                prim_env,
                lambda _p: 45,
                lambda _fd, _sig: (_ for _ in ()).throw(OSError(errno.EPERM, "perm")),
                "signal_refused",
            ),
        ]

        for label, target_mid, call_env, open_fn, send_fn, expected_outcome in cases:
            events: list[str] = []

            def _close_fd(_fd: int, _ev: list[str] = events) -> None:
                _ev.append("close_fd")

            def _read_unit(u: str, _ev: list[str] = events, _lbl: str = label) -> dict[str, Any]:
                assert store._tx is None, f"{_lbl}: SQLite write tx still open during read_unit_state"
                with store.write("state") as check_tx:
                    assert check_tx.execute("SELECT 1").fetchone()[0] == 1
                _ev.append("read_unit_state")
                return {"unit": u, "active_state": "active", "sub_state": "running"}

            def _read_proc(*_a: Any, _ev: list[str] = events, _lbl: str = label, **_kw: Any) -> str:
                assert store._tx is None, f"{_lbl}: SQLite write tx still open during read_proc"
                _ev.append("read_proc")
                return "alive"

            res = oc_engine.stop_pass(
                store,
                target_mid,
                env=call_env,
                proc=proc_root,
                boot_id_path=boot_path,
                pidfd_open=open_fn,
                pidfd_send_signal=send_fn,
                close_fd=_close_fd,
                read_unit_state=_read_unit,
                read_proc=_read_proc,
            )
            assert res["outcome"] == expected_outcome, f"{label}: got {res['outcome']}"
            assert events == ["close_fd", "read_unit_state", "read_proc"], f"{label}: unexpected order {events}"
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- restart, status, pass/settle

def test_restart_synchronous_prints_systemds_reading_and_keeps_no_clock(tmp_path: Path) -> None:
    """WO 12 (F18): synchronous `sudo -n systemctl restart oc-engine.service` (no `--no-block`),
    captures OS job result, reads the five unit facts once with zero poll or timeout."""
    import inspect

    assert "--no-block" not in inspect.getsource(oc_engine.restart)

    seen_cmds: list[tuple[list[str], dict[str, Any]]] = []
    read_calls: list[tuple[str, bool]] = []

    def _run_ok(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_cmds.append((list(cmd), dict(kwargs)))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def _read_ok(name: str, is_user: bool) -> dict[str, Any]:
        read_calls.append((name, is_user))
        return {
            "ok": True,
            "unit": name,
            "active_state": "active",
            "sub_state": "running",
            "result": "success",
            "main_pid": 456,
            "invocation_id": "inv-r1",
        }

    res = oc_engine.restart(
        run=_run_ok,
        take_capture=lambda _why: {"outcome": "captured", "pid": 123, "path": str(tmp_path), "python": {}},
        read_unit=_read_ok,
    )
    assert len(seen_cmds) == 1
    assert seen_cmds[0][0] == ["sudo", "-n", "systemctl", "restart", "oc-engine.service"]
    assert "--no-block" not in seen_cmds[0][0]
    assert "timeout" not in seen_cmds[0][1]
    assert read_calls == [("oc-engine.service", False)]
    assert res["restart"]["ok"] is True
    assert res["restart"]["returncode"] == 0
    assert res["restart"]["unit"]["active_state"] == "active"
    assert res["restart"]["unit"]["sub_state"] == "running"
    assert res["restart"]["unit"]["result"] == "success"
    assert res["restart"]["unit"]["main_pid"] == 456
    assert res["restart"]["unit"]["invocation_id"] == "inv-r1"
    assert res["restart"]["ready_note"] is None
    words = oc_engine.restart_words(res)
    assert "Restarted (sudo -n systemctl restart oc-engine.service [exit 0])." in words
    assert "active=active" in words
    assert "sub=running" in words
    assert "result=success" in words
    assert "main_pid=456" in words
    assert "invocation=inv-r1" in words

    # Nonzero synchronous OS job failure is captured directly and followed by ONE unit read.
    fail_reads: list[tuple[str, bool]] = []
    res_fail = oc_engine.restart(
        run=lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, "", "Job for oc-engine.service failed."),
        take_capture=lambda _why: {"outcome": "captured", "pid": 123, "path": str(tmp_path), "python": {}},
        read_unit=lambda name, is_user: (
            fail_reads.append((name, is_user))
            or {
                "ok": True,
                "unit": name,
                "active_state": "failed",
                "sub_state": "failed",
                "result": "exit-code",
                "main_pid": None,
                "invocation_id": "inv-r2",
            }
        ),
    )
    assert fail_reads == [("oc-engine.service", False)]
    assert res_fail["restart"]["ok"] is False
    assert res_fail["restart"]["returncode"] == 1
    assert "Job for oc-engine.service failed." in (res_fail["restart"]["detail"] or "")
    words_fail = oc_engine.restart_words(res_fail)
    assert "NOT restarted" in words_fail
    assert "[exit 1]" in words_fail
    assert "active=failed" in words_fail
    assert "invocation=inv-r2" in words_fail


def test_status_shows_active_sub_result_nrestarts_invocation_and_probe_timeout_not_known(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_connect(*_a: Any, **_kw: Any) -> Any:
        raise socket.timeout("timed out")

    monkeypatch.setattr(socket, "create_connection", _fake_connect)
    rc = oc_engine.status(
        as_json=True,
        read_unit=lambda name, is_user: {
            "ok": True,
            "unit": name,
            "manager": "user" if is_user else "system",
            "load_state": "loaded",
            "active_state": "active",
            "sub_state": "running",
            "result": "success",
            "n_restarts": 2,
            "invocation_id": "inv-status-1",
            "main_pid": 777,
        },
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert "heartbeat" not in payload
    assert "fresh" not in payload
    assert payload["unit"]["active_state"] == "active"
    assert payload["unit"]["sub_state"] == "running"
    assert payload["unit"]["result"] == "success"
    assert payload["unit"]["n_restarts"] == 2
    assert payload["unit"]["invocation_id"] == "inv-status-1"
    assert all(p["state"] == "not known" for p in payload["probes"])


def test_pass_one_writes_only_as_engine(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager")
            _seed_session(tx, "cc-worker", engine="claude")
            row, _ = state_messages.insert_message(
                tx, key="k-po-e", kind="steer", sender="cc-primary", to="cc-worker", body="go", delivery="steer", now=1000.0
            )
            mid = int(row["id"])

        res = pass_one(
            store,
            mid,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda _eng, _p: {"status": "stdin_ended_mid_frame", "detail": "eof"},
            read_proc=lambda *_a, **_kw: "alive",
            capture_self_witness=lambda _pid: {"pid": 3001, "pid_start": 4001, "boot_id": "boot-test-1"},
            exts=CoreExtensions(hooks={}, store_modules={}, contexts={}, pieces=()),
            clock=lambda: 1010.0,
        )
        assert res["outcome"] == "not known"
        notices = store.read("SELECT sender FROM messages WHERE kind = 'notice'")
        assert len(notices) == 1
        assert notices[0]["sender"] == "engine"
    finally:
        store.close()


def _seed_protected_program_session(
    tx: Any,
    sid: str,
    *,
    engine: str,
    program: str,
    model: str | None,
    requested_model: str,
) -> None:
    generation = None if engine == "opencode" else 1
    pid = None if engine == "opencode" else 5101
    pid_start = None if engine == "opencode" else 7101
    boot_id = None if engine == "opencode" else "boot-test-1"
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
            seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, close_requested_at, close_requested_by,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, ?, NULL, NULL, 'worker',
            ?, ?, NULL, NULL,
            ?, ?, ?, ?, NULL, NULL, NULL,
            NULL, NULL, 0, NULL,
            0, NULL, NULL,
            NULL, NULL, NULL,
            1000.0, NULL, NULL, NULL,
            NULL, 'program', NULL, NULL, NULL,
            NULL, 0, NULL, NULL, NULL
        )""",
        (sid, engine, program, model, requested_model, generation, pid, pid_start, boot_id),
    )


def test_engine_cli_run_pass_and_pass_one_load_declared_catalog_for_protected_program(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO 2 upper half (F5): production oc_engine run/pass/pass-one load declared catalog without caller injection."""
    from engine import capture
    from engine import keeper as keeper_mod
    from engine.msg import store as msg_store_mod
    from engine.msg import worker as worker_mod
    from engine.purge import schema as purge_schema
    from engine.state import process as state_process

    db_path = tmp_path / "engine.sqlite3"
    seed_store = Store.open(db_path, create=True)
    try:
        state_schema.ensure(seed_store)
        supervision_schema.ensure(seed_store)
        purge_schema.ensure(seed_store)
        with seed_store.write("state") as tx:
            tx.execute(
                """INSERT INTO programs (
                    id, kind, title, started_at, started_by, excluded_families, lifecycle
                ) VALUES ('[ap:PR9001]', 'full', 'Protected Program', 1000.0, 'cc-primary', '["rule:no_chinese"]', 'open')"""
            )
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1)
            _seed_protected_program_session(
                tx, "cc-allowed", engine="claude", program="[ap:PR9001]",
                model="anthropic/claude-opus-5-5", requested_model="anthropic/claude-opus-5-5",
            )
            _seed_protected_program_session(
                tx, "ses_oc_allowed", engine="opencode", program="[ap:PR9001]",
                model=None, requested_model="openai/gpt-6-sol",
            )
            _seed_protected_program_session(
                tx, "agy-allowed", engine="antigravity", program="[ap:PR9001]",
                model="antigravity/gemini-4-neon", requested_model="antigravity/gemini-4-neon",
            )
            _seed_protected_program_session(
                tx, "ses_oc_excluded", engine="opencode", program="[ap:PR9001]",
                model=None, requested_model="ollama-cloud/deepseek-v4.1-flash",
            )
            m_claude, _ = state_messages.insert_message(
                tx, key="k-f5-cc", kind="steer", sender="cc-primary", to="cc-allowed",
                body="hello claude", delivery="steer", wake="now", now=1000.0,
            )
            m_oc, _ = state_messages.insert_message(
                tx, key="k-f5-oc", kind="steer", sender="cc-primary", to="ses_oc_allowed",
                body="hello opencode", delivery="steer", wake="now", now=1001.0,
            )
            m_neon, _ = state_messages.insert_message(
                tx, key="k-f5-agy", kind="steer", sender="cc-primary", to="agy-allowed",
                body="hello neon", delivery="steer", wake="now", now=1002.0,
            )
            m_excl, _ = state_messages.insert_message(
                tx, key="k-f5-excl", kind="steer", sender="cc-primary", to="ses_oc_excluded",
                body="blocked deepseek", delivery="steer", wake="now", now=1003.0,
            )
            ids = {
                "claude": int(m_claude["id"]),
                "opencode": int(m_oc["id"]),
                "neon": int(m_neon["id"]),
                "excluded": int(m_excl["id"]),
            }
    finally:
        seed_store.close()

    from engine.state import BoundFillerContext

    f5_ctx = BoundFillerContext(piece="F5", key_prefixes=("deadline:", "base-gone:"))
    orig_open = Store.open
    monkeypatch.setattr(Store, "open", classmethod(lambda cls, *_a, **_kw: orig_open(db_path)))
    monkeypatch.setattr(
        identity,
        "load_extension_fillers",
        lambda *_a, **_kw: CoreExtensions(hooks={}, store_modules={}, contexts={"F5": f5_ctx}, pieces=("F5",)),
    )
    monkeypatch.setattr(state_process, "read_process", lambda *_a, **_kw: "alive")
    monkeypatch.setattr(state_process, "capture_witness", lambda _pid: {"pid": 3001, "pid_start": 4001, "boot_id": "boot-test-1"})
    monkeypatch.setattr(worker_mod, "DEFAULT_HALT_LOCK", tmp_path / "no-halt.lock")
    monkeypatch.setattr(keeper_mod, "DEFAULT_HALT_LOCK", tmp_path / "no-halt.lock")
    monkeypatch.setattr(keeper_mod, "sd_notify", lambda _msg: None)
    monkeypatch.setattr(capture, "arm", lambda **_kw: {"armed": True, "signal": "SIGUSR2", "spool": str(tmp_path / "s.spool")})

    launched_cmds: list[list[str]] = []
    monkeypatch.setattr(
        msg_store_mod,
        "_default_launch_unit",
        lambda cmd: launched_cmds.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, "", ""),
    )

    # 1. Production `oc.sh engine pass` loads declared catalog and picks all 3 allowed holders (never the excluded one).
    orig_keeper_init = keeper_mod.Keeper.__init__
    seen_catalogs: list[Any] = []

    def _spy_keeper_init(self: Any, store: Any, *a: Any, **kw: Any) -> None:
        seen_catalogs.append(kw.get("catalog"))
        kw.setdefault("halt_lock_path", tmp_path / "no-halt.lock")
        kw.setdefault("read_proc", lambda *_a, **_kw: "alive")
        kw.setdefault("launch_unit", lambda cmd: launched_cmds.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, "", ""))
        kw.setdefault("notify", lambda _m: None)
        orig_keeper_init(self, store, *a, **kw)

    monkeypatch.setattr(keeper_mod.Keeper, "__init__", _spy_keeper_init)

    rc_pass = oc_engine._main(["pass"])
    assert rc_pass == 0
    assert seen_catalogs[-1] is not None and "models" in seen_catalogs[-1]
    launched_mids = {int(cmd[-1]) for cmd in launched_cmds}
    assert {ids["claude"], ids["opencode"], ids["neon"]}.issubset(launched_mids)
    assert ids["excluded"] not in launched_mids

    # 2. Production `oc.sh engine run --passes 1` loads declared catalog and passes it to Keeper.
    launched_cmds.clear()
    rc_run = oc_engine._main(["run", "--passes", "1"])
    assert rc_run == 0
    assert seen_catalogs[-1] is not None and "models" in seen_catalogs[-1]
    launched_mids_run = {int(cmd[-1]) for cmd in launched_cmds}
    assert {ids["claude"], ids["opencode"], ids["neon"]}.issubset(launched_mids_run)
    assert ids["excluded"] not in launched_mids_run

    # 3. Production `oc.sh engine pass-one <id>` loads declared catalog and claims/delivers Claude, OpenCode, and Neon.
    sent_hosts: list[tuple[str, dict[str, Any]]] = []
    sent_oc: list[tuple[str, str]] = []
    orig_pass_one = worker_mod.pass_one
    seen_po_catalogs: list[Any] = []

    def _spy_pass_one(store: Any, mid: Any, *a: Any, **kw: Any) -> dict[str, Any]:
        seen_po_catalogs.append(kw.get("catalog"))
        kw.setdefault("halt_lock_path", tmp_path / "no-halt.lock")
        kw.setdefault("read_proc", lambda *_a, **_kw: "alive")
        kw.setdefault("capture_self_witness", lambda _p: {"pid": 3001, "pid_start": 4001, "boot_id": "boot-test-1"})
        kw.setdefault("host_send", lambda eng, payload: sent_hosts.append((eng, dict(payload))) or {"status": "written"})
        kw.setdefault("opencode_prompt", lambda sid, text, **_k: sent_oc.append((sid, text)) or (200, {"ok": True}))
        return orig_pass_one(store, mid, *a, **kw)

    monkeypatch.setattr(worker_mod, "pass_one", _spy_pass_one)

    for key in ("claude", "opencode", "neon"):
        rc_po = oc_engine._main(["pass-one", str(ids[key])])
        assert rc_po == 0
        assert seen_po_catalogs[-1] is not None and "models" in seen_po_catalogs[-1]

    check_store = orig_open(db_path)
    try:
        states = {
            int(r["id"]): r["state"]
            for r in check_store.read("SELECT id, state FROM messages")
        }
        assert states[ids["claude"]] == "passed"
        assert states[ids["opencode"]] == "passed"
        assert states[ids["neon"]] == "passed"
        assert states[ids["excluded"]] == "waiting"
    finally:
        check_store.close()


def test_engine_cli_run_pass_and_pass_one_fail_loudly_on_corrupt_or_missing_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO 2 upper half (F5): corrupt or missing provider catalog raises ProviderDataError loudly on run/pass/pass-one."""
    import allocator_providers

    db_path = tmp_path / "engine.sqlite3"
    seed_store = Store.open(db_path, create=True)
    try:
        state_schema.ensure(seed_store)
        supervision_schema.ensure(seed_store)
    finally:
        seed_store.close()

    orig_open = Store.open
    monkeypatch.setattr(Store, "open", classmethod(lambda cls, *_a, **_kw: orig_open(db_path)))

    corrupt_path = tmp_path / "corrupt-providers.json"
    corrupt_path.write_text("{not valid json", encoding="utf-8")
    missing_path = tmp_path / "missing-providers.json"

    for bad_path in (corrupt_path, missing_path):
        monkeypatch.setattr(allocator_providers, "DATA_PATH", bad_path)
        for argv in (["run", "--passes", "1"], ["pass"], ["pass-one", "1"]):
            with pytest.raises(allocator_providers.ProviderDataError):
                oc_engine._main(argv)


def test_settle_one_records_once(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager")
            _seed_session(tx, "ses_oc1", engine="opencode")
            mid = _seed_passing_msg(
                tx, key="k-so-1", to="ses_oc1", claim_pid=9111, claim_start=9222, native_id="oc-nid-1"
            )

        r1 = settle_one(
            store,
            mid,
            opencode_inbox=lambda _sid: [{"id": "oc-nid-1"}],
            read_proc=lambda *_a, **_kw: "gone",
            clock=lambda: 1020.0,
        )
        r2 = settle_one(
            store,
            mid,
            opencode_inbox=lambda _sid: [{"id": "oc-nid-1"}],
            read_proc=lambda *_a, **_kw: "gone",
            clock=lambda: 1025.0,
        )
        assert r1["settled"] is True and r1["outcome"] == "passed"
        assert r2["settled"] is False and r2["outcome"] == "not_marked_passing"
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- capture 8-step pidfd (11-s11:176)

def test_capture_arm_opens_spool_before_sigusr2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """11-s11:176 — arm() opens keeper-<pid>.spool (O_CLOEXEC) BEFORE installing SIGUSR2."""
    import faulthandler
    import os
    from engine import capture

    events: list[tuple[str, Any]] = []
    real_open = os.open

    def _spy_open(path: Any, flags: int, mode: int = 0o777) -> int:
        events.append(("open_spool", Path(path).name))
        return real_open(path, flags, mode)

    def _spy_signal(sig: int, handler: Any) -> Any:
        events.append(("signal", sig))
        return signal.SIG_DFL

    def _spy_register(sig: int, **kwargs: Any) -> None:
        events.append(("faulthandler", sig))

    monkeypatch.setattr(os, "open", _spy_open)
    monkeypatch.setattr(signal, "signal", _spy_signal)
    monkeypatch.setattr(faulthandler, "register", _spy_register)
    prior_armed = dict(capture._ARMED)
    try:
        res = capture.arm(folder=tmp_path / "captures", context=lambda: {"pass": 1})
        assert res["armed"] is True
        assert events == [
            ("open_spool", f"keeper-{os.getpid()}.spool"),
            ("signal", signal.SIGUSR2),
            ("faulthandler", signal.SIGUSR2),
        ]
        # Clean up the descriptor created by the spy open.
        fd = capture._ARMED.get("fd")
        if isinstance(fd, int):
            os.close(fd)
    finally:
        capture._ARMED.clear()
        capture._ARMED.update(prior_armed)


def test_capture_rechecks_mainpid_after_pidfd_open_and_rejects_forked_child_reuse(tmp_path: Path) -> None:
    """11-s11:176 — Step 4 re-reads MainPID while pidfd is open and rejects changed/reused PID without signalling."""
    from engine import capture

    folder = tmp_path / "captures"
    folder.mkdir()
    (folder / "keeper-5555.spool").write_bytes(b"")
    main_pids = iter([5555, 6666])  # Step 1 sees 5555; Step 4 recheck sees 6666 (forked/recycled PID!)
    signalled: list[tuple[int, int]] = []
    closed: list[int] = []
    steps: list[str] = []

    def _read_main_pid() -> int:
        steps.append("read_main_pid")
        return next(main_pids)

    def _pidfd_open(pid: int, flags: int = 0) -> int:
        steps.append(f"pidfd_open:{pid}")
        return 77

    def _read_proc(path: Path | str) -> str:
        steps.append(f"proc:{path}")
        if str(path) == "/proc/self/fdinfo/77":
            return "Pid:\t5555\n"
        raise AssertionError(f"should fail at step 4 before reading {path}")

    res = capture.take(
        folder=folder,
        why="test",
        wait=0.1,
        read_main_pid=_read_main_pid,
        pidfd_open=_pidfd_open,
        pidfd_send_signal=lambda fd, sig: signalled.append((fd, sig)),
        read_proc_file=_read_proc,
        close_fd=closed.append,
    )
    assert res["outcome"] == capture.FAILED
    assert res["failure_code"] == capture.CAPTURE_TARGET_UNBOUND
    assert signalled == []
    assert closed == [77]
    assert steps == ["read_main_pid", "pidfd_open:5555", "proc:/proc/self/fdinfo/77", "read_main_pid"]


def test_capture_refuses_without_pidfd_no_os_kill_fallback_and_closes_fd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """11-s11:176 — Missing pidfd refuses capture_pidfd_unsupported with zero os.kill fallback; opened fd always closes."""
    import os
    from engine import capture

    folder = tmp_path / "captures"
    folder.mkdir()
    monkeypatch.setattr(os, "kill", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("os.kill must never be called")))

    r_no_open = capture.take(
        folder=folder,
        why="test",
        wait=0.1,
        read_main_pid=lambda: 5555,
        pidfd_open=None,
        pidfd_send_signal=lambda _fd, _sig: None,
    )
    assert r_no_open["outcome"] == capture.FAILED
    assert r_no_open["failure_code"] == capture.CAPTURE_PIDFD_UNSUPPORTED

    r_no_send = capture.take(
        folder=folder,
        why="test",
        wait=0.1,
        read_main_pid=lambda: 5555,
        pidfd_open=lambda _p, _f=0: 91,
        pidfd_send_signal=None,
    )
    assert r_no_send["outcome"] == capture.FAILED
    assert r_no_send["failure_code"] == capture.CAPTURE_PIDFD_UNSUPPORTED

    # Even when Step 7 fails after Step 2 opened fd=91, close_fd(91) MUST still run in finally.
    closed: list[int] = []
    fdinfo_reads = iter(["Pid:\t5555\n", "Pid:\t5555\n", "Pid:\t9999\n"])
    sigusr2_mask = f"{1 << (int(signal.SIGUSR2) - 1):016x}"
    (folder / "keeper-5555.spool").write_bytes(b"")

    def _read_proc(path: Path | str) -> str:
        s = str(path)
        if s == "/proc/self/fdinfo/91":
            return next(fdinfo_reads)
        if s == "/proc/5555/cgroup":
            return capture.EXPECTED_CGROUP + "\n"
        if s == "/proc/5555/status":
            return f"State:\tS (sleeping)\nSigCgt:\t{sigusr2_mask}\n"
        raise AssertionError(f"unexpected path: {s}")

    r_step7 = capture.take(
        folder=folder,
        why="test",
        wait=0.1,
        read_main_pid=lambda: 5555,
        pidfd_open=lambda _p, _f=0: 91,
        pidfd_send_signal=lambda *_a: (_ for _ in ()).throw(AssertionError("must not signal on step 7 mismatch")),
        read_proc_file=_read_proc,
        close_fd=closed.append,
    )
    assert r_step7["outcome"] == capture.FAILED
    assert r_step7["failure_code"] == capture.CAPTURE_TARGET_UNBOUND
    assert closed == [91]


def test_capture_fails_closed_on_unreadable_proc_or_sigcgt(tmp_path: Path) -> None:
    """11-s11:176 — Any unreadable /proc file or missing/corrupt SigCgt fails closed capture_proc_unreadable."""
    from engine import capture

    folder = tmp_path / "captures"
    folder.mkdir()
    (folder / "keeper-5555.spool").write_bytes(b"")

    # Case 1: unreadable /proc/5555/cgroup -> capture_proc_unreadable, fd closed, never signalled.
    closed1: list[int] = []

    def _proc_bad_cgroup(path: Path | str) -> str:
        s = str(path)
        if s == "/proc/self/fdinfo/44":
            return "Pid:\t5555\n"
        if s == "/proc/5555/cgroup":
            raise PermissionError("cannot read cgroup")
        raise AssertionError(s)

    r1 = capture.take(
        folder=folder,
        why="test",
        wait=0.1,
        read_main_pid=lambda: 5555,
        pidfd_open=lambda _p, _f=0: 44,
        pidfd_send_signal=lambda *_a: (_ for _ in ()).throw(AssertionError("must not signal")),
        read_proc_file=_proc_bad_cgroup,
        close_fd=closed1.append,
    )
    assert r1["outcome"] == capture.FAILED
    assert r1["failure_code"] == capture.CAPTURE_PROC_UNREADABLE
    assert closed1 == [44]

    # Case 2: missing or unparseable SigCgt -> capture_proc_unreadable (NEVER coerced to 0 / capture_not_armed!).
    for bad_status in ("State:\tS (sleeping)\n", "State:\tS (sleeping)\nSigCgt:\tZZZZ\n"):
        closed2: list[int] = []

        def _proc_bad_sigcgt(path: Path | str, _st: str = bad_status) -> str:
            s = str(path)
            if s == "/proc/self/fdinfo/45":
                return "Pid:\t5555\n"
            if s == "/proc/5555/cgroup":
                return capture.EXPECTED_CGROUP + "\n"
            if s == "/proc/5555/status":
                return _st
            raise AssertionError(s)

        r2 = capture.take(
            folder=folder,
            why="test",
            wait=0.1,
            read_main_pid=lambda: 5555,
            pidfd_open=lambda _p, _f=0: 45,
            pidfd_send_signal=lambda *_a: (_ for _ in ()).throw(AssertionError("must not signal")),
            read_proc_file=_proc_bad_sigcgt,
            close_fd=closed2.append,
        )
        assert r2["outcome"] == capture.FAILED
        assert r2["failure_code"] == capture.CAPTURE_PROC_UNREADABLE
        assert closed2 == [45]
