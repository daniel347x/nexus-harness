"""P3 E3.1 acceptance tests: the Desk offer runs in a detached child; one monotonic CAS + confirm_offer.

Contract: P3 [ap:Y1I5DT] rev 2.6 §E3.1, §6 (E3), and Round-2 additions (1)–(3).
Every acceptance case fails at the base before E3.1 and passes after.
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import textwrap
import time
import uuid

import pytest

import oc_desk
import oc_usage_wake
from engine.door import Door
from engine.keeper import Keeper
from engine.seats import Seats, batch, queue
from engine.store import FILE_NAME, Store
from memory import formats
from memory.gitwriter import MemoryWriter
from oc_export_git import Repo
from test_engine_batch import (
    ALLOCATOR,
    ASK,
    FINISH,
    OTHER,
    PRIMARY,
    PROGRAM,
    QUESTION,
    TO_ALLOCATOR,
    URGENT_ALLOCATOR,
    allocator_held,
    hold,
    no_read,
    seated,
    to_primary,
)
from test_engine_keeper import keeper, memory_feeds
from test_engine_seats import A, FakeBackend, live_mail

T0 = 1_800_000_000.0
RUN = "DK-20261207-120000"


def _make_desk_cfg(tmp_path: Path) -> dict:
    repo = Repo(tmp_path / "nexus")
    repo.init()
    cfg = {
        "nexus_data": str(repo.path),
        "engine_store_path": str(tmp_path / "desk-store.sqlite3"),
        "state_dir": str(tmp_path / "desk-state"),
        "index_path": str(tmp_path / "index.sqlite3"),
        "fresh_days": 30,
        "workflowy": {"permission_page": "[ap:9CZAZP]", "working_parent": "[ap:U3KYEY]"},
        "seats": {
            "desk": {"model": "fake/desk", "effort": "xhigh", "context_target": 0.6},
            "proxy": {"model": "fake/proxy", "effort": "high", "context_target": 0.6},
        },
    }
    from engine.desk import Desk

    opened = Desk.open(cfg["engine_store_path"])
    with opened.store.write("desk") as tx:
        tx.execute("INSERT INTO desk_counters VALUES ('cutover_state',1,'live',?)"
                   " ON CONFLICT(key) DO UPDATE SET value=1, text_value='live', updated_at_ms=excluded.updated_at_ms",
                   (int(T0 * 1000),))
    opened.close()
    return cfg


def _last_run(store, run_id: str | None = None) -> dict:
    """The run row the CLI wrote, read straight from the store it was handed."""
    if run_id is None:
        rows = store.read("SELECT * FROM desk_runs ORDER BY started_at_ms DESC, run_id DESC LIMIT 1")
    else:
        rows = store.read("SELECT * FROM desk_runs WHERE run_id=?", (run_id,))
    assert rows, "no Desk run was written"
    return dict(rows[0])


def _desk_args(*words: str):
    return oc_desk.build_parser().parse_args(list(words))


def _caller(category: str = "terminal", run: str | None = None):
    return lambda: {"category": category, "run": run, "labels": {}, "identity": {"label": "test caller"}}


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_wrapper_result(offer_dir: Path, rc: int | None, out: str, err: str = "", *, at: float = T0 + 1) -> None:
    offer_dir.mkdir(parents=True, exist_ok=True)
    (offer_dir / "stdout").write_text(out, encoding="utf-8")
    (offer_dir / "stderr").write_text(err, encoding="utf-8")
    _write_json(offer_dir / "exit", {"code": rc, "at": at})


def _desk_run_json(batch_id: str, accepted_refs: list[str], all_refs: list[str] | None = None, *,
                   run: str = RUN, label: str = "Desk-014", session: str = "cc-11111111-1111-4111-8111-111111111111",
                   state: str = "running") -> str:
    refs = list(all_refs if all_refs is not None else accepted_refs)
    return json.dumps({
        "format": "desk-run/1",
        "run": run,
        "desk": label,
        "session": session,
        "state": state,
        "batch": batch_id,
        "items": [{"ref": r, "accepted": r in accepted_refs} for r in refs],
    })


def _record_spawn():
    """A test double for oc_usage_wake._SPAWN that records every spawn without launching a real child."""
    calls: list[tuple[list[str], dict]] = []

    def spawn(argv, **kwargs):
        calls.append((list(argv), dict(kwargs)))
        return None

    return spawn, calls


def _advance(s: Seats, now: float, **kwargs) -> str | None:
    kwargs.setdefault("primary", lambda _seats: s.holder("primary"))
    kwargs.setdefault("reader", lambda c, m: ("not yet", ""))
    kwargs.setdefault("log", lambda *a, **k: None)
    kwargs.setdefault("publisher", lambda: None)
    return batch.advance(s, "inbox", now=now, **kwargs)


def _disk_seated(tmp_path: Path) -> tuple[Seats, FakeBackend]:
    store = Store.open(tmp_path / "engine" / FILE_NAME)
    # P2's live Desk gate: the same store carries the Desk schema and the exact live protocol.
    from engine.desk import Desk

    Desk(store)
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_counters VALUES ('cutover_state',1,'live',?)"
                   " ON CONFLICT(key) DO UPDATE SET value=1, text_value='live', updated_at_ms=excluded.updated_at_ms",
                   (int(T0 * 1000),))
    backend = FakeBackend()
    s = Seats(store, door=Door(store, {"claude": backend, "opencode": backend}))
    live_mail(store, s)   # W2-B: every migrated Seats sender sends through the injected mailbox
    s.hand_over("inbox", to=A, now=T0 - 60)
    s.hand_over("primary", to=PRIMARY, title="Manager-Session-341", ending="adopted", tell=False, now=T0 - 60)
    return s, backend


def _sample_draft(ref: str) -> dict:
    return {
        "item": ref,
        "title": "Decision on batch question",
        "question": "Should we proceed?",
        "outcome": "settled",
        "waiting": {"what": "the batch item", "critical": False},
        "gate1": {
            "hard_to_reverse": False,
            "surprising_without_context": False,
            "real_tradeoff": False,
            "why": "Local reversible decision.",
        },
        "undoable": True,
        "ruling": "Proceed with the bounded approach.",
        "recommend": None,
        "notes": [],
        "see_also": [],
        "grill": {"used": False, "rounds": 0},
    }


def _fake_eval_ok():
    return oc_desk.records.Evaluation(allowed=True, bar=[1, 2], bar_met=True)


@pytest.fixture
def live_children():
    """Track any real detached subprocesses spawned in tests and kill their process groups on teardown."""
    pids: list[int] = []
    yield pids
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)


def _wait_until(predicate, *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met before timeout")
        time.sleep(0.02)


# ------------------------------------------------------------------ 1. Non-blocking keeper pass

def test_pass_returns_while_the_desk_runs(tmp_path, monkeypatch, live_children):
    """A `_desk` double that sleeps 60 s: the keeper pass ends in under a second, and the next pass
    processes another program's return while the Desk child is still running."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    s, backend = _disk_seated(tmp_path)
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"

    # Fake oc.sh that sleeps 60 s to prove the keeper pass never blocks on `desk run`.
    fake_oc = tmp_path / "fake_oc.sh"
    fake_oc.write_text("#!/usr/bin/env bash\nsleep 60\n", encoding="utf-8")
    fake_oc.chmod(0o755)
    monkeypatch.setattr(batch, "LAUNCHER", str(fake_oc))

    procs = []

    def real_spawn(argv, **kwargs):
        proc = oc_usage_wake.spawn_detached(argv, **kwargs)
        if hasattr(proc, "pid"):
            live_children.append(proc.pid)
            procs.append(proc)
        return proc

    k = keeper(s, seats={"batch": {
        "primary": lambda _s: s.holder("primary"),
        "reader": lambda c, m: ("not yet", ""),
        "log": lambda *a, **kw: None,
        "publisher": lambda: None,
        "spawn": real_spawn,
    }})

    t_start = time.monotonic()
    k.run_pass(T0 + 901)
    elapsed = time.monotonic() - t_start
    assert elapsed < 1.0, f"keeper pass blocked for {elapsed:.2f}s on slow desk run"

    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    desk = row["desk"]
    assert desk["state"] == "offering" and desk.get("token") and desk.get("dir")
    assert desk.get("unit") == f"oc-desk-offer-{desk['token']}"
    offer_dir = Path(desk["dir"])
    assert (offer_dir / "batch.json").is_file()
    _wait_until(lambda: (offer_dir / "started").is_file())
    started = json.loads((offer_dir / "started").read_text(encoding="utf-8"))
    assert isinstance(started["pid"], int) and started["pid"] > 0 and started["start"] is not None

    # Next pass processes another program's urgent return while the Desk child is still sleeping!
    queue.admit(s.store, "inbox", {
        "state": "urgent", "held_at": T0 + 902, "sender": "Standing seats",
        "summary": "Other program finished (no Desk offer needed)",
    }, now=T0 + 902)
    t2 = time.monotonic()
    k.run_pass(T0 + 903)
    k.run_pass(T0 + 904)
    assert time.monotonic() - t2 < 1.0
    # The second batch (B0002, non-offerable) composed and went to the primary while B0001's Desk child slept.
    assert any("Other program finished" in m["message"] for m in to_primary(backend))
    assert procs and procs[0].poll() is None   # B0001's Desk child is still running!


# ------------------------------------------------------------------ 2. Ended child reconciles as today

def test_ended_child_reconciles_as_today(tmp_path, monkeypatch):
    """Exit 0 with accepted items, exit 3 (SeatError), and unreadable/no-answer exit reconcile to the same
    batch rows as today's synchronous outcome."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda cfg, progs: "FEED")
    cfg = _make_desk_cfg(tmp_path)

    # (a) Exit 0 with accepted items via real cmd_run
    s, backend = _disk_seated(tmp_path / "case_a")
    ask, addressed, other = hold(s, ASK, TO_ALLOCATOR, OTHER, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (3 items)"
    spawn, calls = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    assert len(calls) == 1
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    desk = row["desk"]
    assert desk["state"] == "offering" and desk["token"]
    offer_dir = Path(desk["dir"])

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = oc_desk.cmd_run(
            _desk_args("run", "--batch-file", str(offer_dir / "batch.json"), "--json",
                       "--offer-token", desk["token"], "--offer-role", "inbox", "--offer-batch", "B0001"),
            cfg,
            start_seat=lambda kind, d, first, **kw: {"execution_id": first(kw["new_execution_id"]()) and kw["new_execution_id"]()},
            caller_details=_caller(),
            engine_store=s.store,
        )
    assert rc == 0
    _write_wrapper_result(offer_dir, rc, out.getvalue())

    said = _advance(s, T0 + 902, spawn=spawn)
    assert said == "B0001 sent to Manager-Session-341 (delivered); 2 with the Desk"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["state"] == "sent" and row["desk"]["state"] == "accepted" and row["desk"]["reconciled"] is True
    assert row["desk"]["token"] == desk["token"] and row["desk"]["items"] == [ask, other]
    assert "B0001.2 ·" in row["text"] and "B0001.1 ·" not in row["text"] and "B0001.3 ·" not in row["text"]
    items = queue.read(s.store, "inbox")["items"]
    assert [items[str(n)]["state"] for n in (ask, addressed, other)] == ["desk", "held", "desk"]
    assert not offer_dir.exists()   # reclaimed

    # (b) Exit 3 (SeatError → released → not started)
    from oc_claude import SeatError
    s2, backend2 = _disk_seated(tmp_path / "case_b")
    hold(s2, ASK, OTHER, at=T0)
    assert _advance(s2, T0 + 900) == "B0001 composed (2 items)"
    composed = queue.read(s2.store, "inbox")["batches"]["B0001"]["text"]
    spawn2, _ = _record_spawn()
    assert _advance(s2, T0 + 901, spawn=spawn2) is None
    desk2 = queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]
    offer_dir2 = Path(desk2["dir"])
    cfg2 = _make_desk_cfg(tmp_path / "cfg_b")
    out2 = io.StringIO()
    with contextlib.redirect_stdout(out2):
        rc2 = oc_desk.cmd_run(
            _desk_args("run", "--batch-file", str(offer_dir2 / "batch.json"), "--json",
                       "--offer-token", desk2["token"], "--offer-role", "inbox", "--offer-batch", "B0001"),
            cfg2,
            start_seat=lambda *a, **kw: (_ for _ in ()).throw(SeatError("No quota right now.")),
            caller_details=_caller(),
            engine_store=s2.store,
        )
    assert rc2 == 3
    assert queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "released"
    _write_wrapper_result(offer_dir2, rc2, out2.getvalue())

    assert _advance(s2, T0 + 902, spawn=spawn2) == "B0001 sent to Manager-Session-341 (delivered)"
    row2 = queue.read(s2.store, "inbox")["batches"]["B0001"]
    assert row2["desk"]["state"] == "not started" and row2["desk"]["exit"] == 3 and row2["desk"]["reconciled"] is True
    assert row2["text"] == composed and composed in to_primary(backend2)[0]["message"]
    assert not offer_dir2.exists()

    # (c) Unreadable / no-answer exit before claim → failed, whole batch to primary
    s3, backend3 = _disk_seated(tmp_path / "case_c")
    hold(s3, ASK, at=T0)
    assert _advance(s3, T0 + 900) == "B0001 composed (1 item)"
    composed3 = queue.read(s3.store, "inbox")["batches"]["B0001"]["text"]
    spawn3, _ = _record_spawn()
    assert _advance(s3, T0 + 901, spawn=spawn3) is None
    desk3 = queue.read(s3.store, "inbox")["batches"]["B0001"]["desk"]
    _write_wrapper_result(Path(desk3["dir"]), None, "", "no exit")
    assert _advance(s3, T0 + 902, spawn=spawn3) == "B0001 sent to Manager-Session-341 (delivered)"
    row3 = queue.read(s3.store, "inbox")["batches"]["B0001"]
    assert row3["desk"]["state"] == "failed" and row3["desk"]["reconciled"] is True
    assert row3["text"] == composed3 and composed3 in to_primary(backend3)[0]["message"]


# ------------------------------------------------------------------ 3. Urgent copy before child + C7XHYT

def test_urgent_copy_goes_before_the_child(tmp_path, monkeypatch):
    """Urgent batch with a non-desk-first item sends its at-once copy first, then starts the Desk child;
    declined items produce the owed note on reconciliation. A question-only urgent batch sends no copy first."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    s, backend = _disk_seated(tmp_path / "urgent")
    urgent, other, addressed = hold(s, FINISH, OTHER, TO_ALLOCATOR, at=T0)
    assert _advance(s, T0) == "B0001 composed (3 items)"

    seen_before_spawn = []

    def spawn(argv, **kwargs):
        seen_before_spawn.append(len(to_primary(backend)))
        return None

    said = _advance(s, T0 + 1, spawn=spawn)
    assert said.startswith("B0001 sent to Manager-Session-341 (delivered)")
    assert seen_before_spawn == [1]   # primary ALREADY received the at-once copy before the child started
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["state"] == "sent" and row["desk"]["state"] == "offering" and row["desk"]["token"]
    assert len(to_primary(backend)) == 1 and to_primary(backend)[0]["when"] == "now"

    # While child runs, reply is NOT read yet (offer is still owed)
    assert _advance(s, T0 + 2, spawn=spawn, reader=no_read) is None

    # Child finishes taking only FINISH (B0001.1), declining OTHER (B0001.2)
    offer_dir = Path(row["desk"]["dir"])
    _write_wrapper_result(offer_dir, 0, _desk_run_json("B0001", ["B0001.1"], ["B0001.1", "B0001.2"]))
    said2 = _advance(s, T0 + 3, spawn=spawn, reader=no_read)
    assert "what the Desk did not take went to the primary" in said2
    assert len(to_primary(backend)) == 2
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["desk"]["state"] == "accepted" and row["desk"]["reconciled"] is True
    assert row["desk"]["items"] == [urgent] and row["reply_to"] == to_primary(backend)[1]["message_id"]

    # Dan's rule C7XHYT: question-only urgent batch sends NO copy before the child
    sq, backendq = _disk_seated(tmp_path / "question")
    hold(sq, QUESTION, at=T0)
    assert _advance(sq, T0) == "B0001 composed (1 item)"
    spawnq, callsq = _record_spawn()
    assert _advance(sq, T0 + 1, spawn=spawnq) is None
    assert len(callsq) == 1 and to_primary(backendq) == []


# ------------------------------------------------------------------ 4. Never a second child while one lives

def test_no_second_child_while_one_lives(tmp_path, monkeypatch):
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    s, backend = _disk_seated(tmp_path)
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, calls = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    desk = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]
    _write_json(Path(desk["dir"]) / "started", {"pid": os.getpid(), "start": 12345, "unit": desk["unit"], "at": T0 + 901})

    for dt in (905, 950, 1000):
        assert _advance(s, T0 + dt, spawn=spawn, alive=lambda *a: True) is None
    assert len(calls) == 1 and to_primary(backend) == []


# ------------------------------------------------------------------ 5. Child past DESK_TIMEOUT stopped, batch goes whole

def test_child_past_timeout_is_stopped_and_the_batch_goes_whole(tmp_path, monkeypatch):
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    s, backend = _disk_seated(tmp_path)
    hold(s, ASK, OTHER, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (2 items)"
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]
    spawn, _ = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    desk = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]
    offer_dir = Path(desk["dir"])
    _write_json(offer_dir / "started", {"pid": 999999, "start": 42, "unit": desk["unit"], "at": T0 + 901})

    stopped: list[str] = []
    # Younger than DESK_TIMEOUT → waits
    assert _advance(s, T0 + 901 + batch.DESK_TIMEOUT - 1, spawn=spawn,
                    alive=lambda *a: True, stop_unit=lambda u, *a: stopped.append(u)) is None
    assert stopped == [] and to_primary(backend) == []

    # At DESK_TIMEOUT → withdrawn to unknown, unit stopped by name, folder removed, whole batch sent
    said = _advance(s, T0 + 901 + batch.DESK_TIMEOUT, spawn=spawn,
                    alive=lambda *a: True, stop_unit=lambda u, *a: stopped.append(u))
    assert said == "B0001 sent to Manager-Session-341 (delivered)"
    assert stopped == [f"oc-desk-offer-{desk['token']}"]
    assert not offer_dir.exists()
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["desk"]["state"] == "unknown" and row["desk"]["reconciled"] is True
    assert composed in to_primary(backend)[0]["message"]


# ------------------------------------------------------------------ 6. Lost child is unknown after the claim

def test_lost_child_is_unknown_after_the_claim(tmp_path, monkeypatch):
    """Both: (a) never wrote `started` → unknown after DESK_CLAIM; (b) wrote `started` and died without `exit` → unknown."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)

    # (a) No `started` file ever written
    s, backend = _disk_seated(tmp_path / "no_started")
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, _ = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    desk = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]
    offer_dir = Path(desk["dir"])
    assert _advance(s, T0 + 901 + batch.DESK_CLAIM - 1, spawn=spawn) is None
    assert _advance(s, T0 + 901 + batch.DESK_CLAIM, spawn=spawn) == "B0001 sent to Manager-Session-341 (delivered)"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["desk"]["state"] == "unknown" and row["desk"]["reconciled"] is True
    assert not offer_dir.exists()

    # (b) Wrote `started`, then died without `exit`
    s2, backend2 = _disk_seated(tmp_path / "dead_wrapper")
    hold(s2, ASK, at=T0)
    assert _advance(s2, T0 + 900) == "B0001 composed (1 item)"
    spawn2, _ = _record_spawn()
    assert _advance(s2, T0 + 901, spawn=spawn2) is None
    desk2 = queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]
    offer_dir2 = Path(desk2["dir"])
    _write_json(offer_dir2 / "started", {"pid": 999999, "start": 42, "unit": desk2["unit"], "at": T0 + 901})
    assert _advance(s2, T0 + 905, spawn=spawn2, alive=lambda *a: False) == "B0001 sent to Manager-Session-341 (delivered)"
    row2 = queue.read(s2.store, "inbox")["batches"]["B0001"]
    assert row2["desk"]["state"] == "unknown" and row2["desk"]["reconciled"] is True
    assert not offer_dir2.exists()


# ------------------------------------------------------------------ 7. OC_ENGINE_SENDS=off starts no child

def test_sends_off_starts_no_child(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    s, backend = _disk_seated(tmp_path)
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, calls = _record_spawn()
    monkeypatch.setattr(oc_usage_wake, "_SPAWN", spawn)
    assert _advance(s, T0 + 901) == "B0001 sent to Manager-Session-341 (delivered)"
    assert calls == []
    assert not (tmp_path / "engine" / "desk-offers").exists()
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "failed"


# ------------------------------------------------------------------ 8. Outcome applied once by token

def test_outcome_applied_once_by_token(tmp_path, monkeypatch):
    """Once the row has moved for token T, a late exit arriving afterwards is ignored and logged once."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    s, backend = _disk_seated(tmp_path)
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, _ = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    desk = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]
    offer_dir = Path(desk["dir"])

    # Withdraw at DESK_CLAIM
    events: list[tuple[str, dict]] = []
    assert _advance(s, T0 + 901 + batch.DESK_CLAIM, spawn=spawn,
                    log=lambda e, **f: events.append((e, f))) == "B0001 sent to Manager-Session-341 (delivered)"
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "unknown"

    # Simulate a late exit written after the row already moved (e.g. folder recreated or survived)
    _write_wrapper_result(offer_dir, 0, _desk_run_json("B0001", ["B0001.1"]))
    late_events: list[tuple[str, dict]] = []
    batch.reconcile_offers(s, "inbox", now=T0 + 902 + batch.DESK_CLAIM,
                           log=lambda e, **f: late_events.append((e, f)))
    # Row stays unknown (never flipped to accepted), late exit logged once, folder removed
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "unknown"
    assert queue.read(s.store, "inbox")["items"]["1"]["state"] == "held"
    assert sum(1 for e, _ in late_events if e == "desk-late-exit") == 1
    assert not offer_dir.exists()

    # Subsequent reconcile logs nothing more
    late_events.clear()
    batch.reconcile_offers(s, "inbox", now=T0 + 903 + batch.DESK_CLAIM,
                           log=lambda e, **f: late_events.append((e, f)))
    assert late_events == []


# ------------------------------------------------------------------ 9 & 12. Late wrapper / losing claim starts no seat

def test_late_wrapper_fails_its_claim_and_starts_no_seat(tmp_path, monkeypatch):
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda cfg, progs: "FEED")
    s, backend = _disk_seated(tmp_path / "eng")
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, _ = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    desk = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]
    batch_copy = tmp_path / "batch_copy.json"
    batch_copy.write_text((Path(desk["dir"]) / "batch.json").read_text(encoding="utf-8"), encoding="utf-8")

    # Reconciler withdraws before desk run executes
    assert _advance(s, T0 + 901 + batch.DESK_CLAIM, spawn=spawn) == "B0001 sent to Manager-Session-341 (delivered)"
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "unknown"

    cfg = _make_desk_cfg(tmp_path / "desk")
    started = []
    rc = oc_desk.cmd_run(
        _desk_args("run", "--batch-file", str(batch_copy), "--json",
                   "--offer-token", desk["token"], "--offer-role", "inbox", "--offer-batch", "B0001"),
        cfg,
        start_seat=lambda *a, **kw: started.append((a, kw)) or {"execution_id": "cc-never"},
        caller_details=_caller(),
        engine_store=s.store,
    )
    assert rc != 0 and started == []
    run = _last_run(s.store)
    assert run["state"] == "withdrawn"
    assert (run["offer_role"], run["offer_batch"], run["offer_token"]) == ("inbox", "B0001", desk["token"])


def test_desk_run_that_loses_the_claim_starts_no_seat(tmp_path, monkeypatch):
    """A cmd_run carrying a wrong or superseded token loses the CAS, marks run.json withdrawn, starts no seat."""
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda cfg, progs: "FEED")
    s, _ = _disk_seated(tmp_path / "eng")
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    with queue.edit(s.store, "inbox") as doc:
        doc["batches"]["B0001"]["desk"] = {"state": "offering", "at": T0 + 901, "token": "other-token",
                                           "refs": {"B0001.1": 1}}
    batch_file = tmp_path / "batch.json"
    _write_json(batch_file, {"format": "desk-batch/1", "batch": "B0001", "source": "engine",
                             "items": [{"ref": "B0001.1", "text": ASK["text"], "program": PROGRAM}]})
    cfg = _make_desk_cfg(tmp_path / "desk")
    called = []
    rc = oc_desk.cmd_run(
        _desk_args("run", "--batch-file", str(batch_file), "--json",
                   "--offer-token", "stale-token", "--offer-role", "inbox", "--offer-batch", "B0001"),
        cfg,
        start_seat=lambda *a, **kw: called.append(1) or {"execution_id": "cc-never"},
        caller_details=_caller(),
        engine_store=s.store,
    )
    assert rc != 0 and called == []
    assert _last_run(s.store)["state"] == "withdrawn"


# ------------------------------------------------------------------ 10. Legacy tokenless offering row at activation

def test_tokenless_offering_row_is_unknown_after_the_claim(tmp_path, monkeypatch):
    """Activation rule: an old token-less `offering` row waits until DESK_CLAIM, then goes `unknown` to primary."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    s, backend = _disk_seated(tmp_path)
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    with queue.edit(s.store, "inbox") as doc:
        doc["batches"]["B0001"]["desk"] = {"state": "offering", "at": T0 + 901}   # no token!
    spawn, calls = _record_spawn()
    assert _advance(s, T0 + 901 + batch.DESK_CLAIM - 1, spawn=spawn) is None
    assert calls == [] and to_primary(backend) == []

    assert _advance(s, T0 + 901 + batch.DESK_CLAIM, spawn=spawn) == "B0001 sent to Manager-Session-341 (delivered)"
    assert calls == []
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["desk"]["state"] == "unknown" and row["desk"]["reconciled"] is True
    assert len(to_primary(backend)) == 1


# ------------------------------------------------------------------ 11. Claim vs withdrawal CAS (both orders)

def test_claim_and_withdrawal_are_one_compare_and_set_and_exactly_one_wins(tmp_path, monkeypatch):
    """Order 1: claim wins → withdrawal CAS fails, batch stays claimed (primary gets nothing).
    Order 2: withdrawal wins → claim CAS fails, primary gets batch."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)

    # Order 1: claim_offer first, then reconciler tries to withdraw offering
    s1, backend1 = _disk_seated(tmp_path / "order1")
    hold(s1, ASK, at=T0)
    assert _advance(s1, T0 + 900) == "B0001 composed (1 item)"
    spawn1, _ = _record_spawn()
    assert _advance(s1, T0 + 901, spawn=spawn1) is None
    desk1 = queue.read(s1.store, "inbox")["batches"]["B0001"]["desk"]
    assert batch.claim_offer(
        s1.store, role="inbox", batch_id="B0001", token=desk1["token"],
        run=RUN, label="Desk-014", session="cc-11111111-1111-4111-8111-111111111111",
        first_input_uuid=str(uuid.uuid4()), accepted_refs=["B0001.1"], now=T0 + 902,
    ) is True
    # Reconciler running at offering timeout sees claimed (younger than DESK_TIMEOUT from claimed_at) → waits!
    assert _advance(s1, T0 + 902 + 10, spawn=spawn1, alive=lambda *a: True) is None
    assert queue.read(s1.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "claimed"
    assert to_primary(backend1) == []

    # Order 2: withdrawal wins first → claim_offer returns False
    s2, backend2 = _disk_seated(tmp_path / "order2")
    hold(s2, ASK, at=T0)
    assert _advance(s2, T0 + 900) == "B0001 composed (1 item)"
    spawn2, _ = _record_spawn()
    assert _advance(s2, T0 + 901, spawn=spawn2) is None
    desk2 = queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]
    assert _advance(s2, T0 + 901 + batch.DESK_CLAIM, spawn=spawn2) == "B0001 sent to Manager-Session-341 (delivered)"
    assert batch.claim_offer(
        s2.store, role="inbox", batch_id="B0001", token=desk2["token"],
        run=RUN, label="Desk-014", session="cc-22222222-2222-4222-8222-222222222222",
        first_input_uuid=str(uuid.uuid4()), accepted_refs=["B0001.1"], now=T0 + 901 + batch.DESK_CLAIM + 1,
    ) is False
    assert queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "unknown"
    assert len(to_primary(backend2)) == 1


# ------------------------------------------------------------------ 13. desk rule & desk finish on withdrawn run refuse

def test_desk_rule_keeps_an_accepted_run_after_a_late_queue_withdrawal(tmp_path, monkeypatch, capsys):
    """An accepted offer is the Desk's own run: `Desk.commit_ruling` transferred the proof durably, so a later
    queue-side withdrawal no longer revokes it. `desk rule` and `desk finish` complete in the database and still
    write nothing to Git. A run whose offer was never accepted is refused by the same gate (acceptance file)."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda cfg, progs: "FEED")
    monkeypatch.setattr(oc_desk.records, "evaluate", lambda *a, **kw: _fake_eval_ok())
    s, _ = _disk_seated(tmp_path / "eng")
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, _ = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    desk = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]
    cfg = _make_desk_cfg(tmp_path / "desk")

    rc = oc_desk.cmd_run(
        _desk_args("run", "--batch-file", str(Path(desk["dir"]) / "batch.json"), "--json",
                   "--offer-token", desk["token"], "--offer-role", "inbox", "--offer-batch", "B0001"),
        cfg,
        start_seat=lambda kind, d, first, **kw: {"execution_id": first(kw["new_execution_id"]()) and kw["new_execution_id"]()},
        caller_details=_caller(),
        engine_store=s.store,
    )
    assert rc == 0
    capsys.readouterr()
    run = _last_run(s.store)
    directory = oc_desk.run_dir(cfg, run["run_id"])

    # Mark the batch row withdrawn
    with queue.edit(s.store, "inbox") as doc:
        doc["batches"]["B0001"]["desk"]["state"] = "withdrawn"
        doc["batches"]["B0001"]["desk"]["reconciled"] = True

    draft_path = directory / "drafts" / "1.yaml"
    draft_path.write_text(formats._dump(_sample_draft("B0001.1")), encoding="utf-8")
    before_head = Repo(Path(cfg["nexus_data"])).head()
    before_rulings = s.store.read("SELECT COUNT(*) FROM desk_rulings")[0][0]
    steered = []

    rc_rule = oc_desk.cmd_rule(
        _desk_args("rule", "--run", run["run_id"], "--file", str(draft_path)),
        cfg,
        caller_details=_caller("desk", run["run_id"]),
        steer_fn=lambda argv, on_dispatch=None: steered.append(argv) or (0, "delivered"),
        ingest=lambda c: {"exit": 0},
        db=object(),
        engine_store=s.store,
    )
    assert rc_rule == 0, capsys.readouterr().out
    assert Repo(Path(cfg["nexus_data"])).head() == before_head
    assert before_rulings == 0 and len(s.store.read("SELECT ruling_id FROM desk_rulings")) == 1
    assert len(steered) == 1 and "--record" in steered[0]

    rc_finish = oc_desk.cmd_finish(
        _desk_args("finish", "--run", run["run_id"]),
        cfg,
        caller_details=_caller("desk", run["run_id"]),
        steer_fn=lambda argv, on_dispatch=None: steered.append(argv) or (0, "delivered"),
        engine_store=s.store,
    )
    assert rc_finish == 0, capsys.readouterr().out
    assert _last_run(s.store, run["run_id"])["state"] == "finished"
    assert len(steered) == 1   # a settled ruling sends once, and finish sends no notice here

    # Hand-started run (offer: None) skips confirm_offer and rules + finishes cleanly without touching any engine store
    cfg_hand = _make_desk_cfg(tmp_path / "hand")
    item_file = tmp_path / "hand_item.md"
    item_file.write_text("Hand-started question.", encoding="utf-8")
    assert oc_desk.cmd_run(
        _desk_args("run", "--item-file", str(item_file), "--program", PROGRAM, "--json"),
        cfg_hand,
        start_seat=lambda kind, d, first, **kw: {"execution_id": "cc-hand"},
        caller_details=_caller(),
    ) == 0
    from engine.desk import Desk

    hand_desk = Desk.open(cfg_hand["engine_store_path"])
    try:
        hand_run = _last_run(hand_desk.store)
        assert hand_run["offer_token"] is None and hand_run["offer_role"] is None
        hand_ref = hand_desk.store.read("SELECT item_ref FROM desk_run_items WHERE run_id=?",
                                        (hand_run["run_id"],))[0][0]
        hand_dir = oc_desk.run_dir(cfg_hand, hand_run["run_id"])
        hand_draft = hand_dir / "drafts" / "1.yaml"
        hand_draft.write_text(formats._dump(_sample_draft(hand_ref)), encoding="utf-8")
        assert oc_desk.cmd_rule(
            _desk_args("rule", "--run", hand_run["run_id"], "--file", str(hand_draft)),
            cfg_hand,
            caller_details=_caller("desk", hand_run["run_id"]),
            steer_fn=lambda argv, on_dispatch=None: (0, "delivered"),
            ingest=lambda c: {"exit": 0},
            db=object(),
        ) == 0
        assert oc_desk.cmd_finish(
            _desk_args("finish", "--run", hand_run["run_id"]),
            cfg_hand,
            caller_details=_caller("desk", hand_run["run_id"]),
            steer_fn=lambda argv, on_dispatch=None: (0, "delivered"),
        ) == 0
        assert _last_run(hand_desk.store, hand_run["run_id"])["state"] == "finished"
    finally:
        hand_desk.close()


# ------------------------------------------------------------------ 14. Dead claimed wrapper asks host receipt, not run.json

def test_claimed_row_with_a_dead_wrapper_asks_the_host_receipt_not_run_json(tmp_path, monkeypatch):
    """Preallocated eid in run.json proves nothing. Dead claimed wrapper queries host receipt:
    - host error → waits, absence count unchanged;
    - two positive absent passes → withdraws to primary;
    - positive accepted receipt → promotes to accepted and settles to Desk."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)

    # (a) Absent twice (with an error in between) → withdrawn
    s, backend = _disk_seated(tmp_path / "absent")
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, _ = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    desk = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]
    eid = "cc-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    mid = str(uuid.uuid4())
    assert batch.claim_offer(
        s.store, role="inbox", batch_id="B0001", token=desk["token"],
        run=RUN, label="Desk-014", session=eid, first_input_uuid=mid,
        accepted_refs=["B0001.1"], now=T0 + 902,
    ) is True
    offer_dir = Path(desk["dir"])
    _write_json(offer_dir / "started", {"pid": 999999, "start": 7, "unit": desk["unit"], "at": T0 + 901})

    # Host unreachable/error → waits without incrementing absent_passes
    queries = []
    assert _advance(s, T0 + 905, spawn=spawn, alive=lambda *a: False,
                    host_receipt=lambda sess, msg: queries.append((sess, msg)) or "error") is None
    assert queries == [(eid, mid)]
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["desk"].get("absent_passes", 0) == 0

    # First positive absent pass → absent_passes == 1, still claimed (not withdrawn yet)
    assert _advance(s, T0 + 910, spawn=spawn, alive=lambda *a: False,
                    host_receipt=lambda sess, msg: "absent") is None
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["desk"]["state"] == "claimed" and row["desk"]["absent_passes"] == 1
    assert to_primary(backend) == []

    # Second positive absent pass → withdrawn to primary, folder removed
    assert _advance(s, T0 + 915, spawn=spawn, alive=lambda *a: False,
                    host_receipt=lambda sess, msg: "absent") == "B0001 sent to Manager-Session-341 (delivered)"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["desk"]["state"] == "withdrawn" and row["desk"]["reconciled"] is True
    assert not offer_dir.exists()

    # (b) Positive accepted receipt → promoted to accepted and settled to Desk
    s2, backend2 = _disk_seated(tmp_path / "accepted")
    hold(s2, ASK, at=T0)
    assert _advance(s2, T0 + 900) == "B0001 composed (1 item)"
    spawn2, _ = _record_spawn()
    assert _advance(s2, T0 + 901, spawn=spawn2) is None
    desk2 = queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]
    assert batch.claim_offer(
        s2.store, role="inbox", batch_id="B0001", token=desk2["token"],
        run=RUN, label="Desk-014", session=eid, first_input_uuid=mid,
        accepted_refs=["B0001.1"], now=T0 + 902,
    ) is True
    offer_dir2 = Path(desk2["dir"])
    _write_json(offer_dir2 / "started", {"pid": 999999, "start": 7, "unit": desk2["unit"], "at": T0 + 901})

    said = _advance(s2, T0 + 905, spawn=spawn2, alive=lambda *a: False,
                    host_receipt=lambda sess, msg: "accepted")
    assert said == f"B0001 with the Desk: all 1 item ({RUN}), none for the primary"
    row2 = queue.read(s2.store, "inbox")["batches"]["B0001"]
    assert row2["state"] == "desk" and row2["desk"]["state"] == "accepted" and row2["desk"]["token"] == desk2["token"]
    assert row2["desk"]["reconciled"] is True and to_primary(backend2) == []
    assert not offer_dir2.exists()


# ------------------------------------------------------------------ 15. Non-zero exit after claim follows the row

def test_nonzero_exit_after_a_claim_follows_the_row(tmp_path, monkeypatch):
    """If the row already moved to `accepted` (or `claimed`), a non-zero exit file never overrides the row."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    s, backend = _disk_seated(tmp_path)
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, _ = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    desk = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]
    eid = "cc-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    mid = str(uuid.uuid4())
    assert batch.claim_offer(
        s.store, role="inbox", batch_id="B0001", token=desk["token"],
        run=RUN, label="Desk-014", session=eid, first_input_uuid=mid,
        accepted_refs=["B0001.1"], now=T0 + 902,
    ) is True
    assert batch.accept_offer(
        s.store, role="inbox", batch_id="B0001", token=desk["token"], run=RUN, now=T0 + 903,
    ) is True

    # Wrapper writes a non-zero exit (e.g. post-accept crash)
    _write_wrapper_result(Path(desk["dir"]), 1, "", "post-launch stderr error")

    said = _advance(s, T0 + 904, spawn=spawn)
    assert said == f"B0001 with the Desk: all 1 item ({RUN}), none for the primary"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["state"] == "desk" and row["desk"]["state"] == "accepted" and row["desk"]["reconciled"] is True
    assert to_primary(backend) == []


# ------------------------------------------------------------------ 16. Orphan offer folders reclaimed hourly

def test_orphan_offer_folders_are_reclaimed(tmp_path, monkeypatch):
    """Hourly housekeeping removes day-old offer folders that no row names, keeping young and referenced ones."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    s, _ = _disk_seated(tmp_path)
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, _ = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    live_token = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["token"]

    root = tmp_path / "engine" / "desk-offers"
    live_dir = root / live_token
    young_orphan = root / "orphan-young"
    old_orphan = root / "orphan-old"
    for folder in (young_orphan, old_orphan):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "batch.json").write_text("{}", encoding="utf-8")

    now = T0 + 910.0
    os.utime(live_dir, (now - 90_000, now - 90_000))      # >1 day old, STILL named by row → keep!
    os.utime(young_orphan, (now - 3_600, now - 3_600))   # 1 hour old, unnamed → keep!
    os.utime(old_orphan, (now - 90_000, now - 90_000))   # >1 day old, unnamed → remove!

    s.housekeeping(now=now)
    assert live_dir.exists()
    assert young_orphan.exists()
    assert not old_orphan.exists()

    # Keeper's stepped hourly scheduler also runs `seats:offers` in its own isolated pass.
    keeper_orphan = root / "orphan-keeper"
    keeper_orphan.mkdir(parents=True, exist_ok=True)
    (keeper_orphan / "batch.json").write_text("{}", encoding="utf-8")
    os.utime(keeper_orphan, (now - 90_000, now - 90_000))
    k = keeper(s, seats={"batch": {"spawn": spawn, "alive": lambda *a: True, "stop_unit": lambda *a: None}})
    for step_i in range(len(k._hk_slots) + 2):
        k.run_pass(now + step_i * 5)
    assert live_dir.exists()
    assert young_orphan.exists()
    assert not keeper_orphan.exists()


# ------------------------------------------------------------------ 17. Round-2 (1): accepted + token preserved

def test_round2_1_normal_launch_reconcile_preserves_accepted_and_token_for_rule_drain_and_finish(tmp_path, monkeypatch):
    """Round-2 (1): normal launch transitions claimed -> accepted; reconcile_offers settles taken items while
    preserving desk.state == 'accepted', desk.token == T, and desk.run == run_id; subsequent desk rule,
    gitwriter.drain confirm_offer, and desk finish all succeed."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda cfg, progs: "FEED")
    monkeypatch.setattr(oc_desk.records, "evaluate", lambda *a, **kw: _fake_eval_ok())
    s, backend = _disk_seated(tmp_path / "eng")
    ask, = hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, _ = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    desk = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]
    token = desk["token"]
    offer_dir = Path(desk["dir"])

    cfg = _make_desk_cfg(tmp_path / "desk")
    seen_start: list[dict] = []

    def fake_start_seat(kind, d, first, **kw):
        eid = kw["new_execution_id"]()
        first(eid)
        seen_start.append({"eid": eid, "message_uuid": kw.get("message_uuid")})
        return {"execution_id": eid, "message_uuid": kw.get("message_uuid")}

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = oc_desk.cmd_run(
            _desk_args("run", "--batch-file", str(offer_dir / "batch.json"), "--json",
                       "--offer-token", token, "--offer-role", "inbox", "--offer-batch", "B0001"),
            cfg, start_seat=fake_start_seat, caller_details=_caller(), engine_store=s.store,
        )
    assert rc == 0
    assert len(seen_start) == 1 and seen_start[0]["message_uuid"]
    run = _last_run(s.store)
    directory = oc_desk.run_dir(cfg, run["run_id"])
    assert (run["offer_role"], run["offer_batch"], run["offer_token"]) == ("inbox", "B0001", token)
    assert run["first_input_uuid"] == seen_start[0]["message_uuid"]
    _write_wrapper_result(offer_dir, rc, out.getvalue())

    # Reconcile settles the batch to Desk while preserving accepted, token, and run
    said = _advance(s, T0 + 902, spawn=spawn)
    assert said == f"B0001 with the Desk: all 1 item ({run['run_id']}), none for the primary"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert (row["state"], row["desk"]["state"], row["desk"]["token"], row["desk"]["run"], row["desk"]["reconciled"]) == (
        "desk", "accepted", token, run["run_id"], True)
    assert queue.read(s.store, "inbox")["items"][str(ask)]["state"] == "desk"

    # Subsequent confirm_offer (the offer proof Seat keeps) succeeds
    assert batch.confirm_offer(s.store, {"role": run["offer_role"], "batch": run["offer_batch"],
                                        "token": run["offer_token"], "run": run["run_id"]}) == "ok"

    # Subsequent desk rule and desk finish both succeed
    draft_path = directory / "drafts" / "1.yaml"
    draft_path.write_text(formats._dump(_sample_draft("B0001.1")), encoding="utf-8")
    assert oc_desk.cmd_rule(
        _desk_args("rule", "--run", run["run_id"], "--file", str(draft_path)),
        cfg,
        caller_details=_caller("desk", run["run_id"]),
        steer_fn=lambda argv, on_dispatch=None: (0, "delivered"),
        ingest=lambda c: {"exit": 0},
        db=object(),
        engine_store=s.store,
    ) == 0
    assert oc_desk.cmd_finish(
        _desk_args("finish", "--run", run["run_id"]),
        cfg,
        caller_details=_caller("desk", run["run_id"]),
        steer_fn=lambda argv, on_dispatch=None: (0, "delivered"),
        engine_store=s.store,
    ) == 0
    assert _last_run(s.store, run["run_id"])["state"] == "finished"


# ------------------------------------------------------------------ 18. Round-2 (2): live hung claimed wrapper past DESK_TIMEOUT

def test_round2_2_live_hung_claimed_wrapper_past_timeout_checks_host_receipt_and_stops_unit(tmp_path, monkeypatch):
    """Round-2 (2): live hung claimed wrapper past DESK_TIMEOUT checks host receipt:
    (a) accepted -> promotes to accepted, settles to Desk, stops unit, removes folder;
    (b) absent -> stops hung unit by name, retains folder; then two absent passes with unit inactive withdraw to primary;
    (c) timeout counts from claimed_at, not offering at."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    eid = "cc-cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    mid = str(uuid.uuid4())

    # (a) Hung claimed wrapper whose host receipt IS accepted
    s1, backend1 = _disk_seated(tmp_path / "hung_accepted")
    hold(s1, ASK, at=T0)
    assert _advance(s1, T0 + 900) == "B0001 composed (1 item)"
    spawn1, _ = _record_spawn()
    assert _advance(s1, T0 + 901, spawn=spawn1) is None
    desk1 = queue.read(s1.store, "inbox")["batches"]["B0001"]["desk"]
    claimed_at = T0 + 950.0   # claimed 49s after offering
    assert batch.claim_offer(
        s1.store, role="inbox", batch_id="B0001", token=desk1["token"],
        run=RUN, label="Desk-014", session=eid, first_input_uuid=mid,
        accepted_refs=["B0001.1"], now=claimed_at,
    ) is True
    offer_dir1 = Path(desk1["dir"])
    _write_json(offer_dir1 / "started", {"pid": 999999, "start": 11, "unit": desk1["unit"], "at": T0 + 901})

    stopped1: list[str] = []
    # Past offering + DESK_TIMEOUT, but younger than claimed_at + DESK_TIMEOUT → still waits!
    assert _advance(s1, T0 + 901 + batch.DESK_TIMEOUT + 10, spawn=spawn1,
                    alive=lambda *a: True,
                    stop_unit=lambda u, *a: stopped1.append(u),
                    host_receipt=lambda *a: (_ for _ in ()).throw(AssertionError("too early"))) is None
    assert stopped1 == []

    # At claimed_at + DESK_TIMEOUT with host confirming acceptance → accepted + unit stopped + folder removed
    said1 = _advance(s1, claimed_at + batch.DESK_TIMEOUT, spawn=spawn1,
                     alive=lambda *a: True,
                     stop_unit=lambda u, *a: stopped1.append(u),
                     host_receipt=lambda sess, msg: "accepted")
    assert said1 == f"B0001 with the Desk: all 1 item ({RUN}), none for the primary"
    assert stopped1 == [f"oc-desk-offer-{desk1['token']}"]
    row1 = queue.read(s1.store, "inbox")["batches"]["B0001"]
    assert row1["desk"]["state"] == "accepted" and row1["desk"]["token"] == desk1["token"] and row1["desk"]["reconciled"] is True
    assert not offer_dir1.exists() and to_primary(backend1) == []

    # (b) Hung claimed wrapper whose host receipt is absent → stop unit, retain folder, then two inactive absent passes withdraw
    s2, backend2 = _disk_seated(tmp_path / "hung_absent")
    hold(s2, ASK, at=T0)
    assert _advance(s2, T0 + 900) == "B0001 composed (1 item)"
    spawn2, _ = _record_spawn()
    assert _advance(s2, T0 + 901, spawn=spawn2) is None
    desk2 = queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]
    assert batch.claim_offer(
        s2.store, role="inbox", batch_id="B0001", token=desk2["token"],
        run=RUN, label="Desk-014", session=eid, first_input_uuid=mid,
        accepted_refs=["B0001.1"], now=T0 + 902,
    ) is True
    offer_dir2 = Path(desk2["dir"])
    _write_json(offer_dir2 / "started", {"pid": 999999, "start": 12, "unit": desk2["unit"], "at": T0 + 901})

    unit_live = [True]
    stopped2: list[str] = []

    def stop2(u, *a):
        stopped2.append(u)
        unit_live[0] = False

    # Pass 1 at timeout: wrapper is live → stops unit, retains folder, does NOT withdraw yet
    assert _advance(s2, T0 + 902 + batch.DESK_TIMEOUT, spawn=spawn2,
                    alive=lambda *a: unit_live[0], stop_unit=stop2,
                    host_receipt=lambda sess, msg: "absent") is None
    assert stopped2 == [f"oc-desk-offer-{desk2['token']}"]
    assert offer_dir2.exists()   # folder retained until dead-wrapper check settles
    assert queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "claimed"
    assert queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"].get("absent_passes", 0) == 0

    # Pass 2 (unit now inactive): 1st positive absent read → absent_passes == 1
    assert _advance(s2, T0 + 902 + batch.DESK_TIMEOUT + 5, spawn=spawn2,
                    alive=lambda *a: unit_live[0], stop_unit=stop2,
                    host_receipt=lambda sess, msg: "absent") is None
    assert queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]["absent_passes"] == 1
    assert to_primary(backend2) == []

    # Pass 3 (unit still inactive): 2nd positive absent read → withdrawn to primary, folder removed
    assert _advance(s2, T0 + 902 + batch.DESK_TIMEOUT + 10, spawn=spawn2,
                    alive=lambda *a: unit_live[0], stop_unit=stop2,
                    host_receipt=lambda sess, msg: "absent") == "B0001 sent to Manager-Session-341 (delivered)"
    row2 = queue.read(s2.store, "inbox")["batches"]["B0001"]
    assert row2["desk"]["state"] == "withdrawn" and row2["desk"]["reconciled"] is True
    assert not offer_dir2.exists() and len(to_primary(backend2)) == 1


# ------------------------------------------------------------------ 19. Round-2 (3): withdrawal CAS vs confirm_offer in both orders

def test_round2_3_withdrawal_cas_vs_confirm_offer_serialized_in_both_orders(tmp_path, monkeypatch):
    """Round-2 (3): withdrawal CAS vs confirm_offer serialized in queue.edit in both orders:
    (a) withdrawal first -> queued S10 rule request's offer gets 'withdrawn' from confirm_offer (zero commit/Send);
    (b) confirm_offer first -> promotes claimed -> accepted; withdrawal CAS fails and primary gets no Desk items."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    eid = "cc-dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    mid = str(uuid.uuid4())

    # (a) Withdrawal wins first → confirm_offer returns 'withdrawn'
    s1, backend1 = _disk_seated(tmp_path / "withdraw_first")
    hold(s1, ASK, at=T0)
    assert _advance(s1, T0 + 900) == "B0001 composed (1 item)"
    spawn1, _ = _record_spawn()
    assert _advance(s1, T0 + 901, spawn=spawn1) is None
    desk1 = queue.read(s1.store, "inbox")["batches"]["B0001"]["desk"]
    offer1 = {"role": "inbox", "batch": "B0001", "token": desk1["token"], "run": RUN}
    assert batch.claim_offer(
        s1.store, role="inbox", batch_id="B0001", token=desk1["token"],
        run=RUN, label="Desk-014", session=eid, first_input_uuid=mid,
        accepted_refs=["B0001.1"], now=T0 + 902,
    ) is True
    _write_json(Path(desk1["dir"]) / "started", {"pid": 999999, "start": 1, "unit": desk1["unit"], "at": T0 + 901})

    # Two inactive absent passes withdraw the batch to primary
    assert _advance(s1, T0 + 905, spawn=spawn1, alive=lambda *a: False, host_receipt=lambda *a: "absent") is None
    assert _advance(s1, T0 + 910, spawn=spawn1, alive=lambda *a: False, host_receipt=lambda *a: "absent") == \
        "B0001 sent to Manager-Session-341 (delivered)"
    assert queue.read(s1.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "withdrawn"

    # A queued S10 rule request carrying `offer1` now calls batch.confirm_offer → 'withdrawn'!
    assert batch.confirm_offer(s1.store, offer1) == "withdrawn"
    assert queue.read(s1.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "withdrawn"

    # (b) confirm_offer wins in the gap between host receipt read ('absent') and withdrawal CAS!
    s2, backend2 = _disk_seated(tmp_path / "confirm_first")
    hold(s2, ASK, at=T0)
    assert _advance(s2, T0 + 900) == "B0001 composed (1 item)"
    spawn2, _ = _record_spawn()
    assert _advance(s2, T0 + 901, spawn=spawn2) is None
    desk2 = queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]
    offer2 = {"role": "inbox", "batch": "B0001", "token": desk2["token"], "run": RUN}
    assert batch.claim_offer(
        s2.store, role="inbox", batch_id="B0001", token=desk2["token"],
        run=RUN, label="Desk-014", session=eid, first_input_uuid=mid,
        accepted_refs=["B0001.1"], now=T0 + 902,
    ) is True
    _write_json(Path(desk2["dir"]) / "started", {"pid": 999999, "start": 2, "unit": desk2["unit"], "at": T0 + 901})

    # Pass 1: 1st absent pass -> absent_passes == 1
    assert _advance(s2, T0 + 905, spawn=spawn2, alive=lambda *a: False, host_receipt=lambda *a: "absent") is None
    assert queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]["absent_passes"] == 1

    # Pass 2: right after host_receipt answers 'absent' (before withdrawal's queue.edit),
    # a concurrent S10 drain / desk rule calls confirm_offer → atomically promotes claimed -> accepted!
    def racing_receipt(sess, msg):
        assert batch.confirm_offer(s2.store, offer2, now=T0 + 909) == "ok"
        assert queue.read(s2.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "accepted"
        return "absent"

    said2 = _advance(s2, T0 + 910, spawn=spawn2, alive=lambda *a: False, host_receipt=racing_receipt)
    # Withdrawal CAS failed; reconciler settled the batch as accepted to Desk; primary gets NO Desk items!
    assert said2 == f"B0001 with the Desk: all 1 item ({RUN}), none for the primary"
    row2 = queue.read(s2.store, "inbox")["batches"]["B0001"]
    assert row2["state"] == "desk" and row2["desk"]["state"] == "accepted" and row2["desk"]["token"] == desk2["token"]
    assert row2["desk"]["reconciled"] is True
    assert to_primary(backend2) == []
    assert batch.confirm_offer(s2.store, offer2) == "ok"


def test_wrapper_writes_started_stdout_stderr_and_exit_atomically(tmp_path, monkeypatch):
    """End-to-end check of offer_wrapper.py: writes started, runs launcher with offer flags, writes stdout/stderr/exit."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    fake_oc = tmp_path / "fake_oc.sh"
    fake_oc.write_text(
        '#!/usr/bin/env bash\n'
        'echo "ARGS:$*" >&2\n'
        'echo \'{"format":"desk-run/1","run":"DK-TEST","desk":"Desk-001","session":"cc-1","state":"running","batch":"B0001","items":[{"ref":"B0001.1","accepted":true}]}\'\n'
        'exit 0\n',
        encoding="utf-8",
    )
    fake_oc.chmod(0o755)
    offer_dir = tmp_path / "offer"
    batch_file = offer_dir / "batch.json"
    _write_json(batch_file, {"format": "desk-batch/1", "batch": "B0001", "items": []})
    done = subprocess.run(
        [sys.executable, batch.WRAPPER, "--dir", str(offer_dir), "--batch-file", str(batch_file),
         "--offer-token", "tok-123", "--offer-role", "inbox", "--offer-batch", "B0001",
         "--unit", "oc-desk-offer-tok-123", "--launcher", str(fake_oc)],
        capture_output=True, text=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    started = json.loads((offer_dir / "started").read_text(encoding="utf-8"))
    exit_info = json.loads((offer_dir / "exit").read_text(encoding="utf-8"))
    stdout = (offer_dir / "stdout").read_text(encoding="utf-8")
    stderr = (offer_dir / "stderr").read_text(encoding="utf-8")
    assert isinstance(started["pid"], int) and started["start"] is not None
    assert exit_info["code"] == 0
    assert '"format":"desk-run/1"' in stdout
    assert "--offer-token tok-123 --offer-role inbox --offer-batch B0001" in stderr


# ------------------------------------------------------------------ D-2 Chain 1 r1 · WO-3 canonical JSON envelope

def test_wo3_cmd_run_json_emits_canonical_desk_run_1_envelope(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda _cfg, _programs: "FEED")
    at = "2026-12-07T12:00:00Z"

    def run_json(words, cfg, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = oc_desk.cmd_run(_desk_args(*words), cfg, caller_details=_caller(), **kwargs)
        return rc, out.getvalue()

    # (a) normal hand start: a canonical desk-run/1 record, classified accepted.
    cfg = _make_desk_cfg(tmp_path / "hand")
    hand_batch = tmp_path / "hand.json"
    _write_json(hand_batch, {"format": "desk-batch/1", "batch": "B0001", "source": "hand",
                             "items": [{"ref": "B0001.1", "text": "Question?", "program": PROGRAM,
                                        "sender": "Conductor", "at": at}]})
    rc, out = run_json(("run", "--batch-file", str(hand_batch), "--json"), cfg,
                       start_seat=lambda kind, d, first, **kw: {"execution_id": "cc-hand"})
    assert rc == 0
    record = batch._desk_record(out)
    assert record and record["format"] == "desk-run/1" and record["state"] == "running"
    outcome = batch._outcome(rc, out, "", {"B0001.1": 1})
    assert outcome["state"] == "accepted" and outcome["items"] == [1]

    # (a) normal offered start: the same envelope and an accepted outcome.
    s, _backend = _disk_seated(tmp_path / "offered")
    hold(s, ASK, at=T0)
    assert _advance(s, T0 + 900) == "B0001 composed (1 item)"
    spawn, _ = _record_spawn()
    assert _advance(s, T0 + 901, spawn=spawn) is None
    offered = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]

    def start_offered(kind, d, first, **kw):
        eid = kw["new_execution_id"]()
        first(eid)
        return {"execution_id": eid}

    rc, out = run_json(("run", "--batch-file", str(Path(offered["dir"]) / "batch.json"), "--json",
                        "--offer-token", offered["token"], "--offer-role", "inbox", "--offer-batch", "B0001"),
                       _make_desk_cfg(tmp_path / "offered-cfg"), start_seat=start_offered,
                       engine_store=s.store)
    assert rc == 0
    record = batch._desk_record(out)
    assert record and record["format"] == "desk-run/1" and record["state"] == "running"
    outcome = batch._outcome(rc, out, "", {"B0001.1": 1})
    assert outcome["state"] == "accepted" and outcome["items"] == [1]

    # (b) claim_offer returns "none": exit 0, none accepted (never failed).
    s2, _ = _disk_seated(tmp_path / "none")
    hold(s2, ASK, at=T0)
    assert _advance(s2, T0 + 900) == "B0001 composed (1 item)"
    with queue.edit(s2.store, "inbox") as doc:
        doc["batches"]["B0001"]["desk"] = {"state": "offering", "token": "wo3-none",
                                           "refs": {"B0001.1": 1}}
    none_batch = tmp_path / "none.json"
    _write_json(none_batch, {"format": "desk-batch/1", "batch": "B0001", "source": "engine",
                             "items": [{"ref": "B0001.9", "text": "Question?", "program": PROGRAM,
                                        "sender": "Conductor", "at": at}]})
    started = []
    rc, out = run_json(("run", "--batch-file", str(none_batch), "--json", "--offer-token", "wo3-none",
                        "--offer-role", "inbox", "--offer-batch", "B0001"),
                       _make_desk_cfg(tmp_path / "none-cfg"),
                       start_seat=lambda *a, **kw: started.append(1) or {"execution_id": "cc-never"},
                       engine_store=s2.store)
    assert rc == 0 and started == []
    record = batch._desk_record(out)
    assert record and record["format"] == "desk-run/1" and record["state"] == "none accepted"
    outcome = batch._outcome(rc, out, "", {"B0001.1": 1})
    assert outcome["state"] == "none accepted"

    # (c) SeatError exit 3: a record with why, classified not started.
    from oc_claude import SeatError
    s3, _ = _disk_seated(tmp_path / "seaterror")
    hold(s3, ASK, at=T0)
    assert _advance(s3, T0 + 900) == "B0001 composed (1 item)"
    with queue.edit(s3.store, "inbox") as doc:
        doc["batches"]["B0001"]["desk"] = {"state": "offering", "token": "wo3-quota",
                                           "refs": {"B0001.1": 1}}
    quota_batch = tmp_path / "quota.json"
    _write_json(quota_batch, {"format": "desk-batch/1", "batch": "B0001", "source": "engine",
                              "items": [{"ref": "B0001.1", "text": ASK["text"], "program": PROGRAM,
                                         "sender": "Conductor", "at": at}]})
    rc, out = run_json(("run", "--batch-file", str(quota_batch), "--json", "--offer-token", "wo3-quota",
                        "--offer-role", "inbox", "--offer-batch", "B0001"),
                       _make_desk_cfg(tmp_path / "quota-cfg"),
                       start_seat=lambda *a, **kw: (_ for _ in ()).throw(SeatError("No quota.")),
                       engine_store=s3.store)
    assert rc == 3
    record = batch._desk_record(out)
    assert record and record["format"] == "desk-run/1" and record["why"]
    outcome = batch._outcome(rc, out, "", {"B0001.1": 1})
    assert outcome["state"] == "not started"

    # (d) all-role-target early exit: exit 0, none accepted with the item's why preserved.
    role_batch = tmp_path / "role.json"
    _write_json(role_batch, {"format": "desk-batch/1", "batch": "B0001",
                             "items": [{**TO_ALLOCATOR, "ref": "B0001.1", "at": at}]})
    rc, out = run_json(("run", "--batch-file", str(role_batch), "--json", "--offer-token", "wo3-role",
                        "--offer-role", "inbox", "--offer-batch", "B0001"),
                       _make_desk_cfg(tmp_path / "role-cfg"))
    assert rc == 0
    record = batch._desk_record(out)
    assert record and record["format"] == "desk-run/1" and record["state"] == "none accepted"
    entry = record["items"][0]
    assert entry["ref"] == "B0001.1" and entry["accepted"] is False and "role target" in entry["why"]
    outcome = batch._outcome(rc, out, "", {"B0001.1": 1})
    assert outcome["state"] == "none accepted" and "role target" in outcome["why"]
