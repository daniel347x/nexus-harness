"""Regression proofs for the 4 Category B1 mark-route bugs surfaced by [ap:H7FFO6] under [ap:S0FGFP].

B1-1: server._marks pre-populated Registry shares server store instances and ViewRootsKind metadata reader.
B1-2: Handler._pins_route (/api/pins) uses I-3 attested SessionPins, program-only retention, and Keep 200 no-op.
B1-3: Showcase.apply_batch/_set_change normalize incoming keys to engine-free wire keys and commit clears in SQLite.
B1-4: SessionNotes._native accepts both wire and engine-prefixed session keys; set_note returns the saved entry.
"""
from __future__ import annotations

from contextlib import contextmanager
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time
from urllib.parse import quote

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import Clock, scenario, sql_rows  # noqa: E402

from engine import identity  # noqa: E402
from engine.mark.addresses import to_canonical, to_wire  # noqa: E402
import marks  # noqa: E402
from oc_pins import SessionPins  # noqa: E402
import server  # noqa: E402
from session_notes import SessionNotes  # noqa: E402
from showcase import Showcase  # noqa: E402

PROGRAM = "program:ABC123"
OTHER_PROGRAM = "program:XYZ789"
CLAUDE_SID = "cc-11111111-2222-4333-8444-555555555555"
SUBAGENT_SID = CLAUDE_SID + "/agent-a1bc_2-x"
OPENCODE_SID = "ses_abcdef123456"
AGY_SID = "agy-22222222-3333-4444-8555-666666666666"

CLAUDE_PREFIXED = "session:claude:" + CLAUDE_SID
CLAUDE_WIRE = "session:" + CLAUDE_SID
SUBAGENT_PREFIXED = "session:claude:" + SUBAGENT_SID
SUBAGENT_WIRE = "session:" + SUBAGENT_SID
OPENCODE_PREFIXED = "session:opencode:" + OPENCODE_SID
OPENCODE_WIRE = "session:" + OPENCODE_SID
AGY_PREFIXED = "session:antigravity:" + AGY_SID
AGY_WIRE = "session:" + AGY_SID

TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-0123456789abcdef"
EMAIL = "dan@example.test"  # fixture only, never Dan's configuration
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-1"


def _access_token() -> str:
    now = int(time.time())
    payload = {
        "aud": [AUD],
        "iss": "https://" + TEAM,
        "email": EMAIL,
        "iat": now,
        "nbf": now,
        "exp": now + 600,
        "type": "app",
        "sub": "fixture-user",
    }
    return jwt.encode(payload, RSA_KEY, algorithm="RS256", headers={"kid": KID})


def _verifier():
    from cloudflare_access import AccessVerifier

    jwks = {
        "keys": [
            {
                **json.loads(RSAAlgorithm.to_jwk(RSA_KEY.public_key())),
                "kid": KID,
                "alg": "RS256",
                "use": "sig",
            }
        ]
    }
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda url: jwks)


def _dan_door() -> dict[str, str]:
    return {"Cf-Access-Jwt-Assertion": _access_token()}


def _setup_attested_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, attest: bool = True) -> None:
    tmp_path.mkdir(parents=True, exist_ok=True)
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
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
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", ownership)
    ns_link = tmp_path / "ns_oc-manager-app"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to("cgroup:[4026531835]")
    cgroup = tmp_path / "cg_oc-manager-app"
    cgroup.write_text(
        "0::/system.slice/oc-manager-app.service\n" if attest else "0::/user.slice/user-1000.slice\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cgroup)


@contextmanager
def _pane_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    attest: bool = True,
    use_default_marks: bool = False,
    clock: Clock | None = None,
):
    _setup_attested_app(tmp_path, monkeypatch, attest=attest)
    db_path, _settings = scenario(tmp_path, monkeypatch)
    clk = clock or Clock(now=1700000000.0, step=1.0)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.access_verifier = _verifier()
    stores: dict[str, object] = {}
    if not use_default_marks:
        pins = SessionPins(clock=clk)
        showcase = Showcase(clock=clk)
        notes = SessionNotes(clock=clk)
        httpd.session_pins = pins
        httpd.showcase = showcase
        httpd.session_notes = notes
        httpd.marks = marks.Registry({
            "stars": marks.StarsKind(pins),
            "showcase": marks.ShowcaseKind(showcase),
            "session-notes": marks.SessionNotesKind(notes),
        })
        stores = {"stars": pins, "showcase": showcase, "session-notes": notes}
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()

    def request(
        route: str,
        method: str = "GET",
        data=None,
        *,
        door: bool | None = None,
        content_type: str | None = "application/json",
    ):
        payload = json.dumps(data).encode("utf-8") if data is not None else None
        headers: dict[str, str] = {}
        if method != "GET" if door is None else door:
            headers.update(_dan_door())
        if payload is not None and content_type is not None:
            headers["Content-Type"] = content_type
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=15)
        try:
            conn.request(method, route, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
        finally:
            conn.close()

    try:
        yield db_path, httpd, request, stores, clk
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive(), "ephemeral HTTP server did not stop"


# --------------------------------------------------------------------------- B1-1


def test_b1_1_server_registry_wraps_shared_stores_and_metadata():
    """server._marks must wrap the server's actual store instances and ViewRootsKind metadata reader."""
    registry = server._marks
    assert isinstance(registry.kind("stars").store, SessionPins)
    assert registry.kind("stars").store is server._session_pins
    assert registry.kind("showcase").store is server._showcase
    assert registry.kind("bookmarks").store is server._bookmarks
    assert registry.kind("session-notes").store is server._session_notes
    assert registry.kind("view-roots").store is server._view_roots
    assert registry.kind("view-roots").metadata is not None
    assert registry.kind("item-favorites").store is server._item_stars
    assert set(marks.KINDS) == {
        "round-reads",
        "view-saved",
        "model-choices",
        "item-tags",
        "stars",
        "showcase",
        "bookmarks",
        "session-notes",
        "view-roots",
        "item-favorites",
    }
    descriptors = registry.descriptors()
    assert set(descriptors["kinds"]) == set(marks.KINDS)


def test_b1_1_production_default_registry_serves_view_roots_describe_over_http(tmp_path, monkeypatch):
    """POST /api/marks/view-roots op='describe' succeeds through production server._marks."""
    calls: list[tuple[str, str, dict]] = []

    class FakeGlimpseClient:
        def call(self, family, verb, params):
            calls.append((family, verb, dict(params)))
            return {"root": {"name": "Production Dock Root", "note": "First line\nSecond line"}}

    monkeypatch.setattr(server, "GlimpseClient", FakeGlimpseClient)

    with _pane_server(tmp_path, monkeypatch, use_default_marks=True) as (_db, _httpd, request, _stores, _clk):
        visit = {
            "schemaVersion": 1,
            "op": "visit",
            "key": "node:ap:ROOTB1",
            "root": {
                "id": 1,
                "root": True,
                "kind": "node",
                "handle": "[ap:ROOTB1]",
                "how": "node",
                "name": None,
                "from": "outside",
            },
            "device": "desktop",
        }
        status, visited = request("/api/marks/view-roots", "POST", visit)
        assert status == 200, visited
        root_key = visited["opened"]["key"]

        # Loopback without Dan door is still refused on Class C write routes.
        denied_status, denied = request(
            "/api/marks/view-roots",
            "POST",
            {"schemaVersion": 1, "op": "describe", "keys": [root_key]},
            door=False,
        )
        assert denied_status == 403 and denied["status"] == "dan_door_required"

        # With Dan door, production server._marks supplies _view_root_metadata(GlimpseClient).
        status, described = request(
            "/api/marks/view-roots",
            "POST",
            {"schemaVersion": 1, "op": "describe", "keys": [root_key]},
        )
        assert status == 200, described
        assert calls == [
            (
                "node",
                "scry",
                {"root_handle": "[ap:ROOTB1]", "depth": 0, "size_limit": 1, "allow_anchor_dock": True},
            )
        ]
        card = described["entries"]["view:" + root_key]
        assert card["rootTitle"] == "Production Dock Root"
        assert card["rootDescription"] == "First line"
        assert card["root"]["metadataVersion"] == 1


# --------------------------------------------------------------------------- B1-2


def test_b1_2_pins_route_keep_noop_retention_and_injected_store(tmp_path, monkeypatch):
    """POST /api/pins routes through SessionPins: Keep on unstarred/retained is 200 no-op; retention is program-only."""
    clock = Clock(now=2000.0, step=10.0)
    with _pane_server(tmp_path, monkeypatch, clock=clock) as (db_path, _httpd, request, stores, _clk):
        # 1. Keep on never-starred program or session -> HTTP 200 no-op (never 503, never invents star).
        for key in (PROGRAM, CLAUDE_PREFIXED, CLAUDE_WIRE):
            status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": key, "mark": "keep"})
            assert (status, reply) == (200, {"schemaVersion": 1, "pins": {}}), (key, status, reply)

        # 2. Star program -> honors injected SessionPins clock; Keep sets mark; unstar retains program + retained_keep.
        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": PROGRAM, "pinned": True})
        assert status == 200, reply
        prog_pinned_at = reply["pins"][PROGRAM]["pinned_at"]
        assert prog_pinned_at == 2030.0  # 3 prior keep no-op ticks (2000/2010/2020) + this set_mark (2030)

        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": PROGRAM, "mark": "keep"})
        assert status == 200 and reply["pins"][PROGRAM] == {"pinned_at": prog_pinned_at, "mark": "keep"}

        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": PROGRAM, "pinned": False})
        assert status == 200 and reply["pins"] == {}
        prog_rows = sql_rows(
            db_path,
            "SELECT set_at, cleared_at, meta_json FROM mark_marks WHERE subject=? AND kind='star'",
            (to_canonical(PROGRAM),),
        )
        assert len(prog_rows) == 1 and prog_rows[0]["cleared_at"] is not None
        assert json.loads(prog_rows[0]["meta_json"]).get("retained_keep") is True

        # 3. Keep on RETAINED (unstarred) program -> HTTP 200 no-op, NOT HTTP 503!
        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": PROGRAM, "mark": "keep"})
        assert status == 200 and reply["pins"] == {}, reply

        # 4. Re-starring retained program restores original pinned_at AND retained_keep.
        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": PROGRAM, "pinned": True})
        assert status == 200 and reply["pins"][PROGRAM] == {"pinned_at": prog_pinned_at, "mark": "keep"}

        # Clearing keep on active star keeps star intact.
        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": PROGRAM, "mark": None})
        assert status == 200 and reply["pins"][PROGRAM] == {"pinned_at": prog_pinned_at}

        # 5. Session star -> Keep -> unstar must pass retain=False (NO retained_keep, fresh pinned_at on restar).
        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": CLAUDE_PREFIXED, "pinned": True})
        assert status == 200 and CLAUDE_WIRE in reply["pins"]
        first_session_ts = reply["pins"][CLAUDE_WIRE]["pinned_at"]

        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": CLAUDE_PREFIXED, "mark": "keep"})
        assert status == 200 and reply["pins"][CLAUDE_WIRE]["mark"] == "keep"

        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": CLAUDE_PREFIXED, "pinned": False})
        assert status == 200 and CLAUDE_WIRE not in reply["pins"]
        sess_rows = sql_rows(
            db_path,
            "SELECT cleared_at, meta_json FROM mark_marks WHERE subject=? AND kind='star'",
            (to_canonical(CLAUDE_PREFIXED),),
        )
        assert len(sess_rows) == 1 and sess_rows[0]["cleared_at"] is not None
        assert json.loads(sess_rows[0]["meta_json"]).get("retained_keep") is None

        # Re-starring session gets a fresh timestamp and does NOT resurrect old keep.
        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": CLAUDE_WIRE, "pinned": True})
        assert status == 200
        restored_sess = reply["pins"][CLAUDE_WIRE]
        assert restored_sess["pinned_at"] > first_session_ts
        assert "mark" not in restored_sess

        # Parity with GET /api/pins and GET /api/marks/stars.
        get_pins_status, get_pins = request("/api/pins")
        get_stars_status, get_stars = request("/api/marks/stars")
        assert get_pins_status == 200 and get_stars_status == 200
        assert get_pins["pins"] == get_stars["entries"] == stores["stars"].all()


def test_b1_2_pins_route_enforces_door_i3_attestation_and_schema(tmp_path, monkeypatch):
    """/api/pins enforces Dan door, I-3 app:* attestation, exact schema, and 502 on missing store."""
    # Unattested process with a valid Dan door must be refused 403 not_attested (I-3 never bypassed).
    with _pane_server(tmp_path / "unattested", monkeypatch, attest=False) as (_db, _httpd, request, _stores, _clk):
        status, reply = request("/api/pins", "POST", {"schemaVersion": 1, "key": PROGRAM, "pinned": True})
        assert status == 403 and reply["status"] == "not_attested", (status, reply)

    with _pane_server(tmp_path / "attested", monkeypatch, attest=True) as (_db, _httpd, request, _stores, _clk):
        # Missing Dan door on POST -> 403 dan_door_required.
        status, reply = request(
            "/api/pins",
            "POST",
            {"schemaVersion": 1, "key": PROGRAM, "pinned": True},
            door=False,
        )
        assert status == 403 and reply["status"] == "dan_door_required"

        # Malformed payloads and bad keys -> 400 schema without writing.
        for bad in (
            {"key": PROGRAM, "pinned": True},
            {"schemaVersion": 2, "key": PROGRAM, "pinned": True},
            {"schemaVersion": 1, "key": PROGRAM, "pinned": True, "mark": "keep"},
            {"schemaVersion": 1, "key": PROGRAM, "mark": "other"},
            {"schemaVersion": 1, "key": "program:bad", "pinned": True},
            {"schemaVersion": 1, "key": "session:claude:cc-not-a-uuid", "pinned": True},
        ):
            status, reply = request("/api/pins", "POST", bad)
            assert (status, reply["status"]) == (400, "schema"), (bad, status, reply)

        assert request("/api/pins?x=1")[0] == 400
        assert request("/api/pins", "PUT", {"schemaVersion": 1, "key": PROGRAM, "pinned": True})[0] == 405
        assert request("/api/pins", "POST", {"schemaVersion": 1, "key": PROGRAM, "pinned": True}, content_type="text/plain")[0] == 403
        assert request("/api/pins")[1]["pins"] == {}

        # Missing engine store fails closed with 502 read-failure (never silently empty).
        monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "missing-engine"))
        miss_status, miss_reply = request("/api/pins")
        assert miss_status == 502 and miss_reply["status"] == "read-failure", (miss_status, miss_reply)


# --------------------------------------------------------------------------- B1-3


@pytest.mark.parametrize(
    ("prefixed", "wire"),
    [
        (CLAUDE_PREFIXED, CLAUDE_WIRE),
        (SUBAGENT_PREFIXED, SUBAGENT_WIRE),
        (OPENCODE_PREFIXED, OPENCODE_WIRE),
        (AGY_PREFIXED, AGY_WIRE),
    ],
)
def test_b1_3_showcase_apply_batch_normalizes_keys_keeps_pinned_at_and_clears_sqlite(
    tmp_path, monkeypatch, prefixed, wire
):
    """Showcase.apply_batch normalizes engine-prefixed keys so repeat sets don't duplicate/clobber and clears hit SQLite."""
    clock = Clock(now=3000.0, step=5.0)
    with _pane_server(tmp_path, monkeypatch, clock=clock) as (db_path, _httpd, request, stores, _clk):
        # 1. Pin via legacy /api/showcase with engine-prefixed key.
        status, legacy = request("/api/showcase", "POST", {"schemaVersion": 1, "key": prefixed, "pinned": True})
        assert status == 200 and list(legacy["showcase"]) == [wire], legacy
        original_ts = legacy["showcase"][wire]["pinned_at"]
        rev_before = request("/api/marks/showcase")[1]["revision"]

        # 2. Repeat-pin via /api/marks/showcase with engine-prefixed key -> no duplicate key, no pinned_at clobber.
        status, repeat = request(
            "/api/marks/showcase",
            "POST",
            {"schemaVersion": 1, "operationId": "b1-3-repeat", "set": {prefixed: {}}},
        )
        assert status == 200, repeat
        assert repeat["operation"]["status"] == "confirmed"
        assert list(repeat["entries"]) == [wire]
        assert repeat["entries"][wire]["pinned_at"] == original_ts
        assert repeat["operation"]["keys"][prefixed] == {
            "prior": {"pinned_at": original_ts},
            "result": {"pinned_at": original_ts},
            "status": "confirmed",
        }
        assert repeat["revision"] == rev_before
        assert repeat["entries"] == request("/api/showcase")[1]["showcase"]

        # 3. Clear via /api/marks/showcase with engine-prefixed key -> actually clears in SQLite!
        status, cleared = request(
            "/api/marks/showcase",
            "POST",
            {"schemaVersion": 1, "operationId": "b1-3-clear", "set": {prefixed: None}},
        )
        assert status == 200, cleared
        assert cleared["operation"]["status"] == "confirmed"
        assert cleared["entries"] == {}
        assert cleared["operation"]["keys"][prefixed] == {
            "prior": {"pinned_at": original_ts},
            "result": None,
            "status": "confirmed",
        }
        assert cleared["revision"] != rev_before
        assert request("/api/showcase")[1]["showcase"] == {}
        assert request("/api/marks/showcase")[1]["entries"] == {}
        rows = sql_rows(
            db_path,
            "SELECT cleared_at FROM mark_marks WHERE subject=? AND kind='showcase'",
            (to_canonical(prefixed),),
        )
        assert len(rows) == 1 and rows[0]["cleared_at"] is not None

        # 4. Set from empty via /api/marks/showcase with engine-prefixed key -> entries emit canonical wire key only.
        status, fresh = request(
            "/api/marks/showcase",
            "POST",
            {"schemaVersion": 1, "operationId": "b1-3-set", "set": {prefixed: {}}},
        )
        assert status == 200, fresh
        assert list(fresh["entries"]) == [wire]
        fresh_ts = fresh["entries"][wire]["pinned_at"]
        assert fresh["operation"]["keys"][prefixed] == {
            "prior": None,
            "result": {"pinned_at": fresh_ts},
            "status": "confirmed",
        }
        assert fresh["entries"] == request("/api/showcase")[1]["showcase"]

        # 5. Repeat-set with wire key preserves pinned_at; clear with wire key clears SQLite.
        status, repeat_wire = request(
            "/api/marks/showcase",
            "POST",
            {"schemaVersion": 1, "set": {wire: {}}},
        )
        assert status == 200 and repeat_wire["entries"] == {wire: {"pinned_at": fresh_ts}}
        status, clear_wire = request(
            "/api/marks/showcase",
            "POST",
            {"schemaVersion": 1, "set": {wire: None}},
        )
        assert status == 200 and clear_wire["entries"] == {}
        assert stores["showcase"].all() == {}


def test_b1_3_showcase_mixed_set_and_clear_in_single_batch(tmp_path, monkeypatch):
    """A single Showcase.apply_batch containing prefixed set followed by wire clear commits cleanly to empty."""
    clock = Clock(now=4000.0, step=1.0)
    with _pane_server(tmp_path, monkeypatch, clock=clock) as (db_path, _httpd, _request, stores, _clk):
        showcase = stores["showcase"]
        batch = showcase.apply_batch([
            (CLAUDE_PREFIXED, showcase._set_change(CLAUDE_PREFIXED, True)),
            (CLAUDE_WIRE, showcase._set_change(CLAUDE_WIRE, False)),
        ])
        assert batch["published"] is True
        assert batch["entries"] == {}
        assert showcase.all() == {}
        rows = sql_rows(
            db_path,
            "SELECT cleared_at FROM mark_marks WHERE subject=? AND kind='showcase'",
            (to_canonical(CLAUDE_PREFIXED),),
        )
        assert len(rows) == 1 and rows[0]["cleared_at"] is not None


# --------------------------------------------------------------------------- B1-4


@pytest.mark.parametrize(
    ("prefixed", "wire", "native_id"),
    [
        (CLAUDE_PREFIXED, CLAUDE_WIRE, CLAUDE_SID),
        (SUBAGENT_PREFIXED, SUBAGENT_WIRE, SUBAGENT_SID),
        (OPENCODE_PREFIXED, OPENCODE_WIRE, OPENCODE_SID),
        (AGY_PREFIXED, AGY_WIRE, AGY_SID),
    ],
)
def test_b1_4_session_notes_wire_and_prefixed_round_trip_and_set_note(
    tmp_path, monkeypatch, prefixed, wire, native_id
):
    """SessionNotes._native handles wire and engine-prefixed keys; set_note returns the saved entry."""
    assert SessionNotes._native(prefixed) == native_id
    assert SessionNotes._native(wire) == native_id

    clock = Clock(now=5000.0, step=2.0)
    with _pane_server(tmp_path, monkeypatch, clock=clock) as (_db, _httpd, request, stores, _clk):
        notes = stores["session-notes"]

        # 1. set_note with engine-prefixed key must return the saved entry (never None).
        entry = notes.set_note(prefixed, "First note")
        assert entry is not None and entry["note"] == "First note"
        first_pinned = entry["pinned_at"]

        # 2. Emitted key from SessionNotes.all() / GET /api/marks/session-notes round-trips on POST, GET, versions.
        listed = notes.all()
        assert list(listed) == [wire]
        emitted_key = next(iter(listed))
        assert emitted_key == wire

        status, reply = request(
            "/api/marks/session-notes",
            "POST",
            {"schemaVersion": 1, "set": {emitted_key: {"note": "Second note"}}},
        )
        assert status == 200, reply
        assert reply["entries"][wire]["note"] == "Second note"
        assert reply["entries"][wire]["pinned_at"] == first_pinned

        status, legacy_reply = request(
            "/api/session-notes",
            "POST",
            {"schemaVersion": 1, "key": emitted_key, "note": "Third note"},
        )
        assert status == 200 and legacy_reply["notes"][wire]["note"] == "Third note"

        # 3. Direct get() and note_versions() work on both wire and prefixed keys.
        assert notes.get(wire)["note"] == "Third note"
        assert notes.get(prefixed)["note"] == "Third note"
        v_status, versions = request(f"/api/marks/session-notes?key={quote(wire, safe='')}&versions=1")
        assert v_status == 200 and versions["current"] == "Third note"
        lv_status, lversions = request(f"/api/session-notes?key={quote(wire, safe='')}&versions=1")
        assert lv_status == 200 and lversions["current"] == "Third note"

        # 4. set_note with wire key returns updated entry; whitespace/empty clears and returns None.
        updated = notes.set_note(wire, "Fourth note")
        assert updated is not None and updated["note"] == "Fourth note" and updated["pinned_at"] == first_pinned
        assert notes.set_note(prefixed, "   ") is None
        assert notes.all() == {}


def test_b1_4_session_notes_rejects_invalid_and_bare_uuid_keys(tmp_path, monkeypatch):
    """SessionNotes._native and HTTP routes still refuse program keys, bare UUIDs, and bad engines."""
    for bad in (
        PROGRAM,
        "session:11111111-2222-4333-8444-555555555555",
        "session:bogus:" + CLAUDE_SID,
        "session:claude:cc-not-a-uuid",
        "session:opencode:ses_ab",
    ):
        with pytest.raises(ValueError):
            SessionNotes._native(bad)

    with _pane_server(tmp_path, monkeypatch) as (_db, _httpd, request, _stores, _clk):
        for bad in (PROGRAM, "session:11111111-2222-4333-8444-555555555555", "session:bogus:" + CLAUDE_SID):
            status, reply = request(
                "/api/marks/session-notes",
                "POST",
                {"schemaVersion": 1, "set": {bad: {"note": "x"}}},
            )
            assert (status, reply["status"]) == (400, "schema"), (bad, status, reply)
