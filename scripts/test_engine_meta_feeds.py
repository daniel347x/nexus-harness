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


# ------------------------------------------------------------------ Claude's every input through the host's input pages

class FakeHost:
    """A scratch Claude host on a Unix socket, spoken to over the real wire (an 8-byte length, then JSON) by the real
    client: ``health`` and ``inputs`` from an in-memory acceptance log, as the host's ``Store.inputs`` answers it (the
    exact acceptance interval between two message ids, one page after an accepted sequence). ``refuse`` names verbs it
    answers with an error; ``broken`` names a page index whose answer is malformed; ``on_inputs`` observes each page."""

    def __init__(self, path: str):
        self.path, self.acceptance, self.seq, self.calls, self.refuse = path, {}, 0, [], set()
        self.broken, self.on_inputs = set(), None
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(path)
        self.server.listen(16)
        threading.Thread(target=self._serve, daemon=True).start()

    def take(self, sid: str, uid: str, stamp_: dict | None) -> None:
        """One input accepted for ``sid``: the host keeps its receipt and its acceptance sequence together."""
        self.seq += 1
        self.acceptance.setdefault(sid, []).append({"id": uid, "accepted_seq": self.seq, "generation": 1,
                                                    "status": "accepted", "stamp": stamp_, "read": True})

    def _inputs(self, params: dict):
        sid = params["execution_id"]
        rows = self.acceptance.get(sid, [])
        seqs = {row["id"]: row["accepted_seq"] for row in rows}
        seen, newest = params.get("seen"), params.get("newest")
        if ((seen is not None and seen not in seqs) or (newest is not None and newest not in seqs)
                or (seen is not None and newest is not None and seqs[seen] > seqs[newest])):
            return {"complete": False, "inputs": [], "has_more": False, "next_after_seq": None}
        after_seq = params.get("after_seq") or 0
        page = [row for row in rows if row["accepted_seq"] > max(after_seq, seqs.get(seen, 0))
                and (newest is None or row["accepted_seq"] <= seqs[newest])]
        limit = max(1, int(params.get("limit") or 200))
        selected, more = page[:limit], len(page) > limit
        return {"complete": True, "inputs": selected, "has_more": more,
                "next_after_seq": selected[-1]["accepted_seq"] if more else None}

    def _answer(self, method: str, params: dict):
        self.calls.append((method, params))
        if method in self.refuse:
            raise ValueError(f"{method} refused")
        if method == "health":
            return {"protocol_version": 1}
        if method == "inputs":
            index = sum(1 for name, _ in self.calls if name == "inputs") - 1
            if self.on_inputs:
                self.on_inputs(index)
            answer = self._inputs(params)
            return {"complete": True, "has_more": True, "next_after_seq": None} if index in self.broken else answer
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


def test_claude_reads_every_input_between_two_passes_through_the_hosts_input_pages(fake_host):
    """§30.2, the boom's third case on Claude: two inputs accepted between two passes are both read, each with its
    cause, through the real path (HostClaude over oc_claude.connect and the host client, the host faked at its
    socket). The interval is the exact acceptance one, from the receipt of the message Meta last saw."""
    meta, f = world()
    f["claude"].inputs = HostClaude().inputs           # the cards in memory; every input read from the host
    fake_host.take(C1, "u1", stamp("launch", "manager"))
    f["claude"].put(card(C1, last_input_uuid="u1", busy=True, recency=T0 + 301))
    meta.step(T0 + 302)                                 # u1 seen
    fake_host.take(C1, "u2", stamp("steer", "manager"))
    fake_host.take(C1, "u3", stamp("follow-up", "conductor"))
    f["claude"].put(card(C1, last_input_uuid="u3", busy=True, recency=T0 + 312))
    meta.step(T0 + 315)
    steers = [(e.facts["input"], e.facts["cause"], bool(e.facts.get("doubt"))) for e in meta.changes().events
              if e.kind == "steer.arrived"]
    assert steers == [("u2", "manager", False), ("u3", "resume", False)]   # both, in order, none in doubt
    assert [params.get("after_seq") for method, params in fake_host.calls if method == "inputs"] == [None]


def test_claude_inputs_read_the_exact_interval_and_doubt_an_unreadable_one(fake_host):
    sid = "cc-22222222-0000-0000-0000-000000000002"
    for uid, cause in (("a", "launch"), ("b", "steer"), ("c", "ask"), ("d", "steer")):
        fake_host.take(sid, uid, stamp(cause, "conductor" if uid == "a" else "manager"))
    host = HostClaude()
    taken, complete = host.inputs(sid, "b", "d", after=T0 + 100)
    assert ([t["id"] for t in taken], complete) == (["c", "d"], True)       # b itself, and a before it, never again
    assert all(t["read"] and t["stamp"] for t in taken)

    taken, complete = host.inputs(sid, None, "c", after=None)                # no card time: from the session's start
    assert [t["id"] for t in taken] == ["a", "b", "c"] and complete

    taken, complete = host.inputs(sid, "absent", "d", after=None)            # seen unknown: the doubt rule
    assert (taken, complete) == ([{"id": "d", "stamp": None, "read": False}], False)

    taken, complete = host.inputs(sid, "b", "never-received", after=T0)      # newest unknown: the doubt rule
    assert (taken, complete) == ([{"id": "never-received", "stamp": None, "read": False}], False)

    fake_host.refuse.add("inputs")                                           # the host cannot read them: doubt
    assert host.inputs(sid, "b", "d", after=T0) == ([{"id": "d", "stamp": None, "read": False}], False)
    fake_host.refuse.clear()


def test_claude_inputs_page_while_more_and_fail_closed_on_a_broken_page(fake_host, monkeypatch):
    monkeypatch.setattr(feeds, "INPUTS_PAGE", 2)     # a small page: the read really pages
    sid = "cc-33333333-0000-0000-0000-000000000003"
    for uid in ("u1", "u2", "u3", "u4", "u5"):
        fake_host.take(sid, uid, stamp("steer", "manager"))
    host = HostClaude()
    taken, complete = host.inputs(sid, "u1", "u5", after=None)
    assert ([t["id"] for t in taken], complete) == (["u2", "u3", "u4", "u5"], True)
    assert [params.get("after_seq") for method, params in fake_host.calls if method == "inputs"] == [None, 3]
    fake_host.calls.clear()

    fake_host.broken.add(1)                          # has_more without a new cursor: never followed forever
    taken, complete = host.inputs(sid, "u1", "u5", after=None)
    assert (taken, complete) == ([{"id": "u5", "stamp": None, "read": False}], False)
    assert len([1 for method, _ in fake_host.calls if method == "inputs"]) == 2


def test_claude_inputs_alone_are_doubt_not_a_whole_read(fake_host):
    """A page missing its completeness flag, or a page whose inputs are not rows, is no coverage at all."""
    sid = "cc-44444444-0000-0000-0000-000000000004"
    fake_host.take(sid, "s1", stamp("launch", "conductor"))
    fake_host.take(sid, "s2", stamp("steer", "manager"))

    original = fake_host._inputs

    def half(params):
        answer = original(params)
        return {key: value for key, value in answer.items() if key != "complete"}
    fake_host._inputs = half
    assert HostClaude().inputs(sid, "s1", "s2", after=None) == (
        [{"id": "s2", "stamp": None, "read": False}], False)
    fake_host._inputs = original

    fake_host._inputs = lambda params: {"complete": True, "inputs": ["not-a-row"], "has_more": False}
    assert HostClaude().inputs(sid, "s1", "s2", after=None) == (
        [{"id": "s2", "stamp": None, "read": False}], False)
