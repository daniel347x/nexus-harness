"""Immutable L7WER9 rev 6 section 9, P5: typed queues, injective keys and retention."""
from __future__ import annotations

import itertools
import ast
import json
import sqlite3

import pytest

from engine.seats import queue, watch
from engine.store import Store
import test_w6_engine_once_islands as H
from test_w6_engine_once_islands import db

STATES = ("owed", "offering", "claimed", "accepted", "released", "withdrawn",
          "unknown", "declined", "skipped", "failed", "settled", "desk")


def test_seats_batches_12_desk_states_offer_token_and_desk_held_prune(db):
    from engine.desk.schema import ensure
    ensure(db)
    queue.ensure(db)
    expected = {"urgent", "sent_at", "settled_at", "desk_state", "desk_run_id", "offer_token",
                "offer_accepted_at_ms", "item_count", "message_id"}
    assert expected <= H.columns(db, "seats_batches")
    for state in STATES:
        with queue.edit(db, "inbox") as doc:
            doc["batches"][state] = {"state": "settled", "created_at": 1, "urgent": True,
                                     "items": [], "desk": {"state": state, "token": "offer-" + state}}
        r = H.one(db, "SELECT * FROM seats_batches WHERE id=?", (state,))
        assert (r["desk_state"], r["offer_token"], r["urgent"], r["item_count"]) == (
            state, "offer-" + state, 1, 0)
    for field, bad in (("desk_state", "invented"), ("urgent", 2), ("item_count", -1)):
        with pytest.raises(sqlite3.IntegrityError):
            with db.write("seats") as tx:
                tx.execute(f"UPDATE seats_batches SET {field}=? WHERE id='owed'", (bad,))
    index_sql = H.one(db, "SELECT sql FROM sqlite_master WHERE name='seats_batches_desk_held'")["sql"]
    assert all(state in index_sql for state in ("offering", "claimed", "accepted"))
    # Poison the display payload, leaving typed authority intact. Pruning must not
    # treat these three untransferred offers as settled just because body says so.
    with db.write("seats") as tx:
        tx.execute("UPDATE seats_batches SET body=? WHERE desk_state IN ('offering','claimed','accepted')",
                   (json.dumps({"state": "settled", "created_at": 1, "desk": {"state": "settled"}}),))
    with queue.edit(db, "inbox") as doc:
        queue.prune(doc, H.T, store=db)
    kept = {r["id"] for r in db.read("SELECT id FROM seats_batches")}
    assert kept == {"offering", "claimed", "accepted"}


def test_seats_items_and_keys_typed_reason_and_workflowy_kind(db):
    queue.ensure(db)
    assert {"subject_kind", "subject_ref", "reason_kind", "reason_detail", "program_ap",
            "unanswered_asked"} <= H.columns(db, "seats_items")
    assert {"subject_kind", "subject_ref", "reason_kind", "reason_detail"} <= H.columns(db, "seats_item_keys")
    item = {"key": [H.E, 1, "work_unknown:receipt_pending"], "reason": "work_unknown:receipt_pending",
            "reason_obj": {"code": "work_unknown", "subtype": "receipt_pending"},
            "subject_kind": "session", "subject_ref": H.E, "program": H.P,
            "raised_at": H.T, "detail": {"program": H.P, "class": "job"}}
    n = watch.raise_item(db, item, source="program_core")
    r = H.one(db, "SELECT * FROM seats_items WHERE role='watch' AND n=?", (n,))
    assert (r["subject_kind"], r["subject_ref"], r["reason_kind"], r["reason_detail"], r["program_ap"]) == (
        "session", H.E, "work_unknown", "receipt_pending", H.P)
    key = H.one(db, "SELECT * FROM seats_item_keys WHERE role='watch' AND n=?", (n,))
    assert tuple(key[k] for k in ("subject_kind", "subject_ref", "reason_kind", "reason_detail")) == (
        "session", H.E, "work_unknown", "receipt_pending")
    with pytest.raises(sqlite3.IntegrityError):
        with db.write("seats") as tx:
            tx.execute("UPDATE seats_items SET unanswered_asked=-1")
    # Classification must follow the typed kind in both directions, not a prefix.
    for subject, kind, want in (("not-a-workflowy-prefix", "workflowy", "dan"),
                                ("workflowy-looking-but-other", "other", "steer")):
        census = {"key": [subject, 1, "unaccounted"], "reason": "unaccounted",
                  "subject_kind": kind, "subject_ref": subject, "detail": {"owner": "fixture owner"}}
        assert watch.default_for(census, source="census")["how"] == want


def expected_split(key):
    if key == "meta:cards":
        return "meta_cursor", "cursor", key, ""
    if key.startswith("core:"):
        return "core", "session", key[5:], ""
    if key.startswith("socket:"):
        return "socket", "session", key[7:], ""
    if ":" in key:
        prefix, _, rest = key.partition(":")
        return "other:" + prefix, "other", rest, ""
    return "legacy", "other", key, ""


def test_seats_findings_injective_5_branch_rebuild_and_cursor_prune_protection(tmp_path):
    keys = {"", "meta:cards", "core:", "socket:", "core:ses_a:tail", "socket:ses_a:tail",
            "meta:cards:tail", "legacy", "other:core:ses_a"}
    keys.update("".join(chars) for n in range(5) for chars in itertools.product("a:%_", repeat=n))
    with Store.open(tmp_path / "legacy.sqlite3") as db:
        db.schema(queue.SCHEMA_NAME, queue.SCHEMA[:3])
        with db.write("seats") as tx:
            for key in sorted(keys):
                tx.execute("INSERT INTO seats_findings(role,key,body) VALUES (?,?,?)",
                           ("watch", key, json.dumps({"at": 1, "payload": key})))
        queue.ensure(db)
        assert {"finding_kind", "subject_kind", "subject_ref", "detail_key", "updated_at"} <= H.columns(
            db, "seats_findings")
        rows = db.read("SELECT * FROM seats_findings")
        assert len(rows) == len(keys)
        tuples = set()
        for r in rows:
            value = tuple(r[k] for k in ("finding_kind", "subject_kind", "subject_ref", "detail_key"))
            assert value == expected_split(r["key"])
            tuples.add(value)
            assert json.loads(r["body"])["payload"] == r["key"]
        assert len(tuples) == len(keys), "Colon-bearing subjects and literal SQL wildcard characters must not collide"
        statements = []
        db.db.set_trace_callback(statements.append)
        # The public reader may retain prefix spelling for compatibility; typed
        # finding_kind is its internal indexed equality predicate.
        want = {key for key in keys if key.startswith("core:")}
        assert set(watch.finding_keys(db, "core:")) == want
        assert set(watch.findings(db, "core:")) == want
        db.db.set_trace_callback(None)
        queries = [s for s in statements if "FROM seats_findings" in s]
        assert queries and all(" LIKE " not in s.upper() and "finding_kind" in s for s in queries)
        with queue.edit(db, "watch") as doc:
            queue.prune(doc, H.T, store=db)
        assert watch.intake_cursor(db)["payload"] == "meta:cards"
        before = H.logical_dump(db)

        def fail_project(row):
            queue.admit(db, "watch", {"state": "new", "text": "This item must roll back."}, now=H.T)
            raise RuntimeError("Injected producer failure")

        with pytest.raises(RuntimeError, match="Injected producer failure"):
            watch.intake_page(db, {"identity": "new", "version": 99, "rows": [{}]}, fail_project, at=H.T)
        assert H.logical_dump(db) == before


def test_seats_deliveries_never_resurrected(db):
    import engine.store as module
    queue.ensure(db)
    assert "seats_deliveries" in module.RETIRED_TABLES
    assert not db.read("SELECT name FROM sqlite_master WHERE name='seats_deliveries'")
    for path in (H.ROOT / "scripts/engine/seats").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # Historical prose naming the retired table is not a resurrection. This
        # acceptance case checks executable SQL; P8 owns the broader C23 guards.
        for call in ast.walk(tree):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in (
                    "execute", "executemany", "read", "_run"):
                for text in ast.walk(call):
                    if isinstance(text, ast.Constant) and isinstance(text.value, str):
                        assert "seats_deliveries" not in text.value, (path, call.lineno)
