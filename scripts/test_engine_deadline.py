"""The keeper's deadline on its Workflowy daemon calls ([ap:5URDDL], on contract [ap:PDMPM4]): one keeper pass that
cannot reach Workflowy ends, says so and leaves what needs Workflowy to the next pass, which tries again; the duties
that need no Workflowy answer still run in it; a reached Workflowy is unchanged; nothing is decided from a missing
answer. Through the real pass path ([ap:RVDI86]): the keeper's own Meta, Switchboard and Seats, the production records
adapter and mirror door, and the three real client adapters, against a synthetic daemon that answers its handshake
but hangs a tool call (keep-alive pings and never a reply, as the daemon does while it retries Workflowy's 502s) or
answers it HTTP 502."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

import pytest

import oc_common
import oc_view
import workflowy_invocation as I
from engine.keeper import WORKFLOWY, Keeper
from engine.meta import index
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, WorkflowyRecords
from engine.seats import batch, recover
from engine.switchboard import Switchboard, checks, mirror
from test_engine_seats import B, C, FakeStarter, wired

T0 = 1_800_000_000.0
M = 60.0
DEADLINE = 2.0
SLACK = 6.0        # an abandoned call's cancellation and its client's close, at most (CANCEL_GRACE and a little)
PROGRAM, ROOT = "[ap:PROGA1]", "0f0f0f0f-0000-4000-8000-000000000001"
OTHER, OTHER_ROOT = "[ap:PROGB2]", "0f0f0f0f-0000-4000-8000-000000000002"


# ------------------------------------------------------------------ a synthetic daemon (the MCP wire only)

class Daemon:
    """Its handshake, notifications and session close always answer; each ``tools/call`` answers as ``mode`` says:
    ``ok`` (a note, a UUID, a write's success), ``hang`` (keep-alive pings, never a reply) or ``502``."""

    def __init__(self, mode: str = "ok"):
        self.mode = mode
        self.calls: list[tuple[str, str]] = []
        self.release = threading.Event()

    def mode_for(self, family: str, verb: str) -> str:
        """How this call answers: ``mode`` for every call here (a subclass may answer some calls from its cache)."""
        return self.mode

    def reply(self, family: str, verb: str, params: dict) -> dict:
        if (family, verb) == ("node", "read"):
            handle = params.get("node_handle")
            return {"content": [{"type": "text", "text": f"{handle} PROGRAM · a test program #prog-root\nits note"}]}
        if (family, verb) == ("node", "resolve"):
            uuid = ROOT if params.get("node_handle") == PROGRAM else OTHER_ROOT
            payload = {"short": uuid[:8], "uuid": uuid, "ap_id": params.get("node_handle")}
        else:
            payload = {"success": True}
        return {"content": [{"type": "text", "text": json.dumps(payload)}], "structuredContent": payload}


@contextmanager
def serving(daemon: Daemon):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def answer(self, status, body=b"", *, session=None):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if session:
                self.send_header("Mcp-Session-Id", session)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.answer(405)

        def do_DELETE(self):
            self.answer(204)

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = request["method"]
            if method == "initialize":
                reply = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                         "serverInfo": {"name": "synthetic-daemon", "version": "1"},
                         "_meta": {I.META_KEY: {"protocol": 1}}}
                self.answer(200, json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": reply}).encode(),
                            session="session-1")
                return
            if method.startswith("notifications/"):
                self.answer(202)
                return
            if method == "tools/list":   # the SDK clients list the tools once to check a structured result
                self.answer(200, json.dumps({"jsonrpc": "2.0", "id": request["id"],
                                             "result": {"tools": []}}).encode())
                return
            if method != "tools/call":
                self.answer(200, json.dumps({"jsonrpc": "2.0", "id": request["id"],
                                             "error": {"code": -32601, "message": "Method not found"}}).encode())
                return
            name, args = request["params"]["name"], request["params"]["arguments"]
            params = args.get("params") or {}
            params = json.loads(params) if isinstance(params, str) else params
            daemon.calls.append((name, args["verb"]))
            mode = daemon.mode_for(name, args["verb"])
            if mode == "502":
                self.answer(502, b"Bad Gateway")
                return
            if mode == "hang":   # the daemon sits in its own retries: pings, and never a reply
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                while not daemon.release.wait(0.1):
                    try:
                        self.wfile.write(b": ping\r\n\r\n")
                        self.wfile.flush()
                    except OSError:
                        return
                return
            reply = daemon.reply(name, args["verb"], params)
            self.answer(200, json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": reply}).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/mcp"
    finally:
        daemon.release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def daemon(monkeypatch):
    found = Daemon()
    monkeypatch.setattr(oc_view, "_token", lambda: "synthetic-only-no-credentials")
    with serving(found) as url:
        monkeypatch.setattr(oc_view, "_mcp_url", lambda: url)
        monkeypatch.setattr(oc_common, "_mcp_url", lambda: url)
        yield found


ADAPTERS = {"http": lambda: oc_common.WorkflowyHTTP(), "sdk": lambda: oc_view.Workflowy(lightweight=True),
            "fastmcp": lambda: oc_view.Workflowy()}


def read_with(kind: str):
    async def read():
        async with ADAPTERS[kind]() as wf:
            return await wf.call("node", "read", {"node_handle": PROGRAM})
    return asyncio.run(read())


# ------------------------------------------------------------------ 1 · each real adapter, inside and outside a pass

@pytest.mark.parametrize("mode", ["hang", "502"])
@pytest.mark.parametrize("kind", list(ADAPTERS))
def test_inside_a_pass_a_call_with_no_answer_ends_by_its_deadline_and_every_later_call_is_refused_at_once(
        daemon, kind, mode):
    pytest.importorskip("fastmcp" if kind == "fastmcp" else "mcp") if kind != "http" else None
    daemon.mode = mode
    reach = I.PassDeadline(DEADLINE)
    with I.pass_deadline(reach):
        began = time.monotonic()
        with pytest.raises(I.WorkflowyUnreachable) as lost:
            read_with(kind)
        took = time.monotonic() - began
        made = len(daemon.calls)
        with pytest.raises(I.WorkflowyUnreachable, match="not made"):   # the rest of the pass: no daemon at all
            read_with(kind)
    assert DEADLINE <= took < DEADLINE + SLACK
    assert reach.first == f"no answer to node read within {DEADLINE:g} s" and reach.misses == 2
    assert not lost.value.outcome_unknown                               # a read: nothing may have landed
    assert made >= 1 and len(daemon.calls) == made                       # the refused call never reached the daemon
    assert ADAPTERS[kind]()._deadline is None                           # outside a pass: no deadline, as before


@pytest.mark.parametrize("kind", list(ADAPTERS))
def test_a_reached_daemon_answers_inside_a_pass_exactly_as_outside_it(daemon, kind):
    pytest.importorskip("fastmcp" if kind == "fastmcp" else "mcp") if kind != "http" else None
    outside = read_with(kind)
    reach = I.PassDeadline(DEADLINE)
    with I.pass_deadline(reach):
        inside = read_with(kind)
    assert inside == outside and inside.startswith(f"{PROGRAM} PROGRAM")
    assert reach.first is None and reach.misses == 0


def test_a_write_abandoned_in_flight_says_its_outcome_is_unknown(daemon):
    daemon.mode = "hang"

    async def edit():
        async with oc_common.WorkflowyHTTP() as wf:
            return await wf.call("node", "edit", {"node_handle": "mirror-node", "note": "x"})
    with I.pass_deadline(I.PassDeadline(DEADLINE)):
        with pytest.raises(I.WorkflowyUnreachable) as lost:
            asyncio.run(edit())
    assert lost.value.outcome_unknown and lost.value.what == "node edit"


# ------------------------------------------------------------------ 2 · the real pass path

def a_keeper(s, journal: MemoryJournal, **world) -> Keeper:
    """The keeper with its own Meta (the production records adapter, through the synthetic daemon; the Catalog and
    OpenCode in memory), its own Switchboard (the production mirror door) and its own Seats on a fake backend."""
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": journal, "records": WorkflowyRecords()}
    world = {"meta": {"feeds": feeds}, "ready": lambda: None, "gone": lambda session: False,
             "seats": {"recover": {"alive": lambda session: (True, "alive", None), "wall": lambda *a: None}}, **world}
    return Keeper(s.store, s, boot_at=None, world=world, deadline=DEADLINE)


def tracked(s, *programs) -> None:
    """Programs Meta already indexes, each with its root's UUID (what the write journal names)."""
    index.ensure(s.store)
    with s.store.write("meta") as tx:
        for handle, root in programs:
            index.put_program(tx, {"handle": handle, "core": handle[4:-1], "root_id": root, "name": "a test program",
                                   "kind": "quick", "registry": [], "read_at": T0, "version": 0, "updated_at": T0})


def journal_cursor(s) -> str | None:
    return (index.cursors(s.store).get("workflowy") or {}).get("cursor")


@pytest.mark.parametrize("mode", ["hang", "502"])
def test_a_pass_that_cannot_reach_workflowy_ends_says_so_still_wakes_the_allocator_and_the_next_pass_retries(
        daemon, mode):
    pytest.importorskip("mcp")
    s, backend = wired()
    s.hand_over("allocator", to=B, now=T0)                  # its wake is due an hour on, and needs no Workflowy answer
    tracked(s, (PROGRAM, ROOT), (OTHER, OTHER_ROOT))
    journal = MemoryJournal()
    k = a_keeper(s, journal)
    first = k.run_pass(T0 + 1)                              # reached, nothing to read yet: the journal's end is noted
    assert WORKFLOWY not in first["errors"] and journal_cursor(s) == "memory:0"
    journal.append({"target": ROOT, "outcome": "accepted", "kind": "edit"})        # both roots were written to
    journal.append({"target": OTHER_ROOT, "outcome": "accepted", "kind": "edit"})

    daemon.mode = mode                                      # Workflowy stops answering
    began = time.monotonic()
    lost = k.run_pass(T0 + 60 * M)
    took = time.monotonic() - began
    assert took < DEADLINE + SLACK                          # it ended: no sitting through the daemon's retries
    assert lost["errors"][WORKFLOWY] == [f"unreachable: no answer to node read within {DEADLINE:g} s; 1 later call(s) "
                                         "this pass not made; what needs it waits for the next pass"]
    assert any("could not reach Workflowy" in e for e in lost["errors"]["meta"])
    assert journal_cursor(s) == "memory:0"                  # the lines are kept, never skipped
    assert {c for c in daemon.calls} <= {("node", "read")}  # the second root's read was never made (one wait a pass)
    assert any(line.startswith("allocator:wake") or "allocator" in line for line in lost["steps"]["seats"])
    assert [m["session"] for m in backend.sent] == [B]      # the duty that needs no Workflowy answer ran in that pass
    beat = k.heartbeat()
    assert beat["errors"][WORKFLOWY] == lost["errors"][WORKFLOWY]   # said where `oc.sh engine status` reads it

    daemon.mode = "ok"                                      # it answers again: the next pass reads what was left
    back = k.run_pass(T0 + 61 * M)
    assert WORKFLOWY not in back["errors"] and "meta" not in back["errors"]
    assert journal_cursor(s) == "memory:2"
    assert index.program(s.store, PROGRAM)["read_at"] == T0 + 61 * M
    assert index.program(s.store, OTHER)["read_at"] == T0 + 61 * M


def test_the_mirror_write_through_the_stdlib_client_is_abandoned_with_its_pings_still_coming(daemon):
    s, _ = wired()
    journal = MemoryJournal()
    k = a_keeper(s, journal)
    k.run_pass(T0)
    mirror.ensure(s.store)
    with s.store.write("sb") as tx:                         # a mirror node whose armed set changed: one node.edit due
        tx.execute("INSERT INTO sb_mirror(program, node, armed_fingerprint, done_through) VALUES (?,?,?,?)",
                   (PROGRAM, "mirror-node", "an older fingerprint", 0))
    daemon.mode = "hang"
    began = time.monotonic()
    report = k.run_pass(T0 + 5)
    assert time.monotonic() - began < DEADLINE + SLACK
    assert report["errors"][WORKFLOWY][0].startswith(f"unreachable: no answer to node edit within {DEADLINE:g} s")
    assert any("tell: WorkflowyUnreachable" in e for e in report["errors"]["switchboard"])
    row = s.store.read("SELECT armed_fingerprint FROM sb_mirror WHERE program=?", (PROGRAM,))
    assert row[0]["armed_fingerprint"] == "an older fingerprint"          # unwritten: the next pass writes it
    daemon.mode = "ok"
    again = k.run_pass(T0 + 10)
    assert WORKFLOWY not in again["errors"] and any("mirror written" in line for line in again["steps"]["switchboard"])


# ------------------------------------------------------------------ 3 · nothing decided from a missing answer

def test_a_check_that_could_not_reach_workflowy_decides_nothing():
    reach = I.PassDeadline(DEADLINE)

    def unreadable(handle):
        raise reach.expire("node read")

    def swallowed(handle):                                  # a reader below that turned it into a silence
        try:
            unreadable(handle)
        except I.WorkflowyUnreachable:
            return ""
    commitment = {"author_socket": "[ap:AUTH01]", "socket": "NEXT01"}
    with I.pass_deadline(reach):
        for note in (unreadable, swallowed):
            ctx = checks.Ctx(None, None, T0, commitment=commitment, world={"note": note})
            with pytest.raises(I.WorkflowyUnreachable):
                checks.run(["report_says_clear"], ctx)
    ctx = checks.Ctx(None, None, T0, commitment=commitment, world={"note": lambda handle: ""})
    assert checks.run(["report_says_clear"], ctx)[0] == "report_says_clear"   # outside a pass: doubt fails, as before


def test_an_event_a_rule_could_not_read_for_is_matched_again_next_pass_and_the_cursor_never_skips_it(monkeypatch):
    s, _ = wired()
    sb = Switchboard(s.store, s, None)
    sb.step(T0)                                             # the journal's end: history is never acted on
    ids = [s.store.event("meta", "seat.ended", session=f"ses_{n}", program=PROGRAM, at=T0 + n) for n in (1, 2, 3)]
    reach, seen = I.PassDeadline(DEADLINE), []

    def match(self, e, now, world):
        seen.append(e["id"])
        if e["id"] == ids[1] and reach.first is None:
            raise reach.expire("node read")
        return []
    monkeypatch.setattr(Switchboard, "_match", match)
    with I.pass_deadline(reach):
        report = sb.step(T0 + 5)
    assert seen == ids[:2] and any(f"events from {ids[1]} wait" in e for e in report["errors"])
    assert int(s.store.read("SELECT value FROM sb_cursor WHERE name='events'")[0]["value"]) == ids[0]
    with I.pass_deadline(I.PassDeadline(DEADLINE)):
        sb.step(T0 + 10)
    assert seen == ids[:2] + ids[1:]                        # the held event and the one after it, once each
    assert int(s.store.read("SELECT value FROM sb_cursor WHERE name='events'")[0]["value"]) == ids[2]


def test_a_relay_that_could_not_reach_workflowy_leaves_the_batch_for_the_next_pass_and_a_delivered_one_counts():
    from test_engine_batch import a_sent_batch, advance, answered, seated
    body = {"sender": "Conductor -001 of [ap:PROG01]", "program": "[ap:PROG01]", "summary": "Run the check"}
    calls = []

    def lost(**line):                                        # Workflowy unreachable while resolving its Conductor
        calls.append(line)
        I.current_pass_deadline().expire("node read")
        return 1, "UNKNOWN: its program could not be read now (Workflowy unreachable). NOT SENT."

    s, _ = seated()
    n = a_sent_batch(s, body)
    at = 1_000_000.0 + 902
    advance(s, at, reader=answered("B0001.1 → [ap:PROG01]: Run the check and report."))
    with I.pass_deadline(I.PassDeadline(DEADLINE)):
        with pytest.raises(I.WorkflowyUnreachable):
            advance(s, at + 1, relay=lost)
    from engine.seats import queue
    doc = queue.read(s.store, "inbox")
    assert doc["batches"]["B0001"]["state"] == "replied" and doc["items"][str(n)]["state"] != "relayed"
    with I.pass_deadline(I.PassDeadline(DEADLINE)):         # reached again: the line goes, once
        assert advance(s, at + 2, relay=lambda **line: (0, "📨 recorded")) == \
            "B0001 settled: 1 sent, 0 noted, 0 failed, 0 still open"
    assert len(calls) == 1 and queue.read(s.store, "inbox")["items"][str(n)]["state"] == "relayed"

    def unrecorded(**line):                                   # it went out; only its record could not be written
        I.current_pass_deadline().expire("anchor point.capture")
        return 1, f"✅ acknowledged\n❌ --record failed: Workflowy unreachable  ({batch.DELIVERED}; reconcile the record)"
    s, _ = seated()
    n = a_sent_batch(s, body)
    advance(s, at, reader=answered("B0001.1 → [ap:PROG01]: Run it."))
    with I.pass_deadline(I.PassDeadline(DEADLINE)):
        assert advance(s, at + 1, relay=unrecorded) == ("B0001 settled: 1 sent, 0 noted, 0 failed, 0 still open, "
                                                        "1 delivered with no record (record debt)")
    assert queue.read(s.store, "inbox")["items"][str(n)]["state"] == "relayed"   # never relayed a second time


def test_a_recovery_that_could_not_reach_workflowy_records_no_attempt_and_tells_nobody():
    class Unreachable(FakeStarter):
        def template(self, role):
            raise I.WorkflowyUnreachable(f"Workflowy unreachable: no answer to node read within {DEADLINE:g} s",
                                         what="node read")
    s, backend = wired()
    s.hand_over("allocator", to=B, now=T0)
    starter = Unreachable(C)
    said = recover.step(s, now=T0 + M, alive=lambda session: (False, "its OpenCode session is gone", None),
                        wall=lambda *a: None, starter=starter)
    assert said == [f"allocator: Allocator-001 its OpenCode session is gone; recovery waits: Workflowy unreachable: "
                    f"no answer to node read within {DEADLINE:g} s"]
    assert recover.attempts(s.store, "allocator") == [] and starter.starts == [] and backend.sent == []
    assert s.holder("allocator").session == B
