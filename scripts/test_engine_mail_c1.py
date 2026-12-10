"""W2-B Chain 1 Track A (WO-1..WO-4) regressions over real Store files.

The scenario tools (Clock/Facts/PreparedEndpoint/mailbox/live/send/row) are imported read-only from
the immutable ``test_w2b_mail_gate_lock_order`` module, the way that suite itself imports
``test_engine_keeper``'s helper; this file edits neither module and replaces no production decision.
"""
from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

from engine import desk as engine_desk
from engine.desk import Desk
from engine.door import Native
from engine.meta import NoSuchProgram
from engine.msg import Mail, MailWorker
from engine.seats import tenures
from engine.store import Store
from test_w2b_mail_gate_lock_order import (
    MANAGER,
    PROGRAM,
    SOCKET,
    T0,
    WORKER,
    invoke,
    live,
    mailbox,
    row,
    send,
)

SUCCESSOR = "cc-99999999-9999-4999-8999-999999999999"


class EndedFeed:
    """A typed missing programme and an explicitly ended standalone session."""

    def session(self, sid, **kwargs):
        return SimpleNamespace(id=sid, backend="opencode", socket=None, program=None,
                               role=None, place=None,
                               lifecycle_state="ended", state="ended", coverage={"opencode": "ok"})

    def program(self, program, **kwargs):
        raise NoSuchProgram(program)


def test_wo1_oc_mail_worker_and_keeper_wire_desk_valid_withdraw_wiped_ruling_and_closed_run(tmp_path, monkeypatch):
    import oc_mail_worker
    from test_engine_keeper import keeper

    # (a) oc_mail_worker.main: a DR-… ruling whose source is wiped is withdrawn, its Desk row mirrored 'superseded'.
    (tmp_path / "worker").mkdir()
    with mailbox(tmp_path / "worker", monkeypatch) as w:
        live(w)
        tenures.hand_over(w.store, w.seats.roles, "primary", to=MANAGER,
                          title="Manager-Session-001", now=T0 - 100)
        desk = Desk(w.store, mail=w.mail)
        desk.create_run("DK-WO1A", items=[{"ref": "one"}], state="running", now_ms=1000)
        ruling, msg, created = desk.commit_ruling(
            "DK-WO1A", "one", {"outcome": "decided", "title": "A wiped ruling", "ruling": "Proceed."},
            delivery={"target_address": "role:primary", "message_text": "Proceed."}, now_ms=1100)
        assert created and msg is not None
        before = w.store.read(
            "SELECT delivery_state FROM desk_rulings WHERE ruling_id=?", (ruling["id"],))[0]["delivery_state"]
        assert before != "superseded"
        with w.store.write("desk") as tx:   # the source goes invalid without touching the mailbox row
            tx.execute("UPDATE desk_rulings SET state='wiped' WHERE ruling_id=?", (ruling["id"],))

        seen = []
        real_mirror = engine_desk.mirror_mail

        def observing_mirror(tx, message, attempt=None):
            seen.append(frozenset(tx.modules))
            return real_mirror(tx, message, attempt)

        real_init = Mail.__init__

        def initialize(instance, *args, **kwargs):
            kwargs.setdefault("clock", w.clock)
            return real_init(instance, *args, **kwargs)

        with monkeypatch.context() as scoped:
            scoped.setattr(engine_desk, "mirror_mail", observing_mirror)
            scoped.setattr(Mail, "__init__", initialize)
            observer = Store.open(w.store.path)
            scoped.setattr(oc_mail_worker.Store, "open", classmethod(lambda cls: observer))
            scoped.setattr(oc_mail_worker, "Door", lambda st: w.native)
            scoped.setattr(oc_mail_worker.engine_meta, "Meta", lambda st: w.facts)

            assert invoke(lambda: oc_mail_worker.main(["--runtime", "claude", "--json"])) == 0

        assert not w.native.calls, "a wiped Desk ruling must never reach a native send"
        assert row(w.store, msg["id"])["state"] == "withdrawn"
        mirrored = w.store.read(
            "SELECT delivery_state FROM desk_rulings WHERE ruling_id=?", (ruling["id"],))[0]["delivery_state"]
        assert mirrored == "superseded"
        assert seen == [frozenset({"msg", "desk"})], "the withdrawal mirror must run inside the (msg, desk) pair"

    # (b) Keeper: a run:DK-… card notice from a run no finished Desk offers is withdrawn, never sent.
    (tmp_path / "keeper").mkdir()
    with mailbox(tmp_path / "keeper", monkeypatch) as w:
        live(w)
        tenures.hand_over(w.store, w.seats.roles, "primary", to=MANAGER,
                          title="Manager-Session-001", now=T0 - 100)
        desk = Desk(w.store, mail=w.mail)
        desk.create_run("DK-WO1B", items=[{"ref": "one"}], state="running", now_ms=1000)
        notice = w.mail.send(
            key="desk:notice:DK-WO1B", kind="ruling", sender="desk", recipient="role:primary",
            program=None, body="A card notice from a run no finished Desk offers.",
            authority="desk", sender_actor="desk", sender_class="standing_role",
            author_kind="desk_ruling", about="run:DK-WO1B", wake_landed=False)

        k = keeper(w.seats)
        assert k.mail.desk_valid is not None and callable(k.mail.desk_valid), (
            "Keeper.__init__ must wire the runtime-getattr Desk delivery predicate"
        )
        assert k.mail.desk_valid({"about": "run:DK-WO1B"}) is False
        k.mail.meta = w.facts   # the test's typed meta reader; the composition under test is k.mail's predicate
        MailWorker(w.store, "claude", mail=k.mail, door=w.native, clock=w.clock).run_once()

        assert not w.native.calls, "a card notice from a closed run must never reach a native send"
        assert row(w.store, notice["id"])["state"] == "withdrawn"


def test_wo2_step_b_resolves_inside_begin_immediate_and_abandons_on_concurrent_handover(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        tenures.hand_over(w.store, w.seats.roles, "primary", to=MANAGER,
                          title="Manager-Session-001", now=T0 - 100)
        msg = send(w, "operation-two", recipient="role:primary")
        worker = MailWorker(w.store, "claude", mail=w.mail, door=w.native, clock=w.clock)
        attempt = worker.take()
        assert attempt is not None and attempt["session"] == MANAGER

        original_write = w.store.write
        fired = False

        @contextmanager
        def handover_then_begin(modules):
            nonlocal fired
            if modules == "msg" and not fired:
                fired = True
                # The second connection commits the handover after Step B's resolution but before BEGIN IMMEDIATE.
                with Store.open(w.store.path) as other:
                    tenures.hand_over(other, w.seats.roles, "primary", to=SUCCESSOR,
                                      title="Manager-Session-002", expect=1, now=2001)
            with original_write(modules) as tx:
                yield tx

        monkeypatch.setattr(w.store, "write", handover_then_begin)
        result = worker.deliver(attempt)

        assert w.seats.holder("primary").session == SUCCESSOR
        assert result["outcome"] == "abandoned" and result["reason"] == "pin_or_holder_changed"
        assert not w.native.calls, "a handover committed just before BEGIN IMMEDIATE must send nothing"
        current = row(w.store, msg["id"])
        assert current["state"] == "pending" and current["waiting_for"] is None


def test_wo3_no_such_program_and_standalone_ended_session_return_while_unheld_program_waits(tmp_path, monkeypatch):
    returned = []

    def mirror(tx, message, attempt):
        returned.append((message["id"], frozenset(tx.modules)))

    with mailbox(tmp_path, monkeypatch, return_mirror=mirror) as w:
        live(w)
        w.mail.meta = EndedFeed()

        # (a) a programme no source has: NoSuchProgram -> NO_ROW -> returned through the keeper's own selection.
        missing = send(w, "wo3-missing-program", recipient=f"program:{PROGRAM}", program=PROGRAM)
        w.mail.step()
        assert row(w.store, missing["id"])["state"] == "returned"
        assert returned == [(missing["id"], frozenset({"msg", "seats"}))]

        # (b) a standalone ended session: NOT_LIVE with no programme -> returned through the worker's take.
        ended = send(w, "wo3-ended-session", recipient="session:ses_99999999999999999999", program=None)
        assert MailWorker(w.store, "opencode", mail=w.mail, door=w.native,
                          clock=w.clock).take() is None
        assert row(w.store, ended["id"])["state"] == "returned"
        assert returned[-1] == (ended["id"], frozenset({"msg", "seats"}))

        # (c) an existing programme with no bound Conductor is UNHELD, never NO_ROW: it waits.
        w.mail.meta = w.facts
        w.facts.landed, w.facts.conductor = True, None
        unheld = send(w, "wo3-unheld-program", recipient=f"socket:{SOCKET}", program=PROGRAM)
        MailWorker(w.store, "claude", mail=w.mail, door=w.native, clock=w.clock).run_once()
        current = row(w.store, unheld["id"])
        assert (current["state"], current["waiting_for"]) == ("pending", "no_live_holder")
        assert not w.native.calls


def test_wo4_look_consumption_and_step_d_uncertain_mirror_desk_state(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch, desk_mirror=engine_desk.mirror_mail) as w:
        live(w)
        tenures.hand_over(w.store, w.seats.roles, "primary", to=MANAGER,
                          title="Manager-Session-001", now=T0 - 100)
        desk = Desk(w.store, mail=w.mail)
        desk.create_run("DK-WO4", items=[{"ref": "one"}, {"ref": "two"}], state="running", now_ms=1000)
        ruling, msg, created = desk.commit_ruling(
            "DK-WO4", "one", {"outcome": "decided", "title": "A consumption ruling", "ruling": "Proceed."},
            delivery={"target_address": "role:primary", "message_text": "Proceed."}, now_ms=1100)
        assert created and msg is not None

        real_send = w.native.send_prepared

        def send_unknown(*args, **kwargs):
            real_send(*args, **kwargs)
            return Native("delivered", "admitted without positive consumption", consumed_state="unknown")

        w.native.send_prepared = send_unknown
        worker = MailWorker(w.store, "claude", mail=w.mail, door=w.native, clock=w.clock)
        attempt = worker.take()
        assert attempt is not None and attempt["session"] == MANAGER
        assert worker.deliver(attempt)["outcome"] == "delivered"
        assert w.store.read("SELECT delivery_state FROM desk_rulings WHERE ruling_id=?",
                            (ruling["id"],))[0]["delivery_state"] == "queued"

        before = w.store.read("SELECT COALESCE(MAX(seq), 0) FROM desk_seq_log")[0][0]
        w.native.look = lambda session, message_id: Native(
            "delivered", "the holder consumed it", consumed_state="consumed")
        worker.look(attempt, now=w.clock.now + 1)
        current = row(w.store, msg["id"])
        projected = w.store.read("SELECT delivery_state FROM desk_rulings WHERE ruling_id=?",
                                 (ruling["id"],))[0]["delivery_state"]
        assert current["consumed_state"] == "consumed"
        assert projected == "delivered"
        assert w.store.read("SELECT COALESCE(MAX(seq), 0) FROM desk_seq_log")[0][0] > before

        # Step D: a native outcome nobody can prove mirrors 'uncertain' in the same outcome transaction.
        ruling2, msg2, created2 = desk.commit_ruling(
            "DK-WO4", "two", {"outcome": "decided", "title": "An uncertain ruling", "ruling": "Proceed?"},
            delivery={"target_address": "role:primary", "message_text": "Proceed?"}, now_ms=1300)
        assert created2 and msg2 is not None

        def send_uncertain(*args, **kwargs):
            raise OSError("the native outcome is unknown")

        w.native.send_prepared = send_uncertain
        attempt2 = worker.take()
        assert attempt2 is not None
        assert worker.deliver(attempt2)["outcome"] == "uncertain"
        assert row(w.store, msg2["id"])["state"] == "uncertain"
        assert w.store.read("SELECT delivery_state FROM desk_rulings WHERE ruling_id=?",
                            (ruling2["id"],))[0]["delivery_state"] == "uncertain"
