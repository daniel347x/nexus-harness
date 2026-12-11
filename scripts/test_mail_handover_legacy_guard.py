"""W2-C flip regression: the handover wrap scan must not page a Manager per inherited row, and never re-present a
settled review when the holder changes.

Incident 2026-12-11 (Manager-Session-392 -> 393, [ap:A0AUMK]): imported rows carry legacy=1 and no
delivered_scope/tenure, so every one failed the holder comparison and produced one notice to the primary Manager
(250 in ~40 s). The notice key embeds the owner's tenure and session, so each later Manager handover would have
re-paged every review, resolved or not.
"""
from __future__ import annotations

from test_w2a_msg_core import A, B, C, _admission, _mailbox, _message, _policy, _send, _steps


def _reviews(store, mid):
    return [dict(r) for r in store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (mid,))]


def _notices(store, mid):
    return [dict(r) for r in store.read(
        "SELECT * FROM msg_messages WHERE about=? ORDER BY id", (f"handover:M-{mid}",))]


def test_inherited_legacy_row_gets_no_review_or_page_across_handovers(tmp_path, monkeypatch):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        _policy(seats, monkeypatch)
        original = _send(mail, "inherited at the flip", recipient="manager")
        _admission(store, original["id"])
        with store.write("msg") as tx:   # the cutover importer's shape: legacy, no delivered scope or tenure
            tx.execute("UPDATE msg_messages SET legacy=1, delivered_scope=NULL, delivered_tenure=NULL WHERE id=?",
                       (original["id"],))
        before = _message(store, original["id"])
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        _steps(mail)
        seats.hand_over("primary", to=C, title="Manager-Session-103", ending="adopted", now=1004.0, tell=False)
        clock.now = 1005.0
        _steps(mail)
        assert _reviews(store, original["id"]) == []
        assert _notices(store, original["id"]) == []
        assert _message(store, original["id"]) == before


def test_already_open_legacy_review_is_not_represented_to_a_new_holder(tmp_path, monkeypatch):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        _policy(seats, monkeypatch)
        original = _send(mail, "paged before the guard", recipient="manager")
        _admission(store, original["id"])
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        _steps(mail)
        assert len(_notices(store, original["id"])) == 1          # the review opened before the row became legacy
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET legacy=1 WHERE id=?", (original["id"],))
        seats.hand_over("primary", to=C, title="Manager-Session-103", ending="adopted", now=1004.0, tell=False)
        clock.now = 1005.0
        _steps(mail)
        notices = _notices(store, original["id"])
        assert len(notices) == 1 and C not in notices[0]["key"]
        review = _reviews(store, original["id"])[0]
        assert review["state"] == "open"                            # still listed for a bulk disposition


def test_resolved_review_is_not_represented_when_the_holder_changes(tmp_path, monkeypatch):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        _policy(seats, monkeypatch)
        original = _send(mail, "admitted to predecessor", recipient="manager")
        _admission(store, original["id"])
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        _steps(mail)
        assert len(_notices(store, original["id"])) == 1
        mail.resolve_handover(original["id"], resolution="moot", caller_session=B, caller_role=None,
                              evidence="B reviewed it; nothing owed")
        seats.hand_over("primary", to=C, title="Manager-Session-103", ending="adopted", now=1004.0, tell=False)
        clock.now = 1005.0
        _steps(mail)
        notices = _notices(store, original["id"])
        assert len(notices) == 1, [n["key"] for n in notices]
        review = _reviews(store, original["id"])[0]
        assert review["state"] == "resolved" and review["resolution"] == "moot"
