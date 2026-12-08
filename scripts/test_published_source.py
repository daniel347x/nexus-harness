"""Real-boundary tests for scripts/published_source.py and scripts/source_entry.sh.

Uses real bare Git remotes, canonical clones, linked worktrees, real subprocess invocations
of source_entry.sh, lock-free hard-linked blob materialization, and real symlinks inside
tmp_path — never touching /var/lib/opencode-companion/runtime or $HOME.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import published_source  # noqa: E402
from test_published_source_fixture import (  # noqa: E402
    WORKTREE_REPO,
    build_published_source_harness,
    render_isolated_source_entry,
)


def _bound_probe_script(marker: str) -> str:
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"\n'
        'if [ ! -f "$HERE/../.published-source.json" ]; then\n'
        '  _refresh=0\n'
        '  if [ "${1:-}" = "--refresh-probe" ]; then _refresh=1; shift; fi\n'
        '  if [ "$_refresh" -eq 1 ]; then\n'
        '    exec /bin/bash "$HERE/source_entry.sh" --refresh scripts/probe_entry.sh -- "$@"\n'
        '  fi\n'
        '  exec /bin/bash "$HERE/source_entry.sh" scripts/probe_entry.sh -- "$@"\n'
        'fi\n'
        'python3 - "$HERE" "$@" <<\'PY\'\n'
        "import json, os, pathlib, sys\n"
        "here = pathlib.Path(sys.argv[1])\n"
        "sys.path.insert(0, str(here))\n"
        "import published_source\n"
        "print(json.dumps({\n"
        f'    "marker": "{marker}",\n'
        '    "here": str(here.resolve()),\n'
        '    "cwd": os.getcwd(),\n'
        '    "argv": sys.argv[2:],\n'
        '    "source": published_source.identity_from_file(here / "probe_entry.sh"),\n'
        '    "pythonpath": os.environ.get("PYTHONPATH"),\n'
        '    "agy_scripts": os.environ.get("AGY_SCRIPTS"),\n'
        "}))\n"
        "PY\n"
    )


def _run_bash(script: Path, *args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", str(script), *args],
        cwd=str(cwd) if cwd is not None else None,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_remote_only_push_with_stale_primary(tmp_path: Path) -> None:
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"scripts/probe_entry.sh": _bound_probe_script("v1")},
    )
    v2_commit = harness.push_remote_only(
        {"scripts/probe_entry.sh": _bound_probe_script("v2")},
        message="remote-only v2",
        executable={"scripts/probe_entry.sh"},
    )
    assert harness.head_commit() == harness.initial_commit
    assert harness.origin_main() == harness.initial_commit
    assert harness.remote_main() == v2_commit

    # Without refresh, entry binds local refs/remotes/origin/main (v1).
    proc_v1 = _run_bash(harness.primary / "scripts" / "probe_entry.sh")
    assert proc_v1.returncode == 0, proc_v1.stderr
    data_v1 = json.loads(proc_v1.stdout)
    assert data_v1["marker"] == "v1"
    assert data_v1["source"]["commit"] == harness.initial_commit

    # With refresh, entry fetches origin/main and binds v2 while primary HEAD stays at v1.
    proc_v2 = _run_bash(harness.primary / "scripts" / "probe_entry.sh", "--refresh-probe")
    assert proc_v2.returncode == 0, proc_v2.stderr
    data_v2 = json.loads(proc_v2.stdout)
    assert data_v2["marker"] == "v2"
    assert data_v2["source"]["commit"] == v2_commit
    assert harness.head_commit() == harness.initial_commit
    assert harness.origin_main() == v2_commit


def test_dirty_and_ahead_primary_untouched(tmp_path: Path) -> None:
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"scripts/probe_entry.sh": _bound_probe_script("published-v1")},
    )
    local_ahead = harness.commit_primary_local_only(
        {"scripts/probe_entry.sh": _bound_probe_script("unpushed-ahead")},
        message="unpushed primary commit",
    )
    harness.dirty_primary({"scripts/dirty_note.txt": "unsaved work\n"})
    assert harness.head_commit() == local_ahead
    assert harness.origin_main() == harness.initial_commit

    proc = _run_bash(harness.primary / "scripts" / "probe_entry.sh")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["marker"] == "published-v1"
    assert data["source"]["commit"] == harness.initial_commit
    # Primary checkout HEAD and uncommitted file remain completely untouched.
    assert harness.head_commit() == local_ahead
    assert (harness.primary / "scripts" / "dirty_note.txt").read_text(encoding="utf-8") == "unsaved work\n"


def test_linked_worktree_entry_selects_origin_main(tmp_path: Path) -> None:
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"scripts/probe_entry.sh": _bound_probe_script("v1")},
    )
    v2_commit = harness.commit_and_push_from_worktree(
        {"scripts/probe_entry.sh": _bound_probe_script("v2-published")},
        message="push v2 from worktree",
        executable={"scripts/probe_entry.sh"},
    )
    # Write unpushed dirty edits inside the linked worktree itself.
    (harness.worktree / "scripts" / "probe_entry.sh").write_text(_bound_probe_script("dirty-wt"), encoding="utf-8")
    (harness.worktree / "scripts" / "probe_entry.sh").chmod(0o755)

    proc = _run_bash(harness.worktree / "scripts" / "probe_entry.sh", "arg1")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["marker"] == "v2-published"
    assert data["source"]["commit"] == v2_commit
    assert data["source"]["checkout"] == str(harness.primary.resolve())
    assert data["argv"] == ["arg1"]


def test_lazy_import_stays_pinned_while_main_advances(tmp_path: Path) -> None:
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={
            "scripts/lazy_mod.py": 'VALUE = "v1-lazy"\n',
            "scripts/lazy_runner.py": (
                "import json, pathlib, sys\n"
                "sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))\n"
                "import published_source\n"
                "src = published_source.identity_from_file(__file__)\n"
                "print(json.dumps({'ready': src['commit']}), flush=True)\n"
                "sys.stdin.readline()\n"
                "import lazy_mod\n"
                "print(json.dumps({'value': lazy_mod.VALUE, 'mod_file': str(pathlib.Path(lazy_mod.__file__).resolve())}), flush=True)\n"
            ),
        },
    )
    store = published_source.SourceStore(
        {"opencode-companion": harness.primary},
        root=harness.runtime_root,
    )
    snap_v1 = store.select_published("opencode-companion", refresh=False)

    proc = subprocess.Popen(
        [sys.executable, "-I", str(snap_v1.root / "scripts" / "lazy_runner.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdin is not None
        ready = json.loads(proc.stdout.readline())
        assert ready["ready"] == harness.initial_commit

        # Advance origin/main to v2 and materialize v2 while v1 process is running.
        v2_commit = harness.commit_and_push_from_worktree(
            {"scripts/lazy_mod.py": 'VALUE = "v2-lazy"\n'},
            message="advance lazy_mod to v2",
        )
        snap_v2 = store.select_published("opencode-companion", refresh=True)
        assert snap_v2.commit == v2_commit
        assert (snap_v2.root / "scripts" / "lazy_mod.py").read_text(encoding="utf-8") == 'VALUE = "v2-lazy"\n'

        # Unblock v1 process to perform its lazy import.
        proc.stdin.write("go\n")
        proc.stdin.flush()
        result = json.loads(proc.stdout.readline())
        assert result["value"] == "v1-lazy"
        assert str(snap_v1.root.resolve()) in result["mod_file"]
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_concurrent_lock_free_same_commit_materialization(tmp_path: Path) -> None:
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"scripts/sample.txt": "hello-blob\n"},
    )
    store = published_source.SourceStore(
        {"opencode-companion": harness.primary},
        root=harness.runtime_root,
    )

    def _worker(_idx: int) -> published_source.PublishedSource:
        return store.materialize("opencode-companion", harness.initial_commit)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(8)))

    assert all(res.commit == harness.initial_commit for res in results)
    assert len({res.root for res in results}) == 1
    target = results[0].root
    assert (target / published_source.MANIFEST_NAME).is_file()
    # Zero locks/ directory or leftover staging dirs.
    assert not (harness.runtime_root / "locks").exists()
    staging_leftovers = [p for p in (harness.runtime_root / "opencode-companion").iterdir() if p.name.startswith(".staging-")]
    assert staging_leftovers == []

    # Second commit sharing unchanged file hard-links to the exact same blob inode.
    v2_commit = harness.commit_and_push_from_worktree(
        {"scripts/other.txt": "new-file\n"},
        message="add other file without modifying sample.txt",
    )
    snap_v2 = store.materialize("opencode-companion", v2_commit)
    st1 = os.stat(target / "scripts" / "sample.txt")
    st2 = os.stat(snap_v2.root / "scripts" / "sample.txt")
    assert st1.st_ino == st2.st_ino
    assert st1.st_nlink >= 3  # blob pool + v1 + v2


def test_nexus_materializes_glimpse_cache_subtree_only(tmp_path: Path) -> None:
    harness = build_published_source_harness(tmp_path)
    store = published_source.SourceStore(
        {
            "opencode-companion": harness.primary,
            "workflowy-nexus-mcp-tools": harness.nexus_primary,
        },
        root=harness.runtime_root,
    )
    snap = store.select_published("workflowy-nexus-mcp-tools", refresh=False)
    assert snap.commit == harness.initial_nexus_commit
    assert (snap.root / "workflowy-glimpse-cache" / "marked.min.js").is_file()
    assert (snap.root / "workflowy-glimpse-cache" / "katex" / "fonts" / "KaTeX_Main-Regular.woff2").read_bytes() == b"woff2-v1-bytes"
    # Unrelated files outside workflowy-glimpse-cache MUST NOT be extracted.
    assert not (snap.root / "unrelated-outside-subtree").exists()
    # Companion live-data links MUST NOT be created in NEXUS snapshots.
    assert not (snap.root / "packages").exists()
    assert not (snap.root / "scripts").exists()
    # Read-only materialized_root returns exact path without Git I/O, and None for unknown commit.
    assert store.materialized_root("workflowy-nexus-mcp-tools", snap.commit) == snap.root.resolve()
    assert store.materialized_root("workflowy-nexus-mcp-tools", "0" * 40) is None


def test_offline_cached_start_vs_failed_refresh_aborts_before_effect(tmp_path: Path) -> None:
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"scripts/probe_entry.sh": _bound_probe_script("offline-ok")},
    )
    # Break remote URL so any network fetch fails.
    subprocess.run(
        ["git", "-C", str(harness.primary), "remote", "set-url", "origin", str(tmp_path / "missing-remote.git")],
        check=True,
    )

    # Non-refresh call succeeds offline from local refs/remotes/origin/main.
    ok = _run_bash(harness.primary / "scripts" / "probe_entry.sh")
    assert ok.returncode == 0, ok.stderr
    assert json.loads(ok.stdout)["marker"] == "offline-ok"

    # Refresh call aborts non-zero with clear stderr diagnostic and never falls back to checkout.
    fail = _run_bash(harness.primary / "scripts" / "probe_entry.sh", "--refresh-probe")
    assert fail.returncode != 0
    assert "aborting without checkout fallback" in fail.stderr
    assert fail.stdout.strip() == ""

    # Python SourceStore raises typed git_fetch_failed without secret leakage.
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    with pytest.raises(published_source.SourceError) as exc_info:
        store.select_published("opencode-companion", refresh=True)
    assert exc_info.value.code == "git_fetch_failed"


def test_live_data_links_shared_across_commits(tmp_path: Path) -> None:
    harness = build_published_source_harness(tmp_path)
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    snap1 = store.materialize("opencode-companion", harness.initial_commit)

    v2 = harness.commit_and_push_from_worktree({"scripts/marker.txt": "v2\n"}, message="v2")
    snap2 = store.materialize("opencode-companion", v2)

    for rel in ("scripts/.oc_config.json", "packages"):
        assert (snap1.root / rel).is_symlink()
        assert (snap2.root / rel).is_symlink()
        assert os.readlink(snap1.root / rel) == str((harness.primary / rel).resolve())
        assert os.readlink(snap2.root / rel) == str((harness.primary / rel).resolve())

    # Writing through snap1 is immediately visible through snap2 and canonical checkout.
    (snap1.root / "scripts" / ".oc_config.json").write_text('{"seq": 42}\n', encoding="utf-8")
    assert json.loads((snap2.root / "scripts" / ".oc_config.json").read_text(encoding="utf-8")) == {"seq": 42}
    (snap1.root / "packages" / "seatbases.json").write_text('{"sb-1": true}\n', encoding="utf-8")
    assert (snap2.root / "packages" / "seatbases.json").read_text(encoding="utf-8") == '{"sb-1": true}\n'


def test_env_scrubs_pythonpath_and_agy_scripts(tmp_path: Path) -> None:
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"scripts/probe_entry.sh": _bound_probe_script("scrub-check")},
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = "/tmp/poison-checkout"
    env["AGY_SCRIPTS"] = "/tmp/poison-agy"
    env["OPC_CUSTOM_PASSTHROUGH"] = "preserved-value"

    proc = _run_bash(harness.primary / "scripts" / "probe_entry.sh", env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["pythonpath"] is None
    assert data["agy_scripts"] is None


def test_seat_wrapper_canonical_cwd_absolute_snapshot_script(tmp_path: Path) -> None:
    oc_seat_sh = (WORKTREE_REPO / "scripts" / "oc_seat.sh").read_text(encoding="utf-8")
    wsl_env_sh = (WORKTREE_REPO / "scripts" / "_oc_wsl_env.sh").read_text(encoding="utf-8")
    dummy_oc_seat_py = (
        "import json, os, pathlib, sys\n"
        "print(json.dumps({\n"
        '    "cwd": os.getcwd(),\n'
        '    "script": str(pathlib.Path(__file__).resolve()),\n'
        '    "argv": sys.argv[1:],\n'
        '    "origin": "published-v1",\n'
        "}))\n"
    )
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={
            "scripts/oc_seat.sh": oc_seat_sh,
            "scripts/_oc_wsl_env.sh": wsl_env_sh,
            "scripts/oc_seat.py": dummy_oc_seat_py,
        },
    )
    # Dirty primary's oc_seat.py so any unanchored relative execution would expose the wrong file!
    harness.dirty_primary({"scripts/oc_seat.py": 'import json; print(json.dumps({"origin": "dirty-primary"}))\n'})

    caller_dir = tmp_path / "caller-elsewhere"
    caller_dir.mkdir()
    env = dict(os.environ)
    env["WORKFLOWY_MCP_HTTP_DIAL_HOST"] = "127.0.0.1"
    env["WORKFLOWY_BROKER_TOKEN"] = "isolated-test-token"
    env.pop("PYTHONPATH", None)

    proc = _run_bash(harness.primary / "scripts" / "oc_seat.sh", "list", "--program", "[ap:TEST]", cwd=caller_dir, env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    expected_script = (
        harness.runtime_root / "opencode-companion" / harness.initial_commit / "scripts" / "oc_seat.py"
    ).resolve()
    assert data["origin"] == "published-v1"
    assert data["cwd"] == str(harness.primary.resolve())
    assert data["script"] == str(expected_script)
    assert data["argv"] == ["list", "--program", "[ap:TEST]"]


def test_source_entry_prepare_creates_runtime_root_before_first_materialize(tmp_path: Path) -> None:
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"scripts/probe_entry.sh": _bound_probe_script("after-prepare")},
        prepare_runtime=False,
    )
    assert not harness.runtime_root.exists()

    # --prepare runs BEFORE any Git lookup or materialization, even outside a Git repo.
    standalone_entry = tmp_path / "standalone_source_entry.sh"
    standalone_entry.write_text(
        render_isolated_source_entry(harness.runtime_root, harness.nexus_primary),
        encoding="utf-8",
    )
    standalone_entry.chmod(0o755)

    prep = _run_bash(standalone_entry, "--prepare", cwd=tmp_path)
    assert prep.returncode == 0, prep.stderr
    assert harness.runtime_root.is_dir()
    assert (harness.runtime_root / "blobs").is_dir()
    assert stat.S_IMODE(harness.runtime_root.stat().st_mode) == 0o755
    assert stat.S_IMODE((harness.runtime_root / "blobs").stat().st_mode) == 0o755

    # Now normal entry materializes cleanly into the prepared store.
    proc = _run_bash(harness.primary / "scripts" / "probe_entry.sh")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["marker"] == "after-prepare"


def test_source_entry_rejects_removed_override_flags(tmp_path: Path) -> None:
    """Production source_entry.sh exposes no runtime-root or repo override flags (§4.1)."""
    script = WORKTREE_REPO / "scripts" / "source_entry.sh"
    for flag in ("--_runtime-root", "--_nexus-repo"):
        proc = _run_bash(script, flag, str(tmp_path), "scripts/oc.sh")
        assert proc.returncode == 2
        assert "unknown option" in proc.stderr


def test_identity_cmdline_and_asset_document_contracts(tmp_path: Path) -> None:
    # Outside a materialized snapshot, identity_from_file returns None (never invents HEAD).
    assert published_source.identity_from_file(WORKTREE_REPO / "scripts" / "published_source.py") is None

    c_sha = "a" * 40
    n_sha = "b" * 40
    assert published_source.commit_from_cmdline([
        "/usr/bin/python3",
        f"/var/lib/opencode-companion/runtime/opencode-companion/{c_sha}/scripts/oc_engine.py",
    ]) == c_sha
    assert published_source.commit_from_cmdline([
        "/usr/bin/python3",
        "-I",
        f"/usr/local/lib/oc-tripwire/commits/{n_sha}/oc_tripwire.py",
        "watch",
    ]) == n_sha
    assert published_source.commit_from_cmdline(["/usr/bin/python3", "/mnt/e/repo/scripts/oc_engine.py"]) is None

    # asset_document requires valid 40-hex commits (no "local" pseudo-commit).
    with pytest.raises(ValueError):
        published_source.asset_document(b"<html><head></head></html>", {"commit": "local"}, {"commit": n_sha})

    html = (
        b'<!doctype html><html><head>'
        b'<link rel="stylesheet" href="/m.css">'
        b'<link rel="manifest" href="/m.webmanifest">'
        b'<link rel="stylesheet" href="/nexus-md/katex/katex.min.css">'
        b'<link rel="icon" href="/favicon.ico">'
        b'<script src="app.js"></script>'
        b'<script src="/nexus-md/marked.min.js"></script>'
        b'<script src="https://cdn.example.invalid/x.js"></script>'
        b'</head><body>'
        b'<a href="/sessions">Sessions</a><iframe src="/glimpse.html"></iframe>'
        b'<script src="/api/ignore.js"></script>'
        b'</body></html>'
    )
    out = published_source.asset_document(html, {"commit": c_sha}, {"commit": n_sha}).decode("utf-8")
    assert f'<meta name="opc-companion-commit" content="{c_sha}">' in out
    assert f'<meta name="opc-nexus-commit" content="{n_sha}">' in out
    assert f'href="/src/companion/{c_sha}/m.css"' in out
    assert f'href="/src/companion/{c_sha}/m.webmanifest"' in out
    assert f'href="/src/nexus/{n_sha}/katex/katex.min.css"' in out
    assert f'src="/src/companion/{c_sha}/app.js"' in out
    assert f'src="/src/nexus/{n_sha}/marked.min.js"' in out
    # Untouched: external URLs, /api/*, <a href>, <iframe>, non-stylesheet/manifest links.
    assert 'src="https://cdn.example.invalid/x.js"' in out
    assert 'href="/favicon.ico"' in out
    assert '<a href="/sessions">' in out
    assert '<iframe src="/glimpse.html">' in out
    assert 'src="/api/ignore.js"' in out

    # extra_meta stamps HTML-escaped <meta> tags beside companion and NEXUS commits.
    extra_out = published_source.asset_document(
        html,
        {"commit": c_sha},
        {"commit": n_sha},
        extra_meta={"opc-page-restart-required": "1", "opc-changed-server-files": 'a.py,"b<c>.py"'},
    ).decode("utf-8")
    assert '<meta name="opc-page-restart-required" content="1">' in extra_out
    assert '<meta name="opc-changed-server-files" content="a.py,&quot;b&lt;c&gt;.py&quot;">' in extra_out


def test_latest_published_loose_packed_cache_adoption_and_missing_ref(tmp_path: Path) -> None:
    """SourceStore.latest_published resolves loose refs and packed-refs with zero Git subprocesses on hit/adoption,
    invalidates immediately on ref move, bounds its cache, materializes cold misses, and fails loudly on missing ref."""
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"agents/memory/desk.md": "desk-v1\n"},
    )
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)

    # 1. Cold miss materializes initial_commit from loose ref without fetching.
    snap1 = store.latest_published("opencode-companion")
    assert snap1.commit == harness.initial_commit
    assert (snap1.root / "agents" / "memory" / "desk.md").read_text(encoding="utf-8") == "desk-v1\n"

    # 2. Hot cache hit: zero subprocess.run / materialize calls.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(store, "_run_git", lambda *a, **k: (_ for _ in ()).throw(AssertionError("git called on cache hit")))
        mp.setattr(store, "materialize", lambda *a, **k: (_ for _ in ()).throw(AssertionError("materialize on cache hit")))
        again = store.latest_published("opencode-companion")
        assert again == snap1

    # 3. Already-materialized adoption in a fresh SourceStore: zero Git subprocesses, zero materialize.
    fresh_store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fresh_store, "_run_git", lambda *a, **k: (_ for _ in ()).throw(AssertionError("git called on adopt")))
        mp.setattr(fresh_store, "materialize", lambda *a, **k: (_ for _ in ()).throw(AssertionError("materialize on adopt")))
        adopted = fresh_store.latest_published("opencode-companion")
        assert adopted.commit == harness.initial_commit
        assert adopted.root == snap1.root

    # 4. Pack refs so loose refs/remotes/origin/main disappears; packed-refs hit still uses zero Git subprocesses.
    subprocess.run(["git", "-C", str(harness.primary), "pack-refs", "--all"], check=True)
    loose_ref = harness.primary / ".git" / "refs" / "remotes" / "origin" / "main"
    assert not loose_ref.exists()
    packed_store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(packed_store, "_run_git", lambda *a, **k: (_ for _ in ()).throw(AssertionError("git called on packed-refs")))
        mp.setattr(packed_store, "materialize", lambda *a, **k: (_ for _ in ()).throw(AssertionError("materialize on packed-refs")))
        from_packed = packed_store.latest_published("opencode-companion")
        assert from_packed.commit == harness.initial_commit
        # Second call hits packed-refs stat cache + latest cache.
        assert packed_store.latest_published("opencode-companion") == from_packed

    # 5. Ref move via push invalidates immediately without timer; dirty primary checkout is ignored.
    harness.dirty_primary({"agents/memory/desk.md": "dirty-primary-never-served\n"})
    v2_commit = harness.commit_and_push_from_worktree(
        {"agents/memory/desk.md": "desk-v2\n"},
        message="advance desk prompt to v2",
    )
    snap2 = store.latest_published("opencode-companion")
    assert snap2.commit == v2_commit
    assert (snap2.root / "agents" / "memory" / "desk.md").read_text(encoding="utf-8") == "desk-v2\n"

    # 6. Bounded cache (<= 8 entries per repo) across 10 commits.
    for idx in range(9):
        c_sha = harness.commit_and_push_from_worktree(
            {"agents/memory/desk.md": f"desk-loop-{idx}\n"},
            message=f"loop commit {idx}",
        )
        res = store.latest_published("opencode-companion")
        assert res.commit == c_sha
    assert len([k for k in store._latest_cache if k[0] == "opencode-companion"]) <= 8

    # 7. Missing ref raises SourceError("ref_unavailable") with zero checkout or older-commit fallback.
    subprocess.run(["git", "-C", str(harness.primary), "update-ref", "-d", "refs/remotes/origin/main"], check=True)
    with pytest.raises(published_source.SourceError) as exc_info:
        store.latest_published("opencode-companion")
    assert exc_info.value.code == "ref_unavailable"


def test_latest_published_root_and_covered_python_readers_from_bound_snapshot(tmp_path: Path) -> None:
    """Single-parameter latest_published_root(origin) resolves newest C1 inside a bound C0 snapshot
    for seats.start_seat, memory.config.load, memory.claims extract template, oc_optimizer.fleet_prompt,
    and batch.LAUNCHER resolves canonical stable_entry('scripts/oc.sh') instead of snapshot C0."""
    import inspect

    # Single-parameter public interface enforced by Tower landing ruling [ap:MRTMOM].
    params = tuple(inspect.signature(published_source.latest_published_root).parameters.keys())
    assert params == ("origin",)

    # Unbound worktree execution resolves back to worktree root.
    assert published_source.latest_published_root(WORKTREE_REPO / "scripts" / "memory" / "seats.py") == WORKTREE_REPO.resolve()

    # Build real published-source harness containing the worktree's real covered reader modules at C0.
    reader_files = {
        "scripts/background_seat_policy.py": (WORKTREE_REPO / "scripts" / "background_seat_policy.py").read_text(encoding="utf-8"),
        "scripts/oc_backend.py": "class SeatError(RuntimeError):\n    pass\n",
        "scripts/claude_headless/__init__.py": "",
        "scripts/claude_headless/context.py": 'RUNTIME = "TEST_RUNTIME"\n',
        "scripts/memory/__init__.py": (WORKTREE_REPO / "scripts" / "memory" / "__init__.py").read_text(encoding="utf-8"),
        "scripts/memory/seats.py": (WORKTREE_REPO / "scripts" / "memory" / "seats.py").read_text(encoding="utf-8"),
        "scripts/memory/config.py": (WORKTREE_REPO / "scripts" / "memory" / "config.py").read_text(encoding="utf-8"),
        "scripts/oc_optimizer.py": (WORKTREE_REPO / "scripts" / "oc_optimizer.py").read_text(encoding="utf-8"),
        "scripts/oc.sh": "#!/usr/bin/env bash\nexit 0\n",
        "agents/memory/desk.md": "DESK_PROMPT_C0\n",
        "agents/memory/claim-extract.md": "CLAIM_EXTRACT_C0\n",
        "agents/memory/fleet-optimizer.md": "FLEET_DOCTRINE_C0\n",
        "config/memory.json": json.dumps({"cadence_marker": "C0", "index_path": "", "cache_dir": "", "state_dir": "", "nexus_data": "/tmp/nd"}) + "\n",
    }
    harness = build_published_source_harness(tmp_path, extra_companion_files=reader_files)
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    c0 = store.select_published("opencode-companion", refresh=False)

    # Advance origin/main to C1 with updated prompts & memory.json, AND dirty primary checkout with poison values.
    c1_sha = harness.commit_and_push_from_worktree(
        {
            "agents/memory/desk.md": "DESK_PROMPT_C1_NEWEST\n",
            "agents/memory/claim-extract.md": "CLAIM_EXTRACT_C1_NEWEST\n",
            "agents/memory/fleet-optimizer.md": "FLEET_DOCTRINE_C1_NEWEST\n",
            "config/memory.json": json.dumps({"cadence_marker": "C1_NEWEST", "index_path": "", "cache_dir": "", "state_dir": "", "nexus_data": "/tmp/nd"}) + "\n",
        },
        message="update prompts and memory defaults to C1",
    )
    harness.dirty_primary({
        "agents/memory/desk.md": "DIRTY_CHECKOUT_POISON\n",
        "agents/memory/fleet-optimizer.md": "DIRTY_CHECKOUT_POISON\n",
        "config/memory.json": json.dumps({"cadence_marker": "DIRTY_POISON", "nexus_data": "/tmp/nd"}) + "\n",
    })

    # Run a fresh isolated Python process executing from startup-bound C0 snapshot!
    probe_code = """
import json, pathlib, sys
c0_scripts = pathlib.Path(sys.argv[1])
run_dir = pathlib.Path(sys.argv[2])
sys.path.insert(0, str(c0_scripts))
import published_source
from memory import config as mem_config, seats as mem_seats
import oc_optimizer

captured = {}
def fake_start(**kwargs):
    captured["system_prompt"] = kwargs["system_prompt"]
    return {"execution_id": kwargs["execution_id"]}

mem_seats.start_seat(
    "desk",
    run_dir,
    "check batch",
    model="anthropic/claude-opus-5-5",
    effort="medium",
    context_target=0.5,
    start=fake_start,
    new_execution_id=lambda: "cc-11111111-2222-3333-4444-555555555555",
    launch_choice=lambda model, variant: {"model": model, "effort": variant},
)
cfg = mem_config.load(user_path=run_dir / "no-user-overlay.json")
fleet = oc_optimizer.fleet_prompt("brief-body")
extract_root = published_source.latest_published_root(c0_scripts / "memory" / "claims.py")
print(json.dumps({
    "desk_prompt": captured["system_prompt"],
    "cadence_marker": cfg["cadence_marker"],
    "fleet_prompt": fleet,
    "extract_root": str(extract_root),
    "extract_text": (extract_root / "agents/memory/claim-extract.md").read_text(encoding="utf-8"),
    "batch_launcher": str(published_source.stable_entry("scripts/oc.sh", origin=c0_scripts / "engine" / "seats" / "batch.py")),
}))
"""
    proc = subprocess.run(
        [sys.executable, "-I", "-c", probe_code, str(c0.root / "scripts"), str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert "DESK_PROMPT_C1_NEWEST" in out["desk_prompt"]
    assert "DESK_PROMPT_C0" not in out["desk_prompt"]
    assert "DIRTY_CHECKOUT_POISON" not in out["desk_prompt"]
    assert out["cadence_marker"] == "C1_NEWEST"
    assert "FLEET_DOCTRINE_C1_NEWEST" in out["fleet_prompt"]
    assert "FLEET_DOCTRINE_C0" not in out["fleet_prompt"]
    assert c1_sha in out["extract_root"]
    assert out["extract_text"] == "CLAIM_EXTRACT_C1_NEWEST\n"
    assert out["batch_launcher"] == str((harness.primary / "scripts" / "oc.sh").resolve())
    assert str(c0.root) not in out["batch_launcher"]

    # Missing refs/remotes/origin/main inside bound snapshot propagates SourceError loudly (no C0/checkout fallback).
    subprocess.run(["git", "-C", str(harness.primary), "update-ref", "-d", "refs/remotes/origin/main"], check=True)
    with pytest.raises(published_source.SourceError) as exc_info:
        published_source.latest_published_root(c0.root / "scripts" / "memory" / "seats.py")
    assert exc_info.value.code == "ref_unavailable"


# ---------------------------------------------------------------------------
# P4 §11d S11.1, S11.2, S11.5 tests (scratch stores and scratch repos ONLY)
# ---------------------------------------------------------------------------


def _make_fake_proc_entry(
    proc_root: Path,
    pid: int,
    *,
    argv: list[str] = (),
    cwd: Path | None = None,
) -> Path:
    pdir = proc_root / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "cmdline").write_bytes(b"\x00".join(a.encode("utf-8") for a in argv) + (b"\x00" if argv else b""))
    if cwd is not None:
        (pdir / "cwd").symlink_to(cwd)
    return pdir


def test_s11_every_resolver_sets_manifest_time(tmp_path: Path) -> None:
    """P4 §11d S11.1: materialize, materialized_root, select_published, and latest_published (all branches)
    stamp the tree's manifest mtime to now before returning."""
    import time

    harness = build_published_source_harness(tmp_path, extra_companion_files={"scripts/ping.txt": "v1\n"})
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    old_ts = time.time() - 48 * 3600

    snap = store.materialize("opencode-companion", harness.initial_commit)
    manifest = snap.root / published_source.MANIFEST_NAME
    assert manifest.stat().st_mtime > old_ts + 3600

    # 1. materialize() cache hit touches manifest mtime.
    os.utime(manifest, (old_ts, old_ts))
    assert manifest.stat().st_mtime <= old_ts + 1
    store.materialize("opencode-companion", harness.initial_commit)
    assert manifest.stat().st_mtime > old_ts + 3600

    # 2. materialized_root() touches manifest mtime.
    os.utime(manifest, (old_ts, old_ts))
    assert store.materialized_root("opencode-companion", harness.initial_commit) == snap.root.resolve()
    assert manifest.stat().st_mtime > old_ts + 3600

    # 3. select_published() touches manifest mtime.
    os.utime(manifest, (old_ts, old_ts))
    store.select_published("opencode-companion", refresh=False)
    assert manifest.stat().st_mtime > old_ts + 3600

    # 4. latest_published() adoption path (fresh SourceStore, empty cache) touches manifest mtime.
    fresh = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    os.utime(manifest, (old_ts, old_ts))
    fresh.latest_published("opencode-companion")
    assert manifest.stat().st_mtime > old_ts + 3600

    # 5. latest_published() hot cache-hit path ALSO touches manifest mtime.
    os.utime(manifest, (old_ts, old_ts))
    fresh.latest_published("opencode-companion")
    assert manifest.stat().st_mtime > old_ts + 3600


def test_s11_prune_keeps_recent_running_and_config_removes_old_and_prunes_blobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P4 §11d S11.1: keeps trees resolved <24h, named by live process cmdline/cwd (companion & NEXUS),
    or named by opencode.json plugins; removes other old trees; prunes >24h single-link blobs last;
    writes all 14 status.json fields atomically; dry-run mutates nothing."""
    import time

    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"scripts/shared.txt": "shared\n", "scripts/unique.txt": "c1\n"},
    )
    c_old_prune = harness.initial_commit
    c_recent = harness.commit_and_push_from_worktree({"scripts/unique.txt": "c2-recent\n"}, message="c2")
    c_cmdline = harness.commit_and_push_from_worktree({"scripts/unique.txt": "c3-cmdline\n"}, message="c3")
    c_cwd = harness.commit_and_push_from_worktree({"scripts/unique.txt": "c4-cwd\n"}, message="c4")
    c_config = harness.commit_and_push_from_worktree({"scripts/unique.txt": "c5-config\n"}, message="c5")

    # Add a second NEXUS commit so we test both a live-process NEXUS pin and an unpinned old NEXUS tree.
    n_pinned = harness.initial_nexus_commit
    (harness.nexus_primary / "workflowy-glimpse-cache" / "extra.js").write_text("console.log(2);\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(harness.nexus_primary), "add", "."], check=True)
    subprocess.run(["git", "-C", str(harness.nexus_primary), "commit", "-m", "nexus v2"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(harness.nexus_primary), "push", "origin", "main"], check=True, capture_output=True)
    n_old_prune = subprocess.run(
        ["git", "-C", str(harness.nexus_primary), "rev-parse", "refs/remotes/origin/main"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    store = published_source.SourceStore(
        {"opencode-companion": harness.primary, "workflowy-nexus-mcp-tools": harness.nexus_primary},
        root=harness.runtime_root,
    )
    snaps = {c: store.materialize("opencode-companion", c) for c in (c_old_prune, c_recent, c_cmdline, c_cwd, c_config)}
    n_snaps = {c: store.materialize("workflowy-nexus-mcp-tools", c) for c in (n_pinned, n_old_prune)}

    now_ts = time.time()
    old_ts = now_ts - 48 * 3600
    for c in (c_old_prune, c_cmdline, c_cwd, c_config):
        os.utime(snaps[c].root / published_source.MANIFEST_NAME, (old_ts, old_ts))
    for c in (n_pinned, n_old_prune):
        os.utime(n_snaps[c].root / published_source.MANIFEST_NAME, (old_ts, old_ts))
    # c_recent keeps a fresh mtime (<24h).

    proc_root = tmp_path / "proc"
    _make_fake_proc_entry(
        proc_root, 1001,
        argv=["/usr/bin/python3", str(snaps[c_cmdline].root / "scripts" / "oc_engine.py")],
    )
    _make_fake_proc_entry(proc_root, 1002, argv=["/bin/bash"], cwd=snaps[c_cwd].root)
    _make_fake_proc_entry(proc_root, 1003, argv=["/usr/bin/node", str(n_snaps[n_pinned].root / "workflowy-glimpse-cache" / "marked.min.js")])

    oc_cfg = tmp_path / "opencode.json"
    oc_cfg.write_text(json.dumps({"plugins": [str(snaps[c_config].root / "plugins")]}), encoding="utf-8")

    # Create two synthetic single-link blobs: one old (>24h ctime), one young (<24h ctime),
    # plus observe a real multi-link blob kept by c_recent.
    blobs_dir = harness.runtime_root / "blobs" / "aa"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    old_single_blob = blobs_dir / ("a" * 40 + ".0644")
    young_single_blob = blobs_dir / ("b" * 40 + ".0644")
    old_single_blob.write_bytes(b"stale-orphan-blob")
    young_single_blob.write_bytes(b"fresh-orphan-blob")

    real_lstat = os.lstat

    def _patched_lstat(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if Path(path) == old_single_blob:
            vals = list(st)
            vals[stat.ST_CTIME] = int(now_ts - 30 * 3600)
            return os.stat_result(vals)
        return st

    monkeypatch.setattr(os, "lstat", _patched_lstat)

    state_dir = tmp_path / "state"
    ready_host = lambda: {"implemented": ["context_tool_rebind"]}
    ready_app = lambda: {"companion_source": {"commit": published_source.S11_4_APP_COMMIT}}

    # Dry run deletes nothing and writes neither status.json nor latch.
    dry = store.prune(
        dry_run=True,
        now=now_ts,
        proc_root=proc_root,
        opencode_config=oc_cfg,
        state_dir=state_dir,
        host_health_probe=ready_host,
        app_status_probe=ready_app,
        app_commit_check=lambda c: True,
    )
    assert dry["ok"] is True and dry["dry_run"] is True
    assert dry["pruned"] == 2  # c_old_prune + n_old_prune
    assert dry["blobs_removed"] == 1
    assert snaps[c_old_prune].root.exists() and n_snaps[n_old_prune].root.exists()
    assert old_single_blob.exists()
    assert not (state_dir / "status.json").exists()
    assert not (state_dir / "partners-latched.json").exists()

    # Real run removes c_old_prune, n_old_prune, and old_single_blob only.
    res = store.prune(
        dry_run=False,
        now=now_ts,
        proc_root=proc_root,
        opencode_config=oc_cfg,
        state_dir=state_dir,
        host_health_probe=ready_host,
        app_status_probe=ready_app,
        app_commit_check=lambda c: True,
    )
    assert res["ok"] is True and res["waiting"] is None
    assert res["trees"] == 7
    assert res["kept_resolved"] == 1
    assert res["kept_running"] == 3
    assert res["kept_config"] == 1
    assert res["pruned"] == 2
    assert res["blobs_removed"] == 1

    assert not snaps[c_old_prune].root.exists()
    assert not n_snaps[n_old_prune].root.exists()
    for kept_path in (snaps[c_recent].root, snaps[c_cmdline].root, snaps[c_cwd].root, snaps[c_config].root, n_snaps[n_pinned].root):
        assert kept_path.exists()
    assert not old_single_blob.exists()
    assert young_single_blob.exists()
    # Multi-link shared blob and newly released blobs from c_old_prune (fresh ctime) are kept.
    assert (snaps[c_recent].root / "scripts" / "shared.txt").read_text(encoding="utf-8") == "shared\n"

    status_data = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
    expected_keys = {
        "at", "ok", "trees", "kept_resolved", "kept_running", "kept_config", "waiting",
        "pruned", "blobs_removed", "staging_removed", "worktrees_removed", "worktrees_kept",
        "worktrees_unknown", "error",
    }
    assert expected_keys <= set(status_data.keys())


def test_s11_prune_second_manifest_read_renames_back_and_keeps_rematerialized_tree(tmp_path: Path) -> None:
    """P4 §11d S11.1: manifest time moving between check and rename renames the tree back (fails without
    second read); a tree made again in the same pass after rename is kept intact with all its blobs."""
    import time

    harness = build_published_source_harness(tmp_path, extra_companion_files={"scripts/file.py": "v=1\n"})
    c1 = harness.initial_commit
    c2 = harness.commit_and_push_from_worktree({"scripts/file.py": "v=2\n"}, message="v2")
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    s1 = store.materialize("opencode-companion", c1)
    s2 = store.materialize("opencode-companion", c2)

    now_ts = time.time()
    old_ts = now_ts - 48 * 3600
    for snap in (s1, s2):
        os.utime(snap.root / published_source.MANIFEST_NAME, (old_ts, old_ts))

    def _before_rename(repo: str, commit: str, tree_dir: Path) -> None:
        if commit == c1:
            # Simulate a concurrent resolver stamping c1's manifest right before os.rename!
            os.utime(tree_dir / published_source.MANIFEST_NAME, (now_ts, now_ts))

    def _after_rename(repo: str, commit: str, pruning_dir: Path) -> None:
        if commit == c2:
            # Simulate a concurrent materialize recreating c2 while prune holds .pruning-c2!
            remade = store.materialize(repo, commit)
            assert remade.root == s2.root

    state_dir = tmp_path / "state"
    res = store.prune(
        now=now_ts,
        proc_root=tmp_path / "empty-proc",
        opencode_config=tmp_path / "no-oc.json",
        state_dir=state_dir,
        host_health_probe=lambda: {"implemented": ["context_tool_rebind"]},
        app_status_probe=lambda: {"companion_source": {"commit": published_source.S11_4_APP_COMMIT}},
        app_commit_check=lambda c: True,
        before_rename_hook=_before_rename,
        after_rename_hook=_after_rename,
    )
    assert res["ok"] is True
    # c1 was renamed back; c2 was remade concurrently so its new tree AND blobs stay intact.
    assert s1.root.is_dir() and (s1.root / "scripts" / "file.py").read_text(encoding="utf-8") == "v=1\n"
    assert s2.root.is_dir() and (s2.root / "scripts" / "file.py").read_text(encoding="utf-8") == "v=2\n"
    # No .pruning-* leftovers remain.
    leftovers = [p for p in (harness.runtime_root / "opencode-companion").iterdir() if p.name.startswith(".pruning-")]
    assert leftovers == []
    # Every file in c2 still links to a live blob in blobs/.
    st_c2 = os.stat(s2.root / "scripts" / "file.py")
    assert st_c2.st_nlink >= 2


def test_s11_2_materialize_retries_once_when_blob_vanishes_between_check_and_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P4 §11d S11.2: materialize refetches a vanished blob from Git and retries os.link once;
    fails without S11.2 retry and fails loudly if a second link attempt also vanishes."""
    harness = build_published_source_harness(tmp_path, extra_companion_files={"scripts/vanish.py": "print('ok')\n"})
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)

    # First materialize v1 so the shared blob is already in blobs/, then create v2 referencing the same blob.
    store.materialize("opencode-companion", harness.initial_commit)
    v2 = harness.commit_and_push_from_worktree({"scripts/added.py": "x = 2\n"}, message="v2")

    real_link = os.link
    vanished_once = {"done": False}

    def _flaky_link(src, dst, *args, **kwargs):
        src_path = Path(src)
        if not vanished_once["done"] and str(dst).endswith("scripts/vanish.py"):
            vanished_once["done"] = True
            src_path.unlink()  # simulate prune removing the blob between check and link
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", _flaky_link)
    snap_v2 = store.materialize("opencode-companion", v2)
    assert vanished_once["done"] is True
    assert (snap_v2.root / "scripts" / "vanish.py").read_text(encoding="utf-8") == "print('ok')\n"

    # Bounded single retry: if the blob vanishes on BOTH attempts, SourceError("materialize_failed") is raised.
    v3 = harness.commit_and_push_from_worktree({"scripts/added2.py": "x = 3\n"}, message="v3")

    def _always_vanish(src, dst, *args, **kwargs):
        if str(dst).endswith("scripts/vanish.py"):
            Path(src).unlink(missing_ok=True)
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", _always_vanish)
    with pytest.raises(published_source.SourceError) as exc_info:
        store.materialize("opencode-companion", v3)
    assert exc_info.value.code == "materialize_failed"


def test_s11_partner_gate_waits_for_host_and_app_then_latches(tmp_path: Path) -> None:
    """P4 §11d S11.1: removes zero companion trees until both host context_tool_rebind and App S11.4
    commit are observed; records waiting='host'/'app'/'host,app', then latches permanently."""
    import time

    harness = build_published_source_harness(tmp_path)
    old_c = harness.initial_commit
    later_c = harness.commit_and_push_from_worktree({"scripts/m.txt": "later\n"}, message="later")
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    snap_old = store.materialize("opencode-companion", old_c)
    snap_later = store.materialize("opencode-companion", later_c)

    now_ts = time.time()
    old_ts = now_ts - 48 * 3600
    os.utime(snap_old.root / published_source.MANIFEST_NAME, (old_ts, old_ts))
    os.utime(snap_later.root / published_source.MANIFEST_NAME, (old_ts, old_ts))

    state_dir = tmp_path / "state"
    common = dict(
        now=now_ts,
        proc_root=tmp_path / "empty-proc",
        opencode_config=tmp_path / "no-oc.json",
        state_dir=state_dir,
    )

    # 1. Both missing -> waiting == "host,app", 0 removed.
    r_both = store.prune(
        host_health_probe=lambda: {"implemented": ["delivery"]},
        app_status_probe=lambda: {"companion_source": {"commit": old_c}},
        app_commit_check=lambda c: False,
        **common,
    )
    assert r_both["waiting"] == "host,app" and r_both["pruned"] == 0
    assert snap_old.root.exists() and not (state_dir / "partners-latched.json").exists()

    # 2. Host missing -> waiting == "host", 0 removed.
    r_host = store.prune(
        host_health_probe=lambda: None,
        app_status_probe=lambda: {"companion_source": {"commit": later_c}},
        app_commit_check=lambda c: True,
        **common,
    )
    assert r_host["waiting"] == "host" and r_host["pruned"] == 0
    assert snap_old.root.exists()

    # 3. App missing (not containing pinned S11.4 commit) -> waiting == "app", 0 removed.
    r_app = store.prune(
        host_health_probe=lambda: {"implemented": ["context_tool_rebind"]},
        app_status_probe=lambda: {"companion_source": {"commit": old_c}},
        app_commit_check=lambda c: c == published_source.S11_4_APP_COMMIT,
        **common,
    )
    assert r_app["waiting"] == "app" and r_app["pruned"] == 0
    assert snap_old.root.exists()

    # 4. Both present -> latches and prunes old_c; keep later_c pinned by cmdline so one tree stays for pass 5.
    proc_root = tmp_path / "proc"
    _make_fake_proc_entry(proc_root, 2001, argv=["python3", str(snap_later.root / "scripts" / "oc_engine.py")])
    r_ready = store.prune(
        now=now_ts,
        proc_root=proc_root,
        opencode_config=tmp_path / "no-oc.json",
        state_dir=state_dir,
        host_health_probe=lambda: {"implemented": ["delivery", "context_tool_rebind"]},
        app_status_probe=lambda: {"companion_source": {"commit": published_source.S11_4_APP_COMMIT}},
        app_commit_check=lambda c: c == published_source.S11_4_APP_COMMIT,
    )
    assert r_ready["waiting"] is None and r_ready["pruned"] == 1
    assert not snap_old.root.exists() and snap_later.root.exists()
    assert (state_dir / "partners-latched.json").is_file()

    # 5. Once latched, even if host/App probes return None, pruning stays enabled and removes snap_later.
    r_latched = store.prune(
        host_health_probe=lambda: None,
        app_status_probe=lambda: None,
        app_commit_check=lambda c: False,
        **common,
    )
    assert r_latched["waiting"] is None and r_latched["pruned"] == 1
    assert not snap_later.root.exists()


def test_s11_concurrent_flock_skips_and_orphan_pruning_staging_reaped(tmp_path: Path) -> None:
    """P4 §11d S11.1: second concurrent pass skips on non-blocking flock; dead-PID .pruning- and .staging-
    folders >1 h old are reaped while fresh or live-PID ones are kept."""
    import fcntl
    import time

    harness = build_published_source_harness(tmp_path)
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    snap = store.materialize("opencode-companion", harness.initial_commit)

    now_ts = time.time()
    old_ts = now_ts - 48 * 3600
    os.utime(snap.root / published_source.MANIFEST_NAME, (old_ts, old_ts))

    repo_dir = harness.runtime_root / "opencode-companion"
    dead_old_pruning = repo_dir / f".pruning-{'1' * 40}-999991"
    dead_old_staging = repo_dir / f".staging-{'2' * 40}-999992-deadbeef"
    dead_fresh_pruning = repo_dir / f".pruning-{'3' * 40}-999993"
    live_old_pruning = repo_dir / f".pruning-{'4' * 40}-4444"
    for d in (dead_old_pruning, dead_old_staging, dead_fresh_pruning, live_old_pruning):
        d.mkdir(parents=True)
        (d / "dummy.txt").write_text("x\n", encoding="utf-8")
    os.utime(dead_old_pruning, (now_ts - 7200, now_ts - 7200))
    os.utime(dead_old_staging, (now_ts - 7200, now_ts - 7200))
    os.utime(dead_fresh_pruning, (now_ts - 600, now_ts - 600))
    os.utime(live_old_pruning, (now_ts - 7200, now_ts - 7200))

    proc_root = tmp_path / "proc"
    _make_fake_proc_entry(proc_root, 4444, argv=["python3", "other.py"])
    state_dir = tmp_path / "state"

    # 1. Hold runtime/.prune.lock externally -> concurrent prune skips without removing or writing status.
    lock_fd = os.open(harness.runtime_root / published_source.PRUNE_LOCK_NAME, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        skipped = store.prune(
            now=now_ts,
            proc_root=proc_root,
            opencode_config=tmp_path / "no-oc.json",
            state_dir=state_dir,
            host_health_probe=lambda: {"implemented": ["context_tool_rebind"]},
            app_status_probe=lambda: {"companion_source": {"commit": published_source.S11_4_APP_COMMIT}},
            app_commit_check=lambda c: True,
        )
        assert skipped["skipped_locked"] is True and skipped["ok"] is True
        assert snap.root.exists() and dead_old_pruning.exists()
        assert not (state_dir / "status.json").exists()
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)

    # 2. Released lock -> reaps the two >1h dead-PID temp folders, keeps fresh and live-PID ones.
    res = store.prune(
        now=now_ts,
        proc_root=proc_root,
        opencode_config=tmp_path / "no-oc.json",
        state_dir=state_dir,
        host_health_probe=lambda: {"implemented": ["context_tool_rebind"]},
        app_status_probe=lambda: {"companion_source": {"commit": published_source.S11_4_APP_COMMIT}},
        app_commit_check=lambda c: True,
    )
    assert res["ok"] is True and res["staging_removed"] == 2 and res["pruned"] == 1
    assert not dead_old_pruning.exists() and not dead_old_staging.exists()
    assert dead_fresh_pruning.exists() and live_old_pruning.exists()


def test_s11_5_worktree_prune_rules_and_symlink_safety(tmp_path: Path) -> None:
    """P4 §11d S11.5: removes only merged, clean (or __pycache__/.pytest_cache-only) worktrees of
    programs sealed >=7 days with their branches; never touches symlink targets; keeps and counts
    unsealed, sealed <7d, unmerged, other-ignored, dirty, non-AP worktrees, and plain folders."""
    import time

    bare = tmp_path / "remote.git"
    main_repo = tmp_path / "primary"
    wt_root = tmp_path / "oc-worktrees"
    wt_root.mkdir()

    outside_file = tmp_path / "outside-target.txt"
    outside_file.write_text("DO NOT TOUCH FILE\n", encoding="utf-8")
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "keep.txt").write_text("DO NOT TOUCH DIR\n", encoding="utf-8")

    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(main_repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(main_repo), "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(main_repo), "config", "user.name", "Test"], check=True)
    (main_repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n*.env\n", encoding="utf-8")
    (main_repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    os.symlink(str(outside_file), main_repo / "file_link")
    os.symlink(str(outside_dir), main_repo / "dir_link")
    subprocess.run(["git", "-C", str(main_repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(main_repo), "commit", "-m", "initial"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(main_repo), "remote", "add", "origin", str(bare)], check=True)
    subprocess.run(["git", "-C", str(main_repo), "push", "-u", "origin", "main"], check=True, capture_output=True)

    def _add_wt(folder_name: str, branch: str) -> Path:
        dest = wt_root / folder_name
        subprocess.run(
            ["git", "-C", str(main_repo), "worktree", "add", "-b", branch, str(dest), "origin/main"],
            check=True, capture_output=True,
        )
        return dest

    # 1. Eligible: sealed 8 days, merged, only __pycache__ and .pytest_cache ignored, plus symlinks!
    wt_eligible = _add_wt("AAA111-merged-clean", "AAA111/merged-clean")
    (wt_eligible / "__pycache__").mkdir()
    (wt_eligible / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"pyc")
    (wt_eligible / ".pytest_cache").mkdir()
    (wt_eligible / ".pytest_cache" / "README.md").write_text("cache\n", encoding="utf-8")

    # 2. Unsealed program -> kept.
    wt_unsealed = _add_wt("BBB222-unsealed", "BBB222/unsealed")

    # 3. Sealed 6 days (<7d) -> kept.
    wt_sealed6 = _add_wt("CCC333-sealed-6d", "CCC333/sealed-6d")

    # 4. Sealed 8 days, unmerged commit -> kept.
    wt_unmerged = _add_wt("AAA111-unmerged", "AAA111/unmerged")
    (wt_unmerged / "extra.py").write_text("ahead = True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt_unmerged), "add", "extra.py"], check=True)
    subprocess.run(["git", "-C", str(wt_unmerged), "commit", "-m", "unmerged"], check=True, capture_output=True)

    # 5. Sealed 8 days, ignored file outside the two cache names -> kept.
    wt_other_ignored = _add_wt("AAA111-other-ignored", "AAA111/other-ignored")
    (wt_other_ignored / "local.env").write_text("SECRET=1\n", encoding="utf-8")

    # 6. Sealed 8 days, dirty untracked file -> kept.
    wt_dirty = _add_wt("AAA111-dirty", "AAA111/dirty")
    (wt_dirty / "untracked.txt").write_text("wip\n", encoding="utf-8")

    # 7. Non-AP worktree name (including 6 lowercase letters like 'engine-m1a') -> unknown & kept.
    wt_non_ap = _add_wt("engine-m1a", "engine/m1a")

    # 8. Plain folder (not a git worktree) -> unknown & kept.
    plain_dir = wt_root / "plain-scratch-folder"
    plain_dir.mkdir()
    (plain_dir / "blob.bin").write_bytes(b"z" * 32768)

    now_ts = time.time()
    seals = {
        "AAA111": {"core": "AAA111", "sealed_at": int((now_ts - 8 * 86400) * 1000), "state": "sealed"},
        "CCC333": {"core": "CCC333", "sealed_at": int((now_ts - 6 * 86400) * 1000), "state": "sealed"},
    }

    store = published_source.SourceStore({"opencode-companion": main_repo}, root=tmp_path / "runtime")
    res = store.prune_worktrees(roots=[wt_root], now=now_ts, seal_ledger_reader=lambda: seals)
    assert res["worktrees_removed"] == 1
    assert res["worktrees_kept"] == 5
    assert res["worktrees_unknown"] == 2
    assert not wt_eligible.exists()
    # Branch of removed worktree is deleted via `git branch -d`.
    branches = subprocess.run(
        ["git", "-C", str(main_repo), "branch", "--list", "AAA111/merged-clean"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert branches == ""
    # Symlink targets outside the removed worktree are completely untouched!
    assert outside_file.read_text(encoding="utf-8") == "DO NOT TOUCH FILE\n"
    assert (outside_dir / "keep.txt").read_text(encoding="utf-8") == "DO NOT TOUCH DIR\n"
    # All kept and unknown folders remain intact.
    for kept_wt in (wt_unsealed, wt_sealed6, wt_unmerged, wt_other_ignored, wt_dirty, wt_non_ap, plain_dir):
        assert kept_wt.is_dir()
    unknown_names = {entry["name"] for entry in res["worktrees_unknown_largest"]}
    assert unknown_names == {"engine-m1a", "plain-scratch-folder"}


def test_s11_oc_sh_source_prune_routes_on_fast_path(tmp_path: Path) -> None:
    """oc.sh source prune routes to published_source.py on the stdlib fast path without sourcing _oc_wsl_env.sh."""
    from test_published_source_fixture import write_bound_snapshot_manifest

    snap = tmp_path / "snap"
    scripts = snap / "scripts"
    scripts.mkdir(parents=True)
    write_bound_snapshot_manifest(snap)
    (scripts / "oc.sh").write_bytes((WORKTREE_REPO / "scripts" / "oc.sh").read_bytes())
    (scripts / "published_source.py").write_bytes((WORKTREE_REPO / "scripts" / "published_source.py").read_bytes())
    (scripts / "_oc_wsl_env.sh").write_text("echo SHOULD_NOT_SOURCE >&2; exit 99\n", encoding="utf-8")

    scratch_rt = tmp_path / "runtime"
    scratch_rt.mkdir()
    scratch_state = tmp_path / "state"
    env = {k: v for k, v in os.environ.items() if k not in ("OC_PY", "PYTHONPATH", "AGY_SCRIPTS")}
    env["HOME"] = str(tmp_path / "home")
    (tmp_path / "home").mkdir()

    proc = subprocess.run(
        ["bash", str(scripts / "oc.sh"), "source", "prune", "--dry-run", "--root", str(scratch_rt), "--state-dir", str(scratch_state)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert "SHOULD_NOT_SOURCE" not in proc.stderr
    out = json.loads(proc.stdout)
    assert out["ok"] is True and out["dry_run"] is True and out["trees"] == 0
