"""Cleared five-copy retention: exercise the production writers, planners and reader."""
from __future__ import annotations

import dataclasses
import gzip
import hashlib
import json
import os
import shutil
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backup import catalog, engine, vault
from test_backup_engine import _make_engine_fixture, _ports


def _policy(cat, **changes):
    domains = dict(cat.retention_domains)
    for name, keep in changes.items():
        domains[name] = catalog.RetentionDomain(name, keep, 4)
    return dataclasses.replace(cat, retention_domains=domains)


def _five(cat):
    bands = dict(newest=1, **{"15m": 0, "1h": 0, "hourly": 0, "6h": 0},
                 daily=3, weekly=0, monthly=0, max_copies=5)
    return _policy(cat, ladder=bands, engine=bands, state=bands,
                   **{"library-daily": {"daily": 3, "max_copies": 5},
                      "library-weekly": {"weekly": 2, "max_copies": 5}})


def _snap(name, at, groups, *, label=None, deps=()):
    return dict(name=name, at=at, tier="daily", label=label,
                receipt={"groups": {g: {"status": "ok"} for g in groups},
                         "depends_on": list(deps)})


def test_domain_policy_is_the_only_count_and_cap_owner(tmp_path):
    cat, cfg_path, *_ = _make_engine_fixture(tmp_path)
    raw = json.loads(cfg_path.read_text())
    # A missing domain cap must not fall back to the old global value.
    del raw["retention_domains"]["ladder"]["max_removals_per_run"]
    cfg_path.write_text(json.dumps(raw))
    with pytest.raises(catalog.GuardError, match="max_removals_per_run"):
        catalog.load_catalog(cfg_path, cat.decisions_dir)


@pytest.mark.parametrize("value", [-1, True, "3"])
def test_domain_counts_are_explicit_nonnegative_integers(tmp_path, value):
    cat, cfg_path, *_ = _make_engine_fixture(tmp_path)
    raw = json.loads(cfg_path.read_text())
    raw["retention_domains"]["ladder"]["keep"]["daily"] = value
    cfg_path.write_text(json.dumps(raw))
    with pytest.raises(catalog.GuardError, match="daily"):
        catalog.load_catalog(cfg_path, cat.decisions_dir)


def test_missing_dependency_budget_has_no_unbounded_fallback(tmp_path):
    cat, cfg_path, *_ = _make_engine_fixture(tmp_path)
    raw = json.loads(cfg_path.read_text())
    raw["retention_domains"]["ladder"]["keep"].pop("max_copies", None)
    cfg_path.write_text(json.dumps(raw))
    with pytest.raises(catalog.GuardError, match="max_copies"):
        catalog.load_catalog(cfg_path, cat.decisions_dir)


def test_local_zero_bands_and_dependency_budget(tmp_path):
    cat, *_ = _make_engine_fixture(tmp_path)
    cat = _five(cat)
    start = datetime(2026, 11, 1, tzinfo=timezone.utc)
    snaps = [_snap(f"d{i}", start + timedelta(days=i), ["A", "C", "D"])
             for i in range(10)]
    # Optional points each carry a separate base. The closure, not seed count,
    # consumes the same budget for every group carried in these folders.
    snaps[-1]["receipt"]["depends_on"] = ["d0"]
    snaps[-2]["receipt"]["depends_on"] = ["d1"]
    snaps[-3]["receipt"]["depends_on"] = ["d2"]
    plan = engine.plan_thinning(snaps, cat, timezone.utc)
    # d7 is the first candidate strictly older than one day; it has priority
    # over d8, whose age is exactly one day.
    assert set(plan["normal_keep"]) == {"d0", "d2", "d7", "d9"}
    assert plan["selected_counts"] == {"A": 4, "C": 4, "D": 4}
    assert set(plan["dependency_keep"]) == {"d0", "d2"}
    assert plan["dependency_counts"] == {"A": 2, "C": 2, "D": 2}
    assert all(n not in plan["keep"] for n in ("d1", "d3", "d4", "d5", "d6", "d8"))
    assert len(plan["remove"]) == 4
    assert len(plan["deferred"]) == 2


def test_local_pins_and_pauses_are_protected_not_normal_selection(tmp_path):
    cat, *_ = _make_engine_fixture(tmp_path)
    cat = _five(cat)
    start = datetime(2026, 11, 1, tzinfo=timezone.utc)
    snaps = [_snap(f"d{i}", start + timedelta(days=i), ["A", "C"])
             for i in range(9)]
    plan = engine.plan_thinning(snaps, cat, timezone.utc,
                               pinned_snapshots={f"d{i}": ["C degraded"] for i in range(8)})
    assert set(plan["protected_keep"]) >= {f"d{i}" for i in range(8)}
    assert plan["protected_excess"]["C"] > 0
    assert not plan["remove"]
    paused = engine.plan_thinning(snaps, cat, timezone.utc, latched_domains={"ladder"})
    assert set(paused["protected_keep"]) == {s["name"] for s in snaps}
    assert not paused["remove"]


@pytest.mark.parametrize("folder,group,domain", [(None, "A", "ladder"), ("engine", "N", "engine")])
def test_every_zero_band_selects_nothing_and_group_policy_cannot_override_domain(tmp_path, folder, group, domain):
    cat, *_ = _make_engine_fixture(tmp_path)
    cat = _five(cat)
    zero = {"newest": 0, "15m": 0, "1h": 0, "hourly": 0, "6h": 0,
            "daily": 0, "weekly": 0, "monthly": 0, "max_copies": 5}
    cat = _policy(cat, **{domain: zero})
    groups = dict(cat.groups)
    groups[group] = dataclasses.replace(groups[group], raw={**groups[group].raw,
                                                           "retention": {"newest": 99, "daily": 99}})
    cat = dataclasses.replace(cat, groups=groups)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    snaps = [_snap(f"point-{i}", start + timedelta(days=i), [group], label=folder) for i in range(8)]
    plan = engine.plan_thinning(snaps, cat, timezone.utc)
    assert not plan["normal_keep"]
    assert len(plan["remove"]) == 4 and len(plan["deferred"]) == 4
    cat = _policy(cat, **{domain: {**zero, "newest": 1}})
    plan = engine.plan_thinning(snaps, cat, timezone.utc)
    assert set(plan["normal_keep"]) == {"point-7"}


def _sets(cat):
    lib = cat.library_root
    return (engine._library_sets(lib / "daily", engine.LIBRARY_DAILY_RE),
            engine._library_sets(lib / "weekly", engine.LIBRARY_WEEKLY_RE))


def _capture(cat, at, *, weekly=False):
    assert engine.run_tier(cat, "daily", _ports(at))[0] == 0
    code, receipt = engine.run_library(cat, _ports(at + timedelta(minutes=20)), weekly=weekly)
    assert code == 0, receipt
    daily, weekly_sets = _sets(cat)
    return daily[-1], weekly_sets


def _archived_tree(folder, item):
    out = {}
    for packed in item["packed"]:
        if packed["file"].endswith(".tar.gz"):
            with tarfile.open(folder / packed["file"], "r:gz") as archive:
                for member in archive:
                    if member.isfile():
                        out[member.name] = archive.extractfile(member).read()
    return out


def test_full_daily_bootstrap_records_null_and_ignores_staged_state(tmp_path):
    cat, _, _, *_ = _make_engine_fixture(tmp_path, with_library=True)
    cat = _five(cat)
    daily, weekly = _capture(cat, datetime(2026, 12, 9, 15, tzinfo=timezone.utc))
    item = daily["receipt"]["items"]["C"]
    assert "library_base" in item and item["library_base"] is None
    assert item["catalog_fingerprint"] == catalog.catalog_fingerprint(cat.groups["C"])
    assert not weekly
    manifest = engine._load_manifest(daily["path"], "C")["files"]
    assert set(_archived_tree(daily["path"], item)) == set(manifest)
    decoded = engine._library_c_base(cat, daily)
    assert decoded["kind"] == "full"
    assert engine._library_c_state(cat, {"lib": cat.library_root, "c_state": {"fake": [1, 1]}}) is None


def test_empty_but_readable_target_is_a_valid_full_daily(tmp_path):
    cat, _, home, *_ = _make_engine_fixture(tmp_path, with_library=True)
    cat = _five(cat)
    (home / ".claude/projects/conv.jsonl").unlink()
    (home / ".local/state/opencode-companion/claude-headless/run.txt").unlink()
    daily, _ = _capture(cat, datetime(2026, 12, 9, 15, tzinfo=timezone.utc))
    assert engine._load_manifest(daily["path"], "C")["files"] == {}
    assert engine._library_c_base(cat, daily)["kind"] == "full"


def test_cumulative_daily_survives_intermediate_deletion_and_verifies_bytes(tmp_path):
    cat, _, home, *_ = _make_engine_fixture(tmp_path, with_library=True)
    cat = _five(cat)
    cat = _policy(cat, **{"library-daily": {"daily": 1, "max_copies": 5}})
    start = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
    removed_file = home / ".claude/projects/deleted.txt"
    removed_file.write_text("only in W\n")
    w_daily, weekly = _capture(cat, start, weekly=True)
    w = next(s for s in weekly if s["label"] == "transcripts")
    changed = home / ".local/state/opencode-companion/claude-headless/run.txt"
    changed.write_text("new\n")  # Same size as the original run newline.
    os.utime(changed, ns=(1800000000000000000, 1800000000000000000))
    new_file = home / ".claude/projects/new.txt"
    new_file.write_text("added\n")
    d1, _ = _capture(cat, start + timedelta(days=1))
    removed_file.unlink()
    d2, _ = _capture(cat, start + timedelta(days=2))
    item = d2["receipt"]["items"]["C"]
    assert item.get("library_base") == w["name"]
    assert not d1["path"].exists(), "Production plan/apply must expire D1."
    assert not w_daily["path"].exists()
    assert w["path"].exists()
    target = engine._load_manifest(d2["path"], "C")["files"]
    base_bytes = _archived_tree(w["path"], w["receipt"]["items"]["C"])
    daily_bytes = _archived_tree(d2["path"], item)
    reconstructed = {name: daily_bytes.get(name, base_bytes.get(name)) for name in target}
    expected = {name: (home / name).read_bytes() for name in target}
    side = tmp_path / "reconstructed"
    for name, data in reconstructed.items():
        destination = side / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    assert reconstructed == expected
    assert changed.relative_to(home).as_posix() in daily_bytes
    assert removed_file.relative_to(home).as_posix() not in reconstructed
    decoded = engine._library_c_base(cat, d2)
    assert decoded["base"]["name"] == w["name"]
    code, verify = engine.run_verify(cat, _ports(start + timedelta(days=2, hours=1)))
    key = f"Library C {d2['name']}"
    assert verify["checks"][key]["status"] == "ok", verify
    # Keep valid checksums but remove a required member from the daily archive.
    members = [(dict(name=name, mode=0o600, uid=0, gid=0, uname="", gname="", mtime=0), data)
               for name, data in daily_bytes.items()
               if name != changed.relative_to(home).as_posix()]
    # Use the real tar writer; the file remains an internally valid archive.
    (d2["path"] / "C.tar.gz").unlink()
    bad = engine._write_tar(d2["path"] / "C.tar.gz", members, 1)
    item["packed"] = [bad if p["file"] == "C.tar.gz" else p for p in item["packed"]]
    (d2["path"] / "receipt.json").write_text(json.dumps(d2["receipt"]))
    _, verify = engine.run_verify(cat, _ports(start + timedelta(days=2, hours=2)))
    assert verify["checks"][key]["status"] == "failed", verify


@pytest.mark.parametrize("reverse", [False, True])
def test_legacy_cohort_hold_then_receipt_only_handoff_and_alarm_drain(tmp_path, reverse):
    cat, *_ = _make_engine_fixture(tmp_path, with_library=True)
    cat = _five(cat)
    start = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
    first, weekly = _capture(cat, start, weekly=True)
    # The exact historical shape: target state with no recorded Library edge.
    first["receipt"]["items"]["C"].pop("library_base", None)
    first["receipt"]["items"]["C"].pop("catalog_fingerprint", None)
    (first["path"] / "receipt.json").write_text(json.dumps(first["receipt"]))
    for weekly_set in weekly:
        c_item = weekly_set["receipt"]["items"]["C"]
        c_item.pop("library_base", None)
        c_item.pop("catalog_fingerprint", None)
        (weekly_set["path"] / "receipt.json").write_text(json.dumps(weekly_set["receipt"]))
    old_state = engine._load_manifest(first["path"], "C")["files"]
    for i in range(1, 7):
        name = (start + timedelta(hours=i)).strftime("%Y%m%dT%H%MZ-library")
        folder = cat.library_root / "daily" / name
        shutil.copytree(first["path"], folder)
        receipt = json.loads(json.dumps(first["receipt"]))
        receipt["set"] = name
        rel = f".claude/projects/legacy-owner-{i}.txt"
        data = f"legacy payload {i}\n".encode()
        old_state[rel] = [len(data), i]
        (folder / "C.tar.gz").unlink()
        (folder / "C-manifest.json.gz").unlink()
        packed = engine._write_tar(folder / "C.tar.gz", [
            (dict(name=rel, mode=0o600, uid=0, gid=0, uname="", gname="", mtime=i), data)], 1)
        manifest = engine._write_c_manifest(folder, old_state, first["name"], 1)
        receipt["items"]["C"].update(packed=[packed, manifest], changed=1, tree_files=len(old_state),
                                     raw_bytes=len(data))
        (folder / "receipt.json").write_text(json.dumps(receipt))
        # Each valid incremental tar owns a different member of the accumulated
        # target. Production never infers edges from this known fixture history.
        assert _archived_tree(folder, receipt["items"]["C"]) == {rel: data}
    daily, weekly = _sets(cat)
    old = {s["name"] for s in daily}
    plan = engine.plan_library_thinning(daily, weekly, cat)
    assert plan["transition_hold"]
    assert old <= set(plan["protected_keep"])
    assert not plan["remove"]
    latched_fill = engine.plan_library_thinning(daily, weekly, cat, latched_domains={"ladder"})
    assert old <= set(latched_fill["protected_keep"])
    assert not latched_fill["remove"]
    for i in (1, 2):
        _capture(cat, start + timedelta(days=i))
        assert all((cat.library_root / "daily" / name).exists() for name in old)
    _capture(cat, start + timedelta(days=3))
    daily, weekly = _sets(cat)
    plan = engine.plan_library_thinning(daily, weekly, cat, latched_domains={"ladder"})
    assert not plan["transition_hold"]
    assert not old & set(plan["normal_keep"])
    assert {s["name"] for s in daily} <= set(plan["protected_keep"])
    assert not plan["remove"]
    plan = engine.plan_library_thinning(*_sets(cat), cat)
    assert len([r for r in plan["remove"] if r["zone"] == "library-daily"]) <= 4
    assert not old & set(plan["normal_keep"])
    if reverse:
        plan["remove"].reverse()
    engine.apply_library_thinning(cat, plan, vault.zones(cat, library=True))
    restarted = engine.plan_library_thinning(*_sets(cat), cat)
    assert not restarted["transition_hold"]
    assert not old & set(restarted["normal_keep"])
    for snap in _sets(cat)[0]:
        if snap["name"] in restarted["normal_keep"]:
            assert engine._verify_library_c(cat, snap, {})["status"] == "ok"


@pytest.mark.parametrize("failure", ["required member", "exact base"])
def test_production_verifier_rejects_valid_archives_with_broken_reconstruction(tmp_path, failure):
    """Archive-only integrity is green on the old code, but is not reconstruction."""
    cat, *_ = _make_engine_fixture(tmp_path, with_library=True)
    cat = _five(cat)
    cat = _policy(cat, **{"library-daily": {"daily": 1, "max_copies": 5}})
    start = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
    daily, weekly = _capture(cat, start, weekly=True)
    base = next(s for s in weekly if s["label"] == "transcripts")
    item = daily["receipt"]["items"]["C"]
    item["library_base"] = base["name"]
    item["catalog_fingerprint"] = catalog.catalog_fingerprint(cat.groups["C"])
    if failure == "required member":
        manifest_path = daily["path"] / "C-manifest.json.gz"
        manifest = engine._load_manifest(daily["path"], "C")
        rel = next(iter(manifest["files"]))
        manifest["files"][rel][1] += 1
        with gzip.open(manifest_path, "wt") as handle:
            json.dump(manifest, handle)
        for p in item["packed"]:
            if p["file"] == manifest_path.name:
                p.update(bytes=manifest_path.stat().st_size,
                         sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest())
    else:
        alternate = cat.library_root / "weekly" / "20261210T1520Z-weekly-transcripts"
        shutil.copytree(base["path"], alternate)
        alternate_receipt = json.loads((alternate / "receipt.json").read_text())
        alternate_receipt["set"] = alternate.name
        (alternate / "receipt.json").write_text(json.dumps(alternate_receipt))
        base["path"].rename(tmp_path / "unavailable-exact-base")
    (daily["path"] / "receipt.json").write_text(json.dumps(daily["receipt"]))
    code, verification = engine.run_verify(cat, _ports(start + timedelta(hours=1)))
    assert code != 0, verification
    key = f"Library C {daily['name']}"
    assert verification["checks"][key]["status"] == "failed"


def test_every_protected_new_daily_uses_the_same_reconstruction_reader(tmp_path):
    cat, _, home, *_ = _make_engine_fixture(tmp_path, with_library=True)
    cat = _five(cat)
    start = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
    first, weekly = _capture(cat, start, weekly=True)
    _capture(cat, start + timedelta(days=1))
    newest, _ = _capture(cat, start + timedelta(days=2))
    # A normal target of one would expire first; a real latch protects it.
    cat = _policy(cat, **{"library-daily": {"daily": 1, "max_copies": 5}})
    from backup.health import latch_domain_alarms
    latch_domain_alarms(cat.local_root, cat,
                        [{"domain": "ladder", "group": "C", "kind": "shrink", "detail": "fixture alarm"}],
                        newest["name"], start + timedelta(days=2, hours=1))
    _, verification = engine.run_verify(cat, _ports(start + timedelta(days=2, hours=2)))
    keys = {f"Library C {s['name']}" for s in _sets(cat)[0]}
    assert len(keys) == 3
    assert all(verification["checks"][key]["status"] == "ok" for key in keys)
    (first["path"] / "C-manifest.json.gz").unlink()
    plan = engine.plan_library_thinning(*_sets(cat), cat, latched_domains={"ladder"})
    base = next(s for s in weekly if s["label"] == "transcripts")
    assert base["name"] in plan["protected_keep"]
    _, verification = engine.run_verify(cat, _ports(start + timedelta(days=2, hours=3)))
    assert verification["checks"][f"Library C {first['name']}"]["status"] == "failed"


def test_staged_weekly_and_incompatible_scope_cannot_supply_a_daily_base(tmp_path):
    cat, *_ = _make_engine_fixture(tmp_path, with_library=True)
    cat = _five(cat)
    start = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
    assert engine.run_tier(cat, "daily", _ports(start))[0] == 0
    source = engine._library_sources(vault.list_snapshots(cat.local_root))["C"]
    ctx = {"lib": cat.library_root}
    staged = tmp_path / "unpublished-weekly"
    staged.mkdir()
    # Even a successfully staged full is not a durably published weekly base.
    engine._library_c_full(cat, source, staged, engine.SecretSet(), ctx, 1)
    day = tmp_path / "independent-daily"
    day.mkdir()
    item = engine._library_c_changed(cat, source, day, engine.SecretSet(), ctx, 1)
    assert item["library_base"] is None
    _capture(cat, start + timedelta(days=1), weekly=True)
    groups = dict(cat.groups)
    groups["C"] = dataclasses.replace(groups["C"], effective_sources=(".claude/projects",))
    changed = dataclasses.replace(cat, groups=groups)
    assert engine._library_c_state(changed, ctx) is None
    assert engine._library_c_state(cat, ctx) is not None


def test_library_domain_caps_are_independent_and_weekly_labels_share_one_cap(tmp_path):
    cat, *_ = _make_engine_fixture(tmp_path, with_library=True)
    cat = _five(cat)
    cat = _policy(cat, **{"library-memory": {"newest": 3, "max_copies": 5},
                          "library-repository": {"newest": 3, "max_copies": 5}})
    # No C means no encoding dependency to construct in this domain-cap fixture.
    cat = dataclasses.replace(cat, groups={})
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def population(prefix, group, label=None):
        return [dict(name=f"{prefix}-{i}", at=start + timedelta(days=i), label=label,
                     receipt={"items": {group: {"status": "ok"}}}) for i in range(12)]

    daily = population("daily", "A")
    weekly = population("host", "F", "host") + population("transcripts", "C", "transcripts")
    memory = population("memory", "M")
    repository = population("repository", "K")
    plan = engine.plan_library_thinning(daily, weekly, cat, memory=memory, repository=repository)
    for domain in ("library-daily", "library-weekly", "library-memory", "library-repository"):
        assert sum(r["zone"] == domain for r in plan["remove"]) == 4
    assert len(plan["normal_keep"]) == 3 + 2 + 2 + 3 + 3
    assert "daily-0" not in plan["keep"], "Monthly firsts are no longer selected."
    paused = engine.plan_library_thinning(daily, weekly, cat, memory=memory, repository=repository,
                                         latched_domains={"memory"})
    assert not any(r["zone"] == "library-memory" for r in paused["remove"])
    assert any(r["zone"] == "library-daily" for r in paused["remove"])


def test_memory_groups_and_changed_only_binaries_are_independent_populations(tmp_path):
    cat, *_ = _make_engine_fixture(tmp_path)
    cat = _five(cat)
    groups = dict(cat.groups)
    for group, folder, domain in (("M", "memory", "memory"), ("P", "claims", "memory"),
                                  ("J", "claude", "claude")):
        groups[group] = dataclasses.replace(groups["N"], group=group, folder=folder,
                                            retention_domain=domain, tiers=("daily",))
    cat = dataclasses.replace(cat, groups=groups)
    cat = _policy(cat, memory={"newest": 1, "daily": 3, "max_copies": 5},
                   claude={"newest": 2, "max_copies": 5})
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    snaps = [_snap(f"{group}-{i}", start + timedelta(days=i), [group], label=folder)
             for group, folder in (("M", "memory"), ("P", "claims"), ("J", "claude"))
             for i in range(8)]
    plan = engine.plan_thinning(snaps, cat, timezone.utc)
    assert plan["selected_counts"] == {"M": 3, "P": 3, "J": 2}
