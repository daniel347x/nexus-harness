"""Range 2B real-owner tests for Mail.step Step 2 program-blocked: notices and shared
resolve_sender_notice_target consumption ([ap:TDTYRZ] rev 4 §3.2 / R2.4).

Exercises real Store / Room / Mail / MailWorker / sessions / messages owners with zero
SQLite mocks or caller doubles:
- Exact two-clause trigger across all four normative sender/holder cases
- Zero duplicate notices and zero write-transaction churn after snapshot precheck
- Exclusions: wake not due, superseded rows, standing seats, non-eligible kinds, warm sender,
  sealed/null-lifecycle programs, and open delivery-aware Neon holders (next-pause / queue)
- Transactional revalidation on races between read snapshot and Store.write('state')
- Preservation of original waiting mail, successor startup M1 gate, and uncovered passed carry
- Delegation of direct-session session-closed: returns to state_messages.resolve_sender_notice_target
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path
import sys
from typing import Any

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_SCRIPTS_DIR))

from engine import state as state_pkg  # noqa: E402
from engine.msg import store as msg_store, worker  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import (  # noqa: E402
    CoreExtensions,
    cutover,
    messages as state_messages,
    process as state_process,
    sessions as state_sessions,
)
from engine.store import Store  # noqa: E402

_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "anthropic", "provider": "anthropic"},
        "openai/gpt-6-sol": {"family": "openai", "provider": "openai"},
        "google/gemini-4-neon": {"family": "google", "provider": "google"},
    },
    "ladders": {},
}


def _empty_exts() -> CoreExtensions:
    return CoreExtensions(hooks={}, store_modules={}, contexts={}, pieces=())


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _setup_fake_proc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    alive_pids: tuple[tuple[int, int], ...] = ((7701, 8801),),
    boot_id: str = "boot-r2b-1",
) -> str:
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir(exist_ok=True)
    fake_boot = tmp_path / "boot_id"
    fake_boot.write_text(boot_id + "\n", encoding="utf-8")
    for pid, pid_start in alive_pids:
        pdir = fake_proc / str(pid)
        pdir.mkdir(exist_ok=True)
        stat_line = f"{pid} (agent) S " + "0 " * 18 + f"{pid_start}\n"
        (pdir / "stat").write_text(stat_line, encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", fake_proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", fake_boot)
    return boot_id


def _open_store(tmp_path: Path, name: str = "r2b.sqlite3") -> Store:
    store = Store.open(tmp_path / name, create=True)
    for _schema_name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        ensure_fn(store)
    return store


def _seed_program(
    store: Store,
    prog_id: str,
    *,
    kind: str = "full",
    lifecycle: str | None = "open",
    title: str = "Range 2B Program",
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle)
               VALUES (?, ?, ?, 900.0, 'ses_seed', '[]', ?)""",
            (prog_id, kind, title, lifecycle),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    seat_input: int | None = None,
    covered_seq: int = 0,
    close_requested_at: float | None = None,
    generation: int | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
) -> dict[str, str]:
    eff_gen = generation if generation is not None else (1 if engine in ("claude", "antigravity") else None)
    secret = f"sec-{sid}" if engine in ("claude", "antigravity") else None
    bhash = _sha256(secret) if secret else None
    run_dir = "/tmp/run-r2b" if engine in ("claude", "antigravity") else None

    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                generation, pid, pid_start, boot_id, binding_sha256, run_dir,
                seat, seat_number, holds_seat, seat_input, covered_seq,
                started_at, close_requested_at, program_kind, close_on_done
            ) VALUES (?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 900.0, ?, ?, 0)""",
            (
                sid,
                engine,
                program,
                role,
                eff_gen,
                pid,
                pid_start,
                boot_id,
                bhash,
                run_dir,
                seat,
                seat_number,
                holds_seat,
                seat_input,
                covered_seq,
                close_requested_at,
                "program" if program else "freestanding",
            ),
        )

    if engine == "claude":
        return {
            "CC_CONTEXT_EXECUTION_ID": sid,
            "CC_CONTEXT_GENERATION": str(eff_gen or 1),
            "CC_CONTEXT_BINDING": secret or "",
        }
    if engine == "antigravity":
        return {
            "AGY_CONTEXT_EXECUTION_ID": sid,
            "AGY_CONTEXT_GENERATION": str(eff_gen or 1),
            "AGY_CONTEXT_BINDING": secret or "",
        }
    return {"OPENCODE_SESSION_ID": sid}


def _seed_passed_seat_input(
    store: Store,
    sid: str,
    to_addr: str,
    *,
    key: str,
    replied_at: float | None = 950.0,
) -> int:
    with store.write("state") as tx:
        m1, _ = state_messages.insert_message(
            tx,
            key=key,
            kind="steer",
            sender="engine",
            to=to_addr,
            body="M1 startup",
            delivery="steer",
            now=910.0,
        )
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = ?, generation = 1, "
            "passed_seq = 1, passed_at = 911.0, replied_at = ? WHERE id = ?",
            (sid, replied_at, m1["id"]),
        )
        tx.execute("UPDATE sessions SET seat_input = ? WHERE id = ?", (m1["id"], sid))
    return int(m1["id"])


def _insert_waiting(
    store: Store,
    *,
    key: str,
    kind: str = "steer",
    sender: str | None,
    to: str,
    body: str = "body",
    delivery: str = "steer",
    wake: str = "now",
    created_at: float = 1010.0,
    reply_to: int | None = None,
    supersedes: int | None = None,
    door: str | None = None,
) -> int:
    with store.write("state") as tx:
        row, _ = state_messages.insert_message(
            tx,
            key=key,
            kind=kind,
            sender=sender,
            to=to,
            body=body,
            delivery=delivery,
            wake=wake,
            reply_to=reply_to,
            supersedes=supersedes,
            door=door,
            now=created_at,
        )
    return int(row["id"])


def _run_step(
    store: Store,
    tmp_path: Path,
    *,
    now: float = 1050.0,
    read_proc: Any = None,
) -> dict[str, Any]:
    return Mail(store, clock=lambda: now).step(
        halt_lock_path=tmp_path / "no-halt.lock",
        launch_unit=lambda _cmd: None,
        read_proc=(lambda *_a, **_kw: "alive") if read_proc is None else read_proc,
        exts=_empty_exts(),
        catalog=_CATALOG,
    )


def _count_writes(store: Store) -> tuple[list[Any], Any]:
    calls: list[Any] = []
    orig_write = store.write

    @contextmanager
    def _counting_write(modules: Any):
        calls.append(modules)
        with orig_write(modules) as tx:
            yield tx

    return calls, _counting_write


# ------------------------------------------------------------------ Import sanity


def test_worktree_import_origins() -> None:
    """Prove tests execute strictly against this checkout's own engine modules."""
    for mod in (msg_store, worker, state_messages, state_sessions):
        mod_path = Path(mod.__file__).resolve()
        assert mod_path.is_relative_to(_SCRIPTS_DIR), f"{mod.__name__} imported from {mod_path}"


# ------------------------------------------------------------------ R2.4 Core 4 cases + idempotence


def test_mail_step_program_blocked_notice_rules_and_idempotence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2.4: Exact two-clause trigger across all 4 normative sender/holder cases,
    no_holder behavior, self-loop exclusion via resolve_sender_notice_target,
    unchanged waiting mail, and zero write-tx churn once the notice exists."""
    _setup_fake_proc(tmp_path, monkeypatch)
    store = _open_store(tmp_path, "r24_core.sqlite3")
    try:
        # Open primary Manager (holds role:primary)
        _seed_session(
            store,
            "ses_pri_open",
            engine="opencode",
            role="manager",
            seat="role:primary",
            seat_number=500,
            holds_seat=1,
        )
        _seed_passed_seat_input(store, "ses_pri_open", "role:primary", key="m1:pri_open")

        # Case 1 & 2 program: already-closed Conductor (close_requested_at=1000.0 < created_at=1010.0)
        _seed_program(store, "[ap:R24P1]", lifecycle="open")
        _seed_session(
            store,
            "ses_cond_p1",
            engine="opencode",
            role="conductor",
            program="[ap:R24P1]",
            seat="program:[ap:R24P1]",
            seat_number=1,
            holds_seat=1,
            close_requested_at=1000.0,
        )
        m_case1 = _insert_waiting(
            store,
            key="r24:c1",
            kind="steer",
            sender="ses_pri_open",
            to="program:[ap:R24P1]",
            body="Dan's ruling on P1",
            created_at=1010.0,
        )

        # Case 4d/4e program: open program with NO holder
        _seed_program(store, "[ap:R24P4]", lifecycle="open")
        m_noh_open_pri = _insert_waiting(
            store,
            key="r24:noh_open_pri",
            kind="steer",
            sender="ses_pri_open",
            to="program:[ap:R24P4]",
            body="Open primary sent to unheld P4",
            created_at=1010.0,
        )

        # --- Sub-case 1: open role:primary sent to ALREADY-closed P1 (and unheld P4) -> ZERO notices & ZERO write tx!
        write_calls, counting_write = _count_writes(store)
        monkeypatch.setattr(store, "write", counting_write)
        res1 = _run_step(store, tmp_path, now=1015.0)
        monkeypatch.undo()
        assert res1["errors"] == []
        assert write_calls == []
        assert store.read("SELECT key FROM messages WHERE key LIKE 'program-blocked:%'") == []
        room = Room.over(store)
        assert room.message(m_case1)["data"]["state"] == "waiting"
        assert room.message(m_noh_open_pri)["data"]["state"] == "waiting"

        # --- Sub-case 3: open role:primary sends to OPEN P2 and P2B, THEN holders close at (>=) created_at!
        _seed_program(store, "[ap:R24P2]", lifecycle="open")
        _seed_session(
            store,
            "ses_cond_p2",
            engine="opencode",
            role="conductor",
            program="[ap:R24P2]",
            seat="program:[ap:R24P2]",
            seat_number=1,
            holds_seat=1,
            close_requested_at=None,
        )
        m_case3_eq = _insert_waiting(
            store,
            key="r24:c3_eq",
            kind="steer",
            sender="ses_pri_open",
            to="program:[ap:R24P2]",
            body="Ruling accepted at exact close timestamp",
            created_at=1020.0,
        )
        _seed_program(store, "[ap:R24P2B]", lifecycle="open")
        _seed_session(
            store,
            "ses_cond_p2b",
            engine="opencode",
            role="conductor",
            program="[ap:R24P2B]",
            seat="program:[ap:R24P2B]",
            seat_number=1,
            holds_seat=1,
            close_requested_at=None,
        )
        m_case3_after = _insert_waiting(
            store,
            key="r24:c3_after",
            kind="ask",
            sender="ses_pri_open",
            to="program:[ap:R24P2B]",
            body="Ask accepted before close (e.g. passing->refused->waiting race)",
            created_at=1020.0,
        )
        # Holders close AT (1020.0) and AFTER (1025.0) message creation while ses_pri_open is STILL open!
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET close_requested_at = 1020.0 WHERE id = 'ses_cond_p2'")
            tx.execute("UPDATE sessions SET close_requested_at = 1025.0 WHERE id = 'ses_cond_p2b'")

        res3 = _run_step(store, tmp_path, now=1030.0)
        assert res3["errors"] == []
        notices_after_3 = {
            r["key"]: dict(r)
            for r in store.read("SELECT * FROM messages WHERE key LIKE 'program-blocked:%' ORDER BY id ASC")
        }
        k3_eq = f"program-blocked:{m_case3_eq}:ses_cond_p2:role:primary"
        k3_after = f"program-blocked:{m_case3_after}:ses_cond_p2b:role:primary"
        assert set(notices_after_3) == {k3_eq, k3_after}
        # Verify exact metadata and body contract
        n_eq = notices_after_3[k3_eq]
        assert n_eq["sender"] == "engine"
        assert n_eq["kind"] == "notice"
        assert n_eq["to"] == "role:primary"
        assert n_eq["delivery"] == "steer"
        assert n_eq["wake"] == "now"
        assert f"M-{m_case3_eq}" in n_eq["body"]
        assert "steer" in n_eq["body"]
        assert "program:[ap:R24P2]" in n_eq["body"]
        assert "holder_closed" in n_eq["body"] and "ses_cond_p2" in n_eq["body"]
        assert 'stored (waiting), NOT delivered; resume required (oc.sh launch "[ap:R24P2]" --resume ...)' in n_eq["body"]
        assert "deliver automatically after successor startup" in n_eq["body"]

        n_after = notices_after_3[k3_after]
        assert f"M-{m_case3_after}" in n_after["body"] and "ask" in n_after["body"]
        assert "program:[ap:R24P2B]" in n_after["body"] and "ses_cond_p2b" in n_after["body"]

        # Original messages strictly unchanged in state='waiting' (and Case 1 / P4 STILL have zero notices!)
        assert room.message(m_case3_eq)["data"]["state"] == "waiting"
        assert room.message(m_case3_after)["data"]["state"] == "waiting"
        assert room.message(m_case1)["data"]["state"] == "waiting"

        # Repeat Mail.step -> ZERO write transactions opened (snapshot precheck hits UNIQUE idx_messages_key)!
        write_calls_3b, counting_write_3b = _count_writes(store)
        monkeypatch.setattr(store, "write", counting_write_3b)
        res3b = _run_step(store, tmp_path, now=1035.0)
        monkeypatch.undo()
        assert res3b["errors"] == []
        assert write_calls_3b == []
        assert len(store.read("SELECT id FROM messages WHERE key LIKE 'program-blocked:%'")) == 2

        # --- Sub-case 2: ses_pri_open now closes (handover) while m_case1 & m_noh_open_pri are still waiting!
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET close_requested_at = 1040.0 WHERE id = 'ses_pri_open'")

        res2 = _run_step(store, tmp_path, now=1045.0)
        assert res2["errors"] == []
        notices_after_2 = {
            r["key"]: dict(r)
            for r in store.read("SELECT * FROM messages WHERE key LIKE 'program-blocked:%' ORDER BY id ASC")
        }
        k1 = f"program-blocked:{m_case1}:ses_cond_p1:role:primary"
        k4_pri = f"program-blocked:{m_noh_open_pri}:no-holder:role:primary"
        assert set(notices_after_2) == {k3_eq, k3_after, k1, k4_pri}
        assert "holder_closed" in notices_after_2[k1]["body"] and "ses_cond_p1" in notices_after_2[k1]["body"]
        assert "no_holder" in notices_after_2[k4_pri]["body"]
        assert 'stored (waiting), NOT delivered; resume required (oc.sh launch "[ap:R24P4]" --resume ...)' in notices_after_2[k4_pri]["body"]
        assert room.message(m_case1)["data"]["state"] == "waiting"
        assert room.message(m_noh_open_pri)["data"]["state"] == "waiting"

        # Next Mail.step -> ZERO write tx!
        write_calls_2b, counting_write_2b = _count_writes(store)
        monkeypatch.setattr(store, "write", counting_write_2b)
        res2b = _run_step(store, tmp_path, now=1050.0)
        monkeypatch.undo()
        assert res2b["errors"] == []
        assert write_calls_2b == []

        # --- Sub-case 4: closed desk-run, closed worker of [ap:P3], closed Conductor of [ap:P3], and non-session actors
        _seed_program(store, "[ap:R24P3]", lifecycle="open")
        _seed_session(
            store,
            "ses_cond_p3",
            engine="opencode",
            role="conductor",
            program="[ap:R24P3]",
            seat="program:[ap:R24P3]",
            seat_number=1,
            holds_seat=1,
            close_requested_at=1000.0,
        )
        _seed_session(
            store,
            "ses_desk_run_closed",
            engine="opencode",
            role="desk-run",
            close_requested_at=1015.0,
        )
        _seed_session(
            store,
            "ses_worker_p3_closed",
            engine="opencode",
            role="worker",
            program="[ap:R24P3]",
            close_requested_at=1015.0,
        )
        m_desk = _insert_waiting(
            store,
            key="r24:c4_desk",
            kind="steer",
            sender="ses_desk_run_closed",
            to="program:[ap:R24P3]",
            body="Desk ruling to P3",
            created_at=1010.0,
        )
        m_wrk = _insert_waiting(
            store,
            key="r24:c4_wrk",
            kind="steer",
            sender="ses_worker_p3_closed",
            to="program:[ap:R24P3]",
            body="Worker of P3 reporting to blocked P3",
            created_at=1010.0,
        )
        m_self_cond = _insert_waiting(
            store,
            key="r24:c4_self_cond",
            kind="steer",
            sender="ses_cond_p3",
            to="program:[ap:R24P3]",
            body="Closed conductor self-targeted message",
            created_at=1010.0,
        )
        m_job = _insert_waiting(
            store,
            key="r24:c4_job",
            kind="steer",
            sender="job:oc-boom",
            to="program:[ap:R24P4]",
            body="Job message to unheld P4",
            created_at=1010.0,
        )
        m_app = _insert_waiting(
            store,
            key="r24:c4_app",
            kind="steer",
            sender="app:oc-manager-app",
            to="program:[ap:R24P4]",
            body="App message to unheld P4",
            created_at=1010.0,
            door="loopback",
        )

        res4 = _run_step(store, tmp_path, now=1060.0)
        assert res4["errors"] == []
        notices_after_4 = {
            r["key"]: dict(r)
            for r in store.read("SELECT * FROM messages WHERE key LIKE 'program-blocked:%' ORDER BY id ASC")
        }
        expected_c4 = {
            f"program-blocked:{m_desk}:ses_cond_p3:role:primary",
            f"program-blocked:{m_wrk}:ses_cond_p3:role:primary",
            f"program-blocked:{m_self_cond}:ses_cond_p3:role:primary",
            f"program-blocked:{m_job}:no-holder:role:primary",
            f"program-blocked:{m_app}:no-holder:role:primary",
        }
        assert expected_c4.issubset(set(notices_after_4))
        for k in expected_c4:
            # Never loops onto blocked program:[ap:R24P3] or program:[ap:R24P4]
            assert notices_after_4[k]["to"] == "role:primary"

        # Repeat Mail.step -> ZERO write tx across all 9 emitted notices!
        write_calls_4b, counting_write_4b = _count_writes(store)
        monkeypatch.setattr(store, "write", counting_write_4b)
        res4b = _run_step(store, tmp_path, now=1065.0)
        monkeypatch.undo()
        assert res4b["errors"] == []
        assert write_calls_4b == []
        assert len(store.read("SELECT id FROM messages WHERE key LIKE 'program-blocked:%'")) == 9
    finally:
        store.close()


# ------------------------------------------------------------------ Exclusions, wake, supersession, Neon delivery


def test_mail_step_program_blocked_exclusions_wake_supersession_standing_kinds_and_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2.4 exclusions: unmet wakes (at:/covered:/gone:), superseded messages, standing seats,
    notice/ring kinds, warm sender, sealed/null-lifecycle programs, open delivery-aware Neon
    holders, carry eligibility, and indexed key precheck."""
    boot_id = _setup_fake_proc(tmp_path, monkeypatch, alive_pids=((7701, 8801),))
    store = _open_store(tmp_path, "r24_excl.sqlite3")
    try:
        # Open blocked program [ap:R24EX] (no_holder) and another open blocked program [ap:R24EX2] (holder_closed)
        _seed_program(store, "[ap:R24EX]", lifecycle="open")
        _seed_program(store, "[ap:R24EX2]", lifecycle="open")
        _seed_session(
            store,
            "ses_ex2_closed",
            engine="opencode",
            role="conductor",
            program="[ap:R24EX2]",
            seat="program:[ap:R24EX2]",
            seat_number=1,
            holds_seat=1,
            close_requested_at=1000.0,
        )
        # Sealed and null-lifecycle programs
        _seed_program(store, "[ap:R24SEAL]", lifecycle="sealed")
        _seed_program(store, "[ap:R24NULL]", lifecycle=None)
        # Standing seats: role:inbox (closed holder) and role:desk (no holder), role:allocator (no holder)
        _seed_session(
            store,
            "ses_inb_closed",
            engine="opencode",
            role="inbox",
            seat="role:inbox",
            seat_number=1,
            holds_seat=1,
            close_requested_at=1000.0,
        )
        # Alive worker watched by wake=gone: and waiting message watched by wake=covered:
        _seed_session(
            store,
            "cc-alive-watch",
            engine="claude",
            role="worker",
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
        )
        m_other_wait = _insert_waiting(
            store, key="ex:other", kind="steer", sender="job:oc-boom", to="cc-alive-watch", created_at=1000.0
        )

        # 1. Unmet wakes on blocked [ap:R24EX] (non-session sender -> Clause (b) True, held ONLY by wake!)
        m_future_at = _insert_waiting(
            store,
            key="ex:at_future",
            kind="steer",
            sender="job:oc-boom",
            to="program:[ap:R24EX]",
            wake="at:2000",
            created_at=1000.0,
        )
        m_unmet_cov = _insert_waiting(
            store,
            key="ex:cov_unmet",
            kind="steer",
            sender="job:oc-boom",
            to="program:[ap:R24EX]",
            wake=f"covered:{m_other_wait}",
            created_at=1000.0,
        )
        m_unmet_gone = _insert_waiting(
            store,
            key="ex:gone_unmet",
            kind="steer",
            sender="job:oc-boom",
            to="program:[ap:R24EX]",
            wake="gone:cc-alive-watch",
            created_at=1000.0,
        )

        # 2. Superseded waiting message on blocked [ap:R24EX] -> returned 'superseded', ZERO program-blocked notice!
        m_sup_old = _insert_waiting(
            store, key="ex:sup_old", kind="steer", sender="job:oc-boom", to="program:[ap:R24EX]", created_at=1000.0
        )
        _insert_waiting(
            store,
            key="ex:sup_new",
            kind="steer",
            sender="job:oc-boom",
            to="cc-alive-watch",
            supersedes=m_sup_old,
            created_at=1005.0,
        )

        # 3. Standing seats (holder_closed role:inbox & no_holder role:desk/role:allocator/role:primary) -> ZERO notices
        for seat_addr in ("role:inbox", "role:desk", "role:allocator", "role:primary"):
            _insert_waiting(
                store,
                key=f"ex:standing:{seat_addr}",
                kind="steer",
                sender="job:oc-boom",
                to=seat_addr,
                wake="now",
                created_at=1000.0,
            )

        # 4. Non-eligible kinds (notice, ring) and warm sender -> ZERO notices
        _insert_waiting(
            store, key="ex:kind_notice", kind="notice", sender="engine", to="program:[ap:R24EX]", created_at=1000.0
        )
        _insert_waiting(
            store,
            key="ex:kind_ring",
            kind="ring",
            sender="job:oc-boom",
            to="program:[ap:R24EX]",
            wake="at:900",
            created_at=1000.0,
        )
        _insert_waiting(
            store,
            key="ex:warm",
            kind="steer",
            sender="job:oc-base-warm",
            to="program:[ap:R24EX]",
            created_at=1000.0,
        )

        # 5. Sealed & null-lifecycle programs -> ZERO notices
        _insert_waiting(
            store, key="ex:sealed", kind="steer", sender="job:oc-boom", to="program:[ap:R24SEAL]", created_at=1000.0
        )
        _insert_waiting(
            store, key="ex:null_lc", kind="steer", sender="job:oc-boom", to="program:[ap:R24NULL]", created_at=1000.0
        )

        # 6. Open busy Neon Conductor (passed unreplied prompt) with explicit delivery='queue' AND delivery='steer':
        #    ZERO program-blocked notices; Step 3 still picks delivery='steer' via 38d5b2e59 FIFO queue-bypass!
        _seed_program(store, "[ap:R24NEO]", lifecycle="open")
        _seed_session(
            store,
            "agy-neo-cond",
            engine="antigravity",
            role="conductor",
            program="[ap:R24NEO]",
            seat="program:[ap:R24NEO]",
            seat_number=1,
            holds_seat=1,
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
        )
        _seed_passed_seat_input(store, "agy-neo-cond", "program:[ap:R24NEO]", key="m1:neo", replied_at=None)
        m_neo_q = _insert_waiting(
            store,
            key="ex:neo_q",
            kind="steer",
            sender="job:oc-boom",
            to="program:[ap:R24NEO]",
            delivery="queue",
            created_at=1000.0,
        )
        m_neo_s = _insert_waiting(
            store,
            key="ex:neo_s",
            kind="steer",
            sender="job:oc-boom",
            to="program:[ap:R24NEO]",
            delivery="steer",
            created_at=1001.0,
        )

        # 7. Eligible carry on blocked [ap:R24EX2] emits program-blocked notice cleanly
        with store.write("state") as tx:
            m_src, _ = state_messages.insert_message(
                tx,
                key="ex:carry_src",
                kind="steer",
                sender="job:oc-boom",
                to="program:[ap:R24EX2]",
                body="Carried payload",
                delivery="steer",
                now=950.0,
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_ex2_closed', passed_seq=1, passed_at=960.0 WHERE id=?",
                (m_src["id"],),
            )
            m_carry_row, _ = state_messages.carry(tx, int(m_src["id"]), now=1010.0)
            m_carry = int(m_carry_row["id"])

        res = _run_step(store, tmp_path, now=1050.0, read_proc=state_process.read_process)
        assert res["errors"] == []

        # Superseded row returned cleanly; zero program-blocked notice for it
        assert any(r["id"] == m_sup_old and r["returned_why"] == "superseded" for r in res["returned"])

        # Open busy Neon holder: picked m_neo_s (FIFO bypass over m_neo_q), zero program-blocked notice
        neo_picked = [p["id"] for p in res["picked"] if p["target_session"] == "agy-neo-cond"]
        assert neo_picked == [m_neo_s]
        assert m_neo_q not in neo_picked

        # ONLY m_carry emitted a program-blocked notice so far!
        notices_t1 = {r["key"] for r in store.read("SELECT key FROM messages WHERE key LIKE 'program-blocked:%'")}
        assert notices_t1 == {f"program-blocked:{m_carry}:ses_ex2_closed:role:primary"}

        # Now advance time past at:2000 AND close cc-alive-watch (making gone: due) AND return m_other_wait (making covered: due)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET close_requested_at = 2005.0 WHERE id = 'cc-alive-watch'")
        # Pass 1 at 2010.0: at:2000 and gone: are due immediately; m_other_wait returns session_closed in Step 2
        res_t2 = _run_step(store, tmp_path, now=2010.0, read_proc=state_process.read_process)
        assert res_t2["errors"] == []
        notices_t2 = {r["key"] for r in store.read("SELECT key FROM messages WHERE key LIKE 'program-blocked:%'")}
        assert f"program-blocked:{m_future_at}:no-holder:role:primary" in notices_t2
        assert f"program-blocked:{m_unmet_gone}:no-holder:role:primary" in notices_t2

        # Pass 2 at 2015.0: m_other_wait is now returned, so wake=covered:<m_other_wait> is due!
        res_t3 = _run_step(store, tmp_path, now=2015.0, read_proc=state_process.read_process)
        assert res_t3["errors"] == []
        notices_t3 = {r["key"] for r in store.read("SELECT key FROM messages WHERE key LIKE 'program-blocked:%'")}
        assert notices_t3 == {
            f"program-blocked:{m_carry}:ses_ex2_closed:role:primary",
            f"program-blocked:{m_future_at}:no-holder:role:primary",
            f"program-blocked:{m_unmet_gone}:no-holder:role:primary",
            f"program-blocked:{m_unmet_cov}:no-holder:role:primary",
        }

        # Verify EXPLAIN QUERY PLAN for snapshot key precheck uses UNIQUE index (zero table SCAN)
        eqp = " ".join(
            str(r[3])
            for r in store.read("EXPLAIN QUERY PLAN SELECT 1 FROM messages WHERE key = ?", ("program-blocked:1:h:t",))
        )
        assert "SEARCH messages USING" in eqp and "SCAN" not in eqp
    finally:
        store.close()


# ------------------------------------------------------------------ Transactional revalidation race


def test_mail_step_program_blocked_revalidates_inside_write_tx_on_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2.4 concurrency: if a successor Conductor is seated or the message is superseded between
    Step 2's read snapshot and Store.write('state'), transactional revalidation emits ZERO notice."""
    _setup_fake_proc(tmp_path, monkeypatch)
    store = _open_store(tmp_path, "r24_race.sqlite3")
    try:
        _seed_program(store, "[ap:R24RAC]", lifecycle="open")
        _seed_session(
            store,
            "ses_rac_old",
            engine="opencode",
            role="conductor",
            program="[ap:R24RAC]",
            seat="program:[ap:R24RAC]",
            seat_number=1,
            holds_seat=1,
            close_requested_at=1000.0,
        )
        _seed_session(store, "ses_rac_new", engine="opencode", role="conductor", program="[ap:R24RAC]")
        _insert_waiting(
            store,
            key="rac:msg",
            kind="steer",
            sender="job:oc-boom",
            to="program:[ap:R24RAC]",
            body="Waiting ruling raced by resume",
            created_at=1010.0,
        )

        # Simulate concurrent successor seating landing right before Step 2's write tx acquires the writer lock!
        orig_write = store.write
        raced = {"done": False}

        @contextmanager
        def _racing_write(modules: Any):
            if not raced["done"]:
                raced["done"] = True
                with orig_write("state") as race_tx:
                    race_tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_rac_old'")
                    race_tx.execute(
                        "UPDATE sessions SET seat = 'program:[ap:R24RAC]', seat_number = 2, holds_seat = 1 "
                        "WHERE id = 'ses_rac_new'"
                    )
            with orig_write(modules) as tx:
                yield tx

        monkeypatch.setattr(store, "write", _racing_write)
        res = _run_step(store, tmp_path, now=1050.0)
        monkeypatch.undo()
        assert res["errors"] == []
        assert raced["done"] is True
        assert store.read("SELECT key FROM messages WHERE key LIKE 'program-blocked:%'") == []
    finally:
        store.close()


# ------------------------------------------------------------------ Waiting mail & successor startup/carry


def test_mail_step_program_blocked_preserves_waiting_mail_and_successor_startup_carry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2.4 end-to-end: program-blocked notice fires once to role:primary (picked in same pass),
    original waiting ruling stays waiting untouched, real sessions.seat carries ONLY uncovered
    passed mail (never duplicating waiting mail), first_input_gate delivers M1 first, and then
    waiting ruling + carry deliver cleanly to successor Conductor."""
    boot_id = _setup_fake_proc(tmp_path, monkeypatch)
    witness = {"pid": 7701, "pid_start": 8801, "boot_id": boot_id}
    no_halt = tmp_path / "no-halt.lock"
    store = _open_store(tmp_path, "r24_carry.sqlite3")
    try:
        mgr_env = _seed_session(
            store,
            "ses_mgr_r24",
            engine="opencode",
            role="manager",
            seat="role:primary",
            seat_number=520,
            holds_seat=1,
        )
        _seed_passed_seat_input(store, "ses_mgr_r24", "role:primary", key="m1:mgr_r24")

        _seed_program(store, "[ap:R24CAR]", lifecycle="open")
        _seed_session(
            store,
            "ses_c1",
            engine="opencode",
            role="conductor",
            program="[ap:R24CAR]",
            seat="program:[ap:R24CAR]",
            seat_number=1,
            holds_seat=1,
            covered_seq=2,
        )
        _seed_passed_seat_input(store, "ses_c1", "program:[ap:R24CAR]", key="m1:c1")

        with store.write("state") as tx:
            m_cov, _ = state_messages.insert_message(
                tx, key="car:cov", kind="steer", sender="ses_mgr_r24", to="program:[ap:R24CAR]", body="Covered steer", delivery="steer", now=950.0
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_c1', passed_seq=2, passed_at=955.0 WHERE id=?",
                (m_cov["id"],),
            )
            m_uncov, _ = state_messages.insert_message(
                tx, key="car:uncov", kind="steer", sender="ses_mgr_r24", to="program:[ap:R24CAR]", body="Uncovered steer", delivery="steer", now=960.0
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_c1', passed_seq=3, passed_at=965.0 WHERE id=?",
                (m_uncov["id"],),
            )
        # Open primary sends waiting ruling while ses_c1 is still OPEN, then ses_c1 closes!
        m_wait = _insert_waiting(
            store,
            key="car:wait_ruling",
            kind="steer",
            sender="ses_mgr_r24",
            to="program:[ap:R24CAR]",
            body="Dan's waiting ruling",
            created_at=1000.0,
        )
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET close_requested_at = 1005.0 WHERE id = 'ses_c1'")

        # Step 1: Mail.step emits ONE program-blocked notice AND picks it for role:primary in the SAME pass!
        res1 = _run_step(store, tmp_path, now=1010.0)
        assert res1["errors"] == []
        room = Room.over(store)
        notice_key = f"program-blocked:{m_wait}:ses_c1:role:primary"
        notice_ans = room.message_by_key(notice_key)
        assert notice_ans["ok"] is True
        notice_id = int(notice_ans["data"]["id"])
        assert [p["id"] for p in res1["picked"]] == [notice_id]
        assert res1["picked"][0]["target_session"] == "ses_mgr_r24"

        # Original waiting ruling is completely untouched
        wait_row = room.message(m_wait)["data"]
        assert wait_row["state"] == "waiting"
        assert wait_row["claims"] == 0
        assert wait_row["passed_to"] is None
        assert wait_row["returned_why"] is None

        # Seat successor Conductor ses_c2 via real state_sessions.seat
        _seed_session(store, "ses_c2", engine="opencode", role="conductor", program="[ap:R24CAR]")
        with store.write(state_pkg.seat_write_modules()) as tx:
            state_sessions.seat(
                tx,
                session="ses_c2",
                seat="program:[ap:R24CAR]",
                expect_holder="ses_c1",
                first_input={
                    "key": "m1:c2",
                    "body": "M1 successor startup",
                    "kind": "steer",
                    "sender": "ses_mgr_r24",
                    "delivery": "steer",
                },
                caller="ses_mgr_r24",
                env=mgr_env,
                now=1100.0,
            )

        m1_c2 = int(room.message_by_key("m1:c2")["data"]["id"])
        carry_uncov = room.message_by_key(f"carry:{m_uncov['id']}")
        assert carry_uncov["ok"] is True
        assert carry_uncov["data"]["kind"] == "carry"
        assert "Carried: first handed to" in carry_uncov["data"]["body"]
        assert room.message_by_key(f"carry:{m_cov['id']}")["code"] == "not_found"
        assert room.message_by_key(f"carry:{m_wait}")["code"] == "not_found"

        # Mail.step picks ONLY m1_c2 for ses_c2 (first_input_gate holds m_wait and carry), zero new notices
        res2 = _run_step(store, tmp_path, now=1110.0)
        assert res2["errors"] == []
        c2_picked = [p["id"] for p in res2["picked"] if p["target_session"] == "ses_c2"]
        assert c2_picked == [m1_c2]
        assert len(store.read("SELECT id FROM messages WHERE key LIKE 'program-blocked:%'")) == 1

        # Deliver M1 -> waiting ruling -> uncovered carry via real worker.pass_one
        delivered: list[tuple[str, str]] = []

        def _fake_oc(sid: str, text: str, *, delivery: str, id: str) -> tuple[int, dict[str, Any]]:
            delivered.append((sid, text))
            return 200, {"ok": True}

        for mid_to_pass, t_pass in (
            (m1_c2, 1111.0),
            (m_wait, 1112.0),
            (int(carry_uncov["data"]["id"]), 1113.0),
        ):
            r = worker.pass_one(
                store,
                mid_to_pass,
                clock=lambda _t=t_pass: _t,
                halt_lock_path=no_halt,
                capture_self_witness=lambda _: dict(witness),
                opencode_prompt=_fake_oc,
            )
            assert r["outcome"] == "passed"

        assert [sid for sid, _ in delivered] == ["ses_c2", "ses_c2", "ses_c2"]
        assert "M1 successor startup" in delivered[0][1]
        assert "Dan's waiting ruling" in delivered[1][1]
        assert "Uncovered steer" in delivered[2][1]
    finally:
        store.close()


# ------------------------------------------------------------------ Shared resolver delegation


def test_mail_step2_session_closed_delegates_to_shared_resolve_sender_notice_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Range 2B deletion/consolidation: Mail.step Step 2 replaces its inline sender-target loop
    with state_messages.resolve_sender_notice_target (exact exclude_to & fallback_if_excluded)
    for BOTH direct session_closed returns and program-blocked notices."""
    _setup_fake_proc(tmp_path, monkeypatch)
    store = _open_store(tmp_path, "r24_shared_resolver.sqlite3")
    try:
        _seed_program(store, "[ap:R24SHR]", lifecycle="open")
        _seed_session(
            store,
            "ses_shr_cond",
            engine="opencode",
            role="conductor",
            program="[ap:R24SHR]",
            seat="program:[ap:R24SHR]",
            seat_number=1,
            holds_seat=1,
            close_requested_at=1000.0,
        )
        _seed_session(
            store,
            "ses_shr_closed_target",
            engine="opencode",
            role="worker",
            program="[ap:R24SHR]",
            close_requested_at=1000.0,
        )
        _seed_session(
            store,
            "ses_shr_open_sender",
            engine="opencode",
            role="worker",
            program="[ap:R24SHR]",
        )
        # Direct session_closed message
        m_direct = _insert_waiting(
            store,
            key="shr:direct",
            kind="steer",
            sender="ses_shr_open_sender",
            to="ses_shr_closed_target",
            created_at=1010.0,
        )
        # Program-blocked message from closed worker of same program (fallback_if_excluded='role:primary')
        m_prog = _insert_waiting(
            store,
            key="shr:prog",
            kind="steer",
            sender="ses_shr_closed_target",
            to="program:[ap:R24SHR]",
            created_at=1010.0,
        )

        resolver_calls: list[dict[str, Any]] = []
        orig_resolver = state_messages.resolve_sender_notice_target

        def _spy_resolver(
            tx: Any,
            sender: Any,
            *,
            exclude_to: Any = None,
            fallback_if_excluded: Any = None,
        ) -> str | None:
            res = orig_resolver(
                tx,
                sender,
                exclude_to=exclude_to,
                fallback_if_excluded=fallback_if_excluded,
            )
            resolver_calls.append(
                {
                    "sender": sender,
                    "exclude_to": exclude_to,
                    "fallback_if_excluded": fallback_if_excluded,
                    "result": res,
                }
            )
            return res

        monkeypatch.setattr(state_messages, "resolve_sender_notice_target", _spy_resolver)
        res = _run_step(store, tmp_path, now=1050.0)
        monkeypatch.undo()
        assert res["errors"] == []

        # Verify direct session_closed return delegated with exclude_to=fresh['to'], fallback_if_excluded=None
        assert any(
            c["sender"] == "ses_shr_open_sender"
            and c["exclude_to"] == "ses_shr_closed_target"
            and c["fallback_if_excluded"] is None
            and c["result"] == "ses_shr_open_sender"
            for c in resolver_calls
        )
        # Verify program-blocked delegated with exclude_to='program:[ap:R24SHR]', fallback_if_excluded='role:primary'
        assert any(
            c["sender"] == "ses_shr_closed_target"
            and c["exclude_to"] == "program:[ap:R24SHR]"
            and c["fallback_if_excluded"] == "role:primary"
            and c["result"] == "role:primary"
            for c in resolver_calls
        )

        room = Room.over(store)
        assert room.message_by_key(f"session-closed:{m_direct}:ses_shr_open_sender")["ok"] is True
        assert room.message_by_key(f"program-blocked:{m_prog}:ses_shr_cond:role:primary")["ok"] is True
    finally:
        store.close()
