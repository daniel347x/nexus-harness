"""Immutable W2-B P4 acceptance: durable episodes, scheduled waits, and watch owners."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import threading
from types import SimpleNamespace as NS

import pytest

from engine.msg import Mail
from engine.room import Room
from engine.store import Store, StoreError
from engine.switchboard import Switchboard
from engine.switchboard import watches as W
from program_cards import ProgramCards
from test_w2b_mail_gate_lock_order import (
    CONDUCTOR, MANAGER, PROGRAM, SCRIPTS, T0, WORKER,
    invoke, live, mailbox, require_feature, tables,
)


def answer(data=None, items=None):
    return {"ok": True, "as_of": T0, "coverage": {"store": "ok"}, "stale": [], "data": data,
            "items": items, "has_more": False, "next_cursor": None, "error": None}


def program_observation(w):
    """Factual Room input only; Watches still owns every episode predicate and write."""
    f = w.facts
    holder = {"session": f.conductor, "number": 1, "backend": "antigravity",
              "state": "open" if f.conductor else "ended", "phase": f.conductor_phase,
              "turn_live": f.turn_live, "status": "LIVE" if f.conductor else "UNHELD"}
    return {"program": PROGRAM, "name": "A local idle program", "kind": "full", "status": "running",
            "turn_live": f.turn_live, "quiet_since": f.quiet_since, "paused": f.pause["in_force"],
            "pause": f.pause, "holder": holder, "lifecycle": f.lifecycle, "records": f.records,
            "work_facts": f.work_facts, "open_legs": [], "active_sessions": [],
            "scheduled_wait": getattr(w, "scheduled_wait", None),
            "last_admitted_input_id": f.last_input}


def watchers(w, monkeypatch):
    W.ensure(w.store)
    assert "sb_unsettled_episodes" in tables(w.store), (
        "P4 must create durable sb_unsettled_episodes, not retain an in-memory nudge clock"
    )
    live(w)
    monkeypatch.setattr(Room, "program", lambda instance, program, **kwargs: answer(program_observation(w)))
    monkeypatch.setattr(Room, "programs", lambda instance, **kwargs: answer(items=[program_observation(w)]))
    watch = W.Watches(w.store, w.seats, w.facts)
    watch.mail = w.mail
    return watch


def step(w, watch, at):
    w.clock.now = at
    result = watch.step(at, (), world={"settle": lambda **kwargs: {}, "restarts": lambda: [],
                                      "look": lambda target: {"phase": w.facts.conductor_phase}})
    assert not result.get("errors"), result
    return result


def episode(w):
    rows = w.store.read("SELECT * FROM sb_unsettled_episodes WHERE program=?", (PROGRAM,))
    return dict(rows[0]) if rows else None


def notices(w, prefix):
    return [dict(r) for r in w.store.read("SELECT * FROM msg_messages WHERE key LIKE ? ORDER BY id", (prefix + "%",))]


def test_episode_schema_and_quiet_grace_then_atomic_conductor_notice(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        watch = watchers(w, monkeypatch)
        cols = {r["name"]: dict(r) for r in w.store.read("PRAGMA table_info(sb_unsettled_episodes)")}
        assert set(cols) == {"program", "episode_quiet_since", "opened_at", "conductor_notice_id",
                             "conductor_notified_at", "manager_escalated_at"}
        assert cols["program"]["pk"] == 1 and cols["episode_quiet_since"]["notnull"] == 1
        assert cols["opened_at"]["notnull"] == 1
        step(w, watch, T0 + 599)
        assert episode(w) is None
        step(w, watch, T0 + 601)
        opened = episode(w)
        assert opened["episode_quiet_since"] == int(T0) and opened["conductor_notice_id"] is None
        step(w, watch, T0 + 1799)
        assert notices(w, "unsettled-idle:") == []
        observed = []
        original = Mail.send

        def enqueue(instance, **kwargs):
            if kwargs.get("key", "").startswith("unsettled-idle:"):
                assert kwargs["tx"].modules == frozenset(("sb", "msg"))
                assert kwargs["tx"].store.db.in_transaction
                observed.append(kwargs.copy())
            return original(instance, **kwargs)

        monkeypatch.setattr(Mail, "send", enqueue)
        step(w, watch, T0 + 1800)
        m, = notices(w, "unsettled-idle:")
        assert (m["key"], m["kind"], m["when"], m["recipient"], m["wake_landed"]) == (
            f"unsettled-idle:{PROGRAM}:{int(T0)}", "notice", "now", f"program:{PROGRAM}", 0)
        kept = episode(w)
        assert kept["opened_at"] == opened["opened_at"] and kept["episode_quiet_since"] == T0
        assert kept["conductor_notice_id"] is not None and kept["conductor_notified_at"] == T0 + 1800
        assert len(observed) == 1 and not w.native.calls


@pytest.mark.parametrize("notice", ["conductor", "manager"])
def test_episode_notice_failure_rolls_back_both_sqlite_owners(tmp_path, monkeypatch, notice):
    with mailbox(tmp_path, monkeypatch) as w:
        watch = watchers(w, monkeypatch)
        step(w, watch, T0 + 601)
        if notice == "manager":
            step(w, watch, T0 + 1800)
        before = episode(w)
        prefix = "unsettled-idle:" if notice == "conductor" else "unsettled-idle-escalate:"
        original = Mail.send

        def failure(instance, **kwargs):
            result = original(instance, **kwargs)
            if kwargs["key"].startswith(prefix):
                assert kwargs["tx"].modules == frozenset(("sb", "msg"))
                raise StoreError("An episode notice failed after enqueue")
            return result

        with monkeypatch.context() as patcher:
            patcher.setattr(Mail, "send", failure)
            w.clock.now = T0 + (1800 if notice == "conductor" else 3600)
            try:
                watch.step(w.clock(), (), world={"settle": lambda **kwargs: {}, "restarts": lambda: []})
            except StoreError:
                pass
        assert episode(w) == before and not notices(w, prefix)
        step(w, watch, w.clock())
        assert len(notices(w, prefix)) == 1


@pytest.mark.parametrize("cosmetic", ["Progress append", "running Result refresh", "resumed_at bump"])
def test_nudge_only_cosmetic_updates_do_not_reset_durable_episode_or_prevent_escalation(
    tmp_path, monkeypatch, cosmetic
):
    with mailbox(tmp_path, monkeypatch) as w:
        watch = watchers(w, monkeypatch)
        step(w, watch, T0 + 601)
        step(w, watch, T0 + 1800)
        first = episode(w)
        w.facts.last_input = first["conductor_notice_id"]
        w.facts.quiet_since = T0 + 1900
        w.facts.records["last_admitted_input_id"] = first["conductor_notice_id"]
        card = w.facts.records["card"]
        if cosmetic == "Progress append":
            card["progress"] = {"at": T0 + 1900, "text": "Still looking at the same open work."}
        elif cosmetic == "running Result refresh":
            card.update(state="running", at=T0 + 1900, text="A cosmetic running Result.")
        else:
            card["resumed_at"] = w.facts.records["resumed_at"] = T0 + 1900
        step(w, watch, T0 + 1901)
        assert episode(w)["episode_quiet_since"] == first["episode_quiet_since"]
        assert episode(w)["opened_at"] == first["opened_at"]
        # Reconstruct the owner on a separate file connection, not just another
        # Python call retaining the original Watches object's memory.
        with Store.open(w.path) as reopened:
            from engine.seats import Seats
            seats = Seats(reopened)
            mail = Mail(reopened, seats, meta=w.facts, clock=w.clock, spawn=lambda *args, **kwargs: None)
            fresh = W.Watches(reopened, seats, w.facts)
            fresh.mail = mail
            w.clock.now = T0 + 3600
            report = fresh.step(w.clock(), (), world={"settle": lambda **kwargs: {}, "restarts": lambda: []})
            assert not report.get("errors"), report
        escalation, = notices(w, "unsettled-idle-escalate:")
        assert escalation["key"] == f"unsettled-idle-escalate:{PROGRAM}:{int(T0)}"
        assert escalation["recipient"] == "manager" and escalation["kind"] == "notice"
        assert episode(w)["manager_escalated_at"] == T0 + 3600
        step(w, watch, T0 + 4000)
        assert len(notices(w, "unsettled-idle-escalate:")) == 1


def test_absent_holder_escalates_at_1800_without_waiting_for_a_nudge_turn(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        watch = watchers(w, monkeypatch)
        w.facts.conductor = None
        step(w, watch, T0 + 601)
        step(w, watch, T0 + 1799)
        assert not notices(w, "unsettled-idle-escalate:")
        step(w, watch, T0 + 1800)
        assert len(notices(w, "unsettled-idle-escalate:")) == 1
        assert episode(w)["manager_escalated_at"] == T0 + 1800


@pytest.mark.parametrize("settlement", [
    "seal", "pause", "done", "halted", "Owed", "scheduled wait", "worker progress",
    "non-nudge admitted input", "non-nudge Progress", "non-nudge running Result", "non-nudge resume",
])
def test_positive_non_nudge_settlement_closes_the_episode(tmp_path, monkeypatch, settlement):
    with mailbox(tmp_path, monkeypatch) as w:
        watch = watchers(w, monkeypatch)
        step(w, watch, T0 + 601)
        step(w, watch, T0 + 1800)
        previous = episode(w)
        w.facts.last_input = previous["conductor_notice_id"]
        w.facts.records["last_admitted_input_id"] = w.facts.last_input
        card = w.facts.records["card"]
        if settlement == "seal":
            w.facts.lifecycle["sealed"] = "completed"
        elif settlement == "pause":
            w.facts.pause.update(in_force=True, since=T0 + 1900)
        elif settlement in ("done", "halted"):
            card.update(state=settlement, at=T0 + 1900)
        elif settlement == "Owed":
            card["owed"] = ["Manager: settle the named architecture question."]
        elif settlement == "scheduled wait":
            w.scheduled_wait = {"wait_id": "local-wait", "wait_kind": "scheduled_event",
                                "due_at": T0 + 7200, "reason": "The review resumes then", "ended": None}
        elif settlement == "worker progress":
            w.facts.work_facts.update(latest_at=T0 + 1900)
        else:
            w.facts.last_input = "A different admitted input"
            w.facts.records["last_admitted_input_id"] = w.facts.last_input
            if settlement == "non-nudge Progress":
                card["progress"] = {"at": T0 + 1900, "text": "New work advanced."}
            elif settlement == "non-nudge running Result":
                card.update(at=T0 + 1900, state="running")
            elif settlement == "non-nudge resume":
                card["resumed_at"] = w.facts.records["resumed_at"] = T0 + 1900
        step(w, watch, T0 + 1901)
        assert episode(w) is None, f"Genuine settlement must close the episode: {settlement}"
        step(w, watch, T0 + 3600)
        assert not notices(w, "unsettled-idle-escalate:"), "The settled episode must never escalate later"


def card_wait(w, tmp_path, *flags):
    import oc_card
    reason = tmp_path / "why.txt"
    reason.write_text("Resume this review at its scheduled time.", encoding="utf-8")
    if not ProgramCards().load(PROGRAM, strict=True):
        ProgramCards(clock=w.clock)._save({
            "core": "W2B001", "root": PROGRAM, "title": "A scheduled program", "kind": "full",
            "card": "local-card", "waits": [], "written_at": T0,
            "result": {"state": "running", "at": T0 - 10, "text": "Work is still open."},
        })
    argv = ["wait", PROGRAM, *flags]
    if "--clear" not in flags:
        argv += ["--why-file", str(reason)]
    code = invoke(lambda: oc_card.main(argv))
    assert code == 0, "P4 must implement the real card wait --until/--clear command"
    return ProgramCards().load(PROGRAM, strict=True)


def test_card_wait_json_commits_before_inner_sqlite_under_the_program_flock(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        ProgramCards(clock=w.clock)._save({
            "core": "W2B001", "root": PROGRAM, "title": "A scheduled program", "kind": "full",
            "card": "local-card", "waits": [], "written_at": T0,
            "result": {"state": "running", "at": T0 - 10, "text": "Work is still open."},
        })
        trace, depth = [], threading.local()
        real_lock, real_save, real_execute = ProgramCards._locked, ProgramCards._save, Store._execute

        @contextmanager
        def locked(instance, core):
            assert not w.store.db.in_transaction, "P4 must acquire flock before SQLite"
            with real_lock(instance, core):
                depth.value = getattr(depth, "value", 0) + 1
                trace.append("flock")
                try:
                    yield
                finally:
                    depth.value -= 1

        def save(instance, card):
            result = real_save(instance, card)
            trace.append("JSON committed")
            return result

        def execute(instance, mode, sql, *args, **kwargs):
            if ("msg_messages" in sql and sql.lstrip().upper().startswith(("INSERT", "UPDATE"))
                    and instance.path == w.path):
                assert getattr(depth, "value", 0), "P4 synchronized a wait wake without the outer flock"
                assert "JSON committed" in trace, "P4 wrote SQLite before the authoritative JSON commit"
                trace.append("SQLite wake synchronized")
            return real_execute(instance, mode, sql, *args, **kwargs)

        monkeypatch.setattr(ProgramCards, "_locked", locked)
        monkeypatch.setattr(ProgramCards, "_save", save)
        monkeypatch.setattr(Store, "_execute", execute)
        raw = card_wait(w, tmp_path, "--until", "2027-01-15T09:00:00Z")
        active = [i for i in raw["waits"] if i.get("wait_kind") == "scheduled_event" and i.get("ended") is None]
        assert len(active) == 1
        wait = active[0]
        wait_id = wait.get("wait_id") or wait["id"]
        wake, = w.store.read("SELECT * FROM msg_messages WHERE kind='wake'")
        assert (wake["key"], wake["about"], wake["recipient"], wake["not_before"]) == (
            f"prog-wait:{PROGRAM}:{wait_id}", f"wait:{wait_id}", f"program:{PROGRAM}", T0 + 3600)
        assert trace.index("JSON committed") < trace.index("SQLite wake synchronized")
        card_wait(w, tmp_path, "--clear")
        assert w.store.read("SELECT state FROM msg_messages WHERE id=?", (wake["id"],))[0][0] == "withdrawn"


@pytest.mark.exclusive
def test_concurrent_card_clear_and_level_trigger_reconciliation_cannot_resurrect_a_wake(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        card_wait(w, tmp_path, "--until", "2027-01-15T09:00:00Z")
        W.ensure(w.store)
        watch = W.Watches(w.store, w.seats, w.facts)
        watch.mail = w.mail
        about = w.store.read("SELECT about FROM msg_messages WHERE kind='wake'")[0][0]
        paused, proceed, finished = threading.Event(), threading.Event(), threading.Event()
        errors = []
        real_lock = ProgramCards._locked

        @contextmanager
        def locked(instance, core):
            if threading.current_thread().name == "W2-B wait reconciliation":
                assert not w.store.db.in_transaction, "P4 reconciliation acquired SQLite before flock"
                paused.set()
                assert proceed.wait(5), "The local clear/reconcile rendezvous did not finish"
            with real_lock(instance, core):
                yield

        monkeypatch.setattr(ProgramCards, "_locked", locked)

        def reconcile():
            try:
                report = watch.step(T0 + 5, (), world={"settle": lambda **kwargs: {}, "restarts": lambda: []})
                assert not report.get("errors"), report
            except BaseException as error:
                errors.append(error)
            finally:
                finished.set()

        thread = threading.Thread(target=reconcile, name="W2-B wait reconciliation", daemon=True)
        thread.start()
        try:
            assert paused.wait(5), "P4 must reconcile scheduled waits under ProgramCards._locked"
            card_wait(w, tmp_path, "--clear")
        finally:
            proceed.set()
        assert finished.wait(5), "The local reconciliation did not finish after clear"
        thread.join()
        assert not errors, errors
        assert not w.store.read("SELECT id FROM msg_messages WHERE about=? AND state='pending'", (about,))
        watch.step(T0 + 10, (), world={"settle": lambda **kwargs: {}, "restarts": lambda: []})
        assert not w.store.read("SELECT id FROM msg_messages WHERE about=? AND state='pending'", (about,))


def test_retired_conductor_ownership_is_checked_through_room_holds_without_session_fallback(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        sb = Switchboard(w.store, w.seats, w.facts)
        sb.mail = w.mail
        sb.watches.mail = w.mail
        retired = CONDUCTOR
        w.facts.conductor = "agy-55555555-2222-4333-8444-555555555555"
        observed, original = [], Room.holds

        def holds(instance, scope, **kwargs):
            observed.append((scope, kwargs.copy()))
            return original(instance, scope, **kwargs)

        monkeypatch.setattr(Room, "holds", holds)
        owner = sb.owner_of(retired)
        assert owner != f"session:{retired}", "P4 must never turn a retired Conductor into a literal session wake"
        assert observed, "P4 must use Room.holds, not another private holder comparison"
        watch = W.open_row(w.store, target=WORKER, program=PROGRAM, owner=f"session:{retired}", mode="deliver")
        sb.watches.step(T0 + 5, (), world={"settle": lambda **kwargs: {}, "restarts": lambda: []})
        current = W.view(w.store.read("SELECT * FROM sb_watches WHERE id=?", (watch["id"],))[0])
        assert current["state"] == "closed" or current["owner"] == f"program:{PROGRAM}"
        assert not w.store.read("SELECT id FROM msg_messages WHERE recipient=?", (f"session:{retired}",))


@pytest.mark.parametrize("producer", ["Switchboard wake", "watch ring"])
def test_switchboard_wakes_and_watch_rings_use_injected_mail_without_native_input(tmp_path, monkeypatch, producer):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        sb = Switchboard(w.store, w.seats, w.facts)
        sb.mail = w.mail
        sb.watches.mail = w.mail
        if producer == "Switchboard wake":
            sb._wake(f"program:{PROGRAM}", "The retained worker result is ready.", event=None,
                     rule="local-acceptance", program=PROGRAM, now=T0, session=CONDUCTOR)
        else:
            w.facts.landed, w.facts.worker_phase = True, "done"
            W.register(w.store, key=WORKER, target=WORKER, program=None, socket=w.facts.socket(None).handle,
                       conductor=False, now=T0 - 100)
            report = sb.watches.step(T0 + 1,
                                     [{"id": 1, "kind": "seat.ended", "at": T0, "session": WORKER, "phase": "done"}],
                                     world={"settle": lambda **kwargs: {}, "restarts": lambda: []})
            assert not report.get("errors"), report
        messages = w.store.read("SELECT * FROM msg_messages")
        assert len(messages) == 1 and messages[0]["recipient"] in (
            f"program:{PROGRAM}", "manager", "role:primary", "role:inbox")
        assert not w.native.calls


def test_doorbell_arm_and_handover_use_sb_watches_and_write_no_registry_json(tmp_path, monkeypatch):
    import oc_doorbell
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        w.seats.hand_over("primary", to=MANAGER, title="Manager-Session-111", tell=False, now=T0)
        old = oc_doorbell.arm(f"session:{WORKER}", oc_doorbell.Caller(MANAGER, "claude", T0, "Manager-Session-111"))
        assert "sb_watches" in tables(w.store) and w.store.read("SELECT * FROM sb_watches")
        successor = "cc-66666666-2222-4333-8444-555555555555"
        w.seats.hand_over("primary", to=successor, title="Manager-Session-112", tell=False, now=T0 + 1)
        new = oc_doorbell.arm(f"session:{WORKER}",
                              oc_doorbell.Caller(successor, "claude", T0 + 1, "Manager-Session-112"))
        assert old.handed_over() is not None
        assert not list((tmp_path / "doorbells").glob("*.json"))
        new.disarm()
        for name in ("_path", "_load", "_save", "_Locked", "_sweep"):
            assert not hasattr(oc_doorbell, name), f"P4 must retire the doorbell file owner {name}"


def test_conductor_notices_advance_enqueues_mail_instead_of_native_input(tmp_path, monkeypatch):
    from claude_headless.conductor_notice import ConductorNotices
    import engine.meta as engine_meta
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        entry = {"status": "staged", "staged_at": T0}
        record = {"operation_id": "local-account-switch", "conductor_notices": {PROGRAM: entry},
                  "observations": [], "transition": {"request": {"account": "local-work"}}}
        host = NS(store=NS(), mail=w.mail, sessions={},
                  state=lambda sid: {"role": "conductor", "state": "ready"})
        owner = ConductorNotices(host, clock=w.clock,
                                 resolve=lambda program: {"status": "resolved", "session": CONDUCTOR,
                                                          "backend": "antigravity", "program": PROGRAM})
        monkeypatch.setattr(owner, "entry", lambda *args: (record, entry))

        def save(operation, program, **changes):
            entry.update(changes)
            return dict(entry)

        monkeypatch.setattr(owner, "save", save)
        monkeypatch.setattr(engine_meta, "Meta", lambda *args, **kwargs: w.facts)
        asyncio.run(owner.advance(record["operation_id"], PROGRAM))
        messages = w.store.read("SELECT * FROM msg_messages WHERE program=?", (PROGRAM,))
        assert len(messages) == 1, "P4 must route ConductorNotices through Mail, including a Neon Conductor"
        assert messages[0]["recipient"] == f"program:{PROGRAM}" and messages[0]["kind"] == "notice"
        assert messages[0]["when"] == "now" and messages[0]["wake_landed"] == 0
        assert not w.native.calls
