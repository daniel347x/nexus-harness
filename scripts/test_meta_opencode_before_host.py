"""P3 [ap:Y1I5DT] E1.2: OpenCode cards ahead of every host call. ``Meta.step`` commits in two ``meta`` transactions:
A (the OpenCode feed, its changed sessions' rows and events, the OpenCode cursor) before the Claude feed is first read;
B (everything else), whose planning sees A's sessions in memory. Through the real Meta step on in-memory adapters: the
Claude host double records what the engine store holds when it is first asked, and one never answers at all."""
from __future__ import annotations

import threading

from engine.meta import index
from test_engine_meta import C1, P, T0, build, card, socket_name

W = "ses_worker00000000000000001"
SOCKET = "[ap:SOCK01]"
NODE = "sock-uuid"
LAUNCH = {"v": 1, "kind": "launch", "sender": C1, "sender_kind": "conductor", "socket": SOCKET}
FOLLOW_UP = {"v": 1, "kind": "follow-up", "sender": C1, "sender_kind": "conductor", "socket": SOCKET}


def worker(*, updated: float, created: float = T0 + 1) -> dict:
    """An OpenCode worker on SOCK01, launched by the Conductor C1 of program P."""
    return {"id": W, "title": "a worker", "time": {"created": created * 1000, "updated": updated * 1000},
            "metadata": {"program": P, "socket": SOCKET, "parent_seat": C1, "kind": "seat"}}


def message(mid: str, at: float, stamp: dict) -> dict:
    return {"id": mid, "time": {"created": at * 1000}, "metadata": {"stamp": stamp}}


def held(meta) -> dict:
    """What the engine store holds now: the OpenCode cursor's time, the worker's row, the journal's kinds and the leg."""
    row = index.session(meta.store, W) or {}
    return {"at": (index.cursors(meta.store).get("opencode") or {}).get("at"), "busy": row.get("busy"),
            "phase": row.get("phase"), "assignment": row.get("assignment"),
            "events": [(e.kind, e.session) for e in meta.changes().events],
            "leg": (index.leg(meta.store, SOCKET) or {}).get("status")}


def watch_first_host_call(meta) -> list[dict]:
    """The Claude host records what the store holds at each ``changes`` call, then answers as before."""
    host, seen = meta.feeds["claude"], []
    answer = host.changes

    def changes(since, limit):
        seen.append(held(meta))
        return answer(since, limit)
    host.changes = changes
    return seen


def started(*, children=None):
    """Program P with its Conductor C1 on the Claude host, its first pass done (every backend's baseline read)."""
    meta, f, _ = build(children=children)
    meta.feeds["claude"].put(card(C1, title="the Conductor", busy=True))
    assert meta.step(T0)["errors"] == []
    return meta


def test_opencode_commits_before_first_host_call():
    meta = started()
    opencode = meta.feeds["opencode"]
    seen = watch_first_host_call(meta)

    opencode.messages[W] = [message("msg_1", T0 + 1, LAUNCH)]
    opencode.write(worker(updated=T0 + 2))
    opencode.busy.add(W)
    assert meta.step(T0 + 5)["errors"] == []
    first = seen[0]
    assert first["at"] == T0 + 5                              # A's cursor, this pass's, before the host was asked
    assert (first["busy"], first["assignment"]) == (1, "msg_1")
    assert ("seat.started", W) in first["events"] and ("steer.arrived", W) in first["events"]

    opencode.busy.discard(W)                                  # its turn ends: the seat.ended is A's too
    opencode.write(worker(updated=T0 + 8))
    assert meta.step(T0 + 10)["errors"] == []
    second = seen[1]
    assert (second["at"], second["busy"], second["phase"]) == (T0 + 10, 0, "done")
    assert ("seat.ended", W) in second["events"]
    # A session appears in one transaction only: each of its events is recorded once
    events = [(e.kind, e.session) for e in meta.changes().events]
    assert events.count(("seat.started", W)) == 1 and events.count(("seat.ended", W)) == 1


def test_never_answering_host_keeps_opencode_cards_fresh():
    meta = started()
    opencode, host = meta.feeds["opencode"], meta.feeds["claude"]
    asked, release, failures = threading.Event(), threading.Event(), []

    def never(since, limit):                 # the host takes the call and never answers (the pass's bound cuts it)
        asked.set()
        release.wait(10)
        raise TimeoutError("the Claude host never answered")
    host.changes = never

    def one_pass(now: float, expect: dict) -> None:
        asked.clear()
        release.clear()
        report: dict = {}
        thread = threading.Thread(target=lambda: report.update(meta.step(now)), daemon=True)
        thread.start()
        try:
            assert asked.wait(10), "the step never reached the Claude host"
            now_held = held(meta)            # while the host still holds the call
            assert now_held["at"] == now, "the OpenCode cursor waits behind the host"
            assert {k: now_held[k] for k in expect} == expect
        finally:
            release.set()
            thread.join(10)
        assert not thread.is_alive()
        failures.extend(report.get("errors") or [])

    opencode.write(worker(updated=T0 + 2))
    opencode.busy.add(W)
    one_pass(T0 + 5, {"busy": 1})
    opencode.busy.discard(W)
    opencode.write(worker(updated=T0 + 8))
    one_pass(T0 + 10, {"busy": 0, "phase": "done"})
    one_pass(T0 + 15, {"busy": 0, "phase": "done"})          # nothing changed: the cursor still moves every pass
    assert all(line.startswith("claude:") for line in failures) and failures
    assert (index.cursors(meta.store).get("claude") or {}).get("state") == "silent"


def test_b_sees_a_sessions_for_reattribution():
    meta = started(children=[{"id": NODE, "name": socket_name("SOCK01", "build", 1), "created": T0}])
    opencode, records = meta.feeds["opencode"], meta.feeds["records"]
    opencode.messages[W] = [message("msg_1", T0 + 1, LAUNCH)]
    opencode.write(worker(updated=T0 + 2))
    opencode.busy.add(W)
    assert meta.step(T0 + 5)["errors"] == []
    assert index.session(meta.store, W)["assignment"] == "msg_1"

    opencode.busy.discard(W)                                  # its Result lands on the socket
    opencode.write(worker(updated=T0 + 8))
    records.sockets[SOCKET] = {"name": socket_name("SOCK01", "build", 1), "id": NODE,
                               "note": "The task.\n\n## Result\nLeg 1 landed.\n"}
    meta.feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": NODE})
    assert meta.step(T0 + 10)["errors"] == []
    leg = index.leg(meta.store, SOCKET)
    assert (leg["status"], leg["execution_id"], leg["message_uuid"]) == ("done", W, "msg_1")

    seen = watch_first_host_call(meta)                        # a follow-up reaches the OpenCode worker: A takes it
    opencode.messages[W].append(message("msg_2", T0 + 12, FOLLOW_UP))
    opencode.write(worker(updated=T0 + 13))
    opencode.busy.add(W)
    assert meta.step(T0 + 15)["errors"] == []
    assert (seen[0]["assignment"], seen[0]["leg"]) == ("msg_2", "done")   # A committed; B's judgment still to come
    leg = index.leg(meta.store, SOCKET)
    assert (leg["status"], leg["heading"], leg["landed_at"]) == ("running", None, None)   # B saw A's new episode
    reopened = [(e.facts.get("status"), e.facts.get("previous")) for e in meta.changes().events
                if e.kind == "leg.changed" and e.subject == SOCKET]
    assert reopened[-1] == ("running", "done")
    assert [k for k, s in held(meta)["events"] if s == W].count("seat.started") == 1
