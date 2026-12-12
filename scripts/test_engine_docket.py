"""Immutable W3-A acceptance, QRST2K rev 2 sections 5–9.1 and 14.

These nine named tests own P1/P2 acceptance, including fault rows F1–F8
and F10–F12. The companion file owns the real Desk coordinator and F9.
Imports of the not-yet-built Docket occur inside tests, never at collection.
Missing production features are ordinary assertion failures, not skips.

Every database is an ext4 file opened by Store. The only doubles are
external source observations, the Workflowy transport, the prepared native
endpoint, and explicitly labelled fault injection. No production module,
decision computation, holder rule, or mailbox state machine is replaced.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import fcntl
import importlib
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid

import pytest

from engine.desk import Desk
from engine.door import Native
from engine.meta import Meta, rules
from engine.meta.feeds import (
    HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords,
)
from engine.msg import Mail, MailWorker
from engine.room import Room
from engine.seats import Seats, load as load_roles
from engine.store import FILE_NAME, Store, StoreError, WriteRefused
import engine.store as store_module
import program_cards as pc


SCRIPTS = Path(__file__).resolve().parent
PROGRAM, CORE = "[ap:W3APRG]", "W3APRG"
ROOT_UUID = "31000000-0000-4000-8000-000000000001"
CARD_UUID = "31000000-0000-4000-8000-000000000002"
T0 = datetime(2026, 12, 10, 12, tzinfo=timezone.utc).timestamp()
RUNTIMES = ("claude", "opencode", "antigravity")
ENVELOPE_KEYS = {
    "ok", "as_of", "coverage", "stale", "data", "items",
    "has_more", "next_cursor", "error",
}


def _require_dk():
    """Report an absent unit at execution time without masking unrelated import defects."""
    try:
        return importlib.import_module("engine.dk")
    except ModuleNotFoundError as error:
        if error.name != "engine.dk":
            raise
    pytest.fail("Missing W3-A production package: engine.dk", pytrace=False)


def _session_id(runtime, number):
    if runtime == "opencode":
        return f"ses_w3aacceptance{number:012d}"
    prefix = "cc" if runtime == "claude" else "agy"
    return f"{prefix}-31000000-0000-4000-8000-{number:012d}"


def _iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class _Clock:
    def __init__(self, now=T0):
        self.now = float(now)

    def __call__(self):
        return self.now


class _PreparedEndpoint:
    """Only native admission is inert; MailWorker still owns custody and its write mark."""
    def __init__(self, store):
        self.store, self.calls, self.receipts = store, [], {}
        self.attach = None

    def mint_id(self, session):
        return "msg_" + uuid.uuid4().hex if session.startswith("ses_") else str(uuid.uuid4())

    def once_per_id(self, session):
        return session.startswith("ses_")

    def send_prepared(self, session, body, *, message_id, when, stamp=None, mail_meta=None, resume=False):
        assert not self.store.db.in_transaction, "Native input must follow the SQLite commit"
        with Store.reader(self.store.path) as reader:
            attempts = reader.read(
                "SELECT write_started_at FROM msg_attempts WHERE native_message_id=?", (message_id,))
            assert len(attempts) == 1 and attempts[0][0] is not None
        self.calls.append(dict(session=session, body=body, message_id=message_id, when=when,
                               stamp=stamp, mail_meta=mail_meta, resume=resume))
        result = Native("delivered", "An exact acceptance receipt", body, consumed_state="consumed")
        self.receipts[message_id] = result
        return result

    def look(self, session, message_id):
        return self.receipts.get(message_id)

    def send(self, *args, **kwargs):
        pytest.fail("An acceptance path bypassed MailWorker with a native send")


class _LocalRecords(MemoryRecords):
    """Workflowy observations in memory; card reads use the real private ProgramCards files."""
    def __init__(self, cards):
        super().__init__()
        self.local_cards = cards
        self.down = False

    def card(self, handle):
        self.card_reads += 1
        return self.local_cards.load(handle)

    def root(self, handle):
        if self.down:
            raise OSError("The acceptance Workflowy source is unreadable")
        return super().root(handle)


class _Workflowy:
    """A read-only transport for real ProgramCards.sync; it never implements card policy."""
    def __init__(self, world):
        self.world, self.calls = world, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    def _card(self):
        raw = self.world.cards.load(PROGRAM, strict=True)
        if raw is None:
            return None
        return {
            "id": CARD_UUID, "parent_id": ROOT_UUID,
            "name": "📇 Card · Acceptance program #prog-card",
            "note": pc.render_note({key: raw.get(key) for key in pc.PARTS}),
            "modifiedAt": raw.get("workflowy_modified", T0 - 100),
        }

    async def read_note(self, handle):
        self.calls.append(("read", handle))
        if handle in (PROGRAM, CORE, ROOT_UUID):
            root = self.world.records.roots[PROGRAM]
            return root["name"], root["note"]
        card = self._card()
        assert card is not None and handle == CARD_UUID
        return card["name"], card["note"]

    async def call(self, family, verb, params):
        self.calls.append((family, verb, deepcopy(params)))
        assert (family, verb) == ("node", "scry"), "Card sync is read-only"
        root = self.world.records.roots[PROGRAM]
        card = self._card()
        return json.dumps({
            "success": True, "root": {"id": ROOT_UUID, "name": root["name"], "note": root["note"]},
            "children": [] if card is None else [card], "export_root_children_status": "complete",
        })


class _World:
    """Real Store, Desk, Mail, Seats, Meta, Room and ProgramCards with private source feeds."""
    def __init__(self, path, monkeypatch, *, runtime="claude", kind="full", halted=False, docket=True):
        self.path = path / "store" / FILE_NAME
        monkeypatch.setenv("OC_ENGINE_DIR", str(self.path.parent))
        monkeypatch.setenv("OC_ENGINE_SENDS", "off")
        self.clock, self.runtime, self.kind = _Clock(), runtime, kind
        self.store = Store.open(self.path)
        self.cards = pc.ProgramCards(path / "cards", path / "card-locks", clock=self.clock)
        self.records = _LocalRecords(self.cards)
        self.neon_source = MemoryAntigravity()
        self.feeds = {
            "claude": MemoryClaude(), "opencode": MemoryOpenCode(),
            "antigravity": HostAntigravity(self.neon_source),
            "journal": MemoryJournal(), "records": self.records,
        }
        self.native = _PreparedEndpoint(self.store)
        self.seats = Seats(self.store, load_roles(), door=self.native)
        self.meta = Meta(self.store, self.seats, feeds=self.feeds, clock=self.clock,
                         snapshot=lambda: (None, []))
        self.desk = Desk(self.store)
        with self.store.write("desk") as tx:
            tx.execute("UPDATE desk_counters SET value=1,text_value='live' WHERE key='cutover_state'")
        Mail.ensure(self.store)
        from fixtures.w1_fixtures import mark_cutovers
        mark_cutovers(self.store)   # this train's prog + mark cutovers read as migrated on a world's fresh store
        # W2-B adds this producer gate. Do not invent its table on the W2-A base.
        if self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_counters'"):
            with self.store.write("msg") as tx:
                tx.execute("UPDATE msg_counters SET value=1,text_value='live' WHERE key='cutover_state'")
        self.mail = Mail(self.store, self.seats, meta=self.meta, door=self.native, clock=self.clock,
                         spawn=lambda *args, **kwargs: None)
        self.desk.mail = self.mail
        self.records.roots[PROGRAM] = {
            "id": ROOT_UUID, "name": f"{PROGRAM} Acceptance program #prog-root",
            "note": self._root_note(kind, halted), "registry": [], "children": [],
        }
        self._save_card("halted" if halted else "running", at=T0 - 100)
        self.tenure, self.sid, self.run_n, self.hold_calls = 0, None, 0, []
        self.bind(4)
        self.wf = _Workflowy(self)
        import oc_seal
        import oc_common
        monkeypatch.setattr(oc_seal, "client", lambda: self.wf)
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *args, **kwargs: self.wf)
        self.docket = None
        if docket:
            self.attach_docket()

    @staticmethod
    def _root_note(kind, halted):
        if kind == "quick":
            return ("```yaml\npolicy:\n  profile: quick\nquick_state:\n"
                    f"  state: {'halted' if halted else 'running'}\n"
                    '  question: "The acceptance question"\n'
                    f'  updated: "{_iso(T0 - 100)}"\n```\n')
        return "```yaml\npolicy:\n  profile: minimal\n```\n"

    def _save_card(self, state, *, at=None):
        prior = self.cards.load(PROGRAM, strict=True) or {}
        parts = pc.replace_parts(dict.fromkeys(pc.PARTS), by="A fixture author", at=T0 - 200,
                                 purpose="Keep decisions recoverable from current state.")
        parts = pc.replace_parts(parts, by="A fixture Conductor", at=at if at is not None else self.clock(),
                                 result="The acceptance program is waiting.", state=state,
                                 owed=["Dan: A deliberately stale prose question."])
        raw = {
            **prior, "schemaVersion": 1, "core": CORE, "root": PROGRAM, "card": CARD_UUID,
            "title": "Acceptance program", "kind": self.kind, **parts,
            "workflowy_modified": T0 - 100, "written_at": self.clock(), "source": "write",
            "resumed_at": prior.get("resumed_at"), "resumed_how": prior.get("resumed_how"),
        }
        self.cards._save(raw)

    def bind(self, number):
        self.tenure, self.sid = number, _session_id(self.runtime, number)
        root = self.records.roots[PROGRAM]
        for old in root["registry"]:
            old["state"] = "stopped"
        backend = "claude" if self.runtime == "claude" else "antigravity"
        row = {"number": number, "state": "running"}
        if self.runtime == "opencode":
            row["opencode_session_id"] = self.sid
        else:
            row["execution"] = {"backend": backend, "id": self.sid}
        root["registry"].append(row)
        # W4-A: seats_tenures is the one tenure authority a joined Room.holds reads; the world's registry row lands there.
        from fixtures.w1_fixtures import put_tenures
        from engine.seats import tenures as seated
        seated.ensure(self.store)
        with self.store.write("seats") as tx:
            tx.execute("DELETE FROM seats_tenures WHERE scope=?", (f"program:{PROGRAM}",))
            put_tenures(tx, PROGRAM, root["registry"], now=T0)
        title = f"{PROGRAM}-{number:03d} · Acceptance program"
        if self.runtime == "claude":
            self.feeds["claude"].put({
                "id": self.sid, "title": title, "program": PROGRAM, "role": "seat",
                "state": "ready", "busy": False, "archived": False, "created": T0 - 300,
                "labels": {"kind": "conductor", "program": PROGRAM, "title": title},
            })
        elif self.runtime == "opencode":
            self.feeds["opencode"].write({
                "id": self.sid, "title": title,
                "metadata": {"program": PROGRAM, "kind": "conductor"},
                "time": {"created": (T0 - 300) * 1000, "updated": self.clock() * 1000},
            })
            self.feeds["opencode"].phases[self.sid] = ("done", None)
        else:
            self.neon_source.put(
                self.sid, title=title, program=PROGRAM, role="conductor", state="ready", phase="done",
                owner="host", occupied=True, ready=True, archived=False, created=T0 - 300,
                labels={"kind": "conductor", "program": PROGRAM, "title": title},
            )
        self.refresh()

    def refresh(self):
        self.feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": ROOT_UUID,
                                      "parent": None, "ancestors": [ROOT_UUID]})
        result = self.meta.step(self.clock())
        assert result["errors"] == [], result

    def holds(self, scope, **kwargs):
        assert not self.store.db.in_transaction, "The holder read precedes the application transaction"
        self.hold_calls.append((scope, dict(kwargs)))
        return Room.over(self.store, meta=self.meta, seats=self.seats, clock=self.clock).holds(
            scope, **kwargs)["data"]

    def attach_docket(self):
        dk = _require_dk()
        assert hasattr(dk, "Docket"), "W3-A P2 must export Docket"
        dk.Docket.ensure(self.store)
        self.docket = dk.Docket(self.store, mail=self.mail, desk=self.desk, meta=self.meta,
                                seats=self.seats, cards=self.cards, clock=self.clock, holds_fn=self.holds)
        self.mail.instruction_valid = self.docket.instruction_valid
        return self.docket

    def open(self, key="An acceptance decision", *, decider="desk"):
        return self.docket.open(asker=f"program:{PROGRAM}", decider=decider, program=PROGRAM,
                                key=key, now=self.clock())

    def wait(self, decision, *, another=False):
        legacy = None if another else rules.wait_key(CORE, "card", "next", None)
        self.cards.typed_wait(PROGRAM, decision=decision, ref="[ap:W3AREF]", since=T0 - 50,
                              by=self.sid, from_key=legacy)
        self.refresh()

    def pause(self):
        """Dan's pause through the typed authority the migrated store reads, never the retired root-note block."""
        from engine.prog import ProgRecords
        owner = ProgRecords(self.store, clock=self.clock)
        owner.mark_engine_typed_migrated(at=self.clock())
        owner.set_pause(PROGRAM, by="Dan", via="app:desktop", paused_at=self.clock(),
                        why="Acceptance pause race")
        self.refresh()

    def close(self):
        self.store.close()


@contextmanager
def _world(tmp_path, monkeypatch, **kwargs):
    world = _World(tmp_path, monkeypatch, **kwargs)
    try:
        yield world
    finally:
        world.close()


def _row(store, table, where, args=()):
    rows = store.read(f"SELECT * FROM {table} WHERE {where}", args)
    assert len(rows) == 1, (table, where, len(rows))
    return dict(rows[0])


def _decision(world, decision):
    return _row(world.store, "dk_decisions", "id=?", (decision,))


def _messages(world, decision=None):
    return [dict(row) for row in world.store.read(
        "SELECT * FROM msg_messages" + (" WHERE about=?" if decision else "") + " ORDER BY id",
        (decision,) if decision else ())]


def _snapshot(store, tables):
    return {table: [tuple(row) for row in store.read(f"SELECT * FROM {table} ORDER BY rowid")] for table in tables}


def _card_bytes(world):
    return {path.name: path.read_bytes() for path in world.cards.folder.glob("*.json")}


def _header(decision, revision, authority, body):
    return (
        f"Decision {decision} · revision {revision} · from {authority}. Act on it only if "
        f"`oc.sh room decision {decision}` shows revision {revision} as effective; a later revision replaces it. "
        f"After acting, run `oc.sh room decide applied {decision} --rev {revision}`.\n\n{body}"
    )


def _send(world, key, **changes):
    fields = dict(key=key, kind="ask", when="now", sender="manager", recipient=f"program:{PROGRAM}",
                  program=PROGRAM, body="A typed acceptance question.", authority="manager",
                  sender_actor="manager", sender_class="standing_role", author_kind="manager_coordination")
    fields.update(changes)
    return world.mail.send(**fields)


def _ruling_payload(ref, outcome):
    return {
        "outcome": outcome, "title": "One recoverable decision", "question": "Which state is authoritative?",
        "ruling": "Use one schema and one API.", "recommend": "Use the current state.",
        "waiting": {"what": "A decision", "critical": False},
        "gate1": {"hard_to_reverse": False, "surprising_without_context": False,
                  "real_tradeoff": False, "why": "A reversible acceptance fixture."},
        "bar": [1, 2], "bar_met": True, "undoable": True, "show_dan": False,
        "notes": [], "rests_on": [], "grill": {"used": False, "rounds": 0}, "see_also": [],
        "written": {"by": "A fixture Desk author"},
        "item": {"ref": ref, "inbox_n": 1, "program": PROGRAM, "from": "A fixture Conductor"},
    }


def _rule(world, outcome="settled", *, decision=None, wired=True):
    """Drive Desk's locked coordinator directly, including the W2-B Mail seam when wired."""
    world.run_n += 1
    run, ref = f"DK-20261210-{world.run_n:06d}", f"B{world.run_n:04d}.1"
    item = {"ref": ref, "inbox_n": 1, "program": PROGRAM, "sender": "A fixture Conductor",
            "reply_address": f"program:{PROGRAM}", "reply": f"program:{PROGRAM}", "accepted": True,
            "text": "Which state is authoritative?", "decision_id": decision}
    world.desk.create_run(
        run, "Desk-001", f"B{world.run_n:04d}", [item], state="running",
        desk_session="cc-31000000-0000-4000-8000-000000000777",
        now_ms=round(world.clock() * 1000), **({"docket": world.docket} if wired else {}),
    )
    delivery = None
    if outcome in ("settled", "going-ahead", "decided", "returned", "to-manager"):
        delivery = {
            "target_address": "role:primary" if outcome == "to-manager" else f"program:{PROGRAM}",
            "fallback_program": PROGRAM, "voice_label": "Desk-001", "route_kind": "direct_steer",
            "message_text": "A complete Desk instruction.",
        }
    result = world.desk.commit_ruling(
        run, ref, _ruling_payload(ref, outcome), delivery=delivery, now_ms=round(world.clock() * 1000),
        **({"docket": world.docket, "mail": world.mail} if wired else {}),
    )
    assert result[2] is True
    return result[0]


def _debt(world, key="An unpaid application"):
    """A crash image, not an alternate applied implementation; the application test proves TX 1 itself."""
    decision = world.open(key)["id"]
    world.docket.answer(decision, authority="manager", body="Act on the recorded decision.", now=world.clock())
    world.wait(decision)
    world.cards.typed_wait(PROGRAM, decision=decision, ref="[ap:W3AREF]", since=T0 - 50, by=world.sid,
                           ended={"at": world.clock(), "why": "applied", "ref": PROGRAM})
    with world.store.write("dk") as tx:
        tx.execute(
            "UPDATE dk_decisions SET state='applied',applied_rev=1,applied_at=?,applied_by=?,applied_tenure=?,"
            "resume_owed=1,resume_owed_at=?,resume_paid_at=NULL,version=version+1 WHERE id=?",
            (world.clock(), world.sid, world.tenure, world.clock(), decision),
        )
    world.refresh()
    return decision


def _assert_envelope(answer):
    assert set(answer) == ENVELOPE_KEYS
    assert isinstance(answer["coverage"], dict) and isinstance(answer["stale"], list)
    assert isinstance(answer["has_more"], bool)
    return answer


def test_dk_schema_constraints_and_refs_json_validation(tmp_path):
    dk = _require_dk()
    schema = importlib.import_module("engine.dk.schema")
    assert schema.SCHEMA_NAME == "dk"
    assert "dk" in store_module.MODULES
    kinds = ("decision.opened", "decision.answered", "decision.applied", "decision.closed", "decision.resume_paid")
    assert tuple(store_module.DK_KINDS) == kinds
    assert set(kinds) <= set(store_module.EVENT_KINDS)
    assert all(store_module.WRITERS[kind] == ("dk",) for kind in kinds)
    with Store.open(tmp_path / "schema" / FILE_NAME) as store:
        Mail.ensure(store)
        Desk(store)
        assert schema.ensure(store) >= 1 and schema.present(store)
        assert schema.ensure(store) >= 1
        columns = {row["name"] for row in store.read("PRAGMA table_info(dk_decisions)")}
        assert {
            "id", "seq", "message", "key", "program", "asker", "decider", "state", "closing",
            "applied_rev", "applied_at", "applied_by", "applied_tenure", "resume_owed",
            "resume_owed_at", "resume_paid_at", "refs_json", "opened_at", "closed_at", "version",
        } == columns
        assert not columns & {
            "effective_rev", "effective_ruling_id", "ruling_text", "outcome", "closes_on", "told_at", "listing",
        }
        indexes = {row["name"]: row for row in store.read("PRAGMA index_list(dk_decisions)")}
        for name in ("dk_decisions_open", "dk_decisions_resume_owed"):
            assert name in indexes and indexes[name]["partial"] == 1
        with store.write("dk") as tx:
            tx.execute("INSERT INTO dk_decisions(id,seq,asker,decider,opened_at) VALUES (?,?,?,?,?)",
                       ("D-1", 1, f"program:{PROGRAM}", "desk", T0))
        invalid = [
            ("id", "D-0"), ("id", "D-01"), ("id", "D-x"), ("id", "d-1"),
            ("decider", "a new role"), ("state", "delivered"), ("closing", "a new closing"),
            ("state", "closed"), ("closed_at", T0), ("refs_json", "{"),
            ("refs_json", "{}"), ("refs_json", "null"), ("version", 0),
            ("applied_rev", 0), ("resume_owed", 2), ("resume_owed", 1),
        ]
        for column, value in invalid:
            with pytest.raises(sqlite3.IntegrityError), store.write("dk") as tx:
                tx.execute(f"UPDATE dk_decisions SET {column}=? WHERE id='D-1'", (value,))
        with pytest.raises(WriteRefused), store.write("desk") as tx:
            tx.execute("UPDATE dk_decisions SET version=version+1 WHERE id='D-1'")
        with pytest.raises(WriteRefused), store.write("dk") as tx:
            tx.execute("UPDATE msg_messages SET version=version+1")
        with pytest.raises(WriteRefused):
            store.read("UPDATE dk_decisions SET version=version+1")
        assert store.read("SELECT state,version,refs_json FROM dk_decisions")[0][:] == ("open", 1, "[]")

    valid = [{"kind": "ap", "ref": "[ap:W3AREF]"}, {"kind": "run", "ref": "DK-1"}]
    encoded = schema.validate_refs([*valid, valid[0]])
    assert json.loads(encoded) == valid and len(encoded.encode("utf-8")) <= 4096
    assert dk.validate_refs(valid) == encoded
    assert " " not in schema.validate_refs([{"kind": "ap", "ref": "é"}])
    malformed = [
        "not a sequence of mappings", [None], [{"kind": "", "ref": "x"}],
        [{"kind": "Upper", "ref": "x"}], [{"kind": "x" * 33, "ref": "x"}],
        [{"kind": "ap", "ref": ""}], [{"kind": "ap", "ref": "   "}],
        [{"kind": "ap", "ref": 1}], [{"kind": "ap"}], [{"kind": "ap", "ref": "x" * 257}],
        [{"kind": "ap", "ref": f"{n} " + "é" * 240} for n in range(20)],
    ]
    for refs in malformed:
        with pytest.raises(ValueError):
            schema.validate_refs(refs)
    assert dk.AUTHORITY_RANK == {"desk": 1, "manager": 2, "dan": 3}
    assert set(dk.DECIDERS) == {"inbox", "desk", "primary", "dan"}
    assert set(dk.STATES) == {"open", "applied", "closed", "withdrawn"}
    assert set(dk.CLOSINGS) == {"applied", "delivered", "answered", "wiped", "withdrawn", "program_sealed", "moot"}
    assert issubclass(dk.DocketError, StoreError)
    for name in ("DecisionNotFound", "DecisionConflict", "StaleHolderOrRevError", "UnknownAuthorityError"):
        assert issubclass(getattr(dk, name), dk.DocketError)
    # P1's static boundaries also apply before the Docket class body lands.
    for source in (SCRIPTS / "engine" / "dk").glob("*.py"):
        text = source.read_text(encoding="utf-8")
        assert not re.search(r"\bjson_extract\s*\(", text, re.I), source
        assert not re.search(r"\b(?:closes_on|told_at|listing)\b|role:review", text), source


def test_decision_lifecycle_open_answer_apply_resume_close(tmp_path, monkeypatch):
    dk = _require_dk()
    with _world(tmp_path, monkeypatch, halted=True) as w:
        first = w.open("First decision")
        assert first["id"] == "D-1" and first["seq"] == 1 and first["state"] == "open"
        before = _snapshot(w.store, ("dk_counters", "dk_decisions", "engine_events"))
        assert w.docket.open(asker=f"program:{PROGRAM}", decider="dan", program=PROGRAM,
                             key="First decision", now=T0 + 1) == first
        assert _snapshot(w.store, before) == before
        ask = _send(w, "An originating ask")
        second = w.docket.open(asker=f"program:{PROGRAM}", decider="primary", program=PROGRAM,
                               message=ask["id"], key="Second decision")
        assert second["id"] == "D-2"
        assert w.docket.open(asker=f"program:{PROGRAM}", decider="desk", program=PROGRAM,
                             message=ask["id"])["id"] == second["id"]
        with pytest.raises(dk.DecisionConflict):
            w.docket.open(asker=f"program:{PROGRAM}", decider="desk", program=PROGRAM,
                          message=ask["id"], key="First decision")
        for asker in ("31000000-0000-4000-8000-000000000001", ""):
            with pytest.raises(ValueError):
                w.docket.open(asker=asker, decider="desk")
        answer = w.docket.answer(first["id"], authority="manager", body="Use the current state.", key="First answer",
                                 refs=[{"kind": "ap", "ref": "[ap:W3AREF]"}])
        message = answer["message"]
        assert message["body"] == _header("D-1", 1, "manager", "Use the current state.")
        assert dk.format_instruction_header("D-1", 1, "manager", "Use the current state.") == message["body"]
        assert (message["about"], message["about_rev"], message["authority"], message["wake_landed"]) == (
            "D-1", 1, "manager", 0)
        assert (message["sender"], message["sender_actor"], message["sender_class"], message["author_kind"]) == (
            "manager", "manager", "standing_role", "manager_coordination")
        got = w.docket.get("D-1")
        assert got["effective"]["about_rev"] == 1 and len(got["instructions"]) == 1
        assert {"kind": "ap", "ref": "[ap:W3AREF]"} in json.loads(_decision(w, "D-1")["refs_json"])
        # A halted Result alone is not an open typed wait on this decision.
        cards_before = _card_bytes(w)
        w.docket.applied("D-1", rev=1, caller_session=w.sid)
        applied = _decision(w, "D-1")
        assert (applied["state"], applied["closing"], applied["resume_owed"]) == ("closed", "applied", 0)
        assert applied["applied_rev"] == 1 and applied["closed_at"] is not None
        assert _card_bytes(w) == cards_before
        events = w.store.read("SELECT * FROM engine_events WHERE kind='decision.applied'")
        w.docket.applied("D-1", rev=1, caller_session=w.sid)
        assert w.store.read("SELECT * FROM engine_events WHERE kind='decision.applied'") == events
        w.docket.answer("D-2", authority="dan", body="This other question is withdrawn.")
        w.docket.close("D-2", closing="withdrawn", by="dan", why="The question was withdrawn.")
        closed = _decision(w, "D-2")
        assert closed["state"] in ("closed", "withdrawn") and closed["closing"] == "withdrawn"
        assert closed["closed_at"] is not None
        assert all(row["state"] == "withdrawn" for row in _messages(w, "D-2") if row["kind"] == "ruling")
        third, fourth = w.open("Third decision")["id"], w.open("Fourth decision")["id"]
        assert {third, fourth} == {"D-3", "D-4"}
        page, more = w.docket.list(open_only=True, program=PROGRAM, decider="desk", limit=1)
        assert len(page) == 1 and more is True
        tail, more = w.docket.list(open_only=True, program=PROGRAM, decider="desk",
                                   after_seq=page[0]["seq"], limit=1)
        assert {page[0]["id"], tail[0]["id"]} == {third, fourth} and more is False
        with w.store.write("dk") as tx:
            assert set(w.docket.close_for_seal(PROGRAM, by="dan", tx=tx)) == {third, fourth}
        assert all(_decision(w, d)["closing"] == "program_sealed" for d in (third, fourth))
        with pytest.raises(dk.DecisionNotFound):
            w.docket.get("D-9999")


def test_authority_fence_dan_over_manager_over_desk_and_supersedes(tmp_path, monkeypatch):
    _require_dk()
    with _world(tmp_path / "Authority", monkeypatch) as w:
        decision = w.open()["id"]
        transactions = []
        real_send, real_withdraw = w.mail.send, w.mail.withdraw

        def send(**kwargs):
            tx = kwargs.get("tx")
            assert tx is not None and {"dk", "msg"} <= tx.modules and w.store.db.in_transaction
            result = real_send(**kwargs)
            with Store.reader(w.path) as observer:
                assert not observer.read("SELECT id FROM msg_messages WHERE id=?", (result["id"],))
            transactions.append(("send", result["key"], tx.modules))
            return result

        def withdraw(message_id, **kwargs):
            tx = kwargs.get("tx")
            assert tx is not None and {"dk", "msg"} <= tx.modules and w.store.db.in_transaction
            transactions.append(("withdraw", message_id, tx.modules))
            return real_withdraw(message_id, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(w.mail, "send", send)
            patch.setattr(w.mail, "withdraw", withdraw)
            desk1 = _rule(w, decision=decision)
            first = next(row for row in _messages(w, decision) if row["about_rev"] == 1)
            assert first["state"] == "pending"
            manager = w.docket.answer(decision, authority="manager", body="The Manager's answer.")
            assert manager["about_rev"] == 2 and not manager["fenced"]
            assert _row(w.store, "msg_messages", "id=?", (first["id"],))["state"] == "withdrawn"
            assert not [row for row in _messages(w) if row["key"].startswith("supersedes:")]
            desk3 = _rule(w, decision=decision)
            late = next(row for row in _messages(w, decision) if row["about_rev"] == 3)
            assert (late["state"], late["why"]) == ("withdrawn", "fenced")
            assert w.desk.ruling_by_id(desk3["id"]) is not None
            assert w.docket.effective(decision)["about_rev"] == 2
        w.mail.settle(manager["message"]["id"], attempt_id=None, state="delivered",
                      delivered_to=w.sid, delivered_scope=f"program:{PROGRAM}", delivered_tenure=w.tenure,
                      consumed_state="consumed")
        w.docket.applied(decision, rev=2, caller_session=w.sid)
        assert _decision(w, decision)["closing"] == "applied"
        dan = w.docket.answer(decision, authority="dan", body="Dan replaces the earlier answer.")
        assert dan["about_rev"] == 4 and not dan["fenced"]
        reopened = _decision(w, decision)
        assert (reopened["state"], reopened["closing"], reopened["closed_at"], reopened["resume_owed"]) == (
            "open", None, None, 0)
        notice = _row(w.store, "msg_messages", "key=?", (f"supersedes:{decision}:r4",))
        assert (notice["kind"], notice["when"], notice["recipient"]) == ("notice", "now", f"program:{PROGRAM}")
        keys = [row["key"] for row in _messages(w)]
        manager5 = w.docket.answer(decision, authority="manager", body="A late lower-authority answer.")
        assert manager5["about_rev"] == 5 and manager5["fenced"]
        assert (manager5["message"]["state"], manager5["message"]["why"]) == ("withdrawn", "fenced")
        assert w.docket.effective(decision)["authority"] == "dan"
        assert [row["key"] for row in _messages(w) if row["kind"] == "notice"] == [
            key for key in keys if key.startswith("supersedes:")]
        assert w.docket.by_ruling(desk1["id"])["id"] == decision
        assert transactions

        confirmed_id = w.open("A confirmed Desk ruling")["id"]
        confirmed = _rule(w, decision=confirmed_id)
        w.desk.record_fate(confirmed["id"], "confirm", actor_kind="dan", actor_ref="A fixture terminal",
                           docket=w.docket, mail=w.mail)
        assert w.docket.effective(confirmed_id)["authority"] == "dan"
        assert w.docket.answer(confirmed_id, authority="manager", body="A lower-rank answer.")["fenced"]
        excluded = w.open("A fenced message never resurrects")["id"]
        higher = w.docket.answer(excluded, authority="dan", body="The standing answer.")
        _rule(w, decision=excluded)
        w.mail.withdraw(higher["message"]["id"], by="dan", why="The standing answer was withdrawn.")
        assert w.docket.effective(excluded) is None, "A fenced Desk carrier must never resurrect"

    # F2's entire admission partition, not just the pending and delivered examples.
    for state in ("delivering", "delivered", "uncertain", "held"):
        with _world(tmp_path / state, monkeypatch) as w:
            decision = w.open(state)["id"]
            _rule(w, decision=decision)
            original = next(row for row in _messages(w, decision) if row["kind"] == "ruling")
            if state == "delivering":
                worker = MailWorker(w.store, w.runtime, mail=w.mail, door=w.native, clock=w.clock)
                assert worker.take()["message"] == original["id"]
            else:
                w.mail.settle(original["id"], attempt_id=None, state=state, delivered_to=w.sid,
                              delivered_scope=f"program:{PROGRAM}", delivered_tenure=w.tenure)
            answer = w.docket.answer(decision, authority="dan", body="Use the higher-authority answer.")
            notices = [row for row in _messages(w) if row["key"] == f"supersedes:{decision}:r2"]
            assert answer["about_rev"] == 2 and len(notices) == 1, state
            assert notices[0]["when"] == "now"


def test_instruction_valid_hook_aborts_superseded_before_write_mark(tmp_path, monkeypatch):
    _require_dk()
    for runtime in RUNTIMES:
        with _world(tmp_path / runtime, monkeypatch, runtime=runtime) as w:
            decision = w.open()["id"]
            first = w.docket.answer(decision, authority="manager", body="The first instruction.")["message"]
            calls = []

            def valid(tx, message):
                assert w.store.db.in_transaction, "Instruction validity belongs to the accepting transaction"
                assert tx is not None and "msg" in tx.modules
                answer = w.docket.instruction_valid(tx, message)
                assert isinstance(answer, tuple) and len(answer) == 2
                calls.append((message["id"], answer))
                return answer

            w.mail.instruction_valid = valid
            worker = MailWorker(w.store, runtime, mail=w.mail, door=w.native, clock=w.clock)
            attempt = worker.take()
            assert attempt is not None and attempt["message"] == first["id"]
            assert attempt["write_started_at"] is None and calls[-1] == (first["id"], (True, None))
            second = w.docket.answer(decision, authority="dan", body="The second instruction.")
            outcome = worker.deliver(attempt)
            assert outcome["outcome"] == "abandoned", outcome
            stopped = _row(w.store, "msg_attempts", "id=?", (attempt["id"],))
            withdrawn = _row(w.store, "msg_messages", "id=?", (first["id"],))
            assert stopped["state"] == "abandoned" and stopped["write_started_at"] is None
            assert withdrawn["state"] == "withdrawn" and "superseded" in withdrawn["why"]
            assert any(mid == first["id"] and answer[0] is False for mid, answer in calls)
            assert w.native.calls == []
            notice = _row(w.store, "msg_messages", "key=?", (f"supersedes:{decision}:r2",))
            with w.store.write("msg") as tx:
                assert w.docket.instruction_valid(tx, notice) == (True, None)
                assert w.docket.instruction_valid(tx, {"kind": "notice", "about": "D-999", "about_rev": 1}) == (
                    True, None)
                assert w.docket.instruction_valid(tx, second["message"]) == (True, None)
                invalid, reason = w.docket.instruction_valid(
                    tx, {"kind": "ruling", "about": "D-999", "about_rev": 1})
                assert invalid is False and reason
            report = worker.run_once()
            assert report["delivered"] == 2, report
            assert len(w.native.calls) == 2
            assert all(call["message_id"] != attempt["native_message_id"] for call in w.native.calls)
            assert any(call["body"] == notice["body"] for call in w.native.calls)
            w.docket.close_for_seal(PROGRAM, by="dan")
            with w.store.write("msg") as tx:
                invalid, reason = w.docket.instruction_valid(tx, second["message"])
                assert invalid is False and "closed" in reason
                assert w.docket.instruction_valid(tx, notice) == (True, None)


def test_applied_refuses_stale_holder_and_superseded_rev_exit_5(tmp_path, monkeypatch):
    dk = _require_dk()
    for runtime in RUNTIMES:
        with _world(tmp_path / runtime, monkeypatch, runtime=runtime, halted=True) as w:
            decision = w.open()["id"]
            w.docket.answer(decision, authority="manager", body="An older revision.")
            w.docket.answer(decision, authority="dan", body="The effective revision.")
            retired = w.sid
            w.bind(5)
            assert w.holds(f"program:{PROGRAM}", session=w.sid, fresh=True)["ok"] is True
            assert w.holds(f"program:{PROGRAM}", session=retired, fresh=True)["ok"] is False
            for caller, revision in ((retired, 2), (_session_id(runtime, 99), 2), (w.sid, 1)):
                before = _snapshot(w.store, ("dk_decisions", "engine_events"))
                cards, changes = _card_bytes(w), w.store.db.total_changes
                with pytest.raises(dk.StaleHolderOrRevError) as caught:
                    w.docket.applied(decision, rev=revision, caller_session=caller)
                assert caught.value.effective_rev == 2
                assert caught.value.effective["about_rev"] == 2
                assert _snapshot(w.store, before) == before and _card_bytes(w) == cards
                assert w.store.db.total_changes == changes
            assert all(kwargs["fresh"] is True for _, kwargs in w.hold_calls)
            # A silent records source still uses indexed tenures; remove that fallback too.
            with w.store.write("seats") as tx:
                tx.execute("DELETE FROM seats_tenures WHERE scope=?", (f"program:{PROGRAM}",))
            w.records.down = True
            assert w.holds(f"program:{PROGRAM}", session=w.sid, fresh=True)["ok"] is None
            before = _snapshot(w.store, ("dk_decisions", "engine_events"))
            cards, changes = _card_bytes(w), w.store.db.total_changes
            with pytest.raises(dk.UnknownAuthorityError):
                w.docket.applied(decision, rev=2, caller_session=w.sid)
            assert _snapshot(w.store, before) == before and _card_bytes(w) == cards
            assert w.store.db.total_changes == changes
            w.records.down = False
            for closing in ("moot", "withdrawn"):
                target = w.open(f"A {closing} decision")["id"]
                w.docket.answer(target, authority="dan", body="A decision that is no longer open.")
                w.docket.close(target, closing=closing, by="dan")
                before = _snapshot(w.store, ("dk_decisions", "engine_events"))
                cards = _card_bytes(w)
                with pytest.raises(dk.StaleHolderOrRevError):
                    w.docket.applied(target, rev=1, caller_session=w.sid)
                assert _snapshot(w.store, before) == before and _card_bytes(w) == cards


def _probe_card_lock(world):
    fd = world.cards._lock_fd(CORE)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)


def _observe_application(world, monkeypatch, *, fault=None):
    """Observe the real locks and card methods; only named race/failure inputs are injected."""
    import oc_seal
    observed = {"order": [], "resume": [], "seal_held": False}
    original_lock = oc_seal.program_lock
    original_wait, original_sync, original_resume = world.cards.typed_wait, world.cards.sync, world.cards.resume
    original_program = world.meta.program

    @asynccontextmanager
    async def program_lock(core, *args, **kwargs):
        assert not world.store.db.in_transaction
        _probe_card_lock(world)
        if fault == "pause race":
            entered = asyncio.Event()

            async def pause_writer():
                async with original_lock(core):
                    entered.set()
                    await asyncio.sleep(0)
                    world.pause()
                    observed["order"].append("pause committed")

            task = asyncio.create_task(pause_writer())
            await entered.wait()
        else:
            task = None
        try:
            async with original_lock(core, *args, **kwargs):
                observed["seal_held"] = True
                observed["order"].append("program lock")
                folder = Path(oc_seal.oc_history_settings.load().lock_dir) / "program-seal-locks"
                fd = os.open(folder / f"{core}.lock", os.O_RDWR)
                try:
                    with pytest.raises(BlockingIOError):
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)
                yield
        finally:
            observed["seal_held"] = False
            if task is not None:
                await task

    def typed_wait(root, **kwargs):
        assert not world.store.db.in_transaction, "TX 1 must commit before the card wait is ended"
        with Store.reader(world.path) as reader:
            row = _row(reader, "dk_decisions", "id=?", (kwargs["decision"],))
            assert row["applied_at"] is not None
        observed["order"].append("typed wait")
        return original_wait(root, **kwargs)

    async def sync(wf, root, *, source="sync"):
        assert not world.store.db.in_transaction and not observed["seal_held"]
        _probe_card_lock(world)
        assert "program lock" in observed["order"], "The real async program lock must precede card sync"
        observed["order"].append("card sync")
        if fault == "sync unavailable":
            raise OSError("The acceptance card sync is unavailable")
        if fault == "newer halt":
            world._save_card("halted", at=world.clock() + 10)
        return await original_sync(world.wf, root, source=source)

    def program(handle, **kwargs):
        if kwargs.get("fresh"):
            assert not world.store.db.in_transaction
            if "card sync" in observed["order"]:
                observed["order"].append("fresh program")
        view = original_program(handle, **kwargs)
        if kwargs.get("fresh") and "card sync" in observed["order"]:
            records = deepcopy(view.records)
            if fault == "another legacy halt":
                records["waits"]["items"].append({
                    "id": rules.wait_key(CORE, "card", int(T0 - 200), None),
                    "decision": "D-999", "source": "card", "ref": "[ap:W3AOLD]",
                    "words": "A different unanswered question.", "since": T0 - 200,
                    "anchor": int(T0 - 200), "ended": None, "from": None,
                })
            if fault == "unknown waits":
                records["waits"]["coverage"]["state"] = "unknown"
            if fault == "unknown pause":
                records["pause"] = {"problem": "The acceptance pause source is unreadable"}
            if fault == "newer halt":
                # Isolate test (iv); this fault does not also fail test (iii).
                records["waits"]["items"] = []
            view = replace(view, records=records,
                           **({"pause": {"unknown": "The acceptance pause source is unreadable"}}
                              if fault == "unknown pause" else {}))
        return view

    def resume(root, *, at=None, halted_only=False):
        assert not world.store.db.in_transaction and not observed["seal_held"]
        _probe_card_lock(world)
        assert halted_only is False, "Only accepted resume, never delivery resume, pays an application"
        observed["order"].append("accepted resume")
        observed["resume"].append(at)
        result = original_resume(root, at=at, halted_only=halted_only)
        if fault == "read-back mismatch":
            # An explicitly injected later writer, taken through the typed resume authority: a card's resume now lives
            # in prog_records, never in the retired JSON copy (load merges prog_records over it).
            from engine.prog import ProgRecords
            ProgRecords(world.store, clock=world.clock).record_resume(PROGRAM, at=at + 10, how="delivery")
        return result

    monkeypatch.setattr(oc_seal, "program_lock", program_lock)
    monkeypatch.setattr(world.cards, "typed_wait", typed_wait)
    monkeypatch.setattr(world.cards, "sync", sync)
    monkeypatch.setattr(world.cards, "resume", resume)
    monkeypatch.setattr(world.meta, "program", program)
    return observed


@pytest.mark.exclusive
def test_applied_section_6_11_four_tests_locks_pause_race_and_readback(tmp_path, monkeypatch):
    _require_dk()
    for runtime in RUNTIMES:
        with _world(tmp_path / runtime, monkeypatch, runtime=runtime, halted=True) as w:
            decision = w.open()["id"]
            w.docket.answer(decision, authority="dan", body="Apply this answer.")
            w.wait(decision)
            with monkeypatch.context() as patch:
                seen = _observe_application(w, patch)
                w.docket.applied(decision, rev=1, caller_session=w.sid)
            row, card = _decision(w, decision), w.cards.load(PROGRAM, strict=True)
            assert (row["state"], row["closing"], row["resume_owed"]) == ("closed", "applied", 1)
            assert row["resume_paid_at"] is not None and row["resume_paid_at"] >= row["applied_at"]
            assert card["resumed_how"] == "accepted" and card["resumed_at"] > row["applied_at"]
            assert next(wait for wait in card["waits"] if wait["decision"] == decision)["ended"]["why"] == "applied"
            order = seen["order"]
            assert order.index("typed wait") < order.index("program lock") < order.index("card sync")
            assert order.index("card sync") < order.index("fresh program") < order.index("accepted resume")
            assert len(seen["resume"]) == 1

    # The A1 correction is deliberate: a halted full or quick Result alone owes no resume.
    for kind in ("full", "quick"):
        with _world(tmp_path / f"No typed wait {kind}", monkeypatch, kind=kind, halted=True) as w:
            decision = w.open()["id"]
            w.docket.answer(decision, authority="dan", body="An answer without a typed wait.")
            with monkeypatch.context() as patch:
                patch.setattr(w.cards, "resume", lambda *a, **k: pytest.fail("A Result alone must not owe a resume"))
                w.docket.applied(decision, rev=1, caller_session=w.sid)
            row = _decision(w, decision)
            assert (row["state"], row["closing"], row["resume_owed"], row["resume_owed_at"]) == (
                "closed", "applied", 0, None)

    for fault in ("pause race", "unknown pause", "another legacy halt", "unknown waits", "newer halt", "sync unavailable",
                  "read-back mismatch", "another typed wait", "another open decision"):
        with _world(tmp_path / fault, monkeypatch, halted=True) as w:
            decision = w.open()["id"]
            w.docket.answer(decision, authority="dan", body="An answer tested against all four resume predicates.")
            w.wait(decision)
            if fault == "another typed wait":
                w.wait("D-999", another=True)
            if fault == "another open decision":
                w.open("Another open question")
            with monkeypatch.context() as patch:
                seen = _observe_application(w, patch, fault=fault)
                w.docket.applied(decision, rev=1, caller_session=w.sid)
            row = _decision(w, decision)
            if fault in ("another typed wait", "another open decision"):
                assert (row["state"], row["closing"], row["resume_owed"]) == ("closed", "applied", 0)
            else:
                assert (row["state"], row["resume_owed"], row["resume_paid_at"]) == ("applied", 1, None), fault
            assert len(seen["resume"]) == (1 if fault == "read-back mismatch" else 0), fault
            if fault == "pause race":
                assert seen["order"].index("pause committed") < seen["order"].index("program lock")
                assert w.meta.program(PROGRAM, fresh=True).pause["in_force"] is True
                w.clock.now += 3601
                w.docket.step()
                assert not [m for m in _messages(w) if m["key"].startswith(("resume-reminder:", "resume-review:"))]
            if fault in ("sync unavailable", "read-back mismatch"):
                original_at = row["applied_at"]
                facts = w.store.read("SELECT * FROM engine_events WHERE kind='decision.applied'")
                w.clock.now += 30
                with monkeypatch.context() as patch:
                    seen = _observe_application(w, patch)
                    w.docket.applied(decision, rev=1, caller_session=w.sid)
                paid = _decision(w, decision)
                assert paid["resume_paid_at"] is not None and paid["closing"] == "applied"
                assert paid["applied_at"] == original_at
                assert w.store.read("SELECT * FROM engine_events WHERE kind='decision.applied'") == facts
                assert len(seen["resume"]) == 1

    # A real busy flock is the other recoverable F6 interruption; no production timeout is added.
    import oc_seal
    with _world(tmp_path / "Busy program lock", monkeypatch, halted=True) as w:
        decision = w.open()["id"]
        w.docket.answer(decision, authority="dan", body="An answer interrupted at the program lock.")
        w.wait(decision)
        folder = Path(oc_seal.oc_history_settings.load().lock_dir) / "program-seal-locks"
        folder.mkdir(parents=True, exist_ok=True)
        fd = os.open(folder / f"{CORE}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        real_lock = oc_seal.program_lock
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with monkeypatch.context() as patch:
                patch.setattr(oc_seal, "program_lock", lambda core, **kw: real_lock(core, seconds=0))
                patch.setattr(w.cards, "resume", lambda *a, **k: pytest.fail("A busy lock must not stamp resume"))
                w.docket.applied(decision, rev=1, caller_session=w.sid)
        finally:
            os.close(fd)
        row = _decision(w, decision)
        assert (row["state"], row["resume_owed"], row["resume_paid_at"]) == ("applied", 1, None)


def test_docket_step_unpaid_resume_owed_reminder_manager_moot_and_paused(tmp_path, monkeypatch):
    _require_dk()
    for case in ("unpaid", "paused", "newer halt", "running", "accepted follow-up", "sealed", "missing card"):
        with _world(tmp_path / case, monkeypatch, halted=True) as w:
            decision = _debt(w)
            t = w.clock()
            if case == "paused":
                w.pause()
            elif case == "newer halt":
                w._save_card("halted", at=t + 1)
            elif case == "running":
                w._save_card("running", at=t + 1)
            elif case == "accepted follow-up":
                w.cards.resume(PROGRAM, at=t + 1, halted_only=False)
            elif case == "sealed":
                w.records.seals[PROGRAM] = {"sealed_at": t + 1, "seal": "[ap:W3ASEL]", "by": "Dan"}
                w.records.roots[PROGRAM]["note"] += "\n```yaml\nprogram_interface:\n  seal: '[ap:W3ASEL]'\n```\n"
            elif case == "missing card":
                w.cards._path(PROGRAM).unlink()
            w.refresh()
            reads, sync_calls = w.records.reads, len(w.wf.calls)
            with monkeypatch.context() as patch:
                patch.setattr(pc.ProgramCards, "resume",
                              lambda *a, **k: pytest.fail("Docket.step must never stamp resume"))
                patch.setattr(pc.ProgramCards, "sync",
                              lambda *a, **k: pytest.fail("Docket.step must never sync Workflowy"))
                for elapsed in (1799, 1800, 1800, 3600, 3600):
                    w.clock.now = t + elapsed
                    w.docket.step(w.clock())
                    keyed = [m for m in _messages(w) if m["key"].startswith(("resume-reminder:", "resume-review:"))]
                    if case == "unpaid":
                        assert len(keyed) == (0 if elapsed < 1800 else 1 if elapsed < 3600 else 2)
                    elif case == "paused":
                        assert keyed == []
                assert w.records.reads == reads and len(w.wf.calls) == sync_calls
            row = _decision(w, decision)
            if case == "unpaid":
                reminder = _row(w.store, "msg_messages", "key=?", (f"resume-reminder:{decision}",))
                review = _row(w.store, "msg_messages", "key=?", (f"resume-review:{decision}",))
                assert (reminder["kind"], reminder["when"], reminder["recipient"]) == (
                    "reminder", "now", f"program:{PROGRAM}")
                assert (review["kind"], review["when"], review["recipient"]) == ("notice", "now", "manager")
                assert row["state"] == "applied" and row["resume_paid_at"] is None
            elif case in ("paused", "missing card"):
                assert row["state"] == "applied" and row["resume_paid_at"] is None
            else:
                expected = "applied" if case == "accepted follow-up" else "program_sealed" if case == "sealed" else "moot"
                assert (row["state"], row["closing"]) == ("closed", expected), case
                if case == "accepted follow-up":
                    assert row["resume_paid_at"] == t + 1


def test_handover_snapshot_notice_backstop_no_spurious_repeat(tmp_path, monkeypatch):
    _require_dk()
    with _world(tmp_path, monkeypatch, halted=True) as w:
        assert w.meta.program(PROGRAM, index_only=True).conductor["number"] == 4
        w.docket.step()
        assert _row(w.store, "dk_handover_watermarks", "program=?", (PROGRAM,))["last_conductor_n"] == 4
        assert not [m for m in _messages(w) if m["key"].startswith("handover:program:")]
        w.bind(5)
        w.docket.step()
        assert _row(w.store, "dk_handover_watermarks", "program=?", (PROGRAM,))["last_conductor_n"] == 5
        assert not [m for m in _messages(w) if m["key"].startswith("handover:program:")]
        w.clock.now += 600
        opened = w.open("A question opened during tenure five")["id"]
        debt = _debt(w)
        ask = _send(w, "An unanswered ask")
        predecessor = _send(w, "An unconsumed predecessor admission", kind="notice",
                            author_kind="system_notice")
        w.mail.settle(predecessor["id"], attempt_id=None, state="delivered", delivered_to=_session_id("claude", 4),
                      delivered_scope=f"program:{PROGRAM}", delivered_tenure=4, consumed_state="not_consumed")
        w.docket.step()
        assert not [m for m in _messages(w) if m["key"].startswith("handover:program:")]
        w.bind(6)
        assert w.meta.program(PROGRAM, index_only=True).conductor["number"] == 6
        reads = w.records.reads
        w.docket.step()
        w.docket.step()
        notices = [m for m in _messages(w) if m["key"].startswith("handover:program:")]
        assert len(notices) == 1 and notices[0]["key"] == f"handover:program:{PROGRAM}:6"
        body = notices[0]["body"]
        assert opened in body and debt in body and f"M-{ask['id']}" in body and f"M-{predecessor['id']}" in body
        assert body.rstrip().endswith(f"oc.sh room program {PROGRAM}")
        assert notices[0]["kind"] == "notice" and notices[0]["when"] == "now"
        assert _row(w.store, "dk_handover_watermarks", "program=?", (PROGRAM,))["last_conductor_n"] == 6
        assert w.records.reads == reads


def test_backfill_cohort_idempotent_and_preserves_historical_null(tmp_path, monkeypatch):
    _require_dk()
    cohorts = (
        ("Section 9.1 cohort", ("to-dan", "to-manager"), True, 5),
        ("F11 cohort", ("to-dan", "to-manager", "to-dan"), False, 50),
    )
    for name, outcomes, with_wait, history_count in cohorts:
        with _world(tmp_path / name, monkeypatch, halted=True) as w:
            cards = [_rule(w, outcome, wired=False) for outcome in outcomes]
            active_wait = _rule(w, "parked", wired=False) if with_wait else None
            historical = [_rule(w, "settled", wired=False) for _ in range(history_count)]
            if active_wait:
                w.cards.typed_wait(PROGRAM, decision=active_wait["id"], ref="[ap:W3AWAI]", since=T0 - 20, by=w.sid)
            w.refresh()
            tables = ("dk_counters", "dk_decisions", "dk_handover_watermarks", "desk_run_items", "desk_rulings",
                      "desk_ruling_fates", "desk_seq_log", "msg_messages", "msg_attempts", "engine_events")
            before, card_bytes = _snapshot(w.store, tables), _card_bytes(w)
            dry = w.docket.backfill_cohort(dry_run=True)
            assert dry["dry_run"] is True and dry["cards_found"] == len(cards)
            assert dry["waits_found"] == int(with_wait)
            assert _snapshot(w.store, tables) == before and _card_bytes(w) == card_bytes
            applied = w.docket.backfill_cohort(dry_run=False)
            assert applied["cards_created"] == len(cards) and applied["waits_created"] == int(with_wait)
            decisions = [dict(row) for row in w.store.read("SELECT * FROM dk_decisions ORDER BY seq")]
            assert len(decisions) == len(cards) + int(with_wait)
            bound = [_row(w.store, "desk_rulings", "ruling_id=?", (card["id"],)) for card in cards]
            assert all(row["decision_id"] is not None for row in bound)
            assert {_decision(w, row["decision_id"])["decider"] for row in bound} == {"dan", "primary"}
            assert all(_row(w.store, "desk_rulings", "ruling_id=?", (row["id"],))["decision_id"] is None
                       for row in historical)
            if active_wait:
                assert any({"kind": "ruling", "ref": active_wait["id"]} in json.loads(row["refs_json"])
                           for row in decisions)
            before, card_bytes = _snapshot(w.store, tables), _card_bytes(w)
            repeated = w.docket.backfill_cohort(dry_run=False)
            assert repeated["cards_created"] == 0 and repeated["waits_created"] == 0
            assert _snapshot(w.store, tables) == before and _card_bytes(w) == card_bytes
