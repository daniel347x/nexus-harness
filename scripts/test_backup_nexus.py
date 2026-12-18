"""Strict NEXUS v1 Group G decoding and Group H plain-export verification ([ap:3JZWO0], MasterSpec [ap:K22O85]).

Group G is the NEXUS daemon's Workflowy nodes cache: a `SnapshotEnvelope` with
`snapshot_schema_version == 1` that wraps the list at `nodes_export.nodes`, named by a
`CoherenceManifest` with `schema_version == 1`. A bare top-level `nodes` list and any other
schema version must fail loudly, never produce `nodes=None`. Group H's plain Workflowy export
JSON carries no envelope and is still verified by pure JSON + bytes + SHA-256.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from backup import catalog, engine, health, vault


class _FakeSystemd:
    def unit_states(self, units):
        return {}


class _FixedClock:
    def __init__(self, dt: datetime) -> None:
        self.dt = dt

    def utc_now(self) -> datetime:
        return self.dt

    def local_now(self) -> datetime:
        return self.dt.astimezone()


def _ports(dt: datetime) -> engine.BackupPorts:
    return engine.BackupPorts(
        _FakeSystemd(),
        vault.DefaultLibrarySettingsPort(),
        vault.DefaultSudoReadPort(),
        _FixedClock(dt),
        due_ring_port=(lambda *a, **kw: []),
    )


class _Missing:
    def __repr__(self) -> str:  # pragma: no cover - debugging aid only
        return "<missing>"


_MISSING = _Missing()


def _write_nexus_snapshot(
    path: Path,
    nodes: int,
    *,
    version: Any = 1,
    wrapper: str = "envelope",
    epoch_number: int = 77,
    epoch_id: str = "b" * 32,
) -> None:
    if wrapper == "bare":
        payload: Any = {"nodes": [{"id": i} for i in range(nodes)]}
    elif wrapper == "nodes_export_not_list":
        payload = {"snapshot_schema_version": 1, "nodes_export": {"nodes": "not-a-list"}}
    else:
        payload = {
            "snapshot_schema_version": version,
            "snapshot_timestamp": "2026-12-09T10:00:00Z",
            "account_scope_id": "a" * 32,
            "epoch_number": epoch_number,
            "epoch_id": epoch_id,
            "incorporated_through_seq": 0,
            "publication_kind": "full_refresh",
            "nodes_export": {"nodes": [{"id": i} for i in range(nodes)]},
        }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _make_nodes_env(
    tmp_path: Path,
    *,
    nodes: int = 1200,
    manifest_schema: Any = 1,
    snapshot_kwargs: dict | None = None,
    with_library: bool = False,
):
    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    daemon = tmp_path / "daemon"
    lib_root = tmp_path / "library" if with_library else None
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".config" / "opencode" / "cfg.json").write_text('{"a": 1}\n', encoding="utf-8")
    coh = daemon / "cartographer_jobs" / ".coherence" / ("a" * 32)
    coh.mkdir(parents=True)
    snapshot = daemon / "20261209-100000_nodes_export_snapshot.json"
    _write_nexus_snapshot(snapshot, nodes, **(snapshot_kwargs or {}))
    manifest: dict[str, Any] = {
        "updated_at": "2026-12-09T10:00:00Z",
        "base_snapshot_path": str(snapshot),
    }
    if manifest_schema is not _MISSING:
        manifest["schema_version"] = manifest_schema
    (coh / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    cfg = {
        "schema_version": 2,
        "user": "tester",
        "home": str(home),
        "local_root": str(local_root),
        "library_root": str(lib_root) if lib_root else None,
        "library_credentials": "none",
        "state_dir": str(state_dir),
        "decisions_dir": str(dec_dir),
        "universal_excludes": ["*.lock", "*.pid", "*.tmp", "*.part"],
        "watched_roots": [".config"],
        "known_unbacked": {},
        "known_ephemeral": {},
        "retention_domains": {
            "nodes": {"keep": {"max_copies": 1000, "1h": 4, "daily": 4}, "max_removals_per_run": 4},
            "library-daily": {"keep": {"max_copies": 5, "daily": 3}, "max_removals_per_run": 4},
            "library-weekly": {"keep": {"max_copies": 5, "weekly": 2}, "max_removals_per_run": 4},
        },
        "max_removals_per_run": 4,
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 1024, "db_min_bytes": 1024},
        "backup_due_s": {
            "1h": 9000,
            "verify": 691200,
            **({"library-daily": 93600} if with_library else {}),
        },
        "stale_minutes": {"1h": 150, "library": 1560, "verify": 11520},
        "busy_fail_minutes": {"default": 40, "1h": 40},
        "stage_reserve_bytes": 1024 * 1024,
        "gzip_workers": 2,
        "groups": {
            "G": {
                "title": "Workflowy nodes",
                "kind": "nodes",
                "root": str(daemon),
                "criticality": "critical",
                "retention_domain": "nodes",
                "shrink_policy": "floor_only",
                "shrink_floor": {"min_nodes": 1000},
                "folder": "nodes",
                "level": 1,
                "tiers": ["1h"],
            },
        },
    }
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat = catalog.load_catalog(cfg_path, dec_dir)
    vault.init_vaults(cat)
    return cat, home, local_root, daemon, snapshot, lib_root


def test_group_g_packs_and_verifies_nexus_v1_nodes_export(tmp_path):
    """A real NEXUS v1 envelope packs its nodes_export.nodes count and verifies cleanly for Group G."""
    cat, _home, local_root, _daemon, _snapshot, _lib = _make_nodes_env(tmp_path, nodes=1200)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)

    code, entry = engine.run_tier(cat, "1h", _ports(t0))
    assert code == 0, entry
    snap = entry["snapshots"][0]
    receipt = json.loads((local_root / "snapshots" / snap / "receipt.json").read_text(encoding="utf-8"))
    g = receipt["groups"]["G"]
    assert g["status"] == "ok"
    assert g["nodes"] == 1200  # nodes_export.nodes, never a silent None
    assert g["snapshot_schema_version"] == 1
    assert g["epoch_number"] == 77
    assert g["epoch_id"] == "b" * 32
    assert (local_root / "snapshots" / snap / "G.json.gz").is_file()
    assert entry["alarms"] == []  # floor_only: 1200 nodes is above the 1000 floor

    vcode, ventry = engine.run_verify(cat, _ports(t0 + timedelta(minutes=5)))
    assert vcode == 0, ventry
    assert ventry["checks"]["G"]["status"] == "ok", ventry["checks"]["G"]
    assert ventry["checks"]["G"]["nodes"] == 1200
    assert ventry["checks"]["G"]["snapshot_schema_version"] == 1


@pytest.mark.parametrize(
    "snapshot_kwargs",
    [
        {"wrapper": "bare"},
        {"version": 2},
        {"version": None},
        {"wrapper": "nodes_export_not_list"},
    ],
)
def test_group_g_rejects_anything_but_a_strict_v1_envelope(tmp_path, snapshot_kwargs):
    """A bare top-level `nodes` list or a wrong/absent schema version fails loudly; never nodes=None."""
    cat, _home, _local_root, _daemon, _snapshot, _lib = _make_nodes_env(tmp_path, snapshot_kwargs=snapshot_kwargs)
    pack_dir = tmp_path / "pack"
    pack_dir.mkdir()

    g = engine.pack_nodes_group(cat, cat.groups["G"], pack_dir)
    assert g["status"] == "failed"
    assert "nodes" not in g or g.get("nodes") is None
    assert not (pack_dir / "G.json.gz").exists()  # nothing published from an unreadable envelope
    error = str(g.get("error") or "")
    assert "NEXUS snapshot_schema_version" in error or "nodes_export" in error

    # The run fails loudly too (a critical Group G failure is never a successful 1h run).
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    code, entry = engine.run_tier(cat, "1h", _ports(t0))
    assert code == 1, entry
    assert entry["outcome"] == "failed"
    assert "G" in (entry.get("failures") or [""])[0]


@pytest.mark.parametrize("manifest_schema", [_MISSING, 2, None])
def test_group_g_rejects_a_coherence_manifest_without_schema_version_1(tmp_path, manifest_schema):
    """The CoherenceManifest itself must carry schema_version 1 before base_snapshot_path is trusted."""
    cat, _home, _local_root, daemon, _snapshot, _lib = _make_nodes_env(tmp_path, manifest_schema=manifest_schema)
    import nexus_adapter
    with pytest.raises(nexus_adapter.NexusAdapterError) as caught:
        nexus_adapter.find_coherence_manifest(daemon)
    assert caught.value.code == "unsupported_manifest_schema"

    pack_dir = tmp_path / "pack"
    pack_dir.mkdir()
    g = engine.pack_nodes_group(cat, cat.groups["G"], pack_dir)
    assert g["status"] == "failed"
    assert "coherence manifest schema_version" in str(g.get("error") or "")

    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    code, entry = engine.run_tier(cat, "1h", _ports(t0))
    assert code == 1, entry


def _write_library_export_set(lib_root: Path, *, name: str, payload: bytes, bytes_override: int | None = None, sha_override: str | None = None) -> None:
    folder = lib_root / "exports" / f"{name}-exports"
    folder.mkdir(parents=True)
    (folder / "20261209T100000Z.json.gz").write_bytes(gzip.compress(payload))
    (folder / "receipt.json").write_text(
        json.dumps(
            {
                "tool": "oc-backup",
                "version": 2,
                "set": f"{name}-exports",
                "kind": "exports",
                "finished_at": "2026-12-09T10:05:00Z",
                "items": {
                    "H": {
                        "status": "ok",
                        "exports": {
                            "20261209T100000Z.json.gz": {
                                "file": "20261209T100000Z.json.gz",
                                "bytes": bytes_override if bytes_override is not None else len(payload),
                                "raw_sha256": sha_override if sha_override is not None else hashlib.sha256(payload).hexdigest(),
                                "masked": False,
                            }
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )


def test_group_h_plain_export_json_still_verifies(tmp_path):
    """Group H's Library copies hold plain Workflowy export JSON (no envelope): pure bytes+JSON+SHA-256."""
    cat, _home, _local_root, _daemon, _snapshot, lib_root = _make_nodes_env(tmp_path, with_library=True)
    assert lib_root is not None
    plain = json.dumps({"nodes": [{"id": "n1"}, {"id": "n2"}]}).encode("utf-8")
    _write_library_export_set(lib_root, name="20261209T1000Z", payload=plain)
    t0 = datetime(2026, 12, 9, 10, 10, tzinfo=timezone.utc)

    _code, ventry = engine.run_verify(cat, _ports(t0))
    assert ventry["checks"]["Library exports"]["status"] == "ok", ventry["checks"].get("Library exports")
    assert ventry["checks"]["Library exports"]["files"] == 1

    # The same plain document read with a wrong checksum is caught: the verifier really compares bytes.
    _write_library_export_set(
        lib_root,
        name="20261209T1100Z",
        payload=plain,
        bytes_override=len(plain) + 1,
    )
    _code2, ventry2 = engine.run_verify(cat, _ports(t0 + timedelta(minutes=5)))
    assert ventry2["checks"]["Library exports"]["status"] == "failed"
