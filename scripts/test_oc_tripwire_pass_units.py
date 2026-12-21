"""Unit 8 O9 real-boundary Linux tests for scripts/oc_tripwire.py (Destination 2).

Covers all 34 locked Linux contract test IDs from 15-s15-FFE6L8.md:327-333, U8-P14
Type=notify / 3600 s literal + basis / ExecStopPost= proofs, Conductor -053 rulings
(signal.pidfd_send_signal only; OS pipe-namespace listing + single Connect(0)), and
AST/closure isolation checks.

Live safety: every test uses tmp_path, Store.memory(), and injected fake cgroup/proc/
systemd/socket/command hooks strictly; zero live cgroup.freeze, zero live signals, zero
live systemctl acts, zero live host/OpenCode connections, zero Windows popups, and zero
touches under /var/lib/oc-tripwire or /etc.
"""
from __future__ import annotations

import ast
import errno
import io
import json
import os
from pathlib import Path
import pwd
import signal
import socket
import subprocess
import sys
import threading
from typing import Any
import urllib.error
import urllib.request

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oc_engine  # noqa: E402
import oc_tripwire as tw  # noqa: E402
from engine import identity  # noqa: E402
from engine.operations import ensure as operations_ensure  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
from engine.supervision import UnitNotices, schema as supervision_schema  # noqa: E402

_REAL_POPUP = tw.popup
_CURRENT_USER = pwd.getpwuid(os.getuid()).pw_name
_CURRENT_UID = os.getuid()
_TEST_BOOT_ID = "11111111-2222-3333-4444-555555555555"


@pytest.fixture(autouse=True)
def _block_live_popup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent any test from spawning powershell.exe or showing a Windows dialog."""
    monkeypatch.setattr(tw, "popup", lambda cfg, title, text, **kw: "skipped (test)")


# ------------------------------------------------------------------------------ synthetic fixtures


def _make_registry(tmp_path: Path, extra_rows: str = "") -> Path:
    reg = tmp_path / "field_ownership.toml"
    reg.write_text(
        '[[units]]\n'
        'unit = "oc-tripwire.service"\n'
        'owner_unit = "unit8"\n'
        'manager = "system"\n'
        'class = "watchdog_daemon"\n\n'
        '[[units]]\n'
        'unit = "oc-archive-daily.service"\n'
        'owner_unit = "unit7"\n'
        'manager = "system"\n'
        'class = "timer_job"\n'
        'timer = "oc-archive-daily.timer"\n'
        'halt_class = "pause"\n\n'
        '[[units]]\n'
        'unit = "oc-user-pause.service"\n'
        'owner_unit = "unit9"\n'
        'manager = "user"\n'
        'class = "timer_job"\n'
        'timer = "oc-user-pause.timer"\n'
        'halt_class = "pause"\n\n'
        '[[units]]\n'
        'unit = "oc-infra-watch.service"\n'
        'owner_unit = "unit4"\n'
        'manager = "system"\n'
        'class = "timer_job"\n'
        'timer = "oc-infra-watch.timer"\n'
        'halt_class = "run"\n\n'
        '[[units]]\n'
        'unit = "oc-user-run.service"\n'
        'owner_unit = "unit6"\n'
        'manager = "user"\n'
        'class = "timer_job"\n'
        'timer = "oc-user-run.timer"\n'
        'halt_class = "run"\n'
        + extra_rows,
        encoding="utf-8",
    )
    return reg


def _make_cfg(tmp_path: Path, **extra: Any) -> tw.Config:
    folders = extra.pop("folders", [str(tmp_path / "zone")])
    for f in folders:
        os.makedirs(f, exist_ok=True)
    data: dict[str, Any] = {
        "mode": "halt",
        "user": _CURRENT_USER,
        "repo": str(REPO_ROOT),
        "state_dir": str(tmp_path / "state"),
        "folders": folders,
        "claude_socket": str(tmp_path / "absent-host.sock"),
        "opencode_service_json": str(tmp_path / "absent-opencode.json"),
        "opencode_base": "http://127.0.0.1:1",
    }
    data.update(extra)
    cfg_path = tmp_path / "sentinels.toml"
    cfg_path.write_text(f'mode = "{data["mode"]}"\n', encoding="utf-8")
    return tw.Config(str(cfg_path), data)


def _stat_line(pid: int, comm: str = "proc", state: str = "S", start_ticks: int = 1000) -> str:
    # 20 fields after ") ": index 0 is state, index 19 is starttime (field 22 of /proc/<pid>/stat).
    fields = [state] + ["0"] * 18 + [str(start_ticks), "0", "0"]
    return f"{pid} ({comm}) " + " ".join(fields) + "\n"


class _FakeCgroupRoot:
    """Synthetic cgroup v2 hierarchy rooted at tmp_path/cgroup."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "cgroup"
        self.tools_slice = self.root / tw.TOOLS_SLICE_REL
        self.tools_slice.mkdir(parents=True, exist_ok=True)
        (self.tools_slice / "cgroup.freeze").write_text("0\n", encoding="utf-8")
        (self.tools_slice / "cgroup.procs").write_text("", encoding="utf-8")
        self.writes: list[tuple[str, str]] = []

    def add_scope(self, session_key: str, scope_name: str, pids: list[int]) -> Path:
        sdir = self.tools_slice / f"engine-room-tools-{session_key}.slice" / scope_name
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "cgroup.procs").write_text("\n".join(str(p) for p in pids) + ("\n" if pids else ""), encoding="utf-8")
        (sdir / "cgroup.freeze").write_text("0\n", encoding="utf-8")
        (sdir / "cgroup.events").write_text("populated 1\nfrozen 0\n", encoding="utf-8")
        return sdir

    def on_freeze_write(self, scope_dir: Path, val: str) -> None:
        self.writes.append((scope_dir.name, val))
        (scope_dir / "cgroup.events").write_text(f"populated 1\nfrozen {val}\n", encoding="utf-8")


class _FakeProc:
    """Synthetic /proc tree + pidfd hook factory (never calls real os.pidfd_open or sends real signals)."""

    def __init__(self, tmp_path: Path, boot_id: str = _TEST_BOOT_ID) -> None:
        self.root = tmp_path / "proc"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "self" / "fdinfo").mkdir(parents=True, exist_ok=True)
        self.boot_id = boot_id
        self.boot_id_path = tmp_path / "boot_id"
        self.boot_id_path.write_text(boot_id + "\n", encoding="utf-8")
        self.next_fd = 500
        self.fd_to_pid: dict[int, int] = {}
        self.events: list[tuple[Any, ...]] = []
        self.signals: list[tuple[int, int]] = []
        self.open_errors: dict[int, BaseException] = {}
        self.fdinfo_overrides: dict[int, list[int | None]] = {}

    def add_proc(
        self,
        pid: int,
        *,
        uid: int = _CURRENT_UID,
        ppid: int = 1,
        cgroup: str = "/user.slice/user-1000.slice/session-1.scope",
        cwd: Path | str | None = None,
        fd_targets: dict[str, Path | str] | None = None,
        start_ticks: int = 1000,
        state: str = "S",
        cmdline: list[str] | None = None,
        omit_stat: bool = False,
    ) -> Path:
        pdir = self.root / str(pid)
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "status").write_text(
            f"Name:\tproc-{pid}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nPPid:\t{ppid}\n",
            encoding="utf-8",
        )
        (pdir / "cgroup").write_text(f"0::{cgroup}\n", encoding="utf-8")
        if not omit_stat:
            (pdir / "stat").write_text(_stat_line(pid, f"p{pid}", state=state, start_ticks=start_ticks), encoding="utf-8")
        if cwd is not None:
            cwd_link = pdir / "cwd"
            if cwd_link.exists() or cwd_link.is_symlink():
                cwd_link.unlink()
            os.symlink(os.fspath(cwd), cwd_link)
        fd_dir = pdir / "fd"
        fd_dir.mkdir(exist_ok=True)
        for fd_name, target in (fd_targets or {}).items():
            link = fd_dir / fd_name
            if link.exists() or link.is_symlink():
                link.unlink()
            os.symlink(os.fspath(target), link)
        if cmdline is not None:
            (pdir / "cmdline").write_bytes(b"\0".join(s.encode("utf-8") for s in cmdline) + b"\0")
        return pdir

    def pidfd_open(self, pid: int) -> int:
        self.events.append(("pidfd_open", pid))
        if pid in self.open_errors:
            raise self.open_errors[pid]
        if not (self.root / str(pid)).is_dir():
            raise ProcessLookupError(f"no such fake pid {pid}")
        fd = self.next_fd
        self.next_fd += 1
        self.fd_to_pid[fd] = pid
        (self.root / "self" / "fdinfo" / str(fd)).write_text(f"pos:\t0\nPid:\t{pid}\n", encoding="utf-8")
        return fd

    def read_fdinfo_pid(self, fd: int, *, proc_root: Path = Path("/proc")) -> int | None:
        pid = self.fd_to_pid.get(fd)
        self.events.append(("fdinfo", pid))
        if pid in self.fdinfo_overrides and self.fdinfo_overrides[pid]:
            return self.fdinfo_overrides[pid].pop(0)
        return tw.read_fdinfo_pid(fd, proc_root=proc_root)

    def pidfd_send_signal(self, fd: int, sig: int) -> None:
        pid = self.fd_to_pid[fd]
        self.events.append(("signal", pid, sig))
        self.signals.append((pid, sig))

    def close_fd(self, fd: int) -> None:
        pid = self.fd_to_pid.pop(fd, None)
        self.events.append(("close", pid))


def _fake_systemctl_factory(
    *,
    cgroups: dict[tuple[str, str], str] | None = None,
    unit_states: dict[tuple[str, str], tuple[str, str]] | None = None,
    pass_units_stdout: str = "",
    fail_calls: set[tuple[str, str, str]] | None = None,
    calls: list[tuple[str, tuple[str, ...]]] | None = None,
):
    cg_map = cgroups or {}
    st_map = unit_states or {}
    fails = fail_calls or set()
    log = calls if calls is not None else []

    def _run(cfg: tw.Config, scope: str, *args: str) -> subprocess.CompletedProcess:
        log.append((scope, args))
        if args[:3] == ("show", "-p", "ControlGroup"):
            unit = args[-1]
            if (scope, "ControlGroup", unit) in fails:
                return subprocess.CompletedProcess(list(args), 1, "", f"ControlGroup failed for {unit}")
            return subprocess.CompletedProcess(list(args), 0, cg_map.get((scope, unit), "") + "\n", "")
        if args[:3] == ("show", "-p", "LoadState,ActiveState"):
            unit = args[-1]
            if (scope, "show", unit) in fails:
                return subprocess.CompletedProcess(list(args), 1, "", f"systemd error on {unit}")
            load_st, act_st = st_map.get((scope, unit), ("loaded", "inactive"))
            return subprocess.CompletedProcess(list(args), 0, f"{load_st}\n{act_st}\n", "")
        if args[:1] == ("list-units",):
            return subprocess.CompletedProcess(list(args), 0, pass_units_stdout, "")
        if args and args[0] in ("stop", "start", "freeze", "thaw"):
            verb, unit = args[0], args[-1]
            if (scope, verb, unit) in fails:
                return subprocess.CompletedProcess(list(args), 1, "", f"{verb} failed for {unit}")
            return subprocess.CompletedProcess(list(args), 0, "", "")
        return subprocess.CompletedProcess(list(args), 0, "", "")

    return _run, log


def _attested_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Store:
    """Create Store.memory() with core+operations+supervision schemas and synthetic job:oc-tripwire cgroup attestation."""
    store = Store.memory()
    state_schema.ensure(store)
    operations_ensure(store)
    supervision_schema.ensure(store)
    cg = tmp_path / "self_cgroup"
    cg.write_text("0::/system.slice/oc-tripwire.service\n", encoding="utf-8")
    ns = tmp_path / "self_ns_cgroup"
    if ns.exists() or ns.is_symlink():
        ns.unlink()
    os.symlink(identity.INIT_CGROUP_NS, ns)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", REPO_ROOT / "config" / "field_ownership.toml")
    return store


def _seed_halted_incident(
    cfg: tw.Config,
    iid: str,
    *,
    witnesses: list[dict[str, Any]] | None = None,
    scopes: list[dict[str, Any]] | None = None,
    paused: dict[str, Any] | None = None,
    interrupt: dict[str, Any] | None = None,
    resume_started: dict[str, Any] | None = None,
    resume_phases: dict[str, Any] | None = None,
    write_halt_lock: bool = True,
) -> dict[str, Any]:
    inc_dir = Path(cfg.state_dir) / "incidents"
    inc_dir.mkdir(parents=True, exist_ok=True)
    rec_path = inc_dir / f"{iid}.json"
    inc: dict[str, Any] = {
        "id": iid,
        "mode": "halt",
        "drill": False,
        "status": "halted",
        "trips": [{"path": f"{cfg.folders[0]}/{cfg.name}", "folder": cfg.folders[0], "how": "deleted", "at": "2026-12-15T00:00:00.000Z"}],
        "zone": list(cfg.folders),
        "opened": "2026-12-15T00:00:00.000Z",
        "opened_epoch": 1797292800.0,
        "record_path": str(rec_path),
        "phases": {
            "freeze_scopes_1": {"status": "done", "scopes": list(scopes or [])},
            "stop_zone": {"status": "done", "skipped": False, "witnesses": list(witnesses or []), "unknown": []},
            "pause_timers": paused or {
                "status": "done",
                "planned_timers": [],
                "planned_services": [],
                "planned_pass_units": [],
                "stopped": [],
                "frozen": [],
                "pass_units_frozen": [],
                "not_found": [],
                "errors": [],
            },
            "interrupt": interrupt or {
                "status": "done",
                "claude": {"status": "done", "ok": True, "interrupted": [], "errors": []},
                "opencode": {"status": "done", "interrupted": [], "errors": []},
                "neon": {"status": "not_available", "interrupted": []},
            },
            "freeze_scopes_2": {"status": "done", "scopes": list(scopes or [])},
            "notice": {"status": "done", "message_id": 1, "key": f"tripwire:{iid}"},
            "popup": {"status": "skipped"},
        },
    }
    if resume_started is not None:
        inc["resume_started"] = resume_started
    if resume_phases is not None:
        inc["resume_phases"] = resume_phases
    tw.write_atomic(rec_path, json.dumps(inc, indent=1))
    if write_halt_lock:
        tw.write_atomic(
            cfg.halt_lock_path,
            json.dumps({"state": "halted", "incident": iid, "since": "2026-12-15T00:00:00.000Z", "record": str(rec_path)}),
        )
    return inc


# ------------------------------------------------------------------------------ 1-8: core freeze, pidfd, WAL, flock, closure


def test_freeze_targets_slice_and_zone_cwd_fd_only(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone_sub = zone / "sub"
    zone_sub.mkdir(parents=True)
    zone_file = zone / "plain.txt"
    zone_file.write_text("hi", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))

    # Route (a): only engine-room-tools-*.slice/oc-mem-*.scope leaves are frozen; parent slice & unrelated slices untouched.
    cg = _FakeCgroupRoot(tmp_path)
    s1 = cg.add_scope("ses1", "oc-mem-101.scope", [1101])
    unrelated = cg.root / "user.slice" / "oc-mem-unrelated.scope"
    unrelated.mkdir(parents=True)
    (unrelated / "cgroup.freeze").write_text("0\n", encoding="utf-8")
    (unrelated / "cgroup.events").write_text("frozen 0\n", encoding="utf-8")
    (unrelated / "cgroup.procs").write_text("9999\n", encoding="utf-8")

    fres = tw.freeze_scopes(cgroup_root=cg.root, on_freeze_write=cg.on_freeze_write)
    assert fres["status"] == "done"
    assert [s["name"] for s in fres["scopes"]] == ["oc-mem-101.scope"]
    assert (s1 / "cgroup.freeze").read_text(encoding="utf-8") == "1\n"
    assert (cg.tools_slice / "cgroup.freeze").read_text(encoding="utf-8") == "0\n"
    assert (unrelated / "cgroup.freeze").read_text(encoding="utf-8") == "0\n"

    # Rule (b): targets configured user outside tools slice with cwd or open DIR fd inside zone only.
    fp = _FakeProc(tmp_path)
    fp.add_proc(200, uid=_CURRENT_UID, ppid=1, cwd=outside)  # host
    fp.add_proc(301, uid=_CURRENT_UID, ppid=1, cwd=zone_sub)  # cwd in zone -> STOP
    fp.add_proc(302, uid=_CURRENT_UID, ppid=1, cwd=outside, fd_targets={"3": zone_sub})  # open dir fd in zone -> STOP
    fp.add_proc(303, uid=_CURRENT_UID, ppid=1, cwd=outside, fd_targets={"3": zone_file})  # regular file fd only -> SPARE
    fp.add_proc(304, uid=_CURRENT_UID, ppid=1, cwd=outside)  # outside zone -> SPARE
    fp.add_proc(305, uid=_CURRENT_UID + 1, ppid=1, cwd=zone)  # other uid -> SPARE
    fp.add_proc(306, uid=_CURRENT_UID, ppid=1, cgroup=f"{tw.TOOLS_SLICE_CGROUP}/engine-room-tools-ses1.slice/oc-mem-101.scope", cwd=zone)  # inside tools slice -> SPARE

    run_sys, _ = _fake_systemctl_factory()
    res = tw.stop_zone(
        cfg,
        [str(zone)],
        own_pids={os.getpid()},
        registry_path=reg,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (200, None),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    assert res["status"] == "done" and not res["skipped"]
    assert sorted(w["pid"] for w in res["witnesses"]) == [301, 302]
    assert sorted(fp.signals) == [(301, signal.SIGSTOP), (302, signal.SIGSTOP)]


def test_native_session_roots_never_frozen(tmp_path: Path) -> None:
    zone = tmp_path / "home"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))

    fp = _FakeProc(tmp_path)
    fp.add_proc(500, uid=_CURRENT_UID, ppid=1, cwd=zone)     # Claude host itself
    fp.add_proc(501, uid=_CURRENT_UID, ppid=500, cwd=zone)   # native Claude session root (child of host)
    fp.add_proc(502, uid=_CURRENT_UID, ppid=500, cwd=zone)   # native Neon session root (child of host)
    fp.add_proc(600, uid=_CURRENT_UID, ppid=1, cwd=zone)     # OpenCode server
    fp.add_proc(700, uid=_CURRENT_UID, ppid=1, cwd=zone)     # uncontained deleter in zone

    run_sys, _ = _fake_systemctl_factory()
    res = tw.stop_zone(
        cfg,
        [str(zone)],
        own_pids={os.getpid()},
        registry_path=reg,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (500, None),
        opencode_pid_fn=lambda _c: (600, None),
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    assert [w["pid"] for w in res["witnesses"]] == [700]
    assert fp.signals == [(700, signal.SIGSTOP)]


def test_pidfd_opened_before_any_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))

    fp = _FakeProc(tmp_path)
    fp.add_proc(800, uid=_CURRENT_UID, ppid=1, cwd=tmp_path)  # host
    fp.add_proc(801, uid=_CURRENT_UID, ppid=1, cwd=zone)      # target
    fp.add_proc(802, uid=_CURRENT_UID, ppid=1, cwd=zone)      # reused on second fdinfo check -> MUST NOT signal
    fp.fdinfo_overrides[802] = [802, 9999]

    trace: list[tuple[Any, ...]] = []
    real_read_status = tw._read_proc_status
    real_read_cgroup = tw._read_proc_cgroup
    real_check_zone = tw._check_zone_match

    def _traced_open(pid: int) -> int:
        trace.append(("pidfd_open", pid))
        return fp.pidfd_open(pid)

    def _traced_fdinfo(fd: int, *, proc_root: Path = Path("/proc")) -> int | None:
        pid = fp.fd_to_pid.get(fd)
        trace.append(("fdinfo", pid))
        return fp.read_fdinfo_pid(fd, proc_root=proc_root)

    def _traced_status(pid: int, *, proc_root: Path) -> dict[str, int]:
        trace.append(("status", pid))
        return real_read_status(pid, proc_root=proc_root)

    def _traced_cgroup(pid: int, *, proc_root: Path) -> str:
        trace.append(("cgroup", pid))
        return real_read_cgroup(pid, proc_root=proc_root)

    def _traced_zone(pid: int, z: list[str], *, proc_root: Path):
        trace.append(("zone", pid))
        return real_check_zone(pid, z, proc_root=proc_root)

    def _traced_sig(fd: int, sig: int) -> None:
        pid = fp.fd_to_pid[fd]
        trace.append(("sig", pid, sig))
        fp.pidfd_send_signal(fd, sig)

    monkeypatch.setattr(tw, "_read_proc_status", _traced_status)
    monkeypatch.setattr(tw, "_read_proc_cgroup", _traced_cgroup)
    monkeypatch.setattr(tw, "_check_zone_match", _traced_zone)

    run_sys, _ = _fake_systemctl_factory()
    res = tw.stop_zone(
        cfg,
        [str(zone)],
        own_pids={os.getpid()},
        registry_path=reg,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (800, None),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        pidfd_open_fn=_traced_open,
        pidfd_send_signal_fn=_traced_sig,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=_traced_fdinfo,
    )
    events_801 = [e for e in trace if len(e) >= 2 and e[1] == 801]
    assert events_801 == [
        ("pidfd_open", 801),
        ("fdinfo", 801),
        ("status", 801),
        ("cgroup", 801),
        ("zone", 801),
        ("fdinfo", 801),
        ("sig", 801, signal.SIGSTOP),
    ]
    # PID 802 failed second fdinfo Pid: check -> never signalled.
    assert [w["pid"] for w in res["witnesses"]] == [801]
    assert fp.signals == [(801, signal.SIGSTOP)]

    # Conductor -053 ruling: pidfd_send_signal delegates strictly to Python 3.12 signal.pidfd_send_signal (no libc.syscall).
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda fd, sig: sent.append((fd, sig)))
    tw.pidfd_send_signal(77, signal.SIGSTOP)
    assert sent == [(77, signal.SIGSTOP)]


def test_crash_mid_freeze_resume_conts_planned_witnesses(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg), interrupt_turns=False)
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    fp.add_proc(900, uid=_CURRENT_UID, ppid=1, cwd=tmp_path)
    fp.add_proc(901, uid=_CURRENT_UID, ppid=1, cwd=zone, start_ticks=4444)

    # Simulate crash right AFTER on_plan persisted status='planned' and BEFORE SIGSTOP could finish.
    def _crash_on_sig(_fd: int, _sig: int) -> None:
        raise RuntimeError("simulated mid-freeze crash")

    run_sys, _ = _fake_systemctl_factory()
    w1 = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (900, None),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        notify_cmd_fn=lambda _c, iid, kind: {"ok": True, "message_id": 10, "key": f"{kind}:{iid}"},
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=_crash_on_sig,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
        on_freeze_write=cg.on_freeze_write,
    )
    try:
        with pytest.raises(RuntimeError, match="simulated mid-freeze crash"):
            w1.trip([w1.trip_entry(cfg.sentinel(str(zone)), "deleted", 1797292800.0)])
    finally:
        w1.close()

    hl_state, iid, meta = tw.read_halt_lock_file(cfg.halt_lock_path)
    assert hl_state == "active" and iid is not None and meta is not None
    inc = tw.read_json_strict(meta["record"])
    assert inc["phases"]["stop_zone"]["witnesses"][0]["status"] == "planned"
    assert inc["phases"]["stop_zone"]["witnesses"][0]["pid"] == 901

    # Resume directly against the incident with a 'planned' witness still SIGCONTs it via fresh pidfd + I-9!
    req_id = tw.enqueue_resume_request(cfg, force=True, incident_id=iid, requester="test-op")
    w2 = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (900, None),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        notify_cmd_fn=lambda _c, _iid, kind: {"ok": True, "message_id": 11, "key": f"{kind}:{_iid}"},
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
        on_freeze_write=cg.on_freeze_write,
    )
    try:
        resp = w2.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json"))
    finally:
        w2.close()

    assert resp["status"] == "resumed"
    assert (901, signal.SIGCONT) in fp.signals
    assert not os.path.exists(cfg.halt_lock_path)


def test_resume_unlinks_halt_lock_last_and_only_its_incident(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    _seed_halted_incident(cfg, "INC-LAST-1")

    lock_seen_at: dict[str, bool] = {}

    def _notify(_c: tw.Config, iid: str, kind: str) -> dict[str, Any]:
        lock_seen_at[kind] = os.path.exists(cfg.halt_lock_path)
        return {"ok": True, "message_id": 20, "key": f"{kind}:{iid}"}

    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=_notify,
        peers_cmd_fn=lambda _c: [],
        on_freeze_write=cg.on_freeze_write,
    )
    try:
        req_id = tw.enqueue_resume_request(cfg, force=True, incident_id="INC-LAST-1")
        resp = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json"))
    finally:
        w.close()

    assert resp["status"] == "resumed"
    assert lock_seen_at == {"resume-intent": True, "resume-outcome": True}
    assert not os.path.exists(cfg.halt_lock_path)

    # Part 2: if halt.lock changes to a DIFFERENT incident right before unlink, NEVER unlink it!
    _seed_halted_incident(cfg, "INC-OURS")

    def _swap_lock_during_outcome(_c: tw.Config, iid: str, kind: str) -> dict[str, Any]:
        if kind == "resume-outcome":
            tw.write_atomic(
                cfg.halt_lock_path,
                json.dumps({"state": "halted", "incident": "INC-OTHER", "since": "T", "record": "/x.json"}),
            )
        return {"ok": True, "message_id": 21, "key": f"{kind}:{iid}"}

    w2 = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=_swap_lock_during_outcome,
        peers_cmd_fn=lambda _c: [],
        on_freeze_write=cg.on_freeze_write,
    )
    try:
        req2 = tw.enqueue_resume_request(cfg, force=True, incident_id="INC-OURS")
        resp2 = w2.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req2}.json"))
    finally:
        w2.close()

    assert resp2["status"] == "stopped" and resp2["phase"] == "unlink_halt_lock"
    assert tw.read_halt_lock_file(cfg.halt_lock_path)[:2] == ("active", "INC-OTHER")


def test_trip_and_resume_serialized_by_flock(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg), interrupt_turns=False)
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    _seed_halted_incident(cfg, "INC-FLOCK")
    req_id = tw.enqueue_resume_request(cfg, force=True, incident_id="INC-FLOCK")
    req_path = os.path.join(cfg.state_dir, "resume", f"{req_id}.json")

    order: list[str] = []
    started = threading.Event()
    finished = threading.Event()
    result_box: list[dict[str, Any]] = []

    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=lambda _c, iid, kind: (order.append(f"resume:{kind}"), {"ok": True, "message_id": 1, "key": f"{kind}:{iid}"})[1],
        peers_cmd_fn=lambda _c: [],
        on_freeze_write=cg.on_freeze_write,
    )

    def _run_resume() -> None:
        started.set()
        result_box.append(w.resume_requested(req_path))
        finished.set()

    try:
        with tw._TripwireLock(cfg.lock_path):
            order.append("holder_locked")
            t = threading.Thread(target=_run_resume)
            t.start()
            assert started.wait(timeout=5.0)
            # While flock is held by another open file description, resume cannot enter or finish.
            assert not finished.wait(timeout=0.05)
            assert order == ["holder_locked"]
            order.append("holder_releasing")
        t.join(timeout=5.0)
        assert not t.is_alive()
    finally:
        w.close()

    assert result_box and result_box[0]["status"] == "resumed"
    assert order[:4] == ["holder_locked", "holder_releasing", "resume:resume-intent", "resume:resume-outcome"]


def test_installed_closure_pinned_sha_and_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    commit = "1" * 40
    tree_sha = "2" * 40
    pub_root = tmp_path / "pub"
    (pub_root / "scripts" / "engine" / "state").mkdir(parents=True)
    (pub_root / "config").mkdir(parents=True)
    (pub_root / "scripts" / "oc_tripwire.py").write_bytes((SCRIPTS_DIR / "oc_tripwire.py").read_bytes())
    (pub_root / "scripts" / "engine" / "state" / "process.py").write_bytes((SCRIPTS_DIR / "engine" / "state" / "process.py").read_bytes())
    (pub_root / "config" / "field_ownership.toml").write_bytes((REPO_ROOT / "config" / "field_ownership.toml").read_bytes())
    (pub_root / ".published-source.json").write_text(
        json.dumps({
            "schema": 1,
            "repository": "opencode-companion",
            "remote": "origin",
            "branch": "main",
            "commit": commit,
            "tree": tree_sha,
            "root": str(pub_root.resolve()),
            "checkout": str(pub_root.resolve()),
            "mode": "published",
        }),
        encoding="utf-8",
    )

    dest_root = tmp_path / "root"
    assert tw.install("halt", str(dest_root), _CURRENT_USER, str(REPO_ROOT), source={"commit": commit, "root": str(pub_root)}) == 0

    install_dir = dest_root / "usr" / "local" / "lib" / "oc-tripwire"
    commit_dir = install_dir / "commits" / commit
    for rel_dst, rel_src in tw.CLOSURE_FILES:
        assert (commit_dir / rel_dst).read_bytes() == (pub_root / rel_src).read_bytes()

    # Clean python3 -I import check on the installed closure passes without checkout/PYTHONPATH.
    imp_ok, imp_msg = tw.verify_closure_isolated_import(commit_dir)
    assert imp_ok, imp_msg

    # Fail-closed install refusal on bad registry BEFORE writing anything.
    bad_reg = tmp_path / "bad.toml"
    bad_reg.write_text("units = []\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="unit registry validation failed"):
        tw.install("halt", str(tmp_path / "bad_root"), _CURRENT_USER, str(REPO_ROOT), source={"commit": commit, "root": str(pub_root)}, registry_path=bad_reg)
    assert not (tmp_path / "bad_root").exists()

    # Honest status(): exits 0 when active, closure SHAs match C, python3 -I passes, watches armed, no halt.
    zone = tmp_path / "zone"
    zone.mkdir()
    sent = zone / tw.SENTINEL_NAME
    sent.write_text("sentinel", encoding="utf-8")
    cfg = _make_cfg(tmp_path, folders=[str(zone)], windows_folders=[])
    fp = _FakeProc(tmp_path)
    fp.add_proc(
        4242,
        uid=0,
        ppid=1,
        cmdline=["/usr/bin/python3", "-I", str(commit_dir / "oc_tripwire.py"), "--config", cfg.path, "watch"],
    )
    z_st = os.stat(zone)
    s_st = os.stat(sent)
    watches = [
        {"wd": 1, "ino": z_st.st_ino, "sdev": tw.kernel_dev_for_stat(z_st), "mask": tw.FOLDER_MASK},
        {"wd": 2, "ino": s_st.st_ino, "sdev": tw.kernel_dev_for_stat(s_st), "mask": tw.SENTINEL_MASK},
    ]

    def _status_sys(_c: tw.Config, _scope: str, *args: str) -> subprocess.CompletedProcess:
        if args == ("is-active", "oc-tripwire.service"):
            return subprocess.CompletedProcess(list(args), 0, "active\n", "")
        if args == ("show", "-p", "MainPID", "--value", "oc-tripwire.service"):
            return subprocess.CompletedProcess(list(args), 0, "4242\n", "")
        raise AssertionError(args)

    rc = tw.status(
        cfg,
        install_dir=install_dir,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        source_root=pub_root,
        run_systemctl=_status_sys,
        linux_watches_fn=lambda _pid: watches,
    )
    out = capsys.readouterr().out
    assert rc == 0, out
    assert f"Published snapshot: commit {commit} matches" in out
    assert "Linux closure python3 -I import: ok" in out

    # Tamper one closure file -> status() detects SHA mismatch and exits 1.
    (commit_dir / "config" / "field_ownership.toml").write_text("# drifted\n", encoding="utf-8")
    rc_bad = tw.status(
        cfg,
        install_dir=install_dir,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        source_root=pub_root,
        run_systemctl=_status_sys,
        linux_watches_fn=lambda _pid: watches,
    )
    out_bad = capsys.readouterr().out
    assert rc_bad == 1
    assert "Closure SHA mismatch on config/field_ownership.toml" in out_bad


def test_no_armed_json_no_debounce_no_wsl_interop_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    (zone / tw.SENTINEL_NAME).write_text("x", encoding="utf-8")
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, mode="observe", folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    run_sys, _ = _fake_systemctl_factory()

    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=lambda _c, iid, kind: {"ok": True, "message_id": 1, "key": f"{kind}:{iid}"},
        peers_cmd_fn=lambda _c: [],
    )
    try:
        w.rearm()
        assert not (Path(cfg.state_dir) / "armed.json").exists()
        # No 120s observe merge / no 60s debounce: two consecutive trips create two distinct incidents.
        i1 = w.trip([w.trip_entry(cfg.sentinel(str(zone)), "deleted", 1797292800.0)])
        i2 = w.trip([w.trip_entry(cfg.sentinel(str(zone)), "deleted", 1797292805.0)])
        assert i1 is not None and i2 is not None and i1["id"] != i2["id"]
    finally:
        w.close()

    # user_env never reads ambient WSL_INTEROP; popup skips when /run/WSL/1_interop absent.
    monkeypatch.setenv("WSL_INTEROP", "/run/WSL/999_interop")
    env = tw.user_env(cfg)
    assert "WSL_INTEROP" not in env
    assert _REAL_POPUP(cfg, "T", "B", interop_path=str(tmp_path / "absent_interop")).startswith("skipped")

    # Config refuses windows_folders without explicit distro (no WSL_DISTRO_NAME fallback).
    monkeypatch.setenv("WSL_DISTRO_NAME", "AmbientDistro")
    with pytest.raises(ValueError, match="explicit configured distro"):
        _make_cfg(tmp_path, windows_folders=["/mnt/e/test"])


# ------------------------------------------------------------------------------ 9-17: Route (a) pass 1 & 2, host exclusions, rebind, notices


def test_per_scope_freeze_pass1_and_pass2_leaves_new_recovery_scopes_unfrozen(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg), interrupt_turns=True)
    cg = _FakeCgroupRoot(tmp_path)
    pre_scope = cg.add_scope("ses-a", "oc-mem-pre.scope", [1001, 1002])  # forked child shares scope atomically
    fp = _FakeProc(tmp_path)
    fp.add_proc(500, uid=_CURRENT_UID, ppid=1, cwd=tmp_path)

    mid_scope_box: list[Path] = []
    timeline: list[str] = []

    def _run_user_interrupt(_c: tw.Config, argv: list[str], **_kw: Any) -> subprocess.CompletedProcess:
        assert "_claude-interrupt" in argv
        timeline.append("interrupt")
        # Scope spawned by an active turn during interrupt window -> MUST be caught by pass 2 BEFORE notice!
        mid_scope_box.append(cg.add_scope("ses-a", "oc-mem-mid.scope", [1003]))
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "interrupted": ["cc-1"], "errors": []}), "")

    def _notify(_c: tw.Config, iid: str, kind: str) -> dict[str, Any]:
        timeline.append(f"notify:{kind}")
        # Both pass 1 and pass 2 scopes MUST already be frozen before notice is sent.
        assert (pre_scope / "cgroup.freeze").read_text(encoding="utf-8") == "1\n"
        assert (mid_scope_box[0] / "cgroup.freeze").read_text(encoding="utf-8") == "1\n"
        return {"ok": True, "message_id": 5, "key": f"tripwire:{iid}"}

    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        run_user_fn=_run_user_interrupt,
        host_peer_fn=lambda _c: (500, None),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        notify_cmd_fn=_notify,
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
        on_freeze_write=cg.on_freeze_write,
    )
    try:
        inc = w.trip([w.trip_entry(cfg.sentinel(str(zone)), "deleted", 1797292800.0)])
    finally:
        w.close()

    assert inc is not None
    assert [s["name"] for s in inc["phases"]["freeze_scopes_1"]["scopes"]] == ["oc-mem-pre.scope"]
    assert {s["name"] for s in inc["phases"]["freeze_scopes_2"]["scopes"]} == {"oc-mem-pre.scope", "oc-mem-mid.scope"}
    assert timeline == ["interrupt", "notify:trip"]
    # Parent engine-room-tools.slice NEVER frozen -> new recovery scope created after notice stays unfrozen!
    assert (cg.tools_slice / "cgroup.freeze").read_text(encoding="utf-8") == "0\n"
    rec_scope = cg.add_scope("recovery", "oc-mem-recovery.scope", [2001])
    assert (rec_scope / "cgroup.freeze").read_text(encoding="utf-8") == "0\n"


def test_host_and_its_children_never_stopped(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))

    # Prove real kernel SO_PEERCRED read on a private tmp_path Unix socket returns our own PID.
    sock_path = tmp_path / "fake_host.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(1)
    accepted: list[socket.socket] = []
    accept_t = threading.Thread(target=lambda: accepted.append(srv.accept()[0]))
    accept_t.start()
    try:
        peer = tw.read_host_peer_pid(str(sock_path))
    finally:
        accept_t.join(timeout=5.0)
        for s in accepted:
            s.close()
        srv.close()
    assert peer["pid"] == os.getpid() and peer["uid"] == os.getuid()

    fp = _FakeProc(tmp_path)
    fp.add_proc(1000, uid=_CURRENT_UID, ppid=1, cwd=zone)     # Claude host
    fp.add_proc(1001, uid=_CURRENT_UID, ppid=1000, cwd=zone)  # direct child 1
    fp.add_proc(1002, uid=_CURRENT_UID, ppid=1000, cwd=zone)  # direct child 2
    fp.add_proc(1003, uid=_CURRENT_UID, ppid=1, cwd=zone)     # orphaned deleter in zone -> STOP

    run_sys, _ = _fake_systemctl_factory()
    res = tw.stop_zone(
        cfg,
        [str(zone)],
        own_pids={os.getpid()},
        registry_path=reg,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (1000, None),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    assert [w["pid"] for w in res["witnesses"]] == [1003]
    assert fp.signals == [(1003, signal.SIGSTOP)]


def test_zone_skipped_when_host_peer_unreadable(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg), interrupt_turns=False)
    cg = _FakeCgroupRoot(tmp_path)
    scope = cg.add_scope("ses-1", "oc-mem-1.scope", [3001])
    fp = _FakeProc(tmp_path)
    fp.add_proc(2001, uid=_CURRENT_UID, ppid=1, cwd=zone)

    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (None, "ECONNREFUSED host.sock"),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        notify_cmd_fn=lambda _c, iid, kind: {"ok": True, "message_id": 1, "key": f"{kind}:{iid}"},
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
        on_freeze_write=cg.on_freeze_write,
    )
    try:
        inc = w.trip([w.trip_entry(cfg.sentinel(str(zone)), "deleted", 1797292800.0)])
    finally:
        w.close()

    assert inc is not None
    sz = inc["phases"]["stop_zone"]
    assert sz["skipped"] is True and sz["status"] == "not known"
    assert "native roots could not be told apart" in sz["reason"]
    assert fp.events == [] and fp.signals == []
    # Route (a) still froze running command scopes!
    assert (scope / "cgroup.freeze").read_text(encoding="utf-8") == "1\n"


def test_startup_after_resume_started_stops_nothing(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    scope = cg.add_scope("ses-1", "oc-mem-1.scope", [4001])
    fp = _FakeProc(tmp_path)
    fp.add_proc(4002, uid=_CURRENT_UID, ppid=1, cwd=zone)

    _seed_halted_incident(
        cfg,
        "INC-RESUMING",
        witnesses=[{"pid": 4002, "pid_start": 1000, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "planned"}],
        resume_started={"at": "2026-12-15T00:05:00Z", "request_id": "R1", "kill_pids": [], "force": True, "requester": "op"},
        resume_phases={"killed": {"status": "done"}, "notice_confirmed": {"status": "done"}},
    )
    # Also mark freeze_scopes_1 pending to verify startup STILL stops nothing when resume_started exists.
    inc_path = Path(cfg.state_dir) / "incidents" / "INC-RESUMING.json"
    inc = tw.read_json_strict(inc_path)
    inc["phases"]["freeze_scopes_1"] = {"status": "pending"}
    inc["phases"]["stop_zone"]["status"] = "pending"
    tw.write_atomic(inc_path, json.dumps(inc, indent=1))

    run_sys, sys_calls = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (_ for _ in ()).throw(AssertionError("must not query host")),
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
        on_freeze_write=cg.on_freeze_write,
    )
    try:
        w.complete_startup()
    finally:
        w.close()

    assert cg.writes == []
    assert (scope / "cgroup.freeze").read_text(encoding="utf-8") == "0\n"
    assert fp.events == [] and fp.signals == []
    assert sys_calls == []


def test_resumed_signal_rebinds_witness(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    fp.add_proc(5001, uid=_CURRENT_UID, ppid=1, cwd=zone, start_ticks=1111)  # live match -> KILL
    fp.add_proc(5002, uid=_CURRENT_UID, ppid=1, cwd=zone, start_ticks=2222)  # live match -> CONT
    fp.add_proc(5003, uid=_CURRENT_UID, ppid=1, cwd=zone, start_ticks=9999)  # PID reused (different start_ticks) -> gone
    # 5004 absent from proc -> gone; 5005 different boot_id -> gone
    fp.add_proc(5005, uid=_CURRENT_UID, ppid=1, cwd=zone, start_ticks=5555)

    _seed_halted_incident(
        cfg,
        "INC-REBIND",
        witnesses=[
            {"pid": 5001, "pid_start": 1111, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"},
            {"pid": 5002, "pid_start": 2222, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"},
            {"pid": 5003, "pid_start": 3333, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"},
            {"pid": 5004, "pid_start": 4444, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"},
            {"pid": 5005, "pid_start": 5555, "boot_id": "other-boot-id", "matched_path": str(zone), "status": "stopped"},
        ],
    )
    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=lambda _c, iid, kind: {"ok": True, "message_id": 1, "key": f"{kind}:{iid}"},
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    try:
        req_id = tw.enqueue_resume_request(cfg, kill_pids=[5001], force=True, incident_id="INC-REBIND")
        resp = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json"))
    finally:
        w.close()

    assert resp["status"] == "resumed"
    assert fp.signals == [(5001, signal.SIGKILL), (5002, signal.SIGCONT)]
    inc = tw.read_json_strict(Path(cfg.state_dir) / "incidents" / "INC-REBIND.json")
    by_pid = {r["pid"]: r["outcome"] for r in inc["resume_phases"]["continued"]["results"]}
    assert by_pid == {5001: "killed", 5002: "continued", 5003: "gone", 5004: "gone", 5005: "gone"}


def test_resume_notice_before_any_release(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    scope = cg.add_scope("s1", "oc-mem-7.scope", [6001])
    (scope / "cgroup.freeze").write_text("1\n", encoding="utf-8")
    (scope / "cgroup.events").write_text("frozen 1\n", encoding="utf-8")
    fp = _FakeProc(tmp_path)
    fp.add_proc(6002, uid=_CURRENT_UID, ppid=1, cwd=zone, start_ticks=6002)

    _seed_halted_incident(
        cfg,
        "INC-ORDER",
        witnesses=[{"pid": 6002, "pid_start": 6002, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"}],
        scopes=[{"scope": str(scope), "name": "oc-mem-7.scope", "pids": [6001], "status": "frozen"}],
        paused={
            "status": "done",
            "stopped": [{"unit": "oc-archive-daily.timer", "manager": "system", "status": "stopped"}],
            "frozen": [{"unit": "oc-archive-daily.service", "manager": "system", "status": "frozen"}],
            "pass_units_frozen": [{"unit": "oc-pass-99-1.service", "manager": "user", "status": "frozen"}],
            "planned_timers": [],
            "planned_services": [],
            "planned_pass_units": [],
            "not_found": [],
            "errors": [],
        },
    )

    events: list[str] = []

    def _notify(_c: tw.Config, iid: str, kind: str) -> dict[str, Any]:
        events.append(f"notify:{kind}")
        return {"ok": True, "message_id": 30, "key": f"{kind}:{iid}"}

    def _sig(fd: int, sig: int) -> None:
        events.append(f"sig:{sig.name}")
        fp.pidfd_send_signal(fd, sig)

    def _freeze_wr(sdir: Path, val: str) -> None:
        events.append(f"scope:{sdir.name}:{val}")
        cg.on_freeze_write(sdir, val)

    def _sys(_c: tw.Config, scope_mgr: str, *args: str) -> subprocess.CompletedProcess:
        events.append(f"sys:{scope_mgr}:{args[0]}:{args[-1]}")
        return subprocess.CompletedProcess(list(args), 0, "", "")

    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=_sys,
        notify_cmd_fn=_notify,
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=_sig,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
        on_freeze_write=_freeze_wr,
    )
    try:
        req_id = tw.enqueue_resume_request(cfg, force=True, incident_id="INC-ORDER")
        resp = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json"))
    finally:
        w.close()

    assert resp["status"] == "resumed"
    intent_i = events.index("notify:resume-intent")
    outcome_i = events.index("notify:resume-outcome")
    assert intent_i == 0
    for release_ev in (
        "sig:SIGCONT",
        "scope:oc-mem-7.scope:0",
        "sys:user:thaw:oc-pass-99-1.service",
        "sys:system:thaw:oc-archive-daily.service",
        "sys:system:start:oc-archive-daily.timer",
    ):
        assert intent_i < events.index(release_ev) < outcome_i


def test_unknown_witness_not_signalled_and_named(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    fp.open_errors[7001] = PermissionError("EPERM on pidfd_open")

    _seed_halted_incident(
        cfg,
        "INC-UNK",
        witnesses=[{"pid": 7001, "pid_start": 7001, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"}],
    )
    notices: dict[str, str] = {}

    def _notify(c: tw.Config, iid: str, kind: str) -> dict[str, Any]:
        inc = tw.read_json_strict(Path(c.state_dir) / "incidents" / f"{iid}.json")
        notices[kind] = tw.compose_resume_intent(c, inc) if kind == "resume-intent" else tw.compose_resume_outcome(c, inc)
        return {"ok": True, "message_id": 40, "key": f"{kind}:{iid}"}

    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=_notify,
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    try:
        req_id = tw.enqueue_resume_request(cfg, force=False, incident_id="INC-UNK")
        resp = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json"))
    finally:
        w.close()

    assert resp["status"] == "resumed"
    assert fp.signals == []
    inc = tw.read_json_strict(Path(cfg.state_dir) / "incidents" / "INC-UNK.json")
    assert inc["resume_phases"]["continued"]["results"][0]["outcome"] == "not known (not signalled)"
    assert "Left stopped" in notices["resume-outcome"]
    assert "PID 7001" in notices["resume-outcome"] and "not known (not signalled)" in notices["resume-outcome"]


def test_force_never_signals_unverified(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    # Corrupt /proc/7101/stat so I-9 read_process answers 'not known'.
    fp.add_proc(7101, uid=_CURRENT_UID, ppid=1, cwd=zone, omit_stat=True)
    (fp.root / "7101" / "stat").write_text("corrupted-stat-line\n", encoding="utf-8")

    _seed_halted_incident(
        cfg,
        "INC-FORCE-UNV",
        witnesses=[
            {"pid": 7101, "pid_start": 7101, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"},
            {"pid": 7102, "pid_start": None, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"},
        ],
    )
    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=lambda _c, iid, kind: {"ok": True, "message_id": 41, "key": f"{kind}:{iid}"},
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    try:
        req_id = tw.enqueue_resume_request(cfg, kill_pids=[7101], force=True, incident_id="INC-FORCE-UNV")
        resp = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json"))
    finally:
        w.close()

    assert resp["status"] == "resumed"
    assert fp.signals == []
    inc = tw.read_json_strict(Path(cfg.state_dir) / "incidents" / "INC-FORCE-UNV.json")
    assert inc["resume_phases"]["killed"]["results"][0]["outcome"] == "not known (not signalled)"
    assert all(r["outcome"] == "not known (not signalled)" for r in inc["resume_phases"]["continued"]["results"])


def test_trip_notice_says_b_skipped(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    cfg = _make_cfg(tmp_path, folders=[str(zone)])
    inc = _seed_halted_incident(cfg, "INC-BSKIP", write_halt_lock=False)
    inc["phases"]["stop_zone"] = {
        "status": "not known",
        "skipped": True,
        "reason": "native roots could not be told apart (ECONNREFUSED host.sock)",
        "host_error": "ECONNREFUSED host.sock",
        "witnesses": [],
        "unknown": [],
    }
    _, _, body = tw.compose_messages(cfg, inc)
    assert (
        f"processes working in {zone} outside the tools slice were not stopped: "
        "the Claude host's identity could not be read (ECONNREFUSED host.sock)"
    ) in body


# ------------------------------------------------------------------------------ 18-27: U8-P14 daemon, notices, resume front end, WAL


def test_tripwire_quiet_wake_notifies(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    (zone / tw.SENTINEL_NAME).write_text("x", encoding="utf-8")
    cfg = _make_cfg(tmp_path, folders=[str(zone)])
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)

    notifies: list[str] = []
    completed_pass_calls: list[str] = []
    read_timeouts: list[float | None] = []
    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        completed_pass_cmd_fn=lambda _c: (completed_pass_calls.append("called"), {"ok": True, "published": False, "action": "noop"})[1],
        sd_notify_fn=lambda state: notifies.append(state),
    )

    def _fake_read(timeout: float | None = None) -> list[tuple[int, int, str]]:
        read_timeouts.append(timeout)
        return []

    w.ino.read = _fake_read  # type: ignore[method-assign]
    try:
        w.run(max_passes=2)
    finally:
        w.close()

    assert tw.QUIET_WAKE_S == 60.0
    assert read_timeouts == [60.0, 60.0]
    assert completed_pass_calls == ["called"]
    assert notifies == ["READY=1", "WATCHDOG=1", "WATCHDOG=1"]
    assert list((Path(cfg.state_dir) / "incidents").glob("*.json")) == []

    # Real sd_notify over a private AF_UNIX SOCK_DGRAM socket.
    dgram_path = tmp_path / "notify.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(str(dgram_path))
    try:
        assert tw.sd_notify("WATCHDOG=1", notify_socket=str(dgram_path)) is True
        assert srv.recv(64) == b"WATCHDOG=1"
    finally:
        srv.close()

    # U8-P14 UNIT_TEMPLATE: Type=notify, NotifyAccess=main, 3600 s literals + basis, ExecStopPost=, zero infinity/check-unit.
    unit = tw.UNIT_TEMPLATE.format(install=tw.INSTALL_DIR, commit="a" * 40, config=tw.DEFAULT_CONFIG)
    for required in (
        "Type=notify",
        "NotifyAccess=main",
        "WatchdogSec=3600",
        "TimeoutStartSec=3600",
        "TimeoutStopSec=3600",
        "TimeoutAbortSec=3600",
        "[ap:ERSQ0A]",
        "2026-12-14",
        f"ExecStopPost=/usr/bin/python3 -I {tw.INSTALL_DIR}/commits/{'a' * 40}/oc_tripwire.py --config {tw.DEFAULT_CONFIG} _stop-report",
    ):
        assert required in unit
    assert "infinity" not in unit.lower()
    assert "ExecStartPre=" not in unit
    assert "check-unit" not in unit

    # _stop_report forwards systemd stop env to `oc.sh engine stopped` via run_user_fn inside the unit's cgroup.
    seen_stop: list[tuple[list[str], dict[str, str] | None]] = []

    def _fake_user(_c: tw.Config, argv: list[str], **kw: Any) -> subprocess.CompletedProcess:
        seen_stop.append((argv, kw.get("extra_env")))
        return subprocess.CompletedProcess(argv, 0, "ok\n", "")

    rc = tw._stop_report(
        cfg,
        run_user_fn=_fake_user,
        environ={"SERVICE_RESULT": "watchdog", "EXIT_CODE": "killed", "EXIT_STATUS": "6", "INVOCATION_ID": "inv-1"},
    )
    assert rc == 0
    assert seen_stop[0][0][-2:] == ["engine", "stopped"]
    assert seen_stop[0][1] == {
        "SERVICE_RESULT": "watchdog",
        "EXIT_CODE": "killed",
        "EXIT_STATUS": "6",
        "INVOCATION_ID": "inv-1",
    }


def test_intent_notice_reports_no_outcome(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    cfg = _make_cfg(tmp_path, folders=[str(zone)])
    inc = _seed_halted_incident(
        cfg,
        "INC-INTENT",
        witnesses=[{"pid": 8101, "pid_start": 100, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"}],
        scopes=[{"scope": "/sys/fs/cgroup/x/oc-mem-1.scope", "name": "oc-mem-1.scope", "pids": [8102], "status": "frozen"}],
        paused={
            "status": "done",
            "stopped": [{"unit": "oc-archive-daily.timer", "manager": "system", "status": "stopped"}],
            "frozen": [{"unit": "oc-archive-daily.service", "manager": "system", "status": "frozen"}],
            "pass_units_frozen": [{"unit": "oc-pass-10-1.service", "manager": "user", "status": "frozen"}],
            "planned_timers": [],
            "planned_services": [],
            "planned_pass_units": [],
            "not_found": [],
            "errors": [],
        },
        resume_started={"at": "T", "request_id": "R1", "kill_pids": [], "force": True, "requester": "cc-mgr"},
        resume_phases={"killed": {"status": "done", "results": []}},
        write_halt_lock=False,
    )
    intent = tw.compose_resume_intent(cfg, inc)
    assert "RESUME INTENT" in intent
    assert "no release has occurred yet" in intent
    assert "PID 8101" in intent
    assert "oc-mem-1.scope" in intent
    assert "oc-pass-10-1.service" in intent
    assert "oc-archive-daily.service (system)" in intent
    assert "oc-archive-daily.timer (system)" in intent
    for forbidden in ("RESUME OUTCOME", "frozen 0", "Left stopped", "thaw outcomes", "start outcomes"):
        assert forbidden not in intent


def test_outcome_notice_before_unlink_names_left_stopped(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    fp.add_proc(8201, uid=_CURRENT_UID, ppid=1, cwd=zone, start_ticks=100)
    fp.open_errors[8202] = PermissionError("EPERM")

    _seed_halted_incident(
        cfg,
        "INC-OUT",
        witnesses=[
            {"pid": 8201, "pid_start": 100, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"},
            {"pid": 8202, "pid_start": 200, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone / "sub"), "status": "stopped"},
        ],
    )
    captured: dict[str, tuple[bool, str]] = {}

    def _notify(c: tw.Config, iid: str, kind: str) -> dict[str, Any]:
        inc = tw.read_json_strict(Path(c.state_dir) / "incidents" / f"{iid}.json")
        body = tw.compose_resume_intent(c, inc) if kind == "resume-intent" else tw.compose_resume_outcome(c, inc)
        captured[kind] = (os.path.exists(c.halt_lock_path), body)
        return {"ok": True, "message_id": 50, "key": f"{kind}:{iid}"}

    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=_notify,
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    try:
        req_id = tw.enqueue_resume_request(cfg, force=True, incident_id="INC-OUT")
        resp = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json"))
    finally:
        w.close()

    assert resp["status"] == "resumed"
    lock_present_at_outcome, outcome_body = captured["resume-outcome"]
    assert lock_present_at_outcome is True
    assert not os.path.exists(cfg.halt_lock_path)
    assert "Left stopped" in outcome_body
    assert "PID 8202" in outcome_body and "not known (not signalled)" in outcome_body
    assert "PID 8201: continued" in outcome_body


def test_resume_request_carried_out_by_watcher_notices_as_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    store = _attested_store(tmp_path, monkeypatch)

    try:
        _seed_halted_incident(cfg, "INC-JOB")

        def _real_store_notify(c: tw.Config, iid: str, kind: str) -> dict[str, Any]:
            res = tw.notify_incident(c, iid, kind, store=store, env={})
            return {"ok": True, "exit": 0, "message_id": res["id"], "key": res["key"], "created": res["created"]}

        run_sys, _ = _fake_systemctl_factory()
        w = tw.Watcher(
            cfg,
            cgroup_root=cg.root,
            proc_root=fp.root,
            boot_id_path=fp.boot_id_path,
            registry_path=reg,
            run_systemctl=run_sys,
            notify_cmd_fn=_real_store_notify,
            peers_cmd_fn=lambda c: tw.peers_json(c, store=store),
        )
        try:
            def _enqueue_and_process(payload: dict[str, Any]) -> str:
                req_id = tw.enqueue_resume_request(
                    cfg,
                    kill_pids=payload["kill_pids"],
                    force=payload["force"],
                    incident_id=payload["incident"],
                    requester=payload["requester"],
                    uid=payload["uid"],
                )
                w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json"))
                return req_id

            rc = tw.request_resume(
                cfg,
                force=True,
                incident_id="INC-JOB",
                check_service_fn=lambda _c: True,
                enqueue_fn=_enqueue_and_process,
                env={"CC_CONTEXT_EXECUTION_ID": "cc-recovery-1"},
            )
        finally:
            w.close()

        assert rc == 0
        # Also verify peers_json reads cleanly from Room(store).
        assert tw.peers_json(cfg, store=store) == []

        with store.read_snapshot() as snap:
            rows = snap.read("SELECT key, sender, \"to\", kind, delivery, body FROM messages ORDER BY id")
        by_key = {r["key"]: dict(r) for r in rows}
        assert set(by_key) == {"emergency:job:oc-tripwire:tripwire-resume:INC-JOB",
                               "emergency:job:oc-tripwire:tripwire-resume-outcome:INC-JOB"}
        for key, row in by_key.items():
            assert row["sender"] == "job:oc-tripwire"
            assert row["to"] == "role:primary"
            assert row["kind"] == "notice"
            assert row["delivery"] == "steer"
            assert "cc-recovery-1" in row["body"]
        # Idempotency: re-sending same key returns created=False and same message id.
        dup = tw.notify_incident(cfg, "INC-JOB", "resume-outcome", store=store, env={})
        assert dup["created"] is False
    finally:
        store.close()


def test_resume_front_end_refuses_watcher_not_running(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    cfg = _make_cfg(tmp_path, folders=[str(zone)])
    _seed_halted_incident(cfg, "INC-DOWN")

    enqueue_called: list[bool] = []
    rc = tw.request_resume(
        cfg,
        force=True,
        incident_id="INC-DOWN",
        check_service_fn=lambda _c: False,
        enqueue_fn=lambda _p: (enqueue_called.append(True), "never")[1],
        env={},
    )
    out = capsys.readouterr().out
    assert rc == 1
    assert "watcher_not_running" in out
    assert enqueue_called == []
    resume_dir = Path(cfg.state_dir) / "resume"
    assert not resume_dir.exists() or list(resume_dir.iterdir()) == []


def test_resume_notice_failure_keeps_halt_records_phase(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    scope = cg.add_scope("s1", "oc-mem-fail.scope", [8301])
    (scope / "cgroup.freeze").write_text("1\n", encoding="utf-8")
    (scope / "cgroup.events").write_text("frozen 1\n", encoding="utf-8")
    fp = _FakeProc(tmp_path)
    fp.add_proc(8302, uid=_CURRENT_UID, ppid=1, cwd=zone, start_ticks=8302)

    _seed_halted_incident(
        cfg,
        "INC-NFAIL",
        witnesses=[{"pid": 8302, "pid_start": 8302, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"}],
        scopes=[{"scope": str(scope), "name": "oc-mem-fail.scope", "pids": [8301], "status": "frozen"}],
    )

    fail_kind: dict[str, bool] = {"resume-intent": True, "resume-outcome": True}

    def _notify(_c: tw.Config, iid: str, kind: str) -> dict[str, Any]:
        if fail_kind.get(kind):
            return {"ok": False, "exit": 1, "error": f"store unreadable during {kind}"}
        return {"ok": True, "exit": 0, "message_id": 60, "key": f"{kind}:{iid}"}

    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=_notify,
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
        on_freeze_write=cg.on_freeze_write,
    )
    try:
        # (a) resume-intent fails -> ZERO releases, halt.lock stays, phase recorded.
        r1 = tw.enqueue_resume_request(cfg, force=True, incident_id="INC-NFAIL")
        res1 = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{r1}.json"))
        assert res1["status"] == "stopped" and res1["phase"] == "notice_confirmed"
        assert os.path.exists(cfg.halt_lock_path)
        assert fp.signals == [] and cg.writes == []
        inc1 = tw.read_json_strict(Path(cfg.state_dir) / "incidents" / "INC-NFAIL.json")
        assert inc1["resume_phases"]["notice_confirmed"]["status"] == "not known"
        assert inc1["resume_phases"]["notice_confirmed"]["exit"] == 1
        assert "store unreadable during resume-intent" in inc1["resume_phases"]["notice_confirmed"]["error"]

        # (b) resume-intent succeeds, resume-outcome fails -> releases ran, halt.lock STILL stays!
        fail_kind["resume-intent"] = False
        r2 = tw.enqueue_resume_request(cfg, force=True, incident_id="INC-NFAIL")
        res2 = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{r2}.json"))
        assert res2["status"] == "stopped" and res2["phase"] == "outcomes_reported"
        assert os.path.exists(cfg.halt_lock_path)
        assert (8302, signal.SIGCONT) in fp.signals
        assert (scope / "cgroup.freeze").read_text(encoding="utf-8") == "0\n"
        inc2 = tw.read_json_strict(Path(cfg.state_dir) / "incidents" / "INC-NFAIL.json")
        assert inc2["resume_phases"]["outcomes_reported"]["status"] == "not known"

        # (c) resume-outcome succeeds -> completes and unlinks halt.lock cleanly.
        fail_kind["resume-outcome"] = False
        r3 = tw.enqueue_resume_request(cfg, force=True, incident_id="INC-NFAIL")
        res3 = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{r3}.json"))
        assert res3["status"] == "resumed"
        assert not os.path.exists(cfg.halt_lock_path)
    finally:
        w.close()


def test_pending_resume_request_consumed_at_startup(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    _seed_halted_incident(cfg, "INC-PEND")

    req_id = tw.enqueue_resume_request(cfg, force=True, incident_id="INC-PEND", requester="queued-while-down")
    req_file = Path(cfg.state_dir) / "resume" / f"{req_id}.json"
    assert req_file.exists()

    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=lambda _c, iid, kind: {"ok": True, "message_id": 70, "key": f"{kind}:{iid}"},
        peers_cmd_fn=lambda _c: [],
    )
    try:
        w.complete_startup()
    finally:
        w.close()

    assert not req_file.exists()
    assert not os.path.exists(cfg.halt_lock_path)
    inc = tw.read_json_strict(Path(cfg.state_dir) / "incidents" / "INC-PEND.json")
    assert inc["status"] == "resumed"
    assert inc["resume_responses"][req_id]["status"] == "resumed"


def test_front_end_reads_record_after_registering_watch(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    _seed_halted_incident(cfg, "INC-FAST")

    order: list[str] = []
    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=lambda _c, iid, kind: {"ok": True, "message_id": 71, "key": f"{kind}:{iid}"},
        peers_cmd_fn=lambda _c: [],
    )

    def _fast_enqueue(payload: dict[str, Any]) -> str:
        order.append("enqueue")
        req_id = tw.enqueue_resume_request(
            cfg,
            force=payload["force"],
            incident_id=payload["incident"],
            requester=payload["requester"],
        )
        # Complete resume synchronously BEFORE request_resume enters its wait loop -> proves level-wait read!
        w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json"))
        order.append("watcher_finished")
        return req_id

    try:
        rc = tw.request_resume(
            cfg,
            force=True,
            incident_id="INC-FAST",
            check_service_fn=lambda _c: True,
            on_watch_registered=lambda: order.append("watch_registered"),
            enqueue_fn=_fast_enqueue,
            env={},
        )
    finally:
        w.close()

    assert rc == 0
    assert order == ["watch_registered", "enqueue", "watcher_finished"]


def test_no_force_refusal_precedes_resume_started_and_fixes_no_arguments(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    fp.add_proc(8401, uid=_CURRENT_UID, ppid=1, cwd=zone, start_ticks=8401)

    _seed_halted_incident(
        cfg,
        "INC-NOFORCE",
        witnesses=[{"pid": 8401, "pid_start": 8401, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone), "status": "stopped"}],
    )
    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        notify_cmd_fn=lambda _c, iid, kind: {"ok": True, "message_id": 72, "key": f"{kind}:{iid}"},
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    try:
        # First request: no --force and no --kill-pid -> refused BEFORE resume_started!
        r1 = tw.enqueue_resume_request(cfg, kill_pids=[], force=False, incident_id="INC-NOFORCE")
        resp1 = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{r1}.json"))
        assert resp1["status"] == "refused" and resp1["code"] == "alive_witnesses"
        assert [x["pid"] for x in resp1["witnesses"]] == [8401]
        inc_after_refusal = tw.read_json_strict(Path(cfg.state_dir) / "incidents" / "INC-NOFORCE.json")
        assert "resume_started" not in inc_after_refusal
        assert "resume_phases" not in inc_after_refusal
        assert os.path.exists(cfg.halt_lock_path)
        assert fp.signals == []

        # Second request: explicit --kill-pid 8401 starts cleanly with its own arguments!
        r2 = tw.enqueue_resume_request(cfg, kill_pids=[8401], force=False, incident_id="INC-NOFORCE")
        resp2 = w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{r2}.json"))
        assert resp2["status"] == "resumed"
        assert fp.signals == [(8401, signal.SIGKILL)]
        inc_final = tw.read_json_strict(Path(cfg.state_dir) / "incidents" / "INC-NOFORCE.json")
        assert inc_final["resume_started"]["kill_pids"] == [8401]
        assert inc_final["resume_started"]["force"] is False
    finally:
        w.close()


def test_resume_serialized_after_trip_interrupt_phase(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg), interrupt_turns=True)
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    fp.add_proc(500, uid=_CURRENT_UID, ppid=1, cwd=tmp_path)

    order: list[str] = []
    in_interrupt = threading.Event()
    resume_thread_launched = threading.Event()
    resume_done = threading.Event()
    resume_resp: list[dict[str, Any]] = []

    def _run_user_interrupt(_c: tw.Config, argv: list[str], **_kw: Any) -> subprocess.CompletedProcess:
        order.append("trip:interrupt_start")
        in_interrupt.set()
        assert resume_thread_launched.wait(timeout=5.0)
        assert not resume_done.wait(timeout=0.05)
        order.append("trip:interrupt_end")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "interrupted": ["cc-mid"], "errors": []}), "")

    def _notify(_c: tw.Config, iid: str, kind: str) -> dict[str, Any]:
        order.append(f"notify:{kind}")
        return {"ok": True, "message_id": 80, "key": f"{kind}:{iid}"}

    run_sys, _ = _fake_systemctl_factory()
    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        registry_path=reg,
        run_systemctl=run_sys,
        run_user_fn=_run_user_interrupt,
        host_peer_fn=lambda _c: (500, None),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        notify_cmd_fn=_notify,
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
        on_freeze_write=cg.on_freeze_write,
    )

    def _concurrent_resume() -> None:
        assert in_interrupt.wait(timeout=5.0)
        req_id = tw.enqueue_resume_request(cfg, force=True, requester="early-resumer")
        resume_thread_launched.set()
        resume_resp.append(w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json")))
        resume_done.set()

    t = threading.Thread(target=_concurrent_resume)
    t.start()
    try:
        inc = w.trip([w.trip_entry(cfg.sentinel(str(zone)), "deleted", 1797292800.0)])
        t.join(timeout=5.0)
        assert not t.is_alive()
    finally:
        w.close()

    assert inc is not None
    assert resume_resp and resume_resp[0]["status"] == "resumed"
    assert order == [
        "trip:interrupt_start",
        "trip:interrupt_end",
        "notify:trip",
        "notify:resume-intent",
        "notify:resume-outcome",
    ]


# ------------------------------------------------------------------------------ 28-35: registry sparing, restore_timers, notices, post-restore, pipe, AST


def test_rule_b_spares_all_registry_units_pause_and_run_both_managers(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))

    cgroups = {
        ("system", "oc-engine.service"): "/system.slice/oc-engine.service",
        ("system", "oc-archive-daily.service"): "/system.slice/oc-archive-daily.service",
        ("user", "oc-user-pause.service"): "/user.slice/user-1000.slice/user@1000.service/app.slice/oc-user-pause.service",
        ("system", "oc-infra-watch.service"): "/system.slice/oc-infra-watch.service",
        ("user", "oc-user-run.service"): "/user.slice/user-1000.slice/user@1000.service/app.slice/oc-user-run.service",
    }
    fp = _FakeProc(tmp_path)
    fp.add_proc(500, uid=_CURRENT_UID, ppid=1, cwd=tmp_path)  # host
    fp.add_proc(9001, uid=_CURRENT_UID, ppid=1, cgroup=cgroups[("system", "oc-engine.service")], cwd=zone)
    fp.add_proc(9002, uid=_CURRENT_UID, ppid=1, cgroup=cgroups[("system", "oc-archive-daily.service")], cwd=zone)
    fp.add_proc(9003, uid=_CURRENT_UID, ppid=1, cgroup=cgroups[("user", "oc-user-pause.service")], cwd=zone)
    fp.add_proc(9004, uid=_CURRENT_UID, ppid=1, cgroup=cgroups[("system", "oc-infra-watch.service")], cwd=zone)
    fp.add_proc(9005, uid=_CURRENT_UID, ppid=1, cgroup=cgroups[("user", "oc-user-run.service")], cwd=zone)
    fp.add_proc(9006, uid=_CURRENT_UID, ppid=1, cgroup="/user.slice/user-1000.slice/session-9.scope", cwd=zone)  # STOP

    run_sys, _ = _fake_systemctl_factory(cgroups=cgroups)
    res = tw.stop_zone(
        cfg,
        [str(zone)],
        own_pids={os.getpid()},
        registry_path=reg,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (500, None),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    assert [w["pid"] for w in res["witnesses"]] == [9006]
    assert fp.signals == [(9006, signal.SIGSTOP)]


def test_timers_restored_thaws_all_frozen_pause_services_across_both_managers(tmp_path: Path) -> None:
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, registry_path=str(reg))

    unit_states = {
        ("system", "oc-archive-daily.timer"): ("loaded", "active"),
        ("system", "oc-archive-daily.service"): ("loaded", "activating"),
        ("user", "oc-user-pause.timer"): ("loaded", "active"),
        ("user", "oc-user-pause.service"): ("loaded", "active"),
    }
    pass_stdout = (
        "oc-pass-101-1.service loaded active running ordinary pass\n"
        "oc-pass-recovery-102-1.service loaded active running recovery pass\n"
    )
    run_sys, calls = _fake_systemctl_factory(unit_states=unit_states, pass_units_stdout=pass_stdout)
    paused = tw.pause_timers(cfg, registry_path=reg, run_systemctl=run_sys)
    assert paused["status"] == "done"
    assert [(x["manager"], x["unit"]) for x in paused["stopped"]] == [
        ("system", "oc-archive-daily.timer"),
        ("user", "oc-user-pause.timer"),
    ]
    assert [(x["manager"], x["unit"]) for x in paused["frozen"]] == [
        ("system", "oc-archive-daily.service"),
        ("user", "oc-user-pause.service"),
    ]
    assert [x["unit"] for x in paused["pass_units_frozen"]] == ["oc-pass-101-1.service"]
    # run-class units and oc-pass-recovery-* never touched.
    assert not any("oc-infra-watch" in a[-1] or "oc-user-run" in a[-1] or "oc-pass-recovery" in a[-1] for _, a in calls)

    # Restore: thaws ALL frozen pause services and starts ALL stopped timers across BOTH managers.
    calls.clear()
    restored = tw.restore_timers(cfg, paused, run_systemctl=run_sys)
    assert restored["done"] is True and restored["status"] == "done"
    assert calls == [
        ("system", ("thaw", "oc-archive-daily.service")),
        ("user", ("thaw", "oc-user-pause.service")),
        ("system", ("start", "oc-archive-daily.timer")),
        ("user", ("start", "oc-user-pause.timer")),
    ]

    # Failure on any unit thaw/start -> restore_timers refuses to mark done and records not known.
    run_sys_fail, _ = _fake_systemctl_factory(fail_calls={("user", "thaw", "oc-user-pause.service")})
    bad = tw.restore_timers(cfg, paused, run_systemctl=run_sys_fail)
    assert bad["done"] is False and bad["status"] == "not known"
    user_row = next(r for r in bad["services_thawed"] if r["unit"] == "oc-user-pause.service")
    assert user_row["status"].startswith("not known (")


def test_resume_outcome_notice_lists_interrupted_sessions_from_record(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    inc = _seed_halted_incident(
        cfg,
        "INC-INTER",
        interrupt={
            "status": "done",
            "claude": {"status": "done", "ok": True, "interrupted": ["cc-a1", {"execution_id": "cc-a2"}], "errors": []},
            "opencode": {"status": "done", "interrupted": ["ses_oc1", "ses_oc2"], "errors": []},
            "neon": {"status": "done", "interrupted": ["agy-n1"], "errors": []},
        },
        resume_started={"at": "T", "request_id": "R1", "kill_pids": [], "force": True, "requester": "mgr"},
        resume_phases={"continued": {"status": "done", "results": []}},
        write_halt_lock=False,
    )
    assert tw.interrupted_sessions_from_incident(inc) == {
        "claude": ["cc-a1", "cc-a2"],
        "opencode": ["ses_oc1", "ses_oc2"],
        "neon": ["agy-n1"],
    }
    body = tw.compose_resume_outcome(cfg, inc)
    assert "- Claude: cc-a1, cc-a2" in body
    assert "- OpenCode: ses_oc1, ses_oc2" in body
    assert "- Neon: agy-n1" in body


def test_trip_notice_carries_dan_words_and_halted_cli_commands_no_kill_culprits(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    inc = _seed_halted_incident(cfg, "INC-DAN", write_halt_lock=False)
    title, popup_text, body = tw.compose_messages(cfg, inc)
    assert title == "SENTINEL TRIPWIRE · HALT" and len(popup_text) <= 1500
    assert tw.FOLLOW_UP in body
    assert tw.DAN_WORDS in body
    for required in (
        "--fork-self --halt-recovery --model anthropic/claude-opus-5-5 --variant max --row RESEARCH.diagnosis",
        "--fork-self --halt-recovery --model anthropic/claude-opus-5-5 --variant max --row FORKLIFT.seed_launch",
        "--override-context",
        "oc.sh tripwire status",
        "oc.sh backup status",
        "oc.sh backup list",
        "oc.sh backup restore",
        "oc.sh seat close",
        "oc.sh tripwire resume [--kill-pid P ...] [--force]",
        "oc.sh tripwire mode off",
        "oc-mem-*.scope",
        "engine-room-tools.slice",
        "halt.lock",
        ".json",
        ".md",
    ):
        assert required in body
    assert "--kill-culprits" not in body
    assert "--kill-zone" not in body

    cfg.drill = True
    d_title, _, d_body = tw.compose_messages(cfg, inc)
    assert d_title.startswith("DRILL") and "THIS IS A DRILL" in d_body and "authorizes nothing" in d_body
    assert tw.DAN_WORDS not in d_body and "--fork-self" not in d_body


def test_post_group_n_restore_engine_start_and_resume_work_without_caller_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After Group N restore to a snapshot predating the recovery worker, engine restart and tripwire resume need no caller row."""
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    # Restored store has ZERO session row for 'cc-recovery-post-snap'!
    restored_store = _attested_store(tmp_path, monkeypatch)

    try:
        # 1. oc_engine.restart() runs systemctl without opening engine.sqlite3 or requiring a caller row.
        seen_engine_cmd: list[list[str]] = []

        def _fake_engine_run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess:
            seen_engine_cmd.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        # Capture record writes to tmp_path only via monkeypatch on capture.record.
        from engine import capture as cap_mod
        monkeypatch.setattr(cap_mod, "record", lambda *_a, **_kw: None)
        res_eng = oc_engine.restart(
            run=_fake_engine_run,
            take_capture=lambda _why: {"outcome": "captured"},
            read_unit=lambda _u, _is_u: {"ok": True, "active_state": "active", "sub_state": "running", "result": "success", "main_pid": 1, "invocation_id": "inv"},
        )
        assert res_eng["restart"]["ok"] is True
        assert seen_engine_cmd == [["sudo", "-n", "systemctl", "restart", "oc-engine.service"]]

        # 2. request_resume opens NO store (even if Store.open would explode) and works for an un-rowed recovery caller.
        _seed_halted_incident(cfg, "INC-POSTN")
        monkeypatch.setattr(Store, "open", classmethod(lambda cls, *a, **k: (_ for _ in ()).throw(AssertionError("request_resume must not open store"))))

        def _store_notify(c: tw.Config, iid: str, kind: str) -> dict[str, Any]:
            r = tw.notify_incident(c, iid, kind, store=restored_store, env={})
            return {"ok": True, "exit": 0, "message_id": r["id"], "key": r["key"], "created": r["created"]}

        run_sys, _ = _fake_systemctl_factory()
        w = tw.Watcher(
            cfg,
            cgroup_root=cg.root,
            proc_root=fp.root,
            boot_id_path=fp.boot_id_path,
            registry_path=reg,
            run_systemctl=run_sys,
            notify_cmd_fn=_store_notify,
            peers_cmd_fn=lambda _c: [],
        )
        try:
            def _enq(payload: dict[str, Any]) -> str:
                req_id = tw.enqueue_resume_request(
                    cfg,
                    force=payload["force"],
                    incident_id=payload["incident"],
                    requester=payload["requester"],
                    uid=payload["uid"],
                )
                w.resume_requested(os.path.join(cfg.state_dir, "resume", f"{req_id}.json"))
                return req_id

            rc = tw.request_resume(
                cfg,
                force=True,
                incident_id="INC-POSTN",
                check_service_fn=lambda _c: True,
                enqueue_fn=_enq,
                env={"CC_CONTEXT_EXECUTION_ID": "cc-recovery-post-snap"},
            )
        finally:
            w.close()

        assert rc == 0
        assert not os.path.exists(cfg.halt_lock_path)
        with restored_store.read_snapshot() as snap:
            assert snap.read("SELECT id FROM sessions WHERE id = 'cc-recovery-post-snap'") == []
            msgs = snap.read("SELECT key, sender, \"to\" FROM messages ORDER BY id")
        assert [(m["key"], m["sender"], m["to"]) for m in msgs] == [
            ("emergency:job:oc-tripwire:tripwire-resume:INC-POSTN", "job:oc-tripwire", "role:primary"),
            ("emergency:job:oc-tripwire:tripwire-resume-outcome:INC-POSTN", "job:oc-tripwire", "role:primary"),
        ]
    finally:
        restored_store.close()


def test_c7_readback_refuses_not_found_timer_name(tmp_path: Path) -> None:
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, registry_path=str(reg))
    unit_states = {
        ("system", "oc-archive-daily.timer"): ("not-found", "inactive"),
        ("system", "oc-archive-daily.service"): ("loaded", "inactive"),
        ("user", "oc-user-pause.timer"): ("loaded", "inactive"),
        ("user", "oc-user-pause.service"): ("loaded", "inactive"),
    }
    run_sys, _ = _fake_systemctl_factory(unit_states=unit_states)
    st = tw.query_unit_state(cfg, "system", "oc-archive-daily.timer", run_systemctl=run_sys)
    assert st == {"status": "not-found", "load_state": "not-found", "active_state": "inactive"}

    paused = tw.pause_timers(cfg, registry_path=reg, run_systemctl=run_sys)
    assert paused["not_found"] == [{"unit": "oc-archive-daily.timer", "manager": "system", "load_state": "not-found"}]
    assert paused["unit_states"]["system:oc-archive-daily.timer"]["status"] == "not-found"

    # Trip notice names not-found timers explicitly.
    inc = _seed_halted_incident(cfg, "INC-NF", paused=paused, write_halt_lock=False)
    _, _, body = tw.compose_messages(cfg, inc)
    assert "Timers reading LoadState=not-found: oc-archive-daily.timer (system)" in body


def test_windows_status_pipe_client_armed_not_armed_and_not_known(tmp_path: Path) -> None:
    efolder = tmp_path / "e-repo"
    efolder.mkdir()
    (efolder / tw.WINDOWS_SENTINEL_NAME).write_text("x", encoding="utf-8")
    win_dir = tmp_path / "win"
    win_dir.mkdir()
    # Stale state.json MUST be completely ignored (no state.json / age < 660 check).
    (win_dir / "state.json").write_text(json.dumps({"pid": 1, "heartbeat_at": "2020-01-01T00:00:00Z"}), encoding="utf-8")

    cfg = _make_cfg(
        tmp_path,
        folders=[],
        windows_folders=[str(efolder)],
        windows_dir=str(win_dir),
        distro="Ubuntu",
    )

    # Conductor -053 ruling: pipe client lists \\.\pipe\ first (not_armed), then single Connect(0) (no timeout value).
    ps_src = tw._build_pipe_query_ps(cfg.pipe_name)
    assert "[System.IO.Directory]::GetFiles('\\\\.\\pipe\\')" in ps_src
    assert "$pipe.Connect(0)" in ps_src
    assert "state.json" not in ps_src

    csv_ok = '"HostName","TaskName","Next Run Time","Status","Last Run Time","Last Result"\n"PC","\\oc-tripwire-e","N/A","Running","12/15/2026 1:00:00 AM","0"\n'

    # Case 1: Pipe armed + schtasks ok + sentinel present -> ok=True.
    def _run_armed(argv: list[str]) -> subprocess.CompletedProcess:
        if argv[0] == cfg.powershell:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"pid": 4321, "armed": [str(efolder)]}) + "\n", "")
        if argv[0] == "schtasks.exe":
            return subprocess.CompletedProcess(argv, 0, csv_ok, "")
        raise AssertionError(argv)

    ok, lines = tw.windows_status(cfg, run_cmd=_run_armed)
    assert ok is True
    assert "armed, pid 4321" in lines[0] and "task Running" in lines[0] and "last result 0" in lines[0]
    assert "present · armed" in lines[1]

    # Case 2: Pipe absent from namespace -> not armed (NOT not known).
    def _run_not_armed(argv: list[str]) -> subprocess.CompletedProcess:
        if argv[0] == cfg.powershell:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"status": "not_armed"}) + "\n", "")
        return subprocess.CompletedProcess(argv, 0, csv_ok, "")

    ok2, lines2 = tw.windows_status(cfg, run_cmd=_run_not_armed)
    assert ok2 is False
    assert "not armed (no pipe" in lines2[0] and "not known" not in lines2[0]
    assert "present · not armed" in lines2[1]

    # Case 3: Pipe listed but Connect(0) throws TimeoutException (non-zero exit) -> not known (NEVER not armed!).
    def _run_timeout_exc(argv: list[str]) -> subprocess.CompletedProcess:
        if argv[0] == cfg.powershell:
            return subprocess.CompletedProcess(argv, 1, "", "System.TimeoutException: The operation has timed out.")
        return subprocess.CompletedProcess(argv, 0, csv_ok, "")

    ok3, lines3 = tw.windows_status(cfg, run_cmd=_run_timeout_exc)
    assert ok3 is False
    assert "not known (System.TimeoutException" in lines3[0]
    assert "not armed" not in lines3[0]
    assert "present · not known" in lines3[1]

    # Case 4: Malformed JSON / wrong shape -> not known (never swallowed).
    def _run_malformed(argv: list[str]) -> subprocess.CompletedProcess:
        if argv[0] == cfg.powershell:
            return subprocess.CompletedProcess(argv, 0, "{bad json\n", "")
        return subprocess.CompletedProcess(argv, 0, csv_ok, "")

    ok4, lines4 = tw.windows_status(cfg, run_cmd=_run_malformed)
    assert ok4 is False and "not known (malformed pipe JSON" in lines4[0]

    # Case 5: schtasks failure -> task not known, ok=False even if pipe armed.
    def _run_bad_task(argv: list[str]) -> subprocess.CompletedProcess:
        if argv[0] == cfg.powershell:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"pid": 4321, "armed": [str(efolder)]}) + "\n", "")
        return subprocess.CompletedProcess(argv, 1, "", "ERROR: The system cannot find the file specified.")

    ok5, lines5 = tw.windows_status(cfg, run_cmd=_run_bad_task)
    assert ok5 is False and "task not known" in lines5[0]


def test_oc_tripwire_ast_closure_and_no_removed_extras() -> None:
    src_path = SCRIPTS_DIR / "oc_tripwire.py"
    src = src_path.read_text(encoding="utf-8")
    # Strict top-level import closure (only stdlib + engine.state.process).
    tw.verify_closure_top_imports(src_path)

    tree = ast.parse(src)
    top_imports: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_imports.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_imports.add(node.module)
    for forbidden_mod in ("engine.room", "engine.store", "engine.msg", "engine.msg.store", "claude_headless", "oc_common", "published_source"):
        assert forbidden_mod not in top_imports

    # Zero removed pre-D2 symbols, Manager removals [ap:95BZJ7], or record_kind.
    for forbidden_tok in (
        "DEFAULT_TIMERS",
        "MAIL_UNITS",
        "armed.json",
        "WSL_INTEROP",
        "OC_TRIPWIRE_CONFIG",
        "OC_TRIPWIRE_STATE",
        "is_deleter",
        "rule_matches",
        "first_match",
        "name_culprits",
        "--kill-culprits",
        "kill-zone",
        "ReaderUnavailable",
        "opencode.service",
        "PYTHONPATH",
        "record_kind",
        "activity-YYYY-MM",
        "check-unit",
        "oc_tripwire_mcp",
        "time.sleep",
    ):
        assert forbidden_tok not in src, f"forbidden token found in oc_tripwire.py: {forbidden_tok}"

    # Conductor -053 ruling: zero libc.syscall attribute/call anywhere in AST; pidfd_send_signal uses signal.pidfd_send_signal only.
    assert not any(isinstance(n, ast.Attribute) and n.attr == "syscall" for n in ast.walk(tree))
    pidfd_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "pidfd_send_signal")
    calls = [n for n in ast.walk(pidfd_fn) if isinstance(n, ast.Call)]
    assert len(calls) == 1
    assert isinstance(calls[0].func, ast.Attribute) and calls[0].func.attr == "pidfd_send_signal"
    assert isinstance(calls[0].func.value, ast.Name) and calls[0].func.value.id == "signal"

    assert not (SCRIPTS_DIR / "oc_tripwire_mcp.py").exists()


# ------------------------------------------------------------------------------ WO-3 & WO-7 (Unit 8 Chain 1 Chunk B)


def test_wo3_stop_zone_fails_closed_on_cgroup_errors_and_discloses_in_notice(tmp_path: Path) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    cfg = _make_cfg(tmp_path, folders=[str(zone)], registry_path=str(reg))

    fp = _FakeProc(tmp_path)
    fp.add_proc(500, uid=_CURRENT_UID, ppid=1, cwd=tmp_path)
    fp.add_proc(501, uid=_CURRENT_UID, ppid=1, cwd=zone)

    # (a) Unreadable registry -> stop_zone fails closed without signalling, disclosed in trip notice.
    run_sys, _ = _fake_systemctl_factory()
    missing_reg = tmp_path / "missing_registry.toml"
    res_reg = tw.stop_zone(
        cfg,
        [str(zone)],
        own_pids={os.getpid()},
        registry_path=missing_reg,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (500, None),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    assert res_reg["status"] == "not known"
    assert res_reg["skipped"] is True
    assert res_reg["witnesses"] == []
    assert any("registry_unreadable" in e for e in res_reg["cgroup_errors"])
    assert fp.events == [] and fp.signals == []

    inc_reg = _seed_halted_incident(cfg, "INC-WO3-REG", write_halt_lock=False)
    inc_reg["phases"]["stop_zone"] = res_reg
    _, _, notice_reg = tw.compose_messages(cfg, inc_reg)
    assert "spared-process exclusions could not be read" in notice_reg
    assert "registry_unreadable" in notice_reg
    assert "Claude host's identity could not be read" not in notice_reg

    # (b) systemctl show ControlGroup error -> stop_zone fails closed without signalling, disclosed in trip notice.
    run_sys_fail, _ = _fake_systemctl_factory(fail_calls={("system", "ControlGroup", "oc-engine.service")})
    res_cg = tw.stop_zone(
        cfg,
        [str(zone)],
        own_pids={os.getpid()},
        registry_path=reg,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys_fail,
        host_peer_fn=lambda _c: (500, None),
        opencode_pid_fn=lambda _c: (None, "not_running"),
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    assert res_cg["status"] == "not known"
    assert res_cg["skipped"] is True
    assert res_cg["witnesses"] == []
    assert any("system:oc-engine.service" in e for e in res_cg["cgroup_errors"])
    assert fp.events == [] and fp.signals == []

    inc_cg = _seed_halted_incident(cfg, "INC-WO3-CG", write_halt_lock=False)
    inc_cg["phases"]["stop_zone"] = res_cg
    _, _, notice_cg = tw.compose_messages(cfg, inc_cg)
    assert "spared-process exclusions could not be read" in notice_cg
    assert "system:oc-engine.service" in notice_cg
    assert "Claude host's identity could not be read" not in notice_cg


def test_wo3_read_opencode_pid_econnrefused_vs_unreadable_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    zone = tmp_path / "zone"
    zone.mkdir()
    reg = _make_registry(tmp_path)
    svc_json = tmp_path / "opencode_service.json"
    svc_json.write_text(json.dumps({"password": "secret-test-password"}), encoding="utf-8")
    cfg = _make_cfg(
        tmp_path,
        folders=[str(zone)],
        registry_path=str(reg),
        opencode_service_json=str(svc_json),
        opencode_base="http://127.0.0.1:4096",
    )

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    # 1. Valid PID response -> (pid, 'ok')
    monkeypatch.setattr(urllib.request, "urlopen", lambda _rq: _FakeResp(json.dumps({"pid": 6123}).encode("utf-8")))
    assert tw.read_opencode_server_pid(cfg) == (6123, "ok")

    # 2. ConnectionRefusedError (wrapped in URLError and direct) -> (None, 'not_running')
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda _rq: (_ for _ in ()).throw(urllib.error.URLError(ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"))),
    )
    assert tw.read_opencode_server_pid(cfg) == (None, "not_running")

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda _rq: (_ for _ in ()).throw(ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")),
    )
    assert tw.read_opencode_server_pid(cfg) == (None, "not_running")

    # 3. Auth/HTTP error, malformed JSON, invalid PID, non-ECONNREFUSED OSError, and unreadable password -> 'not known (...)'
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda _rq: (_ for _ in ()).throw(urllib.error.HTTPError(cfg.opencode_base + "/api/info", 401, "Unauthorized", {}, io.BytesIO(b""))),
    )
    pid_401, st_401 = tw.read_opencode_server_pid(cfg)
    assert pid_401 is None and st_401.startswith("not known (") and "401" in st_401

    monkeypatch.setattr(urllib.request, "urlopen", lambda _rq: _FakeResp(b"{not-json"))
    pid_bad_json, st_bad_json = tw.read_opencode_server_pid(cfg)
    assert pid_bad_json is None and st_bad_json.startswith("not known (")

    for bad_payload in ({"pid": "abc"}, {"pid": True}, {"pid": 0}, [123]):
        monkeypatch.setattr(urllib.request, "urlopen", lambda _rq, p=bad_payload: _FakeResp(json.dumps(p).encode("utf-8")))
        pid_bad, st_bad = tw.read_opencode_server_pid(cfg)
        assert pid_bad is None and st_bad.startswith("not known (")

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda _rq: (_ for _ in ()).throw(urllib.error.URLError(OSError(errno.EHOSTUNREACH, "No route to host"))),
    )
    pid_unreach, st_unreach = tw.read_opencode_server_pid(cfg)
    assert pid_unreach is None and st_unreach.startswith("not known (")

    cfg_no_pw = _make_cfg(
        tmp_path,
        folders=[str(zone)],
        registry_path=str(reg),
        opencode_service_json=str(tmp_path / "absent-pw.json"),
    )
    pid_pw, st_pw = tw.read_opencode_server_pid(cfg_no_pw)
    assert pid_pw is None and st_pw.startswith("not known (") and "password" in st_pw

    # 4. stop_zone behavior: ECONNREFUSED allows rule (b); HTTP/auth/invalid-PID fails closed and discloses in notice.
    fp = _FakeProc(tmp_path)
    fp.add_proc(500, uid=_CURRENT_UID, ppid=1, cwd=tmp_path)
    fp.add_proc(501, uid=_CURRENT_UID, ppid=1, cwd=zone)
    run_sys, _ = _fake_systemctl_factory()

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda _rq: (_ for _ in ()).throw(urllib.error.URLError(ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"))),
    )
    res_not_running = tw.stop_zone(
        cfg,
        [str(zone)],
        own_pids={os.getpid()},
        registry_path=reg,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        host_peer_fn=lambda _c: (500, None),
        pidfd_open_fn=fp.pidfd_open,
        pidfd_send_signal_fn=fp.pidfd_send_signal,
        close_fd_fn=fp.close_fd,
        read_fdinfo_pid_fn=fp.read_fdinfo_pid,
    )
    assert res_not_running["status"] == "done" and res_not_running["skipped"] is False
    assert res_not_running["opencode_server_pid_status"] == "not_running"
    assert fp.signals == [(501, signal.SIGSTOP)]

    for fault_name, setup_fn in (
        (
            "http_401",
            lambda: monkeypatch.setattr(
                urllib.request,
                "urlopen",
                lambda _rq: (_ for _ in ()).throw(
                    urllib.error.HTTPError(cfg.opencode_base + "/api/info", 401, "Unauthorized", {}, io.BytesIO(b""))
                ),
            ),
        ),
        (
            "invalid_pid",
            lambda: monkeypatch.setattr(urllib.request, "urlopen", lambda _rq: _FakeResp(b'{"pid": -5}')),
        ),
    ):
        fp.events.clear()
        fp.signals.clear()
        setup_fn()
        res_fail = tw.stop_zone(
            cfg,
            [str(zone)],
            own_pids={os.getpid()},
            registry_path=reg,
            proc_root=fp.root,
            boot_id_path=fp.boot_id_path,
            run_systemctl=run_sys,
            host_peer_fn=lambda _c: (500, None),
            pidfd_open_fn=fp.pidfd_open,
            pidfd_send_signal_fn=fp.pidfd_send_signal,
            close_fd_fn=fp.close_fd,
            read_fdinfo_pid_fn=fp.read_fdinfo_pid,
        )
        assert res_fail["status"] == "not known", fault_name
        assert res_fail["skipped"] is True, fault_name
        assert res_fail["witnesses"] == [], fault_name
        assert res_fail["opencode_server_pid_status"].startswith("not known ("), fault_name
        assert fp.events == [] and fp.signals == [], fault_name

        inc = _seed_halted_incident(cfg, f"INC-WO3-{fault_name}", write_halt_lock=False)
        inc["phases"]["stop_zone"] = res_fail
        _, _, body = tw.compose_messages(cfg, inc)
        assert "spared-process exclusions could not be read" in body
        assert res_fail["opencode_server_pid_status"] in body
        assert "Claude host's identity could not be read" not in body


def test_wo7_resume_gates_outcome_and_halt_lock_on_release_phases(tmp_path: Path) -> None:
    def _paused_payload() -> dict[str, Any]:
        return {
            "status": "done",
            "stopped": [{"unit": "oc-archive-daily.timer", "manager": "system", "status": "stopped"}],
            "frozen": [{"unit": "oc-archive-daily.service", "manager": "system", "status": "frozen"}],
            "pass_units_frozen": [{"unit": "oc-pass-55-1.service", "manager": "user", "status": "frozen"}],
            "planned_timers": [],
            "planned_services": [],
            "planned_pass_units": [],
            "not_found": [],
            "errors": [],
        }

    # --- Case 1: thaw_scopes fails -> stops at 'thawed', halt.lock stays, no resume-outcome; retry completes remaining phases.
    d1 = tmp_path / "case_thaw"
    zone1 = d1 / "zone"
    zone1.mkdir(parents=True)
    reg1 = _make_registry(d1)
    cfg1 = _make_cfg(d1, folders=[str(zone1)], registry_path=str(reg1))
    cg1 = _FakeCgroupRoot(d1)
    scope1 = cg1.add_scope("s1", "oc-mem-t1.scope", [9101])
    # Replace cgroup.freeze with a directory so write_text fails with EISDIR (OSError -> 'not known').
    (scope1 / "cgroup.freeze").unlink()
    (scope1 / "cgroup.freeze").mkdir()
    (scope1 / "cgroup.events").write_text("frozen 1\n", encoding="utf-8")
    fp1 = _FakeProc(d1)
    fp1.add_proc(9102, uid=_CURRENT_UID, ppid=1, cwd=zone1, start_ticks=9102)

    _seed_halted_incident(
        cfg1,
        "INC-WO7-THAW",
        witnesses=[{"pid": 9102, "pid_start": 9102, "boot_id": _TEST_BOOT_ID, "matched_path": str(zone1), "status": "stopped"}],
        scopes=[{"scope": str(scope1), "name": "oc-mem-t1.scope", "pids": [9101], "status": "frozen"}],
        paused=_paused_payload(),
    )
    notifies1: list[str] = []
    run_sys1, sys_calls1 = _fake_systemctl_factory()
    w1 = tw.Watcher(
        cfg1,
        cgroup_root=cg1.root,
        proc_root=fp1.root,
        boot_id_path=fp1.boot_id_path,
        registry_path=reg1,
        run_systemctl=run_sys1,
        notify_cmd_fn=lambda _c, iid, kind: (notifies1.append(kind), {"ok": True, "message_id": 1, "key": f"{kind}:{iid}"})[1],
        peers_cmd_fn=lambda _c: [],
        pidfd_open_fn=fp1.pidfd_open,
        pidfd_send_signal_fn=fp1.pidfd_send_signal,
        close_fd_fn=fp1.close_fd,
        read_fdinfo_pid_fn=fp1.read_fdinfo_pid,
        on_freeze_write=cg1.on_freeze_write,
    )
    try:
        req1a = tw.enqueue_resume_request(cfg1, force=True, incident_id="INC-WO7-THAW")
        res1a = w1.resume_requested(os.path.join(cfg1.state_dir, "resume", f"{req1a}.json"))
        assert res1a["status"] == "stopped" and res1a["phase"] == "thawed"
        assert os.path.exists(cfg1.halt_lock_path)
        assert notifies1 == ["resume-intent"]
        assert sys_calls1 == []
        assert fp1.signals == [(9102, signal.SIGCONT)]
        inc1a = tw.read_json_strict(Path(cfg1.state_dir) / "incidents" / "INC-WO7-THAW.json")
        assert inc1a["status"] == "stopped" and inc1a["stopped_at_phase"] == "thawed"
        assert inc1a["resume_phases"]["thawed"]["status"] == "not known"
        assert inc1a["resume_phases"]["units_thawed"]["status"] == "pending"
        assert inc1a["resume_phases"]["timers_restored"]["status"] == "pending"
        assert inc1a["resume_phases"]["outcomes_reported"]["status"] == "pending"

        # Clear fault and retry -> does NOT re-send resume-intent or SIGCONT; finishes thawed -> units -> timers -> outcome -> unlink.
        (scope1 / "cgroup.freeze").rmdir()
        (scope1 / "cgroup.freeze").write_text("1\n", encoding="utf-8")
        req1b = tw.enqueue_resume_request(cfg1, force=True, incident_id="INC-WO7-THAW")
        res1b = w1.resume_requested(os.path.join(cfg1.state_dir, "resume", f"{req1b}.json"))
        assert res1b["status"] == "resumed"
        assert not os.path.exists(cfg1.halt_lock_path)
        assert notifies1 == ["resume-intent", "resume-outcome"]
        assert fp1.signals == [(9102, signal.SIGCONT)]
        assert cg1.writes == [("oc-mem-t1.scope", "0")]
        assert sys_calls1 == [
            ("user", ("thaw", "oc-pass-55-1.service")),
            ("system", ("thaw", "oc-archive-daily.service")),
            ("system", ("start", "oc-archive-daily.timer")),
        ]
    finally:
        w1.close()

    # --- Case 2: thaw_pass_units fails -> stops at 'units_thawed'; retry skips already-done 'thawed'.
    d2 = tmp_path / "case_units"
    zone2 = d2 / "zone"
    zone2.mkdir(parents=True)
    reg2 = _make_registry(d2)
    cfg2 = _make_cfg(d2, folders=[str(zone2)], registry_path=str(reg2))
    cg2 = _FakeCgroupRoot(d2)
    scope2 = cg2.add_scope("s2", "oc-mem-t2.scope", [9201])
    (scope2 / "cgroup.freeze").write_text("1\n", encoding="utf-8")
    (scope2 / "cgroup.events").write_text("frozen 1\n", encoding="utf-8")
    fp2 = _FakeProc(d2)

    _seed_halted_incident(
        cfg2,
        "INC-WO7-UNITS",
        scopes=[{"scope": str(scope2), "name": "oc-mem-t2.scope", "pids": [9201], "status": "frozen"}],
        paused=_paused_payload(),
    )
    notifies2: list[str] = []
    fails2: set[tuple[str, str, str]] = {("user", "thaw", "oc-pass-55-1.service")}
    run_sys2, sys_calls2 = _fake_systemctl_factory(fail_calls=fails2)
    w2 = tw.Watcher(
        cfg2,
        cgroup_root=cg2.root,
        proc_root=fp2.root,
        boot_id_path=fp2.boot_id_path,
        registry_path=reg2,
        run_systemctl=run_sys2,
        notify_cmd_fn=lambda _c, iid, kind: (notifies2.append(kind), {"ok": True, "message_id": 2, "key": f"{kind}:{iid}"})[1],
        peers_cmd_fn=lambda _c: [],
        on_freeze_write=cg2.on_freeze_write,
    )
    try:
        req2a = tw.enqueue_resume_request(cfg2, force=True, incident_id="INC-WO7-UNITS")
        res2a = w2.resume_requested(os.path.join(cfg2.state_dir, "resume", f"{req2a}.json"))
        assert res2a["status"] == "stopped" and res2a["phase"] == "units_thawed"
        assert os.path.exists(cfg2.halt_lock_path)
        assert notifies2 == ["resume-intent"]
        assert cg2.writes == [("oc-mem-t2.scope", "0")]
        assert sys_calls2 == [("user", ("thaw", "oc-pass-55-1.service"))]
        inc2a = tw.read_json_strict(Path(cfg2.state_dir) / "incidents" / "INC-WO7-UNITS.json")
        assert inc2a["status"] == "stopped" and inc2a["stopped_at_phase"] == "units_thawed"
        assert inc2a["resume_phases"]["thawed"]["status"] == "done"
        assert inc2a["resume_phases"]["units_thawed"]["status"] == "not known"
        assert inc2a["resume_phases"]["timers_restored"]["status"] == "pending"

        # Clear fault and retry -> 'thawed' is NOT re-run; only units_thawed -> timers_restored -> outcome -> unlink run.
        fails2.clear()
        sys_calls2.clear()
        req2b = tw.enqueue_resume_request(cfg2, force=True, incident_id="INC-WO7-UNITS")
        res2b = w2.resume_requested(os.path.join(cfg2.state_dir, "resume", f"{req2b}.json"))
        assert res2b["status"] == "resumed"
        assert not os.path.exists(cfg2.halt_lock_path)
        assert notifies2 == ["resume-intent", "resume-outcome"]
        assert cg2.writes == [("oc-mem-t2.scope", "0")]
        assert sys_calls2 == [
            ("user", ("thaw", "oc-pass-55-1.service")),
            ("system", ("thaw", "oc-archive-daily.service")),
            ("system", ("start", "oc-archive-daily.timer")),
        ]
    finally:
        w2.close()

    # --- Case 3: restore_timers fails (service thaw, then timer start) -> stops at 'timers_restored'; retry runs ONLY timers_restored.
    d3 = tmp_path / "case_timers"
    zone3 = d3 / "zone"
    zone3.mkdir(parents=True)
    reg3 = _make_registry(d3)
    cfg3 = _make_cfg(d3, folders=[str(zone3)], registry_path=str(reg3))
    cg3 = _FakeCgroupRoot(d3)
    scope3 = cg3.add_scope("s3", "oc-mem-t3.scope", [9301])
    (scope3 / "cgroup.freeze").write_text("1\n", encoding="utf-8")
    (scope3 / "cgroup.events").write_text("frozen 1\n", encoding="utf-8")
    fp3 = _FakeProc(d3)

    _seed_halted_incident(
        cfg3,
        "INC-WO7-TIMERS",
        scopes=[{"scope": str(scope3), "name": "oc-mem-t3.scope", "pids": [9301], "status": "frozen"}],
        paused=_paused_payload(),
    )
    notifies3: list[str] = []
    fails3: set[tuple[str, str, str]] = {("system", "thaw", "oc-archive-daily.service")}
    run_sys3, sys_calls3 = _fake_systemctl_factory(fail_calls=fails3)
    w3 = tw.Watcher(
        cfg3,
        cgroup_root=cg3.root,
        proc_root=fp3.root,
        boot_id_path=fp3.boot_id_path,
        registry_path=reg3,
        run_systemctl=run_sys3,
        notify_cmd_fn=lambda _c, iid, kind: (notifies3.append(kind), {"ok": True, "message_id": 3, "key": f"{kind}:{iid}"})[1],
        peers_cmd_fn=lambda _c: [],
        on_freeze_write=cg3.on_freeze_write,
    )
    try:
        req3a = tw.enqueue_resume_request(cfg3, force=True, incident_id="INC-WO7-TIMERS")
        res3a = w3.resume_requested(os.path.join(cfg3.state_dir, "resume", f"{req3a}.json"))
        assert res3a["status"] == "stopped" and res3a["phase"] == "timers_restored"
        assert os.path.exists(cfg3.halt_lock_path)
        assert notifies3 == ["resume-intent"]
        inc3a = tw.read_json_strict(Path(cfg3.state_dir) / "incidents" / "INC-WO7-TIMERS.json")
        assert inc3a["status"] == "stopped" and inc3a["stopped_at_phase"] == "timers_restored"
        assert inc3a["resume_phases"]["thawed"]["status"] == "done"
        assert inc3a["resume_phases"]["units_thawed"]["status"] == "done"
        assert inc3a["resume_phases"]["timers_restored"]["status"] == "not known"
        assert inc3a["resume_phases"]["outcomes_reported"]["status"] == "pending"

        # Service thaw clears, timer start fails -> still stops at 'timers_restored' without re-running thawed or units_thawed.
        fails3.clear()
        fails3.add(("system", "start", "oc-archive-daily.timer"))
        sys_calls3.clear()
        req3b = tw.enqueue_resume_request(cfg3, force=True, incident_id="INC-WO7-TIMERS")
        res3b = w3.resume_requested(os.path.join(cfg3.state_dir, "resume", f"{req3b}.json"))
        assert res3b["status"] == "stopped" and res3b["phase"] == "timers_restored"
        assert os.path.exists(cfg3.halt_lock_path)
        assert notifies3 == ["resume-intent"]
        assert cg3.writes == [("oc-mem-t3.scope", "0")]
        assert sys_calls3 == [
            ("system", ("thaw", "oc-archive-daily.service")),
            ("system", ("start", "oc-archive-daily.timer")),
        ]

        # All faults cleared -> ONLY timers_restored runs, then resume-outcome, then halt.lock unlink.
        fails3.clear()
        sys_calls3.clear()
        req3c = tw.enqueue_resume_request(cfg3, force=True, incident_id="INC-WO7-TIMERS")
        res3c = w3.resume_requested(os.path.join(cfg3.state_dir, "resume", f"{req3c}.json"))
        assert res3c["status"] == "resumed"
        assert not os.path.exists(cfg3.halt_lock_path)
        assert notifies3 == ["resume-intent", "resume-outcome"]
        assert cg3.writes == [("oc-mem-t3.scope", "0")]
        assert sys_calls3 == [
            ("system", ("thaw", "oc-archive-daily.service")),
            ("system", ("start", "oc-archive-daily.timer")),
        ]
    finally:
        w3.close()


# ------------------------------------------------------------------------------ WO-1 (Unit 8 Chain 3 r1)


def test_completed_pass_user_verb_clears_open_fault_and_noops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """WO-1 (Design §3.15.4 / D4-22 (iv)): _completed-pass attests job:oc-tripwire (act 'notice'), clears open fault head via UnitNotices.completed_pass, no-ops cleanly without fault, and refuses unattested callers."""
    cfg = _make_cfg(tmp_path)
    store = _attested_store(tmp_path, monkeypatch)
    try:
        # 1. Seed open fault head via real UnitNotices.stopped; completed_pass_notice commits superseding all-clear.
        with store.write(("state", "supervision")) as tx:
            fault = UnitNotices.stopped(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-tripwire.service",
                    "meaning": "fault",
                    "reason": "execution_failed",
                    "source": "stop",
                    "sender": "job:oc-tripwire",
                    "invocation_id": "inv-tw-fail-1",
                    "service_result": "watchdog",
                    "exit_code": "killed",
                    "exit_status": 6,
                    "observed_at": 1000.0,
                },
            )
        fault_msg_id = fault["message_id"]
        assert Room.over(store).unit_notice("system", "oc-tripwire.service")["data"]["meaning"] == "fault"

        res = tw.completed_pass_notice(cfg, store=store, env={"INVOCATION_ID": "inv-tw-ok-2"})
        assert res["ok"] is True
        assert res["published"] is True
        assert res["meaning"] == "all_clear"
        assert res["supersedes"] == fault_msg_id

        head_ans = Room.over(store).unit_notice("system", "oc-tripwire.service")
        assert head_ans["ok"] is True
        head = head_ans["data"]
        assert head["meaning"] == "all_clear"
        assert head["reason"] == "completed_pass"
        assert head["source"] == "completed_pass"
        assert head["invocation_id"] == "inv-tw-ok-2"

        msg_ans = Room.over(store).message_by_key(f"unit-notice:system:oc-tripwire.service:clear:{fault_msg_id}")
        assert msg_ans["ok"] is True
        msg = msg_ans["data"]
        assert msg["id"] == head["message_id"]
        assert msg["sender"] == "job:oc-tripwire"
        assert msg["to"] == "role:primary"
        assert msg["kind"] == "notice"
        assert msg["delivery"] == "steer"
        assert msg["wake"] == "now"
        assert msg["supersedes"] == fault_msg_id

        # Second call after all_clear is a clean no-op with zero extra Mail rows.
        res2 = tw.completed_pass_notice(cfg, store=store, env={"INVOCATION_ID": "inv-tw-ok-2"})
        assert res2 == {"ok": True, "published": False, "action": "noop", "unit": "oc-tripwire.service"}
        with store.read_snapshot() as snap:
            assert snap.read("SELECT count(*) AS c FROM messages")[0]["c"] == 2
    finally:
        store.close()

    # 2. Clean no-op (zero Mail message) when no fault head is open.
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    clean_store = _attested_store(clean_dir, monkeypatch)
    try:
        res_clean = tw.completed_pass_notice(cfg, store=clean_store, env={})
        assert res_clean == {"ok": True, "published": False, "action": "noop", "unit": "oc-tripwire.service"}
        assert Room.over(clean_store).unit_notice("system", "oc-tripwire.service")["code"] == "not_found"
        with clean_store.read_snapshot() as snap:
            assert snap.read("SELECT count(*) AS c FROM messages")[0]["c"] == 0
    finally:
        clean_store.close()

    # 3. CLI _completed-pass round-trip over a real file-backed private Store.
    db_path = tmp_path / "cli_engine.sqlite3"
    cli_store = Store.open(db_path, create=True)
    try:
        state_schema.ensure(cli_store)
        supervision_schema.ensure(cli_store)
        with cli_store.write(("state", "supervision")) as tx:
            cli_fault = UnitNotices.stopped(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-tripwire.service",
                    "meaning": "fault",
                    "reason": "execution_failed",
                    "source": "stop",
                    "sender": "job:oc-tripwire",
                    "invocation_id": "inv-tw-cli-fail",
                    "service_result": "exit-code",
                    "exit_code": "exited",
                    "exit_status": 1,
                    "observed_at": 1100.0,
                },
            )
    finally:
        cli_store.close()

    monkeypatch.setenv("INVOCATION_ID", "inv-tw-cli-ok")
    for sess_var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(sess_var, raising=False)
    capsys.readouterr()
    rc = tw.main(["--config", cfg.path, "_completed-pass", "--store", str(db_path)])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["ok"] is True and cli_out["published"] is True and cli_out["supersedes"] == cli_fault["message_id"]
    verify_store = Store.open(db_path)
    try:
        cli_head = Room.over(verify_store).unit_notice("system", "oc-tripwire.service")["data"]
        assert cli_head["meaning"] == "all_clear"
        assert cli_head["source"] == "completed_pass"
        assert cli_head["invocation_id"] == "inv-tw-cli-ok"
    finally:
        verify_store.close()

    # 4. Strict I-3 attestation refuses wrong unit or session env var before touching any Store.
    wrong_cg = tmp_path / "wrong_cgroup"
    wrong_cg.write_text("0::/system.slice/oc-boom.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", wrong_cg)
    with pytest.raises(identity.IdentityRefused) as err_wrong:
        tw.completed_pass_notice(cfg, store_path=tmp_path / "never_opened.sqlite3", env={})
    assert err_wrong.value.code == "not_attested"

    right_cg = tmp_path / "right_cgroup"
    right_cg.write_text("0::/system.slice/oc-tripwire.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", right_cg)
    with pytest.raises(identity.IdentityRefused) as err_sess:
        tw.completed_pass_notice(cfg, store_path=tmp_path / "never_opened.sqlite3", env={"OPENCODE_SESSION_ID": "ses_bad"})
    assert err_sess.value.code == "not_attested"


def test_watcher_run_completed_pass_once_retry_on_failure_and_closure_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO-1: Watcher.run invokes user-context _completed-pass once after pass 1 before WATCHDOG=1 (not on pass 2), withholds WATCHDOG=1 & retries on failure, skips in drill mode, and preserves zero-Store top-level closure."""
    zone = tmp_path / "zone"
    zone.mkdir()
    (zone / tw.SENTINEL_NAME).write_text("x", encoding="utf-8")
    cfg = _make_cfg(tmp_path, folders=[str(zone)])
    cg = _FakeCgroupRoot(tmp_path)
    fp = _FakeProc(tmp_path)
    run_sys, _ = _fake_systemctl_factory()

    # (a) Normal mode: invoked ONCE after pass 1 BEFORE WATCHDOG=1, forwarding INVOCATION_ID, and NOT on pass 2.
    monkeypatch.setenv("INVOCATION_ID", "inv-tw-run-7")
    events: list[str] = []
    seen_calls: list[tuple[list[str], dict[str, str] | None]] = []

    def _run_user_ok(_c: tw.Config, argv: list[str], **kw: Any) -> subprocess.CompletedProcess:
        seen_calls.append((list(argv), kw.get("extra_env")))
        events.append("completed_pass")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "published": False, "action": "noop"}) + "\n", "")

    w = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        run_user_fn=_run_user_ok,
        sd_notify_fn=events.append,
    )
    w.ino.read = lambda timeout=None: []  # type: ignore[method-assign]
    try:
        w.run(max_passes=2)
    finally:
        w.close()

    assert events == ["READY=1", "completed_pass", "WATCHDOG=1", "WATCHDOG=1"]
    assert len(seen_calls) == 1
    assert seen_calls[0][0][2:] == ["tripwire", "--config", cfg.path, "_completed-pass"]
    assert seen_calls[0][1] == {"INVOCATION_ID": "inv-tw-run-7"}

    # (b) Failure on pass 1 logs loudly, does NOT mark all_clear_checked, withholds WATCHDOG=1, and retries on pass 2.
    events_fail: list[str] = []
    attempt = 0

    def _run_user_flaky(_c: tw.Config, argv: list[str], **_kw: Any) -> subprocess.CompletedProcess:
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            events_fail.append("completed_pass_fail")
            return subprocess.CompletedProcess(argv, 1, "", "not_attested: synthetic error\n")
        events_fail.append("completed_pass_ok")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "published": True}) + "\n", "")

    w_fail = tw.Watcher(
        cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        run_user_fn=_run_user_flaky,
        sd_notify_fn=events_fail.append,
    )
    w_fail.ino.read = lambda timeout=None: []  # type: ignore[method-assign]
    try:
        w_fail.run(max_passes=2)
    finally:
        w_fail.close()

    assert events_fail == ["READY=1", "completed_pass_fail", "completed_pass_ok", "WATCHDOG=1"]
    assert attempt == 2
    assert "completed-pass all-clear check failed" in Path(cfg.state_dir, "tripwire.log").read_text(encoding="utf-8")

    # (c) Drill mode skips _completed-pass completely.
    drill_dir = tmp_path / "drill"
    drill_dir.mkdir()
    drill_cfg = _make_cfg(drill_dir, folders=[str(zone)], drill={"scope_pid": 99999})
    drill_events: list[str] = []
    drill_calls = 0

    def _run_user_never(_c: tw.Config, argv: list[str], **_kw: Any) -> subprocess.CompletedProcess:
        nonlocal drill_calls
        drill_calls += 1
        return subprocess.CompletedProcess(argv, 0, "{}\n", "")

    w_drill = tw.Watcher(
        drill_cfg,
        cgroup_root=cg.root,
        proc_root=fp.root,
        boot_id_path=fp.boot_id_path,
        run_systemctl=run_sys,
        run_user_fn=_run_user_never,
        sd_notify_fn=drill_events.append,
    )
    w_drill.ino.read = lambda timeout=None: []  # type: ignore[method-assign]
    try:
        w_drill.run(max_passes=2)
    finally:
        w_drill.close()

    assert drill_calls == 0
    assert drill_events == ["READY=1", "WATCHDOG=1", "WATCHDOG=1"]

    # (d) Root watcher closure stays 100% clean (zero Room/Store/Mail/supervision imports at module top level).
    tw.verify_closure_top_imports(SCRIPTS_DIR / "oc_tripwire.py")
    iso_dir = tmp_path / "iso_commit"
    (iso_dir / "engine" / "state").mkdir(parents=True)
    (iso_dir / "config").mkdir(parents=True)
    (iso_dir / "oc_tripwire.py").write_bytes((SCRIPTS_DIR / "oc_tripwire.py").read_bytes())
    (iso_dir / "engine" / "__init__.py").write_text('"""Pinned stdlib-only package."""\n', encoding="utf-8")
    (iso_dir / "engine" / "state" / "__init__.py").write_text('"""Pinned stdlib-only package."""\n', encoding="utf-8")
    (iso_dir / "engine" / "state" / "process.py").write_bytes((SCRIPTS_DIR / "engine" / "state" / "process.py").read_bytes())
    (iso_dir / "config" / "field_ownership.toml").write_bytes((REPO_ROOT / "config" / "field_ownership.toml").read_bytes())
    ok_iso, iso_msg = tw.verify_closure_isolated_import(iso_dir)
    assert ok_iso is True, iso_msg
