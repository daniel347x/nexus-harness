from types import SimpleNamespace
import asyncio
import json

import pytest

from memory import l2_sessions as l2, store
from oc_export import ExportFailed


def node(id, name, parent=None, note="", created=1796200000, modified=1796200000, **extra):
    return {"id": id, "name": name, "parent_id": parent, "note": note,
            "createdAt": created, "modifiedAt": modified, **extra}


class FakeWF:
    """Mock the exact candidate seam, not a running daemon or a subtree preview."""

    def __init__(self, rows, aliases=None):
        self.rows, self.calls, self.replies = rows, [], []
        self.aliases = aliases or {}

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        assert family == "node" and verb in {"children", "export"}
        handle = params.get("root_handle") or params.get("node_handle")
        handle = self.aliases.get(handle, handle)
        root = next(row for row in self.rows if row["id"] == handle)
        if verb == "children":
            assert set(params) == {"root_handle"}
            children = []
            for row in self.rows:
                if row["parent_id"] != handle:
                    continue
                children.append({
                    "id": row["id"], "name": row["name"],
                    "completed": bool(row.get("completed") or row.get("completedAt") is not None),
                    "completedAt": row.get("completedAt"), "createdAt": row.get("createdAt"),
                    **{key: row[key] for key in ("modifiedAt", "priority") if key in row}})
            data = {"success": True, "cache_backed": True,
                    "root": {"id": root["id"], "name": root["name"]},
                    "child_count": len(children), "children": children}
        else:
            assert set(params) == {"node_handle"}
            assert handle != "sessions", "Full-root export is not an L2 discovery seam."
            keep = {handle}
            for row in self.rows:
                if row["parent_id"] in keep:
                    keep.add(row["id"])
            data = {"success": True, "nodes": [row for row in self.rows if row["id"] in keep]}
        text = json.dumps(data, ensure_ascii=False)
        self.replies.append(text)
        return text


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
        ("children", {"root_handle": "sessions"}),
        ("export", {"node_handle": "dock"})]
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
    assert wf.calls == [("node", "export", {"node_handle": "dock"})]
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


@pytest.mark.parametrize(("since", "full", "selected"), [
    (None, False, ["dock-402", "dock-403", "dock-404"]),
    ("2026-12-10T00:00:00Z", False, ["dock-099", "dock-402", "dock-403"]),
    ("2026-12-12T00:00:00Z", False, []),
    ("2d", False, ["dock-099", "dock-403"]),
    (None, True, ["dock-099", "dock-401", "dock-402", "dock-403", "dock-404"]),
    ("2026-12-12T00:00:00Z", True,
     ["dock-099", "dock-401", "dock-402", "dock-403", "dock-404"]),
])
def test_direct_children_preserve_completed_default_since_and_full_selection(
        tmp_path, since, full, selected):
    db = store.open_index(tmp_path / "index.sqlite3")
    rows = [node("sessions", "Manager sessions"),
            node("other", "Not a session", "sessions")]
    for number, created in [
            ("099", "2026-12-11T00:00:00Z"),
            ("401", "2026-12-09T00:00:00Z"),
            ("402", "2026-12-10T00:00:00Z"),
            ("403", "2026-12-11T00:00:00Z"),
            ("404", None)]:
        created_at = l2.timestamp(created) // 1000 if created else None
        rows.extend([
            node(f"dock-{number}", f"<b>Manager-Session-{number}</b> #session", "sessions",
                 created=created_at, completed=number in {"402", "404"}),
            node(f"page-{number}", "A retained page", f"dock-{number}", "Retained words.")])
    # A nested newer name must not change the direct-child newest-session selector.
    rows.append(node("nested", "Manager-Session-999", "other"))
    wf = FakeWF(rows, {"[ap:CORE]": "sessions"})
    result = l2.ingest(args(db, since=since, full=full,
                            now_ms=l2.timestamp("2026-12-12T12:00:00Z")),
                       {**cfg(), "manager_sessions_root": "[ap:CORE]"}, wf=wf)
    assert wf.calls == [("node", "children", {"root_handle": "[ap:CORE]"})] + [
        ("node", "export", {"node_handle": ident}) for ident in selected]
    assert result["documents"] == len(selected)
    assert {row["key"] for row in db.execute("SELECT key FROM docs")} == {
        "wf:page-" + ident.removeprefix("dock-") for ident in selected}
    assert db.execute("PRAGMA user_version").fetchone()[0] == 3
    metadata = json.loads(wf.replies[0])
    completed = next(row for row in metadata["children"] if row["id"] == "dock-402")
    assert completed["completed"] is True and completed["completedAt"] is None
    assert completed["createdAt"] == l2.timestamp("2026-12-10T00:00:00Z") // 1000
    db.close()


def test_discovery_payload_does_not_grow_with_unselected_descendant_bodies(tmp_path):
    rows = [node("sessions", "Manager sessions", note="Root body must not be read." * 1000),
            node("old", "Manager-Session-099", "sessions"),
            node("archives", "ARCHIVES", "sessions"),
            node("recent", "Manager-Session-403", "sessions", completed=True, completedAt=0),
            node("page", "Current page", "recent", "Small selected body.")]
    small = FakeWF(rows.copy())
    large_rows = rows.copy()
    for index in range(256):
        large_rows.append(node(f"deep-{index}", "Never selected",
                               "old" if index == 0 else f"deep-{index - 1}",
                               "Unselected descendant body. " * 1024))
    large = FakeWF(large_rows)
    for name, wf in [("small", small), ("large", large)]:
        db = store.open_index(tmp_path / f"{name}.sqlite3")
        result = l2.ingest(args(db), cfg(), wf=wf)
        assert result["documents"] == 1 and result["source_bytes"] < 2000
        assert wf.calls == [("node", "children", {"root_handle": "sessions"}),
                            ("node", "export", {"node_handle": "recent"})]
        assert db.doc_text("wf:page").endswith("Small selected body.")
        db.close()
    assert small.replies[0] == large.replies[0]
    metadata = json.loads(large.replies[0])
    assert set(metadata) == {"success", "cache_backed", "root", "child_count", "children"}
    assert set(metadata["root"]) == {"id", "name"}
    assert metadata["child_count"] == 3
    assert metadata["children"][-1]["completed"] is True
    assert metadata["children"][-1]["completedAt"] == 0
    assert all(set(row) <= {"id", "name", "completed", "completedAt", "createdAt",
                            "modifiedAt", "priority"} for row in metadata["children"])
    assert "preview_tree" not in large.replies[0]
    assert "Unselected descendant body." not in "".join(large.replies)


@pytest.mark.parametrize("code", [
    "root_not_in_cache", "ambiguous_handle", "invalid_parameter_combination",
    "refresh_required", "missing_parameter", "invalid_parameter_type",
    "forbidden_parameter", "malformed_params", "operation_failed",
])
def test_children_errors_fail_closed_without_export_or_render_fallback(tmp_path, code):
    db = store.open_index(tmp_path / "index.sqlite3")
    calls = []

    async def call(family, verb, params):
        calls.append((family, verb, params))
        assert (family, verb, params) == ("node", "children", {"root_handle": "sessions"})
        return json.dumps({"success": False, "error": {"code": code, "message": "Fixture failure."}})

    changes = db.total_changes
    if code == "root_not_in_cache":
        assert l2.ingest(args(db, archives=True), cfg(), wf=SimpleNamespace(call=call),
                         archive_paths=[])["missing_roots"] == 1
    else:
        with pytest.raises(ExportFailed) as raised:
            l2.ingest(args(db), cfg(), wf=SimpleNamespace(call=call))
        assert raised.value.code == code
    assert len(calls) == 1 and db.total_changes == changes
    db.close()


def test_children_transport_error_is_not_an_export_fallback(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    calls = []

    async def call(family, verb, params):
        calls.append((family, verb, params))
        raise TimeoutError("Fixture transport failure.")

    with pytest.raises(TimeoutError, match="Fixture transport failure"):
        l2.ingest(args(db), cfg(), wf=SimpleNamespace(call=call))
    assert calls == [("node", "children", {"root_handle": "sessions"})]
    db.close()


def test_empty_direct_child_inventory_is_not_a_full_export_fallback(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    wf = FakeWF([node("sessions", "Manager sessions")])
    result = l2.ingest(args(db, full=True), cfg(), wf=wf)
    assert result["docks"] == 0 and result["documents"] == 0
    assert result["missing_roots"] == 0
    assert wf.calls == [("node", "children", {"root_handle": "sessions"})]
    db.close()


def test_selected_dock_missing_after_discovery_is_reported_without_fallback(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    metadata = FakeWF([node("sessions", "Manager sessions"),
                       node("dock", "Manager-Session-403", "sessions")])
    calls = []

    async def call(family, verb, params):
        calls.append((family, verb, params))
        if verb == "children":
            return await metadata.call(family, verb, params)
        assert (family, verb, params) == ("node", "export", {"node_handle": "dock"})
        return json.dumps({"success": False, "error": {"code": "root_not_in_cache"}})

    result = l2.ingest(args(db), cfg(), wf=SimpleNamespace(call=call))
    assert result["missing_roots"] == 1 and result["documents"] == 0
    assert calls == [("node", "children", {"root_handle": "sessions"}),
                     ("node", "export", {"node_handle": "dock"})]
    db.close()


@pytest.mark.parametrize("bytes_written", [None, 0, 12345])
def test_memory_source_json_counts_raw_utf8_or_written_bytes_without_dumps(
        monkeypatch, bytes_written):
    # More than one counting chunk, non-ASCII text, and noncanonical whitespace
    # distinguish raw UTF-8 bytes from a freshly serialized copy or char count.
    expected = {"success": True, "note": "🌍" * 70000, "bytes_written": bytes_written}
    text = json.dumps(expected, ensure_ascii=False, indent=1) + "  \n"

    async def call(family, verb, params):
        assert (family, verb, params) == ("node", "export", {"node_handle": "selected"})
        return text

    def forbidden_dumps(*args, **kwargs):
        pytest.fail("MemorySource must not serialize the parsed JSON again.")

    monkeypatch.setattr(l2.json, "dumps", forbidden_dumps)
    source = l2.MemorySource(SimpleNamespace(call=call))
    data = asyncio.run(source._json("node", "export", {"node_handle": "selected"}))
    assert data == expected
    assert source.bytes_read == (bytes_written or len(text.encode("utf-8")))
    assert source.calls == 1 and source.seconds >= 0


@pytest.mark.parametrize("text", ["not JSON", "[]", None,
                                  '{"success": false, "error": {"code": "operation_failed"}}'])
def test_memory_source_keeps_shared_json_error_handling(text):
    async def call(*_):
        return text

    source = l2.MemorySource(SimpleNamespace(call=call))
    with pytest.raises(ExportFailed):
        asyncio.run(source._json("node", "children", {"root_handle": "sessions"}))
    assert source.calls == 1 and source.bytes_read == 0


def test_archives_dedup_against_discovery_and_selected_snapshot_union(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    archive = tmp_path / "manager-sessions-001-099.json"
    archived = [node("old", "Manager-Session-099"),
                node("sessions", "Former root identity", "old", "Root overlap."),
                node("other", "Former direct page", "old", "Direct-child overlap."),
                node("page", "Old page", "old", "Stale archived words."),
                node("unselected-page", "Old page still live elsewhere", "old",
                     "Archived words outside the dedup union."),
                node("archive-only", "Archived page", "old", "Archive-only words.")]
    archive.write_text(json.dumps({"nodes": archived}))
    wf = FakeWF([node("sessions", "Manager sessions"),
                 node("other", "Not a session", "sessions"),
                 node("unselected", "Manager-Session-100", "sessions"),
                 node("unselected-page", "An unselected live page", "unselected", "Live old words."),
                 node("recent", "Manager-Session-403", "sessions"),
                 node("page", "Live page", "recent", "Current live words.")])
    result = l2.ingest(args(db, archives=True), cfg(), wf=wf, archive_paths=[archive])
    assert result["documents"] == 3
    assert not db.execute("SELECT key FROM docs WHERE key IN ('wf:sessions', 'wf:other')").fetchall()
    assert "Current live words." in db.doc_text("wf:page")
    assert "Stale archived words." not in db.doc_text("wf:page")
    assert "Archive-only words." in db.doc_text("wf:archive-only")
    # The Conductor's explicit two-file boundary is not full-root overlap parity:
    # unselected descendants are not discovered or exported for archive dedup.
    assert "Archived words outside the dedup union." in db.doc_text("wf:unselected-page")
    assert "archive" not in json.loads(
        db.execute("SELECT meta_json FROM docs WHERE key='wf:page'").fetchone()[0])
    assert wf.calls == [("node", "children", {"root_handle": "sessions"}),
                        ("node", "export", {"node_handle": "recent"})]
    db.close()
