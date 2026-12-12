"""Targeted W6-Engine-Typed Chain 1 Track 1D proofs for WO-7 (``engine.meta.typed_migrate``).

The immutable acceptance suite ``test_w6_meta_schema_migrate.py`` stays untouched: this file proves the same
contract points standalone, with real temporary git repositories, real Store/Tx objects and real external documents.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess

import pytest

from engine.meta import index, records
from engine.prog.store import ProgRecords, policy_source_sha256
from engine.store import Store
import published_source
import test_w6_engine_once_islands as H
from test_w6_engine_once_islands import db
import test_w6_prog_records_typed as G

REQUIRED = "a" * 40


def typed_migrate():
    return H.load("engine.meta.typed_migrate")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          timeout=60).stdout.strip()


def temp_repo(tmp_path: Path) -> tuple[Path, str, str, str]:
    """A real git repository with three linear commits and ``refs/remotes/origin/main`` on the newest."""
    repo = tmp_path / "checkout"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "w6@example.invalid")
    git(repo, "config", "user.name", "W6 Engine Typed")
    commits = []
    for message in ("old", "w6", "newer"):
        (repo / "history.txt").write_text(message + "\n", encoding="utf-8")
        git(repo, "add", "history.txt")
        git(repo, "commit", "-q", "-m", message)
        commits.append(git(repo, "rev-parse", "HEAD"))
    old, w6, newer = commits
    git(repo, "update-ref", "refs/remotes/origin/main", newer)
    return repo, old, w6, newer


def runtime_snapshot(base: Path, w6: str, repo: Path, *, key: str) -> Path:
    """A simulated materialized ``.git``-less runtime snapshot whose manifest names the temp checkout."""
    root = base / "runtime" / "opencode-companion" / w6
    root.mkdir(parents=True)
    (root / ".published-source.json").write_text(
        json.dumps({"schema": 1, "commit": w6, key: str(repo)}), encoding="utf-8")
    return root


def proc_entry(proc_root: Path, pid: int, argv: list[str], cwd: Path) -> Path:
    """One fake ``/proc/<pid>`` entry: same real UID as this process, real cmdline/cwd/status files."""
    folder = proc_root / str(pid)
    folder.mkdir()
    (folder / "cmdline").write_bytes(b"\0".join(part.encode() for part in argv) + b"\0")
    (folder / "cwd").symlink_to(cwd, target_is_directory=True)
    (folder / "status").write_text(
        f"Name:\tpython3\nUid:\t{os.getuid()}\t{os.getuid()}\t{os.getuid()}\t{os.getuid()}\n", encoding="utf-8")
    return folder


def set_argv(folder: Path, argv: list[str]) -> None:
    (folder / "cmdline").write_bytes(b"\0".join(part.encode() for part in argv) + b"\0")


def migration_world(store, tmp_path: Path, monkeypatch, *, full: bool = False) -> SimpleNamespace:
    """The immutable suite's adapter shape: real Store/Meta/external documents, publication injected as the seam."""
    H.prog_for(store, migrated=False)
    records.ensure(store)
    index.ensure(store)
    wf = G.documents(tmp_path, full=full)
    H.seed_program(store, kind="full" if full else "quick", root_id=G.node_uuid(H.P))
    H.seed_program(store, H.SIGNAL, root_id=G.node_uuid(H.SIGNAL))
    meta, feed = G.install_external(monkeypatch, store, wf)
    settings = tmp_path / "history-settings.json"
    settings.write_text(json.dumps({"lock_dir": str(tmp_path / "seal-locks")}), encoding="utf-8")
    monkeypatch.setenv("OC_SESSION_HISTORY_CONFIG", str(settings))
    module = typed_migrate()
    monkeypatch.setattr(module, "assert_published_head_descends_from_current_code", lambda *a, **k: True)
    (tmp_path / "proc").mkdir(exist_ok=True)
    return SimpleNamespace(typed=module, wf=wf, meta=meta, feed=feed)


def apply_world(world: SimpleNamespace, store, tmp_path: Path) -> dict:
    plan = world.typed.plan_typed_migration(store, records_feed=world.feed, now=H.T, clock=lambda: H.T)
    return world.typed.apply_typed_migration(store, plan=plan, records_feed=world.feed,
                                             proc_root=tmp_path / "proc", required_ancestor=REQUIRED,
                                             now=H.T, clock=lambda: H.T)


def verify_world(world: SimpleNamespace, store, tmp_path: Path) -> dict:
    return world.typed.verify_typed_migration(store, records_feed=world.feed, proc_root=tmp_path / "proc",
                                              required_ancestor=REQUIRED, now=H.T + 1, clock=lambda: H.T + 1)


def live_policy_sha(wf) -> str:
    return policy_source_sha256(wf.note(H.P), wf.note(G.STATE), G.STAGE, wf.note(G.STAGE))


def test_wo7_policy_mirror_digest_key_verifies_and_adopts_cleanly(db, tmp_path, monkeypatch):
    """WO-7 (a): the policy mirror lives under ``program_config`` on both the verify and the adopt path."""
    world = migration_world(db, tmp_path, monkeypatch, full=True)
    assert apply_world(world, db, tmp_path)["applied"] is True
    prog = ProgRecords(db, clock=lambda: H.T)
    assert prog.engine_typed_migrated_at(db) is not None

    # A legitimate post-cutover policy write mirrors the new live digest: --verify must not call it late.
    world.wf.change(G.STAGE, world.wf.note(G.STAGE).replace("Original policy", "Accepted policy update"))
    live = live_policy_sha(world.wf)
    body = H.data(ProgRecords.program_config(db, H.P))["body"]
    updated = prog.set_program_config(
        H.P, kind=body["kind"], stage_config_handle=body["stage_config_handle"],
        policy_source=body["policy_source"], policy=body["policy"],
        superseded_root_policy=body["superseded_root_policy"], mirror_sha256=live)
    assert updated.version == 2
    verdict = verify_world(world, db, tmp_path)
    assert verdict["verified"] is True, verdict
    assert verdict["late_external_writes"] == []

    # A second external edit already recorded by the one-way mirror writer: adoption reads the
    # program_config digest, sees the source is already mirrored, and writes nothing.
    world.wf.change(G.STAGE, world.wf.note(G.STAGE).replace("Accepted policy update", "Mirrored manual edit"))
    prog.set_mirror_digest(H.P, "program_config", live_policy_sha(world.wf))
    adopted = world.typed.adopt_late_external_writes(db, records_feed=world.feed, now=H.T + 2,
                                                     clock=lambda: H.T + 2)
    assert adopted["adopted"] == []
    assert ProgRecords.program_config(db, H.P).version == 2


def test_wo7_gitless_runtime_snapshot_resolves_canonical_git_and_stage5(tmp_path):
    """WO-7 (b): the published head is real ``refs/remotes/origin/main``, not the snapshot's own commit."""
    repo, old, w6, newer = temp_repo(tmp_path)
    module = typed_migrate()
    for key in ("source_repo", "checkout"):
        base = tmp_path / f"snap-{key}"
        base.mkdir()
        snapshot = runtime_snapshot(base, w6, repo, key=key)
        assert module.published_head(snapshot) == newer
        assert module._is_ancestor(snapshot, w6, newer) is True
        assert module._is_ancestor(snapshot, w6, w6) is True
        assert module._is_ancestor(snapshot, w6, old) is False
        proc_root = base / "proc"
        proc_root.mkdir()
        runtime = base / "runtime" / "opencode-companion"
        fixture = proc_entry(proc_root, 99123,
                             ["python3", str(runtime / newer / "transcription-pane" / "server.py")], base)
        assert module.active_old_writers(proc_root, required_ancestor=w6, repo=snapshot) == []
        set_argv(fixture, ["python3", str(runtime / old / "transcription-pane" / "server.py")])
        flagged = module.active_old_writers(proc_root, required_ancestor=w6, repo=snapshot)
        assert [item["stage"] for item in flagged] == ["stage5_pre_w6_manager_app"]


def test_wo7_monotonicity_fails_closed_in_a_checkout_and_a_headless_snapshot(tmp_path, monkeypatch):
    """WO-7 (c): a published head behind HEAD refuses, and a snapshot with no readable head refuses."""
    repo, old, w6, newer = temp_repo(tmp_path)
    module = typed_migrate()
    git(repo, "update-ref", "refs/remotes/origin/main", old)
    with pytest.raises(module.TypedMigrationOldWriterActive):
        module.assert_published_head_descends_from_current_code(repo=repo)
    git(repo, "update-ref", "refs/remotes/origin/main", newer)
    assert module.assert_published_head_descends_from_current_code(repo=repo) is True
    # A runtime snapshot whose commit/head cannot be read must fail closed instead of asserting True.
    monkeypatch.setattr(published_source, "DEFAULT_REPOSITORIES", {})
    broken = tmp_path / "runtime" / "opencode-companion" / ("b" * 40)
    broken.mkdir(parents=True)
    with pytest.raises(module.TypedMigrationOldWriterActive):
        module.assert_published_head_descends_from_current_code(repo=broken)


def test_wo7_active_old_writers_fails_closed_on_an_unreadable_proc_root(tmp_path):
    """WO-7 (d): an unreadable /proc root is a refusal, never an empty cohort."""
    module = typed_migrate()
    with pytest.raises(module.TypedMigrationOldWriterActive):
        module.active_old_writers(tmp_path / "does-not-exist", required_ancestor=REQUIRED)


def test_wo7_phase2_baseline_recheck_runs_inside_the_transaction(db, tmp_path, monkeypatch):
    """WO-7 (e): a writer landing between ``_reread`` and ``BEGIN IMMEDIATE`` is caught in-transaction, zero writes."""
    world = migration_world(db, tmp_path, monkeypatch)
    plan = world.typed.plan_typed_migration(db, records_feed=world.feed, now=H.T, clock=lambda: H.T)
    state: dict = {}
    original = Store.write

    @contextmanager
    def write_with_a_concurrent_meta_writer(self, module):
        if tuple(module) == ("meta", "prog") and "dump" not in state:
            with original(self, "meta") as tx:
                tx.execute("UPDATE meta_programs SET version = version + 1, updated_at = ? WHERE handle = ?",
                           (H.T + 5, H.P))
            state["dump"] = H.logical_dump(self)
        with original(self, module) as tx:
            yield tx

    monkeypatch.setattr(Store, "write", write_with_a_concurrent_meta_writer)
    with pytest.raises(world.typed.TypedMigrationStaleSnapshot):
        world.typed.apply_typed_migration(db, plan=plan, records_feed=world.feed, proc_root=tmp_path / "proc",
                                          required_ancestor=REQUIRED, now=H.T, clock=lambda: H.T)
    assert H.logical_dump(db) == state["dump"]
    assert ProgRecords.engine_typed_migrated_at(db) is None
    assert db.read("SELECT * FROM meta_program_truth") == []
