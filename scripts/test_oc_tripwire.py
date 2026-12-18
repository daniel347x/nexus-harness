"""Surviving Linux unit tests for scripts/oc_tripwire.py (Destination 2).

Pure legacy pre-D2 tests (DEFAULT_TIMERS, MAIL_UNITS, armed.json, state.json heartbeat,
is_deleter, rule_matches, plan_freeze, name_culprits, --kill-culprits, oc-desk-sweep,
oc-engine.timer, oc_tripwire_watch.ps1 heartbeat, STATE_ENV/oc_history, legacy async
oc_steer) were deleted in Unit 8 O9 C4; all Destination 2 contract tests live in
scripts/test_oc_tripwire_pass_units.py and scripts/test_tripwire_timer_registry.py.

Live safety: tmp_path and injected fakes only; zero live cgroup/signal/systemctl/popup
or /var/lib/oc-tripwire touches.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oc_tripwire as tw  # noqa: E402

_CURRENT_USER = pwd.getpwuid(os.getuid()).pw_name


@pytest.fixture(autouse=True)
def _block_live_popup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tw, "popup", lambda cfg, title, text, **kw: "skipped (test)")


def make_cfg(tmp_path: Path, **extra: Any) -> tw.Config:
    data: dict[str, Any] = {
        "mode": "halt",
        "user": _CURRENT_USER,
        "state_dir": str(tmp_path / "state"),
        "folders": [str(tmp_path / "home"), str(tmp_path / "home" / ".config")],
        "claude_socket": str(tmp_path / "absent-host.sock"),
        "opencode_service_json": str(tmp_path / "absent-opencode.json"),
    }
    data.update(extra)
    path = tmp_path / "cfg.toml"
    path.write_text(f'mode = "{data["mode"]}"\n', encoding="utf-8")
    return tw.Config(str(path), data)


def test_set_mode_text_keeps_comments_and_refuses_bad_modes() -> None:
    text = '# keep me\nmode = "observe"\nfolders = ["/x"]\n'
    out = tw.set_mode_text(text, "halt")
    assert out == '# keep me\nmode = "halt"\nfolders = ["/x"]\n'
    with pytest.raises(ValueError):
        tw.set_mode_text(text, "panic")


def test_watcher_classifies_moves_deletes_and_folder_loss(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    for f in cfg.folders:
        os.makedirs(f, exist_ok=True)
        Path(cfg.sentinel(f)).write_text("x", encoding="utf-8")
    w = tw.Watcher(cfg)
    try:
        caught: list[dict[str, Any]] = []
        w.trip = lambda trips: caught.extend(trips)  # type: ignore[method-assign]
        w.rearm()
        assert not (Path(cfg.state_dir) / "armed.json").exists()
        for f in cfg.folders:
            assert ("folder", f) in w.roles.get(f, set())
            assert ("sentinel", f) in w.roles.get(cfg.sentinel(f), set())
        os.rename(cfg.sentinel(cfg.folders[1]), str(tmp_path / "aside"))
        w.handle(w.ino.read(2.0), time.time())
        assert [(c["folder"], c["how"]) for c in caught] == [(cfg.folders[1], "moved away")]
        wd = w.paths[cfg.folders[0]]
        w.handle([(wd, tw.IN_DELETE, cfg.name)], time.time())  # synthetic delete event
        w.handle([(wd, tw.IN_DELETE_SELF, "")], time.time())
        assert [c["how"] for c in caught[1:]] == ["deleted", "its folder deleted"]
        w.handle([(wd, tw.IN_CREATE, "unrelated-file"), (wd, tw.IN_DELETE, "unrelated-file")], time.time())
        assert len(caught) == 3  # other names never trip
    finally:
        w.close()


def test_watcher_rearms_a_folder_that_comes_back(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path, folders=[str(tmp_path / "home" / "later")])
    os.makedirs(tmp_path / "home")
    w = tw.Watcher(cfg)
    try:
        w.trip = lambda trips: None  # type: ignore[method-assign]
        w.rearm()
        assert any(("pending", cfg.folders[0]) in r for r in w.roles.values())
        os.makedirs(cfg.folders[0])
        w.handle(w.ino.read(2.0), time.time())
        assert ("folder", cfg.folders[0]) in w.roles.get(cfg.folders[0], set())
    finally:
        w.close()


def _sample_incident(cfg: tw.Config) -> dict[str, Any]:
    return {
        "id": "20261215T000000Z",
        "mode": "halt",
        "record_path": "/var/lib/oc-tripwire/incidents/20261215T000000Z.json",
        "zone": [cfg.folders[0]],
        "trips": [{"path": f"{cfg.folders[0]}/{tw.SENTINEL_NAME}", "how": "deleted", "at": "T"}],
        "phases": {
            "freeze_scopes_1": {
                "status": "done",
                "scopes": [{"scope": "/sys/fs/cgroup/x/oc-mem-1.scope", "name": "oc-mem-1.scope", "pids": [5], "status": "frozen"}],
            },
            "freeze_scopes_2": {"status": "done", "scopes": []},
            "stop_zone": {"status": "done", "skipped": False, "witnesses": [], "unknown": []},
            "interrupt": {
                "status": "done",
                "claude": {"status": "done", "ok": True, "interrupted": ["cc-x"], "errors": []},
                "opencode": {"status": "done", "interrupted": [], "errors": []},
                "neon": {"status": "not_available", "interrupted": []},
            },
            "pause_timers": {
                "status": "done",
                "stopped": [{"unit": "wsl-backup-15m.timer", "manager": "system", "status": "stopped"}],
                "frozen": [],
                "pass_units_frozen": [],
                "not_found": [],
                "errors": [],
            },
        },
    }


def test_real_trip_message_carries_dans_ruling_and_drill_authorizes_nothing(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    title, text, message = tw.compose_messages(cfg, _sample_incident(cfg))
    assert title == "SENTINEL TRIPWIRE · HALT" and len(text) <= 1500
    assert tw.FOLLOW_UP in message and tw.DAN_WORDS in message and len(message) < 8000
    assert "--fork-self --halt-recovery" in message
    assert "--row FORKLIFT.seed_launch" in message
    assert "--override-context" in message
    assert "--forklift" not in message
    assert "--allow-high-context" not in message
    assert "claude-opus-5-5" in message and "--variant max" in message
    assert "cc-x" in message and "wsl-backup-15m.timer (system)" in message
    assert "--kill-culprits" not in message
    cfg.drill = True
    title, _, drill = tw.compose_messages(cfg, _sample_incident(cfg))
    assert title.startswith("DRILL") and "THIS IS A DRILL" in drill and "authorizes nothing" in drill
    assert tw.DAN_WORDS not in drill and "--fork-self" not in drill


def test_fork_commands_omit_dead_forklift_and_allow_high_context_flags(tmp_path: Path) -> None:
    import shlex
    import oc_seat

    cfg = make_cfg(tmp_path)
    cmds = tw.fork_commands(cfg, "INC-TEST-1")
    assert len(cmds) == 2
    parser = oc_seat.build_parser()
    for line in cmds:
        cmd_part = line.split("   (", 1)[0]
        assert "--forklift" not in line
        assert "--allow-high-context" not in line
        tokens = shlex.split(cmd_part)
        seat_idx = tokens.index("seat")
        seat_argv = [t for t in tokens[seat_idx + 1:] if t != "--halt-recovery"]
        parsed = parser.parse_args(seat_argv)
        assert parsed.fork_self is True
        assert parsed.model == "anthropic/claude-opus-5-5"
        assert parsed.variant == "max"
    assert "--override-context" in cmds[0]
    assert "--row RESEARCH.diagnosis" in cmds[0]
    assert "--row FORKLIFT.seed_launch" in cmds[1]


def test_halt_in_force_reads_halt_lock_and_fails_closed_on_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "halt.lock"
    assert tw.halt_in_force(path) is None
    path.write_text("{not json", encoding="utf-8")
    unreadable = tw.halt_in_force(path)
    assert unreadable is not None and "unreadable" in unreadable
    path.write_text(json.dumps({"state": "armed"}), encoding="utf-8")
    no_inc = tw.halt_in_force(path)
    assert no_inc is not None and "unreadable" in no_inc
    path.write_text(json.dumps({"state": "halted", "incident": "X", "since": "S"}), encoding="utf-8")
    active = tw.halt_in_force(path)
    assert active is not None and "halt X" in active


def test_to_windows_and_windows_config(tmp_path: Path) -> None:
    assert tw.to_windows("/mnt/e/__a/__b/.git") == "E:\\__a\\__b\\.git" and tw.to_windows("/mnt/c") == "C:\\"
    with pytest.raises(ValueError):
        tw.to_windows("/home/x")
    cfg = make_cfg(tmp_path, windows_folders=["/mnt/e/__a/__repos"], windows_dir=str(tmp_path / "win"), distro="Ubuntu")
    w = tw.windows_config(cfg)
    assert w["folders"] == ["E:\\__a\\__repos"] and w["sentinel_name"] == "+OC-SENTINEL-DO-NOT-DELETE"
    assert w["pipe"] == f"oc-tripwire-e-{cfg.user}"
    assert "state" not in w
    assert w["trip_command"][:5] == ["wsl.exe", "-d", "Ubuntu", "-u", "root"]
    assert w["trip_command"][-3:] == ["--config", cfg.path, "trip"]
    assert cfg.sentinel("/mnt/e/__a/__repos").endswith("/+OC-SENTINEL-DO-NOT-DELETE")
    assert cfg.sentinel(cfg.folders[0]).endswith("/OC-SENTINEL-DO-NOT-DELETE")
    path = tw.write_windows_config(cfg)
    assert path is not None and json.loads(Path(path).read_text(encoding="utf-8"))["mode"] == "halt"
    cfg.trip_as_root = False
    assert "-u" not in tw.windows_config(cfg)["trip_command"]


def test_trip_door_carries_the_source_and_a_folder_zone(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path, windows_folders=["/mnt/e/__r"], distro="Ubuntu")
    w = tw.Watcher(cfg)
    try:
        caught: list[dict[str, Any]] = []
        w.trip = lambda trips: caught.extend(trips)  # type: ignore[method-assign]
        w.rearm()
        tw.trip_by_hand(cfg, "deleted or moved to another folder", "/mnt/e/__r/+OC-SENTINEL-DO-NOT-DELETE", "windows")
        w.handle(w.ino.read(2.0), time.time())
        assert len(caught) == 1
        t = caught[0]
        assert t["folder"] == "/mnt/e/__r" and t["zone"] == ["/mnt/e/__r"]
        assert t["how"] == "deleted or moved to another folder (seen by the windows watcher)"
        tw.trip_by_hand(cfg, "panic", None)
        w.handle(w.ino.read(2.0), time.time())
        assert caught[1]["how"] == "tripped by hand: panic"
    finally:
        w.close()


def test_place_puts_back_both_sides(tmp_path: Path) -> None:
    efolder = tmp_path / "e-repo"
    efolder.mkdir()
    cfg = make_cfg(tmp_path, windows_folders=[str(efolder)], distro="Ubuntu")
    os.makedirs(cfg.folders[1])
    lines = tw.place(cfg)
    assert (efolder / tw.WINDOWS_SENTINEL_NAME).exists() and os.path.exists(cfg.sentinel(cfg.folders[1]))
    assert any(str(efolder) in line for line in lines)


def test_install_dest_writes_both_sides_config(tmp_path: Path) -> None:
    library = tw.library_dir()
    commit = "a" * 40
    assert tw.install("halt", str(tmp_path / "root"), _CURRENT_USER, "/repo", source={"commit": commit}) == 0
    cfg = tw.load_config(str(tmp_path / "root" / "etc/oc-tripwire/sentinels.toml"))
    proposed = tw.proposed(tw.pwd.getpwnam(_CURRENT_USER).pw_dir, library)[1]
    assert cfg.mode == "halt" and cfg.windows_folders == [os.path.normpath(f) for f in proposed]
    assert all(f.endswith("/.git") for f in cfg.windows_folders[7:]) and not any(".git" in f for f in cfg.windows_folders[:7])
    text = Path(cfg.path).read_text(encoding="utf-8")
    tw.write_atomic(cfg.path, text.split("# The E: side")[0])
    assert tw.install("halt", str(tmp_path / "root"), _CURRENT_USER, "/repo", source={"commit": commit}) == 0
    assert tw.load_config(cfg.path).windows_folders == cfg.windows_folders
    assert Path(cfg.path).read_text(encoding="utf-8").count("windows_folders") == 1
    unit = (tmp_path / "root" / "etc/systemd/system/oc-tripwire.service").read_text(encoding="utf-8")
    assert "Type=notify" in unit
    assert "--config /etc/oc-tripwire/sentinels.toml watch" in unit


def test_a_fresh_install_proposes_a_sentinel_for_each_engine_folder_by_relative_path(tmp_path: Path) -> None:
    repo_cfg = json.loads((SCRIPTS_DIR.parent / "config" / "session-history.json").read_text(encoding="utf-8"))
    library = repo_cfg["library_dir"]
    assert tw.library_dir() == library
    folders, windows_folders = tw.proposed("/home/u", "/mnt/x/Lib")
    assert "/home/u/.local/state/opencode-companion/engine" in folders
    assert windows_folders[4:6] == ["/mnt/x/Lib", "/mnt/x/Lib/engine"]
    assert not any("{" in f for f in folders + windows_folders)
    assert tw.install("observe", str(tmp_path / "root"), _CURRENT_USER, "/repo", source={"commit": "b" * 40}) == 0
    cfg = tw.load_config(str(tmp_path / "root" / "etc/oc-tripwire/sentinels.toml"))
    home = tw.pwd.getpwnam(_CURRENT_USER).pw_dir
    assert os.path.join(home, ".local/state/opencode-companion/engine") in cfg.folders
    assert os.path.join(library, "engine") in cfg.windows_folders and library in cfg.windows_folders
    assert (len(cfg.folders), len(cfg.windows_folders)) == (18, 12)


def _published_imports(node: ast.AST) -> list[ast.AST]:
    return [
        n
        for n in ast.walk(node)
        if (isinstance(n, ast.ImportFrom) and n.module == "published_source")
        or (isinstance(n, ast.Import) and any(a.name == "published_source" for a in n.names))
    ]


def test_tripwire_staged_commit_install_removes_unversioned_no_sidecar_and_watch_has_no_store_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    commit = "c" * 40
    root = tmp_path / "root"
    legacy = root / "usr/local/lib/oc-tripwire/oc_tripwire.py"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("# legacy unversioned copy\n", encoding="utf-8")

    assert tw.install("halt", str(root), _CURRENT_USER, "/repo", source={"commit": commit}) == 0
    commit_dir = root / "usr/local/lib/oc-tripwire/commits" / commit
    installed = commit_dir / "oc_tripwire.py"
    assert installed.read_bytes() == Path(os.path.abspath(tw.__file__)).read_bytes()
    assert (commit_dir / "engine" / "state" / "process.py").is_file()
    assert (commit_dir / "config" / "field_ownership.toml").is_file()
    assert not legacy.exists()
    assert not list((root / "usr/local/lib/oc-tripwire").rglob("source.json"))

    unit = (root / "etc/systemd/system/oc-tripwire.service").read_text(encoding="utf-8")
    assert (
        f"ExecStart=/usr/bin/python3 -I /usr/local/lib/oc-tripwire/commits/{commit}/oc_tripwire.py "
        "--config /etc/oc-tripwire/sentinels.toml watch"
    ) in unit
    config = (root / "etc/oc-tripwire/sentinels.toml").read_text(encoding="utf-8")
    assert f'trip_script = "/usr/local/lib/oc-tripwire/commits/{commit}/oc_tripwire.py"' in config

    for bad in (None, {"commit": "sha256:0123456789abcdef"}):
        with pytest.raises(SystemExit, match="published origin/main commit"):
            tw.install("halt", str(root), _CURRENT_USER, "/repo", source=bad)

    source = Path(os.path.abspath(tw.__file__)).read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert not [
        n
        for node in tree.body
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        for n in _published_imports(node)
    ]
    importers = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _published_imports(node)
    }
    assert importers == {"status", "install"}

    # status() checks fake /proc MainPID cmdline + hashes Windows .ps1 on disk (zero live subprocesses).
    windows = tmp_path / "win"
    windows.mkdir()
    ps1 = windows / tw.WINDOWS_SCRIPT
    ps1.write_bytes(b'Write-Host "tick"\n')
    cfg = make_cfg(tmp_path, folders=[], windows_folders=[], windows_dir=str(windows))
    proc_root = tmp_path / "proc"
    pdir = proc_root / "7777"
    pdir.mkdir(parents=True)
    boot_path = tmp_path / "boot_id"
    boot_path.write_text("boot-test\n", encoding="utf-8")
    (pdir / "stat").write_text("7777 (py) S " + " ".join(["0"] * 18 + ["100", "0", "0"]) + "\n", encoding="utf-8")
    (pdir / "cmdline").write_bytes(
        b"\0".join([
            b"/usr/bin/python3",
            b"-I",
            f"/usr/local/lib/oc-tripwire/commits/{commit}/oc_tripwire.py".encode(),
            b"--config",
            b"/etc/oc-tripwire/sentinels.toml",
            b"watch",
        ])
        + b"\0"
    )

    def fake_sys(_cfg: tw.Config, _scope: str, *args: str) -> subprocess.CompletedProcess:
        if args == ("is-active", "oc-tripwire.service"):
            return subprocess.CompletedProcess(list(args), 0, "active\n", "")
        if args == ("show", "-p", "MainPID", "--value", "oc-tripwire.service"):
            return subprocess.CompletedProcess(list(args), 0, "7777\n", "")
        raise AssertionError(args)

    rc = tw.status(
        cfg,
        install_dir=tmp_path / "absent-install-dir",
        proc_root=proc_root,
        boot_id_path=boot_path,
        source_root=tmp_path / "absent-pub",
        run_systemctl=fake_sys,
        linux_watches_fn=lambda _pid: [],
    )
    assert rc == 1
    shown = capsys.readouterr().out
    assert "cmdline names no commit-addressed install" not in shown
    assert f"Windows watcher file: {ps1} · sha256 {hashlib.sha256(ps1.read_bytes()).hexdigest()}" in shown
