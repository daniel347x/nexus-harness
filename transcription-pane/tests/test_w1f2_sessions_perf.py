"""W1-F2 sessions-perf: the App's session drains page cleanly and concurrent first reads run ONE snapshot.

The 2026-12-10 CPU peg: 22 request threads each ran the whole App inventory drain; the drain itself was 40-80 small
pages, each page projecting session views with per-session leg and close reads. These tests pin the two App-side
guarantees: a drain still pages past any page size (it never truncates), and a first read is single-flight.
"""
import scratch_settings  # noqa: F401 -- isolate the Library before App imports

from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "transcription-pane")]

from engine.meta import index  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.store import Store  # noqa: E402
from opencode_programs import OpenCodePrograms  # noqa: E402
import pane_room  # noqa: E402

T0 = 1_800_000_000.0


def _session(n):
    sid = f"ses_{n:04d}" if n % 2 else f"cc-{n:08d}-0000-0000-0000-000000000000"
    return {"id": sid, "socket": f"[ap:S{n:05d}]", "created": T0 - n, "recency": T0 - n, "facts": {},
            "backend": "opencode" if n % 2 else "claude"}


def _store(count=25):
    store = Store.memory()
    index.ensure(store)
    with store.write("meta") as tx:
        for n in range(count):
            index.put_sessions(tx, [_session(n)])
        for backend in ("claude", "opencode", "antigravity", "workflowy"):
            index.set_cursor(tx, backend, "0", now=T0)
    return store


def test_drain_sessions_still_pages_cleanly_past_its_page_size(monkeypatch):
    store = _store(25)
    room = Room.over(store, clock=lambda: T0)
    pages = []
    original = Room.sessions

    def spy(self, **kwargs):
        answer = original(self, **kwargs)
        pages.append((kwargs.get("cursor"), len(answer.get("items") or []), answer.get("has_more")))
        return answer

    monkeypatch.setattr(Room, "sessions", spy)
    items, last = pane_room.drain_sessions(room, page_size=10)
    assert len(items) == 25 and pane_room.drain_ok(last)
    assert [size for _, size, _ in pages] == [10, 10, 5]           # three pages, the last one short
    assert pages[0][0] is None and pages[1][0] and pages[2][0]     # each page carried the previous cursor
    assert pages[-1][2] is False                                    # the drain stopped on the short page
    assert len({item["id"] for item in items}) == 25
    store.close()


def test_drain_sessions_default_page_reads_a_whole_inventory_in_one_call(monkeypatch):
    store = _store(25)
    room = Room.over(store, clock=lambda: T0)
    calls = []
    original = Room.sessions
    monkeypatch.setattr(Room, "sessions",
                        lambda self, **kw: calls.append(kw) or original(self, **kw))
    items, last = pane_room.drain_sessions(room)
    assert len(items) == 25 and pane_room.drain_ok(last) and len(calls) == 1
    assert calls[0]["cursor"] is None and pane_room.DRAIN_PAGE >= 25
    store.close()


class _CountingPrograms(OpenCodePrograms):
    """The real first-read and publish path; only the snapshot's own construction is counted and slowed."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.snapshots = 0

    def _read_snapshot(self, limit, *, full=False):
        self.snapshots += 1
        time.sleep(0.05)
        return {"result": {"schemaVersion": 1, "backend": "opencode", "status": "complete", "sessions": [],
                           "read": 0, "observedAt": self.clock()},
                "unknown_ids": frozenset(), "evidence": [], "full_scan": True, "room_error": None}


def test_concurrent_first_reads_run_one_snapshot_and_all_are_served_it():
    reader = _CountingPrograms(request=lambda *a, **k: {}, clock=lambda: T0, spawn=lambda work: None)
    results, errors = [], []

    def call():
        try:
            results.append(reader.programs('all'))
        except BaseException as error:  # noqa: BLE001 -- the assertion below reports it
            errors.append(error)

    threads = [threading.Thread(target=call, name=f"reader-{n}") for n in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors and len(results) == 10
    assert reader.snapshots == 1                                        # ten callers, one drain
    assert all(result.get('status') == 'complete' for result in results)
    assert reader.programs('all')['status'] == 'complete'               # a warm read serves the cache: still one


def test_a_failed_first_read_clears_the_single_flight_and_the_next_caller_leads(monkeypatch):
    import pytest

    reader = _CountingPrograms(request=lambda *a, **k: {}, clock=lambda: T0, spawn=lambda work: None)
    state = {"fail": True}

    def flaky(limit, *, full=False):
        reader.snapshots += 1
        if state["fail"]:
            raise RuntimeError("inventory read broke")
        return {"result": {"schemaVersion": 1, "backend": "opencode", "status": "complete", "sessions": [],
                           "read": 0, "observedAt": reader.clock()},
                "unknown_ids": frozenset(), "evidence": [], "full_scan": True, "room_error": None}

    monkeypatch.setattr(reader, "_read_snapshot", flaky)
    with pytest.raises(RuntimeError):                                  # the leader's own failure stays its caller's
        reader.programs('all')
    assert reader.inventory_loading is False                           # the next caller may lead again
    assert reader.cached is None                                       # nothing partial was published
    state["fail"] = False
    assert reader.programs('all')['status'] == 'complete'
    assert reader.snapshots == 2                                       # the failed leader did not stick
