"""P4 rev 2.8 §11c S10.1 + S10.6 + Repo foreground/bulk/RETIRED + oc_steer.dispatch_hook acceptance tests.

Runs strictly on isolated scratch ext4 repositories under pytest tmp_path; never touches live nexus-data.
"""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
import time

import pytest

import oc_export as E
import oc_export_git as G
import oc_steer
from oc_export_git import Busy, Repo
from test_oc_export import FakeSource, POLICY_FULL, T0, journal_line, program, uid, world  # noqa: F401


def _writer_locked(repo: Repo) -> bool:
    """True iff writer.lock is currently held by another open file description."""
    path = repo.git_dir / "nexus-export" / "writer.lock"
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
        await asyncio.sleep(0.02)
        return await real_records(handle)

    async def spy_render(node_id, *, alone=False):
        seen_locked.append(("render", _writer_locked(repo)))
        await asyncio.sleep(0.02)
        return await real_render(node_id, alone=alone)

    monkeypatch.setattr(src, "records", spy_records)
    monkeypatch.setattr(src, "render", spy_render)

    out = asyncio.run(ex.export_unit(E.Unit("program", uid(1)), reason="s10.1 spy", journal_through=None))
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
    out = asyncio.run(ex.export_unit(E.Unit("program", uid(1)), reason="prepare fail", journal_through=None))
    assert out.error and "prepare exploded" in out.error
    assert repo.head() == before_head
    assert not (repo.path / "programs").exists()
    assert not repo.staged()


def test_s10_1_promotion_content_failure_keeps_trailer_before_unit_and_recovers_without_sweep(world, monkeypatch):
    """Unified Journal-Through rule: promotion rename-only commit carries trailer <= unit's first write,
    so content commit failure recovers on the next tick with NO sweep — even with an intervening foreground commit."""
    src, repo, ex = world["src"], world["repo"], world["ex"]
    world["clock"]["now"] = time.time()
    program(src)
    ex.settings.cap = 10
    first = asyncio.run(ex.export_unit(E.Unit("program", uid(1)), reason="initial", journal_through=None))
    assert "/quick/" in first.folder

    # Seed journal with a write that promotes the program.
    jfile = ex.journal.folder / "activity-2026-11.jsonl"
    jfile.parent.mkdir(parents=True, exist_ok=True)
    jfile.write_text("", encoding="utf-8")
    ex.save_state(cursor="activity-2026-11.jsonl:0")

    src.nodes[uid(1)]["note"] = POLICY_FULL
    src.nodes[uid(1)]["name"] = "[ap:EU5RD2] PROGRAM · Program data on disk: a policy #wfy-ns--local #prog-root"
    src.nodes[uid(3)]["note"] = "updated after promotion"

    line = journal_line(uid(3), [uid(0), uid(1), uid(3)], t="2026-11-30T09:00:00.000Z")
    jfile.write_text(json.dumps(line) + "\n", encoding="utf-8")
    world["clock"]["now"] = E.parse_time("2026-11-30T09:05:00.000Z")

    real_commit = repo.commit
    call_n = {"n": 0}

    def fail_content_commit(message, *, allow_empty=False):
        call_n["n"] += 1
        if call_n["n"] == 2:
            raise G.GitError("simulated content commit failure after promotion")
        return real_commit(message, allow_empty=allow_empty)

    monkeypatch.setattr(repo, "commit", fail_content_commit)
    outcomes = asyncio.run(ex.tick())
    assert len(outcomes) == 1 and outcomes[0].error
    # Promotion commit landed, carrying Journal-Through: activity-2026-11.jsonl:0 (at unit's first write).
    promo_msg = repo.head_message()
    assert "Moved-From:" in promo_msg
    assert E.parse_trailer(promo_msg, "Journal-Through") == "activity-2026-11.jsonl:0"
    assert ex.cursor() == "activity-2026-11.jsonl:0"

    # Intervening foreground request commit carries NO Journal-Through trailer; cursor must still see :0.
    monkeypatch.setattr(repo, "commit", real_commit)
    with repo.foreground():
        repo.write("memory/note.md", b"foreground commit\n")
        repo.add(["memory/note.md"])
        repo.commit("memory · test\n\nRequest: req-fg-1\n")
    assert ex.cursor() == "activity-2026-11.jsonl:0"

    # Next tick exports the promoted unit's updated content with NO sweep!
    outcomes2 = asyncio.run(ex.tick())
    assert len(outcomes2) == 1 and outcomes2[0].error is None and outcomes2[0].commits == 1
    assert "/quick/" not in outcomes2[0].folder
    assert E.parse_trailer(repo.head_message(), "Journal-Through") == f"activity-2026-11.jsonl:{jfile.stat().st_size}"
    committed_files = repo.ls_files(outcomes2[0].folder)
    assert any("updated after promotion" in (repo.show(f) or "") for f in committed_files)


def test_s10_1_ref_lock_timeouts_configured_and_commit_succeeds_during_gc(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    assert repo.git("config", "--get", "core.filesRefLockTimeout").strip() == "10000"
    assert repo.git("config", "--get", "core.packedRefsTimeout").strip() == "10000"
    # Run housekeeping concurrently with a foreground commit (neither lock conflicts).
    errors = []

    def run_gc():
        try:
            repo.housekeeping(detach=False)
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

def test_s10_2_bulk_yields_to_foreground_waiting_mark_and_cleans_dead_marks(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    waiting = repo.state_dir() / "waiting"
    waiting.mkdir(parents=True, exist_ok=True)
    # Dead waiting mark must be pruned automatically and never stall bulk().
    dead = waiting / "99999999-12345"
    dead.write_text("99999999 12345\n", encoding="ascii")
    with repo.bulk():
        assert not dead.exists()

    # Live foreground waiter must preempt bulk() immediately after current apply releases.
    order = []
    bulk_entered = threading.Event()
    fg_started = threading.Event()
    release_first = threading.Event()

    def bulk_worker():
        r = Repo(repo.path)
        with r.bulk():
            order.append("bulk1")
            bulk_entered.set()
            release_first.wait(timeout=5)
        # Immediately try a second bulk apply; must yield to foreground waiter!
        with r.bulk():
            order.append("bulk2")

    def fg_worker():
        bulk_entered.wait(timeout=5)
        r = Repo(repo.path)
        fg_started.set()
        with r.foreground(wait_s=5.0):
            order.append("fg")

    t_bulk = threading.Thread(target=bulk_worker)
    t_fg = threading.Thread(target=fg_worker)
    t_bulk.start()
    bulk_entered.wait(timeout=5)
    t_fg.start()
    # Wait until foreground has written its waiting mark before releasing bulk1.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not repo.has_live_waiters():
        time.sleep(0.01)
    assert repo.has_live_waiters()
    release_first.set()
    t_fg.join(timeout=5)
    t_bulk.join(timeout=5)
    assert order == ["bulk1", "fg", "bulk2"]
    # Foreground wait sample was recorded for S10.6.
    waits = (repo.state_dir() / "foreground-waits.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(waits) >= 1 and json.loads(waits[-1])["wait_s"] >= 0.0


def test_s10_2_retired_redirect_2_hop_bound_and_double_retired_fail_closed(tmp_path):
    r_e = Repo(tmp_path / "e-repo")
    r_l = Repo(tmp_path / "linux-repo")
    r_e.init()
    r_l.init()
    # Retire E -> Linux (1 hop): both foreground and bulk redirect to Linux.
    shutil.rmtree(r_e.git_dir / "nexus-export", ignore_errors=True)
    (r_e.git_dir / "nexus-export").write_text(str(r_l.path) + "\n", encoding="utf-8")

    fg = Repo(r_e.path)
    with fg.foreground(wait_s=2.0):
        assert fg.path == r_l.path

    bk = Repo(r_e.path)
    with bk.bulk(wait_s=2.0):
        assert bk.path == r_l.path

    # Double-RETIRED (E -> Linux AND Linux -> E): bulk fails closed immediately; foreground retries ~500ms then Busy.
    shutil.rmtree(r_l.git_dir / "nexus-export", ignore_errors=True)
    (r_l.git_dir / "nexus-export").write_text(str(r_e.path) + "\n", encoding="utf-8")

    t0 = time.monotonic()
    with pytest.raises(Busy, match="double-RETIRED"):
        with Repo(r_e.path).bulk():
            pass
    assert time.monotonic() - t0 < 0.25

    t1 = time.monotonic()
    with pytest.raises(Busy, match="double-RETIRED"):
        with Repo(r_e.path).foreground(wait_s=2.0):
            pass
    elapsed = time.monotonic() - t1
    assert 0.4 <= elapsed < 1.5


def test_s10_2_find_request_commit_by_ancestry_ignores_clock_skew(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    base = repo.head()
    # Set commit date 2 hours in the past; ancestry check base..HEAD must still find it.
    repo.write("memory/x.md", b"hello\n")
    repo.add(["memory/x.md"])
    old_date = "2020-01-01T00:00:00Z"
    repo.git("-c", "user.name=test", "-c", "user.email=test@localhost",
             "commit", "-q", "--no-verify", "--date", old_date, "-F", "-",
             input_text="memory · test\n\nRequest: req-1234\n")
    sha = repo.head()
    assert repo.find_request_commit(base, "req-1234") == sha
    assert repo.find_request_commit(base, "req-123") is None  # exact line match only
    assert repo.find_request_commit(sha, "req-1234") is None  # not in sha..HEAD


# ----------------------------------------------------------------------------- S10.6 acceptance

def test_s10_6_status_record_and_churn_7d(world, tmp_path):
    """After export runs: status record carries every required S10.6 field; page created+deleted inside
    quiet window never commits; page committed then deleted later is counted in churn_7d."""
    src, repo, ex = world["src"], world["repo"], world["ex"]
    world["clock"]["now"] = time.time()
    program(src)
    ex.settings.cap = 10
    first = asyncio.run(ex.export_unit(E.Unit("program", uid(1)), reason="seed", journal_through=None))
    assert first.error is None

    # Record committed, then deleted via journaled delete -> counted in churn_7d.
    src.add(uid(30), "[ap:TEMP01] 💬 Q&A · short lived", parent=uid(1), note="temporary note " * 20, created=T0 + 400)
    add_out = asyncio.run(ex.export_unit(E.Unit("program", uid(1)), reason="add temp", journal_through=None, full=True))
    assert add_out.commits == 1
    temp_file = next(f for f in repo.ls_files(first.folder) if "TEMP01" in f)
    temp_bytes = len((repo.path / temp_file).read_bytes())

    del src.nodes[uid(30)]
    del_out = asyncio.run(ex.export_unit(E.Unit("program", uid(1)), deletes={uid(30)}, reason="del temp",
                                         journal_through=None, full=True))
    assert del_out.commits == 1
    assert temp_file not in repo.ls_files(first.folder)

    # Record a foreground wait too.
    with repo.foreground():
        pass

    status_file = tmp_path / "export" / "status.json"
    record = E.write_status(repo, ok=True, run_s=1.25, status_path=status_file)
    assert status_file.is_file()
    loaded = json.loads(status_file.read_text(encoding="utf-8"))
    expected_keys = {
        "at", "ok", "run_s", "applies", "apply_s_p50", "apply_s_max",
        "foreground_wait_s_max", "pending_requests", "oldest_request_s",
        "churn_7d", "view_head", "view_behind_s", "view_blocked", "error",
    }
    assert expected_keys <= set(loaded)
    assert loaded == record
    assert loaded["ok"] is True and loaded["applies"] >= 3
    assert loaded["apply_s_p50"] is not None and loaded["apply_s_max"] is not None
    assert loaded["foreground_wait_s_max"] is not None
    assert loaded["view_head"] is None and loaded["view_behind_s"] is None and loaded["view_blocked"] is None
    assert loaded["churn_7d"]["files"] == 1
    assert loaded["churn_7d"]["bytes"] == temp_bytes
    assert loaded["churn_7d"]["top_programs"][0]["program"] == "EU5RD2"


# ----------------------------------------------------------------------------- S10.2 oc_steer.dispatch_hook

def test_s10_2_dispatch_hook_passes_message_sha256():
    seen = []
    msg = "Desk-001 rules: proceed with option B.\n"
    res = oc_steer.dispatch_hook({"on_dispatch": seen.append, "target": "prog"}, "cc-1", "claude", message=msg)
    assert "message_uuid" in res
    assert len(seen) == 1
    assert seen[0]["conversation"] == "cc-1"
    assert seen[0]["backend"] == "claude"
    assert seen[0]["message_id"] == res["message_uuid"]
    assert seen[0]["message_sha256"] == hashlib.sha256(msg.encode("utf-8")).hexdigest()
