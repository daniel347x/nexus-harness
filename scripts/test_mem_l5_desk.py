"""L5 Desk rulings over Unit 8's Room Desk facade, Desk modes, and Desk run scratch retention."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace

import pytest

from engine.desk import schema as desk_schema
from engine.desk.store import _advance_ruling_tx
from engine.room import Room
from engine.store import Store
from memory import config as memory_config, l45_files as l45, retention, store

DAY_MS = 86_400_000
NOW = 1_796_833_800_000
RUN = "DK-20261209-100000"


class DeskWorld:
    """A private engine store with the Desk schema and one real Room over it; never a live store."""

    def __init__(self, tmp_path, name="engine.sqlite3"):
        self._placeholders = 1
        self.store = Store.open(tmp_path / name, create=True)
        desk_schema.ensure(self.store)
        self.room = Room.over(self.store)

    def close(self):
        self.store.close()

    def run(self, run_id=RUN, *, state="finished", started=NOW - 1000, finished=NOW - 500,
            legacy_imported=0):
        with self.store.write(("desk", "state")) as tx:
            tx.execute(
                "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state,"
                " m1_message_id, started_at, finished_at, legacy_imported)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (run_id, "Desk-001", "ses_desk_run", "ses_desk", state, 1,
                 started / 1000, None if finished is None else finished / 1000, legacy_imported))
        return run_id

    def ruling(self, *, ruling_id="DR-20261209-001", run_id=RUN, item_ref="B0001.1",
               root_message_id=None, outcome="settled",
               state="active", at=NOW, title="One current authority",
               question="Use current state?", ruling="Use the single authority.",
               recommend=None, notes=None, rests_on=None, bar=(1, 2), bar_met=True,
               program="[ap:ROOTAP]", see_also=(), written_by="desk MS-351"):
        notes = notes if notes is not None else [
            {"n": 1, "basis": "quoted", "load_bearing": True, "level": 1, "q": "Did Dan ask?",
             "a": "Yes.", "quote": "Just bring the whole thing live.",
             "ref": "h:fixture#turn¶0", "date_text": "2026-12-02 06:00 EST"},
            {"n": 2, "basis": "inferred", "load_bearing": False,
             "q": "What does the Desk infer?", "a": "The implementation is ready."}]
        rests_on = rests_on if rests_on is not None else [
            {"ref": "h:fixture#turn¶0", "level": 1, "effective_level": 1, "climbs_to": None,
             "said_at": "2026-12-02T06:00:00Z", "age_days": 7.0, "current": 1, "verified": 1}]
        with self.store.write(("desk", "state")) as tx:
            tx.execute(
                """INSERT INTO desk_rulings (
                    ruling_id, run_id, item_ref, inbox_n, program_ap, outcome, state,
                    authority_actor, bar_json, bar_met, undoable, desk_label, written_by,
                    written_at_ms, written_day, root_message_id, deliver, legacy_imported,
                    updated_seq, updated_at_ms)
                   VALUES (?,?,?,?,?,?,?,'desk',?,?,?,?,?,?,?,?,?,0,?,?)""",
                (ruling_id, run_id, item_ref, 1, program, outcome, state,
                 json.dumps(list(bar)) if bar is not None else None,
                 None if bar_met is None else int(bar_met), 1, "Desk-001", written_by,
                 at, time_day(at), root_message_id or self._placeholders, "recorded",
                 -self._placeholders, at))
            self._placeholders += 1
            tx.execute(
                "INSERT INTO desk_ruling_bodies (ruling_id, title, question, ruling_text,"
                " recommend, waiting_json, gate1_json, grill_json, see_also_json,"
                " item_meta_json, extra_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (ruling_id, title, question, ruling,
                 recommend,
                 json.dumps({"what": "worker decision", "critical": False}),
                 json.dumps({"hard_to_reverse": False, "surprising_without_context": False,
                             "real_tradeoff": False, "why": "routine within standing rules"}),
                 json.dumps({"used": False, "proxy_session": None, "rounds": 0, "mode": "auto"}),
                 json.dumps(list(see_also)),
                 json.dumps({"ref": "B0001.1", "inbox_n": 1, "program": program}),
                 json.dumps({})))
            for note in notes:
                tx.execute(
                    "INSERT INTO desk_ruling_notes (ruling_id, note_n, basis, load_bearing,"
                    " level, q, a, quote, ref, date_text, pointer, checked_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (ruling_id, note["n"], note["basis"], int(note["load_bearing"]),
                     note.get("level"), note.get("q"), note.get("a"), note.get("quote"),
                     note.get("ref"), note.get("date_text"), note.get("pointer"),
                     note.get("checked_at")))
            for seq, rest in enumerate(rests_on):
                tx.execute(
                    "INSERT INTO desk_ruling_evidence (ruling_id, seq, ref, level,"
                    " effective_level, climbs_to, said_at, age_days, current, verified)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (ruling_id, seq, rest.get("ref"), rest.get("level"),
                     rest.get("effective_level"), rest.get("climbs_to"), rest.get("said_at"),
                     rest.get("age_days"), rest.get("current"), rest.get("verified")))
            _advance_ruling_tx(tx, ruling_id, at)
        return ruling_id

    def fate(self, ruling_id, *, command="confirm", new_state="confirmed",
             note="The ruling stands.", at=NOW + 10, by_turn=None):
        with self.store.write(("desk", "state")) as tx:
            tx.execute(
                "INSERT INTO desk_ruling_fates (ruling_id, fate_seq, command, new_state,"
                " actor_kind, by_turn, note, at_ms) VALUES (?,?,?,?,?,?,?,?)",
                (ruling_id, 1, command, new_state, "manager", by_turn, note, at))
            tx.execute(
                "UPDATE desk_rulings SET state=?, authority_rev=authority_rev+1,"
                " authority_actor='manager' WHERE ruling_id=?", (new_state, ruling_id))
            _advance_ruling_tx(tx, ruling_id, at)

    def report(self, ruling_id, *, ap="[ap:REPORT]", at=NOW + 20):
        with self.store.write(("desk", "state")) as tx:
            tx.execute("UPDATE desk_rulings SET report_ap=? WHERE ruling_id=?", (ap, ruling_id))
            _advance_ruling_tx(tx, ruling_id, at)

    def mode(self, scope, *, bar=(1, 2), grill="auto"):
        with self.store.write(("desk", "state")) as tx:
            tx.execute("INSERT INTO desk_modes VALUES (?,?,?,?,?)",
                       (scope, json.dumps(list(bar)), grill, "fixture", NOW))


def time_day(at_ms):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(at_ms / 1000, timezone.utc).strftime("%Y-%m-%d")


@pytest.fixture
def world(tmp_path):
    value = DeskWorld(tmp_path)
    yield value
    value.close()


@pytest.fixture
def cfg(tmp_path):
    return {
        "index_path": str(tmp_path / "index.sqlite3"),
        "engine_store_path": str(tmp_path / "engine.sqlite3"),
        "state_dir": str(tmp_path / "state"),
        "cache_dir": str(tmp_path / "cache"),
        "nexus_data": str(tmp_path / "no-git-source"),
        "retention_days": {"1": None, "2": 730, "3": 180, "4": None, "5": 730, "6": None},
    }


@pytest.fixture
def db(cfg):
    with closing(store.open_index(cfg=cfg)) as value:
        yield value


def seed_l1(db, text="Just bring the whole thing live."):
    db.upsert_doc({"key": "h:fixture#turn", "level": 1, "author": "dan", "kind": "turn",
                   "session": "Manager-Session-351", "event_ts": 1796199000000},
                  [{"seq": 0, "text": text, "class": "said"}])
    db.commit()


def ingest(db, cfg, room):
    return l45.ingest_rulings(SimpleNamespace(store=db, full=False, now_ms=NOW), cfg, room=room)


def doc(db, rid):
    return dict(db.execute("SELECT * FROM docs WHERE key=?", ("ruling:" + rid,)).fetchone())


def watermark(db):
    wm = store.get_watermark(db, "l5_desk") or {}
    return (wm.get("store_id"), wm.get("cursor_int"), wm.get("chain_hash"))


def put_doc(db, key, *, level=5, path=None, at=NOW, text="Phantom ruling"):
    db.upsert_doc({"key": key, "level": level, "author": "fixture", "kind": "ruling",
                   "path": path, "event_ts": at, "modified_ts": at},
                  [{"text": text, "class": "ruling", "retrievable": 1}])
    db.commit()


def test_rebuild_then_incremental_watermarks_edges_and_page_chunks(world, db, cfg):
    seed_l1(db)
    world.run()
    rid = world.ruling()
    first = ingest(db, cfg, world.room)
    assert first["mode"] == "rebuild" and first["documents"] == 1 and first["seq"] == 1
    assert first["store_id"] == world.room.desk_seq_witness(1)["data"]["store_id"]
    assert first["chain_hash"] == world.room.desk_seq_witness(1)["data"]["chain_hash"]
    assert watermark(db) == (first["store_id"], 1, first["chain_hash"])
    assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 0
    row = doc(db, rid)
    assert row["level"] == 5 and row["author"] == "desk" and row["kind"] == "ruling"
    assert row["path"] == "desk:" + rid
    chunks = db.execute("SELECT seq,class,retrievable FROM chunks WHERE doc_id=? ORDER BY seq",
                        (row["doc_id"],)).fetchall()
    assert [(c["class"], c["retrievable"]) for c in chunks] == [
        ("context", 0), ("ruling", 1), ("note", 1), ("note", 0)]
    rels = {r["rel"]: r["how"] for r in db.execute("SELECT rel,how FROM edges")}
    assert rels["rests_on"] == "verified" and rels["owns"] == "declared"
    assert {"for_item", "about"} <= set(rels)
    before = db.total_changes
    second = ingest(db, cfg, world.room)
    assert second["mode"] == "incremental"
    assert second["documents"] == second["unchanged"] == second["deleted"] == 0
    assert db.total_changes == before


def test_live_ingest_ignores_repo_and_never_uses_git(world, db, cfg, monkeypatch):
    world.run()
    world.ruling()
    def forbidden(*a, **kw):
        pytest.fail("L5 must not start a Git reader or subprocess")
    import subprocess
    monkeypatch.setattr(l45, "GitRead", forbidden, raising=False)
    monkeypatch.setattr(subprocess, "run", forbidden)

    class NoGit:
        def __getattr__(self, key):
            forbidden()

    result = l45.ingest_rulings(SimpleNamespace(store=db, full=False, now_ms=NOW), cfg,
                                room=world.room, repo=NoGit())
    assert result["documents"] == 1


@pytest.mark.parametrize("refusal", ["witness", "changes"])
def test_a_refused_room_desk_answer_fails_loudly_and_writes_nothing(world, db, cfg, refusal):
    world.run()
    world.ruling()

    class Refusing:
        def __init__(self, room):
            self.room = room

        def desk_seq_witness(self, seq, **kwargs):
            if refusal == "witness":
                return {"ok": False, "error": {"code": "operation_failed",
                                               "message": "the Desk store is down"}}
            return self.room.desk_seq_witness(seq, **kwargs)

        def desk_changes_since(self, seq, **kwargs):
            if refusal == "changes":
                return {"ok": False, "error": {"code": "operation_failed",
                                               "message": "the Desk store is down"}}
            return self.room.desk_changes_since(seq, **kwargs)

    with pytest.raises(RuntimeError, match=f"room_desk_{'seq_witness' if refusal == 'witness' else 'changes_since'}_failed"):
        ingest(db, cfg, Refusing(world.room))
    assert watermark(db) == (None, None, None)
    assert not db.execute("SELECT key FROM docs WHERE level=5").fetchall()


def test_nullable_imported_title_uses_empty_title_and_desk_path(db):
    built = l45.ruling_document(db, {"id": "DR-20261209-001", "title": None,
                                     "written": {"at": NOW}})
    assert built[0]["title"] == "" and built[0]["path"] == "desk:DR-20261209-001"


def test_fate_and_report_refresh_metadata_without_changing_the_page_text(world, db, cfg):
    world.run()
    rid = world.ruling()
    first = ingest(db, cfg, world.room)
    assert first["mode"] == "rebuild" and first["documents"] == 1
    original = doc(db, rid)
    world.fate(rid)
    changed = ingest(db, cfg, world.room)
    assert changed["mode"] == "incremental" and changed["documents"] == 1
    after_fate = doc(db, rid)
    assert json.loads(after_fate["meta_json"])["state"] == "confirmed"
    assert after_fate["adjudication_state"] is None
    assert json.loads(after_fate["meta_json"])["fate"]["note"] == "The ruling stands."
    assert after_fate["content_sha"] != original["content_sha"]
    world.report(rid)
    assert ingest(db, cfg, world.room)["documents"] == 1
    after_report = doc(db, rid)
    assert json.loads(after_report["meta_json"])["report_ap"] == "[ap:REPORT]"
    assert after_report["content_sha"] != after_fate["content_sha"]
    # The ruling's own text never moved, so its page fingerprint (and any stored vector) is stable.
    assert {original["page_sha"], after_fate["page_sha"], after_report["page_sha"]} == {
        original["page_sha"]}
    before = db.total_changes
    noop = ingest(db, cfg, world.room)
    assert noop["documents"] == noop["unchanged"] == noop["deleted"] == 0
    assert db.total_changes == before


def test_730_day_admission_prune_and_null_override(world, db, cfg):
    assert retention.DEFAULT_RETENTION_DAYS[5] == 730
    world.run()
    young = world.ruling(ruling_id="DR-20261209-001", at=NOW - 300 * DAY_MS)
    old = world.ruling(ruling_id="DR-20250101-002", at=NOW - 750 * DAY_MS)
    l45.replace_document(db, l45.ruling_document(
        db, {"id": old, "title": "Stale copy", "written": {"at": NOW - 750 * DAY_MS}},
        "memory/rulings/old.md", NOW - 750 * DAY_MS))
    db.commit()
    result = ingest(db, cfg, world.room)
    assert result["mode"] == "rebuild" and result["expired_skipped"] == 1
    assert result["deleted"] == 1
    assert {r[0] for r in db.execute("SELECT key FROM docs")} == {"ruling:" + young}
    assert world.room.desk_history(limit=10)["data"]["count"] == 2  # The authority keeps both.
    cfg = {**cfg, "retention_days": {**cfg["retention_days"], "5": None}}
    result = l45.ingest_rulings(SimpleNamespace(store=db, full=True, now_ms=NOW), cfg,
                                room=world.room)
    assert result["mode"] == "rebuild"
    assert db.execute("SELECT count(*) FROM docs WHERE level=5").fetchone()[0] == 2


def test_incremental_expired_admission_deletes_the_stale_doc_and_keeps_external_stamps(
        world, db, cfg):
    world.run()
    world.ruling()
    ingest(db, cfg, world.room)
    old = world.ruling(ruling_id="DR-20250101-009", at=NOW - 750 * DAY_MS)
    l45.replace_document(db, l45.ruling_document(
        db, {"id": old, "title": "Stale", "written": {"at": NOW - 750 * DAY_MS}},
        modified=NOW - 750 * DAY_MS))
    store.add_edges(db, [{"src": "ruling:" + old, "rel": "appears_in", "dst": "wf:external",
                         "src_level": 5, "dst_level": 3, "how": "mechanical"}])
    db.commit()
    result = ingest(db, cfg, world.room)
    assert result["mode"] == "incremental"
    assert result["expired_skipped"] == result["deleted"] == 1
    assert not db.execute("SELECT 1 FROM docs WHERE key=?", ("ruling:" + old,)).fetchone()
    assert db.execute("SELECT dst FROM edges WHERE rel='appears_in'").fetchone()[0] == "wf:external"


def test_restore_skew_rebuilds_and_prunes_only_desk_rows(world, db, cfg):
    world.run()
    rid = world.ruling()
    ingest(db, cfg, world.room)
    previous = watermark(db)
    phantom = "ruling:DR-20261209-999"
    legacy = "ruling:DR-20261209-998"
    put_doc(db, phantom, path="desk:DR-20261209-999", text="A phantom that must vanish")
    put_doc(db, legacy, path="memory/rulings/old.md")
    put_doc(db, "nx:preserved", level=3, path="wf:keep")
    preserved = [tuple(r) for r in db.execute("SELECT * FROM docs WHERE level=3 ORDER BY key")]
    with world.store.write(("desk", "state")) as tx:
        tx.execute("UPDATE desk_counters SET text_value='another-store' WHERE key='store_id'")
    result = ingest(db, cfg, world.room)
    assert result["mode"] == "rebuild" and result["deleted"] == 2
    assert watermark(db) == (result["store_id"], result["seq"], result["chain_hash"])
    assert result["chain_hash"] == world.room.desk_seq_witness(result["seq"])["data"]["chain_hash"]
    assert watermark(db) != previous
    assert not db.execute("SELECT 1 FROM docs WHERE key IN (?,?)", (phantom, legacy)).fetchone()
    assert [tuple(r) for r in db.execute("SELECT * FROM docs WHERE level=3 ORDER BY key")] == preserved
    assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 0
    assert db.execute("SELECT count(*) FROM docs WHERE key=?", ("ruling:" + rid,)).fetchone()[0] == 1


def test_persistent_divergence_has_a_bounded_restart(world, db, cfg, monkeypatch):
    world.run()
    world.ruling()
    starts, check = [], l45._check_desk_prefix

    def diverge(*a, **kw):
        starts.append(True)
        raise l45._DeskGenerationChanged

    monkeypatch.setattr(l45, "_check_desk_prefix", diverge)
    with pytest.raises(RuntimeError, match="kept diverging"):
        ingest(db, cfg, world.room)
    assert len(starts) == 3
    assert watermark(db) == (None, None, None)
    assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 1
    monkeypatch.setattr(l45, "_check_desk_prefix", check)
    assert ingest(db, cfg, world.room)["mode"] == "rebuild"
    assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 0


def test_interrupted_rebuild_keeps_the_flag_the_old_marker_and_the_atomic_prune(world, db, cfg,
                                                                               monkeypatch):
    world.run()
    rid = world.ruling()
    ingest(db, cfg, world.room)
    old = watermark(db)
    put_doc(db, "ruling:DR-phantom", path="desk:DR-phantom")

    def interrupted(*a, **kw):
        raise RuntimeError("Interrupted before the rebuild commit")

    original = l45._desk_watermark
    monkeypatch.setattr(l45, "_desk_watermark", interrupted)
    with pytest.raises(RuntimeError, match="Interrupted"):
        l45.ingest_rulings(SimpleNamespace(store=db, full=True, now_ms=NOW), cfg,
                           room=world.room)
    assert watermark(db) == old
    assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 1
    assert db.execute("SELECT 1 FROM docs WHERE key='ruling:DR-phantom'").fetchone()
    assert db.execute("SELECT 1 FROM docs WHERE key=?", ("ruling:" + rid,)).fetchone()
    monkeypatch.setattr(l45, "_desk_watermark", original)
    assert l45.ingest_rulings(SimpleNamespace(store=db, full=False, now_ms=NOW), cfg,
                              room=world.room)["mode"] == "rebuild"
    assert not db.execute("SELECT 1 FROM docs WHERE key='ruling:DR-phantom'").fetchone()
    assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 0


def test_incremental_page_documents_and_progress_commit_atomically(world, db, cfg, monkeypatch):
    world.run()
    rid = world.ruling()
    ingest(db, cfg, world.room)
    before, old = doc(db, rid), watermark(db)
    world.fate(rid)

    def interrupted(*a, **kw):
        raise RuntimeError("Interrupted page")

    monkeypatch.setattr(l45, "_desk_watermark", interrupted)
    with pytest.raises(RuntimeError, match="Interrupted page"):
        ingest(db, cfg, world.room)
    assert doc(db, rid) == before and watermark(db) == old


def test_a_write_behind_the_page_cursor_is_caught_by_the_next_run(world, db, cfg, monkeypatch):
    world.run()
    rid = world.ruling()
    original, changed = l45.replace_document, []

    def mutate_after_read(*a, **kw):
        result = original(*a, **kw)
        if not changed:
            changed.append(True)
            world.fate(rid, note="Caught by the next run")
        return result

    monkeypatch.setattr(l45, "replace_document", mutate_after_read)
    result = ingest(db, cfg, world.room)
    # The rebuild commits only the page it read; the fate's later sequence is not silently skipped.
    assert result["mode"] == "rebuild" and result["seq"] == 1
    assert json.loads(doc(db, rid)["meta_json"])["state"] == "active"
    resumed = ingest(db, cfg, world.room)
    assert resumed["mode"] == "incremental" and resumed["seq"] == 2
    assert json.loads(doc(db, rid)["meta_json"])["state"] == "confirmed"
    assert json.loads(doc(db, rid)["meta_json"])["fate"]["note"] == "Caught by the next run"


def test_second_generation_mid_rebuild_restarts_from_the_first_page(world, db, cfg, tmp_path,
                                                                    monkeypatch):
    world.run()
    rid = world.ruling()
    world.ruling(ruling_id="DR-20261209-002", item_ref="B0001.2", at=NOW)
    restored = DeskWorld(tmp_path, "restored.sqlite3")
    try:
        restored.run()
        restored.ruling()
        restored.fate(rid, command="overrule", new_state="overruled",
                      note="Restored generation")

        class Current:
            current = world.room

            def __getattr__(self, key):
                return getattr(self.current, key)

        room = Current()
        replace, switched = l45.replace_document, []

        def switch_after_page(*a, **kw):
            result = replace(*a, **kw)
            if not switched:
                room.current = restored.room
                switched.append(True)
            return result

        # Two pages in the first generation: the second page read sees the restored store.
        monkeypatch.setattr(l45, "L5_PAGE_SIZE", 1)
        monkeypatch.setattr(l45, "replace_document", switch_after_page)
        result = ingest(db, cfg, room)
        assert switched == [True]
        assert result["mode"] == "rebuild"
        assert result["chain_hash"] == restored.room.desk_seq_witness(
            result["seq"])["data"]["chain_hash"]
        assert json.loads(doc(db, rid)["meta_json"])["state"] == "overruled"
        assert json.loads(doc(db, rid)["meta_json"])["fate"]["note"] == "Restored generation"
        assert not db.execute("SELECT 1 FROM docs WHERE key='ruling:DR-20261209-002'").fetchone()
        assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 0
    finally:
        restored.close()


def test_equal_timestamp_keyset_pages_do_not_skip_or_duplicate_rulings(world, db, cfg,
                                                                      monkeypatch):
    world.run()
    ids = {world.ruling(ruling_id=f"DR-20261209-{number:03d}", run_id=RUN,
                        item_ref=f"B0001.{number}", at=NOW) for number in range(1, 206)}
    original, visits = l45.replace_document, []

    def count_visits(index, built):
        visits.append(built[0]["key"])
        return original(index, built)

    monkeypatch.setattr(l45, "replace_document", count_visits)
    result = ingest(db, cfg, world.room)
    assert result["documents"] == 205 and result["seq"] == 205
    assert len(visits) == len(set(visits)) == 205
    assert {r[0] for r in db.execute("SELECT key FROM docs")} == {"ruling:" + rid for rid in ids}


def test_incremental_five_page_budget_commits_each_page_and_resumes(world, db, cfg, monkeypatch):
    world.run()
    first_id = world.ruling()
    ingest(db, cfg, world.room)
    ids = {world.ruling(ruling_id=f"DR-20261209-{number:03d}", item_ref=f"B0001.{number}",
                        at=NOW) for number in range(2, 14)}
    monkeypatch.setattr(l45, "L5_PAGE_SIZE", 2)
    commits, commit = [], db.commit

    def track_commit():
        commits.append(int((store.get_watermark(db, "l5_desk") or {}).get("cursor_int") or 0))
        commit()

    monkeypatch.setattr(db, "commit", track_commit)
    first = ingest(db, cfg, world.room)
    assert first["documents"] == 10 and first["seq"] == 11
    assert commits == [3, 5, 7, 9, 11]
    assert ingest(db, cfg, world.room)["seq"] == 13
    assert commits == [3, 5, 7, 9, 11, 13]
    assert {r[0] for r in db.execute("SELECT key FROM docs")} == {
        "ruling:" + rid for rid in ids | {first_id}}
    before = db.total_changes
    ingest(db, cfg, world.room)
    assert db.total_changes == before


def test_desk_records_load_modes_reads_room_desk_modes_only(world):
    from memory import desk_records

    with pytest.raises(desk_records.DeskModesUnreadable, match="missing 'default' scope"):
        desk_records.load_modes(room=world.room)
    world.mode("default", bar=(1, 2), grill="auto")
    world.mode("[ap:PRG01]", bar=(4, 5), grill="required")
    modes = desk_records.load_modes(room=world.room)
    assert modes["default"] == {"bar": [1, 2], "grill": "auto"}
    assert modes["programs"]["[ap:PRG01]"] == {"bar": [4, 5], "grill": "required"}
    assert desk_records.mode_for(modes)["bar"] == [1, 2]
    assert desk_records.mode_for(modes, "[ap:PRG01]") == {"bar": [4, 5], "grill": "required"}
    assert desk_records.mode_for(modes, "[ap:NONE]")["bar"] == [1, 2]


class _ModesRoom:
    """A Room double for the one refused or paged desk_modes answer load_modes must survive."""

    def __init__(self, *answers, error=None):
        self.answers = list(answers)
        self.error = error
        self.calls = []

    def desk_modes(self, *, limit=200, cursor=None):
        self.calls.append(cursor)
        if self.error is not None:
            raise self.error
        return self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]


@pytest.mark.parametrize("answer", [
    {"ok": False, "error": {"code": "operation_failed", "message": "the store is down"}},
    {"ok": True, "items": [], "has_more": False},
    {"ok": True, "items": [{"scope": "default", "bar": "not-a-list", "grill_mode": "auto"}],
     "has_more": False},
    {"ok": True, "items": ["not-a-row"], "has_more": False},
    {"ok": True, "items": [{"scope": None, "bar": [], "grill_mode": "auto"}], "has_more": False},
])
def test_desk_modes_refusals_are_loud_and_named(answer):
    from memory import desk_records
    with pytest.raises(desk_records.DeskModesUnreadable, match="desk_modes_unreadable"):
        desk_records.load_modes(room=_ModesRoom(answer))


def test_desk_modes_exceptions_and_a_stalled_cursor_are_loud():
    from memory import desk_records
    with pytest.raises(desk_records.DeskModesUnreadable, match="desk_modes_unreadable: OSError"):
        desk_records.load_modes(room=_ModesRoom(error=OSError("the store is down")))
    stalled = _ModesRoom({"ok": True, "items": [{"scope": "default", "bar": [1],
                                                 "grill_mode": "auto"}],
                          "has_more": True, "next_cursor": "same"})
    with pytest.raises(desk_records.DeskModesUnreadable, match="cursor did not advance"):
        desk_records.load_modes(room=stalled)


def test_desk_modes_paging_merges_every_scope():
    from memory import desk_records
    room = _ModesRoom(
        {"ok": True, "items": [{"scope": "default", "bar": [1, 2], "grill_mode": "auto"}],
         "has_more": True, "next_cursor": "next"},
        {"ok": True, "items": [{"scope": "[ap:PRG02]", "bar": [3], "grill_mode": "off"}],
         "has_more": False, "next_cursor": None})
    modes = desk_records.load_modes(room=room)
    assert modes["default"]["bar"] == [1, 2]
    assert modes["programs"]["[ap:PRG02]"]["bar"] == [3]
    assert room.calls == [None, "next"]


def scratch_run(world, cfg, name, *, state="finished", started=NOW - 60 * DAY_MS,
                finished=NOW - 31 * DAY_MS):
    world.run(name, state=state, started=started, finished=finished)
    folder = Path(cfg["state_dir"]) / "desk" / "runs" / name
    folder.mkdir(parents=True)
    return folder


def test_trim_desk_runs_removes_only_aged_terminal_runs(world, cfg):
    removed = [scratch_run(world, cfg, "DK-old-finished"),
               scratch_run(world, cfg, "DK-old-superseded", state="superseded",
                           finished=NOW - 45 * DAY_MS)]
    kept = [scratch_run(world, cfg, "DK-open", state="open", finished=None),
            scratch_run(world, cfg, "DK-recent", finished=NOW - DAY_MS),
            scratch_run(world, cfg, "DK-boundary", finished=NOW - 30 * DAY_MS)]
    root = Path(cfg["state_dir"]) / "desk" / "runs"
    (root / "DK-unknown").mkdir()
    (root / "not-a-run").mkdir()
    result = retention.trim_desk_runs(cfg, room=world.room, now_ms=NOW)
    assert result["removed"] == len(removed) == 2
    assert result["removed_run_ids"] == ["DK-old-finished", "DK-old-superseded"]
    assert result["kept_active"] == 1 and result["kept_recent"] == 2
    assert result["kept_unknown"] == 1 and result["keep_days"] == 30
    assert all(not path.exists() for path in removed)
    assert all(path.is_dir() for path in kept)
    assert (root / "DK-unknown").is_dir() and (root / "not-a-run").is_dir()


def test_trim_desk_runs_dry_run_configured_days_and_prune_wiring(world, db, cfg):
    empty = retention.trim_desk_runs(cfg, room=world.room, now_ms=NOW)
    assert empty["removed"] == 0 and not (Path(cfg["state_dir"]) / "desk").exists()
    cfg = {**cfg, "desk_run_scratch_days": 5}
    folder = scratch_run(world, cfg, "DK-ten-days", finished=NOW - 10 * DAY_MS)
    plain = retention.prune(db, cfg, now_ms=NOW)
    assert "desk_runs" not in plain and folder.exists()
    dry = retention.prune(db, cfg, now_ms=NOW, trim_runs=True, dry_run=True, room=world.room)
    assert dry["desk_runs"]["removed"] == 1 and dry["desk_runs"]["dry_run"] is True
    assert folder.exists()
    keep = retention.trim_desk_runs(cfg, room=world.room, now_ms=NOW, keep_days=20)
    assert keep["removed"] == 0 and keep["keep_days"] == 20 and folder.exists()
    applied = retention.prune(db, cfg, now_ms=NOW, trim_runs=True, room=world.room)
    assert applied["desk_runs"]["removed"] == 1 and applied["desk_runs"]["keep_days"] == 5
    assert not folder.exists()


class TracedIndex(store.Index):
    """Observe every statement from connection initialization onward, not just later reads."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.statements, self.actions = [], []
        self.set_trace_callback(self.statements.append)
        self.set_authorizer(self.watch)

    def watch(self, action, arg1, arg2, db_name, trigger):
        self.actions.append((action, arg1))
        return sqlite3.SQLITE_OK


def test_open_reader_converted_wal_index_does_not_wait_for_write_lock(db, cfg):
    put_doc(db, "h:reader-fixture", level=1)
    assert db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    with closing(sqlite3.connect(cfg["index_path"], isolation_level=None)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        try:
            with closing(store.open_reader(cfg, timeout=0.0)) as reader:
                assert reader.read_only and reader.config is cfg
                assert reader.live_info == {"on": False, "reason": "not requested"}
                assert reader.row_factory is sqlite3.Row
                assert reader.execute("PRAGMA query_only").fetchone()[0] == 1
                assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
                assert reader.chunk_by_ref("h:reader-fixture")["doc_key"] == "h:reader-fixture"
                assert reader.doc_text("h:reader-fixture") == "Phantom ruling"
        finally:
            blocker.rollback()


def test_open_reader_runs_zero_ddl_write_commit_or_reclaim(db, cfg, monkeypatch):
    put_doc(db, "h:reader-fixture", level=1)
    monkeypatch.setattr(store, "Index", TracedIndex)
    with closing(store.open_reader(cfg)) as reader:
        reader.doc_text("h:reader-fixture")
        reader.chunk_by_ref("h:reader-fixture")
        trace = [sql.strip().lower() for sql in reader.statements]
        assert trace[0] == "pragma query_only = on"
        assert not any(re.search(r"\b(create|drop|alter|vacuum|reindex|analyze|begin|commit|end|rollback|savepoint|release)\b",
                                 sql) for sql in trace)
        assert {arg for act, arg in reader.actions if act == sqlite3.SQLITE_PRAGMA} == {"query_only", "user_version"}
        assert not any(act in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                              sqlite3.SQLITE_TRANSACTION) for act, arg in reader.actions)
        with pytest.raises(sqlite3.OperationalError):
            reader.execute("CREATE TABLE forbidden(x)")
        with pytest.raises(sqlite3.OperationalError):
            store.update_manifest(reader, embed_mode="never")
        reader.statements.clear()
        with pytest.raises(sqlite3.OperationalError, match="read-only memory index connection cannot commit"):
            reader.commit()
        assert reader.statements == []


def test_open_reader_path_precedence_defaults_and_no_missing_file_creation(db, cfg, tmp_path, monkeypatch):
    put_doc(db, "h:reader-fixture", level=1)
    path = tmp_path / "absent" / "never.sqlite3"
    with pytest.raises((FileNotFoundError, sqlite3.OperationalError)):
        store.open_reader(path=path)
    assert not path.exists() and not path.parent.exists()
    with closing(store.open_reader({"index_path": str(path)}, path=cfg["index_path"])) as reader:
        assert reader.doc_text("h:reader-fixture")
    monkeypatch.setattr(memory_config, "load", lambda: cfg)
    with closing(store.open_reader()) as reader:
        assert reader.doc_text("h:reader-fixture")
    db.close()
    with closing(store.open_reader(cfg)) as reader:
        assert reader.doc_text("h:reader-fixture")
