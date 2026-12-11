"""Non-T W5-A closure remediation regression: one proof per WorkOrder item WO-1.1..WO-5.2.

Every test uses the immutable W5-A scenario fixture and the real stores/routes; only native
inventory, Workflowy and provider calls are local stubs. These tests are deliberately NOT
acceptance files: the five pinned T @33aa197b files stay byte-identical.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from test_w5a_mark_core import (CC, T0, scenario, seed_mark, sql_rows)
from test_w5a_migrate_parity import command, imported, initialize, legacy, write_json

PANE = Path(__file__).resolve().parents[1] / "transcription-pane"
PANE_TESTS = PANE / "tests"
for _path in (str(PANE), str(PANE_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def view_id_for(ref, kind="node"):
    from engine.mark.addresses import legacy_view_id
    return legacy_view_id(kind, ref)


# --------------------------------------------------------------------------- Workstream 1

def test_wo_1_1_bare_body_file_and_traversal_refused(tmp_path, monkeypatch):
    """WO-1.1: a baseline bare body filename under item-favorites/bodies/ imports; a traversal does not."""
    path, settings, data = legacy(tmp_path, monkeypatch)
    favorites = Path(settings.library_dir) / "item-favorites"
    index = json.loads((favorites / "index.json").read_text(encoding="utf-8"))
    item = data["item"]
    index["stars"][item]["body"]["file"] = "one.json"  # the baseline item_stars writer shape
    (favorites / "index.json").write_text(json.dumps(index), encoding="utf-8")
    initialize(path)
    code, reply, err = imported(settings)
    assert code == 0, (reply, err)
    text, digest = data["bodies"][item][1], data["bodies"][item][2]
    row = sql_rows(path, "SELECT captured, captured_sha256 FROM mark_notes "
                         "WHERE subject_kind='turn' AND subject_id=?", (item.split(":", 2)[2],))[0]
    assert (row["captured"], row["captured_sha256"]) == (text, digest)
    code, report, err = command("mark", "parity", "--library-dir", settings.library_dir, "--json")
    assert code == 0 and '"ok": true' in json.dumps(report), (report, err)

    # A traversal or absolute path is a parity error and writes nothing.
    bad_home = tmp_path / "bad-body"
    bad_home.mkdir()
    bad_path, bad_settings, bad_data = legacy(bad_home, monkeypatch)
    bad_favorites = Path(bad_settings.library_dir) / "item-favorites"
    bad_index = json.loads((bad_favorites / "index.json").read_text(encoding="utf-8"))
    bad_index["stars"][bad_data["item"]]["body"]["file"] = "../one.json"
    (bad_favorites / "index.json").write_text(json.dumps(bad_index), encoding="utf-8")
    initialize(bad_path)
    code, reply, err = imported(bad_settings)
    assert code != 0 and "unsafe body file" in (json.dumps(reply) + err)
    assert not sql_rows(bad_path, "SELECT * FROM mark_meta WHERE key='migrated_at'")
    bad_index["stars"][bad_data["item"]]["body"]["file"] = str(bad_favorites / "bodies" / "one.json")
    (bad_favorites / "index.json").write_text(json.dumps(bad_index), encoding="utf-8")
    code, reply, err = imported(bad_settings)
    assert code != 0 and "unsafe body file" in (json.dumps(reply) + err)


def test_wo_1_2_recovery_entity_ids_are_canonical(tmp_path, monkeypatch):
    """WO-1.2: item/session recovery imports as turn:/session:<prefixed sid>, never turn:claude:."""
    path, settings, data = legacy(tmp_path, monkeypatch)
    marks = Path(settings.app_marks_dir)
    item_key = data["item"]
    session_key = "session:claude:" + CC
    item_doc = {"schemaVersion": 1, "kind": "item", "entityKey": item_key, "operationId": "item recovery",
                "attempts": [{"submitted": "A displaced item candidate.", "base": "An item base.",
                              "displaced": "An older item."}]}
    session_doc = {"schemaVersion": 1, "kind": "session", "entityKey": session_key,
                   "operationId": "session recovery",
                   "attempts": [{"submitted": "A displaced session candidate.", "base": "A session base.",
                                 "displaced": "An older session."}]}
    # An unprefixed legacy view recovery key is accepted too.
    view_doc = {"schemaVersion": 1, "kind": "view-saved", "entityKey": "node:ap:W5AV02",
                "operationId": "view recovery", "attempts": [{"submitted": "saved", "base": "b",
                                                               "displaced": "d"}]}
    write_json(marks / "recovery" / "item" / sha(item_key) / "r.json", item_doc)
    write_json(marks / "recovery" / "session" / sha(session_key) / "r.json", session_doc)
    write_json(marks / "recovery" / "view-saved" / sha("node:ap:W5AV02") / "r.json", view_doc)
    initialize(path)
    assert imported(settings)[0] == 0
    rows = sql_rows(path, "SELECT entity_kind, entity_id FROM mark_history WHERE action='import'")
    note_ids = {row["entity_id"] for row in rows if row["entity_kind"] == "note"}
    assert "turn:" + CC + "@msg_1/toolu_1" in note_ids
    assert "session:" + CC in note_ids
    assert "view_saved:" + view_id_for("[ap:W5AV02]") in note_ids
    assert not any(part in entity for entity in note_ids for part in
                   (":claude:", ":antigravity:", ":opencode:"))
    from engine.mark import MarkStore
    store = MarkStore.open()
    try:
        turn = store.note_versions("turn", CC + "@msg_1/toolu_1")
        session = store.note_versions("session", CC)
    finally:
        store.close()
    assert "A displaced item candidate." in {v["text"] for v in turn["versions"]}
    assert "A displaced session candidate." in {v["text"] for v in session["versions"]}
    # The canonical note rows themselves carry the prefixed id, not a bare one.
    assert sql_rows(path, "SELECT entity_id FROM mark_history WHERE entity_kind='note' "
                          "AND (entity_id LIKE 'turn:claude:%' OR entity_id LIKE 'session:claude:%')") == []


def test_wo_1_3_saved_view_noted_timestamp_survives_import(tmp_path, monkeypatch):
    """WO-1.3: a saved view's noted time becomes noted_at/updated_at and parity verifies it."""
    path, settings, _data = legacy(tmp_path, monkeypatch)
    saved_path = Path(settings.mark_path("view_saved"))
    doc = json.loads(saved_path.read_text(encoding="utf-8"))
    entry = doc["entries"]["view:node:ap:W5AV01"]
    entry["saved"], entry["noted"] = T0, T0 + 500
    saved_path.write_text(json.dumps(doc), encoding="utf-8")
    initialize(path)
    assert imported(settings)[0] == 0
    view_id = view_id_for("[ap:W5AV01]")
    row = sql_rows(path, "SELECT * FROM mark_notes WHERE subject_kind='view_saved' AND subject_id=?",
                   (view_id,))[0]
    assert row["noted_at"] == T0 + 500 and row["updated_at"] == T0 + 500
    code, report, err = command("mark", "parity", "--library-dir", settings.library_dir, "--json")
    assert code == 0 and '"ok": true' in json.dumps(report), (report, err)
    from memory import app_notes
    notes = app_notes.read_sources()
    imported_note = next(note for note in notes
                         if note.text == "Saved view words." and note.source.startswith("view:"))
    assert imported_note.date == int((T0 + 500) * 1000)


# --------------------------------------------------------------------------- Workstream 2

def test_wo_2_1_envelope_parts_and_edited_label_never_auto_l1(tmp_path, monkeypatch):
    """WO-2.1: a valid envelope decomposes into typed parts; a lone labelled human_typed part is not L1."""
    from memory import app_notes, note_parts, store as memory_store
    from test_w5a_app_marks_routes import pane as marks_pane
    session = "session:claude:" + CC
    body = "**Topic summary:**\nA generated topic summary only.\n"
    envelope = "<!-- app-note-parts:v1 sha256=" + sha(body) + " -->\n" + body
    with marks_pane(tmp_path, monkeypatch) as (path, settings, httpd, request, captures):
        code, reply, _ = request("/api/marks/session-notes", "POST",
                                 {"schemaVersion": 1, "set": {session: {"text": envelope, "base": ""}}})
        assert code == 200, reply
        row = sql_rows(path, "SELECT * FROM mark_notes WHERE subject_kind='session' AND subject_id=?",
                       (CC,))[0]
        parts = sql_rows(path, "SELECT * FROM mark_note_parts WHERE note_id=? ORDER BY seq", (row["id"],))
        assert parts and {(part["kind"], part["authorship_source"]) for part in parts} == {
            ("summary", "writer_structured")}
        assert "".join(part["text"] for part in parts) == envelope
        notes = app_notes.read_sources()
        note = next(item for item in notes if item.text == envelope)

        def forbidden(*args, **kwargs):
            raise AssertionError("a typed envelope must never need label scraping, classify or a model verify")

        with closing(memory_store.open_index(tmp_path / "memory.sqlite3")) as db:
            report = app_notes.ingest(SimpleNamespace(store=db, now_ms=int(T0 * 1000)), {},
                                      notes=[note], classifier=forbidden,
                                      verifier=lambda requests, cfg=None: ({}, {}))
            l1 = [r["text"] for r in db.execute(
                "SELECT c.text FROM chunks c JOIN docs d ON d.doc_id=c.doc_id WHERE d.level=1")]
        assert report["notes"] == 1 and l1 == []
    # An edited text-only note carrying a writer label is a single human_typed part: no auto-L1.
    edited = "**Topic summary:**\nA generated topic summary only.\n"
    part = {"kind": "dan", "authorship_source": "human_typed", "text": edited, "source_refs": []}
    probe = app_notes.Note(source="app-note:probe", text=edited, entry={"noted": T0},
                           path="engine:mark_notes", target=None, parts=[part])
    assert app_notes._structured_partition(probe) is None
    assert note_parts.labelled(edited) is None
    clean = app_notes.Note(source="app-note:clean", text="My own words.\n", entry={},
                           path="engine:mark_notes", target=None,
                           parts=[{"kind": "dan", "authorship_source": "human_typed",
                                   "text": "My own words.\n", "source_refs": []}])
    assert app_notes._structured_partition(clean) is not None


# --------------------------------------------------------------------------- Workstream 3

def test_wo_3_1_descriptor_visit_and_view_prefixed_keys(tmp_path, monkeypatch):
    """WO-3.1: descriptor-only visits and view:<vid> keys work through the store and HTTP 200."""
    from view_roots import ViewRoots
    from test_w5a_app_marks_routes import pane as marks_pane
    path, settings = scenario(tmp_path, monkeypatch)
    store = ViewRoots(clock=lambda: T0)
    reply = store.apply({"schemaVersion": 1, "op": "visit", "root_kind": "node", "root_ref": "[ap:W5AV01]",
                         "render_spec": {"node": "[ap:W5AV01]"}, "root_title": "A descriptor visit",
                         "device": "desktop"})
    vid = reply["opened"]["key"]
    assert reply["opened"]["root_ref"] == "[ap:W5AV01]"
    assert store.read("view:" + vid)["opened"]["key"] == vid
    assert store.read(vid)["opened"]["key"] == vid
    assert store.note_versions("view:" + vid)["schemaVersion"] == 1
    store.apply({"schemaVersion": 1, "op": "note", "key": "view:" + vid, "text": "A view note.", "base": ""})
    assert store.read("view:" + vid)["opened"]["note"] == "A view note."
    with pytest.raises(ValueError):
        store.apply({"schemaVersion": 1, "op": "visit"})
    with pytest.raises(ValueError):
        store.apply({"schemaVersion": 1, "op": "open"})
    with pytest.raises(ValueError):
        store.read("view:")
    http_dir = tmp_path / "http"
    http_dir.mkdir()
    with marks_pane(http_dir, monkeypatch) as (path, settings, httpd, request, captures):
        code, reply, _ = request("/api/marks/view-roots", "POST",
                                 {"schemaVersion": 1, "op": "visit", "root_kind": "group",
                                  "root_ref": "grp-descriptor", "render_spec": {"group": "grp-descriptor"},
                                  "root_title": "A group visit", "device": "phone"})
        assert code == 200 and reply["opened"]["root_ref"] == "grp-descriptor", reply
        vid = reply["opened"]["key"]
        code, reply, _ = request("/api/marks/view-roots?key=" + "view:" + vid)
        assert code == 200 and reply["opened"]["key"] == vid
        code, reply, _ = request("/api/marks/view-roots", "POST",
                                 {"schemaVersion": 1, "op": "note", "key": "view:" + vid,
                                  "text": "A group note.", "base": ""})
        assert code == 200
        code, reply, _ = request("/api/marks/view-roots", "POST",
                                 {"schemaVersion": 1, "op": "open", "key": "view:" + vid,
                                  "device": "desktop"})
        assert code == 200
        code, reply, _ = request("/api/marks/view-roots", "POST",
                                 {"schemaVersion": 1, "op": "remove", "key": "view:" + vid})
        assert code == 200


def test_wo_3_4_view_saved_versions_over_http(tmp_path, monkeypatch):
    """WO-3.4: GET /api/marks/view-saved?key=view:<vid>&versions=1 is a real HTTP 200."""
    path, settings = scenario(tmp_path, monkeypatch)
    from test_note_saves import Backend, Pane
    backend = Backend(path, "view-saved")
    pane = Pane(backend, "saved")
    try:
        status, versions = pane.versions()
        assert status == 200 and versions["versionCount"] >= 1
        assert versions["current"] in {entry["text"] for entry in versions["versions"]}
        status, refused = pane.request(versions=True, key="view:not-a-view")
        assert status == 400 and refused["status"] == "schema"
        # A well-formed but unknown view id answers 200 with an empty history, never HTTP 400.
        status, empty = pane.request(versions=True, key="view:vw_0000000000000000")
        assert status == 200 and empty["current"] == ""
    finally:
        pane.close()


def test_wo_3_5_saved_view_card_round_trips_undo(tmp_path, monkeypatch):
    """WO-3.5: a GET view-saved entry posted back whole (Undo) returns HTTP 200."""
    path, settings = scenario(tmp_path, monkeypatch)
    from test_note_saves import Backend, Pane
    backend = Backend(path, "view-saved")
    pane = Pane(backend, "saved")
    try:
        status, listed = pane.request()
        assert status == 200
        key, value = next(iter(listed["entries"].items()))
        assert {"viewId", "saved", "visited", "rootKind", "renderSpec"} <= set(value)
        status, reply = pane.request({**value, "whole": True}, key=key)
        assert status == 200, reply
        status, replay = pane.request()
        assert status == 200 and replay["entries"][key]["note"] == value["note"]
    finally:
        pane.close()


# --------------------------------------------------------------------------- Workstream 4

def test_wo_4_1_item_stars_index_is_turn_only(tmp_path, monkeypatch):
    """WO-4.1: program:/session: stars never leak into the item list, page or route."""
    from test_w5a_app_marks_routes import pane as marks_pane
    item = "item:claude:" + CC + "@msg_1"
    with marks_pane(tmp_path, monkeypatch) as (path, settings, httpd, request, captures):
        seed_mark(path, "program:[ap:W5AP01]", "star")
        seed_mark(path, "session:" + CC, "star")
        seed_mark(path, "turn:" + CC + "@msg_1", "star")
        from item_stars import ItemStars
        stars = ItemStars(clock=lambda: T0)
        assert set(stars.all()) == {item}
        revision, page, notes, noted, after = stars.page(limit=1)
        assert set(page) == {item}
        code, page_reply, _ = request("/api/item-stars")
        assert code == 200 and set(page_reply["stars"]) == {item}
        code, all_reply, _ = request("/api/item-stars")
        assert code == 200 and set(all_reply["stars"]) == {item}


def test_wo_4_2_slow_capture_restores_retained_row_without_overwriting(tmp_path, monkeypatch):
    """WO-4.2: a slow capture that loses the race restores the retained star and never rewrites its note."""
    path, settings = scenario(tmp_path, monkeypatch)
    from item_stars import ItemStars
    first = ItemStars(clock=lambda: T0)
    second = ItemStars(clock=lambda: T0 + 10)
    key = "item:claude:" + CC + "@msg_race"
    second_body = json.dumps({"key": key, "text": "the second captured body"}, separators=(",", ":"))
    order = []

    def slow_capture():
        order.append("slow-capture")
        second.star(key, lambda: ({"kind": "message", "role": "assistant"},
                                  {"key": key, "text": "the second captured body"}))
        second.save_note(key, {"text": "The retained note.", "base": "", "operationId": "second"})
        second.unstar(key)
        return {"kind": "message", "role": "assistant"}, {"key": key, "text": "the slow captured body"}

    entry, how = first.star(key, slow_capture)
    assert order == ["slow-capture"]
    assert how == "restored"
    assert entry.get("note") == "The retained note."
    row = sql_rows(path, "SELECT text, captured FROM mark_notes WHERE subject_kind='turn' AND subject_id=?",
                   (CC + "@msg_race",))[0]
    assert row["text"] == "The retained note."
    assert row["captured"] == second_body


# --------------------------------------------------------------------------- Workstream 5

def test_wo_5_1_trim_pins_read_room_marks_fresh(tmp_path, monkeypatch):
    """WO-5.1: run() hands plan() a standing() that re-reads Room.marks on every call."""
    path, settings = scenario(tmp_path, monkeypatch)
    import history_trim as trim
    state = {"keep": False}
    seen = []

    def room_pins():
        seen.append(state["keep"])
        pins = {"program:W5AP01": {"pinned_at": T0}}
        if state["keep"]:
            pins["program:W5AP01"]["mark"] = "keep"
        return {"state": "ok", "pins": pins, "path": "", "detail": ""}

    captured = {}

    def fake_plan(**kwargs):
        captured["pins"] = kwargs.get("pins")
        return {"eligible": [], "programs": [], "host": {}, "forward": [], "keeps": {},
                "program_states": {}}

    monkeypatch.setattr(trim, "_room_pins", room_pins)
    monkeypatch.setattr(trim, "plan", fake_plan)
    monkeypatch.setattr(trim, "_write_plan", lambda report, cfg: str(tmp_path / "unused-plan.json"))
    monkeypatch.setattr(trim.history, "ExportIndex", lambda cfg: {})
    trim.run(dry_run=True, settings=settings, sources=SimpleNamespace(metrics=None),
             host=SimpleNamespace(), print_report=False, lock_held=True)
    pins = captured["pins"]
    assert pins is not None and pins.standing is room_pins  # the function itself, not a frozen value
    before = pins.standing()
    state["keep"] = True  # a Keep written after run started
    after = pins.standing()
    assert "mark" not in before["pins"]["program:W5AP01"]
    assert after["pins"]["program:W5AP01"]["mark"] == "keep"


def test_wo_5_2_retry_displaces_before_ordinary_baseless_save(tmp_path, monkeypatch):
    """WO-5.2: retry=True is checked before compared_base is None and leaves the later current intact."""
    path, settings = scenario(tmp_path, monkeypatch)
    from engine.mark import MarkStore
    store = MarkStore.open(clock=lambda: T0)
    try:
        note, _ = store.put_note("session", CC, text="A later writer.")
        before_parts = [(part.kind, part.authorship_source, part.text) for part in
                        store.get_note("session", CC, include_parts=True).parts]
        dispatched, outcome = store.put_note("session", CC, text="The original request.",
                                             base=None, retry=True)
        assert outcome.outcome == "displaced"
        assert dispatched.text == "A later writer."
        versions = store.note_versions("session", CC)
        assert "The original request." in {entry["text"] for entry in versions["versions"]}
        after_parts = [(part.kind, part.authorship_source, part.text) for part in
                       store.get_note("session", CC, include_parts=True).parts]
        assert after_parts == before_parts
        assert sql_rows(path, "SELECT action FROM mark_history WHERE action='retry'")
        # A genuinely base-less ordinary save still applies.
        applied, outcome = store.put_note("session", CC, text="A base-less later save.")
        assert outcome.outcome == "saved" and applied.text == "A base-less later save."
    finally:
        store.close()
