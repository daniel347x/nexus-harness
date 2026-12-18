"""Tests for scripts/backup/catalog.py and config/backup.json v2 (MasterSpec [ap:K22O85] §5.1–§5.2, §5.6)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import backup
from backup import catalog as bc
from backup import decisions as bd

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIG_PATH = REPO_ROOT / "config" / "backup.json"


def _write_cfg(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def _sandbox_cfg(tmp_path: Path) -> tuple[Path, dict, Path, Path]:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    local_root = tmp_path / "backup"
    local_root.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    dec_dir = tmp_path / "decisions"

    raw = json.loads(REAL_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["home"] = str(home)
    raw["local_root"] = str(local_root)
    raw["library_root"] = str(tmp_path / "library")
    raw["state_dir"] = str(state_dir)
    raw["decisions_dir"] = str(dec_dir)
    cfg_path = _write_cfg(tmp_path / "backup.json", raw)
    return cfg_path, raw, home, dec_dir


# ---------------------------------------------------------------- package & real config/backup.json v2

def test_lock_wait_seconds_and_command_timeout_removed_from_catalog(tmp_path):
    """WO-4: unapproved *_lock_wait_seconds and command_timeout keys stay absent from Catalog and config/backup.json."""
    cfg_path, raw, _home, dec_dir = _sandbox_cfg(tmp_path)
    cat = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    for key in (
        "daily_lock_wait_seconds",
        "six_hour_lock_wait_seconds",
        "library_lock_wait_seconds",
        "verify_lock_wait_seconds",
    ):
        assert not hasattr(cat, key)
        assert key not in raw
    assert "command_timeout" not in (raw.get("groups", {}).get("I") or {})


def test_backup_package_exports_catalog_and_decisions():
    assert backup.catalog is bc
    assert backup.decisions is bd
    assert bc.GuardError is bd.GuardError


def test_real_config_v2_schema_and_groups(tmp_path):
    empty_dec = tmp_path / "empty-decisions"
    cat = bc.load_catalog(REAL_CONFIG_PATH, decisions_dir=empty_dec)

    assert cat.schema_version == 2
    assert "inline_sqlite_max_bytes" not in cat.raw
    for removed_wait in (
        "daily_lock_wait_seconds",
        "six_hour_lock_wait_seconds",
        "library_lock_wait_seconds",
        "verify_lock_wait_seconds",
    ):
        assert not hasattr(cat, removed_wait)
        assert removed_wait not in cat.raw
    assert "command_timeout" not in cat.groups["I"].raw
    assert cat.universal_excludes == ("*.lock", "*.pid", "*.tmp", "*.part")
    assert cat.watched_roots == (".config", ".local/state/opencode-companion", ".claude")
    assert cat.known_unbacked == {".config": ("procps",)}
    assert "backup" in cat.known_ephemeral[".local/state/opencode-companion"]
    assert "cache" in cat.known_ephemeral[".claude"]
    for retired_eph in ("first-inputs", "allocator*", "base-warm", "claude-account.json", "desk-wakes"):
        assert retired_eph not in cat.known_ephemeral[".local/state/opencode-companion"]

    # N-10 backup_due_s replaces deleted stale_minutes and busy_fail_minutes.
    assert not hasattr(cat, "stale_minutes")
    assert not hasattr(cat, "busy_fail_minutes")
    assert "stale_minutes" not in cat.raw
    assert "busy_fail_minutes" not in cat.raw
    assert cat.backup_due_s == {
        "15m": 2700,
        "1h": 9000,
        "6h": 25200,
        "daily": 93600,
        "k-second": 93600,
        "library-daily": 93600,
        "library-memory": 93600,
        "library-repository": 93600,
        "library-weekly-host": 691200,
        "library-weekly-transcripts": 691200,
        "verify": 691200,
    }
    assert bc.validate_backup_due_s(cat) == {
        "15m": 2700,
        "1h": 9000,
        "6h": 25200,
        "daily": 93600,
        "library-daily": 93600,
        "library-memory": 93600,
        "library-repository": 93600,
        "library-weekly-host": 691200,
        "library-weekly-transcripts": 691200,
        "verify": 691200,
    }

    expected_domains = {
        "ladder", "engine", "usage", "host", "nodes", "claude", "git", "memory", "state",
        "library-daily", "library-weekly", "library-memory", "library-repository",
    }
    assert expected_domains.issubset(set(cat.retention_domains))
    assert cat.retention_domains["ladder"].keep == {
        "newest": 1, "max_copies": 5, "15m": 0, "hourly": 0, "6h": 0,
        "daily": 3, "weekly": 0, "monthly": 0,
    }
    for removed in ("ladder", "max_removals_per_run", "library_retention"):
        assert not hasattr(cat, removed)
        assert removed not in cat.raw
    assert all("retention" not in asset.raw for asset in cat.groups.values())
    assert "newest" not in cat.groups["M"].library
    assert "newest" not in cat.library_repository
    for domain in ("engine", "usage", "host", "nodes", "git", "memory", "state"):
        assert cat.retention_domains[domain].keep["newest"] == 1
        assert cat.retention_domains[domain].keep["daily"] == 3
        assert cat.retention_domains[domain].keep["max_copies"] == 5
    assert all(domain.max_removals_per_run == 4 for domain in cat.retention_domains.values())

    # Group A: explicit allowlist, never catch-all roots.
    grp_a = cat.groups["A"]
    assert grp_a.kind == "tree"
    assert grp_a.criticality == "critical"
    assert grp_a.retention_domain == "ladder"
    assert grp_a.shrink_policy == "strict"
    assert grp_a.tiers == ("15m", "daily")
    for forbidden in (".config", ".local/state/opencode-companion", ".claude", "$HOME", "/"):
        assert forbidden not in grp_a.sources
    assert ".config/opencode-companion" in grp_a.sources
    assert ".config/antigravity" in grp_a.sources
    assert ".local/state/opencode-companion/claude-annual-enrollments" in grp_a.sources
    assert ".local/state/opencode-companion/transcription-pane/chatgpt-switch.sqlite3" in grp_a.sources
    for retired_a in (
        ".local/state/opencode-companion/billing-identity",
        ".local/state/opencode-companion/transcription-pane/opencode-managers.sqlite3",
        ".local/state/opencode-companion/delete-guard/mode.json",
    ):
        assert retired_a not in grp_a.sources
    assert ".claude/.credentials.json" in grp_a.sources
    assert ".claude.json" in grp_a.parse_check
    assert ".claude/.credentials.json" in grp_a.library["omit"]
    assert "*.lock" in grp_a.effective_excludes

    # Group N: 15m+daily SQLite engine.sqlite3 with W2-A in_place_enabled=True (P2 config flip) and retired restore_marker gone.
    grp_n = cat.groups["N"]
    assert grp_n.kind == "sqlite"
    assert grp_n.tiers == ("15m", "daily")
    assert grp_n.criticality == "critical"
    assert grp_n.retention_domain == "engine"
    assert grp_n.shrink_policy == "strict"
    assert grp_n.folder == "engine"
    assert grp_n.sources == (".local/state/opencode-companion/engine/engine.sqlite3",)
    assert grp_n.required == (".local/state/opencode-companion/engine/engine.sqlite3",)
    assert grp_n.restore["in_place_enabled"] is True
    assert grp_n.restore["units"] == ["oc-engine.service"]
    assert "restore_marker" not in grp_n.restore
    assert cat.groups["P"].restore["restore_marker"] == ".local/state/opencode-companion/memory/claims-restore-marker.json"
    assert not any("seatbases.json" in p for p in cat.groups["I"].raw.get("repo_local", []))

    # Group C: Dan [ap:TNKX15] — Claude transcripts & host run folders only; no raw Antigravity CLI stores or hooks.bin.
    grp_c = cat.groups["C"]
    assert grp_c.delta is True
    assert grp_c.title == "Claude transcripts and host run folders"
    assert grp_c.sources == (".claude/projects", ".local/state/opencode-companion/claude-headless")
    for gem in (
        ".gemini/antigravity-cli/conversations",
        ".gemini/antigravity-cli/brain",
        ".gemini/antigravity-cli/annotations",
    ):
        assert gem not in grp_c.sources
        assert gem not in grp_c.required
    assert grp_c.required == (".claude/projects", ".local/state/opencode-companion/claude-headless")
    for inflight in ("antigravity-removing", "antigravity-parked", "antigravity-restoring"):
        assert f".local/state/opencode-companion/claude-headless/{inflight}" in grp_c.exclude
    assert ".local/state/opencode-companion/claude-headless/antigravity/*/hooks.bin" in grp_c.exclude
    assert "omit" not in grp_c.library

    # Group S: daily delta durable companion state, floor_only.
    grp_s = cat.groups["S"]
    assert grp_s.kind == "tree"
    assert grp_s.delta is True
    assert grp_s.tiers == ("daily",)
    assert grp_s.criticality == "standard"
    assert grp_s.retention_domain == "state"
    assert grp_s.shrink_policy == "floor_only"
    assert grp_s.shrink_floor == {"min_files": 0}
    assert ".local/state/opencode-companion/memory-cap/events.sqlite3" in grp_s.sources
    assert ".local/state/opencode-companion/openai-usage-*.jsonl" in grp_s.sources
    assert ".local/state/opencode-companion/conductor-bookkeeping" in grp_s.sources

    # Floor-only / off shrink policies on G, L, H, I, J.
    assert cat.groups["G"].shrink_policy == "floor_only"
    assert cat.groups["G"].shrink_floor == {"min_nodes": 1000}
    assert cat.groups["L"].shrink_policy == "floor_only"
    assert cat.groups["L"].shrink_floor == {"min_files": 1}
    assert cat.groups["H"].shrink_policy == "off"
    assert cat.groups["I"].shrink_policy == "off"
    assert cat.groups["J"].shrink_policy == "off"


def test_assets_for_tier_selection(tmp_path):
    cat = bc.load_catalog(REAL_CONFIG_PATH, decisions_dir=tmp_path / "empty-decisions")
    assert [a.group for a in bc.assets_for_tier(cat, "15m")] == ["A", "N", "B", "C", "D"]
    assert [a.group for a in bc.assets_for_tier(cat, "1h")] == ["G"]
    assert [a.group for a in bc.assets_for_tier(cat, "6h")] == ["E", "F", "P"]
    assert [a.group for a in bc.assets_for_tier(cat, "daily")] == [
        "A", "N", "B", "C", "D", "H", "I", "J", "K", "L", "M", "S", "P",
    ]
    assert bc.assets_for_tier(cat, "nonexistent") == []


# ---------------------------------------------------------------- critical tree guards

@pytest.mark.parametrize(
    "bad_source",
    [
        ".config",
        ".config/",
        "./.config",
        ".config/.",
        ".local",
        ".local/state",
        ".local/state/opencode-companion",
        ".local/state/opencode-companion/",
        ".claude",
        ".claude/",
        "$HOME",
        "${HOME}",
        "~",
        "~/",
        "/",
        ".",
        "./",
        "../outside",
        ".config/*",
        ".local/state/opencode-companion/*",
        ".claude/*",
        "*",
        "/etc/passwd",
        "",
    ],
)
def test_load_catalog_refuses_catchall_or_forbidden_critical_tree_source(tmp_path, bad_source):
    cfg_path, raw, _home, dec_dir = _sandbox_cfg(tmp_path)
    mutated = copy.deepcopy(raw)
    mutated["groups"]["A"]["sources"].append(bad_source)
    bad_path = _write_cfg(tmp_path / "bad.json", mutated)
    with pytest.raises(bc.GuardError):
        bc.load_catalog(bad_path, decisions_dir=dec_dir)


@pytest.mark.parametrize("bad_root", ["relative/path", "/", "/home", "/mnt/e", "/tmp", "/etc"])
def test_load_catalog_refuses_relative_or_forbidden_group_root(tmp_path, bad_root):
    _cfg_path, raw, _home, dec_dir = _sandbox_cfg(tmp_path)
    mutated = copy.deepcopy(raw)
    mutated["groups"]["H"]["root"] = bad_root
    bad_path = _write_cfg(tmp_path / "bad-root.json", mutated)
    with pytest.raises(bc.GuardError):
        bc.load_catalog(bad_path, decisions_dir=dec_dir)


def test_load_catalog_refuses_v1_schema_and_bad_watched_roots(tmp_path):
    _cfg_path, raw, _home, dec_dir = _sandbox_cfg(tmp_path)

    v1 = copy.deepcopy(raw)
    v1["schema_version"] = 1
    with pytest.raises(bc.GuardError):
        bc.load_catalog(_write_cfg(tmp_path / "v1.json", v1), decisions_dir=dec_dir)

    bad_wr = copy.deepcopy(raw)
    bad_wr["watched_roots"] = ["/etc"]
    with pytest.raises(bc.GuardError):
        bc.load_catalog(_write_cfg(tmp_path / "bad-wr.json", bad_wr), decisions_dir=dec_dir)

    bad_domain = copy.deepcopy(raw)
    bad_domain["groups"]["N"]["retention_domain"] = "does-not-exist"
    with pytest.raises(bc.GuardError):
        bc.load_catalog(_write_cfg(tmp_path / "bad-dom.json", bad_domain), decisions_dir=dec_dir)


# ---------------------------------------------------------------- allowlist merge & fingerprint

def test_allowlist_decision_merges_into_catalog_updates_fingerprint_and_dedupes(tmp_path):
    cfg_path, raw, home, dec_dir = _sandbox_cfg(tmp_path)
    tool_dir = home / ".config" / "my-new-tool"
    tool_dir.mkdir(parents=True)
    (tool_dir / "settings.json").write_text('{"ok": true}\n', encoding="utf-8")

    cat_before = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    fp_before = bc.catalog_fingerprint(cat_before.groups["A"])
    assert len(fp_before) == 64
    assert ".config/my-new-tool" not in cat_before.groups["A"].effective_sources

    # Fingerprint is deterministic across repeated calls and source orderings.
    assert bc.catalog_fingerprint(cat_before.groups["A"]) == fp_before
    reordered = copy.deepcopy(raw)
    reordered["groups"]["A"]["sources"] = list(reversed(reordered["groups"]["A"]["sources"]))
    cat_reordered = bc.load_catalog(_write_cfg(tmp_path / "reordered.json", reordered), decisions_dir=dec_dir)
    assert bc.catalog_fingerprint(cat_reordered.groups["A"]) == fp_before

    # Create active allowlist decision targeting Group A.
    dec = bd.create_decision(
        bd.DecisionRequest(
            action="allowlist",
            paths=[str(tool_dir)],
            by_role="manager",
            by_ref="[ap:3JKKW6]",
            reason="Include newly installed tool config in Group A.",
            allowlist_group="A",
        ),
        cat_before,
        decisions_dir=dec_dir,
    )
    assert dec.allowlist_target == {"group": "A"}
    assert dec.expires_at is None

    cat_after = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    assert ".config/my-new-tool" in cat_after.groups["A"].effective_sources
    assert ".config/my-new-tool" in cat_after.groups["A"].allowlist_sources
    assert ".config/my-new-tool" not in cat_after.groups["A"].sources  # config file untouched
    fp_after = bc.catalog_fingerprint(cat_after.groups["A"])
    assert fp_after != fp_before

    # Once promoted into config/backup.json, auto-deduplication keeps effective_sources and fingerprint identical.
    promoted = copy.deepcopy(raw)
    promoted["groups"]["A"]["sources"].append(".config/my-new-tool")
    cat_promoted = bc.load_catalog(_write_cfg(tmp_path / "promoted.json", promoted), decisions_dir=dec_dir)
    assert cat_promoted.groups["A"].effective_sources.count(".config/my-new-tool") == 1
    assert cat_promoted.groups["A"].allowlist_sources == ()
    assert bc.catalog_fingerprint(cat_promoted.groups["A"]) == fp_after

    # Cancelling the allowlist decision restores the original fingerprint on the unpromoted config.
    bd.cancel_decision(dec.decision_id, decisions_dir=dec_dir)
    cat_cancelled = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    assert ".config/my-new-tool" not in cat_cancelled.groups["A"].effective_sources
    assert bc.catalog_fingerprint(cat_cancelled.groups["A"]) == fp_before


# ---------------------------------------------------------------- classify_watched_entry

@pytest.mark.parametrize(
    ("source", "group"),
    [
        (".config/lazygit", "A"),
        (".config/zed", "A"),
        (".local/state/opencode-companion/antigravity-known-good", "J"),
    ],
)
def test_census_catalog_sources_are_backed_and_optional(tmp_path, source, group):
    """The adopted config and rollback sources are backed without becoming required."""
    cfg_path, _raw, home, dec_dir = _sandbox_cfg(tmp_path)
    cat = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    active = bd.load_active(dec_dir)
    asset = cat.groups[group]
    assert source in asset.sources
    assert source not in asset.required
    assert not (home / source).exists()

    # Empty Zed config is still a declared source; later settings or binaries are covered too.
    target = home / source
    target.mkdir(parents=True)
    assert bc.classify_watched_entry(cat, str(target), active) == "backed"
    payload = target / "saved-content"
    payload.write_bytes(b"retained user data")
    assert bc.classify_watched_entry(cat, str(payload), active) == "backed"
    sibling = target.with_name(target.name + "-other")
    sibling.mkdir()
    assert bc.classify_watched_entry(cat, str(sibling), active) == "unaccounted"


def test_census_catalog_known_good_binaries_preserve_j_policy(tmp_path):
    """Antigravity joins the existing daily, changed-only, newest-two binary group."""
    cfg_path, _raw, _home, dec_dir = _sandbox_cfg(tmp_path)
    cat = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    asset = cat.groups["J"]
    assert asset.title == "Claude Code versions and known-good runtime binaries"
    assert asset.sources == (
        ".local/share/claude/versions",
        ".local/state/opencode-companion/claude-code-known-good",
        ".local/state/opencode-companion/antigravity-known-good",
    )
    assert asset.tiers == ("daily",)
    assert asset.only_when_changed is True
    assert asset.folder == "claude"
    assert asset.retention_domain == "claude"
    assert cat.domain_for("J").keep["newest"] == 2
    assert "retention" not in asset.raw
    assert cat.retention_domains["claude"].keep == {"newest": 2, "max_copies": 5}


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("pane.registration.json", "known_ephemeral"),
        ("pane.registration.json.bak", "unaccounted"),
        ("pane.registration-other.json", "unaccounted"),
        ("other.registration.json", "unaccounted"),
    ],
)
def test_census_catalog_registration_is_exactly_ephemeral(tmp_path, name, expected):
    """Only the regenerable App registration is ephemeral, not neighboring durable files."""
    cfg_path, _raw, home, dec_dir = _sandbox_cfg(tmp_path)
    cat = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    state = ".local/state/opencode-companion"
    assert "pane.registration.json" in cat.known_ephemeral[state]
    for group in ("A", "S"):
        assert f"{state}/pane.registration.json" not in cat.groups[group].sources
    target = home / state / name
    target.parent.mkdir(parents=True)
    target.write_text("{}", encoding="utf-8")
    assert bc.classify_watched_entry(cat, str(target), bd.load_active(dec_dir)) == expected


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_census_catalog_real_engine_is_backed_but_extra_file_is_unaccounted(tmp_path, suffix):
    """Group N and its sidecars never cover the distinct extra engine filename."""
    cfg_path, _raw, home, dec_dir = _sandbox_cfg(tmp_path)
    cat = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    active = bd.load_active(dec_dir)
    real_source = ".local/state/opencode-companion/engine/engine.sqlite3"
    extra_source = ".local/state/opencode-companion/engine.sqlite3"
    assert cat.groups["N"].sources == (real_source,)
    assert cat.groups["N"].required == (real_source,)
    for source, expected in ((real_source, "backed"), (extra_source, "unaccounted")):
        target = home / (source + suffix)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"")
        assert bc.classify_watched_entry(cat, str(target), active) == expected


def test_classify_watched_entry_covers_all_categories(tmp_path):
    cfg_path, _raw, home, dec_dir = _sandbox_cfg(tmp_path)
    # Create representative real ext4 entries inside all 3 watched roots.
    for rel in (
        ".config/opencode-companion",
        ".config/procps",
        ".config/google-chrome-for-testing-headless",
        ".config/allowlisted-app",
        ".config/ignored-app",
        ".config/pending-delete-app",
        ".claude/projects",
        ".claude/cache",
        ".local/state/opencode-companion/engine",
        ".local/state/opencode-companion/doorbells",
        ".local/state/opencode-companion/usage-db-aside-322",
    ):
        (home / rel).mkdir(parents=True, exist_ok=True)
    (home / ".claude/settings.json").write_text("{}", encoding="utf-8")
    (home / ".claude/.credentials.json").write_text("{}", encoding="utf-8")
    (home / ".local/state/opencode-companion/usage.sqlite").write_bytes(b"")
    (home / ".local/state/opencode-companion/usage.sqlite-wal").write_bytes(b"")
    (home / ".local/state/opencode-companion/openai-usage-2026-12-09.jsonl").write_text("{}\n", encoding="utf-8")
    (home / ".config/random.lock").write_text("", encoding="utf-8")
    (home / ".config/pending-delete-app/junk.txt").write_text("junk", encoding="utf-8")

    cat0 = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    bd.create_decision(
        bd.DecisionRequest(
            action="allowlist",
            paths=[str(home / ".config/allowlisted-app")],
            by_role="dan",
            by_ref="[ap:3JKKW6]",
            reason="Backup allowlisted-app.",
            allowlist_group="A",
        ),
        cat0,
        decisions_dir=dec_dir,
    )
    bd.create_decision(
        bd.DecisionRequest(
            action="ignore",
            paths=[str(home / ".config/ignored-app")],
            by_role="manager",
            by_ref="[ap:3JKKW6]",
            reason="Ignore benign app dir.",
        ),
        cat0,
        decisions_dir=dec_dir,
    )
    bd.create_decision(
        bd.DecisionRequest(
            action="delete",
            paths=[str(home / ".config/pending-delete-app")],
            by_role="desk",
            by_ref="DR-20261209-001",
            reason="Approved delete still pending execution.",
        ),
        cat0,
        decisions_dir=dec_dir,
    )

    cat = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    active = bd.load_active(dec_dir)

    # Backed (direct, glob, ancestor of nested source, SQLite sidecar).
    assert bc.classify_watched_entry(cat, str(home / ".config/opencode-companion"), active) == "backed"
    assert bc.classify_watched_entry(cat, str(home / ".claude/projects"), active) == "backed"
    assert bc.classify_watched_entry(cat, str(home / ".claude/settings.json"), active) == "backed"
    assert bc.classify_watched_entry(cat, str(home / ".claude/.credentials.json"), active) == "backed"
    assert bc.classify_watched_entry(cat, str(home / ".local/state/opencode-companion/engine"), active) == "backed"
    assert bc.classify_watched_entry(cat, str(home / ".local/state/opencode-companion/usage.sqlite-wal"), active) == "backed"
    assert bc.classify_watched_entry(cat, str(home / ".local/state/opencode-companion/openai-usage-2026-12-09.jsonl"), active) == "backed"

    # Allowlisted & ignored.
    assert bc.classify_watched_entry(cat, str(home / ".config/allowlisted-app"), active) == "allowlisted"
    assert bc.classify_watched_entry(cat, str(home / ".config/ignored-app"), active) == "ignored"

    # Known unbacked & ephemeral (including universal excludes).
    assert bc.classify_watched_entry(cat, str(home / ".config/procps"), active) == "known_unbacked"
    assert bc.classify_watched_entry(cat, str(home / ".claude/cache"), active) == "known_ephemeral"
    assert bc.classify_watched_entry(cat, str(home / ".local/state/opencode-companion/doorbells"), active) == "known_ephemeral"
    assert bc.classify_watched_entry(cat, str(home / ".config/random.lock"), active) == "known_ephemeral"

    # Unaccounted (including active delete that is not yet consumed).
    assert bc.classify_watched_entry(cat, str(home / ".config/google-chrome-for-testing-headless"), active) == "unaccounted"
    assert bc.classify_watched_entry(cat, str(home / ".local/state/opencode-companion/usage-db-aside-322"), active) == "unaccounted"
    assert bc.classify_watched_entry(cat, str(home / ".config/pending-delete-app"), active) == "unaccounted"
    assert active.pending_delete_id(str(home / ".config/pending-delete-app")) is not None


# ---------------------------------------------------------------- Unit 8 O7: backup_due_s & env override removal


@pytest.mark.parametrize(
    "bad_due",
    [
        "not-a-dict",
        ["15m"],
        {"15m": True},
        {"15m": 0},
        {"15m": -10},
        {"15m": 2700.5},
        {"15m": "2700"},
        {"": 2700},
        {" 15m ": 2700},
    ],
)
def test_backup_due_s_rejects_invalid_types_and_non_positive_values(tmp_path, bad_due):
    _cfg_path, raw, _home, dec_dir = _sandbox_cfg(tmp_path)
    mutated = copy.deepcopy(raw)
    mutated["backup_due_s"] = bad_due
    with pytest.raises(bc.GuardError):
        bc.load_catalog(_write_cfg(tmp_path / "bad-due.json", mutated), decisions_dir=dec_dir)


def test_configured_due_keys_and_validate_backup_due_s(tmp_path):
    cfg_path, raw, _home, dec_dir = _sandbox_cfg(tmp_path)
    cat = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    # With K.second_root off, configured_due_keys has 10 active keys while k-second in backup_due_s is allowed.
    active = bc.configured_due_keys(cat)
    assert "k-second" not in active
    assert len(active) == 10
    validated = bc.validate_backup_due_s(cat)
    assert tuple(validated) == active

    # Enabling K.second_root activates and requires k-second (11 keys).
    with_second = copy.deepcopy(raw)
    with_second["groups"]["K"]["second_root"] = str(tmp_path / "second-disk")
    cat_sec = bc.load_catalog(_write_cfg(tmp_path / "sec.json", with_second), decisions_dir=dec_dir)
    assert "k-second" in bc.configured_due_keys(cat_sec)
    assert len(bc.configured_due_keys(cat_sec)) == 11
    assert bc.validate_backup_due_s(cat_sec)["k-second"] == 93600

    # Missing required configured key refuses by name.
    missing = copy.deepcopy(raw)
    del missing["backup_due_s"]["verify"]
    cat_missing = bc.load_catalog(_write_cfg(tmp_path / "missing.json", missing), decisions_dir=dec_dir)
    with pytest.raises(bc.GuardError, match="verify"):
        bc.validate_backup_due_s(cat_missing)

    # Extra unconfigured key refuses by name.
    extra = copy.deepcopy(raw)
    extra["backup_due_s"]["bogus-key"] = 60
    cat_extra = bc.load_catalog(_write_cfg(tmp_path / "extra.json", extra), decisions_dir=dec_dir)
    with pytest.raises(bc.GuardError, match="bogus-key"):
        bc.validate_backup_due_s(cat_extra)

    # Absent backup_due_s loads as {} for minimal test configs and refuses at validate_backup_due_s time.
    no_due = copy.deepcopy(raw)
    del no_due["backup_due_s"]
    cat_no_due = bc.load_catalog(_write_cfg(tmp_path / "no-due.json", no_due), decisions_dir=dec_dir)
    assert cat_no_due.backup_due_s == {}
    with pytest.raises(bc.GuardError, match="missing configured key"):
        bc.validate_backup_due_s(cat_no_due)


def test_backup_env_overrides_are_ignored(tmp_path, monkeypatch):
    cfg_path, raw, home, dec_dir = _sandbox_cfg(tmp_path)
    bogus_cfg = tmp_path / "bogus-config.json"
    bogus_cfg.write_text("{not json", encoding="utf-8")
    bogus_export = tmp_path / "bogus-export.json"
    bogus_export.write_text("{not json", encoding="utf-8")
    bogus_dec = tmp_path / "bogus-decisions"
    bogus_dec.mkdir()
    (bogus_dec / "active").mkdir()
    (bogus_dec / "active" / "corrupt.json").write_text("{not json", encoding="utf-8")

    monkeypatch.setenv("OC_BACKUP_CONFIG", str(bogus_cfg))
    monkeypatch.setenv("OC_EXPORT_SETTINGS", str(bogus_export))
    monkeypatch.setenv("OC_BACKUP_DECISIONS_DIR", str(bogus_dec))

    # Default config path ignores OC_BACKUP_CONFIG; export settings ignores OC_EXPORT_SETTINGS; decisions ignores OC_BACKUP_DECISIONS_DIR.
    cat_default = bc.load_catalog(decisions_dir=dec_dir)
    assert cat_default.config_path == bc.DEFAULT_CONFIG_PATH

    raw_no_src = copy.deepcopy(raw)
    raw_no_src["library_repository"] = {
        "export_settings_path": "~/.config/opencode-companion/export.json",
        "default_source": str(tmp_path / "default-nexus-data"),
        "newest": 3,
        "level": 6,
    }
    p = _write_cfg(tmp_path / "env-test.json", raw_no_src)
    cat = bc.load_catalog(p)
    assert cat.decisions_dir == dec_dir
    assert cat.library_repository is not None
    assert cat.library_repository["source"] == str(tmp_path / "default-nexus-data")
