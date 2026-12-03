"""A Workflowy outage told by the engine check (contract [ap:3MHN1V], on Dan's ruling [ap:U34E1N]): when the keeper's
heartbeat has said at every look for fifteen minutes that its passes cannot reach Workflowy, the check tells the primary
Manager once, at once, on the path it already uses (oc_steer.run_manager, never the inbox's queue), and once more when a
pass reaches Workflowy again; a shorter gap is quiet; a silent keeper still alarms at five minutes.

Through the real check path ([ap:RVDI86]): the keeper's own passes (its Meta with the production records adapter, its
Switchboard, its Seats on a fake backend) run on a thread of their own, as the service runs them, against a synthetic
daemon whose Workflowy calls hang (keep-alive pings, never a reply: the daemon sitting in its retries of Workflowy's
502s) while its cache renders still answer; the check looks from the test's thread while a pass waits, so it reads the
row a pass in an outage leaves almost all the time: its first beat. The check's send is real down to OpenCode's send
(oc_prompt): the duty directory reads the Manager Sessions Dock from that daemon's cache, as it does live."""
from __future__ import annotations

from contextlib import contextmanager
import json
import threading
import time
from types import SimpleNamespace

import pytest

import oc_common
import oc_engine
import oc_managers
import oc_view
from engine.door import Door
from engine.keeper import WORKFLOWY
from engine.meta.feeds import MemoryJournal
from engine.seats import Seats, load
from engine.store import Store
from test_engine_check import M, PRIMARY, QUICK, T, inbox_items, look, unit, world  # noqa: F401 — world: a fixture
from test_engine_deadline import DEADLINE, PROGRAM, ROOT, SLACK, Daemon, a_keeper, serving, tracked
from test_engine_seats import FakeBackend

REAL_READ_PAGES = oc_managers.read_pages   # the duty directory's own read (the check test's world fakes it)
REAL_DOOR_SEND = Door.send                 # the keeper's own sends (the check test's world forbids them)
LINE = {"target": ROOT, "outcome": "accepted", "kind": "edit"}   # a write under a tracked root: Meta must read it


class CachedDaemon(Daemon):
    """The daemon in a Workflowy outage: every call that needs Workflowy goes as ``mode`` says, while its cache renders
    still answer (the Manager Sessions Dock, which the check's send reads to find the primary)."""

    def mode_for(self, family: str, verb: str) -> str:
        return "ok" if (family, verb) == ("glimpse", "run") else self.mode

    def reply(self, family: str, verb: str, params: dict) -> dict:
        if (family, verb) != ("glimpse", "run"):
            return super().reply(family, verb, params)
        handle = params.get("root_handle")
        rows = [{"depth": 0, "uuid": f"{handle}-root", "name": "a cached root"}]
        if handle == oc_common.MANAGER_SESSIONS_DOCK:
            rows.append({"depth": 1, "uuid": "dock-345", "name": "Manager-Session-345 #wfy-ns--local"})
        payload = {"success": True, "rows": rows}
        return {"content": [{"type": "text", "text": json.dumps(payload)}], "structuredContent": payload}


@pytest.fixture
def outage(world, monkeypatch):
    """The check test's world (Manager-Session-345 the primary, the inbox covering), a keeper over the same store file
    with one tracked program, and the daemon answering; its first pass has run (nothing to read yet)."""
    pytest.importorskip("mcp")                                  # the records adapter's client
    daemon = CachedDaemon()
    monkeypatch.setattr(oc_view, "_token", lambda: "synthetic-only-no-credentials")
    monkeypatch.setattr(oc_managers, "read_pages", REAL_READ_PAGES)
    monkeypatch.setattr(Door, "send", REAL_DOOR_SEND)
    with serving(daemon) as url:
        monkeypatch.setattr(oc_view, "_mcp_url", lambda: url)
        monkeypatch.setattr(oc_common, "_mcp_url", lambda: url)
        store = Store.open()
        backend = FakeBackend()
        seats = Seats(store, load(), door=Door(store, {"claude": backend, "opencode": backend}))
        tracked(seats, (PROGRAM, ROOT))
        journal = MemoryJournal()
        keeper = a_keeper(seats, journal)
        assert WORKFLOWY not in keeper.run_pass(T)["errors"]
        yield SimpleNamespace(daemon=daemon, seats=seats, keeper=keeper, journal=journal, backend=backend)
        store.close()


@contextmanager
def in_flight(keeper, now: float, daemon: Daemon):
    """``keeper.run_pass(now)`` on a thread of its own, as oc-engine runs it beside the check: the block runs once the
    pass sits in a Workflowy call (its first beat written), and the pass is joined after it (it ends by its deadline).
    Yields {thread, and after the block: report}."""
    made, box = len(daemon.calls), {}

    def run():
        try:
            box["report"] = keeper.run_pass(now)
        except BaseException as error:  # noqa: BLE001 — re-raised in the test's thread
            box["error"] = error
    box["thread"] = thread = threading.Thread(target=run, daemon=True, name="keeper-pass")
    thread.start()
    until = time.monotonic() + DEADLINE + SLACK
    while len(daemon.calls) == made and thread.is_alive() and time.monotonic() < until:
        time.sleep(0.005)
    assert thread.is_alive() and len(daemon.calls) > made, f"the pass never waited on Workflowy: {box}"
    try:
        yield box
    finally:
        thread.join(DEADLINE + SLACK)
    if "error" in box:
        raise box["error"]
    assert not thread.is_alive()


def first_beat() -> dict:
    """The heartbeat row as the check reads it, read now."""
    with Store.open() as store:
        [row] = store.read("SELECT pass, ended_at, errors FROM engine_heartbeat WHERE id=1")
    return {"pass": row["pass"], "ended_at": row["ended_at"], "errors": json.loads(row["errors"] or "{}")}


def carried(number: int) -> list[str]:
    return [f"unreachable at pass {number}, the last to end: no answer to node read within {DEADLINE:g} s; this pass "
            "tries again"]


def test_workflowy_unreachable_for_fifteen_minutes_is_told_once_at_once_and_once_more_when_a_pass_reaches_it(
        outage, world, monkeypatch, capsys):
    o, hhmm = outage, oc_engine._hhmm
    assert look(world, T + 30)["state"] == "passing" and world.sent == []
    o.journal.append(LINE)
    o.daemon.mode = "hang"                                      # Workflowy stops answering; the daemon's cache does not

    with in_flight(o.keeper, T + M, o.daemon):                  # pass 2, the outage's first: its first beat is clean
        first = look(world, T + M + 20)
    assert (first["state"], first["memory"]["unreached_since"]) == ("passing", None)

    with in_flight(o.keeper, T + 2 * M, o.daemon) as p:         # pass 3: its first beat says pass 2 missed
        row = first_beat()
        seen = look(world, T + 2 * M + 20)
        assert p["thread"].is_alive()                           # the check read that first beat, mid-pass
    assert (row["pass"], row["ended_at"], row["errors"][WORKFLOWY]) == (3, None, carried(2))
    S = T + 2 * M + 20                                          # the first look that saw it: the count starts
    assert (seen["state"], seen["told"], seen["memory"]["unreached_since"]) == ("passing", None, S)
    assert f"its passes have not reached Workflowy since {hhmm(S)} (1 minute of the 15 that make an outage)" in \
        seen["reason"]

    with in_flight(o.keeper, S + 14 * M + 40, o.daemon) as p:   # pass 4
        quiet = look(world, S + 14 * M + 59)                    # 14 minutes 59 seconds: not yet
        assert p["thread"].is_alive()
    assert (quiet["state"], quiet["told"], world.sent) == ("passing", None, [])

    with in_flight(o.keeper, S + 15 * M - 10, o.daemon):        # pass 5
        told = look(world, S + 15 * M)                          # fifteen minutes: told, once, at once
    assert (told["state"], told["told"], told["sent"]["outcome"]) == ("workflowy", "alarm", "delivered")
    [(target, message, delivery)] = world.sent
    assert target == PRIMARY and delivery == "steer"            # straight to the primary while the inbox covers
    assert message.startswith(
        f"Engine check writes: WORKFLOWY UNREACHABLE: oc-engine passes (pass 5 at {hhmm(S + 15 * M - 10)}), but none of "
        f"its passes has reached Workflowy since {hhmm(S)} (15 minutes); its heartbeat says: unreachable at pass 4, the "
        f"last to end: no answer to node read within {DEADLINE:g} s; this pass tries again.")
    for words in ("a Result that lands is not noticed", "the inbox's nudges and its batch to you", "engine status",
                  "Nothing to restart in oc-engine", "tells you once more, when a pass reaches Workflowy again"):
        assert words in message
    assert message.endswith("(from Engine check, not Dan)")
    assert inbox_items() == {}                                  # never an item of the inbox's queue
    assert not any("Engine check" in m["message"] for m in o.backend.sent)   # nor the keeper's Door

    world.unit = unit(since=S + 16 * M - 5)                     # oc-engine restarted mid-outage: the miss is kept
    again = a_keeper(o.seats, o.journal)
    assert again.carried[WORKFLOWY] == first_beat()["errors"][WORKFLOWY]
    with in_flight(again, S + 16 * M, o.daemon) as p:           # pass 6, the new process's first
        same = look(world, S + 16 * M + 20)
        assert p["thread"].is_alive()
    assert (same["state"], same["told"], len(world.sent)) == ("workflowy", None, 1)   # the same outage: never again

    o.daemon.mode = "ok"                                        # Workflowy answers again
    back_pass = again.run_pass(S + 17 * M)                      # pass 7 reads the root it waited for
    assert WORKFLOWY not in back_pass["errors"] and "meta" not in back_pass["errors"]
    back = look(world, S + 17 * M + 20)
    assert (back["state"], back["told"], back["sent"]["outcome"]) == ("passing", "recovery", "delivered")
    assert world.sent[-1][0] == PRIMARY and world.sent[-1][1].startswith(
        f"Engine check writes: WORKFLOWY BACK: oc-engine's passes reach Workflowy again (pass 7 at {hhmm(S + 17 * M)}), "
        f"after 17 minutes without it ({hhmm(S)} to {hhmm(S + 17 * M)}). What waited for it is done in its next passes.")
    again.run_pass(S + 18 * M)
    later = look(world, S + 18 * M + 20)
    assert (later["told"], len(world.sent)) == (None, 2)        # told once more, once
    assert later["memory"]["outage"] is None and later["memory"]["unreached_since"] is None

    drilled = oc_engine.drill("workflowy", S + 18 * M, patience=QUICK)
    assert drilled["sent"]["outcome"] == "dry run" and len(world.sent) == 2
    assert drilled["text"].startswith("DRILL, nothing was sent. WORKFLOWY UNREACHABLE: oc-engine passes (pass 1000 at")
    monkeypatch.setattr(oc_engine, "unit_state", lambda name=None: {**world.unit, "installed": True})
    monkeypatch.setattr(oc_engine.time, "time", lambda: S + 18 * M + 30)
    oc_engine.main(["status"])
    shown = capsys.readouterr().out
    assert "last alarm: " in shown and " · workflowy → Manager-Session-345 (delivered)" in shown
    assert "last recovery: " in shown


@pytest.mark.xfail(strict=True, reason="a gap on the send path, on main before this piece: oc_archive_schedule.local_duty "
                   "takes the primary's local stamp only while no inbox covers, so while one covers an at-once notice "
                   "cannot name the primary when the daemon cannot be read (REFUSED: the current Manager is UNKNOWN); "
                   "reported in [ap:AAI0OL]")
def test_with_the_daemon_itself_down_the_alarm_still_reaches_the_primary_by_its_local_stamp(outage, world, monkeypatch,
                                                                                           tmp_path):
    """No daemon at all (its port closed): every pass fails its handshake by the deadline and says unreachable, and
    the check's send cannot read the Manager Sessions Dock either; the duty directory should take the primary's own
    startup stamp, which the conversations confirm (oc_archive_schedule.local_duty), and the alarm still go at once."""
    import socket
    o = outage
    config = tmp_path / "oc_config.json"
    config.write_text(json.dumps({"manager_session": "345"}), encoding="utf-8")
    monkeypatch.setattr(oc_common, "CONFIG_PATH", config)      # the primary's stamp, written at its start
    monkeypatch.setattr(oc_managers, "READ_TIMEOUT_S", 1)       # its Dock read gives up sooner than its live 30 s
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        dead = f"http://127.0.0.1:{probe.getsockname()[1]}/mcp"
    monkeypatch.setattr(oc_view, "_mcp_url", lambda: dead)
    monkeypatch.setattr(oc_common, "_mcp_url", lambda: dead)
    o.journal.append(LINE)
    assert o.keeper.run_pass(T + M)["errors"][WORKFLOWY][0].startswith("unreachable: no answer to the daemon's handshake")
    o.keeper.run_pass(T + 2 * M)
    S = T + 2 * M + 20
    assert look(world, S)["memory"]["unreached_since"] == S
    o.keeper.run_pass(S + 15 * M - 10)
    told = look(world, S + 15 * M)
    assert (told["state"], told["told"], told["sent"]["outcome"]) == ("workflowy", "alarm", "delivered")
    [(target, message, _)] = world.sent
    assert target == PRIMARY and message.startswith("Engine check writes: WORKFLOWY UNREACHABLE: oc-engine passes")
    assert inbox_items() == {}


def test_a_shorter_gap_stays_quiet_and_a_silent_keeper_still_alarms_at_five_minutes_while_workflowy_is_down(
        outage, world):
    o = outage
    o.journal.append(LINE)
    o.daemon.mode = "hang"
    with in_flight(o.keeper, T + M, o.daemon):
        pass
    with in_flight(o.keeper, T + 2 * M, o.daemon):
        started = look(world, T + 2 * M + 20)
    S = T + 2 * M + 20
    assert (started["state"], started["memory"]["unreached_since"]) == ("passing", S)

    o.daemon.mode = "ok"                                        # back after nine minutes
    assert WORKFLOWY not in o.keeper.run_pass(S + 9 * M)["errors"]
    ended = look(world, S + 9 * M + 20)
    assert (ended["state"], ended["told"], ended["memory"]["unreached_since"]) == ("passing", None, None)
    assert world.sent == []                                     # a shorter gap: no alarm, and so no recovery

    o.journal.append(LINE)                                      # Workflowy goes again, and then the keeper stops too
    o.daemon.mode = "hang"
    with in_flight(o.keeper, S + 10 * M, o.daemon):
        pass
    with in_flight(o.keeper, S + 11 * M, o.daemon) as p:
        counting = look(world, S + 11 * M + 20)
    assert counting["memory"]["unreached_since"] == S + 11 * M + 20
    last = p["report"]["ended_at"]                              # its last pass: nothing passes after it
    quiet = look(world, last + 5 * M - 5)
    assert (quiet["state"], quiet["told"], world.sent) == ("passing", None, [])
    hung = look(world, last + 5 * M + 5)                        # five minutes silent: the silence alarm, unchanged
    assert (hung["state"], hung["told"], hung["sent"]["outcome"]) == ("hung", "alarm", "delivered")
    [(target, message, _)] = world.sent
    assert target == PRIMARY and message.startswith(
        "Engine check writes: ENGINE DOWN: the keeper is hung: its unit reads active (running), but no pass since "
        f"{oc_engine._hhmm(last)} (5 minutes).")
