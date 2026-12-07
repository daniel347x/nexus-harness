"""U2's engine message surface (contract [ap:YTGG90] §§5.1, 5.3, 6.7, 6.8; C4): the record-only note through
``oc.sh switchboard note`` — one attributed record AP in the program's record home, read back, one keyed queue line,
frozen through the write-once owner, never a native input — and the question boundary's message adapter,
``return-message`` / ``return-message-receipt``, through the engine's own ``Digest.prepare`` / ``Digest.take`` only.

The Workflowy boundary is the module's test seams (``return_lanes.NOTE_CLIENT`` and ``RECORD_HOME``, production
None): a fake daemon that keeps the nodes it captured and answers a repeated invocation key the way the real one does.
The native boundary is the board's own Door, instrumented: no test reaches a live backend. The record-only
``oc.sh steer --note`` entry and the ask sender's use of the two message verbs are P5's; their halves of the §9.1
rows (the steer's label reconstruction, the ask's one input and answer window) stay there."""
from __future__ import annotations

import json
from types import SimpleNamespace as NS
import uuid

import pytest

from engine.meta.views import coverage_entry
from engine.store import Store
from engine.switchboard import Switchboard, actions, digest, return_actions, return_lanes
import test_engine_switchboard as base
from test_engine_switchboard import T0
from workflowy_invocation import validate_invocation_id

P, COND = base.P, base.COND
CORE = "PROG01"
WORKING = "uuid-working-notes"
TEXT = "The relay series is green; nothing needs an answer.\nSecond line, kept exactly."
SENDER = {"session": "cc-sender0-0000-4000-8000-000000000001", "label": "Conductor -046 of [ap:FEJ9TL], not Dan"}


class FakeWorkflowy:
    """The daemon as the note path uses it: ``point.capture`` under an invocation key (the same key with the same
    request answers its first reply; with another request, ``invocation_key_conflict``), whole-note reads, the
    cache's child listing, ``freeze`` and ``freeze.status``. ``lose`` names verbs whose next reply is lost after
    their effect landed; ``refuse`` names verbs that answer a definite refusal."""

    def __init__(self):
        self.nodes: dict = {}
        self.calls: list = []
        self.lose: set = set()
        self.refuse: set = set()
        self.invocations: dict = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def node(self, handle):
        found = [n for n in self.nodes.values() if handle in (n["uuid"], n["ap"])]
        assert len(found) == 1, f"no single node {handle}"
        return found[0]

    def under(self, parent):
        return [n for n in self.nodes.values() if n["parent"] == parent]

    def _lost(self, verb, reply):
        if verb in self.lose:
            self.lose.discard(verb)
            raise ConnectionError(f"the {verb} reply was lost after its effect landed")
        return reply

    async def call(self, family, verb, params=None, *, invocation_id=None):
        if invocation_id is not None:
            validate_invocation_id(invocation_id)
        self.calls.append((family, verb, json.loads(json.dumps(params)), invocation_id))
        if (family, verb) == ("glimpse", "run"):
            root = params["root_handle"]
            rows = [{"depth": 0, "uuid": root, "name": "root"}] + [
                {"depth": 1, "uuid": n["uuid"], "name": f"{n['ap']} {n['name']}"} for n in self.under(root)]
            return json.dumps({"success": True, "rows": rows})
        if (family, verb) == ("anchor", "point.capture"):
            if verb in self.refuse:
                return json.dumps({"success": False, "error": {"code": "frozen_target", "message": "refused"}})
            seen = self.invocations.get(invocation_id)
            if seen is not None:
                if seen[0] != params:
                    return json.dumps({"success": False, "error": {"code": "invocation_key_conflict",
                                                                   "outcome": "unknown"}})
                return seen[1]
            n = len(self.nodes) + 1
            node = {"uuid": f"uuid-note-{n}", "ap": f"[ap:NOTE{n:02d}]", "name": params["name"],
                    "note": params["content"], "parent": params["parent_handle"], "frozen": False}
            self.nodes[node["uuid"]] = node
            reply = json.dumps({"success": True, "ap_id": node["ap"], "node_id": node["uuid"]})
            if invocation_id:
                self.invocations[invocation_id] = (json.loads(json.dumps(params)), reply)
            return self._lost(verb, reply)
        if (family, verb) == ("node", "freeze"):
            node = self.node(params["handles"][0])
            node["frozen"] = True
            return self._lost(verb, json.dumps({"success": True, "detail": {
                "frozen": [{"handle": params["handles"][0], "basis": params.get("basis")}], "refused": []}}))
        if (family, verb) == ("node", "freeze.status"):
            node = self.node(params["handle"])
            roots = [{"handle": params["handle"], "contested": False}] if node["frozen"] else []
            return json.dumps({"success": True, "detail": {"frozen_roots": roots}})
        raise AssertionError(f"an unexpected Workflowy call: {family} {verb} {params}")

    async def read_note(self, handle):
        node = self.node(handle)
        return f"{node['ap']} {node['name']}", "\n" + node["note"]

    def writes(self):
        return [(f, v) for f, v, _, _ in self.calls if (f, v) not in (("glimpse", "run"), ("node", "freeze.status"))]


@pytest.fixture(autouse=True)
def no_live_observation_file(tmp_path, monkeypatch):
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: str(tmp_path / "returns.jsonl"))


@pytest.fixture()
def board(monkeypatch):
    """An opted-in fixture program whose Door is instrumented, its Workflowy the fake daemon, its record home the
    program's 📁 Working notes; ``oc.sh switchboard`` opens this very board."""
    sb, store, meta, seats, adapter, notes, runs = base.opted()
    wf = FakeWorkflowy()
    # the two Workflowy seams are new with the note (production None): raising=False keeps a base run's red on
    # the capability itself, never on this fixture
    monkeypatch.setattr(return_lanes, "NOTE_CLIENT", lambda: wf, raising=False)
    monkeypatch.setattr(return_lanes, "RECORD_HOME", lambda program: (WORKING, f"📁 Working notes of {program}"),
                        raising=False)
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: sb)
    monkeypatch.setattr(Switchboard, "open", classmethod(lambda cls, *a, **k: sb))
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", SENDER["session"])
    return NS(sb=sb, store=store, meta=meta, seats=seats, adapter=adapter, wf=wf)


def cli(argv, capsys):
    """The real ``oc.sh switchboard`` parser and verb → (exit code, stdout); argparse's own exit (an unknown verb, a
    missing flag) is that exit's code, its message kept with the output."""
    import oc_switchboard
    try:
        code = oc_switchboard.main(argv)
    except SystemExit as stop:
        code = stop.code
    captured = capsys.readouterr()
    return code, (captured.out.strip() or captured.err.strip())


def note_file(tmp_path, *, note_id="n-1", text=TEXT, **over):
    request = {"schema_version": 1, "program": P, "id": note_id, "kind": "record", "sender": dict(SENDER),
               "text": text}
    request.update(over)
    path = tmp_path / f"note-{note_id}.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def json_file(tmp_path, name, value):
    path = tmp_path / name
    path.write_text(json.dumps(value), encoding="utf-8")
    return str(path)


def receipt_of(store, action_id) -> dict:
    """An action row's recorded receipt (``{}`` when it recorded none)."""
    return json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (action_id,))[0]["receipt"] or "{}")


def note_lines(store):
    return [dict(r) for r in store.read("SELECT * FROM sb_digest WHERE source_key LIKE 'u2:note:%' ORDER BY id")]


def no_native_input(b, monkeypatch):
    """Every native input path an engine note could reach fails the test loudly."""
    import engine.door
    monkeypatch.setattr(engine.door.Door, "send", lambda *a, **k: pytest.fail("a quiet note sent a native input"))
    monkeypatch.setattr(b.seats, "deliver", lambda *a, **k: pytest.fail("a quiet note delivered through Seats"))


# ---------------------------------------------------------------- the record-only note (§6.7)

def test_note_records_and_queues_without_native_input(board, tmp_path, capsys, monkeypatch):
    """§9.1 row, at the engine's real note CLI (``oc.sh switchboard note``): one attributed record AP in the
    program's Working notes, read back before queueing; one keyed queue line naming it; the record frozen through the
    write-once owner; zero Send/steer/prompt/resume/ask calls, no baton rewrite, no steer.arrived and no suspended
    commitment. A retry under the same note id adopts the record and the line, never a second of either. (The
    record-only ``oc.sh steer --note`` entry that submits this request is P5's.)"""
    b = board
    no_native_input(b, monkeypatch)
    armed = base.commitments.make(b.store, program=P, socket="[ap:WORK07]", watch=None, agent="quick-opus55-max",
                                  command=["quick"], made_by=COND, rule="return_start",
                                  body={"after": "ses_x", "author_socket": None}, now=T0)
    events_before = len(b.store.events())
    code, out = cli(["note", "--program", P, "--id", "n-1", "--file", note_file(tmp_path), "--json"], capsys)
    assert code == 0, out
    got = json.loads(out)
    record, = b.wf.under(WORKING)                             # one record AP, in the program's Working notes
    assert got["note"] == record["ap"] and got["state"] == "recorded" and got["frozen"] is True
    import oc_common
    header = oc_common.extract_yaml_block(record["note"], "conductor_note")["conductor_note"]
    assert (header["program"], header["id"], header["kind"]) == (P, "n-1", "record")
    assert header["sender"] == SENDER and header["caller"] == SENDER["session"] and header["at"]
    assert record["note"].endswith("\n\n" + TEXT)              # the exact text, whole, at its one record home
    assert record["frozen"] is True
    line, = note_lines(b.store)                               # one keyed queue line naming the record
    assert line["text"] == f"Recorded note from {SENDER['label']} · {record['ap']} · no answer requested."
    assert line["source_key"] == f"u2:note:{CORE}:n-1" and line["held"] == 0 and got["digest_id"] == line["id"]
    capture, = [c for c in b.wf.calls if c[1] == "point.capture"]
    freeze, = [c for c in b.wf.calls if c[1] == "freeze"]
    assert capture[3] and freeze[2]["basis"] == "write_once" and freeze[2]["handles"] == [record["ap"]]
    assert validate_invocation_id(capture[3]) == capture[3] and validate_invocation_id(freeze[3]) == freeze[3]
    assert capture[3] != freeze[3]
    assert uuid.UUID(capture[3][5:]).version == 4 and uuid.UUID(freeze[3][5:]).version == 4
    assert b.wf.writes() == [("anchor", "point.capture"), ("node", "freeze")]   # no baton rewrite, no other edit
    assert b.adapter.sent == []                               # zero native input
    later = b.store.events()[events_before:]
    assert [e for e in later if e["kind"] == "steer.arrived"] == []
    assert base.commitments.get(b.store, armed["id"])["state"] == "armed"   # a quiet note suspends nothing

    # the same note id again (a lost reply on the sender's side): the same record and line, nothing new
    code, out = cli(["note", "--program", P, "--id", "n-1", "--file", note_file(tmp_path), "--json"], capsys)
    again = json.loads(out)
    assert code == 0 and again["note"] == record["ap"] and again["digest_id"] == line["id"]
    assert again["state"] == "adopted"
    assert len(b.wf.under(WORKING)) == 1 and len(note_lines(b.store)) == 1
    assert [c for c in b.wf.calls if c[1] == "point.capture"] == [capture]
    assert b.adapter.sent == []

    # the line rides the Conductor's next real message, like any queued line
    prepared = b.sb.digest.prepare(COND, "your worker landed", program=P)
    assert line["id"] in prepared["digest_ids"] and record["ap"] in prepared["message"]


def test_note_double_rejects_uuid5_invocation_id_before_creating_a_node():
    import asyncio
    wf = FakeWorkflowy()
    bad_v5 = "nxi1-" + str(uuid.uuid5(uuid.NAMESPACE_URL, "opencode-companion/u2/u2:note:PROG01:n-1/capture"))
    with pytest.raises(ValueError, match="invalid Workflowy invocation_id"):
        asyncio.run(wf.call("anchor", "point.capture", {"parent_handle": WORKING, "name": "x", "content": "y"},
                            invocation_id=bad_v5))
    assert wf.nodes == {} and wf.calls == []


def test_note_recovery_keeps_one_record_and_one_line(board, tmp_path, capsys, monkeypatch):
    """§6.7's recovery at the engine note: a lost capture reply, a lost enqueue and a lost freeze reply are each
    reconciled under the same note id — the record found by its witness (never a replacement AP), the line adopted
    by its key — and an incomplete effect answers its sender with exit 3 and the exact pointer, never a native wake
    of the receiver. Malformed requests are refused before any effect; two records claiming one note id are not
    guessed between."""
    b = board
    no_native_input(b, monkeypatch)

    # (1) the capture landed but its reply was lost: incomplete, nothing queued; the retry adopts the record
    b.wf.lose.add("point.capture")
    code, out = cli(["note", "--program", P, "--id", "n-lost", "--file", note_file(tmp_path, note_id="n-lost"),
                     "--json"], capsys)
    assert code == 3, out
    assert json.loads(out)["incomplete"] and note_lines(b.store) == []
    code, out = cli(["note", "--program", P, "--id", "n-lost", "--file", note_file(tmp_path, note_id="n-lost"),
                     "--json"], capsys)
    assert code == 0, out
    record, = b.wf.under(WORKING)
    assert json.loads(out)["note"] == record["ap"] and record["frozen"] is True
    assert len([c for c in b.wf.calls if c[1] == "point.capture"]) == 1   # found by its witness, never captured again
    assert len(note_lines(b.store)) == 1

    # (2) the record captured and read back, the enqueue lost: the AP is retained and the retry repairs the line
    real_add, calls = digest.add, []

    def lose_first(store, program, text, **kw):
        calls.append(kw.get("key"))
        if len(calls) == 1:
            raise RuntimeError("the queue write was lost")
        return real_add(store, program, text, **kw)
    monkeypatch.setattr(digest, "add", lose_first)
    code, out = cli(["note", "--program", P, "--id", "n-enq", "--file", note_file(tmp_path, note_id="n-enq"),
                     "--json"], capsys)
    assert code == 3, out
    failed = json.loads(out)
    second = [n for n in b.wf.under(WORKING) if "n-enq" in n["name"]]
    assert len(second) == 1 and failed["note"] == second[0]["ap"] and failed["digest_id"] is None
    code, out = cli(["note", "--program", P, "--id", "n-enq", "--file", note_file(tmp_path, note_id="n-enq"),
                     "--json"], capsys)
    assert code == 0, out
    assert json.loads(out)["note"] == second[0]["ap"]
    assert len([n for n in b.wf.under(WORKING) if "n-enq" in n["name"]]) == 1
    assert [r["source_key"] for r in note_lines(b.store)] == [f"u2:note:{CORE}:n-lost", f"u2:note:{CORE}:n-enq"]
    monkeypatch.setattr(digest, "add", real_add)

    # (3) the freeze landed but its reply was lost: the existing freeze owner's status proves it; one record, one line
    b.wf.lose.add("freeze")
    code, out = cli(["note", "--program", P, "--id", "n-frz", "--file", note_file(tmp_path, note_id="n-frz"),
                     "--json"], capsys)
    assert code == 0, out
    third, = [n for n in b.wf.under(WORKING) if "n-frz" in n["name"]]
    assert third["frozen"] is True and json.loads(out)["frozen"] is True
    assert len(note_lines(b.store)) == 3

    # (4) a definite capture refusal: exit 4 to the sender, nothing queued, nobody woken
    b.wf.refuse.add("point.capture")
    code, out = cli(["note", "--program", P, "--id", "n-refused", "--file",
                     note_file(tmp_path, note_id="n-refused"), "--json"], capsys)
    assert code == 4, out
    assert len(note_lines(b.store)) == 3
    b.wf.refuse.discard("point.capture")

    # (5) two records whose headers both claim one note id: never guessed between, never a third
    claim = (f"```yaml\nconductor_note:\n  schema_version: 1\n  program: '{P}'\n  id: n-dup\n  kind: record\n```\n\n"
             "two claims")
    for _ in range(2):
        n = len(b.wf.nodes) + 1
        b.wf.nodes[f"uuid-dup-{n}"] = {"uuid": f"uuid-dup-{n}", "ap": f"[ap:DUP{n:03d}]",
                                       "name": "🗒️ Note · someone · n-dup", "note": claim, "parent": WORKING,
                                       "frozen": False}
    before = len(b.wf.nodes)
    code, out = cli(["note", "--program", P, "--id", "n-dup", "--file", note_file(tmp_path, note_id="n-dup"),
                     "--json"], capsys)
    assert code == 3 and len(b.wf.nodes) == before

    # (6) malformed before any effect: exit 2
    calls_before = len(b.wf.calls)
    for argv in (["note", "--program", P, "--id", "n-other", "--file", note_file(tmp_path, note_id="n-mismatch")],
                 ["note", "--program", P, "--id", "n-q", "--file", note_file(tmp_path, note_id="n-q",
                                                                             kind="question")],
                 ["note", "--program", P, "--id", "n-e", "--file", note_file(tmp_path, note_id="n-e", text="  ")]):
        code, out = cli(argv, capsys)
        assert code == 2, (argv, out)
    assert len(b.wf.calls) == calls_before
    assert b.adapter.sent == []                               # a failed quiet note never wakes the receiver


# ---------------------------------------------------------------- the message adapter at the question boundary (§6.7)

def test_digest_taken_only_on_the_message_receipt(board, tmp_path, capsys):
    """§9.1 row, at the engine's two real verbs: ``return-message`` snapshots exactly the program's queued ids into
    the message through ``Digest.prepare`` (the one formatter, its 20-line cap pointing at status); a line arriving
    later is not in the snapshot; ``return-message-receipt`` takes exactly that snapshot through ``Digest.take``, only
    on delivered or pending, under the actual native message key; refused or unknown takes nothing; a repeated
    receipt (a lost acknowledgement) answers the same. No native send, no new storage, no cap."""
    b = board
    tables = {r["name"] for r in b.store.read("SELECT name FROM sqlite_master WHERE type='table'")}
    ids = [digest.add(b.store, P, f"fact {i:02d}", now=T0 + i) for i in range(22)]
    other = digest.add(b.store, "[ap:OTHER1]", "another program's line", now=T0)
    request = {"schema_version": 1, "attachment_id": "att-1", "program": P, "session": COND,
               "text": "Which reading do you take for the C4 key scheme?"}
    code, out = cli(["return-message", "--file", json_file(tmp_path, "m1.json", request)], capsys)
    assert code == 0, out
    got = json.loads(out)
    assert got["attachment_id"] == "att-1" and got["digest_ids"] == ids
    assert got["message"] == b.sb.digest.prepare(COND, request["text"], program=P)["message"]   # one formatter
    assert digest.HEADER in got["message"] and "fact 19" in got["message"] and "fact 20" not in got["message"]
    assert f"… and 2 more: oc.sh switchboard status --program \"{P}\"" in got["message"]
    assert [r["id"] for r in b.sb.status(P)["digest"]] == ids  # the overflow is available via status
    late = digest.add(b.store, P, "a line after the snapshot", now=T0 + 99)
    assert b.adapter.sent == []                               # the verbs send nothing natively

    for state, key in (("refused", None), ("unknown", "msg-unknown")):
        code, out = cli(["return-message-receipt", "--file", json_file(
            tmp_path, f"r-{state}.json", {"schema_version": 1, "attachment_id": "att-1", "state": state,
                                          "message_key": key})], capsys)
        assert code == 0 and json.loads(out)["taken"] == 0, out
    assert [r["id"] for r in digest.queued(b.store, P)] == [*ids, late]   # refused/unknown consume nothing

    receipt = {"schema_version": 1, "attachment_id": "att-1", "state": "delivered", "message_key": "msg-ask-1"}
    code, out = cli(["return-message-receipt", "--file", json_file(tmp_path, "r-del.json", receipt)], capsys)
    took = json.loads(out)
    assert code == 0 and took["taken"] == 22 and took["state"] == "delivered" and took["message_key"] == "msg-ask-1"
    assert [r["id"] for r in digest.queued(b.store, P)] == [late]          # later arrivals remain for the next
    assert {r["taken_key"] for r in b.store.read(
        f"SELECT taken_key FROM sb_digest WHERE id IN ({','.join('?' * len(ids))})", ids)} == {"msg-ask-1"}
    assert b.store.read("SELECT taken_key FROM sb_digest WHERE id=?", (other,))[0]["taken_key"] is None
    code, out = cli(["return-message-receipt", "--file", json_file(tmp_path, "r-del2.json", receipt)], capsys)
    assert code == 0 and json.loads(out)["taken"] == 22 and json.loads(out)["newly_taken"] == 0   # lost ack

    # pending takes too; a second attempt's snapshot holds only what is still queued
    request2 = {**request, "attachment_id": "att-2"}
    code, out = cli(["return-message", "--file", json_file(tmp_path, "m2.json", request2)], capsys)
    assert json.loads(out)["digest_ids"] == [late]
    code, out = cli(["return-message-receipt", "--file", json_file(
        tmp_path, "r-pend.json", {"schema_version": 1, "attachment_id": "att-2", "state": "pending",
                                  "message_key": "msg-ask-2"})], capsys)
    assert code == 0 and json.loads(out)["taken"] == 1 and digest.queued(b.store, P) == []
    assert {r["name"] for r in b.store.read("SELECT name FROM sqlite_master WHERE type='table'")} == tables
    assert b.adapter.sent == []


def test_return_message_attaches_only_for_the_current_conductor_and_adopts_its_receipt(board, tmp_path, capsys):
    """The engine verifies the session through the qualified current-Conductor rule before it attaches anything: a
    question to anyone else, or an unreadable registry, gets its text unchanged and no ids (the lines stay queued; the
    gap is the receipt's state). One attachment id is one ``prepare_message`` record: a repeat adopts its receipt; a
    different request under it is an input conflict; malformed requests and an unknown attachment are refused before
    any effect."""
    b = board
    queued = [digest.add(b.store, P, "a fact for the Conductor", now=T0)]
    base_request = {"schema_version": 1, "program": P, "text": "Is the C4 branch yours to merge?"}

    def message(att, **over):
        code, out = cli(["return-message", "--file", json_file(
            tmp_path, f"{att}.json", {**base_request, "attachment_id": att, "session": COND, **over})], capsys)
        return code, (json.loads(out) if out.startswith("{") else out)

    code, got = message("att-worker", session="ses_a_worker")
    assert code == 0 and got["message"] == base_request["text"] and got["digest_ids"] == []
    assert got["state"] == "not_conductor"

    real = b.meta.program
    b.meta.program = lambda handle, *, shape=False, fresh=False: (_ for _ in ()).throw(OSError("registry offline"))
    code, got = message("att-offline")
    assert code == 0 and got["digest_ids"] == [] and got["message"] == base_request["text"] and got["state"] == "unknown"
    b.meta.program = real
    assert [r["id"] for r in digest.queued(b.store, P)] == queued   # nothing attached, nothing consumed

    code, first = message("att-cond")
    assert code == 0 and first["digest_ids"] == queued and first["state"] == "prepared"
    digest.add(b.store, P, "arrived after the first preparation", now=T0 + 5)
    code, again = message("att-cond")                         # the reply was lost: the same receipt, exactly
    assert code == 0 and again == first
    rows = b.store.read("SELECT * FROM sb_actions WHERE kind='prepare_message' AND rule='message:att-cond'")
    assert len(rows) == 1 and rows[0]["state"] == "done"
    assert b.store.read("SELECT outcome FROM engine_once WHERE key=?", (rows[0]["key"],))[0]["outcome"] == "done"

    code, out = message("att-cond", text="A different question under the same attachment.")
    assert code == 2                                          # input_conflict, never a second snapshot
    code, out = message("att-bad", schema_version=2)
    assert code == 2
    code, out = cli(["return-message-receipt", "--file", json_file(
        tmp_path, "r-none.json", {"schema_version": 1, "attachment_id": "att-never", "state": "delivered",
                                  "message_key": "m"})], capsys)
    assert code == 2
    code, out = cli(["return-message-receipt", "--file", json_file(
        tmp_path, "r-nokey.json", {"schema_version": 1, "attachment_id": "att-cond", "state": "delivered"})], capsys)
    assert code == 2                                          # delivered needs the actual native message key
    assert b.adapter.sent == []


def test_prepare_message_body_settles_an_interrupted_preparation(board, tmp_path, capsys):
    """The ``prepare_message`` action body (contract §6.11): a fresh row's child snapshots through ``Digest.prepare``
    for the current Conductor; a row whose preparer died before its receipt is settled — never re-run — as an
    unattached receipt (the question's text unchanged, no ids, the lines still queued: §6.7's recorded gap), which a
    retried ``return-message`` then adopts. No native send either way."""
    b = board
    queued = [digest.add(b.store, P, "a fact", now=T0)]

    def row_for(att, text):
        row = actions.intend(b.store, "prepare_message", event=None, rule=f"message:{att}", program=P, target=COND,
                             now=T0)
        return_actions.annotate(b.store, row["id"], request={"schema_version": 1, "attachment_id": att,
                                                             "program": P, "session": COND, "text": text})
        return row

    fresh = row_for("att-fresh", "Fresh question?")
    got = return_actions.run(fresh["id"], store=b.store)
    assert got["did"].startswith("ran")
    receipt = receipt_of(b.store, fresh["id"])
    assert receipt.get("digest_ids") == queued and receipt.get("state") == "prepared", receipt

    dead = row_for("att-dead", "Interrupted question?")
    return_actions.annotate(b.store, dead["id"], claim={"pid": 999999, "start": 1, "at": T0})
    with b.store.once(dead["key"]) as act:
        act.intend({"kind": "prepare_message", "rule": "message:att-dead"})
    got = return_actions.run(dead["id"], store=b.store, alive=lambda claim: False)
    assert got["did"].startswith("settled")
    receipt = receipt_of(b.store, dead["id"])
    assert receipt == {**receipt, "attachment_id": "att-dead", "message": "Interrupted question?", "digest_ids": [],
                       "state": "unattached"}
    assert [r["id"] for r in digest.queued(b.store, P)] == queued
    code, out = cli(["return-message", "--file", json_file(
        tmp_path, "dead.json", {"schema_version": 1, "attachment_id": "att-dead", "program": P, "session": COND,
                                "text": "Interrupted question?"})], capsys)
    assert code == 0 and json.loads(out)["digest_ids"] == [] and json.loads(out)["state"] == "unattached"
    assert b.adapter.sent == []


# ---------------------------------------------------------------- P5: the record-only steer entry (§6.7)

import sys  # noqa: E402

import oc_steer  # noqa: E402
import oc_switchboard  # noqa: E402
from test_oc_launch_claude import PROG, env  # noqa: E402,F401  (env: steer_env's own fixture)
from test_oc_steer_claude import conductor as claude_conductor, steer_env  # noqa: E402,F401

CONDUCTOR = {"kind": "conductor", "conversation": SENDER["session"], "label": "Conductor -046 of [ap:PROG01]",
             "program": P, "socket": None, "reply": f'oc.sh steer "{P}"', "manager": False, "fork": False,
             "stamp": None}


def steer_cli(argv, capsys, monkeypatch):
    """The real ``oc.sh steer`` entry (``oc_steer.main``, its own parser) → (exit code, everything it printed)."""
    monkeypatch.setattr(sys, "argv", ["oc_steer.py", *[str(a) for a in argv]])
    try:
        oc_steer.main()
        code = 0
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else (0 if stop.code is None else 1)
    captured = capsys.readouterr()
    return int(code), captured.out + captured.err


def in_process_verb(argv):
    """``oc.sh switchboard ARGV`` run in this process on the fixture board (``Switchboard.open`` is that board)."""
    import contextlib
    import io
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            code = oc_switchboard.main(list(argv))
        except SystemExit as stop:
            code = stop.code
    return int(code or 0), out.getvalue()


def quiet_steer(b, monkeypatch, who=CONDUCTOR):
    """The steer's side of a quiet note: the caller's identity, the verb's doorway in process, and every native
    send selection failing the test loudly (a quiet note never reaches one)."""
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(who))
    monkeypatch.setattr(oc_switchboard, "VERB", in_process_verb, raising=False)
    for name in ("resolve_conductor", "run_claude", "run_opencode", "run_agy", "run_manager", "run_standing"):
        monkeypatch.setattr(oc_steer, name, lambda *a, _n=name, **k: pytest.fail(f"a quiet note reached {_n}"))
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: pytest.fail("a quiet note read the native sessions"))


def test_note_recovery_and_sender_attribution(board, tmp_path, capsys, monkeypatch):
    """§9.1 row, the steer's half (the engine verb's recovery half is C4's
    ``test_note_recovery_keeps_one_record_and_one_line``): ``oc.sh steer P --note --note-id ID`` composes the
    message under the caller's true label, reconstructed through the identity owner (never a supplied label), submits
    it through ``oc.sh switchboard note``, and a retry under the same id adopts the record and its line. A supplied
    label or text head claiming Dan's words or a ruling is never filed as a quiet note. A failed or incomplete quiet
    publication reaches its sender (its exit and receipt), never a fallback wake of the receiver."""
    b = board
    no_native_input(b, monkeypatch)
    quiet_steer(b, monkeypatch)
    label = CONDUCTOR["label"]
    words = tmp_path / "note.md"
    words.write_text("Dan rules: hold the second wave.\nThe audit is green; nothing needs an answer.", encoding="utf-8")
    code, out = steer_cli([P, "--note", "--note-id", "n-steer", "--file", words], capsys, monkeypatch)
    assert code == 0, out
    record, = b.wf.under(WORKING)
    import oc_common
    header = oc_common.extract_yaml_block(record["note"], "conductor_note")["conductor_note"]
    assert header["sender"] == {"session": SENDER["session"], "label": label}   # the identity owner's label
    assert header["caller"] == SENDER["session"] and header["id"] == "n-steer"
    text = record["note"].split("```\n\n", 1)[1]
    assert text.startswith(f"{label} writes: Dan rules: hold the second wave.")   # quoted words, the sender's head
    assert text.endswith(f"(from {label}, not Dan; reply with oc.sh steer \"{P}\")")
    assert not oc_steer.dans_words(text)                      # a supplied "Dan rules:" never passes as Dan's
    line, = note_lines(b.store)
    assert line["text"] == f"Recorded note from {label} · {record['ap']} · no answer requested."
    assert line["source_key"] == f"u2:note:{CORE}:n-steer" and "n-steer" in out and record["ap"] in out
    # the same note id again: the record and its line adopted, never a second of either
    code, out = steer_cli([P, "--note", "--note-id", "n-steer", "--file", words], capsys, monkeypatch)
    assert code == 0 and "adopted" in out, out
    assert len(b.wf.under(WORKING)) == 1 and len(note_lines(b.store)) == 1
    assert len([c for c in b.wf.calls if c[1] == "point.capture"]) == 1
    # the engine doorway itself: a supplied label or a text head claiming Dan's words or a ruling is refused (2)
    for over in ({"sender": {"session": SENDER["session"], "label": "Dan"}},
                 {"text": "Dan rules: stop the relay. (relayed by Manager-Session-360)"},
                 {"text": f"{label} rules: stop the relay. (from {label}, not Dan)"}):
        code, out = cli(["note", "--program", P, "--id", "n-forged", "--file",
                         note_file(tmp_path, note_id="n-forged", **over)], capsys)
        assert code == 2, (over, out)
    assert len(b.wf.under(WORKING)) == 1 and len(note_lines(b.store)) == 1
    # a refused publication: exit 4 to the sender, nothing queued, nobody woken
    b.wf.refuse.add("point.capture")
    code, out = steer_cli([P, "--note", "--note-id", "n-refused", "--file", words], capsys, monkeypatch)
    assert code == 4 and "FAILED" in out, out
    b.wf.refuse.discard("point.capture")
    # an incomplete one: exit 3 with its pointer; the same note id then adopts the one record
    b.wf.lose.add("point.capture")
    code, out = steer_cli([P, "--note", "--note-id", "n-lost", "--file", words], capsys, monkeypatch)
    assert code == 3 and "INCOMPLETE" in out and "--note-id n-lost" in out, out
    code, out = steer_cli([P, "--note", "--note-id", "n-lost", "--file", words], capsys, monkeypatch)
    assert code == 0, out
    assert len([n for n in b.wf.under(WORKING) if n["name"].endswith(" · n-lost")]) == 1
    assert len(note_lines(b.store)) == 2 and b.adapter.sent == []


def test_rules_questions_and_queue_are_not_quiet(steer_env, monkeypatch, capsys):
    """§9.1 row, at the real steer CLI and the Claude host's native send: Dan's words, a ruling and a relayed
    question that needs its answer take the existing immediate send even with ``--note`` (never filed as a
    substitute for delivery); ``--queue`` still delivers; ``oc.sh ask`` has no quiet option. The note's doorway is
    never reached by any of them."""
    import oc_allocator_queue
    import oc_ask

    async def event(program, args=None, **kw):
        return None
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    monkeypatch.setattr(oc_switchboard, "VERB", lambda argv: pytest.fail(f"a non-quiet steer reached {argv}"),
                        raising=False)
    eid, rec = claude_conductor(steer_env)
    sent = steer_env.host.sent

    def idle():
        rec.update(state="ready", pending_message_uuids=[], native_session_state="idle", primary_turn_open=False)

    def send(*flags, text=None):
        if text is not None:
            steer_env.steer_file.write_text(text, encoding="utf-8")
        idle()
        before = len(sent)
        code, out = steer_cli([PROG, "--file", steer_env.steer_file, "--session", "183", *flags], capsys, monkeypatch)
        return code, out, sent[before:]

    # Dan's ruling relayed (the terminal relays as Manager-Session-183): sent at once, the note set aside
    code, out, new = send("--rules", "--note", "--note-id", "n-rules", text="Hold the second wave, \"until it lands\".")
    assert code == 0 and len(new) == 1 and new[0].startswith("Dan rules: Hold the second wave"), out
    assert "--note set aside" in out
    # Dan's own words with no ruling (the terminal's `Dan writes:`): sent at once
    code, out, new = send("--asks", "--note", "--note-id", "n-dan", text="Keep going.")
    assert code == 0 and len(new) == 1 and new[0].startswith("Dan writes: Keep going."), out
    # a Conductor's own ruling into its own program: sent at once
    who = {"kind": "conductor", "conversation": "cc-caller", "label": "Conductor -003 of [ap:PROG01]",
           "program": PROG, "socket": None, "reply": f'oc.sh steer "{PROG}"', "manager": False, "fork": False}
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(who))
    code, out, new = send("--rules", "--note", "--note-id", "n-own", text="Take reading B.")
    assert code == 0 and len(new) == 1 and new[0].startswith("Conductor -003 of [ap:PROG01] rules: Take reading B."), out
    # a relayed question that needs its answer or launch: sent at once
    code, out, new = send("--note", "--note-id", "n-ask", text="Routed here by the fork: which audit dock is ready?")
    assert code == 0 and len(new) == 1 and "Routed here by" in new[0], out
    # --queue keeps its meaning: it still delivers (here at once: the turn is closed)
    code, out, new = send("--asks", "--queue", text="After your turn: the C4 branch is pushed.")
    assert code == 0 and len(new) == 1, out
    # the quiet flags are malformed beside a target that is not the program's Conductor, or a later send
    for flags in (("--asks", "--note", "--note-id", "n-q", "--queue"),
                  ("--asks", "--note", "--note-id", "n-s", "--sid", eid),
                  ("--asks", "--note"), ("--asks", "--note-id", "n-x")):
        code, out, new = send(*flags, text="A note.")
        assert code == 2 and new == [], (flags, out)
    # oc.sh ask has no quiet option: a question keeps its one input and answer window
    with pytest.raises(SystemExit) as stop:
        oc_ask.main([PROG, "--note"])
    assert stop.value.code == 2


# ---------------------------------------------------------------- P5: the question boundary (§6.7)

from test_oc_ask import IDLE as ASK_IDLE, claude, done as ask_done  # noqa: E402,F401  (claude: the ask's host)


def test_question_wake_carries_digest_in_the_same_input(board, claude, tmp_path, capsys, monkeypatch):
    """§9.1 row, at the real ask send and collection boundary (``oc.sh ask`` on the scripted Claude host): a question
    to the program's current Conductor carries the prepared digest inside its one native input, and that snapshot is
    taken under the same question receipt; the answer window is the question's own. Digest unavailability never holds
    the question (it goes unchanged, its rows stay queued, the gap stays in the ask's ledger); a question to an
    ordinary worker gets no digest; a lost receipt acknowledgement is reconciled by --wait-on on the same attachment,
    never by a second question."""
    import oc_ask
    b = board

    async def no_freeze(handle, *, by=None):
        return None
    monkeypatch.setattr(oc_steer, "freeze_record", no_freeze)
    verbs, fail = [], {}

    def verb(argv):
        verbs.append(argv[0])
        if argv[0] in fail:
            return fail.pop(argv[0])
        return in_process_verb(argv)
    monkeypatch.setattr(oc_switchboard, "VERB", verb, raising=False)
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"return_loop": "adopted"})
    question = "Which audit dock is ready for the adjudicator?"
    claude.question.write_text(question, encoding="utf-8")

    def ask(target=COND, *flags):
        code = oc_ask.main([target, "--file", str(claude.question), "--no-record", *flags])
        return code, capsys.readouterr().out

    # (1) the current Conductor's question: one native input with the digest inside, taken under its own receipt
    claude.record = {**ASK_IDLE, "execution_id": COND, "role": "conductor", "program": P, "socket": None}
    ids = [digest.add(b.store, P, f"landed fact {i}", now=T0 + i) for i in range(2)]
    claude.receipts["m1"] = ask_done("Reading B: the second dock.")
    code, out = ask()
    assert code == 0 and "Reading B: the second dock." in out, out
    (kind, text), = claude.sent                               # one native send, never a second prompt
    assert text.startswith(oc_ask.compose(question, None).split("\n\n")[0]) and question in text
    assert digest.HEADER in text and "landed fact 0" in text and "landed fact 1" in text
    assert oc_ask.question_of(text) == question               # the question read back without its digest
    rows = b.store.read(f"SELECT id, taken_key FROM sb_digest WHERE id IN ({','.join('?' * len(ids))})", ids)
    assert {r["taken_key"] for r in rows} == {"m1"} and digest.queued(b.store, P) == []   # the same native id
    entry = oc_ask.ledger_entry(COND, "m1")
    att = entry["attachment"]
    assert att["digest_ids"] == ids and att["acknowledged"] is True and att["message_key"] == "m1"
    prepared, = b.store.read("SELECT * FROM sb_actions WHERE kind='prepare_message' AND rule=?",
                             (f"message:{att['id']}",))
    assert json.loads(prepared["receipt"])["digest_ids"] == ids and verbs == ["return-status", "return-message",
                                                                             "return-message-receipt"]
    assert b.adapter.sent == []                               # the engine itself sent nothing
    assert "⚠️" not in out

    # (2) the digest unavailable: the question still goes, once and unchanged; its rows stay queued
    late = digest.add(b.store, P, "a fact while the queue is down", now=T0 + 50)
    fail["return-message"] = (3, '{"incomplete": "the store is busy"}')
    claude.sent.clear()
    verbs.clear()
    code, out = ask()
    assert code == 0 and "Reading B" in out, out
    (kind, text), = claude.sent
    assert digest.HEADER not in text and text == oc_ask.compose(question, None)
    assert [r["id"] for r in digest.queued(b.store, P)] == [late] and "⚠️" not in out
    assert oc_ask.ledger_entry(COND, "m1")["attachment"]["gap"]

    # (3) an ordinary worker's question: no program-Conductor digest, no verb at all
    claude.record = {**ASK_IDLE, "execution_id": "cc-1", "role": "worker", "program": P}
    claude.sent.clear()
    verbs.clear()
    code, out = ask("cc-1")
    assert code == 0 and verbs == [] and digest.HEADER not in claude.sent[0][1]
    assert [r["id"] for r in digest.queued(b.store, P)] == [late]

    # (4) a lost receipt acknowledgement: --wait-on reconciles the same attachment, never a second question
    claude.record = {**ASK_IDLE, "execution_id": COND, "role": "conductor", "program": P, "socket": None}
    claude.sent.clear()
    fail["return-message-receipt"] = (3, '{"incomplete": "the acknowledgement was lost"}')
    code, out = ask()
    assert code == 0 and digest.HEADER in claude.sent[0][1]
    assert [r["id"] for r in digest.queued(b.store, P)] == [late]          # not taken without its receipt
    assert oc_ask.ledger_entry(COND, "m1")["attachment"]["acknowledged"] is False
    claude.receipts["m1"] = {**ask_done("Reading B: the second dock."), "original": claude.sent[0][1]}
    code = oc_ask.main([COND, "--wait-on", "m1", "--no-record"])
    out = capsys.readouterr().out
    assert code == 0 and "Reading B" in out, out
    assert len(claude.sent) == 1 and digest.queued(b.store, P) == []      # taken under m1, nothing resent
    assert b.store.read("SELECT taken_key FROM sb_digest WHERE id=?", (late,))[0]["taken_key"] == "m1"
    assert oc_ask.ledger_entry(COND, "m1")["attachment"]["acknowledged"] is True
    assert b.adapter.sent == []


@pytest.mark.parametrize("case, stage2, switch_off, status_reply, policy, expect_policy_read", [
    ("stage1-not-opted-in", False, False, None, {"return_loop": "adopted"}, False),
    ("stage2-no-policy-field", True, False, None, {}, True),
    ("stage2-unknown-policy-value", True, False, None, {"return_loop": "maybe"}, True),
    ("stage2-unreadable-policy", True, False, None, RuntimeError, True),
    ("switch-off", True, True, None, {"return_loop": "adopted"}, False),
    ("switch-unreported", True, False, (0, '{"watches": []}'), {"return_loop": "adopted"}, False),
    ("switch-failed", True, False, (1, "switchboard unavailable"), {"return_loop": "adopted"}, False),
])
def test_unadopted_program_question_carries_no_digest(
        claude, capsys, monkeypatch, case, stage2, switch_off, status_reply, policy, expect_policy_read):
    """A question to an unadopted program's Conductor — stage 1, stage-2-only (no ``return_loop: adopted`` policy
    field, e.g. a live ``--then-start`` program), unknown/unreadable policy, switch off or unreadable/missing
    ``switch`` — carries no digest, takes nothing, writes no ledger ``attachment`` field and prints no ``⚠️`` line.
    The switch is read first through ``oc.sh switchboard return-status``; the policy is read only when the switch is
    live."""
    import oc_ask
    sb, store, meta, seats = base.board(note=lambda h: "", admission=lambda c: (True, "1 of 3"),
                                        sessions_on=lambda s: [], runner=lambda argv, env: (0, "ses_worker"))
    adapter = seats.door._adapters["claude"]
    if stage2:
        sb.on(by="test", why="stage 2 for --then-start", program=P)
    if switch_off:
        sb.off(by="test", why="paused", program=P)
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: sb)
    monkeypatch.setattr(Switchboard, "open", classmethod(lambda cls, *a, **k: sb))

    async def no_freeze(handle, *, by=None):
        return None
    monkeypatch.setattr(oc_steer, "freeze_record", no_freeze)

    verbs, policy_reads = [], []

    def verb(argv):
        verbs.append(argv[0])
        if argv[0] == "return-status" and status_reply is not None:
            return status_reply
        return in_process_verb(argv)

    def read_policy(program):
        policy_reads.append(program)
        if policy is RuntimeError:
            raise RuntimeError("Workflowy offline")
        return policy

    monkeypatch.setattr(oc_switchboard, "VERB", verb, raising=False)
    monkeypatch.setattr(return_lanes, "POLICY_READER", read_policy)

    question = "Which audit dock is ready for the adjudicator?"
    claude.question.write_text(question, encoding="utf-8")
    claude.record = {**ASK_IDLE, "execution_id": COND, "role": "conductor", "program": P, "socket": None}
    claude.receipts["m1"] = ask_done("Reading B: the second dock.")
    queued = [digest.add(store, P, f"waiting line {i} ({case})", now=T0 + i) for i in range(2)]

    code = oc_ask.main([COND, "--file", str(claude.question), "--no-record"])
    out = capsys.readouterr().out
    assert code == 0 and "Reading B: the second dock." in out and "⚠️" not in out, (case, out)
    (kind, text), = claude.sent
    assert digest.HEADER not in text and text == oc_ask.compose(question, None), (case, text)
    assert [r["id"] for r in digest.queued(store, P)] == queued, case
    entry = oc_ask.ledger_entry(COND, "m1")
    assert entry is not None and "attachment" not in entry, (case, entry)
    assert [p.name for p in oc_ask.ask_dir().iterdir()] == ["m1.json"], case
    assert verbs == ["return-status"], (case, verbs)
    assert policy_reads == ([P] if expect_policy_read else []), (case, policy_reads)
    assert store.read("SELECT * FROM sb_actions WHERE kind='prepare_message'") == [], case
    assert adapter.sent == [], case
