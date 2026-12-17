"""Unit 8 O4 locked Marks tests (`15-s15:322`): syntax-only addresses, migration/backfill removal, loud note_parts & fchmod.

Strictly isolated in tmp_path / Store.open(..., create=True) / Store.memory(); zero live-store touches.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

import mark_files
import memory.note_parts as note_parts_mod
from engine import identity
import engine.mark as mark_pkg
from engine.mark import MarkMigrationPendingError, MarkStore, addresses, schema as mark_schema, store
from engine.purge import schema as purge_schema
from engine.state import StateRefused, schema as state_schema
from engine.store import Store, StoreError


_SCRIPTS_DIR = Path(__file__).resolve().parent
_ADDRESSES_PATH = _SCRIPTS_DIR / "engine" / "mark" / "addresses.py"
_STORE_PATH = _SCRIPTS_DIR / "engine" / "mark" / "store.py"

_CC = "cc-11111111-2222-3333-4444-555555555555"
_CC_SUB = "cc-11111111-2222-3333-4444-555555555555/agent-a1_2"
_AGY = "agy-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
_OC = "ses_abcd-efgh"
_OC_LONG = "ses_" + "a" * 65
_BARE_UUID = "11111111-2222-3333-4444-555555555555"
_VIEW = "vw_0123456789abcdef"
_MODEL = "openai/gpt-6.1-sol"


def _assert_raises(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError(f"expected {exc_type.__name__} from {fn.__name__}({args!r}, {kwargs!r})")


def test_addresses_own_grammar_no_prefix_backend():
    """addresses.py owns its pure syntax-only grammar with zero seats import or prefix-derived backend."""
    tree = ast.parse(_ADDRESSES_PATH.read_text(encoding="utf-8"))
    forbidden_defs = {"backend_of_sid", "parse_legacy_view_key", "legacy_view_id"}
    forbidden_names = forbidden_defs | {"backend_of", "PREFIX_TO_BACKEND"}
    defined_names: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "hashlib", f"forbidden hashlib import: {alias.name}"
                assert "seats" not in alias.name, f"forbidden seats import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert "seats" not in mod, f"forbidden seats import: {mod}"
            assert mod != "hashlib", f"forbidden hashlib import: {mod}"
            for alias in node.names:
                assert alias.name not in forbidden_names, f"forbidden imported symbol: {alias.name}"
        elif isinstance(node, ast.Attribute):
            assert node.attr != "backend", "addresses.py must never read .backend"
        elif isinstance(node, ast.Name):
            assert node.id not in forbidden_names, f"forbidden reference: {node.id}"
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assert node.name not in forbidden_defs, f"forbidden definition: {node.name}"
            defined_names.add(node.name)

    assert {"MarkAddressKind", "MarkAddress", "parse_mark_address"} <= defined_names
    for deleted in forbidden_defs:
        assert not hasattr(addresses, deleted), f"deleted symbol still exported: {deleted}"
    assert addresses.ENGINES == ("claude", "antigravity", "opencode")

    # Program addresses (uppercase normalization, bracketed [ap:CORE] required)
    p_upper = addresses.parse_mark_address("program:[ap:ABC123]")
    assert p_upper.kind is addresses.MarkAddressKind.PROGRAM
    assert p_upper.canonical == "program:[ap:ABC123]"
    assert p_upper.value == "[ap:ABC123]"
    assert p_upper.session_id is None and p_upper.message_id is None and p_upper.call_id is None
    assert not hasattr(p_upper, "backend")

    p_lower = addresses.parse_mark_address("program:[ap:abc123]")
    assert p_lower == p_upper
    assert addresses.validate_subject("program:[ap:abc123]") == "program:[ap:ABC123]"

    # Session addresses across all three runtime id forms + Claude subagent + >64-char OpenCode
    for sid in (_CC, _CC_SUB, _AGY, _OC, _OC_LONG):
        parsed = addresses.parse_mark_address(f"session:{sid}")
        assert parsed.kind is addresses.MarkAddressKind.SESSION
        assert parsed.canonical == f"session:{sid}"
        assert parsed.value == sid
        assert parsed.session_id == sid
        assert parsed.message_id is None and parsed.call_id is None
        assert not hasattr(parsed, "backend")
        assert addresses.validate_subject(f"session:{sid}") == f"session:{sid}"
        assert addresses.round_reads_range(sid) == (f"turn:{sid}@", f"turn:{sid}A")

    # Turn addresses with and without call_id
    t_msg = addresses.parse_mark_address(f"turn:{_CC}@msg_1")
    assert t_msg.kind is addresses.MarkAddressKind.TURN
    assert t_msg.canonical == f"turn:{_CC}@msg_1"
    assert t_msg.value == f"{_CC}@msg_1"
    assert t_msg.session_id == _CC and t_msg.message_id == "msg_1" and t_msg.call_id is None
    assert not hasattr(t_msg, "backend")

    t_call = addresses.parse_mark_address(f"turn:{_CC_SUB}@msg_1/toolu_1")
    assert t_call.kind is addresses.MarkAddressKind.TURN
    assert t_call.canonical == f"turn:{_CC_SUB}@msg_1/toolu_1"
    assert t_call.value == f"{_CC_SUB}@msg_1/toolu_1"
    assert t_call.session_id == _CC_SUB and t_call.message_id == "msg_1" and t_call.call_id == "toolu_1"
    assert not hasattr(t_call, "backend")

    # View and model addresses
    for view_id in (_VIEW, "vw_01234567", "vw_" + "f" * 37):
        pv = addresses.parse_mark_address(f"view:{view_id}")
        assert pv.kind is addresses.MarkAddressKind.VIEW
        assert pv.canonical == f"view:{view_id}" and pv.value == view_id
        assert not hasattr(pv, "backend")

    pm = addresses.parse_mark_address(f"model:{_MODEL}")
    assert pm.kind is addresses.MarkAddressKind.MODEL
    assert pm.canonical == f"model:{_MODEL}" and pm.value == _MODEL
    assert not hasattr(pm, "backend")

    # allowed_kinds filtering (enum values, strings, mismatch, invalid kind)
    assert addresses.parse_mark_address(
        f"session:{_CC}", allowed_kinds=(addresses.MarkAddressKind.SESSION,)
    ).kind is addresses.MarkAddressKind.SESSION
    assert addresses.parse_mark_address(
        f"session:{_CC}", allowed_kinds=("session",)
    ).kind is addresses.MarkAddressKind.SESSION
    _assert_raises(
        addresses.MarkAddressError,
        addresses.parse_mark_address,
        f"session:{_CC}",
        allowed_kinds=(addresses.MarkAddressKind.PROGRAM,),
    )
    _assert_raises(
        ValueError,
        addresses.parse_mark_address,
        f"session:{_CC}",
        allowed_kinds=("bogus",),
    )

    # subject_for_note valid & refused cases
    assert addresses.subject_for_note("program", "[ap:abc123]") == "program:[ap:ABC123]"
    assert addresses.subject_for_note("session", _AGY) == f"session:{_AGY}"
    assert addresses.subject_for_note("turn", f"{_OC}@msg_1/toolu_1") == f"turn:{_OC}@msg_1/toolu_1"
    assert addresses.subject_for_note("view_saved", _VIEW) == f"view:{_VIEW}"
    assert addresses.subject_for_note("view_recent", _VIEW) == f"view:{_VIEW}"
    for bad_kind, bad_id in (
        ("unknown", _CC),
        (None, _CC),
        ("session", ""),
        ("session", None),
        ("session", _BARE_UUID),
    ):
        _assert_raises(addresses.MarkAddressError, addresses.subject_for_note, bad_kind, bad_id)

    # Refusals on parse_mark_address / validate_subject / round_reads_range
    bad_addresses = (
        _BARE_UUID,
        f"session:{_BARE_UUID}",
        f"turn:{_BARE_UUID}@msg_1",
        "program:ap:ABC123",
        "program:ABC123",
        "program:3f3754e2",
        f"program:{_BARE_UUID}",
        "program:[ap:AB]",
        "program:[ap:" + "A" * 17 + "]",
        "session:cc-not-a-uuid",
        "session:agy-not-a-uuid",
        "session:ses_abc",
        "session:",
        "view:vw_1234567",
        "view:vw_" + "a" * 38,
        "view:vw_01234567ABCDEF",
        "view:node:ap:ABC",
        "model:noprovider",
        "model:openai/bad space",
        "model:/model",
        "model:openai/",
        f"turn:{_CC}@",
        f"turn:{_CC}@msg_1/",
        f"turn:{_CC}@msg/bad/call",
        "turn:@msg_1",
        f"turn:{_CC}@/toolu_1",
        f"item:{_CC}@msg_1",
        "",
        None,
        123,
    )
    for bad in bad_addresses:
        err = _assert_raises(addresses.MarkAddressError, addresses.parse_mark_address, bad)
        assert isinstance(err, ValueError)
        _assert_raises(addresses.MarkAddressError, addresses.validate_subject, bad)

    for bad_sid in (_BARE_UUID, "ses_abc", "cc-not-a-uuid", "", None, 123):
        _assert_raises(addresses.MarkAddressError, addresses.round_reads_range, bad_sid)

    # to_canonical: legacy <engine> token validated strictly against ENGINES (NEVER sid prefix)
    assert addresses.to_canonical("program:W5AP01") == "program:[ap:W5AP01]"
    assert addresses.to_canonical(f"session:claude:{_CC}") == f"session:{_CC}"
    assert addresses.to_canonical(f"item:opencode:{_OC}@msg_1/call_1") == f"turn:{_OC}@msg_1/call_1"

    # Cross-prefix proof: engine token is NOT matched against sid prefix
    assert addresses.to_canonical(f"session:claude:{_OC}") == f"session:{_OC}"
    assert addresses.to_canonical(f"session:antigravity:{_CC}") == f"session:{_CC}"
    assert addresses.to_canonical(f"session:opencode:{_AGY}") == f"session:{_AGY}"
    assert addresses.to_canonical(f"item:opencode:{_CC}@msg_1") == f"turn:{_CC}@msg_1"
    assert addresses.to_canonical(f"item:claude:{_AGY}@msg_2/call_2") == f"turn:{_AGY}@msg_2/call_2"

    # Backend-free wire keys admitted
    assert addresses.to_canonical(f"session:{_CC}") == f"session:{_CC}"
    assert addresses.to_canonical(f"session:{_AGY}") == f"session:{_AGY}"
    assert addresses.to_canonical(f"session:{_OC}") == f"session:{_OC}"
    assert addresses.to_canonical(f"item:{_AGY}@msg_2/call_1") == f"turn:{_AGY}@msg_2/call_1"
    assert addresses.to_canonical(f"view:{_VIEW}") == f"view:{_VIEW}"
    assert addresses.to_canonical(f"model:{_MODEL}") == f"model:{_MODEL}"

    # Invalid wire keys refused
    for bad_wire in (
        f"session:bogus:{_CC}",
        f"item:bogus:{_CC}@msg_1",
        f"session::{_CC}",
        f"item::{_CC}@msg_1",
        "session:claude:",
        "item:claude:@msg_1",
        "program:w5ap01",
        "program:[ap:W5AP01]",
        f"turn:{_CC}@msg_1",
        None,
        123,
    ):
        _assert_raises(addresses.MarkAddressError, addresses.to_canonical, bad_wire)

    # to_wire: engine-free by default; optional explicit engine checked strictly against ENGINES
    assert addresses.to_wire("program:[ap:W5AP01]") == "program:W5AP01"
    assert addresses.to_wire("program:[ap:w5ap01]") == "program:W5AP01"
    assert addresses.to_wire(f"view:{_VIEW}") == f"view:{_VIEW}"
    assert addresses.to_wire(f"model:{_MODEL}") == f"model:{_MODEL}"
    assert addresses.to_wire(f"session:{_CC}") == f"session:{_CC}"
    assert addresses.to_wire(f"session:{_AGY}") == f"session:{_AGY}"
    assert addresses.to_wire(f"session:{_OC}") == f"session:{_OC}"
    assert addresses.to_wire(f"turn:{_CC}@msg_1/toolu_1") == f"item:{_CC}@msg_1/toolu_1"
    assert addresses.to_wire(f"turn:{_OC}@msg_1") == f"item:{_OC}@msg_1"

    # Explicit engine parameter (cross-prefix admitted; unknown engine or non-session/turn refused)
    assert addresses.to_wire(f"session:{_OC}", engine="claude") == f"session:claude:{_OC}"
    assert addresses.to_wire(f"turn:{_CC}@msg_1", engine="opencode") == f"item:opencode:{_CC}@msg_1"
    assert addresses.to_wire(f"session:{_AGY}", engine="antigravity") == f"session:antigravity:{_AGY}"
    for bad_subject, bad_engine in (
        (f"session:{_CC}", "bogus"),
        (f"session:{_CC}", ""),
        (f"session:{_CC}", 123),
        (f"turn:{_CC}@msg_1", "bogus"),
        ("program:[ap:W5AP01]", "claude"),
        (f"view:{_VIEW}", "claude"),
        (f"model:{_MODEL}", "claude"),
    ):
        _assert_raises(addresses.MarkAddressError, addresses.to_wire, bad_subject, engine=bad_engine)

    # Round-trip consistency (engine-free and explicit engine)
    for subject in (
        "program:[ap:W5AP01]",
        f"session:{_CC}",
        f"session:{_AGY}",
        f"session:{_OC}",
        f"turn:{_CC}@msg_1",
        f"turn:{_CC_SUB}@msg_1/toolu_1",
        f"view:{_VIEW}",
        f"model:{_MODEL}",
    ):
        assert addresses.to_canonical(addresses.to_wire(subject)) == subject

    for subject in (f"session:{_CC}", f"session:{_OC}", f"turn:{_AGY}@msg_2/call_1"):
        for engine in addresses.ENGINES:
            assert addresses.to_canonical(addresses.to_wire(subject, engine=engine)) == subject


def test_mark_revision_drops_prefix_shard():
    """store.py drops backend_of_sid and keys round-reads revisions strictly by sid."""
    tree = ast.parse(_STORE_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                assert alias.name != "backend_of_sid", "store.py must not import backend_of_sid"
        elif isinstance(node, ast.Name):
            assert node.id != "backend_of_sid", "store.py must not reference backend_of_sid"

    for sid in (_CC, _CC_SUB, _AGY, _OC, _OC_LONG):
        assert store._mark_revision("read", f"turn:{sid}@msg_1") == ("round-reads", sid)

    assert store._mark_revision("star", "program:[ap:ABC123]") == ("stars", None)
    assert store._mark_revision("star", f"turn:{_CC}@msg_1") == ("item-favorites", None)
    assert store._mark_revision("keep", f"session:{_CC}") == ("stars", None)
    assert store._mark_revision("keep", f"turn:{_CC}@msg_1") == ("item-favorites", None)
    assert store._mark_revision("tag", f"turn:{_CC}@msg_1") == ("item-tags", None)
    assert store._mark_revision("showcase", f"session:{_CC}") == ("showcase", None)
    assert store._mark_revision("bookmark", f"view:{_VIEW}") == ("bookmarks", None)
    assert store._mark_revision("name", f"session:{_CC}") == ("session-names", None)
    assert store._mark_revision("model", f"model:{_MODEL}") == ("model-choices", None)


def test_mark_addresses_schema_and_room_import_cleanly():
    """engine.mark.addresses, engine.mark.schema, and engine.room.Room all import cleanly."""
    import engine.mark.addresses as mark_addresses
    import engine.mark.schema as mark_schema
    from engine.room import Room

    assert mark_schema.SCHEMA_NAME == "mark"
    assert Room.__name__ == "Room"
    assert mark_addresses.parse_mark_address is addresses.parse_mark_address
    assert mark_addresses.MarkAddressKind is addresses.MarkAddressKind


def test_no_migration_gate_or_backfill(tmp_path: Path):
    """Migration gates, backfill_capture_meta, schema probes, _bump_rev swallow, and retired importers are gone."""
    source_text = _STORE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source_text)
    forbidden_names = {
        "_table_exists",
        "_migrated_value",
        "is_migrated",
        "require_migrated",
        "admit_fresh",
        "mark_migrated_for_test",
        "backfill_capture_meta",
        "ImportSummary",
        "ParityReport",
        "table_sql",
        "sqlite_master",
        "record_kind",
    }
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assert node.name not in forbidden_names, f"forbidden definition in store.py: {node.name}"
        elif isinstance(node, ast.Name):
            assert node.id not in forbidden_names, f"forbidden reference in store.py: {node.id}"
        elif isinstance(node, ast.Attribute):
            assert node.attr not in forbidden_names, f"forbidden attribute in store.py: {node.attr}"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert "sqlite_master" not in node.value
            assert "record_kind" not in node.value

    for deleted in ("backfill_capture_meta", "ImportSummary", "ParityReport"):
        assert not hasattr(store, deleted), f"deleted symbol still on store: {deleted}"
    for deleted in ("_table_exists", "_migrated_value", "is_migrated", "require_migrated",
                    "admit_fresh", "mark_migrated_for_test"):
        assert not hasattr(MarkStore, deleted), f"deleted method still on MarkStore: {deleted}"
    assert MarkMigrationPendingError is addresses.MarkMigrationPendingError
    assert mark_pkg.MarkMigrationPendingError is addresses.MarkMigrationPendingError

    # Retired importers deleted whole.
    assert not (_SCRIPTS_DIR / "oc_marks.py").exists()
    assert not (_SCRIPTS_DIR / "engine" / "mark" / "migrate.py").exists()

    # MarkStore.open defaults create=False and refuses missing store loudly.
    missing_db = tmp_path / "missing" / "engine.sqlite3"
    with pytest.raises(StoreError, match="store_missing"):
        MarkStore.open(missing_db)
    assert not missing_db.exists()

    # Fresh store writes marks, tag defs, notes, and views immediately without any migration gate.
    db_path = tmp_path / "fresh" / "engine.sqlite3"
    marks = MarkStore.open(db_path, create=True, clock=lambda: 1_800_000_000.0)
    try:
        state_schema.ensure(marks._store)
        purge_schema.ensure(marks._store)
        m = marks.set_mark(f"session:{_CC}", "star")
        assert m.subject == f"session:{_CC}" and m.version == 1
        tag = marks.put_tag_def("prio", name="Priority", color="amber")
        assert tag.tag_id == "prio"
        note, outcome = marks.put_note(
            "session",
            _CC,
            text="human words",
            captured='{"text":"captured snippet","role":"user"}',
        )
        assert outcome.outcome == "saved" and note.capture_meta is not None
        listed = marks.list_notes("session", include_captured=False)
        assert len(listed) == 1 and listed[0].captured is None and listed[0].capture_meta == note.capture_meta
        view = marks.open_view("dock", "abcd1234", render_spec={"dock": "abcd1234"}, root_title="Dock")
        assert view.view_id.startswith("vw_")

        # _bump_rev raises loudly on corrupt non-integer revision metadata (zero swallow to 0).
        marks.set_meta("rev:stars", "not-an-integer")
        with pytest.raises(ValueError):
            marks.set_mark("program:[ap:ABC123]", "star")
    finally:
        marks.close()

    # Existing store opens cleanly with default create=False.
    reopened = MarkStore.open(db_path)
    try:
        assert reopened.get_mark(f"session:{_CC}", "star") is not None
    finally:
        reopened.close()


def test_note_parts_no_swallow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """_replace_note_parts propagates memory.note_parts.labelled errors loudly and mark_files.publish propagates fchmod OSError."""
    db_path = tmp_path / "notes" / "engine.sqlite3"
    store_obj = Store.open(db_path, create=True)
    mark_schema.ensure(store_obj)
    marks = MarkStore(store_obj, clock=lambda: 1_800_000_000.0)
    try:
        # 1. Plain human-typed note where labelled returns None stores one 'dan' / 'human_typed' part.
        row, outcome = marks.put_note("session", _CC, text="plain note from Dan")
        assert outcome.outcome == "saved"
        assert len(row.parts) == 1
        assert row.parts[0].kind == "dan"
        assert row.parts[0].authorship_source == "human_typed"
        assert row.parts[0].text == "plain note from Dan"

        # 2. Valid checksum-covered browser-writer envelope stores structured spans.
        body = "**Dan's words:**\nkeep this\n**Topic summary:**\nsummary line\n"
        sha = note_parts_mod.digest(body)
        enveloped = f"<!-- app-note-parts:v1 sha256={sha} -->\n{body}"
        env_row, _ = marks.put_note("session", _AGY, text=enveloped)
        assert len(env_row.parts) > 1
        assert all(p.authorship_source == "writer_structured" for p in env_row.parts)
        assert any(p.kind == "dan" and "keep this" in p.text for p in env_row.parts)

        # 3. Any exception from memory.note_parts.labelled propagates loudly instead of falling back to 'dan'.
        def boom(_text: str):
            raise note_parts_mod.PartitionError("corrupt partition envelope")

        monkeypatch.setattr(note_parts_mod, "labelled", boom)
        with pytest.raises(note_parts_mod.PartitionError, match="corrupt partition envelope"):
            marks.put_note("session", _OC, text="must not fall back to dan")
        assert marks.get_note("session", _OC, include_parts=True) is None
    finally:
        store_obj.close()

    # 4. mark_files.publish propagates os.fchmod OSError loudly and leaves no temp file.
    def deny_fchmod(_fd: int, _mode: int):
        raise PermissionError("fchmod denied")

    monkeypatch.setattr(os, "fchmod", deny_fchmod)
    target = tmp_path / "pub" / "marks.json"
    with pytest.raises(PermissionError, match="fchmod denied"):
        mark_files.publish(target, b"{}")
    assert not target.exists()
    assert not list(target.parent.glob(".*.tmp"))


def test_x12_purge_fence_preserved_after_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """MarkStore.set_mark preserves read-only X12 purge fence for session: and program: subjects."""
    seen: list[tuple[str, str | None, str | None]] = []

    def fence(tx, *, phase, session=None, program=None, **_kwargs):
        seen.append((phase, session, program))
        if phase == "session_fence" and session == _CC:
            raise StateRefused("purge_in_progress", "deleting")
        if phase == "program_fence" and program == "[ap:ABC123]":
            raise StateRefused("purge_in_progress", "deleting")

    class _Exts:
        def hooks_for(self, name: str):
            return [("F2", fence)] if name == "X12" else []

    monkeypatch.setattr(identity, "load_extension_fillers", lambda: _Exts())
    store_obj = Store.open(tmp_path / "x12" / "engine.sqlite3", create=True)
    state_schema.ensure(store_obj)
    mark_schema.ensure(store_obj)
    marks = MarkStore(store_obj, clock=lambda: 1_800_000_000.0)
    try:
        with pytest.raises(StateRefused) as exc_s:
            marks.set_mark(f"session:{_CC}", "star")
        assert exc_s.value.code == "purge_in_progress"
        with pytest.raises(StateRefused) as exc_p:
            marks.set_mark("program:[ap:abc123]", "star")
        assert exc_p.value.code == "purge_in_progress"
        assert seen == [("session_fence", _CC, None), ("program_fence", None, "[ap:ABC123]")]
        assert marks.list_marks() == []
    finally:
        store_obj.close()
