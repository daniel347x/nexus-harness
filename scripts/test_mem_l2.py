from types import SimpleNamespace
import json

from memory import l2_sessions as l2, store


def node(id, name, parent=None, note="", created=1796200000, modified=1796200000, **extra):
    return {"id": id, "name": name, "parent_id": parent, "note": note,
            "createdAt": created, "modifiedAt": modified, **extra}


class FakeWF:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        assert family == "node" and verb in {"scry", "export"}
        handle = params.get("root_handle") or params.get("node_handle")
        root = next(row for row in self.rows if row["id"] == handle)
        if verb == "scry":
            assert params["depth"] == 1 and params["allow_anchor_dock"]
            return json.dumps({"success": True, "root": root,
                               "children": [row for row in self.rows if row["parent_id"] == handle]})
        keep = {handle}
        for row in self.rows:
            if row["parent_id"] in keep:
                keep.add(row["id"])
        return json.dumps({"success": True, "nodes": [row for row in self.rows if row["id"] in keep]})


def args(db, **kw):
    return SimpleNamespace(**{"store": db, "levels": [2], "since": None, "full": False,
                              "archives": False, "l6_dock": [], **kw})


def cfg():
    return {"manager_sessions_root": "sessions", "l6_docks": []}


def seed_l1(db, text="Just bring the whole thing live."):
    db.upsert_doc({"key": "h:fixture#turn", "level": 1, "author": "dan", "kind": "turn",
                   "session": "Manager-Session-351", "event_ts": 1796199000000},
                  [{"seq": 0, "text": text, "class": "said"}])
    db.commit()


def test_render_page_outline_completed_and_program_cut():
    rows = [node("page", "[ap:MPDSOD] Merge notes #topic", note="The root note."),
            node("child", "A child", "page", "Kept note.", completed=True),
            node("prog", "PROGRAM · not a Manager page #prog-root", "page", "Excluded."),
            node("secret", "Nested record", "prog", "Not level two."),
            node("after", "After the program", "page", "Kept afterwards.")]
    title, markdown, meta = l2.render_page(rows, "page")
    assert title == "Merge notes" and meta["ap"] == "MPDSOD" and meta["tags"] == ["#topic"]
    assert markdown.startswith("# Merge notes\n\nThe root note.")
    assert "## A child (completed)" in markdown and "Kept afterwards." in markdown
    assert "Excluded" not in markdown and "Not level two" not in markdown


def test_ingest_sub_session_quotes_stamps_and_incremental(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    seed_l1(db)
    rows = [node("sessions", "Manager sessions"),
            node("dock", "Manager-Session-351", "sessions"),
            node("page", "[ap:MPDSOD] Merge notes", "dock",
                 'He said “Just bring the whole thing live.”\n\n'
                 '"An invented quotation that never verifies."\n\n'
                 "[desk:DR-20261202-001] Not the Manager's words. [/desk:DR-20261202-001]"),
            node("program", "A program #prog-root", "dock"),
            node("sub", "Manager-Session-351-a", "dock"),
            node("sub-page", "[ap:SUBPAG] A sub-session page", "sub", "A retained sub-session note.")]
    wf = FakeWF(rows)
    first = l2.ingest(args(db), cfg(), wf=wf)
    assert first["documents"] == 2 and first["programs_skipped"] == 1
    doc = db.execute("SELECT * FROM docs WHERE key='wf:page'").fetchone()
    assert doc["level"] == 2 and doc["author"] == "manager"
    assert json.loads(doc["meta_json"])["quotes"] == {"spans": 2, "verified": 1}
    assert "Not the Manager" not in db.doc_text("wf:page")
    quoted = db.execute("SELECT * FROM edges WHERE rel='quotes'").fetchone()
    assert quoted["src"].startswith("wf:page¶") and quoted["dst"] == "h:fixture#turn¶0"
    assert quoted["how"] == "verified"
    assert db.execute("SELECT dst FROM edges WHERE rel='appears_in'").fetchone()[0] == "wf:page"
    sub = db.execute("SELECT kind,session FROM docs WHERE key='wf:sub-page'").fetchone()
    assert tuple(sub) == ("sub-session", "Manager-Session-351-a")
    calls, changes = len(wf.calls), db.total_changes
    second = l2.ingest(args(db), cfg(), wf=wf)
    assert second["documents"] == 0 and second["unchanged"] == 2
    assert [(verb, params) for _, verb, params in wf.calls[calls:]] == [
        ("export", {"node_handle": "sessions"})]
    assert db.total_changes == changes + 1  # Scan watermark only; no document writes.
    db.close()


def test_full_rechecks_after_level_one_arrives(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    rows = [node("sessions", "Manager sessions"), node("dock", "Manager-Session-351", "sessions"),
            node("page", "Quoted page", "dock", '"Just bring the whole thing live."')]
    wf = FakeWF(rows)
    l2.ingest(args(db), cfg(), wf=wf)
    assert db.execute("SELECT count(*) FROM edges WHERE rel='quotes'").fetchone()[0] == 0
    seed_l1(db)
    assert l2.ingest(args(db, full=True), cfg(), wf=wf)["documents"] == 1
    assert db.execute("SELECT count(*) FROM edges WHERE rel='quotes'").fetchone()[0] == 1
    db.close()


def test_level_six_fake_dock(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    wf = FakeWF([node("dock", "Dan's named Dock"), node("page", "A curated page", "dock", "Kept words.")])
    result = l2.ingest(args(db, levels=[6], l6_dock=["dock"]), cfg(), wf=wf)
    assert result["documents"] == 1
    doc = db.execute("SELECT level,author,kind FROM docs").fetchone()
    assert tuple(doc) == (6, "human-curated", "dock-page")
    assert db.chunk_by_ref("wf:page¶1")["class"] == "curated"
    assert db.chunk_by_ref("wf:page¶0")["retrievable"] == 0
    db.close()


def test_whole_long_quotation_is_checked_before_chunking(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    words = " ".join(f"word{i}" for i in range(300))
    seed_l1(db, words)
    built = l2.page_document(db, [node("page", "Long quotation", note=f'"{words}"')], "page",
                             session="Manager-Session-351")
    assert built[0]["meta_json"]["quotes"] == {"spans": 1, "verified": 1}
    assert len(built[1]) > 2 and built[2][0]["src"] == "wf:page¶1"
    db.close()


def test_cache_snapshot_is_complete_orders_priorities_and_tracks_descendant_changes(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    rows = [node("sessions", "Manager sessions"),
            node("dock", "Manager-Session-351", "sessions", completed=True),
            node("page", "A page", "dock", "The root note."),
            node("later", "Later child", "page", "Later.", priority=2),
            node("earlier", "Earlier child", "page", "Earlier.", priority=1)]
    wf = FakeWF(rows)
    assert l2.ingest(args(db), cfg(), wf=wf)["documents"] == 1
    text = db.doc_text("wf:page")
    assert text.index("Earlier.") < text.index("Later.")
    rows[-1]["modifiedAt"] += 20
    rows[-1]["note"] = "The descendant changed without its parent changing."
    assert l2.ingest(args(db), cfg(), wf=wf)["documents"] == 1
    assert "descendant changed" in db.doc_text("wf:page")
    rows[-1]["name"] = "Earlier child #prog-root"
    rows[-1]["modifiedAt"] += 20
    assert l2.ingest(args(db), cfg(), wf=wf)["documents"] == 1
    assert "descendant changed" not in db.doc_text("wf:page")
    rows[2]["name"] = "The page is now a program #prog-root"
    rows[2]["modifiedAt"] += 40
    assert l2.ingest(args(db), cfg(), wf=wf)["deleted"] == 1
    assert db.execute("SELECT count(*) FROM docs WHERE key='wf:page'").fetchone()[0] == 0
    db.close()


def test_archive_fixture_and_full_reverification(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    archive = tmp_path / "manager-sessions-001-099.json"
    rows = [node("old-dock", "Manager-Session-099"),
            node("old-page", "[ap:OLDPAG] An archived page", "old-dock",
                 '"Just bring the whole thing live."'),
            node("child", "A completed child", "old-page", "Archived child text.", completed=True)]
    archive.write_text(json.dumps({"archive": {"name": "A fake archive"}, "nodes": rows}))
    wf = FakeWF([node("sessions", "Manager sessions")])
    first = l2.ingest(args(db, archives=True), cfg(), wf=wf, archive_paths=[archive])
    assert first["documents"] == 1 and first["archive_files"] == 1
    doc = db.execute("SELECT * FROM docs").fetchone()
    assert doc["session"] == "Manager-Session-099"
    assert json.loads(doc["meta_json"])["archive"] == str(archive)
    assert "Archived child text." in db.doc_text("wf:old-page")
    assert "(completed)" in db.chunk_by_ref("wf:old-page¶2")["heading"]
    second = l2.ingest(args(db, archives=True), cfg(), wf=wf, archive_paths=[archive])
    assert second["documents"] == 0 and second["archive_files_unchanged"] == 1
    seed_l1(db)
    third = l2.ingest(args(db, archives=True, full=True), cfg(), wf=wf, archive_paths=[archive])
    assert third["documents"] == 1
    assert db.execute("SELECT count(*) FROM edges WHERE rel='quotes'").fetchone()[0] == 1
    db.close()


def test_stamp_in_title_is_not_copied_to_keyword_index(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    row = node("page", "A page [desk:DR-20261202-001] forbidden stamp words [/desk:DR-20261202-001]",
               note="The page's own retained words.")
    l2.write_doc(db, l2.page_document(db, [row], "page", session="Manager-Session-351"))
    assert "forbidden" not in db.execute("SELECT title FROM docs").fetchone()[0]
    assert db.execute("SELECT count(*) FROM fts_l2 WHERE fts_l2 MATCH 'forbidden'").fetchone()[0] == 0
    db.close()
