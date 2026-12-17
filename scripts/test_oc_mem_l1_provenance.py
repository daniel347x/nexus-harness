"""Locked U9-P5 / U9-P7 / L2 / per-level prune isolation / zero CutoverNotLive tests (Unit 9 9e)."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory import l1_history, l2_sessions, l45_files, manager_turns, retention, store

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeRoom:
    """Explicit Room test double for unmerged F4/O27/O24 methods (zero sys.modules fakes)."""

    def __init__(
        self,
        *,
        messages: list[dict] | None = None,
        open_sessions: list[dict] | None = None,
        overlapping_sessions: list[dict] | None = None,
        programs: list[dict] | None = None,
        primary_seat_number: int = 0,
        seats_by_number: dict[int, dict] | None = None,
        desk_rulings: list[dict] | None = None,
        desk_runs: dict[str, dict] | None = None,
        desk_error: str | None = None,
    ):
        self._messages = list(messages or [])
        self._open_sessions = list(open_sessions or [])
        self._overlapping_sessions = list(overlapping_sessions or [])
        self._programs = list(programs or [])
        self._primary_seat_number = primary_seat_number
        self._seats_by_number = dict(seats_by_number or {})
        self._desk_rulings = list(desk_rulings or [])
        self._desk_runs = dict(desk_runs or {})
        self._desk_error = desk_error
        self.seat_by_number_calls: list[tuple[str, int]] = []

    def session(self, session_id: str, *, live: bool = False):
        for row in (*self._open_sessions, *self._overlapping_sessions):
            if row.get("id") == session_id:
                return {"ok": True, "data": row}
        return {
            "ok": False,
            "code": "not_found",
            "error": {"code": "not_found", "message": f"session not found: {session_id}"},
        }

    def open_sessions(self, *, engine=None, role=None, live=False):
        items = [
            s for s in self._open_sessions
            if (engine is None or s.get("engine") == engine)
            and (role is None or s.get("role") == role)
        ]
        return {"ok": True, "items": items}

    def sessions_overlapping(self, since, until, *, engine=None, role=None, limit=200, cursor=None):
        items = [
            s for s in self._overlapping_sessions
            if (engine is None or s.get("engine") == engine)
            and (role is None or s.get("role") == role)
        ]
        return {"ok": True, "items": items, "has_more": False, "next_cursor": None}

    def messages(
        self,
        *,
        to=None,
        passed_to=None,
        state=None,
        sender=None,
        after_id=0,
        created_after=None,
        limit=200,
        cursor=None,
    ):
        matched = []
        for msg in self._messages:
            if to is not None and msg.get("to") != to:
                continue
            if passed_to is not None and msg.get("passed_to") != passed_to:
                continue
            if state is not None and msg.get("state") != state:
                continue
            if sender is not None and msg.get("sender") != sender:
                continue
            if after_id and int(msg.get("id", 0)) <= int(after_id):
                continue
            if created_after is not None and float(msg.get("created_at") or 0) < float(created_after):
                continue
            matched.append(msg)
        return {"ok": True, "items": matched, "has_more": False, "next_cursor": None}

    def programs(self, *, include_sealed=True, limit=100, cursor=None, live=False):
        return {"ok": True, "items": list(self._programs), "has_more": False, "next_cursor": None}

    def seat(self, role: str):
        return {"ok": True, "data": {"role": role, "seat_number": self._primary_seat_number}}

    def seat_by_number(self, role: str, number: int):
        self.seat_by_number_calls.append((role, number))
        row = self._seats_by_number.get(number)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": "absent"}}
        return {"ok": True, "data": row}

    def desk_seq_witness(self, seq: int):
        if self._desk_error:
            return {"ok": False, "error": self._desk_error}
        return {
            "ok": True,
            "data": {
                "store_id": "desk-store-1",
                "ruling_seq": len(self._desk_rulings),
                "chain_hash": "a" * 64 if seq == 0 else "b" * 64,
            },
        }

    def desk_changes_since(self, after_seq: int, *, limit: int = 200):
        if self._desk_error:
            return {"ok": False, "error": self._desk_error}
        items = [r for r in self._desk_rulings if int(r.get("seq", 0)) > after_seq]
        end_seq = max((int(r.get("seq", 0)) for r in self._desk_rulings), default=after_seq)
        return {
            "ok": True,
            "data": {
                "items": items,
                "end_seq": end_seq,
                "chain_hash": "b" * 64 if items else "a" * 64,
                "store_id": "desk-store-1",
                "has_more": False,
            },
        }

    def desk_run(self, run_id: str):
        if self._desk_error:
            return {"ok": False, "error": self._desk_error}
        return {"ok": True, "data": self._desk_runs.get(run_id)}


class _FakeWF:
    """In-memory Workflowy node.export seam for L2 tests."""

    def __init__(self, rows: list[dict]):
        self.rows = rows
        self.calls: list[tuple[str, str, dict]] = []

    async def call(self, family: str, verb: str, params: dict) -> str:
        self.calls.append((family, verb, params))
        assert family == "node" and verb == "export"
        handle = params["node_handle"]
        keep = {handle}
        changed = True
        while changed:
            changed = False
            for row in self.rows:
                if row.get("parent_id") in keep and row["id"] not in keep:
                    keep.add(row["id"])
                    changed = True
        nodes = [row for row in self.rows if row["id"] in keep]
        return json.dumps({"success": True, "nodes": nodes}, ensure_ascii=False)


def _node(node_id: str, name: str, parent: str | None = None, note: str = "",
          created: int = 1796200000, modified: int = 1796200000, **extra) -> dict:
    return {
        "id": node_id,
        "name": name,
        "parent_id": parent,
        "note": note,
        "createdAt": created,
        "modifiedAt": modified,
        **extra,
    }


def _cfg(tmp_path: Path, **extra) -> dict:
    base = {
        "index_path": str(tmp_path / "index.sqlite3"),
        "cache_dir": str(tmp_path / "cache"),
        "state_dir": str(tmp_path / "state"),
        "claims_db_path": str(tmp_path / "state" / "claims.sqlite3"),
        "nexus_data": str(tmp_path / "nexus-data"),
        "engine_store_path": str(tmp_path / "engine.sqlite3"),
        "l6_docks": [],
    }
    base.update(extra)
    return base


def test_l1_from_dan_door_messages_only(tmp_path: Path):
    """L1 promotes Dan's words solely from committed Dan-door non-carry dan_app messages."""
    now_s = 1797360000.0
    transcript = tmp_path / "mgr-claude.jsonl"
    # Real Claude JSONL transcript: one linked Dan input + one unlinked extra user turn
    transcript.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "user",
                        "uuid": "u-linked-1",
                        "timestamp": "2026-12-15T18:00:00Z",
                        "message": {"role": "user", "content": "Ship the architecture clean."},
                    }
                ),
                json.dumps(
                    {
                        "type": "user",
                        "uuid": "u-unlinked-no-message",
                        "timestamp": "2026-12-15T18:05:00Z",
                        "message": {"role": "user", "content": "Unbacked turn with no message row."},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    msgs = [
        # Promoted: Cloudflare Access Dan door
        {
            "id": 101,
            "sender": "app:oc-manager-app",
            "to": "role:primary",
            "passed_to": "cc-mgr-1",
            "state": "passed",
            "kind": "message",
            "carry_of": None,
            "door": "cloudflare_access:dan@example.com",
            "author_kind": "dan_app",
            "original_text": "Ship the architecture clean.",
            "reply_segments_json": None,
            "native_id": "u-linked-1",
            "created_at": now_s - 600,
        },
        # Promoted: paired device Dan door with NO native_id link (must still enter L1!)
        {
            "id": 102,
            "sender": "app:oc-manager-app",
            "to": "role:primary",
            "passed_to": "cc-mgr-1",
            "state": "passed",
            "kind": "message",
            "carry_of": None,
            "door": "paired:cred-phone-1",
            "author_kind": "dan_app",
            "original_text": "Paired phone note with no transcript link.",
            "reply_segments_json": None,
            "native_id": None,
            "created_at": now_s - 500,
        },
        # Rejected: loopback door
        {
            "id": 103,
            "sender": "app:oc-manager-app",
            "to": "role:primary",
            "passed_to": "cc-mgr-1",
            "state": "passed",
            "kind": "message",
            "carry_of": None,
            "door": "loopback",
            "author_kind": "author_not_recorded",
            "original_text": "Loopback send must never become L1.",
            "reply_segments_json": None,
            "created_at": now_s - 400,
        },
        # Rejected: App notice even on Cloudflare Dan door
        {
            "id": 104,
            "sender": "app:oc-manager-app",
            "to": "role:primary",
            "passed_to": "cc-mgr-1",
            "state": "passed",
            "kind": "notice",
            "carry_of": None,
            "door": "cloudflare_access:dan@example.com",
            "author_kind": "app_notice",
            "original_text": "App notice text must never enter L1.",
            "reply_segments_json": None,
            "created_at": now_s - 300,
        },
        # Rejected: carry row (carry_of non-null)
        {
            "id": 105,
            "sender": "app:oc-manager-app",
            "to": "role:primary",
            "passed_to": "cc-mgr-1",
            "state": "passed",
            "kind": "carry",
            "carry_of": 101,
            "door": "cloudflare_access:dan@example.com",
            "author_kind": "dan_app",
            "original_text": "Carried copy must not duplicate into L1.",
            "reply_segments_json": None,
            "created_at": now_s - 200,
        },
        # Rejected: job sender
        {
            "id": 106,
            "sender": "job:oc-mem-claims",
            "to": "role:primary",
            "passed_to": "cc-mgr-1",
            "state": "passed",
            "kind": "notice",
            "carry_of": None,
            "door": None,
            "author_kind": "job",
            "original_text": "Job notice.",
            "created_at": now_s - 150,
        },
        # Rejected: agent sender
        {
            "id": 107,
            "sender": "cc-worker-9",
            "to": "role:primary",
            "passed_to": "cc-mgr-1",
            "state": "passed",
            "kind": "message",
            "carry_of": None,
            "door": None,
            "author_kind": "agent",
            "original_text": "Agent message.",
            "created_at": now_s - 100,
        },
    ]
    mgr_session = {
        "id": "cc-mgr-1",
        "engine": "claude",
        "role": "manager",
        "label": "Manager-Session-450",
        "transcript_path": str(transcript),
    }
    room = _FakeRoom(messages=msgs, open_sessions=[mgr_session], overlapping_sessions=[mgr_session])

    # 1. live_turns: links u-linked-1 via claude_records, promotes unlinked M-102, never promotes unbacked turn
    db_live = store.open_index(tmp_path / "live.sqlite3")
    try:
        live_docs = l1_history.live_turns(db_live, hours=6, room=room, now_ms=int(now_s * 1000))
        live_keys = {d["key"] for d in live_docs}
        assert live_keys == {"h:room:cc-mgr-1#M-101", "h:room:cc-mgr-1#M-102"}
        by_key = {d["key"]: d for d in live_docs}
        assert by_key["h:room:cc-mgr-1#M-101"]["meta_json"]["conversation_link"]["turn_id"] == "u-linked-1"
        assert by_key["h:room:cc-mgr-1#M-102"]["meta_json"]["conversation_link"] is None
        all_live_text = " ".join(c["text"] for d in live_docs for c in d["chunks"])
        assert "Unbacked turn with no message row" not in all_live_text
        assert "Loopback send" not in all_live_text
        assert "App notice text" not in all_live_text
    finally:
        db_live.close()

    # 2. ingest: only Dan-door non-carry dan_app messages land in L1 docs; rejected ones record watermarks
    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        counts = l1_history.ingest(
            SimpleNamespace(store=db, full=False, now_ms=int(now_s * 1000)),
            _cfg(tmp_path),
            sessions=[],
            room=room,
        )
        assert counts["messages_promoted"] == 2
        assert counts["author_not_recorded"] == 1
        rows = db.execute("SELECT key, meta_json FROM docs WHERE level=1 ORDER BY key").fetchall()
        assert [r["key"] for r in rows] == ["h:room:cc-mgr-1#M-101", "h:room:cc-mgr-1#M-102"]
        wm_103 = store.get_source_watermark(db, "l1_message_provenance", "M-103")
        wm_104 = store.get_source_watermark(db, "l1_message_provenance", "M-104")
        wm_105 = store.get_source_watermark(db, "l1_message_provenance", "M-105")
        assert wm_103["signature"] == "author_not_recorded"
        assert wm_104["signature"] == "app_notice"
        assert wm_105["signature"] == "carry"

        # 3. Pre-C7 V4 archive row keeps read-only archival-legacy provenance; non-Dan/untyped rows excluded
        v4_session = {
            "key": "claude:legacy-1",
            "id": "legacy-1",
            "chosen_name": "Manager-Session-400",
            "archive_version": 4,
            "archived_at": 1796000000000,
            "turns": [
                {
                    "seq": 0,
                    "id": "t-dan",
                    "role": "user",
                    "ts": 1795999000000,
                    "text": "Pre-cutover verified Dan turn.",
                    "author_kind": "dan",
                    "segments": [{"kind": "said", "start": 0, "end": 30}],
                },
                {
                    "seq": 1,
                    "id": "t-untyped",
                    "role": "user",
                    "ts": 1795999500000,
                    "text": "Untyped historical turn should not be classified as Dan.",
                },
            ],
        }
        arch_counts = l1_history.ingest(
            SimpleNamespace(store=db, full=True, now_ms=int(now_s * 1000)),
            _cfg(tmp_path),
            sessions=[v4_session],
            messages=[],
        )
        assert arch_counts["kept"] == 1
        legacy_row = db.execute(
            "SELECT meta_json FROM docs WHERE key='h:claude:legacy-1#t-dan'"
        ).fetchone()
        assert legacy_row is not None
        legacy_meta = json.loads(legacy_row["meta_json"])
        assert legacy_meta["provenance"] == "archival-legacy"
        assert legacy_meta["archival_legacy"] is True
        assert db.execute(
            "SELECT 1 FROM docs WHERE key='h:claude:legacy-1#t-untyped'"
        ).fetchone() is None
    finally:
        db.close()


def test_null_original_never_promotes_quote(tmp_path: Path):
    """Null original_text or missing/partial/malformed reply segmentation stays segmentation_not_recorded; quotes stay L3."""
    now_s = 1797360000.0
    base_dan = {
        "sender": "app:oc-manager-app",
        "to": "role:primary",
        "passed_to": "cc-mgr-1",
        "state": "passed",
        "kind": "message",
        "carry_of": None,
        "door": "cloudflare_access:dan@example.com",
        "author_kind": "dan_app",
        "created_at": now_s,
    }
    cases = [
        # 1. original_text is None even though reply_segments_json contains text
        {
            **base_dan,
            "id": 201,
            "original_text": None,
            "reply_segments_json": json.dumps(
                [{"kind": "quote", "text": "Quoted agent words"}, {"kind": "dan", "text": "Should not promote"}]
            ),
        },
        # 2. reply_to set but reply_segments_json is None
        {
            **base_dan,
            "id": 202,
            "original_text": "Quoted text plus reply without segmentation.",
            "reply_to": 199,
            "reply_segments_json": None,
        },
        # 3. malformed JSON in reply_segments_json
        {
            **base_dan,
            "id": 203,
            "original_text": "Fallback original must not bypass broken reply JSON.",
            "reply_segments_json": "{not valid json",
        },
        # 4. partial segmentation marker
        {
            **base_dan,
            "id": 204,
            "original_text": "Partial segmentation reply.",
            "reply_segments_json": json.dumps(
                [
                    {"kind": "quote", "text": "Agent summary"},
                    {"kind": "dan", "text": "Dan text", "partial": True},
                ]
            ),
        },
        # 5. quote-only segments (no dan segment)
        {
            **base_dan,
            "id": 205,
            "original_text": "Only quote",
            "reply_segments_json": json.dumps([{"kind": "quote", "text": "Agent paragraph only"}]),
        },
        # 6. valid structured reply: ONLY kind=='dan' enters L1 retrievable chunks; kind=='quote' stays L3 companion
        {
            **base_dan,
            "id": 206,
            "reply_to": 199,
            "original_text": "Raw original envelope",
            "reply_segments_json": json.dumps(
                [
                    {"kind": "quote", "text": "AGENT_QUOTE_SENTINEL never L1 retrievable."},
                    {"kind": "dan", "text": "DAN_OWN_REPLY_SENTINEL belongs in L1."},
                ]
            ),
        },
    ]

    for bad in cases[:5]:
        verdict = l1_history.classify_message(bad)
        assert verdict.promote is False
        assert verdict.status == "segmentation_not_recorded"
        assert l1_history.make_message_doc(bad) is None

    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        counts = l1_history.ingest(
            SimpleNamespace(store=db, full=False, now_ms=int(now_s * 1000)),
            _cfg(tmp_path),
            sessions=[],
            messages=cases,
        )
        assert counts["segmentation_not_recorded"] == 5
        assert counts["messages_promoted"] == 1
        assert counts["messages_companions"] == 1

        for bad_id in (201, 202, 203, 204, 205):
            wm = store.get_source_watermark(db, "l1_message_provenance", f"M-{bad_id}")
            assert wm is not None and wm["signature"] == "segmentation_not_recorded"

        l1_retrievable = [
            r["text"]
            for r in db.execute(
                "SELECT text FROM chunks WHERE level=1 AND retrievable=1"
            ).fetchall()
        ]
        assert any("DAN_OWN_REPLY_SENTINEL" in t for t in l1_retrievable)
        assert not any("AGENT_QUOTE_SENTINEL" in t for t in l1_retrievable)
        assert not any("Quoted agent words" in t for t in l1_retrievable)

        l3_companion = [
            r["text"]
            for r in db.execute(
                "SELECT text FROM chunks WHERE level=3 AND retrievable=1"
            ).fetchall()
        ]
        assert any("AGENT_QUOTE_SENTINEL" in t for t in l3_companion)
    finally:
        db.close()


def test_no_default_dan_or_unmediated_label():
    """Deleted classifiers and withdrawn labels stay absent; unattributed inputs never default to Dan."""
    for removed in (
        "classify_turn",
        "parse_replies",
        "REPLY_BREAK",
        "PROJECTS",
        "LABEL_HEAD",
        "LABEL_TAIL",
        "SCRIPTED_HEADS",
    ):
        assert not hasattr(l1_history, removed), f"l1_history still exports {removed}"
    for removed in ("sender_of", "AntigravityLive", "OTHER", "backend_of"):
        assert not hasattr(manager_turns, removed), f"manager_turns still exports {removed}"

    l1_src = (REPO_ROOT / "scripts/memory/l1_history.py").read_text(encoding="utf-8")
    mt_src = (REPO_ROOT / "scripts/memory/manager_turns.py").read_text(encoding="utf-8")
    for withdrawn in ("direct_unmediated", "dan_relayed"):
        assert withdrawn not in l1_src
        assert withdrawn not in mt_src

    # Unattributed / loopback / missing-door sends resolve to author_not_recorded, never Dan
    for msg in (
        {"id": 1, "sender": "app:oc-manager-app", "door": "loopback", "original_text": "hello"},
        {"id": 2, "sender": "app:oc-manager-app", "door": None, "original_text": "hello"},
        {"id": 3, "sender": None, "original_text": "hello"},
    ):
        verdict = l1_history.classify_message(msg)
        assert verdict.promote is False
        assert verdict.status == "author_not_recorded"
        assert verdict.author_kind == "author_not_recorded"

    # manager_turns display entries never guess Dan for unlinked live turns
    conv = manager_turns.Conversation(
        key="claude:cc-mgr-1",
        id="cc-mgr-1",
        name="Manager-Session-450",
        last_at=1797360000000,
        copy="live",
        engine="claude",
        transcript_path="/tmp/unused.jsonl",
    )
    projected = manager_turns.entries(
        conv,
        [{"seq": 0, "id": "u-unlinked", "role": "user", "text": "Plain text with no message row", "ts": 1797360000000}],
        messages_by_native_id={},
    )
    assert len(projected) == 1
    assert projected[0].who == "other"
    assert projected[0].label == "not recorded"


def test_l2_sessions_room_programs_no_title_regex(tmp_path: Path, monkeypatch):
    """L2 selects docks via Room.seat_by_number, excludes Room.programs (not #prog-root), and watermarks archives by SHA-256."""
    assert not hasattr(l2_sessions, "is_program_subtree")
    assert not hasattr(l2_sessions, "SESSION")
    monkeypatch.setattr(l2_sessions, "DAEMON_SCRATCH", tmp_path / "daemon-scratch")

    # Notice: Dock title does NOT match 'Manager-Session-NNN' (proving zero title regex!),
    # page-tagged carries #prog-root but is NOT in Room.programs (must be indexed!),
    # prog-room has NO #prog-root tag but IS in Room.programs (must be skipped & deleted if stale!).
    rows = [
        _node("dock-450", "Arbitrary Unnumbered Primary Dock"),
        _node("page-keep", "[ap:KEEP01] Architecture notes #prog-root", "dock-450", "Real manager note."),
        _node("prog-room", "[ap:PROG11] Program Without Tag", "dock-450", "Program root body."),
        _node("prog-child", "Program internal note", "prog-room", "Must stay out of L2."),
    ]
    archive_rows = [
        _node("arch-root", "Archive container"),
        _node("dock-400", "Unnumbered Archived Dock", "arch-root"),
        _node("arch-page", "[ap:ARCH01] Archived manager decision", "dock-400", "Archived decision text."),
        _node("arch-prog", "[ap:PROG11] Archived program", "dock-400", "Archived program body."),
    ]
    archive_file = tmp_path / "manager-sessions-400-400.json"
    archive_file.write_text(json.dumps({"nodes": archive_rows}), encoding="utf-8")

    room = _FakeRoom(
        programs=[{"id": "[ap:PROG11]", "root_ap": "[ap:PROG11]"}],
        primary_seat_number=450,
        seats_by_number={
            400: {"dock_handle": "dock-400", "label": "Manager-Session-400", "created_at": 1795000000},
            450: {"dock_handle": "dock-450", "label": "Manager-Session-450", "created_at": 1796200000},
        },
    )
    wf = _FakeWF(rows)

    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        # Seed a stale L2 doc for prog-room to verify ingest deletes it once Room.programs names PROG11
        db.upsert_doc(
            {
                "key": "wf:prog-room",
                "level": 2,
                "author": "manager",
                "kind": "anchor-point",
                "title": "Stale program doc",
                "session": "Manager-Session-450",
                "event_ts": 1796199000000,
            },
            [{"seq": 0, "text": "Stale", "class": "manager"}],
        )
        db.commit()

        args = SimpleNamespace(
            store=db,
            levels=[2],
            since=None,
            full=False,
            archives=True,
            l6_dock=[],
            now_ms=1797360000000,
        )
        first = l2_sessions.ingest(args, _cfg(tmp_path), wf=wf, archive_paths=[archive_file], room=room)
        assert ("role:primary", 450) in room.seat_by_number_calls
        assert first["programs_skipped"] == 2
        assert first["deleted"] == 1
        assert first["archive_files"] == 1
        keys = {r["key"] for r in db.execute("SELECT key FROM docs WHERE level=2").fetchall()}
        assert keys == {"wf:page-keep", "wf:arch-page"}

        # Bump archive file mtime WITHOUT changing content: SHA-256 watermark skips re-read (zero st_mtime!)
        future = os.stat(archive_file).st_mtime + 7200
        os.utime(archive_file, (future, future))
        wm = store.get_source_watermark(db, "l2_archive", str(archive_file))
        assert wm is not None and len(wm["signature"]) == 64 and ":" not in wm["signature"]

        second = l2_sessions.ingest(args, _cfg(tmp_path), wf=wf, archive_paths=[archive_file], room=room)
        assert second["archive_files"] == 0
        assert second["archive_files_unchanged"] == 1
    finally:
        db.close()


def test_per_level_prune_isolation(tmp_path: Path, monkeypatch):
    """One failing level never skips other levels or prune; a failing prune never undoes ingested levels."""
    import oc_mem

    now_ms = 1797360000000
    old_ms = now_ms - 400 * retention.DAY_MS  # > 180d L3 window, < forever L1
    cfg = _cfg(tmp_path, retention_days={"2": 730, "3": 180, "4": None, "5": 730, "6": None})
    from engine.store import Store

    Store.open(cfg["engine_store_path"], create=True).close()
    db = store.open_index(tmp_path / "index.sqlite3", cfg=cfg)
    try:
        # Seed one aged L1 (must survive) and one aged L3 (must be pruned despite L2 failing)
        db.upsert_doc(
            {"key": "h:keep#1", "level": 1, "author": "dan", "kind": "turn", "event_ts": old_ms},
            [{"seq": 0, "text": "Dan's ancient rule.", "class": "said"}],
        )
        db.upsert_doc(
            {
                "key": "nx:old-l3",
                "level": 3,
                "author": "program-agent",
                "kind": "page",
                "path": "programs/old.md",
                "event_ts": old_ms,
                "modified_ts": old_ms,
            },
            [{"seq": 0, "text": "Expired L3 body.", "class": "program"}],
        )
        db.commit()

        ran: list[str] = []

        def fake_l1(part, c):
            ran.append("L1")
            return {"kept": 1}

        def boom_l2(part, c):
            ran.append("L2")
            raise RuntimeError("boom_l2_failure")

        def ok_l3(part, c):
            ran.append("L3")
            return {"documents": 0}

        def ok_l4(part, c):
            ran.append("L4")
            return {"documents": 0}

        def ok_l5(part, c):
            ran.append("L5")
            return {"documents": 0}

        monkeypatch.setattr(l1_history, "ingest", fake_l1)

        def fake_lazy(module, name):
            mapping = {
                ("l2_sessions", "ingest"): boom_l2,
                ("l3_nexus", "ingest"): ok_l3,
                ("l3_history", "ingest"): None,
                ("l45_files", "ingest_claims"): ok_l4,
                ("l45_files", "ingest_rulings"): ok_l5,
                ("app_notes", "ingest"): None,
                ("embed", "embed_pending"): None,
            }
            return mapping.get((module, name))

        monkeypatch.setattr(oc_mem, "lazy", fake_lazy)
        monkeypatch.setattr(
            "memory.embed.observe_documents",
            lambda store_db, obs_args, space=None: None,
        )

        ingest_args = SimpleNamespace(
            store=db,
            levels=[1, 2, 3, 4, 5],
            since=None,
            full=False,
            archives=False,
            l6_dock=[],
            no_embed=True,
            json=False,
        )
        rc = oc_mem.cmd_ingest(ingest_args, cfg)
        assert rc == oc_mem.INGEST_FAILED
        assert ran == ["L1", "L2", "L3", "L4", "L5"]
        last = json.loads(store.get_manifest(db)["last_ingest_json"])
        assert "RuntimeError: boom_l2_failure" in last["levels"]["2"]["error"]
        assert last["levels"]["3"] == {"documents": 0}
        assert last["prune"]["documents"] == 1
        # Expired L3 was pruned; ancient L1 survived
        assert db.execute("SELECT 1 FROM docs WHERE key='nx:old-l3'").fetchone() is None
        assert db.execute("SELECT 1 FROM docs WHERE key='h:keep#1'").fetchone() is not None

        # Converse: if prune itself raises, its error is recorded by name and ingested levels remain intact
        monkeypatch.setattr(
            retention,
            "prune",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom_prune_failure")),
        )
        ran.clear()
        rc2 = oc_mem.cmd_ingest(
            SimpleNamespace(**{**vars(ingest_args), "levels": [1, 3]}),
            cfg,
        )
        assert rc2 == oc_mem.INGEST_FAILED
        assert ran == ["L1", "L3"]
        last2 = json.loads(store.get_manifest(db)["last_ingest_json"])
        assert "RuntimeError: boom_prune_failure" in last2["prune"]["error"]
        assert last2["levels"]["1"] == {"kept": 1}
        assert db.execute("SELECT 1 FROM docs WHERE key='h:keep#1'").fetchone() is not None
    finally:
        db.close()


def test_no_cutover_not_live_import(tmp_path: Path):
    """oc_mem, l45_files, and retention have zero CutoverNotLive/require_live references and read Room Desk facade."""
    for rel in ("scripts/oc_mem.py", "scripts/memory/l45_files.py", "scripts/memory/retention.py"):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "CutoverNotLive" not in src, f"CutoverNotLive found in {rel}"
        assert "require_live" not in src, f"require_live found in {rel}"
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and "engine.desk" in node.module:
                for alias in node.names:
                    assert alias.name != "CutoverNotLive"

    assert not hasattr(l45_files, "CutoverNotLive")
    assert not hasattr(retention, "CutoverNotLive")

    # Verify l45_files.ingest_rulings and retention.trim_desk_runs use Room Desk facade directly & fail loudly
    db = store.open_index(tmp_path / "index.sqlite3")
    cfg = _cfg(tmp_path)
    runs_dir = tmp_path / "state" / "desk" / "runs"
    (runs_dir / "DK-20260101-001").mkdir(parents=True)
    try:
        good_room = _FakeRoom(
            desk_rulings=[],
            desk_runs={
                "DK-20260101-001": {
                    "state": "finished",
                    "started_at": 1700000000.0,
                    "finished_at": 1700000100.0,
                }
            },
        )
        res = l45_files.ingest_rulings(
            SimpleNamespace(store=db, full=False, now_ms=1797360000000),
            cfg,
            room=good_room,
        )
        assert res["store_id"] == "desk-store-1"
        trimmed = retention.trim_desk_runs(cfg, room=good_room, now_ms=1797360000000)
        assert trimmed["removed"] == 1
        assert not (runs_dir / "DK-20260101-001").exists()

        # Loud failure when Room Desk facade answers ok=False
        bad_room = _FakeRoom(desk_error="desk_unavailable")
        with pytest.raises(RuntimeError, match="desk_unavailable"):
            l45_files.ingest_rulings(
                SimpleNamespace(store=db, full=False, now_ms=1797360000000),
                cfg,
                room=bad_room,
            )
        (runs_dir / "DK-20260102-001").mkdir(parents=True)
        with pytest.raises(RuntimeError, match="desk_unavailable"):
            retention.trim_desk_runs(cfg, room=bad_room, now_ms=1797360000000)
    finally:
        db.close()


def test_real_room_over_store_memory_multipage_pagination():
    """Real Room.over(Store.memory()) multi-page pagination across all 4 fixed paginators (has_more/next_cursor)."""
    from engine.desk import schema as desk_schema
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store
    from memory import desk_records

    st = Store.memory()
    try:
        state_schema.ensure(st)
        desk_schema.ensure(st)
        room = Room.over(st)

        # 1. l2_sessions.room_program_roots (Room.programs limit=100 -> 2 real pages for 105 programs)
        # 2. l1_history._page_room_messages (Room.messages limit=2 -> 3 real pages for 5 messages)
        # 3. manager_turns._discover_room_managers (Room.sessions_born limit=2 -> 3 real pages for 5 sessions)
        with st.write("state") as tx:
            for i in range(105):
                code = f"P{i:04d}"
                tx.execute(
                    "INSERT INTO programs(id, kind, title, started_at, lifecycle) VALUES(?, 'full', ?, ?, 'open')",
                    (f"[ap:{code}]", f"Program {i}", 1797000000.0 + i),
                )
            for i in range(5):
                tx.execute(
                    """INSERT INTO messages(
                        key, kind, sender, "to", body, wake, delivery, created_at,
                        state, passed_to, native_id, claims
                    ) VALUES(?, 'steer', 'app:oc-manager-app', 'role:primary', ?, 'now', 'queue', ?, 'passed', ?, ?, 1)""",
                    (f"k-{i}", f"body {i}", 1797000100.0 + i, "cc-mgr-mp", f"nat-{i}"),
                )
            for i in range(5):
                tx.execute(
                    """INSERT INTO sessions(
                        id, engine, role, holds_seat, covered_seq, started_at, close_requested_at, close_on_done, label
                    ) VALUES(?, 'claude', 'manager', 0, 0, ?, ?, 0, ?)""",
                    (f"cc-mgr-born-{i}", 1797000200.0 + i, 1797000250.0 + i, f"Manager-Session-{450 + i}"),
                )

        # 4. desk_records.load_modes (Room.desk_modes limit=200 -> 2 real pages for default + 204 programs)
        with st.write("desk") as tx:
            tx.execute(
                "INSERT INTO desk_modes(scope, bar_json, grill_mode, set_by, set_at_ms) VALUES('default', '[1,2]', 'auto', 'test', 1797000000000)"
            )
            for i in range(204):
                tx.execute(
                    "INSERT INTO desk_modes(scope, bar_json, grill_mode, set_by, set_at_ms) VALUES(?, '[1]', 'off', 'test', 1797000000000)",
                    (f"[ap:DM{i:04d}]",),
                )

        cores, _ = l2_sessions.room_program_roots(room)
        assert len(cores) == 105
        assert "P0000" in cores and "P0104" in cores

        paged_msgs = l1_history._page_room_messages(room, to="role:primary", state="passed", limit=2)
        assert len(paged_msgs) == 5

        discovered = manager_turns._discover_room_managers(
            room, since_ms=1797000190000, until_ms=1797000300000, limit=2, use_born=True
        )
        assert {s["id"] for s in discovered} == {f"cc-mgr-born-{i}" for i in range(5)}

        modes = desk_records.load_modes(room)
        assert modes["default"] == {"bar": [1, 2], "grill": "auto"}
        assert len(modes["programs"]) == 204
        assert "[ap:DM0203]" in modes["programs"]
    finally:
        st.close()
