"""Tests for synchronous start_after_reboot.sh using an injected PATH of recording stubs on tmp_path."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

STUB = r'''#!PYTHON
import json, os, pathlib, sys
root = pathlib.Path(os.environ["STUB_ROOT"])
name, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]

def record(cmd_name, cmd_args):
    with (root / "argv.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps([cmd_name, cmd_args], ensure_ascii=False) + "\n")

record(name, args)
scenario = os.environ.get("SCENARIO", "ok")

if name in ("sleep", "seq", "rm", "timeout", "curl", "cmd.exe", "powershell.exe"):
    sys.exit(99)  # Forbidden legacy poll/pid-delete/shell commands must never run.

if name == "dirname":
    print(os.path.dirname(args[-1]))
elif name == "sudo":
    assert args[:1] == ["-n"] and len(args) > 1, args
    os.execvp(args[1], args[1:])  # dispatch the wrapped command to its own stub on the same PATH
elif name == "systemctl":
    assert args[:1] == ["start"], args
    if scenario == "systemctl-fail" and "oc-engine.service" in args:
        sys.exit(5)
elif name == "python3":
    if args[:1] == ["-c"]:
        assert "oc_info" in args[1]
        print('{"version":"2.5.1"}')
    else:
        script_name = pathlib.Path(args[0]).name
        assert script_name == "memory_cap_host.py", args
        rest = args[1:]
        assert rest[0] == "python3" and pathlib.Path(rest[1]).name == "service_env.py", args
        assert rest[2:4] == ["--service", "opencode"], args
        assert rest[5:] == ["service", "start"], args
        record("opencode_service_start", rest[4:])
elif name == "bash":
    script_name = pathlib.Path(args[0]).name
    assert script_name == "claude_host.sh", args
    assert args[1:] == ["start"], args
    print('{"schema":"claude-restart/1","operation_id":"op-boot","kind":"start","phase":"completed"}')
elif name == "wslpath":
    assert args[:1] == ["-w"], args
    print("Z:" + str(pathlib.Path(args[-1]).resolve()).replace("/", "\\"))
elif name == "pwsh.exe":
    assert args[:2] == ["-NoProfile", "-File"], args
    if scenario == "pwsh-fail":
        sys.exit(17)
elif name == "mkdir":
    pathlib.Path(args[-1]).mkdir(parents=True, exist_ok=True)
elif name == "install":
    assert args[:2] == ["-m", "600"], args
    src, dst = pathlib.Path(args[2]), pathlib.Path(args[3])
    dst.write_bytes(src.read_bytes())
    dst.chmod(0o600)
else:
    sys.exit(76)
'''


def _run_boot(
    tmp_path: Path,
    *,
    scenario: str = "ok",
    pane_remote: str | None = None,
    live_remote: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[list], str]:
    root = tmp_path / "repos spaced 'single' \"double\""
    scripts = root / "opencode-companion" / "scripts"
    scripts.mkdir(parents=True)
    source = Path(__file__).with_name("start_after_reboot.sh")
    raw = source.read_text(encoding="utf-8")

    canonical_nexus = (
        'NEXUS_START="/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/scripts/'
        'Start-WorkflowyNexusDaemon.ps1"'
    )
    assert canonical_nexus in raw

    nexus_start = root / "workflowy-nexus-mcp-tools" / "scripts" / "Start-WorkflowyNexusDaemon.ps1"
    nexus_start.parent.mkdir(parents=True)
    nexus_start.write_text("INERT NOT POWERSHELL", encoding="utf-8")

    script = scripts / "start_after_reboot.sh"
    script.write_text(raw.replace(canonical_nexus, f"NEXUS_START={shlex.quote(str(nexus_start))}"), encoding="utf-8")
    (root / "opencode-companion" / ".published-source.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "repository": "opencode-companion",
                "remote": "origin",
                "branch": "main",
                "commit": "1" * 40,
                "tree": "2" * 40,
                "root": str((root / "opencode-companion").resolve()),
                "checkout": str((root / "opencode-companion").resolve()),
            }
        ),
        encoding="utf-8",
    )

    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    (home / ".opencode" / "bin").mkdir(parents=True)
    opencode_bin = home / ".opencode" / "bin" / "opencode"
    opencode_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    opencode_bin.chmod(0o700)
    bin_dir.mkdir()

    if pane_remote is not None:
        (root / "opencode-companion" / "config").mkdir(parents=True)
        (root / "opencode-companion" / "config" / "pane-remote.json").write_text(pane_remote, encoding="utf-8")
    if live_remote is not None:
        (home / ".config" / "opencode-companion").mkdir(parents=True)
        (home / ".config" / "opencode-companion" / "pane-remote.json").write_text(live_remote, encoding="utf-8")

    stub = bin_dir / "stub"
    stub.write_text(STUB.replace("PYTHON", sys.executable + " -S", 1), encoding="utf-8")
    stub.chmod(0o700)
    for cmd in (
        "dirname",
        "sudo",
        "systemctl",
        "python3",
        "bash",
        "wslpath",
        "pwsh.exe",
        "cmd.exe",
        "powershell.exe",
        "mkdir",
        "install",
        "sleep",
        "seq",
        "rm",
        "timeout",
        "curl",
    ):
        (bin_dir / cmd).symlink_to(stub)

    env = {
        "HOME": str(home),
        "PATH": str(bin_dir),
        "STUB_ROOT": str(tmp_path),
        "SCENARIO": scenario,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    proc = subprocess.run(
        ["/bin/bash", str(script)],
        cwd=tmp_path,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
    )
    wire = [json.loads(line) for line in (tmp_path / "argv.jsonl").read_text(encoding="utf-8").splitlines()]
    expected_win = "Z:" + str(nexus_start.resolve()).replace("/", "\\")
    return proc, wire, expected_win


def test_boot_calls_standing_recover_unit_no_wait_ready_poll_or_pid_deletes(tmp_path: Path) -> None:
    """Reboot script starts systemd services, OpenCode + /api/info, Claude host, pwsh once, and oc-standing-recover.service."""
    canonical = '{"origin": "https://example.invalid"}\n'
    proc, wire, expected_win = _run_boot(tmp_path, pane_remote=canonical)
    assert proc.returncode == 0, proc.stderr

    # Verify pane-remote.json was installed 0600 before oc-manager-app.service started.
    live_remote = tmp_path / "home" / ".config" / "opencode-companion" / "pane-remote.json"
    assert live_remote.read_text(encoding="utf-8") == canonical
    assert (live_remote.stat().st_mode & 0o777) == 0o600
    install_idx = next(i for i, (name, _) in enumerate(wire) if name == "install")
    first_systemctl_idx = next(i for i, (name, _) in enumerate(wire) if name == "systemctl")
    assert install_idx < first_systemctl_idx

    # Exact systemd unit calls: core trio first, standing recovery unit last.
    systemctl_calls = [args for name, args in wire if name == "systemctl"]
    assert systemctl_calls == [
        ["start", "oc-engine.service", "oc-manager-app.service", "oc-payload-proxy.service"],
        ["start", "oc-standing-recover.service"],
    ]
    # Both starts arrive through `sudo -n` ([ap:KHJSJP]: polkit refuses a bare systemctl from the service user).
    assert [args for name, args in wire if name == "sudo"] == [["-n", "systemctl", *c] for c in systemctl_calls]
    for i, (name, args) in enumerate(wire):
        if name == "systemctl":
            assert wire[i - 1] == ["sudo", ["-n", "systemctl", *args]]

    # OpenCode started once via service_env, followed by exactly one GET /api/info call.
    assert sum(name == "opencode_service_start" for name, _ in wire) == 1
    assert sum(name == "python3" and args[:1] == ["-c"] and "oc_info" in args[1] for name, args in wire) == 1

    # Claude host started synchronously once (no health polling loop).
    bash_calls = [args for name, args in wire if name == "bash"]
    assert len(bash_calls) == 1
    assert Path(bash_calls[0][0]).name == "claude_host.sh" and bash_calls[0][1:] == ["start"]

    # Workflowy daemon invoked once synchronously with exact -File path.
    pwsh_calls = [args for name, args in wire if name == "pwsh.exe"]
    assert pwsh_calls == [["-NoProfile", "-File", expected_win]]

    # Zero forbidden legacy commands ever invoked.
    for forbidden_cmd in ("sleep", "seq", "rm", "timeout", "curl", "cmd.exe", "powershell.exe"):
        assert not any(name == forbidden_cmd for name, _ in wire)

    # Static text checks: no --wait-ready, no WORKFLOWY_MCP_HTTP_DIAL_HOST, no pid deletes, no receipt/witness.
    text = Path(__file__).with_name("start_after_reboot.sh").read_text(encoding="utf-8")
    for forbidden_token in (
        "--wait-ready",
        "WORKFLOWY_MCP_HTTP_DIAL_HOST",
        "host-start-receipt",
        "host_start_state",
        "wait_for_claude_host",
        "daemon_up",
        "proxy.pid",
        "transcription-pane.pid",
        "transcription-pane/start.sh",
        "oc_payload_proxy.sh",
        "sleep ",
        "host import",
        "witness",
    ):
        assert forbidden_token not in text, f"forbidden legacy token {forbidden_token!r} still in start_after_reboot.sh"


def test_starts_no_manager_and_no_poll_loops(tmp_path: Path) -> None:
    """Reboot script starts no Manager, runs no poll loops, reports pwsh exit status, and never overwrites live pane-remote.json."""
    proc, wire, _ = _run_boot(
        tmp_path,
        scenario="pwsh-fail",
        pane_remote='{"repo": true}\n',
        live_remote='{"edited": true}\n',
    )
    assert proc.returncode == 0
    assert "Workflowy daemon: start request exited 17" in proc.stderr

    # Existing pane-remote.json is preserved untouched.
    live_remote = tmp_path / "home" / ".config" / "opencode-companion" / "pane-remote.json"
    assert live_remote.read_text(encoding="utf-8") == '{"edited": true}\n'
    assert not any(name == "install" for name, _ in wire)

    # Starts no Manager and runs no oc.sh standing ensure or detached background commands.
    all_args_flat = " ".join(arg for _, args in wire for arg in args)
    assert "claude_manager_headless" not in all_args_flat
    assert "oc.sh" not in all_args_flat
    assert "codenomad" not in all_args_flat
    assert not any(name in ("sleep", "seq", "curl", "timeout") for name, _ in wire)

    # Still completes standing recovery even when pwsh.exe exited non-zero.
    systemctl_calls = [args for name, args in wire if name == "systemctl"]
    assert ["start", "oc-standing-recover.service"] in systemctl_calls
    assert ["-n", "systemctl", "start", "oc-standing-recover.service"] in [a for n, a in wire if n == "sudo"]
