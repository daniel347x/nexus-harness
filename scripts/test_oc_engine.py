"""The minute check watches each Library run on the Library's own timer, not as a daemon."""
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

import oc_engine as engine
from engine.desk import Desk
from engine.store import Store, StoreError


T = 1_800_000_000.0
M = engine.MINUTE
H = engine.HOUR
LIBRARY = "wsl-backup-library"
LIBRARY_TIMER = "wsl-backup-library.timer"


@pytest.fixture
def library(monkeypatch):
    """Real readers, checker, stored episodes and status; fake only systemd, keeper heartbeat and notice delivery."""
    job = next(job for job in engine.JOBS if job.unit == LIBRARY)
    units = {
        LIBRARY + ".service": {
            "LoadState": "loaded", "UnitFileState": "static", "ActiveState": "inactive", "SubState": "dead",
            "Result": "success", "NRestarts": "0",
        },
        LIBRARY_TIMER: {
            "LoadState": "loaded", "UnitFileState": "enabled", "ActiveState": "active", "SubState": "waiting",
            "ActiveEnterTimestamp": f"@{T - H}",
        },
        "oc-engine.service": {
            "LoadState": "loaded", "UnitFileState": "enabled", "ActiveState": "active",
            "ActiveEnterTimestamp": f"@{T - H}", "NRestarts": "0",
        },
        "oc-engine-check.timer": {
            "LoadState": "loaded", "UnitFileState": "enabled", "ActiveState": "active",
        },
        "oc-engine-daily.timer": {
            "LoadState": "loaded", "UnitFileState": "enabled", "ActiveState": "active",
        },
    }
    w = SimpleNamespace(job=job, units=units, journal=[], calls=[], sent=[], now=T)

    def run(argv, **kwargs):
        w.calls.append(argv)
        if argv[0] == "systemctl":
            assert argv[1] == "show" and argv[2] in units, f"Unexpected unit read: {argv}"
            output = "".join(f"{key}={value}\n" for key, value in units[argv[2]].items())
        else:
            assert argv[0] == "journalctl" and f"UNIT={LIBRARY}.service" in argv
            output = "".join(json.dumps({
                "__REALTIME_TIMESTAMP": str(int(at * 1e6)), "MESSAGE_ID": mid, "UNIT_RESULT": result,
            }) + "\n" for at, mid, result in w.journal)
        return subprocess.CompletedProcess(argv, 0, output, "")

    def send(text, **kwargs):
        w.sent.append(text)
        return {"outcome": "delivered", "to": "fake primary Manager", "code": 0}

    def look(now=T):
        w.now = now
        return engine.check(now)

    w.look = look
    monkeypatch.setattr(engine, "JOBS", (job,))
    monkeypatch.setattr(engine.subprocess, "run", run)
    monkeypatch.setattr(engine, "_halt", lambda: None)
    monkeypatch.setattr(engine, "keeper_reading", lambda **kwargs: {"at": w.now - 30, "pass": 1, "errors": {}})
    monkeypatch.setattr(engine, "send", send)
    monkeypatch.setattr(engine.time, "time", lambda: w.now)
    return w


def test_library_job_names_its_own_timer_and_daily_description_no_longer_claims_its_work():
    jobs = {job.unit: job for job in engine.JOBS}
    job = jobs[LIBRARY]
    assert job.every == engine.DAY and job.timer == LIBRARY_TIMER
    assert not job.user and not job.answers and not job.bookmark
    assert jobs["wsl-backup-daily"].what == "the daily base and local Git set, daily"


@pytest.mark.parametrize("last_good", [None, T - 20 * H])
def test_installed_idle_library_is_healthy_on_its_idle_timer(library, last_good):
    if last_good:
        library.journal.append((last_good, engine.SUCCEEDED[False], "success"))
        library.units[LIBRARY_TIMER]["ActiveEnterTimestamp"] = f"@{T - 2 * engine.DAY}"
    # Idle between daily runs, or before its newly active timer's first daily run, is normal.
    for minute in (0, 5, 60):
        assert library.look(T + minute * M)["jobs"][LIBRARY] == "ok"
    assert library.sent == []
    shown = [argv[2] for argv in library.calls if argv[0] == "systemctl"]
    assert LIBRARY_TIMER in shown
    assert any(f"UNIT={LIBRARY}.service" in argv for argv in library.calls)


def test_activating_library_has_no_continuous_service_or_restart_alarm(library):
    service = library.units[LIBRARY + ".service"]
    library.journal.append((T - 20 * H, engine.SUCCEEDED[False], "success"))
    service.update(ActiveState="activating", SubState="start", ExecMainStartTimestamp=f"@{T - H}")
    assert library.look()["jobs"][LIBRARY] == "ok"
    service["NRestarts"] = "1"
    assert library.look(T + 2 * H)["jobs"][LIBRARY] == "ok"
    assert library.sent == []


def test_failed_library_run_alarms_once_and_recovers_only_after_success_and_calm(library, capsys):
    library.journal[:] = [
        (T - engine.DAY, engine.SUCCEEDED[False], "success"), (T, engine.FAILED, "timeout")]
    library.units[LIBRARY + ".service"].update(ActiveState="failed", SubState="failed", Result="timeout")
    assert library.look()["jobs"][LIBRARY] == "watching"
    alarm = library.look(T + engine.FAILING_AFTER)
    assert alarm["jobs"][LIBRARY] == "failing" and alarm["jobs_told"] == [(LIBRARY, "alarm")]
    assert "BACKGROUND JOB FAILING: wsl-backup-library" in library.sent[0] and "timeout" in library.sent[0]
    assert library.look(T + 16 * M)["jobs_told"] == []
    # With no newer success, elapsed quiet time alone never recovers a failed daily run.
    assert library.look(T + 20 * M)["jobs"][LIBRARY] == "failing"
    engine.status(False)
    assert "wsl-backup-library: failing" in capsys.readouterr().out

    library.journal.append((T + 21 * M, engine.FAILED, "exit-code"))
    assert library.look(T + 21 * M)["jobs_told"] == []
    library.journal.append((T + 22 * M, engine.SUCCEEDED[False], "success"))
    library.units[LIBRARY + ".service"].update(ActiveState="inactive", SubState="dead", Result="success")
    assert library.look(T + 35 * M)["jobs"][LIBRARY] == "watching"
    assert len(library.sent) == 1
    back = library.look(T + 36 * M)
    assert back["jobs"][LIBRARY] == "ok" and back["jobs_told"] == [(LIBRARY, "recovery")]
    assert "BACKGROUND JOB BACK: wsl-backup-library" in library.sent[1]
    assert "its last good run" in library.sent[1]
    assert library.look(T + 37 * M)["jobs_told"] == [] and len(library.sent) == 2


@pytest.mark.parametrize("result", ["success", "timeout"])
def test_library_uses_unit_last_result_when_the_journal_is_empty(library, result):
    library.units[LIBRARY + ".service"].update(
        Result=result, ExecMainExitTimestamp=f"@{T - 16 * M}", ExecMainStatus="0" if result == "success" else "1")
    assert library.look()["jobs"][LIBRARY] == ("ok" if result == "success" else "failing")


@pytest.mark.parametrize("missing", [LIBRARY + ".service", LIBRARY_TIMER])
def test_missing_library_or_its_timer_raises_uninstalled_and_recovers_when_installed(library, missing):
    installed = library.units[missing].copy()
    library.units[missing] = {"LoadState": "not-found", "ActiveState": "inactive"}
    for minute in range(5):
        assert library.look(T + minute * M)["jobs"][LIBRARY] == "watching"
        assert library.sent == []
    alarm = library.look(T + 5 * M)
    assert alarm["jobs"][LIBRARY] == "uninstalled" and alarm["jobs_told"] == [(LIBRARY, "alarm")]
    assert "BACKGROUND JOB UNINSTALLED: wsl-backup-library" in library.sent[0]
    assert f"{missing}, LoadState=not-found" in library.sent[0]
    assert library.look(T + 6 * M)["jobs_told"] == []
    library.units[missing] = installed
    back = library.look(T + 7 * M)
    assert back["jobs"][LIBRARY] == "ok" and back["jobs_told"] == [(LIBRARY, "recovery")]
    assert "timer active since" in library.sent[1]


@pytest.mark.parametrize("failed", [False, True])
def test_disabled_library_timer_is_quiet_even_with_an_old_failed_library_run(library, failed):
    library.units[LIBRARY_TIMER].update(ActiveState="inactive", UnitFileState="disabled")
    if failed:
        library.journal.append((T - H, engine.FAILED, "timeout"))
        library.units[LIBRARY + ".service"].update(
            ActiveState="failed", Result="timeout", ExecMainExitTimestamp=f"@{T - H}", ExecMainStatus="1")
    for minute in (0, 5, 120):
        assert library.look(T + minute * M)["jobs"][LIBRARY] == "off"
    assert library.sent == []
    assert not any(argv[0] == "journalctl" for argv in library.calls)


def test_disabling_library_timer_holds_an_existing_outage_without_false_recovery(library):
    library.journal.append((T - H, engine.FAILED, "timeout"))
    assert library.look()["jobs_told"] == [(LIBRARY, "alarm")]
    library.units[LIBRARY_TIMER].update(ActiveState="inactive", UnitFileState="disabled")
    assert library.look(T + M)["jobs"][LIBRARY] == "off"
    assert library.look(T + H)["jobs_told"] == [] and len(library.sent) == 1
    assert engine.recall()["jobs"][LIBRARY]["outage"] is not None


def test_enabled_but_stopped_library_timer_is_not_a_library_daemon_failure(library):
    library.units[LIBRARY_TIMER]["ActiveState"] = "inactive"
    assert library.look()["jobs"][LIBRARY] == "watching"
    assert library.look(T + 5 * M)["jobs"][LIBRARY] == "stopped"
    assert "its timer is enabled but not running" in library.sent[0]


def test_library_retains_the_existing_daily_lateness_rule(library):
    library.journal.append((T, engine.SUCCEEDED[False], "success"))
    assert library.look()["jobs"][LIBRARY] == "ok"
    assert library.look(T + engine._late(library.job))["jobs"][LIBRARY] == "ok"
    assert library.look(T + engine._late(library.job) + M)["jobs"][LIBRARY] == "late"
    assert "BACKGROUND JOB LATE: wsl-backup-library" in library.sent[0]


# ------------------------------------------------------------------ Desk health (WO-7)

def _wo7_live_store(path, *, sweep=None, archive=None):
    """A private live Desk store with the counters the health reading inspects."""
    at = int(T * 1000)
    desk = Desk.open(path)
    try:
        with desk.store.write("desk") as tx:
            tx.execute("INSERT INTO desk_counters VALUES ('cutover_state',1,'live',?)"
                       " ON CONFLICT(key) DO UPDATE SET value=1, text_value='live',"
                       " updated_at_ms=excluded.updated_at_ms", (at,))
            if sweep is not None:
                tx.execute("INSERT INTO desk_counters VALUES ('sweep_heartbeat',?,NULL,?)"
                           " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                           " updated_at_ms=excluded.updated_at_ms", (int(sweep), at))
            if archive is not None:
                tx.execute("INSERT INTO desk_counters VALUES ('archive_commit',0,?,?)"
                           " ON CONFLICT(key) DO UPDATE SET text_value=excluded.text_value,"
                           " updated_at_ms=excluded.updated_at_ms", (archive, at))
    finally:
        desk.close()


def test_wo7_desk_health_store_fail_closed_and_pre_cutover_off(tmp_path, monkeypatch):
    res = engine.desk_health_reading(cfg={"engine_store_path": str(tmp_path / "missing.sqlite3")})
    assert "off" in res

    pre = tmp_path / "pre-d1.sqlite3"
    Store.open(pre).close()
    res = engine.desk_health_reading(cfg={"engine_store_path": str(pre)})
    assert "off" in res

    live = tmp_path / "live-desk.sqlite3"
    _wo7_live_store(live)

    def malformed(path=None):
        raise StoreError("database disk image is malformed")

    with monkeypatch.context() as patch:
        patch.setattr(Desk, "reader", malformed)
        res = engine.desk_health_reading(cfg={"engine_store_path": str(live)})
    assert res["ok"] is False and "off" not in res

    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not sqlite")
    res = engine.desk_health_reading(cfg={"engine_store_path": str(corrupt)})
    assert res["ok"] is False and "off" not in res


def test_wo7_desk_health_git_errors_and_missing_nexus_data_fail_closed(tmp_path, monkeypatch):
    live = tmp_path / "live-git.sqlite3"
    _wo7_live_store(live, sweep=T, archive="deadbeef")

    res = engine.desk_health_reading(
        cfg={"engine_store_path": str(live), "nexus_data": str(tmp_path / "missing-repo")})
    assert res["ok"] is False
    assert "retired Git paths absent" not in res["said"]
    assert "retired Git path check" in res["said"]

    repo = tmp_path / "repo"
    repo.mkdir()
    cfg = {"engine_store_path": str(live), "nexus_data": str(repo)}
    outcomes = [
        subprocess.CompletedProcess(args=["git"], returncode=128, stdout="", stderr="fatal: Permission denied"),
        OSError("git missing"),
        subprocess.TimeoutExpired(cmd="git", timeout=5),
    ]
    for outcome in outcomes:
        def run(argv, **kwargs):
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        with monkeypatch.context() as patch:
            patch.setattr(engine.subprocess, "run", run)
            res = engine.desk_health_reading(cfg=cfg)
        assert res["ok"] is False
        assert "retired Git paths absent" not in res["said"]
        assert "retired Git path check" in res["said"]


# ---------------------------------------------------------------------------------------------- the installer

def test_the_installer_writes_the_desk_sweeps_units_and_starts_only_their_timer():
    assert engine.UNITS[-2:] == ("oc-desk-sweep.service", "oc-desk-sweep.timer")
    commands = engine.install_commands()
    assert [c[3] for c in commands if c[2] == "tee"][-2:] == ["/etc/systemd/system/oc-desk-sweep.service",
                                                              "/etc/systemd/system/oc-desk-sweep.timer"]
    assert commands[-1] == ["sudo", "-n", "systemctl", "enable", "--now", "oc-desk-sweep.timer"]
    assert not any("oc-desk-sweep.service" in c for c in commands if c[2] == "systemctl")   # only its timer runs it
    for name in engine.UNITS[-2:]:
        assert "@" not in engine.unit_text(name, user="dan", home="/home/dan")
