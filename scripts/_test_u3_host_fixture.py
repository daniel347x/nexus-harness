"""Private test-only shared Destination 2 union-store and Workflowy config fixture helper for Unit 3 host tests.

Zero production code changes and zero compatibility imports: wires private tmp_path / Store.memory()
fixtures cleanly against live config/field_ownership.toml schemas, engine.state.*_write_modules(),
and workflowy_endpoint.DEFAULT_OPENCODE_CONFIG.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import types
from typing import Any

from engine import identity
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.neon_gate import schema as neon_gate_schema
from engine.operations import ensure as operations_ensure
from engine.purge import schema as purge_schema
from engine.state import (
    close_write_modules,
    drain_write_modules,
    failed_start_write_modules,
    reopen_write_modules,
    resume_write_modules,
    schema as state_schema,
    seal_write_modules,
    seat_write_modules,
    start_write_modules,
    stop_write_modules,
)
from engine.store import Store as EngineStore
from engine.supervision import schema as supervision_schema
import workflowy_endpoint


def ensure_union_schemas(store: EngineStore, *, open_neon_gate: bool = True) -> EngineStore:
    """Ensure every union EngineStore schema required by live config/field_ownership.toml."""
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    operations_ensure(store)
    neon_gate_schema.ensure(store)
    if open_neon_gate:
        with store.write("neon_gate") as tx:
            tx.execute(
                "INSERT OR IGNORE INTO neon_gate (id, state, set_at, set_by, version) "
                "VALUES (1, 'open', '2026-12-15T00:00:00Z', 'cc-test-seed', 1)"
            )
    return store


def open_union_engine_store(
    path: Path | None = None,
    *,
    open_neon_gate: bool = True,
) -> EngineStore:
    """Open a private memory or tmp_path EngineStore with all union schemas ensured."""
    store = EngineStore.memory() if path is None else EngineStore.open(path, create=True)
    return ensure_union_schemas(store, open_neon_gate=open_neon_gate)


def seed_login_selection(
    store: EngineStore,
    *,
    engine: str = "claude",
    label: str = "test-default",
    config_dir: str = "/tmp/test-claude",
    identity_value: str = "test@example.test",
    scope: str = "acct/org",
    version: int = 1,
    selected_at: float = 1000.0,
    selected_by: str = "cc-test-seed",
) -> None:
    """Seed one login_selection row using the live 8-column Destination 2 schema."""
    with store.write("login") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO login_selection "
            "(engine, label, config_dir, identity, scope, version, selected_at, selected_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (engine, label, config_dir, identity_value, scope, version, selected_at, selected_by),
        )


def bind_f1_and_f4_ownership(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    name: str = "_test_u3_f1_stub",
) -> Path:
    """Point identity.DEFAULT_OWNERSHIP_CONFIG at a private TOML with a test-named F1 X1 stub + real F4 X14."""
    mod = types.ModuleType(name)
    mod.make_f1 = lambda ctx: {"X1": lambda tx, **kw: None}
    monkeypatch.setitem(sys.modules, name, mod)
    cfg = tmp_path / f"{name}.toml"
    cfg.write_text(
        "message_key_families = []\n\n"
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{name}:make_f1"\ninterfaces = ["X1"]\n\n'
        '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\n'
        'interfaces = ["X14"]\nstore_modules = []\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    return cfg


def stage_workflowy_config(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    url: str = "http://127.0.0.1:8766/mcp",
    token: str = "test-stage-token",
) -> Path:
    """Stage a private tmp_path OpenCode MCP config and point workflowy_endpoint.DEFAULT_OPENCODE_CONFIG at it."""
    tok_file = tmp_path / "wf-token.txt"
    tok_file.write_text(f"{token}\n", encoding="utf-8")
    cfg = tmp_path / "opencode-wf.json"
    cfg.write_text(
        json.dumps(
            {
                "mcp": {
                    "servers": {
                        "workflowy": {
                            "type": "remote",
                            "url": url,
                            "headers": {"Authorization": f"Bearer {{file:{tok_file}}}"},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg)
    return cfg


__all__ = [
    "bind_f1_and_f4_ownership",
    "close_write_modules",
    "drain_write_modules",
    "ensure_union_schemas",
    "failed_start_write_modules",
    "open_union_engine_store",
    "reopen_write_modules",
    "resume_write_modules",
    "seal_write_modules",
    "seat_write_modules",
    "seed_login_selection",
    "stage_workflowy_config",
    "start_write_modules",
    "stop_write_modules",
]
