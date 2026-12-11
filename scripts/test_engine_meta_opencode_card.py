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
    """Ledger BTDR9K CF-06, re-expressed on card/1 (P3 [ap:Y1I5DT] E2.1): an idle session listed again is not read; one
    updated while idle has its inbox read inside the card writer's one observation (``card_reads``, never ``pending``),
    which names an unreadable read and changes nothing; a parked input makes its card read waiting, and no turn ends."""
    meta, f, _ = build()
    f["opencode"].write(opencode_session(T0))
    assert meta.step(T0)["errors"] == []
    assert meta.step(T0 + 5)["errors"] == []                             # re-listed at the cursor, not updated: no read
    assert meta.session(SID).state.value == "idle" and f["opencode"].card_reads == [SID]
    assert f["opencode"].inbox_reads == []                               # the card writer's observation, not pending()
    events = len(meta.changes().events)
    writer = f["opencode"].card

    def down(*_a, **_k):
        raise ConnectionError("inbox unreadable")
    f["opencode"].card = down
    f["opencode"].write(opencode_session(T0 + 8))
    report = meta.step(T0 + 8)
    assert any(line.startswith(f"card {SID}") for line in report["errors"])   # named; nothing else changes
    assert meta.session(SID).state.value == "idle"
    f["opencode"].card = writer
    f["opencode"].inboxes[SID] = [{"id": "msg_queued"}]                 # the App's queued send (resume=False)
    f["opencode"].write(opencode_session(T0 + 10))
    assert meta.step(T0 + 10)["errors"] == []
    assert f["opencode"].card_reads == [SID, SID]                       # the first pass's and this update's
    assert meta.session(SID).state.value == "waiting"
    seen = [e.kind for e in meta.changes().events][events:]             # W4-E: a parked idle → waiting move is news
    assert seen.count("session.changed") == 1, seen                     # to the followers: one record-only event,
    assert "seat.ended" not in seen, seen                               # never a turn end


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


def test_a_failed_location_makes_only_its_sessions_unknown(monkeypatch):
    """§2.5: each loaded location's shell registry is read on its own; a failure there leaves that location's sessions
    unknown and the others stand (the production reader, then the fresh batch through it). P3 [ap:Y1I5DT] E2.1: the
    fresh batch's reading is the card writer's — a session on the failed location gets an unknown card (production:
    ``ServerOpenCode.card`` raises from the failed read, ``opencode.observe`` keeping it unknown), so the double's
    card writer is scripted with that same unknown card by its phase."""
    import oc_client
    from engine.meta.feeds import ServerOpenCode

    def get(path, timeout=None):
        if path == "/api/debug/location":
            return [{"directory": "/good"}, {"directory": "/bad"}]
        if "%2Fbad" in path or "/bad" in path:
            raise TimeoutError("this registry does not answer")
        return [{"id": "sh_1", "status": "running", "metadata": {"sessionID": "ses_good0001"}}]
    monkeypatch.setattr(oc_client, "oc_get", get)
    owners, failed = ServerOpenCode().shells_by_location()
    assert set(owners) == {"ses_good0001"} and failed == {"/bad"}

    meta, f, _ = build()
    for sid, where in (("ses_good0001", "/good"), ("ses_bad00001", "/bad"), ("ses_good0002", "/good")):
        f["opencode"].write({**opencode_session(T0), "id": sid, "location": {"directory": where}})
    assert meta.step(T0)["errors"] == []
    f["opencode"].running_shells = {"ses_good0001": [{"id": "sh_1", "status": "running"}]}
    f["opencode"].phases["ses_bad00001"] = ("unknown", "its background shells could not be read (503 location)")
    got = meta.sessions(["ses_good0001", "ses_bad00001", "ses_good0002"], fresh=True)
    assert {sid: view.state.value for sid, view in got.items()} == {
        "ses_good0001": "waiting", "ses_bad00001": "UNKNOWN", "ses_good0002": "idle"}
