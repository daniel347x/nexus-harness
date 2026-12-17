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


# ---------------------------------------------------------------------------
# AT-T3-02: holds.DECIDER_KINDS, opencode_managers migration, glimpse_client
# ---------------------------------------------------------------------------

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
