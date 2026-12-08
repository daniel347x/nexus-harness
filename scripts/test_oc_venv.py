#!/usr/bin/env python3
"""Tests for P4 [ap:4DPUFC] rev 2.9 §11e S12 (companion ext4 venv, one selector, lifecycle, acceptance)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import threading
import time

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(REPO_ROOT))

import oc_venv  # noqa: E402
from replay_box import box as replay_box  # noqa: E402

# Spelled apart so this guard test itself never matches `grep -rn`.
LEGACY_VENV_TOKEN = "venv" + "-wsl"
COMPANION_VENV_LINK = ".local/share/opencode-companion/venv"


def _make_fast_creator(tmp_path: Path, *, marker_value: str, delay_file: Path | None = None,
                       ready_file: Path | None = None, fail_pip: bool = False) -> Path:
    """Create a real-venv fake creator Python (uses stdlib `venv --without-pip`, zero network).

    Inside the created venv's real site-packages, writes `s12_marker.py` and `s12_lazy.py` with
    `VERSION = marker_value` so real Python processes prove real `sys.prefix` and lazy-import isolation.
    """
    creator = tmp_path / f"creator_{marker_value}.py"
    real_sys_py = "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else sys.executable
    pip_main = (
        "import os, pathlib, sys, time\n"
        f"ready = {str(ready_file) if ready_file else None!r}\n"
        f"gate = {str(delay_file) if delay_file else None!r}\n"
        "if ready:\n"
        "    pathlib.Path(ready).write_text(str(os.getpid()), encoding='utf-8')\n"
        "if gate:\n"
        "    g = pathlib.Path(gate)\n"
        "    while not g.exists():\n"
        "        time.sleep(0.02)\n"
        f"if {fail_pip!r}:\n"
        "    sys.stderr.write('simulated pip failure\\n')\n"
        "    sys.exit(9)\n"
        "sp = pathlib.Path(__file__).resolve().parent.parent\n"
        f"(sp / 's12_marker.py').write_text({f'VERSION = {marker_value!r}\n'!r}, encoding='utf-8')\n"
        f"(sp / 's12_lazy.py').write_text({f'VERSION = {marker_value!r}\n'!r}, encoding='utf-8')\n"
        "calls_file = sp.parent.parent.parent / 'pip_calls.log'\n"
        "with open(calls_file, 'a', encoding='utf-8') as f:\n"
        "    f.write(str(sp.parent.parent.parent) + '\\n')\n"
    )
    creator.write_text(
        f"#!{real_sys_py}\n"
        "import pathlib, subprocess, sys\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['-m', 'venv']:\n"
        "    target = pathlib.Path(args[-1])\n"
        f"    subprocess.run([{real_sys_py!r}, '-m', 'venv', '--without-pip', str(target)], check=True)\n"
        "    sp = next(target.glob('lib/python*/site-packages'))\n"
        "    pip_dir = sp / 'pip'\n"
        "    pip_dir.mkdir(exist_ok=True)\n"
        "    (pip_dir / '__init__.py').write_text('', encoding='utf-8')\n"
        f"    (pip_dir / '__main__.py').write_text({pip_main!r}, encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "raise SystemExit(f'unexpected creator args: {args}')\n",
        encoding="utf-8",
    )
    creator.chmod(0o755)
    return creator


def test_no_stray_legacy_venv_references_in_scripts_or_replay_box() -> None:
    """Acceptance: the legacy WSL venv token appears in scripts/ and replay_box/ ONLY in
    opencode_server.SERVICE_ENV and its aligned tests/fixtures (zero selector or launcher paths)."""
    allowed = {
        "scripts/opencode_server.py",
        "scripts/test_service_env.py",
        "scripts/test_engine_guards.py",
        "scripts/fixtures/root_search_vectors.json",
        # Remaining pre-existing files until adjacent-file grant lands (if unchanged, checked explicitly below)
    }
    unexpected: list[str] = []
    for sub in ("scripts", "replay_box"):
        root = REPO_ROOT / sub
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                if name.endswith(".pyc"):
                    continue
                path = Path(folder) / name
                rel = path.relative_to(REPO_ROOT).as_posix()
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                if LEGACY_VENV_TOKEN in text and rel not in allowed:
                    for lineno, line in enumerate(text.splitlines(), 1):
                        if LEGACY_VENV_TOKEN in line:
                            unexpected.append(f"{rel}:{lineno}: {line.strip()}")
    assert not unexpected, "Unexpected legacy venv references:\n" + "\n".join(unexpected)


def test_only_wsl_env_and_oc_venv_name_the_companion_venv_link() -> None:
    """_oc_wsl_env.sh is the one selector that names ~/.local/share/opencode-companion/venv."""
    allowed_non_test = {"scripts/_oc_wsl_env.sh", "scripts/oc_venv.py"}
    found: list[str] = []
    for sub in ("scripts", "replay_box"):
        root = REPO_ROOT / sub
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                if name.startswith("test_") or name.endswith(".pyc"):
                    continue
                path = Path(folder) / name
                rel = path.relative_to(REPO_ROOT).as_posix()
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                if COMPANION_VENV_LINK in text and rel not in allowed_non_test:
                    found.append(rel)
    assert not found, f"Unexpected files naming {COMPANION_VENV_LINK}: {found}"


def test_requirements_runtime_and_test_pin_and_chain() -> None:
    runtime = (SCRIPTS_DIR / "requirements-runtime.txt").read_text(encoding="utf-8")
    test_req = (SCRIPTS_DIR / "requirements-test.txt").read_text(encoding="utf-8")
    assert "-r requirements-runtime.txt" in test_req.splitlines()
    pinned = {}
    for line in runtime.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        assert "==" in line, f"unpinned requirement in requirements-runtime.txt: {line}"
        pkg, ver = line.split("==", 1)
        pinned[pkg.lower()] = ver
    for required_pkg in ("fastmcp", "mcp", "numpy", "pyyaml", "jsonschema"):
        assert required_pkg in pinned, f"missing {required_pkg} in requirements-runtime.txt"
    assert "pytest" not in pinned


def test_missing_companion_venv_fails_with_repair_line_and_never_falls_back_to_e_drive(tmp_path: Path) -> None:
    """Acceptance: with the companion venv absent (and even with /mnt/e present/poisoned),
    an oc.sh command that needs mcp fails with `oc.sh venv build` and never falls back to /mnt/e."""
    from test_published_source_fixture import write_bound_snapshot_manifest

    snap = tmp_path / "snap"
    scripts = snap / "scripts"
    scripts.mkdir(parents=True)
    write_bound_snapshot_manifest(snap)

    for fname in ("oc.sh", "_oc_wsl_env.sh", "oc_map_refresh.sh", "oc_self_resume.sh", "oc_venv.py"):
        (scripts / fname).write_bytes((SCRIPTS_DIR / fname).read_bytes())

    # Synthetic command that imports mcp (must fail on system python3, never reach /mnt/e).
    (scripts / "oc_needs_mcp.py").write_text(
        "import mcp\nprint('UNEXPECTED_MCP_IMPORT')\n",
        encoding="utf-8",
    )
    # Synthetic command that needs only stdlib (must succeed cleanly even with no venv).
    (scripts / "oc_stdlib_only.py").write_text(
        "print('STDLIB_OK')\n",
        encoding="utf-8",
    )

    # Verify no executable line in the selector or launchers references /mnt/e or the legacy NEXUS venv.
    for path in (
        SCRIPTS_DIR / "oc.sh",
        SCRIPTS_DIR / "_oc_wsl_env.sh",
        SCRIPTS_DIR / "oc_map_refresh.sh",
        SCRIPTS_DIR / "oc_self_resume.sh",
        SCRIPTS_DIR / "run_tests.sh",
        REPO_ROOT / "replay_box" / "box.sh",
    ):
        text = path.read_text(encoding="utf-8")
        assert LEGACY_VENV_TOKEN not in text, path.name
        assert "workflowy-nexus-mcp-tools" not in text, path.name
        code_lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
        assert all("/mnt/e/" not in ln for ln in code_lines), path.name

    # Isolated HOME with NO companion venv; OC_PY unset; even when the E: NEXUS venv exists on disk.
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(empty_home),
        "LANG": "C.UTF-8",
    }

    # 1. Command needing mcp fails non-zero and prints the `oc.sh venv build` repair line.
    p_fail = subprocess.run(
        ["bash", str(scripts / "oc.sh"), "needs_mcp"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p_fail.returncode != 0, f"should have failed without companion venv; stdout={p_fail.stdout!r}"
    assert "UNEXPECTED_MCP_IMPORT" not in p_fail.stdout
    assert "oc.sh venv build" in p_fail.stderr

    # 2. Stdlib-only command off the fast list still succeeds with zero repair noise.
    p_ok = subprocess.run(
        ["bash", str(scripts / "oc.sh"), "stdlib_only"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p_ok.returncode == 0, p_ok.stderr
    assert p_ok.stdout.strip() == "STDLIB_OK"
    assert p_ok.stderr == ""

    # 3. `oc.sh venv status` works on the fast path with no venv present and names the repair command.
    p_venv = subprocess.run(
        ["bash", str(scripts / "oc.sh"), "venv", "status"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p_venv.returncode == 0, p_venv.stderr
    assert "oc.sh venv build" in p_venv.stdout

    # 4. oc_map_refresh.sh and oc_self_resume.sh also refuse with exit 3 and `oc.sh venv build`.
    p_mr = subprocess.run(
        ["bash", str(scripts / "oc_map_refresh.sh"), "12345678", "--mode", "folder"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p_mr.returncode == 3, (p_mr.returncode, p_mr.stderr)
    assert "oc.sh venv build" in p_mr.stderr

    p_sr = subprocess.run(
        ["bash", str(scripts / "oc_self_resume.sh"), "[ap:TEST]"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p_sr.returncode == 3, (p_sr.returncode, p_sr.stderr)
    assert "oc.sh venv build" in p_sr.stderr


def test_smoke_import_every_oc_script_under_companion_venv() -> None:
    """Acceptance: every scripts/oc_*.py imports cleanly under the companion venv (or test-venv fallback)."""
    venv_link = Path.home() / COMPANION_VENV_LINK
    if venv_link.is_symlink():
        real_dir = venv_link.resolve()
        cand = real_dir / "bin" / "python"
        py = str(cand) if cand.is_file() and os.access(cand, os.X_OK) else sys.executable
    else:
        py = sys.executable

    code = (
        "import importlib, pathlib, sys\n"
        f"scripts = pathlib.Path({str(SCRIPTS_DIR)!r})\n"
        "sys.path.insert(0, str(scripts))\n"
        "mods = sorted(p.stem for p in scripts.glob('oc_*.py'))\n"
        "failed = []\n"
        "for name in mods:\n"
        "    try:\n"
        "        importlib.import_module(name)\n"
        "    except BaseException as exc:\n"
        "        failed.append(f'{name}: {type(exc).__name__}: {exc}')\n"
        "assert not failed, 'Import failures:\\n' + '\\n'.join(failed)\n"
        "print(f'OK {len(mods)} modules via {sys.executable} (prefix={sys.prefix})')\n"
    )
    proc = subprocess.run(
        [py, "-X", "utf8", "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert proc.stdout.startswith("OK ")


def test_build_fresh_and_second_run_is_noop(tmp_path: Path) -> None:
    base = tmp_path / "share"
    req = tmp_path / "req-a.txt"
    req.write_text("pkg==1.0.0\n", encoding="utf-8")
    creator = _make_fast_creator(tmp_path, marker_value="A")

    first = oc_venv.build(base_dir=base, requirements=req, python_exe=str(creator))
    assert first["status"] == "built"
    assert first["built"] is True
    assert first["complete"] is True
    target = Path(first["target"])
    link = Path(first["link"])
    assert link.is_symlink() and link.resolve() == target
    mark_stat_1 = (target / "complete").stat()

    # Second run changes nothing: no pip re-run, same complete mark inode & mtime.
    second = oc_venv.build(base_dir=base, requirements=req, python_exe=str(creator))
    assert second["status"] == "unchanged"
    assert second["built"] is False
    assert second["changed"] is False
    assert second["link_changed"] is False
    mark_stat_2 = (target / "complete").stat()
    assert (mark_stat_2.st_ino, mark_stat_2.st_mtime_ns) == (mark_stat_1.st_ino, mark_stat_1.st_mtime_ns)
    assert len((target / "pip_calls.log").read_text(encoding="utf-8").splitlines()) == 1


def test_killed_mid_build_rebuilds_cleanly_and_link_never_names_unmarked_folder(tmp_path: Path) -> None:
    """Acceptance: killed mid-build, the link never names an unmarked folder and the next run rebuilds."""
    base = tmp_path / "share"
    req_a = tmp_path / "req-a.txt"
    req_a.write_text("pkg==1.0.0\n", encoding="utf-8")
    creator_a = _make_fast_creator(tmp_path, marker_value="A")

    # 1. Establish active venv A first.
    res_a = oc_venv.build(base_dir=base, requirements=req_a, python_exe=str(creator_a))
    target_a = Path(res_a["target"])
    link = Path(res_a["link"])
    assert link.resolve() == target_a

    # 2. Start upgrading to B in a real child process, wait until pip starts, then SIGKILL it.
    req_b = tmp_path / "req-b.txt"
    req_b.write_text("pkg==2.0.0\n", encoding="utf-8")
    ready = tmp_path / "pip-started"
    never_gate = tmp_path / "never-opened"
    creator_b_slow = _make_fast_creator(tmp_path, marker_value="B_slow", delay_file=never_gate, ready_file=ready)

    proc = subprocess.Popen(
        [sys.executable, str(SCRIPTS_DIR / "oc_venv.py"), "build",
         "--base", str(base), "--requirements", str(req_b), "--python", str(creator_b_slow)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    deadline = time.monotonic() + 15.0
    while not ready.exists() and time.monotonic() < deadline:
        assert proc.poll() is None, f"child exited early: {proc.stderr.read()}"
        time.sleep(0.02)
    assert ready.exists(), "mid-build marker never appeared"
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=10)

    b_prefix, _ = oc_venv.requirements_hash(req_b)
    target_b = base / "venvs" / b_prefix
    assert target_b.is_dir(), "expected partial mid-build folder to exist after SIGKILL"
    assert not (target_b / "complete").exists(), "killed build must not have written complete mark"
    assert link.resolve() == target_a, "symlink must NEVER name an unmarked folder"

    # 3. Next build deletes the unmarked folder, rebuilds cleanly, writes complete, and switches symlink to B.
    creator_b_good = _make_fast_creator(tmp_path, marker_value="B_good")
    res_b = oc_venv.build(base_dir=base, requirements=req_b, python_exe=str(creator_b_good))
    assert res_b["built"] is True
    assert res_b["rebuilt_incomplete"] is True
    assert res_b["complete"] is True
    assert link.resolve() == target_b.resolve()
    assert (target_b / "complete").is_file()


def test_concurrent_second_build_waits_for_lock_and_finds_work_done(tmp_path: Path) -> None:
    """A concurrent build waits on flock, sees the complete mark, and runs pip only once."""
    base = tmp_path / "share"
    req = tmp_path / "req.txt"
    req.write_text("pkg==1.0.0\n", encoding="utf-8")
    ready = tmp_path / "started"
    gate = tmp_path / "release"
    creator_slow = _make_fast_creator(tmp_path, marker_value="CONC", delay_file=gate, ready_file=ready)
    creator_second = _make_fast_creator(tmp_path, marker_value="SECOND")

    results: dict[str, dict] = {}
    errors: list[BaseException] = []

    def run_first():
        try:
            results["first"] = oc_venv.build(base_dir=base, requirements=req, python_exe=str(creator_slow))
        except BaseException as e:
            errors.append(e)

    def run_second():
        try:
            results["second"] = oc_venv.build(base_dir=base, requirements=req, python_exe=str(creator_second))
        except BaseException as e:
            errors.append(e)

    t1 = threading.Thread(target=run_first)
    t1.start()
    deadline = time.monotonic() + 15.0
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ready.exists()

    t2 = threading.Thread(target=run_second)
    t2.start()
    time.sleep(0.15)
    assert t2.is_alive(), "second build did not wait on build lock"

    gate.write_text("go", encoding="utf-8")
    t1.join(timeout=15)
    t2.join(timeout=15)
    assert not errors, errors
    assert results["first"]["built"] is True
    assert results["second"]["built"] is False
    assert results["second"]["changed"] is False
    target = Path(results["first"]["target"])
    assert len((target / "pip_calls.log").read_text(encoding="utf-8").splitlines()) == 1


def test_upgrade_keeps_live_process_on_its_own_folder_and_prunes_older_only_when_unused(tmp_path: Path) -> None:
    """Acceptance: after an upgrade, a process started before it still imports from its own folder;
    the folder before the previous one is removed ONLY when no live process's /proc/<pid>/cmdline names it."""
    fake_home = tmp_path / "home"
    base = fake_home / ".local" / "share" / "opencode-companion"
    req_a = tmp_path / "req-a.txt"
    req_b = tmp_path / "req-b.txt"
    req_c = tmp_path / "req-c.txt"
    req_a.write_text("pkg==1.0.0\n", encoding="utf-8")
    req_b.write_text("pkg==2.0.0\n", encoding="utf-8")
    req_c.write_text("pkg==3.0.0\n", encoding="utf-8")

    # 1. Build A and launch a real Python process through _oc_wsl_env.sh (so its argv[0] & /proc/pid/cmdline name A).
    res_a = oc_venv.build(base_dir=base, requirements=req_a, python_exe=str(_make_fast_creator(tmp_path, marker_value="A")))
    folder_a = Path(res_a["target"])

    child_code = (
        "import json, sys, s12_marker\n"
        "print(json.dumps({'stage': 'before', 'prefix': sys.prefix, 'exe': sys.executable, 'v': s12_marker.VERSION}), flush=True)\n"
        "sys.stdin.readline()\n"
        "import s12_lazy\n"
        "print(json.dumps({'stage': 'after', 'prefix': sys.prefix, 'lazy_v': s12_lazy.VERSION, 'lazy_file': s12_lazy.__file__}), flush=True)\n"
        "sys.stdin.readline()\n"
    )
    child = subprocess.Popen(
        [
            "bash",
            "-c",
            f'_OC_KEEP_PWD=1; source {shlex.quote(str(SCRIPTS_DIR / "_oc_wsl_env.sh"))}; exec "$PY" -c {shlex.quote(child_code)}',
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(fake_home)},
    )
    try:
        line1 = child.stdout.readline()
        assert line1, f"child failed: {child.stderr.read()}"
        before = json.loads(line1)
        assert Path(before["prefix"]).resolve() == folder_a
        assert str(folder_a) in before["exe"]
        assert before["v"] == "A"

        # 2. Upgrade to B: A stays as previous folder, symlink points to B.
        res_b = oc_venv.build(base_dir=base, requirements=req_b, python_exe=str(_make_fast_creator(tmp_path, marker_value="B")))
        folder_b = Path(res_b["target"])
        assert (base / "venv").resolve() == folder_b
        assert folder_a.is_dir()

        # 3. Upgrade to C: C is current, B is previous, A is older-than-previous — MUST stay while child runs!
        res_c = oc_venv.build(base_dir=base, requirements=req_c, python_exe=str(_make_fast_creator(tmp_path, marker_value="C")))
        folder_c = Path(res_c["target"])
        assert (base / "venv").resolve() == folder_c
        assert folder_b.is_dir()
        assert folder_a.is_dir(), "older folder A was removed while a live process named it in /proc/<pid>/cmdline"
        assert str(folder_a) in res_c["kept_in_use"]
        assert str(folder_a) not in res_c["removed"]

        # 4. Ask the live process started on A to lazily import s12_lazy now that venv points to C:
        # it MUST still import from folder A, not B or C!
        child.stdin.write("check\n")
        child.stdin.flush()
        line2 = child.stdout.readline()
        assert line2, f"child failed after upgrade: {child.stderr.read()}"
        after = json.loads(line2)
        assert after["lazy_v"] == "A"
        assert str(folder_a) in after["lazy_file"]

        # 5. Stop the live process cleanly.
        child.stdin.write("quit\n")
        child.stdin.flush()
        child.wait(timeout=10)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)

    # 6. Now that no live process names A, running build again prunes A while keeping C (current) and B (previous).
    res_c2 = oc_venv.build(base_dir=base, requirements=req_c, python_exe=str(_make_fast_creator(tmp_path, marker_value="C2")))
    assert res_c2["built"] is False
    assert str(folder_a) in res_c2["removed"]
    assert not folder_a.exists()
    assert folder_b.is_dir()
    assert folder_c.is_dir()


def test_replay_box_runtime_venv_and_bwrap_bind_realpath(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """replay_box chooses $REPLAY_PY -> test-venv -> _oc_wsl_env.sh and binds the realpath of whichever venv it chose."""
    real_venv = tmp_path / "real-venv"
    (real_venv / "bin").mkdir(parents=True)
    (real_venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    (real_venv / "bin" / "python").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (real_venv / "bin" / "python").chmod(0o700)

    link_venv = tmp_path / "venv-link"
    os.symlink(str(real_venv), link_venv)

    # Passing a symlinked REPLAY_PY resolves to the real venv folder path.
    monkeypatch.setenv("REPLAY_PY", str(link_venv / "bin" / "python"))
    resolved = replay_box.runtime_venv()
    assert resolved == real_venv.resolve()

    run = replay_box.Run("s12-test")
    argv = replay_box.bwrap(run, ["/bin/true"], {"HOME": str(replay_box.AGENT_HOME)})
    binds = [(argv[i + 1], argv[i + 2]) for i in range(len(argv) - 2) if argv[i] == "--ro-bind"]
    assert (str(real_venv.resolve()), str(real_venv.resolve())) in binds
    assert all(LEGACY_VENV_TOKEN not in src and LEGACY_VENV_TOKEN not in dst for src, dst in binds)


def test_replay_box_sh_selector_order_override_test_venv_then_wsl_env(tmp_path: Path) -> None:
    """replay_box/box.sh chooses $REPLAY_PY, then test-venv, then _oc_wsl_env.sh's answer (never /mnt/e)."""
    fake_repo = tmp_path / "repo"
    (fake_repo / "replay_box").mkdir(parents=True)
    (fake_repo / "scripts").mkdir(parents=True)
    (fake_repo / "replay_box" / "box.sh").write_bytes((REPO_ROOT / "replay_box" / "box.sh").read_bytes())
    (fake_repo / "scripts" / "_oc_wsl_env.sh").write_bytes((SCRIPTS_DIR / "_oc_wsl_env.sh").read_bytes())

    def make_fake_py(path: Path, label: str, *, has_pkgs: bool = True) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "-c" ]; then\n'
            f'  exit {0 if has_pkgs else 1}\n'
            "fi\n"
            f'printf "%s|%s\\n" {shlex.quote(label)} "${{REPLAY_PY:-}}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        path.chmod(0o700)
        return path

    home = tmp_path / "home"
    comp_folder = home / ".local/share/opencode-companion/venvs/abcdef1234567890"
    comp_py = make_fake_py(comp_folder / "bin/python", "companion", has_pkgs=True)
    os.symlink(str(comp_folder), home / ".local/share/opencode-companion/venv")
    test_py = make_fake_py(home / ".local/share/opencode-companion/test-venv/bin/python", "test-venv", has_pkgs=True)
    override_py = make_fake_py(tmp_path / "override/bin/python", "override", has_pkgs=True)

    base_env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}

    # 1. REPLAY_PY wins first.
    r1 = subprocess.run(
        ["bash", str(fake_repo / "replay_box/box.sh"), "preserve"],
        env={**base_env, "REPLAY_PY": str(override_py)},
        capture_output=True, text=True, timeout=10,
    )
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout.strip() == f"override|{override_py}"

    # 2. Without REPLAY_PY, test-venv wins second.
    r2 = subprocess.run(
        ["bash", str(fake_repo / "replay_box/box.sh"), "preserve"],
        env=base_env,
        capture_output=True, text=True, timeout=10,
    )
    assert r2.returncode == 0, r2.stderr
    assert r2.stdout.strip() == f"test-venv|{test_py}"

    # 3. Without test-venv (or if it lacks mcp/uvicorn/starlette), _oc_wsl_env.sh's resolved companion venv wins third.
    make_fake_py(test_py, "test-venv", has_pkgs=False)
    r3 = subprocess.run(
        ["bash", str(fake_repo / "replay_box/box.sh"), "preserve"],
        env=base_env,
        capture_output=True, text=True, timeout=10,
    )
    assert r3.returncode == 0, r3.stderr
    assert r3.stdout.strip() == f"companion|{comp_py.resolve().parent.parent / 'bin/python'}" or (
        r3.stdout.strip() == f"companion|{comp_folder.resolve() / 'bin/python'}"
    )
