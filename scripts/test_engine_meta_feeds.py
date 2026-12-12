"""Meta's feeds (spec [ap:VXED27] §6, §25 M0): each cursor; a changed Catalog store resyncs; OpenCode paging stops at
the cursor; the write journal across a month's file boundary; every input between two passes read, and the doubt rule
when one cannot be."""
from __future__ import annotations

import json
import os
import socket
import tempfile
import threading

import pytest

from engine.meta import Meta, feeds
from engine.meta.feeds import (HostClaude, LibraryJournal, MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords,
                               read_claude, read_journal, read_opencode)
from engine.store import Store

T0 = 1_800_000_000.0
P = "[ap:PROG01]"
C1 = "cc-11111111-0000-0000-0000-000000000001"


def card(sid, n=0, **kw):
    return {"id": sid, "title": f"{P}-001 · Demo" if sid == C1 else f"seat {n}", "program": P, "created": T0 + n,
            "busy": False, "labels": {}, "role": "seat", **kw}


def test_the_claude_cursor_pages_while_more_and_a_changed_store_resyncs_from_zero():
    port = MemoryClaude([card(f"cc-{i:08x}-0000-0000-0000-000000000000", i) for i in range(5)])
    first = read_claude(port, None, limit=2)
    assert len(first.items) == 5 and first.cursor == {"v": 5, "store": "store-1"} and first.complete
    assert read_claude(port, first.cursor, limit=2).items == []          # nothing changed since
    port.put(card("cc-00000001-0000-0000-0000-000000000000", 1, busy=True))
    again = read_claude(port, first.cursor, limit=2)
    assert [c["id"] for c in again.items] == ["cc-00000001-0000-0000-0000-000000000000"] and not again.reset
    capped = read_claude(port, None, limit=2, pages=2)                   # a cold start catches up over passes
    assert len(capped.items) == 4 and not capped.complete and capped.cursor["v"] == 5
    port.store = "store-2"                                               # the Catalog was rebuilt
    reset = read_claude(port, again.cursor, limit=2)
    assert reset.reset and len(reset.items) == 5 and reset.cursor["store"] == "store-2"


def test_opencode_paging_stops_at_the_cursor_and_reads_the_active_set_once():
    port = MemoryOpenCode([{"id": f"ses_{i:03d}", "time": {"created": i, "updated": 1000 + i}} for i in range(450)],
                          page_size=100)
    cold = read_opencode(port, None, pages=10)
    assert len(cold.items) == 450 and cold.cursor == 1449 and port.pages_read == 5
    port.write({"id": "ses_new", "time": {"created": 2000, "updated": 2000}})
    port.busy.add("ses_new")
    port.pages_read = 0
    warm = read_opencode(port, cold.cursor)
    assert [s["id"] for s in warm.items] == ["ses_new", "ses_449"] and port.pages_read == 1   # stops at the cursor
    assert warm.cursor == 2000 and warm.extra["active"] == {"ses_new"}


def test_the_write_journal_crosses_a_month_file_boundary(tmp_path):
    (tmp_path / "activity-2026-11.jsonl").write_text(json.dumps({"t": "a", "kind": "edit", "target": "x"}) + "\n",
                                                     encoding="utf-8")
    port = LibraryJournal(tmp_path)
    cold = read_journal(port, None)                                     # a cold start begins at the journal's end
    assert cold.items == [] and cold.cursor.startswith("activity-2026-11.jsonl:")
    with open(tmp_path / "activity-2026-11.jsonl", "a", encoding="utf-8") as out:
        out.write(json.dumps({"t": "b", "kind": "create", "parent": "y"}) + "\n")
        out.write('{"t": "half a line')                                 # never read until it is whole
    (tmp_path / "activity-2026-12.jsonl").write_text(json.dumps({"t": "c", "kind": "edit", "target": "z"}) + "\n",
                                                     encoding="utf-8")
    later = read_journal(port, cold.cursor)
    assert [e["t"] for e in later.items] == ["b", "c"] and later.cursor.startswith("activity-2026-12.jsonl:")
    assert read_journal(port, later.cursor).items == []


def test_the_production_card_reader_reads_the_librarys_local_file_and_never_workflowy():
    """R7: the 📇 card is read through program_cards (the one reader, conftest's private Library), never Workflowy."""
    from program_cards import ProgramCards

    from engine.meta.feeds import WorkflowyRecords
    from engine.meta.rules import card_records
    records = WorkflowyRecords()
    assert records.card(P) is None                                       # no card yet
    folder = ProgramCards().folder
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "PROG01.json").write_text(json.dumps({"core": "PROG01", "result": {"state": "done", "at": T0, "text":
                                        "Done.  For the human → [ap:HUMAN1]"}, "owed": {"items": ["x"]},
                                        "resumed_at": None}), encoding="utf-8")
    records._run = None                                                   # no Workflowy client is ever asked
    assert card_records(records.card(P)) == {"state": "done", "at": T0, "text": "Done. For the human → [ap:HUMAN1]",
                                             "owed": ["x"], "resumed_at": None, "seal_request": None,
                                             "purpose": None, "progress": None}


def test_the_production_child_listing_names_each_node_as_the_port_does(monkeypatch):
    """[ap:3TFNU7]: the cache listing (oc_common.cached_children) calls a node's UUID ``uuid``; the records port, like
    ``root``, calls it ``id``, which Meta's index keeps as a leg's node, so a write to that socket re-reads it."""
    import asyncio

    import oc_common
    from engine.meta.feeds import WorkflowyRecords
    rows = [{"uuid": "47083d65-c672-4925-bfe3-1be24e6dc744", "depth": 1, "created": 1796080544,
             "modified": 1796083668, "name": "[ap:J8WCAK] ⚖️ RESULT · Read Aloud live voice switching · Leg 4 · done "
                                             "#prog-result"}]   # the live row, read 12-01

    async def cached_children(wf, handle):
        return f"{handle} root", [dict(r) for r in rows]
    monkeypatch.setattr(oc_common, "cached_children", cached_children)
    records = WorkflowyRecords()
    records._run = lambda work: asyncio.run(work(None))
    assert records.children(P) == [{**rows[0], "id": rows[0]["uuid"]}]


def test_workflowy_records_root_uses_structured_error_reader_not_prefix_probe():
    import asyncio
    from engine.meta.feeds import WorkflowyRecords

    class FakeWF:
        def __init__(self, text, resolved=None):
            self.text = text
            self.resolved = resolved or {"uuid": "u-1"}

        async def read_note_text(self, handle):
            return self.text

        async def call(self, family, verb, params):
            return json.dumps(self.resolved)

    for reply in (
        json.dumps({"success": False, "operation": "node.read", "error": {"code": "not_found", "message": "missing"}}),
        json.dumps({"success": False, "operation": "node.read", "error": {"code": "operation_failed", "message": "boom"}}),
    ):
        records = WorkflowyRecords()
        records._run = lambda work, wf=FakeWF(reply): asyncio.run(work(wf))
        assert records.root(P) is None

    real_note = '{"error": "real node title"}\nbody line'
    records = WorkflowyRecords()
    records._run = lambda work, wf=FakeWF(real_note, {"uuid": "uuid-real"}): asyncio.run(work(wf))
    assert records.root(P) == {"name": '{"error": "real node title"}', "note": "body line", "id": "uuid-real"}


def world():
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    feeds["records"].roots[P] = {"name": f"{P} Demo #prog", "note": "", "id": "root",
                                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}
    return Meta(Store.memory(), None, feeds=feeds), feeds


def stamp(kind, sender_kind):
    return {"v": 1, "kind": kind, "sender": "x", "sender_kind": sender_kind}


def test_every_input_between_two_passes_is_read_with_its_cause():
    meta, f = world()
    sid = "ses_worker"
    session = {"id": sid, "title": "w", "time": {"created": T0 * 1000, "updated": T0 * 1000},
               "metadata": {"program": P}}
    f["opencode"].write(session)
    f["opencode"].messages[sid] = [{"id": "m1", "time": {"created": (T0 - 1) * 1000},
                                    "metadata": {"stamp": stamp("launch", "conductor")}}]
    meta.step(T0)
    f["opencode"].messages[sid] += [{"id": "m2", "time": {"created": (T0 + 1) * 1000},
                                     "metadata": {"stamp": stamp("question", "worker")}},
                                    {"id": "m3", "time": {"created": (T0 + 2) * 1000},
                                     "metadata": {"stamp": stamp("steer", "manager")}}]
    f["opencode"].write({**session, "time": {"created": T0 * 1000, "updated": (T0 + 4) * 1000}})
    meta.step(T0 + 5)
    steers = [(e.facts["input"], e.facts["cause"]) for e in meta.changes().events if e.kind == "steer.arrived"]
    assert steers == [("m2", "ask"), ("m3", "manager")]                 # both, in order, each with its cause
    f["opencode"].messages[sid].append({"id": "m4", "time": {"created": (T0 + 6) * 1000},
                                        "metadata": {"stamp": stamp("relay", "inbox")}})
    f["opencode"].write({**session, "time": {"created": T0 * 1000, "updated": (T0 + 7) * 1000}})
    meta.step(T0 + 10)
    assert [e.facts["input"] for e in meta.changes().events if e.kind == "steer.arrived"][-1:] == ["m4"]


def test_an_input_that_cannot_be_read_one_by_one_is_recorded_in_doubt():
    meta, f = world()
    f["claude"].put(card(C1, last_input_uuid="u1", busy=True))
    meta.step(T0)
    f["claude"].unreadable.add(C1)                                       # the host cannot list the inputs between
    f["claude"].take_input(C1, "u2", stamp("steer", "manager"))
    f["claude"].take_input(C1, "u3", stamp("follow-up", "conductor"), busy=True)
    meta.step(T0 + 5)
    steers = [(e.facts["input"], e.facts["cause"], bool(e.facts.get("doubt"))) for e in meta.changes().events
              if e.kind == "steer.arrived"]
    assert steers == [(None, "unknown", True), ("u3", "resume", False)]   # the unread earlier one rings in doubt


# ------------------------------------------------------------------ Claude's every input through the host's replay

class FakeHost:
    """A scratch Claude host on a Unix socket, spoken to over the real wire (an 8-byte length, then JSON) by the real
    client: ``health``, ``receipt`` and ``replay`` from an in-memory log, as the host's ``Store.replay`` answers (every
    session's events in one sequence; a page of one session's events after a cursor). ``refuse`` names verbs it
    answers with an error. ``retentions`` gives a session's replay pages their schema-1 retention block (a list is
    consumed page by page), ``gaps`` says which sessions answer ``gap: True``, and ``on_replay`` observes each page."""

    def __init__(self, path: str):
        self.path, self.events, self.receipts, self.calls, self.refuse = path, [], {}, [], set()
        self.retentions, self.gaps, self.replays = {}, {}, {}
        self.on_replay = None
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(path)
        self.server.listen(16)
        threading.Thread(target=self._serve, daemon=True).start()

    def add(self, sid: str, kind: str, at: float, **detail) -> str:
        self.events.append({"seq": len(self.events) + 1, "sid": sid, "kind": kind, "time": at, "detail": detail})
        return f"host-1:{len(self.events)}"

    def take(self, sid: str, uid: str, at: float, stamp_: dict | None) -> None:
        """One input: its stdin_intent journalled and its receipt kept (``intent_cursor`` names the intent)."""
        cursor = self.add(sid, "stdin_intent", at, intent_kind="user", message_uuid=uid)
        self.receipts[(sid, uid)] = {"message_uuid": uid, "stamp": stamp_, "intent_cursor": cursor}

    def _answer(self, method: str, params: dict):
        self.calls.append((method, params))
        if method in self.refuse:
            raise ValueError(f"{method} refused")
        if method == "health":
            return {"protocol_version": 1}
        if method == "receipt":
            return self.receipts.get((params["execution_id"], params["message_uuid"]))
        if method == "replay":
            sid = params["execution_id"]
            after = int(str(params.get("cursor") or "host-1:0").rpartition(":")[2])
            mine = [e for e in self.events if e["seq"] > after and e["sid"] == sid]
            page = mine[:min(int(params.get("limit") or 100), 500)]
            index = self.replays.get(sid, 0)
            self.replays[sid] = index + 1
            if self.on_replay:
                self.on_replay(sid, index)
            retention = self.retentions.get(sid)
            if isinstance(retention, list):
                retention = retention[min(index, len(retention) - 1)]
            reply = {"events": [{"cursor": f"host-1:{e['seq']}", "kind": e["kind"], "time": e["time"],
                                 "detail": e["detail"]} for e in page],
                     "cursor": f"host-1:{page[-1]['seq'] if page else after}", "has_more": len(mine) > len(page),
                     "gap": bool(self.gaps.get(sid, False))}
            if retention is not None:
                reply["retention"] = dict(retention)         # the page's own session's working-store metadata
            return reply
        raise ValueError(f"no verb {method}")

    def _serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                def exact(n):
                    data = b""
                    while len(data) < n:
                        chunk = connection.recv(n - len(data))
                        if not chunk:
                            raise OSError("closed")
                        data += chunk
                    return data
                try:
                    request = json.loads(exact(int.from_bytes(exact(8), "big")))
                    reply = {"ok": True, "result": self._answer(request["method"], request.get("params") or {})}
                except Exception as error:  # noqa: BLE001 — the host's error envelope
                    reply = {"ok": False, "error": type(error).__name__, "message": str(error)}
                body = json.dumps(reply).encode()
                connection.sendall(len(body).to_bytes(8, "big") + body)


@pytest.fixture
def fake_host(monkeypatch):
    folder = tempfile.mkdtemp(dir="/tmp")     # a Unix socket path stays short
    host = FakeHost(os.path.join(folder, "host.sock"))
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", host.path)
    yield host
    host.server.close()
    os.unlink(host.path)
    os.rmdir(folder)


def replay_pages(host) -> int:
    return sum(1 for method, p in host.calls if method == "replay" and p.get("limit") == feeds.REPLAY_LIMIT)


def test_claude_reads_every_input_between_two_passes_through_the_hosts_replay(fake_host, monkeypatch):
    """§30.2, the boom's third case on Claude: two inputs taken between two passes are both read, each with its cause,
    through the real path (HostClaude over oc_claude.connect and the host client, the host faked at its socket). The
    walk starts after the card Meta last indexed, never back at the last seen input across a whole streamed turn."""
    monkeypatch.setattr(feeds, "REPLAY_STEP", 64)
    meta, f = world()
    f["claude"].inputs = HostClaude().inputs           # the cards in memory; every input read from the host
    fake_host.take(C1, "u1", T0, stamp("launch", "manager"))
    for i in range(3000):                               # the turn streams for five minutes: 3,000 frames
        fake_host.add(C1, "native_frame", T0 + 1 + i * 0.1, type="stream_event")
    f["claude"].put(card(C1, last_input_uuid="u1", busy=True, recency=T0 + 301))
    meta.step(T0 + 302)                                 # u1 seen
    fake_host.take(C1, "u2", T0 + 310, stamp("steer", "manager"))
    fake_host.add(C1, "stdin_intent", T0 + 310.5, intent_kind="permission", request_id="r1")   # an answer, no input
    fake_host.add(C1, "native_frame", T0 + 311, type="assistant")
    fake_host.take(C1, "u3", T0 + 312, stamp("follow-up", "conductor"))
    f["claude"].put(card(C1, last_input_uuid="u3", busy=True, recency=T0 + 312))
    meta.step(T0 + 315)
    steers = [(e.facts["input"], e.facts["cause"], bool(e.facts.get("doubt"))) for e in meta.changes().events
              if e.kind == "steer.arrived"]
    assert steers == [("u2", "manager", False), ("u3", "resume", False)]   # both, in order, none in doubt
    assert 0 < replay_pages(fake_host) < 3000 // feeds.REPLAY_LIMIT        # not a walk from u1 through the turn


def test_claude_inputs_start_where_no_unseen_one_can_precede_and_doubt_what_the_host_cannot_list(fake_host,
                                                                                                    monkeypatch):
    sid = "cc-22222222-0000-0000-0000-000000000002"
    monkeypatch.setattr(feeds, "REPLAY_STEP", 8)
    fake_host.take(sid, "a", T0, stamp("launch", "conductor"))
    for i in range(40):
        fake_host.add(sid, "native_frame", T0 + i, type="assistant")
    fake_host.take(sid, "b", T0 + 100, stamp("steer", "manager"))       # seen: the card Meta indexed named it
    fake_host.take(sid, "c", T0 + 101, stamp("ask", "worker"))
    fake_host.take(sid, "d", T0 + 102, stamp("steer", "dan"))
    host = HostClaude()
    taken, complete = host.inputs(sid, "b", "d", after=T0 + 100)
    assert ([t["id"] for t in taken], complete) == (["c", "d"], True)       # b itself, and a before it, never again
    assert all(t["read"] and t["stamp"] for t in taken)

    kept = fake_host.receipts.pop((sid, "b"))                               # b's own intent unknown: the walk
    taken, complete = host.inputs(sid, "b", "d", after=T0 + 100)            # starts at an older frame, and drops b
    assert ([t["id"] for t in taken], complete) == (["c", "d"], True)
    fake_host.receipts[(sid, "b")] = kept

    taken, complete = host.inputs(sid, "a", "d", after=None)                # no card time: from a's own intent
    assert [t["id"] for t in taken] == ["b", "c", "d"] and complete

    fake_host.refuse.add("replay")                                          # the host cannot list them: doubt
    taken, complete = host.inputs(sid, "b", "d", after=T0 + 100)
    assert ([t["id"] for t in taken], complete) == (["d"], False) and taken[0]["read"]
    fake_host.refuse.clear()

    monkeypatch.setattr(feeds, "REPLAY_LIMIT", 10)
    monkeypatch.setattr(feeds, "REPLAY_PAGES", 2)                           # a walk past its pages: doubt
    taken, complete = host.inputs(sid, "a", "d", after=None)
    assert ([t["id"] for t in taken], complete) == (["d"], False)

    taken, complete = host.inputs(sid, "b", "never-received", after=T0)     # no receipt: it reads unknown
    assert (taken, complete) == ([{"id": "never-received", "stamp": None, "read": False}], True)


def test_claude_retention_coverage_and_revision_walk(fake_host, monkeypatch):
    """§6: a recognized schema-1 retentive tick collection reads its inputs whole; a gap the host cannot classify, a
    whole forget, an unknown coverage schema, and this session's own revision moving mid-walk are the doubt rule."""
    monkeypatch.setattr(feeds, "REPLAY_LIMIT", 4)      # a small page: the walk really walks
    monkeypatch.setattr(feeds, "REPLAY_STEP", 2)       # and probes back from the newest input, as a live walk does

    def coverage(through, revision=3):
        """One replay page's own-session retention: a schema-1 working-store stamp and inputs-complete coverage."""
        return {"schema": 1, "revision": revision, "through": through, "reason": "finalized_stream_compaction",
                "complete": {"rows": True, "activity": True, "inputs": True, "incidents": True, "raw_events": False}}

    def newest_only(uid, cause, sender="manager"):
        return [{"id": uid, "stamp": stamp(cause, sender), "read": True}]

    # a) a finalized tick the host compacted (its streamed content deltas are gone) still lists every user input,
    #    in order, through a permission answer that is not an input.
    sid = "cc-33333333-0000-0000-0000-000000000003"
    fake_host.take(sid, "u1", T0, stamp("launch", "manager"))
    fake_host.add(sid, "native_frame", T0 + 0.1, type="assistant")           # what the compacted stream left behind
    fake_host.add(sid, "stdin_intent", T0 + 0.2, intent_kind="permission", message_uuid="not-an-input", request_id="r1")
    fake_host.take(sid, "u2", T0 + 0.3, stamp("steer", "manager"))
    fake_host.add(sid, "native_frame", T0 + 0.4, type="assistant")
    fake_host.take(sid, "u3", T0 + 0.5, stamp("follow-up", "conductor"))
    fake_host.gaps[sid] = True
    fake_host.retentions[sid] = coverage(len(fake_host.events))
    taken, complete = HostClaude().inputs(sid, "u1", "u3", after=None)
    assert ([t["id"] for t in taken], complete) == (["u2", "u3"], True)
    assert taken[0]["stamp"] == stamp("steer", "manager") and taken[1]["stamp"] == stamp("follow-up", "conductor")
    assert all(t["read"] for t in taken)

    # b) another session's own revision moving while this one walks (probes and pages alike) never invalidates it.
    sid1 = "cc-44444444-0000-0000-0000-000000000004"
    sid2 = "cc-55555555-0000-0000-0000-000000000005"
    fake_host.take(sid1, "s1-seen", T0 + 10, stamp("launch", "conductor"))
    fake_host.take(sid2, "s2-own", T0 + 10, stamp("steer", "manager"))
    order = ["s1-a", "s1-b", "s1-c", "s1-d", "s1-newest"]
    for n, uid in enumerate(order):
        fake_host.add(sid1, "native_frame", T0 + 11 + n, type="assistant")
        fake_host.take(sid1, uid, T0 + 11.5 + n, stamp("steer", "manager"))
    fake_host.retentions[sid1] = coverage(len(fake_host.events))
    fake_host.retentions[sid2] = coverage(len(fake_host.events))
    moved = []

    def move_the_other_session(served, index):
        if served == sid1 and index == 3 and not moved:     # after the probe pages, as the main walk starts
            fake_host.retentions[sid2] = coverage(len(fake_host.events), revision=9)
            moved.append(True)

    fake_host.on_replay = move_the_other_session
    taken, complete = HostClaude().inputs(sid1, "s1-seen", "s1-newest", after=T0 + 10.2)
    fake_host.on_replay = None
    assert ([t["id"] for t in taken], complete) == (order, True)
    assert moved and fake_host.retentions[sid2]["revision"] == 9      # the other session really did move mid-walk

    # c) a whole forget is never a complete read.
    forgotten = "cc-66666666-0000-0000-0000-000000000006"
    fake_host.take(forgotten, "f1", T0 + 20, stamp("launch", "conductor"))
    fake_host.take(forgotten, "f2", T0 + 21, stamp("steer", "manager"))
    fake_host.gaps[forgotten] = True
    fake_host.retentions[forgotten] = {"schema": 1, "revision": 4, "through": len(fake_host.events),
                                       "reason": "conversation_forgotten",
                                       "complete": {"rows": False, "activity": False, "inputs": False,
                                                    "incidents": False, "raw_events": False}}
    assert HostClaude().inputs(forgotten, "f1", "f2", after=None) == (newest_only("f2", "steer"), False)

    # d) an unclassified gap is not coverage.
    unclassified = "cc-77777777-0000-0000-0000-000000000007"
    fake_host.take(unclassified, "g1", T0 + 30, stamp("launch", "conductor"))
    fake_host.take(unclassified, "g2", T0 + 31, stamp("ask", "worker"))
    fake_host.gaps[unclassified] = True
    assert HostClaude().inputs(unclassified, "g1", "g2", after=None) == (newest_only("g2", "ask", "worker"), False)

    # e) an unknown coverage schema, and a schema-1 page that denies inputs, are both doubt.
    unknown = "cc-88888888-0000-0000-0000-000000000008"
    fake_host.take(unknown, "e1", T0 + 40, stamp("launch", "conductor"))
    fake_host.take(unknown, "e2", T0 + 41, stamp("relay", "inbox"))
    fake_host.gaps[unknown] = True
    fake_host.retentions[unknown] = {"schema": 99, "revision": 3, "through": len(fake_host.events),
                                     "complete": {"inputs": True}}
    assert HostClaude().inputs(unknown, "e1", "e2", after=None) == (newest_only("e2", "relay", "inbox"), False)
    fake_host.retentions[unknown] = {"schema": 1, "revision": 3, "through": len(fake_host.events),
                                     "complete": {"rows": True, "activity": True, "inputs": False,
                                                  "incidents": True, "raw_events": False}}
    assert HostClaude().inputs(unknown, "e1", "e2", after=None) == (newest_only("e2", "relay", "inbox"), False)

    # f) this session's own revision moving between two coverage pages is doubt, even with gap False.
    moving = "cc-99999999-0000-0000-0000-000000000009"
    fake_host.take(moving, "m-seen", T0 + 50, stamp("launch", "conductor"))
    for n, uid in enumerate(["m-a", "m-b", "m-c", "m-d", "m-newest"]):
        fake_host.add(moving, "native_frame", T0 + 51 + n, type="assistant")
        fake_host.take(moving, uid, T0 + 51.5 + n, stamp("steer", "manager"))
    fake_host.retentions[moving] = [coverage(len(fake_host.events), revision=3),
                                    coverage(len(fake_host.events), revision=4)]
    assert HostClaude().inputs(moving, "m-seen", "m-newest", after=None) == (newest_only("m-newest", "steer"), False)
