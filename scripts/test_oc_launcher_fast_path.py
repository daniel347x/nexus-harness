#!/usr/bin/env python3
"""Tests pinning scripts/oc.sh's fast-path routing for read-only mem and seat commands."""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
OC_SH = SCRIPTS_DIR / "oc.sh"


def _make_fake_companion_venv(home: Path, version: str = "a1b2c3d4e5f67890", *, body: str | None = None) -> Path:
    """Create a synthetic ~/.local/share/opencode-companion/venvs/<version> and symlink venv -> it."""
    base = home / ".local" / "share" / "opencode-companion"
    folder = base / "venvs" / version
    py = folder / "bin" / "python"
    py.parent.mkdir(parents=True, exist_ok=True)
    if body is None:
        py.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} \"$@\"\n", encoding="utf-8")
    else:
        py.write_text(body, encoding="utf-8")
    py.chmod(0o700)
    (folder / "complete").write_text('{"seq": 1}\n', encoding="utf-8")
    link = base / "venv"
    if link.exists() or link.is_symlink():
        link.unlink()
    os.symlink(str(folder), link)
    return folder


def _run_synthetic_launcher(tmp_path: Path, cmd_name: str, args: list[str], *, set_oc_py: bool = True) -> dict:
    """Run exact oc.sh bytes inside a synthetic bound snapshot without touching any live host or Workflowy."""
    from test_published_source_fixture import write_bound_snapshot_manifest

    snap = tmp_path / "snap"
    caller = tmp_path / "caller"
    root = snap / "scripts"
    root.mkdir(parents=True)
    caller.mkdir()
    write_bound_snapshot_manifest(snap)

    launcher = root / "oc.sh"
    launcher.write_bytes(OC_SH.read_bytes())

    canonical = cmd_name[:-3] if cmd_name.endswith(".py") else cmd_name
    canonical = canonical[3:] if canonical.startswith("oc_") else canonical
    target_script = root / f"oc_{canonical}.py"
    target_script.write_text("# synthetic placeholder\n", encoding="utf-8")

    fake_py = root / "fake_python"
    fake_py.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$@" > "$TEST_ARGV"\n'
        'printf "%s" "$PWD" > "$TEST_CWD"\n'
        'printf "%s" "${TEST_SETUP_RAN:-no}" > "$TEST_SETUP"\n'
        'printf "%s" "$0" > "$TEST_INTERP"\n'
        "exit 23\n",
        encoding="utf-8",
    )
    fake_py.chmod(0o700)

    (root / "_oc_wsl_env.sh").write_text(
        f"export PY={shlex.quote(str(fake_py))}\n"
        "export TEST_SETUP_RAN=yes\n"
        f"cd {shlex.quote(str(root))}\n",
        encoding="utf-8",
    )

    env = {k: v for k, v in os.environ.items() if not k.startswith("WORKFLOWY_") and k != "OC_PY"}
    if set_oc_py:
        env["OC_PY"] = str(fake_py)
    env["TEST_ARGV"] = str(tmp_path / "argv")
    env["TEST_CWD"] = str(tmp_path / "cwd")
    env["TEST_SETUP"] = str(tmp_path / "setup")
    env["TEST_INTERP"] = str(tmp_path / "interp")

    proc = subprocess.run(
        ["bash", str(launcher), cmd_name, *args],
        cwd=caller,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return {
        "returncode": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "argv": (tmp_path / "argv").read_text(encoding="utf-8").splitlines() if (tmp_path / "argv").exists() else None,
        "cwd": (tmp_path / "cwd").read_text(encoding="utf-8") if (tmp_path / "cwd").exists() else None,
        "setup": (tmp_path / "setup").read_text(encoding="utf-8") if (tmp_path / "setup").exists() else None,
        "interp": (tmp_path / "interp").read_text(encoding="utf-8") if (tmp_path / "interp").exists() else None,
        "expected_script": str(target_script),
        "expected_cwd": str(caller),
    }


@pytest.mark.parametrize(
    "cmd_name,args,expect_setup",
    [
        # Read-only mem subcommands and help -> fast path (no _oc_wsl_env.sh)
        ("mem", [], False),
        ("mem", ["-h"], False),
        ("mem", ["--help"], False),
        ("mem", ["status"], False),
        ("mem", ["status", "--json"], False),
        ("mem", ["search", "--help"], False),
        ("mem", ["show", "h:claude:cc-1#t1¶0"], False),
        ("mem", ["walk", "h:claude:cc-1#t1¶0", "--depth", "2"], False),
        ("mem", ["verify", "No shadow. Just bring it live."], False),
        ("mem", ["ingest", "--help"], False),
        ("mem", ["embed", "-h"], False),
        ("oc_mem.py", ["status"], False),
        # venv is on the fast list so oc.sh venv build runs on system python3 with no venv present
        ("venv", ["build"], False),
        ("venv", ["status"], False),
        ("venv", ["--help"], False),
        # mem search, wfsize, and mutating / Workflowy / diagnostic mem subcommands -> _oc_wsl_env.sh
        ("mem", ["search", "desk cards"], True),
        ("mem", ["search", "desk cards", "--no-vectors", "--for", "decide"], True),
        ("wfsize", [], True),
        ("mem", ["ingest"], True),
        ("mem", ["ingest", "--levels", "1"], True),
        ("mem", ["embed", "--probe"], True),
        ("mem", ["compact"], True),
        ("mem", ["prune-misfiled-l2", "--dry-run"], True),
        ("mem", ["selftest"], True),
        ("mem", ["claims", "list"], True),
        ("mem", ["claims", "run"], True),
        ("mem", ["claim", "add", "--file", "draft.yaml"], True),
        ("mem", ["timers", "--status"], True),
        ("mem", ["timers", "--install"], True),
        ("mem", ["unknown-subcmd"], True),
    ],
)
def test_mem_fast_path_routing(tmp_path: Path, cmd_name: str, args: list[str], expect_setup: bool) -> None:
    res = _run_synthetic_launcher(tmp_path, cmd_name, args)
    assert res["returncode"] == 23 and not res["stdout"] and not res["stderr"]
    assert res["argv"] == ["-X", "utf8", res["expected_script"], *args]
    assert res["cwd"] == res["expected_cwd"]
    assert res["setup"] == ("yes" if expect_setup else "no")


@pytest.mark.parametrize(
    "cmd_name,args,expect_setup",
    [
        # Read-only seat subcommands, help, and non-Neon/non-socket/non-fork waits -> fast path
        ("seat", [], False),
        ("seat", ["-h"], False),
        ("seat", ["--help"], False),
        ("seat", ["quick", "--help"], False),
        ("seat", ["fork", "-h"], False),
        ("seat", ["wait", "--help"], False),
        ("seat", ["wait", "-h"], False),
        ("seat", ["info", "agy-fe35dd39-52e7-4e72-bc45-304ce6738ae7"], False),
        ("seat", ["info", "cc-11111111", "--tail", "500", "--diagnostics"], False),
        ("seat", ["info", "ses_abc123", "--relay"], False),
        ("seat", ["state", "agy-fe35dd39", "--json"], False),
        ("seat", ["state", "cc-11111111"], False),
        ("seat", ["socket", "[ap:WBSFG9]"], False),
        ("seat", ["list"], False),
        ("seat", ["list", "--all"], False),
        ("seat", ["list", "--program", "[ap:WIOHDG]"], False),
        ("seat", ["forks", "[ap:WIOHDG]"], False),
        ("seat", ["forks", "[ap:WIOHDG]", "--live"], False),
        ("seat", ["forks", "[ap:WIOHDG]", "--all"], False),
        ("seat", ["fork-reads"], False),
        ("seat", ["fork-reads", "--group", "routing", "--fork", "cc-11111111", "--max", "30"], False),
        ("seat", ["--session", "375", "info", "agy-fe35dd39"], False),
        ("seat", ["--session=375", "state", "cc-11111111", "--json"], False),
        ("seat", ["--session", "375", "quick", "--help"], False),
        ("seat", ["wait", "cc-11111111-1111-4111-8111-111111111111", "--max", "540"], False),
        ("seat", ["wait", "11111111-1111-4111-8111-111111111111", "--max", "30", "--tail", "2000"], False),
        ("seat", ["wait", "ses_abc123", "--max", "60", "--all", "--keep-others", "--force"], False),
        ("seat", ["wait", "--max=30", "--tail=500", "cc-11111111"], False),
        ("seat", ["--session", "375", "wait", "cc-11111111", "--max", "60"], False),
        ("oc_seat.py", ["info", "agy-fe35dd39"], False),
        # All seat waits (including agy-*, --socket, --fork/--forklift) now use stdlib WorkflowyHTTP -> fast path
        ("seat", ["wait", "agy-fe35dd39-52e7-4e72-bc45-304ce6738ae7", "--max", "540"], False),
        ("seat", ["wait", "AGY-FE35DD39", "--max", "60"], False),
        ("seat", ["wait", "'agy-fe35dd39'", "--max", "60"], False),
        ("seat", ["wait", "`agy-fe35dd39`", "--max", "60"], False),
        ("seat", ["wait", "--socket", "[ap:JOB123]", "--max", "540"], False),
        ("seat", ["wait", "--socket=[ap:JOB123]"], False),
        ("seat", ["wait", "--fork", "cc-11111111", "--max", "3000"], False),
        ("seat", ["wait", "--fork", "agy-fe35dd39", "--doorbell", "auto", "--max", "3000"], False),
        ("seat", ["wait", "--forklift", "ses_abc123", "--doorbell", "auto"], False),
        ("seat", ["--session", "375", "wait", "--socket", "[ap:JOB123]", "--max", "60"], False),
        ("seat", ["--session=375", "wait", "--fork", "cc-11111111", "--max", "60"], False),
        ("seat", ["wait", "cc-11111111", "--unknown-flag"], False),
        ("seat", ["wait"], False),
        ("seat", ["wait", "cc-11111111", "cc-22222222"], False),
        # Start, fork, resume, report, cancel, close, resolve, malformed global flags -> full path
        ("seat", ["create", "--program", "[ap:P]", "--agent", "sol61-xhigh", "--role", "lead", "--manifest-ap", "[ap:M]"], True),
        ("seat", ["fork", "--base", "sb-1234", "--socket", "[ap:S]"], True),
        ("seat", ["fork", "--self", "--note", "hand off"], True),
        ("seat", ["quick", "--agent", "quick-neon-xhigh", "--socket", "[ap:S]", "--no-wait"], True),
        ("seat", ["quick", "--fork-self", "--title", "check"], True),
        ("seat", ["dispatch", "--agent", "sol61-xhigh", "--socket", "[ap:S]", "--program", "[ap:P]"], True),
        ("seat", ["resume", "cc-11111111", "--socket", "[ap:S]"], True),
        ("seat", ["report", "--receipt", "[ap:R]", "--title", "t", "--report-file", "r.md"], True),
        ("seat", ["cancel", "cc-11111111", "--note", "stop"], True),
        ("seat", ["close", "cc-11111111"], True),
        ("seat", ["resolve", "cc-11111111", "--note", "done"], True),
        ("seat", ["--session"], True),
        ("seat", ["--session", "--help"], True),
        ("seat", ["--unknown", "info", "cc-11111111"], True),
    ],
)
def test_seat_fast_path_routing(tmp_path: Path, cmd_name: str, args: list[str], expect_setup: bool) -> None:
    res = _run_synthetic_launcher(tmp_path, cmd_name, args)
    assert res["returncode"] == 23 and not res["stdout"] and not res["stderr"]
    assert res["argv"] == ["-X", "utf8", res["expected_script"], *args]
    assert res["cwd"] == res["expected_cwd"]
    assert res["setup"] == ("yes" if expect_setup else "no")


def test_mem_search_and_wfsize_select_companion_venv_via_wsl_env_while_mem_status_stays_fast(tmp_path: Path) -> None:
    """When OC_PY is unset, mem search and wfsize route through _oc_wsl_env.sh to the resolved
    companion ext4 venv folder, while mem status stays on system python3 without sourcing _oc_wsl_env.sh."""
    from test_published_source_fixture import write_bound_snapshot_manifest
    import json

    fake_home = tmp_path / "home"
    probe_log = tmp_path / "calls.log"
    venv_folder = _make_fake_companion_venv(
        fake_home,
        "deadbeef12345678",
        body=(
            "#!/bin/sh\n"
            f'echo "$0" >> {shlex.quote(str(probe_log))}\n'
            f'exec {shlex.quote(sys.executable)} "$@"\n'
        ),
    )

    # 1. mem status stays on the fast path even when _oc_wsl_env.sh is poisoned.
    snap_fast = tmp_path / "snap-fast"
    root_fast = snap_fast / "scripts"
    root_fast.mkdir(parents=True)
    write_bound_snapshot_manifest(snap_fast)
    (root_fast / "oc.sh").write_bytes(OC_SH.read_bytes())
    (root_fast / "_oc_wsl_env.sh").write_text("echo PROBE_SHOULD_NOT_RUN >&2; exit 99\n", encoding="utf-8")
    (root_fast / "oc_mem.py").write_text(
        'import json, sys; print(json.dumps({"exe": sys.executable, "argv": sys.argv[1:]}))\n',
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("WORKFLOWY_") and k != "OC_PY"}
    env["HOME"] = str(fake_home)

    p_status = subprocess.run(
        ["bash", str(root_fast / "oc.sh"), "mem", "status"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p_status.returncode == 0, p_status.stderr
    status_info = json.loads(p_status.stdout)
    assert status_info["argv"] == ["status"]
    assert str(venv_folder) not in status_info["exe"]
    assert not probe_log.exists()

    # 2. mem search and wfsize source real _oc_wsl_env.sh, resolve the venv link to its real folder,
    # and invoke Python exactly once with zero probes.
    snap_sel = tmp_path / "snap-sel"
    root_sel = snap_sel / "scripts"
    root_sel.mkdir(parents=True)
    write_bound_snapshot_manifest(snap_sel)
    (root_sel / "oc.sh").write_bytes(OC_SH.read_bytes())
    (root_sel / "_oc_wsl_env.sh").write_bytes((SCRIPTS_DIR / "_oc_wsl_env.sh").read_bytes())
    for script_name in ("oc_mem.py", "oc_wfsize.py"):
        (root_sel / script_name).write_text(
            'import json, sys; print(json.dumps({"argv": sys.argv[1:]}))\n',
            encoding="utf-8",
        )

    p_search = subprocess.run(
        ["bash", str(root_sel / "oc.sh"), "mem", "search", "desk cards"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p_search.returncode == 0, p_search.stderr
    assert json.loads(p_search.stdout)["argv"] == ["search", "desk cards"]
    calls = probe_log.read_text(encoding="utf-8").splitlines()
    assert calls == [str(venv_folder.resolve() / "bin" / "python")]

    p_wfsize = subprocess.run(
        ["bash", str(root_sel / "oc.sh"), "wfsize", "--help"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p_wfsize.returncode == 0, p_wfsize.stderr
    assert json.loads(p_wfsize.stdout)["argv"] == ["--help"]
    calls = probe_log.read_text(encoding="utf-8").splitlines()
    assert calls == [str(venv_folder.resolve() / "bin" / "python")] * 2


def test_real_help_and_mem_offline_output_identical_on_fast_path(tmp_path: Path) -> None:
    """Real oc_seat.py --help and oc_mem.py --help/status/search/show/walk/verify produce byte-identical output
    through the fast path with _oc_wsl_env.sh poisoned and WORKFLOWY_* stripped."""
    from test_published_source_fixture import write_bound_snapshot_manifest
    import json

    # Build a minimal snapshot copy pointing scripts/ directly to our worktree scripts via symlinks,
    # except oc.sh (exact bytes) and _oc_wsl_env.sh (poisoned to exit 99 if sourced).
    snap = tmp_path / "snap"
    snap_scripts = snap / "scripts"
    snap_scripts.mkdir(parents=True)
    write_bound_snapshot_manifest(snap)
    for item in SCRIPTS_DIR.iterdir():
        if item.name in ("oc.sh", "_oc_wsl_env.sh"):
            continue
        (snap_scripts / item.name).symlink_to(item)
    (snap / "config").symlink_to(SCRIPTS_DIR.parent / "config")
    (snap / "packages").mkdir()
    (snap_scripts / "oc.sh").write_bytes(OC_SH.read_bytes())
    (snap_scripts / "_oc_wsl_env.sh").write_text("echo PROBE_SHOULD_NOT_RUN >&2; exit 99\n", encoding="utf-8")

    # Isolated HOME with tiny local memory index so no live data or network is touched.
    fake_home = tmp_path / "home"
    cfg_dir = fake_home / ".config" / "opencode-companion"
    cfg_dir.mkdir(parents=True)
    mem_dir = fake_home / "mem"
    mem_dir.mkdir()
    (cfg_dir / "memory.json").write_text(
        json.dumps(
            {
                "index_path": str(mem_dir / "index.sqlite3"),
                "cache_dir": str(mem_dir),
                "state_dir": str(mem_dir / "state"),
                "nexus_data": str(mem_dir / "nexus-data"),
            }
        ),
        encoding="utf-8",
    )

    from memory import store

    db = store.open_index(mem_dir / "index.sqlite3")
    db.upsert_doc(
        {
            "key": "h:claude:cc-1#t1",
            "level": 1,
            "author": "dan",
            "kind": "turn",
            "event_ts": 1796209200000,
            "session": "Manager-Session-999",
            "meta_json": {},
        },
        [{"text": "Keep launcher probing off read-only commands.", "class": "said"}],
    )
    db.close()

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("WORKFLOWY_") and k not in ("OC_PY", "PYTHONPATH", "AGY_SCRIPTS")
    }
    env["HOME"] = str(fake_home)

    for cmd, args in [
        ("seat", ["--help"]),
        ("seat", ["wait", "--help"]),
        ("seat", ["list"]),
        ("mem", ["--help"]),
        ("mem", ["status"]),
        ("mem", ["show", "h:claude:cc-1#t1¶0"]),
        ("mem", ["walk", "h:claude:cc-1#t1¶0"]),
        ("mem", ["verify", "Keep launcher probing off read-only commands."]),
    ]:
        fast = subprocess.run(
            ["bash", str(snap_scripts / "oc.sh"), cmd, *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        direct = subprocess.run(
            [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / f"oc_{cmd}.py"), *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert fast.returncode == direct.returncode == 0, (cmd, args, fast.stderr, direct.stderr)
        assert fast.stderr == direct.stderr == ""
        assert fast.stdout == direct.stdout

    # mem search routes through real _oc_wsl_env.sh and still produces identical offline output.
    (snap_scripts / "_oc_wsl_env.sh").write_bytes((SCRIPTS_DIR / "_oc_wsl_env.sh").read_bytes())
    fast_search = subprocess.run(
        ["bash", str(snap_scripts / "oc.sh"), "mem", "search", "launcher probing", "--no-vectors"],
        cwd=tmp_path,
        env={**env, "OC_PY": sys.executable},
        capture_output=True,
        text=True,
        timeout=20,
    )
    direct_search = subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "oc_mem.py"), "search", "launcher probing", "--no-vectors"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert fast_search.returncode == direct_search.returncode == 0, (fast_search.stderr, direct_search.stderr)
    assert fast_search.stderr == direct_search.stderr == ""
    f_lines, d_lines = fast_search.stdout.splitlines(), direct_search.stdout.splitlines()
    assert f_lines[:-1] == d_lines[:-1]
    assert f_lines[-1].rsplit(" · ", 1)[0] == d_lines[-1].rsplit(" · ", 1)[0]
    # Re-poison _oc_wsl_env.sh before the fast seat wait validation checks below.
    (snap_scripts / "_oc_wsl_env.sh").write_text("echo PROBE_SHOULD_NOT_RUN >&2; exit 99\n", encoding="utf-8")

    # Newly fast seat wait error/validation routes also match direct execution byte-for-byte with _oc_wsl_env.sh poisoned.
    for args in [
        ["wait"],
        ["wait", "cc-11111111", "--socket", "[ap:JOB123]"],
        ["wait", "--fork", "not-a-sid"],
        ["wait", "cc-11111111", "--doorbell", "auto"],
    ]:
        fast = subprocess.run(
            ["bash", str(snap_scripts / "oc.sh"), "seat", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        direct = subprocess.run(
            [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "oc_seat.py"), *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert fast.returncode == direct.returncode == 1, (args, fast.returncode, fast.stderr, direct.stderr)
        assert fast.stdout == direct.stdout
        assert fast.stderr == direct.stderr


def test_wsl_env_selects_interpreter_without_running_probes_and_honors_keep_pwd(tmp_path: Path) -> None:
    """_oc_wsl_env.sh picks an executable PY with zero Python probe calls, leaves host/token lazy for Python,
    skips .published-source.json parsing when _OC_KEEP_PWD=1, and still cds to checkout when unset."""
    import json

    snap = tmp_path / "snap"
    scripts = snap / "scripts"
    checkout = tmp_path / "canonical-checkout"
    caller = tmp_path / "caller-dir"
    for d in (scripts, checkout, caller):
        d.mkdir(parents=True)
    wsl_env = scripts / "_oc_wsl_env.sh"
    wsl_env.write_bytes((SCRIPTS_DIR / "_oc_wsl_env.sh").read_bytes())

    # Counting fake interpreter: must NOT be executed during `source _oc_wsl_env.sh`.
    probe_log = tmp_path / "probe.log"
    fake_py = tmp_path / "fake_py"
    fake_py.write_text(f"#!/bin/sh\necho INVOKED >> {shlex.quote(str(probe_log))}\nexit 99\n", encoding="utf-8")
    fake_py.chmod(0o700)

    # Corrupt manifest proves _OC_KEEP_PWD=1 does not parse .published-source.json at all.
    (snap / ".published-source.json").write_text("{not valid json", encoding="utf-8")

    base_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path / "empty-home"),
        "OC_PY": str(fake_py),
    }
    p_keep = subprocess.run(
        [
            "bash",
            "-c",
            f'_OC_KEEP_PWD=1; source {shlex.quote(str(wsl_env))}; '
            'printf "%s\\n%s\\n%s\\n%s\\n" "$PY" "$PWD" "${WORKFLOWY_MCP_HTTP_DIAL_HOST:-}" "${WORKFLOWY_BROKER_TOKEN_FILE:-}"',
        ],
        cwd=caller,
        env=base_env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert p_keep.returncode == 0, p_keep.stderr
    lines = p_keep.stdout.splitlines()
    assert lines[0] == str(fake_py)
    assert lines[1] == str(caller)
    assert lines[2:] == ["", ""]
    assert not probe_log.exists(), "sourcing _oc_wsl_env.sh executed OC_PY during probe"

    # Explicit WORKFLOWY_* vars are preserved untouched.
    p_explicit = subprocess.run(
        [
            "bash",
            "-c",
            f'_OC_KEEP_PWD=1; source {shlex.quote(str(wsl_env))}; '
            'printf "%s\\n%s\\n" "${WORKFLOWY_MCP_HTTP_DIAL_HOST:-}" "${WORKFLOWY_BROKER_TOKEN:-}"',
        ],
        cwd=caller,
        env={**base_env, "WORKFLOWY_MCP_HTTP_DIAL_HOST": "10.0.0.2", "WORKFLOWY_BROKER_TOKEN": "tok-explicit"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert p_explicit.returncode == 0, p_explicit.stderr
    assert p_explicit.stdout.splitlines() == ["10.0.0.2", "tok-explicit"]
    assert not probe_log.exists()

    # Without _OC_KEEP_PWD (oc_seat.sh / oc_measure.sh), valid .published-source.json cds to canonical checkout.
    (snap / ".published-source.json").write_text(json.dumps({"checkout": str(checkout)}), encoding="utf-8")
    p_cd = subprocess.run(
        [
            "bash",
            "-c",
            f'source {shlex.quote(str(wsl_env))}; printf "%s\\n%s\\n" "$PY" "$PWD"',
        ],
        cwd=caller,
        env=base_env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert p_cd.returncode == 0, p_cd.stderr
    assert p_cd.stdout.splitlines() == [str(fake_py), str(checkout)]
    assert not probe_log.exists()

    # A directory or missing path in OC_PY is skipped rather than selected.
    p_skip_dir = subprocess.run(
        [
            "bash",
            "-c",
            f'_OC_KEEP_PWD=1; source {shlex.quote(str(wsl_env))}; printf "%s" "$PY"',
        ],
        cwd=caller,
        env={**base_env, "OC_PY": str(caller)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert p_skip_dir.returncode == 0, p_skip_dir.stderr
    assert p_skip_dir.stdout == "python3"

    # Companion venv symlink resolves to the versioned folder's realpath + /bin/python without
    # dereferencing bin/python itself (a symlink to the base python) and without invoking any probe.
    venv_home = tmp_path / "venv-home"
    venv_folder = venv_home / ".local" / "share" / "opencode-companion" / "venvs" / "0123456789abcdef"
    (venv_folder / "bin").mkdir(parents=True)
    os.symlink(str(fake_py), venv_folder / "bin" / "python")
    os.symlink(str(venv_folder), venv_home / ".local" / "share" / "opencode-companion" / "venv")
    p_venv = subprocess.run(
        [
            "bash",
            "-c",
            f'_OC_KEEP_PWD=1; source {shlex.quote(str(wsl_env))}; printf "%s\\n%s\\n" "$PY" "${{_OC_VENV_MISSING:-0}}"',
        ],
        cwd=caller,
        env={"PATH": "/usr/bin:/bin", "HOME": str(venv_home)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert p_venv.returncode == 0, p_venv.stderr
    assert p_venv.stdout.splitlines() == [str(venv_folder.resolve() / "bin" / "python"), "0"]
    assert not probe_log.exists(), "sourcing _oc_wsl_env.sh executed companion venv python during probe"


def test_oc_sh_full_path_with_real_wsl_env_starts_python_once_and_preserves_env(tmp_path: Path) -> None:
    """Real oc.sh + real _oc_wsl_env.sh executes Python exactly once (zero probe starts), keeps caller PWD,
    does not leak _OC_KEEP_PWD, and selects the SDK venv when OC_PY is unset."""
    from test_published_source_fixture import write_bound_snapshot_manifest
    import json

    snap = tmp_path / "snap"
    scripts = snap / "scripts"
    caller = tmp_path / "caller-dir"
    scripts.mkdir(parents=True)
    caller.mkdir()
    write_bound_snapshot_manifest(snap)

    (scripts / "oc.sh").write_bytes(OC_SH.read_bytes())
    (scripts / "_oc_wsl_env.sh").write_bytes((SCRIPTS_DIR / "_oc_wsl_env.sh").read_bytes())
    (scripts / "oc_desk.py").write_text(
        "import json, os, sys\n"
        'print(json.dumps({"exe": sys.executable, "cwd": os.getcwd(), "argv": sys.argv[1:], '
        '"keep_pwd_leaked": "_OC_KEEP_PWD" in os.environ}))\n',
        encoding="utf-8",
    )

    # 1. With a counting wrapper in OC_PY, Python is invoked exactly once (no probe starts).
    counter = tmp_path / "calls.log"
    wrapper = tmp_path / "py_wrapper"
    wrapper.write_text(
        f"#!/bin/sh\necho CALL >> {shlex.quote(str(counter))}\nexec {shlex.quote(sys.executable)} \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o700)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("WORKFLOWY_") and k not in ("OC_PY", "PYTHONPATH", "AGY_SCRIPTS")
    }
    env["OC_PY"] = str(wrapper)
    p = subprocess.run(
        ["bash", str(scripts / "oc.sh"), "desk", "status"],
        cwd=caller,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p.returncode == 0, p.stderr
    assert counter.read_text(encoding="utf-8").splitlines() == ["CALL"]
    info = json.loads(p.stdout)
    assert info["cwd"] == str(caller)
    assert info["argv"] == ["status"]
    assert info["keep_pwd_leaked"] is False

    # 2. With OC_PY unset, non-fast-path commands receive the resolved companion ext4 venv folder.
    fake_home = tmp_path / "home"
    venv_counter = tmp_path / "venv_calls.log"
    venv_folder = _make_fake_companion_venv(
        fake_home,
        "abc1234567890def",
        body=(
            "#!/bin/sh\n"
            f'echo "$0" >> {shlex.quote(str(venv_counter))}\n'
            f'exec {shlex.quote(sys.executable)} "$@"\n'
        ),
    )
    env_no_oc_py = {k: v for k, v in env.items() if k != "OC_PY"}
    env_no_oc_py["HOME"] = str(fake_home)
    p_venv = subprocess.run(
        ["bash", str(scripts / "oc.sh"), "desk", "status"],
        cwd=caller,
        env=env_no_oc_py,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p_venv.returncode == 0, p_venv.stderr
    venv_info = json.loads(p_venv.stdout)
    assert venv_info["cwd"] == str(caller)
    assert venv_info["keep_pwd_leaked"] is False
    assert venv_counter.read_text(encoding="utf-8").splitlines() == [
        str(venv_folder.resolve() / "bin" / "python")
    ]
