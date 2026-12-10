"""The role clock (spec [ap:D0GOY0] §13.1, §13.3; S-B): duties are the role's, the keeper wakes whoever holds the role
when one is due, and no agent arms a timer. Symptom 4's regression, a handover between a wake and its done, the
reminder, the reboot, done's refusal of a retired holder, the nudge, the watch held through the inbox, and the
duty-kind registry calling S-A's batch step."""
from __future__ import annotations

import pytest

from engine.seats import Refused, clock, duties, queue
from fixtures.w1_fixtures import plant_heartbeat
from test_engine_seats import A, B, C, FakeBackend, live_mail, wired

T0 = 1_800_000_000.0
M = 60.0
P = "cc-pppppppp-0000-0000-0000-000000000009"   # the primary


def checkins(backend, session=None):
    return [m for m in backend.sent if "Check-in due" in m["message"] and (session is None or m["session"] == session)]


def test_symptom_4_a_check_in_due_at_50_after_a_handover_at_40_reaches_the_successor_once_never_the_predecessor():
    s, backend = wired()
    s.hand_over("inbox", to=A, page="[ap:INBOXA]", now=T0)
    assert s.holder("watch").session == A                           # no #mgr-watch page: the inbox holds the watch
    clock.record_done(s.store, "watch", "check-in", next_at=T0 + 50 * M, now=T0)
    s.hand_over("inbox", to=B, page="[ap:INBOXB]", now=T0 + 40 * M)   # the handover at :40
    for at in (T0 + 45 * M, T0 + 50 * M, T0 + 50 * M + 5, T0 + 55 * M):
        plant_heartbeat(s.store, at=at)
        s.step(at)
    assert [m["session"] for m in checkins(backend)] == [B]         # once, on the successor; never on A
    assert [m["session"] for m in backend.sent if m["session"] == A] == [A]   # A got only its stand-down line
    row = clock.duty(s.store, "watch", "check-in")
    assert (row["state"], row["woken_session"], row["due_at"]) == ("woken", B, T0 + 50 * M)
    s.done("watch", "check-in", session=B, now=T0 + 56 * M)
    assert clock.duty(s.store, "watch", "check-in")["due_at"] == T0 + 56 * M + 50 * M


def test_a_duty_woken_then_handed_over_before_done_is_woken_again_on_the_successor_and_the_retired_done_refused():
    s, backend = wired()
    s.hand_over("allocator", to=A, page="[ap:ALLOCA]", now=T0)
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 50 * M, now=T0)
    plant_heartbeat(s.store, at=T0 + 50 * M)
    s.step(T0 + 50 * M)
    s.hand_over("allocator", to=B, page="[ap:ALLOCB]", now=T0 + 52 * M)
    plant_heartbeat(s.store, at=T0 + 52 * M + 5)
    s.step(T0 + 52 * M + 5)
    plant_heartbeat(s.store, at=T0 + 52 * M + 10)
    s.step(T0 + 52 * M + 10)
    wakes = [m["session"] for m in backend.sent if "Allocator wake due" in m["message"]]
    assert wakes == [A, B]                                          # the new holder is woken for the same due time
    with pytest.raises(Refused, match="You are retired: Allocator-002 holds the allocator"):
        s.done("allocator", "wake", session=A, now=T0 + 53 * M)
    assert clock.duty(s.store, "allocator", "wake")["state"] == "woken"   # the refusal changed nothing
    row = s.done("allocator", "wake", session=B, next=15 * M, now=T0 + 54 * M)
    assert (row["state"], row["due_at"], row["woken_session"]) == ("done", T0 + 69 * M, None)
    with pytest.raises(ValueError, match="at most two hours"):
        s.done("allocator", "wake", session=B, next=3 * 3600, now=T0 + 55 * M)
    with pytest.raises(ValueError, match="the keeper runs it"):
        s.done("inbox", "batch", session=C)


def test_the_same_holder_is_reminded_once_ten_minutes_after_its_wake_then_once_a_period():
    s, backend = wired()
    s.hand_over("allocator", to=A, now=T0)
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + M, now=T0)
    for minutes in (1, 5, 10, 11, 12, 30, 61, 62, 111, 112):
        plant_heartbeat(s.store, at=T0 + minutes * M)
        s.step(T0 + minutes * M)
    sent = [m["message"] for m in backend.sent if "Allocator wake due" in m["message"]]
    assert len(sent) == 4 and "Reminder" not in sent[0] and all("Reminder: it was due" in t for t in sent[1:])


def test_a_wake_that_predates_the_reboot_is_sent_again_once_and_a_busy_holder_is_tried_again_after_30_seconds():
    s, backend = wired()
    s.hand_over("allocator", to=A, now=T0)
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + M, now=T0)
    plant_heartbeat(s.store, at=T0 + M)
    s.step(T0 + M)                                                   # woken before the reboot
    boot = T0 + 3 * M
    backend.busy.add(A)
    plant_heartbeat(s.store, at=T0 + 4 * M)
    s.step(T0 + 4 * M, boot_at=boot)                                # mid-turn: refused, never into the turn
    plant_heartbeat(s.store, at=T0 + 4 * M + 10)
    s.step(T0 + 4 * M + 10, boot_at=boot)                           # not before 30 seconds
    backend.busy.clear()
    plant_heartbeat(s.store, at=T0 + 4 * M + 31)
    s.step(T0 + 4 * M + 31, boot_at=boot)
    plant_heartbeat(s.store, at=T0 + 5 * M)
    s.step(T0 + 5 * M, boot_at=boot)
    assert [m["when"] for m in backend.sent] == ["idle", "idle"]
    assert len([m for m in backend.sent if m["session"] == A]) == 2   # the original wake and one after the boot


def test_a_duty_never_set_is_first_due_one_period_after_its_holder_started_never_in_the_past():
    s, backend = wired()
    s.hand_over("allocator", to=A, now=T0)
    plant_heartbeat(s.store, at=T0 + 49 * M)
    s.step(T0 + 49 * M)
    assert backend.sent == [] and clock.duty(s.store, "allocator", "wake")["due_at"] == T0 + 50 * M
    plant_heartbeat(s.store, at=T0 + 50 * M)
    s.step(T0 + 50 * M)
    assert len(backend.sent) == 1
    late, backend2 = wired()
    late.hand_over("allocator", to=B, now=T0)
    plant_heartbeat(late.store, at=T0 + 300 * M)
    late.step(T0 + 300 * M)                                          # the keeper first looks long after: due now
    assert clock.duty(late.store, "allocator", "wake")["due_at"] == T0 + 300 * M and len(backend2.sent) == 1


def test_an_item_never_disposed_of_is_nudged_on_the_holder_now_once_per_period():
    s, backend = wired()
    s.hand_over("inbox", to=A, now=T0)
    n = queue.admit(s.store, "inbox", {"state": "new", "sender": "[ap:PROG01]", "text": "Finished."}, now=T0)
    s.hand_over("inbox", to=B, now=T0 + 5 * M)                     # the retiring holder never saw it
    for minutes in (19, 21, 22, 41, 42):
        plant_heartbeat(s.store, at=T0 + minutes * M)
        s.step(T0 + minutes * M)
    nudges = [m for m in backend.sent if "wait" in m["message"] and "disposition" in m["message"]]
    assert [m["session"] for m in nudges] == [B] and f"📥{n}" in nudges[0]["message"]
    item = queue.read(s.store, "inbox")["items"][str(n)]            # past twice that, the batch carries it
    assert item["state"] == "held" and item["unseen"] is True


def test_the_watch_is_held_through_the_inbox_until_a_page_holds_it_and_its_check_in_follows_the_holder():
    s, backend = wired()
    s.hand_over("inbox", to=A, now=T0)
    assert s.holds("watch", A).ok and not s.holds("watch", B).ok
    plant_heartbeat(s.store, at=T0 + M)
    assert s.health("watch", now=T0 + M).state == "covering" and s.health("watch", now=T0 + M).facts["through"] == "inbox"
    s.hand_over("watch", to=C, title="Manager-Session-341-a", page="[ap:WATCHP]", ending="adopted", tell=False, now=T0)
    assert s.holder("watch").session == C and not s.holds("watch", A).ok
    clock.record_done(s.store, "watch", "check-in", next_at=T0 + M, now=T0)
    plant_heartbeat(s.store, at=T0 + M)
    s.step(T0 + M)
    s.stand_down("watch", tell=False, now=T0 + 2 * M)               # the page closed: the inbox takes the watch back
    assert s.holder("watch").session == A
    plant_heartbeat(s.store, at=T0 + 3 * M)
    s.step(T0 + 3 * M)
    assert [m["session"] for m in checkins(backend)] == [C, A]


def test_the_registry_names_one_step_per_closed_kind_and_calls_the_batch_state_machine_one_step_per_pass():
    assert [duties.step(k).__name__ for k in duties.KINDS] == ["wake", "nudge", "advance"]
    with pytest.raises(ValueError, match="unknown duty kind"):
        duties.step("poke")
    s, backend = wired()
    s.hand_over("inbox", to=A, now=T0)
    s.hand_over("primary", to=P, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    queue.admit(s.store, "inbox", {"state": "held", "held_at": T0, "sender": "[ap:PROG01]", "summary": "Finished.",
                                   "reply": "program:[ap:PROG01]"}, now=T0)
    with queue.edit(s.store, "inbox") as doc:                       # the window the inbox's hold opened
        doc["window"] = {"opened_at": T0, "every": 15 * M, "why": "held", "due_at": T0 + 15 * M}
    relays: list = []
    world = {"batch": {"primary": lambda seats: None,               # B0125: Workflowy unreadable at send
                       "reader": lambda conversation, mid: ("answered", "B0001.1 → [ap:PROG01]: well done"),
                       "relay": lambda **line: relays.append(line) or (0, "sent"),
                       "log": lambda event, **fields: None, "publisher": lambda: None}}
    plant_heartbeat(s.store, at=T0 + 16 * M)
    said = [s.step(T0 + 16 * M + k, world=world)["did"] for k in range(5)]
    batch_lines = [line for lines in said for line in lines if line.startswith("B0001")]
    assert batch_lines[0].startswith("B0001 composed") and batch_lines[1].startswith("B0001 sent to Manager-Session-341")
    assert batch_lines[2].startswith("B0001 answered") and batch_lines[3].startswith("B0001 settled: 1 sent")
    assert [m["session"] for m in backend.sent] == [P] and relays[0]["text"] == "well done"


def test_third_role_is_one_declaration_its_duty_woken_on_the_holder_now_and_listed(tmp_path, monkeypatch, capsys):
    """§11.2 through S-B: one [role.archivist] entry and no module file edited; the keeper's pass wakes Archivist-001 at
    +30 minutes once, the next wake reaches Archivist-002 and never 001, its health reads covering then overdue when a
    wake is missed, and `oc.sh standing health --json` and oc.sh managers' standing reading list it."""
    import json
    import oc_managers
    import oc_standing
    import time
    from engine.door import Door
    from engine.seats import Seats
    from engine.store import Store
    from test_engine_seats import ARCHIVIST, ROLES_PATH
    path = tmp_path / "standing_roles.toml"
    path.write_text(ROLES_PATH.read_text(encoding="utf-8") + ARCHIVIST, encoding="utf-8")
    monkeypatch.setenv("OC_STANDING_ROLES", str(path))
    store = Store.open()
    backend = FakeBackend()
    s = Seats(store, door=Door(store, {"claude": backend, "opencode": backend}))
    live_mail(store, s)
    s.hand_over("archivist", to=A, page="[ap:ARCH01]", now=T0)
    plant_heartbeat(store, at=T0 + 29 * M)
    s.step(T0 + 29 * M)
    plant_heartbeat(store, at=T0 + 30 * M)
    s.step(T0 + 30 * M)
    plant_heartbeat(store, at=T0 + 30 * M + 5)
    s.step(T0 + 30 * M + 5)
    s.done("archivist", "wake", session=A, now=T0 + 31 * M)
    plant_heartbeat(store, at=T0 + 32 * M)
    assert s.health("archivist", now=T0 + 32 * M).state == "covering"
    s.hand_over("archivist", to=B, page="[ap:ARCH02]", now=T0 + 40 * M)
    plant_heartbeat(store, at=T0 + 61 * M)
    s.step(T0 + 61 * M)
    wakes = [m["session"] for m in backend.sent if "Archivist wake due" in m["message"]]
    assert wakes == [A, B]
    plant_heartbeat(store, at=T0 + 62 * M)
    assert s.health("archivist", now=T0 + 62 * M).state == "starting"      # within its grace
    plant_heartbeat(store, at=T0 + 72 * M)
    assert s.health("archivist", now=T0 + 72 * M).state == "overdue"       # the wake not done ten minutes on
    # `oc.sh standing health` now asks the index for the holder's liveness: B is an open OpenCode session.
    from engine.meta import _lifecycle, index
    from fixtures.w1_fixtures import make_card1
    now = time.time()
    plant_heartbeat(store, at=now)
    index.ensure(store)
    card = make_card1(B, phase="done", updated_at=now)
    with store.write("meta") as tx:
        index.put_sessions(tx, [_lifecycle(
            {"id": B, "backend": "opencode", "created": now, "recency": now, "updated_at": now,
             "facts": {"card1": card}, "busy": 0, "tracked": 1, "archived": 0, "place": "UNPLACED",
             **card.get("identity", {})}, now=now)])
        index.set_cursor(tx, "opencode", "0", now=now)
        index.set_cursor(tx, "opencode.history", "0", now=now)
    assert oc_standing.main(["health", "archivist", "--json", "--no-host"]) == 0
    listed = json.loads(capsys.readouterr().out)["archivist"]
    assert listed["title"] == "Archivist-002" and listed["status"] in ("covering", "starting", "overdue")
    assert oc_managers.read_standing()["roles"]["archivist"]["title"] == "Archivist-002"


# ------------------------------------------------------------------ W2 [ap:RZ9HAO]: a first wake, interrupted

@pytest.mark.parametrize("outcome", ["completed", "still pending"])
def test_a_first_wake_interrupted_after_the_doors_outcome_wakes_the_successor_never_marked_from_the_predecessors_key(
        outcome):
    from engine.door import Door
    from engine.seats import Seats, load
    from engine.store import Store
    from test_engine_seats import Interrupted, LostReply, interrupted_after_the_door
    store = Store.memory()
    backend = LostReply()
    s = Seats(store, load(), door=Door(store, {"claude": backend, "opencode": backend}))
    live_mail(store, s)
    s.hand_over("allocator", to=A, now=T0 - 4000, tell=False)
    clock.record_done(s.store, "allocator", "wake", next_at=T0, now=T0 - 3000)
    duty = next(d for d in s.roles.role("allocator").duties if d.name == "wake")
    backend.lose = 0 if outcome == "completed" else 1                # still pending: the Door keeps its intent
    with interrupted_after_the_door(s), pytest.raises(Interrupted):  # the keeper stops before its duty row
        clock.wake(s, "allocator", duty, now=T0)
    s.hand_over("allocator", to=B, now=T0 + 1, tell=False)
    clock.wake(s, "allocator", duty, now=T0 + 2)
    woken = [m["session"] for m in backend.sent]
    assert woken == ([A, B] if outcome == "completed" else [B])
    row = clock.duty(s.store, "allocator", "wake")
    assert (row["state"], row["woken_session"], row["detail"]["sent"]) == ("woken", B, f"allocator:wake:{int(T0)}@{B}")
    clock.wake(s, "allocator", duty, now=T0 + 3)                     # the same due instance: never woken twice
    assert [m["session"] for m in backend.sent] == woken
