"""Real-owner HTTP -> Room -> L1 ingest/live_turns -> search/verify/resolve_quote + SF-1 tests ([ap:RS14UD] rev 2).

Uses real transcription-pane/server.py::Handler over loopback HTTP, real Store/Room/Mail,
real l1_history/manager_turns/search/quote/desk_records/oc_mem, and zero fake Room or Mail doubles.
"""
from __future__ import annotations

from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from jwt.algorithms import RSAAlgorithm
import pytest

WT_ROOT = Path(__file__).resolve().parent.parent
WT_SCRIPTS = WT_ROOT / "scripts"
WT_PANE = WT_ROOT / "transcription-pane"
for _path in (str(WT_SCRIPTS), str(WT_PANE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from cloudflare_access import AccessVerifier
from engine import identity, room as room_mod
from engine.app import schema as app_schema
from engine.mark import schema as mark_schema
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.room import Room
from engine.state import process as state_process, schema as state_schema
from engine.store import Store
from memory import desk_records, l1_history, manager_turns, quote, search, store as mem_store
import oc_mem
import server

NOW_S = 1797900000.0
NOW_MS = int(NOW_S * 1000)
PRIMARY_469 = "agy-46900000-1111-4111-8111-000000000469"


def _setup_real_store_and_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Build a fresh real Store + attested real transcription-pane Handler on loopback HTTP."""
    assert Path(server.__file__).resolve().is_relative_to(WT_ROOT)
    assert Path(l1_history.__file__).resolve().is_relative_to(WT_ROOT)
    assert Path(oc_mem.__file__).resolve().is_relative_to(WT_ROOT)

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    monkeypatch.delenv("OC_STANDING_ROLES", raising=False)
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    cfg = tmp_path / "f4_ownership.toml"
    cfg.write_text(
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
    ns_link = tmp_path / "ns_oc-manager-app"
    ns_link.symlink_to("cgroup:[4026531835]")
    cg = tmp_path / "cg_oc-manager-app"
    cg.write_text("0::/system.slice/oc-manager-app.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)

    proc = tmp_path / "proc"
    boot_path = proc / "sys" / "kernel" / "random" / "boot_id"
    boot_path.parent.mkdir(parents=True, exist_ok=True)
    boot_path.write_text("boot-l1-seat-test\n", encoding="utf-8")
    pstat = proc / "7101" / "stat"
    pstat.parent.mkdir(parents=True, exist_ok=True)
    pstat.write_text("7101 (agy) " + " ".join(["S"] + ["0"] * 18 + ["1111"] + ["0"] * 10) + "\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_path)
    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())

    eng = Store.open(tmp_path / "engine" / "engine.sqlite3", create=True)
    state_schema.ensure(eng)
    app_schema.ensure(eng)
    mark_schema.ensure(eng)
    purge_schema.ensure(eng)
    refusals_schema.ensure(eng)

    team = "fixture-team.cloudflareaccess.com"
    aud = "fixture-aud-0123456789abcdef"
    email = "dan@example.test"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    kid = "fixture-kid-l1"
    now = int(time.time())
    token = jwt.encode(
        {
            "aud": [aud],
            "iss": "https://" + team,
            "email": email,
            "iat": now,
            "nbf": now,
            "exp": now + 600,
            "type": "app",
            "sub": "fixture-user",
        },
        key,
        algorithm="RS256",
        headers={"kid": kid},
    )
    jwks = {"keys": [{**json.loads(RSAAlgorithm.to_jwk(key.public_key())), "kid": kid, "alg": "RS256", "use": "sig"}]}
    ver = AccessVerifier(team, aud, email, fetch=lambda _url: jwks)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.store = eng
    httpd.access_verifier = ver
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return eng, httpd, thread, f"http://127.0.0.1:{httpd.server_address[1]}", token


def _insert_session(store: Store, sid: str, **cols: Any) -> None:
    row: dict[str, Any] = {
        "id": sid,
        "engine": "antigravity",
        "role": "manager",
        "seat": None,
        "seat_number": None,
        "holds_seat": 0,
        "generation": 1,
        "covered_seq": 0,
        "close_on_done": 0,
        "pid": 7101,
        "pid_start": 1111,
        "boot_id": "boot-l1-seat-test",
        "started_at": NOW_S - 600.0,
        "live_state": "running",
        "last_activity_at": NOW_S - 10.0,
        "label": None,
        **cols,
    }
    names = list(row.keys())
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            tuple(row[k] for k in names),
        )


def _insert_dan_message(store: Store, **cols: Any) -> int:
    row: dict[str, Any] = {
        "key": f"m-{cols.get('created_at', NOW_S)}-{cols.get('passed_to', 'none')}",
        "kind": "steer",
        "sender": l1_history.APP_SENDER,
        "to": "role:primary",
        "body": cols.get("original_text", "Dan words."),
        "wake": "now",
        "delivery": "steer",
        "created_at": NOW_S,
        "state": "passed",
        "claims": 1,
        "door": "cloudflare_access:dan@example.test",
        "author_kind": "dan_app",
        "carry_of": None,
        "original_text": "Dan words.",
        "reply_segments_json": None,
        **cols,
    }
    names = [f'"{k}"' if k == "to" else k for k in row.keys()]
    with store.write("state") as tx:
        cur = tx.execute(
            f"INSERT INTO messages ({', '.join(names)}) VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )
        return int(cur.lastrowid)


def _post_send(base_url: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    req = Request(
        base_url + "/api/send",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Cf-Access-Jwt-Assertion": token},
        method="POST",
    )
    with urlopen(req, timeout=10) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def _mem_cfg(tmp_path: Path, eng: Store) -> dict[str, Any]:
    return {
        "index_path": str(tmp_path / "memory" / "index.sqlite3"),
        "cache_dir": str(tmp_path / "memory" / "cache"),
        "state_dir": str(tmp_path / "memory" / "state"),
        "engine_store_path": str(eng.path),
        "ruling_everyday_days": 30,
        "top": 10,
        "live_read_hours": 6,
    }


def test_http_reply_to_room_l1_search_verify_and_resolve_quote_uses_room_seat_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Real HTTP single & mixed Reply-to -> Room -> L1 ingest/live_turns -> search --session 469 & resolve_quote."""
    eng, httpd, thread, base_url, token = _setup_real_store_and_http(tmp_path, monkeypatch)
    idx = None
    try:
        # Production primary Manager row: seat='role:primary', seat_number=469, label=None (per M-11677).
        _insert_session(
            eng,
            PRIMARY_469,
            engine="antigravity",
            role="manager",
            seat="role:primary",
            seat_number=469,
            holds_seat=1,
            label=None,
        )
        cfg = _mem_cfg(tmp_path, eng)
        idx = mem_store.open_index(cfg["index_path"], cfg=cfg)
        room = Room.over(eng)

        quote_single = "Single-reply quoted assistant context that must never appear in retrievable L1."
        dan_single = "Keep primary Manager seat numbers on every single reply memory."
        single_original = (
            "**↩ REPLY TO AN EARLIER MESSAGE.**\n"
            f"**Summary of what I am replying to:** {quote_single}\n\n"
            f"{dan_single}"
        )

        # (a) Single-block Reply-to addressed directly to session:<PRIMARY_469> (state='waiting', passed_to=None).
        res_a = _post_send(
            base_url,
            token,
            {
                "target": f"session:{PRIMARY_469}",
                "messageUuid": "http-single-reply-469",
                "original": single_original,
                "submitted": single_original,
                "reply_segments": [
                    {"kind": "quote", "text": quote_single},
                    {"kind": "dan", "text": dan_single},
                ],
            },
        )
        id_a = int(res_a["message"]["id"])

        dan_mixed_1 = "First non-reply Dan note before the quoted follow-up block."
        quote_mixed = "Mixed-reply quoted assistant summary forbidden from retrievable L1 chunks."
        dan_mixed_2 = "Second Dan reply paragraph confirming Room seat identity for search."
        mixed_original = (
            f"{dan_mixed_1}\n\n"
            "**↩ REPLY TO AN EARLIER MESSAGE.**\n"
            f"**Summary of what I am replying to:** {quote_mixed}\n\n"
            f"{dan_mixed_2}"
        )

        # (b) Mixed multi-block Reply-to addressed to role:primary (initially waiting, passed_to=None).
        res_b = _post_send(
            base_url,
            token,
            {
                "target": "role:primary",
                "messageUuid": "http-mixed-reply-469",
                "original": mixed_original,
                "submitted": mixed_original,
                "reply_segments": [
                    {"kind": "dan", "text": dan_mixed_1},
                    {"kind": "quote", "text": quote_mixed},
                    {"kind": "dan", "text": dan_mixed_2},
                ],
            },
        )
        id_b = int(res_b["message"]["id"])
        assert id_b > id_a

        # First ingest while (b) is still waiting with passed_to=None:
        # (a) promotes immediately under Manager-Session-469 via bare-session target lookup;
        # (b) is deferred (zero h:room:role:primary#M-<id_b> row), cursor capped at id_b - 1.
        first = l1_history.ingest(
            SimpleNamespace(store=idx, full=False, now_ms=int(time.time() * 1000)),
            cfg,
            sessions=[],
            room=room,
        )
        assert first["messages_promoted"] == 1
        assert idx.execute("SELECT key FROM docs WHERE key LIKE 'h:room:role:primary#%'").fetchall() == []
        assert mem_store.get_watermark(idx, "l1_history")["cursor_text"] == str(id_b - 1)
        row_a = idx.execute("SELECT key, session FROM docs WHERE key = ?", (f"h:room:{PRIMARY_469}#M-{id_a}",)).fetchone()
        assert row_a is not None and row_a["session"] == "Manager-Session-469"

        # Now deliver (b) to PRIMARY_469 (simulating Mail.step resolution).
        with eng.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = ?, native_id = ? WHERE id = ?",
                (PRIMARY_469, "nat-mixed-469", id_b),
            )

        # live_turns before second ingest sees (b) transiently with Manager-Session-469 on doc & companion.
        live_docs = l1_history.live_turns(idx, hours=6, room=room, now_ms=int(time.time() * 1000))
        assert [d["key"] for d in live_docs] == [f"h:room:{PRIMARY_469}#M-{id_b}"]
        assert live_docs[0]["session"] == "Manager-Session-469"
        assert live_docs[0]["companions"][0]["session"] == "Manager-Session-469"

        # Second incremental ingest picks up delivered (b) cleanly and advances cursor to id_b.
        second = l1_history.ingest(
            SimpleNamespace(store=idx, full=False, now_ms=int(time.time() * 1000)),
            cfg,
            sessions=[],
            room=room,
        )
        assert second["messages_promoted"] == 1
        assert mem_store.get_watermark(idx, "l1_history")["cursor_text"] == str(id_b)
        assert idx.execute("SELECT key FROM docs WHERE key LIKE 'h:room:role:primary#%'").fetchall() == []

        # Both L1 docs and both L3 reply-context companions carry Manager-Session-469; zero quote/wrapper leaks in L1.
        l1_docs = {
            r["key"]: r["session"]
            for r in idx.execute("SELECT key, session FROM docs WHERE level = 1").fetchall()
        }
        assert l1_docs == {
            f"h:room:{PRIMARY_469}#M-{id_a}": "Manager-Session-469",
            f"h:room:{PRIMARY_469}#M-{id_b}": "Manager-Session-469",
        }
        l3_companions = {
            r["key"]: r["session"]
            for r in idx.execute("SELECT key, session FROM docs WHERE level = 3 AND kind = 'reply-context'").fetchall()
        }
        assert l3_companions == {
            f"reply:room:{PRIMARY_469}#M-{id_a}/1": "Manager-Session-469",
            f"reply:room:{PRIMARY_469}#M-{id_b}/1": "Manager-Session-469",
        }
        l1_retrievable = "\n".join(
            r["text"]
            for r in idx.execute("SELECT text FROM chunks WHERE level = 1 AND retrievable = 1").fetchall()
        )
        for forbidden in (
            "REPLY TO AN EARLIER MESSAGE",
            "Summary of what I am replying to",
            quote_single,
            quote_mixed,
        ):
            assert forbidden not in l1_retrievable

        # Exact session-scoped search finds both single & mixed Dan blocks and returns 0 L1 hits on quote-only text.
        ans_single = search.search(
            idx,
            search.Query(dan_single, levels=[1], session="469", exact=[dan_single], no_vectors=True, live=False),
            cfg,
        )
        assert len(ans_single["levels"]["1"]) == 1
        hit_single = ans_single["levels"]["1"][0]
        assert hit_single["session"] == "Manager-Session-469"
        assert hit_single["doc"] == f"h:room:{PRIMARY_469}#M-{id_a}"

        ans_mixed = search.search(
            idx,
            search.Query(
                dan_mixed_2,
                levels=[1],
                session="Manager-Session-469",
                exact=[dan_mixed_2],
                no_vectors=True,
                live=False,
            ),
            cfg,
        )
        assert len(ans_mixed["levels"]["1"]) == 1
        assert ans_mixed["levels"]["1"][0]["doc"] == f"h:room:{PRIMARY_469}#M-{id_b}"

        for quote_only in (quote_single, quote_mixed):
            q_ans = search.search(
                idx,
                search.Query(quote_only, levels=[1], exact=[quote_only], no_vectors=True, live=False),
                cfg,
            )
            assert q_ans["levels"]["1"] == []

        # Real CLI oc_mem.main search & verify with --session 469.
        monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)
        assert (
            oc_mem.main(
                [
                    "search",
                    dan_mixed_1,
                    "--levels",
                    "1",
                    "--session",
                    "469",
                    "--exact",
                    dan_mixed_1,
                    "--no-vectors",
                    "--no-live",
                    "--json",
                ]
            )
            == 0
        )
        cli_search = json.loads(capsys.readouterr().out)
        assert len(cli_search["levels"]["1"]) == 1
        assert cli_search["levels"]["1"][0]["session"] == "Manager-Session-469"

        assert oc_mem.main(["verify", dan_single, "--session", "469", "--json"]) == 0
        cli_verify = json.loads(capsys.readouterr().out)
        assert cli_verify["found"] is True
        assert cli_verify["session"] == "Manager-Session-469"

        # desk_records.resolve_quote verifies Dan prose at L1 with Manager-Session-469 and refuses quote text.
        now_ms = int(time.time() * 1000)
        resolved = desk_records.resolve_quote(
            {"ref": hit_single["ref"], "quote": dan_single}, idx, bar=[1], now_ms=now_ms
        )
        assert resolved.get("verified") is True
        assert resolved["effective_level"] == 1
        assert resolved["session"] == "Manager-Session-469"

        refused = desk_records.resolve_quote(
            {"ref": hit_single["ref"], "quote": quote_single}, idx, bar=[1], now_ms=now_ms
        )
        assert "error" in refused
    finally:
        if idx is not None:
            idx.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
        eng.close()


def test_session_identity_roles_sub_session_non_primary_seat_and_manager_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Room seat_number names only role:primary; manager_sub normalizes stamps; non-primary seats stay raw sid."""
    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
    eng = Store.open(tmp_path / "engine.sqlite3", create=True)
    idx = mem_store.open_index(tmp_path / "index.sqlite3")
    try:
        state_schema.ensure(eng)
        purge_schema.ensure(eng)
        room = Room.over(eng)

        _insert_session(
            eng, "cc-463-hist", engine="claude", role="manager",
            seat="role:primary", seat_number=463, holds_seat=0, label=None,
            live_state="stopped", stop_act_generation=1,
        )
        _insert_session(
            eng, "ses_oc_7", engine="opencode", role="manager",
            seat="role:primary", seat_number=7, holds_seat=0, label=None,
            live_state="stopped", stop_act_generation=0,
        )
        _insert_session(
            eng, "agy-sub-469a", engine="antigravity", role="manager_sub",
            seat=None, seat_number=None, holds_seat=0, label="469-a",
        )
        _insert_session(
            eng, "ses_sub_free", engine="opencode", role="manager_sub",
            seat=None, seat_number=None, holds_seat=0, label="OpenCode Sub 444-a",
        )
        _insert_session(
            eng, "cc-desk-1", engine="claude", role="desk",
            seat="role:desk", seat_number=1, holds_seat=1, label=None,
        )
        _insert_session(
            eng, "cc-cond-2", engine="claude", role="conductor",
            seat="program:[ap:X36V6H]", seat_number=2, holds_seat=1, label=None,
        )
        _insert_session(
            eng, "cc-worker-1", engine="claude", role="worker",
            seat=None, seat_number=None, holds_seat=0, label=None,
        )

        expected = {
            "cc-463-hist": "Manager-Session-463",
            "ses_oc_7": "Manager-Session-007",
            "agy-sub-469a": "Manager-Session-469-a",
            "ses_sub_free": "OpenCode Sub 444-a",
            "cc-desk-1": "cc-desk-1",
            "cc-cond-2": "cc-cond-2",
            "cc-worker-1": "cc-worker-1",
        }
        mids: dict[str, int] = {}
        for i, sid in enumerate(expected):
            mids[sid] = _insert_dan_message(
                eng,
                key=f"role-test-{sid}",
                to=sid,
                passed_to=sid,
                created_at=NOW_S - 100.0 + i,
                original_text=f"Unique directive words for {sid}.",
            )

        live_docs = l1_history.live_turns(idx, hours=6, room=room, now_ms=NOW_MS)
        assert {d["key"]: d["session"] for d in live_docs} == {
            f"h:room:{sid}#M-{mids[sid]}": name for sid, name in expected.items()
        }

        l1_history.ingest(SimpleNamespace(store=idx, full=False, now_ms=NOW_MS), {}, sessions=[], room=room)
        stored = {
            r["key"]: r["session"]
            for r in idx.execute("SELECT key, session FROM docs WHERE level = 1").fetchall()
        }
        assert stored == {f"h:room:{sid}#M-{mids[sid]}": name for sid, name in expected.items()}

        # manager_sub --session 469-a search matches Manager-Session-469-a.
        sub_ans = search.search(
            idx,
            search.Query("Unique directive words", levels=[1], session="469-a", no_vectors=True, live=False),
            {},
        )
        assert [h["session"] for h in sub_ans["levels"]["1"]] == ["Manager-Session-469-a"]

        # Sibling consumer manager_turns._conversation_from_room names live primary Managers identically.
        convs, _ = manager_turns.conversations(
            room=room, live=True, since_ms=NOW_MS - 3600_000, until_ms=NOW_MS + 60_000, now_ms=NOW_MS
        )
        by_id = {c.id: c.name for c in convs}
        assert by_id["cc-463-hist"] == "Manager-Session-463"
    finally:
        idx.close()
        eng.close()


def test_filter_version_migration_reprojects_raw_sid_room_docs_without_full(tmp_path: Path) -> None:
    """Bumping FILTER_VERSION to '4' re-projects existing raw-sid Room L1 docs on incremental ingest (full=False)."""
    eng = Store.open(tmp_path / "engine.sqlite3", create=True)
    idx = mem_store.open_index(tmp_path / "index.sqlite3")
    try:
        state_schema.ensure(eng)
        purge_schema.ensure(eng)
        room = Room.over(eng)

        _insert_session(
            eng, PRIMARY_469, engine="antigravity", role="manager",
            seat="role:primary", seat_number=469, holds_seat=1, label=None,
        )
        mid = _insert_dan_message(
            eng,
            key="legacy-raw-sid-469",
            to="role:primary",
            passed_to=PRIMARY_469,
            created_at=NOW_S - 30.0,
            original_text="Historical Dan words previously filed under raw native session id.",
        )

        # Seed index as if v3 ingest already indexed this message with raw native sid and advanced watermark.
        raw_msg = room.messages(sender=l1_history.APP_SENDER)["items"][0]
        stale_doc = l1_history.make_message_doc(raw_msg, session_name=PRIMARY_469, engine="antigravity")
        idx.upsert_doc(stale_doc, stale_doc["chunks"], stale_doc["edges"])
        mem_store.set_watermark(idx, "l1_history", cursor_int=0, cursor_text=str(mid))
        mem_store.update_manifest(idx, l1_filter_version="3", l1_reply_version=l1_history.REPLY_VERSION)
        idx.commit()

        before = idx.execute("SELECT session FROM docs WHERE key = ?", (stale_doc["key"],)).fetchone()
        assert before["session"] == PRIMARY_469

        counts = l1_history.ingest(SimpleNamespace(store=idx, full=False, now_ms=NOW_MS), {}, sessions=[], room=room)
        assert l1_history.FILTER_VERSION == "4"
        assert counts["messages_promoted"] == 1
        assert counts["messages_changed"] == 1
        assert mem_store.get_manifest(idx)["l1_filter_version"] == "4"
        rows = idx.execute("SELECT key, session FROM docs WHERE level = 1").fetchall()
        assert [(r["key"], r["session"]) for r in rows] == [(stale_doc["key"], "Manager-Session-469")]

        ans = search.search(
            idx,
            search.Query("previously filed under raw native", levels=[1], session="469", no_vectors=True, live=False),
            {},
        )
        assert len(ans["levels"]["1"]) == 1
        assert ans["levels"]["1"][0]["session"] == "Manager-Session-469"
    finally:
        idx.close()
        eng.close()


def test_oc_mem_read_only_commands_use_open_reader_without_write_lock_or_file_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """oc_mem read-only verbs open via open_reader: succeed under BEGIN IMMEDIATE and never create absent files."""
    index_path = tmp_path / "memory" / "index.sqlite3"
    cfg = {
        "index_path": str(index_path),
        "cache_dir": str(tmp_path / "memory" / "cache"),
        "state_dir": str(tmp_path / "memory" / "state"),
        "ruling_everyday_days": 30,
        "top": 4,
        "live_read_hours": 6,
    }
    monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)

    # 1. Absent index: read-only command fails cleanly (exit 1) and creates neither file nor parent dir.
    assert oc_mem.main(["search", "anything", "--no-vectors", "--no-live"]) == 1
    assert not index_path.exists()
    assert not index_path.parent.exists()
    capsys.readouterr()

    # 2. Existing WAL index with active BEGIN IMMEDIATE writer: all read-only commands succeed without waiting.
    db = mem_store.open_index(index_path, cfg=cfg)
    doc = l1_history.make_message_doc(
        {
            "id": 99,
            "sender": l1_history.APP_SENDER,
            "kind": "steer",
            "door": "cloudflare_access:dan@example.test",
            "author_kind": "dan_app",
            "carry_of": None,
            "original_text": "Read only memory queries must never block on ingest writes.",
            "reply_segments_json": None,
            "reply_to": None,
            "native_id": None,
            "created_at": NOW_S,
            "passed_to": PRIMARY_469,
            "to": "role:primary",
        },
        session_name="Manager-Session-469",
        engine="antigravity",
    )
    db.upsert_doc(doc, doc["chunks"], doc["edges"])
    db.commit()
    db.close()

    real_open_reader = mem_store.open_reader
    monkeypatch.setattr(
        mem_store,
        "open_reader",
        lambda cfg=None, *, path=None, timeout=10.0: real_open_reader(cfg=cfg, path=path, timeout=0.0),
    )

    with closing(sqlite3.connect(str(index_path), isolation_level=None)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        try:
            ref = f"{doc['key']}¶2"
            assert oc_mem.main(["search", "never block on ingest", "--levels", "1", "--session", "469",
                                "--no-vectors", "--no-live", "--json"]) == 0
            assert oc_mem.main(["verify", "Read only memory queries must never block", "--session", "469", "--json"]) == 0
            assert oc_mem.main(["show", ref, "--json"]) == 0
            assert oc_mem.main(["walk", ref, "--json"]) == 0
            assert oc_mem.main(["status", "--json"]) == 0
        finally:
            blocker.rollback()
