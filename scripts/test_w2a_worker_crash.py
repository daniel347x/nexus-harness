"""Immutable T5: real MailWorker custody, canonical resolution and SIGKILL boundaries.

The native endpoint is an inert exact-ID receipt provider. Real Store, Mail,
MailWorker, address resolution, Room and the production worker CLI are executed.
No later Keeper or Room mail extension is imported.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import textwrap
from types import SimpleNamespace
import uuid

import pytest

from engine.door import Native, SEND_BUSY
from engine.meta.views import ProgramView, Reading
from engine.room import Room
from engine.seats import Seats, address, load
from engine.store import FILE_NAME, Store


SCRIPTS = Path(__file__).resolve().parent
SESSIONS = {
    "claude": "cc-11111111-2222-4333-8444-555555555555",
    "opencode": "ses_w2aworker0000000001",
    "antigravity": "agy-11111111-2222-4333-8444-555555555555",
}
CONDUCTOR = "cc-99999999-2222-4333-8444-555555555555"
PROGRAM, SOCKET = "[ap:P5PROG]", "[ap:P5SOCK]"


class Facts:
    """Typed read-only source facts; canonical address and hold policy are never replaced."""
    def __init__(self, runtime="claude", sid=None, store=None, **kwargs):
        self.runtime, self.sid, self.store = runtime, sid or SESSIONS[runtime], store
        self.program_owned = False
        self.socket_bound = False
        self.open_leg = True
        self.line, self.leg = "P5 line", 7
        self.lifecycle_state, self.phase = "open", "running"
        self.unknown = False

    def _coverage(self):
        return {name: {"state": "silent" if self.unknown else "ok", "since": 1000.0}
                for name in ("claude", "opencode", "antigravity", "workflowy", "index")}

    def session(self, session_id, **kwargs):
        conductor = session_id == CONDUCTOR
        return SimpleNamespace(
            id=session_id, backend="claude" if conductor else self.runtime,
            place="CONDUCTOR" if conductor else "worker", role="conductor" if conductor else "worker",
            program=PROGRAM if conductor or self.program_owned else None,
            conductor=CONDUCTOR if self.program_owned else None, conductor_n=1 if conductor else None,
            socket=SOCKET if self.socket_bound and not conductor else None,
            line=self.line if not conductor else None, leg=self.leg if not conductor else None,
            open_leg=self.open_leg if not conductor else False,
            lifecycle_state="unknown" if self.unknown else "open" if conductor else self.lifecycle_state,
            phase="running" if conductor else self.phase, state=Reading("running" if conductor else self.phase),
            state_at=1000.0, state_source={"source": "A private typed fixture"}, end_reason=None,
            coverage=self._coverage(), started=900.0, started_by=None, launcher=None, holds=None,
            lifetime_class="conductor" if conductor else "job", parent=None, title="A private worker",
        )

    def socket(self, handle, **kwargs):
        return SimpleNamespace(
            handle=SOCKET, program=PROGRAM if self.program_owned else None, line=self.line, leg=self.leg,
            open_leg=self.open_leg, status="running" if self.open_leg else "landed", heading=None,
            result="A landed fixture result" if not self.open_leg else None, dispatched=900.0,
            started=901.0, landed=999.0 if not self.open_leg else None, worker=self.sid,
            sessions=(self.session(self.sid),), problems=(), coverage=self._coverage(),
        )

    def program(self, handle, **kwargs):
        tenure = dict(
            number=1, session=CONDUCTOR, lifecycle_state="open", phase="running", state="running",
            live=True, since=900.0, state_at=1000.0, state_source={"source": "A private typed fixture"},
        )
        return ProgramView(
            PROGRAM, "A private program", "full", None, "running", None, tenure,
            tenures=(tenure,), members=(CONDUCTOR, self.sid), coverage=self._coverage(),
            lifecycle={"sealed": None}, records={},
        )


class RuntimeReceipts:
    """An exact native-ID endpoint, with no delivery policy or Mail state implementation."""
    def __init__(self, store, runtime, path, *, busy=False, crash=None):
        self.store, self.runtime, self.path = store, runtime, Path(path)
        self.busy, self.crash = busy, crash
        self.calls = []

    def _read(self):
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def mint_id(self, session):
        return ("msg_" + uuid.uuid4().hex) if session.startswith("ses_") else str(uuid.uuid4())

    def once_per_id(self, session):
        return self.runtime == "opencode"

    def send_prepared(self, session, body, *, message_id, when, stamp=None, mail_meta=None, resume=False):
        assert not self.store.db.in_transaction, "Native I/O must occur after the acceptance transaction commits"
        with Store.reader(self.store.path) as observer:
            attempts = observer.read(
                "SELECT * FROM msg_attempts WHERE native_message_id=? AND session=? AND state='sending'",
                (message_id, session),
            )
            assert len(attempts) == 1 and attempts[0]["write_started_at"] is not None
            assert attempts[0]["body_sha"] == hashlib.sha256(body.encode("utf-8")).hexdigest()
            assert observer.read("SELECT COUNT(*) FROM msg_attempts WHERE state='sending' AND session=?", (session,))[0][0] == 1
        self.calls.append(dict(
            session=session, body=body, message_id=message_id, when=when, stamp=stamp,
            mail_meta=mail_meta, resume=resume,
        ))
        if self.busy and when == "idle":
            return Native("refused", "The fixture is busy before input", code=SEND_BUSY)
        if self.crash == "post-mark":
            os.kill(os.getpid(), signal.SIGKILL)
        receipts = self._read()
        if message_id not in receipts:
            receipts[message_id] = dict(session=session, body=body, writes=1)
        elif self.once_per_id(session):
            assert receipts[message_id]["body"] == body
        else:
            receipts[message_id]["writes"] += 1
        with self.path.open("w") as handle:
            json.dump(receipts, handle)
            handle.flush()
            os.fsync(handle.fileno())
        if self.crash == "post-admission":
            os.kill(os.getpid(), signal.SIGKILL)
        return Native("delivered", "The fixture admitted this exact input", body, consumed_state="unknown")

    def look(self, session, message_id):
        receipt = self._read().get(message_id)
        if receipt is None:
            return None
        assert receipt["session"] == session
        return Native("delivered", "An exact native fixture receipt", receipt["body"], consumed_state="unknown")


@contextmanager
def _worker(tmp_path, runtime, *, desk_valid=None, instruction_valid=None):
    from engine.msg import Mail, MailWorker
    with Store.open(tmp_path / "worker" / FILE_NAME) as store:
        facts = Facts(runtime, store=store)
        native = RuntimeReceipts(store, runtime, tmp_path / "native-receipts.json")
        seats = Seats(store, load(), door=native)
        Mail.ensure(store)
        mail = Mail(
            store, seats, meta=facts, door=native, clock=lambda: 1000.0,
            desk_valid=desk_valid, instruction_valid=instruction_valid, spawn=lambda *args, **kwargs: None,
        )
        worker = MailWorker(store, runtime, door=native, mail=mail, clock=lambda: 1000.0)
        yield worker, mail, store, facts, native


def _send(mail, facts, key, **changes):
    values = dict(
        key=key, kind="steer", sender="engine", recipient=f"session:{facts.sid}",
        body="The original worker message", authority="system", sender_actor="strand",
        sender_class="system", author_kind="system_notice",
    )
    values.update(changes)
    return mail.send(**values)


@pytest.mark.parametrize("runtime", tuple(SESSIONS))
def test_no_idle_blocks_now_starvation_and_ask_composition(tmp_path, runtime):
    with _worker(tmp_path, runtime) as (worker, mail, store, facts, native):
        native.busy = True
        idle = _send(mail, facts, "older idle", when="idle")
        now = _send(mail, facts, "newer now ask", kind="ask", when="now")
        worker.run_once()
        idle_row = store.read("SELECT * FROM msg_messages WHERE id=?", (idle["id"],))[0]
        now_row = store.read("SELECT * FROM msg_messages WHERE id=?", (now["id"],))[0]
        assert (idle_row["state"], idle_row["waiting_for"]) == ("pending", "busy")
        assert now_row["state"] == "delivered"
        sent = next(call for call in native.calls if call["when"] == "now")
        assert f"M-{now['id']}" in sent["body"]
        assert f"oc.sh room answer M-{now['id']} --file F" in sent["body"]
        attempt = store.read("SELECT * FROM msg_attempts WHERE message=? AND state='admitted'", (now["id"],))[0]
        assert attempt["body_sha"] == hashlib.sha256(sent["body"].encode()).hexdigest()
        assert attempt["composed_body"] == sent["body"]
        assert sent["mail_meta"]["mail_id"] == now["id"] and sent["mail_meta"]["mail_kind"] == "ask"
        assert sum(row["writes"] for row in native._read().values()) == 1


@pytest.mark.parametrize("line,leg,expected", [("P5 line", 7, "P5 line:7"), (None, 7, "7"), ("P5 line", None, None)])
def test_socket_and_socketless_leg_id_are_exposed_by_the_actual_resolver_and_room(tmp_path, line, leg, expected):
    with Store.open(tmp_path / "leg" / FILE_NAME) as store:
        facts = Facts(store=store)
        facts.line, facts.leg, facts.socket_bound = line, leg, True
        seats = Seats(store, load())
        resolved = address.resolve(seats, f"socket:{SOCKET}", meta=facts, index_only=True)
        assert resolved.leg_id == expected
        answer = Room.over(store, meta=facts, seats=seats).resolve(f"socket:{SOCKET}", index_only=True)
        assert answer["data"]["leg_id"] == expected
        facts.socket_bound = False
        resolved = address.resolve(seats, f"session:{facts.sid}", meta=facts, index_only=True)
        assert resolved.leg_id == expected


def test_landed_socket_redirect_closed_resume_and_occupant_pinning(tmp_path):
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        facts.socket_bound, facts.program_owned = True, True
        # A newer unrelated occupant must never receive the old run's reply.
        original_sid = facts.sid
        row = _send(
            mail, facts, "pinned socket reply", recipient=f"socket:{SOCKET}", program=PROGRAM,
            intended_session=original_sid, intended_leg="P5 line:7",
        )
        attempt = worker.take()
        assert attempt is not None and attempt["target_leg"] == "P5 line:7"
        facts.sid = "cc-77777777-2222-4333-8444-555555555555"
        facts.leg = 8
        worker.deliver(attempt)
        assert not native.calls, "The write mark must reject a changed socket occupant before native input"
        assert store.read("SELECT state FROM msg_attempts WHERE id=?", (attempt["id"],))[0][0] == "abandoned"
        # A known landed worker redirects to the actual current Conductor.
        facts.sid, facts.leg, facts.open_leg, facts.phase = original_sid, 7, False, "done"
        landed = _send(mail, facts, "landed program socket", recipient=f"socket:{SOCKET}", program=PROGRAM)
        worker.run_once()
        delivered = store.read("SELECT * FROM msg_messages WHERE id=?", (landed["id"],))[0]
        assert delivered["state"] == "delivered" and delivered["delivered_to"] == CONDUCTOR
        assert delivered["key"] == landed["key"]
        sent = next(call for call in native.calls if call["message_id"] == delivered["native_message_id"])
        assert sent["session"] == CONDUCTOR and sent["body"].endswith(landed["body"])
        assert sent["body"] != landed["body"]
        assert Room.over(store, meta=facts).holds(f"program:{PROGRAM}", session=CONDUCTOR)["data"]["ok"] is True


@pytest.mark.parametrize("case", ["standalone landed", "no redirect", "unknown coverage"])
def test_landed_and_unknown_socket_dispositions_do_not_wake_a_worker(tmp_path, case):
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        facts.socket_bound, facts.open_leg, facts.phase = True, False, "done"
        facts.program_owned = case == "no redirect"
        facts.unknown = case == "unknown coverage"
        row = _send(
            mail, facts, case, recipient=f"socket:{SOCKET}", program=PROGRAM if facts.program_owned else None,
            no_redirect=case == "no redirect",
        )
        worker.run_once()
        after = store.read("SELECT * FROM msg_messages WHERE id=?", (row["id"],))[0]
        if facts.unknown:
            assert after["state"] == "pending" and after["waiting_for"] == "unknown_coverage"
        else:
            assert after["state"] == "returned"
        assert not native.calls


CLI_CRASH = """
    import os
    from pathlib import Path
    import runpy
    import signal
    import sys
    from test_w2a_worker_crash import Facts, RuntimeReceipts
    from engine import meta, door
    from engine.store import Store

    script, runtime, sid, database, receipts, window = sys.argv[1:]
    real_meta = meta.Meta
    def facts_factory(store, *args, **kwargs):
        return Facts(runtime, sid, store)
    for name, module in tuple(sys.modules.items()):
        if name == "engine" or name.startswith("engine."):
            for alias, value in tuple(vars(module).items()):
                if value is real_meta:
                    setattr(module, alias, facts_factory)
    meta.Meta = facts_factory

    def endpoint(instance):
        return RuntimeReceipts(instance.store, runtime, receipts, crash=window)
    door.Door.mint_id = lambda instance, session: endpoint(instance).mint_id(session)
    door.Door.once_per_id = lambda instance, session: runtime == "opencode"
    door.Door.send_prepared = lambda instance, *args, **kwargs: endpoint(instance).send_prepared(*args, **kwargs)
    door.Door.look = lambda instance, *args, **kwargs: endpoint(instance).look(*args, **kwargs)
    from engine.msg import MailWorker
    original_take = MailWorker.take
    def take(instance, *args, **kwargs):
        result = original_take(instance, *args, **kwargs)
        if result is not None and window == "take":
            os.kill(os.getpid(), signal.SIGKILL)
        return result
    MailWorker.take = take
    original_execute = Store._execute
    def execute(instance, mode, sql, *args, **kwargs):
        normalized = sql.lower().replace('"', '')
        if window == "pre-mark" and "update" in normalized and "msg_attempts" in normalized and "write_started_at" in normalized:
            os.kill(os.getpid(), signal.SIGKILL)
        return original_execute(instance, mode, sql, *args, **kwargs)
    Store._execute = execute
    os.environ["OC_ENGINE_DIR"] = str(Path(database).parent)
    sys.argv = [script, "--runtime", runtime]
    runpy.run_path(script, run_name="__main__")
    raise AssertionError("The worker exited without reaching its contracted crash boundary")
"""


@pytest.mark.exclusive
@pytest.mark.parametrize("runtime", tuple(SESSIONS))
@pytest.mark.parametrize("window", ["take", "pre-mark", "post-mark", "post-admission"])
def test_real_sigkill_crash_windows_claude_opencode_neon(tmp_path, runtime, window):
    cli = SCRIPTS / "oc_mail_worker.py"
    assert cli.is_file(), "P5 must create the real runtime worker CLI"
    with _worker(tmp_path, runtime) as (worker, mail, store, facts, native):
        row = _send(mail, facts, "real crash")
        env = dict(os.environ, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1", OC_ENGINE_SENDS="off")
        process = subprocess.Popen(
            [
                sys.executable, "-c", textwrap.dedent(CLI_CRASH), str(cli), runtime, facts.sid,
                str(store.path), str(native.path), window,
            ],
            cwd=SCRIPTS.parent, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=120)
        except BaseException:
            process.kill()
            process.wait(timeout=10)
            raise
        assert process.returncode == -signal.SIGKILL, (process.returncode, stdout, stderr)
        before = dict(store.read("SELECT * FROM msg_attempts WHERE message=?", (row["id"],))[0])
        assert (before["write_started_at"] is not None) is (window in ("post-mark", "post-admission"))
        native_id = before["native_message_id"]
        mail.step()
        classified = dict(store.read("SELECT * FROM msg_attempts WHERE id=?", (before["id"],))[0])
        if window in ("take", "pre-mark"):
            assert classified["state"] == "abandoned"
            worker.run_once()
            assert store.read("SELECT state FROM msg_messages WHERE id=?", (row["id"],))[0][0] == "delivered"
            assert sum(value["writes"] for value in native._read().values()) == 1
        else:
            assert classified["state"] == "uncertain"
            worker.look(classified)
            after = dict(store.read("SELECT * FROM msg_messages WHERE id=?", (row["id"],))[0])
            if window == "post-admission" or runtime == "opencode":
                assert after["state"] == "delivered"
                assert after["native_message_id"] == native_id
                assert sum(value["writes"] for value in native._read().values()) == 1
            else:
                assert after["state"] == "uncertain"
                assert native._read() == {}


def test_runtime_templates_start_the_published_worker_entry():
    for runtime in SESSIONS:
        path = SCRIPTS / "systemd" / f"oc-mail-{runtime}.service"
        assert path.is_file(), f"P5 must add the {runtime} worker unit"
        text = path.read_text()
        for field in (
            "Type=oneshot", "User=@USER@", "Group=@USER@", "Environment=HOME=@HOME@",
            "Environment=PYTHONDONTWRITEBYTECODE=1",
            f'ExecStart=/bin/bash "@OC_SH@" mail_worker --runtime {runtime}',
        ):
            assert field in text


def test_withdrawal_between_take_and_write_mark_preserves_the_withdrawal(tmp_path):
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        row = _send(mail, facts, "withdraw before write")
        attempt = worker.take()
        with store.write("msg") as tx:
            tx.execute(
                "UPDATE msg_messages SET state='withdrawn', why='A sender withdrawal', version=version+1 WHERE id=?",
                (row["id"],),
            )
        before = dict(store.read("SELECT * FROM msg_messages WHERE id=?", (row["id"],))[0])
        worker.deliver(attempt)
        assert not native.calls
        assert dict(store.read("SELECT * FROM msg_messages WHERE id=?", (row["id"],))[0]) == before
        after = store.read("SELECT * FROM msg_attempts WHERE id=?", (attempt["id"],))[0]
        assert after["state"] == "abandoned" and after["write_started_at"] is None


@pytest.mark.parametrize("domain,about", [("desk_valid", "DR-20261209-137"), ("instruction_valid", "D-17")])
@pytest.mark.parametrize("failure", ["false", "exception"])
def test_write_mark_rechecks_the_pinned_validity_predicate(tmp_path, domain, about, failure):
    current = [True]
    observed = []
    problem = RuntimeError("A private validity read failed")

    def valid(message_row):
        observed.append(dict(message_row))
        if not current[0] and failure == "exception":
            raise problem
        return current[0]

    with _worker(tmp_path, "claude", **{domain: valid}) as (worker, mail, store, facts, native):
        row = _send(mail, facts, "validity changes at write mark", about=about, about_rev=1)
        attempt = worker.take()
        assert attempt is not None
        current[0] = False
        try:
            worker.deliver(attempt)
        except Exception as error:
            if failure != "exception" or not (
                error is problem or error.__cause__ is problem or error.__context__ is problem
            ):
                raise
        assert not native.calls
        assert any(item["id"] == row["id"] for item in observed)
        after = store.read("SELECT * FROM msg_attempts WHERE id=?", (attempt["id"],))[0]
        assert after["state"] == "abandoned" and after["write_started_at"] is None
        if failure == "false":
            assert store.read("SELECT state FROM msg_messages WHERE id=?", (row["id"],))[0][0] == "withdrawn"


def test_write_mark_rechecks_not_before_even_without_a_version_change(tmp_path):
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        row = _send(mail, facts, "not before changes")
        attempt = worker.take()
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET not_before=2000.0 WHERE id=?", (row["id"],))
        worker.deliver(attempt)
        assert not native.calls
        after = store.read("SELECT * FROM msg_attempts WHERE id=?", (attempt["id"],))[0]
        assert after["state"] == "abandoned" and after["write_started_at"] is None


@pytest.mark.parametrize("case", ["legacy", "ended destination"])
def test_opencode_absent_receipt_retake_keeps_its_legacy_and_current_holder_fences(tmp_path, case):
    with _worker(tmp_path, "opencode") as (worker, mail, store, facts, native):
        row = _send(mail, facts, "no unsafe same-id retry", legacy=case == "legacy")
        attempt = worker.take()
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='uncertain' WHERE id=?", (row["id"],))
            tx.execute(
                "UPDATE msg_attempts SET state='uncertain', write_started_at=999.0, next_look_at=1000.0 WHERE id=?",
                (attempt["id"],),
            )
        if case == "ended destination":
            facts.lifecycle_state = "ended"
        uncertain = dict(store.read("SELECT * FROM msg_attempts WHERE id=?", (attempt["id"],))[0])
        worker.look(uncertain)
        assert not native.calls
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (row["id"],))[0][0] == "uncertain"


@pytest.mark.parametrize("runtime,mode", [
    ("claude", "success"),
    ("claude", "resume error"),
    ("claude", "not ready"),
    ("claude", "unresumable gate"),
    ("antigravity", "success"),
    ("antigravity", "resume error"),
], ids=["Claude resume", "Claude resume failure", "Claude readiness failure", "Claude gate refusal",
        "Neon resume", "Neon resume failure"])
def test_closed_holder_resume_uses_existing_seams_before_the_accepted_write_mark(tmp_path, monkeypatch, runtime, mode):
    """[ap:KHDI34] pins the pre-mark lifecycle seams; no Door resume method is introduced."""
    import oc_agy
    import oc_backend
    import oc_claude
    import oc_steer

    with _worker(tmp_path, runtime) as (worker, mail, store, facts, native):
        facts.lifecycle_state, facts.phase, facts.socket_bound = "closed", "done", True
        row = _send(
            mail, facts, "closed current worker", recipient=f"socket:{SOCKET}",
            intended_session=facts.sid, intended_leg="P5 line:7",
        )
        events = []

        def before_mark():
            assert not store.db.in_transaction, "A native resume must not hold the SQLite writer transaction"
            with Store.reader(store.path) as observer:
                attempts = observer.read("SELECT * FROM msg_attempts WHERE message=?", (row["id"],))
                assert len(attempts) == 1 and attempts[0]["write_started_at"] is None
                assert observer.read("SELECT state FROM msg_messages WHERE id=?", (row["id"],))[0][0] == "delivering"
            assert native.calls == []

        class ResumeHost:
            health = {"send_stamp": True, "send_only_if_idle": True}

            def __init__(self):
                self.record = dict(
                    execution_id=facts.sid, owner="host", state="closed", generation=1,
                    native_session_state="idle", role="worker",
                )

            def call(self, operation, **params):
                if operation == "state":
                    return dict(self.record)
                if operation == "recoveries":
                    return []
                if operation == "receipt":
                    return None
                assert operation == "resume" and params["execution_id"] == facts.sid
                before_mark()
                events.append("resume")
                if mode == "resume error":
                    raise oc_backend.SeatError("The private host could not resume", oc_backend.EXIT_ERROR)
                self.record.update(state="ready", generation=2)
                return dict(self.record)

        host = ResumeHost()

        def connect(*args, **kwargs):
            assert kwargs.get("require_seats") is False and kwargs.get("wait") is False
            return host

        def gate(record, *args, **kwargs):
            events.append("gate")
            return ("refuse", "forgotten") if mode == "unresumable gate" else ("resume", "collected")

        def ready(connected, session, **kwargs):
            assert connected is host and session == facts.sid
            before_mark()
            events.append("ready")
            if mode == "not ready":
                raise oc_claude.NotSent("The private resume was not ready", oc_backend.EXIT_ERROR)
            facts.lifecycle_state = "open"
            return dict(host.record)

        def resume_neon(execution_id, *, host=None, reopen=False):
            assert execution_id == facts.sid and reopen is False
            before_mark()
            events.append("resume")
            if mode == "resume error":
                return dict(ok=False, code="resume_failed", execution_id=execution_id, generation=1,
                            detail="The private frontend did not resume")
            facts.lifecycle_state = "open"
            return dict(ok=True, code=None, execution_id=execution_id, generation=2,
                        detail="The private frontend resumed")

        monkeypatch.setattr(oc_claude, "connect", connect)
        monkeypatch.setattr(oc_claude, "wait_ready", ready)
        monkeypatch.setattr(oc_steer, "claude_gate", gate)
        # The named Neon producer is new in P4, a prerequisite of P5.
        assert hasattr(oc_agy, "resume_frontend")
        monkeypatch.setattr(oc_agy, "resume_frontend", resume_neon)
        attempt = worker.take()
        assert attempt is not None and attempt["target_leg"] == "P5 line:7"
        worker.deliver(attempt)
        after = store.read("SELECT * FROM msg_attempts WHERE id=?", (attempt["id"],))[0]
        message = store.read("SELECT * FROM msg_messages WHERE id=?", (row["id"],))[0]
        if mode == "success":
            assert "resume" in events
            if runtime == "claude":
                assert events.index("resume") < events.index("ready")
            assert len(native.calls) == 1 and native.calls[0]["resume"] is True
            assert native.calls[0]["session"] == facts.sid
            assert after["state"] == "admitted" and after["write_started_at"] is not None
            assert after["resumed"] == 1 and message["state"] == "delivered"
        else:
            assert native.calls == []
            assert after["state"] == "refused" and after["refusal"] == "resume_failed"
            assert after["write_started_at"] is None
            assert message["state"] == "pending" and message["waiting_for"] == "resume_failed"
            if mode == "unresumable gate":
                assert "resume" not in events
