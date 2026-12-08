"""Tailscale joins the existing minute check: Windows edges faked, real snapshot, repair and episode machinery."""
from copy import deepcopy
import json
import subprocess
from types import SimpleNamespace

import pytest

import oc_engine as engine


T = 1_800_000_000.0
M = engine.MINUTE


def config():
    return {
        "TCP": {port: {"HTTPS": True} for port in engine.TAILSCALE_SERVE},
        "Web": {f"{engine.TAILSCALE_HOST}:{port}": {
            "Handlers": {"/": {"Proxy": f"http://127.0.0.1:{target}"}}}
            for port, target in engine.TAILSCALE_SERVE.items()},
    }


@pytest.fixture
def windows(monkeypatch):
    w = SimpleNamespace(service="Running", backend="Running", health=[], online=True, config=config(),
                        http={}, failures={}, calls=[], sleeps=[], repairs=[])

    def command(argv, **kwargs):
        w.calls.append((argv, kwargs))
        if argv[0] == engine.WINDOWS_POWERSHELL:
            if "Restart-Service" in argv[-1]:
                w.repairs.append(argv)
                key, text = "restart", ""
            else:
                key, text = "service", w.service
        elif argv[:3] == [engine.TAILSCALE, "serve", "status"]:
            key, text = "config", json.dumps(w.config)
        elif argv[:2] == [engine.TAILSCALE, "status"]:
            key, text = "status", json.dumps({
                "BackendState": w.backend, "Health": w.health, "Self": {"Online": w.online},
                "AuthURL": "secret authentication URL", "Peer": {"key": "private peer inventory"},
            })
        elif argv[:2] == [engine.TAILSCALE, "serve"]:
            w.repairs.append(argv)
            key, text = "serve", ""
        else:
            assert argv[0] == engine.WINDOWS_CURL
            key = argv[-1]
            text = str(w.http.get(key, 200))
        failed = w.failures.get(key)
        return {"code": 1 if failed else 0, "text": text, "error": failed}

    monkeypatch.setattr(engine, "_tailscale_command", command)
    monkeypatch.setattr(engine.time, "sleep", w.sleeps.append)
    w.read = engine.tailscale_read
    return w


def test_one_snapshot_checks_windows_state_and_all_three_real_https_bodies(windows):
    seen = windows.read()
    assert seen["ok"] and seen["missing"] == [] and all(row["ok"] for row in seen["urls"].values())
    assert len(windows.calls) == 7
    calls = [argv for argv, _ in windows.calls if argv[0] == engine.WINDOWS_CURL]
    assert len(calls) == 4
    assert {argv[-1] for argv in calls} == {
        f"https://{engine.TAILSCALE_HOST}/m",
        *(f"https://{engine.TAILSCALE_HOST}:{port}/" for port in ("8501", "8505")),
        "http://127.0.0.1:9911/m",
    }
    assert all("--max-time" in argv and argv[argv.index("--max-time") + 1] == "5" and
               "--output" in argv and "--head" not in argv and "--insecure" not in argv for argv in calls)
    assert "secret" not in json.dumps(seen) and "private peer" not in json.dumps(seen)


@pytest.mark.parametrize("attribute,value,words", [
    ("service", "Stopped", "Windows service Stopped"),
    ("backend", "Stopped", "BackendState Stopped"),
    ("health", ["control connection failed"], "health: control connection failed"),
    ("online", False, "desktop not online"),
])
def test_core_health_is_not_inferred_from_http_success(windows, attribute, value, words):
    setattr(windows, attribute, value)
    seen = windows.read()
    assert not seen["ok"] and words in seen["said"]
    assert all(row["ok"] for row in seen["urls"].values())


@pytest.mark.parametrize("port", ["443", "8501", "8505"])
def test_each_http_failure_is_independent_of_a_healthy_tailscale_service(windows, port):
    url = f"https://{engine.TAILSCALE_HOST}" + ("/m" if port == "443" else f":{port}/")
    windows.http[url] = 502
    seen = windows.read()
    assert seen["ok"] and not seen["urls"][port]["ok"]
    assert "HTTP 502" in seen["urls"][port]["said"]
    assert all(row["ok"] for key, row in seen["urls"].items() if key != port)
    assert seen["missing"] == []


def test_a_body_timeout_after_200_headers_is_a_failure_and_loopback_is_reported(windows):
    url = f"https://{engine.TAILSCALE_HOST}/m"
    windows.failures[url] = "TimeoutExpired"
    windows.http["http://127.0.0.1:9911/m"] = 503
    seen = windows.read()
    assert not seen["urls"]["443"]["ok"]
    assert "TimeoutExpired" in seen["urls"]["443"]["said"]
    assert "Windows loopback /m: HTTP 503" in seen["urls"]["443"]["said"]


@pytest.mark.parametrize("key", ["service", "status", "config"])
def test_unreadable_windows_facts_are_failures_not_clear_health_or_permission_to_reset(windows, key):
    windows.failures[key] = "TimeoutExpired"
    seen = windows.read()
    if key == "config":
        assert all(not row["ok"] for row in seen["urls"].values())
        assert "configuration unreadable" in seen["urls"]["443"]["said"]
        assert seen["missing"] == []
    else:
        assert not seen["ok"] and "unreadable" in seen["said"]
    engine.repair_tailscale(seen)
    assert windows.repairs == []


def test_missing_config_is_restored_but_a_different_existing_target_is_only_reported(windows, capsys):
    del windows.config["Web"][f"{engine.TAILSCALE_HOST}:8505"]
    windows.config["Web"][f"{engine.TAILSCALE_HOST}:8501"]["Handlers"]["/"]["Proxy"] = "http://127.0.0.1:9000"
    seen = windows.read()
    assert seen["missing"] == ["8505"]
    result = engine.repair_tailscale(seen)
    assert windows.repairs == [[engine.TAILSCALE, "serve", "--bg", "--yes", "--https=8505", "http://127.0.0.1:8505"]]
    assert windows.sleeps == [engine.TAILSCALE_PAUSE] * 2
    assert result["actions"][0]["outcome"] == "completed"
    log = capsys.readouterr().out
    assert '"outcome": "attempting"' in log and '"outcome": "completed"' in log and "repair readback" in log
    assert "secret" not in log


def test_a_healthy_system_never_pauses_or_repairs(windows):
    seen = windows.read()
    assert engine.repair_tailscale(seen) is seen
    assert windows.sleeps == [] and windows.repairs == []


def test_the_pause_recheck_can_clear_a_transient_without_a_reset(windows):
    windows.service = "Stopped"
    seen = windows.read()
    windows.service = "Running"
    result = engine.repair_tailscale(seen)
    assert result["ok"] and result["actions"] == []
    assert windows.sleeps == [engine.TAILSCALE_PAUSE] and windows.repairs == []


def test_a_confirmed_down_service_is_restarted_and_verified(windows, capsys):
    windows.service = "Stopped"
    result = engine.repair_tailscale(windows.read())
    assert len(windows.repairs) == 1 and "Restart-Service -Name Tailscale" in windows.repairs[0][-1]
    assert windows.sleeps == [engine.TAILSCALE_PAUSE] * 2
    assert result["actions"][0]["outcome"] == "completed"
    assert not result["ok"]                         # a command's exit code is not a successful health readback
    assert "repair readback" in capsys.readouterr().out


def test_failed_restart_is_logged_and_remains_unhealthy(windows, capsys):
    windows.service = "Stopped"
    windows.failures["restart"] = "exit 1"
    result = engine.repair_tailscale(windows.read())
    assert not result["ok"] and result["actions"][0]["outcome"] == "failed"
    assert '"error": "exit 1"' in capsys.readouterr().out


def test_health_warnings_or_upstream_app_errors_do_not_restart_any_service(windows):
    windows.backend = "Stopped"
    windows.health = ["network unavailable"]
    windows.http[f"https://{engine.TAILSCALE_HOST}/m"] = 502
    result = engine.repair_tailscale(windows.read())
    assert not result["ok"] and not result["urls"]["443"]["ok"] and windows.repairs == []


def test_dry_run_does_not_pause_or_repair_even_a_down_service_and_missing_config(windows):
    windows.service = "Stopped"
    windows.config = {}
    seen = windows.read()
    calls = len(windows.calls)
    result = engine.repair_tailscale(seen, dry_run=True)
    assert "dry run" in result["said"]
    assert len(windows.calls) == calls and windows.sleeps == [] and windows.repairs == []


def test_command_has_a_real_timeout_and_supplies_system_timer_interop(monkeypatch, tmp_path):
    interop = tmp_path / "interop"
    interop.touch()
    monkeypatch.setenv("WSL_INTEROP", str(interop))
    called = []
    monkeypatch.setattr(engine.subprocess, "run", lambda argv, **kwargs:
                        called.append((argv, kwargs)) or subprocess.CompletedProcess(argv, 0, "Running\r\n", ""))
    assert engine._tailscale_command(["fake.exe"], timeout=7)["text"] == "Running"
    assert called[0][1]["timeout"] == 7 and called[0][1]["env"]["WSL_INTEROP"] == str(interop)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("fake.exe", 7)
    monkeypatch.setattr(engine.subprocess, "run", timeout)
    assert engine._tailscale_command(["fake.exe"], timeout=7) == {
        "code": None, "text": "", "error": "TimeoutExpired"}


def test_four_rows_share_one_read_and_a_dashboard_failure_cannot_hide_an_app_outage(windows, monkeypatch):
    jobs = tuple(job for job in engine.JOBS if job.answers == "tailscale")
    assert {job.unit for job in jobs} == {"tailscale", "tailscale-443", "tailscale-8501", "tailscale-8505"}
    monkeypatch.setattr(engine, "JOBS", jobs)
    windows.http[f"https://{engine.TAILSCALE_HOST}:8501/"] = 502
    readings = engine.job_readings()
    assert len(windows.calls) == 7
    assert all(row["answer"] is readings["tailscale"]["answer"] for row in readings.values())
    first = engine.judge_jobs(T, readings, None, {})
    memory = {unit: engine.advance(T, verdict, {})[0] for unit, verdict in first.items()}
    down = engine.judge_jobs(T + 5 * M, readings, None, memory)
    assert down["tailscale-8501"]["kind"] == "down" and down["tailscale-443"]["state"] == "ok"
    memory = {unit: engine.advance(T + 5 * M, verdict, memory[unit])[0] for unit, verdict in down.items()}
    windows.http[f"https://{engine.TAILSCALE_HOST}/m"] = 502
    readings = engine.job_readings()
    first_app = engine.judge_jobs(T + 6 * M, readings, None, memory)
    memory = {unit: engine.advance(T + 6 * M, verdict, memory[unit])[0] for unit, verdict in first_app.items()}
    later = engine.judge_jobs(T + 11 * M, readings, None, memory)
    assert later["tailscale-443"]["kind"] == "down"
    text = engine.job_alarm_text(jobs[1], {"kind": "down", "since": T, "facts": later["tailscale-443"]["facts"]}, T + M)
    assert "https://mgr.example-app.test/m without Tailscale" in text


def test_a_combined_tailscale_outage_keeps_the_backup_address_inside_the_notice_cap():
    from oc_steer import MANAGER_CAP
    owed = [(f"tailscale-{port}", {"what": "alarm", "outage": {"kind": "down", "since": T}})
            for port in engine.TAILSCALE_SERVE]
    compact = engine._within_cap("long alarm text " * MANAGER_CAP, owed, T)
    assert len(compact) <= MANAGER_CAP and "https://mgr.example-app.test/m" in compact


@pytest.mark.parametrize("retired_episode", ["outage", "recovery"])
def test_removing_the_retired_row_clears_its_persisted_episode_without_touching_live_episodes(
        windows, monkeypatch, retired_episode):
    jobs = tuple(job for job in engine.JOBS if job.answers == "tailscale")
    monkeypatch.setattr(engine, "JOBS", jobs)
    monkeypatch.setattr(engine, "unit_state", lambda *args, **kwargs: {
        "installed": True, "enabled": "enabled", "active": "active", "since": T - 3600})
    monkeypatch.setattr(engine, "keeper_reading", lambda **kwargs: {"at": T + 6 * M - 30, "pass": 1, "errors": {}})
    monkeypatch.setattr(engine, "_halt", lambda: None)
    monkeypatch.setattr(engine, "send", lambda *args, **kwargs: pytest.fail("no new alarm or ghost recovery is owed"))
    windows.http[f"https://{engine.TAILSCALE_HOST}:8501/"] = 502
    readings = engine.job_readings()
    first = engine.judge_jobs(T, readings, None, {})
    memory = {unit: engine.advance(T, verdict, {})[0] for unit, verdict in first.items()}
    down = engine.judge_jobs(T + 5 * M, readings, None, memory)
    memory = {unit: engine.advance(T + 5 * M, verdict, memory[unit])[0] for unit, verdict in down.items()}
    live = memory["tailscale-8501"]
    engine._settle(live, {"what": "alarm", "outage": live["outage"]},
                   {"outcome": "delivered", "to": "fake primary", "code": 0}, T + 5 * M)
    original_alarm = deepcopy(live["outage"])
    old = {"kind": "down", "since": T - 20 * M,
           "facts": {"answer": "retired 8503 returned HTTP 502"}, "told": {"at": T - 14 * M}}
    memory["tailscale-8503"] = {"state": "down", retired_episode: old, "last_alarm": old}
    engine.remember({"jobs": memory})
    assert "tailscale-8503" in engine.recall()["jobs"]

    result = engine.check(T + 6 * M)
    saved = engine.recall()
    assert set(result["jobs"]) == set(memory) - {"tailscale-8503"}
    assert "8503" not in json.dumps(saved)
    assert saved["jobs"]["tailscale-8501"]["outage"] == original_alarm
    assert result["jobs_told"] == []
    assert saved["jobs"]["tailscale"]["state"] == saved["jobs"]["tailscale-443"]["state"] == \
        saved["jobs"]["tailscale-8505"]["state"] == "ok"


def test_check_uses_existing_alarm_delivery_and_recovery_and_halt_does_not_heal(windows, monkeypatch):
    jobs = tuple(job for job in engine.JOBS if job.answers == "tailscale")
    monkeypatch.setattr(engine, "JOBS", jobs)
    monkeypatch.setattr(engine, "unit_state", lambda *args, **kwargs: {
        "installed": True, "enabled": "enabled", "active": "active", "since": T - 3600})
    now = [T]
    monkeypatch.setattr(engine, "keeper_reading", lambda **kwargs: {"at": now[0] - 30, "pass": 1, "errors": {}})
    halt = [None]
    monkeypatch.setattr(engine, "_halt", lambda: halt[0])
    sent = []
    monkeypatch.setattr(engine, "send", lambda text, **kwargs:
                        sent.append(text) or {"outcome": "delivered", "code": 0, "to": "fake primary"})
    windows.http[f"https://{engine.TAILSCALE_HOST}/m"] = 502
    assert engine.check(T)["jobs"]["tailscale-443"] == "watching"
    now[0] = T + 5 * M
    assert engine.check(now[0])["jobs_told"] == [("tailscale-443", "alarm")]
    now[0] += M
    assert engine.check(now[0])["jobs_told"] == [] and len(sent) == 1
    windows.http.clear()
    now[0] += M
    assert engine.check(now[0])["jobs_told"] == [("tailscale-443", "recovery")] and len(sent) == 2
    assert engine.check(now[0])["jobs_told"] == []
    windows.service = "Stopped"
    halt[0] = "a standing tripwire halt"
    sleeps = len(windows.sleeps)
    result = engine.check(now[0] + M)
    assert result["jobs"]["tailscale"] == "halted"
    assert len(windows.sleeps) == sleeps and windows.repairs == []


@pytest.mark.parametrize("bad", [{"TCP": []}, {"Web": []}, {"TCP": {"443": []}, "Web": {"x": []}}])
def test_malformed_serve_fields_do_not_crash_the_check(windows, bad):
    windows.config = deepcopy(bad)
    seen = windows.read()
    assert not all(row["ok"] for row in seen["urls"].values())
