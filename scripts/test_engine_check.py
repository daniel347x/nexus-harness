"""The engine check (`oc.sh engine check`, scripts/oc_engine.py; the heartbeat leg [ap:Q9ZPAN] on unit 1's spec
[ap:D0GOY0] §5, §13.2): from outside the keeper, the primary Manager is told at once, once, when oc-engine stops
passing (hung, stopped, restarting, its store held or unreadable), and once when passes resume; quiet while the
tripwire's halt freezes it and just after a start or the boot. A keeper that passes but whose step raised at one look
and still raises at the next (Desk-041, [ap:X4EJPL]) is told the same way. The same look watches the background jobs
([ap:ZHTJD0]: they cannot fail in silence): a job whose runs keep failing, hang, run late or stay down, or the
exporter's bookmark standing still, is told once, and once more when it runs well again.

Real here: the store on a file (Store.open and its patience, a second connection's open BEGIN IMMEDIATE), Seats'
heartbeat reader, the tripwire's halt reader, the check's memory, the delivery table, oc_managers.manager_state (the
inbox's status, the primary's tenure and every role's health, read from the store) and oc_steer.run_manager's at-once
route through run_opencode. Faked only at the edge: the unit's systemctl reading, the jobs' systemd facts (w.jobs, as
job_readings returns them; the readers themselves on a faked subprocess), the Workflowy pages and the conversations, a
holder's liveness, and OpenCode's send (oc_prompt, confirm_prompt). No keeper runs but in one real-path test of a
raising step (its own Door, on a fake backend): everywhere else the keeper is dead, and the engine's Door (the keeper's
sender) refuses to be used."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

import oc_engine
from engine.door import Door
from engine.store import Store

REAL_DOOR_SEND = Door.send   # the keeper's own sends (the world below forbids them; a real keeper's test restores it)
HEALTH = "claude-host-health"   # the Claude host's own answer, judged apart from its count (Desk-108, [ap:R0UWHX])
T = 1_800_000_000.0          # 2027-01-15 08:00 UTC
M = 60.0
PRIMARY = "ses_mgr00000000000000000345"
INBOX = "ses_inbox0000000000000000001"
QUICK = 0.3                  # the tests' patience for the store: the same path as the check's 5 s, shorter waits
SPAWNS: list = []            # every detached child this module asks for: recorded, never run (the check's one act)


@pytest.fixture(autouse=True)
def _never_spawn_a_real_child(monkeypatch):
    """Every test in this module, ``world`` or not, records ``oc_usage_wake.spawn_detached`` and starts nothing.

    The native-surface row's one act starts ``claude_version.sh check`` / ``agy_version.sh check`` as a detached
    transient unit; conftest neutralises only ``oc_usage_wake._SPAWN``, never ``spawn_detached``, so without this
    guard a look that sees an unchecked binary would start a real child (and read the live host)."""
    import oc_usage_wake
    SPAWNS.clear()

    def record(argv, **kwargs):
        SPAWNS.append((list(argv), dict(kwargs)))
        return None

    monkeypatch.setattr(oc_usage_wake, "spawn_detached", record)
    yield SPAWNS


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
    from engine.seats import Seats, health
    w = SimpleNamespace(sent=[], unit=unit(), halt=tmp_path / "tripwire-state.json", jobs={})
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
    monkeypatch.setattr(oc_engine, "job_readings", lambda memory=None: w.jobs, raising=False)  # faked edge facts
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
                  f"in one command: {oc_engine.LAUNCHER} engine restart", "sudo systemctl restart oc-engine",
                  "tells you once more, when passes resume"):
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


# ---------------------------------------------------------------------------------------------- Desk-041: a raised step

IMPORT = ("inbox:batch: ImportError: cannot import name 'prose_flag' from 'oc_common' "
          "(/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_common.py)")   # 03:53 EST, [ap:ARL0H4]


def test_a_step_raising_at_two_looks_is_told_once_and_once_more_at_a_clean_look(world, monkeypatch, capsys):
    """Desk-041 ([ap:X4EJPL]), the morning's case [ap:ARL0H4]: the keeper held the morning's oc_common, and its inbox
    batch raised ImportError at every pass for three minutes; its heartbeat carried it under seats, and the check said
    passing. One look that sees a step's error never tells; the same step still raising at the next look is told, once,
    at once, on the check's path, and once more when a look finds it clean."""
    beat(T - 30, number=100, errors={"seats": [IMPORT]})
    first = look(world, T)
    assert (first["state"], first["told"], world.sent) == ("passing", None, [])       # one look: never told
    beat(T + M - 30, number=112, errors={"seats": [IMPORT]})
    result = look(world, T + M)
    assert len(world.sent) == 1, "a step raising at two looks and the check silent: the morning's case"
    assert f"its seats step raised at {oc_engine._hhmm(T)}: told if still raising at the next look" in first["reason"]
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("step", "alarm", "delivered")
    [(target, message, delivery)] = world.sent
    assert target == PRIMARY and delivery == "steer" and message.startswith(
        f"Engine check writes: ENGINE STEP FAILING: oc-engine passes (pass 112 at {oc_engine._hhmm(T + M - 30)}), but "
        f"its seats step has raised at every look since {oc_engine._hhmm(T)} (1 minute): {IMPORT}.\nIts other steps "
        "still run at every pass; this one does none of its work")
    for words in ("engine status (every pass's errors)", "changed on disk after it started (a merge to main)",
                  "sudo systemctl restart oc-engine", "tells you once more, when a look finds its steps running clean"):
        assert words in message
    assert message.endswith("(from Engine check, not Dan)") and inbox_items() == {}
    beat(T + 2 * M - 30, number=124, errors={"seats": [IMPORT]})
    assert look(world, T + 2 * M)["told"] is None and len(world.sent) == 1          # still raising: told once
    monkeypatch.setattr(oc_engine, "unit_state", lambda name=None: {**world.unit, "installed": True})
    monkeypatch.setattr(oc_engine.time, "time", lambda: T + 2 * M)
    oc_engine.main(["status"])
    shown = capsys.readouterr().out
    assert f"  ⚠️ seats: {IMPORT}" in shown and "(step): told Manager-Session-345" in shown
    beat(T + 3 * M - 30, number=136)                                                # restarted: its passes run clean
    result = look(world, T + 3 * M)
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("passing", "recovery", "delivered")
    assert world.sent[-1][1].startswith(
        f"Engine check writes: ENGINE BACK: oc-engine's steps run clean again (pass 136 at "
        f"{oc_engine._hhmm(T + 3 * M - 30)}); its seats step raised at every look for 2 minutes "
        f"({oc_engine._hhmm(T)} to {oc_engine._hhmm(T + 3 * M - 30)}).")
    beat(T + 4 * M - 30, number=148)
    assert look(world, T + 4 * M)["told"] is None and len(world.sent) == 2 and inbox_items() == {}


def test_one_raising_pass_and_a_pass_that_missed_workflowy_are_never_told_as_a_step(world):
    """One failing pass is never told: the keeper says a pass's errors until the next pass ends, so a look two passes
    on no longer sees them (a glitch, a Workflowy 502 the next pass retries). The same pass seen at two looks (the
    keeper's last before it stopped, and its errors said again on the next pass's first beat) is still one pass. A pass
    that missed Workflowy: its steps' errors are the workflowy outage's, told at fifteen minutes, never at two looks."""
    beat(T - 30, number=100, errors={"meta": ["RuntimeError: a glitch of one pass"]})
    assert look(world, T)["state"] == "passing"
    beat(T + M - 30, number=112)                                                    # gone by the next look
    assert look(world, T + M)["state"] == "passing" and world.sent == []
    beat(T + 2 * M - 30, number=113, errors={"seats": [IMPORT]})                   # its last pass, then it stalls
    for minute in (2, 3, 4):
        assert (look(world, T + minute * M)["state"], world.sent) == ("passing", [])
    beat(T + 5 * M - 30, number=114, errors={"seats": [IMPORT]})   # the next pass's first beat says it again
    assert (look(world, T + 5 * M)["state"], world.sent) == ("passing", [])         # still the one pass, 113
    missed = {"workflowy": ["unreachable at pass 130, the last to end: no answer to node read within 25 s; this "
                            "pass tries again"],
              "meta": ["WorkflowyUnreachable: Workflowy unreachable: no answer to node read within 25 s"],
              "seats": ["inbox:batch: WorkflowyUnreachable: the relay to the primary could not reach Workflowy: the "
                        "batch settles again next pass"]}
    for minute in range(6, 12):                                     # six looks of a Workflowy outage: its count runs
        beat(T + minute * M - 30, number=131 + 12 * minute, errors=missed)
        result = look(world, T + minute * M)
        assert (result["state"], result["told"]) == ("passing", None)
    assert world.sent == [] and f"its passes have not reached Workflowy since {oc_engine._hhmm(T + 6 * M)}" in \
        result["reason"]


def test_a_raising_step_and_a_silence_are_two_outages_each_told(world):
    """The step outage is an outage of its own, as the table's is ([ap:S6NTTA], RT [ap:5IBD5M]): told a raising step,
    the Manager is still told when the keeper then stops passing; told the silence, a keeper restarted on the same
    raising step is back (it passes), and its step is told again at its second look."""
    beat(T - 30, number=100, errors={"seats": [IMPORT]})
    look(world, T)
    beat(T + M - 30, number=112, errors={"seats": [IMPORT]})
    assert look(world, T + M)["told"] == "alarm"
    result = look(world, T + 6 * M)                                 # no pass since T + M - 30 s: hung
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("hung", "alarm", "delivered")
    assert world.sent[-1][1].startswith("Engine check writes: ENGINE DOWN: the keeper is hung")
    world.unit = unit(since=T + 7 * M)                              # restarted; its batch still raises
    beat(T + 7 * M + 10, number=113, errors={"seats": [IMPORT]})
    result = look(world, T + 8 * M)
    assert (result["state"], result["told"]) == ("passing", "recovery")   # it passes; its step seen at one look
    beat(T + 9 * M - 30, number=125, errors={"seats": [IMPORT]})
    result = look(world, T + 9 * M)
    assert (result["state"], result["told"], result["sent"]["outcome"]) == ("step", "alarm", "delivered")
    assert len(world.sent) == 4 and world.sent[-1][1].startswith("Engine check writes: ENGINE STEP FAILING")
    import oc_steer
    steps = {name: "RuntimeError: " + "x" * 286 for name in ("intents", "meta", "switchboard", "seats", "housekeeping")}
    drilled = oc_engine.drill("step", T, patience=QUICK)
    assert drilled["text"].startswith("DRILL, nothing was sent. ENGINE STEP FAILING: oc-engine passes (pass 1000 at")
    longest = oc_engine.alarm_text({"kind": "step", "since": T - M, "facts": {"pass": 1000, "last_pass_at": T,
                                                                               "steps": steps}}, T)
    assert len(longest) <= oc_steer.MANAGER_CAP                     # five steps raising: still one message it accepts


def test_a_real_keeper_whose_batch_raises_at_every_pass_is_told_at_the_second_look_even_mid_pass(world, monkeypatch):
    """Through the real path ([ap:RVDI86]): a real keeper on the check's store, its inbox batch raising ImportError at
    every pass as the keeper holding the morning's oc_common did, and the check looking each minute while a pass runs,
    its first beat on the row (the keeper starts its passes on fixed marks and the timer looks on fixed marks, so a
    look can land there every time). That first beat says the last pass's errors, so the second look tells. Restarted
    on code that runs, its first pass's first beat still says the old error; the look after a pass ran clean recovers."""
    from engine.meta import Meta
    from engine.seats import Seats, batch, load
    from test_engine_keeper import keeper as a_keeper
    from test_engine_seats import FakeBackend

    def stale(*a, **k):
        raise ImportError("cannot import name 'prose_flag' from 'oc_common' (/repo/scripts/oc_common.py)")
    monkeypatch.setattr(Door, "send", REAL_DOOR_SEND)              # the keeper's own sends reach its fake backend
    monkeypatch.setattr(batch, "advance", stale)                    # a lazy import of the stale module, every pass
    store, backend = Store.open(), FakeBackend()
    seats = Seats(store, load(), door=Door(store, {"claude": backend, "opencode": backend}))
    looks, real_step = {}, Meta.step

    def mid_pass(self, now=None):                                   # the minute check's look, while the pass runs
        if now is not None and (now - T) % M == 0:
            looks[now] = look(world, now + 1)
        return real_step(self, now)
    monkeypatch.setattr(Meta, "step", mid_pass)
    keeper = a_keeper(seats)
    for now in range(int(T), int(T + 3 * M) + 1, 20):               # a pass every 20 s, the check each minute
        keeper.run_pass(float(now))
    assert [looks[T + m * M]["state"] for m in range(4)] == ["passing", "passing", "step", "step"]
    assert [looks[T + m * M]["told"] for m in range(4)] == [None, None, "alarm", None]
    [(target, message, _)] = world.sent
    assert target == PRIMARY and message.startswith(
        f"Engine check writes: ENGINE STEP FAILING: oc-engine passes (pass 7 at {oc_engine._hhmm(T + 2 * M)}), but its "
        f"seats step has raised at every look since {oc_engine._hhmm(T + M)} (1 minute): inbox:batch: ImportError: "
        "cannot import name 'prose_flag' from 'oc_common' (/repo/scripts/oc_common.py).")
    monkeypatch.setattr(batch, "advance", lambda *a, **k: None)    # restarted: it loads the code on disk, which runs
    world.unit = unit(since=T + 3 * M + 30)
    keeper = a_keeper(seats)
    for now in range(int(T + 4 * M), int(T + 5 * M) + 1, 20):
        keeper.run_pass(float(now))
    assert (looks[T + 4 * M]["state"], looks[T + 4 * M]["told"]) == ("step", None)   # its first beat: the old error
    assert (looks[T + 5 * M]["state"], looks[T + 5 * M]["told"]) == ("passing", "recovery")
    assert len(world.sent) == 2 and world.sent[1][1].startswith(
        f"Engine check writes: ENGINE BACK: oc-engine's steps run clean again (pass 14 at {oc_engine._hhmm(T + 5 * M)}); "
        f"its seats step raised at every look for {oc_engine._minutes(4 * M - 1)}")
    assert inbox_items() == {}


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


def test_a_hung_or_unreadable_keepers_alarm_carries_the_one_capture_then_restart_command(world):
    """[ap:16HJLP]: before a hung keeper is restarted, what it is stuck on is saved. The alarm names one command that
    captures first, then restarts; a keeper with no process to capture keeps its own remedy."""
    from engine.capture import default_folder
    from oc_steer import MANAGER_CAP
    for kind in ("hung", "unreadable"):
        text = oc_engine.drill(kind, T, patience=QUICK)["text"]
        fix = [line for line in text.splitlines() if "engine restart" in line]
        assert len(fix) == 1 and fix[0].startswith(f"Capture it, then restart it, in one command: "
                                                   f"{oc_engine.LAUNCHER} engine restart")
        assert str(default_folder()) in fix[0] and "sudo systemctl restart oc-engine" in fix[0]
        assert "stacks" in fix[0] and "asyncio tasks" in fix[0] and "why the capture failed" in fix[0]
        assert len(text) <= MANAGER_CAP - 300          # the send's cap, with room for a long store error
    for kind, remedy in (("stopped", "sudo systemctl restart oc-engine"),
                         ("restarting", "sudo systemctl restart oc-engine"),
                         ("frozen", "sudo systemctl thaw oc-engine")):
        text = oc_engine.drill(kind, T, patience=QUICK)["text"]
        assert remedy in text and "engine restart" not in text
    assert world.sent == []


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
    import oc_native
    # A clean native reading: this look must never read the live host, /proc or a verdict file, and must start nothing.
    monkeypatch.setattr(oc_native, "reading",
                        lambda **_: {"schema": 1, "at": 0.0, "inventory": "test", "items": [], "unread": [],
                                     "runtimes": {}})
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

def test_install_writes_the_checks_timer_beside_the_keeper_and_starts_only_the_timers():
    service = oc_engine.unit_text("oc-engine-check.service", user="dan", home="/home/dan")
    assert "Type=oneshot" in service and "User=dan" in service and "Environment=HOME=/home/dan" in service
    canonical = oc_engine.stable_entry("scripts/oc.sh", origin=oc_engine.__file__)
    assert f'ExecStart=/bin/bash "{canonical}" engine check' in service and "@" not in service
    assert "/var/lib/opencode-companion/runtime" not in service
    timer = oc_engine.unit_text("oc-engine-check.timer")
    assert "OnCalendar=*-*-* *:*:00" in timer and "WantedBy=timers.target" in timer
    commands = oc_engine.install_commands()
    assert [c[3] for c in commands if c[2] == "tee"] == [f"/etc/systemd/system/{n}" for n in oc_engine.UNITS]
    assert commands[-3:] == [["sudo", "-n", "systemctl", "enable", "oc-engine.service"],
                             ["sudo", "-n", "systemctl", "enable", "--now", "oc-engine-check.timer"],
                             ["sudo", "-n", "systemctl", "enable", "--now", "oc-engine-daily.timer"]]
    import oc_tripwire
    assert "oc-engine-check" not in oc_tripwire.DEFAULT_TIMERS["system"]   # a halt leaves it reading the freeze


def test_unit_state_is_one_systemctl_reading(monkeypatch):
    shown = ("LoadState=loaded\nUnitFileState=enabled\nActiveState=active\nSubState=running\nFreezerState=frozen\n"
             "NRestarts=3\nResult=success\nActiveEnterTimestamp=@1796094811\nExecMainExitTimestamp=\n"
             "ExecMainStatus=0\nMainPID=772125\n")
    calls = []
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda argv, **k: calls.append(argv) or
                        subprocess.CompletedProcess(argv, 0, shown, ""))
    assert oc_engine.unit_state() == {"installed": True, "enabled": "enabled", "active": "active", "sub": "running",
                                      "frozen": True, "restarts": 3, "result": "success", "since": 1796094811.0,
                                      "started": None, "exited": None, "status": None, "main_pid": 772125}
    assert calls[0][:4] == ["systemctl", "show", "oc-engine.service", "--timestamp=unix"]
    assert {"ExecMainExitTimestamp", "ExecMainStatus", "Result"} <= set(calls[0][-1].split("=", 1)[1].split(","))
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(
        argv, 0, "LoadState=loaded\nResult=exit-code\nExecMainExitTimestamp=@1796584292\nExecMainStatus=1\n", ""))
    ended = oc_engine.unit_state("oc-vitals.service")                     # a oneshot's last run: when and how it ended
    assert (ended["result"], ended["exited"], ended["status"]) == ("exit-code", 1796584292.0, 1)
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(
        argv, 0, "LoadState=not-found\nActiveState=inactive\nNRestarts=0\nActiveEnterTimestamp=\nMainPID=0\n", ""))
    reading = oc_engine.unit_state("oc-engine-check.timer")
    assert reading["installed"] is False and reading["main_pid"] is None      # no main process: none, never pid 0


# ---------------------------------------------------------------------------------------------- the background jobs

DAY = 86400.0
hhmm = oc_engine._hhmm


def timer_job(good=None, bad=None, *, failed=0, since=None, result="exit-code", more=False, running=None,
              timer="active", enabled="enabled", positions=None):
    """What job_readings says of one timer's job: its service (a run going since `running`), its timer, and its runs
    as systemd's journal records them (the last good one, the newest failure, the failures since the last good one)."""
    seen = {"service": {"installed": True, "enabled": "static", "active": "activating" if running else "inactive",
                        "sub": "start" if running else "dead", "restarts": 0, "result": "success", "since": None,
                        "started": running},
            "timer": {"installed": True, "enabled": enabled, "active": timer, "sub": "waiting", "restarts": 0,
                      "result": "success", "since": T - 2 * DAY}}
    if timer == "active":
        seen["runs"] = {"last_good": good, "last_failure": bad, "result": result if bad else None, "failed": failed,
                        "failing_since": since, "more": more}
        if positions is not None:
            seen["positions"] = positions
    return seen


def service_job(active="active", sub="running", *, restarts=0, since=T - 3600, enabled="enabled", error=None):
    """What job_readings says of a service that runs continuously."""
    if error:
        return {"service": {"installed": None, "enabled": "?", "active": "?", "error": error}}
    return {"service": {"installed": True, "enabled": enabled, "active": active, "sub": sub, "restarts": restarts,
                        "result": "success" if active == "active" else "exit-code",
                        "since": since if active == "active" else None, "started": since}}


def watch(w, now, **kw) -> dict:
    """One look with the keeper passing (its beat 30 s before): only the jobs can be told."""
    beat(now - 30)
    return look(w, now, **kw)


def test_a_job_whose_runs_keep_failing_is_told_once_and_once_more_when_it_runs_well_again(world, monkeypatch, capsys):
    """[ap:ZHTJD0], the case [ap:HCZKX0]: oc-export failed 744 times in 35 hours and nothing told anyone, each tick
    clearing the last failure (systemctl --failed stayed empty). systemd's journal keeps every run's end, so the check
    sees them: told when every run for fifteen minutes has failed, never again while they fail, and once more when its
    runs have passed fifteen quiet minutes. Today's check, watching the keeper alone, stays silent here."""
    first = T - 14 * M
    world.jobs = {"oc-export": timer_job(T - 15 * M, T - 30, failed=14, since=first)}
    watch(world, T)
    assert world.sent == []                                                 # fourteen minutes: not yet
    world.jobs = {"oc-export": timer_job(T - 15 * M, T + M - 30, failed=15, since=first)}
    result = watch(world, T + M)
    assert len(world.sent) == 1, "a job failing fifteen minutes and the check silent: the report's case"
    assert result["jobs"]["oc-export"] == "failing" and result["jobs_told"] == [("oc-export", "alarm")]
    [(target, message, delivery)] = world.sent
    assert target == PRIMARY and delivery == "steer" and message.startswith(
        "Engine check writes: BACKGROUND JOB FAILING: oc-export (nexus-data, every program in Git, every minute): every "
        f"run since {hhmm(first)} has failed (15 runs in 15 minutes; the newest at {hhmm(T + M - 30)}: exit-code); its "
        f"last good run was at {hhmm(T - 15 * M)}.")
    for words in ("journalctl -u oc-export -n 50", "oc.sh export status", "its row on ✅ A HEALTHY SYSTEM [ap:813C0E]",
                  "tells you once more when it runs well again"):
        assert words in message
    assert message.endswith("(from Engine check, not Dan)") and inbox_items() == {}
    for minute in range(2, 40):                                             # it keeps failing: told once
        world.jobs = {"oc-export": timer_job(T - 15 * M, T + minute * M - 30, failed=14 + minute, since=first)}
        assert watch(world, T + minute * M)["jobs_told"] == []
    last_bad = T + 39 * M - 30
    for minute in range(40, 54):                                            # it passes again: fifteen quiet minutes
        world.jobs = {"oc-export": timer_job(T + minute * M - 20, last_bad)}
        assert watch(world, T + minute * M)["jobs"]["oc-export"] == "watching"
    assert len(world.sent) == 1
    world.jobs = {"oc-export": timer_job(T + 54 * M - 20, last_bad)}
    result = watch(world, T + 54 * M)
    assert result["jobs_told"] == [("oc-export", "recovery")] and len(world.sent) == 2
    assert world.sent[1][1].startswith(
        "Engine check writes: BACKGROUND JOB BACK: oc-export (nexus-data, every program in Git, every minute) runs well "
        f"again (its last good run {hhmm(T + 54 * M - 20)}), after 67 minutes ({hhmm(first)} to "
        f"{hhmm(T + 54 * M - 20)}; it was failing).")
    for minute in (55, 56):
        world.jobs = {"oc-export": timer_job(T + minute * M - 20, last_bad)}
        assert watch(world, T + minute * M)["jobs"]["oc-export"] == "ok"
    assert len(world.sent) == 2 and oc_engine.recall()["jobs"]["oc-export"]["outage"] is None
    memory = oc_engine.recall()["jobs"]["oc-export"]
    assert memory["last_alarm"]["outcome"] == memory["last_recovery"]["outcome"] == "delivered"
    world.jobs = {"oc-export": timer_job(T + 56 * M - 20, T + 72 * M - 30, failed=15, since=T + 57 * M)}
    watch(world, T + 72 * M)                                                # failing again: a new outage, told
    assert len(world.sent) == 3 and world.sent[2][1].startswith("Engine check writes: BACKGROUND JOB FAILING")
    monkeypatch.setattr(oc_engine, "unit_state", lambda name=None, **k: {**world.unit, "installed": True})
    monkeypatch.setattr(oc_engine.time, "time", lambda: T + 72 * M)
    oc_engine.main(["status"])
    shown = capsys.readouterr().out
    assert f"Jobs: {len(oc_engine.JOBS) - 1} off · 1 failing (the background jobs of ✅ A HEALTHY SYSTEM [ap:813C0E]" \
        in shown
    assert f"  oc-export: failing · every run since {hhmm(T + 57 * M)} has failed (15 runs in 15 minutes;" in shown
    assert ", told Manager-Session-345 at 2027-01-15 09:12:00 UTC" in shown


def test_one_failed_run_of_a_frequent_job_is_never_told_and_the_one_run_of_a_daily_job_is(world):
    """Two in a row make a frequent job's failure (its next run is minutes away); a daily job's one run is its day."""
    one = T - 16 * M                                    # oc-history-capture's run at 07:44 failed; its next not over
    world.jobs = {"oc-history-capture": timer_job(T - 31 * M, one, failed=1, since=one)}
    for minute in (0, 1):
        assert watch(world, T + minute * M)["jobs"]["oc-history-capture"] == "watching"
    world.jobs = {"oc-history-capture": timer_job(T + 2 * M, one)}           # its next run passed
    assert watch(world, T + 2 * M)["jobs"]["oc-history-capture"] == "ok"    # fifteen quiet minutes already
    daily = T + 3 * M
    world.jobs["wsl-backup-daily"] = timer_job(T - DAY, daily, failed=1, since=daily)
    assert watch(world, T + 17 * M)["jobs"]["wsl-backup-daily"] == "watching" and world.sent == []
    result = watch(world, T + 18 * M)
    assert result["jobs_told"] == [("wsl-backup-daily", "alarm")] and world.sent[0][1].startswith(
        "Engine check writes: BACKGROUND JOB FAILING: wsl-backup-daily (the daily base and local Git set, daily; "
        f"on success triggers wsl-backup-library.service): every run since {hhmm(daily)} has failed "
        f"(1 run in 15 minutes; the newest at {hhmm(daily)}: "
        f"exit-code); its last good run was at 2027-01-14 08:00 UTC.")
    world.jobs["oc-history-capture"] = timer_job(T + 17 * M, T + 10 * M, failed=0)  # a later blip, passed since
    assert watch(world, T + 19 * M)["jobs"]["oc-history-capture"] == "watching" and len(world.sent) == 1


def test_a_run_that_hangs_is_told_and_a_timer_switched_off_or_a_halt_keeps_a_job_quiet(world):
    world.jobs = {"oc-export": timer_job(T - 62 * M, running=T - 61 * M)}   # a run going an hour, none ended well
    assert watch(world, T)["jobs"]["oc-export"] == "hung"
    [(_, message, _)] = world.sent
    assert message.startswith(
        "Engine check writes: BACKGROUND JOB HUNG: oc-export (nexus-data, every program in Git, every minute): a run has "
        f"been going since {hhmm(T - 61 * M)} (61 minutes), and none has ended well since {hhmm(T - 62 * M)}.")
    world.jobs = {"oc-export": timer_job(timer="inactive", enabled="disabled")}   # `oc.sh export timer --off`
    result = watch(world, T + M)
    assert result["jobs"]["oc-export"] == "off" and "switched off (disabled)" in oc_engine.recall()["jobs"][
        "oc-export"]["reason"] and len(world.sent) == 1
    world.jobs = {"oc-export": timer_job(timer="inactive")}                  # enabled, but its timer stopped
    assert watch(world, T + 2 * M)["jobs"]["oc-export"] == "watching"
    assert watch(world, T + 7 * M)["jobs"]["oc-export"] == "stopped" and len(world.sent) == 1   # the same outage
    world.halt.write_text(json.dumps({"state": "halted", "incident": "20270115T090000Z",
                                      "since": "2027-01-15T09:00:00Z"}), encoding="utf-8")
    world.jobs = {"wsl-backup-6h": timer_job(T - DAY, T, failed=1, since=T)}   # the halt stops the timers: quiet
    for minute in (20, 40):
        assert watch(world, T + minute * M)["jobs"]["wsl-backup-6h"] == "halted"
    assert len(world.sent) == 1


def test_the_exporters_bookmark_standing_through_an_hour_of_its_runs_is_told_and_once_more_when_it_moves(world):
    """The silent twin of [ap:HCZKX0]: every run passes, but the bookmark does not move while the journal grows past it.
    Only an hour of runs ending counts, so a long nightly sweep (one run) is never it; a caught-up bookmark never is."""
    caught_up = {"cursor": "activity-2027-01.jsonl:1000", "end": "activity-2027-01.jsonl:1000"}
    for minute in (0, 70, 140):
        world.jobs = {"oc-export": timer_job(T + minute * M - 20, positions=caught_up)}
        assert watch(world, T + minute * M)["jobs"]["oc-export"] == "ok"
    behind, start = {"cursor": "activity-2027-01.jsonl:1000", "end": "activity-2027-01.jsonl:9000"}, T + 150 * M
    for minute in (0, 30, 60):
        world.jobs = {"oc-export": timer_job(start + minute * M - 20, positions=behind)}
        assert watch(world, start + minute * M)["jobs"]["oc-export"] == "ok"
    world.jobs = {"oc-export": timer_job(start + 61 * M - 20, positions=behind)}
    assert watch(world, start + 61 * M)["jobs"]["oc-export"] == "stuck"
    [(_, message, _)] = world.sent
    assert message.startswith(
        "Engine check writes: BACKGROUND JOB STUCK: oc-export (nexus-data, every program in Git, every minute): its runs "
        f"end, but its bookmark in the write journal has not moved since {hhmm(start)} (61 minutes) while the journal "
        "grew past it: what was written since is not in Git.")
    moved = {"cursor": "activity-2027-01.jsonl:9000", "end": "activity-2027-01.jsonl:9400"}
    world.jobs = {"oc-export": timer_job(start + 62 * M - 20, positions=moved)}
    assert watch(world, start + 62 * M)["jobs_told"] == [("oc-export", "recovery")]
    assert world.sent[1][1].startswith("Engine check writes: BACKGROUND JOB BACK: oc-export") and "it was stuck" in \
        world.sent[1][1]
    world.jobs = {"oc-export": timer_job(start + 63 * M - 20, positions={"error": "AttributeError: no cursor"})}
    result = watch(world, start + 63 * M)                                     # its reader broke: said, never an alarm
    assert result["jobs"]["oc-export"] == "ok" and len(world.sent) == 2
    assert "its bookmark cannot be read (AttributeError: no cursor)" in oc_engine.recall()["jobs"]["oc-export"]["reason"]


def test_a_service_that_stays_down_five_minutes_is_told_once_and_once_more_when_it_runs(world):
    world.jobs = {"oc-tripwire": service_job("failed", "failed")}
    for minute in range(5):
        assert watch(world, T + minute * M)["jobs"]["oc-tripwire"] == "watching"
    assert watch(world, T + 5 * M)["jobs"]["oc-tripwire"] == "down" and world.sent[0][1].startswith(
        "Engine check writes: BACKGROUND JOB DOWN: oc-tripwire (the WSL sentinel watcher, continuous): it is not "
        f"running since {hhmm(T)}: its unit reads failed (failed, exit-code).")
    assert "systemctl status oc-tripwire" in world.sent[0][1]
    world.jobs = {"oc-tripwire": service_job(since=T + 9 * M - 10)}
    assert watch(world, T + 9 * M)["jobs_told"] == [("oc-tripwire", "recovery")]
    assert world.sent[1][1].startswith(
        "Engine check writes: BACKGROUND JOB BACK: oc-tripwire (the WSL sentinel watcher, continuous) runs well again "
        f"(running since {hhmm(T + 9 * M - 10)}), after 8 minutes ({hhmm(T)} to {hhmm(T + 9 * M - 10)}; it was down).")
    for minute in range(10, 17):                                            # a crash loop: restarts at every look
        world.jobs = {"oc-memory-cap-watch": service_job(restarts=minute, since=T + minute * M - 5)}
        watch(world, T + minute * M)
    assert len(world.sent) == 3 and "BACKGROUND JOB DOWN: oc-memory-cap-watch" in world.sent[2][1]
    assert "systemd keeps restarting it (16 automatic restarts so far)" in world.sent[2][1]


def test_jobs_told_at_one_look_are_one_message_and_a_long_one_is_told_in_brief(world):
    world.jobs = {"wsl-backup-daily": timer_job(T - DAY, T - 15 * M, failed=1, since=T - 15 * M),
                  "oc-history-capture": timer_job(T - 31 * M, T - M, failed=2, since=T - 15 * M)}
    result = watch(world, T)
    assert result["jobs_told"] == [("oc-history-capture", "alarm"), ("wsl-backup-daily", "alarm")]
    [(_, message, _)] = world.sent
    assert "BACKGROUND JOB FAILING: oc-history-capture" in message and "\n\nBACKGROUND JOB FAILING: wsl-backup-daily" \
        in message
    down = "unreadable (SubprocessError: Failed to connect to bus: No medium found)"   # the user manager unreachable
    world.jobs = {job.unit: service_job(error=down) for job in oc_engine.JOBS if job.user}
    watch(world, T + M)
    result = watch(world, T + 6 * M)
    assert len(result["jobs_told"]) == 7 and len(world.sent) == 2
    message = world.sent[1][1]
    assert message.startswith("Engine check writes: BACKGROUND JOBS: 7 to tell at once, in brief (")
    assert "engine status gives each in full" in message
    assert f"- oc-phone-links: UNREADABLE since {hhmm(T + M)}" in message and "--user for a user unit" in message
    import oc_steer
    assert len(message.split("Engine check writes: ", 1)[1]) <= oc_steer.MANAGER_CAP + 100


def test_job_runs_reads_systemds_own_records_by_their_catalogued_ids(monkeypatch):
    def journal(*rows):
        return "".join(json.dumps({"__REALTIME_TIMESTAMP": str(int(t * 1e6)), "MESSAGE_ID": mid,
                                   **({"UNIT_RESULT": word} if word else {})}) + "\n" for t, mid, word in rows)
    good, bad = oc_engine.SUCCEEDED[False], oc_engine.FAILED
    calls, answers = [], [journal((T - 10 * M, good, None), (T - 5 * M, bad, "exit-code"), (T - 4 * M, bad, "timeout"))]
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda argv, **k: calls.append(argv) or
                        subprocess.CompletedProcess(argv, 0, answers.pop(0), ""))
    assert oc_engine.job_runs("oc-export.service") == {"last_good": T - 10 * M, "last_failure": T - 4 * M,
                                                       "result": "timeout", "failed": 2, "failing_since": T - 5 * M,
                                                       "more": False}
    assert calls[0][:2] == ["journalctl", "--no-pager"] and {"_PID=1", "UNIT=oc-export.service", f"MESSAGE_ID={good}",
                                                             f"MESSAGE_ID={bad}", "200"} <= set(calls[0])
    monkeypatch.setattr(oc_engine, "RUNS_READ", 3)                          # every run read failed: one read more
    answers[:] = [journal((T - 3 * M, bad, "exit-code"), (T - 2 * M, bad, "exit-code"), (T - M, bad, "exit-code")),
                  journal((T - DAY, oc_engine.SUCCEEDED[True], None))]
    runs = oc_engine.job_runs("oc-strands.service", user=True)
    assert (runs["last_good"], runs["failed"], runs["failing_since"], runs["more"]) == (T - DAY, 3, T - 3 * M, True)
    assert {"--user", "USER_UNIT=oc-strands.service", f"MESSAGE_ID={oc_engine.SUCCEEDED[True]}"} <= set(calls[1])
    assert calls[2][-1] == f"MESSAGE_ID={oc_engine.SUCCEEDED[True]}" and "1" in calls[2]
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(
        argv, 1, "", "Failed to open journal"))
    assert oc_engine.job_runs("oc-export.service")["error"].startswith("unreadable (SubprocessError: Failed to open")


def vitals_job(exited=None, *, result="success", status=0, running=None):
    """oc-vitals as job_readings reads it: LogLevelMax=notice keeps systemd's catalogued run messages out of its
    journal (job_runs finds none), while systemctl show still holds its last run's Result, exit time and status."""
    seen = timer_job(running=running)
    seen["service"].update(result=result, exited=exited, status=status if exited else None)
    return seen


def test_a_job_with_no_runs_in_its_journal_reads_systemds_own_last_result(world):
    """Manager-Session-368's false alarm from fa261a6d: oc-vitals ran well every minute, but its unit's LogLevelMax=notice
    keeps systemd's SUCCEEDED message out of the journal, so the check read 'no run has ended well' and told the
    primary BACKGROUND JOB LATE. Where the journal holds no run of a unit, systemd's own last result (Result,
    ExecMainExitTimestamp, ExecMainStatus) is its newest run; the journal stays the first source."""
    world.jobs = {"oc-vitals": vitals_job(T - 30)}
    result = watch(world, T)
    assert result["jobs"]["oc-vitals"] == "ok" and world.sent == []
    assert f"its last good run {oc_engine._when(T - 30, T)}" in oc_engine.recall()["jobs"]["oc-vitals"]["reason"]
    world.jobs = {"oc-vitals": vitals_job(running=T + M - 1)}              # a look while a run goes: systemd cleared
    assert watch(world, T + M)["jobs"]["oc-vitals"] == "ok" and world.sent == []   # it; the last good is remembered
    world.jobs = {"oc-vitals": vitals_job(T + 2 * M - 28, result="exit-code", status=1)}
    assert watch(world, T + 2 * M)["jobs"]["oc-vitals"] == "watching" and world.sent == []   # a failed run: watched
    world.jobs = {"oc-vitals": vitals_job(T + 3 * M - 28)}
    assert watch(world, T + 3 * M)["jobs"]["oc-vitals"] == "ok"           # passed again (systemd keeps its newest only)
    later = T + 3 * M + oc_engine._late(oc_engine.JOBS[1]) + M             # no run ends after that one: late, told
    world.jobs = {"oc-vitals": vitals_job()}
    assert watch(world, later)["jobs"]["oc-vitals"] == "late" and "BACKGROUND JOB LATE: oc-vitals" in world.sent[0][1]
    world.jobs = {"oc-export": timer_job(T - 3 * DAY, positions={"cursor": "a:1", "end": "a:1"})}
    world.jobs["oc-export"]["service"].update(exited=later - 20)             # a journal record is read first: its runs
    assert watch(world, later + M)["jobs"]["oc-export"] == "late"           # decide, never systemd's newest beside them


def test_a_user_units_reading_reaches_its_own_manager_and_runs_are_read_only_while_a_timer_runs(monkeypatch):
    seen = []
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)                     # as in the check's system unit
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda argv, **k: seen.append((argv, k.get("env"))) or
                        subprocess.CompletedProcess(argv, 0, "LoadState=loaded\nActiveState=active\n", ""))
    assert oc_engine.unit_state("oc-strands.timer", user=True)["active"] == "active"
    assert seen[0][0][:3] == ["systemctl", "--user", "show"]
    assert seen[0][1]["XDG_RUNTIME_DIR"] == f"/run/user/{oc_engine.os.getuid()}"
    states = {"oc-export.timer": "active", "oc-history-capture.timer": "inactive"}
    shown = []
    monkeypatch.setattr(oc_engine, "unit_state", lambda name, user=False: shown.append(name) or {
        "installed": True, "active": states.get(name, "active")})
    read = []
    monkeypatch.setattr(oc_engine, "job_runs", lambda name, user=False: read.append((name, user)) or {})
    monkeypatch.setattr(oc_engine, "export_positions", lambda: {"cursor": "a:1", "end": "a:2"})
    monkeypatch.setattr(oc_engine, "answer", lambda job: {"ok": True, "said": f"{job.unit} answers"})
    readings = oc_engine.job_readings()
    assert set(readings) == {job.unit for job in oc_engine.JOBS}
    assert ("oc-history-capture.service", False) not in read and ("oc-strands.service", True) in read
    assert readings["oc-export"]["positions"] == {"cursor": "a:1", "end": "a:2"}
    assert "positions" not in readings["oc-strands"] and "timer" not in readings["oc-tripwire"]
    parts = [job.unit for job in oc_engine.JOBS if job.answers]             # no systemd unit: asked, never systemd
    assert all(readings[unit] == {"answer": {"ok": True, "said": f"{unit} answers"}}
               for unit in parts if unit not in ("opencode", HEALTH) and not unit.startswith("tailscale-"))
    assert all(readings[f"tailscale-{port}"]["answer"] is readings["tailscale"]["answer"]
               for port in oc_engine.TAILSCALE_SERVE)
    assert readings[HEALTH]["answer"] is readings["claude-host"]["answer"]  # the host asked once: two rows judge it
    assert readings["opencode"] == {"answer": {"ok": True, "said": "opencode answers",
                                                "cpu_sample": {"error": "no OpenCode process PID has been read yet"}}}
    assert not any(name.rsplit(".", 1)[0] in parts for name in shown) and not any(n.split(".")[0] in parts
                                                                                  for n, _ in read)
    monkeypatch.setattr(oc_engine, "POSITIONS_WAIT", 0.05)                  # its Git on E: stalls: never held
    monkeypatch.setattr(oc_engine, "export_positions", lambda: oc_engine.time.sleep(1) or {"cursor": "late"})
    monkeypatch.setattr(oc_engine, "ANSWER_WAIT", 0.05)
    monkeypatch.setattr(oc_engine, "REAL_ANSWER_WAIT", 0.05)                # a host that never answers: never held
    monkeypatch.setattr(oc_engine, "answer", lambda job: oc_engine.time.sleep(1) or {"ok": True})
    slow = oc_engine.job_readings()
    assert slow["oc-export"]["positions"] == {"error": "no answer within 0.05 s"}
    assert slow["claude-host"] == {"answer": {"ok": False, "elapsed_s": 0.05,
                                              "said": "no real answer within 0.05 s"}}


# ---------------------------------------------------------------------------------------------- the parts with no unit

REFUSED = "nothing answers at 127.0.0.1:4096 (ConnectionRefusedError: [Errno 111] Connection refused)"


def part(ok=True, said=None):
    """What job_readings says of a part with no systemd unit (answer): whether it answered at this look."""
    return {"answer": {"ok": ok, "said": said or ("it takes a connection at 127.0.0.1:4096" if ok else REFUSED)}}


def test_a_part_with_no_systemd_unit_that_stops_answering_is_told_once_and_once_more_when_it_answers(world):
    """The unchanged connection-only Manager App row still uses its existing five-minute rule.
    The new real-answer rows have their own sustained FAILING_AFTER / CALM_AFTER coverage below."""
    world.jobs = {"manager-app": part(False)}
    seen = [watch(world, T + minute * M)["jobs"].get("manager-app") for minute in range(5)]
    assert world.sent == []
    result = watch(world, T + 5 * M)
    assert len(world.sent) == 1, "Manager App not answering for five minutes, and the check silent"
    assert seen == ["watching"] * 5 and result["jobs"]["manager-app"] == "down"
    assert result["jobs_told"] == [("manager-app", "alarm")]
    [(target, message, delivery)] = world.sent
    assert target == PRIMARY and delivery == "steer" and message.startswith(
        "Engine check writes: BACKGROUND JOB DOWN: manager-app (the Manager App, desktop and phone, 127.0.0.1:9911, "
        f"continuous): not seen running since {hhmm(T)}: {REFUSED}.\nLook: its row on ✅ A HEALTHY SYSTEM [ap:813C0E]: "
        "its read-only check, and the guide that brings it back\nThe engine check tells you once more when it runs "
        "well again.")
    assert "journalctl" not in message and message.endswith("(from Engine check, not Dan)") and inbox_items() == {}
    for minute in range(6, 9):                                              # still down: told once
        assert watch(world, T + minute * M)["jobs_told"] == []
    world.jobs = {"manager-app": part()}
    result = watch(world, T + 9 * M)
    assert result["jobs_told"] == [("manager-app", "recovery")] and len(world.sent) == 2
    assert world.sent[1][1].startswith(
        "Engine check writes: BACKGROUND JOB BACK: manager-app (the Manager App, desktop and phone, 127.0.0.1:9911, "
        f"continuous) runs well again (seen running again {hhmm(T + 9 * M)}), after 9 minutes ({hhmm(T)} to "
        f"{hhmm(T + 9 * M)}; it was down).")
    assert watch(world, T + 10 * M)["jobs"]["manager-app"] == "ok" and len(world.sent) == 2
    assert oc_engine.recall()["jobs"]["manager-app"]["reason"] == "it takes a connection at 127.0.0.1:4096"


def test_a_windows_tasks_file_gone_stale_is_told_and_parts_down_at_one_look_are_one_message(world):
    """A Windows task is seen through the file it rewrites: the E: watcher's state.json every five minutes (oc.sh
    tripwire status reads it alive under 660 s), fresh within two of its periods and a minute. Stale for five minutes
    more is told, and so is a file never written; a task whose folder is not on this machine is off. A health call that
    never comes back is the part's fault, not the check's. Several parts down at one look are one message."""
    state = "/mnt/c/ProgramData/oc-tripwire/state.json"
    world.jobs = {"oc-tripwire-e": {"answer": {"written": T - 5 * M, "said": state}},
                  "wsl-backup-watchdog": {"answer": {"off": "/mnt/e/WSL-Backup/receipts is not here"}}}
    assert watch(world, T)["jobs"]["oc-tripwire-e"] == "ok"
    assert watch(world, T + 6 * M)["jobs"]["oc-tripwire-e"] == "ok"           # 11 minutes old: still its limit
    assert watch(world, T + 7 * M)["jobs"]["oc-tripwire-e"] == "watching"
    result = watch(world, T + 12 * M)
    assert result["jobs_told"] == [("oc-tripwire-e", "alarm")] and world.sent[0][1].startswith(
        "Engine check writes: BACKGROUND JOB DOWN: oc-tripwire-e (the E: sentinel watcher, a Windows task, its "
        f"heartbeat every 5 minutes): not seen running since {hhmm(T + 7 * M)}: its {state} was last written "
        f"{hhmm(T - 5 * M)}.")
    assert result["jobs"]["wsl-backup-watchdog"] == "off"                     # not set up here: never told
    world.jobs["oc-tripwire-e"] = {"answer": {"written": T + 13 * M - 20, "said": state}}   # it beats again
    assert watch(world, T + 13 * M)["jobs_told"] == [("oc-tripwire-e", "recovery")] and len(world.sent) == 2
    never = "/mnt/e/WSL-Backup/receipts/watchdog-last.json"
    world.jobs.update({"wsl-backup-watchdog": {"answer": {"written": None, "said": never}},
                       "payload-proxy": part(False, "nothing answers at 127.0.0.1:4097 (TimeoutError: timed out)"),
                        "manager-app": {"answer": {"error": "no answer within 6 s"}}})
    for minute in range(20, 25):
        watch(world, T + minute * M)
    assert len(world.sent) == 2 and oc_engine.recall()["jobs"]["manager-app"]["state"] == "watching"
    result = watch(world, T + 25 * M)
    assert sorted(result["jobs_told"]) == [("manager-app", "alarm"), ("payload-proxy", "alarm"),
                                           ("wsl-backup-watchdog", "alarm")]
    assert len(world.sent) == 3                                               # three parts down: one message
    message = world.sent[2][1]
    assert f"not seen running since {hhmm(T + 20 * M)}: it has never written {never}" in message or \
        f"- wsl-backup-watchdog: DOWN since {hhmm(T + 20 * M)}" in message
    for unit in ("manager-app", "payload-proxy", "wsl-backup-watchdog"):
        assert unit in message


def test_answer_reads_the_fact_a_person_checks_and_sends_nothing_on_a_port(tmp_path, monkeypatch):
    """Other port probes still send no bytes: especially the proxy, which could forward a request upstream.
    Windows task files retain their mtime check. Real-answer watchdogs are exercised by the fakes below."""
    import os
    import socket
    rows = {job.unit: job.answers for job in oc_engine.JOBS if job.answers}
    assert rows == {"opencode": "opencode", "payload-proxy": "127.0.0.1:4097", "manager-app": "127.0.0.1:9911",
                    "tailscale": "tailscale", "tailscale-443": "tailscale", "tailscale-8501": "tailscale",
                    "tailscale-8505": "tailscale",
                    "claude-host": "claude-host", HEALTH: "claude-host", "nexus-daemon": "workflowy",
                    "workflowy-tab": "workflowy-tab", "native-surface": "native-surface",
                    "oc-tripwire-e": "file:/mnt/c/ProgramData/oc-tripwire/state.json",
                    "wsl-backup-watchdog": "file:/mnt/e/WSL-Backup/receipts/watchdog-last.json"}
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    port = listener.getsockname()[1]
    door = oc_engine.Job("payload-proxy", "a port", answers=f"127.0.0.1:{port}")
    assert oc_engine.answer(door) == {"ok": True, "said": f"it takes a connection at 127.0.0.1:{port}"}
    listener.settimeout(5)
    taken, _ = listener.accept()
    taken.settimeout(5)
    assert taken.recv(64) == b""                                              # not one byte sent on it
    taken.close()
    listener.close()
    refused = oc_engine.answer(door)
    assert refused["ok"] is False and refused["said"].startswith(
        f"nothing answers at 127.0.0.1:{port} (ConnectionRefusedError:")
    folder = tmp_path / "oc-tripwire"
    task = oc_engine.Job("oc-tripwire-e", "x", 5 * M, answers=f"file:{folder / 'state.json'}")
    assert oc_engine.answer(task) == {"off": f"{folder} is not here: not set up on this machine"}
    folder.mkdir()
    assert oc_engine.answer(task) == {"written": None, "said": str(folder / "state.json")}
    (folder / "state.json").write_text("{}", encoding="utf-8")
    os.utime(folder / "state.json", (T, T))
    assert oc_engine.answer(task) == {"written": T, "said": str(folder / "state.json")}


# ---------------------------------------------------------------------------------------------- real-answer watchdogs

@pytest.fixture
def health_server(monkeypatch):
    """A real local socket and HTTP response, never the running daemon or OpenCode."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import oc_client
    import oc_view

    fake = SimpleNamespace(mode="good", requests=[], release=threading.Event(), pid=4242)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            fake.requests.append((self.path, self.headers.get("Authorization")))
            if fake.mode == "silent":
                fake.release.wait()
                return
            body = json.dumps({"data": {"pid": fake.pid}} if self.path == "/api/info" else
                              {"instance_id": "fake daemon", "pid": fake.pid}).encode()
            if fake.mode == "malformed":
                body = b"not JSON"
            if fake.mode == "wrong shape":
                body = b"{}"
            self.send_response(503 if fake.mode == "http error" else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if fake.mode == "headers only":
                fake.release.wait()
                return
            try:
                if fake.mode == "trickle":
                    for byte in body:
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                        if fake.release.wait(0.02):
                            break
                else:
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(oc_client, "OPENCODE_BASE", base)
    monkeypatch.setattr(oc_client, "auth_header", lambda: "Basic fake test auth")
    monkeypatch.setattr(oc_view, "_mcp_url", lambda: base + "/mcp")
    monkeypatch.setattr(oc_view, "_token", lambda: "fake test bearer")
    monkeypatch.setattr(oc_engine, "REAL_ANSWER_WAIT", 0.12)
    try:
        yield fake
    finally:
        fake.release.set()
        server.shutdown()
        server.server_close()
        thread.join()


def watchdog(name):
    return next(job for job in oc_engine.JOBS if job.unit == name)


@pytest.mark.parametrize("name, path, auth", [
    ("opencode", "/api/info", "Basic fake test auth"),
    ("nexus-daemon", "/mcp/_nexus/drain", "Bearer fake test bearer"),
])
def test_real_requests_answer_in_time_with_auth_and_record_latency(health_server, monkeypatch, name, path, auth):
    job = watchdog(name)
    monkeypatch.setattr(oc_engine, "JOBS", (job,))
    monkeypatch.setattr(oc_engine, "process_cpu", lambda *args: {"error": "fake proc is not present"})
    heard = oc_engine.job_readings()[name]["answer"]
    assert heard["ok"] is True and 0 <= heard["elapsed_s"] < oc_engine.REAL_ANSWER_WAIT
    assert health_server.requests == [(path, auth)]
    assert "answered in" in heard["said"]
    verdict = oc_engine.judge_jobs(T, {name: {"answer": heard}}, None, {})[name]
    assert verdict["state"] == "ok" and verdict["kind"] is None


@pytest.mark.parametrize("name", ["opencode", "nexus-daemon"])
@pytest.mark.parametrize("mode", ["silent", "headers only", "trickle", "malformed", "wrong shape", "http error"])
def test_accepting_connections_or_headers_is_not_a_real_answer(health_server, monkeypatch, name, mode):
    """The complete response must arrive within the same deadline, including a body trickled below the idle timeout."""
    import time
    health_server.mode = mode
    job = watchdog(name)
    monkeypatch.setattr(oc_engine, "JOBS", (job,))
    monkeypatch.setattr(oc_engine, "process_cpu", lambda *args: {"error": "fake proc is not present"})
    began = time.monotonic()
    heard = oc_engine.job_readings()[name]["answer"]
    assert time.monotonic() - began < 1
    assert heard["ok"] is False and heard["elapsed_s"] >= 0
    assert health_server.requests, "the real request must reach the accepting fake, not stop at a TCP connection"
    assert "fake test bearer" not in str(heard) and "Basic fake test auth" not in str(heard)
    first = oc_engine.judge_jobs(T, {name: {"answer": heard}}, None, {})[name]
    assert first["state"] == "watching" and first["kind"] is None
    later = oc_engine.judge_jobs(T + oc_engine.FAILING_AFTER, {name: {"answer": heard}},
                                None, {name: first["carry"]})[name]
    assert later["state"] == "down" and later["kind"] == "down"


def put_proc(root, pid, *, comm="claude", argv=b"/bin/claude\0-p\0", ticks=120, start=10):
    path = root / str(pid)
    path.mkdir(exist_ok=True)
    (path / "comm").write_text(comm + "\n", encoding="utf-8")
    (path / "cmdline").write_bytes(argv)
    # stat fields 3 onward: names can contain spaces and right parentheses.
    fields = ["S"] + ["0"] * 19
    fields[11], fields[12], fields[19] = str(ticks), "0", str(start)
    (path / "stat").write_text(f"{pid} (a process ) name) " + " ".join(fields), encoding="utf-8")
    return path


def test_claude_census_counts_native_processes_not_context_children_or_shell_mentions(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_engine, "PROC", tmp_path)
    put_proc(tmp_path, 1)
    put_proc(tmp_path, 2, comm="other title", argv=b"/bin/claude\0-p\0")
    put_proc(tmp_path, 3, comm="python3", argv=b"python3\0claude_context_mcp.py\0")
    put_proc(tmp_path, 4, comm="bash", argv=b"bash\0-c\0claude -p\0")
    (tmp_path / "5").mkdir()   # a process exits after the directory listing
    (tmp_path / "sys").mkdir()
    assert oc_engine.claude_processes() == 2


def collection_record(**changes):
    """A natively settled owner with the host's existing collection metadata."""
    return {"owner": "host", "state": "ready", "native_session_state": "idle", "primary_turn_open": False,
            "background_level_known": True, "collection_eligible": True, "collection_check_in_progress": False,
            "settled_age_seconds": 0, "collection_threshold_seconds": 10800, **changes}


def test_claude_answer_reads_one_live_population_for_policy_and_busy_idle_facts(tmp_path, monkeypatch):
    import oc_backend
    import claude_headless.client as client
    calls, connection = [], []

    def call(method, **params):
        calls.append((method, params))
        assert method == "live"
        return {"rows": [collection_record(id=f"cc-{i}", native_session_state="running" if i < 2 else "idle")
                         for i in range(12)], "has_more": True,
                "cursor": "page two"} if not params.get("cursor") else {
            "rows": [collection_record(id=f"cc-{i}") for i in range(12, 25)], "has_more": False, "cursor": None}

    # ask_live uses the host's question capability; the transport is the only fake edge here.
    monkeypatch.setattr(oc_backend, "connect", lambda **kw: connection.append(kw) or SimpleNamespace(
        call=call, health={"collection_cadence_seconds": 180}))
    monkeypatch.setattr(client, "_ask", lambda call, question, **params: call(question, **params))
    monkeypatch.setattr(oc_backend, "busy_sessions", lambda *a, **kw: pytest.fail("no second live inventory"))
    monkeypatch.setattr(oc_engine, "PROC", tmp_path)
    for pid in range(23):
        put_proc(tmp_path, pid)
    heard = oc_engine.answer(watchdog("claude-host"))
    assert heard["ok"] is True and (heard["processes"], heard["live"], heard["busy"]) == (23, 25, 2)
    assert (heard["idle"], heard["overdue"], heard["ineligible"], heard["ineligible_overdue"]) == (23, 0, 0, 0)
    assert heard["ineligible_refusals"] == []
    assert (heard["gap_against_live"], heard["gap_against_busy"]) == (-2, 21)
    assert connection == [{"require_seats": False, "wait": False}]
    assert [params.get("cursor") for _, params in calls] == [None, "page two"]
    assert all(params["fields"] == "record" and not params.get("role") for _, params in calls)
    judged = oc_engine.judge_jobs(T, {"claude-host": {"answer": heard}}, None, {})["claude-host"]
    assert judged["state"] == "ok" and "live excess -2; overdue 0; ineligible overdue 0 (0 ineligible); leaks 0" in judged["reason"]
    assert "busy/idle counts are not an alarm" in judged["reason"]


@pytest.mark.parametrize("changes, expected", [
    ({}, (0, 0, 0)),
    ({"settled_age_seconds": None}, (0, 0, 0)),
    ({"settled_age_seconds": 10979.9}, (0, 0, 0)),  # give the existing collector one full cadence
    ({"settled_age_seconds": 10980}, (1, 0, 0)),
    ({"settled_age_seconds": 50000, "collection_check_in_progress": True}, (0, 0, 0)),
    ({"settled_age_seconds": 50000, "pending_recovery": {"id": "recovery"}}, (0, 0, 0)),
    ({"settled_age_seconds": 50000, "background_tasks": {"task": {}}}, (0, 0, 0)),
    ({"settled_age_seconds": 50000, "background_level_known": False}, (0, 0, 0)),
    ({"settled_age_seconds": 50000, "owner": "unknown"}, (0, 0, 0)),
    # Stranded ineligible sessions: counted once settled, unblocked and at or past threshold + cadence.
    ({"settled_age_seconds": None, "collection_eligible": False, "collection_refusal": "no_settings_readback"}, (0, 1, 0)),
    ({"settled_age_seconds": 10979.9, "collection_eligible": False, "collection_refusal": "no_settings_readback"}, (0, 1, 0)),
    ({"settled_age_seconds": 10980, "collection_eligible": False,
      "collection_refusal": "unknown_env_names: CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS"}, (0, 1, 1)),
    ({"settled_age_seconds": 50000, "collection_eligible": False,
      "collection_refusal": "unknown_env_names: CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS"}, (0, 1, 1)),
    ({"settled_age_seconds": 50000, "collection_eligible": False, "collection_check_in_progress": True,
      "collection_refusal": "no_settings_readback"}, (0, 1, 0)),
    ({"settled_age_seconds": 50000, "collection_eligible": False, "pending_recovery": {"id": "recovery"},
      "collection_refusal": "no_settings_readback"}, (0, 1, 0)),
    ({"settled_age_seconds": 50000, "collection_eligible": False, "background_tasks": {"task": {}},
      "collection_refusal": "no_settings_readback"}, (0, 1, 0)),
    ({"settled_age_seconds": 50000, "collection_eligible": False, "background_level_known": False,
      "collection_refusal": "no_settings_readback"}, (0, 1, 0)),
    ({"settled_age_seconds": 50000, "collection_eligible": False, "owner": "unknown",
      "collection_refusal": "no_settings_readback"}, (0, 1, 0)),
    ({"settled_age_seconds": 50000, "collection_eligible": False, "native_session_state": "running",
      "collection_refusal": "no_settings_readback"}, (0, 1, 0)),
    ({"settled_age_seconds": 50000, "collection_eligible": False, "pending_message_uuids": ["m1"],
      "collection_refusal": "no_settings_readback"}, (0, 1, 0)),
])
def test_only_native_settlement_past_the_existing_collection_policy_is_overdue(monkeypatch, changes, expected):
    import oc_backend
    monkeypatch.setattr(oc_backend, "connect", lambda **kw: SimpleNamespace(
        call=lambda *a, **kw: None, health={"collection_cadence_seconds": 180}))
    monkeypatch.setattr(oc_backend, "question_pages", lambda *a, **kw: [collection_record(**changes)])
    monkeypatch.setattr(oc_engine, "claude_processes", lambda: 1)
    heard = oc_engine.answer(watchdog("claude-host"))
    assert heard["ok"] is True
    assert (heard["overdue"], heard["ineligible"], heard["ineligible_overdue"]) == expected
    if expected[2]:
        reason = changes["collection_refusal"]
        assert heard["ineligible_refusals"] == [{"reason": reason, "count": 1}]
        assert f"{reason} ×1" in heard["said"]
    else:
        assert heard["ineligible_refusals"] == []


@pytest.mark.parametrize("changes", [
    {"collection_eligible": None}, {"collection_threshold_seconds": None},
    {"collection_threshold_seconds": float("inf")}, {"settled_age_seconds": float("nan")},
    {"collection_eligible": False, "collection_threshold_seconds": None},
    {"collection_eligible": False, "settled_age_seconds": float("nan")},
    {"collection_eligible": False, "collection_check_in_progress": None},
])
def test_unreadable_collection_policy_is_not_a_zero_overdue_population(monkeypatch, changes):
    import oc_backend
    monkeypatch.setattr(oc_backend, "connect", lambda **kw: SimpleNamespace(
        call=lambda *a, **kw: None, health={"collection_cadence_seconds": 180}))
    monkeypatch.setattr(oc_backend, "question_pages", lambda *a, **kw: [collection_record(**changes)])
    heard = oc_engine.answer(watchdog("claude-host"))
    assert heard["ok"] is False and "overdue" not in heard and "ineligible_overdue" not in heard
    judged = oc_engine.judge_jobs(T, {"claude-host": {"answer": heard}}, None, {})["claude-host"]
    assert judged["state"] == "watching" and judged["kind"] is None


@pytest.mark.parametrize("bad", [
    {"ineligible": None}, {"ineligible": -1}, {"ineligible": True},
    {"ineligible_overdue": None}, {"ineligible_overdue": -1}, {"ineligible_overdue": True},
])
def test_unreadable_ineligible_counts_hold_the_episode_without_fabricating_zero(bad, monkeypatch):
    job = watchdog("claude-host")
    monkeypatch.setattr(oc_engine, "JOBS", (job,))
    heard = {"ok": True, "said": "fake host answers", "processes": 8, "live": 8, "busy": 1, "overdue": 0, **bad}
    judged = oc_engine.judge_jobs(T, {job.unit: {"answer": heard}}, None, {})[job.unit]
    assert judged["state"] == "watching" and judged["kind"] is None and "count is unreadable" in judged["reason"]


def test_a_failed_host_or_unreadable_count_is_not_zero_live_or_a_healthy_gap(monkeypatch):
    import oc_backend

    def gone(**kw):
        raise oc_backend.SeatError("the fake host is unavailable")
    monkeypatch.setattr(oc_backend, "connect", gone)
    heard = oc_engine.answer(watchdog("claude-host"))
    assert heard["ok"] is False and "live" not in heard and "processes" not in heard
    monkeypatch.setattr(oc_engine, "JOBS", (watchdog("claude-host"),))
    missing = oc_engine.judge_jobs(T, {"claude-host": part()}, None, {})["claude-host"]
    assert missing["state"] == "watching" and "count is unreadable" in missing["reason"]


@pytest.mark.parametrize("gap, state", [(19, "ok"), (20, "watching"), (21, "watching")])
def test_claude_excess_boundary_is_inclusive_and_not_an_immediate_ring(gap, state, monkeypatch):
    job = watchdog("claude-host")
    monkeypatch.setattr(oc_engine, "JOBS", (job,))
    heard = {"ok": True, "said": "the fake host answers", "processes": 8 + gap, "live": 8, "busy": 1, "overdue": 0}
    verdict = oc_engine.judge_jobs(T, {job.unit: {"answer": heard}}, None, {})[job.unit]
    assert verdict["state"] == state and verdict["kind"] is None


@pytest.mark.parametrize("native, live, overdue, ineligible_overdue, leaks", [
    (348, 347, 0, 0, 1),   # the reported incident: hundreds retained, almost no live excess
    (350, 350, 20, 0, 20),  # the host owns them, but its collector should have closed them
    (340, 350, 20, 0, 20),  # a negative live gap cannot cancel overdue owners
    (360, 350, 10, 0, 20),  # unowned processes and overdue owned processes are disjoint
    (350, 350, 0, 19, 19),  # below CLAUDE_PROCESS_EXCESS: still ok
    (350, 350, 0, 20, 20),  # stranded unblocked ineligible sessions alone trip the existing leak line
    (340, 350, 0, 20, 20),  # a negative live gap cannot cancel stranded ineligible sessions
    (355, 350, 5, 10, 20),  # live excess, eligible overdue and ineligible overdue are disjoint
])
def test_leak_population_is_live_excess_plus_policy_overdue_not_busy_retention(
        native, live, overdue, ineligible_overdue, leaks, monkeypatch):
    job = watchdog("claude-host")
    monkeypatch.setattr(oc_engine, "JOBS", (job,))
    heard = {"ok": True, "said": "fake host answers", "processes": native, "live": live, "busy": 17,
             "overdue": overdue, "ineligible": ineligible_overdue, "ineligible_overdue": ineligible_overdue}
    first = oc_engine.judge_jobs(T, {job.unit: {"answer": heard}}, None, {})[job.unit]
    later = oc_engine.judge_jobs(T + oc_engine.FAILING_AFTER, {job.unit: {"answer": heard}}, None,
                                 {job.unit: first["carry"]})[job.unit]
    assert later["state"] == ("down" if leaks >= 20 else "ok")
    assert later["carry"]["claude_count"]["leaks"] == leaks


def test_stranded_ineligible_sessions_count_as_leaks_and_name_top_refusal_reasons(world, monkeypatch):
    """Incident fixture ([ap:TAISCC]): 276 ineligible live sessions (119 unblocked past threshold + cadence, 100
    inside threshold, 57 blocked) count 119 as leaks, trip the existing alarm path and name why nothing collects them."""
    import oc_backend
    reason = "unknown_env_names: CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS"
    rows = (
        [collection_record(id=f"cc-s-{i}", collection_eligible=False, collection_refusal=reason,
                           settled_age_seconds=12000) for i in range(119)]
        + [collection_record(id=f"cc-f-{i}", collection_eligible=False,
                             collection_refusal="no_settings_readback", settled_age_seconds=600)
           for i in range(100)]
        + [collection_record(id=f"cc-b-{i}", collection_eligible=False,
                             collection_refusal="blocked_only_reason", settled_age_seconds=50000,
                             background_tasks={"t": {}} if i % 2 == 0 else None,
                             pending_recovery={"id": "r"} if i % 2 == 1 else None)
           for i in range(57)]
    )
    monkeypatch.setattr(oc_backend, "connect", lambda **kw: SimpleNamespace(
        call=lambda *a, **kw: None, health={"collection_cadence_seconds": 180}))
    monkeypatch.setattr(oc_backend, "question_pages", lambda *a, **kw: rows)
    monkeypatch.setattr(oc_engine, "claude_processes", lambda: 276)
    heard = oc_engine.answer(watchdog("claude-host"))
    assert heard["ok"] is True
    assert (heard["live"], heard["overdue"], heard["ineligible"], heard["ineligible_overdue"]) == (276, 0, 276, 119)
    assert heard["ineligible_refusals"] == [{"reason": reason, "count": 119}]
    assert f"276 ineligible (119 overdue: {reason} ×119)" in heard["said"]
    assert "no_settings_readback" not in heard["said"] and "blocked_only_reason" not in heard["said"]
    world.jobs = {"claude-host": {"answer": heard}, HEALTH: {"answer": heard}}
    for minute in range(15):
        result = watch(world, T + minute * M)
        assert result["jobs"]["claude-host"] == "watching" and result["jobs_told"] == []
    result = watch(world, T + 15 * M)
    assert result["jobs"]["claude-host"] == "down" and result["jobs_told"] == [("claude-host", "alarm")]
    assert result["jobs"][HEALTH] == "ok"
    message = world.sent[-1][1]
    assert f"{reason} ×119" in message and message.count(f"{reason} ×119") == 1
    assert "ineligible overdue 119 (276 ineligible); leaks 119" in message


def test_ineligible_refusal_ranking_keeps_top_two_reasons_and_handles_missing_refusal(monkeypatch):
    import oc_backend
    rows = (
        [collection_record(id=f"cc-a-{i}", collection_eligible=False, collection_refusal="cron_gate_open",
                           settled_age_seconds=20000) for i in range(10)]
        + [collection_record(id=f"cc-b-{i}", collection_eligible=False, collection_refusal="state_push_missing",
                             settled_age_seconds=20000) for i in range(6)]
        + [collection_record(id=f"cc-c-{i}", collection_eligible=False, collection_refusal="unknown_subtype: x",
                             settled_age_seconds=20000) for i in range(2)]
        + [collection_record(id="cc-none", collection_eligible=False, collection_refusal=None,
                             settled_age_seconds=20000)]
    )
    monkeypatch.setattr(oc_backend, "connect", lambda **kw: SimpleNamespace(
        call=lambda *a, **kw: None, health={"collection_cadence_seconds": 180}))
    monkeypatch.setattr(oc_backend, "question_pages", lambda *a, **kw: rows)
    monkeypatch.setattr(oc_engine, "claude_processes", lambda: len(rows))
    heard = oc_engine.answer(watchdog("claude-host"))
    assert heard["ineligible"] == 19 and heard["ineligible_overdue"] == 19
    assert heard["ineligible_refusals"] == [
        {"reason": "cron_gate_open", "count": 10},
        {"reason": "state_push_missing", "count": 6},
    ]
    assert "19 ineligible (19 overdue: cron_gate_open ×10, state_push_missing ×6 (+3 other))" in heard["said"]
    # Missing refusal text alone still names an explicit fallback reason.
    monkeypatch.setattr(oc_backend, "question_pages", lambda *a, **kw: [
        collection_record(id="cc-missing", collection_eligible=False, settled_age_seconds=20000)])
    monkeypatch.setattr(oc_engine, "claude_processes", lambda: 1)
    only_missing = oc_engine.answer(watchdog("claude-host"))
    assert only_missing["ineligible_refusals"] == [{"reason": "unspecified refusal", "count": 1}]
    assert "1 ineligible (1 overdue: unspecified refusal ×1)" in only_missing["said"]


def test_ineligible_overdue_growth_feeds_climb_retelling_and_recovery(world):
    reason = "unknown_env_names: CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS"
    for minute, stranded in enumerate((20, 21, 22)):
        world.jobs = host(300, live=300, busy=4, ineligible=276, ineligible_overdue=stranded,
                          ineligible_refusals=[{"reason": reason, "count": stranded}])
        watch(world, T + minute * M)
    reason_text = oc_engine.recall()["jobs"]["claude-host"]["reason"]
    assert "rising across 3 consecutive minute looks" in reason_text
    assert f"ineligible overdue 22 (276 ineligible: {reason} ×22); leaks 22" in reason_text
    for minute in range(3, 15):
        assert watch(world, T + minute * M)["jobs_told"] == []
    first = watch(world, T + 15 * M)
    assert first["jobs_told"] == [("claude-host", "alarm")]
    assert f"{reason} ×22" in world.sent[-1][1]
    world.jobs = host(300, live=300, busy=4, ineligible=276, ineligible_overdue=42,
                      ineligible_refusals=[{"reason": reason, "count": 42}])
    again = watch(world, T + 16 * M)
    assert again["jobs_told"] == [("claude-host", "alarm")]
    assert "42 Claude leaks now, 20 above the 22" in world.sent[-1][1]
    assert f"{reason} ×42" in world.sent[-1][1]
    world.jobs = host(300, live=300, busy=4, ineligible=0, ineligible_overdue=0)
    for minute in range(17, 31):
        assert watch(world, T + minute * M)["jobs_told"] == []
    recovered = watch(world, T + 31 * M)
    assert recovered["jobs_told"] == [("claude-host", "recovery")]


def test_normal_launch_growth_is_neither_a_climb_nor_a_retelling(world):
    count_alarm(world)  # 20 leaks already told; new owned sessions are not additional leaks
    for minute, native in enumerate((60, 100, 200, 350), start=16):
        world.jobs = host(native, live=native - 20, busy=17)
        result = watch(world, T + minute * M)
        memory = oc_engine.recall()["jobs"]["claude-host"]
        assert result["jobs_told"] == [] and "count rising" not in memory["reason"]
        assert memory["count_told"]["count"] == 20


def test_overdue_growth_reuses_the_same_retelling_with_no_new_native_processes(world):
    world.jobs = host(350, live=350, busy=17, overdue=20)
    for minute in range(16):
        result = watch(world, T + minute * M)
    assert result["jobs_told"] == [("claude-host", "alarm")]
    world.jobs = host(350, live=350, busy=17, overdue=40)
    result = watch(world, T + 16 * M)
    assert result["jobs_told"] == [("claude-host", "alarm")]
    assert "40 Claude leaks now, 20 above the 20" in world.sent[-1][1]


def test_a_busy_denominator_alarm_recovers_without_a_new_alarm_on_the_new_basis(world):
    count_alarm(world)
    memory = oc_engine.recall()
    row = memory["jobs"]["claude-host"]
    row["count_told"] = {"count": 348, "at": T + 15 * M, "told": True}  # old raw-process basis
    row["claude_count"] = {"minute": int((T + 15 * M) // M), "count": 348, "above": True, "rising_looks": 3}
    oc_engine.remember(memory)
    world.jobs = host(348, live=347, busy=17)
    for minute in range(16, 30):
        assert watch(world, T + minute * M)["jobs_told"] == []
    result = watch(world, T + 30 * M)
    assert result["jobs_told"] == [("claude-host", "recovery")]
    assert len(world.sent) == 2 and oc_engine.recall()["jobs"]["claude-host"]["count_told"] is None


def test_climbing_needs_three_consecutive_minute_looks_above_the_same_line(monkeypatch):
    job, memory = watchdog("claude-host"), {}
    monkeypatch.setattr(oc_engine, "JOBS", (job,))

    def count(minute, native, *, live=8, ok=True):
        heard = {"ok": ok, "said": "fake count", "processes": native, "live": live, "busy": 1, "overdue": 0}
        verdict = oc_engine.judge_jobs(T + minute * M, {job.unit: {"answer": heard}}, None, memory)[job.unit]
        memory[job.unit] = verdict["carry"]
        return verdict

    assert "count rising" not in count(0, 28)["reason"]
    assert "count rising" not in count(1, 29)["reason"]
    assert "count rising" not in count(1, 30)["reason"]  # by-hand look in the same minute is not another minute
    assert "rising across 3 consecutive minute looks" in count(2, 31)["reason"]
    assert "count rising" not in count(3, 31)["reason"]  # plateau resets the rising sequence, not the excess fault
    assert "count rising" not in count(5, 32)["reason"]  # a missed minute breaks consecutive looks
    assert "count rising" not in count(6, 27)["reason"]  # fewer than 20 leaks resets it
    assert "count rising" not in count(7, 28)["reason"]
    assert "count rising" not in count(8, 29)["reason"]
    assert "rising across 3 consecutive minute looks" in count(9, 30)["reason"]
    # A host request that fails must not contribute count facts to a rising sequence.
    failed = oc_engine.judge_jobs(T + 10 * M, {job.unit: part(False)}, None, memory)[job.unit]
    memory[job.unit] = failed["carry"]
    assert memory[job.unit]["claude_count"] is None
    assert "count rising" not in count(11, 32)["reason"]


def test_proc_cpu_has_no_sleep_or_powershell_and_pid_reuse_is_not_a_cpu_interval(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_engine, "PROC", tmp_path)
    monkeypatch.setattr(oc_engine.os, "sysconf", lambda key: 100)
    (tmp_path / "sys/kernel/random").mkdir(parents=True)
    (tmp_path / "sys/kernel/random/boot_id").write_text("fake boot", encoding="utf-8")
    (tmp_path / "uptime").write_text("1000.0 0.0", encoding="utf-8")
    put_proc(tmp_path, 4242, comm="opencode", ticks=120)
    sample = oc_engine.process_cpu(4242)
    assert sample == {"pid": 4242, "start_ticks": 10, "ticks": 120, "boot": "fake boot", "at": 1000.0, "hz": 100}
    job = watchdog("opencode")
    monkeypatch.setattr(oc_engine, "JOBS", (job,))
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda *a, **kw: pytest.fail("no CPU subprocess"))
    monkeypatch.setattr(oc_engine.time, "sleep", lambda *a: pytest.fail("no CPU sampling sleep"))
    monkeypatch.setattr(oc_engine, "answer", lambda job: {"ok": True, "pid": 4242, "said": "fake API answers"})
    first = oc_engine.job_readings()
    verdict = oc_engine.judge_jobs(T, first, None, {})[job.unit]
    old = verdict["carry"]
    assert "interval pending" in verdict["reason"]
    put_proc(tmp_path, 4242, comm="opencode", ticks=12120)
    (tmp_path / "uptime").write_text("1060.0 0.0", encoding="utf-8")
    second = oc_engine.job_readings({job.unit: old})
    verdict = oc_engine.judge_jobs(T + M, second, None, {job.unit: old})[job.unit]
    assert verdict["state"] == "ok" and verdict["carry"]["cpu_percent"] == 200
    assert "CPU: 200.0% of one core" in verdict["reason"]  # CPU is not an alarm even at two busy cores
    # No API answer: still read the last process's counters from proc.
    old = verdict["carry"]
    monkeypatch.setattr(oc_engine, "answer", lambda job: {"ok": False, "said": "the fake API timed out"})
    heard = oc_engine.job_readings({job.unit: old})[job.unit]["answer"]
    assert heard["cpu_sample"]["ticks"] == 12120
    put_proc(tmp_path, 4242, comm="other process", ticks=50, start=20)
    assert "replaced" in oc_engine.job_readings({job.unit: old})[job.unit]["answer"]["cpu_sample"]["error"]
    (tmp_path / "sys/kernel/random/boot_id").write_text("another boot", encoding="utf-8")
    assert "replaced" in oc_engine.process_cpu(4242, sample)["error"]


def test_three_new_watchdogs_share_the_existing_sustained_alarm_primary_route_and_one_recovery(world, monkeypatch,
                                                                                            capsys):
    import oc_engine as engine
    names = ("opencode", "claude-host", "nexus-daemon")

    def readings(good):
        return {"opencode": part(good, "fake API answer" if good else "no real answer within 5 s"),
                "nexus-daemon": part(good, "fake control answer" if good else "no real answer within 5 s"),
                "claude-host": {"answer": {"ok": True, "said": "fake host answers",
                                             "processes": 8 if good else 28, "live": 8, "busy": 8, "overdue": 0}}}

    world.jobs = readings(False)
    for minute in range(15):
        result = watch(world, T + minute * M)
        assert all(result["jobs"][name] == "watching" for name in names)
    assert world.sent == []
    result = watch(world, T + engine.FAILING_AFTER)
    assert result["jobs_told"] == [(name, "alarm") for name in names]
    assert len(world.sent) == 1 and world.sent[0][0] == PRIMARY and world.sent[0][2] == "steer"
    assert inbox_items() == {}
    assert watch(world, T + 16 * M)["jobs_told"] == [] and len(world.sent) == 1
    world.jobs = readings(True)
    for minute in range(17, 31):
        assert watch(world, T + minute * M)["jobs_told"] == []
    result = watch(world, T + 31 * M)
    assert result["jobs_told"] == [(name, "recovery") for name in names] and len(world.sent) == 2
    assert all(result["memory"]["jobs"][name]["last_recovery"]["resumed_at"] == T + 17 * M for name in names)
    assert watch(world, T + 32 * M)["jobs_told"] == [] and len(world.sent) == 2
    monkeypatch.setattr(engine, "unit_state", lambda name=None, **kw: {**world.unit, "installed": True})
    monkeypatch.setattr(engine.time, "time", lambda: T + 32 * M)
    engine.main(["status"])
    shown = capsys.readouterr().out
    assert "opencode: ok · fake API answer; CPU:" in shown
    assert "claude-host: ok · fake host answers; live excess 0; overdue 0; ineligible overdue 0 (0 ineligible); leaks 0" in shown
    assert "nexus-daemon: ok · fake control answer" in shown


# ---------------------------------------------------------------------------------------------- the workspace tab
# Dan's follow-up [ap:CJAZVV]: the minute check sees his Workflowy workspace tab gone, tells through the same sustained
# alarm and one recovery, and opens one replacement. WHICH page is a workspace tab is the View pane program's to define
# ([ap:CFTJBQ]); these cases replace oc_workflowy_tab's seam with an obvious stand-in (a URL naming "workspace"), so they
# hold whatever definition lands. The provisional form itself is tested in test_oc_workflowy_tab.py. Faked at the edge
# only: the broker's answers (w.broker: a roster, an exception, or read number → either), the profile and the launcher.

PAGES = ["stray://home", "stray://blog", "stray://status"]


def roster(*urls):
    return {"success": True, "browser_connections": [{"connection_id": "chrome", "ws_open": True,
                                                      "endpoint_count": len(urls)}],
            "endpoints": [{"endpoint_id": f"tab-{i}", "title": "WorkFlowy - Organize your brain.", "url": url,
                           "connection_id": "chrome", "seconds_since_seen": 2.5} for i, url in enumerate(urls)]}


@pytest.fixture
def tabs(monkeypatch, tmp_path):
    import oc_workflowy_tab as tab
    w = SimpleNamespace(broker=roster(), launches=[], fail=None, reads=0)

    class Client:
        deadline = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def call(self, family, verb, params):
            assert (family, verb, params) == ("system", "broker.status", {})
            w.reads += 1
            reply = w.broker(w.reads) if callable(w.broker) else w.broker
            if isinstance(reply, Exception):
                raise reply
            return json.dumps(reply)

    def launch(profile, url=tab.WORKFLOWY_URL):
        w.launches.append((profile.directory, url))
        if w.fail:
            raise RuntimeError(w.fail)
    monkeypatch.setattr(tab, "TabClient", Client)
    monkeypatch.setattr(tab, "open_tab", launch)
    monkeypatch.setattr(tab, "chrome_roots", lambda: [tmp_path])
    monkeypatch.setattr(tab, "resolve_profile", lambda roots: tab.Profile(tmp_path, "Default", "Personal", "p@x.net"))
    monkeypatch.setattr(tab, "workspace_endpoints", lambda status: [e for e in status["endpoints"]
                                                                    if "workspace" in e["url"]])
    monkeypatch.setattr(tab, "replacement_url", lambda seen=None: seen or "workspace://home")
    return w


def tab_look(w, now, **kw) -> dict:
    """One minute look, the keeper passing: the row's real answer read from the fake broker, then the real check."""
    w.jobs = {"workflowy-tab": {"answer": oc_engine.answer(watchdog("workflowy-tab"))}}
    return watch(w, now, **kw)


def tab_memory() -> dict:
    return oc_engine.recall()["jobs"]["workflowy-tab"]


def test_the_rows_answer_reads_the_broker_and_only_the_seam_says_which_page_is_a_workspace(tabs):
    tabs.broker = roster(*PAGES, "workspace://doc")
    heard = oc_engine.answer(watchdog("workflowy-tab"))
    assert heard["ok"] is True and heard["workspace"] == [{"url": "workspace://doc", "seconds_since_seen": 2.5,
                                                           "connection_id": "chrome"}]
    assert heard["said"].startswith("a workspace tab is registered: workspace://doc (seen 2.5 s ago); other pages: ")
    tabs.broker = roster(*PAGES)                             # titled like Workflowy: a title never makes a workspace
    heard = oc_engine.answer(watchdog("workflowy-tab"))
    assert heard["workspace"] == [] and "no workspace tab: the broker lists 3 pages, none of them a workspace" in heard[
        "said"]
    tabs.broker = roster()
    assert "lists no Workflowy page at all" in oc_engine.answer(watchdog("workflowy-tab"))["said"]
    for broken in (OSError("the fake daemon is gone"), {"success": False}):
        tabs.broker = broken
        heard = oc_engine.answer(watchdog("workflowy-tab"))
        assert heard["ok"] is False and "workspace" not in heard and "failed" in heard["said"]
    assert tabs.launches == []                               # reading never opens anything


@pytest.mark.parametrize("pages", [[], PAGES], ids=["no endpoints", "only stray pages"])
def test_no_workspace_tab_opens_one_replacement_never_a_second_and_rings_once_after_fifteen_minutes(world, tabs,
                                                                                                    pages):
    tabs.broker = roster(*pages)
    assert tab_look(world, T)["jobs"]["workflowy-tab"] == "watching"
    assert tabs.launches == [("Default", "workspace://home")] and tab_memory()["tab_launch"]["launched"] is True
    for minute in range(1, 15):
        assert tab_look(world, T + minute * M)["jobs_told"] == []
    assert len(tabs.launches) == 1 and world.sent == []
    result = tab_look(world, T + 15 * M)
    assert result["jobs_told"] == [("workflowy-tab", "alarm")] and len(tabs.launches) == 1
    [(target, message, delivery)] = world.sent
    assert target == PRIMARY and delivery == "steer" and message.startswith(
        "Engine check writes: BACKGROUND JOB DOWN: workflowy-tab (Dan's Workflowy workspace tab")
    for words in ("no workspace tab: the broker lists", "one replacement tab launched at 08:00 UTC in Chrome profile "
                  "Default (Personal) at workspace://home", "no second one while this lasts"):
        assert words in message
    assert "p@x.net" not in message and inbox_items() == {}
    for minute in (16, 30, 90):
        tab_look(world, T + minute * M)
    assert len(tabs.launches) == 1 and len(world.sent) == 1


def test_a_dropped_workspace_tab_is_replaced_at_its_route_recovers_once_and_a_later_absence_gets_its_own(world, tabs):
    tabs.broker = roster(*PAGES, "workspace://doc-a1b2c3d4e5f6")
    assert tab_look(world, T)["jobs"]["workflowy-tab"] == "ok" and tabs.launches == []
    tabs.broker = roster(*PAGES)                             # the tab crashed: its page left the broker
    tab_look(world, T + M)
    assert tabs.launches == [("Default", "workspace://doc-a1b2c3d4e5f6")]
    for minute in range(2, 16):
        tab_look(world, T + minute * M)
    assert tab_look(world, T + 16 * M)["jobs_told"] == [("workflowy-tab", "alarm")]
    tabs.broker = roster(*PAGES, "workspace://doc-a1b2c3d4e5f6")   # the replacement registers
    for minute in range(17, 31):
        assert tab_look(world, T + minute * M)["jobs_told"] == []
    result = tab_look(world, T + 31 * M)
    assert result["jobs_told"] == [("workflowy-tab", "recovery")] and len(world.sent) == 2
    assert world.sent[1][1].startswith("Engine check writes: BACKGROUND JOB BACK: workflowy-tab")
    assert tab_memory()["tab_launch"] is None and len(tabs.launches) == 1
    tabs.broker = roster(*PAGES)                             # a later crash is a new episode: one replacement again
    tab_look(world, T + 40 * M)
    assert len(tabs.launches) == 2


def test_a_workspace_tab_back_by_the_recheck_wins_and_spends_nothing(world, tabs):
    tabs.broker = lambda read: roster(*PAGES) if read <= 2 else roster(*PAGES, "workspace://doc")
    tab_look(world, T)                                       # read 1 the answer, 2 the recheck, 3 after the profile
    assert tabs.launches == [] and "a workspace tab came back at 08:00 UTC" in tab_memory()["reason"]
    assert tab_memory()["tab_launch"]["launched"] is False
    tabs.broker, tabs.reads = roster(*PAGES), 0
    tab_look(world, T + M)                                   # gone again in the same episode: still its one launch
    assert len(tabs.launches) == 1


def test_a_launcher_failure_is_said_never_relaunched_and_carried_by_the_alarm(world, tabs):
    tabs.fail = "one Chrome launch attempted in Default; dispatcher failed, outcome unknown; no retry"
    for minute in range(15):
        tab_look(world, T + minute * M)
    assert len(tabs.launches) == 1 and world.sent == []
    tab_look(world, T + 15 * M)
    assert ("the one replacement launch at 08:00 UTC in Chrome profile Default (Personal) failed (one Chrome launch "
            "attempted in Default; dispatcher failed, outcome unknown; no retry)") in world.sent[0][1]
    assert len(tabs.launches) == 1


def test_a_profile_or_broker_failure_before_any_launch_is_said_and_tried_again_at_the_next_look(world, tabs,
                                                                                               monkeypatch):
    import oc_workflowy_tab as tab

    def ambiguous(roots):
        raise ValueError("expected one enabled non-work NEXUS profile, found 2: Default, Profile 2")
    real = tab.resolve_profile
    monkeypatch.setattr(tab, "resolve_profile", ambiguous)
    tab_look(world, T)
    assert tabs.launches == [] and ("no replacement could be opened at 08:00 UTC (ValueError: expected one enabled "
                                    "non-work NEXUS profile, found 2") in tab_memory()["reason"]
    tabs.broker = lambda read: roster() if read == 1 else OSError("the recheck is lost")
    tabs.reads = 0
    monkeypatch.setattr(tab, "resolve_profile", real)
    tab_look(world, T + M)
    assert tabs.launches == [] and "(OSError: the recheck is lost)" in tab_memory()["reason"]
    tabs.broker = roster()
    tab_look(world, T + 2 * M)
    assert tabs.launches == [("Default", "workspace://home")]


def test_an_unreadable_broker_is_a_failure_never_health_and_never_a_launch(world, tabs):
    tabs.broker = OSError("the fake daemon is gone")
    for minute in range(16):
        result = tab_look(world, T + minute * M)
    assert result["jobs_told"] == [("workflowy-tab", "alarm")] and tabs.launches == []
    assert "its real answer failed (OSError)" in world.sent[0][1]


def test_a_dry_run_and_a_tripwire_halt_open_nothing(world, tabs):
    tabs.broker = roster(*PAGES)
    result = tab_look(world, T, dry_run=True)
    assert tabs.launches == [] and "a look that is not a dry run opens one replacement tab at workspace://home" in \
        result["memory"]["jobs"]["workflowy-tab"]["reason"]
    world.halt.write_text(json.dumps({"state": "halted", "incident": "20270115T080000Z",
                                      "since": "2027-01-15T08:00:00Z"}), encoding="utf-8")
    assert tab_look(world, T + M)["jobs"]["workflowy-tab"] == "halted" and tabs.launches == []


def test_watchdog_thresholds_are_the_managers_recorded_package():
    assert oc_engine.REAL_ANSWER_WAIT == 5
    assert oc_engine.CLAUDE_PROCESS_EXCESS == 20
    assert oc_engine.CLAUDE_CLIMB_LOOKS == 3
    assert oc_engine.FAILING_AFTER == oc_engine.CALM_AFTER == 15 * M


# ---------------------------------------------------------------------------------------------- host and count, apart
# Desk-108 ([ap:R0UWHX]): the combined claude-host row let a standing count alarm hide a host that stopped answering
# and any later surge. The host's one answer is now judged by two rows: HEALTH (answered in time) and claude-host (its
# unowned processes plus policy-overdue owners), which, while its alarm stands told, tells again at 20 above the leaks last
# told to the primary.

def host(native=8, busy=8, *, live=8, overdue=0, ineligible=None, ineligible_overdue=0,
         ineligible_refusals=None, ok=True):
    """The Claude host's one answer at a look, as job_readings hands it to both of its rows: answered in time with its
    counts, or (ok=False) no answer within the deadline and so no count."""
    if ineligible is None:
        ineligible = ineligible_overdue
    heard = ({"ok": True, "elapsed_s": 0.2, "said": "fake host answers", "processes": native, "live": live,
              "busy": busy, "overdue": overdue, "ineligible": ineligible,
              "ineligible_overdue": ineligible_overdue,
              "ineligible_refusals": list(ineligible_refusals or ()),
              } if ok else {
                  "ok": False, "elapsed_s": 5.0, "said": "no real answer within 5 s"})
    return {"claude-host": {"answer": heard}, HEALTH: {"answer": heard}}


def count_alarm(w, native=28):
    """The count's first alarm: 20 leaks through the sustained window, then told once."""
    w.jobs = host(native)
    for minute in range(15):
        assert watch(w, T + minute * M)["jobs_told"] == []
    result = watch(w, T + 15 * M)
    assert result["jobs_told"] == [("claude-host", "alarm")] and len(w.sent) == 1
    assert result["jobs"][HEALTH] == "ok"
    return result


def test_the_host_is_asked_once_a_look_and_both_rows_judge_that_one_answer(monkeypatch):
    asked = []
    monkeypatch.setattr(oc_engine, "JOBS", tuple(job for job in oc_engine.JOBS if job.answers == "claude-host"))
    monkeypatch.setattr(oc_engine, "answer", lambda job: asked.append(job.unit) or {
        "ok": True, "said": "fake host answers", "processes": 50, "live": 30, "busy": 8, "overdue": 0})
    readings = oc_engine.job_readings()
    assert asked == ["claude-host"] and set(readings) == {"claude-host", HEALTH}
    assert readings[HEALTH]["answer"] is readings["claude-host"]["answer"]
    verdicts = oc_engine.judge_jobs(T, readings, None, {})
    assert (verdicts["claude-host"]["state"], verdicts[HEALTH]["state"]) == ("watching", "ok")   # the count, not the host
    late = {"ok": False, "elapsed_s": 5.2, "said": "it answered in 5.200 s", "processes": 8, "live": 9,
            "busy": 8, "overdue": 0}
    verdicts = oc_engine.judge_jobs(T, {"claude-host": {"answer": late}, HEALTH: {"answer": late}}, None, {})
    assert (verdicts["claude-host"]["state"], verdicts[HEALTH]["state"]) == ("ok", "watching")   # the host, not the count


def test_a_host_that_stops_answering_is_told_on_its_own_while_the_count_alarm_stands(world):
    """The host's failure is its own outage, told after its sustained window though the count's alarm already stands
    told; the count's row holds its episode (no count is no news, never a second outage), and each row tells its own
    recovery."""
    count_alarm(world)
    world.jobs = host(ok=False)                                             # the host stops answering
    for minute in range(16, 31):
        result = watch(world, T + minute * M)
        assert result["jobs_told"] == [] and result["jobs"]["claude-host"] == "watching"
    result = watch(world, T + 31 * M)
    assert result["jobs_told"] == [(HEALTH, "alarm")] and len(world.sent) == 2
    message = world.sent[1][1]
    assert message.startswith(
        "Engine check writes: BACKGROUND JOB DOWN: claude-host-health (the Claude Code host, which supervises the "
        f"native sessions, continuous): unhealthy since {hhmm(T + 16 * M)}: no real answer within 5 s.")
    assert "BACKGROUND JOB DOWN: claude-host (" not in message              # the count's alarm is not told twice
    jobs = oc_engine.recall()["jobs"]
    assert jobs["claude-host"]["outage"]["told"]["at"] == T + 15 * M        # its episode stands, as it was told
    assert "count is unreadable at this look" in jobs["claude-host"]["reason"]
    for minute in range(32, 40):                                            # both still down: each told once
        assert watch(world, T + minute * M)["jobs_told"] == []
    world.jobs = host(28)                                                   # back, its count still above the line
    for minute in range(40, 54):
        assert watch(world, T + minute * M)["jobs_told"] == []
    result = watch(world, T + 54 * M)                                       # fifteen quiet minutes after its last fault
    assert result["jobs_told"] == [(HEALTH, "recovery")] and len(world.sent) == 3
    assert world.sent[2][1].startswith("Engine check writes: BACKGROUND JOB BACK: claude-host-health (")
    assert result["jobs"]["claude-host"] == "down" and oc_engine.recall()["jobs"]["claude-host"]["outage"]["told"]


def test_a_host_that_cannot_answer_is_one_outage_never_a_second_for_its_missing_count(world):
    world.jobs = host(ok=False)
    for minute in range(15):
        result = watch(world, T + minute * M)
        assert result["jobs_told"] == [] and result["jobs"][HEALTH] == result["jobs"]["claude-host"] == "watching"
    result = watch(world, T + 15 * M)
    assert result["jobs_told"] == [(HEALTH, "alarm")] and len(world.sent) == 1
    for minute in range(16, 40):
        assert watch(world, T + minute * M)["jobs_told"] == []
    count = oc_engine.recall()["jobs"]["claude-host"]
    assert count.get("outage") is None and count["trouble_since"] is None and count["probe_bad_at"] is None
    world.jobs = host(8)                                                    # it answers again, its count well
    assert watch(world, T + 40 * M)["jobs"]["claude-host"] == "ok"           # nothing of the count's to end
    for minute in range(41, 54):
        assert watch(world, T + minute * M)["jobs_told"] == []
    assert watch(world, T + 54 * M)["jobs_told"] == [(HEALTH, "recovery")] and len(world.sent) == 2


def test_the_count_is_told_again_at_twenty_above_the_count_last_told_and_never_for_smaller_bursts(world, monkeypatch,
                                                                                                    capsys):
    """While the count's alarm stands, a native count 20 (CLAUDE_PROCESS_EXCESS) above the count last told to the
    primary is told again and becomes the next baseline; 19 above is not, nor are seat-launch bursts that come and go
    below it."""
    count_alarm(world)                                                      # told at 28
    assert oc_engine.recall()["jobs"]["claude-host"]["count_told"] == {
        "count": 20, "basis": "leaks", "at": T + 15 * M, "told": True}
    for minute, native in enumerate((30, 40, 47, 35, 29, 46, 47), start=16):   # bursts up to +19: quiet
        world.jobs = host(native)
        assert watch(world, T + minute * M)["jobs_told"] == []
    world.jobs = host(48)                                                   # +20
    result = watch(world, T + 23 * M)
    assert result["jobs_told"] == [("claude-host", "alarm")] and len(world.sent) == 2
    assert world.sent[1][1].startswith(
        "Engine check writes: BACKGROUND JOB DOWN, RISEN AGAIN: claude-host (the Claude processes not host-owned or "
        f"overdue for collection, every minute): 40 Claude leaks now, 20 above the 20 it told you at "
        f"{hhmm(T + 15 * M)}; unhealthy since {hhmm(T)}: fake host answers; live excess 40; overdue 0; "
        "ineligible overdue 0 (0 ineligible); leaks 40")
    assert "The engine check tells you again if the leak count rises 20 above 40, and once more" in world.sent[1][1]
    assert oc_engine.recall()["jobs"]["claude-host"]["count_told"] == {
        "count": 40, "basis": "leaks", "at": T + 23 * M, "told": True}
    for minute, native in enumerate((67, 50, 60), start=24):                 # +19 above the new baseline: quiet
        world.jobs = host(native)
        assert watch(world, T + minute * M)["jobs_told"] == []
    world.jobs = host(68)
    assert watch(world, T + 27 * M)["jobs_told"] == [("claude-host", "alarm")] and len(world.sent) == 3
    assert "60 Claude leaks now, 20 above the 40 it told you at" in world.sent[2][1]
    monkeypatch.setattr(oc_engine, "unit_state", lambda name=None, **kw: {**world.unit, "installed": True})
    monkeypatch.setattr(oc_engine.time, "time", lambda: T + 27 * M)
    oc_engine.main(["status"])
    assert "told Manager-Session-345 at 2027-01-15 08:27:00 UTC · tells again at 80 leaks" in capsys.readouterr().out


def test_a_refused_retelling_leaves_the_baseline_and_the_next_look_decides_again(world, monkeypatch):
    """A refused send moves nothing: the next look measures from the count last told, so a rise still 20 above it is
    told then, and one that fell back below it is not owed on."""
    import oc_steer
    count_alarm(world)                                                      # told at 28
    real = oc_steer.oc_sessions
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: (_ for _ in ()).throw(ConnectionError("OpenCode down")))
    world.jobs = host(50)
    result = watch(world, T + 16 * M)
    assert (result["jobs_told"], result["jobs_sent"]["outcome"], result["owed"]) == (
        [("claude-host", "alarm")], "refused", True)
    memory = oc_engine.recall()["jobs"]["claude-host"]
    assert memory["count_told"]["count"] == 20 and memory["last_failure"]["what"] == "alarm" and len(world.sent) == 1
    monkeypatch.setattr(oc_steer, "oc_sessions", real)
    world.jobs = host(45)                                                   # fell back under +20: nothing owed on
    assert watch(world, T + 17 * M)["jobs_told"] == [] and len(world.sent) == 1
    world.jobs = host(49)                                                   # 21 above the 28 still told: told now
    result = watch(world, T + 18 * M)
    assert (result["jobs_told"], result["jobs_sent"]["outcome"]) == ([("claude-host", "alarm")], "delivered")
    assert len(world.sent) == 2 and "41 Claude leaks now, 21 above the 20 it told you" in world.sent[1][1]
    assert oc_engine.recall()["jobs"]["claude-host"]["count_told"]["count"] == 41


def test_memory_from_before_the_split_keeps_its_told_alarm_and_adopts_its_count_without_a_ring(world):
    """The first look under this code finds the combined row's told count alarm with no baseline and no row for the
    host's answer: nothing is told (the count adopts its own count as the baseline, the host's answer is simply ok),
    and the next telling waits for 20 above that count."""
    told = {"at": T - 165 * M, "kind": "down", "since": T - 180 * M, "outcome": "delivered", "code": 0,
            "message_id": "msg_old", "to": "Manager-Session-358", "detail": None}
    old = {"first_look_at": T - 240 * M, "trouble_since": T - 180 * M, "restarts": None, "bookmark": None,
           "bookmark_since": None, "probe_bad_at": T - M, "probe_good_since": None,
           "claude_count": {"minute": int((T - M) // M), "count": 306, "above": True, "rising_looks": 1},
           "answer": {"ok": True, "said": "old answer", "processes": 306, "live": 310, "busy": 7},
           "last_look_at": T - M, "state": "down", "reason": "unhealthy since 05:00 UTC: old answer",
           "outage": {"since": T - 180 * M, "opened_at": T - 165 * M, "told": told, "kind": "down",
                      "reason": "unhealthy since 05:00 UTC: old answer", "facts": {"answer": "old answer"}},
           "recovery": None, "last_alarm": told}
    oc_engine.remember({"jobs": {"claude-host": old}})
    world.jobs = host(305, busy=7)
    result = watch(world, T)
    assert result["jobs_told"] == [] and world.sent == []
    assert (result["jobs"]["claude-host"], result["jobs"][HEALTH]) == ("down", "ok")
    memory = oc_engine.recall()["jobs"]["claude-host"]
    assert memory["count_told"] == {"count": 297, "basis": "leaks", "at": T, "told": False}
    assert memory["outage"]["told"] == told and memory["outage"]["since"] == T - 180 * M    # the same episode
    world.jobs = host(324, busy=7)
    assert watch(world, T + M)["jobs_told"] == [] and world.sent == []      # +19
    world.jobs = host(325, busy=7)
    assert watch(world, T + 2 * M)["jobs_told"] == [("claude-host", "alarm")] and len(world.sent) == 1
    assert f"317 Claude leaks now, 20 above the 297 it counted at {hhmm(T)}" in world.sent[0][1]


def test_one_recovery_ends_a_count_episode_through_its_retelling_and_a_host_gap(world):
    count_alarm(world)                                                      # told at 28
    world.jobs = host(50)
    assert watch(world, T + 16 * M)["jobs_told"] == [("claude-host", "alarm")]   # told again
    world.jobs = host(ok=False)                                             # four looks with no answer, no count
    for minute in range(17, 21):
        assert watch(world, T + minute * M)["jobs_told"] == []
    world.jobs = host(8)                                                    # back, and well below the line
    for minute in range(21, 35):                                            # quiet minutes counted from a seen count
        assert watch(world, T + minute * M)["jobs_told"] == []
    result = watch(world, T + 35 * M)
    assert result["jobs_told"] == [("claude-host", "recovery")] and len(world.sent) == 3
    assert world.sent[2][1].startswith(
        "Engine check writes: BACKGROUND JOB BACK: claude-host (the Claude processes not host-owned or overdue for "
        f"collection, every minute) runs well again (seen running again {hhmm(T + 21 * M)}), after 21 "
        f"minutes ({hhmm(T)} to {hhmm(T + 21 * M)}; it was down).")
    for minute in range(36, 40):
        assert watch(world, T + minute * M)["jobs_told"] == []
    assert oc_engine.recall()["jobs"]["claude-host"]["count_told"] is None and len(world.sent) == 3


def test_a_retelling_in_the_brief_form_still_names_the_rise():
    due = {"what": "alarm", "again": True, "outage": {"kind": "down", "since": T, "facts": {
        "leaks": 60, "processes": 68, "baseline": {"count": 40, "basis": "leaks", "at": T + 10 * M, "told": True}}}}
    brief = oc_engine._within_cap("x" * 5000, [("claude-host", due)], T + 20 * M)
    assert f"- claude-host: DOWN since {hhmm(T)}, risen again to 60 Claude leaks (20 above 40)" in brief


def test_the_vitals_samplers_minute_timer_is_watched_beside_the_export(world):
    """Desk-331 [desk:DR-20261206-148] (telemetry [ap:R6A7AS], recommendation 1): its row of ✅ A HEALTHY SYSTEM
    [ap:813C0E] is watched, so a vitals sampler whose runs fail, stop, or was never installed is told."""
    units = [job.unit for job in oc_engine.JOBS]
    assert "oc-vitals" in units and units.index("oc-vitals") == units.index("oc-export") + 1
    job = watchdog("oc-vitals")
    assert job.every == M and not job.user and not job.answers and not job.bookmark
    world.jobs = {"oc-vitals": {"service": {"installed": False}, "timer": {"installed": False}}}
    for minute in range(5):
        assert watch(world, T + minute * M)["jobs"]["oc-vitals"] == "watching" and world.sent == []
    result = watch(world, T + 5 * M)
    assert result["jobs"]["oc-vitals"] == "uninstalled" and result["jobs_told"] == [("oc-vitals", "alarm")]
    [(_, message, _)] = world.sent
    assert "BACKGROUND JOB UNINSTALLED: oc-vitals" in message
    assert "oc-vitals.timer, oc-vitals.service, LoadState=not-found" in message
    assert "install command, or remove from JOBS if retired" in message and "journalctl" not in message
    assert watch(world, T + 6 * M)["jobs_told"] == [] and len(world.sent) == 1
    installed_timer = timer_job()
    installed_timer["timer"]["since"] = T + 7 * M                               # installed & active, before first run
    world.jobs = {"oc-vitals": installed_timer}
    back = watch(world, T + 7 * M)
    assert back["jobs"]["oc-vitals"] == "ok" and back["jobs_told"] == [("oc-vitals", "recovery")]
    assert "BACKGROUND JOB BACK: oc-vitals" in world.sent[1][1]
    assert "timer active since" in world.sent[1][1] and "; it was uninstalled)" in world.sent[1][1]


def test_the_wall_clock_optimizers_timer_is_watched_and_raises_when_uninstalled(world):
    """Agreed by the engine's Conductor (Q&A [ap:6O2682], [ap:T5I46N]): one row after the daily pass. An uninstalled
    unit in JOBS watches for five minutes, raises UNINSTALLED once, and recovers once installed and active."""
    units = [job.unit for job in oc_engine.JOBS]
    assert units.index("oc-optimizer") == units.index(oc_engine.DAILY) + 1
    job = watchdog("oc-optimizer")
    assert job.every == 30 * M and not job.user and not job.answers and not job.bookmark
    world.jobs = {"oc-optimizer": {"service": {"installed": False}, "timer": {"installed": False}}}
    assert watch(world, T)["jobs"]["oc-optimizer"] == "watching" and world.sent == []
    assert watch(world, T + 5 * M)["jobs"]["oc-optimizer"] == "uninstalled" and len(world.sent) == 1
    assert "BACKGROUND JOB UNINSTALLED: oc-optimizer" in world.sent[0][1]
    world.jobs = {"oc-optimizer": timer_job(good=T + 6 * M - 10)}
    back = watch(world, T + 6 * M)
    assert back["jobs"]["oc-optimizer"] == "ok" and back["jobs_told"] == [("oc-optimizer", "recovery")]
    assert "its last good run" in world.sent[1][1] and "; it was uninstalled)" in world.sent[1][1]


def test_uninstalled_jobs_distinguish_missing_omitted_disabled_error_halt_and_old_memory(world, monkeypatch, capsys):
    """Positive LoadState=not-found (installed is False) raises UNINSTALLED after five minutes for continuous services
    and half-installed timer pairs, while omitted partial dicts (installed is None), installed-and-disabled units,
    unreadable errors, and tripwire halts keep their distinct meanings; pre-existing 'off' memory migrates cleanly."""
    # Omitted dict stays silent off with honest reason.
    world.jobs = {}
    assert watch(world, T)["jobs"]["oc-census"] == "off" and world.sent == []
    assert oc_engine.recall()["jobs"]["oc-census"]["reason"] == "not read at this look"

    # Pre-existing persisted "off / not installed here" memory transitions cleanly through 5m grace -> uninstalled.
    mem = oc_engine.recall()
    mem.setdefault("jobs", {})["oc-census"] = {"first_look_at": T - 3600, "state": "off",
                                                "reason": "not installed here", "trouble_since": None}
    oc_engine.remember(mem)
    world.jobs = {"oc-census": {"service": {"installed": False}, "timer": {"installed": False}}}
    assert watch(world, T + M)["jobs"]["oc-census"] == "watching" and world.sent == []
    assert watch(world, T + 6 * M)["jobs"]["oc-census"] == "uninstalled" and len(world.sent) == 1
    assert "BACKGROUND JOB UNINSTALLED: oc-census" in world.sent[0][1]
    monkeypatch.setattr(oc_engine, "unit_state", lambda name=None, **k: {"installed": True, "enabled": "enabled",
                                                                          "active": "active"})
    oc_engine.status(False)
    shown = capsys.readouterr().out
    assert "oc-census: uninstalled · unit not installed" in shown and "⚠️ outage since" in shown

    # Half-installed timer (timer active, service missing) raises uninstalled naming only the missing service.
    world.jobs = {"oc-history-sweep": {"timer": {"installed": True, "enabled": "enabled", "active": "active",
                                                 "sub": "waiting", "since": T},
                                       "service": {"installed": False, "active": "inactive", "enabled": "?"}}}
    assert watch(world, T + 7 * M)["jobs"]["oc-history-sweep"] == "watching"
    assert watch(world, T + 12 * M)["jobs"]["oc-history-sweep"] == "uninstalled" and len(world.sent) == 2
    assert "oc-history-sweep.service, LoadState=not-found" in world.sent[1][1]
    assert "oc-history-sweep.timer" not in world.sent[1][1]

    # Continuous service uninstalled -> alarm -> installed & active -> recovery.
    world.jobs = {"oc-tripwire": {"service": {"installed": False, "active": "inactive", "enabled": "?"}}}
    assert watch(world, T + 13 * M)["jobs"]["oc-tripwire"] == "watching"
    assert watch(world, T + 18 * M)["jobs"]["oc-tripwire"] == "uninstalled" and len(world.sent) == 3
    assert "BACKGROUND JOB UNINSTALLED: oc-tripwire" in world.sent[2][1]
    world.jobs = {"oc-tripwire": service_job(since=T + 19 * M - 5)}
    back = watch(world, T + 19 * M)
    assert back["jobs"]["oc-tripwire"] == "ok" and back["jobs_told"] == [("oc-tripwire", "recovery")]
    assert "running since" in world.sent[3][1] and "; it was uninstalled)" in world.sent[3][1]

    # Installed-and-disabled stays silent off; unreadable systemctl error takes unreadable (never uninstalled).
    world.jobs = {"oc-export": timer_job(timer="inactive", enabled="disabled"),
                  "oc-strands": {"timer": {"installed": False, "error": "unreadable (timeout)"},
                                 "service": {"installed": False}}}
    assert watch(world, T + 20 * M)["jobs"]["oc-export"] == "off"
    assert watch(world, T + 20 * M)["jobs"]["oc-strands"] == "watching"
    assert watch(world, T + 25 * M)["jobs"]["oc-strands"] == "unreadable" and len(world.sent) == 5
    assert "BACKGROUND JOB UNREADABLE: oc-strands" in world.sent[4][1]

    # _within_cap brief form displays uninstalled cleanly.
    due = {"what": "alarm", "outage": {"kind": "uninstalled", "since": T + M, "facts": {"missing": "oc-census.timer"}}}
    brief = oc_engine._within_cap("x" * 5000, [("oc-census", due)], T + 25 * M)
    assert f"- oc-census: UNINSTALLED since {hhmm(T + M)}" in brief

    # Tripwire halt keeps uninstalled units quiet (halted).
    world.halt.write_text(json.dumps({"state": "halted", "incident": "TW-UNINST",
                                      "since": "2027-01-15T09:00:00Z"}), encoding="utf-8")
    world.jobs = {"oc-archive-daily": {"service": {"installed": False}, "timer": {"installed": False}}}
    assert watch(world, T + 30 * M)["jobs"]["oc-archive-daily"] == "halted"
    assert watch(world, T + 40 * M)["jobs"]["oc-archive-daily"] == "halted" and len(world.sent) == 5


# ----------------------------------------------------------------------------------- the native surface row (V2b)

NATIVE = "native-surface"
NATIVE_SHA = "abcdef012345"
ANTIGRAVITY_SHA = "012345abcdef"


def native_reading(items=(), unread=(), at=T) -> dict:
    """One reading as oc_native.reading returns it: the locked six keys; items and unread are what the row judges."""
    return {"schema": 1, "at": float(at), "inventory": "test-inventory", "items": list(items),
            "unread": list(unread), "runtimes": {}}


def native_item(key: str, kind: str = "unknown", say: str | None = None, **extra) -> dict:
    """One item of that reading. The row judges key, kind and say; a check item also carries state and sha12."""
    return {"key": key, "kind": kind, "say": say or f"{key} is not in the reviewed inventory", **extra}


def native_look(w, now, items=(), unread=()) -> dict:
    """One look whose only reading is this native surface's: the keeper passes, every other row is omitted (off)."""
    w.jobs = {NATIVE: {"answer": native_reading(items, unread, at=now)}}
    return watch(w, now)


def native_state() -> dict:
    """The row's memory as the check wrote it (engine-check.json, the jobs memory)."""
    return oc_engine.recall()["jobs"][NATIVE]


def test_a_native_reading_with_one_item_is_told_at_once_in_its_own_words(world):
    """§7.2: items always tell, at the first look that sees them — no five-minute FAILING_AFTER wait."""
    item = native_item("unknown:claude/subtype/plan_updated",
                       say="Claude Code 2.1.340 sent a system subtype the inventory does not know (plan_updated)")
    result = native_look(world, T, [item])
    assert (result["jobs"][NATIVE], result["jobs_told"], result["jobs_sent"]["outcome"]) == (
        "failing", [(NATIVE, "alarm")], "delivered")
    job = watchdog(NATIVE)
    outage = native_state()["outage"]
    assert outage["kind"] == "unreviewed" and outage["since"] == T
    text = oc_engine.job_alarm_text(job, outage, T)
    assert text.startswith("🧬 RUNTIME COMPATIBILITY")
    assert text.endswith("Review: oc.sh native status · docs/native-surface.md")
    message = world.sent[-1][1]
    assert world.sent[-1][0] == PRIMARY and message.startswith("Engine check writes: 🧬 RUNTIME COMPATIBILITY")
    assert "Review: oc.sh native status · docs/native-surface.md" in message
    assert item["say"] in message and "BACKGROUND JOB" not in message


def test_the_same_native_item_tells_nothing_at_the_next_1439_looks(world):
    """P5 §8: one alarm at the first look, then silence for the rest of the day (the 24-hour clock has not run out)."""
    item = native_item("unknown:claude/subtype/plan_updated")
    assert native_look(world, T, [item])["jobs_told"] == [(NATIVE, "alarm")]
    for minute in range(1, 1440):
        assert native_look(world, T + minute * M, [item])["jobs_told"] == [], minute
    assert len(world.sent) == 1


def test_the_native_row_tells_again_at_twenty_four_hours(world):
    """§7.2: told once more every 24 hours while an item stays open."""
    item = native_item("unknown:claude/subtype/plan_updated")
    native_look(world, T, [item])
    assert native_look(world, T + 1439 * M, [item])["jobs_told"] == []
    result = native_look(world, T + DAY, [item])
    assert result["jobs_told"] == [(NATIVE, "alarm")]
    assert native_state()["keys_told"]["at"] == T + DAY and len(world.sent) == 2


def test_a_second_open_key_tells_at_once_and_hands_over_every_key(world):
    """A key the last alarm did not hand over tells at once, and keys_told then holds all the open keys."""
    first = native_item("unknown:claude/subtype/plan_updated")
    second = native_item("overflow:host", kind="overflow", count=1,
                         say="The host's register is full (257 keys): its oldest key was dropped")
    native_look(world, T, [first])
    result = native_look(world, T + M, [first, second])
    assert result["jobs_told"] == [(NATIVE, "alarm")]
    assert native_state()["keys_told"] == {
        "keys": ["overflow:host", "unknown:claude/subtype/plan_updated"], "at": T + M}
    assert "register is full" in world.sent[-1][1]


def test_a_refused_native_alarm_is_owed_and_a_dispatched_one_is_never_resent(world, monkeypatch):
    """A refused send stays owed and touches no key record; a dispatched one records the keys and is not resent."""
    import oc_steer
    item = native_item("unknown:claude/subtype/plan_updated")
    real = oc_steer.oc_sessions
    monkeypatch.setattr(oc_steer, "oc_sessions",
                        lambda: (_ for _ in ()).throw(ConnectionError("OpenCode down")))
    refused = native_look(world, T, [item])
    assert (refused["jobs_sent"]["outcome"], refused["owed"]) == ("refused", True)
    assert native_state()["outage"]["told"] is None and "keys_told" not in native_state()
    assert world.sent == []
    monkeypatch.setattr(oc_steer, "oc_sessions", real)
    monkeypatch.setattr(oc_steer, "confirm_prompt",
                        lambda sid, mid: (_ for _ in ()).throw(RuntimeError("no confirmation")))
    sent = native_look(world, T + M, [item])
    assert sent["jobs_sent"]["outcome"] == "dispatched"
    assert native_state()["keys_told"]["keys"] == ["unknown:claude/subtype/plan_updated"]
    assert native_look(world, T + 2 * M, [item])["jobs_told"] == []
    assert len(world.sent) == 1


def test_an_empty_native_reading_after_items_tells_one_recovery(world):
    """§7.2: one recovery when the last item closes, and nothing after it."""
    item = native_item("unknown:claude/subtype/plan_updated")
    native_look(world, T, [item])
    result = native_look(world, T + M, [])
    assert result["jobs"][NATIVE] == "ok" and result["jobs_told"] == [(NATIVE, "recovery")]
    message = world.sent[-1][1]
    assert message.count("🧬 RUNTIME COMPATIBILITY CLEARED:") == 1
    assert "after 1 minute" in message and "(it was unreviewed)" in message
    assert native_look(world, T + 2 * M, [])["jobs_told"] == []
    assert len(world.sent) == 2 and native_state()["outage"] is None


def test_an_unread_source_alone_tells_nothing_and_keeps_a_standing_outage(world):
    """§7.2: unread is never clean — it holds the standing outage and tells nothing new."""
    item = native_item("unknown:claude/subtype/plan_updated")
    native_look(world, T, [item])
    before = native_state()["outage"]
    result = native_look(world, T + M, [], ["host"])
    assert result["jobs"][NATIVE] == "watching" and result["jobs_told"] == []
    after = native_state()
    assert after["outage"] == before and after["trouble_since"] == T
    assert "unread" in after["reason"] and len(world.sent) == 1


def test_an_overflow_or_missing_item_tells_like_any_other(world):
    """The overflow and missing kinds are generic to the row: key, kind and say, nothing special."""
    items = [native_item("missing:claude/cli_flag/--foo", kind="missing",
                         say="Claude Code's help no longer lists --foo, which the inventory consumes"),
             native_item("overflow:host", kind="overflow", count=1,
                         say="The host's register is full: 257 keys, its oldest dropped")]
    result = native_look(world, T, items)
    assert result["jobs_told"] == [(NATIVE, "alarm")]
    message = world.sent[-1][1]
    for say in ("no longer lists --foo", "register is full"):
        assert say in message
    assert "2 unreviewed item(s)" in message


def test_an_unchecked_item_starts_one_transient_unit_per_runtime_and_records_it(world, monkeypatch):
    """§6.4: one detached transient unit per unchecked runtime, and the start recorded for that sha12 at both places."""
    monkeypatch.setattr(oc_engine, "stable_entry",
                        lambda path, origin=None: f"/primary/opencode-companion/{path}")
    items = [native_item("check:claude", kind="check", state="unchecked", sha12=NATIVE_SHA,
                         say="claude has no check verdict yet"),
             native_item("check:antigravity", kind="check", state="unchecked", sha12=ANTIGRAVITY_SHA,
                         say="antigravity has no check verdict yet")]
    result = native_look(world, T, items)
    assert result["jobs"][NATIVE] == "failing"
    assert len(SPAWNS) == 2
    assert sorted(kw.get("unit_name") for _, kw in SPAWNS) == [
        f"oc-native-check-antigravity-{ANTIGRAVITY_SHA}", f"oc-native-check-claude-{NATIVE_SHA}"]
    wrappers = []
    for argv, _ in SPAWNS:
        assert argv[:3] == ["timeout", "600", "bash"] and argv[-1] == "check"
        wrappers.append(argv[3])
    assert sorted(wrappers) == ["/primary/opencode-companion/scripts/agy_version.sh",
                                "/primary/opencode-companion/scripts/claude_version.sh"]
    assert all(str(wrapper).endswith(("scripts/claude_version.sh", "scripts/agy_version.sh"))
               for wrapper in wrappers)
    data = json.loads(oc_engine.memory_path().read_text(encoding="utf-8"))
    for runtime, sha12 in (("claude", NATIVE_SHA), ("antigravity", ANTIGRAVITY_SHA)):
        recorded = {"sha12": sha12, "at": "2027-01-15T08:00:00Z"}
        assert data["jobs"][NATIVE]["check_started"][runtime] == recorded
        assert data["native-surface"]["check_started"][runtime] == recorded
    assert "started a static check" in native_state()["reason"]


def test_a_spawn_that_raises_records_nothing_and_the_next_look_retries(world, monkeypatch):
    """A failed start is said in the row's reason, records no start (so it is not read failed_to_run), and never crashes."""
    import oc_usage_wake
    calls = {"n": 0}

    def flaky(argv, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("no user bus")
        return None

    monkeypatch.setattr(oc_usage_wake, "spawn_detached", flaky)
    item = native_item("check:claude", kind="check", state="unchecked", sha12=NATIVE_SHA)
    result = native_look(world, T, [item])
    assert result["jobs"][NATIVE] == "failing" and result["jobs_told"] == [(NATIVE, "alarm")]
    memory = native_state()
    assert not (memory.get("check_started") or {})
    assert "could not start a check for claude (OSError)" in memory["reason"]
    data = json.loads(oc_engine.memory_path().read_text(encoding="utf-8"))
    assert data["native-surface"]["check_started"] == {}
    again = native_look(world, T + M, [item])
    assert again["jobs"][NATIVE] == "failing" and calls["n"] == 2
    assert native_state()["check_started"]["claude"]["sha12"] == NATIVE_SHA


def test_a_running_failed_or_already_started_check_starts_nothing(world):
    """A unit that is running, one that ended without a verdict, and a sha12 already recorded all start nothing."""
    native_look(world, T, [native_item("check:claude", kind="check", state="unchecked", sha12=NATIVE_SHA)])
    assert len(SPAWNS) == 1
    for minute, state in ((1, "running"), (2, "failed_to_run"), (3, "unchecked")):
        result = native_look(world, T + minute * M, [
            native_item("check:claude", kind="check", state=state, sha12=NATIVE_SHA,
                        say=f"claude's check reads {state}")])
        assert result["jobs"][NATIVE] == "failing", state
    assert len(SPAWNS) == 1


def test_no_new_delivery_row_no_new_sender_and_no_environment_value_in_any_word(world, monkeypatch):
    """NP5: the 12 rows and the exact 7-label NOTICE_SENDERS stand, and the Engine check row says why it may now speak.
    NP8: a marked environment value never appears in the alarm, the recovery, or engine-check.json's native memory."""
    import os
    import re
    from engine.seats import policy
    assert policy.NOTICE_SENDERS == ("Seat allocator", "Daily archive", "Command memory cap", "Subscription meter check",
                                     "Claude login monitor", "Sentinel tripwire", "Engine check")
    shipped = (oc_engine.HERE.parent / "config" / "delivery.toml").read_text(encoding="utf-8")
    assert len(re.findall(r"^\[\[row\]\]", shipped, re.M)) == 12
    start = shipped.index('why = "the engine check:')
    engine_row = shipped[start:].split("[[row]]", 1)[0]
    assert "and a native item the inventory does not know" in engine_row and 'class = "at once"' in engine_row
    sentinel = "native-surface-sentinel-9f3c1e5a"
    monkeypatch.setenv("OC_NATIVE_SENTINEL_TEST", sentinel)
    assert os.environ["OC_NATIVE_SENTINEL_TEST"] == sentinel
    native_look(world, T, [native_item("unknown:claude/subtype/plan_updated")])
    assert sentinel not in world.sent[-1][1]
    native_look(world, T + M, [])
    assert sentinel not in world.sent[-1][1]
    data = json.loads(oc_engine.memory_path().read_text(encoding="utf-8"))
    assert sentinel not in json.dumps(data["jobs"][NATIVE])
    assert sentinel not in json.dumps(data["native-surface"])


def test_a_dry_run_and_an_active_halt_start_no_native_check(world):
    """Guard (a): a dry run opens nothing, and a halted row never carries checks (the act's own guard is belt and braces)."""
    item = native_item("check:claude", kind="check", state="unchecked", sha12=NATIVE_SHA)
    world.jobs = {NATIVE: {"answer": native_reading([item], at=T)}}
    beat(T - 30)
    dry = oc_engine.check(T, world={"unit": world.unit}, patience=QUICK, dry_run=True)
    assert dry["jobs"][NATIVE] == "failing" and SPAWNS == []
    halted = oc_engine._job_verdict(T, watchdog(NATIVE), {"answer": native_reading([item], at=T)}, "halt stands", {})
    assert halted["state"] == "halted" and "checks" not in halted
    world.halt.write_text(json.dumps({"state": "halted", "incident": "TW-NATIVE",
                                      "since": "2027-01-15T07:00:00Z"}), encoding="utf-8")
    result = watch(world, T + M)
    assert result["jobs"][NATIVE] == "halted" and SPAWNS == [] and world.sent == []


def test_the_answer_opens_nothing_even_with_an_unchecked_item(monkeypatch):
    """Guard (b): answer() reads the one reading and starts no check; the act lives in check()."""
    import oc_native
    reading = native_reading([native_item("check:claude", kind="check", state="unchecked", sha12=NATIVE_SHA)], at=T)
    monkeypatch.setattr(oc_native, "reading", lambda **_: reading)
    assert oc_engine.answer(watchdog(NATIVE)) == reading
    assert SPAWNS == []


def test_a_reading_that_raises_is_watching_and_ends_no_standing_outage(world, monkeypatch):
    """Guard (c): a reading that raises is said as the fault, maps to watching, and ends no standing outage."""
    import oc_native
    item = native_item("unknown:claude/subtype/plan_updated")
    native_look(world, T, [item])
    before = native_state()["outage"]
    monkeypatch.setattr(oc_native, "reading", lambda **_: (_ for _ in ()).throw(RuntimeError("host gone")))
    failed = oc_engine.answer(watchdog(NATIVE))
    assert failed["ok"] is False and failed["said"] == "its real answer failed (RuntimeError)"
    world.jobs = {NATIVE: {"answer": failed}}
    result = watch(world, T + M)
    assert result["jobs"][NATIVE] == "watching" and result["jobs_told"] == []
    after = native_state()
    assert after["outage"] == before and after["trouble_since"] == T
    assert len(world.sent) == 1


def native_say(index: int) -> str:
    """One item's say as production writes it: the live readings' says measure 105–143 characters."""
    text = (f"Claude Code 2.1.340 sent a system name the reviewed inventory does not know (surface {index:02d}); "
            "nothing is refused and collection continues")
    return text[:143].ljust(130, ".")


def test_a_solo_twenty_five_item_native_alarm_fits_the_manager_cap(world):
    """F-01 (a): 25 real-sized items packed into one solo alarm still leave the 🧬 head, the count, the fitted lines,
    the exact 'and N more' and the review line inside oc_steer.MANAGER_CAP as sent — never the generic brief form."""
    import oc_steer
    cap = oc_steer.MANAGER_CAP
    items = [native_item(f"unknown:claude/env/NATIVE_{n:03d}", say=native_say(n)) for n in range(1, 26)]
    result = native_look(world, T, items)
    assert result["jobs_told"] == [(NATIVE, "alarm")]
    job = watchdog(NATIVE)
    text = oc_engine.job_alarm_text(job, native_state()["outage"], T)
    fitted = sum(1 for line in text.splitlines() if line.startswith("- ") and not line.startswith("- and "))
    assert len(text) <= cap
    assert 0 < fitted < 20
    assert text.startswith("🧬 RUNTIME COMPATIBILITY: 25 unreviewed item(s) on the native surface")
    assert f"- and {25 - fitted} more" in text
    assert text.endswith("Review: oc.sh native status · docs/native-surface.md")
    message = world.sent[-1][1]
    assert len(message) <= cap, (len(message), len(text))
    assert "🧬 RUNTIME COMPATIBILITY: 25 unreviewed item(s) on the native surface" in message
    assert f"- and {25 - fitted} more" in message
    assert "Review: oc.sh native status · docs/native-surface.md" in message
    assert "BACKGROUND JOBS" not in message


def test_a_multi_job_brief_fallback_keeps_the_native_count_and_review_line(world):
    """F-01 (b): another job's alarm forces _within_cap's brief form; the native line still carries its open-item count
    and the message still says how to review, and stays inside the cap as delivered."""
    import oc_steer
    items = [native_item(f"unknown:claude/env/NATIVE_{n:03d}", say=native_say(n)) for n in range(1, 26)]
    world.jobs = {NATIVE: {"answer": native_reading(items, at=T)},
                  "oc-export": timer_job(T - 15 * M, T - 30, failed=15, since=T - 15 * M)}
    result = watch(world, T)
    assert sorted(result["jobs_told"]) == [("native-surface", "alarm"), ("oc-export", "alarm")]
    message = world.sent[-1][1]
    assert len(message) <= oc_steer.MANAGER_CAP
    assert "BACKGROUND JOBS: 2 to tell at once, in brief" in message
    assert "- native-surface: UNREVIEWED (25 item(s)) since " in message
    assert "Review: oc.sh native status · docs/native-surface.md" in message


def test_a_new_key_retell_lists_the_new_key_first(world):
    """F-01 (c): 25 open keys, then one that sorts after every one of them arrives; the retell puts it first, keeps the
    message inside the cap, and hands over all 26 keys."""
    import oc_steer
    keys = [f"unknown:claude/env/NATIVE_{n:03d}" for n in range(1, 26)]
    first = [native_item(key, say=native_say(n)) for n, key in enumerate(keys, 1)]
    assert native_look(world, T, first)["jobs_told"] == [(NATIVE, "alarm")]
    assert native_state()["keys_told"]["keys"] == sorted(keys)
    new = native_item("unknown:claude/system_subtype/plan_updated",
                      say="Claude Code sent a system subtype the reviewed inventory does not know (plan_updated); it "
                          "refuses collection of that session")
    assert sorted(keys + [new["key"]])[-1] == new["key"]
    result = native_look(world, T + M, first + [new])
    assert result["jobs_told"] == [(NATIVE, "alarm")]
    shown = native_state()["outage"]["facts"]["items"]
    assert shown[0]["key"] == new["key"]
    message = world.sent[-1][1]
    assert len(message) <= oc_steer.MANAGER_CAP
    assert new["say"] in message
    assert "Review: oc.sh native status · docs/native-surface.md" in message
    assert native_state()["keys_told"]["keys"] == sorted(keys + [new["key"]])


def test_non_blocking_unknown_starts_one_review_stays_quiet_for_grace_and_clears_silently(world, monkeypatch):
    """A new non-blocking unknown spawns one detached review batch, stays silent during the 15-minute grace window,
    never loops, and clears silently with zero alarms or recoveries when committed within grace."""
    monkeypatch.setattr(oc_engine, "stable_entry",
                        lambda path, origin=None: f"/primary/opencode-companion/{path}")
    item = native_item("unknown:claude/readback_key/attribution", effect="recorded", source="host")
    first = native_look(world, T, [item])
    assert first["jobs"][NATIVE] == "watching" and first["jobs_told"] == [] and world.sent == []
    assert len(SPAWNS) == 1
    argv, kwargs = SPAWNS[0]
    assert argv[:5] == ["bash", "/primary/opencode-companion/scripts/oc.sh", "native", "review", "--apply"]
    assert kwargs["unit_name"].startswith("oc-native-review-")
    keys_file = Path(argv[argv.index("--keys-file") + 1])
    assert keys_file.parent == oc_engine.memory_path().parent
    assert json.loads(keys_file.read_text(encoding="utf-8"))["keys"] == ["unknown:claude/readback_key/attribution"]
    # Minutes 1..14 stay quiet and never spawn a second review.
    for minute in (1, 5, 14):
        step = native_look(world, T + minute * M, [item])
        assert step["jobs"][NATIVE] == "watching" and step["jobs_told"] == []
    assert len(SPAWNS) == 1 and world.sent == []
    # When the review commits & pushes before 15 minutes, the row turns ok with zero alarm or recovery.
    cleared = native_look(world, T + 14 * M + 30, [])
    assert cleared["jobs"][NATIVE] == "ok" and cleared["jobs_told"] == [] and world.sent == []
    assert native_state()["review_started"] == {}


def test_non_blocking_unknown_alarms_once_after_grace_and_never_loops_review(world):
    """If an automated review leaves a non-blocking unknown open past 15 minutes, the row alarms once and never
    re-spawns another review for that key."""
    item = native_item("unknown:claude/readback_key/ambiguous", effect="recorded", source="host")
    assert native_look(world, T, [item])["jobs"][NATIVE] == "watching"
    assert len(SPAWNS) == 1 and world.sent == []
    expired = native_look(world, T + 15 * M, [item])
    assert expired["jobs"][NATIVE] == "failing" and expired["jobs_told"] == [(NATIVE, "alarm")]
    assert len(world.sent) == 1 and len(SPAWNS) == 1
    # Staying open past 15m and even past 24h never spawns a second review for the same key.
    assert native_look(world, T + 30 * M, [item])["jobs_told"] == [] and len(SPAWNS) == 1
    assert native_look(world, T + 15 * M + DAY, [item])["jobs_told"] == [(NATIVE, "alarm")] and len(SPAWNS) == 1


def test_standing_outage_seeds_prior_keys_and_reviews_only_newly_arrived_unknowns(world):
    """Upgrading over pre-review memory with an already-told key (SHELL) never spuriously reviews it; a newly arrived
    non-blocking unknown reviews only itself and suppresses retell during the 15-minute grace window."""
    shell = native_item("unknown:claude/env/SHELL", effect="review", source="verdict")
    # Simulate pre-review engine-check.json memory (keys_told present, no review_started key).
    prior_mem = {
        "jobs": {
            NATIVE: {
                "outage": {"kind": "unreviewed", "since": T - 120 * M, "opened_at": T - 120 * M,
                           "told": {"at": T - 120 * M, "outcome": "delivered"},
                           "reason": "1 unreviewed item(s)", "facts": {"open": [shell["key"]], "total": 1}},
                "keys_told": {"keys": [shell["key"]], "at": T - 120 * M},
                "trouble_since": T - 120 * M,
            }
        }
    }
    oc_engine.remember(prior_mem)
    # First look after upgrade: SHELL is seeded as prior — zero spawns, zero retell.
    idle = native_look(world, T, [shell])
    assert idle["jobs"][NATIVE] == "failing" and idle["jobs_told"] == [] and SPAWNS == []
    assert native_state()["review_started"][shell["key"]]["batch"] == "prior"
    # New non-blocking readback_key arrives alongside SHELL: spawns review ONLY for the new key, stays quiet for 15m.
    rb = native_item("unknown:claude/readback_key/attribution", effect="recorded", source="host")
    arrived = native_look(world, T + M, [shell, rb])
    assert arrived["jobs"][NATIVE] == "failing" and arrived["jobs_told"] == [] and len(SPAWNS) == 1
    keys_file = Path(SPAWNS[0][0][SPAWNS[0][0].index("--keys-file") + 1])
    assert json.loads(keys_file.read_text(encoding="utf-8"))["keys"] == [rb["key"]]
    # Clears silently back to just SHELL without firing a retell.
    after_commit = native_look(world, T + 5 * M, [shell])
    assert after_commit["jobs"][NATIVE] == "failing" and after_commit["jobs_told"] == [] and len(SPAWNS) == 1
    assert set(native_state()["review_started"]) == {shell["key"]}


def test_blocking_unknown_alarms_immediately_and_reviewed_waiting_never_spawns(world):
    """A blocking unknown still starts a review once but alarms immediately at T=0; an already-reviewed item waiting on
    a restart starts no review."""
    blocking = native_item("unknown:claude/system_subtype/new_blocker", effect="refuses_collection", source="host")
    result = native_look(world, T, [blocking])
    assert result["jobs"][NATIVE] == "failing" and result["jobs_told"] == [(NATIVE, "alarm")]
    assert len(SPAWNS) == 1
    waiting = native_item(
        "unknown:claude/system_subtype/status", effect="refuses_collection", source="host",
        say="claude/system_subtype/status (refuses_collection): reviewed; takes effect at the host's next warm restart.")
    second = native_look(world, T + M, [blocking, waiting])
    assert second["jobs_told"] == [(NATIVE, "alarm")] and len(SPAWNS) == 1


def test_review_spawn_failure_records_nothing_and_alarms_immediately(world, monkeypatch):
    """If spawning the review transient unit raises, nothing is recorded in review_started, the temp keys file is
    removed, and the alarm fires immediately instead of being suppressed."""
    import oc_usage_wake
    item = native_item("unknown:claude/readback_key/attribution", effect="recorded", source="host")
    monkeypatch.setattr(oc_usage_wake, "spawn_detached",
                        lambda *a, **kw: (_ for _ in ()).throw(OSError("user bus down")))
    result = native_look(world, T, [item])
    assert result["jobs"][NATIVE] == "failing" and result["jobs_told"] == [(NATIVE, "alarm")]
    assert native_state()["review_started"] == {}
    assert "could not start review batch" in native_state()["reason"]
    assert list(oc_engine.memory_path().parent.glob("native-review-*.json")) == []


def test_pending_static_check_and_in_flight_review_defer_new_batches(world):
    """Unchecked/running static checks defer review launch until checks finish; a second non-blocking unknown arriving
    during an in-flight review waits quietly instead of spawning an overlapping seat."""
    chk = native_item("check:claude", kind="check", state="running", sha12=NATIVE_SHA)
    item_a = native_item("unknown:claude/readback_key/alpha", effect="recorded", source="host")
    item_b = native_item("unknown:claude/readback_key/beta", effect="recorded", source="host")
    # Static check running -> review deferred.
    native_look(world, T, [chk, item_a])
    assert SPAWNS == []
    # Check clears -> review starts for item_a; stays quiet (standing outage already told for chk).
    native_look(world, T + M, [item_a])
    assert len(SPAWNS) == 1
    # item_b arrives while item_a's review is in grace -> no second overlapping spawn yet and no retell.
    res = native_look(world, T + 3 * M, [item_a, item_b])
    assert len(SPAWNS) == 1 and res["jobs_told"] == []
    # item_a clears -> now review_in_flight is False, so item_b starts its own review quietly.
    res2 = native_look(world, T + 4 * M, [item_b])
    assert len(SPAWNS) == 2 and res2["jobs_told"] == []


def test_review_dry_run_halt_and_np8_environment_isolation(world, monkeypatch):
    """Dry-run and tripwire halt never start a review, and no environment variable value enters review_started or the
    batch keys file (NP8)."""
    sentinel = "native-review-sentinel-7a1b3c"
    monkeypatch.setenv("OC_NATIVE_REVIEW_SENTINEL", sentinel)
    item = native_item("unknown:claude/readback_key/attribution", effect="recorded", source="host")
    world.jobs = {NATIVE: {"answer": native_reading([item], at=T)}}
    beat(T - 30)
    dry = oc_engine.check(T, world={"unit": world.unit}, patience=QUICK, dry_run=True)
    assert dry["jobs"][NATIVE] == "failing" and SPAWNS == []
    world.halt.write_text(json.dumps({"state": "halted", "incident": "TW-REV",
                                      "since": "2027-01-15T07:00:00Z"}), encoding="utf-8")
    halted = watch(world, T + M)
    assert halted["jobs"][NATIVE] == "halted" and SPAWNS == []
    world.halt.unlink()
    native_look(world, T + 2 * M, [item])
    assert len(SPAWNS) == 1
    keys_file = Path(SPAWNS[0][0][SPAWNS[0][0].index("--keys-file") + 1])
    assert sentinel not in keys_file.read_text(encoding="utf-8")
    assert sentinel not in json.dumps(native_state())
