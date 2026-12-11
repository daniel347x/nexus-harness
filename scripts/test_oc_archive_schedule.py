"""Fixture tests for the daily timer. No live archive writes or Manager sends."""
import asyncio
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import tempfile
import time

import pytest

import oc_archive_daily as daily
import oc_archive_schedule as schedule
import oc_archive_sealed as sealed
import oc_common
import oc_inbox_agent
import oc_managers
import oc_steer
from test_oc_archive_sealed import run as seal_fixture_run, wf as seal_fixture  # noqa: F401
SIZE_CHILD_LAUNCH = schedule.start_size_check


@pytest.fixture(autouse=True)
def isolated_size_child(monkeypatch):
    """No existing archive fixture may start a live size child or deliver a real alert."""
    monkeypatch.setattr(schedule, "start_size_check", lambda folder: None)


def clock(day=23, hour=19):
    return datetime(2026, 11, day, hour, 0, 1, tzinfo=timezone.utc)


def batch(**fields):
    return {"apply": True, "programs": [], "archives": [], **fields}


def fixture_receipt(folder, **fields):
    receipt = folder / "archive receipt folder" / "daily-20261123T190001Z.json"
    receipt.parent.mkdir()
    receipt.write_text(json.dumps(batch(**fields)))
    return receipt


class FakeSudo:
    """subprocess.run for the installer: `sudo -n tee PATH` writes PATH, every call is recorded, nothing runs."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if argv[:3] == ["sudo", "-n", "tee"]:
            Path(argv[3]).write_text(kw["input"], encoding="utf-8")
        return type("Done", (), {"returncode": 0, "stdout": "", "stderr": ""})()


def test_installer_writes_system_units_through_sudo_and_never_resets_slot_on_reinstall(tmp_path, monkeypatch):
    fake = FakeSudo()
    monkeypatch.setattr(schedule.subprocess, "run", fake)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    state, units = tmp_path / "schedule", tmp_path / "etc-systemd-system"
    units.mkdir()
    assert schedule.install(state, units, clock(22, 20), user="dan", home="/home/dan") == 0
    installed = {f.name: (f.read_text(), f.stat().st_mtime_ns) for f in units.iterdir()}
    initial = schedule.read_json(state / "slot.json")
    first = list(fake.calls)
    assert schedule.install(state, units, clock(25), user="dan", home="/home/dan") == 0
    assert {f.name: (f.read_text(), f.stat().st_mtime_ns) for f in units.iterdir()} == installed
    assert schedule.read_json(state / "slot.json") == initial == {"next_due": "2026-11-23"}
    service = installed["oc-archive-daily.service"][0]
    canonical = schedule.stable_entry("scripts/oc.sh", origin=schedule.__file__)
    assert f'ExecStart=/bin/bash "{canonical}" archive_schedule --apply\n' in service
    assert "/var/lib/opencode-companion/runtime" not in service
    assert "User=dan\n" in service and "Group=dan\n" in service and "Environment=HOME=/home/dan\n" in service
    assert "Type=exec\n" in service and "ExitType=cgroup\n" in service and "RuntimeMaxSec=" in service
    assert "@" not in service.replace("@beacon", "") and "PrivateTmp=" not in service and "Restart=" not in service
    timer = installed["oc-archive-daily.timer"][0]
    assert [line for line in timer.splitlines() if line.startswith("On")] == [
        f"OnCalendar=*-*-* {schedule.SLOT_UTC:%H:%M:%S} UTC"]
    assert "Persistent=false\n" in timer and "WantedBy=timers.target\n" in timer
    tees = [argv for argv in first if argv[:3] == ["sudo", "-n", "tee"]]
    assert sorted(argv[3] for argv in tees) == sorted(str(units / name) for name in installed)
    enable = [["sudo", "-n", "systemctl", "daemon-reload"],
              ["sudo", "-n", "systemctl", "enable", "--now", "oc-archive-daily.timer"]]
    assert [argv for argv in first if "systemctl" in argv and "list-timers" not in argv] == enable
    second = fake.calls[len(first):]
    assert not [argv for argv in second if "tee" in argv or "chmod" in argv]  # unchanged text is never rewritten
    assert [argv for argv in second if "systemctl" in argv and "list-timers" not in argv] == enable
    assert not any("--user" in argv for argv in fake.calls)


def test_render_units_from_a_snapshot_names_the_canonical_stable_entry(tmp_path, monkeypatch):
    commit = "c" * 40
    checkout = tmp_path / "canonical"
    (checkout / "scripts").mkdir(parents=True)
    snap = tmp_path / "runtime" / "opencode-companion" / commit
    (snap / "scripts").mkdir(parents=True)
    (snap / ".published-source.json").write_text(json.dumps({
        "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
        "commit": commit, "tree": "d" * 40, "root": str(snap), "checkout": str(checkout)}), encoding="utf-8")
    origin = str(snap / "scripts" / "oc_archive_schedule.py")
    monkeypatch.setattr(schedule, "__file__", origin)
    monkeypatch.setattr(schedule, "LAUNCHER", schedule.stable_entry("scripts/oc.sh", origin=origin))
    rendered = schedule.render_units("dan", "/home/dan")
    service = rendered[f"{schedule.UNIT}.service"]
    assert f'ExecStart=/bin/bash "{checkout}/scripts/oc.sh" archive_schedule --apply' in service
    assert str(snap) not in service and "/var/lib/opencode-companion/runtime" not in service


def test_installer_disables_an_old_user_timer_and_refuses_root(tmp_path, monkeypatch):
    fake = FakeSudo()
    monkeypatch.setattr(schedule.subprocess, "run", fake)
    old = tmp_path / "config" / "systemd" / "user" / "oc-archive-daily.timer"
    old.parent.mkdir(parents=True)
    old.write_text("[Timer]\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    units = tmp_path / "units"
    units.mkdir()
    assert schedule.install(tmp_path / "schedule", units, clock(), user="dan", home="/home/dan") == 0
    assert ["systemctl", "--user", "disable", "--now", "oc-archive-daily.timer"] in fake.calls
    assert old.exists()  # disabled, never deleted
    monkeypatch.setattr(schedule.os, "geteuid", lambda: 0)
    with pytest.raises(RuntimeError, match="not as root"):
        schedule.install(tmp_path / "schedule", units, clock())


def test_a_refused_sudo_stops_the_install_with_its_reason(tmp_path, monkeypatch):
    def refused(argv, **kw):
        return type("Done", (), {"returncode": 1, "stdout": "", "stderr": "sudo: a password is required"})()

    monkeypatch.setattr(schedule.subprocess, "run", refused)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    (tmp_path / "units").mkdir()
    with pytest.raises(RuntimeError, match="a password is required"):
        schedule.install(tmp_path / "schedule", tmp_path / "units", clock(), user="dan", home="/home/dan")


def test_clean_run_is_silent_even_with_normal_age_holds(tmp_path, monkeypatch):
    receipt = fixture_receipt(tmp_path,
                              quick_seals=[{"program": "[ap:QUIET1]", "outcome": "held", "hold_kind": "age"}],
                              sealed_programs=[{"outcome": "archived", "file": "E:\\library\\sealed.json"}],
                              archive_states={"sealed.json": "dormant"})
    runs = []
    monkeypatch.setattr(schedule, "run_archive", lambda *, apply: (runs.append(apply) or 0, receipt, ""))
    monkeypatch.setattr(schedule.subprocess, "run", lambda *a, **kw: pytest.fail("clean run sent a notice"))
    folder = tmp_path / "schedule"
    assert schedule.scheduled_run(folder, clock(hour=6)) == 0  # resume after yesterday's slot
    assert schedule.scheduled_run(folder, clock()) == 0
    assert schedule.scheduled_run(folder, clock(hour=22)) == 0
    assert runs == [True] and not (folder / "notices").exists()


def test_missed_and_interrupted_slots_are_reported_without_replaying(tmp_path, monkeypatch):
    receipt = fixture_receipt(tmp_path)
    folder = tmp_path / "schedule"
    schedule.write_json(folder / "slot.json", {"next_due": "2026-11-21", "running": "2026-11-20"})
    runs, notices = [], []
    monkeypatch.setattr(schedule, "run_archive", lambda *, apply: (runs.append(apply) or 0, receipt, ""))
    monkeypatch.setattr(schedule.subprocess, "run", lambda argv, **kw: notices.append(argv))
    assert schedule.scheduled_run(folder, clock()) == 0
    assert runs == [True] and len(notices) == 1
    record = schedule.read_json(schedule.notice_path(folder, clock().date()))
    assert "2026-11-20 UTC ended without a recorded result" in record["issues"][0]
    assert "2026-11-21 through 2026-11-22 UTC" in record["issues"][1]
    assert schedule.read_json(folder / "slot.json") == {"next_due": "2026-11-24"}


def test_failure_of_exact_archive_child_is_retained_and_shown_at_manager_start(tmp_path, monkeypatch, capsys):
    launcher = tmp_path / "launcher fixture.sh"
    launched = tmp_path / "calls"
    launcher.write_text('printf "%s\\n" "$*" >> "$ARCHIVE_FIXTURE_CALLS"\n'
                        'if [ "$1" = archive_daily ]; then\n'
                        '  echo "archive_daily: Workflowy daemon is unreachable" >&2\n'
                        '  exit 23\n'
                        'fi\n'
                        'exit 1\n')  # no duty recipient for the notice
    monkeypatch.setenv("ARCHIVE_FIXTURE_CALLS", str(launched))
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(tmp_path / "cuts.jsonl"))
    monkeypatch.setattr(schedule, "LAUNCHER", launcher)
    folder = schedule.schedule_dir()
    assert schedule.scheduled_run(folder, clock()) == 23
    assert schedule.scheduled_run(folder, clock(hour=21)) == 0
    recorded = launched.read_text().splitlines()
    assert len(recorded) == 2
    prefix = "archive_daily --apply --sweep-apply --json --receipt-file "
    assert recorded[0].startswith(prefix) and recorded[0][len(prefix):].endswith("/receipt.json")
    assert recorded[1] == "archive_schedule --deliver 2026-11-23"
    notice = schedule.notice_path(folder, clock().date())
    assert schedule.pending(notice)
    capsys.readouterr()
    assert schedule.main(["--pending"]) == 0
    text = capsys.readouterr().out
    assert "Workflowy daemon is unreachable" in text and "journalctl -u oc-archive-daily.service" in text
    assert schedule.main(["--ack", "2026-11-23"]) == 0
    assert schedule.main(["--pending"]) == 0
    assert not capsys.readouterr().out and notice.is_file()


def test_partial_batch_alerts_once_with_holds_failures_and_seal_warnings(tmp_path, monkeypatch):
    receipt = fixture_receipt(
        tmp_path,
        programs=[{"program": "[ap:HOLD01]", "outcome": "held", "holds": ["ConductorState does not parse"]},
                  {"program": "[ap:PART01]", "outcome": "cut", "moved": 1, "planned": 2},
                  {"program": "[ap:READ01]", "outcome": "error", "error": "root read failed"}],
        archives=[{"outcome": "refresh_failed", "error": "cache unavailable"},
                  {"dock": "[ap:EXPORT]", "outcome": "export_failed", "why": "write failed"}],
        quick_seals=[{"program": "[ap:SEAL01]", "outcome": "sealed", "seal_reply": {
            "warnings": ["Development artifact cleanup has failures"], "notes": ["no development artifacts list"]}},
                     {"program": "[ap:QUIET1]", "outcome": "held", "hold_kind": "age", "why": "too young"},
                     {"program": "[ap:KEEP01]", "outcome": "held", "why": "explicit Keep mark"}],
        sealed_programs=[{"program": "[ap:DELETE]", "outcome": "exported_not_deleted", "why": "delete not confirmed"}],
        archive_states={"_error": "archive catalog unavailable"},
    )
    attempts = []
    import oc_receipt
    launcher = tmp_path / "launcher.sh"
    v2_fixture = tmp_path / "v2-receipt-fixture.json"
    oc_receipt.write_receipt_file(v2_fixture, oc_receipt.build_receipt("ok", report={"path": str(receipt)}))
    launcher.write_text(
        'test "$#" -eq 6 || exit 2\n'
        'test "$1 $2 $3 $4 $5" = "archive_daily --apply --sweep-apply --json --receipt-file" || exit 2\n'
        'test -n "$6" || exit 2\n'
        'cp "$FIXTURE_V2_RECEIPT" "$6"\n'
        'printf "📦 Finished the fixture batch · report %s\\n" "$FIXTURE_RECEIPT"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("FIXTURE_V2_RECEIPT", str(v2_fixture))
    monkeypatch.setenv("FIXTURE_RECEIPT", str(receipt))
    monkeypatch.setattr(schedule, "LAUNCHER", launcher)
    monkeypatch.setattr(schedule.subprocess, "run", lambda argv, **kw: attempts.append(argv))
    folder = tmp_path / "schedule"
    assert schedule.scheduled_run(folder, clock()) == 0
    path, = (folder / "notices").glob("*.json")
    record = schedule.read_json(path)
    issues = "\n".join(record["issues"])
    for text in ("does not parse", "cut 1 of 2", "root read failed", "cache unavailable", "write failed",
                 "cleanup has failures", "explicit Keep mark", "delete not confirmed", "archive catalog unavailable"):
        assert text in issues
    assert "too young" not in issues and "no development artifacts list" not in issues
    assert len(attempts) == 1
    text = schedule.notice_text(record, path)
    assert str(receipt) in text and str(path) in text and len(text) < oc_steer.ARCHIVE_CAP  # never cropped below it ([ap:32YZXP])


def test_preview_does_not_claim_a_slot_or_notify(tmp_path, monkeypatch):
    launcher = tmp_path / "launcher.sh"
    launcher.write_text(
        'test "$#" -eq 4 && test "$1 $2 $3" = "archive_daily --json --receipt-file" && test -n "$4"\n'
    )
    monkeypatch.setattr(schedule, "LAUNCHER", launcher)
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(tmp_path / "cuts.jsonl"))
    assert schedule.main([]) == 0
    assert not schedule.schedule_dir().exists()


def test_the_scheduled_apply_runs_the_sweep_applying_and_a_preview_never_does(tmp_path, monkeypatch):
    """MasterSpec §11.6 (Unit S): the timer's slot runs archive_daily with --apply AND an explicit --sweep-apply, so
    the installed daily's sweep freezes what no gate holds; the preview stays a bare archive_daily dry run, and
    archive_daily's own --apply still never implies the sweep (its flags are untouched)."""
    launcher, calls = tmp_path / "launcher.sh", tmp_path / "calls"
    launcher.write_text('printf "%s\\n" "$*" >> "$SCHEDULE_FIXTURE_CALLS"\n', encoding="utf-8")
    monkeypatch.setenv("SCHEDULE_FIXTURE_CALLS", str(calls))
    monkeypatch.setattr(schedule, "LAUNCHER", launcher)
    assert schedule.run_archive(apply=True) == (0, None, "")
    assert schedule.run_archive(apply=False) == (0, None, "")
    recorded = calls.read_text().splitlines()
    assert len(recorded) == 2
    apply_prefix = "archive_daily --apply --sweep-apply --json --receipt-file "
    preview_prefix = "archive_daily --json --receipt-file "
    assert recorded[0].startswith(apply_prefix) and recorded[0][len(apply_prefix):].endswith("/receipt.json")
    assert recorded[1].startswith(preview_prefix) and recorded[1][len(preview_prefix):].endswith("/receipt.json")
    # archive_daily takes the wired command whole under its own lock: both switches reach its run, and --apply alone
    # still leaves the sweep a dry run.
    seen = []

    async def fake_daily(args):
        seen.append((args.apply, args.sweep_apply))
        return 0
    monkeypatch.setattr(daily, "daily", fake_daily)
    monkeypatch.setattr(daily.tempfile, "gettempdir", lambda: str(tmp_path))
    assert daily.main(["--apply", "--sweep-apply"]) == 0 and daily.main(["--apply"]) == 0
    assert seen == [(True, True), (True, False)]


@pytest.mark.parametrize("route", ["online", "inbox", "offline primary", "no Manager"])
def test_notice_uses_existing_manager_transport_or_stays_pending(tmp_path, monkeypatch, route):
    path = schedule.notice_path(tmp_path, clock().date())
    schedule.write_json(path, {"day": "2026-11-23", "receipt": None, "issues": ["Test: daemon unreachable."]})
    calls, manager = [], "ses_primary"
    convs = {manager: {"id": manager, "numbers": ["320"], "backend": "opencode",
                       "title": "Manager-Session-320", "active_at": 1}}
    inbox = {"status": "covering", "session": "ses_inbox", "title": "Inbox fixture", "page": "[ap:INBOX1]"}

    async def directory(*, who, env):
        assert who == {"kind": "session", "label": "Daily archive"} and env == {}
        newest = (320, {"uuid": "primary-dock"}) if route == "online" else None
        return oc_managers.assemble(newest, [], convs, {"opencode": True}, who,
                                    notes=["Workflowy UNKNOWN (fixture outage)"] if newest is None else [],
                                    inbox=inbox if route == "inbox" else None)

    def send(sid, message, *, delivery, metadata):
        calls.append((sid, message))
        assert delivery == "steer" and "Daily archive writes:" in message and "Dan writes:" not in message
        return 200, {"id": "msg_fixture"}

    async def failed_workflowy_record(*a, **kwargs):
        raise RuntimeError("Workflowy record unavailable after admission")

    monkeypatch.setattr(oc_managers, "manager_state", directory)
    monkeypatch.setattr(oc_common, "load_config", lambda: {"manager_session": "319" if route == "no Manager" else "320"})
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: [{"id": sid, "title": sid} for sid in (manager, "ses_inbox")])
    monkeypatch.setattr(oc_steer, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_steer, "oc_prompt", send)
    monkeypatch.setattr(oc_steer, "confirm_prompt", lambda sid, mid: ("delivered", f"exact {mid}"))
    monkeypatch.setattr(oc_steer, "record_steer", failed_workflowy_record)
    monkeypatch.setattr(oc_inbox_agent, "STATE_DIR", tmp_path / "inbox")
    assert asyncio.run(schedule.deliver_notice(path)) == (1 if route == "no Manager" else 0)
    if route == "no Manager":
        assert calls == [] and schedule.pending(path)
    else:
        receipt = schedule.read_json(path.with_suffix(".admitted"))
        assert payload_recipient(calls) == receipt["conversation"] == ("ses_inbox" if route == "inbox" else manager)
        assert receipt["message_id"] == "msg_fixture"
        assert asyncio.run(schedule.deliver_notice(path)) == 0  # never send an admitted notice twice
        assert len(calls) == 1 and not schedule.pending(path)


def payload_recipient(calls):
    assert len(calls) == 1
    sid, message = calls[0]
    assert "Test: daemon unreachable." in message
    return sid


def test_contending_apply_uses_the_existing_cut_lock(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(daily, "daily", lambda _: pytest.fail("the lock holder already owns this cut"))
    with (tmp_path / "oc_archive_cut.lock").open("w") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        assert daily.main(["--apply"]) == 2
    assert "another archive run holds the lock; nothing done" in capsys.readouterr().err


def test_failed_root_discovery_is_evidence_not_a_silent_skip(seal_fixture, monkeypatch):
    async def list_roots(wf):
        return {"programs": [{"root": "[ap:FULL01]", "kind": "full", "archived": False},
                             {"root": "[ap:DOWN01]", "error": "transient", "detail": "connection lost"},
                             {"root": "[ap:GONE01]", "error": "unreadable"}]}

    async def read_root(wf, root):
        return {"error": "transient", "detail": "connection lost", "archived": None}

    monkeypatch.setattr(sealed.status, "unsealed", list_roots)
    monkeypatch.setattr(sealed.status, "read_root", read_root)
    failures = []
    assert asyncio.run(daily.discover(seal_fixture, failures)) == ["[ap:FULL01]"]
    assert [r["program"] for r in failures] == ["[ap:DOWN01]"]
    report = seal_fixture_run(seal_fixture, apply=False)
    assert report["quick_seals"][0]["outcome"] == "root_read_failed"


def test_only_a_known_young_clock_makes_an_age_hold(seal_fixture):
    root = seal_fixture.nodes["root"]
    root["modifiedAt"] = int(time.time()) - 86400
    age, = seal_fixture_run(seal_fixture)["quick_seals"]
    assert age["hold_kind"] == "age" and schedule.report_issues(batch(quick_seals=[age])) == []
    root["modifiedAt"] = root["createdAt"] = None
    unknown, = seal_fixture_run(seal_fixture)["quick_seals"]
    assert "hold_kind" not in unknown and "modification clock" in unknown["why"]
    assert "modification clock" in schedule.report_issues(batch(quick_seals=[unknown]))[0]


@pytest.mark.parametrize("route", ["online", "inbox"])
def test_a_long_notice_naming_every_program_reaches_the_manager_or_the_inbox_whole(tmp_path, monkeypatch, route):
    """Dan's ruling [ap:32YZXP]: every program that is not archiving reaches the Manager or the inbox by name,
    never cropped to the first few (the old 1,500-character cap would have refused this notice)."""
    issues = [f"Program {n} [ap:P{n:05}] · archived 0.0 MiB · remaining {n}.0 MiB · no keep list recorded · "
              f"Fix: its Conductor records keep_writable (This is a hint. It might not be correct.)" for n in range(60)]
    path = schedule.notice_path(tmp_path, clock().date())
    schedule.write_json(path, {"day": "2026-11-23", "receipt": None, "summary": "held 1770.0 MiB in 60 programs",
                               "issues": issues})
    calls, manager = [], "ses_primary"
    convs = {manager: {"id": manager, "numbers": ["320"], "backend": "opencode",
                       "title": "Manager-Session-320", "active_at": 1}}
    inbox = {"status": "covering", "session": "ses_inbox", "title": "Inbox fixture", "page": "[ap:INBOX1]"}

    async def directory(*, who, env):
        return oc_managers.assemble((320, {"uuid": "primary-dock"}), [], convs, {"opencode": True}, who,
                                    notes=[], inbox=inbox if route == "inbox" else None)

    def send(sid, message, *, delivery, metadata):
        calls.append((sid, message))
        return 200, {"id": "msg_fixture"}

    async def no_record(*a, **kwargs):
        return None

    monkeypatch.setattr(oc_managers, "manager_state", directory)
    monkeypatch.setattr(oc_common, "load_config", lambda: {"manager_session": "320"})
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: [{"id": sid, "title": sid} for sid in (manager, "ses_inbox")])
    monkeypatch.setattr(oc_steer, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_steer, "oc_prompt", send)
    monkeypatch.setattr(oc_steer, "confirm_prompt", lambda sid, mid: ("delivered", f"exact {mid}"))
    monkeypatch.setattr(oc_steer, "record_steer", no_record)
    monkeypatch.setattr(oc_inbox_agent, "STATE_DIR", tmp_path / "inbox")
    assert asyncio.run(schedule.deliver_notice(path)) == 0
    (sid, message), = calls
    assert sid == ("ses_inbox" if route == "inbox" else manager)
    assert all(f"[ap:P{n:05}]" in message for n in range(60)) and "more in the local notice" not in message
    assert len(message) > oc_steer.MANAGER_CAP and "[ap:G5MLJR]" in message and not schedule.pending(path)


@pytest.mark.parametrize("archive_code", [0, 23])
def test_failing_size_launch_leaves_archive_result_and_slot_unchanged(tmp_path, monkeypatch, archive_code, capsys):
    import oc_wfsize
    receipt = fixture_receipt(tmp_path)
    calls = []

    def fail(folder):
        calls.append("size")
        raise OSError("synthetic child launch failure")
    monkeypatch.setattr(schedule, "start_size_check", fail)
    monkeypatch.setattr(oc_wfsize, "state_dir", lambda: tmp_path / "size-state")
    monkeypatch.setattr(schedule, "run_archive",
                        lambda *, apply: (calls.append("archive") or archive_code, receipt, "fixture"))
    monkeypatch.setattr(schedule.subprocess, "run", lambda *a, **kw: calls.append("archive delivery"))
    folder = tmp_path / "schedule"
    assert schedule.scheduled_run(folder, clock()) == archive_code
    assert calls[:2] == ["size", "archive"]
    assert schedule.read_json(folder / "slot.json") == {"next_due": "2026-11-24"}
    size_notice = oc_wfsize.notice_path(folder, clock().date().isoformat())
    assert size_notice.is_file() and "synthetic child launch failure" in capsys.readouterr().err


def test_size_child_launch_does_not_wait_for_its_measurement_or_notice(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(schedule.subprocess, "Popen",
                        lambda command, **kwargs: calls.append((command, kwargs)) or "child")
    assert SIZE_CHILD_LAUNCH(tmp_path) == "child"
    command, options = calls[0]
    assert command == ["/bin/bash", str(schedule.LAUNCHER), "wfsize", "--scheduled", "--notice-folder", str(tmp_path)]
    assert options == {"stdin": schedule.subprocess.DEVNULL}
