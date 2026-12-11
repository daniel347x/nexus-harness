"""Immutable W2-B P3/P7 acceptance: Rev 2.3 B, DR-20261208-015, and A2.

CLI parsing, sender code, Mail, SQLite, and MailWorker stay real. Local
identity/Workflowy/native read fixtures are the only outside dependencies.
Test-thread deadlines are harness cleanup, not a requested product limit.
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import contextmanager
import inspect
import json
from pathlib import Path
import threading
import time

import pytest

from engine.msg import Mail, MailWorker
from engine.room import Room
from engine.seats import address
from engine.store import Store
from test_w2b_mail_gate_lock_order import (
    CONDUCTOR, INBOX, MANAGER, PROGRAM, SCRIPTS, SOCKET, T0, WORKER,
    calls_in, function_tree, invoke, live, mailbox, require_feature, row,
)


DR = "DR-20261208-015"
SENDER_MANAGER = "cc-77777777-2222-4333-8444-555555555555"
MANAGER_IDENTITY = {"conversation": SENDER_MANAGER, "backend": "claude", "manager": True, "numbers": ["110"],
                    "kind": "manager", "label": "Manager-Session-110", "stamp": "110",
                    "program": None, "socket": None, "fork": False, "reply": "role:primary"}


def option_declared(path, flag):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "add_argument"
               and any(isinstance(a, ast.Constant) and a.value == flag for a in n.args) for n in ast.walk(tree))


@contextmanager
def cli_world(tmp_path, monkeypatch):
    import engine.meta as engine_meta
    import oc_ask
    import oc_claude
    import oc_claude_view
    import oc_managers
    import oc_room
    import oc_steer

    require_feature(Mail, "require_live", "P1/P3/P7 must gate migrated CLI senders with Mail.require_live")
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        # main's record kinds advance the listing counters in one meta transaction; a real store always carries
        # meta.index, so the world builds it before any note writes its canonical meta_records row.
        from engine.meta import index as _meta_index
        _meta_index.ensure(w.store)
        w.seats.hand_over("primary", to=MANAGER, title="Manager-Session-111", now=T0 - 100, tell=False)
        w.seats.hand_over("inbox", to=INBOX, now=T0 - 90, tell=False)
        monkeypatch.setattr(engine_meta, "Meta", lambda *args, **kwargs: w.facts)
        monkeypatch.setattr(oc_ask, "_open_resolver", lambda: (w.seats, w.facts, lambda: None))
        monkeypatch.setattr(oc_steer, "identify", lambda: dict(w.identity))
        monkeypatch.setattr(oc_ask, "asker", lambda: dict(w.identity))
        monkeypatch.setattr(oc_steer, "manager_session_and_source", lambda args: ("110", "local fixture"))

        async def verified(*args, **kwargs):
            return True, "110"

        monkeypatch.setattr(oc_steer, "verify_manager_session", verified)
        async def manager_state(**kwargs):
            caller = kwargs.get("who") or w.identity
            conversations = {
                MANAGER: oc_managers.conversation(
                    MANAGER, "claude", {"numbers": ["111"], "title": "Manager-Session-111"},
                    "idle", False, T0),
            }
            inbox = {"status": "covering", "session": INBOX, "backend": "claude", "title": "Inbox-001",
                     "page": "[ap:W2BI01]", "reason": "Local indexed holder observations"}
            return oc_managers.assemble((111, {"uuid": "local-manager-dock"}), [], conversations,
                                        {"claude": True, "opencode": True, "antigravity": True}, caller, inbox=inbox)

        monkeypatch.setattr(oc_managers, "manager_state", manager_state)
        monkeypatch.setattr(oc_steer, "standing_role",
                            lambda target: address.resolve(w.seats, target, meta=w.facts, index_only=True)
                            if str(target).startswith("role:") else None)
        monkeypatch.setattr(oc_steer, "_seats_resolve_fresh",
                            lambda target, fallback_program=None: address.resolve(
                                w.seats, target, meta=w.facts, index_only=True, fallback_program=fallback_program))
        monkeypatch.setattr(oc_steer, "oc_sessions", lambda: [
            {"id": WORKER, "title": "A local worker", "metadata": {"kind": "worker", "socket": SOCKET}},
            {"id": CONDUCTOR, "title": "A local Conductor", "metadata": {"program": PROGRAM}},
        ])
        w.identity = dict(MANAGER_IDENTITY)
        w.captures, w.edits = [], []

        async def capture(parent, sid, name=None, body=None, **kwargs):
            n = len(w.captures) + 1
            result = {"success": True, "ap_id": f"W2BR{n:02d}",
                      "uuid": f"10000000-0000-4000-8000-{n:012d}",
                      "detail": {"root_node_ids": [f"10000000-0000-4000-8000-{n:012d}"]}}
            w.captures.append((parent, sid, name, body, kwargs, result))
            return json.dumps(result)

        monkeypatch.setattr(oc_steer, "record_steer", capture)
        monkeypatch.setattr(oc_ask, "edit_note", lambda handle, note: w.edits.append((handle, note)))
        monkeypatch.setattr(oc_ask, "append_line", lambda handle, text: w.edits.append((handle, text)))
        monkeypatch.setattr(oc_ask, "manager_dock", lambda *args, **kwargs: ("local-manager-dock", "Manager's Dock"))

        async def record_home(program):
            return "local-working-notes", "Local Working notes"

        async def freeze(*args, **kwargs):
            return None

        monkeypatch.setattr(oc_steer, "program_record_home", record_home)
        monkeypatch.setattr(oc_steer, "freeze_record", freeze)

        class Host:
            health = {"implemented": ["steer"], "send_stamp": True, "send_only_if_idle": True}

            def call(self, operation, **params):
                if operation == "get_context_usage":
                    return {"ok": False, "reason": "No completed model call in this local fixture"}
                if operation in ("recoveries", "escalations"):
                    return []
                if operation == "state":
                    return {"execution_id": params.get("execution_id", WORKER), "owner": "host", "role": "worker",
                            "state": "ready", "generation": 1, "socket": SOCKET, "program": PROGRAM,
                            "primary_turn_open": w.turn_open, "native_session_state": "running" if w.turn_open else "idle",
                            "started_at": T0 - 3 * 3600}
                if operation in ("receipt", "turn_reply"):
                    if not w.native.calls:
                        return None
                    call = w.native.calls[-1]
                    return {"message_uuid": call["message_id"], "status": "acknowledged" if w.turn_open else "completed",
                            "acknowledged": True, "completed": not w.turn_open, "opened_turn": w.opened_turn,
                            "original": call["body"],
                            "results": [] if w.turn_open else [{"result": "The ordinary own-turn answer."}],
                            "text": "" if w.turn_open else "The ordinary own-turn answer."}
                raise AssertionError(f"Unexpected local native read: {operation}")

        w.turn_open, w.opened_turn = True, False
        w.host = Host()
        monkeypatch.setattr(oc_claude, "connect", lambda *args, **kwargs: w.host)
        monkeypatch.setattr(oc_claude_view, "messages", lambda *args, **kwargs: (
            [] if not w.native.calls else [
                {"id": w.native.calls[-1]["message_id"], "type": "user", "text": w.native.calls[-1]["body"]},
                *([] if w.turn_open else [{"id": "local-own-turn-answer", "type": "assistant",
                                          "content": [{"type": "text", "text": "The ordinary own-turn answer."}],
                                          "time": {"created": 2, "completed": 3}}]),
            ]))
        original_init = Mail.__init__

        def initialize(instance, *args, **kwargs):
            kwargs.update(meta=w.facts, door=w.native, clock=w.clock, spawn=lambda *args, **kwargs: None)
            return original_init(instance, *args, **kwargs)

        monkeypatch.setattr(Mail, "__init__", initialize)

        def open_room(cls, path=None):
            return Room.over(Store.reader(path or w.path), meta=w.facts, clock=w.clock)

        monkeypatch.setattr(oc_room.Room, "open", classmethod(open_room))
        # Native sends in a caller are never made into success by the fixture.
        for module, names in ((oc_claude, ("deliver", "follow_up", "steer")),
                              (oc_steer, ("claude_send", "oc_prompt"))):
            for name in names:
                if hasattr(module, name):
                    monkeypatch.setattr(module, name, lambda *args, **kwargs: pytest.fail(
                        "A W2-B caller attempted native input instead of Mail.send"))
        body = tmp_path / "body.txt"
        body.write_text("Use the existing single domain model.", encoding="utf-8")
        w.body = body
        yield w


def steer(w, *flags, target=None):
    import oc_steer
    args = oc_steer.build_parser().parse_args(
        [target or f"session:{WORKER}", "--file", str(w.body), *flags])
    return invoke(lambda: asyncio.run(oc_steer.run(args)))


@pytest.mark.parametrize("flags,expected", [
    (["--asks"], "now"), (["--asks", "--queue"], "idle"), (["--asks", "--when", "idle"], "idle"),
    (["--rules"], "now"),
], ids=["steer now", "queue opt-in", "idle opt-in", "Manager ruling now"])
def test_rev23_b_steer_defaults_now_and_idle_is_explicit(tmp_path, monkeypatch, flags, expected):
    with cli_world(tmp_path, monkeypatch) as w:
        assert steer(w, *flags) == 0
        messages = w.store.read("SELECT * FROM msg_messages WHERE kind IN ('steer','ruling')")
        assert len(messages) == 1
        assert messages[0]["when"] == expected and messages[0]["wake_landed"] == 0
        assert messages[0]["recipient"] == f"session:{WORKER}"
        assert not w.native.calls, "A CLI send commits custody; only MailWorker performs native input"


def test_desk_rules_require_structured_about_and_are_now_with_no_native_send(tmp_path, monkeypatch):
    import oc_steer
    with cli_world(tmp_path, monkeypatch) as w:
        flags = ["--desk", "111", "--rules", "--under", oc_steer.DESK_PERMISSION]
        assert steer(w, *flags) == 2, "P3 must require structured --about for a Desk ruling"
        assert not w.store.read("SELECT * FROM msg_messages")
        assert steer(w, *flags, "--about", DR) == 0
        m = w.store.read("SELECT * FROM msg_messages")[0]
        assert (m["kind"], m["when"], m["about"], m["wake_landed"]) == ("ruling", "now", DR, 0)


def test_dr015_structured_repeat_and_explicit_resend_do_not_scrape_prose(tmp_path, monkeypatch, capsys):
    with cli_world(tmp_path, monkeypatch) as w:
        w.body.write_text(f"A plain steer containing [desk:{DR}] is not a structured ruling.", encoding="utf-8")
        assert steer(w, "--asks") == 0
        assert steer(w, "--asks") == 0
        plain = [dict(r) for r in w.store.read("SELECT * FROM msg_messages ORDER BY id")]
        assert len(plain) == 2 and all(r["about"] is None and r["repeats"] is None for r in plain)
        assert plain[0]["key"] != plain[1]["key"]
        assert steer(w, "--rules", "--about", DR) == 0
        first = dict(w.store.read("SELECT * FROM msg_messages WHERE about=? ORDER BY id", (DR,))[0])
        assert first["state"] == "pending"
        identities = (f"M-{first['id']}", DR, first["key"])
        count = len(plain) + 1
        capsys.readouterr()
        for state in ("pending", "delivering"):
            with w.store.write("msg") as tx:
                tx.execute("UPDATE msg_messages SET state=? WHERE id=?", (state, first["id"]))
            unchanged = row(w.store, first["id"])
            for flags in [("--about", DR)] + [("--resend", identity) for identity in identities]:
                assert steer(w, "--rules", *flags) == 0
                assert f"M-{first['id']}" in capsys.readouterr().out
                assert row(w.store, first["id"]) == unchanged
                assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == count

        for state in ("uncertain", "held"):
            for identity in identities:
                w.mail.settle(first["id"], attempt_id=None, state=state, why="A local unresolved delivery")
                unresolved = row(w.store, first["id"])
                assert steer(w, "--rules", "--about", DR) == 2
                captured = capsys.readouterr()
                refusal = captured.out + captured.err
                assert f"M-{first['id']}" in refusal
                assert "--resend" in refusal or "oc.sh room resolve" in refusal
                assert row(w.store, first["id"]) == unresolved
                assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == count
                event_id = w.store.read("SELECT COALESCE(MAX(id),0) FROM engine_events")[0][0]
                assert steer(w, "--rules", "--resend", identity) == 0
                assert f"M-{first['id']}" in capsys.readouterr().out
                resolved = row(w.store, first["id"])
                assert (resolved["state"], resolved["about"], resolved["recipient"], resolved["key"]) == (
                    "pending", DR, first["recipient"], first["key"])
                assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == count
                events = w.store.read(
                    "SELECT body FROM engine_events WHERE id>? AND kind='mail.resolved' AND subject=? ORDER BY id",
                    (event_id, f"M-{first['id']}"))
                assert events, "An explicit uncertain or held resend must record its resolution"
                resolution = json.loads(events[-1]["body"])
                assert resolution["as_state"] == "send"
                assert resolution["by"] in {first["sender"], "manager", "desk", "dan"}
                assert resolution["why"] and resolution["duplicate_risk"] is True

        w.mail.settle(first["id"], attempt_id=None, state="delivered", delivered_to=WORKER)
        # Resolve DR before any repeat can become its newest same-recipient match.
        for identity in (DR, identities[0], identities[2]):
            assert steer(w, "--rules", "--resend", identity) == 0
            count += 1
            assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == count
            newest = dict(w.store.read("SELECT * FROM msg_messages ORDER BY id DESC LIMIT 1")[0])
            assert (newest["state"], newest["repeats"], newest["about"], newest["recipient"]) == (
                "pending", first["id"], DR, first["recipient"])
            prefix = f"repeat:M-{first['id']}:"
            assert newest["key"].startswith(prefix) and len(newest["key"]) > len(prefix)
            assert row(w.store, first["id"])["state"] == "delivered"
        other = "cc-88888888-2222-4333-8444-555555555555"
        assert steer(w, "--rules", "--about", DR, target=f"session:{other}") == 0
        different = dict(w.store.read("SELECT * FROM msg_messages ORDER BY id DESC LIMIT 1")[0])
        assert different["recipient"] == f"session:{other}" and different["repeats"] is None
        assert not w.native.calls


@pytest.mark.parametrize("sid", ["cc-1234", "agy-1234", "ses_ab", "not-a-session"])
def test_dr015_short_and_malformed_session_ids_are_cli_usage_errors(tmp_path, monkeypatch, sid):
    with cli_world(tmp_path, monkeypatch) as w:
        assert steer(w, "--asks", target=f"session:{sid}") == 2
        assert not w.store.read("SELECT * FROM msg_messages")


def test_note_record_follow_up_and_explicit_delivery_flags_reach_mail(tmp_path, monkeypatch):
    with cli_world(tmp_path, monkeypatch) as w:
        assert steer(w, "--asks", "--record", "--wake-landed", "--no-redirect") == 0
        first = w.store.read("SELECT * FROM msg_messages ORDER BY id")[0]
        assert first["wake_landed"] == 1 and first["no_redirect"] == 1
        assert {r["role"] for r in w.store.read("SELECT * FROM msg_records WHERE message_id=?", (first["id"],))} == {
            "steer_record"}
        assert steer(w, "--note", "--note-id", "w2b-local-note", target=PROGRAM) == 0
        note = w.store.read("SELECT * FROM msg_messages WHERE kind='note'")[0]
        assert note["when"] == "with_next" and note["about"].startswith("note:[ap:")
        ap = note["about"].removeprefix("note:")
        assert w.store.read("SELECT * FROM meta_records WHERE ap=?",
                            (ap,)), "P3 must keep the note's canonical meta_records identity"
        assert steer(w, "--rules", "--follow-up", "[ap:W2BF01]") == 0
        follow = w.store.read("SELECT * FROM msg_messages ORDER BY id DESC LIMIT 1")[0]
        assert (follow["authority"], follow["resume_grant"], follow["follow_up_ap"]) == (
            "dan", "dan_follow_up", "[ap:W2BF01]")


@pytest.mark.parametrize("role", ["primary", "inbox"])
@pytest.mark.parametrize("voice,kind", [("--asks", "steer"), ("--rules", "ruling")])
def test_a2_real_run_manager_uses_mail_and_never_native_sends(tmp_path, monkeypatch, role, voice, kind):
    import oc_steer
    with cli_world(tmp_path, monkeypatch) as w:
        args = oc_steer.build_parser().parse_args(["--manager", role, voice, "--file", str(w.body)])
        # A2's named boundary is called directly, not replaced by a fake.
        assert invoke(lambda: asyncio.run(oc_steer.run_manager(
            args, w.body.read_text(), role, who=w.identity))) == 0
        m = w.store.read("SELECT * FROM msg_messages")[0]
        assert (m["kind"], m["when"], m["wake_landed"]) == (kind, "now", 0)
        assert m["recipient"] in (
            "manager", f"role:{role}", f"session:{MANAGER if role == 'primary' else INBOX}")
        assert not w.native.calls
        with w.store.write("msg") as tx:
            tx.execute("UPDATE msg_counters SET value=0,text_value='pre_cutover' WHERE key='cutover_state'")
        assert invoke(lambda: asyncio.run(oc_steer.run_manager(
            args, "A second call before cutover", role, who=w.identity))) == 75
        assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == 1


def _ask_in_thread(w, monkeypatch, *, idle=False, record=False):
    import oc_ask
    assert option_declared(oc_ask.__file__, "--wait"), "P7 must expose the Mail-backed ask --wait entry point"
    sent, done = threading.Event(), threading.Event()
    result, errors = [], []
    original = Mail.send

    def enqueue(instance, **kwargs):
        value = original(instance, **kwargs)
        if kwargs.get("kind") == "ask":
            sent.set()
        return value

    monkeypatch.setattr(Mail, "send", enqueue)
    args = [f"session:{WORKER}", "--file", str(w.body), "--wait", "--max", "20"]
    if idle:
        args += ["--when", "idle"]
    if not record:
        args += ["--no-record"]

    def run():
        try:
            result.append(invoke(lambda: oc_ask.main(args)))
        except BaseException as error:
            errors.append(error)
        finally:
            done.set()

    thread = threading.Thread(target=run, name="W2-B ask CLI", daemon=True)
    thread.start()
    assert sent.wait(5) or done.is_set(), "The local ask CLI did not enqueue its question"
    assert not errors, errors
    assert sent.is_set(), f"P7 did not route ask onto Mail.send: {result}"
    return thread, done, result, errors


@pytest.mark.exclusive
def test_rev23_b_busy_multi_hour_ask_completes_on_explicit_mail_answer_without_turn_end(
    tmp_path, monkeypatch, capsys
):
    with cli_world(tmp_path, monkeypatch) as w:
        thread, done, result, errors = _ask_in_thread(w, monkeypatch)
        question = dict(w.store.read("SELECT * FROM msg_messages WHERE kind='ask'")[0])
        assert question["when"] == "now"
        worker = MailWorker(w.store, "claude", mail=w.mail, door=w.native, clock=w.clock)
        worker.run_once()
        native = next(c for c in w.native.calls if c["mail_meta"]["mail_id"] == question["id"])
        assert f"M-{question['id']}" in native["body"]
        assert f"oc.sh room answer M-{question['id']} --file F" in native["body"]
        answer = w.mail.answer(question["id"], body="The explicit mid-turn answer.",
                               sender=f"session:{WORKER}", sender_session=WORKER,
                               authority="worker", sender_actor="worker", sender_class="worker",
                               author_kind="agent_steer", key="w2b-explicit-answer")
        assert done.wait(5), "A committed explicit answer must complete the local waiter without ending the own turn"
        thread.join()
        assert result == [0] and not errors and w.turn_open is True
        assert row(w.store, question["id"])["answered_by"] == answer["id"]
        assert "The explicit mid-turn answer." in capsys.readouterr().out
        w.turn_open = False
        assert row(w.store, question["id"])["answered_by"] == answer["id"]


@pytest.mark.exclusive
def test_rev23_b_idle_opened_ask_completes_on_ordinary_reply_first_settlement_wins(tmp_path, monkeypatch, capsys):
    with cli_world(tmp_path, monkeypatch) as w:
        w.turn_open, w.opened_turn, w.facts.worker_phase = False, True, "done"
        thread, done, result, errors = _ask_in_thread(w, monkeypatch, idle=True)
        question = dict(w.store.read("SELECT * FROM msg_messages WHERE kind='ask'")[0])
        assert question["when"] == "idle"
        MailWorker(w.store, "claude", mail=w.mail, door=w.native, clock=w.clock).run_once()
        # No test call to room answer or Mail.answer supplies the ordinary reply.
        assert done.wait(5), "P7 must collect the native own-turn boundary without an explicit room answer"
        thread.join()
        assert result == [0] and not errors
        first = row(w.store, question["id"])
        assert first["answered_by"] is not None and first["answered_at"] is not None
        assert "The ordinary own-turn answer." in capsys.readouterr().out
        w.mail.answer(question["id"], body="A later explicit answer cannot replace the first.",
                      sender=f"session:{WORKER}", authority="worker", sender_actor="worker",
                      sender_class="worker", author_kind="agent_steer", key="w2b-late-answer")
        assert row(w.store, question["id"])["answered_by"] == first["answered_by"]


def test_ask_record_roles_are_sqlite_backed_and_legacy_ask_ledger_is_gone(tmp_path, monkeypatch):
    import oc_ask
    with cli_world(tmp_path, monkeypatch) as w:
        assert not hasattr(oc_ask, "ledger_save") and not hasattr(oc_ask, "ask_dir"), (
            "P7 must retire state/asks JSON ledger writers"
        )
        observed = set()
        for identity in (dict(MANAGER_IDENTITY),
                         {"kind": "worker", "label": "Worker on another socket", "conversation": MANAGER,
                          "backend": "claude", "socket": "[ap:W2BA01]", "program": "[ap:W2BP02]",
                          "reply": "socket:[ap:W2BA01]", "fork": False}):
            w.identity = identity
            code = invoke(lambda: oc_ask.main(
                [f"socket:{SOCKET}", "--file", str(w.body), "--wait", "--max", "0"]))
            assert code in (0, 2), "A committed ask may be answered or still waiting, never a legacy busy refusal"
            observed.update(r["role"] for r in w.store.read("SELECT * FROM msg_records"))
        assert {"qa", "qa_pointer", "asker_pointer"} <= observed
        assert not list((tmp_path / "asks").glob("*.json"))


def test_a2_no_native_manager_bypass_and_retired_queue_owners_are_deleted():
    import oc_steer
    body = function_tree(oc_steer.__file__, "run_manager")
    forbidden = {"oc_claude.deliver", "oc_agy.deliver", "door.send", "claude_queue", "agy_queue"}
    found = [c for c in calls_in(body) if c in forbidden or c.endswith((".door.send", ".claude_queue", ".agy_queue"))]
    assert not found, f"A2 forbids native sends in run_manager: {found}"
    for name in ("claude_queue", "agy_queue", "dispatch_hook", "resolve_conductor"):
        assert not hasattr(oc_steer, name), f"P3 must delete the retired sender owner {name}"
