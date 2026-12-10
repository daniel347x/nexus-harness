"""M1 Leg 2: per-level retention windows, whole-doc pruning, vectors/ cache sync,
L2 program-cut exclusion, explicit misfiled-L2 cleanup, and LUT q4 scoring parity."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import oc_mem
from memory import (
    app_notes,
    codec,
    compact,
    config,
    edges,
    embed,
    l1_history,
    l2_sessions,
    l3_history,
    l3_nexus,
    l45_files,
    manager_turns,
    search,
    store,
    vectors,
)
from test_mem_l2 import FakeWF, node, seed_l1
from test_mem_l3 import commit, fixture_repo, header, issue_ruling, live_desk

DAY_MS = 86_400_000
NOW = 1796641200000  # 2026-12-07 11:00:00Z
WINDOWS = {"1": None, "2": 730, "3": 180, "4": None, "5": 730, "6": None}


def cfg_for(root: Path, **extra) -> dict:
    base = {
        "index_path": str(root / "index.sqlite3"),
        "cache_dir": str(root / "cache"),
        "state_dir": str(root / "state"),
        "nexus_data": str(root / "absent"),
        "retention_days": dict(WINDOWS),
        "embed": {"space": embed.SPACE, "provider": "openrouter"},
        "manager_sessions_root": "sessions",
        "stream_roots": {},
        "l6_docks": [],
    }
    base.update(extra)
    return base


def put_doc(db, key: str, *, level: int, age_days: float, modified_age_days: float | None = None,
            text: str = "No shadow. Just bring it live.", title: str = "Document title",
            meta: dict | None = None, with_vector: bool = True, vector_axis: int = 0,
            extra_edges=()):
    event_ts = NOW - int(age_days * DAY_MS)
    modified_ts = (NOW - int(modified_age_days * DAY_MS)) if modified_age_days is not None else event_ts
    author = {1: "dan", 2: "manager", 3: "program-agent", 4: "claim-writer",
              5: "desk", 6: "human-curated"}[level]
    kind = {1: "turn", 2: "anchor-point", 3: "result", 4: "claim", 5: "ruling", 6: "dock-page"}[level]
    cls = {1: "said", 2: "manager", 3: "program", 4: "claim", 5: "ruling", 6: "curated"}[level]
    doc = {
        "key": key, "level": level, "author": author, "kind": kind,
        "title": title, "event_ts": event_ts, "modified_ts": modified_ts,
        "meta_json": meta or {},
    }
    chunks = [
        {"seq": 0, "text": "Context header", "class": "context", "retrievable": 0},
        {"seq": 1, "text": text, "heading": "Heading", "class": cls, "retrievable": 1},
    ]
    edge_list = [
        {"src": f"{key}¶1", "rel": "mentions", "dst": "program:[ap:TEST01]",
         "src_level": level, "how": "mechanical", "ts": event_ts},
        *extra_edges,
    ]
    db.upsert_doc(doc, chunks, edge_list)
    hit = db.chunk_by_ref(f"{key}¶1")
    db.execute(
        "INSERT OR REPLACE INTO embedding_docs(doc_key,space,embedded_ts,observed_sha) VALUES(?,?,?,?)",
        (key, embed.SPACE, event_ts, hit["page_sha"]),
    )
    if with_vector:
        vec = np.zeros(embed.DIMENSIONS, dtype=np.float32)
        vec[vector_axis % embed.DIMENSIONS] = 1.0
        db.execute(
            "INSERT OR REPLACE INTO vec(chunk_id,space,model,v,page_sha) VALUES(?,?,?,?,?)",
            (hit["chunk_id"], embed.SPACE, embed.MODEL, codec.for_index(db, vec), hit["page_sha"]),
        )
    db.commit()
    return hit


def test_committed_config_defines_target_retention_windows():
    loaded = config.load(user_path=Path("/nonexistent/memory.json"))
    assert loaded["retention_days"] == {"1": None, "2": 730, "3": 180, "4": None, "5": 730, "6": None}


def test_window_policy_clock_and_level_one_invariance():
    from memory import retention

    assert retention.windows(None) == {1: None, 2: 730, 3: 180, 4: None, 5: 730, 6: None}
    # Level 1 is never windowed even if a config overlay attempts to set it.
    override = {"retention_days": {"1": 7, "2": 365, "3": 90, "5": 180}}
    assert retention.windows(override) == {1: None, 2: 365, 3: 90, 4: None, 5: 180, 6: None}
    assert not retention.is_expired(1, NOW - 5000 * DAY_MS, NOW - 5000 * DAY_MS, NOW, override)
    # Clock uses modified_ts when present and non-zero, falling back to event_ts.
    assert not retention.is_expired(3, NOW - 250 * DAY_MS, NOW - 10 * DAY_MS, NOW)
    assert retention.is_expired(3, NOW - 10 * DAY_MS, NOW - 181 * DAY_MS, NOW)
    assert retention.is_expired(3, NOW - 181 * DAY_MS, None, NOW)
    assert not retention.is_expired(3, NOW - 180 * DAY_MS, None, NOW)  # exact boundary kept
    # Undated (ts == 0) is never treated as 1970.
    assert not retention.is_expired(3, 0, 0, NOW)
    assert not retention.is_expired(3, 0, None, NOW)


def test_whole_doc_prune_clears_all_tables_reclaims_space_and_updates_vectors_cache(tmp_path):
    from memory import retention

    cfg = cfg_for(tmp_path)
    db = store.open_index(cfg=cfg)
    # Seed fresh and aged-out docs across all 6 levels, including L5 declared edges and copy_of.
    l1_old = put_doc(db, "h:old#l1", level=1, age_days=1200, text="Ancient Dan words stay forever.", vector_axis=1)
    l2_old = put_doc(db, "wf:old-l2", level=2, age_days=800, text="Aged L2 page " + ("alpha " * 8000), vector_axis=2)
    l2_new = put_doc(db, "wf:new-l2", level=2, age_days=30, text="Fresh L2 page.", vector_axis=3)
    l3_old = put_doc(db, "nx:old-l3", level=3, age_days=200, text="Aged L3 record " + ("beta " * 8000), vector_axis=4)
    l3_mod = put_doc(db, "nx:mod-l3", level=3, age_days=250, modified_age_days=15,
                     text="Old birth, recently modified L3 record.", vector_axis=5)
    l4_old = put_doc(db, "claim:old-l4", level=4, age_days=1200, text="Ancient claim stays.", vector_axis=6)
    l5_old = put_doc(db, "ruling:old-l5", level=5, age_days=800, text="Aged Desk ruling.", vector_axis=7,
                     extra_edges=[
                         {"src": "ruling:old-l5", "rel": "owns", "dst": "ruling:old-l5¶1",
                          "src_level": 5, "dst_level": 5, "how": "declared"},
                         {"src": "ruling:old-l5", "rel": "rests_on", "dst": l1_old["ref"],
                          "src_level": 5, "dst_level": 1, "how": "declared"},
                     ])
    l5_new = put_doc(db, "ruling:new-l5", level=5, age_days=60, text="Fresh Desk ruling.", vector_axis=8)
    l6_old = put_doc(db, "wf:old-l6", level=6, age_days=1200, text="Ancient curated Dock page stays.", vector_axis=9)
    # Build vectors/ matrices BEFORE pruning so we prove aged-out rows leave vectors/ too.
    vectors.maintain(db, cfg, rebuild=True)
    for lvl, expected in ((1, 1), (2, 2), (3, 2), (4, 1), (5, 2), (6, 1)):
        _, ids = vectors.level_matrix(db, lvl, cfg)
        assert len(ids) == expected

    db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    before_pages = db.execute("PRAGMA page_count").fetchone()[0]
    result = retention.prune(db, cfg, now_ms=NOW)
    assert result["documents"] == 3
    assert result["by_level"]["2"]["documents"] == 1
    assert result["by_level"]["3"]["documents"] == 1
    assert result["by_level"]["5"]["documents"] == 1
    assert set(result["vectors_refreshed"]) == {2, 3, 5}

    # Verify zero rows remain in docs, chunks, vec, fts, edges, embedding_docs for aged-out keys.
    kept_keys = {r[0] for r in db.execute("SELECT key FROM docs")}
    assert kept_keys == {"h:old#l1", "wf:new-l2", "nx:mod-l3", "claim:old-l4", "ruling:new-l5", "wf:old-l6"}
    for aged_key in ("wf:old-l2", "nx:old-l3", "ruling:old-l5"):
        assert db.execute("SELECT count(*) FROM embedding_docs WHERE doc_key=?", (aged_key,)).fetchone()[0] == 0
        assert db.execute(
            "SELECT count(*) FROM edges WHERE src=? OR substr(src,1,?)=? OR dst=? OR substr(dst,1,?)=?",
            (aged_key, len(aged_key) + 1, aged_key + "¶", aged_key, len(aged_key) + 1, aged_key + "¶"),
        ).fetchone()[0] == 0
    assert not db.execute("SELECT rowid FROM fts_l2 WHERE fts_l2 MATCH 'alpha'").fetchall()
    assert not db.execute("SELECT rowid FROM fts_l3 WHERE fts_l3 MATCH 'beta'").fetchall()
    assert not db.execute("SELECT rowid FROM fts_l5 WHERE fts_l5 MATCH 'aged'").fetchall()
    # Incremental reclaim shrank page_count.
    assert db.execute("PRAGMA page_count").fetchone()[0] < before_pages

    # Verify vectors/ NumPy search cache no longer contains any aged-out chunk_id!
    for lvl, kept_ids in (
        (1, {l1_old["chunk_id"]}),
        (2, {l2_new["chunk_id"]}),
        (3, {l3_mod["chunk_id"]}),
        (4, {l4_old["chunk_id"]}),
        (5, {l5_new["chunk_id"]}),
        (6, {l6_old["chunk_id"]}),
    ):
        matrix, ids = vectors.level_matrix(db, lvl, cfg)
        assert set(int(x) for x in ids) == kept_ids
        assert len(matrix) == len(kept_ids)
    # Pruned chunk IDs are definitely gone from vectors/ files on disk.
    _, ids2 = vectors.level_matrix(db, 2, cfg)
    _, ids3 = vectors.level_matrix(db, 3, cfg)
    _, ids5 = vectors.level_matrix(db, 5, cfg)
    assert l2_old["chunk_id"] not in set(int(x) for x in ids2)
    assert l3_old["chunk_id"] not in set(int(x) for x in ids3)
    assert l5_old["chunk_id"] not in set(int(x) for x in ids5)
    db.close()


def test_ingest_admission_skips_expired_and_readmits_on_newer_change(tmp_path):
    cfg = cfg_for(tmp_path)
    db = store.open_index(cfg=cfg)
    old_s = (NOW - 800 * DAY_MS) // 1000
    recent_s = (NOW - 10 * DAY_MS) // 1000

    # L2: old page skipped; newer modification re-admits; L6 never expires.
    rows = [
        node("sessions", "Manager sessions", created=old_s, modified=recent_s),
        node("dock", "Manager-Session-351", "sessions", created=old_s, modified=recent_s),
        node("old-l2", "Old L2 page", "dock", "Too old.", created=old_s, modified=old_s),
        node("new-l2", "Fresh L2 page", "dock", "In window.", created=old_s, modified=recent_s),
    ]
    res = l2_sessions.ingest(
        SimpleNamespace(store=db, levels=[2], since=None, full=True, archives=False, l6_dock=[], now_ms=NOW),
        cfg, wf=FakeWF(rows),
    )
    assert res["documents"] == 1
    assert {r[0] for r in db.execute("SELECT key FROM docs WHERE level=2")} == {"wf:new-l2"}
    # Now old-l2 receives a fresh edit -> re-admitted!
    rows[2]["modifiedAt"] = recent_s
    res2 = l2_sessions.ingest(
        SimpleNamespace(store=db, levels=[2], since=None, full=True, archives=False, l6_dock=[], now_ms=NOW),
        cfg, wf=FakeWF(rows),
    )
    assert res2["documents"] == 1
    assert {r[0] for r in db.execute("SELECT key FROM docs WHERE level=2")} == {"wf:new-l2", "wf:old-l2"}

    # L3 History: old assistant turn skipped, fresh assistant turn admitted.
    conv = manager_turns.Conversation("claude:cc-win", "cc-win", "Manager-Session-351", NOW, archived_at=NOW)
    reduced = [
        {"seq": 0, "id": "old-reply", "role": "assistant", "ts": NOW - 200 * DAY_MS, "text": "Old reply."},
        {"seq": 1, "id": "new-reply", "role": "assistant", "ts": NOW - 5 * DAY_MS, "text": "Fresh reply."},
    ]
    l3_history.ingest(SimpleNamespace(store=db, full=False, now_ms=NOW), cfg,
                      conversations=[conv], read=lambda c: reduced)
    assert {r[0] for r in db.execute("SELECT key FROM docs WHERE kind='assistant-turn'")} == {
        "h:claude:cc-win#new-reply"
    }

    # L1 + L3 Reply companion: L1 turn always kept even at 500d, aged L3 companion skipped.
    reply_text = (
        "**↩ REPLY TO AN EARLIER MESSAGE.**\nTurn id: `msg-prev`\nSummary: Agent summary.\n\n"
        "**User says:** My own words from long ago."
    )
    session = {
        "key": "claude:cc-old", "id": "cc-old", "chosen_name": "Manager-Session-100",
        "created_at": NOW - 500 * DAY_MS, "archived_at": NOW - 500 * DAY_MS,
        "turns": [{"seq": 0, "id": "u1", "role": "user", "ts": NOW - 500 * DAY_MS, "text": reply_text}],
    }
    l1_history.ingest(SimpleNamespace(store=db, full=True, now_ms=NOW), cfg, sessions=[session], agy=False)
    assert db.execute("SELECT count(*) FROM docs WHERE key='h:claude:cc-old#u1' AND level=1").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM docs WHERE kind='reply-context'").fetchone()[0] == 0

    # L3 Git + L5 Desk rulings: an old Git file / Desk ruling is skipped past its window.
    repo = fixture_repo(tmp_path)
    desk = live_desk(tmp_path)
    issue_ruling(desk, now_ms=NOW)
    repo_cfg = {**cfg, "nexus_data": str(repo.path), "engine_store_path": str(desk.store.path)}
    future_now = NOW + 800 * DAY_MS
    skipped = l45_files.ingest_rulings(
        SimpleNamespace(store=db, full=True, now_ms=future_now), repo_cfg, desk=desk)
    assert skipped["documents"] == 0
    assert db.execute("SELECT count(*) FROM docs WHERE level=5").fetchone()[0] == 0
    # L3 Git with future_now past 180d skips aged files.
    prog_path = "programs/2026/12/01--ROOTAP--old/PROGRAM.md"
    commit(repo, {prog_path: header() + "# [ap:ROOTAP] PROGRAM · Old #prog-root\n\nBody."})
    l3_nexus.ingest(SimpleNamespace(store=db, full=True, now_ms=future_now), repo_cfg, wf=FakeWF([]))
    assert db.execute("SELECT count(*) FROM docs WHERE path=?", (prog_path,)).fetchone()[0] == 0
    db.close()
    desk.close()


def test_app_notes_keeps_l1_and_undated_summary_but_skips_expired_dated_l3_summary(tmp_path):
    cfg = cfg_for(tmp_path)
    db = store.open_index(cfg=cfg)
    old_sec = (NOW - 200 * DAY_MS) // 1000
    old_note = app_notes.Note("item:old", "Dan says hi.\nSummary text.", {"noted": old_sec}, "index.json", None)
    undated = app_notes.Note("item:undated", "Undated summary.", {}, "index.json", None)
    def fake_classify(items, cfg=None):
        parts = {}
        for item in items:
            if item["id"] == "item:old":
                parts[item["id"]] = {
                    "method": "model", "flagged": False,
                    "spans": [
                        {"kind": "dan", "start": 0, "end": 13, "text": "Dan says hi.\n"},
                        {"kind": "summary", "start": 13, "end": len(item["text"]), "text": "Summary text."},
                    ],
                }
            else:
                parts[item["id"]] = {
                    "method": "model", "flagged": False,
                    "spans": [{"kind": "summary", "start": 0, "end": len(item["text"]), "text": item["text"]}],
                }
        return parts, {"ok": True}
    from memory import note_verification
    def fake_verify(requests, cfg=None):
        out = {}
        for req in requests:
            spans = [
                {**s, "typed_kind": s["kind"],
                 **({"authorship": {"decision": "confirmed"}} if s["kind"] == "dan" else {})}
                for s in req["partition"]["spans"]
            ]
            out[req["id"]] = {
                **req["partition"],
                "spans": spans,
                "verification": {
                    "version": note_verification.VERSION,
                    "sha": store.digest(req["text"]),
                    "failure": None,
                },
            }
        return out, {"ok": True}
    app_notes.ingest(
        SimpleNamespace(store=db, full=True, now_ms=NOW), cfg,
        notes=[old_note, undated], classifier=fake_classify, verifier=fake_verify,
    )
    # L1 note kept even at 200d; dated aged-out L3 summary skipped; undated L3 summary kept.
    assert db.execute("SELECT count(*) FROM docs WHERE key='app-note:item:old#dan'").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM docs WHERE key='app-note:item:old#summary'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM docs WHERE key='app-note:item:undated#summary'").fetchone()[0] == 1
    db.close()


def test_compact_copy_applies_windows_and_preserves_l1_l4_l6_and_fixed_searches(tmp_path):
    cfg = cfg_for(tmp_path)
    src = tmp_path / "src.sqlite3"
    dst = tmp_path / "dst.sqlite3"
    db = store.open_index(src, cfg=cfg)
    put_doc(db, "h:l1#old", level=1, age_days=1000, text="No shadow. Just bring it live.", vector_axis=1)
    put_doc(db, "wf:l2-old", level=2, age_days=800, text="Expired L2 page.", vector_axis=2)
    put_doc(db, "wf:l2-new", level=2, age_days=10, text="Current L2 page.", vector_axis=3)
    put_doc(db, "nx:l3-old", level=3, age_days=200, text="Expired L3 record.", vector_axis=4)
    put_doc(db, "nx:l3-new", level=3, age_days=10, text="Current L3 record.", vector_axis=5)
    put_doc(db, "claim:l4-old", level=4, age_days=1000, text="Permanent L4 claim.", vector_axis=6)
    put_doc(db, "ruling:l5-old", level=5, age_days=800, text="Expired L5 ruling.", vector_axis=7)
    put_doc(db, "wf:l6-old", level=6, age_days=1000, text="Permanent L6 dock.", vector_axis=8)
    db.close()

    result = compact.build_copy(src, dst, cfg, now_ms=NOW)
    assert result["quick_check"] == ["ok"]
    assert result["pruned"]["documents"] == 3
    assert result["window"]["3"] == 180 and result["window"]["1"] is None
    with store.open_index(dst, cfg=cfg) as out:
        keys = {r[0] for r in out.execute("SELECT key FROM docs")}
        assert keys == {"h:l1#old", "wf:l2-new", "nx:l3-new", "claim:l4-old", "wf:l6-old"}
        assert out.execute("SELECT count(*) FROM vec").fetchone()[0] == 5
        assert not out.execute("SELECT rowid FROM fts_l3 WHERE fts_l3 MATCH 'expired'").fetchall()


def test_l2_admission_skips_program_cut_docks_without_deleting_genuine_notes(tmp_path):
    cfg = cfg_for(tmp_path)
    db = store.open_index(cfg=cfg)
    recent_s = (NOW - 5 * DAY_MS) // 1000
    rows = [
        node("sessions", "Manager sessions", created=recent_s, modified=recent_s),
        node("dock", "Manager-Session-210", "sessions", created=recent_s, modified=recent_s),
        node("cut-tagged", "[ap:DU9YA5] 🧱 MCI · single server · earlier record, cut at -136 "
             "#wfy-ns--local #sift-sessions--suppress", "dock", "Huge program cut.",
             created=recent_s, modified=recent_s),
        node("cut-title", "[ap:CUT999] Some program · earlier record, cut at -004", "dock",
             "Untagged program cut.", created=recent_s, modified=recent_s),
        node("boom-note", "[ap:128GOP] 🔎 Boom find · Unified archiving · earlier record", "dock",
             "Genuine Manager Boom note.", created=recent_s, modified=recent_s),
        node("genuine", "[ap:GOOD01] Regular Manager Anchor Point", "dock",
             "Genuine Manager text.", created=recent_s, modified=recent_s),
    ]
    res = l2_sessions.ingest(
        SimpleNamespace(store=db, levels=[2], since=None, full=True, archives=False, l6_dock=[], now_ms=NOW),
        cfg, wf=FakeWF(rows),
    )
    assert res["documents"] == 2
    assert res["programs_skipped"] == 2
    assert {r[0] for r in db.execute("SELECT key FROM docs WHERE level=2")} == {"wf:boom-note", "wf:genuine"}
    db.close()


def test_explicit_prune_misfiled_l2_copy_and_dry_run_never_touch_live(tmp_path, monkeypatch, capsys):
    cfg = cfg_for(tmp_path)
    copy_path = tmp_path / "copy.sqlite3"
    copy_cache = tmp_path / "copy-cache"
    copy_cfg = {**cfg, "index_path": str(copy_path), "cache_dir": str(copy_cache)}
    db = store.open_index(copy_path, cfg=copy_cfg)
    put_doc(db, "h:l1#stay", level=1, age_days=5, text="No shadow. Just bring it live.", vector_axis=1)
    cut_hit = put_doc(
        db, "wf:cut-dock", level=2, age_days=30,
        title="🧱 MCI · single server · earlier record, cut at -136",
        text="Program cut body " + ("gamma " * 6000),
        meta={
            "original_name": "[ap:DU9YA5] 🧱 MCI · single server · earlier record, cut at -136 #sift-sessions--suppress",
            "tags": ["#wfy-ns--local", "#sift-sessions--suppress"],
        },
        vector_axis=2,
    )
    keep_hit = put_doc(
        db, "wf:boom-note", level=2, age_days=30,
        title="🔎 Boom find · Unified archiving · earlier record",
        text="Genuine Manager note.",
        meta={"original_name": "[ap:128GOP] 🔎 Boom find · Unified archiving · earlier record", "tags": []},
        vector_axis=3,
    )
    vectors.maintain(db, copy_cfg, rebuild=True)
    db.close()

    monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)
    before_sha = hashlib.sha256(copy_path.read_bytes()).hexdigest()

    # Dry run changes nothing and does not create live index.
    assert oc_mem.main([
        "prune-misfiled-l2", "--copy", str(copy_path), "--cache-dir", str(copy_cache), "--dry-run", "--json"
    ]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["dry_run"] is True and dry["matched_documents"] == 1
    assert dry["removed"][0]["key"] == "wf:cut-dock"
    assert hashlib.sha256(copy_path.read_bytes()).hexdigest() == before_sha
    assert not Path(cfg["index_path"]).exists()

    # Apply on copy removes only wf:cut-dock, rebuilds L2 vectors/ cache, passes quick_check + L1 searches.
    assert oc_mem.main([
        "prune-misfiled-l2", "--copy", str(copy_path), "--cache-dir", str(copy_cache), "--json"
    ]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["dry_run"] is False and applied["deleted_documents"] == 1
    assert applied["quick_check"] == ["ok"]
    assert all(r["before"] == r["after"] for r in applied["level_1_searches"])
    assert not Path(cfg["index_path"]).exists()

    with store.open_index(copy_path, cfg=copy_cfg) as check:
        assert {r[0] for r in check.execute("SELECT key FROM docs WHERE level=2")} == {"wf:boom-note"}
        assert not check.execute("SELECT rowid FROM fts_l2 WHERE fts_l2 MATCH 'gamma'").fetchall()
        _, ids = vectors.level_matrix(check, 2, copy_cfg)
        assert [int(x) for x in ids] == [keep_hit["chunk_id"]]
        assert cut_hit["chunk_id"] not in set(int(x) for x in ids)


def test_cmd_ingest_runs_prune_and_status_reports_retention_days(tmp_path, monkeypatch, capsys):
    cfg = cfg_for(tmp_path)
    db = store.open_index(cfg=cfg)
    put_doc(db, "h:l1#keep", level=1, age_days=1000, text="Kept L1 words.")
    put_doc(db, "nx:l3#old", level=3, age_days=200, text="Aged L3 record.")
    monkeypatch.setattr(l1_history, "ingest", lambda args, cfg: {"kept": 0})
    monkeypatch.setattr(oc_mem, "lazy", lambda module, name: (lambda a, c: {"documents": 0}))
    args = SimpleNamespace(store=db, levels=[1, 3], l6_dock=[], no_embed=True, full=False)
    assert oc_mem.cmd_ingest(args, cfg) == 0
    assert db.execute("SELECT count(*) FROM docs WHERE key='nx:l3#old'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM docs WHERE key='h:l1#keep'").fetchone()[0] == 1
    status = oc_mem.status_data(db, cfg)
    assert status["retention_days"] == WINDOWS
    db.close()


@pytest.mark.parametrize("dimensions", [1024, 2048, 33])
def test_score_packed_lut_parity_against_decode_rows_and_top_k(dimensions):
    rng = np.random.default_rng(20261207 + dimensions)
    n_rows = 500
    raw = rng.normal(size=(n_rows, dimensions)).astype(np.float32)
    raw /= np.linalg.norm(raw, axis=1, keepdims=True)
    # Include sparse unit vectors too.
    raw[0] = 0.0
    raw[0, 5] = 1.0
    raw[1] = 0.0
    raw[1, 11] = -1.0
    packed = np.stack([np.frombuffer(codec.encode(v), dtype=np.uint8) for v in raw])
    # Also include an all-zero row to verify zero-norm handling.
    zero_row = np.zeros((1, packed.shape[1]), dtype=np.uint8)
    packed = np.vstack([packed, zero_row])

    queries = rng.normal(size=(3, dimensions)).astype(np.float32)
    queries /= np.linalg.norm(queries, axis=1, keepdims=True)
    queries[2] = raw[0]  # exact sparse match

    decoded = codec.decode_rows(packed, dimensions)
    expected = (decoded @ queries.T).T  # (3, n_rows + 1)
    actual = codec.score_packed(packed, queries, dimensions, block=64, workers=2)

    assert actual.shape == expected.shape and actual.dtype == np.float32
    max_diff = float(np.max(np.abs(actual - expected)))
    assert max_diff < 1e-5
    assert np.all(actual[:, -1] == 0.0)
    for qi in range(len(queries)):
        exp_top = np.argsort(-expected[qi], kind="stable")[:50]
        act_top = np.argsort(-actual[qi], kind="stable")[:50]
        assert np.array_equal(act_top, exp_top)
    # Empty matrix returns empty scores cleanly.
    empty = np.empty((0, codec.byte_width(dimensions)), dtype=np.uint8)
    assert codec.score_packed(empty, queries, dimensions).shape == (3, 0)
