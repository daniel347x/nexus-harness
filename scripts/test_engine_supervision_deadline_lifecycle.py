"""Real-owner acceptance tests A1-A21 for F5 supervision deadline ownership and lifetime ([ap:2NMN5L] rev 3).

Drives real private Store, state/supervision/operations/alloc/desk/purge/mark/neon_gate/login/app schemas,
real F5/F8 registered fillers, sessions.start/seat/stop/mark_stopped, oc_ring.checkin/ring_at,
oc_card.run_stop, Mail.step, pass_one, Keeper.run, and Room readback. Only native adapters, unit launch,
OS witnesses, and passive transaction ordering are inert seams. Never assigns or exports HOME.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from typing import Any

import pytest

import oc_card
import oc_ring
from engine import identity
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.keeper import Keeper
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.msg.store import Mail
from engine.msg.worker import pass_one
from engine.neon_gate import schema as neon_gate_schema
from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import (
    CoreExtensions,
    StateRefused,
    close_write_modules,
    messages as state_messages,
    schema as state_schema,
    seat_write_modules,
    sessions as state_sessions,
    start_write_modules,
)
from engine.store import StateWakeSignalError, Store
from engine.supervision import (
    Deadlines,
    check_in_seconds,
    ensure as ensure_supervision,
)

OLD_SOURCE_PIN = "781af755f7e8b10cdd37d684d2362476887bca4e"
_REPO_ROOT = Path(__file__).resolve().parents[1]
_WITNESS = {"pid": 4242, "pid_start": 99001, "boot_id": "boot-a1-21"}
_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "anthropic", "provider": "anthropic"},
        "openai/gpt-6.1-sol": {"family": "openai", "provider": "openai"},
        "google/gemini-4-neon": {"family": "google", "provider": "google"},
    },
    "ladders": {},
    "rules": {},
}

_OLD_PIN_EXTRACT_CACHE: Path | None = None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _open_full_store(db_path: Path) -> Store:
    store = Store.open(db_path, create=True)
    state_schema.ensure(store)
    ensure_supervision(store)
    alloc_schema.ensure(store)
    desk_schema.ensure(store)
    purge_schema.ensure(store)
    operations_schema.ensure(store)
    mark_schema.ensure(store)
    neon_gate_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT OR IGNORE INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', 1.0, 'ses-primary', 1)"
        )
    return store


def _env_oc(sid: str) -> dict[str, str]:
    return {"OPENCODE_SESSION_ID": sid}


def _env_agy(sid: str, binding: str = "bind-tok", gen: int = 1) -> dict[str, str]:
    return {
        "AGY_CONTEXT_EXECUTION_ID": sid,
        "AGY_CONTEXT_GENERATION": str(gen),
        "AGY_CONTEXT_BINDING": binding,
    }


def _core_row(
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    parent: str | None = None,
    seat: str | None = None,
    close_on_done: int = 0,
    started_at: float = 1000.0,
    binding: str = "bind-tok",
    cwd: str | None = None,
    effort: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": sid,
        "engine": engine,
        "role": role,
        "program": program,
        "parent": parent,
        "program_kind": "program" if program is not None else "freestanding",
        "seat": seat,
        "close_on_done": close_on_done,
        "started_at": started_at,
        "requested_model": "google/gemini-4-neon" if engine == "antigravity" else "openai/gpt-6.1-sol",
    }
    if program is None:
        row["excluded_families"] = []
    if engine in ("claude", "antigravity"):
        row["generation"] = 1
        row["boot_id"] = _WITNESS["boot_id"]
        row["binding_sha256"] = hashlib.sha256(binding.encode("utf-8")).hexdigest()
        row["run_dir"] = "/tmp/run-lifecycle"
        row["cwd"] = cwd or "/tmp"
        row["effort"] = effort or "high"
    return row


def _seed_open_program(tx: Any, prog_id: str, *, kind: str = "full", lifecycle: str = "open") -> None:
    tx.execute(
        """INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle)
           VALUES (?, ?, 'Lifecycle Program', 1000.0, 'ses-primary', '[]', ?)""",
        (prog_id, kind, lifecycle),
    )


def _bootstrap_primary_and_inbox(
    store: Store,
    *,
    now: float = 1000.0,
) -> dict[str, Any]:
    """Start and seat real primary and inbox holders with passed first inputs."""
    with store.write(start_write_modules()) as tx:
        state_sessions.start(
            tx,
            core_row=_core_row("ses-primary", role="manager", seat="role:primary", started_at=now),
            now=now,
        )
    with store.write(seat_write_modules()) as tx:
        res_p = state_sessions.seat(
            tx,
            seat="role:primary",
            session="ses-primary",
            expect_holder=None,
            number=1,
            first_input={
                "key": "boot:primary:1",
                "kind": "steer",
                "sender": "ses-primary",
                "body": "primary boot",
                "delivery": "steer",
            },
            now=now,
        )
    _deliver_oc(store, res_p["seat_input"], now=now + 1.0)
    state_sessions.stop(
        store,
        caller="ses-primary",
        covers=res_p["seat_input"],
        kind="waiting",
        env=_env_oc("ses-primary"),
        now=now + 2.0,
    )

    with store.write(start_write_modules()) as tx:
        state_sessions.start(
            tx,
            core_row=_core_row("ses-inbox", role="standing", started_at=now + 3.0),
            caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
            now=now + 3.0,
        )
    with store.write(seat_write_modules()) as tx:
        res_i = state_sessions.seat(
            tx,
            seat="role:inbox",
            session="ses-inbox",
            expect_holder=None,
            number=1,
            first_input={
                "key": "boot:inbox:1",
                "kind": "steer",
                "sender": "ses-primary",
                "body": "inbox boot",
                "delivery": "steer",
            },
            caller="ses-primary",
            env=_env_oc("ses-primary"),
            now=now + 4.0,
        )
    _deliver_oc(store, res_i["seat_input"], now=now + 5.0)
    state_sessions.stop(
        store,
        caller="ses-inbox",
        covers=res_i["seat_input"],
        kind="waiting",
        env=_env_oc("ses-inbox"),
        now=now + 6.0,
    )
    return {"primary_boot": res_p["seat_input"], "inbox_boot": res_i["seat_input"]}


def _deliver_oc(
    store: Store,
    message_id: int,
    *,
    now: float,
    halt_lock_path: Path | None = None,
    delivered_texts: list[str] | None = None,
) -> dict[str, Any]:
    lock = halt_lock_path or (Path(store.path).parent / "no-halt.lock")

    def _prompt(_sid: str, text: str, delivery: Any = None, *, id: Any = None) -> tuple[int, dict[str, Any]]:
        if delivered_texts is not None:
            delivered_texts.append(text)
        return 200, {"id": id}

    res = pass_one(
        store,
        message_id,
        halt_lock_path=lock,
        opencode_prompt=_prompt,
        read_proc=lambda *_a, **_kw: "alive",
        capture_self_witness=lambda _: dict(_WITNESS),
        catalog=_CATALOG,
        clock=lambda: now,
    )
    assert res["outcome"] == "passed", f"expected passed for M-{message_id}, got {res}"
    return res


def _deliver_host(
    store: Store,
    message_id: int,
    *,
    now: float,
    halt_lock_path: Path | None = None,
) -> dict[str, Any]:
    lock = halt_lock_path or (Path(store.path).parent / "no-halt.lock")
    res = pass_one(
        store,
        message_id,
        halt_lock_path=lock,
        host_send=lambda *_a: {"status": "written"},
        read_proc=lambda *_a, **_kw: "alive",
        capture_self_witness=lambda _: dict(_WITNESS),
        catalog=_CATALOG,
        clock=lambda: now,
    )
    assert res["outcome"] == "passed", f"expected passed for M-{message_id}, got {res}"
    return res


def _ensure_old_pin_extracted(base_dir: Path) -> Path:
    """Extract OLD_SOURCE_PIN's scripts/ and config/ once for authentic old-owner historical cohort setup."""
    global _OLD_PIN_EXTRACT_CACHE
    if _OLD_PIN_EXTRACT_CACHE is not None and (_OLD_PIN_EXTRACT_CACHE / "scripts" / "engine").is_dir():
        return _OLD_PIN_EXTRACT_CACHE
    dest = base_dir / f"old-pin-{OLD_SOURCE_PIN[:12]}"
    if not (dest / "scripts" / "engine").is_dir():
        dest.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            ["git", "-C", str(_REPO_ROOT), "archive", OLD_SOURCE_PIN, "scripts", "config"],
            capture_output=True,
            check=True,
        )
        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:*") as tf:
            tf.extractall(dest, filter="data")
    _OLD_PIN_EXTRACT_CACHE = dest
    return dest


_OLD_COHORT_BUILDER_SCRIPT = r"""
import json, sqlite3, sys
from pathlib import Path

db_path = Path(sys.argv[1])
scenario = sys.argv[2]

from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.msg.store import Mail
from engine.msg.worker import pass_one
from engine.neon_gate import schema as neon_gate_schema
from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import (
    close_write_modules,
    messages as state_messages,
    schema as state_schema,
    seat_write_modules,
    sessions as state_sessions,
    start_write_modules,
)
from engine.store import Store
from engine.supervision import Deadlines, ensure as ensure_supervision

WITNESS = {"pid": 4242, "pid_start": 99001, "boot_id": "boot-old-pin"}
CATALOG = {"models": {"openai/gpt-6.1-sol": {"family": "openai", "provider": "openai"}}, "ladders": {}, "rules": {}}
HALT = db_path.parent / "no-halt.lock"

def env(sid):
    return {"OPENCODE_SESSION_ID": sid}

def core_row(sid, *, role="worker", program=None, parent=None, seat=None, started_at=1000.0):
    row = {
        "id": sid,
        "engine": "opencode",
        "role": role,
        "program": program,
        "parent": parent,
        "program_kind": "program" if program is not None else "freestanding",
        "seat": seat,
        "close_on_done": 0,
        "started_at": started_at,
        "requested_model": "openai/gpt-6.1-sol",
    }
    if program is None:
        row["excluded_families"] = []
    return row

def deliver(store, mid, now):
    res = pass_one(
        store,
        mid,
        halt_lock_path=HALT,
        opencode_prompt=lambda _s, _t, delivery=None, *, id=None: (200, {"id": id}),
        read_proc=lambda *_a, **_kw: "alive",
        capture_self_witness=lambda _: dict(WITNESS),
        catalog=CATALOG,
        clock=lambda: now,
    )
    assert res["outcome"] == "passed", f"old pass_one M-{mid} -> {res}"
    return res

store = Store.open(db_path, create=True)
state_schema.ensure(store)
ensure_supervision(store)
alloc_schema.ensure(store)
desk_schema.ensure(store)
purge_schema.ensure(store)
operations_schema.ensure(store)
mark_schema.ensure(store)
neon_gate_schema.ensure(store)
login_schema.ensure(store)
app_schema.ensure(store)
with store.write("neon_gate") as tx:
    tx.execute("INSERT OR IGNORE INTO neon_gate (id, state, set_at, set_by, version) VALUES (1, 'open', 1.0, 'ses-primary', 1)")

# Seed primary, open program [ap:OLDPRG], Conductor C1, and Inbox A.
with store.write(start_write_modules()) as tx:
    state_sessions.start(tx, core_row=core_row("ses-primary", role="manager", seat="role:primary", started_at=1000.0), now=1000.0)
with store.write(seat_write_modules()) as tx:
    rp = state_sessions.seat(
        tx, seat="role:primary", session="ses-primary", expect_holder=None, number=1,
        first_input={"key": "old:boot:primary", "kind": "steer", "sender": "ses-primary", "body": "boot", "delivery": "steer"},
        now=1000.0,
    )
deliver(store, rp["seat_input"], 1001.0)
state_sessions.stop(store, caller="ses-primary", covers=rp["seat_input"], kind="waiting", env=env("ses-primary"), now=1002.0)

with store.write("state") as tx:
    tx.execute(
        "INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle) "
        "VALUES ('[ap:OLDPRG]', 'full', 'Old Program', 1005.0, 'ses-primary', '[]', 'open')"
    )
with store.write(start_write_modules()) as tx:
    state_sessions.start(
        tx, core_row=core_row("ses-cond-1", role="conductor", program="[ap:OLDPRG]", started_at=1006.0),
        caller_check={"caller": "ses-primary", "env": env("ses-primary")}, now=1006.0,
    )
with store.write(seat_write_modules()) as tx:
    rc = state_sessions.seat(
        tx, seat="program:[ap:OLDPRG]", session="ses-cond-1", expect_holder=None,
        first_input={"key": "old:boot:cond1", "kind": "steer", "sender": "ses-primary", "body": "cond", "delivery": "steer"},
        birth_program="[ap:OLDPRG]", caller="ses-primary", env=env("ses-primary"), now=1007.0,
    )
deliver(store, rc["seat_input"], 1008.0)
state_sessions.stop(store, caller="ses-cond-1", covers=rc["seat_input"], kind="waiting", env=env("ses-cond-1"), now=1009.0)

with store.write(start_write_modules()) as tx:
    state_sessions.start(
        tx, core_row=core_row("ses-inbox-a", role="standing", started_at=1010.0),
        caller_check={"caller": "ses-primary", "env": env("ses-primary")}, now=1010.0,
    )
with store.write(seat_write_modules()) as tx:
    ra = state_sessions.seat(
        tx, seat="role:inbox", session="ses-inbox-a", expect_holder=None, number=1,
        first_input={"key": "old:boot:inbox-a", "kind": "steer", "sender": "ses-primary", "body": "inbox a", "delivery": "steer"},
        caller="ses-primary", env=env("ses-primary"), now=1011.0,
    )
deliver(store, ra["seat_input"], 1012.0)
state_sessions.stop(store, caller="ses-inbox-a", covers=ra["seat_input"], kind="waiting", env=env("ses-inbox-a"), now=1013.0)

def spawn_worker_with_owed_work(wid, *, parent="ses-cond-1", program="[ap:OLDPRG]", role="worker", start_t=1020.0, until_t=2000.0):
    with store.write(start_write_modules()) as tx:
        state_sessions.start(
            tx,
            core_row=core_row(wid, role=role, program=program, parent=parent, started_at=start_t),
            caller_check={"caller": "ses-primary", "env": env("ses-primary")},
            start_args={"until": until_t},
            now=start_t,
        )
    w_msg, _ = Mail(store, clock=lambda: start_t + 1.0).send(
        kind="steer", body=f"work for {wid}", key=f"old:work:{wid}", to=wid, env=env("ses-primary"), now=start_t + 1.0
    )
    deliver(store, int(w_msg["id"]), start_t + 2.0)
    dl = Room(store).deadline(wid)["data"]
    return int(w_msg["id"]), int(dl["deadline_id"])

meta = {"scenario": scenario}

if scenario == "direct_covered":
    w_in, r_id = spawn_worker_with_owed_work("ses-w-direct", until_t=2000.0)
    deliver(store, r_id, 2100.0)
    state_sessions.stop(store, caller="ses-inbox-a", covers=r_id, kind="waiting", env=env("ses-inbox-a"), now=2110.0)
    meta.update({"worker": "ses-w-direct", "work_msg": w_in, "root_r": r_id, "orig_until": 2000.0})

elif scenario == "racb_carried":
    w_in, r_id = spawn_worker_with_owed_work("ses-w-racb", until_t=2000.0)
    # R passed to A (passed_seq=2), A.covered_seq stays 1 (uncovered at A!).
    deliver(store, r_id, 2100.0)
    # Ordinary handover on role:inbox from A to B creates carry C rooted at R without closing A.
    with store.write(start_write_modules()) as tx:
        state_sessions.start(
            tx, core_row=core_row("ses-inbox-b", role="standing", started_at=2120.0),
            caller_check={"caller": "ses-primary", "env": env("ses-primary")}, now=2120.0,
        )
    with store.write(seat_write_modules()) as tx:
        rb = state_sessions.seat(
            tx, seat="role:inbox", session="ses-inbox-b", expect_holder="ses-inbox-a",
            first_input={"key": "old:boot:inbox-b", "kind": "steer", "sender": "ses-primary", "body": "inbox b", "delivery": "steer"},
            caller="ses-primary", env=env("ses-primary"), now=2121.0,
        )
    assert len(rb["carries"]) == 1, rb
    c_id = int(rb["carries"][0]["id"])
    deliver(store, rb["seat_input"], 2122.0)
    deliver(store, c_id, 2123.0)
    # Old B covers C; old X5 leaves ses-w-racb quiet with R still deadline_id and R uncovered at A!
    state_sessions.stop(store, caller="ses-inbox-b", covers=c_id, kind="waiting", env=env("ses-inbox-b"), now=2130.0)
    r_row = dict(store.read("SELECT id, state, passed_to, passed_seq FROM messages WHERE id = ?", (r_id,))[0])
    c_row = dict(store.read("SELECT id, carry_of, state, passed_to, passed_seq FROM messages WHERE id = ?", (c_id,))[0])
    a_cov = int(store.read("SELECT covered_seq FROM sessions WHERE id = 'ses-inbox-a'")[0]["covered_seq"])
    b_cov = int(store.read("SELECT covered_seq FROM sessions WHERE id = 'ses-inbox-b'")[0]["covered_seq"])
    meta.update({
        "worker": "ses-w-racb", "work_msg": w_in, "root_r": r_id, "carry_c": c_id, "orig_until": 2000.0,
        "A": "ses-inbox-a", "B": "ses-inbox-b", "r_row": r_row, "c_row": c_row, "a_covered_seq": a_cov, "b_covered_seq": b_cov,
    })

elif scenario == "primary_direct_and_racb":
    # Two desk-run subjects whose old F5 reports went to role:primary:
    # 1) direct covered by primary-1; 2) handed over primary-1 -> primary-2 (R/A/C/B on role:primary).
    w1_in, r1_id = spawn_worker_with_owed_work("ses-dr-direct", parent="ses-primary", program=None, role="desk-run", start_t=1020.0, until_t=2000.0)
    deliver(store, r1_id, 2100.0)
    state_sessions.stop(store, caller="ses-primary", covers=r1_id, kind="waiting", env=env("ses-primary"), now=2105.0)

    w2_in, r2_id = spawn_worker_with_owed_work("ses-dr-racb", parent="ses-primary", program=None, role="desk-run", start_t=1030.0, until_t=2050.0)
    deliver(store, r2_id, 2110.0)  # uncovered at ses-primary
    with store.write(start_write_modules()) as tx:
        state_sessions.start(
            tx, core_row=core_row("ses-primary-2", role="manager", seat="role:primary", started_at=2120.0),
            now=2120.0,
        )
    with store.write(seat_write_modules()) as tx:
        rp2 = state_sessions.seat(
            tx, seat="role:primary", session="ses-primary-2", expect_holder="ses-primary",
            first_input={"key": "old:boot:primary2", "kind": "steer", "sender": "ses-primary", "body": "p2", "delivery": "steer"},
            caller="ses-primary", env=env("ses-primary"), now=2121.0,
        )
    c2_id = int(rp2["carries"][0]["id"])
    deliver(store, rp2["seat_input"], 2122.0)
    deliver(store, c2_id, 2123.0)
    state_sessions.stop(store, caller="ses-primary-2", covers=c2_id, kind="waiting", env=env("ses-primary-2"), now=2125.0)
    meta.update({
        "direct_subject": "ses-dr-direct", "direct_r": r1_id, "direct_until": 2000.0,
        "racb_subject": "ses-dr-racb", "racb_r": r2_id, "racb_c": c2_id, "racb_until": 2050.0,
    })

elif scenario == "two_candidates_crash":
    w1_in, r1_id = spawn_worker_with_owed_work("ses-w-c1", until_t=2000.0)
    w2_in, r2_id = spawn_worker_with_owed_work("ses-w-c2", until_t=2010.0)
    deliver(store, r1_id, 2100.0)
    deliver(store, r2_id, 2101.0)
    state_sessions.stop(store, caller="ses-inbox-a", covers=r2_id, kind="waiting", env=env("ses-inbox-a"), now=2110.0)
    meta.update({"w1": "ses-w-c1", "r1": r1_id, "w2": "ses-w-c2", "r2": r2_id})

elif scenario == "combined_keeper_ready":
    # 1) direct covered (ses-w-direct)
    # 2) R/A/C/B handled carry (ses-w-racb)
    # 3) same-root negative control: R covered at displaced A, C passed & UNCOVERED at current B (ses-w-neg)
    _, r_dir = spawn_worker_with_owed_work("ses-w-direct", until_t=2000.0)
    deliver(store, r_dir, 2050.0)
    state_sessions.stop(store, caller="ses-inbox-a", covers=r_dir, kind="waiting", env=env("ses-inbox-a"), now=2060.0)

    _, r_racb = spawn_worker_with_owed_work("ses-w-racb", until_t=2010.0)
    _, r_neg = spawn_worker_with_owed_work("ses-w-neg", until_t=2020.0)
    deliver(store, r_racb, 2070.0)  # uncovered at A
    deliver(store, r_neg, 2071.0)   # uncovered at A at handover time

    with store.write(start_write_modules()) as tx:
        state_sessions.start(
            tx, core_row=core_row("ses-inbox-b", role="standing", started_at=2080.0),
            caller_check={"caller": "ses-primary", "env": env("ses-primary")}, now=2080.0,
        )
    with store.write(seat_write_modules()) as tx:
        rb = state_sessions.seat(
            tx, seat="role:inbox", session="ses-inbox-b", expect_holder="ses-inbox-a",
            first_input={"key": "old:boot:inbox-b", "kind": "steer", "sender": "ses-primary", "body": "inbox b", "delivery": "steer"},
            caller="ses-primary", env=env("ses-primary"), now=2081.0,
        )
    carries_by_root = {int(c["carry_of"]): int(c["id"]) for c in rb["carries"]}
    c_racb = carries_by_root[r_racb]
    c_neg = carries_by_root[r_neg]
    deliver(store, rb["seat_input"], 2082.0)
    deliver(store, c_racb, 2083.0)
    # B covers ONLY c_racb (seq 2); c_neg is delivered AFTER at seq 3 and stays UNCOVERED at held B!
    state_sessions.stop(store, caller="ses-inbox-b", covers=c_racb, kind="waiting", env=env("ses-inbox-b"), now=2084.0)
    deliver(store, c_neg, 2085.0)
    # Displaced A later covers its old R_neg -> now R_neg is covered at A while C_neg is UNCOVERED at current held B!
    state_sessions.stop(store, caller="ses-inbox-a", covers=r_neg, kind="waiting", env=env("ses-inbox-a"), now=2086.0)
    meta.update({
        "direct_worker": "ses-w-direct", "direct_r": r_dir, "direct_until": 2000.0,
        "racb_worker": "ses-w-racb", "racb_r": r_racb, "racb_c": c_racb, "racb_until": 2010.0,
        "neg_worker": "ses-w-neg", "neg_r": r_neg, "neg_c": c_neg, "neg_until": 2020.0,
    })

elif scenario == "same_root_negatives":
    # Four workers sharing one handover A -> B where displaced A covers all 4 roots R1..R4 AFTER handover,
    # while B's carries C1..C4 are respectively:
    # 1) passed & uncovered at held B
    # 2) waiting (refused and returned to waiting)
    # 3) passing
    # 4) not known
    w_ids = ["ses-neg-unc", "ses-neg-wait", "ses-neg-pass", "ses-neg-unk"]
    r_ids = {}
    for idx, wid in enumerate(w_ids):
        _, rid = spawn_worker_with_owed_work(wid, until_t=2000.0 + idx * 10.0)
        deliver(store, rid, 2100.0 + idx)
        r_ids[wid] = rid
    with store.write(start_write_modules()) as tx:
        state_sessions.start(
            tx, core_row=core_row("ses-inbox-b", role="standing", started_at=2120.0),
            caller_check={"caller": "ses-primary", "env": env("ses-primary")}, now=2120.0,
        )
    with store.write(seat_write_modules()) as tx:
        rb = state_sessions.seat(
            tx, seat="role:inbox", session="ses-inbox-b", expect_holder="ses-inbox-a",
            first_input={"key": "old:boot:inbox-b", "kind": "steer", "sender": "ses-primary", "body": "inbox b", "delivery": "steer"},
            caller="ses-primary", env=env("ses-primary"), now=2121.0,
        )
    c_by_root = {int(c["carry_of"]): int(c["id"]) for c in rb["carries"]}
    deliver(store, rb["seat_input"], 2122.0)
    state_sessions.stop(store, caller="ses-inbox-b", covers=rb["seat_input"], kind="waiting", env=env("ses-inbox-b"), now=2123.0)
    # 1) C1 passed & uncovered at held B
    c_unc = c_by_root[r_ids["ses-neg-unc"]]
    deliver(store, c_unc, 2124.0)
    # 2) C2 refused -> waiting (via real pass_one HTTP 429 pre-write refusal!)
    c_wait = c_by_root[r_ids["ses-neg-wait"]]
    res_ref = pass_one(
        store, c_wait, halt_lock_path=HALT,
        opencode_prompt=lambda *_a, **_kw: (429, {"error": "busy"}),
        read_proc=lambda *_a, **_kw: "alive",
        capture_self_witness=lambda _: dict(WITNESS),
        catalog=CATALOG,
        clock=lambda: 2125.0,
    )
    assert res_ref["outcome"] == "refused", res_ref
    # 3) C3 passing (leave in passing state for Mail)
    c_pass = c_by_root[r_ids["ses-neg-pass"]]
    with store.write("state") as tx:
        tx.execute(
            "UPDATE messages SET state='passing', claims=1, passed_to='ses-inbox-b', claim_pid=9111, "
            "claim_start=111, claim_boot='boot-old-pin', marked_at=2126.0 WHERE id = ?",
            (c_pass,),
        )
    # 4) C4 not known (via real Mail.step dead-claim settlement or marked uncertainty)
    c_unk = c_by_root[r_ids["ses-neg-unk"]]
    with store.write("state") as tx:
        tx.execute(
            "UPDATE messages SET state='not known', claims=1, passed_to='ses-inbox-b', marked_at=2127.0 WHERE id = ?",
            (c_unk,),
        )
    # Now displaced A covers all 4 original roots R1..R4!
    state_sessions.stop(store, caller="ses-inbox-a", covers=r_ids["ses-neg-unk"], kind="waiting", env=env("ses-inbox-a"), now=2130.0)
    meta.update({"roots": r_ids, "carries": {"unc": c_unc, "wait": c_wait, "pass": c_pass, "unk": c_unk}})
else:
    raise ValueError(f"unknown scenario: {scenario}")

store.close()
chk_conn = sqlite3.connect(str(db_path))
try:
    chk_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
finally:
    chk_conn.close()
print(json.dumps(meta))
"""


def build_pinned_old_cohort_db(tmp_path: Path, scenario: str) -> tuple[Path, dict[str, Any]]:
    """Produce a private persisted DB with pinned owners first on sys.path, independent of pytest's directory."""
    old_root = _ensure_old_pin_extracted(tmp_path.parent)
    db_path = tmp_path / f"old_{scenario}.sqlite3"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(old_root / "scripts")
    proc = subprocess.run(
        [sys.executable, "-c", _OLD_COHORT_BUILDER_SCRIPT, str(db_path), scenario],
        cwd=old_root / "scripts",
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, (
        f"pinned old-owner fixture builder failed (scenario={scenario}, rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    meta = json.loads(proc.stdout.strip().splitlines()[-1])
    meta["old_source_pin"] = OLD_SOURCE_PIN
    meta["fixture_sha256"] = _sha256_file(db_path)
    # The current schema migration precedes starting residents (carrier [ap:AZQ9CC], floors 13).
    # Keep the pinned old-owner database intact; migrate a copy through the real schema owner.
    migrated_path = tmp_path / f"migrated_{scenario}.sqlite3"
    shutil.copy2(db_path, migrated_path)
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as original, Store.open(migrated_path, create=False) as current:
        tables = [
            row[0] for row in original.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name != 'engine_schema'"
            )
        ]
        assert state_schema.ensure(current) == 17
        for table in tables:
            columns = [row[1] for row in original.execute(f'PRAGMA table_info("{table}")')]
            if table == "sessions":
                retired = {"close_requested_at", "close_requested_by", "parked_reason",
                           "parked_generation", "parked_at", "idle_at"}
                columns = [column for column in columns if column not in retired]  # Locked §2.1 clears these.
            selected = ", ".join(f'"{column}"' for column in columns)
            before = original.execute(f'SELECT {selected} FROM "{table}"').fetchall()
            after = current.read(f'SELECT {selected} FROM "{table}"')
            assert sorted(before, key=repr) == sorted((tuple(row) for row in after), key=repr), table
        old_schemas = original.execute("SELECT * FROM engine_schema WHERE name != 'state'").fetchall()
        new_schemas = current.read("SELECT * FROM engine_schema WHERE name != 'state'")
        assert sorted(old_schemas, key=repr) == sorted((tuple(row) for row in new_schemas), key=repr)
        version = current.read("SELECT version, min_reader_version, min_writer_version FROM engine_schema WHERE name = 'state'")[0]
        assert tuple(version) == (17, 17, 17)
        assert all(
            all(row[column] is None for column in ("parked_reason", "parked_generation", "parked_at", "idle_at"))
            for row in current.read("SELECT * FROM sessions")
        )
    assert _sha256_file(db_path) == meta["fixture_sha256"]
    meta["migrated_fixture_sha256"] = _sha256_file(migrated_path)
    meta["db_path"] = str(migrated_path)
    return migrated_path, meta


# ==============================================================================
# A1 - A3: Explicit check-in preservation, earlier/due intent, card --until stance
# ==============================================================================


def test_waiting_stop_preserves_explicit_long_deadline(tmp_path: Path) -> None:
    """A1: While owes_work is true, waiting stops preserve explicit long checkins; idle waiting stops cancel with why='covered'."""
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    store = _open_full_store(tmp_path / "a1.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A1PROG]")
            _seed_open_program(tx, "[ap:A1COND]")

        # Witness 1: Neon worker explicit 4h checkin, then waiting stop while a second delivered input is still owed.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row(
                    "agy-w1", engine="antigravity", role="worker", program="[ap:A1PROG]",
                    cwd=str(work_dir), effort="high", started_at=1050.0,
                ),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                now=1050.0,
            )
            tx.execute(
                "UPDATE sessions SET pid = 6001, pid_start = 8001, model = 'google/gemini-4-neon' WHERE id = 'agy-w1'"
            )
        m1, _ = Mail(store, clock=lambda: 1060.0).send(
            kind="steer", body="long task", key="a1:w1:1", to="agy-w1", env=_env_oc("ses-primary"), now=1060.0
        )
        m2, _ = Mail(store, clock=lambda: 1062.0).send(
            kind="steer", body="followup still owed", key="a1:w1:2", to="agy-w1", env=_env_oc("ses-primary"), now=1062.0
        )
        _deliver_host(store, int(m1["id"]), now=1061.0)
        _deliver_host(store, int(m2["id"]), now=1063.0)
        chk1 = oc_ring.checkin(store, until="+4h", env=_env_agy("agy-w1"), now=2000.0)
        assert chk1["until"] == 2000.0 + 4 * 3600.0
        # Covering m1 while m2 is still owed preserves exact 4h head.
        state_sessions.stop(
            store, caller="agy-w1", covers=int(m1["id"]), kind="waiting", env=_env_agy("agy-w1"), now=2019.0
        )
        dl1 = Room(store).deadline("agy-w1")["data"]
        assert dl1["deadline_id"] == chk1["deadline_id"]
        assert dl1["deadline_n"] == chk1["deadline_n"]
        assert dl1["message"]["state"] == "waiting"
        assert dl1["message"]["wake"] == f"at:{chk1['until']}"
        assert dl1["message"]["to"] == chk1["to"]
        assert dl1["last_checkin_at"] == 2000.0

        # Covering final input m2 with kind='waiting' (owes_work == False) cancels deadline with why='covered'.
        state_sessions.stop(
            store, caller="agy-w1", covers=int(m2["id"]), kind="waiting", env=_env_agy("agy-w1"), now=2040.0
        )
        dl1_idle = Room(store).deadline("agy-w1")["data"]
        assert dl1_idle["deadline_id"] == chk1["deadline_id"]
        assert dl1_idle["message"]["state"] == "returned"
        assert dl1_idle["message"]["returned_why"] == "covered"
        assert dl1_idle["last_checkin_at"] == 2000.0

        # Witnesses 2 & 3 + 18h/27h waits: OpenCode Conductor holding program:[ap:A1COND].
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row("ses-cond", role="conductor", program="[ap:A1COND]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc = state_sessions.seat(
                tx, seat="program:[ap:A1COND]", session="ses-cond", expect_holder=None,
                first_input={"key": "a1:cond:boot", "kind": "steer", "sender": "ses-primary", "body": "go", "delivery": "steer"},
                birth_program="[ap:A1COND]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        _deliver_oc(store, rc["seat_input"], now=1052.0)

        for idx, (chk_now, until_spec, stop_now) in enumerate(
            [
                (1797605500.0, "2026-12-18T16:10:00Z", 1797605501.0),
                (1797608930.0, "2026-12-18T19:10:00Z", 1797608939.0),
                (1797610000.0, "+18h", 1797610010.0),
                (1797620000.0, "+27h", 1797620010.0),
            ],
            start=1,
        ):
            m_c, _ = Mail(store, clock=lambda t=chk_now: t - 5.0).send(
                kind="steer", body=f"turn {idx}", key=f"a1:cond:m{idx}", to="program:[ap:A1COND]",
                env=_env_oc("ses-primary"), now=chk_now - 5.0,
            )
            m_owed, _ = Mail(store, clock=lambda t=chk_now: t - 4.0).send(
                kind="steer", body=f"owed {idx}", key=f"a1:cond:owed{idx}", to="program:[ap:A1COND]",
                env=_env_oc("ses-primary"), now=chk_now - 4.0,
            )
            _deliver_oc(store, int(m_c["id"]), now=chk_now - 2.0)
            _deliver_oc(store, int(m_owed["id"]), now=chk_now - 1.0)
            chk = oc_ring.checkin(store, until=until_spec, env=_env_oc("ses-cond"), now=chk_now)
            # Covering m_c while m_owed remains owed preserves the explicit deadline head.
            state_sessions.stop(
                store, caller="ses-cond", covers=int(m_c["id"]), kind="waiting", env=_env_oc("ses-cond"), now=stop_now
            )
            dl = Room(store).deadline("ses-cond")["data"]
            assert dl["deadline_id"] == chk["deadline_id"]
            assert dl["deadline_n"] == chk["deadline_n"]
            assert dl["message"]["state"] == "waiting"
            assert dl["message"]["wake"] == f"at:{chk['until']}"
            assert dl["message"]["to"] == "role:inbox"
            assert dl["last_checkin_at"] == chk_now
            # Covering the last owed input cancels the waiting deadline cleanly.
            state_sessions.stop(
                store, caller="ses-cond", covers=int(m_owed["id"]), kind="waiting", env=_env_oc("ses-cond"), now=stop_now + 1.0
            )
            dl_done = Room(store).deadline("ses-cond")["data"]
            assert dl_done["message"]["state"] == "returned"
            assert dl_done["message"]["returned_why"] == "covered"
    finally:
        store.close()


def _patch_attested_unit_f5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str) -> None:
    ns_link = tmp_path / f"ns_{unit}"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(identity.INIT_CGROUP_NS)
    cg = tmp_path / f"cg_{unit}"
    cg.write_text(f"0::/system.slice/{unit}.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)


def _p15_subject(store, engine, state, *, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sid = "subject-p15"
    if engine == "claude":
        # A recorded native subject, not a new subscription admission or a live login fixture.
        row = _core_row(sid, engine=engine, role="helper", parent="ses-primary", started_at=1050.0)
        row.update(
            holds_seat=0, covered_seq=0, live_state="running", last_activity_at=1050.0,
            pid=_WITNESS["pid"], pid_start=_WITNESS["pid_start"], excluded_families="[]",
        )
        with store.write("state") as tx:
            tx.execute(
                f"INSERT INTO sessions ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                tuple(row.values()),
            )
        with store.write(("state", "supervision")) as tx:
            Deadlines.issue(
                tx, sid, 2000.0, "Recorded native deadline fixture.",
                ctx=identity.load_extension_fillers().context_for("F5"), sender="engine", now=1050.0,
            )
    else:
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row(sid, engine=engine, role="helper", parent="ses-primary", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 2000.0}, now=1050.0,
            )
    inputs = []
    for number in (1, 2):
        message, _ = Mail(store).send(
            kind="steer", body="Work remains owed.", key=f"p15:work:{number}", to=sid,
            env=_env_oc("ses-primary"), now=1060.0 + number,
        )
        inputs.append(message["id"])
        deliver = _deliver_oc if engine == "opencode" else _deliver_host
        deliver(store, message["id"], now=1070.0 + number)
    before = Room.over(store).deadline(sid)["data"]
    assert before["message"]["state"] == "waiting"
    if state != "running":
        if state == "act":
            _patch_attested_unit_f5(tmp_path, monkeypatch, "oc-lifecycle")
            with store.write(close_write_modules()) as tx:
                state_sessions.mark_stopped(
                    tx, session=sid, cause="act",
                    actor="job:oc-lifecycle", env={}, now=1100.0,
                )
        else:
            with store.write(close_write_modules()) as tx:
                state_sessions.mark_stopped(
                    tx, session=sid, cause="gone",
                    actor="job:oc-lifecycle", env={}, now=1100.0,
                )
        # P24: Rule C (job:oc-lifecycle) and crash (cause='gone') keep the armed alarm while work remains owed.
        assert Room.over(store).deadline(sid)["data"]["deadline_id"] == before["deadline_id"]
        assert Room.over(store).message(before["deadline_id"])["data"]["state"] == "waiting"
    with store.write("purge") as tx:
        tx.execute(
            "INSERT INTO purges(target, engine, state) VALUES (?, ?, 'pending')", (sid, engine),
        )
    assert Room.over(store).session(sid, live=False)["data"]["owes_work"]
    return sid, before, inputs


@pytest.mark.parametrize("engine,state", (
    ("opencode", "act"), ("claude", "act"), ("opencode", "running"), ("claude", "crash"),
))
def test_p15_report_coverage_does_not_rearm_act_stopped_subjects(tmp_path, monkeypatch, engine, state):
    with _open_full_store(tmp_path / "p15-coverage.sqlite3") as store:
        _bootstrap_primary_and_inbox(store)
        sid, before, _inputs = _p15_subject(store, engine, state, tmp_path=tmp_path, monkeypatch=monkeypatch)
        _deliver_oc(store, before["deadline_id"], now=2100.0)
        state_sessions.stop(
            store, caller="ses-primary", covers=before["deadline_id"], kind="waiting",
            env=_env_oc("ses-primary"), now=2110.0,
        )
        after = Room.over(store).deadline(sid)["data"]
        assert after["deadline_n"] == before["deadline_n"] + int(state != "act")
        assert (after["deadline_id"] == before["deadline_id"]) == (state == "act")
        if engine == "opencode" and state == "act":
            wake, _ = Mail(store).send(
                kind="steer", body="Resume with this new input.", key="p15:wake", to=sid,
                env=_env_oc("ses-primary"), now=2120.0,
            )
            _deliver_oc(store, wake["id"], now=2121.0)
            assert Room.over(store).session(sid, live=False)["data"]["live_state"] == "running"
            assert Room.over(store).deadline(sid)["data"]["deadline_n"] == before["deadline_n"] + 1


@pytest.mark.parametrize("engine,state", (
    ("opencode", "act"), ("claude", "act"), ("opencode", "running"), ("claude", "crash"),
))
def test_p15_startup_adoption_does_not_rearm_act_stopped_subjects(tmp_path, monkeypatch, engine, state):
    with _open_full_store(tmp_path / "p15-adoption.sqlite3") as store:
        _bootstrap_primary_and_inbox(store)
        sid, before, _inputs = _p15_subject(store, engine, state, tmp_path=tmp_path, monkeypatch=monkeypatch)
        _deliver_oc(store, before["deadline_id"], now=2100.0)
        report = Room.over(store).message(before["deadline_id"])["data"]
        # Historical coverage is a stored fixture fact, without invoking current X5 recurrence.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET covered_seq = ? WHERE id = 'ses-primary'", (report["passed_seq"],),
            )
        ctx = identity.load_extension_fillers().context_for("F5")
        adopted = Deadlines.adopt_covered_reports(store, ctx=ctx, now=2200.0)
        assert {row["session"] for row in adopted} == (set() if state == "act" else {sid})
        after = Room.over(store).deadline(sid)["data"]
        assert after["deadline_n"] == before["deadline_n"] + int(state != "act")


@pytest.mark.parametrize("state", ("act", "running"))
def test_p15_x5_fresh_issue_obeys_the_recorded_stop_cause(tmp_path, monkeypatch, state):
    with _open_full_store(tmp_path / "p15-x5.sqlite3") as store:
        _bootstrap_primary_and_inbox(store)
        sid, before, inputs = _p15_subject(store, "opencode", state, tmp_path=tmp_path, monkeypatch=monkeypatch)
        _deliver_oc(store, before["deadline_id"], now=2100.0)
        state_sessions.stop(
            store, caller=sid, covers=inputs[0], kind="waiting", close=state == "act",
            env=_env_oc(sid), now=2110.0,
        )
        after = Room.over(store).deadline(sid)["data"]
        assert Room.over(store).session(sid, live=False)["data"]["owes_work"]
        assert after["deadline_n"] == before["deadline_n"] + int(state != "act")


def test_waiting_stop_preserves_earlier_and_due_intent(tmp_path: Path) -> None:
    """A2: While owes_work is true, earlier and already-due waiting intentions stay exact; idle waiting cancels as covered."""
    store = _open_full_store(tmp_path / "a2.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-w", role="worker", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
        m1, _ = Mail(store, clock=lambda: 1060.0).send(
            kind="steer", body="task 1", key="a2:m1", to="ses-w", env=_env_oc("ses-primary"), now=1060.0
        )
        m2, _ = Mail(store, clock=lambda: 1062.0).send(
            kind="steer", body="task 2", key="a2:m2", to="ses-w", env=_env_oc("ses-primary"), now=1062.0
        )
        m3, _ = Mail(store, clock=lambda: 1064.0).send(
            kind="steer", body="task 3", key="a2:m3", to="ses-w", env=_env_oc("ses-primary"), now=1064.0
        )
        _deliver_oc(store, int(m1["id"]), now=1061.0)
        _deliver_oc(store, int(m2["id"]), now=1063.0)
        _deliver_oc(store, int(m3["id"]), now=1065.0)

        # Deliberately earlier intention: +10m (600s < worker's 3600s period) preserved while m2/m3 owed.
        chk_early = oc_ring.checkin(store, until="+10m", env=_env_oc("ses-w"), now=2000.0)
        assert chk_early["until"] == 2600.0
        state_sessions.stop(store, caller="ses-w", covers=int(m1["id"]), kind="waiting", env=_env_oc("ses-w"), now=2010.0)
        dl_early = Room(store).deadline("ses-w")["data"]
        assert dl_early["deadline_id"] == chk_early["deadline_id"]
        assert dl_early["message"]["state"] == "waiting"
        assert dl_early["message"]["wake"] == "at:2600.0"

        # Already due (2600.0 < stop_now 2700.0) and still state='waiting' while m3 owed: stop(waiting) must NOT push it forward!
        state_sessions.stop(store, caller="ses-w", covers=int(m2["id"]), kind="waiting", env=_env_oc("ses-w"), now=2700.0)
        dl_due = Room(store).deadline("ses-w")["data"]
        assert dl_due["deadline_id"] == chk_early["deadline_id"]
        assert dl_due["message"]["state"] == "waiting"
        assert dl_due["message"]["wake"] == "at:2600.0"
        assert dl_due["last_checkin_at"] == 2000.0

        # Real checkin deliberately replaces with either longer or shorter deadline and stamps last_checkin_at.
        chk_long = oc_ring.checkin(store, until=9000.0, env=_env_oc("ses-w"), now=2750.0)
        assert chk_long["until"] == 9000.0 and chk_long["last_checkin_at"] == 2750.0
        chk_short = oc_ring.checkin(store, until=3000.0, env=_env_oc("ses-w"), now=2760.0)
        assert chk_short["until"] == 3000.0 and chk_short["last_checkin_at"] == 2760.0

        # Covering the last owed input (m3) cancels the waiting deadline as 'covered'.
        state_sessions.stop(store, caller="ses-w", covers=int(m3["id"]), kind="waiting", env=_env_oc("ses-w"), now=2770.0)
        dl_idle = Room(store).deadline("ses-w")["data"]
        assert dl_idle["message"]["state"] == "returned"
        assert dl_idle["message"]["returned_why"] == "covered"
    finally:
        store.close()


def test_card_until_is_stance_not_a_second_checkin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A3: card --waiting --until writes stance_until only, preserves checkin head while owed (cancels when idle); timer != checkin."""
    import asyncio

    store = _open_full_store(tmp_path / "a3.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A3PRG]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-lead", role="conductor", program="[ap:A3PRG]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc = state_sessions.seat(
                tx, seat="program:[ap:A3PRG]", session="ses-lead", expect_holder=None,
                first_input={"key": "a3:boot", "kind": "steer", "sender": "ses-primary", "body": "go", "delivery": "steer"},
                birth_program="[ap:A3PRG]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        m_owed, _ = Mail(store, clock=lambda: 1052.0).send(
            kind="steer", body="owed steer", key="a3:owed", to="program:[ap:A3PRG]",
            env=_env_oc("ses-primary"), now=1052.0,
        )
        _deliver_oc(store, rc["seat_input"], now=1052.0)
        _deliver_oc(store, int(m_owed["id"]), now=1053.0)

        # Explicit supervision promise at 10000.0; program stance_until at 6000.0 while m_owed remains owed.
        chk = oc_ring.checkin(store, until=10000.0, env=_env_oc("ses-lead"), now=2000.0)
        monkeypatch.setattr(oc_card, "clock", lambda: 2010.0)
        args = oc_card.stop_parser().parse_args(
            ["--waiting", "--until", "6000", "--covers", f"M-{rc['seat_input']}"]
        )
        rc_exit = asyncio.run(oc_card.run_stop(args, store=store, env=_env_oc("ses-lead")))
        assert rc_exit == 0

        prog = Room(store).program("[ap:A3PRG]")["data"]
        assert prog["stance"] == "waiting"
        assert prog["stance_until"] == 6000.0

        dl = Room(store).deadline("ses-lead")["data"]
        assert dl["deadline_id"] == chk["deadline_id"]
        assert dl["deadline_n"] == chk["deadline_n"]
        assert dl["message"]["state"] == "waiting"
        assert dl["message"]["wake"] == "at:10000.0"
        assert dl["last_checkin_at"] == 2000.0

        # Timer ring alone never alters supervision deadline or last_checkin_at.
        oc_ring.ring_at(store, 15000.0, env=_env_oc("ses-lead"), now=2020.0)
        dl_after_timer = Room(store).deadline("ses-lead")["data"]
        assert dl_after_timer["deadline_id"] == chk["deadline_id"]
        assert dl_after_timer["last_checkin_at"] == 2000.0

        # Covering the last owed input sets stance_until and cancels the idle deadline with why='covered'.
        monkeypatch.setattr(oc_card, "clock", lambda: 2030.0)
        args2 = oc_card.stop_parser().parse_args(
            ["--waiting", "--until", "7000", "--covers", f"M-{m_owed['id']}"]
        )
        assert asyncio.run(oc_card.run_stop(args2, store=store, env=_env_oc("ses-lead"))) == 0
        assert Room(store).program("[ap:A3PRG]")["data"]["stance_until"] == 7000.0
        dl_idle = Room(store).deadline("ses-lead")["data"]
        assert dl_idle["message"]["state"] == "returned"
        assert dl_idle["message"]["returned_why"] == "covered"

        help_text = oc_card.stop_parser().format_help()
        assert "stance" in help_text.lower()
        assert "checkin" in help_text.lower()
    finally:
        store.close()


# ==============================================================================
# A4 - A5: Worker & helper destination routing through shared supervisor router
# ==============================================================================


def test_worker_deadline_uses_current_program_supervisor(tmp_path: Path) -> None:
    """A4: Worker with parent Conductor routes deadline to program:[ap:P] and delivers via real Mail."""
    store = _open_full_store(tmp_path / "a4.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A4PRG]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-cond", role="conductor", program="[ap:A4PRG]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc = state_sessions.seat(
                tx, seat="program:[ap:A4PRG]", session="ses-cond", expect_holder=None,
                first_input={"key": "a4:cond:boot", "kind": "steer", "sender": "ses-primary", "body": "go", "delivery": "steer"},
                birth_program="[ap:A4PRG]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        _deliver_oc(store, rc["seat_input"], now=1052.0)
        state_sessions.stop(store, caller="ses-cond", covers=rc["seat_input"], kind="waiting", env=_env_oc("ses-cond"), now=1053.0)

        # Conductor's own deadline stays role:inbox (unchanged non-worker destination).
        assert Room(store).deadline("ses-cond")["data"]["message"]["to"] == "role:inbox"

        # Worker born under Conductor in [ap:A4PRG] -> deadline routes to program:[ap:A4PRG].
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row("ses-worker", role="worker", program="[ap:A4PRG]", parent="ses-cond", started_at=1060.0),
                caller_check={"caller": "ses-cond", "env": _env_oc("ses-cond")},
                start_args={"until": 2000.0},
                now=1060.0,
            )
        dl = Room(store).deadline("ses-worker")["data"]
        assert dl["message"]["to"] == "program:[ap:A4PRG]"
        assert dl["message"]["wake"] == "at:2000.0"

        # Real Mail.step picks it when due and real pass_one delivers to ses-cond.
        step_res = Mail(store, clock=lambda: 2010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            catalog=_CATALOG,
        )
        assert not step_res["errors"]
        picked_ids = {p["id"]: p["target_session"] for p in step_res["picked"]}
        assert picked_ids.get(dl["deadline_id"]) == "ses-cond"
        _deliver_oc(store, dl["deadline_id"], now=2011.0)
        msg_after = Room(store).message(dl["deadline_id"])["data"]
        assert msg_after["state"] == "passed"
        assert msg_after["passed_to"] == "ses-cond"
    finally:
        store.close()


def test_helper_deadline_uses_actual_parent_and_existing_fallback(tmp_path: Path) -> None:
    """A5: Helper with open parent routes directly; closed parent falls back to open program or role:primary."""
    store = _open_full_store(tmp_path / "a5.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A5PRG]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-parent-open", role="worker", program="[ap:A5PRG]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-parent-closed-prog", role="worker", program="[ap:A5PRG]", started_at=1051.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1051.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-parent-closed-free", role="worker", program=None, started_at=1052.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1052.0,
            )
        with store.write(close_write_modules()) as tx:
            state_sessions.mark_stopped(tx, session="ses-parent-closed-prog", cause="act", by="ses-primary", env=_env_oc("ses-primary"), now=1055.0)
            state_sessions.mark_stopped(tx, session="ses-parent-closed-free", cause="act", by="ses-primary", env=_env_oc("ses-primary"), now=1056.0)

        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-h1", role="helper", program="[ap:A5PRG]", parent="ses-parent-open", started_at=1060.0),
                caller_check={"caller": "ses-parent-open", "env": _env_oc("ses-parent-open")},
                start_args={"until": 2000.0}, now=1060.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-h2", role="helper", program="[ap:A5PRG]", parent="ses-parent-closed-prog", started_at=1061.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 2000.0}, now=1061.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-h3", role="helper", program=None, parent="ses-parent-closed-free", started_at=1062.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 2000.0}, now=1062.0,
            )

        assert Room(store).deadline("ses-h1")["data"]["message"]["to"] == "ses-parent-open"
        assert Room(store).deadline("ses-h2")["data"]["message"]["to"] == "ses-parent-closed-prog"  # Locked §5.3.
        assert Room(store).deadline("ses-h3")["data"]["message"]["to"] == "ses-parent-closed-free"  # Stopped parents wake.

        # Real delivery to open parent worker succeeds.
        h1_dl_id = Room(store).deadline("ses-h1")["data"]["deadline_id"]
        _deliver_oc(store, h1_dl_id, now=2010.0)
        assert Room(store).message(h1_dl_id)["data"]["passed_to"] == "ses-parent-open"
    finally:
        store.close()


# ==============================================================================
# A6 - A9: Coverage-driven report recurrence, interval, race priority, idempotence
# ==============================================================================


def test_report_coverage_rearms_still_owed_subject(tmp_path: Path) -> None:
    """A6: Supervisor covering current report re-arms still-owed subject at now+role_period; primary too."""
    store = _open_full_store(tmp_path / "a6.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A6PRG]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-cond", role="conductor", program="[ap:A6PRG]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc = state_sessions.seat(
                tx, seat="program:[ap:A6PRG]", session="ses-cond", expect_holder=None,
                first_input={"key": "a6:cond:boot", "kind": "steer", "sender": "ses-primary", "body": "go", "delivery": "steer"},
                birth_program="[ap:A6PRG]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        _deliver_oc(store, rc["seat_input"], now=1052.0)
        state_sessions.stop(store, caller="ses-cond", covers=rc["seat_input"], kind="waiting", env=_env_oc("ses-cond"), now=1053.0)

        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-w", role="worker", program="[ap:A6PRG]", parent="ses-cond", started_at=1060.0),
                caller_check={"caller": "ses-cond", "env": _env_oc("ses-cond")},
                start_args={"until": 2000.0}, now=1060.0,
            )
        w_in, _ = Mail(store, clock=lambda: 1065.0).send(
            kind="steer", body="do work", key="a6:w:in", to="ses-w", env=_env_oc("ses-cond"), now=1065.0
        )
        _deliver_oc(store, int(w_in["id"]), now=1066.0)
        r1 = Room(store).deadline("ses-w")["data"]["deadline_id"]
        assert Room(store).message(r1)["data"]["to"] == "program:[ap:A6PRG]"
        _deliver_oc(store, r1, now=2050.0)

        # Supervisor covers r1 at t=2100.0 while ses-w still owes w_in.
        state_sessions.stop(store, caller="ses-cond", covers=r1, kind="waiting", env=_env_oc("ses-cond"), now=2100.0)
        dl2 = Room(store).deadline("ses-w")["data"]
        assert dl2["deadline_n"] == 2
        assert dl2["deadline_id"] != r1
        assert dl2["message"]["state"] == "waiting"
        assert dl2["message"]["supersedes"] == r1
        assert dl2["message"]["to"] == "program:[ap:A6PRG]"
        assert dl2["message"]["wake"] == f"at:{2100.0 + check_in_seconds('worker')}"
        assert dl2["last_checkin_at"] is None
        assert Room(store).session("ses-w", live=False)["data"]["covered_seq"] == 0

        # Primary exemption does NOT skip incoming report coverage (freestanding worker reports to role:primary).
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-free-w", role="worker", program=None, parent=None, started_at=2110.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 2500.0}, now=2110.0,
            )
        fw_in, _ = Mail(store, clock=lambda: 2115.0).send(
            kind="steer", body="free work", key="a6:fw:in", to="ses-free-w", env=_env_oc("ses-primary"), now=2115.0
        )
        _deliver_oc(store, int(fw_in["id"]), now=2116.0)
        fr1 = Room(store).deadline("ses-free-w")["data"]["deadline_id"]
        assert Room(store).message(fr1)["data"]["to"] == "role:primary"
        _deliver_oc(store, fr1, now=2550.0)
        state_sessions.stop(store, caller="ses-primary", covers=fr1, kind="waiting", env=_env_oc("ses-primary"), now=2600.0)
        fdl2 = Room(store).deadline("ses-free-w")["data"]
        assert fdl2["deadline_n"] == 2
        assert fdl2["message"]["supersedes"] == fr1
        assert fdl2["message"]["wake"] == f"at:{2600.0 + check_in_seconds('worker')}"
        # Primary itself still has NO automatic deadline.
        assert Room(store).deadline("ses-primary")["data"]["deadline_id"] is None
    finally:
        store.close()


def test_coverage_interval_handles_reports_before_covers(tmp_path: Path) -> None:
    """A7: Covering a later input re-arms all current reports in (prev_covered_seq, covers.passed_seq] without replay."""
    store = _open_full_store(tmp_path / "a7.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A7PRG]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-cond", role="conductor", program="[ap:A7PRG]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc = state_sessions.seat(
                tx, seat="program:[ap:A7PRG]", session="ses-cond", expect_holder=None,
                first_input={"key": "a7:cond:boot", "kind": "steer", "sender": "ses-primary", "body": "go", "delivery": "steer"},
                birth_program="[ap:A7PRG]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        _deliver_oc(store, rc["seat_input"], now=1052.0)
        state_sessions.stop(store, caller="ses-cond", covers=rc["seat_input"], kind="waiting", env=_env_oc("ses-cond"), now=1053.0)

        # Spawn 3 workers: w0 covered in earlier stop; w1 and w2 arrive BEFORE a later steer m_later.
        r_ids: dict[str, int] = {}
        for wid in ("ses-w0", "ses-w1", "ses-w2"):
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx, core_row=_core_row(wid, role="worker", program="[ap:A7PRG]", parent="ses-cond", started_at=1060.0),
                    caller_check={"caller": "ses-cond", "env": _env_oc("ses-cond")},
                    start_args={"until": 2000.0}, now=1060.0,
                )
            wm, _ = Mail(store, clock=lambda: 1065.0).send(
                kind="steer", body=f"work {wid}", key=f"a7:w:{wid}", to=wid, env=_env_oc("ses-cond"), now=1065.0
            )
            _deliver_oc(store, int(wm["id"]), now=1066.0)
            r_ids[wid] = Room(store).deadline(wid)["data"]["deadline_id"]

        # Cover w0's report first at t=2100.0 -> w0 advances to deadline_n=2.
        assert Room(store).message(r_ids["ses-w0"])["data"]["to"] == "program:[ap:A7PRG]"
        _deliver_oc(store, r_ids["ses-w0"], now=2050.0)
        state_sessions.stop(store, caller="ses-cond", covers=r_ids["ses-w0"], kind="waiting", env=_env_oc("ses-cond"), now=2100.0)
        w0_after_first = Room(store).deadline("ses-w0")["data"]
        assert w0_after_first["deadline_n"] == 2

        # Now deliver w1 report, w2 report, then an ordinary steer m_later to ses-cond.
        _deliver_oc(store, r_ids["ses-w1"], now=2200.0)
        _deliver_oc(store, r_ids["ses-w2"], now=2201.0)
        m_later, _ = Mail(store, clock=lambda: 2205.0).send(
            kind="steer", body="ping", key="a7:later", to="program:[ap:A7PRG]", env=_env_oc("ses-primary"), now=2205.0
        )
        _deliver_oc(store, int(m_later["id"]), now=2206.0)

        # Single stop covering m_later covers r_w1 and r_w2 in interval, does NOT replay r_w0!
        state_sessions.stop(store, caller="ses-cond", covers=int(m_later["id"]), kind="waiting", env=_env_oc("ses-cond"), now=2300.0)
        assert Room(store).deadline("ses-w0")["data"]["deadline_n"] == 2  # no historical replay
        for wid in ("ses-w1", "ses-w2"):
            dl = Room(store).deadline(wid)["data"]
            assert dl["deadline_n"] == 2
            assert dl["message"]["supersedes"] == r_ids[wid]
            assert dl["message"]["wake"] == f"at:{2300.0 + check_in_seconds('worker')}"
    finally:
        store.close()


def test_new_checkin_or_subject_finish_wins_before_report_coverage(tmp_path: Path) -> None:
    """A8: Subject checkin or subject finish/close before report coverage prevents stale successor."""
    store = _open_full_store(tmp_path / "a8.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A8PRG]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-cond", role="conductor", program="[ap:A8PRG]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc = state_sessions.seat(
                tx, seat="program:[ap:A8PRG]", session="ses-cond", expect_holder=None,
                first_input={"key": "a8:boot", "kind": "steer", "sender": "ses-primary", "body": "go", "delivery": "steer"},
                birth_program="[ap:A8PRG]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        _deliver_oc(store, rc["seat_input"], now=1052.0)
        state_sessions.stop(store, caller="ses-cond", covers=rc["seat_input"], kind="waiting", env=_env_oc("ses-cond"), now=1053.0)

        def _spawn(wid: str) -> tuple[int, int]:
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx, core_row=_core_row(wid, role="worker", program="[ap:A8PRG]", parent="ses-cond", started_at=1060.0),
                    caller_check={"caller": "ses-cond", "env": _env_oc("ses-cond")},
                    start_args={"until": 2000.0}, now=1060.0,
                )
            wm, _ = Mail(store, clock=lambda: 1065.0).send(
                kind="steer", body="work", key=f"a8:w:{wid}", to=wid, env=_env_oc("ses-cond"), now=1065.0
            )
            _deliver_oc(store, int(wm["id"]), now=1066.0)
            rid = Room(store).deadline(wid)["data"]["deadline_id"]
            _deliver_oc(store, rid, now=2050.0)
            return int(wm["id"]), rid

        _, r_chk = _spawn("ses-w-chk")
        w_fin_in, r_fin = _spawn("ses-w-fin")
        _, r_cls = _spawn("ses-w-cls")
        assert Room(store).message(r_cls)["data"]["to"] == "program:[ap:A8PRG]"

        # 1) ses-w-chk checks in explicitly BEFORE supervisor covers r_chk.
        chk = oc_ring.checkin(store, until=9000.0, env=_env_oc("ses-w-chk"), now=2080.0)
        # 2) ses-w-fin finishes cleanly (nothing owed).
        state_sessions.stop(store, caller="ses-w-fin", covers=w_fin_in, kind="done", env=_env_oc("ses-w-fin"), now=2081.0)
        # 3) Locked §5.5: our act stops the subject, but its uncovered work remains owed.
        with store.write(close_write_modules()) as tx:
            state_sessions.mark_stopped(tx, session="ses-w-cls", cause="act", by="ses-primary", env=_env_oc("ses-primary"), now=2082.0)

        # Supervisor covers all three old reports.
        state_sessions.stop(store, caller="ses-cond", covers=r_cls, kind="waiting", env=_env_oc("ses-cond"), now=2100.0)

        dl_chk = Room(store).deadline("ses-w-chk")["data"]
        assert dl_chk["deadline_id"] == chk["deadline_id"]
        assert dl_chk["deadline_n"] == 2
        assert dl_chk["message"]["wake"] == "at:9000.0"
        assert dl_chk["last_checkin_at"] == 2080.0

        assert Room(store).deadline("ses-w-fin")["data"]["deadline_n"] == 1
        stopped = Room(store).deadline("ses-w-cls")["data"]
        # Rev 6 §5.5: owed work survives, but an act-stopped subject gets no successor ring.
        assert stopped["deadline_n"] == 1
        assert stopped["deadline_id"] == r_cls
        assert stopped["message"]["state"] == "passed"
        assert Room(store).session("ses-w-cls", live=False)["data"]["owes_work"]
    finally:
        store.close()


def test_repeated_supervisor_stop_is_a_total_noop(tmp_path: Path) -> None:
    """A9: Repeating the same covers input is a total no-op (preservation)."""
    store = _open_full_store(tmp_path / "a9.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A9PRG]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-cond", role="conductor", program="[ap:A9PRG]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 2000.0}, now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc = state_sessions.seat(
                tx, seat="program:[ap:A9PRG]", session="ses-cond", expect_holder=None,
                first_input={"key": "a9:boot", "kind": "steer", "sender": "ses-primary", "body": "go", "delivery": "steer"},
                birth_program="[ap:A9PRG]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        _deliver_oc(store, rc["seat_input"], now=1052.0)

        # Conductor's deadline routes to role:inbox on both old and new code -> pure preservation control.
        r1 = Room(store).deadline("ses-cond")["data"]["deadline_id"]
        _deliver_oc(store, r1, now=2050.0)

        s1 = state_sessions.stop(store, caller="ses-inbox", covers=r1, kind="waiting", env=_env_oc("ses-inbox"), now=2100.0)
        assert s1["changed"] is True
        dl_before = Room(store).deadline("ses-cond")["data"]
        msg_count_before = store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"]

        s2 = state_sessions.stop(store, caller="ses-inbox", covers=r1, kind="waiting", env=_env_oc("ses-inbox"), now=2200.0)
        assert s2["changed"] is False
        assert Room(store).deadline("ses-cond")["data"] == dl_before
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == msg_count_before
    finally:
        store.close()


# ==============================================================================
# A10 - A11: Handover carries, displaced-holder coverage, recipient-close X6
# ==============================================================================


def test_handover_keeps_report_with_current_holder(tmp_path: Path) -> None:
    """A10: Seating before/during/after delivery preserves carries; stale coverage ignored; outgoing close replaces."""
    store = _open_full_store(tmp_path / "a10.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A10PRG]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-c1", role="conductor", program="[ap:A10PRG]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc1 = state_sessions.seat(
                tx, seat="program:[ap:A10PRG]", session="ses-c1", expect_holder=None,
                first_input={"key": "a10:c1", "kind": "steer", "sender": "ses-primary", "body": "c1", "delivery": "steer"},
                birth_program="[ap:A10PRG]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        _deliver_oc(store, rc1["seat_input"], now=1052.0)
        state_sessions.stop(store, caller="ses-c1", covers=rc1["seat_input"], kind="waiting", env=_env_oc("ses-c1"), now=1053.0)

        # 1) Seating BEFORE delivery -> report goes straight to new holder c2.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-w1", role="worker", program="[ap:A10PRG]", parent="ses-c1", started_at=1060.0),
                caller_check={"caller": "ses-c1", "env": _env_oc("ses-c1")}, start_args={"until": 2000.0}, now=1060.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-c2", role="conductor", program="[ap:A10PRG]", started_at=1065.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1065.0,
            )
        w1_in, _ = Mail(store, clock=lambda: 1061.0).send(
            kind="steer", body="w1", key="a10:w1:in", to="ses-w1", env=_env_oc("ses-c1"), now=1061.0
        )
        _deliver_oc(store, int(w1_in["id"]), now=1062.0)
        with store.write(seat_write_modules()) as tx:
            rc2 = state_sessions.seat(
                tx, seat="program:[ap:A10PRG]", session="ses-c2", expect_holder="ses-c1",
                first_input={"key": "a10:c2", "kind": "steer", "sender": "ses-primary", "body": "c2", "delivery": "steer"},
                caller="ses-primary", env=_env_oc("ses-primary"), now=1066.0,
            )
        _deliver_oc(store, rc2["seat_input"], now=1067.0)
        state_sessions.stop(store, caller="ses-c2", covers=rc2["seat_input"], kind="waiting", env=_env_oc("ses-c2"), now=1068.0)

        r1 = Room(store).deadline("ses-w1")["data"]["deadline_id"]
        assert Room(store).message(r1)["data"]["to"] == "program:[ap:A10PRG]"
        _deliver_oc(store, r1, now=2050.0)
        assert Room(store).message(r1)["data"]["passed_to"] == "ses-c2"

        # 2) Seating AFTER delivery (no close) -> creates carry C for c3; stale c2 coverage does NOT settle c3's carry!
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-c3", role="conductor", program="[ap:A10PRG]", started_at=2060.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=2060.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc3 = state_sessions.seat(
                tx, seat="program:[ap:A10PRG]", session="ses-c3", expect_holder="ses-c2",
                first_input={"key": "a10:c3", "kind": "steer", "sender": "ses-primary", "body": "c3", "delivery": "steer"},
                caller="ses-primary", env=_env_oc("ses-primary"), now=2061.0,
            )
        assert len(rc3["carries"]) == 1
        c_for_c3 = int(rc3["carries"][0]["id"])
        assert rc3["carries"][0]["carry_of"] == r1

        # Displaced c2 covers its old r1 -> MUST NOT advance ses-w1's deadline!
        state_sessions.stop(store, caller="ses-c2", covers=r1, kind="waiting", env=_env_oc("ses-c2"), now=2065.0)
        assert Room(store).deadline("ses-w1")["data"]["deadline_id"] == r1

        # Current holder c3 receives and covers carry -> re-arms ses-w1!
        _deliver_oc(store, rc3["seat_input"], now=2066.0)
        _deliver_oc(store, c_for_c3, now=2067.0)
        state_sessions.stop(store, caller="ses-c3", covers=c_for_c3, kind="waiting", env=_env_oc("ses-c3"), now=2070.0)
        dl2 = Room(store).deadline("ses-w1")["data"]
        assert dl2["deadline_n"] == 2
        assert dl2["message"]["supersedes"] == r1

        # 3) Seating DURING native delivery -> _maybe_carry_on_holder_change creates carry for c4!
        r2 = dl2["deadline_id"]
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-c4", role="conductor", program="[ap:A10PRG]", started_at=6000.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=6000.0,
            )

        def _seat_mid_send(_sid: str, _text: str, delivery: Any = None, *, id: Any = None) -> tuple[int, dict[str, Any]]:
            with store.write(seat_write_modules()) as tx_mid:
                state_sessions.seat(
                    tx_mid, seat="program:[ap:A10PRG]", session="ses-c4", expect_holder="ses-c3",
                    first_input={"key": "a10:c4", "kind": "steer", "sender": "ses-primary", "body": "c4", "delivery": "steer"},
                    caller="ses-primary", env=_env_oc("ses-primary"), now=6010.0,
                )
            return 200, {"id": id}

        res_mid = pass_one(
            store, r2, halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=_seat_mid_send, read_proc=lambda *_a, **_kw: "alive",
            capture_self_witness=lambda _: dict(_WITNESS), catalog=_CATALOG, clock=lambda: 6005.0,
        )
        assert res_mid["outcome"] == "passed"
        assert res_mid["carry_id"] is not None
        c_mid_id = int(res_mid["carry_id"])
        assert Room(store).message(c_mid_id)["data"]["carry_of"] == r2
        c4_boot = Room(store).session("ses-c4", live=False)["data"]["seat_input"]
        _deliver_oc(store, c4_boot, now=6011.0)
        _deliver_oc(store, c_mid_id, now=6012.0)

        # Lifecycle §5.5: an outgoing act stop does not reissue the report.
        # The existing carry preserves its original due time for the next holder.
        orig_wake = Room(store).message(r2)["data"]["wake"]
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-c5", role="conductor", program="[ap:A10PRG]", started_at=6020.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=6020.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc5 = state_sessions.seat(
                tx, seat="program:[ap:A10PRG]", session="ses-c5", expect_holder="ses-c4",
                first_input={"key": "a10:c5", "kind": "steer", "sender": "ses-primary", "body": "c5", "delivery": "steer"},
                caller="ses-primary", env=_env_oc("ses-primary"), handoff_close_outgoing=True, now=6025.0,
            )
        dl3 = Room(store).deadline("ses-w1")["data"]
        assert dl3["deadline_n"] == 2
        assert dl3["deadline_id"] == r2
        assert dl3["message"]["state"] == "passed"
        assert dl3["message"]["to"] == "program:[ap:A10PRG]"
        assert dl3["message"]["wake"] == orig_wake
        assert dl3["message"]["supersedes"] == r1
        assert len(rc5["carries"]) == 1
        c_for_c5 = int(rc5["carries"][0]["id"])
        # Core carry keeps its canonical root, while the key names the immediate source.
        assert rc5["carries"][0]["carry_of"] == r2
        assert rc5["carries"][0]["key"] == f"carry:{c_mid_id}"
        _deliver_oc(store, rc5["seat_input"], now=6026.0)
        _deliver_oc(store, c_for_c5, now=6027.0)
        assert Room(store).message(c_for_c5)["data"]["passed_to"] == "ses-c5"
        # Real coverage still issues the next deadline; the stop alone never does.
        state_sessions.stop(store, caller="ses-c5", covers=c_for_c5, kind="waiting",
                            env=_env_oc("ses-c5"), now=6030.0)
        dl4 = Room(store).deadline("ses-w1")["data"]
        assert dl4["deadline_n"] == 3 and dl4["message"]["supersedes"] == r2
    finally:
        store.close()


def test_recipient_close_preserves_original_due_time(tmp_path: Path) -> None:
    """A11: A stopped recipient keeps its original report; coverage, not stopping, issues a successor."""
    store = _open_full_store(tmp_path / "a11.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A11PRG]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-cond", role="conductor", program="[ap:A11PRG]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            rc = state_sessions.seat(
                tx, seat="program:[ap:A11PRG]", session="ses-cond", expect_holder=None,
                first_input={"key": "a11:boot", "kind": "steer", "sender": "ses-primary", "body": "go", "delivery": "steer"},
                birth_program="[ap:A11PRG]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        _deliver_oc(store, rc["seat_input"], now=1052.0)
        state_sessions.stop(store, caller="ses-cond", covers=rc["seat_input"], kind="waiting", env=_env_oc("ses-cond"), now=1053.0)

        # Locked §5.5: a stopped direct parent keeps its original future report.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-parent", role="worker", program="[ap:A11PRG]", parent="ses-cond", started_at=1060.0),
                caller_check={"caller": "ses-cond", "env": _env_oc("ses-cond")}, now=1060.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-helper", role="helper", program="[ap:A11PRG]", parent="ses-parent", started_at=1061.0),
                caller_check={"caller": "ses-parent", "env": _env_oc("ses-parent")},
                start_args={"until": 9999.0}, now=1061.0,
            )
        hm, _ = Mail(store, clock=lambda: 1062.0).send(
            kind="steer", body="help", key="a11:h:in", to="ses-helper", env=_env_oc("ses-parent"), now=1062.0
        )
        _deliver_oc(store, int(hm["id"]), now=1063.0)
        h_r1 = Room(store).deadline("ses-helper")["data"]["deadline_id"]
        assert Room(store).message(h_r1)["data"]["to"] == "ses-parent"

        with store.write(close_write_modules()) as tx:
            state_sessions.mark_stopped(tx, session="ses-parent", cause="act", by="ses-primary", env=_env_oc("ses-primary"), now=2000.0)
        h_dl2 = Room(store).deadline("ses-helper")["data"]
        assert h_dl2["deadline_n"] == 1  # Locked §5.5: no recipient-close reissue.
        assert h_dl2["message"]["to"] == "ses-parent"
        assert h_dl2["message"]["wake"] == "at:9999.0"  # exact original future time, not 2000+1800
        assert h_dl2["deadline_id"] == h_r1

        # Locked §5.5: an overdue report already passed to a stopped Conductor is not recalled or reissued.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-worker", role="worker", program="[ap:A11PRG]", parent="ses-cond", started_at=1070.0),
                caller_check={"caller": "ses-cond", "env": _env_oc("ses-cond")},
                start_args={"until": 1500.0}, now=1070.0,
            )
        wm, _ = Mail(store, clock=lambda: 1071.0).send(
            kind="steer", body="work", key="a11:w:in", to="ses-worker", env=_env_oc("ses-cond"), now=1071.0
        )
        _deliver_oc(store, int(wm["id"]), now=1072.0)
        w_r1 = Room(store).deadline("ses-worker")["data"]["deadline_id"]
        _deliver_oc(store, w_r1, now=1600.0)  # uncovered at ses-cond

        with store.write(close_write_modules()) as tx:
            state_sessions.mark_stopped(tx, session="ses-cond", cause="act", by="ses-primary", env=_env_oc("ses-primary"), now=2500.0)
        w_dl2 = Room(store).deadline("ses-worker")["data"]
        assert w_dl2["deadline_n"] == 1  # Locked §5.5.
        assert w_dl2["message"]["to"] == "program:[ap:A11PRG]"
        assert w_dl2["message"]["wake"] == "at:1500.0"  # already due immediately, no grace interval!
        assert w_dl2["message"]["state"] == "passed"
        assert w_dl2["deadline_id"] == w_r1

        # Locked §5.5: real coverage still re-arms once, addressed to the stopped but resumable parent.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-p2", role="worker", program="[ap:A11PRG]", started_at=2600.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=2600.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-h2", role="helper", program="[ap:A11PRG]", parent="ses-p2", started_at=2601.0),
                caller_check={"caller": "ses-p2", "env": _env_oc("ses-p2")}, start_args={"until": 2700.0}, now=2601.0,
            )
        h2m, _ = Mail(store, clock=lambda: 2602.0).send(
            kind="steer", body="h2 work", key="a11:h2:in", to="ses-h2", env=_env_oc("ses-p2"), now=2602.0
        )
        _deliver_oc(store, int(h2m["id"]), now=2603.0)
        h2_r1 = Room(store).deadline("ses-h2")["data"]["deadline_id"]
        _deliver_oc(store, h2_r1, now=2750.0)
        state_sessions.stop(
            store, caller="ses-p2", covers=h2_r1, kind="done", close=True, env=_env_oc("ses-p2"), now=2800.0
        )
        h2_dl2 = Room(store).deadline("ses-h2")["data"]
        assert h2_dl2["deadline_n"] == 2  # One coverage successor, locked §5.5.
        assert h2_dl2["message"]["to"] == "ses-p2"  # Locked §5.3: a stopped parent keeps its notice.
        assert h2_dl2["message"]["wake"] == f"at:{2800.0 + check_in_seconds('helper')}"
    finally:
        store.close()


# ==============================================================================
# A12 - A16: Blocked-program notice, non-F5/refusal/uncertainty/finish/F8 controls
# ==============================================================================


def test_blocked_current_deadline_notifies_primary_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A12: An unheld program notifies once; a stopped holder is resumable, not blocked."""
    monkeypatch.setattr("oc_client.oc_prompt", lambda *_args, **_kwargs: (200, {"ok": True}))
    store = _open_full_store(tmp_path / "a12.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A12UNH]")
            _seed_open_program(tx, "[ap:A12CLS]")

        # 1) Initially unheld open program [ap:A12UNH].
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-w-unh", role="worker", program="[ap:A12UNH]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 2000.0}, now=1050.0,
            )
        r_unh = Room(store).deadline("ses-w-unh")["data"]["deadline_id"]
        assert Room(store).message(r_unh)["data"]["to"] == "program:[ap:A12UNH]"

        # Before due (t=1500): ZERO program-blocked notice.
        step0 = Mail(store, clock=lambda: 1500.0).step(
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG
        )
        assert not step0["errors"]
        assert store.read("SELECT key FROM messages WHERE key LIKE 'program-blocked:%'") == []

        # 2) Closed-holder open program [ap:A12CLS] where holder closed BEFORE worker deadline created!
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-old-cond", role="conductor", program="[ap:A12CLS]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            state_sessions.seat(
                tx, seat="program:[ap:A12CLS]", session="ses-old-cond", expect_holder=None,
                first_input={"key": "a12:c:boot", "kind": "steer", "sender": "ses-primary", "body": "c", "delivery": "steer"},
                birth_program="[ap:A12CLS]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        with store.write(close_write_modules()) as tx:
            state_sessions.mark_stopped(tx, session="ses-old-cond", cause="act", by="ses-primary", env=_env_oc("ses-primary"), now=1055.0)
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-w-cls", role="worker", program="[ap:A12CLS]", parent="ses-old-cond", started_at=1060.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 2000.0}, now=1060.0,
            )
        r_cls = Room(store).deadline("ses-w-cls")["data"]["deadline_id"]
        assert Room(store).message(r_cls)["data"]["to"] == "program:[ap:A12CLS]"

        # Locked §5.1: only the unheld program is blocked; the stopped holder can take its mail.
        step1 = Mail(store, clock=lambda: 2100.0).step(
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG
        )
        assert not step1["errors"]
        keys = sorted(r["key"] for r in store.read("SELECT key FROM messages WHERE key LIKE 'program-blocked:%'"))
        assert keys == sorted([
            f"program-blocked:{r_unh}:no-holder:role:primary",
        ])
        assert Room(store).message(r_unh)["data"]["state"] == "waiting"
        assert Room(store).message(r_cls)["data"]["returned_why"] is None  # Locked §5.1: not closed.

        # Repeated Mail.step emits ZERO duplicates.
        step2 = Mail(store, clock=lambda: 2200.0).step(
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG
        )
        assert not step2["errors"]
        assert len(store.read("SELECT id FROM messages WHERE key LIKE 'program-blocked:%'")) == 1  # Locked §5.1.

        # Race: valid holder seated between snapshot precheck and transactional revalidation -> ZERO stale notice!
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A12RACE]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-w-race", role="worker", program="[ap:A12RACE]", started_at=2210.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 2250.0}, now=2210.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-race-cond", role="conductor", program="[ap:A12RACE]", started_at=2215.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=2215.0,
            )
        r_race = Room(store).deadline("ses-w-race")["data"]["deadline_id"]
        real_write = store.write
        seated_in_race = {"done": False}

        @contextmanager
        def _race_write(mod: Any) -> Any:
            if not seated_in_race["done"] and mod == "state":
                seated_in_race["done"] = True
                with real_write(seat_write_modules()) as stx:
                    state_sessions.seat(
                        stx, seat="program:[ap:A12RACE]", session="ses-race-cond", expect_holder=None,
                        first_input={"key": "a12:race:boot", "kind": "steer", "sender": "ses-primary", "body": "boot", "delivery": "steer"},
                        birth_program="[ap:A12RACE]", caller="ses-primary", env=_env_oc("ses-primary"), now=2290.0,
                    )
            with real_write(mod) as tx:
                yield tx

        store.write = _race_write  # type: ignore[method-assign]
        try:
            Mail(store, clock=lambda: 2300.0).step(
                halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG
            )
        finally:
            store.write = real_write  # type: ignore[method-assign]
        assert store.read(
            "SELECT id FROM messages WHERE key LIKE ?", (f"program-blocked:{r_race}:%",)
        ) == []
    finally:
        store.close()


def test_other_rings_and_non_f5_mail_keep_existing_disposition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A13: Stopping a holder does not strand ordinary rings or program mail."""
    monkeypatch.setattr("oc_client.oc_prompt", lambda *_args, **_kwargs: (200, {"ok": True}))
    store = _open_full_store(tmp_path / "a13.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:A13PRG]")
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-c13", role="conductor", program="[ap:A13PRG]", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1050.0,
            )
        with store.write(seat_write_modules()) as tx:
            state_sessions.seat(
                tx, seat="program:[ap:A13PRG]", session="ses-c13", expect_holder=None,
                first_input={"key": "a13:boot", "kind": "steer", "sender": "ses-primary", "body": "go", "delivery": "steer"},
                birth_program="[ap:A13PRG]", caller="ses-primary", env=_env_oc("ses-primary"), now=1051.0,
            )
        # Ordinary timer ring to program:[ap:A13PRG].
        t_res = oc_ring.ring_at(store, 1500.0, env=_env_oc("ses-c13"), now=1052.0)
        assert t_res["to"] == "program:[ap:A13PRG]"
        # Stop the Conductor by our own act at t = 1060.
        with store.write(close_write_modules()) as tx:
            state_sessions.mark_stopped(tx, session="ses-c13", cause="act", by="ses-primary", env=_env_oc("ses-primary"), now=1060.0)
        # Locked §5.1: mail sent after the stop is stored for the resumable holder.
        m_after, _ = Mail(store, clock=lambda: 1070.0).send(
            kind="steer", body="late steer", key="a13:steer:after", to="program:[ap:A13PRG]",
            env=_env_oc("ses-primary"), now=1070.0,
        )
        # Mail sent before the stop is equally resumable, with no close-only blocked notice.
        with store.write("state") as tx:
            m_before, _ = state_messages.insert_message(
                tx, key="a13:steer:before", kind="steer", sender="ses-primary", to="program:[ap:A13PRG]",
                body="pre-close steer", delivery="steer", wake="now", now=1055.0,
            )

        res = Mail(store, clock=lambda: 2000.0).step(
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG
        )
        assert not res["errors"]
        keys = {r["key"] for r in store.read("SELECT key FROM messages WHERE key LIKE 'program-blocked:%'")}
        assert not any(k.startswith(f"program-blocked:{m_before['id']}:") for k in keys)  # Locked §5.1.
        assert not any(k.startswith(f"program-blocked:{t_res['id']}:") for k in keys)
        assert not any(k.startswith(f"program-blocked:{m_after['id']}:") for k in keys)
    finally:
        store.close()


def test_refused_and_uncertain_report_delivery_stays_honest(tmp_path: Path) -> None:
    """A14: Delivery refusal stays waiting; post-mark uncertainty stays not known + primary notice (preservation)."""
    store = _open_full_store(tmp_path / "a14.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-w14", role="worker", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 1500.0}, now=1050.0,
            )
        r_id = Room(store).deadline("ses-w14")["data"]["deadline_id"]
        # 1) Refused (HTTP 429 pre-write refusal) -> waiting with refused_why, zero subject coverage or duplicate head.
        res_ref = pass_one(
            store, r_id, halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=lambda *_a, **_kw: (429, {"err": "busy"}),
            read_proc=lambda *_a, **_kw: "alive", capture_self_witness=lambda _: dict(_WITNESS),
            catalog=_CATALOG, clock=lambda: 1600.0,
        )
        assert res_ref["outcome"] == "refused"
        row_ref = Room(store).message(r_id)["data"]
        assert row_ref["state"] == "waiting" and row_ref["refused_why"]
        assert Room(store).deadline("ses-w14")["data"]["deadline_n"] == 1

        # 2) Post-mark transport exception -> not known + primary notice, zero resend/false passed.
        def _boom(*_a: Any, **_kw: Any) -> Any:
            raise TimeoutError("socket dropped post-mark")

        res_unk = pass_one(
            store, r_id, halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=_boom, read_proc=lambda *_a, **_kw: "alive",
            capture_self_witness=lambda _: dict(_WITNESS), catalog=_CATALOG, clock=lambda: 1700.0,
        )
        assert res_unk["outcome"] == "not known"
        assert Room(store).message(r_id)["data"]["state"] == "not known"
        notices = store.read("SELECT key, \"to\" FROM messages WHERE key LIKE ?", (f"not-known:{r_id}:%",))
        assert len(notices) == 1 and notices[0]["to"] == "role:primary"
        assert Room(store).session("ses-w14", live=False)["data"]["covered_seq"] == 0
    finally:
        store.close()


def test_normal_finish_stops_future_deadline_recurrence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A15: Coverage completion stops recurrence; rev 8 explicit close retires deadline_id even when owed, Rule C keeps it."""
    store = _open_full_store(tmp_path / "a15.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-w-done", role="worker", started_at=1050.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 1500.0}, now=1050.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-w-close", role="worker", started_at=1051.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 5000.0}, now=1051.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-w-owed", role="worker", started_at=1052.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 5000.0}, now=1052.0,
            )
            state_sessions.start(
                tx, core_row=_core_row("ses-w-rule-c", role="worker", started_at=1053.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 5000.0}, now=1053.0,
            )
        wm, _ = Mail(store, clock=lambda: 1055.0).send(
            kind="steer", body="work", key="a15:w:in", to="ses-w-done", env=_env_oc("ses-primary"), now=1055.0
        )
        _deliver_oc(store, int(wm["id"]), now=1056.0)
        wm_owed, _ = Mail(store, clock=lambda: 1057.0).send(
            kind="steer", body="owed work", key="a15:w-owed:in", to="ses-w-owed", env=_env_oc("ses-primary"), now=1057.0
        )
        _deliver_oc(store, int(wm_owed["id"]), now=1058.0)
        wm_rc, _ = Mail(store, clock=lambda: 1059.0).send(
            kind="steer", body="rule c work", key="a15:w-rc:in", to="ses-w-rule-c", env=_env_oc("ses-primary"), now=1059.0
        )
        _deliver_oc(store, int(wm_rc["id"]), now=1060.0)
        r_done = Room(store).deadline("ses-w-done")["data"]["deadline_id"]
        _deliver_oc(store, r_done, now=1600.0)  # historical delivered report

        # Subject finishes cleanly -> nothing owed; historical delivered r_done stays passed (never recalled).
        state_sessions.stop(store, caller="ses-w-done", covers=int(wm["id"]), kind="done", env=_env_oc("ses-w-done"), now=1650.0)
        assert Room(store).message(r_done)["data"]["state"] == "passed"

        # Supervisor (actual passed_to recipient) later covers historical r_done -> ZERO successor!
        recipient_sid = Room(store).message(r_done)["data"]["passed_to"]
        state_sessions.stop(store, caller=recipient_sid, covers=r_done, kind="waiting", env=_env_oc(recipient_sid), now=1700.0)
        assert Room(store).deadline("ses-w-done")["data"]["deadline_n"] == 1

        # Rev 8 §11 (P24): explicit close retires deadline_id even when owes_work holds; Rule C keeps single-shot alarm.
        r_cls = Room(store).deadline("ses-w-close")["data"]["deadline_id"]
        r_owed = Room(store).deadline("ses-w-owed")["data"]["deadline_id"]
        r_rc = Room(store).deadline("ses-w-rule-c")["data"]["deadline_id"]
        with store.write(close_write_modules()) as tx:
            state_sessions.mark_stopped(tx, session="ses-w-close", cause="act", by="ses-primary", env=_env_oc("ses-primary"), now=1710.0)
            state_sessions.mark_stopped(tx, session="ses-w-owed", cause="act", by="ses-primary", env=_env_oc("ses-primary"), now=1710.0)
        _patch_attested_unit_f5(tmp_path, monkeypatch, "oc-lifecycle")
        with store.write(close_write_modules()) as tx:
            state_sessions.mark_stopped(tx, session="ses-w-rule-c", cause="act", actor="job:oc-lifecycle", env={}, now=1710.0)
        assert Room(store).message(r_cls)["data"]["state"] == "returned"
        assert Room(store).message(r_cls)["data"]["returned_why"] == "retired"
        assert Room(store).message(r_owed)["data"]["state"] == "returned"
        assert Room(store).message(r_owed)["data"]["returned_why"] == "retired"
        assert Room(store).message(r_rc)["data"]["state"] == "waiting"
        assert Room(store).message(r_rc)["data"]["returned_why"] is None
    finally:
        store.close()


def test_unrelated_f5_and_f8_contracts_are_preserved(tmp_path: Path) -> None:
    """A16: Primary exemption, base-gone, X13 no-op, intervals, and F8 X5 restart/program_waits survive (preservation)."""
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    store = _open_full_store(tmp_path / "a16.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        # Primary has no automatic deadline.
        assert Room(store).deadline("ses-primary")["data"]["deadline_id"] is None

        # Role intervals match [check_in_s] including Item 6 (helper/desk=3600; inbox/allocator/unseated standing=1800).
        assert check_in_seconds("worker") == 3600
        assert check_in_seconds("helper") == 3600
        assert check_in_seconds("desk") == 3600
        assert check_in_seconds("standing", seat="role:desk") == 3600
        assert check_in_seconds("standing") == 1800
        assert check_in_seconds("standing", seat="role:inbox") == 1800
        assert check_in_seconds("standing", seat="role:allocator") == 1800
        assert check_in_seconds("conductor") == 3600

        # F8 X5: opencode_restart_requests waiting -> ready AND operations.program_waits preserved across stop.
        with store.write(("operations", "state")) as tx:
            _seed_open_program(tx, "[ap:A16PRG]")
            tx.execute(
                "INSERT INTO opencode_restart_requests "
                "(id, requested_by, requested_at, admission_state) "
                "VALUES ('req-a16', 'ses-primary', 1005.0, 'waiting')"
            )
            tx.execute(
                "INSERT INTO program_waits (program, waited_on_at, waited_on_by) VALUES ('[ap:A16PRG]', 1005.0, 'ses-primary')"
            )
        m_p, _ = Mail(store, clock=lambda: 1010.0).send(
            kind="steer", body="ping", key="a16:p", to="role:primary", env=_env_oc("ses-primary"), now=1010.0
        )
        _deliver_oc(store, int(m_p["id"]), now=1011.0)
        state_sessions.stop(store, caller="ses-primary", covers=int(m_p["id"]), kind="waiting", env=_env_oc("ses-primary"), now=1020.0)
        req = store.read("SELECT admission_state, ready_at FROM opencode_restart_requests WHERE id = 'req-a16'")[0]
        assert req["admission_state"] == "ready" and req["ready_at"] == 1020.0
        assert len(store.read("SELECT program FROM program_waits WHERE program = '[ap:A16PRG]'")) == 1

        # X13 host read is explicit no-op on Neon worker waiting deadline.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row(
                    "agy-16", engine="antigravity", role="worker", cwd=str(work_dir), effort="high", started_at=1030.0
                ),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                start_args={"until": 5000.0}, now=1030.0,
            )
            tx.execute("UPDATE sessions SET pid = 6100, pid_start = 9100, spool = '/tmp/s16' WHERE id = 'agy-16'")
        dl_before = Room(store).deadline("agy-16")["data"]
        with store.write(("state", "supervision")) as tx:
            state_sessions.record_output(
                tx, session="agy-16", spool_generation=1, spool_path="/tmp/s16",
                read_offset=50, context_tokens=100, context_window=200000, context_at=1040.0, now=1040.0,
            )
        assert Room(store).deadline("agy-16")["data"] == dl_before
    finally:
        store.close()


# ==============================================================================
# A17 - A19: Finite F5 startup adoption (direct + R/A/C/B, recheck/crash, controls)
# ==============================================================================


def test_startup_adopts_quiet_covered_current_report_without_subject_traffic(tmp_path: Path) -> None:
    """A17: Real Keeper.run adopts direct-covered, R/A/C/B carried, primary-recipient, and changed-supervisor cohorts."""
    # 1) Directly covered root R from pinned old production owners.
    db_dir, meta_dir = build_pinned_old_cohort_db(tmp_path, "direct_covered")
    assert meta_dir["old_source_pin"] == OLD_SOURCE_PIN
    store_dir = Store.open(db_dir, create=False)
    try:
        ready_seen: dict[str, Any] = {}

        def _notify_dir(payload: str) -> None:
            if payload == "READY=1":
                ready_seen["dl"] = Room(store_dir).deadline("ses-w-direct")["data"]

        Keeper(
            store_dir, clock=lambda: 3000.0, notify=_notify_dir,
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
        ).run(passes=0, sleep=lambda _s: None)
        dl = ready_seen["dl"]
        assert dl["deadline_n"] == 2
        assert dl["message"]["state"] == "waiting"
        assert dl["message"]["supersedes"] == meta_dir["root_r"]
        assert dl["message"]["wake"] == f"at:{meta_dir['orig_until']}"
        assert dl["message"]["to"] == "program:[ap:OLDPRG]"
        assert dl["last_checkin_at"] is None
        assert Room(store_dir).session("ses-w-direct", live=False)["data"]["covered_seq"] == 0
        # Real Mail delivers the adopted head to current Conductor.
        _deliver_oc(store_dir, dl["deadline_id"], now=3005.0)
        assert Room(store_dir).message(dl["deadline_id"])["data"]["passed_to"] == "ses-cond-1"
    finally:
        store_dir.close()

    # 2) R/A/C/B transferred-and-covered sequence from pinned old production owners.
    db_racb, meta_racb = build_pinned_old_cohort_db(tmp_path, "racb_carried")
    assert meta_racb["a_covered_seq"] < meta_racb["r_row"]["passed_seq"]  # R historically uncovered at A!
    assert meta_racb["b_covered_seq"] >= meta_racb["c_row"]["passed_seq"]  # C actually covered at B!
    assert meta_racb["c_row"]["carry_of"] == meta_racb["root_r"]
    store_racb = Store.open(db_racb, create=False)
    try:
        ready_racb: dict[str, Any] = {}
        Keeper(
            store_racb, clock=lambda: 3000.0,
            notify=lambda p: ready_racb.setdefault("dl", Room(store_racb).deadline("ses-w-racb")["data"]) if p == "READY=1" else None,
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
        ).run(passes=0, sleep=lambda _s: None)
        dl = ready_racb["dl"]
        assert dl["deadline_n"] == 2
        assert dl["message"]["state"] == "waiting"
        assert dl["message"]["supersedes"] == meta_racb["root_r"]
        assert dl["message"]["wake"] == f"at:{meta_racb['orig_until']}"
        assert dl["message"]["to"] == "program:[ap:OLDPRG]"
        assert dl["last_checkin_at"] is None
        assert Room(store_racb).session("ses-w-racb", live=False)["data"]["covered_seq"] == 0
        _deliver_oc(store_racb, dl["deadline_id"], now=3005.0)
        assert Room(store_racb).message(dl["deadline_id"])["data"]["passed_to"] == "ses-cond-1"
    finally:
        store_racb.close()

    # 3) role:primary as old report recipient (both direct and R/A/C/B handover on role:primary).
    db_pri, meta_pri = build_pinned_old_cohort_db(tmp_path, "primary_direct_and_racb")
    store_pri = Store.open(db_pri, create=False)
    try:
        Keeper(
            store_pri, clock=lambda: 3000.0, notify=lambda _p: None,
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
        ).run(passes=0, sleep=lambda _s: None)
        for subj, exp_r, exp_u in (
            (meta_pri["direct_subject"], meta_pri["direct_r"], meta_pri["direct_until"]),
            (meta_pri["racb_subject"], meta_pri["racb_r"], meta_pri["racb_until"]),
        ):
            dl = Room(store_pri).deadline(subj)["data"]
            assert dl["deadline_n"] == 2
            assert dl["message"]["supersedes"] == exp_r
            assert dl["message"]["wake"] == f"at:{exp_u}"
            assert dl["message"]["to"] == "role:primary"
            assert dl["message"]["state"] == "waiting"
    finally:
        store_pri.close()

    # 4) Changed current supervisor before startup (new Conductor seated on program -> routes to current supervisor).
    db_chg, _ = build_pinned_old_cohort_db(tmp_path / "sub_chg", "racb_carried")
    store_chg = Store.open(db_chg, create=False)
    try:
        # Close old parent Conductor ses-cond-1 and seat new Conductor ses-cond-2 -> still routes to program:[ap:OLDPRG],
        # delivering to ses-cond-2 (current holder) without needing remembered holder.
        with store_chg.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-cond-2", role="conductor", program="[ap:OLDPRG]", started_at=2500.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=2500.0,
            )
        with store_chg.write(seat_write_modules()) as tx:
            rc2 = state_sessions.seat(
                tx, seat="program:[ap:OLDPRG]", session="ses-cond-2", expect_holder="ses-cond-1",
                first_input={"key": "a17:c2", "kind": "steer", "sender": "ses-primary", "body": "c2", "delivery": "steer"},
                caller="ses-primary", env=_env_oc("ses-primary"), handoff_close_outgoing=True, now=2501.0,
            )
        _deliver_oc(store_chg, rc2["seat_input"], now=2502.0)
        Keeper(
            store_chg, clock=lambda: 3000.0, notify=lambda _p: None,
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
        ).run(passes=0, sleep=lambda _s: None)
        dl = Room(store_chg).deadline("ses-w-racb")["data"]
        assert dl["deadline_n"] == 2 and dl["message"]["to"] == "program:[ap:OLDPRG]"
        _deliver_oc(store_chg, dl["deadline_id"], now=3005.0)
        assert Room(store_chg).message(dl["deadline_id"])["data"]["passed_to"] == "ses-cond-2"
    finally:
        store_chg.close()


def test_startup_adoption_is_idempotent_and_rechecks_current_facts(tmp_path: Path) -> None:
    """A18: Idempotence, same-pointer re-seat recheck, competing checkin/finish, rollback, real crash & wake error."""
    # 1) Repeated startup is idempotent.
    db_idem, meta_idem = build_pinned_old_cohort_db(tmp_path, "racb_carried")
    store_idem = Store.open(db_idem, create=False)
    try:
        Keeper(
            store_idem, clock=lambda: 3000.0, notify=lambda _p: None,
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
        ).run(passes=0, sleep=lambda _s: None)
        dl1 = Room(store_idem).deadline("ses-w-racb")["data"]
        assert dl1["deadline_n"] == 2
        Keeper(
            store_idem, clock=lambda: 3100.0, notify=lambda _p: None,
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
        ).run(passes=0, sleep=lambda _s: None)
        assert Room(store_idem).deadline("ses-w-racb")["data"] == dl1
    finally:
        store_idem.close()

    # 2) Same-pointer full-set/current-hold recheck: R uncovered at noncurrent A, C covered at B;
    # re-seat A onto role:inbox BETWEEN snapshot close and adoption write -> unchanged deadline_id MUST be skipped!
    db_racb_fresh, _ = build_pinned_old_cohort_db(tmp_path / "sub_reseat", "racb_carried")
    store_re = Store.open(db_racb_fresh, create=False)
    try:
        real_write = store_re.write
        triggered = {"n": 0}

        @contextmanager
        def _reseat_before_adopt(mod: Any) -> Any:
            if mod == ("state", "supervision") and triggered["n"] == 0:
                triggered["n"] += 1
                # Legal owner transaction: re-seat A onto role:inbox before adoption tx!
                with real_write(seat_write_modules()) as stx:
                    state_sessions.seat(
                        stx, seat="role:inbox", session="ses-inbox-a", expect_holder="ses-inbox-b",
                        first_input={"key": "a18:reseat:a", "kind": "steer", "sender": "ses-primary", "body": "back", "delivery": "steer"},
                        caller="ses-primary", env=_env_oc("ses-primary"), now=2990.0,
                    )
            with real_write(mod) as tx:
                yield tx

        store_re.write = _reseat_before_adopt  # type: ignore[method-assign]
        try:
            Keeper(
                store_re, clock=lambda: 3000.0, notify=lambda _p: None,
                halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
            ).run(passes=0, sleep=lambda _s: None)
        finally:
            store_re.write = real_write  # type: ignore[method-assign]
        assert triggered["n"] == 1
        # Pointer stayed at R, and adoption skipped because R is now uncovered at current holder A!
        assert Room(store_re).deadline("ses-w-racb")["data"]["deadline_n"] == 1
    finally:
        store_re.close()

    # 3) Competing checkin and competing subject finish before adoption write both win.
    db_comp, meta_comp = build_pinned_old_cohort_db(tmp_path / "sub_comp", "two_candidates_crash")
    store_comp = Store.open(db_comp, create=False)
    try:
        real_write = store_comp.write
        comp_done = {"done": False}

        @contextmanager
        def _compete_before_adopt(mod: Any) -> Any:
            if mod == ("state", "supervision") and not comp_done["done"]:
                comp_done["done"] = True
                # w1 explicitly checks in; w2 finishes its owed input!
                with real_write(("state", "supervision")) as ctx_chk:
                    Deadlines.checkin(ctx_chk, caller="ses-w-c1", until=9999.0, env=_env_oc("ses-w-c1"), now=2995.0)
                w2_work = int(store_comp.read("SELECT id FROM messages WHERE key = 'old:work:ses-w-c2'")[0]["id"])
                store_comp.write = real_write  # type: ignore[method-assign]
                state_sessions.stop(store_comp, caller="ses-w-c2", covers=w2_work, kind="done", env=_env_oc("ses-w-c2"), now=2996.0)
                store_comp.write = _compete_before_adopt  # type: ignore[method-assign]
            with real_write(mod) as tx:
                yield tx

        store_comp.write = _compete_before_adopt  # type: ignore[method-assign]
        try:
            Keeper(
                store_comp, clock=lambda: 3000.0, notify=lambda _p: None,
                halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
            ).run(passes=0, sleep=lambda _s: None)
        finally:
            store_comp.write = real_write  # type: ignore[method-assign]
        dl_w1 = Room(store_comp).deadline("ses-w-c1")["data"]
        assert dl_w1["deadline_n"] == 2 and dl_w1["message"]["wake"] == "at:9999.0" and dl_w1["last_checkin_at"] == 2995.0
        assert Room(store_comp).deadline("ses-w-c2")["data"]["deadline_n"] == 1
    finally:
        store_comp.close()

    # 4) Injected pre-commit exception demonstrates clean SQLite rollback (separate from crash!).
    db_rb, meta_rb = build_pinned_old_cohort_db(tmp_path / "sub_rb", "direct_covered")
    store_rb = Store.open(db_rb, create=False)
    try:
        real_write = store_rb.write

        @contextmanager
        def _fail_pre_commit(mod: Any) -> Any:
            with real_write(mod) as tx:
                yield tx
                raise RuntimeError("injected-pre-commit-rollback")

        store_rb.write = _fail_pre_commit  # type: ignore[method-assign]
        ready_rb: list[str] = []
        with pytest.raises(RuntimeError, match="injected-pre-commit-rollback"):
            Keeper(
                store_rb, clock=lambda: 3000.0, notify=ready_rb.append,
                halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
            ).run(passes=0, sleep=lambda _s: None)
        store_rb.write = real_write  # type: ignore[method-assign]
        assert ready_rb == []
        assert Room(store_rb).deadline("ses-w-direct")["data"]["deadline_n"] == 1
        assert store_rb.read("SELECT id FROM messages WHERE key = 'deadline:ses-w-direct:2'") == []
    finally:
        store_rb.close()

    # 5) Real file-backed process-exit/reopen crash tests (pre-commit os._exit AND post-commit/pre-return os._exit).
    crash_env = dict(os.environ)
    crash_env["PYTHONPATH"] = str(_REPO_ROOT / "scripts")

    # 5a: Pre-commit os._exit(99) leaves zero partial successor on durable reopen.
    db_crash_pre, _ = build_pinned_old_cohort_db(tmp_path / "sub_crash_pre", "direct_covered")
    pre_script = (
        "import os, sys\n"
        "from contextlib import contextmanager\n"
        "from pathlib import Path\n"
        "from engine.keeper import Keeper\n"
        "from engine.store import Store\n"
        "s = Store.open(Path(sys.argv[1]), create=False)\n"
        "rw = s.write\n"
        "@contextmanager\n"
        "def crash_pre(mod):\n"
        "    with rw(mod) as tx:\n"
        "        yield tx\n"
        "        os._exit(99)\n"
        "s.write = crash_pre\n"
        "Keeper(s, clock=lambda: 3000.0, notify=lambda _p: None, "
        "halt_lock_path=Path(sys.argv[1]).parent / 'no-halt.lock', launch_unit=lambda _c: None, "
        "catalog={'models': {}, 'ladders': {}, 'rules': {}}).run(passes=0, sleep=lambda _x: None)\n"
    )
    proc_pre = subprocess.run([sys.executable, "-c", pre_script, str(db_crash_pre)], env=crash_env, capture_output=True, text=True)
    assert proc_pre.returncode == 99, proc_pre.stderr
    store_reopen_pre = Store.open(db_crash_pre, create=False)
    try:
        assert Room(store_reopen_pre).deadline("ses-w-direct")["data"]["deadline_n"] == 1
        assert store_reopen_pre.read("SELECT id FROM messages WHERE key = 'deadline:ses-w-direct:2'") == []
    finally:
        store_reopen_pre.close()

    # 5b: Post-commit/pre-return os._exit(98) after candidate 1 commits in 2-candidate cohort:
    # durable reopen sees candidate 1 committed, candidate 2 untouched; restart finishes candidate 2 idempotently!
    db_crash_post, _ = build_pinned_old_cohort_db(tmp_path / "sub_crash_post", "two_candidates_crash")
    post_script = (
        "import os, sys\n"
        "from contextlib import contextmanager\n"
        "from pathlib import Path\n"
        "from engine.keeper import Keeper\n"
        "from engine.store import Store\n"
        "s = Store.open(Path(sys.argv[1]), create=False)\n"
        "rw = s.write\n"
        "n = {'c': 0}\n"
        "@contextmanager\n"
        "def crash_after_first_commit(mod):\n"
        "    with rw(mod) as tx:\n"
        "        yield tx\n"
        "    n['c'] += 1\n"
        "    if n['c'] == 1:\n"
        "        os._exit(98)\n"
        "s.write = crash_after_first_commit\n"
        "Keeper(s, clock=lambda: 3000.0, notify=lambda _p: None, "
        "halt_lock_path=Path(sys.argv[1]).parent / 'no-halt.lock', launch_unit=lambda _c: None, "
        "catalog={'models': {}, 'ladders': {}, 'rules': {}}).run(passes=0, sleep=lambda _x: None)\n"
    )
    proc_post = subprocess.run([sys.executable, "-c", post_script, str(db_crash_post)], env=crash_env, capture_output=True, text=True)
    assert proc_post.returncode == 98, proc_post.stderr
    store_reopen_post = Store.open(db_crash_post, create=False)
    try:
        assert Room(store_reopen_post).deadline("ses-w-c1")["data"]["deadline_n"] == 2
        assert Room(store_reopen_post).deadline("ses-w-c2")["data"]["deadline_n"] == 1
        Keeper(
            store_reopen_post, clock=lambda: 3010.0, notify=lambda _p: None,
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
        ).run(passes=0, sleep=lambda _s: None)
        assert Room(store_reopen_post).deadline("ses-w-c1")["data"]["deadline_n"] == 2  # idempotent!
        assert Room(store_reopen_post).deadline("ses-w-c2")["data"]["deadline_n"] == 2  # finished!
    finally:
        store_reopen_post.close()

    # 6) Post-commit StateWakeSignalError: committed head stands durable; rerun is idempotent!
    db_wake, _ = build_pinned_old_cohort_db(tmp_path / "sub_wake_err", "direct_covered")
    wake_blocker = db_wake.parent / "state.wake"
    if wake_blocker.exists():
        wake_blocker.unlink()
    wake_blocker.mkdir()  # Making state.wake a directory causes real Store.write post-COMMIT OSError -> StateWakeSignalError!
    store_wake = Store.open(db_wake, create=False)
    try:
        ready_wake: list[str] = []
        with pytest.raises(StateWakeSignalError):
            Keeper(
                store_wake, clock=lambda: 3000.0, notify=ready_wake.append,
                halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
            ).run(passes=0, sleep=lambda _s: None)
        assert ready_wake == []
        # Committed head stands durable despite wake-signal error!
        dl_durable = Room(store_wake).deadline("ses-w-direct")["data"]
        assert dl_durable["deadline_n"] == 2 and dl_durable["message"]["state"] == "waiting"
        wake_blocker.rmdir()
        Keeper(
            store_wake, clock=lambda: 3005.0, notify=ready_wake.append,
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
        ).run(passes=0, sleep=lambda _s: None)
        assert ready_wake == ["READY=1"]
        assert Room(store_wake).deadline("ses-w-direct")["data"] == dl_durable
    finally:
        store_wake.close()


def test_startup_preserves_nonmatching_deadline_classes(tmp_path: Path) -> None:
    """A19: Startup preserves waiting/passing/not-known/terminal/no-owed/primary/absent & same-root current controls."""
    # Part 1: Decisive same-root negative controls (older covered R coexists with current uncovered/waiting/passing/not-known C).
    db_neg, meta_neg = build_pinned_old_cohort_db(tmp_path, "same_root_negatives")
    store_neg = Store.open(db_neg, create=False)
    try:
        Keeper(
            store_neg, clock=lambda: 3000.0, notify=lambda _p: None,
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
        ).run(passes=0, sleep=lambda _s: None)
        for wid, orig_r in meta_neg["roots"].items():
            dl = Room(store_neg).deadline(wid)["data"]
            assert dl["deadline_n"] == 1, f"{wid} must not be adopted while current carry remains owed"
            assert dl["deadline_id"] == orig_r
    finally:
        store_neg.close()

    # Part 2: Nonmatching classes (future waiting, due waiting, passing root, not known root, closed, no-owed, primary, absent).
    store = _open_full_store(tmp_path / "a19_classes.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write(start_write_modules()) as tx:
            for wid, until_t in (
                ("ses-fut", 9000.0),
                ("ses-due", 1500.0),
                ("ses-pass-root", 1500.0),
                ("ses-unk-root", 1500.0),
                ("ses-closed", 1400.0),
                ("ses-no-owed", 1400.0),
            ):
                state_sessions.start(
                    tx, core_row=_core_row(wid, role="worker", started_at=1050.0),
                    caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                    start_args={"until": until_t}, now=1050.0,
                )
            # Absent session_supervision row: raw session with no supervision row.
            tx.execute(
                "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done, started_at, program_kind) "
                "VALUES ('ses-absent', 'opencode', 'worker', 0, 0, 0, 1050.0, 'freestanding')"
            )
        # Give owed work to fut, due, pass-root, unk-root, closed (NOT no-owed).
        for wid in ("ses-fut", "ses-due", "ses-pass-root", "ses-unk-root", "ses-closed"):
            m, _ = Mail(store, clock=lambda: 1060.0).send(
                kind="steer", body="work", key=f"a19:{wid}", to=wid, env=_env_oc("ses-primary"), now=1060.0
            )
            _deliver_oc(store, int(m["id"]), now=1061.0)

        r_pass = Room(store).deadline("ses-pass-root")["data"]["deadline_id"]
        r_unk = Room(store).deadline("ses-unk-root")["data"]["deadline_id"]
        r_no_owed = Room(store).deadline("ses-no-owed")["data"]["deadline_id"]
        r_closed = Room(store).deadline("ses-closed")["data"]["deadline_id"]
        # Deliver r_closed (earlier id) then r_no_owed at t=1450 (before ses-due's 1500 due time!).
        _deliver_oc(store, r_closed, now=1450.0)
        _deliver_oc(store, r_no_owed, now=1451.0)
        with store.write(close_write_modules()) as tx:
            state_sessions.mark_stopped(tx, session="ses-closed", cause="act", by="ses-primary", env=_env_oc("ses-primary"), now=1452.0)
        # Cover through r_no_owed on the actual passed_to recipient (role:inbox on old code, role:primary on new code).
        rec_no_owed = Room(store).message(r_no_owed)["data"]["passed_to"]
        state_sessions.stop(store, caller=rec_no_owed, covers=r_no_owed, kind="waiting", env=_env_oc(rec_no_owed), now=1455.0)
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passing', claims=1, passed_to='ses-primary', claim_pid=9222, "
                "claim_start=222, claim_boot='boot-a1-21', marked_at=1606.0 WHERE id = ?",
                (r_pass,),
            )
            tx.execute(
                "UPDATE messages SET state='not known', claims=1, passed_to='ses-primary', marked_at=1607.0 WHERE id = ?",
                (r_unk,),
            )

        before = {
            wid: Room(store).deadline(wid)["data"]
            for wid in ("ses-fut", "ses-due", "ses-pass-root", "ses-unk-root", "ses-closed", "ses-no-owed", "ses-primary")
        }
        Keeper(
            store, clock=lambda: 3000.0, notify=lambda _p: None,
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG,
        ).run(passes=0, sleep=lambda _s: None)
        for wid, snap in before.items():
            assert Room(store).deadline(wid)["data"] == snap, f"{wid} should stay unchanged"
        assert Room(store).deadline("ses-absent")["code"] == "not_found"
    finally:
        store.close()


# ==============================================================================
# A20 - A21: Standing waiting-stop preservation & deliberate planned-wait checkin
# ==============================================================================


def test_standing_waiting_stop_preserves_exact_head_and_destination(tmp_path: Path) -> None:
    """A20: Actual role='standing' holders (Inbox/Allocator/Desk) preserve live heads while owed and cancel with why='covered' when idle."""
    store = _open_full_store(tmp_path / "a20.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1797650000.0)
        # Seed real standing allocator and desk holders.
        for sid, seat in (("ses-allocator", "role:allocator"), ("ses-desk", "role:desk")):
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx, core_row=_core_row(sid, role="standing", seat=seat, started_at=1797650010.0),
                    caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1797650010.0,
                )
            with store.write(seat_write_modules()) as tx:
                rs = state_sessions.seat(
                    tx, seat=seat, session=sid, expect_holder=None, number=1,
                    first_input={"key": f"a20:boot:{sid}", "kind": "steer", "sender": "ses-primary", "body": "boot", "delivery": "steer"},
                    caller="ses-primary", env=_env_oc("ses-primary"), now=1797650011.0,
                )
            _deliver_oc(store, rs["seat_input"], now=1797650012.0)
            state_sessions.stop(store, caller=sid, covers=rs["seat_input"], kind="waiting", env=_env_oc(sid), now=1797650013.0)
            # Idle boot waiting stop clears deadline cleanly with why='covered'.
            assert Room(store).deadline(sid)["data"]["message"]["returned_why"] == "covered"

        # 1) Allocator: explicit head preserved while another input remains owed, then cancelled on idle stop.
        m_alloc, _ = Mail(store, clock=lambda: 1797651100.0).send(
            kind="steer", body="alloc pass 1", key="a20:alloc:1", to="role:allocator", env=_env_oc("ses-primary"), now=1797651100.0
        )
        m_alloc2, _ = Mail(store, clock=lambda: 1797651102.0).send(
            kind="steer", body="alloc pass 2", key="a20:alloc:2", to="role:allocator", env=_env_oc("ses-primary"), now=1797651102.0
        )
        _deliver_oc(store, int(m_alloc["id"]), now=1797651105.0)
        _deliver_oc(store, int(m_alloc2["id"]), now=1797651106.0)
        chk_alloc = oc_ring.checkin(store, until=1797654397.71069, env=_env_oc("ses-allocator"), now=1797651180.0)
        state_sessions.stop(
            store, caller="ses-allocator", covers=int(m_alloc["id"]), kind="waiting",
            env=_env_oc("ses-allocator"), now=1797651194.4988995,
        )
        dl_alloc = Room(store).deadline("ses-allocator")["data"]
        assert dl_alloc["deadline_id"] == chk_alloc["deadline_id"]
        assert dl_alloc["deadline_n"] == chk_alloc["deadline_n"]
        assert dl_alloc["message"]["state"] == "waiting"
        assert dl_alloc["message"]["wake"] == "at:1797654397.71069"
        assert dl_alloc["message"]["to"] == "role:primary"
        assert dl_alloc["last_checkin_at"] == 1797651180.0
        # Covering last owed input cancels cleanly.
        state_sessions.stop(
            store, caller="ses-allocator", covers=int(m_alloc2["id"]), kind="waiting",
            env=_env_oc("ses-allocator"), now=1797651200.0,
        )
        assert Room(store).deadline("ses-allocator")["data"]["message"]["returned_why"] == "covered"

        # 2) Inbox: explicit head preserved while owed, cancelled on idle waiting stop.
        m_inb, _ = Mail(store, clock=lambda: 1797651900.0).send(
            kind="steer", body="check-in 1", key="a20:inbox:1", to="role:inbox", wake="now",
            env=_env_oc("ses-primary"), now=1797651900.0,
        )
        m_inb2, _ = Mail(store, clock=lambda: 1797651902.0).send(
            kind="steer", body="check-in 2", key="a20:inbox:2", to="role:inbox", wake="now",
            env=_env_oc("ses-primary"), now=1797651902.0,
        )
        _deliver_oc(store, int(m_inb["id"]), now=1797651905.0)
        _deliver_oc(store, int(m_inb2["id"]), now=1797651906.0)
        chk_inb = oc_ring.checkin(store, until=1797653719.6827228, env=_env_oc("ses-inbox"), now=1797651919.6827228)
        state_sessions.stop(
            store, caller="ses-inbox", covers=int(m_inb["id"]), kind="waiting",
            env=_env_oc("ses-inbox"), now=1797651954.2621021,
        )
        dl_inb = Room(store).deadline("ses-inbox")["data"]
        assert dl_inb["deadline_id"] == chk_inb["deadline_id"]
        assert dl_inb["message"]["state"] == "waiting"
        assert dl_inb["message"]["wake"] == "at:1797653719.6827228"
        assert dl_inb["message"]["to"] == "role:primary"
        assert dl_inb["last_checkin_at"] == 1797651919.6827228
        state_sessions.stop(
            store, caller="ses-inbox", covers=int(m_inb2["id"]), kind="waiting",
            env=_env_oc("ses-inbox"), now=1797651960.0,
        )
        assert Room(store).deadline("ses-inbox")["data"]["message"]["returned_why"] == "covered"

        # 3) Desk: earlier intention AND already-due waiting head survive while owed, then cancel when idle.
        m_d1, _ = Mail(store, clock=lambda: 1797652000.0).send(
            kind="steer", body="desk 1", key="a20:desk:1", to="role:desk", wake="now", env=_env_oc("ses-primary"), now=1797652000.0
        )
        m_d2, _ = Mail(store, clock=lambda: 1797652002.0).send(
            kind="steer", body="desk 2", key="a20:desk:2", to="role:desk", wake="now", env=_env_oc("ses-primary"), now=1797652002.0
        )
        m_d3, _ = Mail(store, clock=lambda: 1797652004.0).send(
            kind="steer", body="desk 3", key="a20:desk:3", to="role:desk", wake="now", env=_env_oc("ses-primary"), now=1797652004.0
        )
        _deliver_oc(store, int(m_d1["id"]), now=1797652005.0)
        _deliver_oc(store, int(m_d2["id"]), now=1797652006.0)
        _deliver_oc(store, int(m_d3["id"]), now=1797652007.0)
        chk_d_early = oc_ring.checkin(store, until=1797652500.0, env=_env_oc("ses-desk"), now=1797652010.0)
        state_sessions.stop(store, caller="ses-desk", covers=int(m_d1["id"]), kind="waiting", env=_env_oc("ses-desk"), now=1797652020.0)
        assert Room(store).deadline("ses-desk")["data"]["deadline_id"] == chk_d_early["deadline_id"]
        assert Room(store).deadline("ses-desk")["data"]["message"]["wake"] == "at:1797652500.0"
        assert Room(store).deadline("ses-desk")["data"]["message"]["to"] == "role:primary"

        # Already due at 1797652600.0 while m_d3 is still owed -> still preserved!
        state_sessions.stop(store, caller="ses-desk", covers=int(m_d2["id"]), kind="waiting", env=_env_oc("ses-desk"), now=1797652600.0)
        assert Room(store).deadline("ses-desk")["data"]["deadline_id"] == chk_d_early["deadline_id"]
        assert Room(store).deadline("ses-desk")["data"]["message"]["wake"] == "at:1797652500.0"
        assert Room(store).deadline("ses-desk")["data"]["message"]["state"] == "waiting"

        # Covering m_d3 clears the idle Desk deadline cleanly.
        state_sessions.stop(store, caller="ses-desk", covers=int(m_d3["id"]), kind="waiting", env=_env_oc("ses-desk"), now=1797652610.0)
        assert Room(store).deadline("ses-desk")["data"]["message"]["returned_why"] == "covered"

        # Primary remains exempt.
        assert Room(store).deadline("ses-primary")["data"]["deadline_id"] is None
    finally:
        store.close()


def test_planned_standing_wait_requires_deliberate_checkin_intention(tmp_path: Path) -> None:
    """A21: Idle standing waiting stops cancel deadlines as 'covered' so quiet 50m intervals never false-alarm, while active owed stops still enforce check-in deadlines and X3 re-arms on next arrival."""
    import asyncio

    store = _open_full_store(tmp_path / "a21.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1797650000.0)
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx, core_row=_core_row("ses-allocator", role="standing", seat="role:allocator", started_at=1797650010.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")}, now=1797650010.0,
            )
        with store.write(seat_write_modules()) as tx:
            ra = state_sessions.seat(
                tx, seat="role:allocator", session="ses-allocator", expect_holder=None, number=1,
                first_input={"key": "a21:alloc:boot", "kind": "steer", "sender": "ses-primary", "body": "boot", "delivery": "steer"},
                caller="ses-primary", env=_env_oc("ses-primary"), now=1797650011.0,
            )
        _deliver_oc(store, ra["seat_input"], now=1797650012.0)
        state_sessions.stop(store, caller="ses-allocator", covers=ra["seat_input"], kind="waiting", env=_env_oc("ses-allocator"), now=1797650013.0)
        assert Room(store).deadline("ses-allocator")["data"]["message"]["returned_why"] == "covered"

        # 1) Inbox covers its pass with nothing owed: idle waiting stop cancels its 30m pass-start checkin
        # as 'covered', so a quiet 50m gap before the next oc-check-in.timer never false-alarms!
        m1, _ = Mail(store, clock=lambda: 1797651900.0).send(
            kind="steer", body="check-in 1", key="a21:inb:1", to="role:inbox", wake="now",
            env=_env_oc("ses-primary"), now=1797651900.0,
        )
        _deliver_oc(store, int(m1["id"]), now=1797651905.0)
        chk_start = oc_ring.checkin(store, env=_env_oc("ses-inbox"), now=1797651919.6827228)
        assert chk_start["until"] == pytest.approx(1797653719.6827228)
        args1 = oc_card.stop_parser().parse_args(["--waiting", "--covers", f"M-{m1['id']}"])
        assert asyncio.run(oc_card.run_stop(args1, store=store, env=_env_oc("ses-inbox"))) == 0
        dl_idle = Room(store).deadline("ses-inbox")["data"]
        assert dl_idle["deadline_id"] == chk_start["deadline_id"]
        assert dl_idle["message"]["state"] == "returned"
        assert dl_idle["message"]["returned_why"] == "covered"
        # At 04:20 UTC (past the cancelled 04:15:19 checkin): zero false alarm!
        step_mid = Mail(store, clock=lambda: 1797654000.0).step(
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG
        )
        assert not step_mid["errors"]
        assert all(p["id"] != chk_start["deadline_id"] for p in step_mid["picked"])

        # 2) Next arrival re-arms via X3 automatically; while work remains owed, explicit checkin --until D
        # survives a covering waiting stop and genuinely missed D past 04:26:37 remains reportable!
        m2, _ = Mail(store, clock=lambda: 1797651960.0).send(
            kind="steer", body="check-in 2", key="a21:inb:2", to="role:inbox", wake="now",
            env=_env_oc("ses-primary"), now=1797651960.0,
        )
        m3, _ = Mail(store, clock=lambda: 1797651962.0).send(
            kind="steer", body="check-in 3 owed", key="a21:inb:3", to="role:inbox", wake="now",
            env=_env_oc("ses-primary"), now=1797651962.0,
        )
        _deliver_oc(store, int(m2["id"]), now=1797651965.0)
        dl_x3 = Room(store).deadline("ses-inbox")["data"]
        assert dl_x3["message"]["state"] == "waiting"
        assert dl_x3["message"]["wake"] == f"at:{1797651965.0 + 1800.0}"
        _deliver_oc(store, int(m3["id"]), now=1797651966.0)
        planned_d = 1797654397.71069
        chk_plan = oc_ring.checkin(store, until=planned_d, env=_env_oc("ses-inbox"), now=1797651970.0)
        args2 = oc_card.stop_parser().parse_args(["--waiting", "--covers", f"M-{m2['id']}"])
        assert asyncio.run(oc_card.run_stop(args2, store=store, env=_env_oc("ses-inbox"))) == 0
        dl_plan = Room(store).deadline("ses-inbox")["data"]
        assert dl_plan["deadline_id"] == chk_plan["deadline_id"]
        assert dl_plan["message"]["state"] == "waiting"
        assert dl_plan["message"]["wake"] == f"at:{planned_d}"
        # Past planned_d (04:30 UTC): genuinely missed D IS due and reportable!
        step_late = Mail(store, clock=lambda: 1797654600.0).step(
            halt_lock_path=tmp_path / "no-halt.lock", launch_unit=lambda _c: None, catalog=_CATALOG
        )
        assert any(p["id"] == chk_plan["deadline_id"] for p in step_late["picked"])

        # 3) Timer ring creation never stamps last_checkin_at; delivery of a timer to idle allocator
        # re-arms a fresh +1800s deadline via X3 without stamping last_checkin_at.
        dl_alloc_before = Room(store).deadline("ses-allocator")["data"]
        assert dl_alloc_before["last_checkin_at"] is None
        wake_res = oc_ring.ring_at(store, 1797654097.71069, env=_env_oc("ses-allocator"), now=1797651200.0)
        assert Room(store).deadline("ses-allocator")["data"] == dl_alloc_before
        _deliver_oc(store, wake_res["id"], now=1797654100.0)
        dl_alloc_after = Room(store).deadline("ses-allocator")["data"]
        assert dl_alloc_after["message"]["state"] == "waiting"
        assert dl_alloc_after["message"]["wake"] == f"at:{1797654100.0 + 1800.0}"
        assert dl_alloc_after["last_checkin_at"] is None
    finally:
        store.close()


# ==============================================================================
# False-alarm package ([ap:YAEPLV] M-20327): Items 1, 3, 5, 6 end-to-end
# ==============================================================================


def test_false_alarm_package_seat_aware_desk_helper_ttl_and_x2_retirements(tmp_path: Path) -> None:
    """Items 1, 3, 5, 6 end-to-end: standing role:desk=3600s, helper=3600s, inbox/allocator/unseated=1800s,
    X2 retires displaced predecessor & role:primary birth deadlines, and idle waiting stops cancel with why='covered'."""
    store = _open_full_store(tmp_path / "pkg.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)

        # Item 6: live standing Desk (role='standing', seat='role:desk') gets 3600s across X1, X3, X5, checkin, and recurrence.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row("ses-desk-1", role="standing", seat="role:desk", started_at=2000.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                now=2000.0,
            )
            state_sessions.start(
                tx,
                core_row=_core_row("ses-alloc-1", role="standing", seat="role:allocator", started_at=2000.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                now=2000.0,
            )
            state_sessions.start(
                tx,
                core_row=_core_row("ses-unseated-st", role="standing", seat=None, started_at=2000.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                now=2000.0,
            )
            state_sessions.start(
                tx,
                core_row=_core_row("ses-helper-1", role="helper", parent="ses-primary", started_at=2000.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                now=2000.0,
            )
        assert Room(store).deadline("ses-desk-1")["data"]["message"]["wake"] == "at:5600.0"       # +3600s
        assert Room(store).deadline("ses-alloc-1")["data"]["message"]["wake"] == "at:3800.0"      # +1800s
        assert Room(store).deadline("ses-unseated-st")["data"]["message"]["wake"] == "at:3800.0"  # +1800s
        assert Room(store).deadline("ses-helper-1")["data"]["message"]["wake"] == "at:5600.0"     # +3600s

        # Seat desk-1, cover its boot input (Item 1 cancels idle waiting deadline), then verify X3 & bare checkin use +3600s.
        with store.write(seat_write_modules()) as tx:
            rd = state_sessions.seat(
                tx, seat="role:desk", session="ses-desk-1", expect_holder=None, number=1,
                first_input={"key": "pkg:desk:1", "kind": "steer", "sender": "ses-primary", "body": "boot", "delivery": "steer"},
                caller="ses-primary", env=_env_oc("ses-primary"), now=2005.0,
            )
        _deliver_oc(store, rd["seat_input"], now=2006.0)
        state_sessions.stop(store, caller="ses-desk-1", covers=rd["seat_input"], kind="waiting", env=_env_oc("ses-desk-1"), now=2010.0)
        assert Room(store).deadline("ses-desk-1")["data"]["message"]["returned_why"] == "covered"

        m_d, _ = Mail(store, clock=lambda: 2100.0).send(
            kind="steer", body="desk batch", key="pkg:desk:2", to="role:desk", wake="now",
            env=_env_oc("ses-primary"), now=2100.0,
        )
        _deliver_oc(store, int(m_d["id"]), now=2105.0)
        assert Room(store).deadline("ses-desk-1")["data"]["message"]["wake"] == "at:5705.0"  # X3 +3600s
        chk_d = oc_ring.checkin(store, env=_env_oc("ses-desk-1"), now=2200.0)
        assert chk_d["until"] == 5800.0  # bare checkin +3600s

        # Item 3: non-closing seat swap retires ses-desk-1's waiting deadline with why='retired'.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row("ses-desk-2", role="standing", seat="role:desk", started_at=2300.0),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                now=2300.0,
            )
        with store.write(seat_write_modules()) as tx:
            state_sessions.seat(
                tx, seat="role:desk", session="ses-desk-2", expect_holder="ses-desk-1",
                first_input={"key": "pkg:desk:swap", "kind": "steer", "sender": "ses-primary", "body": "swap", "delivery": "steer"},
                caller="ses-primary", env=_env_oc("ses-primary"), handoff_close_outgoing=False, now=2305.0,
            )
        prev_dl = Room(store).deadline("ses-desk-1")["data"]
        assert prev_dl["message"]["state"] == "returned"
        assert prev_dl["message"]["returned_why"] == "retired"

        # Item 5: a Manager born with seat=None gets a birth deadline, and seating onto role:primary cancels it as 'retired'.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row("ses-mgr-cold", role="manager", seat=None, started_at=2400.0),
                now=2400.0,
            )
        cold_birth = Room(store).deadline("ses-mgr-cold")["data"]
        assert cold_birth["deadline_n"] == 1 and cold_birth["message"]["state"] == "waiting"
        with store.write(seat_write_modules()) as tx:
            state_sessions.seat(
                tx, seat="role:primary", session="ses-mgr-cold", expect_holder="ses-primary",
                first_input={"key": "pkg:primary:swap", "kind": "steer", "sender": "ses-primary", "body": "swap", "delivery": "steer"},
                caller="ses-primary", env=_env_oc("ses-primary"), now=2410.0,
            )
        cold_after = Room(store).deadline("ses-mgr-cold")["data"]
        assert cold_after["message"]["state"] == "returned"
        assert cold_after["message"]["returned_why"] == "retired"
    finally:
        store.close()


# ==============================================================================
# Rev 8 ([ap:40QKKD] §11): P22 (displaced-holder F5 suppression) and P24 (X22)
# ==============================================================================


def test_p22_displaced_holder_gets_no_f5_deadline_rings(tmp_path: Path) -> None:
    """P22 ([ap:40QKKD] rev 8 §11): displaced former holder gets zero automatic F5 rings across X1 resume, X3, X5, coverage, adoption."""
    from engine.state import resume_write_modules

    work_dir = tmp_path / "cwd-p22"
    work_dir.mkdir()
    store = _open_full_store(tmp_path / "p22-f5.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        with store.write("state") as tx:
            _seed_open_program(tx, "[ap:P22F5]")

        # Start and seat agy-c1 on program:[ap:P22F5].
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row(
                    "agy-c1",
                    engine="antigravity",
                    role="conductor",
                    program="[ap:P22F5]",
                    seat="program:[ap:P22F5]",
                    cwd=str(work_dir),
                    effort="high",
                    binding="secret-agy-c1",
                    started_at=1050.0,
                ),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                now=1050.0,
            )
            tx.execute(
                "UPDATE sessions SET pid = ?, pid_start = ?, boot_id = ?, drained_generation = 1 WHERE id = 'agy-c1'",
                (_WITNESS["pid"], _WITNESS["pid_start"], _WITNESS["boot_id"]),
            )
        # Birth deadline armed on newly started pre-seating Conductor (seat_number is None, holds_seat == 0).
        birth_dl = Room(store).deadline("agy-c1")["data"]
        assert birth_dl["deadline_n"] == 1 and birth_dl["message"]["state"] == "waiting"

        with store.write(seat_write_modules()) as tx:
            rc1 = state_sessions.seat(
                tx,
                seat="program:[ap:P22F5]",
                session="agy-c1",
                expect_holder=None,
                number=1,
                first_input={"key": "p22f5:c1:m1", "kind": "steer", "sender": "ses-primary", "body": "boot", "delivery": "steer"},
                caller="ses-primary",
                env=_env_oc("ses-primary"),
                now=1055.0,
            )
        _deliver_host(store, rc1["seat_input"], now=1056.0)
        state_sessions.stop(
            store,
            caller="agy-c1",
            covers=rc1["seat_input"],
            kind="waiting",
            env={
                "AGY_CONTEXT_EXECUTION_ID": "agy-c1",
                "AGY_CONTEXT_GENERATION": "1",
                "AGY_CONTEXT_BINDING": "secret-agy-c1",
            },
            now=1058.0,
        )

        # Deliver uncovered seat message to agy-c1, then hand off to agy-c2.
        m_seat, _ = Mail(store, clock=lambda: 1060.0).send(
            kind="steer", body="seat work", key="p22f5:seat", to="program:[ap:P22F5]",
            env=_env_oc("ses-primary"), now=1060.0,
        )
        _deliver_host(store, int(m_seat["id"]), now=1061.0)
        assert Room(store).session_owes_work("agy-c1")["data"]["owes_work"] is True

        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row(
                    "agy-c2",
                    engine="antigravity",
                    role="conductor",
                    program="[ap:P22F5]",
                    seat="program:[ap:P22F5]",
                    cwd=str(work_dir),
                    effort="high",
                    binding="secret-agy-c2",
                    started_at=1070.0,
                ),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                now=1070.0,
            )
        with store.write(seat_write_modules()) as tx:
            state_sessions.seat(
                tx,
                seat="program:[ap:P22F5]",
                session="agy-c2",
                expect_holder="agy-c1",
                first_input={"key": "p22f5:c2:m1", "kind": "steer", "sender": "ses-primary", "body": "boot2", "delivery": "steer"},
                caller="ses-primary",
                env=_env_oc("ses-primary"),
                handoff_close_outgoing=True,
                now=1075.0,
            )

        assert Room(store).session_owes_work("agy-c1")["data"]["owes_work"] is False
        assert "agy-c1" not in {r["id"] for r in Room(store).wake_candidates()["items"]}
        n_after_handoff = Room(store).deadline("agy-c1")["data"]["deadline_n"]
        assert Room(store).deadline("agy-c1")["data"]["message"]["returned_why"] == "retired"

        # 1. X1 resume arm on displaced agy-c1 issues zero new deadline (even with carried seat mail in history).
        with store.write(resume_write_modules()) as tx:
            state_sessions.next_generation(
                tx,
                session="agy-c1",
                expected_generation=1,
                boot_id=_WITNESS["boot_id"],
                binding_sha256=hashlib.sha256(b"secret-agy-c1-g2").hexdigest(),
                requested_model="google/gemini-4-neon",
                effort="high",
                now=1100.0,
            )
            tx.execute("UPDATE sessions SET pid = 4243, pid_start = 99002 WHERE id = 'agy-c1'")
        assert Room(store).deadline("agy-c1")["data"]["deadline_n"] == n_after_handoff

        # 2. X3 claim on direct steer to displaced agy-c1 issues zero new deadline.
        m_dir1, _ = Mail(store, clock=lambda: 1110.0).send(
            kind="steer", body="direct 1", key="p22f5:dir1", to="agy-c1",
            env=_env_oc("ses-primary"), now=1110.0,
        )
        _deliver_host(store, int(m_dir1["id"]), now=1111.0)
        assert Room(store).deadline("agy-c1")["data"]["deadline_n"] == n_after_handoff

        # 3. X5 stop (partial coverage while direct work remains owed) on displaced agy-c1 issues zero new deadline.
        m_dir2, _ = Mail(store, clock=lambda: 1112.0).send(
            kind="steer", body="direct 2", key="p22f5:dir2", to="agy-c1",
            env=_env_oc("ses-primary"), now=1112.0,
        )
        _deliver_host(store, int(m_dir2["id"]), now=1113.0)
        assert Room(store).session_owes_work("agy-c1")["data"]["owes_work"] is True
        state_sessions.stop(
            store,
            caller="agy-c1",
            covers=int(m_dir1["id"]),
            kind="waiting",
            env={
                "AGY_CONTEXT_EXECUTION_ID": "agy-c1",
                "AGY_CONTEXT_GENERATION": "2",
                "AGY_CONTEXT_BINDING": "secret-agy-c1-g2",
            },
            now=1115.0,
        )
        assert Room(store).deadline("agy-c1")["data"]["deadline_n"] == n_after_handoff

        # 4. Seed a prior passed deadline report for displaced agy-c1 -> neither after_report_coverage nor adopt_covered_reports re-arms!
        ctx = identity.load_extension_fillers().context_for("F5")
        with store.write(("state", "supervision")) as tx:
            prior_rep = Deadlines.issue(
                tx, "agy-c1", 1200.0, "seeded pre-displacement report",
                ctx=ctx, sender="engine", now=1120.0,
            )
        n_seeded = Room(store).deadline("agy-c1")["data"]["deadline_n"]
        assert n_seeded == n_after_handoff + 1
        _deliver_oc(store, prior_rep["deadline_id"], now=1205.0)
        rep_row = Room(store).message(prior_rep["deadline_id"])["data"]
        sup_sid = rep_row["passed_to"]
        state_sessions.stop(
            store, caller=sup_sid, covers=prior_rep["deadline_id"], kind="waiting",
            env=_env_oc(sup_sid), now=1210.0,
        )
        assert Room(store).deadline("agy-c1")["data"]["deadline_n"] == n_seeded

        adopted = Deadlines.adopt_covered_reports(store, ctx=ctx, now=1220.0)
        assert all(row["session"] != "agy-c1" for row in adopted)
        assert Room(store).deadline("agy-c1")["data"]["deadline_n"] == n_seeded

        # 5. A newly started not-yet-seated Conductor (seat='program:[ap:P22F5]', seat_number=None, holds_seat=0)
        #    STILL receives its birth deadline from x1_start_or_resume(mode='start').
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row(
                    "agy-c3-preseat",
                    engine="antigravity",
                    role="conductor",
                    program="[ap:P22F5]",
                    seat="program:[ap:P22F5]",
                    cwd=str(work_dir),
                    effort="high",
                    binding="secret-agy-c3",
                    started_at=1230.0,
                ),
                caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                now=1230.0,
            )
        dl_pre = Room(store).deadline("agy-c3-preseat")["data"]
        assert dl_pre["deadline_n"] == 1 and dl_pre["message"]["state"] == "waiting"
    finally:
        store.close()


def test_p24_explicit_stop_session_and_rule_c_single_shot_no_recurrence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P24 ([ap:40QKKD] rev 8 §11): oc_seat.stop_session retires owed deadline_id; Rule C keeps single-shot then explicit close retires."""
    import oc_seat

    store = _open_full_store(tmp_path / "p24-stop-door.sqlite3")
    try:
        _bootstrap_primary_and_inbox(store, now=1000.0)
        for sid, eng in (("ses-w-exp", "opencode"), ("ses-w-rc", "opencode"), ("agy-w-crash", "antigravity")):
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row(sid, engine=eng, role="worker", parent="ses-primary", started_at=1050.0),
                    caller_check={"caller": "ses-primary", "env": _env_oc("ses-primary")},
                    start_args={"until": 2000.0},
                    now=1050.0,
                )
                if eng == "antigravity":
                    tx.execute(
                        "UPDATE sessions SET pid = ?, pid_start = ?, boot_id = ? WHERE id = ?",
                        (_WITNESS["pid"], _WITNESS["pid_start"], _WITNESS["boot_id"], sid),
                    )
            msg, _ = Mail(store, clock=lambda: 1060.0).send(
                kind="steer", body="owed work", key=f"p24:{sid}", to=sid,
                env=_env_oc("ses-primary"), now=1060.0,
            )
            (_deliver_host if eng == "antigravity" else _deliver_oc)(store, int(msg["id"]), now=1061.0)
            assert Room(store).session_owes_work(sid)["data"]["owes_work"] is True

        dl_exp = Room(store).deadline("ses-w-exp")["data"]["deadline_id"]
        dl_rc = Room(store).deadline("ses-w-rc")["data"]["deadline_id"]
        dl_crash = Room(store).deadline("agy-w-crash")["data"]["deadline_id"]

        # 1. Explicit oc_seat.stop_session retires deadline_id despite owes_work == True.
        monkeypatch.setattr(oc_seat.oc_client, "oc_interrupt", lambda _sid: (200, {"ok": True}))
        stop_res = oc_seat.stop_session(
            "ses-w-exp",
            store=store,
            room=Room.over(store),
            env=_env_oc("ses-primary"),
        )
        assert stop_res["status"] == "stopped" and stop_res["changed"] is True
        assert Room(store).message(dl_exp)["data"]["state"] == "returned"
        assert Room(store).message(dl_exp)["data"]["returned_why"] == "retired"

        # 2. Rule C via job:oc-lifecycle keeps single-shot deadline_id waiting while owes_work == True.
        _patch_attested_unit_f5(tmp_path, monkeypatch, "oc-lifecycle")
        rc_res = oc_seat.stop_session(
            "ses-w-rc",
            store=store,
            room=Room.over(store),
            env={},
            attested_actor=True,
        )
        assert rc_res["status"] == "stopped" and rc_res["changed"] is True
        assert Room(store).message(dl_rc)["data"]["state"] == "waiting"

        # Subsequent explicit oc_seat.stop_session on already-stopped ses-w-rc retires waiting deadline_id.
        rc_exp = oc_seat.stop_session(
            "ses-w-rc",
            store=store,
            room=Room.over(store),
            env=_env_oc("ses-primary"),
        )
        assert rc_exp["status"] == "already_stopped" and rc_exp["changed"] is False
        assert Room(store).message(dl_rc)["data"]["state"] == "returned"
        assert Room(store).message(dl_rc)["data"]["returned_why"] == "retired"

        # 3. Crash (cause='gone') on native session leaves deadline_id waiting and preserves report-coverage recurrence.
        with store.write("state") as tx:
            state_sessions.mark_stopped(tx, session="agy-w-crash", cause="gone", actor="job:oc-lifecycle", now=1125.0)
        assert Room(store).message(dl_crash)["data"]["state"] == "waiting"
        _deliver_oc(store, dl_crash, now=2005.0)
        state_sessions.stop(
            store, caller="ses-primary", covers=dl_crash, kind="waiting", env=_env_oc("ses-primary"), now=2010.0
        )
        assert Room(store).deadline("agy-w-crash")["data"]["deadline_n"] == 2
    finally:
        store.close()
