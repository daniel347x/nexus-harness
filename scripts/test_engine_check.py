"""The engine check (`oc.sh engine check`, scripts/oc_engine.py; the heartbeat leg [ap:Q9ZPAN] on unit 1's spec
[ap:D0GOY0] §5, §13.2): from outside the keeper, the primary Manager is told at once, once, when oc-engine stops
passing (hung, stopped, restarting, its store held or unreadable), and once when passes resume; quiet while the
tripwire's halt freezes it and just after a start or the boot.

Real here: the store on a file (Store.open and its patience, a second connection's open BEGIN IMMEDIATE), Seats'
heartbeat reader, the tripwire's halt reader, the check's memory, the delivery table, oc_managers.manager_state (the
inbox's status, the primary's tenure and every role's health, read from the store) and oc_steer.run_manager's at-once
route through run_opencode. Faked only at the edge: the unit's systemctl reading, the Workflowy pages and the
conversations, a holder's liveness, and OpenCode's send (oc_prompt, confirm_prompt). No keeper runs: the keeper is
dead in every test, and the engine's Door (the keeper's sender) refuses to be used."""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

import oc_engine
from engine.store import Store

T = 1_800_000_000.0          # 2027-01-15 08:00 UTC
M = 60.0
PRIMARY = "ses_mgr00000000000000000345"
INBOX = "ses_inbox0000000000000000001"
QUICK = 0.3                  # the tests' patience for the store: the same path as the check's 5 s, shorter waits


class _NoWorkflowy:
    async def __aenter__(self):
        raise RuntimeError("Workflowy not reachable in this test")

    async def __aexit__(self, *a):
        return False


def unit(active="active", sub="running", *, frozen=False, restarts=0, since=T - 3600, installed=True,
         result="success"):
    """oc-engine's systemctl reading, as unit_state returns it (the one thing read from systemd)."""
    return {"installed": installed, "enabled": "enabled", "active": active, "sub": sub, "frozen": frozen,
            "restarts": restarts, "since": since, "result": result}


def beat(at, number=7, errors=None):
    """The keeper's heartbeat row as its pass writes it (Keeper._beat): pass `number` began at `at`, with its errors."""
    with Store.open() as store, store.write("engine") as tx:
        tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at, ended_at, pid, steps, errors) "
                   "VALUES (1,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET pass=excluded.pass, "
                   "started_at=excluded.started_at, ended_at=excluded.ended_at, errors=excluded.errors",
                   (number, at, at + 0.5, 4242, "{}", json.dumps(errors or {})))


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Manager-Session-345, the primary, on OpenCode; the inbox covering on another session; no tripwire halt."""
    import oc_common
    import oc_managers
    import oc_steer
    from engine.door import Door
    from engine.seats import Seats, health
    w = SimpleNamespace(sent=[], unit=unit(), halt=tmp_path / "tripwire-state.json")
    mgr = {"id": PRIMARY, "agent": "manager", "title": "Manager-Session-345", "time": {"created": 1, "updated": 2}}
    convs = {PRIMARY: {"id": PRIMARY, "backend": "opencode", "numbers": ["345"], "title": mgr["title"],
                       "status": "idle", "busy": False, "active_at": 2}}

    async def pages():
        return oc_common.newest_session_row([{"name": "Manager-Session-345 #wfy-ns--local", "uuid": "dock-345"}]), []

    def prompt(sid, message, delivery="steer", metadata=None, **pinned):
        w.sent.append((sid, message, delivery))
        return 200, {"id": pinned.get("id") or "msg_1"}

    monkeypatch.setattr(oc_managers, "read_pages", pages)
    monkeypatch.setattr(oc_managers, "read_conversations", lambda: (convs, {"claude": True, "opencode": True}, []))
    monkeypatch.setattr(health, "_alive", lambda session: (True, "alive (OpenCode)"))
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: [mgr])
    monkeypatch.setattr(oc_steer, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_steer, "oc_prompt", prompt)
    monkeypatch.setattr(oc_steer, "confirm_prompt", lambda sid, mid: ("delivered", f"{mid} in the history"))
    monkeypatch.setattr(oc_steer, "Workflowy", _NoWorkflowy)
    monkeypatch.setattr(oc_steer, "WorkflowyHTTP", _NoWorkflowy)
    monkeypatch.setattr(Door, "send", lambda *a, **k: pytest.fail("the alarm never goes through the keeper's Door"))
    monkeypatch.setenv("OC_TRIPWIRE_STATE", str(w.halt))
    Seats.open().hand_over("inbox", to=INBOX, page="[ap:INBX01]", tell=False)   # the inbox covers
    return w


def look(w, now, **kw) -> dict:
    return oc_engine.check(now, world={"unit": w.unit}, patience=QUICK, **kw)


def inbox_items() -> dict:
    import oc_inbox_agent
    return oc_inbox_agent.load()["items"]


# ---------------------------------------------------------------------------------------------- told once, at once

def test_a_hung_keeper_is_told_to_the_primary_at_once_never_through_the_inbox(world):
    beat(T - 6 * M)
    result = look(world, T)
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("hung", "alarm", "delivered")
    assert result["sent"]["to"] == "Manager-Session-345" and not result["owed"]
    [(target, message, delivery)] = world.sent
    assert target == PRIMARY and delivery == "steer"            # straight to the primary while the inbox covers
    assert message.startswith("Engine check writes: ENGINE DOWN: the keeper is hung: its unit reads active (running), "
                              f"but no pass since {oc_engine._hhmm(T - 6 * M)} (5 minutes).")   # 5 min 59.5 s
    assert message.endswith("(from Engine check, not Dan)")   # the engine check's, never Dan's
    for words in ("no inbox batches, no program rings, no check-in or allocator wakes", "oc.sh engine status",
                  "sudo systemctl restart oc-engine", "tells you once more, when passes resume"):
        assert words in message
    assert inbox_items() == {}                                  # never an item of the inbox's queue
    told = oc_engine.recall()["outage"]["told"]
    assert told["outcome"] == "delivered" and told["to"] == "Manager-Session-345"


def test_repeated_looks_in_one_outage_never_tell_it_again(world):
    beat(T - 6 * M)
    assert look(world, T)["told"] == "alarm"
    for minute in range(1, 6):
        result = look(world, T + minute * M)
        assert (result["state"], result["told"], result["sent"]) == ("hung", None, None)
    world.unit = unit("failed", "failed", result="exit-code")    # someone stopped it meanwhile: the same outage
    assert look(world, T + 7 * M)["told"] is None
    assert len(world.sent) == 1 and oc_engine.recall()["outage"]["kind"] == "stopped"


def test_passes_resuming_are_told_once(world):
    beat(T - 6 * M)
    look(world, T)
    beat(T + 9 * M, number=8)                                   # passes again (the Manager restarted it)
    result = look(world, T + 9 * M + 5)
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("passing", "recovery", "delivered")
    message = world.sent[-1][1]
    assert world.sent[-1][0] == PRIMARY and message.startswith(
        f"Engine check writes: ENGINE BACK: oc-engine passes again (pass 8 at {oc_engine._hhmm(T + 9 * M)}), quiet for "
        f"15 minutes ({oc_engine._hhmm(T - 6 * M)} to {oc_engine._hhmm(T + 9 * M)}; it was hung).")
    for later in (10, 11, 30):
        beat(T + later * M - 5, number=later)
        assert look(world, T + later * M)["told"] is None
    assert len(world.sent) == 2 and oc_engine.recall()["last_recovery"]["outcome"] == "delivered"
    assert oc_engine.recall()["outage"] is None and inbox_items() == {}


@pytest.mark.parametrize("reading, words", [
    (unit("failed", "failed", result="exit-code"), "oc-engine is not running: its unit reads failed (exit-code); "),
    (unit("inactive", "dead"), "oc-engine is not running: its unit reads inactive; "),
    (unit("inactive", "dead", installed=False), "oc-engine.service is not installed; "),
])
def test_a_stopped_unit_is_told_once(world, reading, words):
    world.unit = reading
    beat(T - 6 * M)
    result = look(world, T)
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("stopped", "alarm", "delivered")
    assert f"ENGINE DOWN: {words}no pass since" in world.sent[0][1]
    fix = "engine install, then sudo systemctl start oc-engine" if not reading["installed"] else \
        "sudo systemctl restart oc-engine"
    assert fix in world.sent[0][1]
    assert look(world, T + M)["told"] is None and len(world.sent) == 1


# ---------------------------------------------------------------------------------------------- the store unavailable

def test_a_store_held_by_another_connections_write_transaction_still_gets_its_alarm_out(world):
    """The hung keeper holds its write transaction open: every Store.open (the check's own look, and the inbox's, the
    roles' and the primary's tenure reads on the send path) waits its patience and is refused; the primary still
    comes from Workflowy and the conversations, and the alarm goes out, at once, to the primary."""
    beat(T - 30)
    assert look(world, T)["state"] == "passing"                 # the check saw the pass at T - 30 s
    holder = Store.open()
    with holder.write("engine") as tx:                          # a second real connection: BEGIN IMMEDIATE, a write
        tx.execute("UPDATE engine_heartbeat SET pid = 9999 WHERE id = 1")
        unsure = look(world, T + 2 * M)
        assert (unsure["state"], unsure["told"]) == ("unsure", None) and "database is locked" in unsure["reason"]
        result = look(world, T + 6 * M)
        assert (result["state"], result["told"], result["sent"]["outcome"]) == ("unreadable", "alarm", "delivered")
    holder.close()                                              # committed only now: the check waited on nobody
    [(target, message, _)] = world.sent
    assert target == PRIMARY and message.startswith("Engine check writes: ENGINE DOWN: the engine's store cannot be "
                                                    "opened (OperationalError: database is locked)")
    assert f"no pass seen since {oc_engine._hhmm(T - 30)} (6 minutes)" in message
    assert inbox_items() == {}
    with Store.open() as store:
        [row] = store.read("SELECT pass, started_at, pid FROM engine_heartbeat")
    assert tuple(row) == (7, T - 30, 9999)                      # the check wrote nothing; the holder's write stands


def test_a_damaged_store_is_told_as_unreadable(world):
    from engine.store import default_path
    beat(T - 30)
    look(world, T)
    for suffix in ("", "-wal", "-shm"):
        path = default_path().with_name(default_path().name + suffix)
        if path.exists():
            path.unlink()
    default_path().write_bytes(b"not a database at all " * 64)
    assert look(world, T + 3 * M)["state"] == "unsure"
    result = look(world, T + 6 * M)
    assert (result["state"], result["sent"]["outcome"]) == ("unreadable", "delivered")
    assert "file is not a database" in world.sent[0][1]


# ---------------------------------------------------------------------------------------------- restarts, halts, starts

def test_a_keeper_systemd_keeps_restarting_is_told_even_while_its_heartbeat_looks_fresh(world):
    """A keeper that dies mid-pass writes a fresh heartbeat at each start: systemd's restart count rising at every
    look for five minutes is the outage. One crash and a steady keeper after it is none."""
    beat(T - 10)
    look(world, T)
    world.unit = unit(restarts=1, since=T + 50)
    beat(T + 55)
    assert look(world, T + M)["state"] == "passing"             # one crash, restarted, passing again
    world.unit = unit(restarts=1, since=T + 50)
    beat(T + 2 * M - 5)
    assert look(world, T + 2 * M)["state"] == "passing" and oc_engine.recall()["restarting_since"] is None
    told = []
    for minute in range(3, 11):                                 # now it dies at every pass
        world.unit = unit("activating", "auto-restart", restarts=1 + 6 * (minute - 2), since=T + minute * M - 8)
        beat(T + minute * M - 6, number=minute)
        told.append(look(world, T + minute * M)["told"])
    assert told == [None] * 6 + ["alarm", None]                 # restarts seen from minute 3; told past five minutes
    assert "systemd keeps restarting oc-engine (43 automatic restarts so far)" in world.sent[0][1]


def test_a_tripwire_halt_that_froze_the_keeper_keeps_the_check_quiet_and_a_freeze_without_one_does_not(world):
    beat(T - 30 * M)
    world.halt.write_text(json.dumps({"state": "halted", "incident": "20270115T073000Z",
                                      "since": "2027-01-15T07:30:00Z"}), encoding="utf-8")
    world.unit = unit(frozen=True)
    for minute in (0, 10, 60):
        result = look(world, T + minute * M)
        assert (result["state"], result["told"]) == ("halted", None) and "tripwire's halt" in result["reason"]
    assert world.sent == []
    world.halt.write_text(json.dumps({"state": "armed"}), encoding="utf-8")   # resumed, but the keeper left frozen
    result = look(world, T + 61 * M)
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("frozen", "alarm", "delivered")
    assert "no tripwire halt stands" in world.sent[0][1] and "sudo systemctl thaw oc-engine" in world.sent[0][1]


def test_the_first_minutes_after_a_start_or_the_boot_are_not_an_outage(world):
    beat(T - 3 * 3600)                                          # the heartbeat from before the reboot
    world.unit = unit(since=T - 30)                             # oc-engine started with the boot, 30 s ago
    for minute in (0, 2, 4):
        assert (look(world, T + minute * M)["state"], world.sent) == ("starting", [])
    beat(T + 4 * M + 20, number=8)
    assert look(world, T + 5 * M)["state"] == "passing" and world.sent == []
    world.unit = unit(since=T + 6 * M)                          # restarted by hand; this time it never passes
    assert look(world, T + 10 * M)["state"] == "starting" and world.sent == []
    result = look(world, T + 11 * M + 5)
    assert (result["state"], result["told"]) == ("hung", "alarm") and len(world.sent) == 1


# ---------------------------------------------------------------------------------------------- RT: an unreadable table

TABLE_ERROR = ("TableError: /repo/config/delivery.toml row 5 senders: unknown 'Engine check' (the closed list: Seat "
               "allocator, Daily archive, Command memory cap, Subscription meter check, Claude login monitor, Sentinel "
               "tripwire)")   # what the keeper of 03:13 met at 06:08 ([ap:S6NTTA]), as its heartbeat would now carry it


def test_a_keeper_that_cannot_read_its_delivery_table_is_told_once_and_once_more_when_it_reads_one(world, monkeypatch,
                                                                                                  capsys):
    """RT ([ap:5IBD5M] Done 3): the doubt rule stands (everything to the batch), but never silently: the keeper's
    heartbeat carries its table's error (health.TABLE), engine status prints it, and the check tells the primary at
    once, once per outage, and once when a restart reads a table again."""
    beat(T - 30, errors={"delivery table": [TABLE_ERROR]})
    result = look(world, T)
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("table", "alarm", "delivered")
    [(target, message, delivery)] = world.sent
    assert target == PRIMARY and delivery == "steer" and message.startswith(
        f"Engine check writes: ENGINE TABLE UNREADABLE: oc-engine passes (pass 7 at {oc_engine._hhmm(T - 30)}), but it "
        f"cannot read its delivery table ({TABLE_ERROR}).")
    for words in ("everything it sends you rides the inbox's batch", "said as what it is", "standing delivery",
                  "sudo systemctl restart oc-engine", "tells you once more, when it reads its table again"):
        assert words in message
    beat(T + M - 5, number=8, errors={"delivery table": [TABLE_ERROR]})
    assert look(world, T + M)["told"] is None and len(world.sent) == 1       # the same outage: told once
    monkeypatch.setattr(oc_engine, "unit_state", lambda name=None: {**world.unit, "installed": True})
    monkeypatch.setattr(oc_engine.time, "time", lambda: T + M)
    oc_engine.main(["status"])
    shown = capsys.readouterr().out
    assert f"  ⚠️ delivery table: {TABLE_ERROR}" in shown and "(table): told Manager-Session-345" in shown
    world.unit = unit(since=T + 5 * M)                                       # restarted on a table it reads
    beat(T + 5 * M + 10, number=1)
    result = look(world, T + 6 * M)
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("passing", "recovery", "delivered")
    assert world.sent[-1][1].startswith(
        f"Engine check writes: ENGINE BACK: oc-engine reads its delivery table again (pass 1 at "
        f"{oc_engine._hhmm(T + 5 * M + 10)}); for 5 minutes ({oc_engine._hhmm(T - 30)} to "
        f"{oc_engine._hhmm(T + 5 * M + 10)}) everything it sent you rode the batch.")
    assert look(world, T + 7 * M)["told"] is None and len(world.sent) == 2 and inbox_items() == {}


def test_a_keeper_with_an_unreadable_table_that_then_stops_passing_is_told_as_a_new_outage(world):
    """The table outage and a silence are two outages: told the table, the Manager is still told when the keeper then
    stops passing, and the other way round."""
    beat(T - 30, errors={"delivery table": [TABLE_ERROR]})
    assert look(world, T)["told"] == "alarm"
    result = look(world, T + 6 * M)                                          # no pass since T - 30 s: hung
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("hung", "alarm", "delivered")
    assert world.sent[-1][1].startswith("Engine check writes: ENGINE DOWN: the keeper is hung")
    world.unit = unit(since=T + 7 * M)                                       # restarted, on the same unreadable table
    beat(T + 7 * M + 10, number=1, errors={"delivery table": [TABLE_ERROR]})
    result = look(world, T + 8 * M)
    assert (result["state"], result["told"]) == ("table", "alarm") and len(world.sent) == 3
    assert oc_engine.drill("table", T, patience=QUICK)["text"].startswith(
        "DRILL, nothing was sent. ENGINE TABLE UNREADABLE: oc-engine passes (pass 1000 at")


# ---------------------------------------------------------------------------------------------- dry run, drill, owed

def test_a_dry_run_and_a_drill_send_nothing_and_change_nothing(world, capsys):
    beat(T - 10 * M)
    result = look(world, T, dry_run=True)
    assert (result["told"], result["sent"]["outcome"]) == ("alarm", "dry run") and world.sent == []
    shown = capsys.readouterr().out
    assert "Engine check writes: ENGINE DOWN: the keeper is hung" in shown and "DRY RUN" in shown
    assert ", at once (the delivery table: the engine check" in shown       # the route the real one takes
    assert oc_engine.recall() == {}                             # no memory: the real look still owes the alarm
    drilled = oc_engine.drill("unreadable", T, patience=QUICK)
    assert drilled["sent"]["outcome"] == "dry run" and world.sent == [] and oc_engine.recall() == {}
    assert drilled["text"].startswith("DRILL, nothing was sent. ENGINE DOWN: the engine's store cannot be opened")
    assert oc_engine.drill("recovered", T, patience=QUICK)["text"].startswith("DRILL, nothing was sent. ENGINE BACK")
    assert look(world, T)["sent"]["outcome"] == "delivered" and len(world.sent) == 1


def test_a_send_refused_before_it_was_handed_over_is_owed_and_tried_again(world, monkeypatch):
    import oc_steer
    beat(T - 10 * M)
    real = oc_steer.oc_sessions
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: (_ for _ in ()).throw(ConnectionError("OpenCode down")))
    result = look(world, T)
    assert (result["told"], result["sent"]["outcome"], result["owed"]) == ("alarm", "refused", True)
    assert "OpenCode unavailable" in result["sent"]["detail"] and world.sent == []
    assert oc_engine.recall()["outage"]["told"] is None
    monkeypatch.setattr(oc_steer, "oc_sessions", real)
    again = look(world, T + M)
    assert (again["told"], again["sent"]["outcome"], again["owed"]) == ("alarm", "delivered", False)
    assert len(world.sent) == 1


def test_the_check_as_a_command_and_its_lines_in_engine_status(world, monkeypatch, capsys):
    beat(T - 10 * M)
    monkeypatch.setattr(oc_engine, "unit_state", lambda name=None: {**world.unit, "installed": True})
    monkeypatch.setattr(oc_engine.time, "time", lambda: T)
    assert oc_engine.main(["check"]) == 0
    assert "Engine check: hung · the keeper is hung" in capsys.readouterr().out
    oc_engine.main(["status"])
    shown = capsys.readouterr().out
    assert "Check: oc-engine-check.timer · installed yes" in shown and "last look 2027-01-15 08:00:00 UTC: hung" in shown
    assert "⚠️ outage since 2027-01-15 07:50:00 UTC (hung): told Manager-Session-345" in shown
    assert "last alarm: 2027-01-15 08:00:00 UTC · hung → Manager-Session-345 (delivered)" in shown
    assert "last recovery: none" in shown


# ---------------------------------------------------------------------------------------------- units and readings

def test_install_writes_the_checks_timer_beside_the_keeper_and_starts_only_the_timer():
    service = oc_engine.unit_text("oc-engine-check.service", user="dan", home="/home/dan")
    assert "Type=oneshot" in service and "User=dan" in service and "Environment=HOME=/home/dan" in service
    assert f'ExecStart=/bin/bash "{oc_engine.HERE / "oc.sh"}" engine check' in service and "@" not in service
    timer = oc_engine.unit_text("oc-engine-check.timer")
    assert "OnCalendar=*-*-* *:*:00" in timer and "WantedBy=timers.target" in timer
    commands = oc_engine.install_commands()
    assert [c[3] for c in commands if c[2] == "tee"] == [f"/etc/systemd/system/{n}" for n in oc_engine.UNITS]
    assert commands[-2:] == [["sudo", "-n", "systemctl", "enable", "oc-engine.service"],
                             ["sudo", "-n", "systemctl", "enable", "--now", "oc-engine-check.timer"]]
    import oc_tripwire
    assert "oc-engine-check" not in oc_tripwire.DEFAULT_TIMERS["system"]   # a halt leaves it reading the freeze


def test_unit_state_is_one_systemctl_reading(monkeypatch):
    shown = ("LoadState=loaded\nUnitFileState=enabled\nActiveState=active\nSubState=running\nFreezerState=frozen\n"
             "NRestarts=3\nResult=success\nActiveEnterTimestamp=@1796094811\n")
    calls = []
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda argv, **k: calls.append(argv) or
                        subprocess.CompletedProcess(argv, 0, shown, ""))
    assert oc_engine.unit_state() == {"installed": True, "enabled": "enabled", "active": "active", "sub": "running",
                                      "frozen": True, "restarts": 3, "result": "success", "since": 1796094811.0}
    assert calls[0][:4] == ["systemctl", "show", "oc-engine.service", "--timestamp=unix"]
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(
        argv, 0, "LoadState=not-found\nActiveState=inactive\nNRestarts=0\nActiveEnterTimestamp=\n", ""))
    assert oc_engine.unit_state("oc-engine-check.timer")["installed"] is False
