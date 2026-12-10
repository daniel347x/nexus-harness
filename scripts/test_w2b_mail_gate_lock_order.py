"""Immutable W2-B P1 acceptance, Brief LUX62J rev 2 section 4.1.

A1 is exercised from both production composition roots, including an actual
oc_mail_worker.main pass. The other files import only the local scenario tools
below; none replaces Mail, Store, address resolution, or a production decision.
All databases are private ext4 Store files. Native endpoints are inert.
"""
from __future__ import annotations

import ast
from contextlib import contextmanager
from dataclasses import replace
import inspect
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace as NS
import uuid

import pytest

from engine.door import Native, SEND_BUSY
from engine.meta.views import ProgramView, Reading, SessionView
from engine.msg import Mail, MailWorker
from engine.room import Room
from engine.seats import Seats, load
from engine.store import FILE_NAME, Store, StoreError, WriteRefused


SCRIPTS = Path(__file__).resolve().parent
PROGRAM, SOCKET = "[ap:W2B001]", "[ap:W2BS01]"
CONDUCTOR = "agy-11111111-2222-4333-8444-555555555555"
WORKER = "cc-22222222-2222-4333-8444-555555555555"
MANAGER = "cc-33333333-2222-4333-8444-555555555555"
INBOX = "cc-44444444-2222-4333-8444-555555555555"
T0 = 1_800_000_000.0


class Clock:
    def __init__(self, now=T0):
        self.now = float(now)

    def __call__(self):
        return self.now


class Facts:
    """Local source observations, not an alternate resolver or episode owner."""

    def __init__(self, clock=None):
        self.clock = clock or Clock()
        self.conductor = CONDUCTOR
        self.worker = WORKER
        self.program_owned = True
        self.landed = False
        self.worker_phase = "running"
        self.conductor_phase = "done"
        self.quiet_since = T0
        self.turn_live = False
        self.last_input = None
        self.records = {
            "quick": None, "card": {"state": "running", "at": T0 - 10, "text": "Work is open", "owed": []},
            "waits": {"items": [], "coverage": {"state": "ok"}, "revision": 1, "read_at": T0},
            "milestones": {"items": [], "coverage": {"state": "ok"}, "revision": 1, "read_at": T0},
            "stop": None, "why": [], "resumed_at": None,
        }
        self.lifecycle = {"sealed": None}
        self.pause = {"in_force": False}
        self.work_facts = {"qualifying_units": [], "latest_at": None,
                           "active_qualifying": False, "coverage": "ok"}

    def coverage(self):
        return {name: {"state": "ok"} for name in
                ("claude", "antigravity", "opencode", "workflowy", "index")}

    def _coverage(self):
        """Room reads the same local source coverage through Meta's reader contract."""
        return self.coverage()

    def session(self, sid, **kwargs):
        conductor = sid == self.conductor or sid == CONDUCTOR
        manager = sid == MANAGER
        phase = self.conductor_phase if conductor else self.worker_phase
        if manager:
            phase = "done"
        view = SessionView(
            id=sid, backend="antigravity" if sid.startswith("agy-") else
            "opencode" if sid.startswith("ses_") else "claude",
            place="MANAGER" if manager else "CONDUCTOR" if conductor else "PROGRAM",
            role="primary" if manager else "conductor" if conductor else "worker",
            program=None if manager or (not conductor and not self.program_owned) else PROGRAM,
            conductor=self.conductor, started_by=None, socket=None if conductor or manager else SOCKET,
            line=None if conductor or manager else "W2-B", leg=None if conductor or manager else 1,
            state=Reading(phase), started=T0 - 100, launcher=None, holds=None,
            lifecycle_state="open", phase=phase, state_at=self.clock(),
            state_source={"source": "Local typed acceptance facts"}, coverage=self.coverage(),
            lifetime_class="manager" if manager else "conductor" if conductor else "job",
            conductor_n=1 if conductor else None, title="A local acceptance session",
        )
        return NS(**vars(view), open_leg=not self.landed, last_admitted_input_id=self.last_input)

    def socket(self, handle, **kwargs):
        return NS(handle=SOCKET, program=PROGRAM if self.program_owned else None,
                  line="W2-B", leg=1, open_leg=not self.landed,
                  status="landed" if self.landed else "running",
                  result="A local completed result" if self.landed else None,
                  heading="## Result" if self.landed else None,
                  marker="10:## Result" if self.landed else None, human=None,
                  dispatched=T0 - 100, started=T0 - 90, landed=T0 if self.landed else None,
                  worker=self.worker, sessions=(self.session(self.worker),), problems=(),
                  coverage=self.coverage())

    def program(self, handle, **kwargs):
        tenure = dict(number=1, session=self.conductor, lifecycle_state="open", phase=self.conductor_phase,
                      live=True, state=self.conductor_phase, since=T0 - 100,
                      state_at=self.clock(), state_source={"source": "Local typed acceptance facts"})
        if not self.conductor:
            tenure = None
        view = ProgramView(
            PROGRAM, "A local acceptance program", "full", None, "running", None, tenure,
            tenures=(tenure,) if tenure else (), members=tuple(s for s in (self.conductor, self.worker) if s),
            records=self.records, lifecycle=self.lifecycle, pause=self.pause,
            turn_live=self.turn_live, quiet_since=self.quiet_since,
            work_facts=self.work_facts, coverage=self.coverage(),
        )
        # Additional factual input identity is not inferred from prose.
        return NS(**vars(view), last_admitted_input_id=self.last_input)

    def programs(self, **kwargs):
        return (self.program(PROGRAM),)


class PreparedEndpoint:
    """Only the native prepared-input boundary is doubled."""

    def __init__(self, store):
        self.store = store
        self.calls = []
        self.refusals = set()
        self.receipts = {}
        self.attach = None
        self.before_send = lambda: None

    def mint_id(self, session):
        return "msg_" + uuid.uuid4().hex if session.startswith("ses_") else str(uuid.uuid4())

    def once_per_id(self, session):
        return session.startswith("ses_")

    def send_prepared(self, session, body, *, message_id, when, stamp=None, mail_meta=None, resume=False):
        assert not self.store.db.in_transaction, "Prepared native input must run outside SQLite"
        self.before_send()
        self.calls.append(dict(session=session, body=body, message_id=message_id, when=when,
                               stamp=stamp, mail_meta=mail_meta, resume=resume))
        if session in self.refusals:
            return Native("refused", "A local busy own turn", code=SEND_BUSY)
        result = Native("delivered", "An exact local input receipt", body, consumed_state="consumed")
        self.receipts[message_id] = result
        return result

    def look(self, session, message_id):
        return self.receipts.get(message_id)

    def send(self, *args, **kwargs):
        pytest.fail("A migrated message producer bypassed Mail with Door.send")


@contextmanager
def mailbox(tmp_path, monkeypatch=None, *, return_mirror=None, desk_mirror=None):
    """A real file Store and Mail; future capabilities are asserted inside tests, never during collection."""
    path = tmp_path / "w2b-store" / FILE_NAME
    if monkeypatch is not None:
        monkeypatch.setenv("OC_ENGINE_DIR", str(path.parent))
        monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    with Store.open(path) as store:
        clock, facts = Clock(), Facts()
        facts.clock = clock
        native = PreparedEndpoint(store)
        seats = Seats(store, load(), door=native)
        Mail.ensure(store)
        kwargs = dict(meta=facts, door=native, clock=clock, spawn=lambda *args, **kwargs: None)
        if return_mirror is not None:
            assert "return_mirror" in inspect.signature(Mail).parameters, (
                "P1 must add the injected return_mirror to Mail"
            )
            kwargs["return_mirror"] = return_mirror
        if desk_mirror is not None:
            kwargs["desk_mirror"] = desk_mirror
        mail = Mail(store, seats, **kwargs)
        seats.mail = mail
        yield NS(store=store, clock=clock, facts=facts, native=native, seats=seats, mail=mail, path=path)


def require_feature(owner, name, why):
    value = getattr(owner, name, None)
    assert callable(value), why
    return value


def live(world):
    assert world.store.read("SELECT 1 FROM sqlite_master WHERE name='msg_counters' AND type='table'"), (
        "P1 must install msg_counters before any W2-B sender can become live"
    )
    with world.store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=1, text_value='live' WHERE key='cutover_state'")
    require_feature(world.mail, "require_live", "P1 must expose Mail.require_live")()


def send(world, key, **changes):
    fields = dict(key=key, kind="steer", sender="manager", recipient=f"program:{PROGRAM}",
                  program=PROGRAM, body="Keep this exact acceptance message",
                  authority="manager", sender_actor="manager", sender_class="standing_role",
                  author_kind="agent_steer")
    fields.update(changes)
    return world.mail.send(**fields)


def row(store, message_id):
    return dict(store.read("SELECT * FROM msg_messages WHERE id=?", (message_id,))[0])


def tables(store):
    return {r["name"] for r in store.read("SELECT name FROM sqlite_master WHERE type='table'")}


def invoke(call):
    """CLI exit codes are checked even when argparse or a main function raises SystemExit."""
    try:
        result = call()
    except SystemExit as error:
        result = error.code
    return result


def function_tree(path, name):
    source = Path(path).read_text(encoding="utf-8")
    return next(n for n in ast.walk(ast.parse(source))
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def calls_in(node):
    return [ast.unparse(n.func) for n in ast.walk(node) if isinstance(n, ast.Call)]


def test_cutover_gate_has_exact_seed_and_requires_the_live_pair(tmp_path, monkeypatch):
    import engine.msg as msg
    with mailbox(tmp_path, monkeypatch) as w:
        assert "msg_counters" in tables(w.store), "P1 is missing the Mail authority counter migration"
        columns = {r["name"] for r in w.store.read("PRAGMA table_info(msg_counters)")}
        assert columns == {"key", "value", "text_value", "updated_at"}
        assert [tuple(r) for r in w.store.read(
            "SELECT value,text_value,updated_at FROM msg_counters WHERE key='cutover_state'"
        )] == [(0, "pre_cutover", 0.0)]
        require_feature(w.mail, "cutover_status", "P1 must expose Mail.cutover_status")
        require_feature(w.mail, "is_live", "P1 must expose Mail.is_live")
        require_feature(w.mail, "require_live", "P1 must expose Mail.require_live")
        error = getattr(msg, "MailNotLive", None)
        assert inspect.isclass(error) and issubclass(error, msg.MailError)
        for value, text in ((0, "pre_cutover"), (1, "pre_cutover"), (0, "live")):
            with w.store.write("msg") as tx:
                tx.execute("UPDATE msg_counters SET value=?,text_value=? WHERE key='cutover_state'", (value, text))
            assert w.mail.cutover_status() == (value, text) and w.mail.is_live() is False
            with pytest.raises(error):
                w.mail.require_live()
        live(w)
        assert w.mail.cutover_status() == (1, "live") and w.mail.is_live() is True
        assert send(w, "A live authority admits the sender")["state"] == "pending"


@pytest.mark.parametrize("command", ["room send", "steer", "ask"])
def test_pre_cutover_cli_entry_points_return_tempfail_without_a_mail_row(tmp_path, monkeypatch, command):
    import oc_ask
    import oc_room
    import oc_steer
    from test_w2b_steer_ask_dr015 import cli_world
    with cli_world(tmp_path, monkeypatch) as w:
        with w.store.write("msg") as tx:
            tx.execute("UPDATE msg_counters SET value=0,text_value='pre_cutover' WHERE key='cutover_state'")
        if command == "room send":
            code = invoke(lambda: oc_room.main(
                ["send", "--to", f"session:{WORKER}", "--kind", "steer", "--file", str(w.body), "--json"]))
        elif command == "steer":
            monkeypatch.setattr("sys.argv", ["oc.sh steer", f"session:{WORKER}", "--asks", "--file", str(w.body)])
            code = invoke(oc_steer.main)
        else:
            code = invoke(lambda: oc_ask.main([f"session:{WORKER}", "--file", str(w.body), "--wait", "--max", "0"]))
        assert code == 75, f"P1 requires exit 75 before Mail authority is live: {command}"
        assert not w.store.read("SELECT * FROM msg_messages") and not w.native.calls


@pytest.mark.parametrize("extra", ["seats", "desk"])
def test_settle_declared_outbox_is_atomic_and_mirror_failure_rolls_back(tmp_path, monkeypatch, extra):
    with mailbox(tmp_path, monkeypatch) as w:
        w.store.schema(extra + ".w2b_acceptance", [f"CREATE TABLE {extra}_w2b_acceptance(message INTEGER)"])
        m = send(w, "An atomic settlement")
        seen = []

        def mirror(tx, message, attempt):
            assert tx.modules == frozenset(("msg", extra)) and w.store.db.in_transaction
            assert message["state"] == "returned" and attempt is None
            tx.execute(f"INSERT INTO {extra}_w2b_acceptance VALUES (?)", (message["id"],))
            seen.append(message["id"])

        # No catch for a missing implementation: W2-A's explicit refusal is the expected red.
        w.mail.settle(m["id"], attempt_id=None, state="returned", extra_modules=(extra,), mirror_fn=mirror)
        assert seen == [m["id"]] and row(w.store, m["id"])["state"] == "returned"
        m2 = send(w, "A mirror cannot commit half a settlement")

        def failing(tx, message, attempt):
            mirror(tx, message, attempt)
            raise StoreError("A local mirror failed after its own write")

        with pytest.raises(StoreError, match="A local mirror failed"):
            w.mail.settle(m2["id"], attempt_id=None, state="returned",
                          extra_modules=(extra,), mirror_fn=failing)
        assert row(w.store, m2["id"]) == m2
        assert [r[0] for r in w.store.read(f"SELECT message FROM {extra}_w2b_acceptance")] == [m["id"]]
        for invalid in (("alloc",), ("seats", "desk"), ("meta",)):
            with pytest.raises(WriteRefused):
                w.mail.settle(m2["id"], attempt_id=None, state="returned", extra_modules=invalid)
        assert row(w.store, m2["id"]) == m2


@pytest.mark.parametrize("owner", ["keeper pass", "runtime worker"])
def test_pending_return_uses_settle_and_one_seats_transaction(tmp_path, monkeypatch, owner):
    seen, settled = [], []

    def mirror(tx, message, attempt):
        assert tx.modules == frozenset(("msg", "seats"))
        tx.execute("INSERT INTO seats_w2b_returns VALUES (?)", (message["id"],))
        seen.append(message["id"])

    with mailbox(tmp_path, monkeypatch, return_mirror=mirror) as w:
        w.store.schema("seats.w2b_returns", ["CREATE TABLE seats_w2b_returns(message INTEGER)"])
        w.facts.landed, w.facts.program_owned = True, False
        m = send(w, "A standalone landed reply", recipient=f"socket:{SOCKET}", program=None)
        original = w.mail.settle

        def observe(*args, **kwargs):
            settled.append(kwargs.copy())
            return original(*args, **kwargs)

        monkeypatch.setattr(w.mail, "settle", observe)
        if owner == "keeper pass":
            w.mail.step()
        else:
            MailWorker(w.store, "claude", mail=w.mail, door=w.native, clock=w.clock).run_once()
        assert row(w.store, m["id"])["state"] == "returned"
        assert seen == [m["id"]] and len(settled) == 1
        assert settled[0]["extra_modules"] == ("seats",) and settled[0]["mirror_fn"] is mirror
        assert not w.native.calls


@pytest.mark.parametrize("composition", ["oc_mail_worker", "Keeper"])
@pytest.mark.parametrize("present", [False, True], ids=["attributes absent", "attributes present"])
def test_a1_runtime_getattr_mirrors_at_both_real_composition_roots(
    tmp_path, monkeypatch, composition, present
):
    import engine.desk as engine_desk
    from engine.seats import batch as seats_batch
    import oc_mail_worker

    captured, returned, settlements = [], [], []

    def desk_mirror(tx, message, attempt):
        pass

    def return_mirror(tx, message, attempt):
        assert tx.modules == frozenset(("msg", "seats")) and tx.store.db.in_transaction
        tx.execute("INSERT INTO seats_w2b_composition VALUES (?)", (message["id"],))
        returned.append(message["id"])

    for module, name, callback in ((engine_desk, "mirror_mail", desk_mirror),
                                    (seats_batch, "on_mail_returned", return_mirror)):
        if present:
            monkeypatch.setattr(module, name, callback, raising=False)
        else:
            monkeypatch.delattr(module, name, raising=False)
    with mailbox(tmp_path, monkeypatch) as w:
        w.store.schema("seats.w2b_composition", ["CREATE TABLE seats_w2b_composition(message INTEGER)"])
        w.facts.landed, w.facts.program_owned = True, False
        m = send(w, "The real CLI must compose the return mirror", recipient=f"socket:{SOCKET}", program=None)
        real_init, real_settle = Mail.__init__, Mail.settle

        def initialize(instance, *args, **kwargs):
            assert "desk_mirror" in kwargs and "return_mirror" in kwargs, (
                "A1 requires both mirror kwargs at the production composition root"
            )
            assert kwargs["desk_mirror"] is (desk_mirror if present else None)
            assert kwargs["return_mirror"] is (return_mirror if present else None)
            captured.append(instance)
            kwargs.update(clock=w.clock, spawn=lambda *args, **kwargs: None)
            return real_init(instance, *args, **kwargs)

        def settle(instance, *args, **kwargs):
            settlements.append(kwargs.copy())
            return real_settle(instance, *args, **kwargs)

        monkeypatch.setattr(Mail, "__init__", initialize)
        monkeypatch.setattr(Mail, "settle", settle)
        if composition == "oc_mail_worker":
            monkeypatch.setattr(oc_mail_worker.engine_meta, "Meta", lambda *args, **kwargs: w.facts)
            assert oc_mail_worker.main(["--runtime", "claude", "--json"]) == 0
            assert row(w.store, m["id"])["state"] == "returned"
            if present:
                assert returned == [m["id"]] and len(settlements) == 1
                assert settlements[0]["extra_modules"] == ("seats",)
                assert settlements[0]["mirror_fn"] is return_mirror
        else:
            from test_engine_keeper import keeper
            k = keeper(w.seats)
            assert k.mail in captured
            assert k.seats.mail is k.mail and k.switchboard.mail is k.mail
        assert len(captured) == 1


def test_a1_cli_return_mirror_failure_rolls_back_the_message_and_mirror(tmp_path, monkeypatch):
    import engine.desk as engine_desk
    from engine.seats import batch as seats_batch
    import oc_mail_worker
    assert "return_mirror" in inspect.signature(Mail).parameters, "P1 is missing the return mirror injection seam"
    with mailbox(tmp_path, monkeypatch) as w:
        w.store.schema("seats.w2b_cli_failure", ["CREATE TABLE seats_w2b_cli_failure(message INTEGER)"])
        w.facts.landed, w.facts.program_owned = True, False
        m = send(w, "A CLI return cannot commit without its mirror", recipient=f"socket:{SOCKET}", program=None)

        def failure(tx, message, attempt):
            tx.execute("INSERT INTO seats_w2b_cli_failure VALUES (?)", (message["id"],))
            raise StoreError("The composed return mirror failed")

        monkeypatch.setattr(engine_desk, "mirror_mail", lambda *args: None, raising=False)
        monkeypatch.setattr(seats_batch, "on_mail_returned", failure, raising=False)
        monkeypatch.setattr(oc_mail_worker.engine_meta, "Meta", lambda *args, **kwargs: w.facts)
        try:
            oc_mail_worker.main(["--runtime", "claude", "--json"])
        except StoreError as error:
            assert "composed return mirror" in str(error)
        assert row(w.store, m["id"]) == m
        assert not w.store.read("SELECT * FROM seats_w2b_cli_failure")


@pytest.mark.exclusive
def test_wait_clear_crash_window_fences_worker_write_mark_with_flock_first(tmp_path, monkeypatch):
    """Clear commits JSON first, then crashes before SQLite withdrawal; the worker must still reject the stale wake."""
    from program_cards import ProgramCards
    with mailbox(tmp_path, monkeypatch) as w:
        cards = ProgramCards(clock=w.clock)
        wake_key = f"prog-wait:{PROGRAM}:cleared"
        cards._save({"core": "W2B001", "root": PROGRAM, "title": "A cleared wait",
                     "kind": "full", "waits": [
                         {"id": "cleared", "wait_id": "cleared", "wait_kind": "scheduled_event",
                          "source": "typed", "since": T0 - 10, "due_at": T0, "reason": "The review is due.",
                          "ref": None, "wake_key": wake_key, "ended": None},
                     ], "written_at": T0})
        m = send(w, wake_key, kind="wake", about="wait:cleared", not_before=T0)
        worker = MailWorker(w.store, "antigravity", mail=w.mail, door=w.native, clock=w.clock)
        attempt = worker.take()
        assert attempt is not None
        attempted, finished = threading.Event(), threading.Event()
        trace, errors = [], []
        depth = threading.local()
        real_lock, real_execute = ProgramCards._locked, Store._execute

        @contextmanager
        def locked(instance, core):
            if threading.current_thread().name == "W2-B scheduled wake":
                assert not w.store.db.in_transaction, "P1 acquired SQLite before the ProgramCards flock"
                attempted.set()
            with real_lock(instance, core):
                depth.value = getattr(depth, "value", 0) + 1
                trace.append("flock acquired")
                try:
                    yield
                finally:
                    depth.value -= 1

        def execute(instance, mode, sql, *args, **kwargs):
            if (instance.path == w.path and threading.current_thread().name == "W2-B scheduled wake"
                    and "update" in sql.lower() and "msg_attempts" in sql.lower()
                    and "write_started_at" in sql.lower().split("where", 1)[0]):
                attempted.set()
                assert getattr(depth, "value", 0), "P1 stamped write_started_at without the outer ProgramCards flock"
                trace.append("write mark")
            return real_execute(instance, mode, sql, *args, **kwargs)

        monkeypatch.setattr(ProgramCards, "_locked", locked)
        monkeypatch.setattr(Store, "_execute", execute)
        w.native.before_send = lambda: (
            pytest.fail("P1 sent a scheduled wake after its JSON wait was cleared")
        )

        def deliver():
            try:
                worker.deliver(attempt)
            except BaseException as error:
                errors.append(error)
            finally:
                finished.set()

        with cards._locked(PROGRAM):
            thread = threading.Thread(target=deliver, name="W2-B scheduled wake", daemon=True)
            thread.start()
            assert attempted.wait(5), "The local worker did not reach its scheduled-wait lock boundary"
            # The real --clear writer's authoritative first commit, deliberately
            # leaving SQLite untouched to exercise the documented crash seam.
            cards._save({**cards.load(PROGRAM, strict=True), "waits": [], "written_at": T0 + 1})
        assert finished.wait(5), "The local lock-order proof did not finish"
        thread.join()
        assert not errors, f"The scheduled-wait lock order is missing or inverted: {errors}"
        assert "flock acquired" in trace and "write mark" not in trace
        assert row(w.store, m["id"])["state"] == "withdrawn"
        assert w.store.read("SELECT write_started_at FROM msg_attempts WHERE id=?", (attempt["id"],))[0][0] is None


def test_mail_settle_uses_literal_module_dispatch_and_door_drops_native_queue():
    import engine.msg.store as mail_store
    settle = function_tree(mail_store.__file__, "settle")
    declarations = []
    for node in ast.walk(settle):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "write":
            assert len(node.args) == 1
            try:
                declaration = ast.literal_eval(node.args[0])
            except (ValueError, TypeError):
                pytest.fail("P1 must use AST-literal Store.write declarations, not a dynamic module set")
            declarations.append((declaration,) if isinstance(declaration, str) else tuple(declaration))
    assert {("msg",), ("msg", "seats"), ("msg", "desk")} <= set(declarations), (
        "P1 must dispatch all three literal Mail.settle outbox declarations"
    )
    tree = ast.parse((SCRIPTS / "engine" / "door.py").read_text(encoding="utf-8"))
    assert not [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call)
                and any(k.arg == "delivery" and isinstance(k.value, ast.Constant) and k.value.value == "queue"
                        for k in n.keywords)], "P1 must remove OpenCodeAdapter's native queue hand-off"
