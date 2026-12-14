"""P3 rev 2.4, E2.2 to E2.7: one watch item per open cause, dispositions and their terms."""
from __future__ import annotations

import copy
import io
import json
from types import SimpleNamespace

import pytest

from engine.seats import Seats, queue
from engine.store import Store
from test_engine_meta import C1, C2, P, T0, build, card


def watch():
    from engine.seats import watch as module
    return module


def item(reason="work_unknown", *, subject=C1, generation=3, at=T0, detail=None):
    return {"key": [subject, generation, reason], "reason": reason, "raised_at": at,
            "detail": {"class": "job", "program": None, **(detail or {})}, "disposed": None}


def row(store, n):
    return queue.read(store, "watch")["items"][str(n)]


def held_seats():
    seats = Seats(Store.memory())
    seats.hand_over("inbox", to=C1, now=T0, tell=False)
    return seats


def test_raised_once_per_key():
    store = Store.memory()
    w = watch()
    original = item()
    n = w.raise_item(store, original, source="card")
    before = store.db.total_changes
    assert w.raise_item(store, copy.deepcopy(original), source="card") == n
    assert store.db.total_changes == before
    assert n == 1 and len(queue.open_items(queue.read(store, "watch"))) == 1
    assert row(store, n)["source"] == "card"
    assert json.loads(store.read("SELECT key FROM seats_item_keys")[0]["key"]) == original["key"]
    w.dispose(store, n, by={"kind": "watch_seat", "ref": "item:1", "attested": False}, how="close", at=T0 + 1)
    before = store.db.total_changes
    assert w.raise_item(store, original, source="card") == n
    assert store.db.total_changes == before and row(store, n)["state"] == "settled"
    assert original["disposed"] is None


def test_admission_and_key_roll_back_together(monkeypatch):
    w, store = watch(), Store.memory()
    queue.ensure(store)
    original = queue.admit

    def broken(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("interrupted admission")

    monkeypatch.setattr(queue, "admit", broken)
    with pytest.raises(RuntimeError, match="interrupted admission"):
        w.raise_item(store, item(), source="card")
    assert queue.read(store, "watch")["items"] == {}
    assert store.read("SELECT * FROM seats_item_keys") == []


def test_the_watch_owner_commits_intake_rows_memory_and_cursor_together():
    w, store = watch(), Store.memory()
    w.prepare_intake(store)
    cause = item()
    page = {"identity": "index fixture", "version": 9, "rows": [{"item": cause}]}

    def interrupted(row):
        w.raise_item(store, row["item"], source="card")
        w.record_finding(store, "core:fixture", {"since": T0}, at=T0)
        raise RuntimeError("interrupted owner transaction")

    with pytest.raises(RuntimeError, match="interrupted owner transaction"):
        w.intake_page(store, page, interrupted, at=T0)
    assert w.intake_cursor(store) == {} and w.finding(store, "core:fixture") == {}
    assert queue.read(store, "watch")["items"] == {}
    assert store.read("SELECT * FROM seats_item_keys") == []
    cursor = w.intake_page(store, page, lambda row: w.raise_item(store, row["item"], source="card"), at=T0)
    assert cursor == {"identity": "index fixture", "version": 9}
    assert w.intake_cursor(store) == {**cursor, "at": T0}
    assert len(queue.open_items(queue.read(store, "watch"))) == 1


def test_cleared_when_cause_gone():
    w, store = watch(), Store.memory()
    cause = item()
    n = w.raise_item(store, cause, source="card")
    assert w.clear_item(store, cause["key"], at=T0 + 5) == n
    assert (row(store, n)["state"], row(store, n)["cleared_at"]) == ("settled", T0 + 5)
    assert store.read("SELECT * FROM seats_item_keys") == []
    assert w.clear_item(store, cause["key"], at=T0 + 10) is None
    assert w.raise_item(store, cause, source="card") == n + 1


def test_changed_card_intake_sticks_after_disposal_and_clears_ended_items():
    w = watch()
    meta, feeds, _ = build()
    cause = item()
    host_card = card(C1, items=[cause], generation=3)
    feeds["claude"].put(host_card)
    assert meta.step(T0)["errors"] == []
    [opened] = queue.open_items(queue.read(meta.store, "watch"))
    assert opened["source"] == "card"
    w.dispose(meta.store, opened["n"], by={"kind": "watch_seat", "ref": "item:1", "attested": False},
              how="close", at=T0 + 1)
    feeds["claude"].put({**host_card, "recency": T0 + 5})
    assert meta.step(T0 + 5)["errors"] == []
    assert row(meta.store, opened["n"])["state"] == "settled"
    ended = {**cause, "disposed": {"by": {"kind": "collector", "ref": "cause_gone", "attested": True},
                                  "how": "cause_gone", "at": T0 + 10}}
    feeds["claude"].put({**host_card, "items": [ended], "recency": T0 + 10})
    assert meta.step(T0 + 10)["errors"] == []
    assert row(meta.store, opened["n"])["cleared_at"] == T0 + 10


def test_a_card_without_items_is_reconciled_only_while_its_session_has_card_causes(monkeypatch):
    """The intake reconciles a host card only when it carries items or its session has card causes indexed (P3
    [ap:Y1I5DT] E2.1's pass budget: every host row carries a card/1 now): a card with nothing to raise and nothing held
    is never reconciled, and a cause whose card drops its items altogether is still cleared."""
    from engine.meta import items as intake
    meta, feeds, _ = build()
    calls, real = [], intake.reconcile

    def counted(store, subject, entries, **kw):
        if kw.get("source") == "card":
            calls.append((subject, len(entries)))
        return real(store, subject, entries, **kw)
    monkeypatch.setattr(intake, "reconcile", counted)
    host_card = card(C1, items=[item()], generation=3)
    feeds["claude"].put(host_card)
    feeds["claude"].put(card(C2, generation=1))                    # no items, and nothing of its own indexed
    assert meta.step(T0)["errors"] == []
    [opened] = queue.open_items(queue.read(meta.store, "watch"))
    assert calls == [(C1, 1)]                                       # C2's card had nothing to raise or clear
    calls.clear()
    feeds["claude"].put({**host_card, "items": [], "recency": T0 + 5})   # the cause left its card altogether
    assert meta.step(T0 + 5)["errors"] == []
    assert calls == [(C1, 0)] and row(meta.store, opened["n"])["cleared_at"] == T0 + 5


def test_nudge_repeats_undisposed():
    from test_engine_switchboard import Adapter
    from engine.door import Door
    from engine.seats import clock

    w = watch()
    seats = held_seats()
    adapter = Adapter()
    seats.door = Door(seats.store, {"claude": adapter})
    n = w.raise_item(seats.store, item(), source="card")
    duty = next(d for d in seats.roles.role("watch").duties if d.name == "items")
    assert duty.kind == "nudge" and duty.after == 1800
    clock.nudge(seats, "watch", duty, now=T0 + 1801)
    clock.nudge(seats, "watch", duty, now=T0 + 1802)
    assert len(adapter.sent) == 1 and "watch" in adapter.sent[0][1]
    clock.nudge(seats, "watch", duty, now=T0 + 3601)
    assert len(adapter.sent) == 2
    w.dispose(seats.store, n, by={"kind": "watch_seat", "ref": "item:1", "attested": False},
              how="close", at=T0 + 3602)
    clock.nudge(seats, "watch", duty, now=T0 + 5401)
    assert len(adapter.sent) == 2


def test_dispose_close_records_decider(monkeypatch):
    import seat_turn
    w, seats = watch(), held_seats()
    n = w.raise_item(seats.store, item("never_started"), source="card")
    calls = []
    monkeypatch.setattr(seat_turn, "close", lambda sid, by, **kw: calls.append((sid, by, kw)) or {"ok": True})
    answer = w.act(seats, n, session=C1, how="default", at=T0 + 1)
    by = {"kind": "watch_seat", "ref": f"item:{n}", "attested": False}
    assert calls == [(C1, by, {"force": False})]
    assert answer["item"]["disposed"] == {"by": by, "how": "close", "at": T0 + 1}
    assert answer["state"] == "settled"


def test_dispose_stay_admits_hold_with_expiry(monkeypatch):
    import seat_turn
    w, seats = watch(), held_seats()
    n = w.raise_item(seats.store, item(), source="card")
    calls = []
    monkeypatch.setattr(seat_turn, "hold", lambda *a, **kw: calls.append((a, kw)) or {"ok": True})
    answer = w.act(seats, n, session=C1, how="stay", until=T0 + 7200, why="[ap:KEEP01]", at=T0 + 1)
    assert calls == [((C1, "stays", f"item:{n}"), {"expiry": T0 + 7200})]
    assert answer["item"]["disposed"]["how"] == "stay" and answer["until"] == T0 + 7200


def test_only_holder_disposes(monkeypatch, capsys):
    import oc_standing
    import seat_turn
    w, seats = watch(), held_seats()
    n = w.raise_item(seats.store, item(), source="card")
    monkeypatch.setattr(Seats, "open", classmethod(lambda cls: seats))
    monkeypatch.setattr(oc_standing, "caller_session", lambda: "ses_stranger")
    monkeypatch.setattr(seat_turn, "close", lambda *a, **kw: pytest.fail("a stranger cannot close"))
    assert oc_standing.main(["item", "watch", str(n), "--as", "default"]) == 6
    assert seats.holds("watch", "ses_stranger").refusal in capsys.readouterr().out
    assert row(seats.store, n)["state"] == "new"


def test_failed_act_records_nothing(monkeypatch):
    import seat_turn
    w, seats = watch(), held_seats()
    n = w.raise_item(seats.store, item("socket_unresolved"), source="card")
    monkeypatch.setattr(seat_turn, "close", lambda *a, **kw: {"ok": False, "code": "not_advertised", "exit": 8})
    with pytest.raises(w.ActFailed) as got:
        w.act(seats, n, session=C1, how="default", at=T0 + 1)
    assert got.value.code == "not_advertised"
    assert row(seats.store, n)["state"] == "new" and row(seats.store, n)["item"]["disposed"] is None


def test_card_for_dan_after_24h(monkeypatch):
    # rev 2.5 (E2.5): Dan's card is the 24-hour step's path only for close_stuck, release_stuck or no nameable owner
    import oc_inbox_agent
    w, seats = watch(), held_seats()
    n = w.raise_item(seats.store, item("close_stuck"), source="card")
    calls = []
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: calls.append((a, kw)) or {"delivery": "batch"})
    assert not w.escalate(seats, at=T0 + 86400 - 1)
    assert w.escalate(seats, at=T0 + 86400)
    assert len(calls) == 1 and "watch-item:" in calls[0][0][0]
    assert calls[0][1]["kind"] == "watch-item"
    assert row(seats.store, n)["item"]["disposed"] == {
        "by": {"kind": "keeper", "ref": "undisposed:24h", "attested": False}, "how": "dan", "at": T0 + 86400}
    assert not w.escalate(seats, at=T0 + 86405) and len(calls) == 1


def test_force_departure_needs_why(monkeypatch):
    import seat_turn
    w, seats = watch(), held_seats()
    n = w.raise_item(seats.store, item("never_started"), source="card")
    calls = []
    monkeypatch.setattr(seat_turn, "close", lambda *a, **kw: calls.append((a, kw)) or {"ok": True})
    with pytest.raises(ValueError, match="--why"):
        w.act(seats, n, session=C1, how="close", force=True, at=T0 + 1)
    assert calls == []
    w.act(seats, n, session=C1, how="close", force=True, why="[ap:RULE01]", at=T0 + 2)
    assert calls[0][1] == {"force": True}


def test_census_intake(monkeypatch, capsys):
    import oc_standing
    w, seats = watch(), held_seats()
    cause = item("a census reason outside session codes", subject="store:demo", generation="rev 2",
                 detail={"owner": P})
    monkeypatch.setattr(Seats, "open", classmethod(lambda cls: seats))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps([cause])))
    assert oc_standing.main(["item", "raise", "--json", "-"]) == 0
    [opened] = queue.open_items(queue.read(seats.store, "watch"))
    assert opened["source"] == "census" and opened["item"]["key"] == cause["key"]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps([cause["key"]])))
    assert oc_standing.main(["item", "clear", "--json", "-"]) == 0
    assert row(seats.store, opened["n"])["cleared_at"] is not None
    capsys.readouterr()
    monkeypatch.setattr(Seats, "open", classmethod(lambda cls: (_ for _ in ()).throw(OSError("store unavailable"))))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps([cause])))
    assert oc_standing.main(["item", "raise", "--json", "-"]) != 0
    assert "store unavailable" in capsys.readouterr().err


def test_census_default_is_the_lines_first_move():
    w, store = watch(), Store.memory()
    n = w.raise_item(store, item("over_line", subject="store:demo", generation="rev 2",
                                 detail={"owner": P}), source="census")
    assert row(store, n)["default"] == {"how": "steer", "target": P}
    n = w.raise_item(store, item("over_line", subject="workflowy:held", generation=None,
                                 detail={"owner": P}), source="census")
    assert row(store, n)["default"]["how"] == "dan"
    n = w.raise_item(store, item("over_line", subject="store:arrived", generation="rev 2",
                                 detail={"owner": P, "after_arrival": True}), source="census")
    assert row(store, n)["default"]["how"] == "dan"
    n = w.raise_item(store, item("over_line", subject="store:not-arrived", generation="rev 2",
                                 detail={"owner": P, "after_arrival": "true"}), source="census")
    assert row(store, n)["default"] == {"how": "steer", "target": P}


def disposed_stay(*, until=T0 + 100, how="stay"):
    w, store = watch(), Store.memory()
    cause = item()
    n = w.raise_item(store, cause, source="card")
    with queue.edit(store, "watch") as doc:
        doc["items"][str(n)]["until"] = until
    w.dispose(store, n, by={"kind": "watch_seat", "ref": f"item:{n}", "attested": False}, how=how, at=T0)
    return w, store, cause, n


def test_stay_reopens_at_expiry():
    w, store, cause, n = disposed_stay()
    held = {C1: {"holds": [{"class": "stays", "ref": f"item:{n}", "released": None}]}}
    assert not w.reopen(store, held, at=T0 + 99)
    assert w.reopen(store, held, at=T0 + 100) == [n]
    answer = row(store, n)
    assert answer["state"] == "new" and answer["reopened_at"] == T0 + 100
    assert answer["at"] == T0 + 100 and answer["item"]["disposed"]["how"] == "stay"
    assert w.raise_item(store, cause, source="card") == n


def test_stay_reopens_when_its_hold_is_released_early():
    w, store, _, n = disposed_stay()
    assert w.reopen(store, {C1: {"holds": []}}, at=T0 + 1) == [n]
    assert not w.reopen(store, {C1: {"holds": []}}, at=T0 + 2)


@pytest.mark.parametrize("how", ["dan", "steer", "todo"])
def test_dan_steer_todo_reopen_after_seven_days_if_still_open(how):
    w, store, _, n = disposed_stay(how=how)
    assert not w.reopen(store, {}, at=T0 + 7 * 86400 - 1)
    assert w.reopen(store, {}, at=T0 + 7 * 86400) == [n]


def test_no_reopen_once_the_cause_is_gone():
    w, store, cause, n = disposed_stay()
    w.clear_item(store, cause["key"], at=T0 + 1)
    assert not w.reopen(store, {C1: {"holds": []}}, at=T0 + 1000000)
    assert row(store, n)["state"] == "settled"


def test_an_indexed_stay_is_not_pruned_before_its_term():
    w, store, _, n = disposed_stay(until=T0 + 30 * 86400)
    with queue.edit(store, "watch") as doc:
        queue.prune(doc, T0 + 8 * 86400)
    assert row(store, n)["state"] == "settled"


def test_reaping_reads_only_the_queue():
    w, store = watch(), Store.memory()
    from engine.meta import Meta
    meta = Meta(store)
    assert meta.reaping(T0) == {"items_open": 0, "oldest_item_s": None}
    n = w.raise_item(store, item(at=T0 - 50), source="census")
    assert meta.reaping(T0) == {"items_open": 1, "oldest_item_s": 50}
    w.dispose(store, n, by={"kind": "watch_seat", "ref": "item:1", "attested": False}, how="dan", at=T0)
    assert meta.reaping(T0) == {"items_open": 0, "oldest_item_s": None}


def test_a_missed_intake_replays_committed_rows_without_a_new_host_card(monkeypatch):
    w = watch()
    meta, feeds, _ = build()
    feeds["claude"].put(card(C1, items=[item()], generation=3))
    original = w.raise_item
    failed = []

    def once(*args, **kwargs):
        if not failed:
            failed.append(True)
            raise RuntimeError("intake interrupted after Meta committed")
        return original(*args, **kwargs)

    monkeypatch.setattr(w, "raise_item", once)
    assert any("intake interrupted" in error for error in meta.step(T0)["errors"])
    assert not queue.open_items(queue.read(meta.store, "watch"))
    assert meta.step(T0 + 5)["errors"] == []
    [opened] = queue.open_items(queue.read(meta.store, "watch"))
    assert opened["item"]["key"] == item()["key"]
    assert len(queue.read(meta.store, "watch")["items"]) == 1


def rewrite_session_row(meta, sid, *, items=None):
    """Write a session's index row again through the index's own writer, which gives it a new version, so the watch
    intake reads it again (as the live rewrite of 12-12 19:12:54 UTC did); ``items`` replaces its stored card's items."""
    from engine.meta import index
    row = index.session(meta.store, sid)
    if items is not None:
        row["facts"]["card1"]["items"] = items
    with meta.store.write("meta") as tx:
        index.put_sessions(tx, [row])


def stored_legacy_card(meta, feeds, sid, legacy, *, at):
    """The live shape behind D-457: a session's indexed card that still lists an item under a combined code from before
    the codes closed (a card publishing one today is refused at intake by session_card.reason_obj): the card is indexed
    clean, then its stored card is given the legacy item through the index's own writer."""
    feeds["claude"].put(card(sid, generation=3))
    assert meta.step(at)["errors"] == []
    rewrite_session_row(meta, sid, items=[legacy])


def test_a_recorded_legacy_code_cause_is_reused_unchanged_and_its_intake_page_commits(monkeypatch):
    """D-457: a cause recorded while its combined code was still admitted (the live watch n=48 and n=51 hold
    'stalled:advisory') answers by its own key, unchanged and with no write; the intake page carrying its card commits,
    and nothing in the same pass judges the settled row again."""
    from session_card import DIAG_CODES
    from engine.meta import index
    w = watch()
    meta, feeds, _ = build()
    legacy = item("stalled:advisory")
    stored_legacy_card(meta, feeds, C1, legacy, at=T0)
    with monkeypatch.context() as earlier:   # the intake under the code list as it stood when the cause was recorded
        earlier.setattr(w, "DIAG_CODES", (*DIAG_CODES, "stalled:advisory"))
        assert meta.step(T0 + 1)["errors"] == []
    [opened] = queue.open_items(queue.read(meta.store, "watch"))
    n = opened["n"]
    assert opened["item"]["key"] == legacy["key"]
    w.dispose(meta.store, n, by={"kind": "watch_seat", "ref": f"item:{n}", "attested": False}, how="dan", at=T0 + 2)

    def recorded():
        return [[dict(r) for r in rows] for rows in (
            meta.store.read("SELECT state, at, body FROM seats_items WHERE role='watch'"),
            meta.store.read("SELECT * FROM seats_item_keys"))]
    before = recorded()
    changes = meta.store.db.total_changes
    assert w.raise_item(meta.store, copy.deepcopy(legacy), source="card") == n   # reused, before any code check
    assert meta.store.db.total_changes == changes
    rewrite_session_row(meta, C1)   # the row read again, its card unchanged
    assert meta.step(T0 + 5)["errors"] == []
    assert recorded() == before   # the same row and key, byte for byte: nothing written, nothing judged
    cursor = w.intake_cursor(meta.store)
    assert index.session_changes(meta.store, cursor["version"], identity=cursor["identity"])["rows"] == []


def test_a_new_legacy_code_cause_is_still_refused_and_writes_nothing():
    from engine.meta import index
    w, store = watch(), Store.memory()
    queue.ensure(store)
    for source in ("card", "program_core"):
        changes = store.db.total_changes
        with pytest.raises(ValueError, match="closed DIAG_CODES code, not 'stalled:advisory'"):
            w.raise_item(store, item("stalled:advisory"), source=source)
        assert store.db.total_changes == changes
    assert queue.read(store, "watch")["items"] == {} and store.read("SELECT * FROM seats_item_keys") == []
    meta, feeds, _ = build()   # through the intake: a page carrying it is still refused, and its cursor stays put
    stored_legacy_card(meta, feeds, C1, item("stalled:advisory"), at=T0)
    assert any("closed DIAG_CODES code, not 'stalled:advisory'" in e for e in meta.step(T0 + 5)["errors"])
    assert queue.read(meta.store, "watch")["items"] == {}
    cursor = w.intake_cursor(meta.store)
    pending = index.session_changes(meta.store, int(cursor.get("version") or 0), identity=cursor.get("identity"))
    assert C1 in [row["id"] for row in pending["rows"]]


def test_opencode_unknown_uses_program_core_and_the_shared_bound():
    from session_card import QUIET
    from engine.meta import index
    from engine.meta import items as intake
    w = watch()
    meta, _, _ = build()
    index.ensure(meta.store)
    source = {"format": "card/1", "id": "ses_unknown", "class": "job", "generation": None,
              "process": {"state": "none"}, "turn": {"state": "idle"}, "episode": {"state": "none"},
              "work": {"coverage": "unknown"}, "items": [],
              "faults": [{"code": "never_started", "detail": "synthetic"}]}
    with meta.store.write("meta") as tx:
        index.put_sessions(tx, [{"id": "ses_unknown", "backend": "opencode", "facts": {"card1": source},
                                 "created": T0, "updated_at": T0}])
    report = {"did": [], "errors": []}
    intake.sync(meta, T0, report)
    assert not queue.open_items(queue.read(meta.store, "watch"))
    intake.sync(meta, T0 + QUIET, report)
    opened = queue.open_items(queue.read(meta.store, "watch"))
    assert {entry["item"]["reason"] for entry in opened} == {"work_unknown"}
    assert all(entry["source"] == "program_core" for entry in opened)
    assert report["errors"] == []
    # A new card version with the same still-open causes never clears and re-admits our own indexed items.
    original_numbers = [entry["n"] for entry in opened]
    for n in original_numbers:
        w.dispose(meta.store, n, by={"kind": "watch_seat", "ref": f"item:{n}", "attested": False},
                  how="close", at=T0 + QUIET + 1)
    with meta.store.write("meta") as tx:
        index.put_sessions(tx, [{"id": "ses_unknown", "backend": "opencode", "facts": {"card1": source},
                                 "created": T0, "updated_at": T0 + QUIET + 2}])
    intake.sync(meta, T0 + QUIET + 2, report)
    assert [int(n) for n in queue.read(meta.store, "watch")["items"]] == original_numbers
    assert all(row(meta.store, n)["state"] == "settled" for n in original_numbers)
    source.update(work={"coverage": "complete", "wake": "none"}, episode={"state": "closed"})
    with meta.store.write("meta") as tx:
        index.put_sessions(tx, [{"id": "ses_unknown", "backend": "opencode", "facts": {"card1": source},
                                 "created": T0, "updated_at": T0 + QUIET + 5}])
    intake.sync(meta, T0 + QUIET + 5, report)
    assert not queue.open_items(queue.read(meta.store, "watch"))


def test_a_census_item_is_not_cleared_by_an_unrelated_card():
    w = watch()
    meta, feeds, _ = build()
    n = w.raise_item(meta.store, item("over_line"), source="census")
    feeds["claude"].put(card(C1, items=[], generation=3))
    assert meta.step(T0)["errors"] == []
    assert row(meta.store, n)["state"] == "new"


def test_a_second_dan_is_quiet_but_a_reopened_item_can_send_again(monkeypatch):
    import oc_inbox_agent
    w, seats = watch(), held_seats()
    n = w.raise_item(seats.store, item("owner_uncertain"), source="card")
    calls = []
    monkeypatch.setattr(oc_inbox_agent, "alert", lambda *a, **kw: calls.append((a, kw)) or {"delivery": "batch"})
    w.act(seats, n, session=C1, how="dan", why="[ap:RULE01]", at=T0)   # rev 2.5: its default is owner, so a departure
    w.act(seats, n, session=C1, how="dan", why="[ap:RULE01]", at=T0 + 1)
    assert len(calls) == 1
    w.reopen(seats.store, {}, at=T0 + 7 * 86400)
    assert not w.escalate(seats, at=T0 + 7 * 86400)
    w.act(seats, n, session=C1, how="dan", why="[ap:RULE01]", at=T0 + 7 * 86400 + 1)
    assert len(calls) == 2


def test_watch_dan_kind_is_batch_even_for_a_program_dan_waits_on():
    from engine.seats import policy
    assert policy.load().classify(["watch-item"], program_class="waited on").cls == "batch"
