"""W2-C Chain 2 regression checks: the live timer parsing, the WSL2 census witnesses and the canonical lifecycle.

Contract: WorkOrder `[ap:UH5EXH]` WO-C2-1..WO-C2-3 atop ``origin/erd/w2c-main-reconcile``. Every external
observation is injected through the same seams the immutable acceptance files use: a synthetic ``/proc`` tree, a
doubled ``systemctl``, and the real ``HostClaude``/``HostAntigravity`` feed shapes built from ``make_card1``. No
production module is faked, and nothing here touches a live service, the live store or a native endpoint.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.msg import cutover
from engine.meta import feeds
from fixtures.w1_fixtures import make_card1
from test_w2c_census_witness import process, proc_fence


def epoch(year: int, month: int, day: int, hour: int, minute: int, second: int = 0) -> float:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc).timestamp()


# ---------------------------------------------------------------------------- WO-C2-1 · live timer parsing

def test_wo_c2_1_parse_timer_lines_real_single_space_and_padded_rows():
    single = ("Thu 2026-12-10 23:57:55 EST 1min 39s Thu 2026-12-10 23:55:55 EST 20s ago "
              "oc-strands.timer oc-strands.service")
    padded = ("Fri 2026-12-11 01:44:16 EST  1h 9min Thu 2026-12-10 19:54:04 EST 4h 42min ago "
              "desk-wake-FIXTURE-padded.timer desk-wake-FIXTURE-padded.service")
    elapsed = ("-                                  - Mon 2026-12-07 12:00:03 EST            - "
               "desk-wake-X0TAAY-neonclose-20261207T1700.timer "
               "desk-wake-X0TAAY-neonclose-20261207T1700.service")
    parsed = {row["unit"]: row for row in cutover._parse_timer_lines("\n".join((single, padded, elapsed)))}

    rows = parsed["oc-strands.timer"]
    assert rows["next_elapse"] == epoch(2026, 12, 11, 4, 57, 55)
    assert rows["last_elapse"] == epoch(2026, 12, 11, 4, 55, 55)
    assert rows["on_calendar"] == "Thu 2026-12-10 23:57:55 EST"
    assert "1min" not in rows["on_calendar"] and "ago" not in rows["on_calendar"]
    assert rows["on_calendar"].count("EST") == 1

    pad = parsed["desk-wake-FIXTURE-padded.timer"]
    assert pad["next_elapse"] == epoch(2026, 12, 11, 6, 44, 16)
    assert pad["last_elapse"] == epoch(2026, 12, 11, 0, 54, 4)
    assert pad["on_calendar"] == "Fri 2026-12-11 01:44:16 EST"
    assert "left" not in pad["on_calendar"] and "1h" not in pad["on_calendar"]

    fired = parsed["desk-wake-X0TAAY-neonclose-20261207T1700.timer"]
    assert fired["next_elapse"] is None and fired["on_calendar"] is None
    assert fired["last_elapse"] == epoch(2026, 12, 7, 17, 0, 3)
    assert fired["active"] == "inactive"


def test_wo_c2_1_unix_seconds_numeric_microseconds_at_epoch_and_human_date():
    assert cutover._unix_seconds("1796981400") == 1796981400.0
    assert cutover._unix_seconds("1796981400000000") == 1796981400.0
    assert cutover._unix_seconds("@1796981400") == 1796981400.0
    assert cutover._unix_seconds("Fri 2026-12-11 04:30:00 EST") == epoch(2026, 12, 11, 9, 30, 0)
    assert cutover._unix_seconds("Mon 2026-12-07 12:00:03 EST") == epoch(2026, 12, 7, 17, 0, 3)
    assert cutover._unix_seconds("") is None
    assert cutover._unix_seconds("(null)") is None


class FakeSystemctlShow:
    """The exact ``systemctl --user show --timestamp=unix`` stdout for one unit, keyed by unit name."""

    def __init__(self, per_unit):
        self.per_unit = per_unit
        self.calls = []

    def __call__(self, argv, **kwargs):
        import subprocess as sp

        unit = argv[3]
        self.calls.append(unit)
        return sp.CompletedProcess(argv, 0, self.per_unit[unit] + "\n", "")


def test_wo_c2_1_merge_user_wake_units_reads_human_dates_and_timers_calendar(monkeypatch, tmp_path):
    next_epoch = int(epoch(2026, 12, 11, 9, 30, 0))
    units = tmp_path / "user-units"
    units.mkdir()
    for name in ("desk-wake-FIXTURE-human.timer", "desk-wake-FIXTURE-calendar.timer",
                 "desk-wake-FIXTURE-elapsed.timer"):
        (units / name).write_text("[Timer]\nOnCalendar=2026-12-11 04:30:00 EST\n", encoding="utf-8")
    show = FakeSystemctlShow({
        "desk-wake-FIXTURE-human.timer": (
            "UnitFileState=enabled\nActiveState=active\nSubState=waiting\n"
            "NextElapseUSecRealtime=Fri 2026-12-11 04:30:00 EST\n"
            "LastTriggerUSec=Thu 2026-12-10 04:30:01 EST\n"
            "TimersCalendar={ OnCalendar=*-*-* 04:30:00 ; next_elapse=@1796981400 }"),
        "desk-wake-FIXTURE-calendar.timer": (
            "UnitFileState=enabled\nActiveState=active\nSubState=waiting\n"
            "NextElapseUSecRealtime=\nLastTriggerUSec=\n"
            f"TimersCalendar={{ OnCalendar=2026-12-11 04:30:00 EST ; next_elapse=@{next_epoch} }}"),
        "desk-wake-FIXTURE-elapsed.timer": (
            "UnitFileState=enabled\nActiveState=active\nSubState=elapsed\n"
            "NextElapseUSecRealtime=\nLastTriggerUSec=Mon 2026-12-07 12:00:03 EST\n"
            "TimersCalendar={ OnCalendar=2026-12-07 17:00:00 UTC ; next_elapse=(null) }"),
    })
    monkeypatch.setattr(cutover.subprocess, "run", show)

    records = {row["unit"]: row
               for row in cutover._merge_user_wake_units([], units, {"XDG_RUNTIME_DIR": "/run/user/1000"})}
    assert set(show.calls) == set(records)

    human = records["desk-wake-FIXTURE-human.timer"]
    assert human["next_elapse"] == epoch(2026, 12, 11, 9, 30, 0)
    assert human["last_elapse"] == epoch(2026, 12, 10, 9, 30, 1)
    assert human["active"] == "active" and human["sub"] == "waiting"
    assert cutover._is_armed_wake_timer(human) is True

    calendar = records["desk-wake-FIXTURE-calendar.timer"]
    assert calendar["next_elapse"] == float(next_epoch)
    assert cutover._is_armed_wake_timer(calendar) is True

    elapsed = records["desk-wake-FIXTURE-elapsed.timer"]
    assert elapsed["next_elapse"] is None
    assert elapsed["last_elapse"] == epoch(2026, 12, 7, 17, 0, 3)
    assert cutover._is_armed_wake_timer(elapsed) is False


def test_wo_c2_1_is_armed_wake_timer_elapsed_one_shot_vs_paused_enabled_future():
    elapsed_oneshot = {"unit": "desk-wake-FIRED.timer", "active": "active", "sub": "elapsed", "enabled": True,
                       "next_elapse": None, "last_elapse": epoch(2026, 12, 7, 17, 0, 3),
                       "on_calendar": "2026-12-07 17:00:00 UTC"}
    assert cutover._is_armed_wake_timer(elapsed_oneshot) is False
    # Any timer that already fired without a next elapse is not armed, whatever its ActiveState and unit file say.
    assert cutover._is_armed_wake_timer(
        {**elapsed_oneshot, "sub": "dead", "active": "active"}) is False
    # An active/waiting timer with a real upcoming deadline is armed.
    assert cutover._is_armed_wake_timer(
        {"unit": "desk-wake-FUTURE.timer", "active": "waiting", "sub": "waiting", "enabled": True,
         "next_elapse": epoch(2027, 1, 15, 8, 0, 0), "last_elapse": epoch(2027, 1, 15, 7, 0, 0),
         "on_calendar": "Fri 2027-01-15 08:00:00 UTC"}) is True
    # A paused, enabled, never-fired one-shot stays armed (Cohort 3 import with its real not_before).
    paused_future = {"unit": "desk-wake-PAUSED.timer", "active": "inactive", "sub": "dead", "enabled": True,
                     "next_elapse": None, "last_elapse": None, "on_calendar": "2027-01-15 08:00:00 UTC"}
    assert cutover._is_armed_wake_timer(paused_future) is True
    assert cutover._is_armed_wake_timer({**paused_future, "enabled": False}) is False
    assert cutover._is_armed_wake_timer({**paused_future, "last_elapse": epoch(2026, 12, 7, 17, 0, 3)}) is False
    assert cutover._is_armed_wake_timer({**paused_future, "sub": "elapsed"}) is False
    assert cutover._is_armed_wake_timer(
        {"unit": "oc-strands.timer", "active": "waiting", "sub": "waiting",
         "next_elapse": epoch(2027, 1, 15, 8, 0, 0)}) is False


# ---------------------------------------------------------------------------- WO-C2-2 · W3b/W4/W5 witnesses

TRIPWIRE_SCRIPT = "/usr/local/lib/oc-tripwire/commits/1fcd7601c56623032ef1af35da6cc284a7af8fd4/oc_tripwire.py"
TRIPWIRE_ARGV = ["/usr/bin/python3", "-I", TRIPWIRE_SCRIPT, "--config",
                 "/etc/oc-tripwire/sentinels.toml", "watch"]


def witness_world(tmp_path):
    world = SimpleNamespace(proc=tmp_path / "proc", state=tmp_path / "state")
    world.proc.mkdir()
    world.state.mkdir()
    return world


def w3b_rows(world):
    return [
        process(world, 420, comm="systemd-resolve", argv=["/usr/lib/systemd/systemd-resolved"],
                ppid=1, cgroup="/system.slice/systemd-resolved.service", uid=991,
                unreadable=("environ", "maps", "exe", "cwd")),
        process(world, 424, comm="systemd-timesyn", argv=["/usr/lib/systemd/systemd-timesyncd"],
                ppid=1, cgroup="/system.slice/systemd-timesyncd.service", uid=996,
                unreadable=("environ", "maps", "exe", "cwd")),
        process(world, 439, comm="dbus-daemon", argv=["@dbus-daemon", "--system"],
                ppid=1, cgroup="/system.slice/dbus.service", uid=101,
                unreadable=("environ", "maps", "exe", "cwd")),
        process(world, 479, comm="rsyslogd", argv=["/usr/sbin/rsyslogd", "-n"],
                ppid=1, cgroup="/system.slice/rsyslog.service", uid=102,
                unreadable=("environ", "maps", "exe", "cwd")),
    ]


def test_wo_c2_2_w3b_w4_w5_byte_exact_witnesses_and_zero_fd_reads(tmp_path, monkeypatch):
    world = witness_world(tmp_path)
    records = [
        *w3b_rows(world),
        process(world, 730, comm="login", argv=["/bin/login", "-f"], ppid=2, uid=0,
                cgroup=f"/user.slice/user-{os.getuid()}.slice/session-2.scope",
                unreadable=("environ", "maps", "exe", "cwd")),
        process(world, 436, comm="python3", argv=TRIPWIRE_ARGV, ppid=1, uid=0,
                cgroup="/system.slice/oc-tripwire.service",
                unreadable=("environ", "maps", "exe", "cwd")),
    ]
    with proc_fence(monkeypatch, world, records) as descriptor_reads:
        blocking, unknown, witnessed = cutover._scan_processes(world.proc, os.getuid())

    assert descriptor_reads == []
    assert blocking == [] and unknown == []
    rules = {row["pid"]: row["witness_rule"] for row in witnessed}
    assert rules == {
        420: "w3b_ubuntu_system_slice_daemon",
        424: "w3b_ubuntu_system_slice_daemon",
        439: "w3b_ubuntu_system_slice_daemon",
        479: "w3b_ubuntu_system_slice_daemon",
        730: "w4_wsl_user_login_wrapper",
        436: "w5_oc_tripwire_watch",
    }
    required = {"pid", "start_ticks", "uid", "ppid", "comm", "cmdline", "cgroup",
                "unreadable_fields", "witness_rule"}
    assert all(required <= set(row) and row["unreadable_fields"] for row in witnessed)
    assert {row["pid"]: row["cgroup"] for row in witnessed}[436] == "/system.slice/oc-tripwire.service"


def test_wo_c2_2_negative_boundaries_still_block(tmp_path, monkeypatch):
    world = witness_world(tmp_path)
    negatives = [
        # A generic interpreter with unreadable secondary fields is never a witness.
        process(world, 5001, comm="python3", argv=["/usr/bin/python3", "/opt/scratch/daemon.py"],
                ppid=1, uid=0, cgroup="/system.slice/scratch.service", unreadable=("environ",)),
        # The same script outside a 40-hex commits directory is not the ruled oc-tripwire tuple.
        process(world, 5002, comm="python3",
                argv=["/usr/bin/python3", "-I", "/usr/local/lib/oc-tripwire/oc_tripwire.py", "watch"],
                ppid=1, uid=0, cgroup="/system.slice/oc-tripwire.service", unreadable=("environ",)),
        # The exact script without its watch argument is not the tuple either.
        process(world, 5003, comm="python3",
                argv=["/usr/bin/python3", "-I", TRIPWIRE_SCRIPT, "--config",
                      "/etc/oc-tripwire/sentinels.toml", "status"],
                ppid=1, uid=0, cgroup="/system.slice/oc-tripwire.service", unreadable=("environ",)),
        # A descendant never inherits its parent's witness.
        process(world, 5004, comm="python3", argv=TRIPWIRE_ARGV, ppid=436, uid=0,
                cgroup="/system.slice/oc-tripwire.service", unreadable=("environ",)),
        # A root shell in user-0.slice is never the host user's own login wrapper.
        process(world, 5005, comm="login", argv=["/bin/login", "-f"], ppid=2, uid=0,
                cgroup="/user.slice/user-0.slice/session-4.scope", unreadable=("environ",)),
        # The login wrapper is byte-exact: an extra argument is not the ruled tuple.
        process(world, 5006, comm="login", argv=["/bin/login", "-f", "daniel347x"], ppid=2, uid=0,
                cgroup=f"/user.slice/user-{os.getuid()}.slice/session-2.scope", unreadable=("environ",)),
        # A non-allowlisted system daemon is not a W3b witness, even with a system slice cgroup.
        process(world, 5007, comm="chronyd", argv=["/usr/sbin/chronyd"], ppid=1, uid=995,
                cgroup="/system.slice/chrony.service", unreadable=("environ",)),
        # An allowlisted pair inside an Engine Room unit cgroup is never set aside.
        process(world, 5008, comm="dbus-daemon", argv=["@dbus-daemon", "--system"], ppid=1, uid=101,
                cgroup="/system.slice/oc-engine.service", unreadable=("environ",)),
        # An allowlisted comm with a foreign argv[0] is not the byte-exact pair.
        process(world, 5009, comm="dbus-daemon", argv=["/opt/fake/dbus-daemon", "--system"], ppid=1, uid=101,
                cgroup="/system.slice/dbus.service", unreadable=("environ",)),
        # A host-uid process is never a system-UID W3b daemon.
        process(world, 5010, comm="systemd-resolve", argv=["/usr/lib/systemd/systemd-resolved"],
                ppid=1, uid=os.getuid(), cgroup="/system.slice/systemd-resolved.service",
                unreadable=("environ",)),
    ]
    sender = process(world, 5011, comm="python3",
                     argv=["python3", "/old/scripts/oc_steer.py", "--queue", "[ap:PROG01]"],
                     ppid=730, uid=os.getuid(),
                     cgroup=f"/user.slice/user-{os.getuid()}.slice/session-2.scope",
                     unreadable=("environ",))
    records = [*negatives, sender]
    with proc_fence(monkeypatch, world, records):
        blocking, unknown, witnessed = cutover._scan_processes(world.proc, os.getuid())

    assert witnessed == []
    assert {row["pid"] for row in blocking} == {5011}
    assert {row["pid"] for row in unknown} == {5001, 5002, 5003, 5004, 5005, 5006, 5007, 5008, 5009, 5010}


def test_wo_c2_2_one_time_table_stays_private_and_never_inherits():
    assert "_ONE_TIME_W2_WITNESS_ONLY" not in getattr(cutover, "__all__", ())
    import engine.msg as package

    assert not hasattr(package, "_ONE_TIME_W2_WITNESS_ONLY")
    rules = {entry["rule"] for entry in cutover._ONE_TIME_W2_WITNESS_ONLY}
    assert {"w1_wsl_user_systemd", "w2_wsl_sd_pam", "w3_root_or_kernel_daemon",
            "w3b_ubuntu_system_slice_daemon", "w4_wsl_user_login_wrapper",
            "w5_oc_tripwire_watch"} <= rules
    with pytest.raises(KeyError):
        cutover._witness_rule("w9_not_a_rule")


# ---------------------------------------------------------------------------- WO-C2-3 · canonical session_state

CLAUDE_OPEN = "ses_c2_claude_open"
CLAUDE_CLOSED = "ses_c2_claude_closed"
CLAUDE_FAILED = "ses_c2_claude_launch_failed"
CLAUDE_ARCHIVED = "ses_c2_claude_archived"
CLAUDE_SYNTHETIC = "ses_c2_claude_synthetic_state"
CLAUDE_LEGACY_LIFECYCLE = "ses_c2_claude_legacy_lifecycle"
NEON_OPEN = "ses_c2_neon_open"
NEON_CLOSED = "ses_c2_neon_closed"
NEON_GONE = "ses_c2_neon_ended"
NEON_ARCHIVED = "ses_c2_neon_archived"


class FakeChangesFeed:
    def __init__(self, rows):
        self.rows = rows

    def changes(self, since, limit):
        return {"rows": list(self.rows), "has_more": False, "version": 1}


class FakeOpenCodeFeed:
    def __init__(self, session_ids, active=()):
        self.session_ids = list(session_ids)
        self._active = set(active)

    def active(self):
        return set(self._active)

    def page(self, token):
        return [{"id": sid} for sid in self.session_ids], None


def claude_row(sid, card, *, resident=0, owner="gone"):
    """One real `changes` row: the card/1 lives under ``card1`` (no ``card`` wrapper, no ``lifecycle`` key)."""
    return {"execution_id": sid, "card1": card, "resident": resident, "owner": owner,
            "generation": card.get("generation"), "last_input_uuid": f"input:{sid}"}


def test_wo_c2_3_default_runtime_inventories_use_canonical_card_state(monkeypatch):
    claude_rows = [
        claude_row(CLAUDE_OPEN, make_card1(CLAUDE_OPEN, runtime="claude", process_state="alive"),
                   resident=1, owner="live"),
        claude_row(CLAUDE_CLOSED, make_card1(CLAUDE_CLOSED, runtime="claude", owner_gone=True, generation=1)),
        claude_row(CLAUDE_FAILED, make_card1(CLAUDE_FAILED, runtime="claude", owner_gone=True, generation=0,
                                             faults=[{"code": "launch_failed"}])),
        claude_row(CLAUDE_ARCHIVED, make_card1(CLAUDE_ARCHIVED, runtime="claude", process_state="alive",
                                               archived=True), resident=1, owner="live"),
        {"execution_id": CLAUDE_SYNTHETIC, "state": "ended"},
        {"id": CLAUDE_LEGACY_LIFECYCLE, "card1": {"lifecycle": {"state": "ended"}}},
    ]
    neon_rows = [
        claude_row(NEON_OPEN, make_card1(NEON_OPEN, runtime="neon", process_state="alive"),
                   resident=1, owner="live"),
        claude_row(NEON_CLOSED, make_card1(NEON_CLOSED, runtime="neon", owner_gone=True)),
        claude_row(NEON_GONE, make_card1(NEON_GONE, runtime="neon", phase="gone")),
        claude_row(NEON_ARCHIVED, make_card1(NEON_ARCHIVED, runtime="neon", process_state="alive",
                                             archived=True), resident=1, owner="live"),
    ]
    monkeypatch.setattr(feeds, "HostClaude", lambda: FakeChangesFeed(claude_rows))
    monkeypatch.setattr(feeds, "HostAntigravity", lambda: FakeChangesFeed(neon_rows))
    monkeypatch.setattr(feeds, "ServerOpenCode", lambda: FakeOpenCodeFeed([], active=()))

    inventories = cutover._default_runtime_inventories(None)

    claude = inventories["claude"]
    assert claude["ok"] is True
    assert {row["session"] for row in claude["live"]} == {CLAUDE_OPEN}
    assert {row["session"] for row in claude["resumable"]} == {CLAUDE_CLOSED}
    excluded_claude = {CLAUDE_FAILED, CLAUDE_ARCHIVED, CLAUDE_SYNTHETIC, CLAUDE_LEGACY_LIFECYCLE}
    assert not (excluded_claude & {row["session"] for row in claude["live"] + claude["resumable"]})

    neon = inventories["antigravity"]
    assert neon["ok"] is True
    assert {row["session"] for row in neon["live"]} == {NEON_OPEN}
    assert {row["session"] for row in neon["resumable"]} == {NEON_CLOSED}
    assert not ({NEON_GONE, NEON_ARCHIVED} & {row["session"] for row in neon["live"] + neon["resumable"]})


def test_wo_c2_3_launch_failed_and_ended_rows_never_reach_resumable_or_live():
    # The exact card/1 shapes the live host delivers: card1 with no "lifecycle" key at all.
    launch_failed = make_card1(CLAUDE_FAILED, runtime="claude", owner_gone=True, generation=0,
                               faults=[{"code": "launch_failed"}])
    ended_neon = make_card1(NEON_GONE, runtime="neon", phase="gone")
    closed_claude = make_card1(CLAUDE_CLOSED, runtime="claude", owner_gone=True, generation=1)
    open_claude = make_card1(CLAUDE_OPEN, runtime="claude", process_state="alive")
    assert "lifecycle" not in launch_failed and "lifecycle" not in ended_neon
    failed_row = {"execution_id": CLAUDE_FAILED, "card1": launch_failed, "owner": "gone"}
    neon_row = {"execution_id": NEON_GONE, "card1": ended_neon}
    closed_row = {"execution_id": CLAUDE_CLOSED, "card1": closed_claude, "owner": "gone"}
    open_row = {"execution_id": CLAUDE_OPEN, "card1": open_claude, "resident": 1, "owner": "live"}
    assert cutover._inventory_session_state(failed_row, failed_row) == "ended"
    assert cutover._inventory_session_state(neon_row, neon_row) == "ended"
    assert cutover._inventory_session_state(closed_row, closed_row) == "closed"
    assert cutover._inventory_session_state(open_row, open_row) == "open"
    # The synthetic fallbacks the unit fixtures use are retained beside the canonical read.
    assert cutover._inventory_session_state({}, {"id": "x", "state": "ended"}) == "ended"
    assert cutover._inventory_session_state({"card1": {"lifecycle": {"state": "ended"}}}, {}) == "ended"
    assert cutover._inventory_session_state({}, {}) is None
