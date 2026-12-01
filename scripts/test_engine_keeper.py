"""The keeper (spec [ap:D0GOY0] §5, §13.2, §14.2, §16; S-B): one pass in its order with its heartbeat, every role
unknown when the keeper is silent, recovery on proof only (once per 30 minutes, a second failure to the primary at once,
unknown liveness decides nothing, readiness first at boot), the batch to the adopted primary when Workflowy is
unreadable (B0125), a pending intent released only when its session is gone, the watch's coverage notices, the
housekeeping, and the unit the installer would write."""
from __future__ import annotations

import pytest

from engine.door import Door
from engine.keeper import Keeper
from engine.seats import clock, health, queue, recover
from engine.store import FILE_NAME, Store
from test_engine_seats import A, B, C, FakeBackend, FakeStarter, wired

T0 = 1_800_000_000.0
M = 60.0
P = "cc-pppppppp-0000-0000-0000-000000000009"


def memory_feeds() -> dict:
    """Meta's feeds, in memory: no keeper test reads the live Catalog, OpenCode's list or the write journal."""
    from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
    return {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
            "records": MemoryRecords()}


def keeper(s, **world) -> Keeper:
    """A keeper whose world is fake: ready at once, every session alive and no family at its wall unless a test says
    otherwise (no test reads the live host, OpenCode or the posture)."""
    world.setdefault("meta", {"feeds": memory_feeds()})
    world.setdefault("ready", lambda: None)
    world.setdefault("gone", lambda session: False)
    seats = world.setdefault("seats", {})
    seats["recover"] = {"alive": lambda session: (True, "alive", None), "wall": lambda *a: None,
                        **seats.get("recover", {})}
    return Keeper(s.store, s, boot_at=None, world=world)


def alive_map(states: dict):
    return lambda session: (states.get(session, True), "its OpenCode session is gone" if states.get(session) is False
                            else "alive", None)


def test_a_pass_runs_in_order_writes_its_heartbeat_and_a_failing_part_never_stops_the_rest(monkeypatch):
    s, backend = wired()
    seen: list[str] = []
    real_settle, real_step = Keeper._settle, s.step
    monkeypatch.setattr(Keeper, "_settle", lambda self, now: seen.append("intents") or real_settle(self, now))
    monkeypatch.setattr(s, "step", lambda *a, **k: seen.append("seats") or real_step(*a, **k))
    monkeypatch.setattr(s, "housekeeping", lambda now: seen.append("housekeeping") or "")
    from engine.switchboard import Switchboard
    monkeypatch.setattr(Switchboard, "step", lambda self, now=None, world=None: seen.append("switchboard") or
                        {"did": [], "errors": []})
    monkeypatch.setattr(Switchboard, "housekeeping", lambda self, now=None: "")
    from engine.meta import Meta
    real_meta = Meta.step
    monkeypatch.setattr(Meta, "step", lambda self, now=None: seen.append("meta") or real_meta(self, now))
    k = keeper(s)
    first = k.run_pass(T0)
    beat = k.heartbeat()
    assert seen == ["intents", "meta", "switchboard", "seats", "housekeeping"] and first["pass"] == 1   # Meta first
    assert (beat["pass"], beat["started_at"]) == (1, T0) and beat["ended_at"] >= T0
    k.run_pass(T0 + 5)
    assert seen[-4:] == ["intents", "meta", "switchboard", "seats"] and k.heartbeat()["pass"] == 2   # hourly upkeep
    monkeypatch.setattr(clock, "nudge", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("queue unreadable")))
    s.hand_over("inbox", to=A, now=T0)
    s.hand_over("allocator", to=B, now=T0)
    report = k.run_pass(T0 + 60 * M)
    assert report["errors"]["seats"] == ["inbox:undisposed: RuntimeError: queue unreadable"]
    assert any("allocator:wake" in line for line in report["steps"]["seats"])   # the other roles ran
    assert Keeper(s.store, s, boot_at=None, world={"meta": {"feeds": memory_feeds()}}).number == 3   # counts on


def test_a_keeper_silent_five_minutes_makes_every_role_unknown_and_programs_reach_the_primary():
    s, _ = wired()
    s.hand_over("inbox", to=A, now=T0)
    assert s.health("inbox", now=T0 + M).state == "starting"                  # never ran: the readings stand
    keeper(s).run_pass(T0 + 2 * M)
    assert s.health("inbox", now=T0 + 6 * M).state == "starting"
    late = s.health("inbox", now=T0 + 8 * M)
    assert late.state == "unknown" and "keeper has not run since" in late.reason
    assert s.resolve("manager", inbox_health=late.state).role == "primary"


def test_recovery_hands_a_holder_proved_gone_over_once_and_tells_the_primary_in_the_next_batch():
    s, backend = wired()
    s.hand_over("inbox", to=A, page="[ap:INBOXA]", now=T0)
    s.hand_over("allocator", to=B, page="[ap:ALLOCB]", now=T0)
    starter = FakeStarter(C)
    k = keeper(s, seats={"recover": {"alive": alive_map({B: False}), "wall": lambda *a: None, "starter": starter}})
    report = k.run_pass(T0 + 70 * M)
    assert s.holder("allocator").session == C and s.holder("allocator").title == "Allocator-002"
    assert [r["outcome"] for r in recover.attempts(s.store, "allocator")] == ["recovered"]
    told = [i for i in queue.read(s.store, "inbox")["items"].values() if i.get("sender") == "Standing seats"]
    assert len(told) == 1 and told[0]["state"] == "held" and "The allocator was recovered" in told[0]["summary"]
    assert any("recovered: Allocator-002" in line for line in report["steps"]["seats"])
    k.run_pass(T0 + 72 * M)                                                   # alive now: nothing more
    assert len(starter.starts) == 1


def test_a_second_failure_inside_30_minutes_and_a_failed_start_go_to_the_primary_at_once():
    s, backend = wired()
    s.hand_over("primary", to=P, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    s.hand_over("allocator", to=B, now=T0)
    dead = {B: False}
    k = keeper(s, seats={"recover": {"alive": alive_map(dead), "wall": lambda *a: None,
                                     "starter": FakeStarter(C)}})
    k.run_pass(T0 + M)
    dead[C] = False                                                           # the successor dies too, 10 min later
    k.next_recovery = 0
    k.run_pass(T0 + 11 * M)
    k.next_recovery = 0
    k.run_pass(T0 + 12 * M)                                                   # told once, not every pass
    to_primary = [m for m in backend.sent if m["session"] == P and "could not be kept" in m["message"]]
    assert len(to_primary) == 1 and "already tried to recover it" in to_primary[0]["message"]
    assert s.holder("allocator").session == C                                 # left to the Manager inside the window
    failing, backend2 = wired()
    failing.hand_over("primary", to=P, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    failing.hand_over("allocator", to=B, now=T0)
    keeper(failing, seats={"recover": {"alive": alive_map({B: False}), "wall": lambda *a: None,
                                       "starter": FakeStarter(fail=True)}}).run_pass(T0 + M)
    assert failing.holder("allocator").session == B                           # the old tenure stands
    assert [r["outcome"] for r in recover.attempts(failing.store, "allocator")] == ["failed"]
    assert len([m for m in backend2.sent if m["session"] == P and "could not be recovered" in m["message"]]) == 1


def test_unknown_liveness_decides_nothing_a_stood_down_role_is_left_alone_and_recovery_waits_for_readiness():
    s, backend = wired()
    s.hand_over("allocator", to=B, now=T0)
    s.hand_over("inbox", to=A, now=T0)
    s.stand_down("inbox", now=T0 + M)
    unknown = lambda session: (None, "host unreadable (TimeoutError)", None)  # noqa: E731
    starter = FakeStarter(C)
    keeper(s, seats={"recover": {"alive": unknown, "wall": lambda *a: None, "starter": starter}}).run_pass(T0 + 2 * M)
    assert starter.starts == [] and recover.attempts(s.store, "allocator") == []
    gone = alive_map({A: False, B: False})
    waiting = keeper(s, ready=lambda: "no Workflowy tab is connected",
                     seats={"recover": {"alive": gone, "wall": lambda *a: None, "starter": starter}})
    report = waiting.run_pass(T0 + 3 * M)
    assert starter.starts == [] and report["steps"]["recovery"] == ["recovery waits: no Workflowy tab is connected"]
    waiting.world["ready"] = lambda: None
    waiting.next_ready = 0
    waiting.run_pass(T0 + 4 * M)
    assert [st[0] for st in starter.starts] == ["allocator"]                  # the stood-down inbox is left alone


def test_b0125_workflowy_unreadable_at_send_the_batch_still_reaches_the_adopted_primary():
    s, backend = wired()
    s.hand_over("inbox", to=A, now=T0)
    s.hand_over("primary", to=P, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    queue.admit(s.store, "inbox", {"state": "urgent", "held_at": T0, "sender": "[ap:EU5RD2]",
                                   "summary": "finished, Result ready"}, now=T0)

    def unreadable(seats):
        import oc_managers
        oc_managers.read_pages = None   # never reached: adopt_primary's own fallback is what this test proves
        raise RuntimeError("the Manager Sessions Dock could not be read")
    k = keeper(s, seats={"batch": {"primary": unreadable, "log": lambda event, **f: None, "publisher": lambda: None,
                                   "reader": lambda c, m: ("not yet", "")}})
    k.run_pass(T0 + 5)
    k.run_pass(T0 + 10)
    assert [m["session"] for m in backend.sent] == [P] and "B0001" in backend.sent[0]["message"]


def test_a_pending_intent_is_settled_by_its_message_id_and_released_only_when_its_session_is_gone():
    s, backend = wired()
    with s.store.once("wake:x") as act:
        act.intend({"session": A, "backend": "claude", "message_id": "m-lost", "message": "hello", "when": "idle"})
    keeper(s).run_pass(T0)                                                    # a minute not yet passed: left alone
    assert [p.key for p in s.store.intents_pending()] == ["wake:x"]
    alive = keeper(s, gone=lambda session: False)
    alive.run_pass(T0)
    assert [p.key for p in s.store.intents_pending()] == ["wake:x"]           # no trace, but the session lives: kept
    gone = keeper(s, gone=lambda session: session == A)
    report = gone.run_pass(T0)
    assert s.store.intents_pending() == [] and "released" in report["steps"]["intents"][0]


def test_the_watch_coverage_notice_goes_to_the_primary_once_per_change_a_covered_handover_sends_nothing_and_ack():
    s, backend = wired()
    s.hand_over("primary", to=P, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    s.hand_over("inbox", to=A, now=T0)
    clock.record_done(s.store, "watch", "check-in", next_at=T0 + 50 * M, now=T0)
    k = keeper(s)
    k.run_pass(T0 + M)
    assert health.coverage(s.store)["revision"] == 1 and backend.sent == []   # first look, covering: nothing owed
    s.hand_over("inbox", to=B, now=T0 + 2 * M)                              # a covered handover
    k.run_pass(T0 + 3 * M)
    assert health.coverage(s.store)["revision"] == 1 and [m["session"] for m in backend.sent] == [A]
    backend.busy.add(B)
    k.run_pass(T0 + 61 * M)                                                  # the check-in late: not covering
    notices = [m for m in backend.sent if "WATCH COVERAGE NOTICE" in m["message"]]
    assert len(notices) == 1 and notices[0]["session"] == P and "Revision 2;" in notices[0]["message"]
    k.run_pass(T0 + 62 * M)
    assert len([m for m in backend.sent if "WATCH COVERAGE NOTICE" in m["message"]]) == 1
    with pytest.raises(health.clock.Refused):
        health.acknowledge(s, 2, session=A)
    assert health.acknowledge(s, 1, session=P)["acknowledged"] is False
    assert health.acknowledge(s, 2, session=P)["acknowledged"] is True


def test_housekeeping_prunes_what_is_closed_and_older_than_seven_days_and_keeps_what_is_open():
    s, _ = wired()
    old, new = T0 - 8 * 86400, T0 - 86400
    with queue.edit(s.store, "inbox") as doc:
        doc["items"] = {"1": {"n": 1, "state": "relayed", "at": old, "settled_at": old},
                        "2": {"n": 2, "state": "held", "at": old}, "3": {"n": 3, "state": "relayed", "at": new}}
        doc["batches"] = {"B0001": {"id": "B0001", "state": "answered", "created_at": old},
                          "B0002": {"id": "B0002", "state": "sent", "created_at": old}}
    said = s.housekeeping(T0)
    doc = queue.read(s.store, "inbox")
    assert sorted(doc["items"]) == ["2", "3"] and sorted(doc["batches"]) == ["B0002"] and "2 closed row" in said


def test_the_installer_writes_a_system_unit_that_runs_the_keeper_and_restarts_it_never_starting_it_itself():
    import oc_engine
    text = oc_engine.unit_text(user="dan", home="/home/dan")
    assert "User=dan" in text and "Environment=HOME=/home/dan" in text and "Restart=always" in text
    assert f'ExecStart=/bin/bash "{oc_engine.HERE / "oc.sh"}" engine run' in text and "@" not in text
    assert "WantedBy=multi-user.target" in text
    commands = oc_engine.install_commands()
    assert ["sudo", "-n", "systemctl", "enable", "oc-engine.service"] in commands
    keeper = [c for c in commands if not any("oc-engine-check" in word for word in c)]   # the engine check's aside
    assert not any("start" in c or "--now" in c for c in keeper)
    import oc_tripwire
    assert "oc-engine" in oc_tripwire.DEFAULT_TIMERS["system"]               # a tripwire halt freezes it


def test_meta_looks_first_and_records_what_it_sees_in_the_one_journal():
    s, _ = wired()
    feeds = memory_feeds()
    sid = "cc-55555555-0000-0000-0000-000000000005"
    k = keeper(s, meta={"feeds": feeds})
    k.run_pass(T0 - 5)                                                        # the first look: the baseline
    feeds["claude"].put({"id": sid, "title": "[ap:PROG01]-001 · Demo", "program": "[ap:PROG01]", "busy": True,
                         "created": T0, "labels": {}, "role": "seat"})
    report = k.run_pass(T0)
    assert report["steps"]["meta"] == ["observed 1 seat.started"] and "meta" not in report["errors"]
    assert [(e["kind"], e["module"], e["session"]) for e in s.store.events()] == [("seat.started", "meta", sid)]
    feeds["claude"].changes = lambda *a: (_ for _ in ()).throw(ConnectionError("down"))
    report = k.run_pass(T0 + 5)                                               # a silent feed: reported, the pass goes on
    assert report["errors"]["meta"][0].startswith("claude: ConnectionError") and "seats" not in report["errors"]


# ---------------------------------------------------------------------------------------------- RT: the real path

PROG = "[ap:DEMO01]"
COND = "cc-c0dc0000-0000-4000-8000-000000000042"
IDLE_ON_A_BACKGROUND_TASK = {"owner": "host", "state": "ready", "generation": 3, "last_input_uuid": "u1",
                             "native_session_state": "idle", "background_tasks": {"b1": {}},
                             "native_state_required": True}   # the host's record of a turn ended on a background task


def scripted_host(record: dict):
    """The host's Catalog in memory, a session's phase read the production way (feeds.HostClaude.phase: the host's
    `state` record through oc_claude.seat_phase; idle with background tasks is waiting) over the record a test scripts."""
    from engine.meta.feeds import HostClaude, MemoryClaude

    class ScriptedHost(MemoryClaude):
        def __init__(self):
            super().__init__()
            self.host = HostClaude()
            self.host._call = lambda verb, **kw: dict(record) if verb == "state" else pytest.fail(f"host verb {verb}")

        def phase(self, sid):
            return self.host.phase(sid)
    return ScriptedHost()


def a_conductor_on_a_background_task(monkeypatch, start: float, *, again=None):
    """A keeper process on a memory store with a real Switchboard: one watched Conductor started on its launch, whose
    turn ends idle on a background task (the host's record), decided after the handover grace; every ring through the
    inbox's real ring. ``again()``: runs between two passes of the same keeper (a table changed under it), then a
    second turn end follows a Manager's steer the same way. → (seats, keeper, rings)."""
    import oc_inbox_agent as ia
    from engine.switchboard import watches as W
    from test_engine_watches import CLAUDE, QUICK, card, row
    s, _ = wired()
    monkeypatch.setattr(ia, "seats", lambda: s)
    s.hand_over("inbox", to=A, now=start - 3600)
    s.hand_over("primary", to=P, title="Manager-Session-346", ending="adopted", tell=False, now=start - 3600)
    feeds = {**memory_feeds(), "claude": scripted_host(IDLE_ON_A_BACKGROUND_TASK)}
    feeds["records"].roots[PROG] = {"name": f"{PROG} ⚡ QUICK · Demo #prog", "note": QUICK.format(state="working", more=""),
                                    "id": "root-demo", "registry": [row(1, COND)], "children": []}
    rings: list = []
    k = keeper(s, meta={"feeds": feeds},
               switchboard={"ring": lambda w, r, now: rings.append(r) or ia.ring(w, r, now=now, words=lambda t: (0, "")),
                            "settle": lambda now: {}, "restarts": lambda: [],
                            "stall": lambda target, now: {"stalled": False, "why": "active"}})
    k.run_pass(start - 20)                                    # the process's first pass: its table read, Meta's cursors
    W.register(s.store, key="DEMO01", target=COND, program=PROG, conductor=True, by="oc.sh quick", now=start - 15)
    host = feeds["claude"]
    host.receipts[(COND, "u1")] = {"stamp": CLAUDE["launch"]}
    host.put(card(COND, PROG, start - 10, busy=True, last_input_uuid="u1"))
    feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-demo", "parent": None})
    k.run_pass(start)                                         # it started on its launch
    host.put({**host.session(COND), "busy": False})           # its turn ends: idle, one background task running
    k.run_pass(start + 60)
    k.run_pass(start + 60 + W.HANDOVER_GRACE + 1)             # a Conductor's turn end waits out the handover grace
    if again is not None:
        again()
        host.take_input(COND, "u2", CLAUDE["fork's steer"], busy=True)
        k.run_pass(start + 600)
        host.put({**host.session(COND), "busy": False})       # it acknowledged, and waits on its background task again
        k.run_pass(start + 660)
        k.run_pass(start + 660 + W.HANDOVER_GRACE + 1)
    return s, k, rings


def test_a_conductor_waiting_on_a_background_task_is_logged_by_a_real_keeper_and_said_as_waiting_if_its_table_fails(
        tmp_path, monkeypatch):
    """RT ([ap:5IBD5M], [ap:S6NTTA]) through the real path ([ap:RVDI86]): a real keeper pass, a real Switchboard, the
    shipped table, a host record idle on a background task. It is seat.waiting, logged and never rung, and stays so
    when the table changes on disk under the running keeper (tonight's glitch: the heartbeat merge's new sender); a
    keeper that starts on a table it cannot read says so in its heartbeat (and oc.sh engine check judges it), and the
    same turn end it sends is said as waiting, never as a stop."""
    import oc_engine
    import oc_inbox_agent as ia
    from engine.seats import policy
    table = tmp_path / "delivery.toml"
    shipped = policy.TABLE_PATH.read_text(encoding="utf-8")
    table.write_text(shipped, encoding="utf-8")
    monkeypatch.setenv(policy.TABLE_ENV, str(table))
    unknown = ('\n[[row]]\nwhy = "a new sender"\nkinds = ["notice"]\nsenders = ["Engine check, the next one"]\n'
               'class = "at once"\n')                       # a row this code refuses, as 25c090b2's refused 3fae9c9b's
    s, k, rings = a_conductor_on_a_background_task(
        monkeypatch, T0, again=lambda: table.write_text(shipped + unknown, encoding="utf-8"))
    waits = [e for e in s.store.events() if e["kind"] == "seat.waiting"]
    assert rings == [] and [(e["cause"], e["delivery"]) for e in waits] == [("resume", "log only"),
                                                                             ("manager", "log only")]
    assert "background task" in waits[0]["said"] and health.TABLE not in k.heartbeat()["errors"]
    assert ia.load()["items"] == {}                           # nothing reached the inbox: a normal condition
    monkeypatch.setattr(policy, "_LOADED", {})                # a restart: a new process reads the table, now unreadable
    s, k, rings = a_conductor_on_a_background_task(monkeypatch, T0 + 3600)
    (error,) = k.heartbeat()["errors"][health.TABLE]
    assert error.startswith("TableError: ") and "unknown 'Engine check, the next one'" in error
    (ring,) = rings
    assert (ring["kind"], ring["event"], ring["class"]) == ("waiting", "seat.waiting", "batch")
    summary = ia.load()["items"]["1"]["summary"]
    assert summary.startswith(f"{PROG}'s Conductor {COND[:11]} is waiting on its own background work")
    assert "stopped without a next step" not in summary
    beat = health.keeper(s.store)
    verdict = oc_engine.judge(T0 + 3800, {"installed": True, "active": "active", "sub": "running", "restarts": 0,
                                          "since": T0}, {k_: beat.get(k_) for k_ in ("pass", "at", "pid", "errors")},
                              None, {})
    assert verdict["state"] == verdict["kind"] == "table" and "cannot read its delivery table" in verdict["reason"]
    assert "unknown 'Engine check, the next one'" in verdict["reason"]


# ---------------------------------------------------------------------------------------------- RB: a finish never lost

RESULT = "[ap:RES0RB]"
ENDED_DONE = {"owner": "host", "state": "ready", "generation": 3, "last_input_uuid": "u1",
              "native_session_state": "idle", "native_state_required": True}   # a turn ended: nothing in the background


def a_conductor_whose_session_goes(monkeypatch, start: float, *, record: dict, lands: bool, archived_after):
    """A keeper process on a memory store with a real Switchboard, passing every five seconds as the service does: one
    watched Conductor of a quick program, started on its launch, whose turn ends as the host's ``record`` says (and,
    when it ``lands``, after it wrote its Result: quick_state done naming its Result socket, the socket's heading);
    ``archived_after`` seconds later the host archives its session (None: never). Every ring through the inbox's real
    ring, with the shipped table. → (seats, rings)."""
    import oc_inbox_agent as ia
    from engine.switchboard import watches as W
    from test_engine_watches import CLAUDE, QUICK, card, row
    s, _ = wired()
    monkeypatch.setattr(ia, "seats", lambda: s)
    s.hand_over("inbox", to=A, now=start - 3600)
    s.hand_over("primary", to=P, title="Manager-Session-346", ending="adopted", tell=False, now=start - 3600)
    feeds = {**memory_feeds(), "claude": scripted_host(record)}
    root = {"name": f"{PROG} ⚡ QUICK · Demo #prog", "note": QUICK.format(state="working", more=""), "id": "root-demo",
            "registry": [row(1, COND)], "children": []}
    feeds["records"].roots[PROG] = root
    rings: list = []
    k = keeper(s, meta={"feeds": feeds},
               switchboard={"ring": lambda w, r, now: rings.append(r) or ia.ring(w, r, now=now, words=lambda t: (0, "")),
                            "settle": lambda now: {}, "restarts": lambda: [],
                            "stall": lambda target, now: {"stalled": False, "why": "active"}})
    k.run_pass(start - 20)                                    # the process's first pass: its table read, Meta's cursors
    W.register(s.store, key="DEMO01", target=COND, program=PROG, conductor=True, by="oc.sh quick", now=start - 15)
    host = feeds["claude"]
    host.receipts[(COND, "u1")] = {"stamp": CLAUDE["launch"]}
    host.put(card(COND, PROG, start - 10, busy=True, last_input_uuid="u1"))
    feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-demo", "parent": None})
    k.run_pass(start)                                         # it started on its launch
    if lands:                                                 # its Result: the socket's heading, then quick_state done
        feeds["records"].sockets[RESULT] = {"name": f"{RESULT} Result #prog-result", "note": "\n" * 9 + "## Result\n"}
        root["note"] = QUICK.format(state="done", more=f"  result: '{RESULT}'\n")
        feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-demo", "parent": None})
    ended = start + 60
    host.put({**host.session(COND), "busy": False})           # its turn ends
    k.run_pass(ended)
    for t in range(5, int(4 * W.HANDOVER_GRACE) + 1, 5):     # a pass every five seconds, through the grace and past it
        if archived_after is not None and t == archived_after:
            record["archived"] = True                         # the host archives the session: Meta reads it gone
            host.put({**host.session(COND), "archived": True})
        k.run_pass(ended + t)
    return s, rings


@pytest.mark.parametrize("record, lands, archived_after, rung, logged", [
    pytest.param(ENDED_DONE, True, 10, ["socket.landed"], [],
                 id="its Result, then its session archived inside the handover grace: the finish rings once"),
    pytest.param(ENDED_DONE, True, 60, ["socket.landed"], ["seat.rested"],
                 id="its Result rang, then its session archived: a rest"),
    pytest.param(IDLE_ON_A_BACKGROUND_TASK, False, None, [], ["seat.waiting"],
                 id="waiting on its background task: logged"),
])
def test_a_finish_rings_once_however_soon_its_session_goes_through_a_real_keeper(monkeypatch, record, lands,
                                                                                archived_after, rung, logged):
    """RB ([ap:AFTRME]; RT's finding 1, [ap:5IBD5M]) through the real path ([ap:RVDI86]): a real keeper pass every five
    seconds, a real Switchboard, the shipped table and a scripted host record. A Conductor that lands its Result and
    whose session the host archives inside the 30 s handover grace has its finish rung, once, as the finish it is
    (socket.landed, batch: nobody waits on it), never journalled as a rest; a finish that already rang leaves the later
    end of its session a rest; a Conductor waiting on its background work stays logged."""
    import oc_inbox_agent as ia
    s, rings = a_conductor_whose_session_goes(monkeypatch, T0, record=dict(record), lands=lands,
                                              archived_after=archived_after)
    verdicts = [e for e in s.store.events() if e["module"] == "sb" and e["kind"].startswith(("seat.", "socket."))]
    assert [r["event"] for r in rings] == rung and [e["kind"] for e in verdicts] == rung + logged
    assert all(e["delivery"] == "log only" for e in verdicts if e["kind"] in logged)
    items = ia.load()["items"]
    assert len(items) == len(rung)                            # one item per ring: the finish never twice, a rest never
    if rung:
        (ring,) = rings
        assert (ring["kind"], ring["class"]) == ("result", "batch")
        assert items["1"]["summary"].startswith(f"{PROG} finished, Result ready: {RESULT}")
    if "seat.rested" in logged:
        assert verdicts[-1]["said"] == "its session is gone after its Result"


def test_a_store_on_disk_shares_the_heartbeat_with_a_cli_reader(tmp_path):
    store = Store.open(tmp_path / FILE_NAME)
    backend = FakeBackend()
    from engine.seats import Seats
    s = Seats(store, door=Door(store, {"claude": backend, "opencode": backend}))
    keeper(s).run_pass(T0)
    reader = Store.open(tmp_path / FILE_NAME)
    assert health.keeper(reader)["pass"] == 1
