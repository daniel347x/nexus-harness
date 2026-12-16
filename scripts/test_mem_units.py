"""Memory units use fake systemd; nexus-data writes use temporary Git repositories."""
from argparse import Namespace
import json
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace

import pytest

from memory import units


@pytest.fixture
def systemd(tmp_path, monkeypatch):
    box = SimpleNamespace(calls=[], loaded=False, enabled=False, active=False, needs_reload=False, rejected=False)
    monkeypatch.setattr(units, "UNIT_DIR", tmp_path)
    monkeypatch.setattr(units.pwd, "getpwuid",
                        lambda uid: SimpleNamespace(pw_name="dev", pw_gid=2222, pw_dir="/home/with space%"))
    monkeypatch.setattr(units.grp, "getgrgid", lambda gid: SimpleNamespace(gr_name={2222: "staff"}[gid]))
    run_real = subprocess.run

    def run(argv, *, capture_output, text):
        box.calls.append(tuple(argv))
        stdout = ""
        if argv[:2] == ["sudo", "-n"]:
            if box.rejected:
                return subprocess.CompletedProcess(argv, 1, "", "test sudo refusal")
            if argv[2] == "install":
                assert argv[3:6] == ["-T", "-m", "0644"]
                assert Path(argv[-1]).parent == tmp_path and Path(argv[-1]).name in units.UNITS
                return run_real(argv[2:], capture_output=True, text=True, timeout=5)
            if argv[2:] == ["systemctl", "daemon-reload"]:
                box.loaded, box.needs_reload = True, False
            elif argv[2:5] in (["systemctl", "enable", "--now"], ["systemctl", "disable", "--now"]):
                assert tuple(argv[5:]) == units.TIMERS
                box.enabled = box.active = argv[3] == "enable"
            else:
                pytest.fail(f"unexpected sudo command: {argv}")
        elif argv[:2] == ["systemctl", "show"]:
            assert tuple(argv[3:]) == units.UNITS

            def row(name):
                exists = box.loaded and (tmp_path / name).exists()
                load = "loaded" if exists else "not-found"
                active = "active" if exists and name in units.TIMERS and box.active else "inactive"
                unit_file = ("enabled" if box.enabled else "disabled") if name in units.TIMERS else "static"
                return (f"Id={name}\nLoadState={load}\nActiveState={active}\n"
                        f'UnitFileState={unit_file if exists else ""}\n'
                        f'NeedDaemonReload={"yes" if box.needs_reload else "no"}\n')

            stdout = "\n".join(row(name) for name in argv[3:])
        else:
            pytest.fail(f"unexpected command: {argv}")
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    monkeypatch.setattr(units.subprocess, "run", run)
    return box


def test_render_units_quotes_the_account_and_checkout(systemd, tmp_path, monkeypatch):
    checkout = tmp_path / 'checkout with space%$"'
    scripts = checkout / "scripts"
    (scripts / "systemd").mkdir(parents=True)
    for name in units.UNITS:
        (scripts / "systemd" / name).write_bytes((units.HERE / "systemd" / name).read_bytes())
    # A bound snapshot beside its manifest: _render_units resolves the canonical checkout the way a running
    # snapshot does, not the scripts folder the module happens to live in.
    commit = "c" * 40
    snap = tmp_path / "runtime" / "opencode-companion" / commit
    (snap / "scripts").mkdir(parents=True)
    (snap / ".published-source.json").write_text(json.dumps({
        "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
        "commit": commit, "tree": "d" * 40, "root": str(snap), "checkout": str(checkout)}), encoding="utf-8")
    monkeypatch.setattr(units, "HERE", scripts)
    monkeypatch.setattr(units, "__file__", str(snap / "scripts" / "units.py"))
    rendered = units._render_units()
    for name in (units.UNITS[0], units.UNITS[2]):
        assert 'User=dev\nGroup=staff\nEnvironment="HOME=/home/with space%%"\n' in rendered[name]
        assert 'checkout with space%%$$\\"/scripts/oc.sh"' in rendered[name]
        assert str(snap) not in rendered[name]
        assert "@" not in rendered[name]
    assert " mem ingest\n" in rendered[units.UNITS[0]]
    assert "\nTimeoutStartSec=3600\n" in rendered[units.UNITS[0]]
    assert " mem claims run --no-wait\n" in rendered[units.UNITS[2]]
    assert "\nTimeoutStartSec=3600\n" in rendered[units.UNITS[2]]
    assert "OnCalendar=*:13/15\nPersistent=true\nAccuracySec=15s\n" in rendered[units.TIMERS[0]]
    # Hourly at :30 UTC, beside the claims day (from 12:30 UTC) of the run's done-today check.
    assert "OnCalendar=*-*-* *:30:00 UTC\nPersistent=true\nAccuracySec=15s\n" in rendered[units.TIMERS[1]]


def test_dry_run_prints_every_rendered_unit_without_sudo(systemd, tmp_path, capsys):
    assert units.install(Namespace(dry_run=True), {}) == 0
    out = capsys.readouterr().out
    assert out.count("would install") == 4
    for name, text in units._render_units().items():
        assert f"=== {name} ===\n{text}" in out
    assert not list(tmp_path.iterdir()) and not systemd.calls


def test_install_changes_only_different_files_reloads_and_never_enables(systemd, tmp_path, capsys):
    assert units.install(Namespace(), {}) == 0
    installs = [cmd for cmd in systemd.calls if cmd[:3] == ("sudo", "-n", "install")]
    assert [cmd[-1] for cmd in installs] == [str(tmp_path / name) for name in units.UNITS]
    assert all(cmd[3:6] == ("-T", "-m", "0644") for cmd in installs)
    assert all(stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o644 for name in units.UNITS)
    assert systemd.calls[-1] == ("sudo", "-n", "systemctl", "daemon-reload")
    assert not any("enable" in cmd for cmd in systemd.calls)
    systemd.calls.clear()
    (tmp_path / units.TIMERS[1]).write_text("old timer")
    units.install(Namespace(), {})
    assert [cmd[-1] for cmd in systemd.calls if cmd[2] == "install"] == [str(tmp_path / units.TIMERS[1])]
    systemd.calls.clear()
    units.install(Namespace(), {})
    assert systemd.calls == [("sudo", "-n", "systemctl", "daemon-reload")]
    systemd.calls.clear()
    units.install(Namespace(dry_run=True), {})
    assert capsys.readouterr().out.count("unchanged " + str(tmp_path)) == 4
    assert not systemd.calls


def test_install_replaces_a_mask_not_its_referent(systemd, tmp_path):
    referent = tmp_path / "stand-in-for-dev-null"
    referent.write_bytes(b"not a unit")
    path = tmp_path / units.TIMERS[0]
    path.symlink_to(referent)
    units.install(Namespace(), {})
    assert not path.is_symlink()
    assert referent.read_bytes() == b"not a unit"


def test_on_and_off_switch_both_timers_without_installing(systemd):
    assert units.on(Namespace(), {}) == 0
    assert units.off(Namespace(), {}) == 0
    assert systemd.calls == [
        ("sudo", "-n", "systemctl", "enable", "--now", *units.TIMERS),
        ("sudo", "-n", "systemctl", "disable", "--now", *units.TIMERS),
    ]
    systemd.calls.clear()
    units.on(Namespace(dry_run=True), {})
    units.off(Namespace(dry_run=True), {})
    assert not systemd.calls


def test_status_accepts_a1_minimal_namespace_and_reports_real_states(systemd, tmp_path, capsys):
    args = Namespace(store=object(), json=True, status=True)
    data = units.status(args, {})
    assert set(data) == {"units"} and set(data["units"]) == set(units.UNITS)
    assert all(not row["installed"] and not row["matches"] for row in data["units"].values())
    assert capsys.readouterr().out == ""
    units.install(Namespace(), {})
    units.on(Namespace(), {})
    systemd.needs_reload = True
    (tmp_path / units.TIMERS[1]).write_text("different")
    rows = units.status(args, {})["units"]
    assert rows[units.TIMERS[0]] == {
        "installed": True, "enabled": "enabled", "active": "active", "load_state": "loaded",
        "need_daemon_reload": "yes", "matches": True,
    }
    assert rows[units.UNITS[0]]["enabled"] == "static"
    assert not rows[units.TIMERS[1]]["matches"]
    assert units.status(Namespace(), {}) == 0
    assert "enabled enabled · active active" in capsys.readouterr().out


def test_status_keeps_unavailable_systemd_distinct(systemd, monkeypatch):
    def unavailable(*args, **kwargs):
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(units.subprocess, "run", unavailable)
    rows = units.status(Namespace(json=True), {})["units"]
    assert all(row["active"] == "unavailable" and row["enabled"] == "unavailable" for row in rows.values())


def test_sudo_failure_does_not_enable_timers(systemd):
    systemd.rejected = True
    with pytest.raises(RuntimeError, match="test sudo refusal"):
        units.install(Namespace(), {})
    assert len(systemd.calls) == 1


@pytest.fixture
def nexus(tmp_path):
    from oc_export_git import Repo

    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    return repo, {"nexus_data": str(repo.path), "state_dir": str(tmp_path / "state")}


def test_nexus_files_replace_only_the_old_line_and_are_idempotent(nexus):
    from oc_export_layout import REPO_README

    repo, cfg = nexus
    new_line = next(line for line in REPO_README.splitlines() if line.startswith("make. Written only"))
    old_readme = REPO_README.replace(new_line, units.OLD_README_LINE) + "\nAn existing footer stays.\n"
    repo.write("README.md", old_readme.encode("utf-8"))
    repo.add(["README.md"])
    repo.commit("fixture with the old README line\n")
    result = units.write_nexus_files(cfg)
    # P3 retired the desk-modes seed part: the seed request now carries the readme alone.
    assert result["desk_modes_commit"] is None and result["readme_commit"]
    assert repo.show("README.md") == old_readme.replace(units.OLD_README_LINE, new_line)
    assert repo.show("memory/README.md") == units.MEMORY_README
    assert repo.show("memory/desk-modes.yaml") is None
    assert repo.git("log", "-1", "--format=%s").strip() == "memory · README"
    assert repo.git("show", "--format=", "--name-only", result["readme_commit"]).splitlines() == [
        "README.md", "memory/README.md",
    ]
    assert repo.git("show", "-s", "--format=%an", result["readme_commit"]).strip() == "nexus-data memory"
    assert "Reason: piece E of [ap:31RYU5]" in repo.git("show", "-s", "--format=%B", result["readme_commit"])
    head = repo.head()
    assert units.write_nexus_files(cfg) == {
        "desk_modes_commit": None, "readme_commit": None, "root_readme": "the agreed line is already current",
    }
    assert repo.head() == head


def test_nexus_files_never_overwrite_modes_already_at_head(nexus):
    repo, cfg = nexus
    existing = b"# Dan's existing modes\n{}\n"
    repo.write("memory/desk-modes.yaml", existing)
    repo.add(["memory/desk-modes.yaml"])
    repo.commit("fixture with existing modes\n")
    result = units.write_nexus_files(cfg)
    assert result["desk_modes_commit"] is None and result["readme_commit"]
    assert repo.show("memory/desk-modes.yaml").encode("utf-8") == existing
    assert repo.git("log", "-1", "--format=%s").strip() == "memory · README"


def test_nexus_files_report_an_unrecognized_root_readme_without_changing_it(nexus):
    repo, cfg = nexus
    existing = b"# A README changed by someone else\n\nLeave this text alone.\n"
    repo.write("README.md", existing)
    repo.add(["README.md"])
    repo.commit("fixture with another README\n")
    result = units.write_nexus_files(cfg)
    assert result["root_readme"] == "skipped the root README: HEAD has neither the old nor the new line"
    assert repo.show("README.md").encode("utf-8") == existing
    assert repo.show("memory/README.md") == units.MEMORY_README


def test_nexus_files_use_only_the_injected_writer(nexus):
    repo, cfg = nexus
    calls = []

    class FakeWriter:
        def submit(self, kind, key, payload, **kw):
            calls.append((kind, key, payload))
            return {"id": f"req-{len(calls)}", "kind": kind, "key": key, "payload": payload}

        def complete(self, req_id, **kw):
            idx = int(req_id.split("-")[1]) - 1
            part = calls[idx][2]["part"]
            res = {"root_readme": "skipped"} if part == "readme" else {"seeded": True}
            return {"id": req_id, "state": "done", "commit": "fake commit", "result": res}

    head = repo.head()
    result = units.write_nexus_files(cfg, writer=FakeWriter())
    # P3 retired the desk-modes part: one readme seed request remains, and no modes commit exists.
    assert result["desk_modes_commit"] is None and result["readme_commit"] == "fake commit"
    assert [c[0] for c in calls] == ["seed"]
    assert [c[2]["part"] for c in calls] == ["readme"]
    assert repo.head() == head and repo.show("memory/README.md") is None


def _write_mem_registry(path: Path, *, manager: str = "system", omit: tuple[str, ...] = ()) -> Path:
    rows = []
    for service, timer in units.UNIT_PAIRS:
        if timer in omit:
            continue
        rows.append(
            f'[[units]]\nunit = "{service}"\nowner_unit = "unit9"\n'
            f'manager = "{manager}"\nclass = "timer_job"\n'
            f'timer = "{timer}"\nhalt_class = "pause"\n'
        )
    path.write_text("\n".join(rows), encoding="utf-8")
    return path


def test_x12_registry_derives_user_manager_and_refuses_missing_or_mismatched(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(units.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(units.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_name="dev", pw_gid=2222, pw_dir=str(fake_home)))
    monkeypatch.setattr(units.grp, "getgrgid", lambda gid: SimpleNamespace(gr_name="staff"))

    calls = []

    def fake_run(argv, **kwargs):
        assert "timeout" not in kwargs
        calls.append(tuple(argv))
        if argv[:3] == ["systemctl", "--user", "show"]:
            stdout = "\n".join(
                f"Id={name}\nLoadState=loaded\nActiveState=active\nUnitFileState=enabled\nNeedDaemonReload=no\n"
                for name in argv[4:]
            )
            return subprocess.CompletedProcess(argv, 0, stdout, "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(units.subprocess, "run", fake_run)

    # Synthetic user-manager registry installs to ~/.config/systemd/user without sudo and uses systemctl --user.
    user_reg = _write_mem_registry(tmp_path / "user.toml", manager="user")
    user_dir = fake_home / ".config" / "systemd" / "user"
    assert units.install(Namespace(), {}, registry_path=user_reg) == 0
    assert all((user_dir / name).is_file() for name in units.UNITS)
    assert calls == [("systemctl", "--user", "daemon-reload")]
    assert not any("enable" in cmd for cmd in calls)

    calls.clear()
    assert units.on(Namespace(), {}, registry_path=user_reg) == 0
    assert units.off(Namespace(), {}, registry_path=user_reg) == 0
    assert calls == [
        ("systemctl", "--user", "enable", "--now", *units.TIMERS),
        ("systemctl", "--user", "disable", "--now", *units.TIMERS),
    ]

    calls.clear()
    data = units.status(Namespace(json=True), {}, registry_path=user_reg)
    assert calls == [
        ("systemctl", "--user", "show", "--property=Id,LoadState,UnitFileState,ActiveState,NeedDaemonReload", *units.UNITS)
    ]
    assert all(row["installed"] and row["matches"] for row in data["units"].values())

    # Missing timer row refuses install and on before any write, reload, or enable.
    calls.clear()
    missing_dir = tmp_path / "missing-out"
    missing_reg = _write_mem_registry(tmp_path / "missing.toml", omit=("oc-mem-claims.timer",))
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        units.install(Namespace(), {}, unit_dir=missing_dir, registry_path=missing_reg)
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        units.on(Namespace(), {}, unit_dir=missing_dir, registry_path=missing_reg)
    assert not missing_dir.exists() and calls == []

    # Target-dir mismatch (systemd/user against system registry) refuses before daemon-reload/enable.
    sys_reg = _write_mem_registry(tmp_path / "sys.toml", manager="system")
    bad_user_dir = tmp_path / "systemd" / "user"
    bad_user_dir.mkdir(parents=True)
    (bad_user_dir / units.TIMERS[0]).write_text("[Timer]\nOnCalendar=daily\n", encoding="utf-8")
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        units.on(Namespace(), {}, unit_dir=bad_user_dir, registry_path=sys_reg)
    assert calls == []


@pytest.mark.parametrize("manager", ["user", "system"])
@pytest.mark.parametrize("copy_fails", [False, True], ids=["complete", "failed-copy"])
def test_compaction_routes_stop_and_restart_through_registry(tmp_path, monkeypatch, manager, copy_fails):
    """WO-5: real private compaction uses the unit owner's manager, including its restart on error."""
    from memory import compact, store

    registry = _write_mem_registry(tmp_path / "units.toml", manager=manager)
    index = tmp_path / "index.sqlite3"
    cfg = {"index_path": str(index), "state_dir": str(tmp_path / "state")}
    db = store.open_index(index, cfg=cfg)
    db.upsert_doc({"key": "h:private-dan-turn", "level": 1, "author": "dan", "kind": "turn",
                   "event_ts": 1_796_803_200_000},
                  [{"class": "said", "text": "Keep my memory."}])
    db.commit()
    db.close()
    calls = []

    def fake_run(argv, **kwargs):
        assert kwargs == {"capture_output": True, "text": True}
        calls.append(tuple(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(units.subprocess, "run", fake_run)
    if copy_fails:
        def fail_copy(*args, **kwargs):
            raise ValueError("Private copy failure")
        monkeypatch.setattr(compact, "build_copy", fail_copy)
        with pytest.raises(ValueError, match="Private copy failure"):
            compact.run(Namespace(copy=None), cfg, registry_path=registry)
    else:
        result = compact.run(Namespace(copy=None), cfg, registry_path=registry)
        assert result["post_swap_integrity_check"] == ["ok"]
        assert result["counts"]["docs"] == 1
    prefix = ("systemctl", "--user") if manager == "user" else ("sudo", "-n", "systemctl")
    assert calls == [(*prefix, "stop", *units.TIMERS), (*prefix, "start", *units.TIMERS)]


def test_compaction_copy_proof_never_resolves_or_controls_timers(tmp_path, monkeypatch):
    from memory import compact

    def unexpected(*args, **kwargs):
        pytest.fail("A copy proof must not resolve or control timers")
    monkeypatch.setattr(units, "_resolve_managers", unexpected)
    monkeypatch.setattr(units, "_run_systemctl", unexpected)
    seen = []
    monkeypatch.setattr(compact, "build_copy", lambda *args: seen.append(args) or {"copy": True})
    source, target = tmp_path / "source", tmp_path / "target"
    assert compact.run(Namespace(copy=str(source), output=str(target)), {}) == {"copy": True}
    assert seen == [(source, target, {})]
