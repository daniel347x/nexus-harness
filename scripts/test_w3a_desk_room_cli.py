"""Immutable W3-A P3/P4/P5 acceptance, QRST2K rev 2 section 9.1.

Seven named tests exercise the real coordinators and command entries.
The last is PASS-BEFORE: it freezes the existing Desk JSON and text
contracts even when a source row already carries a decision id.
The other six are expected red on the unchanged W2-A joined base.
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import contextmanager
from copy import deepcopy
import inspect
import json

import pytest

from engine.desk import Desk
from engine.meta import Meta
from engine.msg import Mail, MailWorker
from engine.room import Room
from engine.seats import Seats
from engine.store import FILE_NAME, Store, StoreError
from test_engine_docket import (
    CARD_UUID, CORE, ENVELOPE_KEYS, PROGRAM, ROOT_UUID, RUNTIMES, SCRIPTS, T0,
    _assert_envelope, _card_bytes, _debt, _decision, _iso, _messages, _require_dk,
    _row, _rule, _ruling_payload, _session_id, _snapshot, _world,
)


def _invoke(call):
    try:
        return call()
    except SystemExit as error:
        return error.code


def _room(world, *, writable=False):
    """A real connection factory, with only external Meta source feeds supplied."""
    store = Store.open(world.path) if writable else Store.reader(world.path)
    seats = Seats(store, door=world.native)
    meta = Meta(store, seats, feeds=world.feeds, clock=world.clock, snapshot=lambda: (None, []))
    return Room.over(store, seats=seats, meta=meta, door=world.native, clock=world.clock)


@contextmanager
def _reading_room(world):
    room = _room(world)
    try:
        yield room
    finally:
        room.store.close()


def test_desk_ruling_populates_decision_id_and_card_answer_atomic_tx(tmp_path, monkeypatch):
    assert "docket" in inspect.signature(Desk.create_run).parameters, (
        "Missing W3-A Desk.create_run docket wiring")
    assert "docket" in inspect.signature(Desk.commit_ruling).parameters
    _require_dk()
    with _world(tmp_path, monkeypatch) as w:
        card = _rule(w, "to-dan")
        source = _row(w.store, "desk_rulings", "ruling_id=?", (card["id"],))
        decision = source["decision_id"]
        assert decision is not None and _decision(w, decision)["decider"] == "dan"
        item = _row(w.store, "desk_run_items", "ruling_id=?", (card["id"],))
        assert item["decision_id"] == decision
        assert w.docket.by_ruling(card["id"])["id"] == decision
        tables = ("dk_decisions", "dk_counters", "desk_rulings", "desk_ruling_fates",
                  "desk_counters", "desk_seq_log", "msg_messages", "engine_events")

        # F9 is injected after each possible durable half. Both orderings must roll back.
        for failure in ("after fate", "after message"):
            before = _snapshot(w.store, tables)
            seen = []
            actual_fate, actual_send = w.desk.record_fate, w.mail.send

            def fate(*args, **kwargs):
                tx = kwargs.get("tx")
                assert tx is not None and tx.modules == frozenset(("dk", "desk", "msg"))
                result = actual_fate(*args, **kwargs)
                assert tx.execute("SELECT state FROM desk_rulings WHERE ruling_id=?", (card["id"],)).fetchone()[0] == (
                    "answered")
                with Store.reader(w.path) as reader:
                    assert _row(reader, "desk_rulings", "ruling_id=?", (card["id"],))["state"] == "active"
                    assert reader.read("SELECT * FROM desk_ruling_fates WHERE ruling_id=?", (card["id"],)) == []
                seen.append("fate")
                if failure == "after fate":
                    raise StoreError("An injected failure after the card fate")
                return result

            def send(**kwargs):
                tx = kwargs.get("tx")
                assert tx is not None and tx.modules == frozenset(("dk", "desk", "msg"))
                result = actual_send(**kwargs)
                with Store.reader(w.path) as reader:
                    assert not reader.read("SELECT id FROM msg_messages WHERE id=?", (result["id"],))
                    assert _row(reader, "dk_decisions", "id=?", (decision,))["version"] == source_version
                seen.append("message")
                if failure == "after message":
                    raise StoreError("An injected failure after the answer message")
                return result

            source_version = _decision(w, decision)["version"]
            with monkeypatch.context() as patch:
                patch.setattr(w.desk, "record_fate", fate)
                patch.setattr(w.mail, "send", send)
                with pytest.raises(StoreError, match="An injected failure"):
                    w.docket.answer(decision, authority="dan", body="The card is answered atomically.",
                                    card_ruling_id=card["id"], actor_ref="A fixture terminal")
            assert failure.removeprefix("after ") in seen
            assert _snapshot(w.store, tables) == before
            assert w.desk.open_cards()[0]["id"] == card["id"]

        before_seq = w.desk.seq_witness(0)[1]
        before_log = [tuple(row) for row in w.store.read("SELECT * FROM desk_seq_log ORDER BY seq")]
        answer = w.docket.answer(decision, authority="dan", body="The accepted card answer.",
                                 card_ruling_id=card["id"], actor_ref="A fixture terminal",
                                 by_turn="A fixture Dan turn")
        hot = _row(w.store, "desk_rulings", "ruling_id=?", (card["id"],))
        assert hot["state"] == "answered" and hot["updated_seq"] > before_seq
        assert w.desk.open_cards() == []
        fates = w.desk.fates_for(card["id"])
        assert len(fates) == 1 and (fates[0]["command"], fates[0]["new_state"], fates[0]["actor_kind"]) == (
            "close", "answered", "dan")
        assert fates[0]["by_turn"] == "A fixture Dan turn"
        message = _row(w.store, "msg_messages", "id=?", (answer["message"]["id"],))
        assert (message["about"], message["about_rev"], message["authority"]) == (decision, 1, "dan")
        assert _decision(w, decision)["version"] > source_version
        assert [tuple(row) for row in w.store.read("SELECT * FROM desk_seq_log ORDER BY seq")][:len(before_log)] == (
            before_log)
        witness = w.desk.seq_witness(hot["updated_seq"])
        assert witness[2] == witness[3] and witness[2] is not None

        manager_card = _rule(w, "to-manager")
        manager_decision = _row(w.store, "desk_rulings", "ruling_id=?", (manager_card["id"],))["decision_id"]
        assert _decision(w, manager_decision)["decider"] == "primary"
        wipe = _rule(w, "to-dan")
        wipe_decision = _row(w.store, "desk_rulings", "ruling_id=?", (wipe["id"],))["decision_id"]
        called = []
        real_hook = w.docket.on_desk_fate

        def hook(tx, decision_id, **kwargs):
            assert tx.modules == frozenset(("dk", "desk", "msg"))
            called.append((decision_id, kwargs["command"]))
            return real_hook(tx, decision_id, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(w.docket, "on_desk_fate", hook)
            with w.store.write(("dk", "desk", "msg")) as tx:
                w.desk.record_fate(wipe["id"], "wipe", actor_kind="dan", tx=tx,
                                   docket=w.docket, mail=w.mail)
            assert _decision(w, wipe_decision)["closing"] == "wiped"
            ruling = _rule(w, decision=w.open("A direct fate decision")["id"])
            direct = _row(w.store, "desk_rulings", "ruling_id=?", (ruling["id"],))["decision_id"]
            with w.store.write(("dk", "desk", "msg")) as tx:
                w.desk.record_fate(ruling["id"], "confirm", actor_kind="dan", tx=tx,
                                   docket=w.docket, mail=w.mail)
            assert w.docket.effective(direct)["authority"] == "dan"
            w.docket.applied(direct, rev=1, caller_session=w.sid)
            with w.store.write(("dk", "desk", "msg")) as tx:
                w.desk.record_fate(ruling["id"], "overrule", actor_kind="dan", tx=tx,
                                   docket=w.docket, mail=w.mail)
            assert _decision(w, direct)["state"] == "open"
            assert _decision(w, direct)["applied_rev"] is None
        assert {command for _, command in called} == {"wipe", "confirm", "overrule"}


def test_inbox_agent_and_batch_open_and_forward_decision_id(tmp_path, monkeypatch):
    import oc_inbox_agent as inbox
    from engine.seats import batch, queue

    # Check the architectural boundary independently of whether Docket is present yet.
    for path in (SCRIPTS / "engine" / "seats").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert not any(alias.name == "engine.dk" or alias.name.startswith("engine.dk.")
                               for alias in node.names), path
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert not (module == "engine.dk" or module.startswith("engine.dk.") or
                            (node.level and (module == "dk" or module.startswith("dk."))) or
                            (module == "engine" and any(alias.name == "dk" for alias in node.names))), path
    with _world(tmp_path, monkeypatch, docket=False) as w:
        monkeypatch.setattr(inbox, "seats", lambda: w.seats)
        state_dir = tmp_path / "inbox-state"
        n = inbox.admit(session=_session_id("claude", 700), sender="A fixture Conductor",
                        sender_kind="conductor", program=PROGRAM, reply=f"program:{PROGRAM}", sid=w.sid,
                        verb="asks", under=None, text="Which decision should this program apply?",
                        kinds=("question",), now=T0, state_dir=state_dir)
        admitted = queue.read(w.store, "inbox")["items"][str(n)]
        decision = admitted.get("decision_id")
        assert isinstance(decision, str) and decision.startswith("D-"), (
            "Missing W3-A typed question admission decision_id wiring")
        w.attach_docket()
        first = w.docket.get(decision)
        assert first["asker"] == f"program:{PROGRAM}" and first["program"] == PROGRAM
        assert {"kind": "inbox", "ref": f"📥{n}"} in json.loads(first["refs_json"])
        inbox.arrived(n, now=T0, state_dir=state_dir)
        inbox.hold(n, "Keep one decision for this question.", now=T0 + 1, state_dir=state_dir, wake=False)
        held = queue.read(w.store, "inbox")["items"][str(n)]
        assert held["decision_id"] == decision
        before = w.store.read("SELECT id FROM dk_decisions ORDER BY seq")
        inbox.hold(n, "Restating the same question.", now=T0 + 2, state_dir=state_dir, wake=False)
        assert w.store.read("SELECT id FROM dk_decisions ORDER BY seq") == before
        offered = batch._as_offered(w.seats, held)
        assert offered is not None and offered["decision_id"] == decision

        ordinary = inbox.admit(session=_session_id("claude", 700), sender="A fixture worker",
                               sender_kind="worker", program=PROGRAM, reply=f"program:{PROGRAM}", sid=w.sid,
                               verb="writes", under=None, text="An untyped item later needs a decision.",
                               now=T0 + 3, state_dir=state_dir)
        inbox.arrived(ordinary, now=T0 + 3, state_dir=state_dir)
        inbox.hold(ordinary, "This item needs a decision.", now=T0 + 4, state_dir=state_dir, wake=False)
        other = queue.read(w.store, "inbox")["items"][str(ordinary)]
        assert other["decision_id"] != decision and other["decision_id"].startswith("D-")
        inbox.hold(ordinary, "The same held item.", now=T0 + 5, state_dir=state_dir, wake=False)
        assert queue.read(w.store, "inbox")["items"][str(ordinary)]["decision_id"] == other["decision_id"]
        assert batch._as_offered(w.seats, other)["decision_id"] == other["decision_id"]
        assert len(w.store.read("SELECT id FROM dk_decisions")) == 2


@pytest.mark.exclusive
def test_keeper_runs_docket_step_and_wires_instruction_valid(tmp_path, monkeypatch, capsys):
    from engine.keeper import Keeper
    import oc_mail_worker

    with _world(tmp_path, monkeypatch, docket=False) as w:
        world = {
            "meta": {"feeds": w.feeds, "snapshot": lambda: (None, [])},
            "ready": lambda: None, "gone": lambda session: False,
            "seats": {"holder_live": lambda session: True,
                      "recover": {"alive": lambda session: (True, "Alive in the acceptance source", None),
                                  "wall": lambda *args: None}},
        }
        keeper = Keeper(w.store, w.seats, boot_at=None, world=world, clock=w.clock)
        assert hasattr(keeper, "docket"), "Missing W3-A Keeper self.docket composition"
        dk = _require_dk()
        assert isinstance(keeper.docket, dk.Docket) and isinstance(keeper.mail, Mail)
        assert not hasattr(keeper, "desk"), "W3-A does not introduce Keeper.desk"
        assert keeper.docket.store is keeper.store and keeper.docket.mail is keeper.mail
        assert keeper.mail.instruction_valid.__self__ is keeper.docket
        assert keeper.mail.instruction_valid.__func__ is keeper.docket.instruction_valid.__func__
        order = []
        mail_step, docket_step = keeper.mail.step, keeper.docket.step

        def mail(*args, **kwargs):
            order.append("mail")
            return mail_step(*args, **kwargs)

        def docket(*args, **kwargs):
            order.append("docket")
            before = w.records.reads
            result = docket_step(*args, **kwargs)
            assert w.records.reads == before
            return result

        with monkeypatch.context() as patch:
            patch.setattr(keeper.mail, "step", mail)
            patch.setattr(keeper.docket, "step", docket)
            report = keeper.run_pass(T0)
        assert order == ["mail", "docket"], order
        assert not report["errors"].get("mail") and not report["errors"].get("docket"), report
        assert "docket" in report["steps"] and not w.native.calls and not w.wf.calls

        # Start at the detached production entry, rather than proving only an injected Mail instance.
        seen = []
        real_run = MailWorker.run_once

        def run_once(worker, *args, **kwargs):
            assert worker.mail.instruction_valid is not None
            assert isinstance(worker.mail.instruction_valid.__self__, dk.Docket)
            assert worker.mail.instruction_valid.__self__.store is worker.store
            # No queued native work: this still executes the real worker's bounded pass.
            seen.append(worker.runtime)
            return real_run(worker, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(MailWorker, "run_once", run_once)
            patch.setattr(oc_mail_worker.engine_meta, "Meta",
                          lambda store, *args, **kwargs: Meta(store, feeds=w.feeds, clock=w.clock,
                                                            snapshot=lambda: (None, [])))
            for runtime in RUNTIMES:
                assert oc_mail_worker.main(["--runtime", runtime, "--json"]) == 0
                assert json.loads(capsys.readouterr().out)["runtime"] == runtime
        assert seen == list(RUNTIMES)


def test_room_decisions_decision_cards_and_program_parity(tmp_path, monkeypatch, capsys):
    assert callable(getattr(Room, "decisions", None)), "Missing W3-A Room.decisions query"
    assert callable(getattr(Room, "decision", None)) and callable(getattr(Room, "cards", None))
    _require_dk()
    import oc_desk

    with _world(tmp_path, monkeypatch, halted=True) as w:
        bound_cards = [_rule(w, outcome) for outcome in ("to-dan", "to-manager")]
        historical = _rule(w, "settled", wired=False)
        for number in range(25):
            w.open(f"A paginated question {number}", decider="dan" if number % 2 else "primary")
        debt = _debt(w)
        cfg = {"engine_store_path": str(w.path), "state_dir": str(tmp_path / "desk"),
               "nexus_data": str(tmp_path / "no-nexus")}
        assert oc_desk.cmd_cards(oc_desk.build_parser().parse_args(["cards", "--open", "--json"]), cfg,
                                 desk=w.desk) == 0
        desk_cards = json.loads(capsys.readouterr().out)
        with _reading_room(w) as room:
            assert room.store.read_only
            changes = room.store.db.total_changes
            first = _assert_envelope(room.decisions())
            assert first["error"] is None and len(first["items"]) == 20 and first["has_more"]
            assert first["next_cursor"] is not None
            all_rows, page = list(first["items"]), first
            while page["has_more"]:
                page = _assert_envelope(room.decisions(cursor=page["next_cursor"]))
                all_rows.extend(page["items"])
            assert len({row["id"] for row in all_rows}) == len(all_rows)
            assert len(all_rows) == w.store.read("SELECT count(*) FROM dk_decisions")[0][0]
            open_rows = room.decisions(open_only=True, program=PROGRAM, decider="dan", limit=100)["items"]
            assert open_rows and all(row["program"] == PROGRAM and row["decider"] == "dan" and row["state"] == "open"
                                     for row in open_rows)
            assert room.decisions(program="[ap:ABSENT]")["items"] == []
            owing = room.decisions(owing_resume=True)["items"]
            assert [row["id"] for row in owing] == [debt]
            assert owing[0]["resume_owed"] and owing[0]["resume_paid_at"] is None
            for card in bound_cards:
                decision = _row(w.store, "desk_rulings", "ruling_id=?", (card["id"],))["decision_id"]
                by_id = _assert_envelope(room.decision(decision.lower()))
                by_ruling = _assert_envelope(room.decision(card["id"]))
                assert by_id["data"] == by_ruling["data"]
                assert by_id["data"]["decision"]["id"] == decision and by_id["data"]["card_open"] is True
            old = room.decision(historical["id"])["data"]
            assert old["decision"] is None and old["card_open"] is False
            cards = _assert_envelope(room.cards(program=PROGRAM))
            assert len(cards["items"]) == len(desk_cards)
            assert [{key: value for key, value in row.items() if key not in ("decision_id", "decider")}
                    for row in cards["items"]] == desk_cards
            assert all(row["decision_id"] and row["decider"] in ("dan", "primary") for row in cards["items"])
            card_page = room.cards(program=PROGRAM, limit=1)
            assert card_page["has_more"] and len(card_page["items"]) == 1
            card_tail = room.cards(program=PROGRAM, limit=1, cursor=card_page["next_cursor"])
            assert not card_tail["has_more"] and card_page["items"] + card_tail["items"] == cards["items"]
            program = _assert_envelope(room.program(PROGRAM))["data"]
            assert program["open_decisions"] == w.store.read(
                "SELECT count(*) FROM dk_decisions WHERE program=? AND state='open'", (PROGRAM,))[0][0]
            assert program["resume_owed"] == [debt]
            w.cards.resume(PROGRAM, at=T0 + 1, halted_only=False)
            w.clock.now = T0 + 2
            w.docket.step()
            assert room.decisions(owing_resume=True)["items"] == []
            assert room.program(PROGRAM)["data"]["resume_owed"] == []
            assert room.store.db.total_changes == changes == 0
        with Store.open(tmp_path / "No Docket schema" / FILE_NAME) as missing:
            before = _snapshot(missing, ("engine_schema",))
            room = Room.over(missing, meta=w.meta, seats=w.seats, clock=w.clock)
            unknown = _assert_envelope(room.decisions())
            assert unknown["error"]["code"] == "unknown_coverage"
            assert _snapshot(missing, before) == before
            assert not missing.read("SELECT 1 FROM sqlite_master WHERE name='dk_decisions'")


def test_oc_engage_reads_room_decisions_ahead_of_card_prose(tmp_path, monkeypatch):
    import oc_engage as engage
    import oc_view_research
    import oc_claude_view
    from test_oc_engage import IDLE, Rooms, look as fixture_look, session, window

    assert "decisions" in inspect.signature(engage.owed_question).parameters, (
        "Missing W3-A oc_engage Room.decisions wiring ahead of card prose")
    _require_dk()
    with _world(tmp_path, monkeypatch, halted=True) as w:
        decision = w.open("A formal question", decider="dan")["id"]
        parts = {key: w.cards.load(PROGRAM, strict=True).get(key) for key in ("purpose", "result", "owed")}
        look = fixture_look(
            handle=PROGRAM, ap=PROGRAM, uuid=ROOT_UUID, title="Acceptance program",
            rows=deepcopy(w.records.roots[PROGRAM]["registry"]),
            card={"parts": parts, "source": "workflowy", "error": None},
        )
        monkeypatch.setattr(oc_view_research, "company_facing", lambda *args: False)
        monkeypatch.setattr(oc_claude_view, "host_record", lambda sid: dict(IDLE))
        win = window(session(w.sid, f"{PROGRAM}-004 · Acceptance program", program=PROGRAM), status={w.sid: "idle"})
        room = _room(w)
        win.room["room"] = room
        calls = []
        query = Room.decisions

        def decisions(instance, **kwargs):
            calls.append(dict(kwargs))
            return query(instance, **kwargs)

        monkeypatch.setattr(Room, "decisions", decisions)
        monkeypatch.setattr(Room, "open", classmethod(lambda cls, *args, **kwargs: _room(w)))
        rows = room.decisions(program=PROGRAM, open_only=True)["items"]
        question = engage.owed_question(parts, decisions=rows)
        assert decision in question and "decider dan" in question
        assert "deliberately stale" not in question
        view = room.program(PROGRAM, sessions=True)
        try:
            card = engage.build_card(deepcopy(look), win, rooms=Rooms(), questions=lambda root: [], view=view)
            assert card["state"]["word"] == "waiting"
            assert decision in card["state"]["question"] and "decider dan" in card["state"]["question"]
            assert "deliberately stale" not in card["state"]["question"]
            assert any(call.get("program") == PROGRAM and call.get("open_only") is True for call in calls)
            assert set(card) == {
                "handle", "uuid", "title", "kind", "root", "sealed", "conductor", "workers", "workers_more",
                "workers_unknown", "card", "job", "company_facing", "state", "asked", "asked_error", "moves",
            }
            assert len(card["moves"]) == 9 and any(decision in line for line in engage.card_lines(card))
            w.docket.close(decision, closing="moot", by="manager")
            fallback = engage.build_card(deepcopy(look), win, rooms=Rooms(), questions=lambda root: [], view=view)
            assert "deliberately stale prose question" in fallback["state"]["question"].lower()
            assert engage.owed_question(parts, decisions=[]) == "A deliberately stale prose question."
            # Unknown coverage is not an empty formal docket and must not silently fall back to prose.
            with Store.open(tmp_path / "Unread Docket" / FILE_NAME) as missing:
                unread = Room.over(missing, meta=w.meta, seats=w.seats, clock=w.clock)
                with monkeypatch.context() as patch:
                    patch.setattr(Room, "open", classmethod(lambda cls, *args, **kwargs: unread))
                    win.room["room"] = unread
                    unknown = engage.build_card(deepcopy(look), win, rooms=Rooms(),
                                                questions=lambda root: [], view=view)
                assert "unknown_coverage" in json.dumps(unknown), unknown
        finally:
            room.store.close()


def test_cli_decide_applied_exit_5_prints_effective_rev(tmp_path, monkeypatch, capsys):
    import oc_room

    assert "decide" in oc_room.parser().format_help(), "Missing W3-A room decide subparser"
    _require_dk()
    with _world(tmp_path, monkeypatch) as w:
        opened = []

        def open_room(cls, *args, **kwargs):
            opened.append("reader")
            return _room(w)

        def commands(cls, *args, **kwargs):
            opened.append("commands")
            return _room(w, writable=True)

        monkeypatch.setattr(Room, "open", classmethod(open_room))
        monkeypatch.setattr(Room, "open_commands", classmethod(commands))

        def cli(argv, expected=0, *, as_json=True):
            code = _invoke(lambda: oc_room.main([*argv, *(["--json"] if as_json else [])]))
            captured = capsys.readouterr()
            assert code == expected, (argv, code, captured.out, captured.err)
            if as_json:
                return _assert_envelope(json.loads(captured.out))
            return captured.out + captured.err

        answer_file = tmp_path / "answer.txt"
        answer_file.write_text("Use the recorded current state.", encoding="utf-8")
        why_file = tmp_path / "why.txt"
        why_file.write_text("This other question is moot.", encoding="utf-8")
        cli(["decide", "open", "--asker", f"program:{PROGRAM}", "--decider", "dan", "--program", PROGRAM,
             "--key", "A CLI question", "--ref", "ap=[ap:W3AREF]"])
        decision = _row(w.store, "dk_decisions", "key=?", ("A CLI question",))["id"]
        cli(["decide", "answer", decision, "--authority", "manager", "--file", str(answer_file)])
        cli(["decide", "answer", decision, "--authority", "dan", "--when", "idle", "--file", str(answer_file)])
        assert w.docket.effective(decision)["about_rev"] == 2
        before = _snapshot(w.store, ("dk_decisions", "engine_events"))
        cards_before = _card_bytes(w)
        text = cli(["decide", "applied", decision, "--rev", "1", "--session", w.sid], 5, as_json=False)
        assert "effective revision: 2" in text
        text = cli(["decide", "applied", decision, "--rev", "2", "--session", _session_id("claude", 99)],
                   5, as_json=False)
        assert "effective revision: 2" in text
        assert _snapshot(w.store, before) == before and _card_bytes(w) == cards_before
        # A silent records source still uses indexed tenures; remove that fallback too.
        with w.store.write("seats") as tx:
            tx.execute("DELETE FROM seats_tenures WHERE scope=?", (f"program:{PROGRAM}",))
        w.records.down = True
        unknown = cli(["decide", "applied", decision, "--rev", "2", "--session", w.sid], 5)
        assert unknown["error"]["code"] in ("unknown_authority", "unknown_coverage")
        assert _snapshot(w.store, before) == before and _card_bytes(w) == cards_before
        w.records.down = False
        cli(["decide", "open", "--asker", f"program:{PROGRAM}", "--decider", "primary",
             "--program", PROGRAM, "--key", "A second CLI question"])
        other = _row(w.store, "dk_decisions", "key=?", ("A second CLI question",))["id"]
        cli(["decide", "close", other, "--closing", "moot", "--why-file", str(why_file)])
        assert _decision(w, other)["closing"] == "moot"
        cli(["decide", "backfill", "--dry-run"])
        cli(["decide", "backfill", "--apply"])
        assert opened and set(opened) == {"commands"}
        for argv in (["decisions", "--open", "--program", PROGRAM, "--decider", "dan"],
                     ["decision", decision], ["cards", "--program", PROGRAM]):
            cli(argv)
            assert opened[-1] == "reader"
        # Additive exit mapping: preserve every existing branch while adding the three W3-A reasons.
        for code in ("stale_holder", "superseded_rev", "unknown_authority", "unknown_coverage"):
            assert oc_room.exit_code({"ok": False, "error": {"code": code}, "data": {}}) == 5
        for unreachable in (True, False):
            answer = {"ok": False, "error": {"code": "copy_unavailable"},
                      "data": {"backend_unreachable": unreachable}}
            assert oc_room.exit_code(answer) == (5 if unreachable else 1)
        assert oc_room.exit_code({"ok": False, "error": {"code": "invalid_argument"}, "data": {}}) == 2
        assert oc_room.exit_code({"ok": False, "error": {"code": "conflict"}, "data": {}}, verb="decide") == 1
        assert oc_room.exit_code({"ok": True, "error": None, "data": {}}) == 0
        cli(["decide", "applied", decision, "--rev", "not a revision", "--session", w.sid], 2)


def _compat_ruling(world, ruling):
    """A literal pre-W3-A projection, independent of Desk's current hydrator."""
    source = _row(world.store, "desk_rulings", "ruling_id=?", (ruling["id"],))
    item = _row(world.store, "desk_run_items", "ruling_id=?", (ruling["id"],))
    payload = _ruling_payload(item["item_ref"], source["outcome"])
    delivered = source["outcome"] in ("settled", "going-ahead", "decided", "returned", "to-manager")
    return {
        "id": source["ruling_id"], "state": "active", "outcome": source["outcome"], "level": 5,
        "title": payload["title"], "question": payload["question"], "ruling": payload["ruling"],
        "recommend": payload["recommend"], "waiting": payload["waiting"], "gate1": payload["gate1"],
        "grill": payload["grill"], "see_also": [],
        "item": payload["item"],
        "written": {"by": "A fixture Desk author", "desk": "Desk-001", "run": source["run_id"], "at": _iso(T0)},
        "bar": [1, 2], "bar_met": True, "undoable": True, "show_dan": False,
        "notes": [], "rests_on": [],
        "fate": {"answered_by": None, "confirmed_by": None, "overruled_by": None, "wiped": None, "note": None},
        "sent": {"at": _iso(T0), "to": f"program:{PROGRAM}" if delivered else None,
                 "label": "Desk-001" if delivered else None, "via": "desk-voice",
                 "state": "pending" if delivered else "none"},
    }


def test_desk_history_and_cards_json_compat_preserved(tmp_path, monkeypatch, capsys):
    """PASS-BEFORE, including a populated decision column without importing an absent Docket."""
    import oc_desk
    from memory import desk_records

    # These real holder controls also execute the source fixtures before the new Docket exists.
    for runtime in RUNTIMES:
        with _world(tmp_path / f"Holder control {runtime}", monkeypatch,
                    runtime=runtime, halted=True, docket=False) as w:
            assert w.holds(f"program:{PROGRAM}", session=w.sid, fresh=True)["ok"] is True, runtime
            # Exercise the established card and async lock interfaces while Docket is still absent.
            import oc_seal
            w.wait("D-1")
            w.cards.typed_wait(PROGRAM, decision="D-1", ref="[ap:W3AREF]", since=T0 - 50, by=w.sid,
                               ended={"at": T0, "why": "applied", "ref": PROGRAM})

            async def card_control():
                async with oc_seal.program_lock(CORE):
                    assert not w.store.db.in_transaction
                return await w.cards.sync(w.wf, PROGRAM, source="sync")

            synced = asyncio.run(card_control())
            assert synced["waits"][0]["ended"]["why"] == "applied"
            assert w.cards.load(PROGRAM, strict=True)["result"]["state"] == "halted"
            resumed = w.cards.resume(PROGRAM, at=T0 + 1, halted_only=False)
            assert (resumed["resumed_how"], resumed["resumed_at"]) == ("accepted", T0 + 1)
    with _world(tmp_path / "Desk compatibility", monkeypatch, docket=False) as w:
        new = _rule(w, "to-dan", decision="D-77", wired=False)
        old = _rule(w, "to-dan", wired=False)
        settled = _rule(w, "settled", wired=False)
        assert _row(w.store, "desk_rulings", "ruling_id=?", (new["id"],))["decision_id"] == "D-77"
        assert _row(w.store, "desk_rulings", "ruling_id=?", (old["id"],))["decision_id"] is None
        assert _row(w.store, "desk_rulings", "ruling_id=?", (settled["id"],))["decision_id"] is None
        cfg = {"engine_store_path": str(w.path), "state_dir": str(tmp_path / "desk-state"),
               "nexus_data": str(tmp_path / "no-nexus")}
        expected = [_compat_ruling(w, ruling) for ruling in (new, old, settled)]
        before = _snapshot(w.store, ("desk_rulings", "desk_ruling_fates", "desk_seq_log", "desk_counters"))
        history_args = oc_desk.build_parser().parse_args(["history", "--since", "all", "--json"])
        assert oc_desk.cmd_history(history_args, cfg, desk=w.desk) == 0
        history = json.loads(capsys.readouterr().out)
        assert history == {
            "schemaVersion": 1, "since": "all", "count": 3,
            "rulings": sorted(expected, key=lambda ruling: ruling["id"], reverse=True), "unreadable": [],
        }
        assert set(history) == {"schemaVersion", "since", "count", "rulings", "unreadable"}
        args = oc_desk.build_parser().parse_args(["cards", "--open", "--json"])
        assert oc_desk.cmd_cards(args, cfg, desk=w.desk) == 0
        cards = json.loads(capsys.readouterr().out)
        assert cards == expected[:2]
        assert all("decision_id" not in ruling and "updated_seq" not in ruling for ruling in history["rulings"])
        args = oc_desk.build_parser().parse_args(["cards", "--open"])
        assert oc_desk.cmd_cards(args, cfg, desk=w.desk) == 0
        assert capsys.readouterr().out == "\n\n".join(desk_records.card_text(ruling) for ruling in expected[:2]) + "\n"
        assert _snapshot(w.store, before) == before
