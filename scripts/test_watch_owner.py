"""P3 [ap:Y1I5DT] rev 2.5, E2 Leg E: the `owner` disposition (§4.6), the default judged again (§4.5, L4), the reopen
check with `owner` (E2.2), the 24-hour step and *Every item ends* (E2.5), and B5's OpenCode Manager class (E2.1)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from engine.seats import Seats, queue
from engine.store import Store
from test_engine_meta import C1, C2, P, T0, build
from test_watch_items import held_seats, item, row, watch

DAY = 86400
J = "cc-33333333-0000-0000-0000-000000000003"     # a job of the program P
O = "ses_job0000000000000000000001"               # an OpenCode job
ENGINE = "Standing seats"


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def entry(reason="stalled:own_turn", *, subject=J, cls="job", program=P, judged=None, source="card",
          default=None, n=1):
    it = item(reason, subject=subject, detail={"class": cls, "program": program})
    return {"n": n, "item": it, "source": source, "state": "new", "default": default or {"how": "owner"},
            "judged": judged or {}}


LIVE = {"class": "job", "program": P, "program_status": "running", "conductor": C2, "conductor_live": True}


def judged_item(store, reason="stalled:own_turn", *, subject=J, facts=None, at=T0 + 1, raised=T0):
    w = watch()
    facts = {**LIVE, **(facts or {})}
    n = w.raise_item(store, item(reason, subject=subject, at=raised,
                                 detail={k: facts.get(k) for k in ("class", "program", "program_status")}),
                     source="card")
    assert w.judge(store, {n: facts}, at=at) == [n]
    return n


class Relay:
    """oc_inbox_agent.steer's double: the program relay's argv, keywords and the card text it was handed."""

    def __init__(self, rc=0, dispatched=True):
        self.calls, self.rc, self.dispatched = [], rc, dispatched

    def __call__(self, argv, **kw):
        with open(argv[argv.index("--file") + 1], encoding="utf-8") as fh:
            self.calls.append((argv, kw, fh.read()))
        if self.dispatched and kw.get("on_dispatch"):
            kw["on_dispatch"]({"conversation": C2, "backend": "claude", "message_id": "m1"})
        return self.rc, ("✅ delivered" if self.rc == 0 else "NOT SENT: no live Conductor")


def no_deliver(monkeypatch):
    monkeypatch.setattr(Seats, "deliver", lambda *a, **kw: pytest.fail("never Seats.deliver (address.py 139-150)"))


# ------------------------------------------------------------------ §4.6: the defaults (rev 2.5, K2, Q5(c))

@pytest.mark.parametrize("reason,subject,facts,expected", [
    ("stalled:own_turn", J, {"program": None}, {"how": "close", "force": True}),
    ("stalled:advisory", J, {"program": None}, {"how": "close", "force": False}),
    ("work_unknown", J, {"program": P, "program_status": "done"}, {"how": "owner"}),
    ("never_started", J, {"program": P, "program_status": "sealed"}, {"how": "close", "force": False}),
    ("collection_refused:readback", J, {"program": None}, {"how": "close", "force": False}),
    ("schedule", J, {"program": P, "program_status": "running"}, {"how": "owner"}),
    ("stalled:own_turn", J, {"class": "conductor", "program": P}, {"how": "owner"}),
    ("stalled:own_turn", J, {"class": "manager", "program": None}, {"how": "owner"}),
    ("work_unknown", J, {"class": "standing", "program": None}, {"how": "owner"}),
    ("self_started_turn", J, {"class": "base", "program": None}, {"how": "owner"}),
    ("schedule_unknown", J, {"class": "unknown", "program": None}, {"how": "owner"}),
    ("work_unknown", O, {"program": None}, {"how": "owner"}),          # OpenCode is never closed (no_process): its owner
    ("class_unknown", J, {"class": "unknown"}, {"how": "todo"}),
    ("owner_uncertain", J, {"program": None, "frontend": "alive"}, {"how": "close", "force": True}),
    ("owner_uncertain", J, {"program": None, "frontend": "absent"}, {"how": None}),
    ("owner_uncertain", J, {"program": None, "frontend": "absent", "lock_holders": [{"pid": 7, "binding": False}]},
     {"how": "owner", "recovery": "lock"}),
    ("owner_uncertain", J, {"program": P, "program_status": "running", "frontend": "alive"}, {"how": "owner"}),
    ("close_stuck", J, {}, {"how": "dan"}),
    ("release_stuck", J, {"class": "conductor"}, {"how": "dan"}),
    ("defunct_child", J, {}, {"how": None}),
    ("orphan_descendant", J, {}, {"how": None}),
    ("hold_orphaned", J, {"class": "standing"}, {"how": "release"}),
    ("work_cut_by_close", J, {}, {"how": "steer"}),
    ("socket_unresolved", J, {}, {"how": "close", "force": False}),
    ("socket_unresolved", J, {"class": "conductor"}, {"how": "dan"}),
])
def test_rev_2_5_defaults_table(reason, subject, facts, expected):
    assert watch().default_for(item(reason, subject=subject, detail=facts), source="card") == expected


# ------------------------------------------------------------------ §4.6: the owner, nearest live first

def test_the_owner_is_the_nearest_live_owner_that_is_not_the_session():
    w = watch()
    assert w.owner_of(entry(judged=LIVE)) == {"to": "conductor", "program": P, "session": C2}
    assert w.owner_of(entry(judged={**LIVE, "conductor": J}))["to"] == "manager"            # the stuck one itself
    assert w.owner_of(entry(judged={**LIVE, "conductor_live": False}))["to"] == "manager"   # its Conductor closed
    assert w.owner_of(entry(judged=LIVE), stuck={C2})["to"] == "manager"                    # its Conductor stuck
    assert w.owner_of(entry(program=None, judged={**LIVE, "program": None}))["to"] == "manager"
    for cls in ("conductor", "standing", "base", "unknown"):
        assert w.owner_of(entry(cls=cls, judged={**LIVE, "class": cls}))["to"] == "manager"
    assert w.owner_of(entry(cls="manager", judged={**LIVE, "class": "manager"}))["to"] == "desk"
    census = entry("over_line", subject="store:demo", cls=None, source="census",
                   default={"how": "steer", "target": P})
    assert w.owner_of(census) == {"to": "conductor", "program": P, "session": None}
    assert w.owner_of(entry("envelope_unreviewed:X", subject="host", cls=None, program=None)) is None


def test_a_stuck_conductor_is_read_from_the_watch_queue():
    w, store = watch(), Store.memory()
    n = judged_item(store)
    w.raise_item(store, item("stalled:own_turn", subject=C2, detail={"class": "conductor", "program": P}),
                 source="card")
    assert w.owner_of(row(store, n), stuck=w.stuck(store))["to"] == "manager"


# ------------------------------------------------------------------ §4.6: --as owner, through the classed ingress

def test_dispose_owner_relays_the_card_to_the_programs_conductor_as_the_engine(monkeypatch):
    import oc_inbox_agent
    w, seats = watch(), held_seats()
    n = judged_item(seats.store, facts={"boundary_at": T0 - 100})
    relay = Relay()
    monkeypatch.setattr(oc_inbox_agent, "steer", relay)
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: pytest.fail("a live Conductor takes it"))
    no_deliver(monkeypatch)
    answer = w.act(seats, n, session=C1, how="owner", why="[ap:RULE01]", at=T0 + 2)
    [(argv, kw, text)] = relay.calls
    assert argv[0] == P and "--asks" in argv and "--rules" not in argv and kw["engine"] == ENGINE
    assert f"oc.sh seat close {J} --force" in text
    assert iso(T0 + 2 * DAY) in text                              # part 2 §4.1: 48 h from the latest of raising, boundary
    assert answer["item"]["disposed"]["how"] == "owner"
    assert answer["item"]["disposed"]["by"] == {"kind": "watch_seat", "ref": f"item:{n}", "attested": False}
    assert answer["owner"] == {"to": "conductor", "program": P, "session": C2}
    assert answer["state"] == "settled"


def test_owner_cards_to_the_manager_and_the_desk_use_the_alert_ingress(monkeypatch):
    import oc_inbox_agent
    w, seats = watch(), held_seats()
    calls = []
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: calls.append((a, kw)) or {"delivery": "batch"})
    monkeypatch.setattr(oc_inbox_agent, "steer", lambda *a, **kw: pytest.fail("no Conductor route"))
    no_deliver(monkeypatch)
    conductor = judged_item(seats.store, subject=C2, facts={"class": "conductor"})
    manager = judged_item(seats.store, subject="cc-44444444-0000-0000-0000-000000000004",
                          facts={"class": "manager", "program": None})
    w.act(seats, conductor, session=C1, how="owner", at=T0 + 2)
    w.act(seats, manager, session=C1, how="owner", at=T0 + 3)
    assert [kw["kind"] for _, kw in calls] == ["watch-item", "watch-item"]
    assert all(kw["sender"] == ENGINE for _, kw in calls)
    assert "Manager on duty" in calls[0][0][0] and f"oc.sh seat close {C2} --force" in calls[0][0][0]
    assert "Desk" in calls[1][0][0] and "never final-closed" in calls[1][0][0]
    assert row(seats.store, conductor)["owner"]["to"] == "manager"
    assert row(seats.store, manager)["owner"]["to"] == "desk"


def test_an_opencode_owner_card_names_openCodes_own_abort(monkeypatch):
    import oc_inbox_agent
    w, seats = watch(), held_seats()
    n = judged_item(seats.store, "work_unknown", subject=O, facts={"conductor": None})
    calls = []
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: calls.append((a, kw)) or {"delivery": "batch"})
    w.act(seats, n, session=C1, how="default", at=T0 + 2)
    text = calls[0][0][0]
    assert f"oc.sh room session {O}" in text and "oc.sh native status" in text
    assert "seat cancel" not in text and "seat close" not in text
    assert row(seats.store, n)["item"]["disposed"]["how"] == "owner"


def test_a_conductor_that_takes_nothing_passes_the_card_to_the_manager(monkeypatch):
    import oc_inbox_agent
    w, seats = watch(), held_seats()
    n = judged_item(seats.store)
    relay, calls = Relay(rc=1, dispatched=False), []
    monkeypatch.setattr(oc_inbox_agent, "steer", relay)
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: calls.append((a, kw)) or {"delivery": "batch"})
    w.act(seats, n, session=C1, how="owner", why="[ap:RULE01]", at=T0 + 2)
    assert len(relay.calls) == 1 and len(calls) == 1 and "Manager on duty" in calls[0][0][0]
    assert row(seats.store, n)["owner"]["to"] == "manager"


def test_the_cli_takes_as_owner(monkeypatch, capsys):
    import oc_inbox_agent
    import oc_standing
    w, seats = watch(), held_seats()
    n = judged_item(seats.store, facts={"class": "conductor"}, subject=C2)
    monkeypatch.setattr(Seats, "open", classmethod(lambda cls: seats))
    monkeypatch.setattr(oc_standing, "caller_session", lambda: C1)
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: {"delivery": "batch"})
    assert oc_standing.main(["item", "watch", str(n), "--as", "owner"]) == 0
    assert "owner" in capsys.readouterr().out and row(seats.store, n)["item"]["disposed"]["how"] == "owner"


# ------------------------------------------------------------------ E2.2: the reopen check includes owner; no term

def test_an_owner_card_reopens_after_seven_days_while_its_cause_stands():
    w, store = watch(), Store.memory()
    n = judged_item(store)
    w.dispose(store, n, by={"kind": "watch_seat", "ref": f"item:{n}", "attested": False}, how="owner", at=T0)
    assert not w.reopen(store, {}, at=T0 + 7 * DAY - 1)
    assert w.reopen(store, {}, at=T0 + 7 * DAY) == [n]
    assert row(store, n)["state"] == "new" and row(store, n)["item"]["disposed"]["how"] == "owner"


@pytest.mark.parametrize("reason,how", [("close_stuck", "dan"), ("release_stuck", "dan"), ("class_unknown", "todo"),
                                        ("work_cut_by_close", "steer"), ("envelope_unreviewed:X", "todo")])
def test_a_disposition_with_no_term_never_reopens(reason, how):
    w, store = watch(), Store.memory()
    n = w.raise_item(store, item(reason), source="card")
    w.dispose(store, n, by={"kind": "watch_seat", "ref": f"item:{n}", "attested": False}, how=how, at=T0)
    assert not w.reopen(store, {}, at=T0 + 30 * DAY)
    assert row(store, n)["state"] == "settled"


# ------------------------------------------------------------------ §4.5, L4: the default judged again

def index_world(meta, *, status="running", version=1, conductor=C2):
    from engine.meta import index
    index.ensure(meta.store)
    with meta.store.write("meta") as tx:
        index.put_program(tx, {"handle": P, "status": status, "version": version, "conductor": conductor,
                               "conductor_n": 1})
        index.put_sessions(tx, [{"id": J, "backend": "claude", "program": P, "facts": {"class": "job"},
                                 "created": T0, "updated_at": T0},
                                {"id": C2, "backend": "claude", "program": P, "facts": {"class": "conductor"},
                                 "created": T0, "updated_at": T0}])


def test_a_default_follows_its_programs_state():
    from engine.meta import items as intake
    w = watch()
    meta, _, _ = build()
    index_world(meta)
    n = w.raise_item(meta.store, item("stalled:own_turn", subject=J,
                                      detail={"program": P, "program_status": "running"}), source="card")
    report = {"did": [], "errors": []}
    intake.sync(meta, T0 + 1, report)
    assert row(meta.store, n)["default"] == {"how": "owner"}
    assert (row(meta.store, n)["judged"]["conductor"], row(meta.store, n)["judged"]["version"]) == (C2, 1)
    index_world(meta, status="done", version=2)
    intake.sync(meta, T0 + 2, report)
    assert row(meta.store, n)["default"] == {"how": "close", "force": True}
    assert row(meta.store, n)["judged"]["version"] == 2 and report["errors"] == []
    before = meta.store.db.total_changes
    intake.sync(meta, T0 + 3, report)                                  # nothing changed: nothing written
    assert row(meta.store, n)["judged"]["at"] == T0 + 2
    assert meta.store.db.total_changes - before < 5


def test_a_reopened_row_and_its_24_hour_step_are_judged_again():
    from engine.meta import items as intake
    w = watch()
    meta, _, _ = build()
    index_world(meta)
    n = w.raise_item(meta.store, item("stalled:own_turn", subject=J, detail={"program": P}), source="card")
    report = {"did": [], "errors": []}
    intake.sync(meta, T0 + 1, report)
    assert row(meta.store, n)["judged"]["at"] == T0 + 1
    intake.sync(meta, T0 + DAY, report)                                # its 24-hour step: a fresh judgment
    assert row(meta.store, n)["judged"]["at"] == T0 + DAY
    w.dispose(meta.store, n, by={"kind": "keeper", "ref": "undisposed:24h", "attested": False}, how="owner",
              at=T0 + DAY)
    intake.sync(meta, T0 + 8 * DAY, report)                            # reopened: judged again
    assert row(meta.store, n)["state"] == "new" and row(meta.store, n)["judged"]["at"] == T0 + 8 * DAY


# ------------------------------------------------------------------ E2.5: the 24-hour step, and every item ends

def test_the_24_hour_step_goes_to_the_owner_by_the_owner_path(monkeypatch):
    import oc_inbox_agent
    w, seats = watch(), held_seats()
    owned = judged_item(seats.store)                                               # default owner: its Conductor
    closing = judged_item(seats.store, subject="cc-55555555-0000-0000-0000-000000000005",
                          facts={"program": None, "program_status": None})          # default close: the Manager
    relay, calls = Relay(), []
    monkeypatch.setattr(oc_inbox_agent, "steer", relay)
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: calls.append((a, kw)) or {"delivery": "batch"})
    no_deliver(monkeypatch)
    assert not w.escalate(seats, at=T0 + DAY - 1)
    assert sorted(w.escalate(seats, at=T0 + DAY)) == sorted([owned, closing])
    by = {"kind": "keeper", "ref": "undisposed:24h", "attested": False}
    assert row(seats.store, owned)["item"]["disposed"] == {"by": by, "how": "owner", "at": T0 + DAY}
    assert row(seats.store, closing)["item"]["disposed"] == {"by": by, "how": "owner", "at": T0 + DAY}
    assert len(relay.calls) == 1 and len(calls) == 1 and "keeper" in calls[0][0][0]
    assert not w.escalate(seats, at=T0 + DAY + 5)


def test_census_items_keep_their_own_defaults_at_24_hours(monkeypatch):
    import oc_inbox_agent
    w, seats = watch(), held_seats()
    steer = w.raise_item(seats.store, item("over_line", subject="store:demo", generation="rev 2",
                                           detail={"owner": P}), source="census")
    dan = w.raise_item(seats.store, item("over_line", subject="workflowy:held", generation=None,
                                         detail={"owner": P}), source="census")
    relay, calls = Relay(), []
    monkeypatch.setattr(oc_inbox_agent, "steer", relay)
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: calls.append((a, kw)) or {"delivery": "batch"})
    assert sorted(w.escalate(seats, at=T0 + DAY)) == sorted([steer, dan])
    [(argv, _, text)] = relay.calls
    assert argv[0] == P and "census line store:demo" in text and "seat close" not in text
    assert row(seats.store, steer)["item"]["disposed"]["how"] == "owner"
    assert len(calls) == 1 and row(seats.store, dan)["item"]["disposed"]["how"] == "dan"


def test_the_24_hour_step_escalates_only_close_owner_and_dan_defaults(monkeypatch):
    import oc_inbox_agent
    w, seats = watch(), held_seats()
    calls = []
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: calls.append((a, kw)) or {"delivery": "batch"})
    quiet = [w.raise_item(seats.store, item(reason, subject=f"cc-6666666{i}-0000-0000-0000-000000000006"),
                          source="card")
             for i, reason in enumerate(("defunct_child", "orphan_descendant", "work_cut_by_close", "class_unknown"))]
    assert w.escalate(seats, at=T0 + DAY) == [] and calls == []
    assert all(row(seats.store, n)["state"] == "new" for n in quiet)


def test_the_keeper_releases_an_orphaned_hold_at_24_hours(monkeypatch):
    import seat_turn
    w, seats = watch(), held_seats()
    n = w.raise_item(seats.store, item("hold_orphaned", detail={"class": "standing",
                                                                 "holds": [{"class": "tenure", "ref": "tenure:7"}]}),
                     source="program_core")
    calls = []
    monkeypatch.setattr(seat_turn, "release", lambda sid, ref, by: calls.append((sid, ref, by)) or {"ok": True})
    assert w.escalate(seats, at=T0 + DAY) == [n]
    by = {"kind": "keeper", "ref": "orphaned:24h", "attested": False}
    assert calls == [(C1, "tenure:7", by)]
    assert row(seats.store, n)["item"]["disposed"] == {"by": by, "how": "release", "at": T0 + DAY}


def test_the_keeper_aborts_an_opencode_item_at_its_deadline(monkeypatch):
    import oc_client
    w, seats = watch(), held_seats()
    n = judged_item(seats.store, "never_started", subject=O, facts={"program": None, "boundary_at": T0 - 10})
    calls = []
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: calls.append(sid) or (200, True))
    deadline = T0 + 2 * DAY
    assert row(seats.store, n)["judged"]["deadline"] == deadline
    assert w.final_abort(seats, at=deadline - 1) == [] and calls == []
    assert w.final_abort(seats, at=deadline) == [n] and calls == [O]
    assert row(seats.store, n)["item"]["disposed"]["by"] == {"kind": "keeper", "ref": "final:never_started",
                                                             "attested": False}
    assert w.final_abort(seats, at=deadline + 5) == [] and calls == [O]     # once for its deadline


@pytest.mark.parametrize("facts", [{"class": "manager"}, {"held": True}, {"boundary_at": T0 + DAY}])
def test_the_keepers_abort_never_reaches_a_manager_a_held_or_a_recently_active_session(monkeypatch, facts):
    import oc_client
    w, seats = watch(), held_seats()
    n = judged_item(seats.store, "never_started", subject=O, facts={"program": None, **facts})
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: pytest.fail("excluded"))
    assert w.final_abort(seats, at=T0 + 2 * DAY + 1) == []
    assert row(seats.store, n)["state"] == "new"


def test_seats_step_runs_the_24_hour_step_and_the_deadline_abort(monkeypatch):
    import oc_client
    import oc_inbox_agent
    from engine.seats import duties, health
    seats = held_seats()
    judged_item(seats.store, "never_started", subject=O, facts={"program": None, "conductor": None})
    calls = []
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: calls.append(sid) or (200, True))
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: {"delivery": "batch"})
    monkeypatch.setattr(duties, "step", lambda kind: (lambda *a, **kw: None))      # only the watch's part here
    monkeypatch.setattr(health, "coverage_step", lambda *a, **kw: None)
    report = seats.step(T0 + 2 * DAY + 1)
    assert calls == [O] and report["errors"] == []
    assert any("24-hour" in line for line in report["did"]) and any("abort" in line for line in report["did"])


# ------------------------------------------------------------------ B5: an OpenCode Manager reads class manager

def test_an_opencode_manager_reads_class_manager_never_by_its_title():
    from engine.meta import items as intake
    meta, _, _ = build()
    manager = {"id": "ses_mgr", "backend": "opencode", "facts": {"id": "ses_mgr", "agent": "manager",
                                                                    "metadata": None, "title": "anything"}}
    worker = {"id": "ses_wrk", "backend": "opencode",
              "facts": {"id": "ses_wrk", "agent": "manager", "metadata": {"quick": True, "socket": "[ap:S]"},
                        "title": "Manager-Session-999"}}
    titled = {"id": "ses_ttl", "backend": "opencode", "facts": {"id": "ses_ttl", "agent": "build", "metadata": None,
                                                                   "title": "Manager-Session-999"}}
    assert intake.detail_of(meta, manager)["class"] == "manager"
    assert intake.detail_of(meta, worker)["class"] == "unknown"
    assert intake.detail_of(meta, titled)["class"] == "unknown"


# ------------------------------------------------------------------ the engine's own label, pinned

def test_the_owner_card_reads_as_the_engine_never_as_dans_words(monkeypatch, tmp_path):
    import oc_inbox_agent
    import oc_steer
    seen = {}
    card = tmp_path / "card.md"
    card.write_text("Watch item 4: a card.", encoding="utf-8")
    monkeypatch.setattr(oc_steer, "identify", lambda: {"conversation": None, "manager": False})   # the keeper
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_steer, "manager_session_and_source", lambda args: pytest.fail("never a Manager's stamp"))

    async def conductor(program, sid, sessions, error):
        return {"id": C2, "backend": "claude"}, "root", "Demo", {"number": 1}

    async def claude(args, session, short, row_, text, nnn, who=None, **kw):
        voice = oc_steer.voice(who, args.rules, nnn)
        seen["message"] = oc_steer.compose(text, args.rules, nnn, sender=voice["sender"], under=voice["under"],
                                           reply=voice["reply"])
        seen["stamp"] = oc_steer.steer_stamp(seen["message"], who, say=False)
        return 0

    monkeypatch.setattr(oc_steer, "resolve_conductor", conductor)
    monkeypatch.setattr(oc_steer, "run_claude", claude)
    rc, _ = oc_inbox_agent.steer([P, "--asks", "--file", str(card)], engine=ENGINE)
    assert rc == 0
    assert seen["message"].startswith(f"{ENGINE} writes:") and "Dan" not in seen["message"].split(":", 1)[0]
    assert (seen["stamp"]["sender"], seen["stamp"]["sender_kind"]) == ("engine", "script")


# ------------------------------------------------------------------ oc.sh seat cancel: OpenCode's own abort

def test_seat_cancel_aborts_an_opencode_turn_and_refuses_neon(monkeypatch, capsys):
    import oc_client
    import oc_seat
    calls = []
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: calls.append(sid) or (200, True))
    assert oc_seat.main(["cancel", O, "--note", "watch item 4"]) == 0
    assert calls == [O] and "interrupt" in capsys.readouterr().out.lower()
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (404, {"name": "NotFound"}))
    assert oc_seat.main(["cancel", O, "--note", "watch item 4"]) != 0
    with pytest.raises(SystemExit, match="cc-"):
        oc_seat.main(["cancel", "agy-77777777-0000-0000-0000-000000000007", "--note", "x"])
