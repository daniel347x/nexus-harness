"""Seat starts out of the keeper's pass ([ap:RKOXZ0]; contract [ap:LCEG2C] Proposal 2, after Desk-316's bound).

A seat start inside a keeper pass ran as a subprocess capped at 600 s, and the pass (with the inbox, the rings and the
allocator's wakes it carries) waited for it. Now:

- a commitment's start (``actions.start_seat`` in the Switchboard's step) is launched detached after its intent; the
  pass returns at once with it unknown; a later pass settles it once under the same key, from the exit status its
  child wrote (or, killed at its cap or dead with no status, from the socket's sessions), and it is never started twice;
- the minute recovery look runs as one detached ``oc.sh standing ensure`` child; a second look never starts while it
  is alive (a restarted keeper reads its witness too), and the pass names its pid and, once it has ended, its exit.

Each test is a fail-first against the base (fa261a6d): there the pass holds for the fake start's whole run.
"""
from __future__ import annotations

import os
from pathlib import Path
import signal
import time

import pytest

from engine.door import Door
from engine.keeper import Keeper
from engine.seats import Seats, handover, recover
from engine.store import FILE_NAME, Store
from engine.switchboard import actions, commitments, digest, return_actions
from test_engine_keeper import memory_feeds
from test_engine_seats import B, C, FakeBackend
from test_engine_switchboard import A, AUTHOR, AUTHOR_NOTE, CLEAR, COND, P, S, Adapter, ended, opted

T0 = 1_900_000_000.0
M = 60.0
HOLD = 4.0                  # the fake start's run, longer than the pass's bound
BOUND, TOTAL = 0.5, 1.0     # the test keeper's per-call and total waiting (its PassDeadline)


def fake(tmp_path: Path, name: str, *, hold: float, code: int = 0, says: str = "started ses_worker") -> tuple[Path, Path]:
    """A script standing in for oc_seat.sh (or oc.sh): it records each call (its pid, OC_ENGINE_DIR, its argv), runs
    ``hold`` seconds, says one line and exits ``code``."""
    calls = tmp_path / f"{name}.calls"
    script = tmp_path / f"{name}.sh"
    script.write_text(f'#!/usr/bin/env bash\necho "$$ ${{OC_ENGINE_DIR:-}} $*" >> "{calls}"\nsleep {hold}\n'
                      f'echo "{says}"\nexit {code}\n')
    return script, calls


def calls_of(calls: Path) -> list[str]:
    return calls.read_text().splitlines() if calls.exists() else []


def until(check, *, within: float = 20.0) -> None:
    """The test's own wait for a background child (never the keeper's)."""
    give_up = time.monotonic() + within
    while not check():
        if time.monotonic() > give_up:
            raise AssertionError("the background child did not get there in time")
        time.sleep(0.05)


@pytest.fixture
def children():
    """Every detached child a test made is killed with its group at the end (a fake still sleeping)."""
    pids: list[int] = []
    yield pids
    for pid in pids:
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def _parent(proc: Path) -> int | None:
    try:
        text = (proc / "stat").read_text()
        return int(text[text.rfind(")") + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def timed(k: Keeper, now: float) -> tuple[dict, float]:
    began = time.monotonic()
    report = k.run_pass(now)
    return report, time.monotonic() - began


# ---------------------------------------------------------------------------------------------- a commitment's start

def board_keeper(sb, store) -> Keeper:
    """A real keeper pass (its PassDeadline, its intents step, Meta, then the Switchboard's step) over the test's
    board: the board's rules, notes and answers are the Switchboard it runs; no recovery (not ready)."""
    seats = Seats(store, door=Door(store, {"claude": Adapter()}))
    k = Keeper(store, seats, boot_at=None, deadline=BOUND, workflowy_total=TOTAL,
               world={"meta": {"feeds": memory_feeds(), "snapshot": lambda: (None, [])},
                      "ready": lambda: "no recovery in this test", "gone": lambda session: False})
    k.switchboard = sb
    return k


def armed(**world):
    sb, store, meta, seats, adapter, notes, runs = opted(runner=None, **world)   # no runner: the real start
    c = sb.commit(P, after=AUTHOR, start=S, agent="quick-opus55-max", by=COND, now=T0)
    notes[S], notes[A] = "session_role: IMPLEMENTER\nBuild it.", AUTHOR_NOTE + CLEAR
    ended(store, AUTHOR, subject="AUTH01", at=T0 + 60)                  # the author lands clear: the start is due
    return sb, store, adapter, c


def start_row(store) -> dict:
    return actions._view(store.read("SELECT * FROM sb_actions WHERE kind='start_seat'")[0])


def test_a_commitments_start_never_holds_the_keepers_pass_and_the_next_pass_settles_it_once(
        tmp_path, monkeypatch, children):
    script, calls = fake(tmp_path, "oc_seat", hold=HOLD)
    monkeypatch.setattr(actions, "SEAT_SH", str(script))
    sb, store, adapter, c = armed()
    k = board_keeper(sb, store)
    report, took = timed(k, T0 + 61)
    assert took < HOLD / 2, f"the keeper's pass held for the start's whole run ({took:.1f} s)"
    row = start_row(store)
    children.append(row["evidence"]["in_flight"]["pid"])
    assert row["state"] == "intended" and commitments.get(store, c["id"])["state"] == "armed"   # unknown, at once
    assert "its start's outcome is unknown" in " ".join(report["steps"]["switchboard"])
    until(lambda: len(calls_of(calls)) == 1)
    assert "quick --agent quick-opus55-max" in calls_of(calls)[0] and f"--socket {S}" in calls_of(calls)[0]
    report, _ = timed(k, T0 + 62)                                      # still running: unknown, nothing started
    assert start_row(store)["state"] == "intended" and len(calls_of(calls)) == 1
    until(lambda: Path(start_row(store)["evidence"]["in_flight"]["exit"]).exists())
    timed(k, T0 + 70)                                                    # ended: settled once, from its exit status
    row = start_row(store)
    assert row["state"] == "done" and row["evidence"]["exit"] == 0 and "started ses_worker" in row["evidence"]["output"]
    assert commitments.get(store, c["id"])["state"] == "fired" and adapter.sent == []   # the Conductor not woken
    for later in (75, 80, 85):                                           # nothing doubles, nothing starts again
        timed(k, T0 + later)
    assert len(calls_of(calls)) == 1
    (line,) = digest.queued(store, P)
    assert f"I started {S} on quick-opus55-max" in line["text"]


@pytest.mark.parametrize("how", ["killed at its cap", "dead with no exit status"])
def test_a_start_that_never_reports_reads_unknown_under_its_key_and_is_never_started_twice(
        tmp_path, monkeypatch, children, how):
    script, calls = fake(tmp_path, "oc_seat", hold=60)
    monkeypatch.setattr(actions, "SEAT_SH", str(script))
    if how == "killed at its cap":
        monkeypatch.setattr(actions, "START_LIMIT", 1)
    sb, store, adapter, c = armed()
    k = board_keeper(sb, store)
    _, took = timed(k, T0 + 61)
    assert took < 2
    row = start_row(store)
    pid = row["evidence"]["in_flight"]["pid"]
    children.append(pid)
    until(lambda: len(calls_of(calls)) == 1)
    report, _ = timed(k, T0 + 62)                       # the keeper's first step reads it: still running, unknown
    assert any("its start is still running" in s and "never started again" in s for s in report["steps"]["intents"])
    assert start_row(store)["state"] == "intended" and commitments.get(store, c["id"])["state"] == "armed"
    if how == "killed at its cap":
        until(lambda: Path(row["evidence"]["in_flight"]["exit"]).exists())
        assert Path(row["evidence"]["in_flight"]["exit"]).read_text().strip() in ("124", "137")
        sb.world["sessions_on"] = lambda socket: ["ses_late"]   # its socket's sessions decide: one is there
    else:                                               # the start dies before it writes its status: its wrapper
        capped = [int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit() and _parent(p) == pid]
        os.killpg(pid, signal.SIGKILL)                  # first, then timeout(1)'s own group (the fake under it)
        for other in capped:
            children.append(other)
            os.killpg(other, signal.SIGKILL)
        until(lambda: return_actions.claimant_alive(row["evidence"]["in_flight"]) is False)
    timed(k, T0 + 63)
    for later in (64, 65, 66):
        timed(k, T0 + later)
    row = start_row(store)
    assert len(calls_of(calls)) == 1                    # never started a second time, whatever it read
    if how == "killed at its cap":
        assert (row["state"], row["evidence"]["adopted"]) == ("done", "ses_late")
        assert commitments.get(store, c["id"])["state"] == "fired" and adapter.sent == []
    else:
        assert row["state"] == "failed" and "its start ended with no exit status: never started again" in \
            row["evidence"]["why"]
        assert commitments.get(store, c["id"])["state"] == "failed"
        assert [s for s, _ in adapter.sent] == [COND]   # its Conductor told by the failure, as before


def test_a_start_outside_a_keeper_pass_runs_inline_as_before(tmp_path, monkeypatch):
    """U2's start child and the CLI start outside any pass: the start runs inline, its exit decides at once."""
    script, calls = fake(tmp_path, "oc_seat", hold=0)
    monkeypatch.setattr(actions, "SEAT_SH", str(script))
    sb, store, adapter, c = armed()
    sb.step(T0 + 61)                                    # no PassDeadline: inline
    assert start_row(store)["state"] == "done" and "in_flight" not in (start_row(store)["evidence"] or {})
    assert commitments.get(store, c["id"])["state"] == "fired" and len(calls_of(calls)) == 1


# ---------------------------------------------------------------------------------------------- the recovery look

def recovery_keeper(store, seats, launcher: Path) -> Keeper:
    return Keeper(store, seats, boot_at=None, deadline=BOUND, workflowy_total=TOTAL,
                  world={"meta": {"feeds": memory_feeds(), "snapshot": lambda: (None, [])}, "ready": lambda: None,
                         "gone": lambda session: False, "recovery_launcher": str(launcher)})


def test_a_recovery_start_never_holds_the_keepers_pass_and_no_second_look_starts_while_one_runs(
        tmp_path, monkeypatch, children):
    folder = Path(os.environ["OC_ENGINE_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    store = Store.open(folder / FILE_NAME)
    backend = FakeBackend()
    seats = Seats(store, door=Door(store, {"claude": backend, "opencode": backend}))
    seats.hand_over("allocator", to=B, page="[ap:ALLOCB]", now=T0)
    monkeypatch.setattr(recover, "_alive", lambda session: (False, "its OpenCode session is gone", None))
    monkeypatch.setattr(handover.RealStarter, "pick", lambda self, role: ("quick-ladder-pick", "fake ladder"))
    monkeypatch.setattr(handover.RealStarter, "template", lambda self, role: "You are **{number}**. {page}")
    monkeypatch.setattr(handover.RealStarter, "page", lambda self, role, title, text: "[ap:NEWPG1]")
    monkeypatch.setattr(handover.RealStarter, "start",            # the inline `oc.sh seat quick`, slow (the base)
                        lambda self, role, page, title, agent, *, explicit: time.sleep(HOLD) or C)
    launcher, calls = fake(tmp_path, "oc", hold=HOLD, says="allocator: Allocator-001 its OpenCode session is gone; "
                                                           "recovered: Allocator-002 on quick-ladder-pick")
    k = recovery_keeper(store, seats, launcher)
    report, took = timed(k, T0 + M)
    assert took < HOLD / 2, f"the keeper's pass held for the recovery's start ({took:.1f} s)"
    (started,) = report["steps"]["recovery"]
    assert started.startswith("recovery look started: pid ") and "oc.sh standing ensure" in started
    pid = k.recovery["pid"]
    children.append(pid)
    until(lambda: len(calls_of(calls)) == 1)
    assert calls_of(calls)[0] == f"{pid} {folder} standing ensure"     # one look, on this keeper's own store
    report, took = timed(k, T0 + 2 * M)                                 # due again while it runs: no second look
    assert took < HOLD / 2 and len(calls_of(calls)) == 1
    assert report["steps"]["recovery"] == [f"recovery look pid {pid} still running (since "
                                           f"{time.strftime('%H:%M:%S', time.gmtime(T0 + M))} UTC): no second look"]
    restarted = recovery_keeper(store, seats, launcher)                 # a restarted keeper reads the witness too
    report, _ = timed(restarted, T0 + 3 * M)
    assert "no second look" in report["steps"]["recovery"][0] and len(calls_of(calls)) == 1
    until(lambda: k.recovery["proc"].poll() is not None)
    report, _ = timed(k, T0 + 2 * M + 30)                               # not due: its end is said once
    assert report["steps"]["recovery"] == [f"recovery look pid {pid} ended: exit 0: allocator: Allocator-001 its "
                                           "OpenCode session is gone; recovered: Allocator-002 on quick-ladder-pick"]
    assert k.recovery is None and not (folder / "recovery-look.json").exists()
    report, _ = timed(k, T0 + 2 * M + 40)
    assert "recovery" not in report["steps"]
    assert recover.attempts(store, "allocator") == [] and seats.holder("allocator").session == B   # the pass wrote
    # nothing of the recovery itself: the child's own recover.step_result does (test_oc_standing), under its deadline
