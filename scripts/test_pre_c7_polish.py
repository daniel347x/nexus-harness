"""Targeted regression tests for pre-C7 polish Gaps 1, 4, and 6 ([ap:ELR8EW])."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tomllib
from typing import Any

import pytest

import oc_client
import oc_seat
from engine import identity
from engine.alloc import schema as alloc_schema
from engine.login import schema as login_schema
from engine.msg.worker import compose_delivered_text, pass_one
from engine.neon_gate import schema as neon_gate_schema
from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.room import Room
from engine.seats.forks import ForkReports, ensure as ensure_forks
from engine.state import (
    messages as state_messages,
    resume_write_modules,
    schema as state_schema,
    seat_write_modules,
    sessions as state_sessions,
    start_write_modules,
)
from engine.store import Store
from engine.supervision import Deadlines, ensure as ensure_supervision

_REPO_ROOT = Path(__file__).resolve().parent.parent
_WITNESS = {"pid": 4242, "pid_start": 99001, "boot_id": "boot-polish-1"}
_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "antigravity/gemini-4-neon": {"family": "gemini"},
        "openai/gpt-6-sol": {"family": "openai"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
}


def _open_store(tmp_path: Path, *, with_forks: bool = True) -> tuple[Store, Room]:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    purge_schema.ensure(store)
    operations_schema.ensure(store)
    neon_gate_schema.ensure(store)
    login_schema.ensure(store)
    refusals_schema.ensure(store)
    ensure_supervision(store)
    if with_forks:
        ensure_forks(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT OR IGNORE INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', 1.0, 'cc-prim-1', 1)"
        )
    return store, Room(store)


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "manager",
    program: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    seat_input: int | None = None,
    model: str | None = None,
    requested_model: str | None = None,
    effort: str | None = "high",
    cwd: str | None = "/tmp/cwd",
    binding: str = "bind-secret",
    context_tokens: int | None = 20000,
    context_window: int | None = 100000,
    drained_generation: int | None = None,
) -> None:
    if engine == "opencode":
        eff_model = None
        eff_req = requested_model or "openai/gpt-6-sol"
        gen = None
        pid = None
        pid_start = None
        boot_id = None
        binding_sha = None
        run_dir = None
        eff_cwd = None
        eff_effort = None
        ctx_toks = None
        ctx_win = None
        ctx_at = None
    else:
        eff_model = model or ("anthropic/claude-opus-5-5" if engine == "claude" else "antigravity/gemini-4-neon")
        eff_req = requested_model or eff_model
        gen = 1
        pid = 5001
        pid_start = 7001
        boot_id = "boot-polish-1"
        binding_sha = hashlib.sha256(binding.encode("utf-8")).hexdigest()
        run_dir = "/tmp/run-polish"
        eff_cwd = cwd
        eff_effort = effort
        ctx_toks = context_tokens
        ctx_win = context_window
        ctx_at = 100.0 if ctx_toks is not None else None

    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
            seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, close_requested_at, close_requested_by,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source,
            cwd, effort
        ) VALUES (
            ?, ?, ?, NULL, NULL, ?,
            ?, ?, NULL, NULL,
            ?, ?, ?, ?, ?, NULL, NULL,
            ?, ?, ?, ?,
            0, NULL, NULL,
            ?, ?, ?,
            100.0, NULL, NULL, NULL,
            NULL, ?, NULL, ?, NULL,
            ?, 0, NULL, '[]', NULL,
            ?, ?
        )""",
        (
            sid,
            engine,
            program,
            role,
            eff_model,
            eff_req,
            gen,
            pid,
            pid_start,
            boot_id,
            binding_sha,
            seat,
            seat_number,
            holds_seat,
            seat_input,
            ctx_toks,
            ctx_win,
            ctx_at,
            "program" if program is not None else "freestanding",
            run_dir,
            drained_generation,
            eff_cwd,
            eff_effort,
        ),
    )


class _FakeHost:
    def __init__(self, store: Store, *, cwd: Path) -> None:
        self.store = store
        self.cwd = cwd
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._n = 0

    def call(self, op: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((op, kwargs))
        self._n += 1
        engine = "antigravity" if op == "antigravity" else "claude"
        prefix = "agy-" if engine == "antigravity" else "cc-"
        sid = f"{prefix}11111111-1111-4111-8111-{self._n:012d}"
        role = kwargs.get("role", "manager_fork")
        parent = kwargs.get("parent") or kwargs.get("source_execution_id")
        model = kwargs.get("model") or (
            "antigravity/gemini-4-neon" if engine == "antigravity" else "anthropic/claude-opus-5-5"
        )
        effort = kwargs.get("effort") or "high"
        with self.store.write("state") as tx:
            _seed_session(
                tx,
                sid,
                engine=engine,
                role=role,
                model=model,
                requested_model=model,
                effort=effort,
                cwd=str(self.cwd),
            )
            tx.execute("UPDATE sessions SET parent = ? WHERE id = ?", (parent, sid))
        return {"execution_id": sid, "generation": 1}


# ------------------------------------------------------------------ Gap 1a: Fork auto-wake targets role:primary


def test_gap1_manager_fork_auto_wake_targets_role_primary_across_all_engines_and_survives_handover(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(json.dumps({"fork_context_limit": 0.65, "max_live_manager_forks": 10}), encoding="utf-8")

    store, room = _open_store(tmp_path)
    try:
        host = _FakeHost(store, cwd=cwd)
        with store.write("state") as tx:
            _seed_session(
                tx,
                "cc-00000000-0000-4000-8000-000000000430",
                engine="claude",
                role="manager",
                seat="role:primary",
                seat_number=430,
                holds_seat=1,
                cwd=str(cwd),
            )
            _seed_session(
                tx,
                "agy-00000000-0000-4000-8000-000000000431",
                engine="antigravity",
                role="manager",
                seat="role:primary",
                seat_number=431,
                holds_seat=0,
                cwd=str(cwd),
            )
            _seed_session(
                tx,
                "ses_oc_prim_432",
                engine="opencode",
                role="manager",
                seat="role:primary",
                seat_number=432,
                holds_seat=0,
            )
            _seed_session(
                tx,
                "cc-00000000-0000-4000-8000-000000000501",
                engine="claude",
                role="manager_sub",
                seat=None,
                cwd=str(cwd),
            )
            _seed_session(
                tx,
                "ses_oc_sub_501",
                engine="opencode",
                role="manager_sub",
                seat=None,
            )

        # 1. Claude primary -> manager_fork: ring targets role:primary.
        cc_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-00000000-0000-4000-8000-000000000430",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "bind-secret",
        }
        res_cc = oc_seat.start_manager_fork(
            title="claude primary fork",
            no_wait=True,
            environ=cc_env,
            store=store,
            room=room,
            host=host,
            config_path=cfg,
            catalog=_CATALOG,
        )
        cc_ring = room.message(res_cc["ring_id"])["data"]
        assert cc_ring["kind"] == "ring"
        assert cc_ring["to"] == "role:primary"
        assert cc_ring["key"] == f"ring:role:primary:{res_cc['message_id']}"
        assert cc_ring["wake"] == f"covered:{res_cc['message_id']}"

        # 1b. Superseded primary (seat='role:primary', holds_seat=0) routes its fork ring back to caller_id, never hijacking role:primary.
        agy_env = {
            "AGY_CONTEXT_EXECUTION_ID": "agy-00000000-0000-4000-8000-000000000431",
            "AGY_CONTEXT_GENERATION": "1",
            "AGY_CONTEXT_BINDING": "bind-secret",
        }
        res_agy_sup = oc_seat.start_manager_fork(
            title="superseded neon primary fork",
            no_wait=True,
            environ=agy_env,
            store=store,
            room=room,
            host=host,
            config_path=cfg,
            catalog=_CATALOG,
        )
        agy_sup_ring = room.message(res_agy_sup["ring_id"])["data"]
        assert agy_sup_ring["to"] == "agy-00000000-0000-4000-8000-000000000431"
        assert agy_sup_ring["key"] == f"ring:agy-00000000-0000-4000-8000-000000000431:{res_agy_sup['message_id']}"
        assert res_agy_sup["ring_to"] == "agy-00000000-0000-4000-8000-000000000431"

        # 2. Active Neon primary (holds_seat=1) -> manager_fork: ring targets role:primary.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'cc-00000000-0000-4000-8000-000000000430'")
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'agy-00000000-0000-4000-8000-000000000431'")
        res_agy = oc_seat.start_manager_fork(
            title="neon primary fork",
            no_wait=True,
            environ=agy_env,
            store=store,
            room=room,
            host=host,
            config_path=cfg,
            catalog=_CATALOG,
        )
        agy_ring = room.message(res_agy["ring_id"])["data"]
        assert agy_ring["kind"] == "ring"
        assert agy_ring["to"] == "role:primary"
        assert agy_ring["key"] == f"ring:role:primary:{res_agy['message_id']}"
        assert agy_ring["wake"] == f"covered:{res_agy['message_id']}"
        assert res_agy["ring_to"] == "role:primary"

        # 3. Active OpenCode primary (holds_seat=1) -> manager_fork: ring targets role:primary.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'agy-00000000-0000-4000-8000-000000000431'")
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'ses_oc_prim_432'")
        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda _sid, n=20, type=None: [
                {"id": "msg_now", "time": {}},
                {
                    "id": "msg_prev",
                    "time": {"completed": 1000},
                    "model": {"providerID": "openai", "id": "gpt-6-sol"},
                    "tokens": {"input": 10000, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                },
            ],
        )
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "openai", "id": "gpt-6-sol", "limit": {"context": 200000, "input": 100000}}],
        )
        monkeypatch.setattr(oc_client, "oc_session", lambda sid: {
            "id": sid, "location": {"directory": "/native/manager-fork-context"},
        })
        oc_counter = {"n": 0}

        def _fake_oc_fork(_sid: str, before: str | None = None) -> dict[str, str]:
            oc_counter["n"] += 1
            return {"id": f"ses_oc_fork_{oc_counter['n']}"}

        monkeypatch.setattr(oc_client, "oc_fork", _fake_oc_fork)
        res_oc = oc_seat.start_manager_fork(
            title="opencode primary fork",
            before="msg_now",
            no_wait=True,
            environ={"OPENCODE_SESSION_ID": "ses_oc_prim_432"},
            store=store,
            room=room,
            config_path=cfg,
            catalog=_CATALOG,
        )
        oc_ring = room.message(res_oc["ring_id"])["data"]
        assert oc_ring["kind"] == "ring"
        assert oc_ring["to"] == "role:primary"
        assert oc_ring["key"] == f"ring:role:primary:{res_oc['message_id']}"
        assert oc_ring["wake"] == f"covered:{res_oc['message_id']}"
        assert res_oc["ring_to"] == "role:primary"

        # Restore primary #430 for step 5's hand-over test.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_oc_prim_432'")
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'cc-00000000-0000-4000-8000-000000000430'")

        # 4. Non-primary manager_sub keeps routing its ring to caller_id (never role:primary).
        res_sub_cc = oc_seat.start_manager_fork(
            title="claude sub fork",
            no_wait=True,
            environ={
                "CC_CONTEXT_EXECUTION_ID": "cc-00000000-0000-4000-8000-000000000501",
                "CC_CONTEXT_GENERATION": "1",
                "CC_CONTEXT_BINDING": "bind-secret",
            },
            store=store,
            room=room,
            host=host,
            config_path=cfg,
            catalog=_CATALOG,
        )
        assert room.message(res_sub_cc["ring_id"])["data"]["to"] == "cc-00000000-0000-4000-8000-000000000501"

        res_sub_oc = oc_seat.start_manager_fork(
            title="opencode sub fork",
            before="msg_now",
            no_wait=True,
            environ={"OPENCODE_SESSION_ID": "ses_oc_sub_501"},
            store=store,
            room=room,
            config_path=cfg,
            catalog=_CATALOG,
        )
        assert room.message(res_sub_oc["ring_id"])["data"]["to"] == "ses_oc_sub_501"

        # 5. Hand-over proof: primary #430 hands role:primary to primary #431 while fork runs;
        # when fork covers M1 and records seats_fork_reports, wake delivers to #431 WITH receipt_ap & human_page_ap!
        prim_1 = "cc-00000000-0000-4000-8000-000000000430"
        prim_2 = "agy-00000000-0000-4000-8000-000000000431"
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = ?", (prim_1,))
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = ?", (prim_2,))
            # Pass prim_2's first input so the first-input gate is satisfied.
            m_seat, _ = state_messages.insert_message(
                tx,
                key=f"seat-first:{prim_2}",
                kind="steer",
                sender="engine",
                to=prim_2,
                body="boot",
                delivery="steer",
                wake="now",
                now=105.0,
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to=?, passed_at=105.0, passed_seq=1, replied_at=106.0 WHERE id=?",
                (prim_2, int(m_seat["id"])),
            )
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = ?", (int(m_seat["id"]), prim_2))
            # Mark fork M1 passed and covered by the fork session.
            tx.execute(
                "UPDATE messages SET state='passed', passed_to=?, passed_at=110.0, passed_seq=1 WHERE id=?",
                (res_cc["session"], res_cc["message_id"]),
            )
            tx.execute(
                "UPDATE sessions SET covered_seq = 1, stop_kind = 'done' WHERE id = ?",
                (res_cc["session"],),
            )

        ForkReports(store).record(
            res_cc["session"],
            manager_session_num=430,
            manager_session_id=prim_1,
            fork_kind="quick_fork",
            route_kind="done",
            route_summary="finished check",
            receipt_ap="[ap:RCPT01]",
            human_page_ap="[ap:HUMN01]",
            reported_at=120.0,
        )

        delivered: list[tuple[str, dict[str, Any]]] = []
        res_pass = pass_one(
            store,
            res_cc["ring_id"],
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, payload: delivered.append((eng, dict(payload))) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            catalog=_CATALOG,
            clock=lambda: 130.0,
        )
        assert res_pass["outcome"] == "passed"
        assert len(delivered) == 1
        eng, payload = delivered[0]
        assert eng == "antigravity"
        assert payload["execution_id"] == prim_2
        assert f"session {res_cc['session']} finished M-{res_cc['message_id']}" in payload["text"]
        assert "(rang_on: covered:done)" in payload["text"]
        assert "receipt_ap: [ap:RCPT01]" in payload["text"]
        assert "human_page_ap: [ap:HUMN01]" in payload["text"]
    finally:
        store.close()


# ------------------------------------------------------------------ Gap 1b: compose_delivered_text + seats_fork_reports


def test_gap1_compose_delivered_text_fork_report_variations_and_honest_omission(tmp_path: Path) -> None:
    store, _room = _open_store(tmp_path)
    try:
        prim_sid = "ses_prim_000001"
        fork_both = "cc-22222222-2222-4222-8222-222222222201"
        fork_rcpt = "cc-22222222-2222-4222-8222-222222222202"
        fork_none = "cc-22222222-2222-4222-8222-222222222203"
        worker_sid = "cc-22222222-2222-4222-8222-222222222204"
        with store.write("state") as tx:
            _seed_session(tx, prim_sid, engine="opencode", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, fork_both, engine="claude", role="manager_fork")
            _seed_session(tx, fork_rcpt, engine="claude", role="manager_fork")
            _seed_session(tx, fork_none, engine="claude", role="manager_fork")
            _seed_session(tx, worker_sid, engine="claude", role="worker")

            m_prim, _ = state_messages.insert_message(
                tx, key="m:prim:0", kind="steer", sender="engine", to=prim_sid, body="boot", delivery="steer", wake="now", now=90.0
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to=?, passed_at=91.0, passed_seq=1 WHERE id=?",
                (prim_sid, int(m_prim["id"])),
            )
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = ?", (int(m_prim["id"]), prim_sid))

            ring_ids: dict[str, int] = {}
            for tag, sid in (
                ("both", fork_both),
                ("rcpt", fork_rcpt),
                ("none", fork_none),
                ("worker", worker_sid),
            ):
                m1, _ = state_messages.insert_message(
                    tx, key=f"m1:{tag}", kind="steer", sender=prim_sid, to=sid, body="go", delivery="steer", wake="now", now=100.0
                )
                tx.execute(
                    "UPDATE messages SET state='passed', passed_to=?, passed_at=101.0, passed_seq=1 WHERE id=?",
                    (sid, int(m1["id"])),
                )
                tx.execute("UPDATE sessions SET covered_seq = 1, stop_kind = 'done' WHERE id = ?", (sid,))
                r, _ = state_messages.insert_message(
                    tx,
                    key=f"ring:{tag}",
                    kind="ring",
                    sender=prim_sid,
                    to="role:primary",
                    body=f"session {sid} finished M-{m1['id']}",
                    delivery="steer",
                    wake=f"covered:{m1['id']}",
                    now=102.0,
                )
                ring_ids[tag] = int(r["id"])

        fr = ForkReports(store)
        fr.record(
            fork_both,
            manager_session_num=430,
            manager_session_id=prim_sid,
            fork_kind="quick_fork",
            route_kind="done",
            receipt_ap="[ap:BOTH01]",
            human_page_ap="[ap:HUMB01]",
            reported_at=110.0,
        )
        fr.record(
            fork_rcpt,
            manager_session_num=430,
            manager_session_id=prim_sid,
            fork_kind="quick_fork",
            route_kind="done",
            receipt_ap="[ap:ONLY01]",
            human_page_ap=None,
            reported_at=111.0,
        )

        # Direct compose_delivered_text with tx= reads single-store seats_fork_reports cleanly.
        with store.write("state") as tx:
            r_both = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (ring_ids["both"],)).fetchone())
            r_rcpt = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (ring_ids["rcpt"],)).fetchone())
            r_none = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (ring_ids["none"],)).fetchone())
            r_work = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (ring_ids["worker"],)).fetchone())

            txt_both = compose_delivered_text(r_both, r_both, rang_on="covered:done", tx=tx)
            assert "receipt_ap: [ap:BOTH01] · human_page_ap: [ap:HUMB01]" in txt_both

            txt_rcpt = compose_delivered_text(r_rcpt, r_rcpt, rang_on="covered:done", tx=tx)
            assert "receipt_ap: [ap:ONLY01]" in txt_rcpt
            assert "human_page_ap:" not in txt_rcpt

            txt_none = compose_delivered_text(r_none, r_none, rang_on="covered:done", tx=tx)
            assert "receipt_ap:" not in txt_none and "human_page_ap:" not in txt_none

            txt_work = compose_delivered_text(r_work, r_work, rang_on="covered:done", tx=tx)
            assert "receipt_ap:" not in txt_work and "human_page_ap:" not in txt_work

        # pass_one end-to-end across all four rings (in FIFO order on role:primary).
        seen: list[str] = []
        for tag in ("both", "rcpt", "none", "worker"):
            res = pass_one(
                store,
                ring_ids[tag],
                halt_lock_path=tmp_path / "no-halt.lock",
                opencode_prompt=lambda _sid, text, **_kw: seen.append(text) or (200, {"ok": True}),
                capture_self_witness=lambda _: dict(_WITNESS),
                catalog=_CATALOG,
                clock=lambda: 120.0,
            )
            assert res["outcome"] == "passed", f"{tag}: {res}"

        assert "receipt_ap: [ap:BOTH01] · human_page_ap: [ap:HUMB01]" in seen[0]
        assert "receipt_ap: [ap:ONLY01]" in seen[1] and "human_page_ap:" not in seen[1]
        assert "receipt_ap:" not in seen[2] and "human_page_ap:" not in seen[2]
        assert "receipt_ap:" not in seen[3] and "human_page_ap:" not in seen[3]
    finally:
        store.close()


def test_gap1_worker_omits_honestly_when_seats_fork_reports_table_absent(tmp_path: Path) -> None:
    store, _room = _open_store(tmp_path, with_forks=False)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses-prim-min", engine="opencode", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "cc-fork-min", engine="claude", role="manager_fork")
            m_boot, _ = state_messages.insert_message(
                tx, key="m:boot", kind="steer", sender="engine", to="ses-prim-min", body="boot", delivery="steer", wake="now", now=90.0
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses-prim-min', passed_at=91.0, passed_seq=1 WHERE id=?",
                (int(m_boot["id"]),),
            )
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'ses-prim-min'", (int(m_boot["id"]),))
            m1, _ = state_messages.insert_message(
                tx, key="m1:min", kind="steer", sender="ses-prim-min", to="cc-fork-min", body="go", delivery="steer", wake="now", now=100.0
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='cc-fork-min', passed_at=101.0, passed_seq=1 WHERE id=?",
                (int(m1["id"]),),
            )
            tx.execute("UPDATE sessions SET covered_seq = 1, stop_kind = 'done' WHERE id = 'cc-fork-min'")
            ring, _ = state_messages.insert_message(
                tx,
                key="ring:min",
                kind="ring",
                sender="ses-prim-min",
                to="role:primary",
                body=f"session cc-fork-min finished M-{m1['id']}",
                delivery="steer",
                wake=f"covered:{m1['id']}",
                now=102.0,
            )

        texts: list[str] = []
        res = pass_one(
            store,
            int(ring["id"]),
            halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=lambda _sid, text, **_kw: texts.append(text) or (200, {"ok": True}),
            capture_self_witness=lambda _: dict(_WITNESS),
            catalog=_CATALOG,
            clock=lambda: 120.0,
        )
        assert res["outcome"] == "passed"
        assert len(texts) == 1
        assert "receipt_ap:" not in texts[0]
    finally:
        store.close()


# ------------------------------------------------------------------ Gap 4: role:primary deadline exemption


def test_gap4_role_primary_exempt_across_birth_seat_claim_stop_and_resume_while_non_primary_keep_deadlines(
    tmp_path: Path,
) -> None:
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    store, room = _open_store(tmp_path)
    try:
        exts = identity.load_extension_fillers()
        b_hash = hashlib.sha256(b"bind-prim").hexdigest()

        # 1. X1 birth: role:primary on Neon & OpenCode get ZERO deadline; worker & manager_sub & desk KEEP theirs.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row={
                    "id": "agy-prim-birth",
                    "engine": "antigravity",
                    "role": "manager",
                    "seat": "role:primary",
                    "program": None,
                    "program_kind": "freestanding",
                    "close_on_done": 0,
                    "started_at": 1000.0,
                    "requested_model": "antigravity/gemini-4-neon",
                    "excluded_families": [],
                    "generation": 1,
                    "boot_id": "boot-polish-1",
                    "binding_sha256": b_hash,
                    "run_dir": "/tmp/run-p",
                    "cwd": str(work_dir),
                    "effort": "high",
                },
                now=1000.0,
            )
            state_sessions.start(
                tx,
                core_row={
                    "id": "ses-oc-prim-birth",
                    "engine": "opencode",
                    "role": "manager",
                    "seat": "role:primary",
                    "program": None,
                    "program_kind": "freestanding",
                    "close_on_done": 0,
                    "started_at": 1000.0,
                    "requested_model": "openai/gpt-6-sol",
                    "excluded_families": [],
                },
                now=1000.0,
            )
            state_sessions.start(
                tx,
                core_row={
                    "id": "agy-worker-birth",
                    "engine": "antigravity",
                    "role": "worker",
                    "seat": None,
                    "program": None,
                    "program_kind": "freestanding",
                    "close_on_done": 0,
                    "started_at": 1000.0,
                    "requested_model": "antigravity/gemini-4-neon",
                    "excluded_families": [],
                    "generation": 1,
                    "boot_id": "boot-polish-1",
                    "binding_sha256": b_hash,
                    "run_dir": "/tmp/run-w",
                    "cwd": str(work_dir),
                    "effort": "high",
                },
                now=1000.0,
            )
            state_sessions.start(
                tx,
                core_row={
                    "id": "agy-sub-birth",
                    "engine": "antigravity",
                    "role": "manager_sub",
                    "seat": None,
                    "program": None,
                    "program_kind": "freestanding",
                    "close_on_done": 0,
                    "started_at": 1000.0,
                    "requested_model": "antigravity/gemini-4-neon",
                    "excluded_families": [],
                    "generation": 1,
                    "boot_id": "boot-polish-1",
                    "binding_sha256": b_hash,
                    "run_dir": "/tmp/run-s",
                    "cwd": str(work_dir),
                    "effort": "high",
                },
                now=1000.0,
            )

        for prim_sid in ("agy-prim-birth", "ses-oc-prim-birth"):
            dl = room.deadline(prim_sid)["data"]
            assert dl["deadline_n"] == 0 and dl["deadline_id"] is None and dl["message"] is None

        assert room.deadline("agy-worker-birth")["data"]["deadline_n"] == 1
        assert room.deadline("agy-sub-birth")["data"]["deadline_n"] == 1

        # 2. X2 seating onto role:primary still creates ZERO deadline.
        with store.write(seat_write_modules()) as tx:
            seat_res = state_sessions.seat(
                tx,
                seat="role:primary",
                session="agy-prim-birth",
                expect_holder=None,
                number=431,
                first_input={
                    "key": "first:agy-prim-birth",
                    "kind": "steer",
                    "sender": "engine",
                    "body": "Greetings",
                    "delivery": "steer",
                },
                now=1010.0,
            )
            tx.execute("UPDATE sessions SET pid = 5001, pid_start = 7001 WHERE id = 'agy-prim-birth'")
        assert room.deadline("agy-prim-birth")["data"]["deadline_n"] == 0

        # 3. X3 message claim to role:primary creates ZERO deadline.
        r_claim = pass_one(
            store,
            int(seat_res["seat_input"]),
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda *_a: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=exts,
            catalog=_CATALOG,
            clock=lambda: 1020.0,
        )
        assert r_claim["outcome"] == "passed"
        assert room.deadline("agy-prim-birth")["data"]["deadline_n"] == 0

        # 4. X5 stop(waiting) on role:primary creates ZERO deadline.
        state_sessions.stop(
            store,
            caller="agy-prim-birth",
            covers=int(seat_res["seat_input"]),
            kind="waiting",
            env={"AGY_CONTEXT_EXECUTION_ID": "agy-prim-birth", "AGY_CONTEXT_GENERATION": "1", "AGY_CONTEXT_BINDING": "bind-prim"},
            now=1030.0,
        )
        assert room.deadline("agy-prim-birth")["data"]["deadline_n"] == 0

        # 5. X1 resume on role:primary while owing work creates ZERO deadline.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET model = 'antigravity/gemini-4-neon', drained_generation = 1 WHERE id = 'agy-prim-birth'"
            )
            m_owed, _ = state_messages.insert_message(
                tx,
                key="owed:agy-prim-birth",
                kind="steer",
                sender="engine",
                to="agy-prim-birth",
                body="follow up",
                delivery="steer",
                wake="now",
                now=1040.0,
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='agy-prim-birth', passed_at=1041.0, passed_seq=2, generation=1 WHERE id=?",
                (int(m_owed["id"]),),
            )
        with store.write(resume_write_modules()) as tx:
            state_sessions.next_generation(
                tx,
                session="agy-prim-birth",
                expected_generation=1,
                boot_id="boot-polish-1",
                binding_sha256=hashlib.sha256(b"bind-prim-g2").hexdigest(),
                attested_peer=None,
                now=1050.0,
            )
        assert room.deadline("agy-prim-birth")["data"]["deadline_n"] == 0
        # Zero deadline rings to role:inbox exist for agy-prim-birth!
        dl_rings = store.read("SELECT * FROM messages WHERE key LIKE 'deadline:agy-prim-birth:%'")
        assert dl_rings == []

        # 6. Explicit manual oc.sh checkin on role:primary still works and clean done returns it.
        with store.write(("state", "supervision")) as tx:
            chk = Deadlines.checkin(
                tx,
                caller="agy-prim-birth",
                env={"AGY_CONTEXT_EXECUTION_ID": "agy-prim-birth", "AGY_CONTEXT_GENERATION": "2", "AGY_CONTEXT_BINDING": "bind-prim-g2"},
                now=1060.0,
            )
            assert chk["deadline_n"] == 1
        state_sessions.stop(
            store,
            caller="agy-prim-birth",
            covers=int(m_owed["id"]),
            kind="done",
            env={"AGY_CONTEXT_EXECUTION_ID": "agy-prim-birth", "AGY_CONTEXT_GENERATION": "2", "AGY_CONTEXT_BINDING": "bind-prim-g2"},
            now=1070.0,
        )
        dl_after_done = room.deadline("agy-prim-birth")["data"]
        assert dl_after_done["message"]["state"] == "returned"
        assert dl_after_done["message"]["returned_why"] == "covered"
    finally:
        store.close()


def test_gap4_standing_roles_toml_primary_prompt_omits_checkin_while_other_seats_untouched() -> None:
    raw = tomllib.loads((_REPO_ROOT / "config" / "standing_roles.toml").read_text(encoding="utf-8"))
    roles = raw["role"]
    assert set(roles.keys()) == {"primary", "inbox", "desk", "allocator"}

    primary_instr = roles["primary"]["instructions"]
    assert "oc.sh checkin" not in primary_instr
    assert "renew your deadline" not in primary_instr
    assert "adee3c89" in primary_instr
    assert "job:oc-standing-recover" in primary_instr

    # Other standing seats keep their exact check-in instructions untouched.
    for other in ("inbox", "desk", "allocator"):
        assert "oc.sh checkin" in roles[other]["instructions"]
