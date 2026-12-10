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
    program's 📁 Working notes, its mailbox live; ``oc.sh switchboard`` opens this very board."""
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
    mail = live_mail(sb)
    return NS(sb=sb, store=store, meta=meta, seats=seats, adapter=adapter, wf=wf, mail=mail)


def live_mail(sb):
    """The board's mailbox at the live cutover (P1's one gate), injected the way ``oc_switchboard`` wires it."""
    from engine.msg import Mail
    Mail.ensure(sb.store)
    with sb.store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=1, text_value='live' WHERE key='cutover_state'")
    mail = Mail(sb.store, sb.seats, door=getattr(sb.seats, "door", None))
    sb.mail = mail
    return mail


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


def test_note_double_rejects_uuid5_invocation_id_before_creating_a_node():
    import asyncio
    wf = FakeWorkflowy()
    bad_v5 = "nxi1-" + str(uuid.uuid5(uuid.NAMESPACE_URL, "opencode-companion/u2/u2:note:PROG01:n-1/capture"))
    with pytest.raises(ValueError, match="invalid Workflowy invocation_id"):
        asyncio.run(wf.call("anchor", "point.capture", {"parent_handle": WORKING, "name": "x", "content": "y"},
                            invocation_id=bad_v5))
    assert wf.nodes == {} and wf.calls == []


# ---------------------------------------------------------------- the message adapter at the question boundary (§6.7)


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


# ---------------------------------------------------------------- P5: the question boundary (§6.7)

from test_oc_ask import IDLE as ASK_IDLE, claude, done as ask_done  # noqa: E402,F401  (claude: the ask's host)


# ---------------------------------------------------------------- W2-B Chain 1 Track C: the note's real Mail rows


def test_note_pre_cutover_exits_75_before_any_workflowy_capture(board, capsys, tmp_path):
    """WO-7: the note verb checks the mailbox live before it captures or freezes; pre-cutover it exits 75 and
    records and queues nothing."""
    b = board
    b.sb.mail = None                        # the CLI builds its own mailbox, still at (0, 'pre_cutover')
    with b.store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=0, text_value='pre_cutover' WHERE key='cutover_state'")
    code, out = cli(["note", "--program", P, "--id", "n-1", "--file", note_file(tmp_path)], capsys)
    assert code == 75 and "NOT LIVE" in out
    assert b.wf.writes() == [] and b.wf.nodes == {}
    assert b.store.read("SELECT * FROM msg_messages") == []


def test_note_live_captures_freezes_and_queues_a_with_next_mail_row(board, capsys, tmp_path):
    """§6.7 live: the record is captured, read back and frozen, and its one line is a real note/with_next row whose
    about names the record AP."""
    b = board
    assert b.mail.cutover_status() == (1, "live")
    code, out = cli(["note", "--program", P, "--id", "n-1", "--file", note_file(tmp_path)], capsys)
    assert code == 0, out
    assert "queued as Mail M-" in out and "(with_next)" in out and "frozen" in out
    msg, = b.store.read("SELECT * FROM msg_messages")
    assert (msg["kind"], msg["when"], msg["recipient"], msg["about"], msg["state"]) == (
        "note", "with_next", f"program:{P}", "note:[ap:NOTE01]", "pending")
    assert f"M-{msg['id']}" in out
    assert msg["body"] == f"Recorded note from {SENDER['label']} · [ap:NOTE01] · no answer requested."
    assert any((f, v) == ("anchor", "point.capture") for f, v, *_ in b.wf.calls)
    assert any((f, v) == ("node", "freeze") for f, v, *_ in b.wf.calls)
    assert b.store.read("SELECT * FROM sb_digest") == []


def test_note_retry_under_the_same_id_adopts_the_mail_row_and_record(board, capsys, tmp_path):
    """A repeat of the same note id adopts its message row and its record: one node, one row, no second line."""
    b = board
    path = note_file(tmp_path)
    first, first_out = cli(["note", "--program", P, "--id", "n-1", "--file", path], capsys)
    second, second_out = cli(["note", "--program", P, "--id", "n-1", "--file", path], capsys)
    assert (first, second) == (0, 0), (first_out, second_out)
    assert "adopted" in second_out and "queued as Mail M-" in second_out
    assert len(b.store.read("SELECT * FROM msg_messages")) == 1
    assert len([n for n in b.wf.nodes.values() if n["parent"] == WORKING]) == 1
    assert b.store.read("SELECT * FROM sb_digest") == []
