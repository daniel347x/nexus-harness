"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P1 (AT-T3-01, AT-T3-02).

LOCKED contract: [ap:MBG56M] rev 4 (§1.1–§1.4, §5.1 P1–P4, §8 T3-P1, §9 AT-T3-01/AT-T3-02).
Covers:
- AT-T3-01: app_metadata.build_metadata() 12 top-level families, exact 10 view_summary.skip_headings
  shared with view_roots.py, 'in_wake' in standing_agents.WORDS, unified NOTE_LIMIT == 16000,
  fail-closed corrupt config handling, marks.Registry.descriptors() + zero serialized JS functions
  + [ap:R8N6LO] zero-write read-only Store.reader() mark polling, oc_history_settings.MARK_STORAGE.
- AT-T3-02: holds.DECIDER_KINDS is session_card.DECIDER_KINDS, opencode_managers.py additive
  4-column operations migration & idempotent backfill, glimpse_client discriminated render_request
  validation & tool_diff.capabilities_descriptor().
"""
from __future__ import annotations

import ast
import importlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
PANE = REPO / "transcription-pane"
PANE_TESTS = PANE / "tests"

REQUIRED_METADATA_KEYS = frozenset({
    "models",
    "providers",
    "family_display",
    "marks",
    "stamp_rows",
    "identities",
    "semantic_kinds",
    "note_parts",
    "view_summary",
    "standing_agents",
    "storage_families",
    "tool_diff",
})

EXPECTED_SKIP_HEADINGS = (
    "task",
    "purpose",
    "result",
    "overview",
    "description",
    "contents",
    "summary",
    "context",
    "background",
    "introduction",
)

EXPECTED_STANDING_WORDS = (
    "covering",
    "in_wake",
    "starting",
    "overdue",
    "stopped",
    "unknown",
)

EXPECTED_MARK_KINDS = (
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
)

SERIALIZED_JS_RE = re.compile(r"\bfunction\s*\(|=>|\beval\s*\(|\bnew\s+Function\b")


def _ensure_pane_path() -> None:
    for path in (str(PANE), str(SCRIPTS), str(PANE_TESTS)):
        if path not in sys.path:
            sys.path.insert(0, path)


def _walk_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str):
                yield k
            yield from _walk_strings(v)
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for item in obj:
            yield from _walk_strings(item)


# ---------------------------------------------------------------------------
# AT-T3-01: app_metadata, shared Python constants, marks descriptors & storage
# ---------------------------------------------------------------------------

def test_at_t3_01_app_metadata_12_families_and_zero_serialized_js():
    _ensure_pane_path()
    app_metadata = importlib.import_module("app_metadata")
    payload = app_metadata.build_metadata()

    assert isinstance(payload, dict)
    assert payload.get("schema_version") == 1
    assert isinstance(payload.get("commit"), str) and payload["commit"].strip()

    missing = REQUIRED_METADATA_KEYS - set(payload.keys())
    assert not missing, f"Missing required metadata families: {sorted(missing)}"

    # Providers & family_display (B1 / LG-267)
    providers = payload["providers"]
    assert isinstance(providers, dict)
    assert isinstance(providers.get("subscription_families"), dict) and providers["subscription_families"]
    assert isinstance(providers.get("providers"), dict) and providers["providers"]
    assert isinstance(payload["family_display"], dict) and payload["family_display"]

    # Marks descriptors (10 kinds, exact live what strings)
    marks_meta = payload["marks"]
    assert isinstance(marks_meta, dict)
    assert isinstance(marks_meta.get("cadence_ms"), int) and marks_meta["cadence_ms"] > 0
    assert isinstance(marks_meta.get("batch_limit"), int) and marks_meta["batch_limit"] > 0
    assert isinstance(marks_meta.get("document_batch_limit"), int) and marks_meta["document_batch_limit"] > 0
    assert isinstance(marks_meta.get("entity_patterns"), dict)
    assert set(marks_meta["entity_patterns"]) >= {"program", "session", "item", "view", "model", "tag"}
    kinds = marks_meta.get("kinds")
    assert isinstance(kinds, dict)
    assert set(kinds.keys()) == set(EXPECTED_MARK_KINDS)
    assert kinds["view-roots"]["what"] == "Recent roots change"
    assert kinds["item-favorites"]["what"] == "Star"
    for name, desc in kinds.items():
        assert desc["name"] == name
        assert desc["shape"] in ("sharded", "document")
        assert isinstance(desc["prefixes"], (list, tuple)) and desc["prefixes"]
        assert isinstance(desc["entity_kinds"], (list, tuple)) and desc["entity_kinds"]
        assert isinstance(desc["what"], str) and desc["what"]
        assert isinstance(desc["ops"], (list, tuple)) and desc["ops"]

    # Stamp rows & 30 live role colors
    stamp_rows = payload["stamp_rows"]
    assert isinstance(stamp_rows.get("roles"), list) and stamp_rows["roles"]
    role_colors = stamp_rows.get("role_colors")
    assert isinstance(role_colors, dict) and len(role_colors) >= 30

    # Identities (H19 anchor + memory + manager_session)
    identities = payload["identities"]
    assert isinstance(identities.get("anchor"), dict) and identities["anchor"]
    assert isinstance(identities.get("memory"), dict) and identities["memory"]
    assert isinstance(identities.get("manager_session"), dict) and identities["manager_session"]

    # Semantic kinds, note_parts, view_summary, standing_agents, storage_families, tool_diff
    assert payload["semantic_kinds"] == [
        "user", "assistant", "toolCarrier", "receipt", "task", "meta", "system", "shell", "unknown"
    ]
    note_parts = payload["note_parts"]
    assert list(note_parts["kinds"]) == ["dan", "summary", "overview"]
    assert list(note_parts["sources"]) == ["human_typed", "writer_structured", "model_verified"]
    assert note_parts["note_limit"] == 16000
    assert tuple(payload["view_summary"]["skip_headings"]) == EXPECTED_SKIP_HEADINGS
    assert isinstance(payload["standing_agents"], list) and payload["standing_agents"]
    for agent in payload["standing_agents"]:
        assert "in_wake" in agent.get("status_words", ()), agent
    assert isinstance(payload["storage_families"], list) and len(payload["storage_families"]) >= 14
    assert any(f.get("fallback") is True for f in payload["storage_families"])
    tool_diff_meta = payload["tool_diff"]
    assert isinstance(tool_diff_meta.get("capabilities"), dict)
    assert list(tool_diff_meta.get("coords", ())) == ["oldStart", "oldLines", "newStart", "newLines"]
    assert isinstance(tool_diff_meta.get("shell_reason"), str) and tool_diff_meta["shell_reason"]

    # N4: Zero serialized JS functions anywhere in metadata output
    serialized = json.dumps(payload)
    for text in _walk_strings(payload):
        assert not SERIALIZED_JS_RE.search(text), f"Serialized JS detected in metadata: {text!r}"
    assert "new Function" not in serialized


def test_at_t3_01_shared_constants_skip_headings_in_wake_and_note_limit():
    _ensure_pane_path()
    import item_stars
    import note_saves
    import session_notes
    import standing_agents
    import view_roots

    # Exact 10 skip headings exported from shared constant and honored by _description
    assert hasattr(view_roots, "VIEW_SUMMARY_SKIP_HEADINGS")
    assert tuple(view_roots.VIEW_SUMMARY_SKIP_HEADINGS) == EXPECTED_SKIP_HEADINGS
    for heading in EXPECTED_SKIP_HEADINGS:
        sample = f"## {heading.title()}\nActual meaningful summary line.\n"
        assert view_roots._description(sample) == "Actual meaningful summary line."

    # standing_agents.WORDS includes 'in_wake'
    assert tuple(standing_agents.WORDS) == EXPECTED_STANDING_WORDS

    # NOTE_LIMIT == 16000 unified onto note_saves.NOTE_LIMIT (no duplicate 16000 literals)
    assert note_saves.NOTE_LIMIT == 16000
    assert item_stars.NOTE_LIMIT == note_saves.NOTE_LIMIT == 16000
    assert session_notes.NOTE_LIMIT == note_saves.NOTE_LIMIT == 16000
    for rel in ("transcription-pane/item_stars.py", "transcription-pane/session_notes.py"):
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "NOTE_LIMIT":
                        assert not (isinstance(node.value, ast.Constant) and node.value.value == 16000), (
                            f"{rel}:{node.lineno} hardcodes NOTE_LIMIT = 16000 instead of aliasing note_saves.NOTE_LIMIT"
                        )


def test_at_t3_01_app_metadata_fails_closed_on_corrupt_config(tmp_path, monkeypatch):
    _ensure_pane_path()
    app_metadata = importlib.import_module("app_metadata")

    bad_config_dir = tmp_path / "config"
    bad_config_dir.mkdir()
    # Copy existing config files so only one registry is corrupted
    for src in (REPO / "config").iterdir():
        if src.is_file():
            (bad_config_dir / src.name).write_bytes(src.read_bytes())
    # Corrupt native_surface.toml and standing_roles.toml (and workflowy_pointers.toml if present)
    (bad_config_dir / "standing_roles.toml").write_text("[[[not valid toml", encoding="utf-8")
    (bad_config_dir / "native_surface.toml").write_text("[[[not valid toml", encoding="utf-8")
    (bad_config_dir / "workflowy_pointers.toml").write_text("[[[not valid toml", encoding="utf-8")
    (bad_config_dir / "allocator-providers.json").write_text("{corrupt json", encoding="utf-8")

    # Patch whichever config root attribute app_metadata uses, or pass repo_root/config_dir if accepted
    import inspect
    sig = inspect.signature(app_metadata.build_metadata)
    with pytest.raises(Exception):
        if "config_dir" in sig.parameters:
            app_metadata.build_metadata(config_dir=bad_config_dir)
        elif "repo_root" in sig.parameters:
            app_metadata.build_metadata(repo_root=tmp_path)
        else:
            for attr in ("CONFIG_DIR", "CONFIG", "REPO", "REPO_ROOT"):
                if hasattr(app_metadata, attr):
                    monkeypatch.setattr(app_metadata, attr, bad_config_dir if "CONFIG" in attr else tmp_path)
            if hasattr(app_metadata, "clear_cache"):
                app_metadata.clear_cache()
            app_metadata.build_metadata()


def test_at_t3_01_marks_registry_descriptors_and_readonly_polling(tmp_path, monkeypatch):
    _ensure_pane_path()
    import marks
    from _mark_store_fixture import T0, scenario, sql_rows
    from engine.store import Store
    from round_reads import RoundReads

    # Registry.descriptors() matches marks.KINDS 1:1
    reg = marks.Registry()
    assert hasattr(reg, "descriptors")
    descs = reg.descriptors()
    assert isinstance(descs, dict)
    assert set(descs["kinds"].keys()) == set(marks.KINDS.keys()) == set(EXPECTED_MARK_KINDS)
    assert descs["kinds"]["view-roots"]["what"] == "Recent roots change"
    assert descs["kinds"]["item-favorites"]["what"] == "Star"
    for kind_name, kind_cls in marks.KINDS.items():
        assert hasattr(kind_cls, "descriptor")
        assert hasattr(kind_cls, "shape")
        assert hasattr(kind_cls, "prefixes")
        assert hasattr(kind_cls, "entity_kinds")
        assert hasattr(kind_cls, "what")
        assert hasattr(kind_cls, "ops")
        assert descs["kinds"][kind_name]["name"] == kind_name

    # [ap:R8N6LO] zero-write read-only Store.reader() polling preserved (via W5-B.1 AppRoomHub)
    import app_room_hub
    import hub_fixture

    db_path, _settings = scenario(tmp_path, monkeypatch)
    sql_rows(db_path, "INSERT INTO mark_meta VALUES ('round_reads_since', ?, ?)", ("1234.5", T0))
    prev_hub = app_room_hub._default_hub
    hub = hub_fixture.bind(db_path)
    try:
        rr = RoundReads(clock=lambda: 1234.5)
        reg_live = marks.Registry({"round-reads": marks.RoundReadsKind(rr)})

        writes: list[str] = []
        orig_write = Store.write

        def spy_write(self, *args, **kwargs):
            writes.append(repr((args, kwargs)))
            return orig_write(self, *args, **kwargs)

        monkeypatch.setattr(Store, "write", spy_write)
        reply = reg_live.kind("round-reads").read("claude:cc-11111111-2222-4333-8444-555555555555", rev=None)
        assert reply["kind"] == "round-reads"
        assert writes == [], f"Read-only mark poll unexpectedly invoked Store.write: {writes}"
    finally:
        hub.stop()
        app_room_hub.set_hub(prev_hub)


def test_at_t3_01_oc_history_settings_mark_storage_aligned_and_stdlib_safe():
    _ensure_pane_path()
    import marks
    import oc_history_settings

    assert hasattr(oc_history_settings, "MARK_STORAGE"), "oc_history_settings.MARK_STORAGE must be defined"
    mark_storage = oc_history_settings.MARK_STORAGE
    assert isinstance(mark_storage, dict) and mark_storage

    kind_storage_keys = {
        getattr(cls, "storage_key", None)
        for cls in marks.KINDS.values()
        if getattr(cls, "storage_key", None) is not None
    }
    assert kind_storage_keys, "marks.KINDS classes must declare storage_key"
    assert kind_storage_keys <= (set(mark_storage.keys()) | {"item_favorites"})

    # Bare python3 -I import check (never imports transcription-pane at module load)
    proc = subprocess.run(
        [
            sys.executable, "-I", "-c",
            f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
            "import oc_history_settings; "
            "assert 'marks' not in sys.modules; "
            "assert isinstance(oc_history_settings.MARK_STORAGE, dict) and oc_history_settings.MARK_STORAGE",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Bare python3 -I import failed: {proc.stderr}"


# ---------------------------------------------------------------------------
# AT-T3-02: holds.DECIDER_KINDS, opencode_managers migration, glimpse_client
# ---------------------------------------------------------------------------

def test_at_t3_02_holds_decider_kinds_identity():
    _ensure_pane_path()
    import session_card
    from engine.meta import holds

    assert holds.DECIDER_KINDS is session_card.DECIDER_KINDS


def test_at_t3_02_opencode_managers_promoted_columns_migration_and_write(tmp_path):
    _ensure_pane_path()
    import opencode_managers

    db_path = tmp_path / "opencode-managers.sqlite3"
    # Seed a pre-T3 2-column SQLite database
    pre_record = {
        "operationId": "op-pre-t3-001",
        "kind": "launch",
        "managerSession": "Manager-Session-364-a",
        "sessionId": "ses_abc123456789",
        "status": "done",
    }
    con = sqlite3.connect(db_path)
    try:
        con.execute("CREATE TABLE operations (id TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("CREATE TABLE clock (id INTEGER PRIMARY KEY, stamp INTEGER, counter INTEGER)")
        con.execute("INSERT INTO operations VALUES (?, ?)", (pre_record["operationId"], json.dumps(pre_record)))
        con.commit()
    finally:
        con.close()

    mgr = opencode_managers.OpenCodeManagers(path=db_path)
    # First _db() triggers idempotent additive migration + backfill
    db = mgr._db()
    try:
        cols = {row[1] for row in db.execute("PRAGMA table_info(operations)").fetchall()}
        assert {"manager_ordinal", "manager_sub_ordinal", "intent_kind", "target_session_id"} <= cols

        idxs = {row[1] for row in db.execute("PRAGMA index_list(operations)").fetchall()}
        assert "operations_manager_idx" in idxs
        assert "operations_target_idx" in idxs

        row = db.execute(
            "SELECT manager_ordinal, manager_sub_ordinal, intent_kind, target_session_id "
            "FROM operations WHERE id = ?",
            ("op-pre-t3-001",),
        ).fetchone()
        assert row == (364, "a", "launch", "ses_abc123456789")

        # Write a new operation and confirm promoted columns populate on _write
        new_rec = {
            "operationId": "op-post-t3-002",
            "kind": "send",
            "managerSession": "Manager-Session-401",
            "sessionId": "ses_def987654321",
            "status": "running",
        }
        mgr._write(db, new_rec)
        db.commit()
        row2 = db.execute(
            "SELECT manager_ordinal, manager_sub_ordinal, intent_kind, target_session_id "
            "FROM operations WHERE id = ?",
            ("op-post-t3-002",),
        ).fetchone()
        assert row2 == (401, None, "send", "ses_def987654321")
    finally:
        db.close()

    # Re-opening _db() is idempotent and preserves backfilled rows
    db2 = mgr._db()
    try:
        assert db2.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 2
    finally:
        db2.close()


def test_at_t3_02_glimpse_client_discriminated_render_request_and_tool_diff():
    _ensure_pane_path()
    import glimpse_client
    import tool_diff

    # tool_diff.capabilities_descriptor() exists and reads config/native_surface.toml
    assert hasattr(tool_diff, "capabilities_descriptor")
    caps = tool_diff.capabilities_descriptor()
    assert isinstance(caps, dict) and caps

    # glimpse_client validates discriminated render_request
    valid_kinds = ("node", "subtree", "dock", "group", "tags", "symbols", "estate", "modal")
    validator = (
        getattr(glimpse_client, "validate_render_request", None)
        or getattr(glimpse_client, "parse_render_request", None)
        or getattr(glimpse_client.GlimpseClient, "validate_render_request", None)
    )
    assert validator is not None, (
        "glimpse_client must expose validate_render_request / parse_render_request for discriminated render_request"
    )

    for kind in valid_kinds:
        req = {"kind": kind}
        if kind in ("node", "subtree", "dock", "group", "estate"):
            req["ref"] = "[ap:ABC123]"
        elif kind == "tags":
            req["tags"] = ["opc-pane"]
            req["root"] = "25a49a99"
        elif kind == "symbols":
            req["symbols"] = ["build_metadata"]
            req["root"] = "25a49a99"
        validated = validator(req)
        assert isinstance(validated, dict) and validated.get("kind") == kind

    with pytest.raises((ValueError, glimpse_client.GlimpseError)):
        validator({"kind": "not_a_real_kind", "ref": "[ap:ABC123]"})
    with pytest.raises((ValueError, glimpse_client.GlimpseError)):
        validator({"ref": "[ap:ABC123]"})
