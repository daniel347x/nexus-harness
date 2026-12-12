"""Immutable W5-A acceptance, P4/P6: real Handler HTTP, private SQLite.

A2: SessionNames keeps native-UUID-keyed Python readers over prefixed storage.
A3: Bookmarks, Showcase and SessionNotes write directly through MarkStore,
never SessionPins.set/_write, and never create a star.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
from types import MappingProxyType
from urllib.parse import urlencode

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_w5a_mark_core import (AGY, CC, OC, T0, UUID, scenario, seed_view, sql_rows)
import hub_fixture  # noqa: E402  (one real Hub over this test's private store)

SESSION = "session:claude:" + CC
ITEM = "item:claude:" + CC + "@msg_1"
KINDS = ("round-reads", "view-saved", "model-choices", "item-tags", "stars",
         "showcase", "bookmarks", "session-notes", "view-roots", "item-favorites")


def no_legacy(settings):
    for root in (Path(settings.app_marks_dir), Path(settings.item_favorites_dir)):
        files = list(root.rglob("*")) if root.exists() else []
        assert not [p for p in files if p.is_file()], (
            "The HTTP mark path must not create legacy JSON, recovery, or body files", root)


@contextmanager
def pane(tmp_path, monkeypatch, *, migrated=True):
    path, settings = scenario(tmp_path, monkeypatch, migrated=migrated)
    monkeypatch.syspath_prepend(str(ROOT / "transcription-pane"))
    # One real Hub over this private store, warmed before the server's first GET. A pre-migration fixture keeps the
    # mark gate closed (only the unrelated program-records migration is admitted).
    hub_fixture.bind(path, import_marks=migrated)
    # Imports occur after private settings, including server's global stores.
    import server
    import marks
    from bookmarks import Bookmarks
    from claude_launch import SessionNames, FirstMessages
    from item_stars import ItemStars
    from oc_pins import SessionPins
    from round_reads import RoundReads
    from session_notes import SessionNotes
    from showcase import Showcase
    from view_roots import ViewRoots
    body = {"schemaVersion": 1, "key": ITEM, "kind": "message", "text": "Exact captured source — 雪."}
    captures = []
    class Handler(server.Handler):
        def log_message(self, *args):
            pass
        def _item_capture(self, key, ref, label):
            captures.append((key, ref, label))
            return ({"kind": "message", "role": "assistant", "time": T0,
                     "excerpt": "Exact captured source — 雪.", "availability": "full",
                     "session": "claude:" + CC, "backend": "claude", "seq": 1,
                     "label": label or {}}, {**body, "key": key})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.session_pins, httpd.showcase, httpd.bookmarks = SessionPins(), Showcase(), Bookmarks()
    httpd.session_notes, httpd.view_roots, httpd.item_stars = SessionNotes(), ViewRoots(), ItemStars()
    reads = RoundReads(clock=lambda: T0)
    httpd.marks = marks.Registry({
        "round-reads": marks.RoundReadsKind(reads),
        "stars": marks.StarsKind(httpd.session_pins),
        "showcase": marks.ShowcaseKind(httpd.showcase),
        "bookmarks": marks.BookmarksKind(httpd.bookmarks),
        "session-notes": marks.SessionNotesKind(httpd.session_notes),
        "view-roots": marks.ViewRootsKind(httpd.view_roots),
        "item-favorites": marks.ItemFavoritesKind(httpd.item_stars)})
    # The rename route requires the real facade type, but no inventory/host call.
    facade = object.__new__(server.ClaudeFacade)
    facade.names = SessionNames()
    httpd.claude_reader = facade
    httpd.first_messages = FirstMessages()
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    def request(route, method="GET", data=None):
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
        try:
            payload = json.dumps(data).encode() if data is not None else None
            conn.request(method, route, body=payload,
                         headers={"Content-Type": "application/json"} if payload is not None else {})
            response = conn.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if raw else None, dict(response.getheaders())
        finally:
            conn.close()
    try:
        yield path, settings, httpd, request, captures
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive(), "The local HTTP fixture did not stop"


def set_kind(request, kind, changes):
    code, reply, headers = request("/api/marks/" + kind, "POST", {"schemaVersion": 1, "set": changes})
    assert code == 200, (kind, code, reply)
    return reply


def test_all_ten_marks_kinds_and_legacy_aliases_wire_parity(tmp_path, monkeypatch):
    with pane(tmp_path, monkeypatch) as (path, settings, httpd, request, captures):
        # A3's joined-tree proof starts at the actual bookmark POST boundary.
        key = "program:W5AB01"
        posted = set_kind(request, "bookmarks", {key: {}})
        assert key in posted["entries"]
        no_legacy(settings)  # Baseline: the old bookmark POST creates JSON.
        rows = sql_rows(path, "SELECT kind FROM mark_marks WHERE subject='program:[ap:W5AB01]' AND cleared_at IS NULL")
        assert [r["kind"] for r in rows] == ["bookmark"], "A bookmark must never become a star"
        assert key not in request("/api/marks/stars")[1]["entries"]
        from oc_pins import SessionPins
        def forbidden(*args, **kwargs):
            raise AssertionError("A3: non-star stores must not call SessionPins.set or _write")
        with monkeypatch.context() as direct:
            direct.setattr(SessionPins, "set", forbidden)
            direct.setattr(SessionPins, "_write", forbidden, raising=False)
            httpd.bookmarks.set("program:W5AB02")
            httpd.showcase.set("program:W5AS01")
            httpd.session_notes.save_note(SESSION, {"text": "A session-only note.", "base": ""})
        assert {r["kind"] for r in sql_rows(path, "SELECT kind FROM mark_marks WHERE subject='program:[ap:W5AB02]'")} == {"bookmark"}
        assert {r["kind"] for r in sql_rows(path, "SELECT kind FROM mark_marks WHERE subject='program:[ap:W5AS01]'")} == {"showcase"}
        assert sql_rows(path, "SELECT text FROM mark_notes WHERE subject_kind='session' AND subject_id=?", (CC,))[0]["text"] == "A session-only note."
        assert not sql_rows(path, "SELECT * FROM mark_marks WHERE subject=? AND kind='star'", ("session:" + CC,))
        set_kind(request, "stars", {"program:W5AP01": {}})
        set_kind(request, "stars", {"program:W5AP01": {"mark": "keep"}})
        assert {r["kind"] for r in sql_rows(path, "SELECT kind FROM mark_marks WHERE subject='program:[ap:W5AP01]'")} == {"star", "keep"}
        set_kind(request, "showcase", {"program:W5AS02": {}})
        set_kind(request, "session-notes", {SESSION: {"text": "A saved session note.", "base": "A session-only note."}})
        set_kind(request, "model-choices", {"model:openai/gpt-6.1-sol": {"pinned": True, "used": True, "variant": "max"}})
        set_kind(request, "item-tags", {"tag:tag001": {"name": "Important", "color": "blue"}})
        view_id = seed_view(path)
        for kind, text in (("view-saved", "Saved view note."), ("view-roots", "Recent view note.")):
            set_kind(request, kind, {"view:" + view_id: {"text": text, "base": ""}})
        code, reply, _ = request("/api/marks/round-reads", "POST",
            {"schemaVersion": 1, "session": "claude:" + CC, "set": {ITEM: False}})
        assert code == 200, reply
        code, reply, _ = request("/api/marks/item-favorites", "POST",
            {"schemaVersion": 1, "key": ITEM, "starred": True, "ref": "An inert capture witness"})
        assert code == 200 and captures, reply
        for kind in KINDS:
            route = "/api/marks/" + kind
            if kind == "round-reads":
                route += "?" + urlencode({"session": "claude:" + CC})
            code, reply, _ = request(route)
            assert code == 200 and reply["kind"] == kind and reply["revision"], (kind, reply)
            poll = route + ("&" if "?" in route else "?") + urlencode({"rev": reply["revision"]})
            assert request(poll)[1]["unchanged"] is True, kind
        aliases = (("/api/pins", "pins", "stars"), ("/api/showcase", "showcase", "showcase"),
                   ("/api/bookmarks", "bookmarks", "bookmarks"), ("/api/session-notes", "notes", "session-notes"))
        for alias, payload, kind in aliases:
            code, old, _ = request(alias)
            assert code == 200 and old[payload] == request("/api/marks/" + kind)[1]["entries"]
        for alias, key in (("/api/pins", "program:W5AP02"), ("/api/showcase", "program:W5AS03"),
                           ("/api/bookmarks", "program:W5AB03")):
            assert request(alias, "POST", {"schemaVersion": 1, "key": key, "pinned": True})[0] == 200
        assert request("/api/session-notes", "POST", {"schemaVersion": 1, "key": SESSION,
                                                    "text": "Legacy alias note.", "base": "A saved session note."})[0] == 200
        assert request("/api/item-stars")[0] == 200
        assert ITEM in request("/api/item-stars")[1]["stars"]
        assert request("/api/view/roots")[0] == 200  # The baseline's actual legacy alias.
        no_legacy(settings)


def test_saved_and_recent_views_independent_notes(tmp_path, monkeypatch):
    with pane(tmp_path, monkeypatch) as (path, settings, _, request, _captures):
        view_id = seed_view(path)
        hub_fixture.bind(path)  # the seeded view row is in the first lap, not a raw insert after it
        key = "view:" + view_id
        saved = request("/api/marks/view-saved")[1]
        recent = request("/api/marks/view-roots")[1]
        assert key in saved["entries"] and key in recent["entries"], (
            "Both HTTP projections must use the same SQLite opaque view_id", saved, recent)
        set_kind(request, "view-saved", {key: {"text": "The saved copy's own words.", "base": ""}})
        set_kind(request, "view-roots", {key: {"text": "The recent copy's separate words.", "base": ""}})
        set_kind(request, "item-tags", {"tag:tag001": {"name": "View tag", "color": "teal"}})
        set_kind(request, "item-tags", {key: {"add": ["tag001"]}})
        assert request("/api/marks/view-saved")[1]["entries"][key]["note"] == "The saved copy's own words."
        assert request("/api/marks/view-roots")[1]["entries"][key]["note"] == "The recent copy's separate words."
        assert request("/api/marks/item-tags")[1]["entries"][key]["tags"] == ["tag001"]
        assert len(sql_rows(path, "SELECT * FROM mark_views")) == 1
        assert {(r["subject_kind"], r["text"]) for r in sql_rows(path, "SELECT * FROM mark_notes WHERE subject_id=?", (view_id,))} == {
            ("view_saved", "The saved copy's own words."), ("view_recent", "The recent copy's separate words.")}
        no_legacy(settings)


def test_round_reads_and_item_favorites_end_to_end(tmp_path, monkeypatch):
    with pane(tmp_path, monkeypatch) as (path, settings, _, request, _captures):
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO mark_meta VALUES ('round_reads_since',?,?)", (str(T0 - 50), T0))
        # A raw seed emits no event: one cold lap over the same store sees the baseline.
        hub_fixture.bind(path)
        other = "item:claude:" + CC + "@msg_2"
        code, read, _ = request("/api/marks/round-reads", "POST",
            {"schemaVersion": 1, "session": "claude:" + CC, "set": {ITEM: True, other: False}})
        assert code == 200, read
        no_legacy(settings)  # Baseline: round-reads writes the old shard/baseline.
        assert read["since"] == T0 - 50
        assert read["reads"][ITEM]["read"] is True and read["reads"][other]["read"] is False
        assert request("/api/marks/round-reads", "POST",
            {"schemaVersion": 1, "session": "claude:" + CC, "set": {ITEM: None}})[0] == 200
        final = request("/api/marks/round-reads?" + urlencode({"session": "claude:" + CC}))[1]
        assert ITEM not in final["reads"] and final["reads"][other]["read"] is False
        for key in (ITEM, other):
            assert request("/api/marks/item-favorites", "POST",
                {"schemaVersion": 1, "key": key, "starred": True, "ref": "A local capture reference"})[0] == 200
        set_kind(request, "item-favorites", {ITEM: {"text": "A note that survives unstar.", "base": ""}})
        first = request("/api/marks/item-favorites?limit=1")[1]
        assert len(first["entries"]) == 1 and first["nextAfter"]
        second = request("/api/marks/item-favorites?" + urlencode({"limit": 1, "after": first["nextAfter"]}))[1]
        assert len(second["entries"]) == 1 and set(first["entries"]).isdisjoint(second["entries"])
        code, got, _ = request("/api/item-stars?" + urlencode({"key": ITEM}))
        assert code == 200 and got["body"]["text"] == "Exact captured source — 雪."
        note = sql_rows(path, "SELECT * FROM mark_notes WHERE subject_kind='turn' AND subject_id=?", (CC + "@msg_1",))[0]
        assert json.loads(note["captured"])["text"] == got["body"]["text"]
        assert hashlib.sha256(note["captured"].encode()).hexdigest() == note["captured_sha256"]
        assert request("/api/item-stars", "POST", {"schemaVersion": 1, "key": ITEM, "starred": False})[0] == 200
        assert request("/api/item-stars?" + urlencode({"key": ITEM}))[1]["starred"] is False
        assert sql_rows(path, "SELECT * FROM mark_notes WHERE subject_id=?", (CC + "@msg_1",))[0]["text"] == "A note that survives unstar."
        no_legacy(settings)


def test_pre_migration_http_503_and_prefixed_rename_and_writer_result(tmp_path, monkeypatch):
    with pane(tmp_path, monkeypatch, migrated=False) as (path, settings, _, request, _captures):
        routes = ["/api/marks/" + kind for kind in KINDS]
        routes[0] += "?" + urlencode({"session": "claude:" + CC})
        routes += ["/api/pins", "/api/showcase", "/api/bookmarks", "/api/session-notes",
                   "/api/item-stars", "/api/view/roots"]
        for route in routes:
            code, reply, headers = request(route)
            assert code == 503 and reply["status"] == "mark_migration_pending", (route, code, reply)
            assert {k.lower(): v for k, v in headers.items()}["retry-after"] == "5"
        rename = {"schemaVersion": 1, "backend": "antigravity", "uuid": AGY[4:], "name": "A Neon name"}
        code, reply, headers = request("/api/claude/rename", "POST", rename)
        assert code == 503 and reply["status"] == "mark_migration_pending"
        assert {k.lower(): v for k, v in headers.items()}["retry-after"] == "5"
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO mark_meta VALUES ('migrated_at',?,?)", (str(T0), T0))
        assert request("/api/claude/rename", "POST", rename)[0] == 200
        assert sql_rows(path, "SELECT subject,value FROM mark_marks WHERE kind='name'") == [
            {"subject": "session:" + AGY, "value": "A Neon name"}]
        assert request("/api/claude/rename", "POST", {
            **rename, "backend": "claude", "uuid": UUID, "name": "A Claude name"})[0] == 200
        assert {r["subject"] for r in sql_rows(path, "SELECT subject FROM mark_marks WHERE kind='name'")} == {
            "session:" + CC, "session:" + AGY}
        assert request("/api/claude/first-messages")[0] == 200
        no_legacy(settings)
        # An inert sealed CLI supplies a typed WriterResult; no native/provider call.
        import note_writer
        parts = [{"kind": k, "authorship_source": "writer_structured", "text": text, "source_refs": []}
                 for k, text in (("dan", "My exact words."), ("summary", "An agent summary."), ("overview", "An overview."))]
        result = {"schema_version": 1, "outcome": "written", "reply_blocks": ["My exact words."],
                  "note_parts": parts, "feedback": [], "omissions": [], "diagnostics": []}
        native = [
            {"type": "system", "subtype": "init", "apiKeySource": "none", "tools": [], "mcp_servers": [],
             "model": "claude-opus-5-5"},
            {"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(result),
             "usage": {"input_tokens": 1, "output_tokens": 1}}]
        cli = tmp_path / "inert-writer"
        cli.write_text("#!" + sys.executable + "\nimport sys\nsys.stdin.read()\n"
                       + "\n".join("print(" + repr(json.dumps(frame)) + ")" for frame in native) + "\n",
                       encoding="utf-8")
        cli.chmod(0o700)
        @contextmanager
        def gate(**kwargs):
            yield
        route = note_writer.WriterRoute(MappingProxyType({"label": "fixture", "config_dir": str(tmp_path / "writer-config")}))
        output = note_writer.write("Return the typed note result.", "The fixture material.",
                                   "claude-opus-5-5", "high", cli=str(cli), route=route, gate=gate,
                                   workdir=tmp_path / "writer", base_env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]})
        assert output["note_parts"] == parts


def test_session_names_bare_uuid_reader_contract(tmp_path, monkeypatch):
    path, settings = scenario(tmp_path, monkeypatch)
    monkeypatch.syspath_prepend(str(ROOT / "transcription-pane"))
    hub_fixture.bind(path)
    from claude_launch import SessionNames
    names = SessionNames()
    names.set(UUID, "Manager-Session-901", manager_session="901")
    no_legacy(settings)  # Baseline stores a bare UUID in session-names.json.
    # A2, verbatim boundary requirements: native bare-UUID-keyed readers.
    assert SessionNames().all()[UUID] == "Manager-Session-901"
    assert SessionNames().manager_sessions()[UUID] == "901"
    assert SessionNames().get(UUID) == SessionNames().get("cc-" + UUID) == "Manager-Session-901"
    assert SessionNames().manager_session(UUID) == "901"
    assert sql_rows(path, "SELECT subject,value FROM mark_marks WHERE kind='name'") == [
        {"subject": "session:cc-" + UUID, "value": "Manager-Session-901"}]
    names.set("cc-" + UUID, "A renamed Manager")
    assert names.all()[UUID] == "A renamed Manager" and names.manager_sessions()[UUID] == "901"
    no_legacy(settings)


def test_c8_note_versions_and_structured_parts_over_http(tmp_path, monkeypatch):
    with pane(tmp_path, monkeypatch) as (path, settings, _, request, _captures):
        base = "One base line.\nAnother line.\n"
        left = "A left edit.\nAnother line.\n"
        right = "A conflicting right edit.\nAnother line.\n"
        set_kind(request, "session-notes", {SESSION: {"text": base, "base": "", "operationId": "first save"}})
        set_kind(request, "session-notes", {SESSION: {"text": left, "base": base, "operationId": "left save"}})
        reply = set_kind(request, "session-notes", {SESSION: {"text": right, "base": base, "operationId": "right save"}})
        no_legacy(settings)  # Baseline: C8 writes app-marks/recovery/.
        assert reply["outcome"] in ("displaced", "keptBoth")  # Domain name / preserved C8 wire name.
        code, versions, _ = request("/api/marks/session-notes?" + urlencode({"key": SESSION, "versions": 1}))
        assert code == 200 and {base, left, right} <= {v["text"] for v in versions["versions"]}
        assert sql_rows(path, "SELECT * FROM mark_history WHERE operation_id='right save'")
        parts = [{"kind": k, "authorship_source": "writer_structured", "text": t, "source_refs": []}
                 for k, t in (("dan", "His complete words.\n"), ("summary", "The separate agent summary."))]
        text = "".join(p["text"] for p in parts)
        set_kind(request, "session-notes", {SESSION: {"text": text, "parts": parts,
            "base": versions["current"], "operationId": "structured save"}})
        row = sql_rows(path, "SELECT * FROM mark_notes WHERE subject_kind='session' AND subject_id=?", (CC,))[0]
        actual = sql_rows(path, "SELECT * FROM mark_note_parts WHERE note_id=? ORDER BY seq", (row["id"],))
        assert row["text"] == text
        assert [(p["kind"], p["authorship_source"], p["text"]) for p in actual] == [
            (p["kind"], p["authorship_source"], p["text"]) for p in parts]
        assert request("/api/session-notes?" + urlencode({"key": SESSION, "versions": 1}))[0] == 200
        no_legacy(settings)
