"""Unit 4 checkpoint 4a tests for Mail.send (U4-P1) and oc_steer.py (U4-P7)."""
from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_steer
from engine import identity
from engine.msg.store import Mail
from engine.msg.vocab import (
    InvalidEnvelope,
    InvalidRecipient,
    SENDABLE_KINDS,
    parse_delivery,
    parse_message_id,
    parse_recipient,
    parse_wake,
)
from engine.room import Room
from engine.state import StateRefused
from engine.state import messages as state_messages
from engine.state import schema as state_schema
from engine.store import Store


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "u4_4a_steer.sqlite3")
    state_schema.ensure(store)
    return store


def _seed_program(store: Store, prog_id: str, *, lifecycle: str = "open") -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle)
               VALUES (?, 'full', 'Test Program', 1000.0, 'ses_seed', '[]', ?)""",
            (prog_id, lifecycle),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    socket: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    generation: int | None = None,
    binding_secret: str | None = None,
    close_requested_at: float | None = None,
) -> dict[str, str]:
    gen = generation
    bhash = None
    boot_id = None
    run_dir = None
    if engine in ("claude", "antigravity"):
        gen = 1 if gen is None else gen
        secret = binding_secret or f"secret-{sid}"
        bhash = _sha256(secret)
        boot_id = "boot-test-1"
        run_dir = "/tmp/run-test"
    else:
        secret = None

    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                generation, boot_id, binding_sha256, run_dir,
                seat, seat_number, holds_seat, covered_seq,
                started_at, close_requested_at, program_kind, close_on_done
            ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1000.0, ?, ?, 0)""",
            (
                sid,
                engine,
                program,
                socket,
                role,
                gen,
                boot_id,
                bhash,
                run_dir,
                seat,
                seat_number,
                holds_seat,
                close_requested_at,
                "program" if program else "freestanding",
            ),
        )

    if engine == "claude":
        return {
            "CC_CONTEXT_EXECUTION_ID": sid,
            "CC_CONTEXT_GENERATION": str(gen),
            "CC_CONTEXT_BINDING": secret or "",
        }
    if engine == "antigravity":
        return {
            "AGY_CONTEXT_EXECUTION_ID": sid,
            "AGY_CONTEXT_GENERATION": str(gen),
            "AGY_CONTEXT_BINDING": secret or "",
        }
    return {"OPENCODE_SESSION_ID": sid}


def _patch_attested_unit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    unit: str,
    acts: list[str],
    actor_kind: str = "job",
    ns_target: str = identity.INIT_CGROUP_NS,
    cgroup_text: str | None = None,
) -> None:
    cfg = tmp_path / "field_ownership.toml"
    bare = unit.removesuffix(".service")
    acts_toml = ", ".join(json.dumps(a) for a in acts)
    cfg.write_text(
        "extension_fillers = []\n"
        "message_key_families = []\n\n"
        "[[non_session_actors]]\n"
        f'id = "{actor_kind}:{bare}"\n'
        f'kind = "{actor_kind}"\n'
        f'unit = "{unit}"\n'
        f"acts = [{acts_toml}]\n",
        encoding="utf-8",
    )
    cg_file = tmp_path / "cgroup"
    cg_file.write_text(
        f"0::/system.slice/{unit}\n" if cgroup_text is None else cgroup_text,
        encoding="utf-8",
    )
    ns_link = tmp_path / "ns_cgroup"
    if ns_link.exists() or ns_link.is_symlink():
        ns_link.unlink()
    ns_link.symlink_to(ns_target)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg_file)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)


def _write_text(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_mail_send_i3_session_and_attested_job_and_system_senders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        mail = Mail(store, clock=lambda: 1234.5)
        assert "sender" not in inspect.signature(Mail.send).parameters
        with pytest.raises(TypeError):
            mail.send(kind="steer", body="x", key="k", to="role:inbox", sender="spoofed")  # type: ignore[call-arg]

        oc_env = _seed_session(store, "ses_caller_1", engine="opencode")
        cc_env = _seed_session(store, "cc-caller-1", engine="claude")
        agy_env = _seed_session(store, "agy-caller-1", engine="antigravity")
        _seed_session(store, "ses_closed_1", engine="opencode", close_requested_at=1100.0)

        # Valid session callers on all three engines
        row_oc, created = mail.send(kind="steer", body="hello", key="k-oc", to="role:inbox", env=oc_env)
        assert created is True
        assert row_oc["sender"] == "ses_caller_1"
        assert row_oc["delivery"] == "steer"

        row_cc, created = mail.send(kind="steer", body="hi cc", key="k-cc", to="role:inbox", env=cc_env)
        assert created is True
        assert row_cc["sender"] == "cc-caller-1"

        row_agy, created = mail.send(kind="steer", body="hi agy", key="k-agy", to="role:inbox", env=agy_env)
        assert created is True
        assert row_agy["sender"] == "agy-caller-1"

        # Stale generation and binding mismatch refusals (Claude & Neon)
        with pytest.raises(StateRefused) as err_gen:
            mail.send(
                kind="steer",
                body="bad gen",
                key="k-bad-gen",
                to="role:inbox",
                env={**cc_env, "CC_CONTEXT_GENERATION": "99"},
            )
        assert err_gen.value.code == "stale_generation"

        with pytest.raises(StateRefused) as err_bind:
            mail.send(
                kind="steer",
                body="bad bind",
                key="k-bad-bind",
                to="role:inbox",
                env={**agy_env, "AGY_CONTEXT_BINDING": "wrong-secret"},
            )
        assert err_bind.value.code == "binding_mismatch"

        # Missing / multiple / unrowed / closed caller refusals
        with pytest.raises(StateRefused) as err_none:
            mail.send(kind="steer", body="x", key="k-none", to="role:inbox", env={})
        assert err_none.value.code == "no_identity"

        with pytest.raises(StateRefused) as err_multi:
            mail.send(kind="steer", body="x", key="k-multi", to="role:inbox", env={**oc_env, **cc_env})
        assert err_multi.value.code == "several_identities"

        with pytest.raises(StateRefused) as err_closed:
            mail.send(
                kind="steer",
                body="x",
                key="k-closed",
                to="role:inbox",
                env={"OPENCODE_SESSION_ID": "ses_closed_1"},
            )
        assert err_closed.value.code == "close_requested"

        # Kernel-attested listed unit + act_not_listed + not_attested
        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-tripwire.service", acts=["own_failure", "notice"])
        row_job, created = mail.send(
            kind="notice",
            body="trip alert",
            key="k-job-1",
            to="role:primary",
            attested_actor=True,
            act="notice",
            env={},
        )
        assert created is True
        assert row_job["sender"] == "job:oc-tripwire"
        assert row_job["delivery"] == "steer"

        with pytest.raises(StateRefused) as err_act:
            mail.send(
                kind="notice",
                body="wrong act",
                key="k-job-bad-act",
                to="role:primary",
                attested_actor=True,
                act="warm_prompt",
                env={},
            )
        assert err_act.value.code == "act_not_listed"

        _patch_attested_unit(
            monkeypatch,
            tmp_path,
            unit="oc-tripwire.service",
            acts=["notice"],
            ns_target="cgroup:[9999999999]",
        )
        with pytest.raises(StateRefused) as err_ns:
            mail.send(
                kind="notice",
                body="bad ns",
                key="k-job-bad-ns",
                to="role:primary",
                attested_actor=True,
                act="notice",
                env={},
            )
        assert err_ns.value.code == "not_attested"

        # System senders ('engine', 'claude-host') + invalid system sender
        row_sys, created = mail.send(
            kind="notice",
            body="engine notice",
            key="k-sys-1",
            to="role:primary",
            system_sender="engine",
        )
        assert created is True
        assert row_sys["sender"] == "engine"

        row_host, created = mail.send(
            kind="notice",
            body="host notice",
            key="k-sys-2",
            to="role:inbox",
            system_sender="claude-host",
        )
        assert created is True
        assert row_host["sender"] == "claude-host"

        with pytest.raises(StateRefused) as err_sys:
            mail.send(kind="notice", body="x", key="k-sys-bad", to="role:inbox", system_sender="manager")
        assert err_sys.value.code == "invalid_argument"

        # Caller-supplied tx works without nested write
        with store.write("state") as tx:
            row_tx, created_tx = mail.send(
                kind="steer",
                body="in caller tx",
                key="k-in-tx",
                to="role:inbox",
                env=oc_env,
                tx=tx,
            )
            assert created_tx is True
            assert row_tx["key"] == "k-in-tx"
    finally:
        store.close()


def test_mail_send_closed_kinds_wakes_and_delivery_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        mail = Mail(store)
        caller_env = _seed_session(store, "ses_vocab_1")
        _seed_session(store, "opaque-target-42", engine="opencode")
        _seed_program(store, "[ap:PRG100]")

        # Closed SENDABLE_KINDS: carry & retired kinds refused
        assert SENDABLE_KINDS == frozenset({"steer", "ask", "answer", "ring", "notice"})
        for bad_kind in ("carry", "ruling", "wake", "note", "relay", "batch", "reminder", "offer", ""):
            with pytest.raises(InvalidEnvelope):
                mail.send(kind=bad_kind, body="x", key=f"k-bad-{bad_kind}", to="role:inbox", env=caller_env)

        # parse_recipient accepts §5.4 forms without reading engine from id, refuses legacy forms
        assert parse_recipient("role:primary") == "role:primary"
        assert parse_recipient("role:inbox") == "role:inbox"
        assert parse_recipient("role:desk") == "role:desk"
        assert parse_recipient("role:allocator") == "role:allocator"
        assert parse_recipient("program:[ap:prg100]") == "program:[ap:PRG100]"
        assert parse_recipient("opaque-target-42") == "opaque-target-42"
        for bad_to in (
            "",
            "   ",
            "cc-1 2",
            "manager",
            "MANAGER",
            "socket:[ap:ABC123]",
            "session:ses_vocab_1",
            "role:unknown",
            "program:bad",
            "program:ap:PRG100",
        ):
            with pytest.raises(InvalidRecipient):
                parse_recipient(bad_to)

        # Locked §5.5 wakes only (now / at:T / covered:<pos-int>); gone: and polling wakes refused
        assert parse_wake(None) is None
        assert parse_wake("now") == "now"
        assert parse_wake("at:2026-12-15T05:00:00Z") == "at:2026-12-15T05:00:00Z"
        assert parse_wake("covered:7") == "covered:7"
        for bad_wake in ("idle", "when_idle", "after_turn_of", "with_next", "gone:ses_vocab_1", "at:", "at:  ", "covered:0", "covered:M-1"):
            with pytest.raises(InvalidEnvelope):
                parse_wake(bad_wake)
            with pytest.raises(InvalidEnvelope):
                mail.send(
                    kind="steer",
                    body="x",
                    key=f"k-wake-{bad_wake}",
                    to="role:inbox",
                    wake=bad_wake,
                    env=caller_env,
                )

        # Valid covered: ring and at: wake commit cleanly
        m_target, _ = mail.send(kind="steer", body="work", key="k-target-work", to="opaque-target-42", env=caller_env)
        r_cov, created = mail.send(
            kind="ring",
            body="wait",
            key="k-ring-cov",
            to="role:inbox",
            wake=f"covered:{m_target['id']}",
            env=caller_env,
        )
        assert created is True
        assert r_cov["wake"] == f"covered:{m_target['id']}"
        assert r_cov["delivery"] == "steer"

        r_at, created = mail.send(
            kind="ring",
            body="timer",
            key="k-ring-at",
            to="role:inbox",
            wake="at:2026-12-15T06:00:00Z",
            env=caller_env,
        )
        assert created is True
        assert r_at["wake"] == "at:2026-12-15T06:00:00Z"

        # Delivery defaults: steer -> 'steer', ask -> 'queue', job:oc-base-warm -> 'queue'
        assert parse_delivery(None, kind="steer") == "steer"
        assert parse_delivery(None, kind="ask") == "queue"
        assert parse_delivery(None, kind="steer", sender="job:oc-base-warm") == "queue"
        with pytest.raises(InvalidEnvelope):
            parse_delivery("later", kind="steer")

        ask_row, _ = mail.send(kind="ask", body="q?", key="k-ask-def", to="program:[ap:prg100]", env=caller_env)
        assert ask_row["delivery"] == "queue"
        assert ask_row["to"] == "program:[ap:PRG100]"

        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-base-warm.service", acts=["own_failure", "warm_prompt"])
        warm_row, _ = mail.send(
            kind="steer",
            body="warm",
            key="k-warm-1",
            to="opaque-target-42",
            attested_actor=True,
            act="warm_prompt",
            env={},
        )
        assert warm_row["sender"] == "job:oc-base-warm"
        assert warm_row["delivery"] == "queue"

        with pytest.raises(InvalidEnvelope):
            mail.send(kind="steer", body="x", key="k-bad-del", to="role:inbox", delivery="later", env=caller_env)

        assert parse_message_id(42) == 42
        assert parse_message_id("M-42") == 42
        assert parse_message_id("m-42") == 42
        with pytest.raises(InvalidEnvelope):
            parse_message_id("M-0")
    finally:
        store.close()


def test_mail_send_sealed_program_returns_sealed_and_supersedes_root_only(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        mail = Mail(store)
        caller_env = _seed_session(store, "ses_sup_1")
        _seed_program(store, "[ap:SEAL01]", lifecycle="sealed")
        _seed_program(store, "[ap:OPEN01]", lifecycle="open")

        sealed_row, created = mail.send(
            kind="steer",
            body="after seal",
            key="k-sealed-1",
            to="program:[ap:SEAL01]",
            env=caller_env,
        )
        assert created is True
        assert sealed_row["state"] == "returned"
        assert sealed_row["returned_why"] == "sealed"

        root_row, _ = mail.send(
            kind="steer",
            body="v1",
            key="k-root-1",
            to="program:[ap:OPEN01]",
            env=caller_env,
        )
        # Create a carry of root_row via core messages.carry
        with store.write("state") as tx:
            carry_res = state_messages.carry(tx, root_row["id"], now=1200.0)
            assert carry_res is not None
            carry_row, _ = carry_res

        # Superseding a missing message fails with not_found
        with pytest.raises(StateRefused) as err_missing:
            mail.send(
                kind="steer",
                body="v2",
                key="k-sup-missing",
                to="program:[ap:OPEN01]",
                supersedes=999999,
                env=caller_env,
            )
        assert err_missing.value.code == "not_found"

        # Superseding a carry fails with InvalidEnvelope (root-only §5.7)
        with pytest.raises(InvalidEnvelope):
            mail.send(
                kind="steer",
                body="v2",
                key="k-sup-carry",
                to="program:[ap:OPEN01]",
                supersedes=carry_row["id"],
                env=caller_env,
            )

        # Superseding the root succeeds
        rep_row, created = mail.send(
            kind="steer",
            body="Replaces M-1",
            key="k-sup-root",
            to="program:[ap:OPEN01]",
            supersedes=root_row["id"],
            env=caller_env,
        )
        assert created is True
        assert rep_row["supersedes"] == root_row["id"]
    finally:
        store.close()


def test_mail_send_answer_uses_root_sender_and_refuses_no_reply_address(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        mail = Mail(store)
        asker_env = _seed_session(store, "ses_asker_1")
        answerer_env = _seed_session(store, "ses_answerer_1")

        # 1. Original ask -> answer routes to root.sender with key answer:<root_id> and delivery='steer'
        ask1, _ = mail.send(kind="ask", body="q1", key="k-ask-1", to="ses_answerer_1", env=asker_env)
        ans1, created1 = mail.send(kind="answer", reply_to=ask1["id"], body="a1", env=answerer_env)
        assert created1 is True
        assert ans1["key"] == f"answer:{ask1['id']}"
        assert ans1["to"] == "ses_asker_1"
        assert ans1["reply_to"] == ask1["id"]
        assert ans1["delivery"] == "steer"

        # Idempotent retry returns same row with created=False
        ans1_retry, created_retry = mail.send(kind="answer", reply_to=ask1["id"], body="a1", env=answerer_env)
        assert created_retry is False
        assert ans1_retry["id"] == ans1["id"]

        # 2. Carried ask -> answering carry_id resolves root ask
        ask2, _ = mail.send(kind="ask", body="q2", key="k-ask-2", to="role:inbox", env=asker_env)
        with store.write("state") as tx:
            carried = state_messages.carry(tx, ask2["id"], now=1300.0)
            assert carried is not None
            carry2, _ = carried
        ans2, created2 = mail.send(kind="answer", reply_to=carry2["id"], body="a2", env=answerer_env)
        assert created2 is True
        assert ans2["key"] == f"answer:{ask2['id']}"
        assert ans2["reply_to"] == ask2["id"]
        assert ans2["to"] == "ses_asker_1"
        assert ans2["delivery"] == "steer"

        # 3. Caller-supplied `to` on answer is refused
        with pytest.raises(InvalidEnvelope):
            mail.send(kind="answer", reply_to=ask1["id"], to="role:inbox", body="bad", env=answerer_env)

        # 4. Ask with non-session sender (job:oc-tripwire) refuses no_reply_address
        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-tripwire.service", acts=["notice"])
        job_ask, _ = mail.send(
            kind="ask",
            body="job question",
            key="k-job-ask",
            to="role:primary",
            attested_actor=True,
            act="notice",
            env={},
        )
        with pytest.raises(StateRefused) as err_job:
            mail.send(kind="answer", reply_to=job_ask["id"], body="ans", env=answerer_env)
        assert err_job.value.code == "no_reply_address"

        # 5. Ask with null sender (cutover carried row) refuses no_reply_address
        with store.write("state") as tx:
            cur = tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, wake, delivery, created_at, state, claims
                ) VALUES ('k-null-sender-ask', 'ask', NULL, 'role:inbox', 'old q', 'now', 'queue', 900.0, 'waiting', 0)"""
            )
            null_ask_id = int(cur.lastrowid)
        with pytest.raises(StateRefused) as err_null:
            mail.send(kind="answer", reply_to=null_ask_id, body="ans", env=answerer_env)
        assert err_null.value.code == "no_reply_address"
    finally:
        store.close()


def test_reply_route_is_role_inbox(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_prog_lead")
        f = _write_text(tmp_path, "reply.md", "Program status update.")
        args = oc_steer.build_parser().parse_args(["--manager", "--writes", "--key", "rep-1", "--file", str(f)])
        rc = oc_steer.run(args, store=store, env=caller_env)
        assert rc == 0
        row = Room.over(store).message_by_key("steer:ses_prog_lead:rep-1")["data"]
        assert row["to"] == "role:inbox"
        assert row["kind"] == "steer"
        assert row["delivery"] == "steer"
    finally:
        store.close()


def test_manager_bare_and_current_go_to_role_inbox(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_mgr_route")
        f = _write_text(tmp_path, "m.md", "Ping.")
        for key, cli in (
            ("bare", ["--manager", "--writes", "--key", "bare", "--file", str(f)]),
            ("curr", ["--manager", "current", "--writes", "--key", "curr", "--file", str(f)]),
            ("inbx", ["--manager", "inbox", "--writes", "--key", "inbx", "--file", str(f)]),
        ):
            args = oc_steer.build_parser().parse_args(cli)
            assert oc_steer.run(args, store=store, env=caller_env) == 0
            row = Room.over(store).message_by_key(f"steer:ses_mgr_route:{key}")["data"]
            assert row["to"] == "role:inbox"
    finally:
        store.close()


def test_manager_desk_goes_to_role_desk_without_fallback(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_inbox_holder", seat="role:inbox", seat_number=1, holds_seat=1)
        _seed_session(store, "cc-primary-holder", engine="claude", seat="role:primary", seat_number=420, holds_seat=1)
        # Intentionally NO holder for role:desk
        assert Room.over(store).seat("role:desk")["data"]["status"] == "no_holder"

        f = _write_text(tmp_path, "desk.md", "Batch for Desk.")
        args = oc_steer.build_parser().parse_args(["--manager", "desk", "--writes", "--key", "d1", "--file", str(f)])
        assert oc_steer.run(args, store=store, env=caller_env) == 0
        row = Room.over(store).message_by_key("steer:ses_inbox_holder:d1")["data"]
        assert row["to"] == "role:desk"
        assert row["state"] == "waiting"
    finally:
        store.close()


def test_manager_primary_goes_to_role_primary(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_urgent_1")
        f = _write_text(tmp_path, "urgent.md", "Urgent direct notice.")
        args = oc_steer.build_parser().parse_args(["--manager", "primary", "--writes", "--key", "p1", "--file", str(f)])
        assert oc_steer.run(args, store=store, env=caller_env) == 0
        row = Room.over(store).message_by_key("steer:ses_urgent_1:p1")["data"]
        assert row["to"] == "role:primary"
    finally:
        store.close()


def test_manager_asks_writes_kind_ask(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_asker_steer")
        f = _write_text(tmp_path, "ask.md", "Should we proceed?")
        args = oc_steer.build_parser().parse_args(["--manager", "--asks", "--key", "ask1", "--file", str(f)])
        assert oc_steer.run(args, store=store, env=caller_env) == 0
        row = Room.over(store).message_by_key("steer:ses_asker_steer:ask1")["data"]
        assert row["kind"] == "ask"
        assert row["delivery"] == "queue"
        assert row["to"] == "role:inbox"
    finally:
        store.close()


def test_steer_queue_sets_delivery_on_every_engine(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_q_caller")
        _seed_session(store, "cc-target-q", engine="claude")
        _seed_session(store, "ses_target_q", engine="opencode")
        _seed_session(store, "agy-target-q", engine="antigravity")
        _seed_program(store, "[ap:PRGQ01]")
        f = _write_text(tmp_path, "q.md", "Queued instruction.")

        cases = [
            ("q-cc", ["--sid", "cc-target-q", "--writes", "--queue", "--key", "q-cc", "--file", str(f)], "cc-target-q"),
            ("q-oc", ["--sid", "ses_target_q", "--writes", "--queue", "--key", "q-oc", "--file", str(f)], "ses_target_q"),
            ("q-agy", ["--sid", "agy-target-q", "--writes", "--queue", "--key", "q-agy", "--file", str(f)], "agy-target-q"),
            ("q-seat", ["--manager", "inbox", "--writes", "--queue", "--key", "q-seat", "--file", str(f)], "role:inbox"),
            ("q-prog", ["[ap:PRGQ01]", "--writes", "--queue", "--key", "q-prog", "--file", str(f)], "program:[ap:PRGQ01]"),
        ]
        for key, cli, expected_to in cases:
            args = oc_steer.build_parser().parse_args(cli)
            assert oc_steer.run(args, store=store, env=caller_env) == 0
            row = Room.over(store).message_by_key(f"steer:ses_q_caller:{key}")["data"]
            assert row["to"] == expected_to
            assert row["kind"] == "steer"
            assert row["delivery"] == "queue"
    finally:
        store.close()


def test_unknown_caller_refused(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_closed_caller", close_requested_at=1005.0)
        f = _write_text(tmp_path, "u.md", "Blocked.")
        captures: list[tuple[str, str]] = []

        def fake_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            return "[ap:CAP999]"

        for bad_env in (
            {},
            {"OPENCODE_SESSION_ID": "ses_a", "CC_CONTEXT_EXECUTION_ID": "cc-b"},
            {"OPENCODE_SESSION_ID": "ses_unrowed"},
            {"OPENCODE_SESSION_ID": "ses_closed_caller"},
        ):
            args = oc_steer.build_parser().parse_args(
                ["--manager", "--writes", "--record", "--socket", "[ap:SOCK99]", "--file", str(f)]
            )
            rc = oc_steer.run(args, store=store, env=bad_env, capture=fake_capture)
            assert rc != 0
        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()


def test_key_deduplicates_retries_same_caller(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_retry_1", socket="[ap:SOCK01]")
        f = _write_text(tmp_path, "retry.md", "Idempotent body.")
        captures: list[tuple[str, str]] = []

        def fake_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            return "[ap:REC101]"

        cli = ["--manager", "inbox", "--writes", "--key", "op-1", "--record", "--file", str(f)]
        rc1 = oc_steer.run(oc_steer.build_parser().parse_args(cli), store=store, env=caller_env, capture=fake_capture)
        rc2 = oc_steer.run(oc_steer.build_parser().parse_args(cli), store=store, env=caller_env, capture=fake_capture)
        assert rc1 == 0
        assert rc2 == 0
        assert len(captures) == 1
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1
        row = Room.over(store).message_by_key("steer:ses_retry_1:op-1")["data"]
        assert row["record"] == "[ap:REC101]"
    finally:
        store.close()


def test_distinct_keys_send_distinct_rows(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env1 = _seed_session(store, "ses_c1")
        env2 = _seed_session(store, "ses_c2")
        f = _write_text(tmp_path, "d.md", "Distinct messages.")

        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "--writes", "--key", "k1", "--file", str(f)]),
            store=store,
            env=env1,
        ) == 0
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "--writes", "--key", "k2", "--file", str(f)]),
            store=store,
            env=env1,
        ) == 0
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "--writes", "--key", "k1", "--file", str(f)]),
            store=store,
            env=env2,
        ) == 0

        room = Room.over(store)
        r1 = room.message_by_key("steer:ses_c1:k1")["data"]
        r2 = room.message_by_key("steer:ses_c1:k2")["data"]
        r3 = room.message_by_key("steer:ses_c2:k1")["data"]
        assert len({r1["id"], r2["id"], r3["id"]}) == 3
    finally:
        store.close()


def test_wait_observer_reads_message_state_only_and_exits_2_on_budget(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_obs_1")
        f = _write_text(tmp_path, "obs.md", "Observe me.")
        now = [0.0]

        def fake_clock() -> float:
            return now[0]

        def fake_sleep(dt: float) -> None:
            now[0] += dt

        # Waiting message hits budget -> exit 2
        args_wait = oc_steer.build_parser().parse_args(
            ["--manager", "--writes", "--key", "w1", "--wait", "--max", "0.2", "--file", str(f)]
        )
        rc_wait = oc_steer.run(args_wait, store=store, env=caller_env, clock=fake_clock, sleep=fake_sleep)
        assert rc_wait == 2
        mid = Room.over(store).message_by_key("steer:ses_obs_1:w1")["data"]["id"]

        # Transition to passed -> --deliver-wait returns 0
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed', passed_at = 2000.0, passed_seq = 1 WHERE id = ?", (mid,))
        args_dw = oc_steer.build_parser().parse_args(
            ["--manager", "--writes", "--key", "w1", "--deliver-wait", "0.2", "--file", str(f)]
        )
        assert oc_steer.run(args_dw, store=store, env=caller_env, clock=fake_clock, sleep=fake_sleep) == 0

        # Transition to returned -> returns non-zero (4)
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'returned', returned_why = 'dropped' WHERE id = ?", (mid,))
        assert oc_steer.run(args_dw, store=store, env=caller_env, clock=fake_clock, sleep=fake_sleep) == 4

        # Transition to 'not known' -> returns non-zero (4)
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'not known', returned_why = NULL WHERE id = ?", (mid,))
        assert oc_steer.run(args_dw, store=store, env=caller_env, clock=fake_clock, sleep=fake_sleep) == 4
    finally:
        store.close()


def test_no_shell_command_reply_string_written(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "cc-mgr-421", engine="claude", seat="role:primary", seat_number=421, holds_seat=1)
        _seed_program(store, "[ap:PRG58T]")
        f = _write_text(tmp_path, "body.md", '"Keep going." Proceed on the contract.')

        # Direct compose / compose_manager checks
        c1 = oc_steer.compose("Hello", False, "421", sender="Manager-Session-421", reply="oc.sh steer --manager 421")
        c2 = oc_steer.compose_manager("Hello", False, "421")
        c3 = oc_steer.compose_manager('"Rule."', True, "421")
        for text in (c1, c2, c3):
            assert "reply with" not in text
            assert "oc.sh steer" not in text

        # Live oc_steer sends across program, --manager, and --desk
        for key, cli in (
            ("s1", ["[ap:PRG58T]", "--rules", "--key", "s1", "--file", str(f)]),
            ("s2", ["--manager", "inbox", "--asks", "--key", "s2", "--file", str(f)]),
            ("s3", ["--manager", "primary", "--desk", "42", "--writes", "--key", "s3", "--file", str(f)]),
        ):
            assert oc_steer.run(oc_steer.build_parser().parse_args(cli), store=store, env=caller_env) == 0
            row = Room.over(store).message_by_key(f"steer:cc-mgr-421:{key}")["data"]
            assert "reply with" not in (row["body"] or "")
            assert "oc.sh steer" not in (row["body"] or "")
    finally:
        store.close()


def test_cut_flags_rejected() -> None:
    ap = oc_steer.build_parser()
    cut_flag_cases = [
        ["--manager", "--writes", "--file", "x.md", "--when", "idle"],
        ["--manager", "--writes", "--file", "x.md", "--when-idle", "60"],
        ["--manager", "--writes", "--file", "x.md", "--model", "opus"],
        ["--manager", "--writes", "--file", "x.md", "--variant", "high"],
        ["--manager", "--writes", "--file", "x.md", "--wake-landed"],
        ["--manager", "--writes", "--file", "x.md", "--force"],
        ["--manager", "--writes", "--file", "x.md", "--no-redirect"],
        ["--manager", "--writes", "--file", "x.md", "--remember"],
        ["--manager", "--writes", "--file", "x.md", "--session", "421"],
        ["--manager", "--writes", "--file", "x.md", "--queue-class", "urgent"],
        ["--manager", "--writes", "--file", "x.md", "--keep-hold"],
    ]
    for argv in cut_flag_cases:
        with pytest.raises(SystemExit) as exc:
            ap.parse_args(argv)
        assert exc.value.code == 2


def test_oc_steer_does_not_refuse_self_send(tmp_path: Path) -> None:
    """Dan [ap:JPPLWL] + LOCK amendment S1 [ap:CGDE07]: self-sends stay allowed with zero 'yourself' refusal."""
    store = _open_store(tmp_path)
    try:
        mgr_env = _seed_session(
            store,
            "cc-primary-421",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=421,
            holds_seat=1,
        )
        f = _write_text(tmp_path, "self.md", "Self reminder from Manager.")

        for key, cli, expected_to in (
            ("self-sid", ["--sid", "cc-primary-421", "--writes", "--key", "self-sid", "--file", str(f)], "cc-primary-421"),
            ("self-mgr", ["--manager", "cc-primary-421", "--writes", "--key", "self-mgr", "--file", str(f)], "cc-primary-421"),
            ("self-pri", ["--manager", "primary", "--writes", "--key", "self-pri", "--file", str(f)], "role:primary"),
        ):
            rc = oc_steer.run(oc_steer.build_parser().parse_args(cli), store=store, env=mgr_env)
            assert rc == 0
            row = Room.over(store).message_by_key(f"steer:cc-primary-421:{key}")["data"]
            assert row["to"] == expected_to
            assert row["sender"] == "cc-primary-421"
    finally:
        store.close()


def test_pending_flags_refuse_loudly_without_silent_drop(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_pend_1")
        f = _write_text(tmp_path, "p.md", "Pending check.")
        cases = [
            (["--manager", "--writes", "--about", "DR-1", "--file", str(f)], "pending_d4_12"),
            (["--manager", "--writes", "--offer", "--file", str(f)], "pending_d4_13"),
            (["--manager", "--writes", "--fallback-program", "[ap:P12345]", "--file", str(f)], "pending_d4_14"),
            (["--manager", "--writes", "--resend", "M-1", "--file", str(f)], "pending_2q"),
            (["--manager", "--note", "--note-id", "n1", "--file", str(f)], "pending_4h"),
            (["--manager", "420", "--writes", "--file", str(f)], "pending_d4_24"),
            (["--manager", "420-a", "--writes", "--file", str(f)], "pending_d4_24"),
        ]
        for cli, expected_code in cases:
            capsys.readouterr()
            args = oc_steer.build_parser().parse_args(cli)
            rc = oc_steer.run(args, store=store, env=caller_env)
            err = capsys.readouterr().err
            assert rc == 2
            assert expected_code in err
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()


def test_retired_worker_witness_stub_raises_not_implemented() -> None:
    import engine.msg as engine_msg
    import engine.msg.store as msg_store
    import engine.msg.worker as msg_worker

    assert engine_msg.WorkerWitness is msg_store.WorkerWitness
    assert msg_worker.WorkerWitness is msg_store.WorkerWitness

    with pytest.raises(NotImplementedError, match=r"^retired; deleted in 4b/4e$"):
        msg_store.WorkerWitness()

    with pytest.raises(NotImplementedError, match=r"^retired; deleted in 4b/4e$"):
        msg_store.WorkerWitness(boot_id="boot-1", pid=123, start_ticks=456, unit="u")

    for fn in (
        msg_store.ensure_seats_read_schemas,
        msg_store._should_return_unlive,
        msg_store._checker_takes_tx,
        msg_store._call_validity_checker,
        msg_store._validity_checkers,
    ):
        with pytest.raises(NotImplementedError, match=r"^retired; deleted in 4b/4e$"):
            fn()


def test_manager_empty_or_whitespace_refused_loudly(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import asyncio

    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_emp_mgr", socket="[ap:SOCKEM]")
        _seed_program(store, "[ap:PRGEMP]")
        f = _write_text(tmp_path, "emp.md", "Empty manager check.")
        captures: list[tuple[str, str]] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            raise AssertionError("must not capture on invalid --manager")

        for bad_val in ("", "   ", "\t\n"):
            capsys.readouterr()
            args = oc_steer.build_parser().parse_args(
                ["--manager", bad_val, "--writes", "--record", "--file", str(f)]
            )
            rc = oc_steer.run(args, store=store, env=caller_env, capture=forbid_capture)
            err = capsys.readouterr().err
            assert rc == 2
            assert "invalid_argument" in err
            assert "--manager" in err

            # Direct _resolve_target check
            to, sess, terr = oc_steer._resolve_target(args, Room.over(store))
            assert to is None and sess is None
            assert terr is not None and "invalid_argument" in terr and "--manager" in terr

            # Async run_manager compatibility wrapper check
            capsys.readouterr()
            base_args = oc_steer.build_parser().parse_args(["--manager", "--writes", "--file", "-"])
            rc_mgr = asyncio.run(
                oc_steer.run_manager(base_args, "hi", handle=bad_val, store=store, env=caller_env)
            )
            err_mgr = capsys.readouterr().err
            assert rc_mgr == 2
            assert "invalid_argument" in err_mgr
            assert "--manager" in err_mgr

        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # Bare --manager (omitted value) still defaults to role:inbox; omitted --manager still routes program
        rc_bare = oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "--writes", "--key", "bare-ok", "--file", str(f)]),
            store=store,
            env=caller_env,
        )
        assert rc_bare == 0
        assert Room.over(store).message_by_key("steer:ses_emp_mgr:bare-ok")["data"]["to"] == "role:inbox"

        rc_prog = oc_steer.run(
            oc_steer.build_parser().parse_args(["[ap:PRGEMP]", "--writes", "--key", "prog-ok", "--file", str(f)]),
            store=store,
            env=caller_env,
        )
        assert rc_prog == 0
        assert Room.over(store).message_by_key("steer:ses_emp_mgr:prog-ok")["data"]["to"] == "program:[ap:PRGEMP]"
    finally:
        store.close()


def test_pending_4h_follow_up_and_standalone_note_id_refused_loudly(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_pend4h", socket="[ap:SOCK4H]")
        f = _write_text(tmp_path, "p4h.md", "Pending 4h flags.")
        captures: list[tuple[str, str]] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            raise AssertionError("must not capture on pending_4h refusal")

        cases = [
            (["--manager", "--rules", "--follow-up", "[ap:FLW001]", "--record", "--file", str(f)], "--follow-up"),
            (["--manager", "--writes", "--follow-up", "", "--file", str(f)], "--follow-up"),
            (["--manager", "--writes", "--note-id", "n-standalone", "--record", "--file", str(f)], "--note-id"),
            (["--manager", "--writes", "--note-id", "", "--file", str(f)], "--note-id"),
        ]
        for cli, flag_name in cases:
            capsys.readouterr()
            args = oc_steer.build_parser().parse_args(cli)
            rc = oc_steer.run(args, store=store, env=caller_env, capture=forbid_capture)
            err = capsys.readouterr().err
            assert rc == 2
            assert "pending_4h" in err
            assert flag_name in err
            assert "11-s11-BVE3OL.md:103" in err

        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()


def test_steer_keyed_retry_surfaces_non_not_found_room_error_without_capture_or_send(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_kerr_steer", socket="[ap:SOCKKE]")
        f = _write_text(tmp_path, "ke.md", "Keyed retry Room error.")
        captures: list[tuple[str, str]] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            raise AssertionError("must not capture when Room.message_by_key fails")

        monkeypatch.setattr(
            Room,
            "message_by_key",
            lambda _self, _key, **_kw: {"ok": False, "code": "unknown_coverage", "message": "stale store"},
        )

        capsys.readouterr()
        args = oc_steer.build_parser().parse_args(
            ["--manager", "inbox", "--writes", "--key", "retry-err", "--record", "--file", str(f)]
        )
        rc = oc_steer.run(args, store=store, env=caller_env, capture=forbid_capture)
        err = capsys.readouterr().err
        assert rc == 4
        assert "unknown_coverage" in err
        assert "stale store" in err
        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()


def test_steer_caller_session_room_error_surfaces_by_name_never_guesses_sender(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        mgr_env = _seed_session(
            store,
            "cc-mgr-422",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=422,
            holds_seat=1,
            socket="[ap:MGR422]",
        )
        f = _write_text(tmp_path, "cs.md", '"Rule from Dan." Keep it exact.')
        captures: list[tuple[str, str]] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            raise AssertionError("must not capture when Room.session(caller) fails")

        for err_code, err_msg in (
            ("unknown_coverage", "caller row unreadable"),
            ("not_found", "caller row vanished"),
        ):
            real_session = Room.session

            def _fail_caller(self: Room, session_id: str, **kwargs: object) -> dict[str, object]:
                if session_id == "cc-mgr-422":
                    return {"ok": False, "code": err_code, "message": err_msg}
                return real_session(self, session_id, **kwargs)  # type: ignore[arg-type]

            monkeypatch.setattr(Room, "session", _fail_caller)
            capsys.readouterr()
            args = oc_steer.build_parser().parse_args(
                ["--manager", "inbox", "--rules", "--record", "--file", str(f)]
            )
            rc = oc_steer.run(args, store=store, env=mgr_env, capture=forbid_capture)
            err = capsys.readouterr().err
            assert rc == 4
            assert err_code in err
            assert err_msg in err
            assert "no_caller_socket" not in err
            monkeypatch.setattr(Room, "session", real_session)

        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()


def test_steer_explicit_empty_arguments_refused_before_opening_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    f = _write_text(tmp_path, "emp_args.md", "Empty arg refusal.")

    def forbid_open(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("must not open Store read-write on explicit empty argument")

    monkeypatch.setattr(oc_steer.Store, "open", staticmethod(forbid_open))

    def forbid_capture(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("must not capture on explicit empty argument")

    cases = [
        (["--manager", "--writes", "--under", "", "--file", str(f)], "--under"),
        (["--manager", "--rules", "--under", "", "--file", str(f)], "--under"),
        (["--manager", "--rules", "--under", "   ", "--file", str(f)], "--under"),
        (["--manager", "--rules", "--adds-file", "", "--file", str(f)], "--adds-file"),
        (["--manager", "--writes", "--adds-file", "   ", "--file", str(f)], "--adds-file"),
        (["--manager", "--writes", "--file", ""], "--file"),
        (["--manager", "--writes", "--key", "", "--file", str(f)], "--key"),
        (["--manager", "--writes", "--socket", "", "--file", str(f)], "--socket"),
        (["--sid", "", "--writes", "--file", str(f)], "--sid"),
        (["", "--writes", "--file", str(f)], "program"),
    ]
    for cli, expected_name in cases:
        capsys.readouterr()
        args = oc_steer.build_parser().parse_args(cli)
        rc = oc_steer.run(args, store=None, env={}, capture=forbid_capture)
        err = capsys.readouterr().err
        assert rc == 2
        assert "invalid_argument" in err
        assert expected_name in err


def test_steer_record_capture_surfaces_runtime_error_and_does_not_swallow_bugs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_cap_err", socket="[ap:CAPE01]")
        f = _write_text(tmp_path, "cap.md", "Capture failure check.")
        args = oc_steer.build_parser().parse_args(
            ["--manager", "inbox", "--writes", "--record", "--file", str(f)]
        )

        # Workflowy runtime error -> REFUSED: capture_failed, exit 4, zero messages sent
        capsys.readouterr()
        rc = oc_steer.run(
            args,
            store=store,
            env=caller_env,
            capture=lambda _p, _t, _b: (_ for _ in ()).throw(RuntimeError("wf daemon unreachable")),
        )
        err = capsys.readouterr().err
        assert rc == 4
        assert "capture_failed" in err
        assert "wf daemon unreachable" in err
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # Programming bug / AssertionError must propagate rather than be converted into capture_failed
        with pytest.raises(AssertionError, match="unexpected capture bug"):
            oc_steer.run(
                args,
                store=store,
                env=caller_env,
                capture=lambda _p, _t, _b: (_ for _ in ()).throw(AssertionError("unexpected capture bug")),
            )
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()
