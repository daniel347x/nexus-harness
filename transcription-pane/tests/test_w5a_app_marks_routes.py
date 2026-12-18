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
import time
from types import MappingProxyType
from urllib.parse import urlencode

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import (AGY, CC, OC, T0, UUID, scenario, seed_view, sql_rows)
import hub_fixture  # noqa: E402  (the private migrated store every reader opens)

SESSION = "session:claude:" + CC
ITEM = "item:claude:" + CC + "@msg_1"
WIRE_ITEM = "item:" + CC + "@msg_1"
OTHER = "item:claude:" + CC + "@msg_2"
WIRE_OTHER = "item:" + CC + "@msg_2"
KINDS = ("round-reads", "view-saved", "model-choices", "item-tags", "stars",
         "showcase", "bookmarks", "session-notes", "view-roots", "item-favorites")

TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-0123456789abcdef"
EMAIL = "dan@example.test"  # fixture only, never Dan's configuration
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-1"


def access_token():
    """One locally signed RS256 Access token for the configured Dan identity, with no network."""
    now = int(time.time())
    payload = {"aud": [AUD], "iss": "https://" + TEAM, "email": EMAIL, "iat": now, "nbf": now,
               "exp": now + 600, "type": "app", "sub": "fixture-user"}
    return jwt.encode(payload, RSA_KEY, algorithm="RS256", headers={"kid": KID})


def verifier():
    """The real Cloudflare verifier over the fixture's own published key, no network."""
    from cloudflare_access import AccessVerifier
    jwks = {"keys": [{**json.loads(RSAAlgorithm.to_jwk(RSA_KEY.public_key())), "kid": KID,
                      "alg": "RS256", "use": "sig"}]}
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda url: jwks)


def dan_door():
    return {"Cf-Access-Jwt-Assertion": access_token()}


class RoomDouble:
    """Room.session facts for the rename route: the recorded rows only."""

    def __init__(self):
        self.sessions = {}

    def session(self, sid):
        row = self.sessions.get(sid)
        return {"ok": True, "data": dict(row)} if row is not None else {"ok": False, "error": {"code": "not_found"}}


def no_legacy(tmp_path):
    library = Path(tmp_path) / "library"
    for root in (library / "app-marks", library / "item-favorites"):
        files = list(root.rglob("*")) if root.exists() else []
        assert not [p for p in files if p.is_file()], (
            "The HTTP mark path must not create legacy JSON, recovery, or body files", root)


@contextmanager
def pane(tmp_path, monkeypatch, *, migrated=True):
    from engine import identity
    for name in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    ns_link = tmp_path / "ns_oc-manager-app"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to("cgroup:[4026531835]")
    cgroup = tmp_path / "cg_oc-manager-app"
    cgroup.write_text("0::/system.slice/oc-manager-app.service\n", encoding="utf-8")
    ownership = tmp_path / "f4_ownership.toml"
    ownership.write_text(
        'message_key_families = []\n\n'
        '[[extension_fillers]]\n'
        'piece = "F4"\n'
        'factory = "engine.app.fillers:build_f4_fillers"\n'
        'interfaces = ["X14"]\n'
        'store_modules = []\n\n'
        '[[non_session_actors]]\n'
        'id = "app:oc-manager-app"\n'
        'kind = "app"\n'
        'unit = "oc-manager-app.service"\n'
        'acts = ["own_failure", "mail", "close", "seal", "reopen", "pause", "pairing", "new_manager", "resume"]\n',
        encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cgroup)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", ownership)
    path, settings = scenario(tmp_path, monkeypatch, migrated=migrated)
    monkeypatch.syspath_prepend(str(ROOT / "transcription-pane"))
    # The private store every reader opens. A pre-migration fixture keeps the mark gate closed (only the
    # unrelated program-records migration is admitted).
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
    httpd.access_verifier = verifier()
    httpd.room = RoomDouble()
    monkeypatch.setattr(server, "_first_messages", FirstMessages(path=tmp_path / "first-messages.json",
                                                                 lock_path=tmp_path / "first-messages.lock"))
    reads = RoundReads(clock=lambda: T0)
    httpd.marks = marks.Registry({
        "round-reads": marks.RoundReadsKind(reads),
        "stars": marks.StarsKind(httpd.session_pins),
        "showcase": marks.ShowcaseKind(httpd.showcase),
        "bookmarks": marks.BookmarksKind(httpd.bookmarks),
        "session-notes": marks.SessionNotesKind(httpd.session_notes),
        "view-roots": marks.ViewRootsKind(httpd.view_roots),
        "item-favorites": marks.ItemFavoritesKind(httpd.item_stars)})
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    def request(route, method="GET", data=None, door=None):
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
        try:
            payload = json.dumps(data).encode() if data is not None else None
            headers = {"Content-Type": "application/json"} if payload is not None else {}
            if (method != "GET" if door is None else door):
                headers.update(dan_door())
            conn.request(method, route, body=payload, headers=headers)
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
        no_legacy(tmp_path)  # Baseline: the old bookmark POST creates JSON.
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
        assert request("/api/session-notes", "POST", {"schemaVersion": 1, "key": SESSION,
                                                    "text": "Legacy alias note.", "base": "A saved session note."})[0] == 200
        assert request("/api/item-stars")[0] == 200
        assert WIRE_ITEM in request("/api/item-stars")[1]["stars"]
        assert request("/api/view/roots")[0] == 200  # The baseline's actual legacy alias.
        for alias, key in (("/api/showcase", "program:W5AS03"), ("/api/bookmarks", "program:W5AB03"),
                           ("/api/pins", "program:W5AP02")):
            assert request(alias, "POST", {"schemaVersion": 1, "key": key, "pinned": True})[0] == 200
        no_legacy(tmp_path)


def test_saved_and_recent_views_independent_notes(tmp_path, monkeypatch):
    with pane(tmp_path, monkeypatch) as (path, settings, _, request, _captures):
        view_id = seed_view(path)
        hub_fixture.bind(path)  # the views read the private store directly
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
        no_legacy(tmp_path)


def test_round_reads_and_item_favorites_end_to_end(tmp_path, monkeypatch):
    with pane(tmp_path, monkeypatch) as (path, settings, _, request, _captures):
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO mark_meta VALUES ('round_reads_since',?,?)", (str(T0 - 50), T0))
        # Round-reads reads the store itself, so the raw baseline above is what the next request answers.
        hub_fixture.bind(path)
        other = "item:claude:" + CC + "@msg_2"
        code, read, _ = request("/api/marks/round-reads", "POST",
            {"schemaVersion": 1, "session": "claude:" + CC, "set": {ITEM: True, other: False}})
        assert code == 200, read
        no_legacy(tmp_path)  # Baseline: round-reads writes the old shard/baseline.
        assert read["since"] == T0 - 50
        assert read["reads"][WIRE_ITEM]["read"] is True and read["reads"][WIRE_OTHER]["read"] is False
        assert request("/api/marks/round-reads", "POST",
            {"schemaVersion": 1, "session": "claude:" + CC, "set": {ITEM: None}})[0] == 200
        final = request("/api/marks/round-reads?" + urlencode({"session": "claude:" + CC}))[1]
        assert WIRE_ITEM not in final["reads"] and final["reads"][WIRE_OTHER]["read"] is False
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
        no_legacy(tmp_path)


def test_fresh_store_routes_and_prefixed_rename_and_writer_result(tmp_path, monkeypatch):
    """O4 removed the pre-migration 503 gate: a fresh store answers 200 without migrated_at, and rename + writer stay exact."""
    with pane(tmp_path, monkeypatch) as (path, settings, httpd, request, _captures):
        assert not sql_rows(path, "SELECT * FROM mark_meta WHERE key='migrated_at'")
        httpd.room.sessions.update({AGY: {"id": AGY, "engine": "antigravity"}, CC: {"id": CC, "engine": "claude"}})
        routes = ["/api/marks/" + kind for kind in KINDS]
        routes[0] += "?" + urlencode({"session": "claude:" + CC})
        routes += ["/api/pins", "/api/showcase", "/api/bookmarks", "/api/session-notes",
                   "/api/item-stars", "/api/view/roots"]
        for route in routes:
            code, reply, _headers = request(route)
            assert code == 200, (route, code, reply)
        rename = {"schemaVersion": 1, "targetRef": AGY, "name": "A Neon name"}
        assert request("/api/claude/rename", "POST", rename)[0] == 200
        assert sql_rows(path, "SELECT subject,value FROM mark_marks WHERE kind='name'") == [
            {"subject": "session:" + AGY, "value": "A Neon name"}]
        assert request("/api/claude/rename", "POST", {
            "schemaVersion": 1, "targetRef": CC, "name": "A Claude name"})[0] == 200
        assert {r["subject"] for r in sql_rows(path, "SELECT subject FROM mark_marks WHERE kind='name'")} == {
            "session:" + CC, "session:" + AGY}
        assert request("/api/claude/first-messages")[0] == 200
        no_legacy(tmp_path)
        # An injectable admitted start supplies a typed WriterResult; no unrowed claude -p child or native call.
        import note_writer
        parts = [{"kind": k, "authorship_source": "writer_structured", "text": text, "source_refs": []}
                 for k, text in (("dan", "My exact words."), ("summary", "An agent summary."), ("overview", "An overview."))]
        result = {"schema_version": 1, "outcome": "written", "reply_blocks": ["My exact words."],
                  "note_parts": parts, "feedback": [], "omissions": [], "diagnostics": []}

        def admitted(**kwargs):
            return note_writer.AdmittedReply(
                text=json.dumps(result), session=CC, generation=1,
                model="claude-opus-5-5", account="fixture",
                usage={"input_tokens": 1, "output_tokens": 1})

        output = note_writer.write("Return the typed note result.", "The fixture material.",
                                   "claude-opus-5-5", "high", start=admitted)
        assert output["note_parts"] == parts


def test_new_manager_launch_names_the_session_its_start_returned(tmp_path, monkeypatch):
    """New Manager's name lands as the name mark of the session the start returned, through SessionNames."""
    with pane(tmp_path, monkeypatch) as (path, settings, httpd, request, _captures):
        starts = []

        def start(**kwargs):
            starts.append(kwargs)
            return {"session": CC, "seat": "role:primary", "seat_number": 440}

        httpd.manager_start = start
        launch = {"schemaVersion": 1, "operationId": "op-440", "engine": "claude",
                  "model": "claude-opus-5-5", "effort": "xhigh", "name": "Manager-Session-440",
                  "opening": "Read the Manager Sessions description."}
        code, reply, _headers = request("/api/launch-manager", "POST", launch)
        assert code == 200, reply
        assert reply["sid"] == CC and len(starts) == 1
        assert sql_rows(path, "SELECT subject,value FROM mark_marks WHERE kind='name'") == [
            {"subject": "session:" + CC, "value": "Manager-Session-440"}]
        # A start that names no session leaves no name mark anywhere.
        httpd.manager_start = lambda **kwargs: {"session": None}
        code, reply, _headers = request("/api/launch-manager", "POST", {**launch, "operationId": "op-none",
                                                                          "name": "Never written"})
        assert code == 200, reply
        assert [r["value"] for r in sql_rows(path, "SELECT value FROM mark_marks WHERE kind='name'")] == [
            "Manager-Session-440"]


def test_session_names_bare_uuid_reader_contract(tmp_path, monkeypatch):
    path, settings = scenario(tmp_path, monkeypatch)
    monkeypatch.syspath_prepend(str(ROOT / "transcription-pane"))
    hub_fixture.bind(path)
    from claude_launch import SessionNames
    names = SessionNames()
    names.set(CC, "Manager-Session-901", manager_session="901")
    no_legacy(tmp_path)  # Baseline stores a bare UUID in session-names.json.
    # A2, verbatim boundary requirements: native bare-UUID-keyed readers.
    assert SessionNames().all()[UUID] == "Manager-Session-901"
    assert SessionNames().manager_sessions()[UUID] == "901"
    assert SessionNames().get(CC) == "Manager-Session-901"
    assert SessionNames().get(UUID) is None  # a bare UUID is refused by name, never guessed to an engine
    with pytest.raises(ValueError):
        SessionNames().manager_session(UUID)
    assert SessionNames().manager_session(CC) == "901"
    assert sql_rows(path, "SELECT subject,value FROM mark_marks WHERE kind='name'") == [
        {"subject": "session:cc-" + UUID, "value": "Manager-Session-901"}]
    names.set(CC, "A renamed Manager")
    assert names.all()[UUID] == "A renamed Manager" and names.manager_sessions()[UUID] == "901"
    no_legacy(tmp_path)


def test_c8_note_versions_and_structured_parts_over_http(tmp_path, monkeypatch):
    with pane(tmp_path, monkeypatch) as (path, settings, _, request, _captures):
        base = "One base line.\nAnother line.\n"
        left = "A left edit.\nAnother line.\n"
        right = "A conflicting right edit.\nAnother line.\n"
        set_kind(request, "session-notes", {SESSION: {"text": base, "base": "", "operationId": "first save"}})
        set_kind(request, "session-notes", {SESSION: {"text": left, "base": base, "operationId": "left save"}})
        reply = set_kind(request, "session-notes", {SESSION: {"text": right, "base": base, "operationId": "right save"}})
        no_legacy(tmp_path)  # Baseline: C8 writes app-marks/recovery/.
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
        no_legacy(tmp_path)
