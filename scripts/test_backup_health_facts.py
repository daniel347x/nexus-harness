"""Unit 8 8g Group C catalog/capture-policy subset tests (U8-P9 / U8J-T1 / Desk D-605).

All tests run strictly inside pytest tmp_path with zero touches to any live store or vault.
"""
from __future__ import annotations

import copy
import gzip
import hashlib
import io
import json
import os
import sqlite3
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
REAL_CONFIG_PATH = REPO_ROOT / "config" / "backup.json"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from backup import catalog, engine, vault
from backup.catalog import (
    Asset,
    asset_admits_member,
    catalog_fingerprint,
    load_catalog,
    scope_admits_member,
)
from backup.engine import (
    BackupPorts,
    SecretSet,
    _find_delta_base,
    _library_c_changed,
    _library_c_full,
    _library_sources,
    _library_tar_job,
    _rules,
    collect_library_secrets,
    plan_thinning,
    run_library,
    run_tier,
    run_verify,
    walk_tree,
)
from backup.vault import EXIT_ALARM, init_vaults, list_snapshots, restore_group, sha256_file, zones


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


def _ports(dt: datetime) -> BackupPorts:
    return BackupPorts(
        _FakeSystemd(),
        vault.DefaultLibrarySettingsPort(),
        vault.DefaultSudoReadPort(),
        _FixedClock(dt),
        due_ring_port=lambda *_a, **_kw: [],
    )


def _create_sqlite(db_path: Path, rows: list[tuple[int, str]]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY, v TEXT)")
        con.executemany("INSERT OR REPLACE INTO t VALUES (?, ?)", rows)
        con.commit()
    finally:
        con.close()


def _load_real_config() -> dict[str, Any]:
    return json.loads(REAL_CONFIG_PATH.read_text(encoding="utf-8"))


def _make_group_c_config(
    tmp_path: Path,
    *,
    group_c_override: dict[str, Any] | None = None,
    with_library: bool = True,
    library_credentials: str = "none",
    ladder_override: dict[str, int] | None = None,
) -> tuple[Path, Path, Path | None, Path, Path]:
    """Build a tmp_path config anchored on the real config/backup.json Group C declaration."""
    real = _load_real_config()
    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    lib_root = tmp_path / "library" if with_library else None
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    home.mkdir(parents=True, exist_ok=True)
    (home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "opencode" / "cfg.json").write_text('{"ok": true}\n', encoding="utf-8")
    (home / ".claude" / "projects").mkdir(parents=True, exist_ok=True)
    (home / ".local" / "state" / "opencode-companion" / "claude-headless").mkdir(parents=True, exist_ok=True)
    _create_sqlite(home / ".local" / "share" / "opencode" / "opencode.db", [(1, "oc")])

    group_c = copy.deepcopy(group_c_override if group_c_override is not None else real["groups"]["C"])
    group_c["full_shards"] = 1  # single-shard deterministic archives for fast tests

    ladder = dict(ladder_override or real["retention_domains"]["ladder"]["keep"])
    cfg: dict[str, Any] = {
        "schema_version": 2,
        "user": "test",
        "home": str(home),
        "local_root": str(local_root),
        "library_root": str(lib_root) if lib_root is not None else None,
        "library_credentials": library_credentials,
        "state_dir": str(state_dir),
        "universal_excludes": list(real["universal_excludes"]),
        "watched_roots": [".config", ".local/state/opencode-companion", ".claude"],
        "known_unbacked": {".config": ["procps"]},
        "known_ephemeral": {".local/state/opencode-companion": ["backup"], ".claude": ["cache"]},
        "retention_domains": {
            "ladder": {"keep": dict(ladder, max_copies=1000), "max_removals_per_run": 4},
            "library-daily": {"keep": {"daily": 7, "max_copies": 1000}, "max_removals_per_run": 4},
            "library-weekly": {"keep": {"weekly": 4, "max_copies": 1000}, "max_removals_per_run": 4},
        },
        "shrink": {"percent_drop": 50, "tree_min_bytes": 100, "db_min_bytes": 100},
        "backup_due_s": dict(real["backup_due_s"]),
        "gzip_workers": 2,
        "scan_workers": 2,
        "stage_reserve_bytes": 0,
        "groups": {
            "A": {
                "title": "config allowlist",
                "kind": "tree",
                "criticality": "critical",
                "retention_domain": "ladder",
                "shrink_policy": "strict",
                "sources": [".config/opencode"],
                "required": [".config/opencode"],
                "exclude": [],
                "tiers": ["15m", "daily"],
                "library": {"daily": True},
            },
            "B": {
                "title": "OpenCode DB",
                "kind": "sqlite",
                "source": ".local/share/opencode/opencode.db",
                "criticality": "critical",
                "retention_domain": "ladder",
                "shrink_policy": "strict",
                "level": 1,
                "required": True,
                "tiers": ["15m", "daily"],
                "library": {"daily": True},
            },
            "C": group_c,
        },
    }
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return home, local_root, lib_root, dec_dir, cfg_path


def _tar_member_details(tar_paths: list[Path]) -> dict[str, tarfile.TarInfo]:
    out: dict[str, tarfile.TarInfo] = {}
    for path in tar_paths:
        with tarfile.open(path, "r:gz") as tar:
            for member in tar:
                out[member.name] = member
    return out


def _read_manifest_files(folder: Path, group: str = "C") -> dict[str, Any]:
    with gzip.open(folder / f"{group}-manifest.json.gz", "rb") as handle:
        return json.loads(handle.read())["files"]


def _seed_pre_change_full_c_snapshot(
    local_root: Path,
    snap_name: str,
    started_at: str,
    *,
    fingerprint_value: str | None,
    include_fingerprint_key: bool = True,
) -> tuple[Path, dict[str, str]]:
    """Seed a clean pre-[ap:TNKX15] full Group C snapshot with files, dirs, symlinks, and hardlinks."""
    snap_dir = local_root / "snapshots" / snap_name
    snap_dir.mkdir(parents=True, exist_ok=True)

    # Also build valid A and B copies so run_library & run_verify can run end-to-end cleanly.
    a_tar = snap_dir / "A.tar.gz"
    a_payload = b'{"ok": true}\n'
    with gzip.GzipFile(a_tar, mode="wb", compresslevel=1, mtime=0) as gz, tarfile.open(
        fileobj=gz, mode="w|", format=tarfile.PAX_FORMAT
    ) as tar:
        info = tarfile.TarInfo(".config/opencode/cfg.json")
        info.size = len(a_payload)
        info.mode = 0o644
        tar.addfile(info, io.BytesIO(a_payload))

    b_src = local_root / "_seed_b.sqlite3"
    _create_sqlite(b_src, [(1, "oc")])
    b_raw = b_src.read_bytes()
    b_src.unlink()
    b_gz = snap_dir / "B.sqlite3.gz"
    with gzip.GzipFile(b_gz, mode="wb", compresslevel=1, mtime=0) as gz:
        gz.write(b_raw)

    # Regular files inside pre-change C.tar.gz (both excluded and kept).
    c_reg_files: dict[str, bytes] = {
        ".gemini/antigravity-cli/conversations/conv1.pb": b"raw-ag-conversation-bytes" * 40,
        ".gemini/antigravity-cli/brain/b1/note.md": b"# raw ag brain note\n",
        ".gemini/antigravity-cli/annotations/a1.json": b'{"ann": 1}\n',
        ".local/state/opencode-companion/claude-headless/antigravity/run-1/generation-1/hooks.bin": b"\x00\x01HOOKS" * 64,
        ".local/state/opencode-companion/claude-headless/antigravity/run-1/generation-1/transcript_full.jsonl": (
            b'{"step": 1, "text": "kept transcript"}\n'
        ),
        ".local/state/opencode-companion/claude-headless/cc-1/g1/events.jsonl": b'{"ev": "kept"}\n',
        ".claude/projects/p1/conv.jsonl": b'{"msg": "kept claude conv"}\n',
    }
    c_dirs = [
        ".gemini/antigravity-cli/conversations",
        ".gemini/antigravity-cli/brain/b1",
        ".gemini/antigravity-cli/annotations",
        ".claude/projects/p1",
        ".local/state/opencode-companion/claude-headless/antigravity/run-1/generation-1",
    ]
    c_symlinks = [
        (".gemini/antigravity-cli/brain/b1/bad_sym", "../other"),
        (".claude/projects/p1/good_sym", "conv.jsonl"),
    ]
    c_hardlinks = [
        # In-scope name -> out-of-scope Antigravity linkname (MUST drop)
        (".claude/projects/p1/hl_to_ag", ".gemini/antigravity-cli/conversations/conv1.pb"),
        # Out-of-scope name -> in-scope linkname (MUST drop)
        (".gemini/antigravity-cli/brain/b1/hl_from_ag", ".claude/projects/p1/conv.jsonl"),
        # In-scope name -> excluded hooks.bin linkname (MUST drop)
        (
            ".claude/projects/p1/hl_to_hooks",
            ".local/state/opencode-companion/claude-headless/antigravity/run-1/generation-1/hooks.bin",
        ),
        # In-scope name -> in-scope linkname (MUST keep)
        (".claude/projects/p1/hl_kept", ".claude/projects/p1/conv.jsonl"),
    ]

    c_tar = snap_dir / "C.tar.gz"
    mtime_ns = 1797200000_000_000_000
    manifest_files: dict[str, list[Any]] = {}
    with gzip.GzipFile(c_tar, mode="wb", compresslevel=1, mtime=0) as gz, tarfile.open(
        fileobj=gz, mode="w|", format=tarfile.PAX_FORMAT
    ) as tar:
        for d in c_dirs:
            dinfo = tarfile.TarInfo(d)
            dinfo.type = tarfile.DIRTYPE
            dinfo.mode = 0o755
            dinfo.mtime = mtime_ns / 1e9
            tar.addfile(dinfo)
        for sname, starget in c_symlinks:
            sinfo = tarfile.TarInfo(sname)
            sinfo.type = tarfile.SYMTYPE
            sinfo.linkname = starget
            sinfo.mode = 0o777
            sinfo.mtime = mtime_ns / 1e9
            tar.addfile(sinfo)
        for rel, data in c_reg_files.items():
            finfo = tarfile.TarInfo(rel)
            finfo.type = tarfile.REGTYPE
            finfo.size = len(data)
            finfo.mode = 0o644
            finfo.mtime = mtime_ns / 1e9
            tar.addfile(finfo, io.BytesIO(data))
            manifest_files[rel] = [len(data), mtime_ns, snap_name]
        for hname, htarget in c_hardlinks:
            hinfo = tarfile.TarInfo(hname)
            hinfo.type = tarfile.LNKTYPE
            hinfo.linkname = htarget
            hinfo.mode = 0o644
            hinfo.mtime = mtime_ns / 1e9
            tar.addfile(hinfo)

    c_manifest = snap_dir / "C-manifest.json.gz"
    with gzip.GzipFile(c_manifest, mode="wb", compresslevel=6, mtime=0) as gz:
        gz.write(
            json.dumps(
                {"group": "C", "snapshot": snap_name, "base": snap_name, "files": manifest_files},
                separators=(",", ":"),
            ).encode("utf-8")
        )

    c_entry: dict[str, Any] = {
        "status": "ok",
        "title": "Claude transcripts, host run folders, and Antigravity CLI stores",
        "mode": "full",
        "base": snap_name,
        "files": len(c_reg_files),
        "bytes": sum(len(v) for v in c_reg_files.values()),
        "tree_files": len(c_reg_files),
        "tree_bytes": sum(len(v) for v in c_reg_files.values()),
        "measure": {"files": len(c_reg_files), "bytes": sum(len(v) for v in c_reg_files.values())},
        "packed": [{"file": "C.tar.gz", "bytes": c_tar.stat().st_size, "sha256": sha256_file(c_tar)}],
        "notices": [],
    }
    if include_fingerprint_key:
        c_entry["catalog_fingerprint"] = fingerprint_value

    receipt = {
        "tool": "oc-backup",
        "schema": "backup-snapshot/1",
        "version": 2,
        "snapshot": snap_name,
        "tier": "daily",
        "started_at": started_at,
        "finished_at": started_at,
        "depends_on": [],
        "groups": {
            "A": {
                "status": "ok",
                "mode": "full",
                "files": 1,
                "bytes": len(a_payload),
                "measure": {"files": 1, "bytes": len(a_payload)},
                "packed": [{"file": "A.tar.gz", "bytes": a_tar.stat().st_size, "sha256": sha256_file(a_tar)}],
                "notices": [],
            },
            "B": {
                "status": "ok",
                "mode": "full",
                "bytes": len(b_raw),
                "quick_check": "ok",
                "measure": {"bytes": len(b_raw)},
                "packed": [{"file": "B.sqlite3.gz", "bytes": b_gz.stat().st_size, "sha256": sha256_file(b_gz)}],
                "notices": [],
            },
            "C": c_entry,
        },
        "alarms": [],
        "notices": [],
    }
    receipt_path = snap_dir / "receipt.json"
    receipt_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    digests = {
        "C.tar.gz": sha256_file(c_tar),
        "C-manifest.json.gz": sha256_file(c_manifest),
        "receipt.json": sha256_file(receipt_path),
    }
    return snap_dir, digests


def test_group_c_omits_antigravity_native_stores_and_hooks_bin_in_local_and_library(tmp_path):
    """U8-P9 / [ap:TNKX15]: real Group C policy omits raw Antigravity stores & hooks.bin locally, in Library, and in secret mining."""
    home, local_root, lib_root, dec_dir, cfg_path = _make_group_c_config(
        tmp_path, with_library=True, library_credentials="none"
    )
    assert lib_root is not None
    cat = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat)

    grp_c = cat.groups["C"]
    assert grp_c.title == "Claude transcripts and host run folders"
    assert "omit" not in grp_c.library
    assert ".local/state/opencode-companion/claude-headless/antigravity/*/hooks.bin" in grp_c.exclude

    # Seed excluded Antigravity native stores + hooks.bin + antigravity-removing, beside kept Claude/host files.
    ag_conv = home / ".gemini" / "antigravity-cli" / "conversations" / "c1.pb"
    ag_brain = home / ".gemini" / "antigravity-cli" / "brain" / "b1" / "notes.md"
    ag_brain_mcp = home / ".gemini" / "antigravity-cli" / "brain" / "b1" / "mcp.json"
    ag_ann = home / ".gemini" / "antigravity-cli" / "annotations" / "a1.json"
    hooks_1 = (
        home
        / ".local"
        / "state"
        / "opencode-companion"
        / "claude-headless"
        / "antigravity"
        / "run-abc"
        / "generation-1"
        / "hooks.bin"
    )
    ag_transcript = hooks_1.parent / "transcript_full.jsonl"
    ag_mcp = hooks_1.parent / "mcp.json"
    removing_mcp = (
        home
        / ".local"
        / "state"
        / "opencode-companion"
        / "claude-headless"
        / "antigravity-removing"
        / "run-old"
        / "g1"
        / "mcp.json"
    )
    cc_events = home / ".local" / "state" / "opencode-companion" / "claude-headless" / "cc-1" / "g1" / "events.jsonl"
    cc_mcp = cc_events.parent / "mcp.json"
    claude_conv = home / ".claude" / "projects" / "proj1" / "conv.jsonl"

    for p in (ag_conv, ag_brain, ag_brain_mcp, ag_ann, hooks_1, ag_transcript, ag_mcp, removing_mcp, cc_events, cc_mcp, claude_conv):
        p.parent.mkdir(parents=True, exist_ok=True)

    admitted_ag_secret = "sk_live_admitted_ag_mcp_secret_1234567890"
    admitted_cc_secret = "sk_live_admitted_cc_mcp_secret_9876543210"
    excluded_ag_secret = "sk_live_excluded_ag_brain_secret_5555555555"
    excluded_rem_secret = "sk_live_excluded_removing_secret_7777777777"

    ag_conv.write_bytes(b"raw-pb-bytes" * 20)
    ag_brain.write_text("# brain\n", encoding="utf-8")
    ag_brain_mcp.write_text(json.dumps({"headers": {"Authorization": f"Bearer {excluded_ag_secret}"}}), encoding="utf-8")
    ag_ann.write_text('{"a": 1}\n', encoding="utf-8")
    hooks_1.write_bytes(b"HOOKS_BINARY_STREAM" * 50)
    ag_transcript.write_text('{"msg": "kept ag transcript"}\n', encoding="utf-8")
    ag_mcp.write_text(json.dumps({"headers": {"Authorization": f"Bearer {admitted_ag_secret}"}}), encoding="utf-8")
    removing_mcp.write_text(json.dumps({"headers": {"Authorization": f"Bearer {excluded_rem_secret}"}}), encoding="utf-8")
    cc_events.write_text('{"ev": "cc-ok"}\n', encoding="utf-8")
    cc_mcp.write_text(json.dumps({"headers": {"Authorization": f"Bearer {admitted_cc_secret}"}}), encoding="utf-8")
    claude_conv.write_text(json.dumps({"note": f"uses {admitted_cc_secret}"}) + "\n", encoding="utf-8")

    # 1. Local daily snapshot omits raw Antigravity stores and hooks.bin, keeps allowed files.
    t0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    code_d, entry_d = run_tier(cat, "daily", _ports(t0))
    assert code_d == 0 and entry_d["outcome"] == "ok", entry_d
    snap_d = list_snapshots(local_root)[-1]
    daily_members = set(_tar_member_details([snap_d["path"] / p["file"] for p in snap_d["receipt"]["groups"]["C"]["packed"]]))
    daily_manifest = set(_read_manifest_files(snap_d["path"], "C"))
    expected_kept = {
        ".claude/projects/proj1/conv.jsonl",
        ".local/state/opencode-companion/claude-headless/antigravity/run-abc/generation-1/transcript_full.jsonl",
        ".local/state/opencode-companion/claude-headless/antigravity/run-abc/generation-1/mcp.json",
        ".local/state/opencode-companion/claude-headless/cc-1/g1/events.jsonl",
        ".local/state/opencode-companion/claude-headless/cc-1/g1/mcp.json",
    }
    assert daily_manifest == expected_kept
    assert expected_kept.issubset(daily_members)
    for m in daily_members:
        assert not m.startswith(".gemini/antigravity-cli/")
        assert not m.endswith("/hooks.bin")
        assert "antigravity-removing" not in m

    # 2. Local 15m delta snapshot also omits newly added raw Antigravity & hooks.bin files.
    (home / ".gemini" / "antigravity-cli" / "conversations" / "c2.pb").write_bytes(b"new-ag")
    (hooks_1.parent / "generation-2").mkdir(parents=True, exist_ok=True)
    (hooks_1.parent / "generation-2" / "hooks.bin").write_bytes(b"NEW_HOOKS")
    claude_conv2 = home / ".claude" / "projects" / "proj1" / "conv2.jsonl"
    claude_conv2.write_text('{"msg": "second"}\n', encoding="utf-8")
    code_15m, entry_15m = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=15)))
    assert code_15m == 0 and entry_15m["outcome"] == "ok", entry_15m
    snap_15m = list_snapshots(local_root)[-1]
    assert snap_15m["receipt"]["groups"]["C"]["mode"] == "delta"
    delta_manifest = set(_read_manifest_files(snap_15m["path"], "C"))
    assert delta_manifest == expected_kept | {".claude/projects/proj1/conv2.jsonl"}

    # 3. collect_library_secrets mines admitted Group C mcp.json and skips excluded paths.
    zl = zones(cat, library=True)
    sources = _library_sources(list_snapshots(local_root))
    sec, b_staged, secret_problems = collect_library_secrets(cat, sources, zl)
    try:
        assert not secret_problems
        assert admitted_ag_secret.encode() in sec.values
        assert admitted_cc_secret.encode() in sec.values
        assert excluded_ag_secret.encode() not in sec.values
        assert excluded_rem_secret.encode() not in sec.values
    finally:
        if b_staged is not None:
            vault.guarded_delete(b_staged, zl["stage"], cat)

    # 4. Library weekly transcripts + daily C omit excluded paths, scrub mined secret, and verify clean.
    lib_code, lib_entry = run_library(cat, _ports(t0 + timedelta(minutes=20)), weekly=True)
    assert lib_code == 0 and lib_entry["outcome"] == "ok", lib_entry

    weekly_dir = sorted((lib_root / "weekly").glob("*-weekly-transcripts"))[-1]
    weekly_receipt = json.loads((weekly_dir / "receipt.json").read_text(encoding="utf-8"))
    weekly_tars = [weekly_dir / p["file"] for p in weekly_receipt["items"]["C"]["packed"] if p["file"].endswith(".tar.gz")]
    weekly_members = _tar_member_details(weekly_tars)
    assert set(_read_manifest_files(weekly_dir, "C")) == expected_kept
    for m in weekly_members:
        assert not m.startswith(".gemini/antigravity-cli/")
        assert not m.endswith("/hooks.bin")
    # Confirm mined secret from Group C mcp.json was actually masked in conv.jsonl inside weekly Library tarball.
    with tarfile.open(weekly_tars[0], "r:gz") as tar:
        conv_bytes = tar.extractfile(".claude/projects/proj1/conv.jsonl").read()
    assert admitted_cc_secret.encode() not in conv_bytes

    # Trigger a second local daily + daily-only Library run to exercise _library_c_changed.
    code_d2, _ = run_tier(cat, "daily", _ports(t0 + timedelta(hours=2)))
    assert code_d2 == 0
    lib_code2, lib_entry2 = run_library(cat, _ports(t0 + timedelta(hours=2, minutes=5)), weekly=False)
    assert lib_code2 == 0 and lib_entry2["outcome"] == "ok", lib_entry2
    daily_lib_dir = sorted((lib_root / "daily").glob("*-library"))[-1]
    daily_lib_members = set(_tar_member_details([daily_lib_dir / "C.tar.gz"]))
    assert daily_lib_members == {".claude/projects/proj1/conv2.jsonl"}
    assert set(_read_manifest_files(daily_lib_dir, "C")) == expected_kept | {".claude/projects/proj1/conv2.jsonl"}

    vcode, ventry = run_verify(cat, _ports(t0 + timedelta(hours=2, minutes=10)))
    assert vcode == 0 and ventry["outcome"] == "ok", ventry
    assert ventry["checks"]["Library weekly transcripts"]["status"] == "ok"
    assert ventry["checks"][f"Library C {daily_lib_dir.name}"]["status"] == "ok"


def test_group_a_keeps_config_antigravity_and_group_d_keeps_reduced_history(tmp_path):
    """[ap:TNKX15] / [ap:QV4ABA]: preserve Group A .config/antigravity, Group D archive.sqlite3, Group F host.sqlite3, Group J rollback binary, and Group C Claude/host roots."""
    cat = load_catalog(REAL_CONFIG_PATH, decisions_dir=tmp_path / "empty-decisions")

    # Group A keeps .config/antigravity configuration.
    grp_a = cat.groups["A"]
    assert ".config/antigravity" in grp_a.sources
    assert asset_admits_member(grp_a, ".config/antigravity/credential-user-scope") is True

    # Group D keeps reduced History database.
    grp_d = cat.groups["D"]
    assert grp_d.kind == "sqlite"
    assert grp_d.sources == (".local/state/opencode-companion/history/archive.sqlite3",)

    # Group F keeps host.sqlite3.
    grp_f = cat.groups["F"]
    assert grp_f.kind == "sqlite"
    assert grp_f.sources == (".local/state/opencode-companion/claude-headless/host.sqlite3",)

    # Group J keeps antigravity-known-good rollback binary.
    grp_j = cat.groups["J"]
    assert ".local/state/opencode-companion/antigravity-known-good" in grp_j.sources
    assert asset_admits_member(grp_j, ".local/state/opencode-companion/antigravity-known-good/antigravity") is True

    # Group C keeps Claude projects & host run folders, drops raw Antigravity CLI stores & hooks.bin, zero library.omit.
    grp_c = cat.groups["C"]
    assert grp_c.title == "Claude transcripts and host run folders"
    assert grp_c.sources == (".claude/projects", ".local/state/opencode-companion/claude-headless")
    assert grp_c.required == (".claude/projects", ".local/state/opencode-companion/claude-headless")
    assert ".local/state/opencode-companion/claude-headless/antigravity/*/hooks.bin" in grp_c.exclude
    assert "omit" not in grp_c.library

    # Normalization & predicate boundary checks on Group C.
    assert asset_admits_member(grp_c, "./.claude/projects/p1/conv.jsonl") is True
    assert asset_admits_member(grp_c, "/.claude/projects/p1/conv.jsonl/") is True
    assert asset_admits_member(
        grp_c, ".local/state/opencode-companion/claude-headless/antigravity/id1/generation-2/transcript_full.jsonl"
    ) is True
    assert asset_admits_member(
        grp_c, ".local/state/opencode-companion/claude-headless/antigravity/id1/generation-2/hooks.bin"
    ) is False
    assert asset_admits_member(grp_c, ".gemini/antigravity-cli/conversations/c1.pb") is False
    assert asset_admits_member(grp_c, ".gemini/antigravity-cli/brain/b1/note.md") is False
    assert asset_admits_member(grp_c, ".gemini/antigravity-cli/annotations/a1.json") is False
    for bad_rel in ("", ".", "./", "..", "../.claude/projects/a", ".claude/projects/../../etc/passwd"):
        assert asset_admits_member(grp_c, bad_rel) is False


def test_group_c_scope_change_triggers_one_shot_baseline_reset(tmp_path):
    """Group C scope edit changes catalog_fingerprint, emits one-shot baseline_reset without false shrink alarm, and keeps missing_required unconditional."""
    real_c = copy.deepcopy(_load_real_config()["groups"]["C"])
    pre_c = copy.deepcopy(real_c)
    pre_c["title"] = "Claude transcripts, host run folders, and Antigravity CLI stores"
    pre_c["sources"] = [
        ".claude/projects",
        ".local/state/opencode-companion/claude-headless",
        ".gemini/antigravity-cli/conversations",
        ".gemini/antigravity-cli/brain",
        ".gemini/antigravity-cli/annotations",
    ]
    pre_c["exclude"] = [e for e in pre_c["exclude"] if "hooks.bin" not in e]

    home, local_root, _lib_root, dec_dir, cfg_path = _make_group_c_config(
        tmp_path, group_c_override=pre_c, with_library=False
    )
    cat_pre = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat_pre)

    # Seed bulky raw Antigravity + hooks.bin files (>80% of files & bytes) beside small kept Claude files.
    (home / ".claude" / "projects" / "keep.jsonl").write_text('{"k": 1}\n', encoding="utf-8")
    (home / ".local" / "state" / "opencode-companion" / "claude-headless" / "keep.txt").write_text("ok\n", encoding="utf-8")
    for i in range(15):
        p = home / ".gemini" / "antigravity-cli" / "conversations" / f"conv-{i}.pb"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"A" * 4096)
    hb = home / ".local" / "state" / "opencode-companion" / "claude-headless" / "antigravity" / "r1" / "generation-1" / "hooks.bin"
    hb.parent.mkdir(parents=True, exist_ok=True)
    hb.write_bytes(b"H" * 16384)

    t0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    code0, entry0 = run_tier(cat_pre, "daily", _ports(t0))
    assert code0 == 0 and entry0["outcome"] == "ok", entry0
    fp_pre = catalog_fingerprint(cat_pre.groups["C"])

    # Switch config to post-[ap:TNKX15] Group C.
    _, _, _, _, cfg_post_path = _make_group_c_config(tmp_path, group_c_override=real_c, with_library=False)
    cat_post = load_catalog(cfg_post_path, decisions_dir=dec_dir)
    fp_post = catalog_fingerprint(cat_post.groups["C"])
    assert fp_post != fp_pre

    # Run 1 after scope edit: >80% file & byte drop triggers one-shot baseline_reset and ZERO shrink alarm.
    code1, entry1 = run_tier(cat_post, "daily", _ports(t0 + timedelta(hours=1)))
    assert code1 == 0 and entry1["outcome"] == "ok", entry1
    assert entry1["alarms"] == []
    reset_c = [n for n in entry1["notices"] if n["code"] == "baseline_reset" and n["group"] == "C"]
    assert len(reset_c) == 1

    # Run 2 on unchanged post-[ap:TNKX15] config: NO baseline_reset notice (one-shot).
    code2, entry2 = run_tier(cat_post, "daily", _ports(t0 + timedelta(hours=2)))
    assert code2 == 0 and entry2["outcome"] == "ok", entry2
    assert not [n for n in entry2["notices"] if n["code"] == "baseline_reset" and n["group"] == "C"]

    # Removing a required Group C source still alarms unconditionally.
    for child in list((home / ".claude" / "projects").iterdir()):
        child.unlink()
    (home / ".claude" / "projects").rmdir()
    code3, entry3 = run_tier(cat_post, "daily", _ports(t0 + timedelta(hours=3)))
    assert code3 == EXIT_ALARM
    assert any(a["group"] == "C" and a["kind"] == "missing_required" for a in entry3["alarms"])


def test_library_daily_and_weekly_from_pre_change_full_group_c_omit_antigravity_and_hooks_bin_and_verify_clean(tmp_path):
    """U8J-T1: existing pre-change full Group C snapshot (pre-change fp or absent/v1 fp) never leaks excluded files/dirs/symlinks/hardlinks into daily or weekly Library sets across both none and clear modes, passes run_verify, leaves old snapshot untouched, and clear matching-fp fast path also verifies clean."""
    expected_kept_files = {
        ".claude/projects/p1/conv.jsonl",
        ".local/state/opencode-companion/claude-headless/antigravity/run-1/generation-1/transcript_full.jsonl",
        ".local/state/opencode-companion/claude-headless/cc-1/g1/events.jsonl",
    }

    for cred_mode, fp_mode in (("none", "pre_change"), ("clear", "pre_change"), ("clear", "absent_v1")):
        case_root = tmp_path / f"{cred_mode}-{fp_mode}"
        home, local_root, lib_root, dec_dir, cfg_path = _make_group_c_config(
            case_root, with_library=True, library_credentials=cred_mode
        )
        assert lib_root is not None
        cat = load_catalog(cfg_path, decisions_dir=dec_dir)
        init_vaults(cat)
        assert "omit" not in cat.groups["C"].library

        old_snap_name = "20261214T1000Z-daily"
        old_snap_dir, old_digests = _seed_pre_change_full_c_snapshot(
            local_root,
            old_snap_name,
            "2026-12-14T10:00:00Z",
            fingerprint_value="0" * 64 if fp_mode == "pre_change" else None,
            include_fingerprint_key=(fp_mode == "pre_change"),
        )

        # Seed a prior pre-change weekly Library C-manifest holding stale out-of-scope entries + 1 unchanged kept file.
        prior_weekly = lib_root / "weekly" / "20261208T1000Z-weekly-transcripts"
        prior_weekly.mkdir(parents=True, exist_ok=True)
        conv_len = len(b'{"msg": "kept claude conv"}\n')
        mtime_ns = 1797200000_000_000_000
        prior_state = {
            ".gemini/antigravity-cli/conversations/stale.pb": [999, mtime_ns],
            ".local/state/opencode-companion/claude-headless/antigravity/run-0/generation-1/hooks.bin": [888, mtime_ns],
            ".claude/projects/p1/conv.jsonl": [conv_len, mtime_ns],
        }
        with gzip.GzipFile(prior_weekly / "C-manifest.json.gz", mode="wb", compresslevel=6, mtime=0) as gz:
            gz.write(
                json.dumps(
                    {"group": "C", "base": "20261208T1000Z-daily", "changed": len(prior_state), "files": prior_state},
                    separators=(",", ":"),
                ).encode("utf-8")
            )
        (prior_weekly / "receipt.json").write_text(
            json.dumps({"set": prior_weekly.name, "kind": "transcripts", "items": {"C": {"status": "ok"}}}),
            encoding="utf-8",
        )

        # 1. A legacy weekly state is not a recorded compatible full base.
        # Daily-only capture uses a complete independent full instead.
        t1 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        code_d, entry_d = run_library(cat, _ports(t1), weekly=False)
        assert code_d == 0 and entry_d["outcome"] == "ok", entry_d
        daily_dir = sorted((lib_root / "daily").glob("*-library"))[-1]
        daily_members = _tar_member_details([daily_dir / "C.tar.gz"])
        assert {name for name, member in daily_members.items() if member.isfile()} == expected_kept_files
        assert json.loads((daily_dir / "receipt.json").read_text())["items"]["C"]["library_base"] is None
        daily_manifest = _read_manifest_files(daily_dir, "C")
        assert set(daily_manifest) == expected_kept_files  # stale out-of-scope entries dropped cleanly!

        # 2. Weekly transcripts + daily run (weekly=True) against the SAME pre-change local full snapshot.
        t2 = datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc)
        code_w, entry_w = run_library(cat, _ports(t2), weekly=True)
        assert code_w == 0 and entry_w["outcome"] == "ok", entry_w

        weekly_dir = sorted((lib_root / "weekly").glob("*-weekly-transcripts"))[-1]
        weekly_receipt = json.loads((weekly_dir / "receipt.json").read_text(encoding="utf-8"))
        c_item = weekly_receipt["items"]["C"]
        assert c_item["status"] == "ok"
        assert c_item["omitted"] > 0

        weekly_tars = [weekly_dir / p["file"] for p in c_item["packed"] if p["file"].endswith(".tar.gz")]
        weekly_members = _tar_member_details(weekly_tars)
        weekly_names = set(weekly_members)

        # Zero excluded regular files, directories, symlinks, or hardlinks!
        for forbidden in (
            ".gemini/antigravity-cli/conversations/conv1.pb",
            ".gemini/antigravity-cli/brain/b1/note.md",
            ".gemini/antigravity-cli/annotations/a1.json",
            ".local/state/opencode-companion/claude-headless/antigravity/run-1/generation-1/hooks.bin",
            ".gemini/antigravity-cli/conversations",
            ".gemini/antigravity-cli/brain/b1",
            ".gemini/antigravity-cli/annotations",
            ".gemini/antigravity-cli/brain/b1/bad_sym",
            ".claude/projects/p1/hl_to_ag",
            ".gemini/antigravity-cli/brain/b1/hl_from_ag",
            ".claude/projects/p1/hl_to_hooks",
        ):
            assert forbidden not in weekly_names, f"{cred_mode}/{fp_mode}: leaked {forbidden}"

        # Kept regular files, dirs, in-scope symlink, and in-scope hardlink survive intact!
        for must_keep in (
            *expected_kept_files,
            ".claude/projects/p1",
            ".local/state/opencode-companion/claude-headless/antigravity/run-1/generation-1",
            ".claude/projects/p1/good_sym",
            ".claude/projects/p1/hl_kept",
        ):
            assert must_keep in weekly_names, f"{cred_mode}/{fp_mode}: missing {must_keep}"
        assert weekly_members[".claude/projects/p1/good_sym"].issym()
        assert weekly_members[".claude/projects/p1/hl_kept"].islnk()
        assert weekly_members[".claude/projects/p1/hl_kept"].linkname == ".claude/projects/p1/conv.jsonl"

        weekly_manifest = _read_manifest_files(weekly_dir, "C")
        assert set(weekly_manifest) == expected_kept_files

        # Old pre-change local snapshot files stayed completely untouched on disk.
        for fname, orig_sha in old_digests.items():
            assert sha256_file(old_snap_dir / fname) == orig_sha

        # Full run_verify passes cleanly across BOTH daily C and weekly transcripts!
        vcode, ventry = run_verify(cat, _ports(t2 + timedelta(minutes=5)))
        assert vcode == 0 and ventry["outcome"] == "ok", f"{cred_mode}/{fp_mode}: {ventry}"
        assert ventry["checks"]["Library weekly transcripts"]["status"] == "ok"
        assert all(check["status"] == "ok" for key, check in ventry["checks"].items()
                   if key.startswith("Library C "))

    # 3. Also prove clear-mode matching-fingerprint verbatim _copy_file fast path passes run_verify!
    fast_root = tmp_path / "clear-matching-fp-fast-path"
    home, local_root, lib_root, dec_dir, cfg_path = _make_group_c_config(
        fast_root, with_library=True, library_credentials="clear"
    )
    assert lib_root is not None
    (home / ".claude" / "projects" / "fast.jsonl").write_text('{"fast": true}\n', encoding="utf-8")
    (home / ".local" / "state" / "opencode-companion" / "claude-headless" / "run.txt").write_text("ok\n", encoding="utf-8")
    cat_fast = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat_fast)

    t_fast = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    assert run_tier(cat_fast, "daily", _ports(t_fast))[0] == 0
    local_c_snap = list_snapshots(local_root)[-1]
    local_c_tar = local_c_snap["path"] / local_c_snap["receipt"]["groups"]["C"]["packed"][0]["file"]
    local_c_sha = sha256_file(local_c_tar)

    lib_code, lib_entry = run_library(cat_fast, _ports(t_fast + timedelta(minutes=5)), weekly=True)
    assert lib_code == 0 and lib_entry["outcome"] == "ok", lib_entry
    weekly_fast = sorted((lib_root / "weekly").glob("*-weekly-transcripts"))[-1]
    weekly_fast_receipt = json.loads((weekly_fast / "receipt.json").read_text(encoding="utf-8"))
    copied_tar = weekly_fast / weekly_fast_receipt["items"]["C"]["packed"][0]["file"]
    assert sha256_file(copied_tar) == local_c_sha  # verbatim _copy_file fast path taken!
    assert weekly_fast_receipt["items"]["C"]["raw_bytes"] == local_c_snap["receipt"]["groups"]["C"]["bytes"]
    assert weekly_fast_receipt["items"]["C"]["files"] == local_c_snap["receipt"]["groups"]["C"]["files"]

    vcode_fast, ventry_fast = run_verify(cat_fast, _ports(t_fast + timedelta(minutes=10)))
    assert vcode_fast == 0 and ventry_fast["outcome"] == "ok", ventry_fast
    assert ventry_fast["checks"]["Library weekly transcripts"]["status"] == "ok"


def test_find_delta_base_forces_clean_full_on_catalog_fingerprint_change_unpinning_old_base(tmp_path):
    """U8J-T1: _find_delta_base rejects unclean or mismatched/absent-fp bases; next 15m run produces a clean post-change full snapshot, triggers one-shot baseline_reset, unpins old base for thinning, and subsequent deltas verify & restore cleanly."""
    now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

    # 1. Direct unit checks of _find_delta_base eligibility rules.
    def _mk_snap(name: str, g_entry: dict[str, Any]) -> dict[str, Any]:
        return {"name": name, "at": now - timedelta(hours=1), "receipt": {"groups": {"C": g_entry}}}

    fp_wanted = "a" * 64
    unclean_failed = _mk_snap("s1", {"status": "failed", "mode": "full", "catalog_fingerprint": fp_wanted})
    unclean_missing = _mk_snap(
        "s2", {"status": "ok", "missing_required": [".claude/projects"], "mode": "full", "catalog_fingerprint": fp_wanted}
    )
    mismatched_fp = _mk_snap("s3", {"status": "ok", "mode": "full", "catalog_fingerprint": "b" * 64})
    absent_v1_fp = _mk_snap("s4", {"status": "ok", "mode": "full"})
    good_match = _mk_snap("s5", {"status": "ok", "mode": "full", "catalog_fingerprint": fp_wanted})

    assert _find_delta_base([unclean_failed, unclean_missing, mismatched_fp, absent_v1_fp], "C", "15m", now, expected_fingerprint=fp_wanted) is None
    assert _find_delta_base([mismatched_fp, good_match, unclean_failed], "C", "15m", now, expected_fingerprint=fp_wanted) is good_match
    assert _find_delta_base([good_match], "C", "daily", now, expected_fingerprint=fp_wanted) is None

    # 2. End-to-end transition from pre-[ap:TNKX15] daily full -> post-[ap:TNKX15] 15m runs.
    real_c = copy.deepcopy(_load_real_config()["groups"]["C"])
    pre_c = copy.deepcopy(real_c)
    pre_c["sources"] = [
        ".claude/projects",
        ".local/state/opencode-companion/claude-headless",
        ".gemini/antigravity-cli/conversations",
        ".gemini/antigravity-cli/brain",
        ".gemini/antigravity-cli/annotations",
    ]
    pre_c["exclude"] = [e for e in pre_c["exclude"] if "hooks.bin" not in e]

    home, local_root, _lib_root, dec_dir, cfg_path = _make_group_c_config(
        tmp_path,
        group_c_override=pre_c,
        with_library=False,
        ladder_override={"15m": 2, "hourly": 1, "6h": 1, "daily": 1, "weekly": 1, "monthly": 1},
    )
    cat_pre = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat_pre)

    conv = home / ".claude" / "projects" / "p1" / "conv.jsonl"
    conv.parent.mkdir(parents=True, exist_ok=True)
    conv.write_text('{"turn": 1}\n', encoding="utf-8")
    keep_run = home / ".local" / "state" / "opencode-companion" / "claude-headless" / "cc-1" / "g1" / "events.jsonl"
    keep_run.parent.mkdir(parents=True, exist_ok=True)
    keep_run.write_text('{"ok": 1}\n', encoding="utf-8")
    ag_pb = home / ".gemini" / "antigravity-cli" / "conversations" / "old.pb"
    ag_pb.parent.mkdir(parents=True, exist_ok=True)
    ag_pb.write_bytes(b"RAW" * 4096)
    hooks_bin = (
        home / ".local" / "state" / "opencode-companion" / "claude-headless" / "antigravity" / "r1" / "generation-1" / "hooks.bin"
    )
    hooks_bin.parent.mkdir(parents=True, exist_ok=True)
    hooks_bin.write_bytes(b"HK" * 4096)

    t0 = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    assert run_tier(cat_pre, "daily", _ports(t0))[0] == 0
    snap_old = list_snapshots(local_root)[-1]
    assert snap_old["receipt"]["groups"]["C"]["mode"] == "full"

    # Switch to post-[ap:TNKX15] config.
    _, _, _, _, cfg_post_path = _make_group_c_config(
        tmp_path,
        group_c_override=real_c,
        with_library=False,
        ladder_override={"15m": 2, "hourly": 1, "6h": 1, "daily": 1, "weekly": 1, "monthly": 1},
    )
    cat_post = load_catalog(cfg_post_path, decisions_dir=dec_dir)
    fp_new = catalog_fingerprint(cat_post.groups["C"])

    # Next 15m run MUST build a clean post-change full snapshot, trigger one-shot baseline_reset, and NOT pin snap_old.
    t1 = t0 + timedelta(minutes=15)
    code1, entry1 = run_tier(cat_post, "15m", _ports(t1))
    assert code1 == 0 and entry1["outcome"] == "ok", entry1
    assert entry1["alarms"] == []
    assert any(n["code"] == "baseline_reset" and n["group"] == "C" for n in entry1["notices"])
    snap_new_full = list_snapshots(local_root)[-1]
    c1 = snap_new_full["receipt"]["groups"]["C"]
    assert c1["mode"] == "full"
    assert c1["catalog_fingerprint"] == fp_new
    assert c1["base"] == snap_new_full["name"]
    assert snap_old["name"] not in snap_new_full["receipt"]["depends_on"]
    assert set(_read_manifest_files(snap_new_full["path"], "C")) == {
        ".claude/projects/p1/conv.jsonl",
        ".local/state/opencode-companion/claude-headless/cc-1/g1/events.jsonl",
    }

    # Following 15m run chains a delta onto snap_new_full (still zero dependency on snap_old).
    conv2 = home / ".claude" / "projects" / "p1" / "conv2.jsonl"
    conv2.write_text('{"turn": 2}\n', encoding="utf-8")
    t2 = t0 + timedelta(minutes=30)
    code2, entry2 = run_tier(cat_post, "15m", _ports(t2))
    assert code2 == 0 and entry2["outcome"] == "ok", entry2
    snap_new_delta = list_snapshots(local_root)[-1]
    c2 = snap_new_delta["receipt"]["groups"]["C"]
    assert c2["mode"] == "delta"
    assert c2["base"] == snap_new_full["name"]
    assert snap_old["name"] not in snap_new_delta["receipt"]["depends_on"]
    assert snap_new_full["name"] in snap_new_delta["receipt"]["depends_on"]

    # Verify delta chain + restore_group on the new delta snapshot.
    vcode, ventry = run_verify(cat_post, _ports(t2 + timedelta(minutes=5)))
    assert vcode == 0 and ventry["outcome"] == "ok", ventry
    assert ventry["checks"]["C deltas"]["status"] == "ok"

    restore_dest = tmp_path / "restored-c"
    restored = restore_group(cat_post, "C", snap_new_delta["name"], restore_dest)
    assert restored["files"] == 3
    assert (restore_dest / ".claude" / "projects" / "p1" / "conv.jsonl").is_file()
    assert (restore_dest / ".claude" / "projects" / "p1" / "conv2.jsonl").is_file()
    assert (restore_dest / ".local" / "state" / "opencode-companion" / "claude-headless" / "cc-1" / "g1" / "events.jsonl").is_file()
    assert not (restore_dest / ".gemini").exists()
    assert not (
        restore_dest
        / ".local"
        / "state"
        / "opencode-companion"
        / "claude-headless"
        / "antigravity"
        / "r1"
        / "generation-1"
        / "hooks.bin"
    ).exists()

    # Check plan_thinning has ZERO depends_on pin ("needed by") on snap_old, and once a newer daily falls in a later
    # month/week, snap_old retires cleanly through normal retention thinning.
    plan_before = plan_thinning(list_snapshots(local_root), cat_post, timezone.utc)
    assert not any("needed by" in reason for reason in plan_before["keep"].get(snap_old["name"], []))

    t_next_month = t0 + timedelta(days=40)
    assert run_tier(cat_post, "daily", _ports(t_next_month))[0] == 0
    remaining_names = {s["name"] for s in list_snapshots(local_root)}
    assert snap_old["name"] not in remaining_names


def test_walk_tree_and_library_projection_share_one_scope_predicate(tmp_path, monkeypatch):
    """Desk D-605 (DR-20261215-036): walk_tree and Library projection answer through ONE shared scope function in catalog.py, closing both D-605 divergences."""
    assert engine.scope_admits_member is catalog.scope_admits_member
    assert engine._excluded is catalog._excluded

    # Wrap catalog.scope_admits_member (and engine's imported reference) to prove BOTH callers go through it.
    calls: list[tuple[tuple[str, ...], str]] = []
    real_scope = catalog.scope_admits_member

    def spy_scope(sources, exclude, rel):
        calls.append((tuple(sources), rel))
        return real_scope(sources, exclude, rel)

    monkeypatch.setattr(catalog, "scope_admits_member", spy_scope)
    monkeypatch.setattr(engine, "scope_admits_member", spy_scope)

    # Case 1 (Desk D-605 divergence #1): non-glob source entries matched by exclude.
    home1 = tmp_path / "case1"
    (home1 / "dir" / "excluded_root").mkdir(parents=True)
    (home1 / "dir" / "excluded_root" / "inside.txt").write_text("no", encoding="utf-8")
    (home1 / "dir" / "kept_root").mkdir(parents=True)
    (home1 / "dir" / "kept_root" / "ok.txt").write_text("yes", encoding="utf-8")
    (home1 / "dir" / "excluded_file.tmp").write_text("no-tmp", encoding="utf-8")

    sources1 = ("dir/excluded_root", "dir/kept_root", "dir/excluded_file.tmp")
    excludes1 = ("dir/excluded_root", "*.tmp")
    asset1 = Asset(
        group="C",
        title="case1",
        kind="tree",
        tiers=("daily",),
        criticality="standard",
        retention_domain="ladder",
        shrink_policy="off",
        resolved_root=home1,
        sources=sources1,
        effective_sources=sources1,
        exclude=excludes1,
        effective_excludes=excludes1,
        required=(),
    )

    calls.clear()
    walk1 = walk_tree(home1, asset1.effective_sources, asset1.effective_excludes)
    assert len(calls) > 0, "walk_tree must invoke catalog.scope_admits_member"
    walk1_files = set(walk1["files"])
    assert walk1_files == {"dir/kept_root/ok.txt"}
    assert "dir/excluded_root" not in {d["rel"] for d in walk1["dirs"]}

    # Build a synthetic tar containing all 3 files and project through _library_tar_job with the same scope rules.
    src_tar1 = tmp_path / "src1.tar.gz"
    out_tar1 = tmp_path / "out1.tar.gz"
    with gzip.GzipFile(src_tar1, mode="wb", compresslevel=1, mtime=0) as gz, tarfile.open(
        fileobj=gz, mode="w|", format=tarfile.PAX_FORMAT
    ) as tar:
        for rel in ("dir/excluded_root/inside.txt", "dir/kept_root/ok.txt", "dir/excluded_file.tmp"):
            data = (home1 / rel).read_bytes()
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    rules1 = {
        "group": "C",
        "omit": [],
        "mask": False,
        "needles": [],
        "known": set(),
        "scope_sources": asset1.effective_sources,
        "scope_excludes": asset1.effective_excludes,
    }
    calls.clear()
    tar_res1 = _library_tar_job((str(src_tar1), str(out_tar1), None, rules1, 1))
    assert len(calls) > 0, "_library_tar_job must invoke catalog.scope_admits_member"
    lib1_files = set(_tar_member_details([out_tar1]))
    assert lib1_files == walk1_files

    calls.clear()
    for rel in ("dir/excluded_root", "dir/excluded_root/inside.txt", "dir/kept_root/ok.txt", "dir/excluded_file.tmp"):
        expected = rel == "dir/kept_root/ok.txt"
        assert asset_admits_member(asset1, rel) is expected
    assert len(calls) >= 4, "asset_admits_member must invoke catalog.scope_admits_member"

    # Case 2 (Desk D-605 divergence #2): glob sources with dot-prefixed hidden entries + segment-wise glob parity.
    home2 = tmp_path / "case2"
    (home2 / "globdir" / ".hidden_dir").mkdir(parents=True)
    (home2 / "globdir" / ".hidden.txt").write_text("hidden", encoding="utf-8")
    (home2 / "globdir" / ".hidden_dir" / "nested.txt").write_text("nested", encoding="utf-8")
    (home2 / "globdir" / ".hidden.tmp").write_text("skip-tmp", encoding="utf-8")
    (home2 / "globdir" / "visible.txt").write_text("visible", encoding="utf-8")
    (home2 / "globdir" / "sub").mkdir(parents=True)
    (home2 / "globdir" / "sub" / "deep.txt").write_text("deep", encoding="utf-8")

    sources2 = ("globdir/*",)
    excludes2 = ("*.tmp",)
    asset2 = Asset(
        group="C",
        title="case2",
        kind="tree",
        tiers=("daily",),
        criticality="standard",
        retention_domain="ladder",
        shrink_policy="off",
        resolved_root=home2,
        sources=sources2,
        effective_sources=sources2,
        exclude=excludes2,
        effective_excludes=excludes2,
        required=(),
    )

    walk2 = walk_tree(home2, asset2.effective_sources, asset2.effective_excludes)
    walk2_files = set(walk2["files"])
    all_case2 = {
        "globdir/.hidden.txt",
        "globdir/.hidden_dir/nested.txt",
        "globdir/.hidden.tmp",
        "globdir/visible.txt",
        "globdir/sub/deep.txt",
    }
    expected_case2 = all_case2 - {"globdir/.hidden.tmp"}
    assert walk2_files == expected_case2

    src_tar2 = tmp_path / "src2.tar.gz"
    out_tar2 = tmp_path / "out2.tar.gz"
    with gzip.GzipFile(src_tar2, mode="wb", compresslevel=1, mtime=0) as gz, tarfile.open(
        fileobj=gz, mode="w|", format=tarfile.PAX_FORMAT
    ) as tar:
        for rel in sorted(all_case2):
            data = (home2 / rel).read_bytes()
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    rules2 = {
        "group": "C",
        "omit": [],
        "mask": False,
        "needles": [],
        "known": set(),
        "scope_sources": asset2.effective_sources,
        "scope_excludes": asset2.effective_excludes,
    }
    _library_tar_job((str(src_tar2), str(out_tar2), None, rules2, 1))
    lib2_files = set(_tar_member_details([out_tar2]))
    assert lib2_files == walk2_files == expected_case2
    for rel in sorted(all_case2):
        assert asset_admits_member(asset2, rel) == (rel in walk2_files)

    # Case 3: single-segment glob boundary parity (`globdir/*deep*` admits `globdir/.deep_hidden` but NOT `globdir/sub/deep.txt`).
    (home2 / "globdir" / ".deep_hidden").write_text("dh", encoding="utf-8")
    asset3 = Asset(
        group="C",
        title="case3",
        kind="tree",
        tiers=("daily",),
        criticality="standard",
        retention_domain="ladder",
        shrink_policy="off",
        resolved_root=home2,
        sources=("globdir/*deep*",),
        effective_sources=("globdir/*deep*",),
        exclude=(),
        effective_excludes=(),
        required=(),
    )
    walk3_files = set(walk_tree(home2, asset3.effective_sources, asset3.effective_excludes)["files"])
    assert walk3_files == {"globdir/.deep_hidden"}
    assert asset_admits_member(asset3, "globdir/.deep_hidden") is True
    assert asset_admits_member(asset3, "globdir/sub/deep.txt") is False


# ------------------------------------------------------------------ Unit 8 O8: clock-free health & AST suppress checks


def _walk_keys(obj: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            found.add(str(k))
            found.update(_walk_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            found.update(_walk_keys(item))
    return found


def test_state_never_red_by_age(tmp_path):
    """U8-P9: backup health never turns red by elapsed clock age and emits zero stale/age/in_progress/recovered_at fields."""
    from backup import health

    home, local_root, lib_root, dec_dir, cfg_path = _make_group_c_config(tmp_path, with_library=True)
    assert lib_root is not None
    (home / ".claude" / "projects" / "p.jsonl").write_text('{"x":1}\n', encoding="utf-8")
    (home / ".local" / "state" / "opencode-companion" / "claude-headless" / "r.txt").write_text("ok\n", encoding="utf-8")
    cat = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat)

    t0 = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
    assert run_tier(cat, "daily", _ports(t0))[0] == 0
    assert run_library(cat, _ports(t0 + timedelta(minutes=5)))[0] == 0
    assert run_verify(cat, _ports(t0 + timedelta(minutes=10)))[0] == 0

    # Evaluate 45 days later — with zero failures, state MUST stay 'ok' (never red by age).
    far_future = t0 + timedelta(days=45)
    verdict = health.evaluate_health(cat, local_root, _FakeSystemd(), far_future, decisions_dir=dec_dir)
    assert verdict.state == "ok", verdict.problems
    assert verdict.problems == []

    all_keys = _walk_keys(verdict.to_dict())
    forbidden = {
        "stale",
        "age_minutes",
        "stale_minutes",
        "stale_limit_minutes",
        "last_success_age_minutes",
        "in_progress",
        "in_progress_explains_15m",
        "recovered_at",
    }
    assert all_keys.isdisjoint(forbidden), all_keys & forbidden


def test_no_current_run_written(tmp_path):
    """U8-P9: run_tier, run_library, and run_verify write zero current-run.json side files and deleted helpers stay gone."""
    from backup import health

    assert not hasattr(health, "write_current_run")
    assert not hasattr(health, "_busy_limit")
    assert not hasattr(health, "_age_minutes")
    assert not hasattr(vault, "LONG_TIERS")

    home, local_root, lib_root, dec_dir, cfg_path = _make_group_c_config(tmp_path, with_library=True)
    assert lib_root is not None
    (home / ".claude" / "projects" / "p.jsonl").write_text('{"x":1}\n', encoding="utf-8")
    (home / ".local" / "state" / "opencode-companion" / "claude-headless" / "r.txt").write_text("ok\n", encoding="utf-8")
    cat = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat)

    t0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    assert run_tier(cat, "15m", _ports(t0))[0] == 0
    assert run_tier(cat, "daily", _ports(t0 + timedelta(minutes=2)))[0] == 0
    assert run_library(cat, _ports(t0 + timedelta(minutes=5)))[0] == 0
    assert run_verify(cat, _ports(t0 + timedelta(minutes=10)))[0] == 0

    assert list(tmp_path.rglob("current-run.json")) == []


def test_unit_result_and_newest_run_shown_apart(tmp_path):
    """U8-P9: systemd unit Result and runs.jsonl newest run are reported separately and never reconciled via recovered_at."""
    from backup import health

    home, local_root, _lib_root, dec_dir, cfg_path = _make_group_c_config(tmp_path, with_library=False)
    cat = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat)

    # Record a newer successful manual run in runs.jsonl AFTER the failed systemd unit exit.
    runs_path = local_root / "receipts" / "runs.jsonl"
    runs_path.parent.mkdir(parents=True, exist_ok=True)
    runs_path.write_text(
        json.dumps(
            {
                "tier": "15m",
                "outcome": "ok",
                "started_at": "2026-12-15T10:30:00Z",
                "finished_at": "2026-12-15T10:30:10Z",
                "snapshot": "20261215T1030Z-15m",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    class _FailedUnitSystemd:
        last_error = None

        def unit_states(self, units):
            return {
                "wsl-backup-15m.service": health.UnitState(
                    "wsl-backup-15m.service",
                    "loaded",
                    "exit-code",
                    "failed",
                    "2026-12-15T10:15:00Z",
                    "2026-12-15T10:15:40Z",
                    40.0,
                    4096,
                )
            }

    verdict = health.evaluate_health(
        cat, local_root, _FailedUnitSystemd(), datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc), decisions_dir=dec_dir
    )
    assert verdict.state == "red"
    u15 = verdict.units["wsl-backup-15m.service"]
    assert u15["result"] == "exit-code"
    assert "recovered_at" not in u15
    assert verdict.tiers["15m"]["newest_run"]["outcome"] == "ok"
    assert verdict.tiers["15m"]["unit"]["result"] == "exit-code"
    assert any("wsl-backup-15m.service" in p and "exit-code" in p for p in verdict.problems), verdict.problems


def test_unit_record_serializes_exited_at_from_exec_main_exit_timestamp(tmp_path, monkeypatch):
    """U9K-2 (15-s15:121): units[u].exited_at serializes ExecMainExitTimestamp verbatim or None (never started_at)."""
    import subprocess
    from backup import health

    raw_systemctl = "\n\n".join(
        [
            "\n".join(
                [
                    "Id=wsl-backup-15m.service",
                    "LoadState=loaded",
                    "Result=exit-code",
                    "ActiveState=failed",
                    "ExecMainStartTimestamp=Tue 2026-12-15 10:15:00 UTC",
                    "ExecMainExitTimestamp=Tue 2026-12-15 10:15:42 UTC",
                    "ExecMainStartTimestampMonotonic=100000000",
                    "ExecMainExitTimestampMonotonic=142000000",
                    "MemoryPeak=8192",
                ]
            ),
            "\n".join(
                [
                    "Id=wsl-backup-daily.service",
                    "LoadState=loaded",
                    "Result=success",
                    "ActiveState=active",
                    "ExecMainStartTimestamp=Tue 2026-12-15 10:30:00 UTC",
                    "ExecMainExitTimestamp=",
                    "ExecMainStartTimestampMonotonic=200000000",
                    "ExecMainExitTimestampMonotonic=0",
                    "MemoryPeak=4096",
                ]
            ),
        ]
    ).encode("utf-8")

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(args=[], returncode=0, stdout=raw_systemctl, stderr=b""),
    )
    port = health.DefaultSystemdPort()
    parsed = port.unit_states(["wsl-backup-15m.service", "wsl-backup-daily.service"])
    us_done = parsed["wsl-backup-15m.service"]
    assert us_done.started_at == "2026-12-15T10:15:00Z"
    assert us_done.exited_at == "2026-12-15T10:15:42Z"
    assert us_done.duration_s == 42.0

    us_running = parsed["wsl-backup-daily.service"]
    assert us_running.started_at == "2026-12-15T10:30:00Z"
    assert us_running.exited_at is None
    monkeypatch.undo()

    home, local_root, _lib_root, dec_dir, cfg_path = _make_group_c_config(tmp_path, with_library=False)
    cat = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat)

    class _TwoUnits:
        last_error = None

        def unit_states(self, units):
            return {
                "wsl-backup-15m.service": us_done,
                "wsl-backup-daily.service": us_running,
            }

    payload = health.evaluate_health(
        cat, local_root, _TwoUnits(), datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc), decisions_dir=dec_dir
    ).to_dict()
    assert payload["units"]["wsl-backup-15m.service"]["started_at"] == "2026-12-15T10:15:00Z"
    assert payload["units"]["wsl-backup-15m.service"]["exited_at"] == "2026-12-15T10:15:42Z"
    assert payload["units"]["wsl-backup-daily.service"]["started_at"] == "2026-12-15T10:30:00Z"
    assert payload["units"]["wsl-backup-daily.service"]["exited_at"] is None


def test_last_good_from_vault_records_not_previous_health(tmp_path):
    """U8-P9 (15-s15:122): display-only last_good_at is read freshly from vault records and never carried from prior health.json."""
    from backup import health

    home, local_root, _lib_root, dec_dir, cfg_path = _make_group_c_config(tmp_path, with_library=False)
    cat = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat)

    # Plant a stale/forged previous health.json with no vault snapshots or runs.jsonl.
    prev_health = local_root / "receipts" / "health.json"
    prev_health.parent.mkdir(parents=True, exist_ok=True)
    prev_health.write_text(
        json.dumps(
            {
                "schema": "backup-health/2",
                "state": "ok",
                "last_success": "2026-12-15T09:00:00Z",
                "tiers": {"15m": {"last_good_at": "2026-12-15T09:00:00Z"}},
                "groups": {"A": {"last_good_at": "2026-12-15T09:00:00Z"}},
            }
        ),
        encoding="utf-8",
    )

    t1 = datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc)
    v_empty = health.evaluate_health(cat, local_root, _FakeSystemd(), t1, decisions_dir=dec_dir)
    assert v_empty.last_success is None
    assert v_empty.tiers["15m"]["last_good_at"] is None
    assert v_empty.groups.get("A") is None

    # Now seed a real clean snapshot receipt — evaluate_health reads last_good_at from that receipt directly.
    _seed_pre_change_full_c_snapshot(
        local_root,
        "20261215T1000Z-daily",
        "2026-12-15T10:00:00Z",
        fingerprint_value=catalog_fingerprint(cat.groups["C"]),
    )
    v_seeded = health.evaluate_health(cat, local_root, _FakeSystemd(), t1, decisions_dir=dec_dir)
    assert v_seeded.groups["A"]["last_good_at"] == "2026-12-15T10:00:00Z"
    assert v_seeded.tiers["daily"]["last_good_at"] == "2026-12-15T10:00:00Z"
    assert v_seeded.tiers["15m"]["last_good_at"] == "2026-12-15T10:00:00Z"


def test_unreadable_figure_not_known_and_red(tmp_path, monkeypatch):
    """U8-P9 (15-s15:124): statvfs, snapshot bytes, and Library bytes read failures report 'not known (...)' and turn health red."""
    from backup import health

    home, local_root, lib_root, dec_dir, cfg_path = _make_group_c_config(tmp_path, with_library=True)
    assert lib_root is not None
    (home / ".claude" / "projects" / "p.jsonl").write_text('{"x":1}\n', encoding="utf-8")
    (home / ".local" / "state" / "opencode-companion" / "claude-headless" / "r.txt").write_text("ok\n", encoding="utf-8")
    cat = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat)

    t0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    assert run_tier(cat, "daily", _ports(t0))[0] == 0
    assert run_library(cat, _ports(t0 + timedelta(minutes=5)))[0] == 0

    # 1. statvfs OSError -> disk_free_bytes == 'not known (...)' & red.
    def _fail_statvfs(_p):
        raise OSError("statvfs I/O error")

    monkeypatch.setattr(os, "statvfs", _fail_statvfs)
    v_statvfs = health.evaluate_health(cat, local_root, _FakeSystemd(), t0, decisions_dir=dec_dir)
    assert isinstance(v_statvfs.disk_free_bytes, str) and v_statvfs.disk_free_bytes.startswith("not known (")
    assert v_statvfs.state == "red"
    monkeypatch.undo()

    # 2. Snapshot bytes scandir OSError -> snapshots['bytes'] == 'not known (...)' & red.
    snap_dir = list_snapshots(local_root)[0]["path"]
    real_scandir = os.scandir

    def _fail_snap_scandir(p):
        if Path(p) == snap_dir:
            raise OSError("snapshot dir unreadable")
        return real_scandir(p)

    monkeypatch.setattr(os, "scandir", _fail_snap_scandir)
    v_snap = health.evaluate_health(cat, local_root, _FakeSystemd(), t0, decisions_dir=dec_dir)
    assert isinstance(v_snap.snapshots["bytes"], str) and v_snap.snapshots["bytes"].startswith("not known (")
    assert v_snap.state == "red"
    monkeypatch.undo()

    # 3. Library bytes walk OSError -> library['bytes'] == 'not known (...)' & red.
    lib_daily_set = next((lib_root / "daily").iterdir())

    def _fail_lib_scandir(p):
        if Path(p) == lib_daily_set:
            raise OSError("library set unreadable")
        return real_scandir(p)

    monkeypatch.setattr(os, "scandir", _fail_lib_scandir)
    v_lib = health.evaluate_health(cat, local_root, _FakeSystemd(), t0, decisions_dir=dec_dir)
    assert v_lib.library is not None
    assert isinstance(v_lib.library["bytes"], str) and v_lib.library["bytes"].startswith("not known (")
    assert v_lib.state == "red"


def test_no_suppress_of_oserror_guarderror_exception_in_backup():
    """U8-P9 (15-s15:124): zero contextlib.suppress of OSError/GuardError/Exception/ValueError across scripts/backup/*.py and adapters/os_probes.py; only FileNotFoundError on unlinks allowed."""
    import ast

    targets = sorted((SCRIPTS_DIR / "backup").glob("*.py")) + [SCRIPTS_DIR / "adapters" / "os_probes.py"]
    assert len(targets) >= 6

    violations: list[str] = []
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.With):
                continue
            for item in node.items:
                call = item.context_expr
                if not isinstance(call, ast.Call):
                    continue
                func = call.func
                is_suppress = (
                    (isinstance(func, ast.Name) and func.id == "suppress")
                    or (isinstance(func, ast.Attribute) and func.attr == "suppress")
                )
                if not is_suppress:
                    continue
                arg_names = [
                    a.id if isinstance(a, ast.Name) else ast.unparse(a)
                    for a in call.args
                ]
                if arg_names != ["FileNotFoundError"]:
                    violations.append(f"{path.name}:{node.lineno}: suppress({', '.join(arg_names)})")
                    continue
                # Confirm the with-body performs strictly an unlink/delete action.
                body_calls = [
                    n for n in ast.walk(ast.Module(body=node.body, type_ignores=[])) if isinstance(n, ast.Call)
                ]
                call_names = {
                    (c.func.id if isinstance(c.func, ast.Name) else c.func.attr)
                    for c in body_calls
                    if isinstance(c.func, (ast.Name, ast.Attribute))
                }
                if not (call_names & {"unlink", "guarded_delete"}):
                    violations.append(
                        f"{path.name}:{node.lineno}: suppress(FileNotFoundError) outside unlink/delete ({sorted(call_names)})"
                    )
    assert violations == [], violations


def test_due_rings_emit_iso_renewed_at_and_due_at_and_readable_render_text(tmp_path):
    """WO-18 (15-s15:125-126): _read_due_rings emits ISO renewed_at/due_at on every due entry; render_text and problems never emit 'since not recorded' or raw 'at:<epoch>' when timestamps exist."""
    from backup import health
    from engine.alloc import schema as alloc_schema
    from engine.app import schema as app_schema
    from engine.desk import schema as desk_schema
    from engine.login import schema as login_schema
    from engine.mark import schema as mark_schema
    from engine.operations import ensure as operations_ensure
    from engine.operations.store import issue_first_backup_deadline
    from engine.purge import schema as purge_schema
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store
    from engine.supervision import schema as supervision_schema

    _home, local_root, _lib_root, dec_dir, cfg_path = _make_group_c_config(tmp_path, with_library=False)
    cat = load_catalog(cfg_path, decisions_dir=dec_dir)
    init_vaults(cat)

    t0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
    t_passed = datetime(2026, 12, 15, 10, 46, 0, tzinfo=timezone.utc)
    assert run_tier(cat, "15m", _ports(t0))[0] == 0

    store = Store.memory()
    try:
        state_schema.ensure(store)
        alloc_schema.ensure(store)
        supervision_schema.ensure(store)
        purge_schema.ensure(store)
        mark_schema.ensure(store)
        desk_schema.ensure(store)
        login_schema.ensure(store)
        app_schema.ensure(store)
        operations_ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, socket, parent, role,
                    model, requested_model, requested_ladder, requested_rung,
                    generation, pid, pid_start, boot_id, binding_sha256,
                    spool, read_offset, seat, seat_number, holds_seat, seat_input,
                    covered_seq, stop_kind, stopped_at,
                    context_tokens, context_window, context_at,
                    started_at, started_by_job, close_requested_at, close_requested_by,
                    engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
                    drained_generation, close_on_done, label, excluded_families, prompt_source
                ) VALUES (
                    'mgr-primary-wo18', 'opencode', NULL, NULL, NULL, 'manager',
                    'openai/gpt-6-sol', 'openai/gpt-6-sol', NULL, NULL,
                    NULL, NULL, NULL, NULL, NULL,
                    NULL, NULL, 'role:primary', 1, 1, NULL,
                    0, NULL, NULL,
                    1000, 200000, 100.0,
                    100.0, NULL, NULL, NULL,
                    NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                    NULL, 0, NULL, NULL, NULL
                )"""
            )
        issued_15m = issue_first_backup_deadline(
            store, key="15m", due_s=2700, caller="mgr-primary-wo18", env={}, now=t0.timestamp()
        )
        issue_first_backup_deadline(
            store, key="daily", due_s=93600, caller="mgr-primary-wo18", env={}, now=t0.timestamp()
        )
        # Mark 15m ring passed while daily stays waiting.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_at = ?, passed_to = 'mgr-primary-wo18', passed_seq = 1 WHERE id = ?",
                (t_passed.timestamp(), issued_15m["message_id"]),
            )
        room = Room(store)
        verdict = health.evaluate_health(
            cat, local_root, _FakeSystemd(), t_passed, decisions_dir=dec_dir, room=room
        )
    finally:
        store.close()

    assert verdict.state == "red"
    due_15m = verdict.due["15m"]
    assert due_15m["state"] == "passed"
    assert due_15m["renewed_at"] == "2026-12-15T10:00:00Z"
    assert due_15m["due_at"] == "2026-12-15T10:45:00Z"
    assert due_15m["passed_at"] == "2026-12-15T10:46:00Z"

    due_daily = verdict.due["daily"]
    assert due_daily["state"] == "waiting"
    assert due_daily["renewed_at"] == "2026-12-15T10:00:00Z"
    assert due_daily["due_at"] == "2026-12-16T12:00:00Z"
    assert due_daily["passed_at"] is None

    # Problems and render_text use readable ISO dates — never "since not recorded" or raw "at:<epoch>".
    assert any(
        "no renewal of the 15m backup deadline recorded since 2026-12-15T10:00:00Z; it fell due at 2026-12-15T10:45:00Z"
        in p
        for p in verdict.problems
    )
    rendered = health.render_text(verdict)
    assert "since not recorded" not in rendered
    assert "at:1" not in rendered
    assert "15m=passed (renewed=2026-12-15T10:00:00Z, due=2026-12-15T10:45:00Z, passed=2026-12-15T10:46:00Z, last_good=2026-12-15T10:00:00Z)" in rendered
    assert "daily=waiting (renewed=2026-12-15T10:00:00Z, due=2026-12-16T12:00:00Z)" in rendered

    # Unparseable/absent wake or created_at gracefully yield None rather than throwing or fabricating timestamps.
    assert health._wake_due_to_iso(None) is None
    assert health._wake_due_to_iso("now") is None
    assert health._wake_due_to_iso("at:not-a-number") is None
    assert health._epoch_to_iso(None) is None
