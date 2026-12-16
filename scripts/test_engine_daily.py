"""The engine's daily pass (`oc.sh engine daily`, scripts/oc_engine.py; Dan's words [ap:ZHTJD0]): once a day, one fresh
frontier-model seat, started through the Desk's launcher (memory.seats.start_seat), looks at the background jobs for
what a script gets wrong. It may fix documentation, never a script, and tells the inbox when something is really wrong.

Real here: the unit files and the installer's commands (systemd's own reading of the timer's calendar, where
systemd-analyze is installed), the run folder and its records beside the engine's store, the seat's system prompt as the
Desk's launcher composes it, the minute check's memory and the tripwire's halt reader. Faked only at the edge: the
launch itself and the previous seat's busy reading. No model is ever called: every path to one fails the test."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest
import seat_turn

import oc_engine
from memory.seats import start_seat as DESK_LAUNCHER   # the real one, before the fixture fences it off

T = 1_800_000_000.0          # 2027-01-15 08:00 UTC
DAY = oc_engine.DAY
RUN = "DP-20270115-080000"


def eid(n: int) -> str:
    return f"ses_{n:026x}"


@pytest.fixture
def no_model(monkeypatch, tmp_path):
    """Every way to a model or a message fails the test: oc_claude's start and status, the Desk's launcher, the steer
    and the engine check's send. No tripwire halt."""
    import oc_claude
    import oc_seat
    import oc_steer
    from memory import seats

    def refuse(*a, **k):
        pytest.fail("the daily pass reached a model or sent a message")
    for module, name in ((oc_claude, "start"), (seat_turn, "turn_end"), (oc_seat, "start_quick"), (seats, "start_seat"),
                         (oc_steer, "run_manager"), (oc_engine, "send")):
        monkeypatch.setattr(module, name, refuse)
    monkeypatch.setenv("OC_TRIPWIRE_STATE", str(tmp_path / "tripwire-state.json"))


class Launcher:
    """memory.seats.start_seat's place: composes the first message as it does (first_message(eid)), launches nothing."""

    def __init__(self):
        self.started = []

    def __call__(self, kind, run_dir, first_message, **settings):
        session = eid(len(self.started) + 1)
        self.started.append({"kind": kind, "folder": Path(run_dir), "text": first_message(session), **settings})
        return {"execution_id": session}


def record(run: str = RUN) -> dict:
    return json.loads((oc_engine.daily_dir() / run / "run.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------------------------- once a day

def test_the_daily_unit_runs_once_a_day_and_install_starts_its_timer_beside_the_minute_check():
    timer = oc_engine.unit_text("oc-engine-daily.timer")
    assert re.findall(r"^On\w+=.*$", timer, re.M) == ["OnCalendar=*-*-* 11:30:00 UTC"]   # one time a day, nothing else
    assert "Persistent=false" in timer and "WantedBy=timers.target" in timer             # never a catch-up run at boot
    if shutil.which("systemd-analyze"):                                                   # systemd's own reading
        shown = subprocess.run(["systemd-analyze", "calendar", "--iterations=3", "*-*-* 11:30:00 UTC"],
                               capture_output=True, text=True, timeout=30).stdout
        utc = re.findall(r"\(in UTC\): \w+ (\S+ \S+) UTC", shown)          # absent when the machine's zone is UTC
        local = re.findall(r"(?:Next elapse|Iter\. #\d+): \w+ (\S+ \S+)", shown)
        times = [datetime.strptime(at, "%Y-%m-%d %H:%M:%S") for at in (utc or local)]
        assert len(times) == 3 and {(b - a).total_seconds() for a, b in zip(times, times[1:])} == {DAY}
    assert "OnCalendar=*-*-* *:*:00" in oc_engine.unit_text("oc-engine-check.timer")      # the minute check: unchanged
    service = oc_engine.unit_text("oc-engine-daily.service", user="dan", home="/home/dan")
    assert "Type=oneshot" in service and "User=dan" in service and "Environment=HOME=/home/dan" in service
    canonical = oc_engine.stable_entry("scripts/oc.sh", origin=oc_engine.__file__)
    assert f'ExecStart=/bin/bash "{canonical}" engine daily' in service.splitlines()   # never --dry-run
    assert "/var/lib/opencode-companion/runtime" not in service
    assert "@" not in service
    commands = oc_engine.install_commands()
    assert [c[3] for c in commands if c[2] == "tee"][-4:-2] == ["/etc/systemd/system/oc-engine-daily.service",
                                                               "/etc/systemd/system/oc-engine-daily.timer"]
    assert commands[-2] == ["sudo", "-n", "systemctl", "enable", "--now", "oc-engine-daily.timer"]
    assert not any("oc-engine-daily.service" in c for c in commands if c[2] == "systemctl")   # only its timer runs it
    job = {j.unit: j for j in oc_engine.JOBS}["oc-engine-daily"]       # and the minute check watches it like the rest
    assert job.every == DAY and not job.user


# ---------------------------------------------------------------------------------------------- the dry run

def test_a_dry_run_prints_what_it_would_look_at_and_starts_writes_and_sends_nothing(no_model, capsys):
    oc_engine.remember({"last_look_at": T - 60, "state": "passing", "reason": "pass 7 at 07:59 UTC",
                        "jobs": {"oc-export": {"state": "failing", "reason": "every run since 07:00 UTC has failed"},
                                 **{j.unit: {"state": "ok"} for j in oc_engine.JOBS if j.unit != "oc-export"}}})
    before = {p.name for p in oc_engine.daily_dir().parent.iterdir()}
    assert oc_engine.main(["daily", "--dry-run"]) == 0
    shown = capsys.readouterr().out
    for words in ("✅ A HEALTHY SYSTEM [ap:813C0E]", "engine status", "tripwire status", "Every sentinel listed exists",
                  "the files agree with the databases", "Git:", "archive_schedule --status", "Sizes:",
                  "You may fix documentation, never a script", "This is the first daily pass.",
                  "Dry run: nothing started, nothing written",
                  f"the keeper passing (pass 7 at 07:59 UTC); jobs {len(oc_engine.JOBS) - 1} ok · 1 failing",
                  "   - oc-export: failing · every run since 07:00 UTC has failed"):
        assert words in shown
    # The six with no systemd unit, each named with the status command it already has ([ap:ZHTJD0]'s follow-up).
    canonical_repo = oc_engine.stable_entry("", origin=oc_engine.__file__)
    for words in ("3. The six with no systemd unit: the minute check sees only whether each answers",
                  "OpenCode: ~/.opencode/bin/opencode service status.",
                  f"The payload proxy: bash {canonical_repo / 'proxy' / 'oc_payload_proxy.sh'} status.",
                  f"The Manager App: bash {canonical_repo / 'transcription-pane' / 'start.sh'} status.",
                  f"The Claude host: printf '{{}}' | bash {canonical_repo / 'scripts' / 'claude_host.sh'} call health.",
                  "The Windows tasks: schtasks.exe /query /tn ‹task› /v /fo list for oc-tripwire-e, wsl-backup-watchdog "
                  "and agent-ecosystem-start-after-reboot (the sign-in task: Ready means switched on",
                  "The NEXUS daemon: the Workflowy tools' system.ping and system.broker.status"):
        assert words in shown
    # Landed-vs-live activation drift and dated policy expiry checks (item 11).
    for words in ("11. Landed vs. live activation drift", "docs/architecture/opc-runtime-code.md",
                  "history install-capture --dry-run", "tripwire status", "memory_cap --status",
                  "GET /api/pane-quiet", "transcription-pane/static/", "opencode-companion.source/status",
                  "GET /_proxy/status", "git log --oneline ‹C›..origin/main -- ‹component paths›",
                  "git merge-base --is-ancestor ‹commit› ‹running_commit›",
                  "SEAT LADDERS [ap:UM3CSW]", "CAST [ap:DDXU5A]", "expired dated policy exception"):
        assert words in shown
    assert not oc_engine.daily_dir().exists()                         # no run folder, no lock, no record
    assert {p.name for p in oc_engine.daily_dir().parent.iterdir()} == before


# ---------------------------------------------------------------------------------------------- documentation only

def test_the_pass_may_fix_documentation_but_never_a_script(no_model):
    """What the seat is told, composed by the Desk's real launcher: its system prompt (agents/memory/engine-daily.md)
    and its first message. It runs in its run folder, never in the repository."""
    launched, chosen = {}, {}

    def launch(**kw):
        launched.update(kw)
        launched["prompt"] = kw["first_message"](kw["session_id"])
        return kw["session_id"]

    def through_the_desks_launcher(kind, run_dir, first_message, **settings):
        chosen.update(settings)
        return DESK_LAUNCHER(kind, run_dir, first_message, **settings, quick_start=launch,
                             new_execution_id=lambda: eid(1))

    assert oc_engine.daily(T, start_seat=through_the_desks_launcher)["state"] == "started"
    system, first = launched["system_prompt"], launched["prompt"]
    assert "# You are the engine's daily pass" in system
    assert "not installed or down" in system
    assert "**Documentation only**" in system and "the repository's `docs/*.md`" in system
    assert "**Never a script**, a unit, a config file, a test, an agent file, a database" in system
    assert "A script that is wrong is not yours to fix: tell the inbox." in system
    assert "oc.sh steer --manager --asks --file" in system and "Nothing is wrong: tell nobody." in system
    assert "You may fix documentation, never a script: a script that is wrong goes to the inbox." in first
    folder = oc_engine.daily_dir() / RUN
    assert launched["directory"] == str(folder) and not folder.resolve().is_relative_to(oc_engine.REPO.resolve())
    assert launched["extra_metadata"]["kind"] == "engine-daily"
    assert chosen == {"agent": "quick-sol61-xhigh", "model": "openai/gpt-6.1-sol",
                      "effort": "xhigh", "context_target": 0.6, "extra_labels": {"run": RUN}}
    assert launched["target"] == 0.6


# ---------------------------------------------------------------------------------------------- a run, on record

@pytest.mark.parametrize(("phase", "busy"), [
    ("starting", True), ("running", True), ("waiting", True), ("recovering", True),
    ("done", False), ("attention", False), ("gone", False), ("unknown", False),
])
def test_previous_daily_seat_uses_the_shared_reader(monkeypatch, phase, busy):
    seen = []
    monkeypatch.setattr(seat_turn, "turn_end", lambda sid: seen.append(sid) or seat_turn.TurnEnd(phase))
    assert oc_engine._seat_busy("ses_previous_daily") is busy
    assert seen == ["ses_previous_daily"]

def test_a_run_starts_one_seat_records_it_and_a_previous_pass_still_working_starts_nothing(no_model, capsys):
    seat = Launcher()
    assert oc_engine.daily(T, start_seat=seat)["state"] == "started"
    [first] = seat.started
    assert (first["kind"], first["folder"]) == ("engine-daily", oc_engine.daily_dir() / RUN)
    assert {k: record()[k] for k in ("state", "session", "model", "effort", "started_at")} == {
        "state": "running", "session": eid(1), "model": "openai/gpt-6.1-sol", "effort": "xhigh",
        "started_at": T}
    brief = (oc_engine.daily_dir() / RUN / "brief.md").read_text(encoding="utf-8")
    assert brief == first["text"] + "\n" and brief.startswith(f"Daily pass {RUN} · run folder ")
    asked = []
    skipped = oc_engine.daily(T + DAY, start_seat=seat, busy=lambda session: asked.append(session) or True)
    assert (skipped["state"], skipped["code"], asked, len(seat.started)) == ("skipped", 0, [eid(1)], 1)
    (oc_engine.daily_dir() / RUN / "report.md").write_text("all well\n", encoding="utf-8")
    nxt = oc_engine.daily(T + DAY, start_seat=seat, busy=lambda session: False)
    assert nxt["state"] == "started" and nxt["run"] == "DP-20270116-080000" and len(seat.started) == 2
    assert f"The previous pass: {RUN}, started 2027-01-15 08:00:00 UTC; its report: " in seat.started[1]["text"]


def test_a_seat_that_cannot_start_fails_its_run_with_exit_3_and_never_blocks_the_next(no_model):
    from oc_backend import SeatError

    def refused(kind, run_dir, first_message, **settings):
        first_message(eid(9))
        raise SeatError("❌ Claude quota guard: the 5-hour window is at 97%")
    result = oc_engine.daily(T, start_seat=refused)
    assert (result["state"], result["code"]) == ("failed", 3)
    assert record()["state"] == "failed" and "quota guard" in record()["why"]
    seat = Launcher()
    nxt = oc_engine.daily(T + DAY, start_seat=seat, busy=lambda s: pytest.fail("a failed start left no seat"))
    assert nxt["state"] == "started" and "it wrote no report (it was failed)." in seat.started[0]["text"]


def test_the_tripwires_halt_starts_nothing(no_model, tmp_path):
    (tmp_path / "tripwire-state.json").write_text(json.dumps({"state": "halted", "incident": "TW-7",
                                                              "since": "2027-01-15T07:00:00Z"}), encoding="utf-8")
    result = oc_engine.daily(T, start_seat=lambda *a, **k: pytest.fail("started during a halt"))
    assert result["state"] == "halted" and "TW-7" in result["reason"] and not oc_engine.daily_dir().exists()


def test_engine_status_shows_the_daily_pass(no_model, monkeypatch, capsys):
    monkeypatch.setattr(oc_engine, "unit_state", lambda name=None, **k: {"installed": True, "enabled": "enabled",
                                                                         "active": "active"})
    oc_engine.status(False)
    assert "Daily: oc-engine-daily.timer · installed yes · enabled enabled · active active · no pass yet" in \
        capsys.readouterr().out
    oc_engine.daily(T, start_seat=Launcher())
    oc_engine.status(False)
    assert (f"Daily: oc-engine-daily.timer · installed yes · enabled enabled · active active · last pass {RUN} at "
            f"2027-01-15 08:00:00 UTC ({eid(1)}): running, no report yet") in capsys.readouterr().out
