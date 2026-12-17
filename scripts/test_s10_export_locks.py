"""P4 rev 2.8 §11c S10.1 + S10.6 + Destination 2 direct OS flock Repo foreground/bulk/RETIRED + oc_steer.dispatch_hook.

Runs strictly on isolated scratch ext4 repositories under pytest tmp_path; never touches live nexus-data.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
import shutil
import threading
import time

import pytest

import oc_export as E
import oc_export_git as G
from oc_export_git import Busy, Repo
from test_oc_export import FakeSource, T0, program, uid, world  # noqa: F401


def _writer_locked(repo: Repo) -> bool:
    """True iff writer.lock is currently held by another open file description."""
    path = repo.writer_lock_path
    if not path.exists():
        return False
    with open(path, "a") as probe:
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(probe, fcntl.LOCK_UN)
        return False


# ----------------------------------------------------------------------------- S10.1 acceptance

def test_s10_1_no_source_call_while_writer_lock_held(world, monkeypatch):
    """Spy on Source.records and Source.render: writer.lock is NEVER held during any daemon read/render."""
    src, repo, ex = world["src"], world["repo"], world["ex"]
    world["clock"]["now"] = time.time()
    program(src)
    ex.settings.cap = 10
    seen_locked = []
    real_records, real_render = src.records, src.render

    async def spy_records(handle):
        seen_locked.append(("records", _writer_locked(repo)))
        return await real_records(handle)

    async def spy_render(node_id, *, alone=False):
        seen_locked.append(("render", _writer_locked(repo)))
        return await real_render(node_id, alone=alone)

    monkeypatch.setattr(src, "records", spy_records)
    monkeypatch.setattr(src, "render", spy_render)

    out = asyncio.run(ex.export_unit(E.Unit("program", uid(1), "EU5RD2"), reason="s10.1 spy"))
    assert out.error is None and out.commits == 1
    assert seen_locked and all(locked is False for _, locked in seen_locked)
    assert not _writer_locked(repo)


def test_s10_1_failed_prepare_writes_nothing_to_working_tree(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    world["clock"]["now"] = time.time()
    program(src)
    ex.settings.cap = 10
    before_head = repo.head()

    async def boom(node_id, *, alone=False):
        raise RuntimeError("prepare exploded")

    monkeypatch.setattr(src, "render", boom)
    out = asyncio.run(ex.export_unit(E.Unit("program", uid(1), "EU5RD2"), reason="prepare fail"))
    assert out.error and "prepare exploded" in out.error
    assert repo.head() == before_head
    assert not (repo.path / "programs").exists()
    assert not repo.staged()


def test_s10_1_ref_lock_timeouts_configured_and_commit_succeeds_during_gc(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    assert repo.git("config", "--get", "core.filesRefLockTimeout").strip() == "10000"
    assert repo.git("config", "--get", "core.packedRefsTimeout").strip() == "10000"
    errors = []

    def run_gc():
        try:
            repo.housekeeping()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t = threading.Thread(target=run_gc)
    t.start()
    with repo.foreground():
        repo.write("memory/during-gc.md", b"ok during gc\n")
        repo.add(["memory/during-gc.md"])
        sha = repo.commit("memory · during gc\n\nRequest: req-gc-1\n")
    t.join(timeout=30)
    assert not errors
    assert sha and repo.show("memory/during-gc.md") == "ok during gc\n"


# ----------------------------------------------------------------------------- S10.2 Repo foreground/bulk/RETIRED

def test_s10_2_bulk_drops_lock_and_raises_busy_immediately_for_live_waiters_and_prunes_dead_marks(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    waiting = repo.state_dir() / "waiting"
    waiting.mkdir(parents=True, exist_ok=True)
    # Dead waiting marks (both legacy bootless and current boot-suffixed) are pruned via I-9 and never stall bulk().
    dead_legacy = waiting / "99999999-12345"
    dead_legacy.write_text("99999999 12345\n", encoding="ascii")
    boot = G.proc_boot_id() or "boot-test"
    dead_booted = waiting / f"99999998-12345~{boot}"
    dead_booted.write_text(f"99999998 12345 {boot}\n", encoding="ascii")
    with repo.bulk():
        assert not dead_legacy.exists()
        assert not dead_booted.exists()

    # Live foreground waiting mark causes bulk() to drop writer.lock and raise Busy immediately (zero sleep-poll).
    pid = os.getpid()
    start = G.proc_start_time(pid)
    assert start is not None and boot is not None
    live_mark = waiting / f"{pid}-{start}~{boot}"
    live_mark.write_text(f"{pid} {start} {boot}\n", encoding="ascii")
    t0 = time.monotonic()
    with pytest.raises(Busy, match="foreground waiters"):
        with Repo(repo.path).bulk():
            pass
    assert time.monotonic() - t0 < 0.2
    assert not _writer_locked(repo)
    live_mark.unlink()

    # Foreground acquires directly via OS flock and records foreground-waits sample.
    with Repo(repo.path).foreground():
        pass
    waits = (repo.state_dir() / "foreground-waits.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(waits) >= 1 and json.loads(waits[-1])["wait_s"] >= 0.0


def test_s10_2_retired_redirect_2_hop_bound_and_double_retired_fails_closed_immediately(tmp_path):
    r_e = Repo(tmp_path / "e-repo")
    r_l = Repo(tmp_path / "linux-repo")
    r_e.init()
    r_l.init()
    shutil.rmtree(r_e.git_dir / "nexus-export", ignore_errors=True)
    (r_e.git_dir / "nexus-export").write_text(str(r_l.path) + "\n", encoding="utf-8")

    fg = Repo(r_e.path)
    with fg.foreground():
        assert fg.path == r_l.path

    bk = Repo(r_e.path)
    with bk.bulk():
        assert bk.path == r_l.path

    # Double-RETIRED (E -> Linux AND Linux -> E): BOTH bulk() and foreground() fail closed with Busy immediately.
    shutil.rmtree(r_l.git_dir / "nexus-export", ignore_errors=True)
    (r_l.git_dir / "nexus-export").write_text(str(r_e.path) + "\n", encoding="utf-8")

    t0 = time.monotonic()
    with pytest.raises(Busy, match="double-RETIRED"):
        with Repo(r_e.path).bulk():
            pass
    assert time.monotonic() - t0 < 0.2

    t1 = time.monotonic()
    with pytest.raises(Busy, match="double-RETIRED"):
        with Repo(r_e.path).foreground():
            pass
    assert time.monotonic() - t1 < 0.2


def test_s10_2_find_request_commit_by_ancestry_ignores_clock_skew(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    base = repo.head()
    repo.write("memory/x.md", b"hello\n")
    repo.add(["memory/x.md"])
    old_date = "2020-01-01T00:00:00Z"
    repo.git("-c", "user.name=test", "-c", "user.email=test@localhost",
             "commit", "-q", "--no-verify", "--date", old_date, "-F", "-",
             input_text="memory · test\n\nRequest: req-1234\n")
    sha = repo.head()
    assert repo.find_request_commit(base, "req-1234") == sha
    assert repo.find_request_commit(base, "req-123") is None
    assert repo.find_request_commit(sha, "req-1234") is None


# ----------------------------------------------------------------------------- S10.6 acceptance

def test_s10_6_status_record_and_churn_7d(world, tmp_path):
    """Status record carries S10.6 + Destination 2 run-outcome fields; absent unfrozen record deletion counted in churn_7d."""
    src, repo, ex = world["src"], world["repo"], world["ex"]
    world["clock"]["now"] = time.time()
    program(src)
    ex.settings.cap = 10
    first = asyncio.run(ex.export_unit(E.Unit("program", uid(1), "EU5RD2"), reason="seed"))
    assert first.error is None

    src.add(uid(30), "[ap:TEMP01] 💬 Q&A · short lived", parent=uid(1), note="temporary note " * 20, created=T0 + 400)
    add_out = asyncio.run(ex.export_unit(E.Unit("program", uid(1), "EU5RD2"), reason="add temp"))
    assert add_out.commits == 1
    temp_file = next(f for f in repo.ls_files(first.folder) if "TEMP01" in f)
    temp_bytes = len((repo.path / temp_file).read_bytes())

    del src.nodes[uid(30)]
    del_out = asyncio.run(ex.export_unit(E.Unit("program", uid(1), "EU5RD2"), reason="del temp"))
    assert del_out.commits == 1
    assert temp_file not in repo.ls_files(first.folder)

    with repo.foreground():
        pass

    status_file = tmp_path / "export" / "status.json"
    record = E.write_status(repo, ok=True, run_s=1.25, status_path=status_file)
    assert status_file.is_file()
    loaded = json.loads(status_file.read_text(encoding="utf-8"))
    expected_keys = {
        "at", "last_run_at", "last_ok_at", "outcome", "ok", "run_s", "applies", "apply_s_p50", "apply_s_max",
        "foreground_wait_s_max", "pending_requests", "oldest_request_s",
        "churn_7d", "view_head", "view_behind_s", "view_blocked", "error",
    }
    assert expected_keys <= set(loaded)
    assert loaded == record
    assert loaded["ok"] is True and loaded["outcome"] == "ok" and loaded["last_ok_at"] == loaded["last_run_at"]
    assert loaded["applies"] >= 3
    assert loaded["apply_s_p50"] is not None and loaded["apply_s_max"] is not None
    assert loaded["foreground_wait_s_max"] is not None
    assert loaded["view_head"] is None and loaded["view_behind_s"] is None and loaded["view_blocked"] is None
    assert loaded["churn_7d"]["files"] == 1
    assert loaded["churn_7d"]["bytes"] == temp_bytes
    assert loaded["churn_7d"]["top_programs"][0]["program"] == "EU5RD2"
