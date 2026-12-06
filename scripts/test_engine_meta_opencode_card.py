"""Program Core's OpenCode card writer ([ap:E7O4O0] §2.5–2.6, U05 [ap:DJYJQ4]): its one decision
(``engine.meta.opencode.observe``), the Ledger's CF-06 (an idle listed session's inbox), the card's version and index
identity, and the OpenCode observation ahead of the Claude host's reads. In-memory only."""
from __future__ import annotations

import pytest

from engine.meta import index
from engine.meta.opencode import observe
from oc_client import OpenCodeError
from test_engine_meta import P, T0, build

SID = "ses_card0001"
IDLE = {"id": "msg_idle", "type": "idle", "outcome": "succeeded"}
HISTORY = [{"id": "msg_in", "type": "user"}, {"id": "msg_out", "type": "assistant"}, IDLE]


def fails(error):
    def read():
        raise error
    return read


def seen(session=None, *, active=False, inbox=(), messages=HISTORY, shells=(), watched=None):
    session = {"id": SID, "time": {"created": T0 * 1000}} if session is None else session
    as_read = lambda value: value if callable(value) else (lambda: list(value))   # noqa: E731
    return observe(session, active=active, inbox=as_read(inbox), messages=as_read(messages),
                   shells=as_read(shells), watched=watched, now=T0 + 600)


def test_archive_is_a_fact_beside_the_phase_and_only_a_404_is_gone():
    archived = {"id": SID, "time": {"created": T0 * 1000, "archived": T0 * 1000 + 5}}
    assert (seen(archived, active=True).phase, seen(archived, active=True).archived) == ("running", True)
    assert (seen(archived).phase, seen(archived).archived, seen(archived).witness) == ("done", True, IDLE)
    assert observe(None, active=False, inbox=list, messages=list, shells=list).phase == "gone"
    assert seen(inbox=fails(OpenCodeError(404, "SessionNotFoundError", "gone"))).phase == "gone"


@pytest.mark.parametrize("kw,phase", [
    ({"inbox": [{"id": "msg_queued"}]}, "waiting"),                             # a pending input, no execution yet
    ({"shells": [{"id": "sh_1", "status": "running"}]}, "waiting"),            # its own background shell
    ({"watched": lambda: 1}, "waiting"),                                        # a Switchboard watch it owns
    ({"inbox": fails(TimeoutError("inbox"))}, "unknown"),                       # never an empty inbox when unread
    ({"messages": fails(ConnectionError("refused"))}, "unknown"),
    ({"shells": fails(ValueError("registry"))}, "unknown"),                     # never done when shells are unread
    ({"messages": HISTORY[:-1]}, "unknown"),                                    # left active with no closing witness
    ({"messages": []}, "attention"),                                            # never started, past the grace
    ({}, "done"),                                                               # all three work reads empty
])
def test_idle_only_when_all_three_work_reads_say_so(kw, phase):
    assert seen(**kw).phase == phase


def test_a_pending_input_decides_without_reading_history():
    reads = []
    got = seen(inbox=[{"id": "msg_queued"}], messages=lambda: reads.append("history") or HISTORY)
    assert got.phase == "waiting" and got.messages is None and reads == []


def opencode_session(updated: float) -> dict:
    return {"id": SID, "title": "a worker", "metadata": {"program": P, "kind": "seat", "socket": "[ap:SOCK01]"},
            "time": {"created": T0 * 1000, "updated": updated * 1000}}


def test_cf06_an_idle_session_listed_again_has_its_inbox_read_and_a_parked_input_reads_waiting():
    meta, f, _ = build()
    f["opencode"].write(opencode_session(T0))
    assert meta.step(T0)["errors"] == []
    assert meta.step(T0 + 5)["errors"] == []                             # re-listed at the cursor, not updated: no read
    assert meta.session(SID).state.value == "idle" and f["opencode"].inbox_reads == []
    events = len(meta.changes().events)
    reader = f["opencode"].pending

    def down(_sid):
        raise ConnectionError("inbox unreadable")
    f["opencode"].pending = down
    f["opencode"].write(opencode_session(T0 + 8))
    report = meta.step(T0 + 8)
    assert any(line.startswith(f"inbox {SID}") for line in report["errors"])   # named; nothing else changes
    assert meta.session(SID).state.value == "idle"
    f["opencode"].pending = reader
    f["opencode"].inboxes[SID] = [{"id": "msg_queued"}]                 # the App's queued send (resume=False)
    f["opencode"].write(opencode_session(T0 + 10))
    assert meta.step(T0 + 10)["errors"] == []
    assert f["opencode"].inbox_reads == [SID]
    assert meta.session(SID).state.value == "waiting"
    assert len(meta.changes().events) == events                         # no turn ended: nothing announced


def test_each_session_write_takes_a_version_and_a_rebuilt_index_a_new_identity():
    meta, f, _ = build()
    f["opencode"].write(opencode_session(T0))
    assert meta.step(T0)["errors"] == []
    first = index.session_changes(meta.store, 0)
    assert [r["id"] for r in first["rows"]] == [SID] and first["rows"][0]["version"] == first["version"] >= 1
    f["opencode"].write(opencode_session(T0 + 10))
    assert meta.step(T0 + 10)["errors"] == []
    later = index.session_changes(meta.store, first["version"], identity=first["identity"])
    assert [r["id"] for r in later["rows"]] == [SID] and later["version"] > first["version"] and not later["reset"]
    assert index.session_changes(meta.store, later["version"], identity=first["identity"])["rows"] == []
    index.drop(meta.store)
    assert meta.step(T0 + 20)["errors"] == []
    rebuilt = index.session_changes(meta.store, later["version"], identity=first["identity"])
    assert rebuilt["reset"] and rebuilt["identity"] != first["identity"] and [r["id"] for r in rebuilt["rows"]] == [SID]


def test_the_opencode_observation_is_read_before_the_claude_hosts():
    meta, f, _ = build()
    order = []
    page, changes = f["opencode"].page, f["claude"].changes
    f["opencode"].page = lambda token: order.append("opencode") or page(token)
    f["claude"].changes = lambda since, limit: order.append("claude") or changes(since, limit)
    assert meta.step(T0)["errors"] == []
    assert order.index("opencode") < order.index("claude")
