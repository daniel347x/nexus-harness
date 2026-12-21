"""Contract tests for oc_allocator_queue (C2 / U6-P3): I-3 fenced CLI verbs, Room mirrors, and show output."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from engine.alloc import Allocator, ConflictError
from engine.purge import schema as purge_schema
from engine.state import schema as state_schema
from engine.store import Store
import oc_allocator_queue as queue

P = "[ap:MDQ6N8]"
SECOND = "[ap:ZN65YR]"
THIRD = "[ap:6MU3WV]"


class Mirror:
    """In-memory Workflowy double capturing only mirror note edits."""

    def __init__(self, *, fail: Exception | None = None):
        self.fail = fail
        self.notes: list[tuple[str, str]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def edit_note(self, handle, *, note):
        if self.fail is not None:
            raise self.fail
        self.notes.append((handle, note))
        return {"success": True}


def finish(value):
    return asyncio.run(value)


def _seed_store(store: Store) -> None:
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.session / Room.program projects purge_state from purges.
    purge_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        for pid in (P, SECOND, THIRD, "[ap:NEWONE]"):
            tx.execute(
                "INSERT OR IGNORE INTO programs (id, kind, title, lifecycle, excluded_families) "
                "VALUES (?, 'full', ?, 'open', '[]')",
                (pid, f"Program {pid}"),
            )
        for sid, prog, role, seat, holds_seat in (
            ("ses_primary", None, "manager", "role:primary", 1),
            ("ses_alloc", None, "allocator", "role:allocator", 1),
            ("ses_cond_p", P, "conductor", f"program:{P}", 1),
            ("ses_retired", P, "conductor", f"program:{P}", 0),
        ):
            tx.execute(
                "INSERT OR IGNORE INTO sessions "
                "(id, engine, program, role, seat, holds_seat, covered_seq, close_on_done, live_state) "
                "VALUES (?, 'opencode', ?, ?, ?, ?, 0, 0, 'running')",
                (sid, prog, role, seat, holds_seat),
            )


def rows(table="alloc_queue", where="", args=()):
    store = Store.open()
    try:
        return [dict(row) for row in store.read(f"SELECT * FROM {table} {where}", args)]
    finally:
        store.close()


def seed(*programs, **overrides):
    store = Store.open()
    try:
        _seed_store(store)
        alloc = Allocator(store)
        for idx, program in enumerate(programs):
            row = {
                "queue_key": program,
                "program": program,
                "words": f"words {program}",
                "class": "important",
                "care": "flexible",
                "sort_order": idx,
                **overrides,
            }
            alloc.create_queue_entry(row=row, caller="ses_primary", env={})
    finally:
        store.close()


def run(*argv):
    return queue.main(["--page", "[ap:SCRTCH]", *argv])


@pytest.fixture
def mirror(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_primary")
    store = Store.open(create=True)
    try:
        _seed_store(store)
    finally:
        store.close()
    fake = Mirror()
    monkeypatch.setattr(queue, "WorkflowyHTTP", lambda: fake)
    return fake


def test_a_queue_edit_commits_sqlite_and_then_publishes_the_mirror(mirror, capsys):
    seed(P)
    assert run("set", P, "--class", "critical", "--care", "strict", "--note", "ship it") == 0
    saved = rows("alloc_queue", "WHERE program=?", (P,))[0]
    assert (saved["class"], saved["care"], saved["note"], saved["updated_by"]) == (
        "critical",
        "strict",
        "ship it",
        "ses_primary",
    )
    assert mirror.notes and mirror.notes[0][0] == "[ap:SCRTCH]"
    assert "critical" in mirror.notes[0][1]


def test_a_mirror_failure_keeps_the_committed_row_and_warns(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_primary")
    store = Store.open(create=True)
    try:
        _seed_store(store)
    finally:
        store.close()
    seed(P)
    monkeypatch.setattr(queue, "WorkflowyHTTP", lambda: Mirror(fail=RuntimeError("mirror down")))
    assert run("set", P, "--note", "kept") == 0
    assert rows("alloc_queue", "WHERE program=?", (P,))[0]["note"] == "kept"
    err = capsys.readouterr().err
    assert "not mirrored" in err and "mirror down" in err


def test_a_stale_version_writes_nothing():
    store = Store.memory()
    try:
        _seed_store(store)
        alloc = Allocator(store)
        alloc.create_queue_entry(
            row={"queue_key": P, "program": P, "class": "important", "care": "strict"},
            caller="ses_primary",
            env={},
        )
        with pytest.raises(ConflictError):
            alloc.set_queue_entry(
                queue_key=P,
                row={"class": "critical"},
                expected_version=99,
                caller="ses_primary",
                env={},
            )
        assert store.read("SELECT class FROM alloc_queue WHERE queue_key=?", (P,))[0]["class"] == "important"
    finally:
        store.close()


def test_add_move_remove_and_show(mirror, capsys):
    seed(P, SECOND)
    assert run("add", "[ap:NEWONE]", "--class", "important", "--care", "strict", "--words", "new one") == 0
    added = next(row for row in rows() if row["program"] == "[ap:NEWONE]")
    assert (added["class"], added["care"], added["words"]) == ("important", "strict", "new one")

    assert run("move", "[ap:NEWONE]", "--before", P) == 0
    ordered = [r["queue_key"] for r in rows("alloc_queue", "ORDER BY sort_order, queue_key")]
    assert ordered[0] == "[ap:NEWONE]"

    assert run("show") == 0
    out = capsys.readouterr().out
    assert "[ap:NEWONE]" in out and P in out

    assert run("show", P) == 0
    one_out = capsys.readouterr().out
    assert P in one_out

    assert run("show", "--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert [e["program"] for e in payload["entries"]] == ordered

    assert run("show", "--verbose") == 0
    verbose_out = capsys.readouterr().out
    assert "allocator_queue:" in verbose_out and "[ap:NEWONE]" in verbose_out

    assert run("remove", "[ap:NEWONE]") == 0
    assert not [row for row in rows() if row["program"] == "[ap:NEWONE]"]


def test_hold_requires_explicit_release_and_lift_records_caller(mirror):
    seed(P)
    assert run("hold", P, "--why", "waiting", "--release", "resume") == 0
    hold = rows("alloc_holds", "WHERE program=?", (P,))[0]
    assert (hold["state"], hold["release_kind"], hold["owner_seat"], hold["created_by"]) == (
        "active",
        "resume",
        "role:primary",
        "ses_primary",
    )
    assert run("lift", P, "--why", "go") == 0
    lifted = rows("alloc_holds", "WHERE program=?", (P,))[0]
    assert (lifted["state"], lifted["released_by"], lifted["updated_by"]) == (
        "lifted",
        "ses_primary",
        "ses_primary",
    )


def test_spike_add_and_remove_fenced(mirror):
    assert run(
        "spike", "add", "--for", "[ap:NEWONE]", "--from", "2026-11-28 01:00 UTC",
        "--release-by", "2026-11-28 05:00 UTC", "--pace", "0.5", "--why", "heavy run", "--on", "claude",
    ) == 0
    assert rows("alloc_spike_programs")[0]["program"] == "[ap:NEWONE]"
    assert rows("alloc_spikes")[0]["updated_by"] == "ses_primary"

    assert run("spike", "remove", "1") == 0
    spk = rows("alloc_spikes")[0]
    assert spk["state"] == "expired" and spk["cancelled_by"] == "ses_primary"


def test_retired_conductor_is_refused_with_exit_five(mirror, monkeypatch, capsys):
    seed(P)
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_retired")
    rc = run("set", P, "--note", "unauthorized")
    assert rc == 5
    assert "no_authority" in capsys.readouterr().err
    assert rows("alloc_queue", "WHERE program=?", (P,))[0]["note"] == ""


def test_r12_deleted_overlay_helpers_and_prewrite_queue_flag_validation():
    """R12 (6i): detached/swallowed overlay helpers are gone; validate_queue_args refuses bad flags before any write."""
    for deleted in ("event", "steer_event", "card_done", "_read_entry", "lifecycle"):
        assert not hasattr(queue, deleted), deleted

    import argparse

    ap = argparse.ArgumentParser()
    queue.queue_flags(ap, keep=True)

    # Valid explicit flags return normalized keys without synthesizing omitted defaults.
    parsed = ap.parse_args(["--queue-class", "critical", "--queue-care", "strict", "--queue-hold", "waiting", "--keep-hold"])
    assert queue.validate_queue_args(parsed) == {
        "class": "critical",
        "care": "strict",
        "hold": "waiting",
        "keep_hold": True,
    }
    assert queue.validate_queue_args(ap.parse_args([])) == {"keep_hold": False}

    # Invalid class (including retired 'ordinary'), care, note, or hold refuses loudly by name.
    for bad_argv, flag_name in (
        (["--queue-class", "ordinary"], "--queue-class"),
        (["--queue-class", "bogus"], "--queue-class"),
        (["--queue-care", "medium"], "--queue-care"),
        (["--queue-note", "   "], "--queue-note"),
        (["--queue-hold", "   "], "--queue-hold"),
    ):
        with pytest.raises(ValueError, match=flag_name):
            queue.validate_queue_args(ap.parse_args(bad_argv))


def test_bare_sealed_release_rejected_preserving_note_and_manual_hold(mirror, capsys):
    """WO-8 (a): set P --note NEW --release sealed refuses before any write, preserving note and active manual hold."""
    seed(P, note="original")
    assert run("hold", P, "--why", "manual pause", "--release", "manual") == 0
    capsys.readouterr()
    before_hold = rows("alloc_holds", "WHERE program=? AND state='active'", (P,))[0]
    mirror.notes.clear()

    with pytest.raises(ValueError, match="blocker"):
        queue._release_parts("sealed", before_hold)
    with pytest.raises(ValueError, match="blocker"):
        queue._validate_release_changes(before_hold, {"release": "sealed"}, key_id=P)

    rc = run("set", P, "--note", "NEW", "--release", "sealed")
    assert rc == 2
    assert "blocker" in capsys.readouterr().err
    assert mirror.notes == []

    after_q = rows("alloc_queue", "WHERE program=?", (P,))[0]
    after_holds = rows("alloc_holds", "WHERE program=?", (P,))
    assert after_q["note"] == "original"
    assert len(after_holds) == 1
    assert after_holds[0]["hold_id"] == before_hold["hold_id"]
    assert after_holds[0]["state"] == "active"
    assert after_holds[0]["release_kind"] == "manual"
    assert after_holds[0]["version"] == before_hold["version"]


def test_concurrent_blocker_seal_rolls_back_note_and_old_hold_lift(mirror, monkeypatch, capsys):
    """WO-8 (b): replacement hold whose blocker seals concurrently rolls back BOTH note edit and old-hold lift."""
    seed(P, SECOND, THIRD, note="before")
    assert run("hold", P, "--why", "manual pause", "--release", "manual") == 0
    capsys.readouterr()
    before_hold = rows("alloc_holds", "WHERE program=? AND state='active'", (P,))[0]

    # Interleave a concurrent seal of SECOND right after pre-read and right before apply_queue_edit opens its tx.
    orig_apply = Allocator.apply_queue_edit
    sealed_once = {"done": False}

    def _seal_blocker_then_apply(self, *args, **kwargs):
        if not sealed_once["done"]:
            sealed_once["done"] = True
            with self.store.write("state") as tx:
                tx.execute("UPDATE programs SET lifecycle='sealed' WHERE id=?", (SECOND,))
        return orig_apply(self, *args, **kwargs)

    monkeypatch.setattr(Allocator, "apply_queue_edit", _seal_blocker_then_apply)
    mirror.notes.clear()

    rc = run("set", P, "--note", "NEW", "--release", f"sealed {SECOND}")
    assert rc == 2
    assert "all_blockers_already_sealed" in capsys.readouterr().err
    assert mirror.notes == []

    # Both the note edit and the old-hold lift must be completely rolled back.
    after_q = rows("alloc_queue", "WHERE program=?", (P,))[0]
    after_holds = rows("alloc_holds", "WHERE program=?", (P,))
    assert after_q["note"] == "before"
    assert len(after_holds) == 1
    assert after_holds[0]["hold_id"] == before_hold["hold_id"]
    assert after_holds[0]["state"] == "active"
    assert after_holds[0]["release_kind"] == "manual"
    assert after_holds[0]["version"] == before_hold["version"]

    # Replacement against an open blocker (THIRD) succeeds atomically even within the same second.
    monkeypatch.setattr(Allocator, "apply_queue_edit", orig_apply)
    assert run("set", P, "--note", "UPDATED", "--release", f"sealed {THIRD}") == 0
    capsys.readouterr()
    final_q = rows("alloc_queue", "WHERE program=?", (P,))[0]
    final_holds = rows("alloc_holds", "WHERE program=? ORDER BY held_at, hold_id", (P,))
    assert final_q["note"] == "UPDATED"
    assert len(final_holds) == 2
    by_state = {h["state"]: h for h in final_holds}
    assert by_state["lifted"]["hold_id"] == before_hold["hold_id"]
    assert by_state["active"]["release_kind"] == "sealed"
    blockers = rows("alloc_hold_blockers", "WHERE hold_id=?", (by_state["active"]["hold_id"],))
    assert [b["blocker_program"] for b in blockers] == [THIRD]


def test_reorder_refusal_on_peer_i3_fence_writes_zero_partial_sort_orders(mirror, monkeypatch, capsys):
    """WO-8 (c): move/reorder refusing on another program's I-3 fence rolls back ALL sort_order changes."""
    seed(P, SECOND, THIRD)
    before = [
        (r["queue_key"], r["sort_order"], r["version"])
        for r in rows("alloc_queue", "ORDER BY sort_order, queue_key")
    ]
    assert [(k, s) for k, s, _ in before] == [(P, 0), (SECOND, 1), (THIRD, 2)]

    # ses_cond_p holds program:P only — NOT role:primary, role:allocator, or program:SECOND/THIRD.
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_cond_p")
    mirror.notes.clear()

    rc = run("move", P, "--after", THIRD)
    assert rc == 5
    assert "no_authority" in capsys.readouterr().err
    assert mirror.notes == []

    after = [
        (r["queue_key"], r["sort_order"], r["version"])
        for r in rows("alloc_queue", "ORDER BY sort_order, queue_key")
    ]
    assert after == before


def test_r15_cli_set_display_clear_and_reject_invalid_values(mirror, capsys):
    """WO-10: add/set/show support --lines-fixed, --demand-lines, --share, --clear-*, and reject invalid inputs."""
    # Add with all three R15 commitments; unlined and audit_final stay NULL.
    assert run(
        "add", "[ap:NEWONE]",
        "--class", "important",
        "--care", "flexible",
        "--lines-fixed", "2",
        "--demand-lines", "4",
        "--share", "0.5",
    ) == 0
    capsys.readouterr()

    saved = rows("alloc_queue", "WHERE program=?", ("[ap:NEWONE]",))[0]
    assert saved["lines_fixed"] == 2
    assert saved["demand_lines"] == 4
    assert saved["share"] == 0.5
    assert saved["unlined"] is None
    assert saved["audit_final"] is None

    # One-line show displays declared commitments.
    assert run("show") == 0
    summary = capsys.readouterr().out
    assert "fixed=2" in summary and "demand=4" in summary and "share=0.5" in summary

    # Per-program show displays declared R15 commitments and honest not recorded for omitted NULL flags.
    assert run("show", "[ap:NEWONE]") == 0
    one = capsys.readouterr().out
    assert "lines_fixed: 2" in one
    assert "demand_lines: 4" in one
    assert "share: 0.5" in one
    assert "unlined: not recorded" in one
    assert "audit_final: not recorded" in one

    # Zero values (0 for lines_fixed/demand_lines, 1.0 for share) are preserved honestly, never treated as NULL.
    assert run("set", "[ap:NEWONE]", "--lines-fixed", "0", "--demand-lines", "0", "--share", "1.0") == 0
    capsys.readouterr()
    zeroed = rows("alloc_queue", "WHERE program=?", ("[ap:NEWONE]",))[0]
    assert zeroed["lines_fixed"] == 0
    assert zeroed["demand_lines"] == 0
    assert zeroed["share"] == 1.0

    # Clear all three back to NULL via --clear-*.
    assert run(
        "set", "[ap:NEWONE]",
        "--clear-lines-fixed",
        "--clear-demand-lines",
        "--clear-share",
    ) == 0
    capsys.readouterr()
    cleared = rows("alloc_queue", "WHERE program=?", ("[ap:NEWONE]",))[0]
    assert cleared["lines_fixed"] is None
    assert cleared["demand_lines"] is None
    assert cleared["share"] is None

    assert run("show", "[ap:NEWONE]") == 0
    one_cleared = capsys.readouterr().out
    assert "lines_fixed: not recorded" in one_cleared
    assert "demand_lines: not recorded" in one_cleared
    assert "share: not recorded" in one_cleared

    assert run("show", "--verbose") == 0
    verbose_cleared = capsys.readouterr().out
    assert "lines_fixed: not recorded" in verbose_cleared
    assert "demand_lines: not recorded" in verbose_cleared
    assert "share: not recorded" in verbose_cleared

    assert run("show", "[ap:NEWONE]", "--json") == 0
    js = json.loads(capsys.readouterr().out)
    assert js["entries"][0]["lines_fixed"] is None
    assert js["entries"][0]["demand_lines"] is None
    assert js["entries"][0]["share"] is None

    # Contradictory set + clear flags refuse cleanly with exit 2 and zero writes.
    for contradictory in (
        ["set", "[ap:NEWONE]", "--lines-fixed", "2", "--clear-lines-fixed"],
        ["set", "[ap:NEWONE]", "--demand-lines", "2", "--clear-demand-lines"],
        ["set", "[ap:NEWONE]", "--share", "0.5", "--clear-share"],
        ["add", "[ap:BAD001]", "--class", "important", "--care", "strict", "--lines-fixed", "1", "--clear-lines-fixed"],
    ):
        rc = run(*contradictory)
        assert rc == 2
        capsys.readouterr()

    # Out-of-domain CLI values refuse cleanly with exit 2 and leave row untouched.
    for invalid_argv in (
        ["set", "[ap:NEWONE]", "--lines-fixed", "-1"],
        ["set", "[ap:NEWONE]", "--lines-fixed", "1.5"],
        ["set", "[ap:NEWONE]", "--lines-fixed", "abc"],
        ["set", "[ap:NEWONE]", "--demand-lines", "-1"],
        ["set", "[ap:NEWONE]", "--demand-lines", "2.5"],
        ["set", "[ap:NEWONE]", "--demand-lines", "abc"],
        ["set", "[ap:NEWONE]", "--share", "0"],
        ["set", "[ap:NEWONE]", "--share", "-0.25"],
        ["set", "[ap:NEWONE]", "--share", "1.5"],
        ["set", "[ap:NEWONE]", "--share", "nan"],
        ["set", "[ap:NEWONE]", "--share", "inf"],
        ["set", "[ap:NEWONE]", "--share", "abc"],
    ):
        rc = run(*invalid_argv)
        assert rc == 2, f"expected exit 2 for {invalid_argv}"
        capsys.readouterr()

    still_null = rows("alloc_queue", "WHERE program=?", ("[ap:NEWONE]",))[0]
    assert (still_null["lines_fixed"], still_null["demand_lines"], still_null["share"]) == (None, None, None)

    # _queue_updates validates booleans/non-finite values and preserves explicit None clears.
    assert queue._queue_updates({"lines_fixed": None, "demand_lines": None, "share": None}) == {
        "lines_fixed": None,
        "demand_lines": None,
        "share": None,
    }
    for bad_map in (
        {"lines_fixed": True},
        {"demand_lines": False},
        {"demand_lines": -1},
        {"demand_lines": 1.5},
        {"share": True},
        {"share": 0},
        {"share": -0.5},
        {"share": 1.01},
        {"share": float("nan")},
        {"share": float("inf")},
    ):
        with pytest.raises(ValueError):
            queue._queue_updates(bad_map)
