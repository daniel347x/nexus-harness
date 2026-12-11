"""Immutable L7WER9 rev 6 section 9, P6: typed Switchboard producer seams."""
from __future__ import annotations

import ast
import inspect
import sqlite3

import pytest

from engine.switchboard import Switchboard, SwitchboardError, actions, commitments, watches
import test_w6_engine_once_islands as H
from test_w6_engine_once_islands import db


def test_sb_watches_typed_owner_target_unique_partial_index(db):
    watches.ensure(db)
    assert {"owner_kind", "owner_ref", "target_kind", "target_ref"} <= H.columns(db, "sb_watches")
    # register is the existing production writer, not an INSERT substituted for it.
    values = dict(store=db, key="typed-watch", target=H.E, owner="manager", program=H.P,
                  by="manager", now=H.T)
    H.adapt(watches.register, **values)
    r = H.one(db, "SELECT * FROM sb_watches WHERE key='typed-watch'")
    assert (r["target_kind"], r["target_ref"]) == ("session", H.E)
    assert r["owner_kind"] in ("manager", "session")
    sql = H.one(db, "SELECT sql FROM sqlite_master WHERE name='sb_watches_typed_live'")["sql"]
    assert "UNIQUE" in sql.upper() and "closed" in sql and "COALESCE" in sql.upper()
    # Copy every production column, changing only its primary key. The SQLite
    # partial UNIQUE constraint, not an API duplicate check, must reject it.
    info = db.read("PRAGMA table_info(sb_watches)")
    copy = {k: v for k, v in r.items() if k not in {c["name"] for c in info if c["pk"]}}
    if "key" in copy:
        copy["key"] = "same-typed-live-watch"
    with pytest.raises(sqlite3.IntegrityError):
        with db.write("sb") as tx:
            tx.execute(f"INSERT INTO sb_watches({','.join(copy)}) VALUES ({','.join('?' for _ in copy)})",
                       tuple(copy.values()))
    with pytest.raises(sqlite3.IntegrityError):
        with db.write("sb") as tx:
            tx.execute("UPDATE sb_watches SET target_kind='invented'")


def test_sb_switch_canonical_scope_and_after_return_cols(db):
    sb = Switchboard(db)
    sb.on(by="Fixture manager", why="Exercise canonical scope.", program=H.P, now=H.T)
    assert {"after_kind", "return_source"} <= H.columns(db, "sb_switch")
    r = H.one(db, "SELECT * FROM sb_switch WHERE scope=?", ("program:" + H.P,))
    assert r["scope"] == "program:" + H.P
    for field, bad in (("after_kind", "argv"), ("return_source", "title_regex")):
        with pytest.raises(sqlite3.IntegrityError):
            with db.write("sb") as tx:
                tx.execute(f"UPDATE sb_switch SET {field}=?", (bad,))


def test_sb_commitments_typed_admission_no_argv_sniff(db, monkeypatch):
    from engine.switchboard import admission
    commitments.ensure(db)
    assert {"seat_kind", "parent_seat", "model_pinned", "pinned_model"} <= H.columns(db, "sb_commitments")
    row = H.adapt(commitments.make, store=db, program=H.P, socket=H.SOCKET, watch=None,
                  agent="quick-ds41go-flash", command=["quick", "--model", "misleading/model"],
                  made_by=H.E, now=H.T, seat_kind="helper", parent_seat=H.E,
                  model_pinned=False, pinned_model=None,
                  body={"seat_kind": "helper", "parent_seat": H.E, "model_pinned": False})
    typed = H.one(db, "SELECT * FROM sb_commitments WHERE id=?", (row["id"],))
    assert typed["seat_kind"] == "helper" and typed["parent_seat"] == H.E
    assert typed["model_pinned"] == 0 and typed["pinned_model"] is None
    # The existing helper predicate has an intentionally contradictory command.
    helper = H.need(admission, "_helper")
    assert helper({**row, "seat_kind": "helper", "parent_seat": H.E, "command": []})
    assert not helper({**row, "seat_kind": "seat", "parent_seat": None,
                       "command": ["quick", "--helper", "--parent-seat", H.E]})
    source = inspect.getsource(admission)
    for token in ("--helper", "--parent-seat", "--model"):
        assert token not in source, f"Admission still sniffs the CLI token {token}"
    with pytest.raises(sqlite3.IntegrityError):
        with db.write("sb") as tx:
            tx.execute("UPDATE sb_commitments SET model_pinned=2")


def test_sb_actions_fork_register_page_idempotent_and_cas(db, monkeypatch):
    board = Switchboard(db)
    register = H.need(board, "register_fork_page")
    row = actions.intend(db, "wake", event=11, rule="doorbell", program=H.P, now=H.T)
    assert row is not None
    page = "[ap:PAGE01]"
    register(row["id"], page, attempt=1, session=H.E)
    saved = H.one(db, "SELECT * FROM sb_actions WHERE id=?", (row["id"],))
    assert (saved["return_page_ap"], saved["return_page_attempt"], saved["return_page_session"]) == (page, 1, H.E)
    before = H.logical_dump(db)
    register(row["id"], page, attempt=1, session=H.E)
    assert H.logical_dump(db) == before
    with pytest.raises(SwitchboardError):
        register(row["id"], "[ap:PAGE02]", attempt=2, session=H.E)
    assert H.logical_dump(db) == before
    import oc_switchboard
    monkeypatch.setattr(Switchboard, "open", classmethod(lambda cls, **kw: board))
    monkeypatch.setattr(oc_switchboard, "_caller", lambda: "Fixture manager")
    # Drive the existing CLI parser and dispatch rather than requiring a new
    # parser factory (the pinned CLI builds its parser locally inside main).
    assert oc_switchboard.main(["fork-register-page", "--action-id", str(row["id"]),
                               "--page", page, "--attempt", "1", "--session", H.E, "--json"]) == 0
    for rel in ("engine/switchboard/conductor_forks.py", "conductor_fork_return.py"):
        assert "CONDUCTOR PAGE" not in (H.ROOT / "scripts" / rel).read_text(encoding="utf-8")


def test_sb_all_5_act_intend_callers_pass_typed_fields():
    """AST reads prove every real producer supplies the values, not a wrapper's signature."""
    total = 0
    for filename, expected_kind in (("actions.py", "start_seat"), ("return_actions.py", None),
                                     ("watches.py", "watch_told")):
        path = H.ROOT / "scripts/engine/switchboard" / filename
        tree = ast.parse(path.read_text(encoding="utf-8"))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr == "intend" and isinstance(n.func.value, ast.Name) and n.func.value.id == "act"]
        assert calls, filename
        total += len(calls)
        for call in calls:
            kw = {k.arg: k.value for k in call.keywords}
            assert {"owner_module", "intent_kind", "target_key"} <= set(kw), (filename, call.lineno)
            assert ast.literal_eval(kw["owner_module"]) == "sb"
            assert isinstance(kw["target_key"], ast.Name) and kw["target_key"].id == "key"
            if expected_kind:
                assert ast.literal_eval(kw["intent_kind"]) == expected_kind
            else:
                assert ast.unparse(kw["intent_kind"]) == "row['kind']"
    assert total >= 5, "All five existing production producers must remain covered"
