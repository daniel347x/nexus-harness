"""The keeper's bound on its Claude host calls (Desk-316, diagnosis [ap:8XLKJQ]): on 2026-12-06 a stalled Claude host held
one keeper pass for 14 minutes inside the inbox batch's relay (``_settle`` → ``_relay_one`` → ``relay_send`` →
``oc_steer.run_claude`` → ``oc_claude.steer``), freezing the inbox, the rings and the allocator's wakes with it. A Claude
host call made inside a pass now gets the pass's own per-call bound (``PassDeadline``'s Claude host leg, through
``oc_backend.HostConnection``): a call with no answer ends at it, every later host call of that pass is refused at once,
the pass ends and says so, and the next pass tries again. Nothing is resent: a line that was not sent waits whole for
the next pass with its key free; one that was handed over keeps its receipt id.

Through the real relay path (``batch._relay`` → ``oc_inbox_agent.relay_send`` → ``oc_steer.run`` → ``run_claude``)
against a Claude host on a private socket that accepts connections and never answers the methods it is told to stall
(the real ``claude_headless.client.Client`` underneath); only Workflowy, OpenCode and the caller's identity are stubbed."""
from __future__ import annotations

import json
import shutil
import socket
import struct
import tempfile
import threading
import time
from pathlib import Path

import pytest

import oc_backend
import oc_claude
import oc_steer
import workflowy_invocation as I
from engine.keeper import Keeper
from engine.seats import queue
from test_engine_batch import LINE, PROGRAM, T0, a_sent_batch, advance, answered, seated
from test_engine_keeper import memory_feeds

BOUND = 1.0        # the test pass's per-call bound (production: WORKFLOWY_DEADLINE, 25 s)
SLACK = 4.0        # the relay's own work around the bound, at most
CONDUCTOR = "cc-c0c0c0c0-0000-4000-8000-0000000000c0"
HOST_KEY = "claude host"   # the pass's error key for the Claude host leg (engine.keeper.CLAUDE_HOST)
HEALTH = {"protocol_version": 1, "seat_interface": 1, "implemented": ["send", "steer", "receipt"]}
ITEM = {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "Run the check",
        "reply": f'oc.sh steer "{PROGRAM}" --sid {CONDUCTOR}'}


# ------------------------------------------------------------------ a Claude host on a private socket

class StalledHost:
    """The host's wire (8-byte length, JSON envelope) on a private socket. Every method answers as the host does,
    except those in ``hang``: their request is read and never answered (a stalled host: the connection is accepted,
    no reply comes) until the host is released. ``delay`` slows every answer by that many seconds."""

    def __init__(self, path: Path, record: dict):
        self.path, self.record = path, record
        self.hang: set[str] = set()
        self.delay = 0.0
        self.calls: list[str] = []
        self.steers: list[dict] = []
        self.release = threading.Event()
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(path))
        self.sock.listen(64)
        self.sock.settimeout(.05)
        self.handlers: list[threading.Thread] = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.release.is_set():
            try:
                connection, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            handler = threading.Thread(target=self._handle, args=(connection,), daemon=True)
            self.handlers.append(handler)
            handler.start()

    def _handle(self, connection):
        with connection:
            connection.settimeout(5)
            try:
                header = self._exact(connection, 8)
                request = json.loads(self._exact(connection, struct.unpack("!Q", header)[0]))
            except (OSError, ValueError, struct.error):
                return
            method, params = request["method"], request.get("params") or {}
            self.calls.append(method)
            if method in self.hang:
                self.release.wait()   # never answered: the connection closes only when the host is released
                return
            if self.delay:
                self.release.wait(self.delay)
            body = json.dumps(self.answer(method, params)).encode()
            try:
                connection.sendall(struct.pack("!Q", len(body)) + body)
            except OSError:
                pass   # the caller gave up at its bound

    @staticmethod
    def _exact(connection, length):
        data = bytearray()
        while len(data) < length:
            chunk = connection.recv(length - len(data))
            if not chunk:
                raise OSError("closed")
            data.extend(chunk)
        return bytes(data)

    def answer(self, method: str, params: dict) -> dict:
        if method == "health":
            return {"ok": True, "result": HEALTH}
        if method == "state":
            if params.get("execution_id") != self.record["execution_id"]:
                return {"ok": False, "error": {"code": "execution_not_found", "message": "no such execution"}}
            return {"ok": True, "result": self.record}
        if method == "steer":
            self.steers.append(params)
            return {"ok": True, "result": {"message_uuid": params["mid"], "queued": True, "status": "queued"}}
        if method == "receipt":
            return {"ok": True, "result": {"message_uuid": params["message_uuid"], "queued": True,
                                           "status": "queued"}}
        if method == "recoveries":
            return {"ok": True, "result": []}
        return {"ok": False, "error": {"code": "unknown_method", "message": f"{method}: not in this fake host"}}

    def close(self):
        self.release.set()
        self.sock.close()
        self.thread.join(2)
        for handler in self.handlers:
            handler.join(2)


@pytest.fixture
def host(monkeypatch):
    """The Claude host every script of this test reaches (OC_CLAUDE_HOST_SOCKET): a program's Claude Conductor,
    mid-turn (a relay steers it at its next tool step)."""
    folder = Path(tempfile.mkdtemp(prefix="hb-", dir="/tmp"))   # a short path: AF_UNIX's 108-byte limit
    record = {"execution_id": CONDUCTOR, "owner": "host", "state": "ready", "generation": 1, "role": "conductor",
              "native_session_state": "running", "pending_message_uuids": [], "labels": {"title": "Conductor -001"}}
    found = StalledHost(folder / "host.sock", record)
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(folder / "host.sock"))
    try:
        yield found
    finally:
        found.close()
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def relay_world(host, monkeypatch):
    """oc_steer as the keeper's relay runs it, with only what is not the Claude host stubbed: the caller's identity,
    OpenCode's list, Workflowy (the program's root and the steer's record) and the Switchboard's digest."""
    recorded = []

    def no_workflowy():
        raise RuntimeError("no Workflowy in this test")

    async def record_home(program):
        return "PARENT", "its 📁 Working notes"

    async def record(args, short, row, sid, message, status, detail, **kw):
        recorded.append({"sid": sid, "status": status, "detail": detail})
        return 0
    monkeypatch.setattr(oc_steer, "identify", lambda: {"conversation": None, "backend": None, "manager": None,
                                                        "numbers": [], "kind": "unknown"})
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_steer, "standing_role", lambda handle: None)
    monkeypatch.setattr(oc_steer, "Workflowy", no_workflowy)
    monkeypatch.setattr(oc_steer, "program_record_home", record_home)
    monkeypatch.setattr(oc_steer, "record_delivered", record)
    monkeypatch.setattr(oc_steer, "program_digest", lambda args, session, message, who=None: (message, None))
    s, _ = seated()
    n = a_sent_batch(s, ITEM)
    assert advance(s, T0 + 902, reader=answered(LINE)) == "B0001 answered: 1 line"   # replied: the relay is next
    world = {"meta": {"feeds": memory_feeds(), "snapshot": lambda: (None, [])}, "ready": lambda: None,
             "gone": lambda session: False,
             "seats": {"recover": {"alive": lambda session: (True, "alive", None), "wall": lambda *a: None},
                       "batch": {"primary": lambda seats: seats.holder("primary"),
                                 "reader": lambda conversation, message_id: ("not yet", ""),
                                 "log": lambda *a, **k: None, "publisher": lambda: None}}}   # relay: the real one
    keeper = Keeper(s.store, s, boot_at=None, world=world, deadline=BOUND)
    return s, keeper, n, recorded


def within(keeper: Keeper, at: float, limit: float) -> tuple[dict, float]:
    """One keeper pass, which must end inside ``limit`` seconds (a frozen pass fails here, never hangs the suite)."""
    out: dict = {}

    def run():
        began = time.monotonic()
        out["report"] = keeper.run_pass(at)
        out["took"] = time.monotonic() - began
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(limit)
    assert not thread.is_alive(), f"the keeper's pass is frozen: still running after {limit:g} s"
    return out["report"], out["took"]


def batch_row(s) -> dict:
    return queue.read(s.store, "inbox")["batches"]["B0001"]


def item_state(s, n) -> str:
    return queue.read(s.store, "inbox")["items"][str(n)]["state"]


# ------------------------------------------------------------------ 1 · the relay's path, in a real keeper pass

def test_a_stalled_connect_ends_the_pass_at_its_bound_the_line_waits_unsent_and_the_next_pass_relays_it_once(
        relay_world, host):
    s, keeper, n, recorded = relay_world
    host.hang = {"health"}                       # the host accepts the relay's connect and never answers it
    report, took = within(keeper, T0 + 903, BOUND + SLACK)
    assert took < BOUND + SLACK
    assert report["errors"][HOST_KEY][0].startswith(
        f"unreachable: no answer to the Claude host's health within {BOUND:g} s")
    assert any("ClaudeHostUnreachable" in e and "settles next pass" in e for e in report["errors"]["seats"])
    assert batch_row(s)["state"] == "replied" and not batch_row(s).get("relays")   # nothing recorded for the line
    assert item_state(s, n) != "relayed" and host.steers == [] and recorded == []
    once = [row["key"] for row in s.store.read("SELECT key FROM engine_once")]
    assert not any(key.startswith("batch:B0001:1:") for key in once)          # its key is free: nothing went out
    assert keeper.heartbeat()["errors"][HOST_KEY] == report["errors"][HOST_KEY]

    host.hang = set()                            # it answers again: the next pass relays the line, once
    again, _ = within(keeper, T0 + 904, BOUND + SLACK + 6)
    assert HOST_KEY not in again["errors"] and item_state(s, n) == "relayed"
    assert len(host.steers) == 1 and len(recorded) == 1
    within(keeper, T0 + 905, BOUND + SLACK)
    assert len(host.steers) == 1                 # never a second message


def test_a_stalled_receipt_after_the_steer_ends_the_pass_and_the_line_counts_as_sent_with_its_receipt_id(
        relay_world, host):
    s, keeper, n, recorded = relay_world
    host.hang = {"receipt"}                      # the steer is queued; the delivery watch's receipt never answers
    report, took = within(keeper, T0 + 903, 5.0 + BOUND + SLACK)
    assert took < 5.0 + BOUND + SLACK            # the relay's short delivery watch, then the pass ends
    assert report["errors"][HOST_KEY][0].startswith(
        f"unreachable: no answer to the Claude host's receipt within {BOUND:g} s")
    assert len(host.steers) == 1 and item_state(s, n) == "relayed"
    entry, = batch_row(s)["relays"].values()
    assert entry["sent"] == "sent" and entry["message_id"] == host.steers[0]["mid"]   # sent, with its receipt id
    assert "queued, not yet delivered" in recorded[0]["detail"]
    host.hang = set()
    within(keeper, T0 + 904, BOUND + SLACK)
    assert len(host.steers) == 1                 # never resent


def test_the_keepers_relay_watches_delivery_briefly_never_oc_steers_two_minutes(monkeypatch):
    import oc_inbox_agent
    from engine.door import ClaudeAdapter
    seen = []
    monkeypatch.setattr(oc_inbox_agent, "steer", lambda argv, **kw: seen.append(argv) or (0, ""))
    oc_inbox_agent.relay_send(target=PROGRAM, sid=CONDUCTOR, text="x", kind="writes", under=None, number="341",
                              via="Inbox-001")
    argv, = seen
    assert float(argv[argv.index("--deliver-wait") + 1]) == ClaudeAdapter.STEER_WATCH
    assert oc_steer.build_parser().parse_args(argv).deliver_wait == ClaudeAdapter.STEER_WATCH


# ------------------------------------------------------------------ 2 · the bound itself, on one host connection

def run_in_thread(work, limit):
    out: dict = {}

    def run():
        try:
            out["value"] = work()
        except BaseException as error:  # noqa: BLE001
            out["error"] = error
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(limit)
    return thread, out


def test_inside_a_pass_a_host_call_with_no_answer_ends_at_the_bound_and_later_host_calls_are_refused_at_once(host):
    host.hang = {"state"}
    connection = oc_claude.connect(require_seats=False, wait=True)   # health answers
    reach = I.PassDeadline(BOUND)
    with I.pass_deadline(reach):
        began = time.monotonic()
        with pytest.raises(oc_backend.SeatError) as lost:
            connection.call("state", execution_id=CONDUCTOR, wait=True)
        assert BOUND <= time.monotonic() - began < BOUND + 1
        assert lost.value.lost and lost.value.exit_code == oc_backend.EXIT_UNKNOWN   # it was written: unknown
        assert reach.host_first == f"no answer to the Claude host's state within {BOUND:g} s"
        made = len(host.calls)
        began = time.monotonic()
        with pytest.raises(oc_backend.SeatError) as refused:
            connection.call("health")
        assert time.monotonic() - began < 0.2 and len(host.calls) == made   # never reached the host
        assert not refused.value.lost and refused.value.exit_code == oc_backend.EXIT_ERROR
        assert "not made" in str(refused.value) and reach.host_first in str(refused.value)
        assert reach.host_misses == 2
        assert reach.first is None and reach.begin("node read")   # the Workflowy leg is untouched by a host miss


def test_outside_a_pass_a_host_call_waits_as_it_always_has(host):
    host.hang = {"state"}
    connection = oc_claude.connect(require_seats=False, wait=False)
    thread, out = run_in_thread(lambda: connection.call("state", execution_id=CONDUCTOR, wait=False), 2 * BOUND)
    assert thread.is_alive()                     # no bound outside a keeper pass: unchanged
    host.release.set()
    thread.join(3)
    assert not thread.is_alive() and isinstance(out.get("error"), oc_backend.SeatError)


def test_a_required_connect_to_a_missing_host_waits_only_to_the_bound_inside_a_pass(monkeypatch, tmp_path):
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(tmp_path / "nobody.sock"))
    reach = I.PassDeadline(BOUND)
    with I.pass_deadline(reach):
        began = time.monotonic()
        with pytest.raises(oc_backend.SeatError) as missing:
            oc_claude.connect(require_seats=False, wait=True)   # a required wait: no elapsed cutoff outside a pass
        assert BOUND <= time.monotonic() - began < BOUND + 1
    assert missing.value.exit_code == oc_backend.EXIT_NO_HOST and not missing.value.lost   # nothing was written
    assert reach.host_first == f"no answer to the Claude host's health within {BOUND:g} s"


def test_a_slow_but_answering_host_ends_at_the_legs_total_and_then_is_refused(host):
    host.delay = 0.6
    connection = oc_claude.connect(require_seats=False, wait=False)   # outside the pass: slow, answered
    reach = I.PassDeadline(5.0, total=1.0)
    with I.pass_deadline(reach):
        assert connection.call("state", execution_id=CONDUCTOR)["execution_id"] == CONDUCTOR   # 0.6 s of 1 s
        with pytest.raises(oc_backend.SeatError):
            connection.call("state", execution_id=CONDUCTOR)          # 0.4 s left: it ends there
        assert reach.host_first == "total Claude host time reached 1 s during the Claude host's state"
        with pytest.raises(oc_backend.SeatError, match="not made"):
            connection.call("state", execution_id=CONDUCTOR)
    assert reach.host_remaining() == 0


def test_a_tripped_leg_stops_a_readiness_watch_at_once_instead_of_spinning_to_its_budget(host):
    connection = oc_claude.connect(require_seats=False, wait=False)
    reach = I.PassDeadline(BOUND)
    with I.pass_deadline(reach):
        reach.host_expire("the Claude host's state")   # an earlier host call of this pass got no answer
        began = time.monotonic()
        with pytest.raises(oc_backend.SeatError, match="not made"):
            oc_claude.wait_ready(connection, CONDUCTOR, budget=3600)
        assert time.monotonic() - began < 0.5


# ------------------------------------------------------------------ 3 · a standing role's relay meets the bound

def test_a_role_relay_refused_after_a_host_miss_waits_for_the_next_pass_instead_of_failing(monkeypatch):
    from engine.seats import batch
    from test_engine_batch import ALLOCATOR_1
    s, backend = seated()
    s.hand_over("allocator", to=ALLOCATOR_1, now=T0)
    n = a_sent_batch(s, {"sender": "Seat allocator", "sender_kind": "allocator", "reply": "role:allocator",
                         "summary": "Top-up confirmed?"})
    advance(s, T0 + 902, reader=answered("B0001.1 → allocator: Yes, confirmed."))
    real = backend.send

    def stalled(session, message, *, message_id, stamp, when):   # the Door's adapter could not read the host
        I.current_pass_deadline().host_expire("the Claude host's state")
        from engine.door import Native
        return Native("refused", "the Claude host could not be read before the send: SeatError: no answer")
    backend.send = stalled
    with I.pass_deadline(I.PassDeadline(BOUND)):
        with pytest.raises(I.ClaudeHostUnreachable, match="settles next pass"):
            advance(s, T0 + 903)
    assert batch_row(s)["state"] == "replied" and not batch_row(s).get("relays")
    assert item_state(s, n) != "relayed"
    backend.send = real
    with I.pass_deadline(I.PassDeadline(BOUND)):
        assert advance(s, T0 + 904).startswith("B0001 settled: 1 sent")
    assert [m["session"] for m in backend.sent].count(ALLOCATOR_1) == 1 and item_state(s, n) == "relayed"
    assert batch is not None
