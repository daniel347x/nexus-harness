"""D-3 acceptance with private Desk and memory fixtures; no live stores or model calls."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace

import pytest

from engine.desk import Desk, CutoverNotLive
from memory import config as memory_config, embed, l45_files as l45, retention, store
import oc_mem

DAY_MS = 86_400_000
NOW = 1_796_833_800_000
RUN = "DK-20261209-100000"


def live(desk):
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_counters SET value=1,text_value='live' WHERE key='cutover_state'")
    return desk


@pytest.fixture
def cfg(tmp_path):
    return {
        "index_path": str(tmp_path / "index.sqlite3"),
        "engine_store_path": str(tmp_path / "desk-test.sqlite3"),
        "state_dir": str(tmp_path / "state"),
        "cache_dir": str(tmp_path / "cache"),
        "nexus_data": str(tmp_path / "no-git-source"),
        "retention_days": {"1": None, "2": 730, "3": 180, "4": None, "5": 730, "6": None},
    }


@pytest.fixture
def db(cfg):
    with closing(store.open_index(cfg=cfg)) as value:
        yield value


@pytest.fixture
def desk(cfg):
    with Desk.open(cfg["engine_store_path"]) as value:
        live(value)
        yield value


def ingest(db, cfg, desk=None, **kw):
    return l45.ingest_rulings(SimpleNamespace(store=db, full=False, now_ms=NOW, **kw), cfg, desk=desk)


def new_ruling(desk, n=1, *, at=NOW, title="One current authority", outcome="to-dan", run=RUN):
    ref = f"B0001.{n}"
    if not desk.store.read("SELECT 1 FROM desk_runs WHERE run_id=?", (run,)):
        desk.create_run(run, "Desk-001", items=[
            {"ref": f"B0001.{i}", "program": "[ap:TE5SN4]", "at": at} for i in range(1, 301)],
            now_ms=at)
    payload = {
        "outcome": outcome, "title": title, "question": "Use current state?",
        "ruling": "Use the single authoritative schema.", "recommend": None,
        "notes": [{"basis": "fact", "load_bearing": True, "q": "Where is the authority?",
                   "a": "In the shared store.", "pointer": "[ap:TE5SN4]"}],
    }
    delivery = ({"target_address": "role:allocator", "message_text": "Use the current state."}
                if outcome == "settled" else None)
    return desk.commit_ruling(run, ref, payload, delivery=delivery, now_ms=at)[0]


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


def attach_vectors(db, rid):
    rows = db.execute(
        "SELECT chunk_id,seq FROM chunks JOIN docs USING(doc_id) WHERE key=? AND retrievable=1",
        ("ruling:" + rid,)).fetchall()
    for row in rows:
        db.execute("INSERT INTO vec VALUES (?,?,?,?,?)",
                   (row["chunk_id"], embed.SPACE, embed.MODEL,
                    bytes([row["seq"]]) * embed.codec.index_sizes(db, embed.DIMENSIONS)[0],
                    doc(db, rid)["page_sha"]))
    db.commit()


def vector_rows(db, rid):
    return [tuple(r) for r in db.execute(
        """SELECT c.seq,v.space,v.model,v.v,v.page_sha FROM vec v
           JOIN chunks c USING(chunk_id) JOIN docs d USING(doc_id) WHERE d.key=? ORDER BY c.seq""",
        ("ruling:" + rid,))]


@pytest.mark.parametrize("version,state", [(0, "pre_cutover"), (1, "importing"), (2, "live")])
def test_pre_flip_gate_writes_no_docs_or_watermarks_and_has_no_git_fallback(db, desk, cfg, monkeypatch, version, state):
    new_ruling(desk)
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_counters SET value=?,text_value=? WHERE key='cutover_state'", (version, state))
    def forbidden(*a, **kw):
        pytest.fail("L5 must not read a Git fallback")
    monkeypatch.setattr(l45, "GitRead", forbidden, raising=False)
    before = db.total_changes
    with pytest.raises(CutoverNotLive):
        ingest(db, cfg, desk)
    assert db.total_changes == before
    assert watermark(db) == (None, None, None)
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
    assert not Path(cfg["nexus_data"]).exists()


def test_cli_cutover_tempfail_is_75_for_handler_and_main(db, desk, cfg, monkeypatch, capsys):
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_counters SET value=0,text_value='pre_cutover' WHERE key='cutover_state'")
    args = oc_mem.build_parser().parse_args(["ingest", "--levels", "5", "--no-embed"])
    args.store = db
    assert oc_mem.cmd_ingest(args, cfg) == 75
    record = json.loads(store.get_manifest(db)["last_ingest_json"])
    assert record["cutover_not_live"] is True and record["exit_code"] == 75
    assert watermark(db) == (None, None, None)
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
    monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)
    assert oc_mem.main(["ingest", "--levels", "5", "--no-embed"]) == 75
    text = capsys.readouterr()
    assert "temporarily unavailable" in text.err and "Traceback" not in text.err


def test_default_reader_is_read_only_and_closed_even_on_failure(db, desk, cfg, monkeypatch):
    new_ruling(desk)
    opener, closed = Desk.reader, []
    def reader(path):
        value = opener(path)
        assert value.store.read_only
        close = value.close
        def tracked_close():
            closed.append(True)
            close()
        value.close = tracked_close
        return value
    monkeypatch.setattr(Desk, "reader", reader)
    assert ingest(db, cfg)["documents"] == 1
    assert closed == [True]
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_counters SET text_value='importing' WHERE key='cutover_state'")
    with pytest.raises(CutoverNotLive):
        ingest(db, cfg)
    assert closed == [True, True]


def test_live_ingest_ignores_repo_and_never_uses_git(db, desk, cfg, monkeypatch):
    new_ruling(desk)
    def forbidden(*a, **kw):
        pytest.fail("L5 must not start a Git reader or subprocess")
    import subprocess
    monkeypatch.setattr(l45, "GitRead", forbidden, raising=False)
    monkeypatch.setattr(subprocess, "run", forbidden)
    class NoGit:
        def __getattr__(self, key):
            forbidden()
    result = l45.ingest_rulings(SimpleNamespace(store=db, full=False, now_ms=NOW),
                                cfg, desk=desk, repo=NoGit())
    assert result["documents"] == 1


def test_fate_report_and_delivery_refresh_metadata_without_reembedding(db, desk, cfg, monkeypatch):
    ruling = new_ruling(desk, outcome="settled")
    rid = ruling["id"]
    first = ingest(db, cfg, desk)
    assert first["mode"] == "rebuild" and first["seq"] == 1
    original = doc(db, rid)
    assert original["path"] == "desk:" + rid and original["modified_ts"] == NOW
    assert watermark(db) == (first["store_id"], "1", first["chain_hash"])
    attach_vectors(db, rid)
    vectors = vector_rows(db, rid)
    store.add_edges(db, [{"src": "ruling:" + rid, "rel": "appears_in", "dst": "wf:external",
                         "src_level": 5, "dst_level": 3, "how": "mechanical"}])
    db.commit()
    def forbidden(*a, **kw):
        pytest.fail("Metadata-only ingestion must not embed")
    monkeypatch.setattr(embed, "embed_pending", forbidden)
    desk.record_fate(rid, "confirm", actor_kind="manager", note="The ruling stands.", now_ms=NOW + 10)
    assert ingest(db, cfg, desk)["mode"] == "incremental"
    after_fate = doc(db, rid)
    assert after_fate["state"] == "confirmed" and after_fate["modified_ts"] == NOW + 10
    assert json.loads(after_fate["meta_json"])["fate"]["note"] == "The ruling stands."
    assert after_fate["content_sha"] != original["content_sha"]
    desk.update_report(rid, report_id="[ap:REPORT]", report_folder="reports/one", now_ms=NOW + 20)
    ingest(db, cfg, desk)
    after_report = doc(db, rid)
    assert json.loads(after_report["meta_json"])["report"]["id"] == "[ap:REPORT]"
    assert after_report["modified_ts"] == NOW + 20
    assert after_report["content_sha"] != after_fate["content_sha"]
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_deliveries SET state='claimed' WHERE ruling_id=?", (rid,))
    desk.record_standing_receipt("ruling:" + rid, "desk:ruling:" + rid,
                                {"state": "delivered", "detail": "Exact receipt"}, now_ms=NOW + 30)
    ingest(db, cfg, desk)
    final = doc(db, rid)
    assert json.loads(final["meta_json"])["sent"]["state"] == "delivered"
    assert final["content_sha"] != after_report["content_sha"]
    assert {original["page_sha"], after_fate["page_sha"], after_report["page_sha"], final["page_sha"]} == {
        original["page_sha"]}
    assert vector_rows(db, rid) == vectors
    assert embed.pending_documents(db, SimpleNamespace(levels=[5]), now=NOW + DAY_MS) == {}
    assert db.execute("SELECT dst FROM edges WHERE rel='appears_in'").fetchone()[0] == "wf:external"
    before = db.total_changes
    result = ingest(db, cfg, desk)
    assert result["documents"] == result["unchanged"] == result["deleted"] == 0
    assert db.total_changes == before
    assert vector_rows(db, rid) == vectors


def test_nullable_imported_title_uses_empty_title_and_desk_path(db):
    built = l45.ruling_document(db, {"id": "DR-20261209-001", "title": None, "written": {"at": NOW}})
    assert built[0]["title"] == "" and built[0]["path"] == "desk:DR-20261209-001"


def test_snapshot_pairs_hydration_and_sql_clock_but_not_index_writes(db, desk, cfg, monkeypatch):
    rid = new_ruling(desk)["id"]
    ingest(db, cfg, desk)
    desk.record_fate(rid, "confirm", actor_kind="manager", now_ms=NOW + 1)
    with Desk.reader(cfg["engine_store_path"]) as reader:
        changes = reader.changes_since
        interleaved = []
        def concurrent_change(seq, **kw):
            result = changes(seq, **kw)
            if not interleaved:
                interleaved.append(True)
                desk.update_report(rid, report_id="[ap:REPORT]", now_ms=NOW + 2)
            return result
        monkeypatch.setattr(reader, "changes_since", concurrent_change)
        replace = l45.replace_document
        def outside_snapshot(*a, **kw):
            assert reader.store._read_tx is None
            return replace(*a, **kw)
        monkeypatch.setattr(l45, "replace_document", outside_snapshot)
        # One page then a second page catches the later report, each consistently.
        monkeypatch.setattr(l45, "L5_INCREMENTAL_PAGES", 1)
        result = ingest(db, cfg, reader)
        assert result["seq"] == 2
        partial = doc(db, rid)
        assert partial["modified_ts"] == NOW + 1
        assert "report" not in json.loads(partial["meta_json"])
        assert ingest(db, cfg, reader)["seq"] == 3
        assert doc(db, rid)["modified_ts"] == NOW + 2


def test_730_day_admission_rebuild_prune_and_null_override(db, desk, cfg):
    assert retention.DEFAULT_RETENTION_DAYS[5] == 730
    young = new_ruling(desk, 1, at=NOW - 300 * DAY_MS)
    old = new_ruling(desk, 2, at=NOW - 750 * DAY_MS)
    # A stale pre-cutover cached copy of an authoritative, now ineligible ruling.
    l45.replace_document(db, l45.ruling_document(
        db, old, "memory/rulings/old.md", NOW - 750 * DAY_MS))
    db.commit()
    result = ingest(db, cfg, desk)
    assert result["mode"] == "rebuild" and result["deleted"] == 1
    assert {r[0] for r in db.execute("SELECT key FROM docs")} == {"ruling:" + young["id"]}
    assert len(desk.history()) == 2  # Derived pruning never deletes the authority.
    cfg = {**cfg, "retention_days": {**cfg["retention_days"], "5": None}}
    result = l45.ingest_rulings(SimpleNamespace(store=db, full=True, now_ms=NOW), cfg, desk=desk)
    assert result["mode"] == "rebuild"
    assert db.execute("SELECT count(*) FROM docs WHERE level=5").fetchone()[0] == 2


def test_incremental_expired_admission_deletes_stale_doc_and_preserves_external_stamp(db, desk, cfg):
    ingest(db, cfg, desk)
    old = new_ruling(desk, at=NOW - 750 * DAY_MS)
    l45.replace_document(db, l45.ruling_document(db, old, modified=NOW - 750 * DAY_MS))
    store.add_edges(db, [{"src": "ruling:" + old["id"], "rel": "appears_in", "dst": "wf:external",
                         "src_level": 5, "dst_level": 3, "how": "mechanical"}])
    attach_vectors(db, old["id"])
    before_generation = store.get_manifest(db)["vec_generation"]
    result = ingest(db, cfg, desk)
    assert result["mode"] == "incremental" and result["expired_skipped"] == result["deleted"] == 1
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
    assert db.execute("SELECT dst FROM edges WHERE rel='appears_in'").fetchone()[0] == "wf:external"
    assert store.get_manifest(db)["vec_generation"] > before_generation


@pytest.mark.parametrize("skew", ["identity", "rewind", "missing", "divergent"])
def test_restore_skew_rebuilds_and_prunes_only_desk_l5(db, desk, cfg, tmp_path, skew):
    rid = new_ruling(desk)["id"]
    backup = desk.store.backup(tmp_path / "desk-backup.sqlite3")
    desk.record_fate(rid, "confirm", actor_kind="manager", note="Same visible fate", now_ms=NOW + 10)
    ingest(db, cfg, desk)
    previous = watermark(db)
    phantom = "ruling:DR-20261209-999"
    legacy = "ruling:DR-20261209-998"
    put_doc(db, phantom, path="desk:DR-20261209-999", text="A phantom that must vanish")
    put_doc(db, legacy, path="memory/rulings/old.md")
    put_doc(db, "nx:non-desk", path="other:keep")
    for level in range(1, 5):
        put_doc(db, f"nx:preserved-{level}", level=level, path="desk:DR-preserve", at=NOW - 900 * DAY_MS)
    preserved = [tuple(r) for r in db.execute("SELECT * FROM docs WHERE level<5 ORDER BY key")]
    source = desk
    restored = None
    if skew in ("rewind", "divergent"):
        restored = source = Desk.open(backup)
    try:
        if skew == "identity":
            with desk.store.write("desk") as tx:
                tx.execute("UPDATE desk_counters SET text_value='another-store' WHERE key='store_id'")
        elif skew == "missing":
            # Simulate a source restored without the old log prefix, retaining a newer head.
            desk.update_report(rid, report_id="[ap:REPORT]", now_ms=NOW + 20)
            with desk.store.write("desk") as tx:
                tx.execute("DELETE FROM desk_seq_log WHERE seq=2")
        elif skew == "divergent":
            source.record_fate(rid, "confirm", actor_kind="manager", note="Same visible fate", now_ms=NOW + 10)
            assert source.ruling_by_id(rid) == desk.ruling_by_id(rid)
            assert source.seq_witness(2)[1] == 2 and source.seq_witness(2)[2] != previous[2]
            assert [tuple(r) for r in source.store.read(
                "SELECT ruling_id,authority_rev,updated_at_ms FROM desk_rulings")] == [
                    tuple(r) for r in desk.store.read("SELECT ruling_id,authority_rev,updated_at_ms FROM desk_rulings")]
        result = ingest(db, cfg, source)
        assert result["mode"] == "rebuild" and result["deleted"] == 2
        assert watermark(db) == (result["store_id"], result["seq"], result["chain_hash"])
        assert result["chain_hash"] == source.seq_witness(result["seq"])[2]
        assert db.execute("SELECT count(*) FROM docs WHERE key IN (?,?)", (phantom, legacy)).fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM docs WHERE key='nx:non-desk'").fetchone()[0] == 1
        assert [tuple(r) for r in db.execute("SELECT * FROM docs WHERE level<5 ORDER BY key")] == preserved
        assert not db.execute("SELECT rowid FROM fts_l5 WHERE fts_l5 MATCH 'vanish'").fetchall()
        assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 0
    finally:
        if restored:
            restored.close()


def test_phase_two_catches_write_that_moved_behind_keyset_cursor(db, desk, cfg, monkeypatch):
    rid = new_ruling(desk)["id"]
    original, changed = l45.replace_document, []
    def mutate_after_read(*a, **kw):
        assert desk.store._read_tx is None
        result = original(*a, **kw)
        if not changed:
            changed.append(True)
            desk.record_fate(rid, "confirm", actor_kind="manager", note="Caught by tail", now_ms=NOW)
        return result
    monkeypatch.setattr(l45, "replace_document", mutate_after_read)
    result = ingest(db, cfg, desk)
    assert result["mode"] == "rebuild" and result["seq"] == 2
    assert json.loads(doc(db, rid)["meta_json"])["state"] == "confirmed"
    assert doc(db, rid)["adjudication_state"] is None
    assert json.loads(doc(db, rid)["meta_json"])["fate"]["note"] == "Caught by tail"


def test_second_restore_mid_rebuild_restarts_from_phase_zero(db, desk, cfg, tmp_path, monkeypatch):
    rid = new_ruling(desk)["id"]
    backup = desk.store.backup(tmp_path / "desk-backup.sqlite3")
    desk.record_fate(rid, "confirm", actor_kind="manager", note="First generation", now_ms=NOW + 1)
    with Desk.open(backup) as restored:
        restored.record_fate(rid, "overrule", actor_kind="manager", note="Restored generation", now_ms=NOW + 1)
        class Current:
            current = desk
            def __getattr__(self, key):
                return getattr(self.current, key)
        source = Current()
        replace, changed = l45.replace_document, []
        def switch_after_page(*a, **kw):
            result = replace(*a, **kw)
            if not changed:
                assert desk.store._read_tx is None
                source.current = restored
                changed.append(True)
            return result
        monkeypatch.setattr(l45, "replace_document", switch_after_page)
        result = ingest(db, cfg, source)
        assert result["mode"] == "rebuild" and result["chain_hash"] == restored.seq_witness(2)[2]
        assert json.loads(doc(db, rid)["meta_json"])["state"] == "overruled"
        assert doc(db, rid)["adjudication_state"] is None
        assert json.loads(doc(db, rid)["meta_json"])["fate"]["note"] == "Restored generation"
        assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 0


def test_interrupted_phase_three_keeps_flag_old_marker_and_atomic_prune(db, desk, cfg, monkeypatch):
    rid = new_ruling(desk)["id"]
    ingest(db, cfg, desk)
    old = watermark(db)
    put_doc(db, "ruling:DR-phantom", path="desk:DR-phantom")
    desk.update_report(rid, report_id="[ap:REPORT]", now_ms=NOW + 1)
    original = l45._desk_watermark
    def interrupted(*a, **kw):
        raise RuntimeError("Interrupted before Phase 3 commit")
    monkeypatch.setattr(l45, "_desk_watermark", interrupted)
    with pytest.raises(RuntimeError, match="Interrupted"):
        l45.ingest_rulings(SimpleNamespace(store=db, full=True, now_ms=NOW), cfg, desk=desk)
    assert watermark(db) == old and (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 1
    assert db.execute("SELECT 1 FROM docs WHERE key='ruling:DR-phantom'").fetchone()
    monkeypatch.setattr(l45, "_desk_watermark", original)
    assert ingest(db, cfg, desk)["mode"] == "rebuild"
    assert not db.execute("SELECT 1 FROM docs WHERE key='ruling:DR-phantom'").fetchone()
    assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 0


def test_incremental_page_documents_and_progress_commit_atomically(db, desk, cfg, monkeypatch):
    rid = new_ruling(desk)["id"]
    ingest(db, cfg, desk)
    before, old = doc(db, rid), watermark(db)
    desk.record_fate(rid, "confirm", actor_kind="manager", now_ms=NOW + 1)
    def interrupted(*a, **kw):
        raise RuntimeError("Interrupted page")
    monkeypatch.setattr(l45, "_desk_watermark", interrupted)
    with pytest.raises(RuntimeError, match="Interrupted page"):
        ingest(db, cfg, desk)
    assert doc(db, rid) == before and watermark(db) == old


def test_persistent_mid_rebuild_divergence_has_bounded_restart(db, desk, cfg, monkeypatch):
    new_ruling(desk)
    starts, check = [], l45._check_desk_prefix
    def diverge(*a, **kw):
        starts.append(True)
        raise l45._DeskGenerationChanged
    monkeypatch.setattr(l45, "_check_desk_prefix", diverge)
    with pytest.raises(RuntimeError, match="kept diverging"):
        ingest(db, cfg, desk)
    assert len(starts) == 3
    assert watermark(db) == (None, None, None)
    assert (store.get_watermark(db, "l5_desk") or {}).get("rebuild_in_progress") == 1
    monkeypatch.setattr(l45, "_check_desk_prefix", check)
    assert ingest(db, cfg, desk)["mode"] == "rebuild"


def test_equal_timestamp_keyset_pages_do_not_skip_or_duplicate_rulings(db, desk, cfg, monkeypatch):
    ids = {new_ruling(desk, n)["id"] for n in range(1, 206)}
    original, visits = l45.replace_document, []
    def count_visits(index, built):
        visits.append(built[0]["key"])
        return original(index, built)
    monkeypatch.setattr(l45, "replace_document", count_visits)
    result = ingest(db, cfg, desk)
    assert result["documents"] == 205 and result["seq"] == 205
    assert len(visits) == len(set(visits)) == 205
    assert {r[0] for r in db.execute("SELECT key FROM docs")} == {"ruling:" + rid for rid in ids}


def test_incremental_five_page_budget_commits_each_page_and_resumes(db, desk, cfg, monkeypatch):
    ingest(db, cfg, desk)
    ids = {new_ruling(desk, n)["id"] for n in range(1, 13)}
    monkeypatch.setattr(l45, "L5_PAGE_SIZE", 2)
    commits, commit = [], db.commit
    def track_commit():
        assert desk.store._read_tx is None
        commits.append(int((store.get_watermark(db, "l5_desk") or {}).get("cursor_int") or 0))
        commit()
    monkeypatch.setattr(db, "commit", track_commit)
    first = ingest(db, cfg, desk)
    assert first["documents"] == 10 and first["seq"] == 10
    assert commits == [2, 4, 6, 8, 10]
    assert ingest(db, cfg, desk)["seq"] == 12
    assert commits == [2, 4, 6, 8, 10, 12]
    assert {r[0] for r in db.execute("SELECT key FROM docs")} == {"ruling:" + rid for rid in ids}
    before = db.total_changes
    ingest(db, cfg, desk)
    assert db.total_changes == before


def test_status_reports_integer_sequence_in_json_and_text(db, cfg, monkeypatch, capsys):
    monkeypatch.setattr(oc_mem, "lazy", lambda *a: None)
    assert oc_mem.status_data(db, cfg)["l5_desk_seq"] is None
    store.set_watermark(db, "l5_desk", cursor_int=42)
    store.set_watermark(db, "l3_nexus", cursor_text="1234567890abcdef")
    db.commit()
    assert oc_mem.status_data(db, cfg)["l5_desk_seq"] == 42
    assert oc_mem.cmd_status(SimpleNamespace(store=db, json=True), cfg) == 0
    assert json.loads(capsys.readouterr().out)["l5_desk_seq"] == 42
    assert oc_mem.cmd_status(SimpleNamespace(store=db, json=False), cfg) == 0
    text = capsys.readouterr().out
    assert "L5 desk seq 42" in text and "nexus 12345678" in text


def test_cli_live_ingest_requests_scratch_trim_and_gate_maps_to_tempfail(db, desk, cfg, monkeypatch):
    new_ruling(desk)
    from memory import retention as module
    calls = []
    original = module.prune
    def prune(*a, **kw):
        calls.append(kw.get("trim_runs"))
        return original(*a, **kw)
    monkeypatch.setattr(module, "prune", prune)
    args = oc_mem.build_parser().parse_args(["ingest", "--levels", "5", "--no-embed"])
    args.store = db
    assert oc_mem.cmd_ingest(args, cfg) == 0
    assert calls == [True]
    assert json.loads(store.get_manifest(db)["last_ingest_json"])["prune"]["desk_runs"]["removed"] == 0
    def gated(*a, **kw):
        raise CutoverNotLive("The source was restored before scratch trimming")
    monkeypatch.setattr(module, "trim_desk_runs", gated)
    assert oc_mem.cmd_ingest(args, cfg) == 75
    assert json.loads(store.get_manifest(db)["last_ingest_json"])["cutover_not_live"] is True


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
            # A write during open would fail immediately while the other writer holds its lock.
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
    # Works with no writer alive, after the last writer checkpointed the WAL.
    with closing(store.open_reader(cfg)) as reader:
        assert reader.doc_text("h:reader-fixture")


def scratch_run(desk, cfg, name, *, state="finished", started=NOW - 60 * DAY_MS,
                finished=NOW - 31 * DAY_MS, body=None):
    desk.create_run(name, state=state, now_ms=started)
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_runs SET finished_at_ms=? WHERE run_id=?", (finished, name))
    folder = Path(cfg["state_dir"]) / "desk" / "runs" / name
    folder.mkdir(parents=True)
    if body is not None:
        (folder / "run.json").write_text(body, encoding="utf-8")
    return folder


def test_scratch_trim_terminal_state_gate_and_short_snapshot_batches(desk, cfg, monkeypatch):
    removed, retained = [], []
    for n, state in enumerate(sorted(retention.TERMINAL_DESK_RUN_STATES)):
        removed.append(scratch_run(desk, cfg, f"DK-old-{n}", state=state,
                                   body='{"receipts_synced": false}' if n == 0 else "{"))
    for state in ("starting", "running"):
        retained.append(scratch_run(desk, cfg, f"DK-{state}", state=state))
    retained.append(scratch_run(desk, cfg, "DK-recent", finished=NOW - DAY_MS))
    retained.append(scratch_run(desk, cfg, "DK-boundary", finished=NOW - 30 * DAY_MS))
    # Missing finish timestamp uses the start clock.
    removed.append(scratch_run(desk, cfg, "DK-start-clock", finished=None))
    root = Path(cfg["state_dir"]) / "desk" / "runs"
    for n in range(205):
        (root / f"DK-unknown-{n:03d}").mkdir()
    (root / "not-a-run").mkdir()
    rmtree, calls = retention.shutil.rmtree, []
    def outside_snapshot(path):
        assert desk.store._read_tx is None
        calls.append(path.name)
        rmtree(path)
    monkeypatch.setattr(retention.shutil, "rmtree", outside_snapshot)
    result = retention.trim_desk_runs(cfg, desk=desk, now_ms=NOW)
    assert result["removed"] == len(removed) == len(calls)
    assert result["kept_active"] == 2 and result["kept_recent"] == 2 and result["kept_unknown"] == 205
    assert all(not path.exists() for path in removed)
    assert all(path.is_dir() for path in retained)
    assert (root / "not-a-run").is_dir()
    desk.require_live()  # An injected handle is never closed.


@pytest.mark.parametrize("version,state", [(0, "pre_cutover"), (1, "importing"), (2, "live")])
def test_scratch_trim_fails_closed_before_scan(desk, cfg, monkeypatch, version, state):
    folder = scratch_run(desk, cfg, "DK-old")
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_counters SET value=?,text_value=? WHERE key='cutover_state'", (version, state))
    def no_scan(*a, **kw):
        pytest.fail("Pre-flip trimming must not scan scratch")
    monkeypatch.setattr(Path, "iterdir", no_scan)
    with pytest.raises(CutoverNotLive):
        retention.trim_desk_runs(cfg, now_ms=NOW)
    assert folder.exists()


def test_scratch_trim_configured_days_dry_run_empty_and_prune_wiring(db, desk, cfg):
    empty = retention.trim_desk_runs(cfg, now_ms=NOW)
    assert empty["removed"] == 0 and empty["keep_days"] == 30
    assert not (Path(cfg["state_dir"]) / "desk").exists()
    cfg = {**cfg, "desk_run_scratch_days": 5}
    folder = scratch_run(desk, cfg, "DK-ten-days", finished=NOW - 10 * DAY_MS)
    plain = retention.prune(db, cfg, now_ms=NOW)
    assert "desk_runs" not in plain and folder.exists()
    dry = retention.prune(db, cfg, now_ms=NOW, trim_runs=True, dry_run=True, desk=desk)
    assert dry["desk_runs"]["removed"] == 1 and dry["desk_runs"]["dry_run"] is True and folder.exists()
    keep = retention.trim_desk_runs(cfg, now_ms=NOW, keep_days=20)
    assert keep["removed"] == 0 and keep["keep_days"] == 20 and folder.exists()
    applied = retention.prune(db, cfg, now_ms=NOW, trim_runs=True)
    assert applied["desk_runs"]["removed"] == 1 and applied["desk_runs"]["keep_days"] == 5
    assert not folder.exists()
    assert "desk_runs" not in retention.prune(db, {}, trim_runs=True)
