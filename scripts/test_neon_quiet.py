"""P2 rev 2.5 (§4.8.2 (a)): the machine's quiet reading in census.agy_processes, health(neon_quiet=True) and
oc.sh neon_switch quiet — fake /proc edge cases, live scratch agy process, and no-host CLI fallback."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

import pytest

import oc_neon_switch
import session_card as sc
from claude_headless import census
from claude_headless.antigravity import QUICK_SOURCE
from test_neon_account import AccountHarness, EMAIL_A, sha_id, until, write_login, write_registry


def _write_proc_entry(
    proc_root: Path,
    pid: int,
    *,
    comm: str,
    ppid: int = 1,
    start_ticks: str = "12345",
    state: str = "S",
    threads: int = 1,
    uid: int | None = None,
    environ: dict[str, str] | None = None,
    cmdline: bytes | None = None,
    fds: dict[str, str] | None = None,
    comm_unreadable: bool = False,
    fd_unreadable: bool = False,
) -> Path:
    entry = proc_root / str(pid)
    fd_dir = entry / "fd"
    fd_dir.mkdir(parents=True, exist_ok=True)
    uid_val = os.geteuid() if uid is None else uid
    (entry / "comm").write_text(comm + "\n", encoding="utf-8")
    (entry / "stat").write_text(
        f"{pid} ({comm}) {state} {ppid} {pid} {pid} 0 -1 0 0 0 0 0 0 0 0 0 20 0 {threads} 0 {start_ticks} 0 0\n",
        encoding="utf-8",
    )
    (entry / "status").write_text(
        f"Name:\t{comm}\nUid:\t{uid_val}\t{uid_val}\t{uid_val}\t{uid_val}\n",
        encoding="utf-8",
    )
    if cmdline is not None:
        (entry / "cmdline").write_bytes(cmdline)
    if environ is not None:
        raw = b"\0".join(f"{k}={v}".encode("utf-8") for k, v in environ.items()) + b"\0"
        (entry / "environ").write_bytes(raw)
    for fd_num, target in (fds or {}).items():
        os.symlink(target, fd_dir / str(fd_num))
    if comm_unreadable:
        (entry / "comm").chmod(0o000)
    if fd_unreadable:
        fd_dir.chmod(0o000)
    return entry


def _init_proc(tmp_path: Path, *, mounts: str = "proc /proc proc rw,nosuid,nodev,noexec,relatime 0 0\n") -> Path:
    root = tmp_path / "proc"
    root.mkdir(parents=True, exist_ok=True)
    (root / "mounts").write_text(mounts, encoding="utf-8")
    _write_proc_entry(root, 1, comm="init", ppid=0, uid=0)
    return root


def _write_user_manager_pair(proc_root):
    # Child first: the exemption must not depend on the process enumeration order.
    child = _write_proc_entry(
        proc_root, 908, comm="(sd-pam)", ppid=892, fds={"7": "anon_inode:[eventpoll]"})
    manager = _write_proc_entry(
        proc_root, 892, comm="systemd", cmdline=b"/usr/lib/systemd/systemd\0--user\0",
        fds={"7": "anon_inode:[eventpoll]"})
    return manager, child


def _deny_proc_fds(monkeypatch, entries, failure):
    fd_dirs = {entry / "fd" for entry in entries}
    real_iterdir, real_readlink = Path.iterdir, os.readlink

    def denied_list(path):
        if path in fd_dirs and failure == "listdir":
            raise PermissionError("fixture fd list denied")
        return real_iterdir(path)

    def denied_link(path, *args, **kwargs):
        if Path(path).parent in fd_dirs and failure == "readlink":
            raise PermissionError("fixture fd link denied")
        return real_readlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "iterdir", denied_list)
    monkeypatch.setattr(os, "readlink", denied_link)


# ------------------------------------------------------------------ fake /proc table cases


def test_fake_proc_yes_and_partial_name_ignored(tmp_path):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    login.write_text("{}", encoding="utf-8")
    _write_proc_entry(proc, 100, comm="python3")
    _write_proc_entry(proc, 101, comm="agy-wrapper")
    _write_proc_entry(proc, 102, comm="myagy")
    _write_proc_entry(proc, 103, comm="bash")

    res = census.agy_processes(proc_root=proc, login_path=login)
    assert res["verdict"] == "yes"
    assert res["quiet"] is True
    assert res["complete"] is True
    assert res["processes"] == []
    assert res["token_holders"] == []
    assert res["not_inspected"] == {"root": 1}
    assert res["fd_unread"] == 1
    assert res["host_fd_unread"] == 0
    assert res["login_file"]["exists"] is True
    assert res["login_file"]["changed_during_scan"] is False


def test_fake_proc_outside_agy_process_names_parent_and_answers_no(tmp_path):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    login.write_text("{}", encoding="utf-8")
    _write_proc_entry(proc, 200, comm="bash", ppid=1)
    _write_proc_entry(proc, 201, comm="agy", ppid=200, start_ticks="98765")

    res = census.agy_processes(proc_root=proc, login_path=login)
    assert res["verdict"] == "no"
    assert res["quiet"] is False
    assert len(res["processes"]) == 1
    row = res["processes"][0]
    assert row["pid"] == 201
    assert row["start_ticks"] == "98765"
    assert row["parent"] == {"pid": 200, "comm": "bash"}
    assert row["owner"] == "outside"
    assert row["known"] is None
    assert row["session"] is None


def test_fake_proc_login_holder_and_deleted_fd_answer_no(tmp_path):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    login.write_text("{}", encoding="utf-8")

    # Direct symlink to login file
    _write_proc_entry(proc, 300, comm="python3", fds={"7": str(login)})
    res1 = census.agy_processes(proc_root=proc, login_path=login)
    assert res1["verdict"] == "no" and res1["quiet"] is False
    assert len(res1["token_holders"]) == 1
    assert res1["token_holders"][0]["pid"] == 300 and res1["token_holders"][0]["comm"] == "python3"

    # Replaced file descriptor carrying kernel ' (deleted)' suffix still matches!
    (proc / "300" / "fd" / "7").unlink()
    os.symlink(str(login) + " (deleted)", proc / "300" / "fd" / "7")
    res2 = census.agy_processes(proc_root=proc, login_path=login)
    assert res2["verdict"] == "no" and res2["quiet"] is False
    assert len(res2["token_holders"]) == 1 and res2["token_holders"][0]["pid"] == 300


def test_fake_proc_comm_permission_error_hidepid_and_host_fd_unreadable_answer_unknown(tmp_path):
    # hidepid=2 mount -> unknown, never yes
    proc_hide = _init_proc(tmp_path / "h", mounts="proc /proc proc rw,nosuid,nodev,noexec,relatime,hidepid=2 0 0\n")
    login = tmp_path / "login.json"
    res_hide = census.agy_processes(proc_root=proc_hide, login_path=login)
    assert res_hide["verdict"] == "unknown" and res_hide["quiet"] is None
    assert "hidepid" in (res_hide["reason"] or "")
    assert census._agy_processes_scan(
        proc_root=proc_hide, login_path=login, include_login=False)["verdict"] == "unknown"

    # comm PermissionError -> unknown, never yes
    proc_perm = _init_proc(tmp_path / "p")
    p_entry = _write_proc_entry(proc_perm, 400, comm="python3", comm_unreadable=True)
    try:
        res_perm = census.agy_processes(proc_root=proc_perm, login_path=login)
        assert res_perm["verdict"] == "unknown" and res_perm["quiet"] is None
        assert res_perm["reason"] == "comm_unreadable"
        assert census._agy_processes_scan(
            proc_root=proc_perm, login_path=login, include_login=False)["verdict"] == "unknown"
    finally:
        (p_entry / "comm").chmod(0o644)

    # Full quiet retains unknown; gate-open's process-only scope makes no holder claim (DR-034).
    proc_fd = _init_proc(tmp_path / "f")
    f_entry = _write_proc_entry(proc_fd, 401, comm="python3", fd_unreadable=True)
    try:
        res_fd = census.agy_processes(proc_root=proc_fd, login_path=login)
        assert res_fd["verdict"] == "unknown" and res_fd["quiet"] is None
        assert res_fd["fd_unread"] >= 2  # root pid 1 + host pid 401
        assert res_fd["host_fd_unread"] == 1
        assert res_fd["reason"] == "fd_unreadable"
        process_only = census._agy_processes_scan(proc_root=proc_fd, login_path=login, include_login=False)
        assert process_only["verdict"] == "yes" and process_only["complete"] is True
        assert process_only["scope"]["token_holders"] is None
    finally:
        (f_entry / "fd").chmod(0o755)


@pytest.mark.parametrize("failure", ["listdir", "readlink"])
def test_same_uid_fd_eacces_is_unknown_only_for_the_login_holder_claim(tmp_path, monkeypatch, failure):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    login.write_text("{}", encoding="utf-8")
    entry = _write_proc_entry(proc, 892, comm="ordinary-process", fds={"7": str(login)})
    real_iterdir, real_readlink = Path.iterdir, os.readlink
    denied = []

    def fd_iterdir(path):
        if path == entry / "fd" and failure == "listdir":
            denied.append("listdir")
            raise PermissionError("fixture fd list denied")
        return real_iterdir(path)

    def fd_readlink(path, *args, **kwargs):
        if Path(path) == entry / "fd" / "7" and failure == "readlink":
            denied.append("readlink")
            raise PermissionError("fixture fd link denied")
        return real_readlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "iterdir", fd_iterdir)
    monkeypatch.setattr(os, "readlink", fd_readlink)
    full = census.agy_processes(proc_root=proc, login_path=login)
    assert full["verdict"] == "unknown" and full["reason"] == "fd_unreadable"
    assert full["host_fd_unread"] == 1 and denied == [failure]

    denied.clear()
    process_only = census._agy_processes_scan(proc_root=proc, login_path=login, include_login=False)
    assert process_only["verdict"] == "yes" and process_only["complete"] is True
    assert process_only["processes"] == [] and process_only["token_holders"] == []
    assert process_only["scope"]["token_holders"] is None
    assert process_only["login_file"]["exists"] is None
    assert process_only["login_file"]["changed_during_scan"] is None
    assert process_only["host_fd_unread"] == 0 and denied == []

    # An exact agy name still refuses the process-only gate check despite unreadable fds.
    (entry / "comm").write_text("agy\n", encoding="utf-8")
    busy = census._agy_processes_scan(proc_root=proc, login_path=login, include_login=False)
    assert busy["verdict"] == "no" and busy["processes"][0]["pid"] == 892


@pytest.mark.parametrize("failure", ["listdir", "readlink"])
@pytest.mark.parametrize("third", [None, "unreadable", "holder", "agy"])
def test_full_quiet_exempts_only_the_exact_manager_pair(tmp_path, monkeypatch, failure, third):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    login.write_text("{}", encoding="utf-8")
    manager, child = _write_user_manager_pair(proc)
    denied = [manager, child]
    if third is not None:
        outsider = _write_proc_entry(
            proc, 999, comm="agy" if third == "agy" else "python3",
            uid=os.geteuid() + 1 if third == "agy" else os.geteuid(),
            fds={"7": str(login) if third == "holder" else "anon_inode:[eventpoll]"})
        if third == "unreadable":
            denied.append(outsider)
    _deny_proc_fds(monkeypatch, denied, failure)

    result = census.agy_processes(proc_root=proc, login_path=login)
    by_pid = {row["pid"]: row for row in result["login_fd_exemptions"]}
    assert set(by_pid) == {892, 908}
    assert by_pid[892]["reason"] == "host_user_manager" and by_pid[892]["parent_pid"] == 1
    assert by_pid[908]["reason"] == "host_user_manager_sd_pam" and by_pid[908]["parent_pid"] == 892
    if third == "unreadable":
        assert result["verdict"] == "unknown" and result["reason"] == "fd_unreadable"
        assert result["host_fd_unread"] == 1 and result["complete"] is False
    elif third == "holder":
        assert result["verdict"] == "no" and result["token_holders"][0]["pid"] == 999
    elif third == "agy":
        assert result["verdict"] == "no" and result["processes"][0]["pid"] == 999
    else:
        assert result["verdict"] == "yes" and result["quiet"] is True and result["complete"] is True
        assert result["host_fd_unread"] == 0
        assert result["processes"] == result["token_holders"] == []

    process_only = census._agy_processes_scan(proc_root=proc, login_path=login, include_login=False)
    assert process_only["login_fd_exemptions"] == []
    assert process_only["verdict"] == ("no" if third == "agy" else "yes")


@pytest.mark.parametrize("impostor", [
    "wrong cmdline", "extra argument", "wrong executable", "wrong manager uid",
    "wrong manager parent", "wrong child parent", "wrong manager name", "wrong child name",
])
def test_manager_pair_impostors_keep_unreadable_host_tables_unknown(tmp_path, monkeypatch, impostor):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    exact_cmdline = b"/usr/lib/systemd/systemd\0--user\0"
    cmdline = {
        "wrong cmdline": b"/usr/lib/systemd/systemd\0--system\0",
        "extra argument": exact_cmdline + b"--test\0",
        "wrong executable": b"/tmp/systemd\0--user\0",
    }.get(impostor, exact_cmdline)
    child = _write_proc_entry(
        proc, 908, comm="sd-pam" if impostor == "wrong child name" else "(sd-pam)",
        ppid=891 if impostor == "wrong child parent" else 892,
        fds={"7": "anon_inode:[eventpoll]"})
    manager = _write_proc_entry(
        proc, 892, comm="systemd-helper" if impostor == "wrong manager name" else "systemd",
        ppid=2 if impostor == "wrong manager parent" else 1,
        uid=os.geteuid() + 1 if impostor == "wrong manager uid" else os.geteuid(),
        cmdline=cmdline, fds={"7": "anon_inode:[eventpoll]"})
    _deny_proc_fds(monkeypatch, [manager, child], "listdir")
    result = census.agy_processes(proc_root=proc, login_path=login)
    assert result["verdict"] == "unknown" and result["reason"] == "fd_unreadable"
    expected = {892} if impostor in ("wrong child parent", "wrong child name") else set()
    assert {row["pid"] for row in result["login_fd_exemptions"]} == expected
    # A different uid is outside the holder claim, but cannot exempt this host user's child.
    assert result["host_fd_unread"] >= 1


@pytest.mark.parametrize("unreadable", ["cmdline", "stat"])
def test_unreadable_manager_identity_grants_no_fd_exemption(tmp_path, monkeypatch, unreadable):
    proc = _init_proc(tmp_path)
    manager, child = _write_user_manager_pair(proc)
    _deny_proc_fds(monkeypatch, [manager, child], "listdir")
    real_bytes, real_text = Path.read_bytes, Path.read_text

    def denied_bytes(path):
        if path == manager / unreadable:
            raise PermissionError("fixture manager identity denied")
        return real_bytes(path)

    def denied_text(path, *args, **kwargs):
        if path == manager / unreadable:
            raise PermissionError("fixture manager identity denied")
        return real_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", denied_bytes)
    monkeypatch.setattr(Path, "read_text", denied_text)
    result = census.agy_processes(proc_root=proc, login_path=tmp_path / "no-login")
    assert result["verdict"] == "unknown" and result["reason"] == "fd_unreadable"
    assert result["host_fd_unread"] == 2 and result["login_fd_exemptions"] == []


@pytest.mark.parametrize("holder_pid", [892, 908])
def test_even_an_exact_manager_shape_with_a_readable_login_holder_answers_no(tmp_path, holder_pid):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    login.write_text("{}", encoding="utf-8")
    _write_user_manager_pair(proc)
    fd = proc / str(holder_pid) / "fd" / "7"
    fd.unlink()
    fd.symlink_to(login)
    result = census.agy_processes(proc_root=proc, login_path=login)
    assert result["verdict"] == "no" and result["reason"] == "login_file_held"
    assert result["token_holders"][0]["pid"] == holder_pid
    assert result["login_fd_exemptions"] == []


def test_another_users_sd_pam_is_not_a_host_user_fd_exemption(tmp_path, monkeypatch):
    proc = _init_proc(tmp_path)
    manager, child = _write_user_manager_pair(proc)
    other_uid = os.geteuid() + 1
    (child / "status").write_text(f"Uid:\t{other_uid}\t{other_uid}\t{other_uid}\t{other_uid}\n")
    _deny_proc_fds(monkeypatch, [manager, child], "listdir")
    result = census.agy_processes(proc_root=proc, login_path=tmp_path / "no-login")
    assert result["verdict"] == "yes"
    assert [row["pid"] for row in result["login_fd_exemptions"]] == [892]
    assert sum(result["not_inspected"].values()) == 2  # root and the other user's child


def test_full_host_health_and_cli_print_the_fd_exemptions(tmp_path, monkeypatch):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            manager, child = _write_user_manager_pair(rig.proc_dir)
            _deny_proc_fds(monkeypatch, [manager, child], "listdir")
            health = await rig.client.acall("health", neon_quiet=True)
            quiet = health["neon_quiet"]
            assert quiet["verdict"] == "yes" and quiet["complete"] is True
            assert {row["pid"] for row in quiet["login_fd_exemptions"]} == {892, 908}
            printed = oc_neon_switch._format_quiet(quiet)
            assert "login fd exemption: pid=892 comm=systemd" in printed
            assert "login fd exemption: pid=908 comm=(sd-pam)" in printed
        finally:
            await rig.finish()

    asyncio.run(scenario())


def test_zombie_has_no_fds_but_an_agy_zombie_still_answers_no(tmp_path, monkeypatch):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    login.write_text("{}", encoding="utf-8")
    entry = _write_proc_entry(proc, 501, comm="python3", state="Z")
    real_iterdir = Path.iterdir

    def no_zombie_fds(path):
        if path == entry / "fd":
            raise AssertionError("a zombie has released every open file")
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", no_zombie_fds)
    quiet = census.agy_processes(proc_root=proc, login_path=login)
    assert quiet["verdict"] == "yes" and quiet["host_fd_unread"] == 0
    (entry / "comm").write_text("agy\n", encoding="utf-8")
    busy = census.agy_processes(proc_root=proc, login_path=login)
    assert busy["verdict"] == "no" and busy["processes"][0]["pid"] == 501


def test_zombie_leader_with_other_threads_cannot_exempt_their_files(tmp_path, monkeypatch):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    login.write_text("{}", encoding="utf-8")
    entry = _write_proc_entry(proc, 503, comm="python3", state="Z", threads=2, fds={"7": str(login)})
    holder = census.agy_processes(proc_root=proc, login_path=login)
    assert holder["verdict"] == "no" and holder["token_holders"][0]["pid"] == 503
    real_iterdir = Path.iterdir

    def denied_fds(path):
        if path == entry / "fd":
            raise PermissionError("fixture zombie leader fd list denied")
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", denied_fds)
    unproved = census.agy_processes(proc_root=proc, login_path=login)
    assert unproved["verdict"] == "unknown" and unproved["reason"] == "fd_unreadable"


@pytest.mark.parametrize("stat_text", [None, "malformed stat"])
def test_unproved_zombie_cannot_exempt_an_unreadable_fd_table(tmp_path, monkeypatch, stat_text):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    entry = _write_proc_entry(proc, 502, comm="python3")
    if stat_text is None:
        (entry / "stat").unlink()
    else:
        (entry / "stat").write_text(stat_text, encoding="utf-8")
    real_iterdir = Path.iterdir

    def denied_fds(path):
        if path == entry / "fd":
            raise PermissionError("fixture fd list denied")
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", denied_fds)
    quiet = census.agy_processes(proc_root=proc, login_path=login)
    assert quiet["verdict"] == "unknown" and quiet["reason"] == "fd_unreadable"


@pytest.mark.parametrize("failure", ["listdir", "readlink"])
def test_gate_open_uses_process_only_scope_before_and_after_quota(tmp_path, monkeypatch, failure):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            entry = _write_proc_entry(rig.proc_dir, 908, comm="ordinary-process", fds={"7": str(rig.login_file)})
            real_iterdir, real_readlink = Path.iterdir, os.readlink

            def denied_fds(path):
                if path == entry / "fd" and failure == "listdir":
                    raise PermissionError("fixture fd list denied")
                return real_iterdir(path)

            def denied_link(path, *args, **kwargs):
                if Path(path) == entry / "fd" / "7" and failure == "readlink":
                    raise PermissionError("fixture fd link denied")
                return real_readlink(path, *args, **kwargs)

            monkeypatch.setattr(Path, "iterdir", denied_fds)
            monkeypatch.setattr(os, "readlink", denied_link)
            full = await rig.host.antigravity.neon_quiet()
            assert full["verdict"] == "unknown" and full["reason"] == "fd_unreadable"
            process_only = await rig.host.antigravity.neon_quiet(include_login=False)
            assert process_only["verdict"] == "yes" and process_only["scope"]["token_holders"] is None
            opened = await rig.open_gate()
            assert opened["gate"]["state"] == "open" and len(rig.quota_calls) == 1
        finally:
            await rig.finish()

    asyncio.run(scenario())


def test_fake_proc_pid_exiting_mid_scan_skipped_and_login_rewritten_during_scan_answers_no(tmp_path, monkeypatch):
    proc = _init_proc(tmp_path)
    login = tmp_path / "antigravity-oauth-token"
    login.write_text('{"v": 1}', encoding="utf-8")
    _write_proc_entry(proc, 500, comm="python3")
    # PID 501 has no comm file (simulates exiting between iterdir and comm read -> FileNotFoundError -> skipped)
    (proc / "501").mkdir()

    res_exit = census.agy_processes(proc_root=proc, login_path=login)
    assert res_exit["verdict"] == "yes" and res_exit["quiet"] is True

    # Rewrite login file between start and end stat -> verdict 'no', changed_during_scan True
    real_ident = census._file_identity
    calls = {"n": 0}

    def mutating_ident(path):
        calls["n"] += 1
        if calls["n"] == 2:
            login.write_text('{"v": 2, "extra": "rewritten-during-scan"}', encoding="utf-8")
        return real_ident(path)

    monkeypatch.setattr(census, "_file_identity", mutating_ident)
    res_changed = census.agy_processes(proc_root=proc, login_path=login)
    assert res_changed["verdict"] == "no" and res_changed["quiet"] is False
    assert res_changed["login_file"]["changed_during_scan"] is True


def test_host_neon_quiet_classifies_host_host_orphan_outside_and_stale(tmp_path, monkeypatch):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            await rig.open_gate("neon:personal")
            _, s_live = await rig.launch()
            _, s_stale = await rig.launch()
            rec_live = s_live.record
            pw = rec_live["process_witness"]
            # Put three agy entries into fake /proc:
            # 1) s_live's exact witness -> known=True, owner='host'
            _write_proc_entry(
                rig.proc_dir, pw["pid"], comm="agy", ppid=os.getpid(), start_ticks=str(pw["start_ticks"]),
                environ={
                    "AGY_CONTEXT_EXECUTION_ID": rec_live["execution_id"],
                    "AGY_CONTEXT_GENERATION": str(rec_live["generation"]),
                    "AGY_CONTEXT_BINDING": s_live.binding,
                },
            )
            # 2) an orphan carrying s_live's binding with a different pid/start_ticks -> known=True, owner='host_orphan'
            _write_proc_entry(
                rig.proc_dir, pw["pid"] + 50000, comm="agy", ppid=1, start_ticks="777777",
                environ={
                    "AGY_CONTEXT_EXECUTION_ID": rec_live["execution_id"],
                    "AGY_CONTEXT_GENERATION": str(rec_live["generation"]),
                    "AGY_CONTEXT_BINDING": s_live.binding,
                },
            )
            # 3) an unhosted outside agy process -> known=False, owner='outside'
            _write_proc_entry(rig.proc_dir, 88888, comm="agy", ppid=1, start_ticks="55555")
            # s_stale is live in the host's sessions, but absent from fake /proc -> listed in stale!

            health = await rig.client.acall("health", neon_quiet=True)
            nq = health["neon_quiet"]
            assert nq["verdict"] == "no" and nq["quiet"] is False
            by_pid = {row["pid"]: row for row in nq["processes"]}
            assert by_pid[pw["pid"]]["known"] is True and by_pid[pw["pid"]]["owner"] == "host"
            assert by_pid[pw["pid"]]["session"] == rec_live["execution_id"]
            assert by_pid[pw["pid"]]["account"] == {"identity": sha_id(EMAIL_A), "label": "neon:personal"}

            assert by_pid[pw["pid"] + 50000]["known"] is True and by_pid[pw["pid"] + 50000]["owner"] == "host_orphan"
            assert by_pid[pw["pid"] + 50000]["session"] == rec_live["execution_id"]

            assert by_pid[88888]["known"] is False and by_pid[88888]["owner"] == "outside"
            assert by_pid[88888]["account"] is None

            stale_eids = [row["execution_id"] for row in nq["stale"]]
            assert s_stale.record["execution_id"] in stale_eids
            assert rec_live["execution_id"] not in stale_eids
            assert nq["gate"]["state"] == "open"
            assert nq["login_account"] == {"identity": sha_id(EMAIL_A), "label": "neon:personal"}
        finally:
            await rig.finish()

    asyncio.run(scenario())


# ------------------------------------------------------------------ live scratch agy process + no-host CLI


def test_live_scratch_agy_process_detected_by_real_proc_and_cli_without_host(tmp_path, monkeypatch, capsys):
    sleep_bin = shutil.which("sleep")
    assert sleep_bin, "sleep binary must exist on Linux"
    scratch_agy = tmp_path / "agy"
    shutil.copy2(sleep_bin, scratch_agy)
    scratch_agy.chmod(0o755)
    login = tmp_path / "no-login-file"
    monkeypatch.setenv("OC_NEON_LOGIN_PATH", str(login))
    dead_sock = str(tmp_path / "no-host.sock")

    proc = subprocess.Popen([str(scratch_agy), "30"])
    try:
        # Wait briefly until /proc/<pid>/comm becomes 'agy'
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                if Path(f"/proc/{proc.pid}/comm").read_text().strip() == "agy":
                    break
            except OSError:
                pass
            time.sleep(0.02)

        # Direct real-/proc census reading names our scratch agy process
        real = census.agy_processes(login_path=login)
        assert real["verdict"] == "no" and real["quiet"] is False
        mine = [row for row in real["processes"] if row["pid"] == proc.pid]
        assert len(mine) == 1
        assert mine[0]["owner"] == "outside"
        assert mine[0]["known"] is None
        assert mine[0]["parent"]["pid"] == os.getpid()

        # CLI `oc.sh neon_switch quiet` without any host running gives the same local reading, exit 1, known=None
        rc = oc_neon_switch.main(["quiet", "--json", "--socket", dead_sock, "--timeout", "0.2"])
        payload = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert payload["source"] == "local"
        assert payload["verdict"] == "no" and payload["quiet"] is False
        assert payload["gate"] is None and payload["stale"] is None
        cli_mine = [row for row in payload["processes"] if row["pid"] == proc.pid]
        assert len(cli_mine) == 1 and cli_mine[0]["known"] is None
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_cli_quiet_exit_codes_only_zero_for_yes(tmp_path, monkeypatch, capsys):
    proc_yes = _init_proc(tmp_path / "yes")
    proc_unk = _init_proc(tmp_path / "unk", mounts="proc /proc proc rw,hidepid=2 0 0\n")
    login = tmp_path / "login.json"
    reg = write_registry(tmp_path / "subs.json", {"personal": EMAIL_A})
    write_login(login, EMAIL_A)
    monkeypatch.setenv("OC_NEON_LOGIN_PATH", str(login))
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(reg))
    dead_sock = str(tmp_path / "no-host.sock")

    monkeypatch.setattr(census, "PROC", proc_yes)
    rc_yes = oc_neon_switch.main(["quiet", "--json", "--socket", dead_sock, "--timeout", "0.1"])
    out_yes = json.loads(capsys.readouterr().out)
    assert rc_yes == 0 and out_yes["verdict"] == "yes" and out_yes["quiet"] is True
    assert out_yes["source"] == "local"
    assert out_yes["login_account"] == {"identity": sha_id(EMAIL_A), "label": "neon:personal"}

    monkeypatch.setattr(census, "PROC", proc_unk)
    rc_unk = oc_neon_switch.main(["quiet", "--json", "--socket", dead_sock, "--timeout", "0.1"])
    out_unk = json.loads(capsys.readouterr().out)
    assert rc_unk == 2 and out_unk["verdict"] == "unknown" and out_unk["quiet"] is None


def test_runtime_neon_quiet_off_process_scan_on_real_proc(tmp_path, monkeypatch):
    """H2 census fix-forward: Runtime.neon_quiet requests off_process=True and real-/proc
    _agy_processes_scan runs in the serialized child process with identical result structure."""
    login = tmp_path / "no-login-file"
    child_calls = []
    real_run_in_child = census._run_in_child

    def spy_run_in_child(op, payload):
        child_calls.append((op, payload))
        return real_run_in_child(op, payload)

    monkeypatch.setattr(census, "_run_in_child", spy_run_in_child)
    off = census._agy_processes_scan(login_path=login, include_login=False, off_process=True)
    assert len(child_calls) == 1
    assert child_calls[0][0] == "agy_processes_scan"
    assert child_calls[0][1]["include_login"] is False
    assert off["verdict"] in ("yes", "no")
    assert off["complete"] is True
    assert off["scope"]["token_holders"] is None

    # Verify Runtime.neon_quiet passes off_process=True when calling census._agy_processes_scan.
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        seen_kwargs = []
        real_scan = census._agy_processes_scan

        def spy_scan(**kwargs):
            seen_kwargs.append(dict(kwargs))
            return real_scan(**kwargs)

        monkeypatch.setattr(census, "_agy_processes_scan", spy_scan)
        try:
            res = await rig.host.antigravity.neon_quiet(include_login=False)
            assert res["verdict"] == "yes"
            assert seen_kwargs and seen_kwargs[-1]["off_process"] is True
        finally:
            await rig.finish()

    asyncio.run(scenario())
