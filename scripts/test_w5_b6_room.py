"""Batch 9: exact cohort paging, retained History reach, five-status holders and Mail health."""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from engine.meta import Meta, index, program_data, rules
from engine.meta.feeds import LibraryHistory
from engine.room import Room
from engine.msg import Mail
from fixtures.w1_fixtures import T0, make_card1, make_meta_store

P = "[ap:ROOMB6]"


def member(sid, program=P, *, age=T0 - 10, **fields):
    return {"id": sid, "backend": "opencode", "program": program, "created": age, "recency": age,
            "kind": "seat", "facts": {"card1": make_card1(sid, program=program)}, **fields}


def room(store, *, history=None):
    return Room.over(store, meta=Meta(store, feeds={"history": history} if history else {},
                                    clock=lambda: T0), clock=lambda: T0)


def drain(opened, **filters):
    result, cursor = [], None
    while True:
        page = opened.sessions(cursor=cursor, **filters)
        assert page["error"] is None, page
        result.extend(page["items"])
        if not page["has_more"]:
            return result
        assert page["next_cursor"] and page["next_cursor"] != cursor
        cursor = page["next_cursor"]


@pytest.fixture
def archive(monkeypatch, tmp_path):
    import oc_history
    import oc_history_settings
    path = tmp_path / "archive.sqlite3"
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE sessions(program_core TEXT, id TEXT, backend TEXT, kind TEXT, title TEXT, "
                    "created_at REAL, pruned_at REAL)")
    opened = []

    def connect(given, *, readonly):
        assert given == path and readonly is True
        opened.append(given)
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True)

    monkeypatch.setattr(oc_history, "open_archive", connect)
    monkeypatch.setattr(oc_history_settings, "load", lambda: SimpleNamespace(archive_path=path))
    return path, opened


def test_chunked_program_and_launcher_pages_are_exact_and_zero_recency_is_not_created():
    handles = [f"[ap:B{i:05d}]" for i in range(751)]
    leads = [f"ses_lead_{i}" for i in range(751)]
    members = [member(f"ses_{i:05d}", handles[i % 751], age=T0 - i // 3,
                      launched_by=leads[i % 751]) for i in range(1502)]
    store = make_meta_store(sessions=members)
    opened = room(store)
    rows = drain(opened, programs=handles, launched_by=leads, limit=73, since=T0 - 400)
    expected = sorted([r for r in members if r["recency"] >= T0 - 400],
                      key=index.session_sort_key, reverse=True)
    assert [r["id"] for r in rows] == [r["id"] for r in expected]
    assert len({r["id"] for r in rows}) == len(rows)
    assert index.session_after(index.session_cursor({"id": "ses_zero", "recency": 0, "created": T0})) == (0, "ses_zero")
    assert opened.sessions(program=P, programs=handles)["error"]["code"] == "invalid_argument"
    assert opened.sessions(include_history=True)["error"]["code"] == "invalid_argument"
    assert opened.sessions(programs=[])["items"] == []
    assert opened.sessions(launched_by=[])["items"] == []


def test_live_history_merge_uses_one_cursor_and_deduplicates_live_ids_outside_page(archive):
    path, opened_archives = archive
    handles = [f"[ap:H{i:05d}]" for i in range(502)]
    members = [member(f"ses_live_{i:04d}", handles[i], age=2000 - i) for i in range(502)]
    with sqlite3.connect(path) as con:
        con.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
                        [(h[4:-1], f"ses_old_{i:04d}", "opencode", "seat", "Retained worker",
                          (2000 - i + 0.5) * 1000, 3000000) for i, h in enumerate(handles)])
        # A stale archive birth is newer than its still-indexed live row. The live row must win,
        # even though the duplicate is outside a small first page and its own cursor boundary.
        con.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
                    (handles[-1][4:-1], members[-1]["id"], "opencode", "seat", "Duplicate", 9999999, 3000000))
    store = make_meta_store(sessions=members)
    with store.write("meta") as tx:
        index.set_silent(tx, "history", "an earlier archive read failed", now=T0)
    rows = drain(room(store, history=LibraryHistory()), programs=handles, include_history=True, limit=81)
    expected = sorted([(r["recency"], r["id"]) for r in members] +
                      [(2000 - i + 0.5, f"ses_old_{i:04d}") for i in range(502)], reverse=True)
    assert [r["id"] for r in rows] == [sid for _, sid in expected]
    old = next(r for r in rows if r["id"].startswith("ses_old_"))
    assert old["archived"] is True and old["state"] == "ended" and old["end_reason"] == "trimmed"
    assert len(opened_archives) == 13  # one archive open for each exact 81-row page


def test_reach_is_exact_non_warm_union_including_unpruned_archive_members(archive):
    path, opens = archive
    with sqlite3.connect(path) as con:
        con.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)", [
            ("ROOMB6", "ses_live", "opencode", "seat", "", 2000, None),
            ("ROOMB6", "ses_aged_out", "opencode", None, "", 1000, None),
            ("ROOMB6", "ses_trimmed", "opencode", "seat", "", 3000, 5000),
            ("ROOMB6", "ses_warm", "opencode", "warm", "", 500, None)])
    store = make_meta_store(sessions=[member("ses_live", age=2), member("ses_warm", kind="warm", age=0.5)],
                            programs=[{"handle": P, "kind": "quick"}])
    answer = room(store, history=LibraryHistory()).program_reach([P])
    assert answer["error"] is None
    assert answer["data"]["programs"][P] == {
        "session_count": 3, "first_created_at": 1, "kind": "quick", "history_count": 3, "history_first_at": 1}
    assert len(opens) == 1


def test_history_read_failure_never_answers_silent_zero_reach_or_partial_session_page():
    class BrokenHistory:
        def program_members_summary(self, handles):
            raise OSError("archive unavailable")

        pruned_for_programs = program_members_summary
    opened = room(make_meta_store(sessions=[member("ses_live")]), history=BrokenHistory())
    for answer in (opened.program_reach([P]), opened.sessions(program=P, include_history=True)):
        assert answer["error"]["code"] == "unknown_coverage"
        assert answer["coverage"]["history"] == "silent" and answer["items"] is None


@pytest.mark.parametrize("status", list(rules.ConductorStatus))
def test_five_status_holder_projection_never_borrows_ended_metadata(monkeypatch, status):
    old = {"session": "ses_old", "number": 100, "tenure_state": "ended", "phase": "gone"}
    current = {"session": "ses_current", "number": 4, "tenure_state": "open",
               "lifecycle_state": "ended" if status == rules.ConductorStatus.NOT_LIVE else "open",
               "phase": "done", "title": "Conductor -004", "page": "[ap:PAGEB6]", "version": 7}
    reading = rules.ConductorReading(current if status == rules.ConductorStatus.LIVE else None,
                                    "holder evidence", status)
    monkeypatch.setattr(rules, "acting_conductor", lambda view: reading)
    view = SimpleNamespace(tenures=[old, current], handle=P, name="Program", kind="quick", status="waiting",
                           version=1, pause=None, lifecycle={}, turn_live=False, quiet_since=None,
                           card_summary=None, active_sessions=(), running=(), problems=(), members=())
    data = program_data(view)["holder"]
    if status in (rules.ConductorStatus.NO_ROW, rules.ConductorStatus.SEALED):
        assert all(data[k] is None for k in ("session", "number", "backend", "state", "phase", "tenure_state",
                                            "title", "page", "version", "turn_live"))
    else:
        assert data["number"] == 4 and data["tenure_state"] == "open" and data["version"] == 7
        assert data["session"] == ("ses_current" if status == rules.ConductorStatus.LIVE else None)


@pytest.mark.parametrize("phase,ended,silent,status", [
    ("done", False, False, "live"), ("gone", False, False, "not_live"),
    ("done", True, False, "no_row"), ("done", False, True, "unknown")])
def test_real_program_holder_resolve_parity(phase, ended, silent, status):
    store = make_meta_store(
        sessions=[member("ses_current", facts={"card1": make_card1("ses_current", phase=phase, program=P)})],
        programs=[{"handle": P, "kind": "quick"}],
        seats_tenures=[{"scope": f"program:{P}", "role": "conductor", "number": 4,
                        "session": "ses_current", "ended_at": T0 if ended else None}],
        silent_feeds=["opencode"] if silent else [])
    opened = room(store)
    projected = opened.program(P, index_only=True)["data"]["holder"]
    held = opened.holder(f"program:{P}", index_only=True)["data"]
    resolved = opened.resolve(f"program:{P}", index_only=True)["data"]
    assert projected["status"] == status
    for key in ("session", "number", "backend", "state", "phase", "tenure_state", "state_at", "end_reason"):
        assert projected[key] == held[key] == resolved[key], key


def test_meta_feed_value_error_propagates_without_marking_backend_silent():
    class BadFeed:
        def session(self, sid):
            raise ValueError("invalid native id")
    store = make_meta_store()
    meta = Meta(store, feeds={"antigravity": BadFeed()}, clock=lambda: T0)
    with pytest.raises(ValueError, match="invalid native id"):
        meta.session("agy-00000000-0000-4000-8000-000000000003", fresh=True)
    assert meta._coverage()["antigravity"]["state"] == "ok"
    assert room(store).session("agy-2f6c90df")["error"]["code"] == "invalid_argument"


def insert_mail(store, key, *, recipient="manager", program=P, state="pending", sender="desk",
                kind="ruling", not_before=None, why=None, legacy=0):
    with store.write("msg") as tx:
        return tx.execute(
            'INSERT INTO msg_messages(key,kind,sender,authority,sender_actor,sender_class,author_kind,recipient,'
            'program,"when",not_before,body_sha,state,created_at,due_at,why,legacy) '
            'VALUES (?,?,?,\'desk\',\'desk\',\'standing\',\'agent\',?,?,\'now\',?,\'sha\',?,?,?,?,?)',
            (key, kind, sender, recipient, program, not_before, state, T0 - 2000, T0 - 2000, why, legacy)).lastrowid


def test_mail_health_scopes_legacy_not_before_returns_and_holder_cache_by_program(monkeypatch):
    store = make_meta_store()
    Mail.ensure(store)
    opened = room(store)
    calls = []

    def resolve(recipient, *, index_only, fallback_program):
        calls.append((recipient, fallback_program))
        status = {"[ap:NOHOLD]": "no_row", "[ap:DEAD01]": "not_live"}.get(fallback_program, "live")
        return {"error": None, "data": {"canonical": recipient, "status": status,
                                       "session": "ses_holder" if status == "live" else None, "state": "open"}}
    monkeypatch.setattr(opened, "resolve", resolve)
    for p in ("[ap:NOHOLD]", "[ap:DEAD01]", P, P):
        insert_mail(store, f"candidate-{p}-{len(store.read('SELECT id FROM msg_messages'))}",
                    recipient="program:current", program=p)
    insert_mail(store, "future", not_before=T0 + 10)
    insert_mail(store, "legacy", legacy=1)
    insert_mail(store, "other-sender", sender="worker")
    insert_mail(store, "other-kind", kind="steer")
    insert_mail(store, "sealed", state="returned", why="program_sealed")
    insert_mail(store, "returned", state="returned", why="no recipient")
    answer = opened.mail_health(sender="desk", kinds=("ruling", "notice"), overdue_pending_s=600)
    assert answer["error"] is None
    data = answer["data"]
    assert len(data["overdue_pending"]) == 3 and data["waiting_no_holder_count"] == 1
    assert len(calls) == 3 and len(set(calls)) == 3
    assert data["sealed_returned_count"] == 1 and len(data["returned"]) == 1
    assert {r["holder_status"] for r in data["overdue_pending"]} == {"live", "not_live"}


def test_mail_health_real_unheld_role_alarms_and_unknown_holder_fails_closed(monkeypatch):
    store = make_meta_store()
    Mail.ensure(store)
    insert_mail(store, "unheld", recipient="role:primary")
    opened = room(store)
    answer = opened.mail_health()
    assert answer["data"]["overdue_pending"][0]["holder_status"] == "unheld"
    monkeypatch.setattr(opened, "resolve", lambda *a, **k: {"error": None, "data": {"status": "unknown"}})
    assert opened.mail_health()["error"]["code"] == "unknown_coverage"


def test_mail_health_a_dead_standing_holder_alarms_instead_of_waiting_for_a_program():
    store = make_meta_store(sessions=[make_card1("ses_dead", phase="gone")],
                            seats_tenures=[{"role": "primary", "session": "ses_dead"}])
    Mail.ensure(store)
    insert_mail(store, "dead-holder", recipient="role:primary")
    answer = room(store).mail_health()
    assert answer["error"] is None
    assert answer["data"]["waiting_no_holder_count"] == 0
    assert answer["data"]["overdue_pending"][0]["holder_status"] == "not_live"


def test_room_cli_rejects_spoofed_settlement_actor_and_misplaced_mail_resolution(monkeypatch):
    import oc_room
    opened = room(make_meta_store())
    monkeypatch.setattr(oc_room, "calling_session", lambda: "ses_worker")
    monkeypatch.setattr(opened, "me", lambda **kw: {"error": None, "data": {
        "address": "session:ses_worker", "kind": "seat", "lifetime_class": "job"}})
    with pytest.raises(Exception, match="attested actor"):
        oc_room._settlement_actor(opened, {"by": "manager"})
    with pytest.raises(ValueError, match="decide close"):
        oc_room.dispatch(opened, oc_room.parser().parse_args(["mail", "M-1", "--as", "moot"]))
    monkeypatch.setattr(oc_room, "calling_session", lambda: None)
    assert oc_room._settlement_actor(opened, {}) == "dan"
