"""Immutable W2-C P3/P4 acceptance, contract 8VYPIQ rev 2 section 9.1.

The Door, Keeper, Desk, ReturnLanes and inbox accessor are real. Only native
adapters and Workflowy replies are doubled. Historical files are fixture data;
their continued readability does not make them live delivery authorities.
"""
from __future__ import annotations

import ast
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path
import time
import uuid

import pytest

from engine.door import Door, Native
from engine.keeper import Keeper
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.msg import Mail
from engine.seats import Seats, address, load
from engine.seats import queue
from engine.store import FILE_NAME
from test_w2c_store_retirement import (
    PROGRAM, RETIRED, SESSIONS, T0, legacy_schema, private_store, rows, seed_delivery, tables,
)


SCRIPTS = Path(__file__).resolve().parent


class NativeAdapter:
    """An exact-id native receipt provider underneath the real engine Door."""
    def __init__(self, runtime):
        self.runtime = self.backend = runtime
        self.once_per_id = runtime == "opencode"
        self.calls, self.looks, self.receipts = [], [], {}

    def mint(self):
        return "msg_" + uuid.uuid4().hex if self.runtime == "opencode" else str(uuid.uuid4())

    def send(self, session, message, *, message_id, stamp=None, when="now", **kwargs):
        self.calls.append(dict(session=session, message=message, message_id=message_id, when=when, stamp=stamp))
        native = Native("delivered", "An exact offline receipt", message, consumed_state="consumed")
        self.receipts[(session, message_id)] = native
        return native

    def look(self, session, message_id):
        self.looks.append((session, message_id))
        return self.receipts.get((session, message_id))

    def send_prepared(self, session, body, *, message_id, when, stamp=None, mail_meta=None, resume=False):
        return self.send(session, body, message_id=message_id, when=when, stamp=stamp)


def real_door(store):
    adapters = {runtime: NativeAdapter(runtime) for runtime in SESSIONS}
    return Door(store, adapters), adapters


def real_keeper(store, seats):
    """Only external source feeds and readiness are injected into the Keeper."""
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(),
             "journal": MemoryJournal(), "records": MemoryRecords()}
    return Keeper(store, seats, boot_at=None, clock=lambda: T0, world={
        "ready": lambda: None, "gone": lambda session: False,
        "meta": {"feeds": feeds, "snapshot": lambda: (None, [])},
        "seats": {"holder_live": lambda session: True,
                  "recover": {"alive": lambda session: (True, "An offline live session", None),
                              "wall": lambda *args: None}},
    })


def desk_cli_bytes(desk, capsys):
    import oc_desk
    history_args = oc_desk.build_parser().parse_args(["history", "--since", "0", "--json"])
    assert oc_desk.cmd_history(history_args, {}, desk=desk) == 0
    history = capsys.readouterr().out
    cards_args = oc_desk.build_parser().parse_args(["cards", "--open", "--json"])
    assert oc_desk.cmd_cards(cards_args, {}, desk=desk) == 0
    cards = capsys.readouterr().out
    assert json.loads(history)["schemaVersion"] == 1
    return history, cards


class NoteWorkflowy:
    """Workflowy transport only, including note capture readback and freezing."""
    def __init__(self):
        self.calls = []
        self.title = self.body = None
        self.node_uuid = "cccccccc-2222-4333-8444-555555555555"
        self.ap = "[ap:W2CNOTE]"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call(self, family, verb, params, **kwargs):
        self.calls.append((family, verb, params))
        if (family, verb) == ("glimpse", "run"):
            children = [{"depth": 0, "uuid": params["root_handle"], "name": "A record home"}]
            if self.title:
                children.append({"depth": 1, "uuid": self.node_uuid, "name": f"{self.ap} {self.title}"})
            return json.dumps({"rows": children})
        if (family, verb) == ("anchor", "point.capture"):
            self.title, self.body = params["name"], params["content"]
            return json.dumps({"success": True, "detail": {"root_node_ids": [self.node_uuid], "ap_id": self.ap}})
        if (family, verb) == ("node", "freeze.status"):
            return json.dumps({"success": True, "detail": {"frozen_roots": [{"contested": False}]}})
        pytest.fail(f"An unexpected Workflowy transport request reached the fixture: {family} {verb}")

    async def read_note(self, handle):
        assert handle in (self.node_uuid, self.ap)
        return f"{self.ap} {self.title}", self.body


class InboxWorkflowy:
    def __init__(self):
        self.calls, self.refuse = [], False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call(self, family, verb, params, **kwargs):
        self.calls.append((family, verb, params))
        if self.refuse:
            return json.dumps({"success": False, "error": "An explicit offline publication refusal"})
        if (family, verb) == ("anchor", "point.capture"):
            return json.dumps({"success": True, "ap_id": "[ap:W2CDAY]"})
        assert (family, verb) == ("node", "edit")
        return json.dumps({"success": True})


@contextmanager
def inbox_world(tmp_path, monkeypatch, name="inbox"):
    import oc_inbox_agent as inbox
    with private_store(tmp_path, monkeypatch, name) as store:
        state_dir = tmp_path / f"{name}-history"
        monkeypatch.setattr(inbox, "STATE_DIR", state_dir)
        # Exercise the real cached Seats accessor against the very same file.
        seats = inbox.seats()
        assert seats.store.path == store.path
        mail = Mail(store, seats, clock=lambda: T0)
        yield inbox, store, seats, mail, state_dir


def seed_inbox_history(store, mail):
    message = mail.send(
        key="inbox-digest-return", kind="steer", sender="manager",
        recipient=f"session:{SESSIONS['claude']}", body="A returned live Mail message.",
        authority="manager", sender_actor="manager", sender_class="standing_role",
        author_kind="agent_steer", program=PROGRAM,
    )
    mail.settle(message["id"], attempt_id=None, state="returned")
    store.event("sb", "seat.failed", at=T0, program=PROGRAM, session=SESSIONS["claude"],
                subject="a failed seat", summary="A named engine failure in the live journal.")
    item = queue.admit(store, "inbox", {
        "state": "held", "text": "One open item in SQLite.", "sender": "A local Conductor",
        "reply_address": f"session:{SESSIONS['claude']}", "program": PROGRAM,
    }, now=T0)
    return message, item


def test_seats_address_deliver_deleted_and_door_guard_restored(tmp_path, monkeypatch):
    import engine.seats as seats_module
    import engine.store as store_module

    assert not hasattr(Seats, "deliver"), "W2-C P3 must delete the transitional Seats.deliver seam"
    assert not hasattr(Seats, "prune_deliveries_step")
    assert not hasattr(address, "deliver") and not hasattr(address, "elsewhere")
    assert not hasattr(Door, "settle")
    # W6-Engine-Typed P1 restores what W2-C removed for the caller's read-only guard: OnceCancelled on the store,
    # Door._allowed and the guard parameter on the one retained keyed send; the delivery seam stays gone.
    assert hasattr(store_module, "OnceCancelled") and issubclass(store_module.OnceCancelled, store_module.OnceRefused)
    assert "guard" in inspect.signature(Door.send).parameters
    assert callable(getattr(Door, "_allowed", None))
    for module in (address, seats_module):
        assert not hasattr(module, "OnceCancelled"), module.__name__
    assert "attach" not in inspect.signature(Door).parameters
    for name in ("SCHEMA", "SCHEMA_NAME", "ensure", "_record", "_outcome"):
        assert not hasattr(address, name), f"P3 must retire address.{name}"
    with private_store(tmp_path, monkeypatch) as store:
        door, adapters = real_door(store)
        assert not hasattr(door, "attach")
        for invalid in ("non-sb:1", "desk:delivery", "", None, 17):
            with pytest.raises(ValueError):
                door.send(SESSIONS["claude"], "Use Mail for inter-agent messages.", key=invalid, label="Switchboard")
        assert not store.read("SELECT * FROM engine_once")
        assert not any(adapter.calls for adapter in adapters.values())
        for name in ("send_prepared", "look", "mint_id", "once_per_id", "close_session",
                     "retire_session", "hold_session", "release_session_hold"):
            assert callable(getattr(door, name, None)), f"The retained Door transport {name} must survive"


def test_actions_wake_sb_retained_and_keeper_settle_narrowed(tmp_path, monkeypatch):
    from engine.switchboard import actions, return_actions

    with private_store(tmp_path, monkeypatch) as store:
        door, adapters = real_door(store)
        seats = Seats(store, load(), door=door)
        keeper = real_keeper(store, seats)
        wake = actions.intend(store, "wake", event=None, rule="w2c-retained-wake", program=PROGRAM,
                              target=f"session:{SESSIONS['claude']}", now=T0)
        result = actions.wake(store, door, wake, SESSIONS["claude"],
                              "A retained non-message Switchboard wake.", now=T0)
        assert result["state"] == "done" and len(adapters["claude"].calls) == 1
        assert store.read("SELECT outcome FROM engine_once WHERE key=?", (wake["key"],))[0][0] == "delivered"
        start = actions.intend(store, "start_seat", event=None, rule="w2c-pending-start",
                               target="[ap:W2CS01]", program=PROGRAM, now=T0)
        owned = actions.intend(store, "route_return", event=None, rule="return_route:1",
                               target="[ap:W2CS01]", program=PROGRAM, now=T0,
                               evidence={"spawn": {"pid": 4242, "start": 100}})
        return_actions.intend_once(store, start)
        return_actions.intend_once(store, owned)
        with store.once("a pending legacy message") as act:
            act.intend({"session": SESSIONS["claude"], "message_id": "an unknown exact old id"},
                       owner_module="msg", intent_kind="send", target_key="a pending legacy message")
        with store.write("engine") as tx:
            tx.execute("UPDATE engine_once SET intent_at=? WHERE outcome IS NULL", (T0 - 100,))
        keeper.switchboard.world.update(alive=lambda witness: True, sessions_on=lambda socket: [])
        settled = []
        original = keeper.switchboard.settle

        def observe(key):
            settled.append(key)
            return original(key)

        monkeypatch.setattr(keeper.switchboard, "settle", observe)
        if hasattr(door, "settle"):
            monkeypatch.setattr(door, "settle", lambda *args, **kwargs: pytest.fail(
                "W2-C P3 must never call the retired Door.settle message branch"
            ))
        for value, text in ((0, "pre_cutover"), (1, "live")):
            with store.write("msg") as tx:
                tx.execute("UPDATE msg_counters SET value=?,text_value=? WHERE key='cutover_state'", (value, text))
            said = keeper._settle(T0)
            assert any("a pending legacy message" in line and "unexpected non-sb pending intent" in line
                       for line in said)
        assert start["key"] in settled and owned["key"] in settled
        assert rows(store, "SELECT state FROM sb_actions WHERE id=?", (owned["id"],))[0]["state"] == "intended"
        assert {
            row.key for row in store.intents_pending()
        } == {owned["key"], "a pending legacy message"}
        assert len(adapters["claude"].calls) == 1


def test_keeper_housekeeping_and_desk_return_lanes_survive_table_drops(tmp_path, monkeypatch, capsys):
    from engine.desk import Desk
    from engine.desk import schema as desk_schema
    from engine.room import Room
    from engine.switchboard import return_lanes

    with private_store(tmp_path, monkeypatch) as store:
        legacy_schema(store)
        old = seed_delivery(store, "read-after-drop", state="pending")
        door, adapters = real_door(store)
        seats = Seats(store, load(), door=door)
        keeper = real_keeper(store, seats)
        desk_schema.ensure(store)
        drop = store.drop_retired_tables
        drop(sorted(RETIRED), schema_names=["seats.deliveries", "sb.digest"])
        assert not (RETIRED & tables(store))
        assert not hasattr(keeper, "_prune_deliveries_step")
        assert all(slot.name != "seats:deliveries" for slot in keeper._hk_slots)
        queries = []
        store.db.set_trace_callback(queries.append)
        try:
            for number in range(len(keeper._hk_slots)):
                result = keeper._housekeeping(T0 + number)
                assert "OperationalError" not in str(result)
                if isinstance(result, dict):
                    assert not result.get("errors"), result
            desk = Desk(store, mail=keeper.mail)
            assert desk.ruling_by_id(old.ruling)["id"] == old.ruling
            history, cards = desk_cli_bytes(desk, capsys)
            assert json.loads(history)["count"] == 1 and json.loads(cards) == []
            keeper.switchboard.returns.status(PROGRAM)
            client = NoteWorkflowy()
            monkeypatch.setattr(return_lanes, "NOTE_CLIENT", lambda: client)
            monkeypatch.setattr(return_lanes, "RECORD_HOME", lambda program: (PROGRAM, "A local record home"))
            with store.write("msg") as tx:
                tx.execute("UPDATE msg_counters SET value=1,text_value='live' WHERE key='cutover_state'")
            request = {
                "schema_version": 1, "program": PROGRAM, "id": "a-post-drop-note", "kind": "record",
                "sender": {"label": "A local Conductor", "session": SESSIONS["claude"]},
                "text": "Keep this exact attributed note after retiring the digest table.",
            }
            keeper.switchboard.returns.note(request, by="terminal")
            keeper.switchboard.returns.status(PROGRAM)
            pending = Room.over(store, meta=keeper.meta, seats=seats, clock=lambda: T0).mail_pending(program=PROGRAM)
            notes = [row for row in pending["items"] if row["kind"] == "note"]
            assert len(notes) == 1 and notes[0]["when"] == "with_next"
        finally:
            store.db.set_trace_callback(None)
        sql_reads = [sql.lower() for sql in queries if sql.lstrip().upper().startswith(("SELECT", "WITH"))]
        assert not any(table in sql for sql in sql_reads for table in RETIRED), sql_reads
        assert not (SCRIPTS / "engine" / "desk" / "migrate.py").exists()
        assert not any(adapter.calls for adapter in adapters.values())


def test_inbox_agent_log_event_stops_writes_and_digest_uses_engine(tmp_path, monkeypatch):
    import oc_common

    with inbox_world(tmp_path, monkeypatch) as (inbox, store, seats, mail, state_dir):
        inbox.log_event("in", state_dir=state_dir, now=T0, n=1, text="A new arrival is not a JSONL append.")
        assert not (state_dir / "log.jsonl").exists(), "W2-C P4 must stop the inbox JSONL writer"
        assert not (state_dir / "state.json").exists() and not (state_dir / "tmp").exists()
        message, item = seed_inbox_history(store, mail)
        day = datetime.fromtimestamp(T0, timezone.utc).strftime("%Y-%m-%d")
        events = inbox.read_log(state_dir=state_dir, since=T0 - 1)
        digest = inbox.render_digest(day, events, state_dir=state_dir, open_now=1)
        assert FILE_NAME in digest and str(store.path) in digest
        assert "engine_events" in digest and "msg_messages" in digest
        assert "A named engine failure" in digest
        assert f"M-{message['id']}" in digest and "returned" in digest.lower()
        assert "mail.sent" in digest and "Open items now: 1" in digest
        assert "log.jsonl" not in digest
        seats.hand_over("inbox", to=SESSIONS["claude"], page="[ap:W2CINB]",
                        tell=False, now=T0 - 100)
        client = InboxWorkflowy()
        monkeypatch.setattr(oc_common, "Workflowy", lambda: client)
        assert inbox.publish(day=day, state_dir=state_dir) == "[ap:W2CDAY]"
        assert inbox.publish(day=day, state_dir=state_dir) == "[ap:W2CDAY]"
        assert [(family, verb) for family, verb, params in client.calls] == [
            ("anchor", "point.capture"), ("node", "edit"),
        ]
        for family, verb, params in client.calls:
            body = params.get("content", params.get("note"))
            assert FILE_NAME in body and "engine_events" in body and "msg_messages" in body
            assert "full history stays in log.jsonl" not in body
        client.refuse = True
        with pytest.raises(RuntimeError) as error:
            inbox.publish(day=day, state_dir=state_dir)
        assert FILE_NAME in str(error.value) and "log.jsonl stays the record" not in str(error.value)
        assert not (state_dir / "log.jsonl").exists()
        assert not (state_dir / "state.json").exists() and not (state_dir / "tmp").exists()
        assert queue.read(store, "inbox")["items"][str(item)]["state"] == "held"


def test_inbox_agent_read_log_preserves_pre_cutover_jsonl_readonly(tmp_path, monkeypatch):
    with inbox_world(tmp_path, monkeypatch, "readonly-history") as (inbox, store, seats, mail, state_dir):
        state_dir.mkdir()
        historical = [
            {"at": T0 - 100, "event": "batched", "batch": "B0141", "items": [141],
             "to": SESSIONS["claude"], "text": "An exact historical batch body."},
            {"at": T0 - 90, "event": "answered", "batch": "B0141", "text": "An exact historical answer."},
        ]
        path = state_dir / "log.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in historical), encoding="utf-8")
        before = path.read_bytes(), path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest()
        message, item = seed_inbox_history(store, mail)
        events = inbox.read_log(state_dir=state_dir, since=T0 - 200)
        assert any(row.get("text") == historical[0]["text"] for row in events)
        assert any(row.get("event") == "mail.sent" for row in events)
        assert [row["at"] for row in events] == sorted(row["at"] for row in events)
        batch = inbox.render_batch("B0141", state_dir=state_dir)
        assert historical[0]["text"] in batch and historical[1]["text"] in batch
        inbox.log_event("in", state_dir=state_dir, now=T0 + 1, n=item, text="A new live inbox operation.")
        assert (path.read_bytes(), path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest()) == before, (
            "Read-only lookback must remain byte-identical even after new inbox traffic"
        )
        # W2-B P5's real reply table is the live batch authority. Its answer is
        # intentionally absent from both the batch JSON and the historical log.
        assert "seats_batch_replies" in tables(store), "The joined W2-B P5 reply boundary is required"
        answer = mail.send(
            key="a-live-batch-answer", kind="relay", sender="manager",
            recipient=f"session:{SESSIONS['claude']}", body="The live answer exists only in Mail.",
            authority="manager", sender_actor="manager", sender_class="standing_role", author_kind="agent_steer",
        )
        with queue.edit(store, "inbox") as state:
            state["batches"]["B0142"] = dict(id="B0142", items=[item], state="replied",
                                             created_at=T0, text="A live batch question.", replied_at=T0 + 1)
        with store.write("seats") as tx:
            tx.execute("INSERT INTO seats_batch_replies(batch_id,item_id,reply_state,message_id,answer_kind,settled_at)"
                       " VALUES (?,?,?,?,?,?)", ("B0142", item, "answered_enqueued", answer["id"], "writes", T0 + 1))
        assert answer["body"] in inbox.render_batch("B0142", state_dir=state_dir)
        missing = state_dir / "absent"
        inbox.read_log(state_dir=missing)
        inbox.render_batch("B0999", state_dir=missing)
        assert not missing.exists(), "A missing historical log must not be recreated by a read"
        assert (path.read_bytes(), path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest()) == before
