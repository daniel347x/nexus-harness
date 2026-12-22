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
    assert "claude-opus-5-6" in message and "--variant max" in message
    assert "cc-x" in message and "wsl-backup-15m.timer (system)" in message
    assert "--kill-culprits" not in message
    cfg.drill = True
    title, _, drill = tw.compose_messages(cfg, _sample_incident(cfg))
    assert title.startswith("DRILL") and "THIS IS A DRILL" in drill and "authorizes nothing" in drill
    assert tw.DAN_WORDS not in drill and "--fork-self" not in drill


def test_fork_commands_parse_unfiltered_and_notice_states_claude_primary_note(tmp_path: Path) -> None:
    import shlex
    import oc_seat

    cfg = make_cfg(tmp_path)
    cmds = tw.fork_commands(cfg, "INC-TEST-1")
    assert len(cmds) == 2
    parser = oc_seat.build_parser()
    expected = (
        ("RESEARCH.diagnosis", "Tripwire recovery INC-TEST-1"),
        ("FORKLIFT.seed_launch", "Tripwire recovery INC-TEST-1 program"),
    )
    for line, (exp_row, exp_title) in zip(cmds, expected, strict=True):
        cmd_part = line.split("   (", 1)[0]
        assert "--forklift" not in line
        assert "--allow-high-context" not in line
        tokens = shlex.split(cmd_part)
        seat_idx = tokens.index("seat")
        seat_argv = tokens[seat_idx + 1:]
        assert "--halt-recovery" in seat_argv
        parsed = parser.parse_args(seat_argv)
        assert parsed.fork_self is True
        assert parsed.halt_recovery is True
        assert parsed.model == "anthropic/claude-opus-5-6"
        assert parsed.variant == "max"
        assert parsed.row == exp_row
        assert parsed.title == exp_title
        parsed_ov = parser.parse_args(seat_argv + ["--override-context"])
        assert parsed_ov.fork_self is True
        assert parsed_ov.halt_recovery is True
        assert parsed_ov.override_context is True
    assert "--override-context" in cmds[0]

    _, _, message = tw.compose_messages(cfg, _sample_incident(cfg))
    assert len(message) < 8000
    assert "oc_self_fork" not in message
    after_program_fork = message.split("Program-launch fork:", 1)[1]
    note_para = after_program_fork.split("\n\n", 2)[1]
    assert "Claude" in note_para and "role:primary" in note_para
    assert "non-Claude" in note_para and "--halt-recovery" in note_para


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


# ------------------------------------------------------------------ §6 Tripwire halt-recovery end-to-end & parity proofs


def _make_recovery_store(db_path: Path) -> tuple[Any, Any]:
    from engine.alloc import schema as alloc_schema
    from engine.app import schema as app_schema
    from engine.desk import schema as desk_schema
    from engine.login import schema as login_schema
    from engine.mark import schema as mark_schema
    from engine.neon_gate import schema as neon_gate_schema
    from engine.operations import ensure as operations_ensure
    from engine.purge import schema as purge_schema
    from engine.refusals import schema as refusals_schema
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store
    from engine.supervision import schema as supervision_schema

    store = Store.open(db_path, create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    operations_ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    mark_schema.ensure(store)
    app_schema.ensure(store)
    desk_schema.ensure(store)
    neon_gate_schema.ensure(store)
    refusals_schema.ensure(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', '2026-12-22T00:00:00Z', 'cc-test-seed', 1)"
        )
    return store, Room.over(store)


def _stage_recovery_f1(store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Any, Any]:
    import oc_backend
    from engine.login import fillers as login_fillers

    cfg_path = tmp_path / ".oc_config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "claude_backend": "claude-code",
                "claude_max_seats": 12,
                "max_live_manager_forks": 4,
                "fork_context_limit": 0.65,
                "claude_quota_seven_day": 0.95,
                "openrouter_min_remaining_usd": 5.0,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(login_fillers, "DEFAULT_OC_CONFIG_PATH", cfg_path)
    monkeypatch.setattr(oc_backend, "CONFIG_PATH", cfg_path)

    primary_email = "recovery@example.invalid"
    primary_id = login_fillers.email_identity(primary_email)
    primary_scope = "acct-rec-1/org-rec-1"
    with store.write("login") as tx:
        tx.execute(
            "INSERT INTO login_selection (engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', 'primary-login', 'default', ?, ?, 1, '2026-12-22T00:00:00Z')",
            (primary_id, primary_scope),
        )
        tx.execute(
            "INSERT INTO login_watch_health (label, status, checked_at, login_expires_at, detail) "
            "VALUES ('primary-login', 'ready', '2026-12-22T00:00:00Z', NULL, NULL)"
        )

    def _auth_reader(_config_dir: str | None) -> dict[str, Any]:
        return {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "apiProvider": "firstParty",
            "email": primary_email,
            "accountId": "acct-rec-1",
            "subscriptionType": "max",
            "loginExpiresAt": None,
        }

    def _bound_usage_reader(_config_dir: str | None, *, login_expires_at: Any) -> dict[str, Any]:
        del login_expires_at
        return {
            "ok": True,
            "auth_refused": False,
            "profile_ok": True,
            "usage_ok": True,
            "scope": primary_scope,
            "profile_email": primary_email,
            "profile_identity": primary_id,
            "usage": {"seven_day": {"utilization": 10.0}, "five_hour": {"utilization": 5.0}},
            "profile_error": None,
            "usage_error": None,
        }

    return cfg_path, _auth_reader, _bound_usage_reader


def _write_fake_claude_recovery_script(tmp_path: Path) -> Path:
    script = tmp_path / "fake_claude_recovery.py"
    script.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "out_env = os.environ.get('TEST_CAPTURE_ENV_FILE')\n"
        "if out_env:\n"
        "    captured = {k: os.environ[k] for k in ('CC_CONTEXT_EXECUTION_ID', 'CC_CONTEXT_GENERATION', 'CC_CONTEXT_BINDING') if k in os.environ}\n"
        "    tmp = Path(out_env + '.tmp')\n"
        "    tmp.write_text(json.dumps(captured), encoding='utf-8')\n"
        "    os.replace(tmp, out_env)\n"
        "user_log = os.environ.get('TEST_USER_LOG_FILE')\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':{'hooks_ok':True,'account':{'email':'recovery@example.invalid'},'stored_login_organization_uuid':'org-rec-1'}}}), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            body = {'applied':{'model':'claude-opus-5-6','effort':'max'},'errors':[],'withheld':False,'apiProvider':'firstParty'}\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':body}}), flush=True)\n"
        "    elif msg.get('type') == 'user' and user_log:\n"
        "        with open(user_log, 'a', encoding='utf-8') as fh:\n"
        "            fh.write(json.dumps(msg) + '\\n')\n",
        encoding="utf-8",
    )
    return script


def _write_fake_neon_recovery_script(tmp_path: Path) -> Path:
    script = tmp_path / "fake_neon_recovery.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    rid = msg.get('id')\n"
        "    m = msg.get('method')\n"
        "    opts = [\n"
        "        {'id':'model','currentValue':'gemini-4-neon','options':[{'value':'gemini-4-neon'}]},\n"
        "        {'id':'thought_level','currentValue':'xhigh','options':[{'value':'xhigh'}]},\n"
        "    ]\n"
        "    if m == 'initialize':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'agentCapabilities':{}}}), flush=True)\n"
        "    elif m in ('session/new', 'session/fork'):\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'sessionId':'conv-neon-rec','configOptions':opts}}), flush=True)\n"
        "    elif m == 'session/set_config_option':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'configOptions':opts}}), flush=True)\n",
        encoding="utf-8",
    )
    return script


def _plain_test_scope_spawner(argv: Any, *, scope_unit: Any, cwd: Any, env: Any, stdin: Any, stdout: Any, stderr: Any, pass_fds: Any = ()) -> tuple[Any, None]:
    del scope_unit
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


class _InProcessHostAdapter:
    """Sync adapter routing oc_seat/oc_launch/pass_one calls through a real in-process Host.dispatch."""

    def __init__(self, host: Any) -> None:
        import asyncio
        import threading
        from claude_headless import channels

        self.host = host
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()

        def _runner() -> None:
            asyncio.set_event_loop(self._loop)
            self._tail_task = self._loop.create_task(channels.tail_tick(self.host))
            self._ready.set()
            self._loop.run_forever()

        self._thread = threading.Thread(target=_runner, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)

    def call(self, method: str, **params: Any) -> Any:
        import asyncio

        params.pop("connect_wait", None)
        fut = asyncio.run_coroutine_threadsafe(
            self.host.dispatch({"method": method, "params": params}),
            self._loop,
        )
        return fut.result(timeout=30.0)

    def send(self, engine: str, payload: dict[str, Any]) -> dict[str, Any]:
        if engine == "claude":
            return self.call("send", **payload)
        if engine == "antigravity":
            return self.call("antigravity", operation="send", **payload)
        raise ValueError(f"unsupported host engine: {engine!r}")

    def close(self) -> None:
        import asyncio

        async def _shutdown() -> None:
            for sid, sess in list(self.host.sessions.items()):
                try:
                    await self.host.stop_session(sess.execution_id, sess.generation, stop_grace_s=1.0, kill_grace_s=1.0)
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(sess.drained_event.wait(), timeout=2.0)
                except Exception:
                    pass
            for sid, sess in list(self.host.antigravity.sessions.items()):
                try:
                    await self.host.antigravity.close(
                        execution_id=sess.execution_id,
                        generation=sess.generation,
                        stop_grace_s=1.0,
                        kill_grace_s=1.0,
                    )
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(sess.drained_event.wait(), timeout=2.0)
                except Exception:
                    pass
            self._tail_task.cancel()
            await asyncio.gather(self._tail_task, return_exceptions=True)
            pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        try:
            asyncio.run_coroutine_threadsafe(_shutdown(), self._loop).result(timeout=15.0)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5.0)
            self._loop.close()


def _wait_for_json_file(path: Path, timeout_s: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.is_file():
            raw = path.read_text(encoding="utf-8").strip()
            if raw:
                return json.loads(raw)
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {path}")


def test_halt_recovery_end_to_end_claude_fork_conductor_worker_and_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shlex
    import uuid
    import allocator_providers
    import oc_launch
    import oc_seat
    from claude_headless import host as host_mod
    from engine.msg.store import Mail
    from engine.msg.worker import pass_one
    from engine.state.process import BOOT_ID_PATH, _read_boot_id

    store, room = _make_recovery_store(tmp_path / "engine.sqlite3")
    f1_cfg_path, auth_reader, bound_usage_reader = _stage_recovery_f1(store, tmp_path, monkeypatch)
    catalog = allocator_providers.load_provider_data()

    lock_path = tmp_path / "halt.lock"
    lock_path.write_text(
        json.dumps({"state": "halted", "incident": "INC-TEST-1", "since": "2026-12-22T00:00:00Z"}),
        encoding="utf-8",
    )

    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    primary_uuid = str(uuid.uuid4())
    primary_id = f"cc-{primary_uuid}"
    primary_dir = tmp_path / "host" / primary_uuid
    primary_dir.mkdir(parents=True)
    (primary_dir / "prompt.md").write_text("Primary Manager recovery prompt.\n", encoding="utf-8")
    (primary_dir / "settings.json").write_text("{}\n", encoding="utf-8")
    (primary_dir / "mcp.json").write_text("{}\n", encoding="utf-8")
    (primary_dir / "launch.json").write_text(json.dumps({"role": "manager"}), encoding="utf-8")

    primary_binding = "bind-primary-rec"
    primary_env = {
        "CC_CONTEXT_EXECUTION_ID": primary_id,
        "CC_CONTEXT_GENERATION": "1",
        "CC_CONTEXT_BINDING": primary_binding,
    }
    real_boot_id = _read_boot_id(BOOT_ID_PATH)
    assert real_boot_id is not None

    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, model, requested_model,
                generation, pid, pid_start, boot_id, binding_sha256,
                seat, seat_number, holds_seat, covered_seq,
                context_tokens, context_window, context_at,
                started_at, live_state, engine_session_id, program_kind,
                run_dir, cwd, effort, close_on_done, excluded_families
            ) VALUES (
                ?, 'claude', 'manager', 'anthropic/claude-opus-5-6', 'anthropic/claude-opus-5-6',
                1, 4242, 9001, ?, ?,
                'role:primary', 466, 1, 0,
                20000, 200000, 100.0,
                100.0, 'running', ?, 'freestanding',
                ?, ?, 'max', 0, '[]'
            )""",
            (
                primary_id,
                real_boot_id,
                hashlib.sha256(primary_binding.encode("utf-8")).hexdigest(),
                primary_uuid,
                str(primary_dir),
                str(cwd_dir),
            ),
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, requested_model, holds_seat,
                covered_seq, started_at, live_state, program_kind, close_on_done
            ) VALUES (
                'ses_unrelated', 'opencode', 'worker', 'openai/gpt-6-sol', 0,
                0, 100.0, 'running', 'freestanding', 0
            )"""
        )
        m_unrelated = tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, wake, delivery, created_at, state, claims
            ) VALUES (
                'unrelated-m1', 'steer', ?, 'ses_unrelated', 'hold while halted', 'now', 'steer', 110.0, 'waiting', 0
            )""",
            (primary_id,),
        ).lastrowid

    claude_script = _write_fake_claude_recovery_script(tmp_path)

    def _claude_builder(session_dir: Path, **kw: Any) -> dict[str, Any]:
        del kw
        env_map = dict(os.environ)
        env_map["TEST_CAPTURE_ENV_FILE"] = str(Path(session_dir) / "captured_env.json")
        env_map["TEST_USER_LOG_FILE"] = str(Path(session_dir) / "received_user.jsonl")
        return {"argv": [sys.executable, "-u", str(claude_script)], "env": env_map}

    real_host = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=store,
        halt_lock_path=lock_path,
        auth_reader=auth_reader,
        bound_usage_reader=bound_usage_reader,
        f1_config_path=f1_cfg_path,
        model_catalog=catalog,
        launch_builder=_claude_builder,
    )
    adapter = _InProcessHostAdapter(real_host)
    witness = {"pid": os.getpid(), "pid_start": 9999, "boot_id": real_boot_id}

    def _wait_session_ready(session_id: str, timeout_s: float = 10.0) -> None:
        key = host_mod._session_key(session_id)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            sess = real_host.sessions.get(key)
            if sess is not None and sess.ready:
                return
            time.sleep(0.01)
        sess = real_host.sessions.get(key)
        if sess is not None and sess.ready:
            return
        raise AssertionError(
            f"timed out after {timeout_s:.1f}s waiting for session {session_id!r} "
            f"(key={key!r}) to become ready in real_host.sessions "
            f"(present={sess is not None}, ready={getattr(sess, 'ready', None)!r}, "
            f"closing={getattr(sess, 'closing', None)!r})"
        )

    try:
        # 1. Parse unchanged printed fork_commands()[1] and run oc_seat.cmd_quick through real Host.fork.
        cfg = make_cfg(tmp_path)
        cmd_line = tw.fork_commands(cfg, "INC-TEST-1")[1].split("   (", 1)[0]
        tokens = shlex.split(cmd_line)
        seat_argv = tokens[tokens.index("seat") + 1:]
        parsed = oc_seat.build_parser().parse_args(seat_argv)
        parsed.no_wait = True

        fork_receipt: dict[str, Any] = {}
        rc = oc_seat.cmd_quick(
            parsed,
            store=store,
            room=room,
            host=adapter,
            config_path=f1_cfg_path,
            catalog=catalog,
            env=primary_env,
            receipt=fork_receipt,
        )
        assert rc == 0
        fork_id = fork_receipt["session"]
        fork_m1 = fork_receipt["message_id"]
        hr_fork = room.halt_recovery_session("INC-TEST-1", fork_id)
        assert hr_fork["ok"] is True
        assert hr_fork["data"]["granted_by"] == primary_id

        # Mail.step picks fork M1 via oc-pass-recovery-* and holds unrelated mail; pass_one delivers M1.
        launched_1: list[list[str]] = []
        mail = Mail(store)
        step_1 = mail.step(
            halt_lock_path=lock_path,
            launch_unit=lambda cmd: launched_1.append(list(cmd)),
            catalog=catalog,
        )
        assert step_1["errors"] == []
        assert {item["id"] for item in step_1["picked"]} == {fork_m1}
        assert len(launched_1) == 1
        assert any("oc-pass-recovery-" in part for part in launched_1[0])
        assert "--halt-incident" in launched_1[0] and "INC-TEST-1" in launched_1[0]

        _wait_session_ready(fork_id)
        pass_fork = pass_one(
            store,
            fork_m1,
            halt_incident="INC-TEST-1",
            halt_lock_path=lock_path,
            host_send=adapter.send,
            capture_self_witness=lambda _pid: dict(witness),
            catalog=catalog,
        )
        assert pass_fork["outcome"] == "passed"
        assert pass_fork["passed_to"] == fork_id
        assert room.message(fork_m1)["data"]["state"] == "passed"

        # 2. From fork_env, birth a recovery quick program (Conductor) and start a quick worker.
        fork_row = room.session(fork_id, live=False)["data"]
        fork_env = _wait_for_json_file(Path(fork_row["run_dir"]) / "captured_env.json")
        assert fork_env["CC_CONTEXT_EXECUTION_ID"] == fork_id

        birth_res = oc_launch.birth_program(
            program="[ap:REC001]",
            kind="quick",
            exclusions="none",
            job="[ap:RECJOB]",
            model="anthropic/claude-opus-5-6",
            variant="max",
            no_wait=True,
            store=store,
            room=room,
            host=adapter,
            catalog=catalog,
            env=fork_env,
        )
        cond_id = birth_res["session"]
        cond_m1 = birth_res["message_id"]
        hr_cond = room.halt_recovery_session("INC-TEST-1", cond_id)
        assert hr_cond["ok"] is True
        assert hr_cond["data"]["granted_by"] == fork_id

        worker_args = oc_seat.build_parser().parse_args(
            [
                "quick",
                "--agent",
                "quick-opus56-max",
                "--socket",
                "[ap:RECWRK]",
                "--program",
                "[ap:REC001]",
                "--cwd",
                str(cwd_dir),
                "--row",
                "IMPL.primary",
                "--no-map",
                "--no-wait",
            ]
        )
        worker_receipt: dict[str, Any] = {}
        rc_w = oc_seat.cmd_quick(
            worker_args,
            store=store,
            room=room,
            host=adapter,
            config_path=f1_cfg_path,
            catalog=catalog,
            env=fork_env,
            receipt=worker_receipt,
        )
        assert rc_w == 0
        worker_id = worker_receipt["session"]
        worker_m1 = worker_receipt["message_id"]
        hr_worker = room.halt_recovery_session("INC-TEST-1", worker_id)
        assert hr_worker["ok"] is True
        assert hr_worker["data"]["granted_by"] == fork_id

        # Mail.step & pass_one deliver Conductor M1 and worker M1 during halt; unrelated mail stays halt_in_force.
        launched_2: list[list[str]] = []
        step_2 = mail.step(
            halt_lock_path=lock_path,
            launch_unit=lambda cmd: launched_2.append(list(cmd)),
            catalog=catalog,
        )
        assert step_2["errors"] == []
        assert {item["id"] for item in step_2["picked"]} == {cond_m1, worker_m1}
        assert m_unrelated not in {item["id"] for item in step_2["picked"]}

        _wait_session_ready(cond_id)
        pass_cond = pass_one(
            store,
            cond_m1,
            halt_incident="INC-TEST-1",
            halt_lock_path=lock_path,
            host_send=adapter.send,
            capture_self_witness=lambda _pid: dict(witness),
            catalog=catalog,
        )
        assert pass_cond["outcome"] == "passed"
        assert pass_cond["passed_to"] == cond_id

        _wait_session_ready(worker_id)
        pass_worker = pass_one(
            store,
            worker_m1,
            halt_incident="INC-TEST-1",
            halt_lock_path=lock_path,
            host_send=adapter.send,
            capture_self_witness=lambda _pid: dict(witness),
            catalog=catalog,
        )
        assert pass_worker["outcome"] == "passed"
        assert pass_worker["passed_to"] == worker_id

        refused_unrelated = pass_one(
            store,
            m_unrelated,
            halt_incident="INC-TEST-1",
            halt_lock_path=lock_path,
            opencode_prompt=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not deliver unrelated mail")),
            capture_self_witness=lambda _pid: dict(witness),
            catalog=catalog,
        )
        assert refused_unrelated["claimed"] is False
        assert refused_unrelated["reason"] == "halt_in_force"
        assert room.message(m_unrelated)["data"]["state"] == "waiting"
    finally:
        adapter.close()
        real_host.close_stores()
        store.close()


def test_neon_runtime_dispatch_forbids_preflight_and_launch_reads_halt_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import allocator_providers
    from claude_headless import host as host_mod
    from engine.operations.store import record_halt_recovery_session

    store, room = _make_recovery_store(tmp_path / "engine.sqlite3")
    f1_cfg_path, auth_reader, bound_usage_reader = _stage_recovery_f1(store, tmp_path, monkeypatch)
    catalog = allocator_providers.load_provider_data()

    lock_path = tmp_path / "halt.lock"
    lock_path.write_text(
        json.dumps({"state": "halted", "incident": "INC-NEON-1", "since": "2026-12-22T00:00:00Z"}),
        encoding="utf-8",
    )
    boot_path = tmp_path / "boot_id"
    boot_path.write_text("boot-neon-rec\n", encoding="utf-8")

    fork_binding = "bind-neon-fork"
    with store.write(("operations", "state")) as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, model, requested_model,
                generation, boot_id, seat, seat_number, holds_seat,
                covered_seq, started_at, live_state, program_kind, close_on_done
            ) VALUES (
                'cc-primary', 'claude', 'manager', 'anthropic/claude-opus-5-6', 'anthropic/claude-opus-5-6',
                1, 'boot-neon-rec', 'role:primary', 466, 1,
                0, 90.0, 'running', 'freestanding', 0
            )"""
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, model, requested_model,
                generation, boot_id, binding_sha256, holds_seat,
                covered_seq, started_at, live_state, program_kind, close_on_done
            ) VALUES (
                'cc-rec-fork', 'claude', 'manager_fork', 'anthropic/claude-opus-5-6', 'anthropic/claude-opus-5-6',
                1, 'boot-neon-rec', ?, 0, 0, 100.0, 'running', 'freestanding', 0
            )""",
            (hashlib.sha256(fork_binding.encode("utf-8")).hexdigest(),),
        )
        record_halt_recovery_session(
            tx,
            incident_id="INC-NEON-1",
            session_id="cc-rec-fork",
            granted_by="cc-primary",
            now=100.0,
        )

    neon_script = _write_fake_neon_recovery_script(tmp_path)
    real_host = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=store,
        halt_lock_path=lock_path,
        auth_reader=auth_reader,
        bound_usage_reader=bound_usage_reader,
        f1_config_path=f1_cfg_path,
        boot_id_path=boot_path,
        model_catalog=catalog,
        agy_launch_builder=lambda **_kw: {
            "argv": [sys.executable, "-u", str(neon_script)],
            "env": dict(os.environ),
            "mcp_servers": [],
        },
        agy_scope_spawner=_plain_test_scope_spawner,
    )

    async def _run() -> None:
        assert real_host.antigravity.halt_lock_path == lock_path
        for op in ("launch", "fork", "resume", "load"):
            with pytest.raises(host_mod.SendBusy) as exc:
                await real_host.antigravity.dispatch(
                    operation=op,
                    preflight={"halt_lock": {"state": "absent", "incident_id": None}},
                )
            assert exc.value.code == "invalid_argument"

        caller_check = {
            "caller": "cc-rec-fork",
            "env": {
                "CC_CONTEXT_EXECUTION_ID": "cc-rec-fork",
                "CC_CONTEXT_GENERATION": "1",
                "CC_CONTEXT_BINDING": fork_binding,
            },
        }
        launched = await real_host.antigravity.launch(
            model="antigravity/gemini-4-neon",
            effort="xhigh",
            system_prompt="Recovery Neon worker.\n",
            role="worker",
            parent="cc-rec-fork",
            caller_check=caller_check,
            preflight={"halt_lock": {"state": "absent", "incident_id": None}},
            auto_setup=False,
        )
        try:
            neon_id = launched["execution_id"]
            hr = room.halt_recovery_session("INC-NEON-1", neon_id)
            assert hr["ok"] is True
            assert hr["data"]["granted_by"] == "cc-rec-fork"
        finally:
            await real_host.antigravity.close(
                execution_id=launched["execution_id"],
                generation=1,
                stop_grace_s=1.0,
                kill_grace_s=1.0,
            )

    try:
        asyncio.run(_run())
    finally:
        real_host.close_stores()
        store.close()


def test_sessions_start_and_pre_effect_require_f8_x1_for_halt_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import engine.identity as eng_identity
    from engine.state import StateRefused, sessions as state_sessions

    store, _room = _make_recovery_store(tmp_path / "engine.sqlite3")
    f1_cfg_path, _, _ = _stage_recovery_f1(store, tmp_path, monkeypatch)
    # Build an ownership TOML carrying F1/F2/F4 but intentionally omitting F8.
    toml_path = tmp_path / "ownership_no_f8.toml"
    toml_path.write_text(
        "message_key_families = []\n"
        "non_session_actors = []\n\n"
        '[[extension_fillers]]\n'
        'piece = "F1"\n'
        'factory = "engine.login.fillers:build_fillers"\n'
        'interfaces = ["X1", "X4", "X13"]\n'
        'store_modules = []\n\n'
        '[[extension_fillers]]\n'
        'piece = "F2"\n'
        'factory = "engine.purge.fillers:build_f2_fillers"\n'
        'interfaces = ["X12"]\n'
        'store_modules = ["purge"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(eng_identity, "DEFAULT_OWNERSHIP_CONFIG", toml_path)

    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, requested_model, seat, seat_number, holds_seat,
                covered_seq, started_at, live_state, program_kind, close_on_done
            ) VALUES (
                'ses_pri', 'opencode', 'manager', 'openai/gpt-6-sol', 'role:primary', 1, 1,
                0, 100.0, 'running', 'freestanding', 0
            )"""
        )

    pf = {
        "halt_lock": {"state": "active", "incident_id": "INC-F8-REQ"},
        "config_path": str(f1_cfg_path),
        "used_fraction": 0.1,
        "override_context": True,
    }
    try:
        with store.write(("purge", "state")) as tx:
            with pytest.raises(StateRefused) as exc_pe:
                state_sessions.pre_effect_start(
                    tx,
                    start_key="sk-f8-missing",
                    engine="opencode",
                    native_source="ses_pri",
                    start_args={"role": "manager_fork", "halt_recovery": True, "override_context": True},
                    preflight=pf,
                )
            assert exc_pe.value.code == "required_piece_missing:F8"

        with store.write(("purge", "state")) as tx:
            with pytest.raises(StateRefused) as exc_st:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_fk_missing_f8",
                        "engine": "opencode",
                        "role": "manager_fork",
                        "parent": "ses_pri",
                        "requested_model": "openai/gpt-6-sol",
                        "program_kind": "freestanding",
                        "close_on_done": 0,
                    },
                    caller_check={"caller": "ses_pri", "env": {"OPENCODE_SESSION_ID": "ses_pri"}},
                    start_args={"role": "manager_fork", "halt_recovery": True, "override_context": True},
                    preflight=pf,
                )
            assert exc_st.value.code == "required_piece_missing:F8"
    finally:
        store.close()


def test_opencode_halt_recovery_paths_and_handoff_caller_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import allocator_providers
    import oc_client
    import oc_handoff
    import oc_launch
    import oc_seat
    from engine.msg.worker import pass_one
    from engine.operations import fillers as ops_fillers
    from host_contract import ContractHost

    store, room = _make_recovery_store(tmp_path / "engine.sqlite3")
    f1_cfg_path, _, _ = _stage_recovery_f1(store, tmp_path, monkeypatch)
    catalog = allocator_providers.load_provider_data()

    lock_path = tmp_path / "halt.lock"
    lock_path.write_text(
        json.dumps({"state": "halted", "incident": "INC-OC-1", "since": "2026-12-22T00:00:00Z"}),
        encoding="utf-8",
    )
    real_read = ops_fillers.read_halt_recovery_preflight
    monkeypatch.setattr(
        ops_fillers,
        "read_halt_recovery_preflight",
        lambda halt_lock_path=None: real_read(lock_path if halt_lock_path is None else halt_lock_path),
    )

    counter = {"n": 0}

    def _next_oc_id(prefix: str) -> str:
        counter["n"] += 1
        return f"ses_{prefix}_{counter['n']}"

    monkeypatch.setattr(oc_client, "oc_fork", lambda _src, **_kw: (200, {"id": _next_oc_id("fk")}))
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: (200, {"id": _next_oc_id("cr")}))
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *_a, **_kw: (204, None))
    monkeypatch.setattr(oc_seat, "_read_opencode_self_fork_fill_detail", lambda *_a, **_kw: (0.2, None, 20000, 100000))
    monkeypatch.setattr(oc_seat, "_stop_session_engine", lambda *_a, **_kw: {"status": "already_absent"})

    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, requested_model, effort,
                seat, seat_number, holds_seat, covered_seq,
                started_at, live_state, program_kind, close_on_done
            ) VALUES (
                'ses_oc_primary', 'opencode', 'manager', 'openai/gpt-6.1-sol', 'high',
                'role:primary', 466, 1, 0,
                100.0, 'running', 'freestanding', 0
            )"""
        )
    primary_env = {"OPENCODE_SESSION_ID": "ses_oc_primary"}
    witness = {"pid": os.getpid(), "pid_start": 7777, "boot_id": "boot-oc-rec"}

    try:
        # 1. OpenCode _run_opencode_self_fork via start_manager_fork(..., halt_recovery=True).
        fk = oc_seat.start_manager_fork(
            title="OC halt recovery",
            before="msg_oc_1",
            halt_recovery=True,
            no_wait=True,
            environ=primary_env,
            store=store,
            room=room,
            config_path=f1_cfg_path,
            catalog=catalog,
        )
        fork_id = fk["session"]
        hr_fk = room.halt_recovery_session("INC-OC-1", fork_id)
        assert hr_fk["ok"] is True and hr_fk["data"]["granted_by"] == "ses_oc_primary"
        fork_env = {"OPENCODE_SESSION_ID": fork_id}

        # 2. OpenCode _start_engine_session unconditionally overwrites spoofed preflight["halt_lock"].
        child_id = oc_seat._start_engine_session(
            store=store,
            engine="opencode",
            role="worker",
            program=None,
            socket="[ap:OCWRK1]",
            parent=fork_id,
            model="openai/gpt-6.1-sol",
            requested_model="openai/gpt-6.1-sol",
            requested_ladder=None,
            requested_rung=None,
            variant="high",
            title="OC recovery worker",
            agent="quick-sol61-high",
            row="IMPL.primary",
            target=None,
            seat=None,
            excluded_families=None,
            auto_resume_on_mail=0,
            close_on_done=1,
            caller_id=fork_id,
            env=fork_env,
            attested_job_start=False,
            catalog=catalog,
            preflight={"halt_lock": {"state": "absent", "incident_id": None}},
            config_path=f1_cfg_path,
            room=room,
        )
        hr_child = room.halt_recovery_session("INC-OC-1", child_id)
        assert hr_child["ok"] is True and hr_child["data"]["granted_by"] == fork_id

        # 3. OpenCode oc_launch._seat_first_conductor (via birth_program) reads halt_lock outside SQLite.
        b_res = oc_launch.birth_program(
            program="[ap:OCREC1]",
            kind="quick",
            exclusions="none",
            job="[ap:OCJOB1]",
            model="openai/gpt-6.1-sol",
            variant="high",
            no_wait=True,
            store=store,
            room=room,
            catalog=catalog,
            env=fork_env,
        )
        cond1_id = b_res["session"]
        cond1_m1 = b_res["message_id"]
        hr_c1 = room.halt_recovery_session("INC-OC-1", cond1_id)
        assert hr_c1["ok"] is True and hr_c1["data"]["granted_by"] == fork_id

        # Deliver cond1_m1 during halt so cond1 can cover it in execute_handoff.
        p1 = pass_one(
            store,
            cond1_m1,
            halt_incident="INC-OC-1",
            halt_lock_path=lock_path,
            opencode_prompt=lambda *_a, **_kw: (200, {"ok": True}),
            capture_self_witness=lambda _pid: dict(witness),
            catalog=catalog,
            clock=lambda: 300.0,
        )
        assert p1["outcome"] == "passed"

        # 4. OpenCode oc_handoff.execute_handoff reads halt_lock outside SQLite and inherits registration.
        cond1_env = {"OPENCODE_SESSION_ID": cond1_id}
        h_res = oc_handoff.execute_handoff(
            program="[ap:OCREC1]",
            covers=cond1_m1,
            model="openai/gpt-6.1-sol",
            variant="high",
            no_wait=True,
            store=store,
            room=room,
            catalog=catalog,
            env=cond1_env,
        )
        cond2_id = h_res["successor"]
        hr_c2 = room.halt_recovery_session("INC-OC-1", cond2_id)
        assert hr_c2["ok"] is True and hr_c2["data"]["granted_by"] == cond1_id

        # 5. OpenCode oc_launch.resume_program reads halt_lock outside SQLite and inherits registration.
        cond2_env = {"OPENCODE_SESSION_ID": cond2_id}
        r_res = oc_launch.resume_program(
            program="[ap:OCREC1]",
            model="openai/gpt-6.1-sol",
            variant="high",
            no_wait=True,
            store=store,
            room=room,
            catalog=catalog,
            env=cond2_env,
        )
        cond3_id = r_res["session"]
        cond3_m1 = r_res["message_id"]
        hr_c3 = room.halt_recovery_session("INC-OC-1", cond3_id)
        assert hr_c3["ok"] is True and hr_c3["data"]["granted_by"] == cond2_id

        # 6. oc_handoff.execute_handoff forwards caller_check on Claude and Neon host launch IPC.
        p3 = pass_one(
            store,
            cond3_m1,
            halt_incident="INC-OC-1",
            halt_lock_path=lock_path,
            opencode_prompt=lambda *_a, **_kw: (200, {"ok": True}),
            capture_self_witness=lambda _pid: dict(witness),
            catalog=catalog,
            clock=lambda: 310.0,
        )
        assert p3["outcome"] == "passed"

        from engine.operations.store import record_halt_recovery_session

        for target_model, target_variant, host_verb, succ_sid, eng_name in (
            ("anthropic/claude-opus-5-6", "max", "launch", "cc-handoff-succ", "claude"),
            ("antigravity/gemini-4-neon", "xhigh", "antigravity:launch", "agy-handoff-succ", "antigravity"),
        ):
            succ_binding = f"bind-{succ_sid}"

            def _make_reply(sid: str, eng: str, mod: str, eff: str, bind_tok: str):
                def _reply(params: dict[str, Any]) -> dict[str, Any]:
                    with store.write(("operations", "state")) as tx:
                        tx.execute(
                            """INSERT INTO sessions (
                                id, engine, program, parent, role, model, requested_model,
                                generation, boot_id, binding_sha256, seat, holds_seat, covered_seq,
                                started_at, live_state, program_kind, effort, close_on_done
                            ) VALUES (
                                ?, ?, '[ap:OCREC1]', ?, 'conductor', ?, ?,
                                1, 'boot-oc-rec', ?, 'program:[ap:OCREC1]', 0, 0,
                                320.0, 'running', 'program', ?, 0
                            )""",
                            (
                                sid,
                                eng,
                                params.get("parent"),
                                mod,
                                mod,
                                hashlib.sha256(bind_tok.encode("utf-8")).hexdigest(),
                                eff,
                            ),
                        )
                        record_halt_recovery_session(
                            tx,
                            incident_id="INC-OC-1",
                            session_id=sid,
                            granted_by=str(params.get("parent") or ""),
                            now=320.0,
                        )
                    return {"execution_id": sid, "model": mod, "route_supported": True}

                return _reply

            cur_holder = room.seat("program:[ap:OCREC1]")["data"]["holder"]
            cur_m1 = room.seat("program:[ap:OCREC1]")["data"]["seat_input"]
            if cur_holder != cond3_id:
                p_cur = pass_one(
                    store,
                    cur_m1,
                    halt_incident="INC-OC-1",
                    halt_lock_path=lock_path,
                    host_send=lambda *_a, **_kw: {"status": "written"},
                    read_proc=lambda *_a, **_kw: "alive",
                    capture_self_witness=lambda _pid: dict(witness),
                    catalog=catalog,
                    clock=lambda: 330.0,
                )
                assert p_cur["outcome"] == "passed"
                cur_env = {
                    "CC_CONTEXT_EXECUTION_ID": cur_holder,
                    "CC_CONTEXT_GENERATION": "1",
                    "CC_CONTEXT_BINDING": f"bind-{cur_holder}",
                }
            else:
                cur_env = {"OPENCODE_SESSION_ID": cond3_id}

            chost = ContractHost({host_verb: _make_reply(succ_sid, eng_name, target_model, target_variant, succ_binding)})
            oc_handoff.execute_handoff(
                program="[ap:OCREC1]",
                covers=cur_m1,
                model=target_model,
                variant=target_variant,
                no_wait=True,
                store=store,
                room=room,
                host=chost,
                catalog=catalog,
                env=cur_env,
            )
            assert len(chost.reached) == 1
            verb, sent = chost.reached[0]
            assert verb == host_verb
            assert sent["caller_check"]["caller"] == cur_holder
            assert sent["caller_check"]["env"] == cur_env
    finally:
        store.close()
