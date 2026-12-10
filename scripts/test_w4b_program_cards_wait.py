"""Immutable W4-B acceptance, P2: local card authority and the three SQLite wait participants."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import threading
from types import SimpleNamespace
import uuid

import pytest

from engine.store import Store, Tx
import test_w4b_prog_schema_migrate as support
from test_w4b_prog_schema_migrate import isolated


P, CORE, T = support.P, support.CORE, support.T


def card_wait(env, *flags):
    """Use the existing command grammar, so the scheduled typed_wait signature is not invented."""
    import oc_card
    reason = env.root / "wait-reason.txt"
    reason.write_text("Resume after the scheduled observation.", encoding="utf-8")
    argv = ["wait", P, *flags]
    if "--clear" not in flags:
        argv.extend(["--why-file", str(reason)])
    return oc_card.main(argv)


def no_card_flock(*args, **kwargs):
    raise AssertionError("A local SQLite record operation acquired ProgramCards._locked")


class Facts:
    """External session facts only; real address resolution and MailWorker policy remain in use."""
    def __init__(self, store):
        self.store = store

    def coverage(self):
        return {name: {"state": "ok", "since": T}
                for name in ("opencode", "claude", "antigravity", "workflowy", "index")}

    def session(self, sid, **kwargs):
        from engine.meta.views import Reading
        return SimpleNamespace(
            id=sid, backend="opencode", place="CONDUCTOR", role="conductor", program=P,
            conductor=support.SESSION, conductor_n=1, socket=None, open_leg=False,
            lifecycle_state="open", phase="running", state=Reading("running"),
            state_at=T, state_source={"source": "An isolated session fixture"},
            end_reason=None, coverage=self.coverage(), started=T - 1, started_by=None,
            launcher=None, holds=None, lifetime_class="conductor", parent=None,
            title="An isolated Conductor", line=None, leg=None,
        )

    def program(self, handle, **kwargs):
        from engine.meta.views import ProgramView
        tenure = dict(number=1, session=support.SESSION, lifecycle_state="open", phase="running",
                      state="running", live=True, since=T - 1, state_at=T, ended_at=None,
                      state_source={"source": "An isolated session fixture"})
        return ProgramView(handle, "An isolated program", "full", None, "running", None, tenure,
                           tenures=(tenure,), members=(support.SESSION,), coverage=self.coverage(),
                           lifecycle={"sealed": False}, records={})


class Door:
    """The external prepared-send boundary also witnesses release of every SQLite transaction."""
    def __init__(self, store):
        self.store, self.calls = store, []

    def mint_id(self, session):
        return "msg_" + uuid.uuid4().hex

    def once_per_id(self, session):
        return True

    def send_prepared(self, session, body, **kwargs):
        from engine.door import Native
        assert not self.store.db.in_transaction
        with Store.open(self.store.path) as independent:
            with independent.write("msg"):
                pass
        self.calls.append((session, body, kwargs))
        return Native("delivered", "An isolated exact input was admitted", consumed_state="consumed")


def mailbox(store, mail):
    from engine.msg import MailWorker, WorkerWitness
    from engine.seats import Seats, load
    facts = Facts(store)
    door = Door(store)
    seats = Seats(store, load(), door=door)
    mail.seats, mail.meta, mail.door = seats, facts, door
    worker = MailWorker(store, "opencode", door=door, mail=mail, clock=lambda: T + 1000,
                        witness=WorkerWitness("w4b-test-boot", 123, 456, "w4b-test-worker"))
    return worker, facts, door, seats


def pending_attempt(store, worker, message):
    """Seed Step B's unmarked custody witness without changing the pending legacy wake."""
    with store.write("msg") as tx:
        cursor = tx.execute(
            "INSERT INTO msg_attempts(message,n,state,requested_by,worker_boot_id,worker_pid,"
            "worker_start_ticks,worker_unit,taken_at,session,adapter,native_message_id,body_sha,"
            "composed_body,carried_note_ids,write_started_at,version) "
            "VALUES (?,1,'sending','opencode',?,?,?,?,?,?,'opencode',?,?,?,'[]',NULL,1)",
            (message["id"], worker.witness.boot_id, worker.witness.pid, worker.witness.start_ticks,
             worker.witness.unit, T, support.SESSION, "msg_" + "a" * 32,
             hashlib.sha256(message["body"].encode()).hexdigest(), message["body"]))
        return dict(tx.execute("SELECT * FROM msg_attempts WHERE id=?", (cursor.lastrowid,)).fetchone())


def watch_for(store, mail, facts, seats):
    from engine.switchboard import watches
    watches.ensure(store)
    owner = watches.Watches(store, seats, facts)
    owner.mail = mail
    return owner


WORLD = {"settle": lambda **kwargs: {}, "restarts": lambda: []}


def test_program_cards_local_sections_live_in_prog_records_only(isolated, monkeypatch):
    module = support.prog()
    from program_cards import ProgramCards, parse_note, render_note
    with support.records(isolated) as (store, owner, mail):
        cards = support.make_cards(isolated)
        wf = support.write_card(cards)
        original_note = wf.children[0]["note"]
        assert render_note(parse_note(original_note)) == original_note
        with monkeypatch.context() as patch:
            patch.setattr(ProgramCards, "_locked", no_card_flock)
            cards.typed_wait(P, decision="D-1", ref="[ap:DEC001]", since=T, by="Manager")
            cards.stop(P, at=T + 1, identity=["D-1"], since=T, by="watch")
            cards.resume(P, at=T + 2)
            cards.milestone(P, name="Accepted", on="Unit 1", at=T + 3,
                            record="[ap:PROOF1]", by="Manager", revision=1)
        local = {key: deepcopy(cards.load(P, strict=True)[key]) for key in support.LOCAL_KEYS}
        assert local["resumed_how"] == "accepted" and local["stop"]["stops"] == 1
        assert local["waits"][0]["decision"] == "D-1"
        assert module.ProgRecords.card_locals(store, P) == local
        assert {row["kind"] for row in store.read("SELECT DISTINCT kind FROM prog_records")} == {
            "wait", "stop", "resume", "milestone"}
        raw_path = isolated.cards / f"{CORE}.json"
        raw = json.loads(raw_path.read_text())
        assert not set(support.LOCAL_KEYS) & set(raw)
        assert cards.all()[CORE]["waits"] == local["waits"]
        assert wf.children[0]["note"] == original_note, "Local records must not change the Workflowy grammar"
        # Workflowy cache read/edit/sync may still use its own flock, never a SQLite write transaction.
        real_lock = ProgramCards._async_locked

        @contextmanager
        def read_observer():
            with Store.reader(isolated.path) as reader:
                yield reader

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def workflowy_lock(instance, core):
            with read_observer() as reader:
                assert not store.db.in_transaction and not reader.db.in_transaction
            async with real_lock(instance, core):
                yield

        monkeypatch.setattr(ProgramCards, "_async_locked", workflowy_lock)
        asyncio.run(cards.write(wf, P, by="Manager", progress="The local records are retained."))
        assert not set(support.LOCAL_KEYS) & set(json.loads(raw_path.read_text()))
        raw_path.unlink()
        rebuilt = support.make_cards(isolated)
        asyncio.run(rebuilt.sync(wf, P))
        assert {key: rebuilt.load(P, strict=True)[key] for key in support.LOCAL_KEYS} == local
        assert {key: rebuilt.all()[CORE][key] for key in support.LOCAL_KEYS} == local
        assert not set(support.LOCAL_KEYS) & set(json.loads(raw_path.read_text()))
        assert "The local records are retained." in wf.children[0]["note"]


def test_scheduled_wait_atomic_prog_msg_tx_and_zero_flock(isolated, monkeypatch, capsys):
    module = support.prog()
    from engine.msg import Mail
    from program_cards import ProgramCards
    with support.records(isolated) as (store, owner, mail):
        cards = support.make_cards(isolated)
        support.write_card(cards)
        raw_path = isolated.cards / f"{CORE}.json"
        cache_before = raw_path.read_bytes()
        real_write, real_wait = Store.write, ProgramCards.typed_wait
        outer, calls = [], []

        @contextmanager
        def transaction(instance, modules):
            is_outer = instance._tx is None
            with real_write(instance, modules) as tx:
                if is_outer and instance.path == isolated.path:
                    outer.append(tuple(sorted(tx.modules)))
                yield tx

        def typed(instance, *args, **kwargs):
            calls.append((args, kwargs))
            return real_wait(instance, *args, **kwargs)

        monkeypatch.setattr(ProgramCards, "_locked", no_card_flock)
        monkeypatch.setattr(ProgramCards, "typed_wait", typed)
        monkeypatch.setattr(Store, "write", transaction)
        until = "2027-01-15T09:00:00Z"
        assert card_wait(isolated, "--until", until) == 0
        capsys.readouterr()
        first = module.ProgRecords.open_scheduled_wait(store, P)
        assert first and first.subkind == "scheduled_event" and first.open
        wake = dict(store.read("SELECT * FROM msg_messages WHERE kind='wake'")[0])
        assert (wake["key"], wake["about"], wake["recipient"], wake["not_before"]) == (
            f"prog-wait:{P}:{first.id}", f"wait:{first.id}", f"program:{P}", first.due_at)
        assert calls and outer == [("msg", "prog")], outer
        assert raw_path.read_bytes() == cache_before
        outer.clear()
        assert card_wait(isolated, "--until", "2027-01-15T10:00:00Z") == 0
        capsys.readouterr()
        second = module.ProgRecords.open_scheduled_wait(store, P)
        assert second.id != first.id and second.due_at > first.due_at
        old = module.ProgRecords.get(store, P, "wait", first.id)
        assert old.ending == "superseded" and not old.open
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (wake["id"],))[0][0] == "withdrawn"
        assert outer == [("msg", "prog")]
        before = support.snapshot(store)
        seen = []
        original_send = Mail.send

        def failed_send(instance, **kwargs):
            if kwargs.get("kind") == "wake" and kwargs["key"].startswith(f"prog-wait:{P}:"):
                assert kwargs.get("tx") is not None and set(kwargs["tx"].modules) == {"prog", "msg"}
                assert kwargs["tx"].execute(
                    "SELECT COUNT(*) FROM prog_records WHERE program=? AND kind='wait' AND ended_at IS NULL",
                    (P,)).fetchone()[0] == 1
                seen.append(kwargs["key"])
                raise OSError("Injected failure between the wait upsert and Mail.send")
            return original_send(instance, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Mail, "send", failed_send)
            try:
                result = card_wait(isolated, "--until", "2027-01-15T11:00:00Z")
            except OSError as error:
                assert "Injected failure" in str(error)
            else:
                assert result != 0
        assert seen and support.snapshot(store) == before, "Wait replacement and its wake must roll back together"
        outer.clear()
        assert card_wait(isolated, "--clear") == 0
        capsys.readouterr()
        assert module.ProgRecords.open_scheduled_wait(store, P) is None
        assert not store.read("SELECT id FROM msg_messages WHERE kind='wake' AND state='pending'")
        assert outer == [("msg", "prog")]
        assert raw_path.read_bytes() == cache_before


@pytest.mark.parametrize("participant", ["watches", "mail worker"])
@pytest.mark.exclusive
def test_watches_and_mail_worker_reconcile_prog_records_without_flock(isolated, monkeypatch, participant):
    module = support.prog()
    from program_cards import ProgramCards
    with support.records(isolated) as (store, owner, mail):
        cards = support.make_cards(isolated)
        support.write_card(cards)
        wait, wake = owner.set_scheduled_wait(P, until=T + 10, reason="Wait for the observation",
                                             by="Manager", wait_id="sw-1234abcd", now=T)
        worker, facts, door, seats = mailbox(store, mail)
        watch = watch_for(store, mail, facts, seats)
        monkeypatch.setattr(ProgramCards, "_locked", no_card_flock)
        # No JSON local wait is available to either reconciler.
        assert not set(support.LOCAL_KEYS) & set(json.loads((isolated.cards / f"{CORE}.json").read_text()))
        if participant == "mail worker":
            attempt = worker.take(now=T + 20)
            assert attempt and attempt["message"] == wake["id"]
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        results, failures = [], []
        real_write = Store.write
        expected = {"msg"} if participant == "mail worker" else {"sb", "msg"}

        @contextmanager
        def rendezvous(instance, modules):
            declared = {modules} if isinstance(modules, str) else set(modules)
            if threading.current_thread().name == "W4-B wait participant" and declared == expected:
                if not entered.is_set():
                    assert not instance.db.in_transaction
                    entered.set()
                    assert release.wait(5), "The deterministic clear/reconcile rendezvous did not finish"
            with real_write(instance, modules) as tx:
                yield tx

        monkeypatch.setattr(Store, "write", rendezvous)

        def reconcile():
            try:
                if participant == "mail worker":
                    results.append(worker.deliver(attempt, now=T + 20))
                else:
                    results.append(watch.step(T + 20, (), world=WORLD))
            except BaseException as error:
                failures.append(error)
            finally:
                finished.set()

        thread = threading.Thread(target=reconcile, name="W4-B wait participant", daemon=True)
        thread.start()
        try:
            assert entered.wait(5), f"{participant} did not enter the specified SQLite transaction"
            owner.clear_scheduled_wait(P, by="Manager", now=T + 21)
        finally:
            release.set()
            assert finished.wait(5), "The reconciler did not finish after the clear"
            thread.join(1)
        assert not thread.is_alive() and not failures, failures
        assert door.calls == []
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (wake["id"],))[0][0] == "withdrawn"
        assert not store.read("SELECT id FROM msg_attempts WHERE message=? AND write_started_at IS NOT NULL",
                              (wake["id"],))
        assert module.ProgRecords.open_scheduled_wait(store, P) is None
        assert not watch.step(T + 30, (), world=WORLD)["errors"]
        assert not store.read("SELECT id FROM msg_messages WHERE about=? AND state='pending'",
                              (f"wait:{wait.id}",))
        # A genuinely open SQLite wait may deliver, and the Door proves the writer lock was released.
        active, new_wake = owner.set_scheduled_wait(P, until=T + 40, reason="The next observation",
                                                   by="Manager", wait_id="sw-5678abcd", now=T + 30)
        accepted = worker.take(now=T + 50)
        assert accepted and accepted["message"] == new_wake["id"]
        outcome = worker.deliver(accepted, now=T + 50)
        assert outcome["outcome"] in ("delivered", "admitted"), outcome
        assert len(door.calls) == 1


def test_unmigrated_readers_and_watches_fail_closed_zero_side_effects(isolated, monkeypatch, capsys):
    module = support.prog()
    from program_cards import ProgramCards
    with support.records(isolated, migrated=False) as (store, owner, mail):
        card, _, _ = support.legacy_inputs(isolated)
        wait = card["waits"][1]
        message = support.send(mail, wait["wake_key"], sender="engine", kind="wake",
                               about=f"wait:{wait['id']}", not_before=T, policy_kinds=("wake",))
        worker, facts, door, seats = mailbox(store, mail)
        watch = watch_for(store, mail, facts, seats)
        attempt = pending_attempt(store, worker, message)
        monkeypatch.setattr(ProgramCards, "_locked", no_card_flock)
        before = support.snapshot(store)
        cache_before = (isolated.cards / f"{CORE}.json").read_bytes()
        report = watch.step(T + 5, (), world=WORLD)
        assert any("ProgNotMigrated" in str(error) for error in report["errors"]), report
        assert support.snapshot(store) == before
        with pytest.raises(module.ProgNotMigrated):
            worker.deliver(attempt, now=T + 10)
        assert support.snapshot(store) == before and door.calls == []
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (message["id"],))[0][0] == "pending"
        assert store.read("SELECT write_started_at FROM msg_attempts WHERE id=?", (attempt["id"],))[0][0] is None
        cards = support.make_cards(isolated)
        for read in (lambda: cards.load(P), lambda: cards.load(P, strict=True), cards.all):
            with pytest.raises(module.ProgNotMigrated):
                read()
        assert card_wait(isolated, "--clear") == 75
        capsys.readouterr()
        assert support.snapshot(store) == before
        assert (isolated.cards / f"{CORE}.json").read_bytes() == cache_before
        with monkeypatch.context() as patch:
            patch.setenv("OC_ENGINE_DIR", str(isolated.root / "missing-engine"))
            missing = support.make_cards(isolated)
            for read in (lambda: missing.load(P), missing.all):
                with pytest.raises((module.ProgNotMigrated, support.StoreError, OSError)):
                    read()
        with monkeypatch.context() as patch:
            def unreadable(cls, *args, **kwargs):
                raise OSError("An isolated unreadable program store")
            patch.setattr(Store, "reader", classmethod(unreadable))
            for read in (lambda: cards.load(P), cards.all):
                with pytest.raises((module.ProgNotMigrated, support.StoreError, OSError)):
                    read()
        assert support.snapshot(store) == before
