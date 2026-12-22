"""L2 Manager pages and L6 curated Docks: Room seat selection, program exclusion, digest archives."""
from types import SimpleNamespace
import asyncio
import hashlib
import json
import os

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
        root = next((row for row in self.rows if row["id"] == handle), None)
        if root is None:
            # A selected cache root that is no longer in the export: the reader reports a
            # missing root, it never falls back to another read.
            self.replies.append("")
            raise ExportFailed(f"node.export {handle}: root is not in the cache",
                               code="root_not_in_cache")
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


def seat_row(number, created="2026-12-11T00:00:00Z", handle=None, label=None):
    return {"dock_handle": handle or f"dock-{number:03d}",
            "label": label or f"Manager-Session-{number:03d}",
            "seat_number": number, "created_at": created}


class FakeRoom:
    """The only Room facts L2/L3 select on: programs(include_sealed=True), reports(), and Manager seat Docks."""

    def __init__(self, seats=None, programs=(), seat_failure=None, program_pages=None,
                 seat_missing=(), reports=(), report_pages=None):
        self.seats = dict(seats or {})
        self.program_items = list(programs)
        self.program_pages = (None if program_pages is None
                              else [list(page) for page in program_pages])
        self.report_items = list(reports)
        self.report_pages = (None if report_pages is None
                             else [list(page) for page in report_pages])
        self.seat_failure = seat_failure
        self.seat_missing = set(seat_missing)
        self.calls = []

    def programs(self, *, include_sealed=False, limit=100, cursor=None, live=True):
        self.calls.append(("programs", include_sealed, cursor, live))
        assert include_sealed is True and live is False and limit == 100
        if self.program_pages is None:
            return {"ok": True, "items": self.program_items, "has_more": False,
                    "next_cursor": None, "data": None, "error": None}
        index = int(cursor or 0)
        more = index + 1 < len(self.program_pages)
        return {"ok": True, "items": self.program_pages[index], "has_more": more,
                "next_cursor": str(index + 1) if more else None, "data": None, "error": None}

    def reports(self, *, home_program=None, program=None, include_also=False,
                include_briefs=False, state=None, report_kind=None, limit=200, cursor=None):
        self.calls.append(("reports", limit, cursor, include_briefs))
        if self.report_pages is None:
            return {"ok": True, "items": self.report_items, "has_more": False,
                    "next_cursor": None, "data": None, "error": None}
        index = int(cursor or 0)
        more = index + 1 < len(self.report_pages)
        return {"ok": True, "items": self.report_pages[index], "has_more": more,
                "next_cursor": str(index + 1) if more else None, "data": None, "error": None}

    def seat(self, seat):
        self.calls.append(("seat", seat))
        if self.seat_failure is not None:
            return self.seat_failure
        numbers = sorted(number for number in self.seats if number not in self.seat_missing)
        number = numbers[-1] if numbers else 0
        return {"ok": True, "data": {"seat": seat, "status": "held" if number else "no_holder",
                                     "seat_number": number,
                                     "holder": "ses_primary" if number else None},
                "error": None}

    def seat_by_number(self, seat, number):
        self.calls.append(("seat_by_number", seat, number))
        if number in self.seat_missing or number not in self.seats:
            return {"ok": False, "error": {"code": "not_found", "message": f"seat {number} absent"}}
        return {"ok": True, "data": dict(self.seats[number]), "error": None}


def args(db, **kw):
    return SimpleNamespace(**{"store": db, "levels": [2], "since": None, "full": False,
                              "archives": False, "l6_dock": [], **kw})


def cfg():
    return {"l6_docks": []}


def seed_l1(db, text="Just bring the whole thing live."):
    db.upsert_doc({"key": "h:fixture#turn", "level": 1, "author": "dan", "kind": "turn",
                   "session": "Manager-Session-351", "event_ts": 1796199000000},
                  [{"seq": 0, "text": text, "class": "said"}])
    db.commit()


def test_render_page_outline_completed_and_room_program_exclusion():
    rows = [node("page", "[ap:MPDSOD] Merge notes #topic", note="The root note."),
            node("child", "A child", "page", "Kept note.", completed=True),
            node("prog", "[ap:PRGM01] PROGRAM · not a Manager page", "page", "Excluded."),
            node("secret", "Nested record", "prog", "Not level two."),
            node("uuid-prog", "An older programme row", "page", "Excluded by UUID."),
            node("after", "After the program", "page", "Kept afterwards.")]
    title, markdown, meta = l2.render_page(
        rows, "page", program_cores=frozenset({"PRGM01"}),
        program_uuids=frozenset({"uuid-prog"}))
    assert title == "Merge notes" and meta["ap"] == "MPDSOD" and meta["tags"] == ["#topic"]
    assert markdown.startswith("# Merge notes\n\nThe root note.")
    assert "## A child (completed)" in markdown and "Kept afterwards." in markdown
    assert "Excluded" not in markdown and "Not level two" not in markdown


def test_ingest_sub_session_quotes_stamps_and_incremental(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    seed_l1(db)
    rows = [node("dock-351", "Manager-Session-351"),
            node("page", "[ap:MPDSOD] Merge notes", "dock-351",
                 'He said “Just bring the whole thing live.”\n\n'
                 '"An invented quotation that never verifies."\n\n'
                 "[desk:DR-20261202-001] Not the Manager's words. [/desk:DR-20261202-001]"),
            node("program", "[ap:PRGM01] A program", "dock-351"),
            node("sub-page", "[ap:SUBPAG] A sub-session page", "dock-351", "A retained sub-session note.")]
    wf = FakeWF(rows)
    room = FakeRoom({351: seat_row(351)}, programs=[{"id": "[ap:PRGM01]"}])
    first = l2.ingest(args(db), cfg(), wf=wf, room=room)
    assert first["documents"] == 2 and first["programs_skipped"] == 1 and first["docks"] == 1
    doc = db.execute("SELECT * FROM docs WHERE key='wf:page'").fetchone()
    assert doc["level"] == 2 and doc["author"] == "manager"
    assert json.loads(doc["meta_json"])["quotes"] == {"spans": 2, "verified": 1}
    assert "Not the Manager" not in db.doc_text("wf:page")
    quoted = db.execute("SELECT * FROM edges WHERE rel='quotes'").fetchone()
    assert quoted["src"].startswith("wf:page¶") and quoted["dst"] == "h:fixture#turn¶0"
    assert quoted["how"] == "verified"
    assert db.execute("SELECT dst FROM edges WHERE rel='appears_in'").fetchone()[0] == "wf:page"
    sub = db.execute("SELECT kind,session FROM docs WHERE key='wf:sub-page'").fetchone()
    assert tuple(sub) == ("anchor-point", "Manager-Session-351")
    calls, changes = len(wf.calls), db.total_changes
    second = l2.ingest(args(db), cfg(), wf=wf, room=room)
    assert second["documents"] == 0 and second["unchanged"] == 2
    assert [(verb, params) for _, verb, params in wf.calls[calls:]] == [
        ("export", {"node_handle": "dock-351"})]
    assert db.total_changes == changes + 1  # Scan watermark only; no document writes.
    db.close()


def test_full_rechecks_after_level_one_arrives(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    rows = [node("dock-351", "Manager-Session-351"),
            node("page", "Quoted page", "dock-351", '"Just bring the whole thing live."')]
    wf = FakeWF(rows)
    room = FakeRoom({351: seat_row(351)})
    l2.ingest(args(db), cfg(), wf=wf, room=room)
    assert db.execute("SELECT count(*) FROM edges WHERE rel='quotes'").fetchone()[0] == 0
    seed_l1(db)
    assert l2.ingest(args(db, full=True), cfg(), wf=wf, room=room)["documents"] == 1
    assert db.execute("SELECT count(*) FROM edges WHERE rel='quotes'").fetchone()[0] == 1
    db.close()


def test_level_six_fake_dock(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    wf = FakeWF([node("dock", "Dan's named Dock"), node("page", "A curated page", "dock", "Kept words.")])
    room = FakeRoom()
    result = l2.ingest(args(db, levels=[6], l6_dock=["dock"]), cfg(), wf=wf, room=room)
    assert result["documents"] == 1
    doc = db.execute("SELECT level,author,kind FROM docs").fetchone()
    assert tuple(doc) == (6, "human-curated", "dock-page")
    assert db.chunk_by_ref("wf:page¶1")["class"] == "curated"
    assert db.chunk_by_ref("wf:page¶0")["retrievable"] == 0
    assert wf.calls == [("node", "export", {"node_handle": "dock"})]
    # A curated Dock still excludes Room programs, and never selects a Manager seat.
    assert [call[0] for call in room.calls] == ["programs"]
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
    rows = [node("dock-351", "Manager-Session-351", completed=True),
            node("page", "A page", "dock-351", "The root note."),
            node("later", "Later child", "page", "Later.", priority=2),
            node("earlier", "Earlier child", "page", "Earlier.", priority=1)]
    wf = FakeWF(rows)
    room = FakeRoom({351: seat_row(351)})
    assert l2.ingest(args(db), cfg(), wf=wf, room=room)["documents"] == 1
    text = db.doc_text("wf:page")
    assert text.index("Earlier.") < text.index("Later.")
    rows[-1]["modifiedAt"] += 20
    rows[-1]["note"] = "The descendant changed without its parent changing."
    assert l2.ingest(args(db), cfg(), wf=wf, room=room)["documents"] == 1
    assert "descendant changed" in db.doc_text("wf:page")
    # A Room program row is excluded by its canonical AP core, not by a title or tag regex.
    rows[-1]["name"] = "[ap:PRGM01] Earlier child"
    rows[-1]["modifiedAt"] += 20
    room.program_items.append({"id": "[ap:PRGM01]"})
    assert l2.ingest(args(db), cfg(), wf=wf, room=room)["documents"] == 1
    assert "descendant changed" not in db.doc_text("wf:page")
    rows[1]["name"] = "[ap:PRGM01] The page is now a program"
    rows[1]["modifiedAt"] += 40
    assert l2.ingest(args(db), cfg(), wf=wf, room=room)["deleted"] == 1
    assert db.execute("SELECT count(*) FROM docs WHERE key='wf:page'").fetchone()[0] == 0
    db.close()


def test_archive_fixture_and_sha256_content_digest_watermark(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    archive = tmp_path / "manager-sessions-001-099.json"
    rows = [node("old-dock", "Manager-Session-099"),
            node("old-page", "[ap:OLDPAG] An archived page", "old-dock",
                 '"Just bring the whole thing live."'),
            node("child", "A completed child", "old-page", "Archived child text.", completed=True)]
    archive.write_text(json.dumps({"archive": {"name": "A fake archive"}, "nodes": rows}))
    wf = FakeWF([node("dock-402", "Manager-Session-402")])
    room = FakeRoom({1: seat_row(1, "2026-12-01T00:00:00Z", handle="old-dock",
                                 label="Manager-Session-099"),
                     402: seat_row(402, "2026-12-11T00:00:00Z", handle="dock-402")})
    first = l2.ingest(args(db, archives=True, since="2026-12-10T00:00:00Z"), cfg(), wf=wf,
                      room=room, archive_paths=[archive])
    assert first["documents"] == 1 and first["archive_files"] == 1 and first["missing_roots"] == 0
    doc = db.execute("SELECT * FROM docs").fetchone()
    assert doc["session"] == "Manager-Session-099"
    assert json.loads(doc["meta_json"])["archive"] == str(archive)
    assert "Archived child text." in db.doc_text("wf:old-page")
    assert "(completed)" in db.chunk_by_ref("wf:old-page¶2")["heading"]
    # The archive watermark is the file's SHA-256 content digest, never its modification time.
    marked = store.get_source_watermark(db, "l2_archive", str(archive))
    assert marked["signature"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    os.utime(archive, (0, 0))
    second = l2.ingest(args(db, archives=True, since="2026-12-10T00:00:00Z"), cfg(), wf=wf,
                       room=room, archive_paths=[archive])
    assert second["documents"] == 0 and second["archive_files_unchanged"] == 1
    rows[1]["note"] = '"Just bring the whole thing live."\n\nA changed archived note.'
    rows[1]["modifiedAt"] = 1796300000
    archive.write_text(json.dumps({"archive": {"name": "A fake archive"}, "nodes": rows}))
    third = l2.ingest(args(db, archives=True, since="2026-12-10T00:00:00Z"), cfg(), wf=wf,
                      room=room, archive_paths=[archive])
    assert third["archive_files"] == 1 and "A changed archived note." in db.doc_text("wf:old-page")
    # A full rebuild re-verifies the quotation once level one exists; the selected live Dock is
    # still absent from the cache, which is reported rather than read another way.
    seed_l1(db)
    fourth = l2.ingest(args(db, archives=True, full=True), cfg(), wf=wf, room=room,
                       archive_paths=[archive])
    assert fourth["documents"] == 1 and fourth["missing_roots"] == 1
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
    (None, False, ["dock-003", "dock-004", "dock-005"]),
    ("2026-12-10T00:00:00Z", False, ["dock-002", "dock-004", "dock-005"]),
    ("2026-12-12T00:00:00Z", False, []),
    ("2d", False, ["dock-002", "dock-005"]),
    (None, True, ["dock-001", "dock-002", "dock-003", "dock-004", "dock-005"]),
    ("2026-12-12T00:00:00Z", True,
     ["dock-001", "dock-002", "dock-003", "dock-004", "dock-005"]),
])
def test_seat_selection_preserves_completed_default_since_and_full_selection(
        tmp_path, since, full, selected):
    db = store.open_index(tmp_path / "index.sqlite3")
    created = {1: "2026-12-05T00:00:00Z", 2: "2026-12-11T00:00:00Z",
               3: "2026-12-09T00:00:00Z", 4: "2026-12-10T06:00:00Z",
               5: "2026-12-11T18:00:00Z"}
    rows, seats = [], {}
    for number, when in created.items():
        seats[number] = seat_row(number, when)
        rows.extend([
            node(f"dock-{number:03d}", f"<b>Manager-Session-{number:03d}</b> #session",
                 completed=number in {2, 4}),
            node(f"page-{number:03d}", "A retained page", f"dock-{number:03d}", "Retained words.")])
    # A nested newer title must not change the seat-number selection at all.
    rows.append(node("nested", "Manager-Session-999"))
    wf, room = FakeWF(rows), FakeRoom(seats)
    result = l2.ingest(args(db, since=since, full=full,
                            now_ms=l2.timestamp("2026-12-12T12:00:00Z")),
                       cfg(), wf=wf, room=room)
    assert wf.calls == [("node", "export", {"node_handle": ident}) for ident in selected]
    assert result["documents"] == len(selected)
    assert {row["key"] for row in db.execute("SELECT key FROM docs")} == {
        "wf:page-" + ident.removeprefix("dock-") for ident in selected}
    kinds = [call[0] for call in room.calls]
    assert kinds[:2] == ["programs", "seat"]
    assert set(kinds[2:]) <= {"seat_by_number"} and kinds[2:]
    assert all(call[1] == "role:primary" for call in room.calls[2:])
    assert len(room.calls) == 2 + (5 if (since is not None or full) else 3)
    db.close()


def test_dock_selection_reads_only_the_named_seat_docks(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    rows, seats = [], {}
    for number in range(1, 6):
        seats[number] = seat_row(number)
        rows.extend([node(f"dock-{number:03d}", f"Manager-Session-{number:03d}"),
                     node(f"page-{number:03d}", "A page", f"dock-{number:03d}",
                          "Selected body. " * 40)])
    # An unselected seat's descendant bodies never travel: only the three newest are exported.
    for index in range(256):
        rows.append(node(f"deep-{index}", "Never selected",
                         "dock-001" if index == 0 else f"deep-{index - 1}",
                         "Unselected descendant body. " * 1024))
    wf = FakeWF(rows)
    result = l2.ingest(args(db), cfg(), wf=wf, room=FakeRoom(seats))
    assert result["documents"] == 3 and result["source_bytes"] < 5000
    assert wf.calls == [("node", "export", {"node_handle": f"dock-{n:03d}"}) for n in (3, 4, 5)]
    assert "Unselected descendant body." not in "".join(wf.replies)
    db.close()


def test_seat_failure_fails_closed_before_any_export_or_write(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    wf = FakeWF([])
    room = FakeRoom(seat_failure={"ok": False,
                                  "error": {"code": "operation_failed", "message": "Fixture failure."}})
    before = db.total_changes
    with pytest.raises(RuntimeError, match="room_seat_primary_failed"):
        l2.ingest(args(db), cfg(), wf=wf, room=room)
    assert wf.calls == [] and db.total_changes == before
    db.close()


def test_selected_dock_missing_from_cache_is_reported_without_fallback(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    wf = FakeWF([node("other", "Manager-Session-401")])
    room = FakeRoom({403: seat_row(403, handle="dock-missing")})
    result = l2.ingest(args(db), cfg(), wf=wf, room=room)
    assert result["missing_roots"] == 1 and result["documents"] == 0
    assert wf.calls == [("node", "export", {"node_handle": "dock-missing"})]
    db.close()


def test_a_refused_seat_number_is_skipped_without_export(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    rows = [node("dock-404", "Manager-Session-404"), node("page", "A page", "dock-404", "Kept.")]
    wf = FakeWF(rows)
    room = FakeRoom({404: seat_row(404)}, seat_missing={402, 403})
    result = l2.ingest(args(db), cfg(), wf=wf, room=room)
    assert result["documents"] == 1
    assert wf.calls == [("node", "export", {"node_handle": "dock-404"})]
    assert ("seat_by_number", "role:primary", 403) in room.calls
    db.close()


def test_export_transport_error_is_not_a_fallback(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    calls = []

    async def call(family, verb, params):
        calls.append((family, verb, params))
        raise TimeoutError("Fixture transport failure.")

    with pytest.raises(TimeoutError, match="Fixture transport failure"):
        l2.ingest(args(db), cfg(), wf=SimpleNamespace(call=call),
                  room=FakeRoom({403: seat_row(403)}))
    assert calls == [("node", "export", {"node_handle": "dock-403"})]
    db.close()


def test_no_manager_seat_means_no_docks_and_no_export(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    wf = FakeWF([])
    result = l2.ingest(args(db, full=True), cfg(), wf=wf, room=FakeRoom())
    assert result["docks"] == 0 and result["documents"] == 0
    assert result["missing_roots"] == 0
    assert wf.calls == []
    db.close()


def test_room_programs_paginates_and_collects_cores_and_uuids():
    room = FakeRoom(program_pages=[[{"id": "[ap:PRGA01]"},
                                    {"handle": "[ap:PRGB02]",
                                     "root_uuid": "00000001-0000-4000-8000-000000000000"}],
                                   [{"ap": "PRGC03"}]])
    cores, uuids = l2.room_program_roots(room)
    assert cores == frozenset({"PRGA01", "PRGB02", "PRGC03"})
    assert uuids == frozenset({"00000001-0000-4000-8000-000000000000"})
    assert [(call[0], call[2]) for call in room.calls] == [
        ("programs", None), ("programs", "1")]

    class Stalled(FakeRoom):
        def programs(self, **kwargs):
            self.calls.append(("programs",))
            return {"ok": True, "items": [], "has_more": True, "next_cursor": "same"}

    with pytest.raises(RuntimeError, match="room_programs_cursor_stalled"):
        l2.room_program_roots(Stalled())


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


def test_archives_dedup_against_the_selected_live_snapshot_union(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    archive = tmp_path / "manager-sessions-001-099.json"
    archived = [node("old", "Manager-Session-099"),
                node("page", "Old page", "old", "Stale archived words."),
                node("other", "Former direct page", "old", "Archived copy of a live row."),
                node("archive-only", "Archived page", "old", "Archive-only words.")]
    archive.write_text(json.dumps({"nodes": archived}))
    wf = FakeWF([node("dock-403", "Manager-Session-403"),
                 node("page", "Live page", "dock-403", "Current live words."),
                 node("other", "A shared row id", "dock-403", "Live copy of the shared row.")])
    room = FakeRoom({1: seat_row(1, "2026-12-01T00:00:00Z", handle="old"),
                     403: seat_row(403, "2026-12-11T00:00:00Z", handle="dock-403")})
    result = l2.ingest(args(db, archives=True, since="2026-12-10T00:00:00Z"), cfg(), wf=wf,
                       room=room, archive_paths=[archive])
    assert result["documents"] == 3
    assert "Current live words." in db.doc_text("wf:page")
    assert "Stale archived words." not in db.doc_text("wf:page")
    assert "Archive-only words." in db.doc_text("wf:archive-only")
    # The archived copy of a row the selected live export still holds is never re-indexed.
    assert "Live copy of the shared row." in db.doc_text("wf:other")
    assert "Archived copy of a live row." not in db.doc_text("wf:other")
    assert "archive" not in json.loads(
        db.execute("SELECT meta_json FROM docs WHERE key='wf:page'").fetchone()[0])
    assert wf.calls == [("node", "export", {"node_handle": "dock-403"})]
    db.close()
