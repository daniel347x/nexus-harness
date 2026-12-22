"""Unit 4 checkpoint 4a + 4e tests for Mail.send (U4-P1) and oc_steer.py (U4-P7 + U4-P9)."""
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
from engine.state import StateRefused, VALID_EXTENSION_INTERFACES, cutover
from engine.state import messages as state_messages
from engine.state import schema as state_schema
from engine.store import Store


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "u4_4a_steer.sqlite3", create=True)
    exts = identity.load_extension_fillers()
    required_schemas = {"state", "purge", "operations"}
    for iface in VALID_EXTENSION_INTERFACES:
        for piece, _hook in exts.hooks_for(iface):
            required_schemas.update(exts.store_modules_for(piece, iface))
    for schema_name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        if schema_name in required_schemas:
            ensure_fn(store)
    return store


def _seed_program(
    store: Store,
    prog_id: str,
    *,
    lifecycle: str = "open",
    notes_ap: str | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle, notes_ap)
               VALUES (?, 'full', 'Test Program', 1000.0, 'ses_seed', '[]', ?, ?)""",
            (prog_id, lifecycle, notes_ap),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    socket: str | None = None,
    parent: str | None = None,
    label: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    generation: int | None = None,
    binding_secret: str | None = None,
    deleted_at: float | None = None,
    model: str | None = None,
    requested_model: str | None = None,
    context_tokens: int | None = None,
    context_window: int | None = None,
    context_at: float | None = None,
    context_target: float | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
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
                model, requested_model,
                generation, pid, pid_start, boot_id, binding_sha256, run_dir,
                seat, seat_number, holds_seat, covered_seq,
                context_tokens, context_window, context_at, context_target,
                started_at, live_state, program_kind, close_on_done, label
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 1000.0, ?, ?, 0, ?)""",
            (
                sid,
                engine,
                program,
                socket,
                parent,
                role,
                model,
                requested_model,
                gen,
                pid,
                pid_start,
                boot_id,
                bhash,
                run_dir,
                seat,
                seat_number,
                holds_seat,
                context_tokens,
                context_window,
                context_at,
                context_target,
                "stopped" if deleted_at is not None else "running",
                "program" if program else "freestanding",
                label,
            ),
        )

    if deleted_at is not None:
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES (?, ?, ?, 'purged', 0, '[]')", (sid, engine, sid),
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


def test_stopped_labelled_manager_sub_resolves_and_takes_an_ordinary_steer(tmp_path):
    store = _open_store(tmp_path)
    try:
        _seed_session(
            store, "ses_primary_stopped_proof", role="manager", seat="role:primary",
            seat_number=418, holds_seat=1,
        )
        _seed_session(
            store, "ses_labelled_stopped", role="manager_sub", parent="ses_primary_stopped_proof",
            label="418-a",
        )
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = 'ses_labelled_stopped'")
        room = Room.over(store)
        args = oc_steer.build_parser().parse_args(["--manager", "418-a", "--writes"])
        target, row, refusal = oc_steer._resolve_target(args, room)
        assert target == "ses_labelled_stopped" and refusal is None
        assert row["live_state"] == "stopped"
        verdict = oc_steer.manager_admission(
            room, "ses_primary_stopped_proof", row, kind="writes", text_len=20,
        )
        assert verdict[0] is True and verdict[1] is None
    finally:
        store.close()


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
    real_cfg = (Path(__file__).resolve().parent.parent / "config" / "field_ownership.toml").read_text(encoding="utf-8")
    fillers_prefix = real_cfg.split("[[non_session_actors]]", 1)[0].rstrip()
    cfg.write_text(
        f"{fillers_prefix}\n\n"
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
        _seed_session(store, "ses_closed_1", engine="opencode", deleted_at=1100.0)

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

        row_stopped, created = mail.send(
            kind="steer", body="A stopped caller can send.", key="k-stopped", to="role:inbox",
            env={"OPENCODE_SESSION_ID": "ses_closed_1"},
        )
        assert created is True and row_stopped["sender"] == "ses_closed_1"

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

        # Public Mail.send rejects unattested system_sender (WO 1 / F1)
        for raw_sys in ("engine", "claude-host", "manager"):
            with pytest.raises(TypeError):
                mail.send(
                    kind="notice",
                    body="x",
                    key=f"k-sys-{raw_sys}",
                    to="role:primary",
                    system_sender=raw_sys,
                )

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

        # Locked §5.5 wakes only (now / at:T / covered:<pos-int> / gone:<session>); malformed gone: and polling wakes refused
        assert parse_wake(None) is None
        assert parse_wake("now") == "now"
        assert parse_wake("at:2026-12-15T05:00:00Z") == "at:2026-12-15T05:00:00Z"
        assert parse_wake("covered:7") == "covered:7"
        assert parse_wake("gone:ses_vocab_1") == "gone:ses_vocab_1"
        for bad_wake in (
            "idle",
            "when_idle",
            "after_turn_of",
            "with_next",
            "gone:",
            "gone:   ",
            "gone:a b",
            "gone:role:inbox",
            "at:",
            "at:  ",
            "covered:0",
            "covered:M-1",
        ):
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

        # Every omitted delivery uses steer; cache warming requests queue explicitly at its producer.
        assert parse_delivery(None, kind="steer") == "steer"
        assert parse_delivery(None, kind="ask") == "steer"
        assert parse_delivery(None, kind="steer", sender="job:oc-base-warm") == "steer"
        with pytest.raises(InvalidEnvelope):
            parse_delivery("later", kind="steer")

        ask_row, _ = mail.send(kind="ask", body="q?", key="k-ask-def", to="program:[ap:prg100]", env=caller_env)
        assert ask_row["delivery"] == "steer"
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
        assert warm_row["delivery"] == "steer"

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
        answerer_env = _seed_session(store, "ses_answerer_1", seat="role:inbox", seat_number=1, holds_seat=1)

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
        with pytest.raises(InvalidEnvelope, match="resolves its destination from the root ask; omit 'to'"):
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
        _seed_session(
            store,
            "cc-primary-holder",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=420,
            holds_seat=1,
        )
        caller_env = _seed_session(store, "ses_urgent_1")
        f = _write_text(tmp_path, "urgent.md", "Urgent direct notice.")
        args = oc_steer.build_parser().parse_args(["--manager", "primary", "--asks", "--key", "p1", "--file", str(f)])
        assert oc_steer.run(args, store=store, env=caller_env) == 0
        row = Room.over(store).message_by_key("steer:ses_urgent_1:p1")["data"]
        assert row["to"] == "role:primary"
    finally:
        store.close()


@pytest.mark.parametrize("queue", [False, True])
def test_manager_asks_writes_kind_ask(tmp_path: Path, queue: bool) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_asker_steer")
        f = _write_text(tmp_path, "ask.md", "Should we proceed?")
        cli = ["--manager", "--asks", "--key", "ask1", "--file", str(f)]
        args = oc_steer.build_parser().parse_args(cli + (["--queue"] if queue else []))
        assert oc_steer.run(args, store=store, env=caller_env) == 0
        row = Room.over(store).message_by_key("steer:ses_asker_steer:ask1")["data"]
        assert row["kind"] == "ask"
        assert row["delivery"] == ("queue" if queue else "steer")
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
        _seed_session(store, "ses_closed_caller", deleted_at=1005.0)
        f = _write_text(tmp_path, "u.md", "Blocked.")
        captures: list[tuple[str, str]] = []

        def fake_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            return "[ap:CAP999]"

        for bad_env in (
            {},
            {"OPENCODE_SESSION_ID": "ses_a", "CC_CONTEXT_EXECUTION_ID": "cc-b"},
            {"OPENCODE_SESSION_ID": "ses_unrowed"},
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
        freezes: list[tuple[str, str, str]] = []

        def fake_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            return "[ap:REC101]"

        def fake_freeze(record_ap: str, basis_ref: str, by: str) -> None:
            freezes.append((record_ap, basis_ref, by))

        cli = ["--manager", "inbox", "--writes", "--key", "op-1", "--record", "--file", str(f)]
        rc1 = oc_steer.run(
            oc_steer.build_parser().parse_args(cli),
            store=store,
            env=caller_env,
            capture=fake_capture,
            freeze=fake_freeze,
        )
        rc2 = oc_steer.run(
            oc_steer.build_parser().parse_args(cli),
            store=store,
            env=caller_env,
            capture=fake_capture,
            freeze=fake_freeze,
        )
        assert rc1 == 0
        assert rc2 == 0
        assert len(captures) == 1
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1
        row = Room.over(store).message_by_key("steer:ses_retry_1:op-1")["data"]
        assert row["record"] == "[ap:REC101]"
        assert freezes == [("[ap:REC101]", f"M-{row['id']}", "ses_retry_1")]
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

        # Live oc_steer sends across program, --manager, and held --desk
        desk_env = _seed_session(store, "cc-desk-42", engine="claude", role="standing", seat="role:desk", seat_number=42, holds_seat=1)
        for key, cli, send_env, sender_id in (
            ("s1", ["[ap:PRG58T]", "--rules", "--key", "s1", "--file", str(f)], caller_env, "cc-mgr-421"),
            ("s2", ["--manager", "inbox", "--asks", "--key", "s2", "--file", str(f)], caller_env, "cc-mgr-421"),
            ("s3", ["--manager", "primary", "--desk", "42", "--asks", "--key", "s3", "--file", str(f)], desk_env, "cc-desk-42"),
        ):
            assert oc_steer.run(oc_steer.build_parser().parse_args(cli), store=store, env=send_env) == 0
            row = Room.over(store).message_by_key(f"steer:{sender_id}:{key}")["data"]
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
        ["--manager", "--writes", "--offer", "--file", "x.md"],
        ["--manager", "--writes", "--note", "--file", "x.md"],
        ["--manager", "--writes", "--note-id", "n1", "--file", "x.md"],
        ["--manager", "--writes", "--fallback-program", "[ap:P12345]", "--file", "x.md"],
    ]
    for argv in cut_flag_cases:
        with pytest.raises(SystemExit) as exc:
            ap.parse_args(argv)
        assert exc.value.code == 2

    src = Path(oc_steer.__file__).read_text(encoding="utf-8")
    for token in ("--note", "--note-id", "--fallback-program", "continue_closed_primary"):
        assert token not in src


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


def test_pending_d4_24_removed_and_nnn_x_refuses_missing_loudly(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """so-r20 item 3 (A1): pending_d4_24 is deleted; --manager NNN-x refuses not_found / no_session_labelled."""
    src = Path(oc_steer.__file__).read_text(encoding="utf-8")
    assert "pending_d4_24" not in src

    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_pend_1")
        f = _write_text(tmp_path, "p.md", "Sub-session missing check.")
        capsys.readouterr()
        rc_no_pri = oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "420-a", "--writes", "--file", str(f)]),
            store=store,
            env=caller_env,
        )
        err_no_pri = capsys.readouterr().err
        assert rc_no_pri == 2
        assert "not_found" in err_no_pri
        assert "pending_d4_24" not in err_no_pri

        _seed_session(
            store, "cc-pri-420-p", engine="claude", role="manager", seat="role:primary", seat_number=420, holds_seat=1
        )
        capsys.readouterr()
        rc_no_sub = oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "420-a", "--writes", "--file", str(f)]),
            store=store,
            env=caller_env,
        )
        err_no_sub = capsys.readouterr().err
        assert rc_no_sub == 2
        assert "no_session_labelled" in err_no_sub
        assert "pending_d4_24" not in err_no_sub
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()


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


def test_follow_up_validates_ap_requires_rules_and_composes_opening(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """WO 16 / F14: kept --follow-up [ap:X] validates AP handle, requires --rules, and composes follow-up [ap:X]:."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:PRGFLW]", notes_ap="[ap:NOTEFL]")
        mgr_env = _seed_session(
            store, "cc-mgr-445", engine="claude", role="manager", seat="role:primary", seat_number=445, holds_seat=1
        )
        f_plain = _write_text(tmp_path, "flw.md", '"Also add the missing regression test."')
        f_prefixed = _write_text(tmp_path, "flw_pre.md", 'follow-up [ap:FLW001]: "Already opened."')
        captures: list[tuple[str, str]] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            raise AssertionError("must not capture on invalid --follow-up")

        # 1. Empty or malformed AP handle refuses exit 2 (never pending_4h).
        for bad_ap in ("", "   ", "not-an-ap", "deadbeef", "[ap:]"):
            capsys.readouterr()
            rc = oc_steer.run(
                oc_steer.build_parser().parse_args(
                    ["[ap:PRGFLW]", "--rules", "--follow-up", bad_ap, "--record", "--file", str(f_plain)]
                ),
                store=store,
                env=mgr_env,
                capture=forbid_capture,
            )
            err = capsys.readouterr().err
            assert rc == 2
            assert "invalid_argument" in err
            assert "--follow-up" in err
            assert "pending_4h" not in err

        # 2. Non---rules (--writes / --asks) refuses exit 2 (never pending_4h).
        for non_rules in ("--writes", "--asks"):
            capsys.readouterr()
            rc = oc_steer.run(
                oc_steer.build_parser().parse_args(
                    ["[ap:PRGFLW]", non_rules, "--follow-up", "[ap:FLW001]", "--record", "--file", str(f_plain)]
                ),
                store=store,
                env=mgr_env,
                capture=forbid_capture,
            )
            err = capsys.readouterr().err
            assert rc == 2
            assert "--follow-up requires --rules" in err
            assert "pending_4h" not in err

        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # 3. Valid --rules --follow-up [ap:flw001] normalizes AP handle and composes follow-up [ap:FLW001]: opening.
        rc_ok = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["[ap:PRGFLW]", "--rules", "--follow-up", "[ap:flw001]", "--key", "flw-ok", "--file", str(f_plain)]
            ),
            store=store,
            env=mgr_env,
        )
        assert rc_ok == 0
        row = Room.over(store).message_by_key("steer:cc-mgr-445:flw-ok")["data"]
        assert row["kind"] == "steer"
        assert row["to"] == "program:[ap:PRGFLW]"
        assert row["body"] == (
            'Dan rules: follow-up [ap:FLW001]: "Also add the missing regression test." (relayed by Manager-Session-445)'
        )

        # 4. Text already opening with follow-up [ap:FLW001]: is not double-prefixed.
        rc_pre = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["[ap:PRGFLW]", "--rules", "--follow-up", "[ap:FLW001]", "--key", "flw-pre", "--file", str(f_prefixed)]
            ),
            store=store,
            env=mgr_env,
        )
        assert rc_pre == 0
        row_pre = Room.over(store).message_by_key("steer:cc-mgr-445:flw-pre")["data"]
        assert row_pre["body"].count("follow-up [ap:FLW001]:") == 1
        assert row_pre["body"].startswith('Dan rules: follow-up [ap:FLW001]: "Already opened."')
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
            assert "socket_not_recorded" not in err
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


# ----------------------------------------------------------------------------- U4-P9 (4e): recorded-steer homes & loud freeze


def test_record_program_target_uses_working_notes_and_refuses_null(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_prog_caller", socket="[ap:CALL01]")
        _seed_program(store, "[ap:PRG001]", notes_ap="[ap:WN0001]")
        _seed_program(store, "[ap:PRG002]", notes_ap=None)
        f = _write_text(tmp_path, "prog_rec.md", "Program steer body.")
        captures: list[tuple[str, str]] = []
        freezes: list[tuple[str, str, str]] = []

        def fake_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            return "[ap:REC201]"

        def fake_freeze(record_ap: str, basis_ref: str, by: str) -> None:
            freezes.append((record_ap, basis_ref, by))

        # Recorded notes_ap -> captures under notes_ap, commits, freezes loudly.
        args_ok = oc_steer.build_parser().parse_args(
            ["[ap:PRG001]", "--writes", "--record", "--key", "p-ok", "--file", str(f)]
        )
        rc_ok = oc_steer.run(args_ok, store=store, env=caller_env, capture=fake_capture, freeze=fake_freeze)
        assert rc_ok == 0
        assert len(captures) == 1 and captures[0][0] == "[ap:WN0001]"
        row = Room.over(store).message_by_key("steer:ses_prog_caller:p-ok")["data"]
        assert row["to"] == "program:[ap:PRG001]"
        assert row["record"] == "[ap:REC201]"
        assert freezes == [("[ap:REC201]", f"M-{row['id']}", "ses_prog_caller")]

        # Null notes_ap -> refuses working_notes_not_recorded even when caller has a socket.
        capsys.readouterr()
        args_null = oc_steer.build_parser().parse_args(
            ["[ap:PRG002]", "--writes", "--record", "--key", "p-null", "--file", str(f)]
        )
        rc_null = oc_steer.run(args_null, store=store, env=caller_env, capture=fake_capture, freeze=fake_freeze)
        err_null = capsys.readouterr().err
        assert rc_null == oc_steer.EXIT_ATTENTION
        assert "working_notes_not_recorded" in err_null
        assert "[ap:PRG002]" in err_null
        assert len(captures) == 1
        assert len(freezes) == 1
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1

        # Missing program row -> surfaces Room's not_found loudly (never coerced to working_notes_not_recorded).
        capsys.readouterr()
        args_missing = oc_steer.build_parser().parse_args(
            ["[ap:PRG999]", "--writes", "--record", "--key", "p-miss", "--file", str(f)]
        )
        rc_missing = oc_steer.run(args_missing, store=store, env=caller_env, capture=fake_capture, freeze=fake_freeze)
        err_missing = capsys.readouterr().err
        assert rc_missing == oc_steer.EXIT_ATTENTION
        assert "not_found" in err_missing
        assert "working_notes_not_recorded" not in err_missing

        # Non-not_found Room error -> surfaces loudly, never coerced and never falls through.
        real_program = Room.program

        def _fail_program(self: Room, handle: str, **kwargs: object) -> dict[str, object]:
            return {"ok": False, "code": "unknown_coverage", "message": "programs table unreadable"}

        monkeypatch.setattr(Room, "program", _fail_program)
        capsys.readouterr()
        rc_err = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["[ap:PRG001]", "--writes", "--record", "--key", "p-err", "--file", str(f)]
            ),
            store=store,
            env=caller_env,
            capture=fake_capture,
            freeze=fake_freeze,
        )
        monkeypatch.setattr(Room, "program", real_program)
        err_room = capsys.readouterr().err
        assert rc_err == oc_steer.EXIT_ATTENTION
        assert "unknown_coverage" in err_room
        assert "programs table unreadable" in err_room
        assert "working_notes_not_recorded" not in err_room
        assert len(captures) == 1
        assert len(freezes) == 1
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1
    finally:
        store.close()


@pytest.mark.parametrize("missing_id", [False, True])
def test_record_capture_reads_detail_handle_and_freezes_only_that_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing_id: bool,
) -> None:
    import oc_common

    calls = []

    class Fake:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, tool, verb, params):
            calls.append((tool, verb, params))
            detail = {
                "success": True, "nodes_created": 1,
                "root_node_ids": ["2dcf692b-891d-43c4-9fe1-eccec342b640"],
                "_source": {"content": {"name": params["name"], "note_chars": 0}},
            }
            if not missing_id:
                detail["ap_id"] = "[ap:88GVJH]"
            detail["uuid"] = "2dcf692b-891d-43c4-9fe1-eccec342b640"
            reply = json.dumps({
                "success": True, "operation": "anchor.point.capture",
                "changed": True, "warnings": [], "detail": detail,
            })
            assert "[ap:X36V6H]" in reply
            if not missing_id:
                assert reply.index("[ap:X36V6H]") < reply.index("[ap:88GVJH]")
            return reply

    monkeypatch.setattr(oc_common, "Workflowy", Fake)
    store = _open_store(tmp_path)
    try:
        caller = "ses_cite_caller"
        env = _seed_session(store, caller, socket="[ap:CALL01]")
        _seed_program(store, "[ap:PRG001]", notes_ap="[ap:WN0001]")
        body = "Conductor -035 of [ap:X36V6H] relays Dan's ruling"
        f = _write_text(tmp_path, "record-citation.md", body)
        freezes = []
        args = oc_steer.build_parser().parse_args([
            "[ap:PRG001]", "--writes", "--record", "--key", "r-cite", "--file", str(f),
        ])
        rc = oc_steer.run(
            args, store=store, env=env, capture=None,
            freeze=lambda *args: freezes.append(args),
        )
        assert len(calls) == 1
        tool, verb, params = calls[0]
        assert (tool, verb) == ("anchor", "point.capture")
        assert params["parent_handle"] == "[ap:WN0001]"
        assert params["ap_id"] == "auto"
        assert params["tags"] == [oc_steer.STEER_TAG]
        assert params["name"] == f"📨 Steer · {body[:60]}"
        if missing_id:
            assert rc == 4
            err = capsys.readouterr().err
            assert "capture_failed" in err and "is not known" in err
            assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
            assert freezes == []
        else:
            assert rc == 0
            row = Room.over(store).message_by_key(f"steer:{caller}:r-cite")["data"]
            assert row["record"] == "[ap:88GVJH]"
            assert freezes == [("[ap:88GVJH]", f"M-{row['id']}", caller)]
            assert "· record [ap:88GVJH]" in capsys.readouterr().out
    finally:
        store.close()


def test_record_sid_target_files_under_target_socket_and_refuses_null_naming_target(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_sid_caller", socket="[ap:CSOCK1]")
        _seed_session(store, "ses_target_ok", socket="[ap:TS0001]")
        _seed_session(store, "ses_target_null", socket=None)
        f = _write_text(tmp_path, "sid_rec.md", "Direct session steer.")
        captures: list[tuple[str, str]] = []
        freezes: list[tuple[str, str, str]] = []

        def fake_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            return "[ap:REC301]"

        def fake_freeze(record_ap: str, basis_ref: str, by: str) -> None:
            freezes.append((record_ap, basis_ref, by))

        # Target socket recorded -> files under target's socket, NOT caller's socket.
        rc_ok = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--sid", "ses_target_ok", "--writes", "--record", "--key", "s-ok", "--file", str(f)]
            ),
            store=store,
            env=caller_env,
            capture=fake_capture,
            freeze=fake_freeze,
        )
        assert rc_ok == 0
        assert len(captures) == 1 and captures[0][0] == "[ap:TS0001]"
        row = Room.over(store).message_by_key("steer:ses_sid_caller:s-ok")["data"]
        assert row["to"] == "ses_target_ok"
        assert row["record"] == "[ap:REC301]"
        assert freezes == [("[ap:REC301]", f"M-{row['id']}", "ses_sid_caller")]

        # Target socket null while caller HAS a socket -> refuses socket_not_recorded naming target.
        capsys.readouterr()
        rc_null = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--sid", "ses_target_null", "--writes", "--record", "--key", "s-null", "--file", str(f)]
            ),
            store=store,
            env=caller_env,
            capture=fake_capture,
            freeze=fake_freeze,
        )
        err_null = capsys.readouterr().err
        assert rc_null == oc_steer.EXIT_ATTENTION
        assert "socket_not_recorded" in err_null
        assert "ses_target_null" in err_null
        assert len(captures) == 1
        assert len(freezes) == 1
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1
    finally:
        store.close()


def test_record_seat_target_files_under_caller_socket_and_refuses_null(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        env_ok = _seed_session(store, "ses_seat_ok", socket="[ap:MSOCK1]")
        env_null = _seed_session(store, "ses_seat_null", socket=None)
        f = _write_text(tmp_path, "seat_rec.md", "Seat steer body.")
        captures: list[tuple[str, str]] = []
        freezes: list[tuple[str, str, str]] = []

        def fake_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            return "[ap:REC401]"

        def fake_freeze(record_ap: str, basis_ref: str, by: str) -> None:
            freezes.append((record_ap, basis_ref, by))

        rc_ok = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "inbox", "--writes", "--record", "--key", "m-ok", "--file", str(f)]
            ),
            store=store,
            env=env_ok,
            capture=fake_capture,
            freeze=fake_freeze,
        )
        assert rc_ok == 0
        assert len(captures) == 1 and captures[0][0] == "[ap:MSOCK1]"
        row = Room.over(store).message_by_key("steer:ses_seat_ok:m-ok")["data"]
        assert row["to"] == "role:inbox"
        assert row["record"] == "[ap:REC401]"
        assert freezes == [("[ap:REC401]", f"M-{row['id']}", "ses_seat_ok")]

        capsys.readouterr()
        rc_null = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "inbox", "--writes", "--record", "--key", "m-null", "--file", str(f)]
            ),
            store=store,
            env=env_null,
            capture=fake_capture,
            freeze=fake_freeze,
        )
        err_null = capsys.readouterr().err
        assert rc_null == oc_steer.EXIT_ATTENTION
        assert "socket_not_recorded" in err_null
        assert "ses_seat_null" in err_null
        assert len(captures) == 1
        assert len(freezes) == 1
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1
    finally:
        store.close()


def test_record_home_never_falls_through_to_another(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:PN0001]", notes_ap=None)
        _seed_program(store, "[ap:PN0002]", notes_ap="[ap:WN0002]")
        _seed_session(
            store,
            "cc-primary-rec",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=420,
            holds_seat=1,
        )
        caller_with_sock = _seed_session(store, "ses_with_sock", socket="[ap:CS0001]", program="[ap:PN0002]")
        caller_no_sock = _seed_session(store, "ses_no_sock", socket=None, program="[ap:PN0002]")
        _seed_session(store, "ses_t_none", socket=None, program="[ap:PN0002]")
        f = _write_text(tmp_path, "nofall.md", "Zero fallthrough body.")
        captures: list[tuple[str, str]] = []
        freezes: list[tuple[str, str, str]] = []
        counter = [0]

        def fake_capture(parent: str, title: str, body: str) -> str:
            counter[0] += 1
            captures.append((parent, title))
            return f"[ap:EXR00{counter[0]}]"

        def fake_freeze(record_ap: str, basis_ref: str, by: str) -> None:
            freezes.append((record_ap, basis_ref, by))

        # 1. Program target with null notes_ap never falls back to caller's socket.
        capsys.readouterr()
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["[ap:PN0001]", "--writes", "--record", "--file", str(f)]),
            store=store,
            env=caller_with_sock,
            capture=fake_capture,
            freeze=fake_freeze,
        ) == oc_steer.EXIT_ATTENTION
        assert "working_notes_not_recorded" in capsys.readouterr().err

        # 2. --sid target with null target socket never falls back to caller's socket or program notes_ap.
        capsys.readouterr()
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--sid", "ses_t_none", "--writes", "--record", "--file", str(f)]),
            store=store,
            env=caller_with_sock,
            capture=fake_capture,
            freeze=fake_freeze,
        ) == oc_steer.EXIT_ATTENTION
        err_sid = capsys.readouterr().err
        assert "socket_not_recorded" in err_sid and "ses_t_none" in err_sid

        # 3. Seat target with null caller socket never falls back to program notes_ap.
        capsys.readouterr()
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "primary", "--asks", "--record", "--file", str(f)]),
            store=store,
            env=caller_no_sock,
            capture=fake_capture,
            freeze=fake_freeze,
        ) == oc_steer.EXIT_ATTENTION
        err_seat = capsys.readouterr().err
        assert "socket_not_recorded" in err_seat and "ses_no_sock" in err_seat

        assert captures == []
        assert freezes == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # Explicit --socket [ap:EX0001] overrides for every target kind.
        for cli, env_use in (
            (["[ap:PN0001]", "--writes", "--record", "--socket", "[ap:EX0001]", "--file", str(f)], caller_with_sock),
            (
                ["--sid", "ses_t_none", "--writes", "--record", "--socket", "[ap:EX0001]", "--file", str(f)],
                caller_with_sock,
            ),
            (
                ["--manager", "primary", "--asks", "--record", "--socket", "[ap:EX0001]", "--file", str(f)],
                caller_no_sock,
            ),
        ):
            assert oc_steer.run(
                oc_steer.build_parser().parse_args(cli),
                store=store,
                env=env_use,
                capture=fake_capture,
                freeze=fake_freeze,
            ) == 0

        assert [p for p, _ in captures] == ["[ap:EX0001]", "[ap:EX0001]", "[ap:EX0001]"]
        assert len(freezes) == 2
        assert [ap for ap, _ref, _by in freezes] == ["[ap:EXR001]", "[ap:EXR002]"]
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 3
    finally:
        store.close()


def test_record_freezes_loudly_and_exits_6_on_freeze_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import oc_common
    import oc_freeze

    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_frz_caller", socket="[ap:FSOCK1]")
        f = _write_text(tmp_path, "frz.md", "Freeze refusal check.")

        # 1. RuntimeError freeze refusal -> EXIT_FREEZE_FAILED (6), stderr prints M-<id>, record handle, and error;
        #    committed Mail.send row stays committed (never rolled back, never swallowed).
        capsys.readouterr()
        args1 = oc_steer.build_parser().parse_args(
            ["--manager", "inbox", "--writes", "--record", "--key", "frz-1", "--file", str(f)]
        )
        rc1 = oc_steer.run(
            args1,
            store=store,
            env=caller_env,
            capture=lambda _p, _t, _b: "[ap:REC601]",
            freeze=lambda _ap, _ref, _by: (_ for _ in ()).throw(RuntimeError("frozen_target / refused")),
        )
        err1 = capsys.readouterr().err
        assert rc1 == oc_steer.EXIT_FREEZE_FAILED == 6
        row1 = Room.over(store).message_by_key("steer:ses_frz_caller:frz-1")["data"]
        assert row1["record"] == "[ap:REC601]"
        assert f"M-{row1['id']}" in err1
        assert "[ap:REC601]" in err1
        assert "frozen_target / refused" in err1

        # 2. OSError freeze failure -> also EXIT_FREEZE_FAILED (6), printed loudly, row stays committed.
        capsys.readouterr()
        args2 = oc_steer.build_parser().parse_args(
            ["--manager", "inbox", "--writes", "--record", "--key", "frz-2", "--file", str(f)]
        )
        rc2 = oc_steer.run(
            args2,
            store=store,
            env=caller_env,
            capture=lambda _p, _t, _b: "[ap:REC602]",
            freeze=lambda _ap, _ref, _by: (_ for _ in ()).throw(OSError("daemon socket closed")),
        )
        err2 = capsys.readouterr().err
        assert rc2 == oc_steer.EXIT_FREEZE_FAILED == 6
        row2 = Room.over(store).message_by_key("steer:ses_frz_caller:frz-2")["data"]
        assert f"M-{row2['id']}" in err2
        assert "[ap:REC602]" in err2
        assert "daemon socket closed" in err2

        # 3. Programming bug (TypeError) must propagate rather than be swallowed as EXIT_FREEZE_FAILED.
        args3 = oc_steer.build_parser().parse_args(
            ["--manager", "inbox", "--writes", "--record", "--key", "frz-3", "--file", str(f)]
        )
        with pytest.raises(TypeError, match="freeze programming bug"):
            oc_steer.run(
                args3,
                store=store,
                env=caller_env,
                capture=lambda _p, _t, _b: "[ap:REC603]",
                freeze=lambda _ap, _ref, _by: (_ for _ in ()).throw(TypeError("freeze programming bug")),
            )

        # 4. _freeze_workflowy_steer live helper against fake async Workflowy client (never touches live Workflowy).
        calls: list[tuple[str, str, dict[str, object]]] = []
        canned_reply: list[dict[str, object]] = []

        class _FakeWorkflowy:
            async def __aenter__(self) -> "_FakeWorkflowy":
                return self

            async def __aexit__(self, *_exc: object) -> bool:
                return False

            async def call(self, family: str, verb: str, params: dict[str, object]) -> str:
                calls.append((family, verb, dict(params)))
                return json.dumps(canned_reply[0])

        monkeypatch.setattr(oc_common, "Workflowy", _FakeWorkflowy)

        # 4a. NEXUS make_mutation_ack success reply passes cleanly with exact params (zero record_kind).
        canned_reply[:] = [
            {
                "success": True,
                "operation": "node.freeze",
                "changed": True,
                "warnings": [],
                "detail": {"success": True, "frozen": [{"handle": "[ap:REC604]", "root": "u1"}], "refused": []},
            }
        ]
        oc_steer._freeze_workflowy_steer("[ap:REC604]", "M-42", "ses_frz_caller")
        assert calls == [
            (
                "node",
                "freeze",
                {
                    "handles": ["[ap:REC604]"],
                    "basis": "steer",
                    "basis_ref": "M-42",
                    "by": "ses_frz_caller",
                },
            )
        ]
        assert "record_kind" not in calls[0][2]

        # 4b. Daemon detail.refused reply raises RuntimeError.
        canned_reply[:] = [
            {
                "success": False,
                "operation": "node.freeze",
                "changed": False,
                "warnings": [],
                "detail": {
                    "success": False,
                    "frozen": [],
                    "refused": [{"handle": "[ap:REC604]", "reason": "pinned"}],
                },
            }
        ]
        with pytest.raises(RuntimeError, match="node.freeze refused"):
            oc_steer._freeze_workflowy_steer("[ap:REC604]", "M-42", "ses_frz_caller")

        # 4c. Malformed shapes (missing detail, missing detail["refused"], non-list detail["refused"]) fail loudly.
        for bad_reply in (
            {"success": True},
            {"success": True, "detail": {"frozen": [{"handle": "[ap:REC604]"}]}},
            {"success": True, "detail": {"frozen": [], "refused": None}},
        ):
            canned_reply[:] = [bad_reply]
            with pytest.raises(RuntimeError, match="node.freeze refused"):
                oc_steer._freeze_workflowy_steer("[ap:REC604]", "M-42", "ses_frz_caller")

        # 4d. Daemon error reply raises RuntimeError.
        canned_reply[:] = [{"success": False, "error": {"code": "frozen_target", "message": "already frozen"}}]
        with pytest.raises(RuntimeError, match="node.freeze refused"):
            oc_steer._freeze_workflowy_steer("[ap:REC604]", "M-42", "ses_frz_caller")

        # 4e. Daemon unknown_operation raises FreezeUnavailable and exits EXIT_FREEZE_FAILED (6) through oc_steer.run.
        canned_reply[:] = [{"success": False, "error": {"code": "unknown_operation", "message": "unknown"}}]
        with pytest.raises(oc_freeze.FreezeUnavailable):
            oc_steer._freeze_workflowy_steer("[ap:REC604]", "M-42", "ses_frz_caller")

        capsys.readouterr()
        args4 = oc_steer.build_parser().parse_args(
            ["--manager", "inbox", "--writes", "--record", "--key", "frz-4", "--file", str(f)]
        )
        rc4 = oc_steer.run(
            args4,
            store=store,
            env=caller_env,
            capture=lambda _p, _t, _b: "[ap:REC605]",
            freeze=None,
        )
        err4 = capsys.readouterr().err
        assert rc4 == oc_steer.EXIT_FREEZE_FAILED == 6
        row4 = Room.over(store).message_by_key("steer:ses_frz_caller:frz-4")["data"]
        assert f"M-{row4['id']}" in err4
        assert "[ap:REC605]" in err4
        assert "no node.freeze yet" in err4
    finally:
        store.close()


def test_key_precheck_skips_second_capture_window_b_and_window_c_prints_orphan(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_win_caller", socket="[ap:WSOCK1]")
        f = _write_text(tmp_path, "win.md", "Window B and C body.")

        # Window B: sequential same-key retry hits pre-check, skipping both capture and freeze.
        wb_captures: list[str] = []
        wb_freezes: list[tuple[str, str, str]] = []

        def wb_capture(parent: str, title: str, body: str) -> str:
            wb_captures.append(parent)
            return "[ap:RECWB1]"

        def wb_freeze(record_ap: str, basis_ref: str, by: str) -> None:
            wb_freezes.append((record_ap, basis_ref, by))

        cli_b = ["--manager", "inbox", "--writes", "--record", "--key", "wk-b", "--file", str(f)]
        capsys.readouterr()
        rc_b1 = oc_steer.run(
            oc_steer.build_parser().parse_args(cli_b),
            store=store,
            env=caller_env,
            capture=wb_capture,
            freeze=wb_freeze,
        )
        out_b1 = capsys.readouterr().out
        rc_b2 = oc_steer.run(
            oc_steer.build_parser().parse_args(cli_b),
            store=store,
            env=caller_env,
            capture=wb_capture,
            freeze=wb_freeze,
        )
        out_b2 = capsys.readouterr().out
        row_b = Room.over(store).message_by_key("steer:ses_win_caller:wk-b")["data"]
        assert rc_b1 == 0 and rc_b2 == 0
        assert wb_captures == ["[ap:WSOCK1]"]
        assert wb_freezes == [("[ap:RECWB1]", f"M-{row_b['id']}", "ses_win_caller")]
        assert f"M-{row_b['id']}" in out_b1 and "[ap:RECWB1]" in out_b1
        assert f"M-{row_b['id']}" in out_b2 and "[ap:RECWB1]" in out_b2

        # Window C: concurrent winner commits same full_key after pre-check and before Mail.send;
        #           loser receives created=False, SKIPS freeze, and prints winning M-<id> + orphan handle.
        wc_freezes: list[tuple[str, str, str]] = []
        winner_id: list[int] = []

        def wc_capture_with_concurrent_winner(parent: str, title: str, body: str) -> str:
            win_row, win_created = Mail(store).send(
                kind="steer",
                body="Winner body",
                key="steer:ses_win_caller:wk-c",
                to="role:inbox",
                delivery="steer",
                record="[ap:WIN001]",
                wake="now",
                env=caller_env,
            )
            assert win_created is True
            winner_id.append(int(win_row["id"]))
            return "[ap:ORP002]"

        def wc_freeze(record_ap: str, basis_ref: str, by: str) -> None:
            wc_freezes.append((record_ap, basis_ref, by))

        capsys.readouterr()
        cli_c = ["--manager", "inbox", "--writes", "--record", "--key", "wk-c", "--file", str(f)]
        rc_c = oc_steer.run(
            oc_steer.build_parser().parse_args(cli_c),
            store=store,
            env=caller_env,
            capture=wc_capture_with_concurrent_winner,
            freeze=wc_freeze,
        )
        out_c = capsys.readouterr().out
        assert rc_c == 0
        assert wc_freezes == []
        assert len(winner_id) == 1
        assert f"M-{winner_id[0]}" in out_c
        assert "[ap:WIN001]" in out_c
        assert "[ap:ORP002]" in out_c
        assert "not frozen" in out_c
        row_c = Room.over(store).message_by_key("steer:ses_win_caller:wk-c")["data"]
        assert row_c["id"] == winner_id[0]
        assert row_c["record"] == "[ap:WIN001]"
    finally:
        store.close()


def test_manager_admission_self_current_former_open_and_non_manager_rules(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """11-s11:103,174 + S1 [ap:CGDE07] + CQ-M2-4: read-only Manager-steer admission rules."""
    store = _open_store(tmp_path)
    try:
        room = Room.over(store)
        worker_env = _seed_session(store, "ses_worker_adm", role="worker")
        fork_env = _seed_session(store, "cc-mgr-fork-1", engine="claude", role="manager_fork")
        f_short = _write_text(tmp_path, "short.md", "Short question.")
        f_long = _write_text(tmp_path, "long.md", "x" * (oc_steer.MANAGER_CAP + 1))

        # 1. No role:primary holder -> refuses every Manager target with no_primary_holder.
        assert oc_steer.manager_admission(room, "ses_worker_adm", "role:primary") == (
            False,
            "no_primary_holder",
            "no session holds role:primary; launch a Manager primary first",
            None,
            None,
            False,
        )
        capsys.readouterr()
        rc_no_pri = oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "primary", "--asks", "--file", str(f_short)]),
            store=store,
            env=worker_env,
        )
        assert rc_no_pri == oc_steer.EXIT_ATTENTION
        assert "no_primary_holder" in capsys.readouterr().err

        # Seed current primary, open former primary, and closed former primary.
        pri_env = _seed_session(
            store,
            "cc-primary-cur",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=425,
            holds_seat=1,
        )
        _seed_session(
            store,
            "cc-primary-old-open",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=424,
            holds_seat=0,
            deleted_at=None,
        )
        _seed_session(
            store,
            "cc-primary-old-closed",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=423,
            holds_seat=0,
            deleted_at=1234.0,
        )

        # 2. S1 [ap:CGDE07] / Dan [ap:JPPLWL]: Manager self-send admitted with zero 'yourself' refusal.
        assert oc_steer.manager_admission(room, "cc-primary-cur", "cc-primary-cur", kind="writes") == (
            True, None, None, None, "deliver", False
        )
        assert oc_steer.manager_admission(room, "cc-primary-cur", "role:primary", kind="rules") == (
            True, None, None, None, "deliver", False
        )

        # 3. Non-Manager worker vs current primary: --asks <= MANAGER_CAP admitted; --writes/--rules & > cap refused.
        assert oc_steer.manager_admission(
            room, "ses_worker_adm", "role:primary", kind="asks", text_len=oc_steer.MANAGER_CAP
        ) == (True, None, None, None, "deliver", False)
        allowed_w, code_w, *_ = oc_steer.manager_admission(room, "ses_worker_adm", "role:primary", kind="writes")
        assert (allowed_w, code_w) == (False, "non_manager_rules")
        allowed_r, code_r, *_ = oc_steer.manager_admission(room, "ses_worker_adm", "cc-primary-cur", kind="rules")
        assert (allowed_r, code_r) == (False, "non_manager_rules")
        allowed_l, code_l, *_ = oc_steer.manager_admission(
            room, "ses_worker_adm", "role:primary", kind="asks", text_len=oc_steer.MANAGER_CAP + 1
        )
        assert (allowed_l, code_l) == (False, "too_long")

        # Live CLI enforcement for non-Manager --writes and > MANAGER_CAP.
        capsys.readouterr()
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "primary", "--writes", "--file", str(f_short)]),
            store=store,
            env=worker_env,
        ) == oc_steer.EXIT_CLI_REFUSED
        assert "non_manager_rules" in capsys.readouterr().err

        capsys.readouterr()
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "primary", "--asks", "--file", str(f_long)]),
            store=store,
            env=worker_env,
        ) == oc_steer.EXIT_CLI_REFUSED
        assert "too_long" in capsys.readouterr().err

        # 4. role == "manager_fork" is explicitly classified as non-Manager.
        allowed_fw, code_fw, *_ = oc_steer.manager_admission(room, "cc-mgr-fork-1", "role:primary", kind="writes")
        assert (allowed_fw, code_fw) == (False, "non_manager_rules")
        assert oc_steer.manager_admission(room, "cc-mgr-fork-1", "role:primary", kind="asks", text_len=100) == (
            True, None, None, None, "deliver", False
        )
        capsys.readouterr()
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "primary", "--writes", "--file", str(f_short)]),
            store=store,
            env=fork_env,
        ) == oc_steer.EXIT_CLI_REFUSED
        assert "non_manager_rules" in capsys.readouterr().err

        # 5. Former primary open vs closed.
        allowed_fn, code_fn, _, instead_fn, action_fn, _ = oc_steer.manager_admission(
            room, "ses_worker_adm", "cc-primary-old-open", kind="asks"
        )
        assert (allowed_fn, code_fn, instead_fn, action_fn) == (False, "no_longer_current", "current", None)

        assert oc_steer.manager_admission(room, "cc-primary-cur", "cc-primary-old-open", kind="writes") == (
            True, None, "status: current primary is cc-primary-cur", None, "deliver", False
        )
        assert oc_steer.manager_admission(room, "cc-primary-cur", "cc-primary-old-closed", kind="writes") == (
            False,
            "target_deleted",
            "session cc-primary-old-closed is deleted; current primary is cc-primary-cur",
            "current",
            None,
            False,
        )

        # Live CLI to closed former primary refuses target_closed (Dan [ap:CDRNX9] cut continuation) and writes nothing.
        capsys.readouterr()
        rc_closed = oc_steer.run(
            oc_steer.build_parser().parse_args(["--sid", "cc-primary-old-closed", "--writes", "--file", str(f_short)]),
            store=store,
            env=pri_env,
        )
        err_closed = capsys.readouterr().err
        assert rc_closed == oc_steer.EXIT_CLI_REFUSED
        assert "target_deleted" in err_closed
        assert "pending_d4_24" not in err_closed
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # Live CLI from Manager to open former primary delivers and prints status naming current primary.
        capsys.readouterr()
        rc_open = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--sid", "cc-primary-old-open", "--writes", "--key", "old-open", "--file", str(f_short)]
            ),
            store=store,
            env=pri_env,
        )
        assert rc_open == 0
        assert "status: current primary is cc-primary-cur" in capsys.readouterr().out
        assert Room.over(store).message_by_key("steer:cc-primary-cur:old-open")["ok"] is True
    finally:
        store.close()


def test_manager_admission_is_read_only_and_reads_no_workflowy_directory(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """11-s11:166 + Dan [ap:CDRNX9]: manager_admission works over Store.reader() with zero writes."""
    db_path = tmp_path / "u4_adm_ro.sqlite3"
    store = Store.open(db_path, create=True)
    state_schema.ensure(store)
    from engine.purge import schema as purge_schema
    purge_schema.ensure(store)
    try:
        pri_env = _seed_session(
            store, "cc-pri-ro", engine="claude", role="manager", seat="role:primary", seat_number=430, holds_seat=1
        )
        _seed_session(
            store,
            "cc-pri-ro-closed",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=429,
            holds_seat=0,
            deleted_at=1500.0,
        )
    finally:
        store.close()

    # Open strictly read-only Store.reader() — any accidental write raises sqlite3.OperationalError.
    reader = Store.reader(db_path)
    try:
        ro_room = Room.over(reader)
        assert oc_steer.manager_admission(ro_room, "cc-pri-ro", "cc-pri-ro") == (
            True, None, None, None, "deliver", False
        )
        assert oc_steer.manager_admission(ro_room, "cc-pri-ro", "cc-pri-ro-closed") == (
            False,
            "target_deleted",
            "session cc-pri-ro-closed is deleted; current primary is cc-pri-ro",
            "current",
            None,
            False,
        )
    finally:
        reader.close()

    # --dry-run on closed former primary refuses target_closed and writes zero rows.
    store2 = Store.open(db_path)
    try:
        f = _write_text(tmp_path, "dry.md", "Dry run check.")
        capsys.readouterr()
        rc = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--sid", "cc-pri-ro-closed", "--writes", "--dry-run", "--file", str(f)]
            ),
            store=store2,
            env=pri_env,
        )
        err_dry = capsys.readouterr().err
        assert rc == oc_steer.EXIT_CLI_REFUSED
        assert "target_deleted" in err_dry
        assert "pending_d4_24" not in err_dry
        assert store2.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store2.close()


def test_manager_admission_refuses_deleted_manager_rows(
    tmp_path: Path,
) -> None:
    """Only purged deletion makes a recorded Manager target unresumable."""
    store = _open_store(tmp_path)
    try:
        _seed_session(
            store, "cc-pri-cut", engine="claude", role="manager", seat="role:primary", seat_number=433, holds_seat=1
        )
        _seed_session(
            store,
            "cc-former-closed",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=432,
            holds_seat=0,
            deleted_at=1600.0,
        )
        _seed_session(
            store,
            "cc-sub-closed",
            engine="claude",
            role="manager_fork",
            deleted_at=1601.0,
        )
        _seed_session(store, "ses_worker_cut", role="worker")
        room = Room.over(store)

        # Manager caller targeting core-closed former primary -> target_closed (instead='current')
        assert oc_steer.manager_admission(room, "cc-pri-cut", "cc-former-closed", kind="writes") == (
            False,
            "target_deleted",
            "session cc-former-closed is deleted; current primary is cc-pri-cut",
            "current",
            None,
            False,
        )
        # Manager caller AND worker caller targeting core-closed non-primary -> target_closed (never pending_d4_24)
        for caller in ("cc-pri-cut", "ses_worker_cut"):
            assert oc_steer.manager_admission(room, caller, "cc-sub-closed", kind="asks") == (
                False,
                "target_deleted",
                "session cc-sub-closed is deleted",
                "current",
                None,
                False,
            )
    finally:
        store.close()


def test_manager_admission_takes_i3s_whole_caller_domain_attested_jobs_as_non_managers_and_the_tripwire_rule(
    tmp_path: Path,
) -> None:
    """11-s11:103,174: attested units never read as session rows; job:oc-tripwire gets 8000-char --asks cap."""
    store = _open_store(tmp_path)
    try:
        _seed_session(
            store, "cc-pri-tw", engine="claude", role="manager", seat="role:primary", seat_number=431, holds_seat=1
        )
        _seed_session(
            store, "cc-pri-tw-old", engine="claude", role="manager", seat="role:primary", seat_number=430, holds_seat=0
        )

        # Spy wrapper proving room.session() is NEVER called for attested job:*/app:* callers.
        real_room = Room.over(store)
        session_calls: list[str] = []

        class _SpyRoom:
            def seat(self, seat: str) -> dict:
                return real_room.seat(seat)

            def purge(self, sid: str) -> dict:
                return real_room.purge(sid)

            def session(self, sid: str, *, live: bool = True) -> dict:
                session_calls.append(sid)
                return real_room.session(sid, live=live)

        spy = _SpyRoom()

        # job:oc-tripwire (explicit attested_actor=True from I-3 attestation): --asks <= 8000 admitted.
        assert oc_steer.manager_admission(
            spy, "job:oc-tripwire", "role:primary", kind="asks", text_len=oc_steer.TRIPWIRE_CAP, attested_actor=True
        ) == (True, None, None, None, "deliver", False)
        assert oc_steer.manager_admission(
            spy, "job:oc-tripwire", "cc-pri-tw", kind="asks", text_len=2000, attested_actor=True
        ) == (True, None, None, None, "deliver", False)
        assert oc_steer.manager_admission(
            spy,
            "job:oc-tripwire",
            "role:primary",
            kind="asks",
            text_len=oc_steer.TRIPWIRE_CAP + 1,
            attested_actor=True,
        )[0:2] == (False, "too_long")
        assert oc_steer.manager_admission(
            spy, "job:oc-tripwire", "role:primary", kind="writes", text_len=10, attested_actor=True
        )[0:2] == (False, "non_manager_rules")
        assert oc_steer.manager_admission(
            spy, "job:oc-tripwire", "cc-pri-tw-old", kind="asks", text_len=10, attested_actor=True
        )[0:4] == (False, "no_longer_current", "cc-pri-tw-old is a former primary; current primary is cc-pri-tw", "current")

        # Other attested units (job:*, app:*) are non-Managers with MANAGER_CAP (1500) and --asks only.
        assert oc_steer.manager_admission(
            spy, "job:oc-upgrade-watch", "role:primary", kind="asks", text_len=oc_steer.MANAGER_CAP, attested_actor=True
        ) == (True, None, None, None, "deliver", False)
        assert oc_steer.manager_admission(
            spy,
            "job:oc-upgrade-watch",
            "role:primary",
            kind="asks",
            text_len=oc_steer.MANAGER_CAP + 1,
            attested_actor=True,
        )[0:2] == (False, "too_long")
        assert oc_steer.manager_admission(
            spy, "app:manager-app", "role:primary", kind="writes", text_len=10, attested_actor=True
        )[0:2] == (False, "non_manager_rules")

        # Attested unit ids were NEVER queried against Room.session() when attested_actor=True.
        assert all(not sid.startswith(("job:", "app:")) for sid in session_calls)

        # SkyView / CQ-M2-4 [ap:S64B06]: never infer attestation from id prefix when attested_actor=False.
        assert oc_steer.manager_admission(
            spy, "job:oc-tripwire", "role:primary", kind="asks", text_len=10, attested_actor=False
        )[0:2] == (False, "no_session_row")
    finally:
        store.close()


def test_manager_admission_is_the_callable_read_managers_calls(tmp_path: Path) -> None:
    """X-8 + CQ-M2-4 [ap:S64B06]: exact (room, caller_id, target) signature called directly by Unit 8 O2 oc_managers.py."""
    sig = inspect.signature(oc_steer.manager_admission)
    params = list(sig.parameters.values())
    assert [p.name for p in params[:3]] == ["room", "caller_id", "target"]
    assert all(p.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD for p in params[:3])
    assert [p.name for p in params[3:]] == ["kind", "text_len", "attested_actor"]
    assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in params[3:])
    assert sig.parameters["kind"].default == "asks"
    assert sig.parameters["text_len"].default is None
    assert sig.parameters["attested_actor"].default is False

    store = _open_store(tmp_path)
    try:
        _seed_session(
            store, "cc-pri-o2", engine="claude", role="manager", seat="role:primary", seat_number=432, holds_seat=1
        )
        _seed_session(store, "cc-fork-o2", engine="claude", role="manager_fork")
        room = Room.over(store)

        # Exact 3-arg call shape from oc_managers.py:608 for primary + open manager_fork targets.
        res_self = oc_steer.manager_admission(room, "cc-pri-o2", "cc-pri-o2")
        res_fork = oc_steer.manager_admission(room, "cc-pri-o2", "cc-fork-o2")
        res_fork_to_pri = oc_steer.manager_admission(room, "cc-fork-o2", "cc-pri-o2")
        assert len(res_self) == 6 and res_self[0] is True and res_self[4] == "deliver"
        assert len(res_fork) == 6 and res_fork[0] is True and res_fork[4] == "deliver"
        assert len(res_fork_to_pri) == 6 and res_fork_to_pri[0] is True and res_fork_to_pri[4] == "deliver"
    finally:
        store.close()


def test_steer_passes_wake_none_so_f6_x14_schedules_inbox_and_desk(tmp_path: Path) -> None:
    """WO 13 / F11: oc_steer passes wake=None so F6 X14 schedules role:inbox/role:desk on 5m ticks and others get 'now'."""
    import math
    import time

    src = Path(oc_steer.__file__).read_text(encoding="utf-8")
    assert 'wake="now" if emergency else None' in src
    assert "wake='now'" not in src

    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_x14_steer")
        _seed_session(
            store, "cc-x14-pri", engine="claude", role="manager", seat="role:primary", seat_number=435, holds_seat=1
        )
        _seed_session(store, "ses_x14_worker", role="worker")
        _seed_program(store, "[ap:PRGS14]")
        f = _write_text(tmp_path, "x14.md", "Scheduled steer wake check.")

        for key, cli in (
            ("s-bare", ["--manager", "--writes", "--key", "s-bare", "--file", str(f)]),
            ("s-inb", ["--manager", "inbox", "--writes", "--key", "s-inb", "--file", str(f)]),
            ("s-dsk", ["--manager", "desk", "--writes", "--key", "s-dsk", "--file", str(f)]),
        ):
            before = time.time()
            rc = oc_steer.run(oc_steer.build_parser().parse_args(cli), store=store, env=caller_env)
            after = time.time()
            assert rc == 0
            row = Room.over(store).message_by_key(f"steer:ses_x14_steer:{key}")["data"]
            assert row["wake"].startswith("at:"), row
            tick = int(row["wake"][3:])
            assert tick % 300 == 0
            lo = (int(math.floor(before)) // 300 + 1) * 300
            hi = (int(math.floor(after)) // 300 + 1) * 300
            assert lo <= tick <= hi

        for key, cli in (
            ("s-pri", ["--manager", "primary", "--asks", "--key", "s-pri", "--file", str(f)]),
            ("s-prg", ["[ap:PRGS14]", "--writes", "--key", "s-prg", "--file", str(f)]),
            ("s-sid", ["--sid", "ses_x14_worker", "--writes", "--key", "s-sid", "--file", str(f)]),
        ):
            rc = oc_steer.run(oc_steer.build_parser().parse_args(cli), store=store, env=caller_env)
            assert rc == 0
            row = Room.over(store).message_by_key(f"steer:ses_x14_steer:{key}")["data"]
            assert row["wake"] == "now", row
    finally:
        store.close()


def test_speak_as_desk_requires_hold_and_number_and_writes_no_reply_field(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """WO 14 / F12 (11-s11:103,174): --desk NNN and --allocator require I-3 holds (+ matching seat_number), zero reply field."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:PRGD14]", notes_ap="[ap:NOTESD]")
        worker_env = _seed_session(store, "ses_worker_f12", role="worker", socket="[ap:SOCKW1]")
        former_desk_env = _seed_session(
            store, "ses_desk_old", role="standing", seat="role:desk", seat_number=975, holds_seat=0, socket="[ap:SOCKD0]"
        )
        other_num_desk_env = _seed_session(
            store, "ses_desk_976", role="standing", seat="role:desk", seat_number=976, holds_seat=1, socket="[ap:SOCKD1]"
        )
        pri_same_num_env = _seed_session(
            store, "cc-pri-975", engine="claude", role="manager", seat="role:primary", seat_number=975, holds_seat=1
        )
        former_alloc_env = _seed_session(
            store, "ses_alloc_old", role="standing", seat="role:allocator", seat_number=1, holds_seat=0
        )
        held_alloc_env = _seed_session(
            store, "ses_alloc_cur", role="standing", seat="role:allocator", seat_number=2, holds_seat=1
        )
        f = _write_text(tmp_path, "desk_rule.md", "Proxy ruling on scope.")
        captures: list[tuple[str, str]] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            raise AssertionError("must not capture on speaker_not_held refusal")

        # 1. --desk 975 refused for worker, former desk 975 (holds_seat=0), desk 976 (wrong seat_number),
        #    and primary 975 (wrong seat) — including --dry-run and --record.
        for bad_env in (worker_env, former_desk_env, other_num_desk_env, pri_same_num_env):
            for extra in (["--record"], ["--dry-run"]):
                capsys.readouterr()
                args = oc_steer.build_parser().parse_args(
                    ["[ap:PRGD14]", "--desk", "975", "--rules", "--under", oc_steer.DESK_PERMISSION, *extra, "--file", str(f)]
                )
                rc = oc_steer.run(args, store=store, env=bad_env, capture=forbid_capture)
                assert rc == oc_steer.EXIT_CLI_REFUSED
                assert "speaker_not_held" in capsys.readouterr().err

        # 2. --allocator refused for worker, former allocator (holds_seat=0), and role:desk holder.
        for bad_env in (worker_env, former_alloc_env, other_num_desk_env):
            capsys.readouterr()
            args = oc_steer.build_parser().parse_args(
                ["--manager", "inbox", "--allocator", "--writes", "--record", "--file", str(f)]
            )
            rc = oc_steer.run(args, store=store, env=bad_env, capture=forbid_capture)
            assert rc == oc_steer.EXIT_CLI_REFUSED
            assert "speaker_not_held" in capsys.readouterr().err

        # 3. Mutually exclusive speaker flags refused before any store write.
        capsys.readouterr()
        rc_mix = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "inbox", "--desk", "976", "--allocator", "--writes", "--file", str(f)]
            ),
            store=store,
            env=other_num_desk_env,
            capture=forbid_capture,
        )
        assert rc_mix == oc_steer.EXIT_CLI_REFUSED
        assert "mutually exclusive" in capsys.readouterr().err

        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # 4. Held Desk-976 speaking as --desk 976 succeeds and writes Desk-976 label with ZERO reply field.
        rc_ok_desk = oc_steer.run(
            oc_steer.build_parser().parse_args(
                [
                    "[ap:PRGD14]",
                    "--desk",
                    "976",
                    "--rules",
                    "--under",
                    oc_steer.DESK_PERMISSION,
                    "--key",
                    "desk-ok",
                    "--file",
                    str(f),
                ]
            ),
            store=store,
            env=other_num_desk_env,
        )
        assert rc_ok_desk == 0
        desk_row = Room.over(store).message_by_key("steer:ses_desk_976:desk-ok")["data"]
        assert desk_row["body"].startswith(f"Desk-976 rules, under {oc_steer.DESK_PERMISSION}: ")
        assert "(from Desk-976, not Dan)" in desk_row["body"]
        assert "reply with" not in desk_row["body"]
        assert "oc.sh steer" not in desk_row["body"]

        # 5. Held role:allocator speaking as --allocator succeeds with Seat allocator label and ZERO reply field.
        rc_ok_alloc = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "inbox", "--allocator", "--writes", "--key", "alloc-ok", "--file", str(f)]
            ),
            store=store,
            env=held_alloc_env,
        )
        assert rc_ok_alloc == 0
        alloc_row = Room.over(store).message_by_key("steer:ses_alloc_cur:alloc-ok")["data"]
        assert alloc_row["body"].startswith("Seat allocator writes: ")
        assert "(from Seat allocator, not Dan)" in alloc_row["body"]
        assert "reply with" not in alloc_row["body"]
        assert "oc.sh steer" not in alloc_row["body"]
    finally:
        store.close()


def test_tripwire_enforces_job_identity_primary_target_asks_only_and_cap_unconditionally(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """WO 15 / F13: --tripwire strictly requires job:oc-tripwire, --asks, current role:primary, and <=8000 chars."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:PRGTW1]", notes_ap="[ap:NOTETW]")
        _seed_session(
            store, "cc-tw-pri-cur", engine="claude", role="manager", seat="role:primary", seat_number=440, holds_seat=1
        )
        _seed_session(
            store, "cc-tw-pri-old", engine="claude", role="manager", seat="role:primary", seat_number=439, holds_seat=0
        )
        worker_env = _seed_session(store, "ses_tw_worker", role="worker", socket="[ap:SOCKTW]")
        f_ok = _write_text(tmp_path, "tw_ok.md", "Tripwire halted agents.")
        f_cap = _write_text(tmp_path, "tw_cap.md", "T" * oc_steer.TRIPWIRE_CAP)
        f_over = _write_text(tmp_path, "tw_over.md", "T" * (oc_steer.TRIPWIRE_CAP + 1))
        captures: list[tuple[str, str]] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            raise AssertionError("must not capture on --tripwire refusal")

        # 1. Attested unit OTHER than job:oc-tripwire MUST be refused even with valid --manager primary --asks.
        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-upgrade-watch.service", acts=["own_failure", "notice"])
        capsys.readouterr()
        rc_other = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "primary", "--tripwire", "--asks", "--file", str(f_ok)]
            ),
            store=store,
            env={},
            capture=forbid_capture,
        )
        assert rc_other == oc_steer.EXIT_ATTENTION
        assert "unauthorized_tripwire" in capsys.readouterr().err

        # 2. Ordinary session caller (not attested) MUST be refused.
        _patch_attested_unit(
            monkeypatch,
            tmp_path,
            unit="oc-tripwire.service",
            acts=["own_failure", "notice"],
            cgroup_text="0::/user.slice/user-1000.slice/session-1.scope\n",
        )
        capsys.readouterr()
        rc_sess = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "primary", "--tripwire", "--asks", "--file", str(f_ok)]
            ),
            store=store,
            env=worker_env,
            capture=forbid_capture,
        )
        assert rc_sess == oc_steer.EXIT_ATTENTION
        assert "not_attested" in capsys.readouterr().err

        # Now attest strictly as job:oc-tripwire.
        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-tripwire.service", acts=["own_failure", "notice"])

        # 3. --rules and --writes refused unconditionally, including on program and --sid targets.
        for bad_cli in (
            ["--manager", "primary", "--tripwire", "--rules", "--file", str(f_ok)],
            ["--manager", "primary", "--tripwire", "--writes", "--file", str(f_ok)],
            ["[ap:PRGTW1]", "--tripwire", "--rules", "--file", str(f_ok)],
            ["[ap:PRGTW1]", "--tripwire", "--writes", "--file", str(f_ok)],
            ["--sid", "ses_tw_worker", "--tripwire", "--writes", "--file", str(f_ok)],
        ):
            capsys.readouterr()
            rc = oc_steer.run(
                oc_steer.build_parser().parse_args(bad_cli),
                store=store,
                env={},
                capture=forbid_capture,
            )
            assert rc == oc_steer.EXIT_CLI_REFUSED
            assert "non_manager_rules" in capsys.readouterr().err

        # 4. Non-primary targets (program, inbox, desk, worker --sid, former primary --sid) refused unconditionally.
        for bad_target_cli, expected_code in (
            (["[ap:PRGTW1]", "--tripwire", "--asks", "--record", "--file", str(f_ok)], "tripwire_target_not_primary"),
            (["--manager", "--tripwire", "--asks", "--file", str(f_ok)], "tripwire_target_not_primary"),
            (["--manager", "inbox", "--tripwire", "--asks", "--file", str(f_ok)], "tripwire_target_not_primary"),
            (["--manager", "desk", "--tripwire", "--asks", "--file", str(f_ok)], "tripwire_target_not_primary"),
            (["--sid", "ses_tw_worker", "--tripwire", "--asks", "--record", "--file", str(f_ok)], "no_longer_current"),
            (["--sid", "cc-tw-pri-old", "--tripwire", "--asks", "--file", str(f_ok)], "no_longer_current"),
        ):
            capsys.readouterr()
            rc = oc_steer.run(
                oc_steer.build_parser().parse_args(bad_target_cli),
                store=store,
                env={},
                capture=forbid_capture,
            )
            assert rc == oc_steer.EXIT_CLI_REFUSED
            assert expected_code in capsys.readouterr().err

        # 5. Over 8,000-char cap refused on both role:primary and current primary --sid.
        for over_cli in (
            ["--manager", "primary", "--tripwire", "--asks", "--file", str(f_over)],
            ["--sid", "cc-tw-pri-cur", "--tripwire", "--asks", "--file", str(f_over)],
        ):
            capsys.readouterr()
            rc = oc_steer.run(
                oc_steer.build_parser().parse_args(over_cli),
                store=store,
                env={},
                capture=forbid_capture,
            )
            assert rc == oc_steer.EXIT_CLI_REFUSED
            assert "too_long" in capsys.readouterr().err

        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # 6. Valid job:oc-tripwire --asks <= 8000 chars succeeds to role:primary AND to current primary --sid.
        for key, ok_cli, expected_to in (
            ("tw-seat", ["--manager", "primary", "--tripwire", "--asks", "--key", "tw-seat", "--file", str(f_cap)], "role:primary"),
            ("tw-sid", ["--sid", "cc-tw-pri-cur", "--tripwire", "--asks", "--key", "tw-sid", "--file", str(f_ok)], "cc-tw-pri-cur"),
        ):
            rc_ok = oc_steer.run(oc_steer.build_parser().parse_args(ok_cli), store=store, env={})
            assert rc_ok == 0
            row = Room.over(store).message_by_key(f"steer:job:oc-tripwire:{key}")["data"]
            assert row["sender"] == "job:oc-tripwire"
            assert row["to"] == expected_to
            assert row["kind"] == "ask"
            assert row["delivery"] == "steer"
            assert row["body"].startswith("Sentinel tripwire writes: ")
    finally:
        store.close()


def test_steer_g7_refuses_past_land_by_unless_force_context_and_warns_at_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """WO 17 / F15 (11-s11:174): oc_steer enforces G7 over real Room.session facts via oc_ask."""
    from engine.state import process as state_process

    fake_proc = tmp_path / "proc"
    (fake_proc / "7731").mkdir(parents=True, exist_ok=True)
    (fake_proc / "7731" / "stat").write_text("7731 (claude) S " + "0 " * 18 + "8831\n", encoding="utf-8")
    fake_boot = tmp_path / "boot_id"
    fake_boot.write_text("boot-test-1\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", fake_proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", fake_boot)

    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_g7_steer_caller")
        _seed_session(
            store,
            "cc-steer-g7-full",
            engine="claude",
            role="worker",
            socket="[ap:SOCKS7]",
            model="claude-opus-5-5",
            context_tokens=660_000,
            context_window=1_000_000,
            context_at=1797354000.0,
            pid=7731,
            pid_start=8831,
        )
        _seed_session(
            store,
            "cc-steer-g7-warn",
            engine="claude",
            role="worker",
            model="claude-opus-5-5",
            context_tokens=620_000,
            context_window=1_000_000,
            context_at=1797354000.0,
            pid=7731,
            pid_start=8831,
        )
        _seed_session(
            store,
            "agy-steer-g7-neon-worker",
            engine="antigravity",
            role="worker",
            model="antigravity/gemini-4-neon",
            context_tokens=480_000,
            context_window=1_048_576,
            context_at=1797354000.0,
            pid=7731,
            pid_start=8831,
        )
        _seed_session(
            store,
            "agy-steer-g7-neon-conductor",
            engine="antigravity",
            role="conductor",
            model="antigravity/gemini-4-neon",
            context_tokens=475_000,
            context_window=1_048_576,
            context_at=1797354000.0,
            pid=7731,
            pid_start=8831,
        )
        f = _write_text(tmp_path, "sg7.md", "Steer G7 test.")
        captures: list[str] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append(parent)
            raise AssertionError("must not capture when G7 refuses")

        # 1. Past its refusal line refuses exit 4 naming fill, context_at, refusal line, and --force-context
        capsys.readouterr()
        rc_ref = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--sid", "cc-steer-g7-full", "--writes", "--record", "--file", str(f)]
            ),
            store=store,
            env=caller_env,
            capture=forbid_capture,
        )
        err_ref = capsys.readouterr().err
        assert rc_ref == oc_steer.EXIT_ATTENTION
        assert "context_past_land_by" in err_ref
        assert "66%" in err_ref
        assert "660,000 / 1,000,000" in err_ref
        assert "2026-12-15T17:00:00Z" in err_ref
        assert "past its refusal line (65%)" in err_ref
        assert "land-by" not in err_ref
        assert "--force-context" in err_ref
        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # 2. --force-context overrides refusal, warns once citing the refusal line, and commits Mail.send
        capsys.readouterr()
        rc_force = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--sid", "cc-steer-g7-full", "--writes", "--force-context", "--key", "sg7-force", "--file", str(f)]
            ),
            store=store,
            env=caller_env,
        )
        out_force = capsys.readouterr().out
        assert rc_force == 0
        assert out_force.count("⚠️") == 1
        assert "66%" in out_force and "2026-12-15T17:00:00Z" in out_force and "--force-context" in out_force
        assert "65%" in out_force and "refusal line" in out_force and "land-by" not in out_force
        assert Room.over(store).message_by_key("steer:ses_g7_steer_caller:sg7-force")["ok"] is True

        # 3. At/past handoff warns once naming the handoff line and commits
        capsys.readouterr()
        rc_warn = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--sid", "cc-steer-g7-warn", "--writes", "--key", "sg7-warn", "--file", str(f)]
            ),
            store=store,
            env=caller_env,
        )
        out_warn = capsys.readouterr().out
        assert rc_warn == 0
        assert out_warn.count("⚠️") == 1
        assert "62%" in out_warn and "2026-12-15T17:00:00Z" in out_warn and "60%" in out_warn
        assert "handoff line" in out_warn
        assert Room.over(store).message_by_key("steer:ses_g7_steer_caller:sg7-warn")["ok"] is True

        # 4. Neon past its strong-landing line: null refuse warns only and the steer commits.
        for target_sid, tokens_text, key, pct in (
            ("agy-steer-g7-neon-worker", "480,000 / 500,000", "sg7-neon-w", "96%"),
            ("agy-steer-g7-neon-conductor", "475,000 / 500,000", "sg7-neon-c", "95%"),
        ):
            capsys.readouterr()
            rc_neon = oc_steer.run(
                oc_steer.build_parser().parse_args(
                    ["--sid", target_sid, "--writes", "--key", key, "--file", str(f)]
                ),
                store=store,
                env=caller_env,
            )
            captured_neon = capsys.readouterr()
            assert rc_neon == 0
            assert captured_neon.err == ""
            assert captured_neon.out.count("⚠️") == 1
            assert pct in captured_neon.out and tokens_text in captured_neon.out
            assert "95%" in captured_neon.out and "strong-landing line" in captured_neon.out
            assert "land-by" not in captured_neon.out
            assert "context_past_land_by" not in captured_neon.out and "context_past_land_by" not in captured_neon.err
            assert Room.over(store).message_by_key(f"steer:ses_g7_steer_caller:{key}")["ok"] is True
    finally:
        store.close()


def test_steer_g7_not_known_fill_sends_and_says_so(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO 17 / F15 (11-s11:174): not-known fill or profile sends anyway and prints what was not known."""
    import oc_client

    monkeypatch.setattr(oc_client, "oc_recent_messages", lambda _sid, *, n=20, type=None: [])
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_g7_nk_steer")
        _seed_session(store, "ses_steer_no_fill", engine="opencode", model="openai/gpt-6.1-sol")
        _seed_session(
            store,
            "agy-steer-no-prof",
            engine="antigravity",
            role="worker",
            model="claude-opus-5-5-unlisted-regex-only",
            context_tokens=900_000,
            context_window=1_000_000,
        )
        f = _write_text(tmp_path, "snk.md", "Not known G7 steer.")

        capsys.readouterr()
        rc1 = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--sid", "ses_steer_no_fill", "--writes", "--key", "snk-1", "--file", str(f)]
            ),
            store=store,
            env=caller_env,
        )
        out1 = capsys.readouterr().out
        assert rc1 == 0
        assert "not known" in out1 and ("no completed assistant message" in out1 or "live_context" in out1)
        assert Room.over(store).message_by_key("steer:ses_g7_nk_steer:snk-1")["ok"] is True

        capsys.readouterr()
        rc2 = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--sid", "agy-steer-no-prof", "--writes", "--key", "snk-2", "--file", str(f)]
            ),
            store=store,
            env=caller_env,
        )
        out2 = capsys.readouterr().out
        assert rc2 == 0
        assert "not known" in out2 and "context_profiles.json" in out2
        assert Room.over(store).message_by_key("steer:ses_g7_nk_steer:snk-2")["ok"] is True
    finally:
        store.close()


def test_steer_g7_calls_the_one_guard_body_in_oc_ask(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO 17 / F15 (11-s11:174): oc_steer delegates G7 directly to oc_ask.context_reading + oc_ask.context_guard."""
    import oc_ask

    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_g7_spy_caller")
        _seed_session(
            store,
            "cc-steer-g7-spy",
            engine="claude",
            role="worker",
            model="claude-opus-5-5",
            context_tokens=500_000,
            context_window=1_000_000,
            context_at=1797354000.0,
        )
        f = _write_text(tmp_path, "sspy.md", "Spy G7 delegation.")

        reading_calls: list[dict] = []
        guard_calls: list[tuple[str, dict | None, bool]] = []
        orig_reading = oc_ask.context_reading
        orig_guard = oc_ask.context_guard

        def spy_reading(*args, **kwargs):
            reading_calls.append(dict(kwargs))
            return orig_reading(*args, **kwargs)

        def spy_guard(sid, reading, *, force=False, out=print):
            guard_calls.append((sid, dict(reading) if isinstance(reading, dict) else reading, force))
            return orig_guard(sid, reading, force=force, out=out)

        monkeypatch.setattr(oc_ask, "context_reading", spy_reading)
        monkeypatch.setattr(oc_ask, "context_guard", spy_guard)

        rc = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--sid", "cc-steer-g7-spy", "--writes", "--key", "spy-ok", "--file", str(f)]
            ),
            store=store,
            env=caller_env,
        )
        assert rc == 0
        assert len(reading_calls) == 1
        assert reading_calls[0]["session"]["id"] == "cc-steer-g7-spy"
        assert reading_calls[0]["session"]["context_tokens"] == 500_000
        assert len(guard_calls) == 1
        assert guard_calls[0][0] == "cc-steer-g7-spy"
        assert guard_calls[0][1] is not None and guard_calls[0][1]["state"] == "ok"
        assert guard_calls[0][1]["refuse"] == 0.65
        assert guard_calls[0][1]["refusal_line"] == 0.65
        assert guard_calls[0][1]["profile_window"] is None
        assert guard_calls[0][1]["profile_name"] == "Claude Opus 5.5"
    finally:
        store.close()


def test_steer_about_writes_ref(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """M4 / D4-12: --about REF persists into messages.ref and queries newest-first via Room.messages(ref=...)."""
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_about_caller")
        f1 = _write_text(tmp_path, "a1.md", "First steer with about.")
        f2 = _write_text(tmp_path, "a2.md", "Second steer with same about.")

        rc1 = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "--writes", "--about", "DR-20261216-1", "--key", "ab-1", "--file", str(f1)]
            ),
            store=store,
            env=caller_env,
        )
        assert rc1 == 0
        rc2 = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "--writes", "--about", "DR-20261216-1", "--key", "ab-2", "--file", str(f2)]
            ),
            store=store,
            env=caller_env,
        )
        assert rc2 == 0

        room = Room.over(store)
        by_ref = room.messages(ref="DR-20261216-1")
        assert by_ref["ok"] is True
        assert [row["key"] for row in by_ref["items"]] == [
            "steer:ses_about_caller:ab-2",
            "steer:ses_about_caller:ab-1",
        ]
        assert all(row["ref"] == "DR-20261216-1" for row in by_ref["items"])

        # Blank --about is refused loudly with zero row written.
        capsys.readouterr()
        rc_bad = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "--writes", "--about", "   ", "--key", "ab-bad", "--file", str(f1)]
            ),
            store=store,
            env=caller_env,
        )
        assert rc_bad == oc_steer.EXIT_CLI_REFUSED
        assert "invalid_argument" in capsys.readouterr().err
        assert room.message_by_key("steer:ses_about_caller:ab-bad")["ok"] is False
    finally:
        store.close()


def test_manager_nnn_resolves_primary_by_seat_number_refusing_none(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """M4 / CQ-5: --manager NNN resolves via Room.seat_by_number('role:primary', NNN); NNN-x stays pending D4-24(b)."""
    store = _open_store(tmp_path)
    try:
        # Seed current primary 420, open former primary 419, core-closed former primary 418, and a worker.
        cur_env = _seed_session(
            store,
            "ses_mgr_420",
            role="manager",
            seat="role:primary",
            seat_number=420,
            holds_seat=1,
        )
        _seed_session(
            store,
            "ses_mgr_419",
            role="manager",
            seat="role:primary",
            seat_number=419,
            holds_seat=0,
        )
        _seed_session(
            store,
            "ses_mgr_418_closed",
            role="manager",
            seat="role:primary",
            seat_number=418,
            holds_seat=0,
            deleted_at=1700000000.0,
        )
        worker_env = _seed_session(store, "ses_worker_m4", role="worker")
        f = _write_text(tmp_path, "m4.md", "Manager target check.")
        room = Room.over(store)

        # 1. Worker -> --manager 420 (current primary) with --asks succeeds and targets ses_mgr_420.
        rc_cur = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "420", "--asks", "--key", "m4-cur", "--file", str(f)]
            ),
            store=store,
            env=worker_env,
        )
        assert rc_cur == 0
        m_cur = room.message_by_key("steer:ses_worker_m4:m4-cur")["data"]
        assert m_cur["to"] == "ses_mgr_420"

        # 2. Current primary -> --manager 419 (open former primary) admitted; worker -> --manager 419 refused no_longer_current.
        rc_former_mgr = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "419", "--writes", "--key", "m4-former-ok", "--file", str(f)]
            ),
            store=store,
            env=cur_env,
        )
        assert rc_former_mgr == 0
        assert room.message_by_key("steer:ses_mgr_420:m4-former-ok")["data"]["to"] == "ses_mgr_419"

        capsys.readouterr()
        rc_former_worker = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "419", "--asks", "--key", "m4-former-no", "--file", str(f)]
            ),
            store=store,
            env=worker_env,
        )
        assert rc_former_worker == oc_steer.EXIT_CLI_REFUSED
        assert "no_longer_current" in capsys.readouterr().err

        # 3. Core-closed former primary --manager 418 refuses target_closed (zero core-closed continuation per [ap:CDRNX9]).
        capsys.readouterr()
        rc_closed = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "418", "--writes", "--key", "m4-closed", "--file", str(f)]
            ),
            store=store,
            env=cur_env,
        )
        assert rc_closed == oc_steer.EXIT_CLI_REFUSED
        assert "target_deleted" in capsys.readouterr().err

        # 4. Absent number --manager 999 refuses not_found; --manager 0 refuses invalid_argument.
        capsys.readouterr()
        rc_missing = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "999", "--writes", "--key", "m4-missing", "--file", str(f)]
            ),
            store=store,
            env=cur_env,
        )
        assert rc_missing == oc_steer.EXIT_CLI_REFUSED
        assert "not_found" in capsys.readouterr().err

        capsys.readouterr()
        rc_zero = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "0", "--writes", "--key", "m4-zero", "--file", str(f)]
            ),
            store=store,
            env=cur_env,
        )
        assert rc_zero == oc_steer.EXIT_CLI_REFUSED
        assert "invalid_argument" in capsys.readouterr().err

        # 5. --manager NNN-x with no labelled manager_sub refuses no_session_labelled (pending_d4_24 is gone).
        capsys.readouterr()
        rc_sub = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "420-a", "--writes", "--file", str(f)]
            ),
            store=store,
            env=cur_env,
        )
        assert rc_sub == oc_steer.EXIT_CLI_REFUSED
        err_sub = capsys.readouterr().err
        assert "no_session_labelled" in err_sub
        assert "pending_d4_24" not in err_sub

    finally:
        store.close()


@pytest.mark.parametrize("sealed", [False, True])
def test_steer_resend_uses_one_room_producer_without_send_or_wait(tmp_path, monkeypatch, capsys, sealed):
    import oc_room

    with _open_store(tmp_path) as store:
        env = _seed_session(store, "ses_resend_sender")
        _seed_program(store, "[ap:RESEND]", lifecycle="sealed" if sealed else "open")
        mid = _seed_steer_resend_attempt(store)
        calls, statements = [], []
        producer = oc_room.resolve_mail

        def resolve(room, target, action, *, env=None):
            calls.append((target, action, env))
            return producer(room, target, action, env=env)

        def forbidden(*args, **kwargs):
            pytest.fail("Resend must not send, capture, freeze, sleep or wait for delivery")

        monkeypatch.setattr(oc_room, "resolve_mail", resolve)
        monkeypatch.setattr(Mail, "send", forbidden)
        monkeypatch.setattr(oc_steer, "observe_message", forbidden)
        args = oc_steer.build_parser().parse_args(["--resend", f"M-{mid}", "--wait", "--max", "60"])
        store.db.set_trace_callback(statements.append)
        assert oc_steer.run(args, store=store, env=env, capture=forbidden, freeze=forbidden, sleep=forbidden) == 0
        store.db.set_trace_callback(None)
        assert calls == [(f"M-{mid}", "resend", env)]
        assert sum(sql.upper().startswith("BEGIN IMMEDIATE") for sql in statements) == 1
        row = dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0])
        state, why = ("returned", "sealed") if sealed else ("waiting", None)
        assert row["state"] == state and row["returned_why"] == why and row["claims"] == 4
        for field in (
            "passed_to", "native_id", "generation", "claim_pid", "claim_start", "claim_boot",
            "rang_on", "marked_at", "refused_at", "refused_why", "replied_at", "reply_error",
        ):
            assert row[field] is None, field
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1
        output = capsys.readouterr()
        assert output.err == ""
        assert output.out.strip() == f"M-{mid} · resend · {state} · returned why {why or 'none'}"


def _seed_steer_resend_attempt(store, *, state="not known", engine="opencode"):
    _seed_session(store, "resend_target", engine=engine, program="[ap:RESEND]", generation=1)
    with store.write("state") as tx:
        if engine == "claude":
            tx.execute("UPDATE sessions SET row = 'RESEARCH.explain' WHERE id = 'resend_target'")
        return tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, wake, delivery, created_at, state, claims,
                passed_to, native_id, generation, claim_pid, claim_start, claim_boot,
                rang_on, marked_at, refused_at, refused_why, replied_at, reply_error
            ) VALUES (
                'resend-attempt', 'steer', 'ses_resend_sender', 'program:[ap:RESEND]',
                'An uncertain steer.', 'now', 'steer', 100.0, ?, 4,
                'resend_target', 'native-1', 1, 123, 456, 'private-boot',
                'time', 101.0, 102.0, 'Earlier refusal', 103.0, 'Lost reply'
            )""",
            (state,),
        ).lastrowid


@pytest.mark.parametrize(
    "case, code",
    [
        ("anonymous", "no_identity"), ("outsider", "no_authority"),
        ("waiting", "invalid_state"), ("missing", "not_found"), ("bad_id", "invalid_argument"),
        ("antigravity", "generation_held_neon_not_known"),
    ],
)
def test_steer_resend_preserves_named_core_refusals(tmp_path, capsys, case, code):
    with _open_store(tmp_path) as store:
        env = _seed_session(store, "ses_resend_sender")
        other = _seed_session(store, "ses_resend_other")
        _seed_program(store, "[ap:RESEND]")
        mid = _seed_steer_resend_attempt(
            store,
            state="waiting" if case == "waiting" else "not known",
            engine=case if case in ("antigravity", "claude") else "opencode",
        )
        before = dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0])
        target = "bad" if case == "bad_id" else ("M-99999" if case == "missing" else f"M-{mid}")
        caller = {} if case == "anonymous" else (other if case == "outsider" else env)
        args = oc_steer.build_parser().parse_args(["--resend", target])
        assert oc_steer.run(args, store=store, env=caller) != 0
        output = capsys.readouterr()
        assert output.out == "" and output.err.startswith(f"REFUSED: {code}: ")
        assert dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0]) == before


def test_steer_new_send_still_requires_file(tmp_path, capsys):
    with _open_store(tmp_path) as store:
        env = _seed_session(store, "ses_missing_body")
        args = oc_steer.build_parser().parse_args(["--manager", "--writes"])
        assert oc_steer.run(args, store=store, env=env) == oc_steer.EXIT_CLI_REFUSED
        assert "--file must not be empty" in capsys.readouterr().err
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0


def test_manager_nnn_x_resolves_open_sub_refuses_closed_missing_and_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """so-r20 item 3 (A1): --manager NNN-x pages Room.sessions_by_parent(P, role='manager_sub') to exhaustion."""
    store = _open_store(tmp_path)
    try:
        pri_420_env = _seed_session(
            store,
            "cc-pri-420",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=420,
            holds_seat=1,
        )
        _seed_session(
            store,
            "cc-pri-007",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=7,
            holds_seat=0,
        )
        _seed_session(
            store,
            "cc-sub-420-a",
            engine="claude",
            role="manager_sub",
            parent="cc-pri-420",
            label="420-a",
            socket="[ap:SUB420A]",
        )
        _seed_session(
            store,
            "cc-sub-420-b-closed",
            engine="claude",
            role="manager_sub",
            parent="cc-pri-420",
            label="420-b",
            deleted_at=1700000000.0,
        )
        # Closed row followed by an open row carrying the same label: open row wins.
        _seed_session(
            store,
            "cc-sub-420-c-0old",
            engine="claude",
            role="manager_sub",
            parent="cc-pri-420",
            label="420-c",
            deleted_at=1700000001.0,
        )
        _seed_session(
            store,
            "cc-sub-420-c-1new",
            engine="claude",
            role="manager_sub",
            parent="cc-pri-420",
            label="420-c",
        )
        # A manager_fork with a matching label MUST NOT be resolved by --manager NNN-x.
        _seed_session(
            store,
            "cc-fork-420-f",
            engine="claude",
            role="manager_fork",
            parent="cc-pri-420",
            label="420-f",
        )
        _seed_session(
            store,
            "cc-sub-007-a",
            engine="claude",
            role="manager_sub",
            parent="cc-pri-007",
            label="007-a",
        )

        f = _write_text(tmp_path, "sub.md", "Sub-session steer.")
        room = Room.over(store)

        # 1. Open manager_sub resolves (case-insensitive letter + zero-padded NNN).
        for key, target_arg, expected_to in (
            ("sub-a", "420-a", "cc-sub-420-a"),
            ("sub-A", "420-A", "cc-sub-420-a"),
            ("sub-c", "420-c", "cc-sub-420-c-1new"),
            ("sub-7a", "7-a", "cc-sub-007-a"),
            ("sub-007A", "007-A", "cc-sub-007-a"),
        ):
            rc = oc_steer.run(
                oc_steer.build_parser().parse_args(
                    ["--manager", target_arg, "--writes", "--key", key, "--file", str(f)]
                ),
                store=store,
                env=pri_420_env,
            )
            assert rc == 0
            row = room.message_by_key(f"steer:cc-pri-420:{key}")["data"]
            assert row["to"] == expected_to

        # 2. Only closed row carries label -> target_closed (no continuation, [ap:CDRNX9]).
        capsys.readouterr()
        rc_closed = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "420-b", "--writes", "--key", "sub-closed", "--file", str(f)]
            ),
            store=store,
            env=pri_420_env,
        )
        assert rc_closed == oc_steer.EXIT_CLI_REFUSED
        assert "target_deleted" in capsys.readouterr().err
        assert room.message_by_key("steer:cc-pri-420:sub-closed")["ok"] is False

        # 3. No manager_sub carries label (including when only a manager_fork carries it) -> no_session_labelled.
        for bad_lbl in ("420-z", "420-f"):
            capsys.readouterr()
            rc_miss = oc_steer.run(
                oc_steer.build_parser().parse_args(
                    ["--manager", bad_lbl, "--writes", "--key", f"miss-{bad_lbl}", "--file", str(f)]
                ),
                store=store,
                env=pri_420_env,
            )
            assert rc_miss == oc_steer.EXIT_CLI_REFUSED
            assert "no_session_labelled" in capsys.readouterr().err

        # 4. Same primary refusals as --manager NNN: absent primary -> not_found; 0 -> invalid_argument.
        capsys.readouterr()
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "999-a", "--writes", "--file", str(f)]),
            store=store,
            env=pri_420_env,
        ) == oc_steer.EXIT_CLI_REFUSED
        assert "not_found" in capsys.readouterr().err

        capsys.readouterr()
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "0-a", "--writes", "--file", str(f)]),
            store=store,
            env=pri_420_env,
        ) == oc_steer.EXIT_CLI_REFUSED
        assert "invalid_argument" in capsys.readouterr().err

        # 5. Multi-page exhaustion across >200 manager_sub children finds target on page 2.
        for idx in range(205):
            _seed_session(
                store,
                f"cc-sub-pg-{idx:04d}",
                engine="claude",
                role="manager_sub",
                parent="cc-pri-420",
                label="420-z" if idx == 204 else None,
            )
        rc_pg = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "420-z", "--writes", "--key", "sub-page-2", "--file", str(f)]
            ),
            store=store,
            env=pri_420_env,
        )
        assert rc_pg == 0
        assert room.message_by_key("steer:cc-pri-420:sub-page-2")["data"]["to"] == "cc-sub-pg-0204"

        # 6. Missing or stalled cursor fails loudly with named error cursor_stalled.
        args_z = oc_steer.build_parser().parse_args(["--manager", "420-z", "--writes", "--file", str(f)])
        stalled_room = Room.over(store)
        monkeypatch.setattr(
            stalled_room,
            "sessions_by_parent",
            lambda *_a, **_kw: {"ok": True, "items": [], "has_more": True, "next_cursor": "stuck-cursor"},
        )
        to_st, sess_st, err_st = oc_steer._resolve_target(args_z, stalled_room)
        assert to_st is None and sess_st is None
        assert err_st is not None and err_st.startswith("cursor_stalled:")

        monkeypatch.setattr(
            stalled_room,
            "sessions_by_parent",
            lambda *_a, **_kw: {"ok": True, "items": [], "has_more": True, "next_cursor": None},
        )
        to_none, sess_none, err_none = oc_steer._resolve_target(args_z, stalled_room)
        assert to_none is None and sess_none is None
        assert err_none is not None and err_none.startswith("cursor_stalled:")
    finally:
        store.close()


def test_manager_sub_caller_is_manager_and_manager_fork_stays_non_manager(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """so-r20 item 3 (A1 / D4-24 (b)): manager_sub callers have Manager authority; manager_fork stays non-Manager."""
    store = _open_store(tmp_path)
    try:
        _seed_session(
            store,
            "cc-pri-420",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=420,
            holds_seat=1,
        )
        _seed_session(
            store,
            "cc-pri-419",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=419,
            holds_seat=0,
        )
        _seed_session(
            store,
            "cc-pri-418-closed",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=418,
            holds_seat=0,
            deleted_at=1700000000.0,
        )
        sub_a_env = _seed_session(
            store,
            "cc-sub-420-a",
            engine="claude",
            role="manager_sub",
            parent="cc-pri-420",
            label="420-a",
        )
        _seed_session(
            store,
            "cc-sub-420-b",
            engine="claude",
            role="manager_sub",
            parent="cc-pri-420",
            label="420-b",
        )
        _seed_session(
            store,
            "cc-sub-420-c-closed",
            engine="claude",
            role="manager_sub",
            parent="cc-pri-420",
            label="420-c",
            deleted_at=1700000005.0,
        )
        fork_env = _seed_session(
            store,
            "cc-fork-420-1",
            engine="claude",
            role="manager_fork",
            parent="cc-pri-420",
        )
        worker_env = _seed_session(store, "ses_worker_sub_1", role="worker")

        room = Room.over(store)
        f_short = _write_text(tmp_path, "short_sub.md", "Short message.")
        f_long = _write_text(tmp_path, "long_sub.md", "L" * (oc_steer.MANAGER_CAP + 50))

        # 1. manager_sub caller has Manager authority in manager_admission (non-asks, > MANAGER_CAP, former primary, other sub, self).
        assert oc_steer.manager_admission(
            room, "cc-sub-420-a", "role:primary", kind="writes", text_len=oc_steer.MANAGER_CAP + 50
        ) == (True, None, None, None, "deliver", False)
        assert oc_steer.manager_admission(
            room, "cc-sub-420-a", "cc-pri-420", kind="rules", text_len=oc_steer.MANAGER_CAP + 50
        ) == (True, None, None, None, "deliver", False)
        assert oc_steer.manager_admission(room, "cc-sub-420-a", "cc-pri-419", kind="writes") == (
            True, None, "status: current primary is cc-pri-420", None, "deliver", False
        )
        assert oc_steer.manager_admission(
            room, "cc-sub-420-a", "cc-sub-420-b", kind="writes", text_len=oc_steer.MANAGER_CAP + 50
        ) == (True, None, None, None, "deliver", False)
        assert oc_steer.manager_admission(room, "cc-sub-420-a", "cc-sub-420-a", kind="writes") == (
            True, None, None, None, "deliver", False
        )
        assert oc_steer.manager_admission(room, "cc-sub-420-a", "cc-sub-420-c-closed", kind="writes")[0:2] == (
            False, "target_deleted"
        )
        assert oc_steer.manager_admission(room, "cc-sub-420-a", "cc-pri-418-closed", kind="writes")[0:2] == (
            False, "target_deleted"
        )

        # Live CLI: manager_sub sends non-asks (> MANAGER_CAP) to primary, former primary, another sub-session, and self.
        for key, cli, expected_to in (
            ("sub-to-pri", ["--manager", "primary", "--writes", "--key", "sub-to-pri", "--file", str(f_long)], "role:primary"),
            ("sub-to-420", ["--manager", "420", "--rules", "--key", "sub-to-420", "--file", str(f_long)], "cc-pri-420"),
            ("sub-to-419", ["--manager", "419", "--writes", "--key", "sub-to-419", "--file", str(f_short)], "cc-pri-419"),
            ("sub-to-420b", ["--manager", "420-b", "--writes", "--key", "sub-to-420b", "--file", str(f_long)], "cc-sub-420-b"),
            ("sub-to-self", ["--manager", "420-a", "--writes", "--key", "sub-to-self", "--file", str(f_short)], "cc-sub-420-a"),
        ):
            rc = oc_steer.run(oc_steer.build_parser().parse_args(cli), store=store, env=sub_a_env)
            assert rc == 0
            row = room.message_by_key(f"steer:cc-sub-420-a:{key}")["data"]
            assert row["to"] == expected_to

        # Live CLI: --sid targeting closed manager_sub refuses target_closed via manager_admission.
        capsys.readouterr()
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--sid", "cc-sub-420-c-closed", "--writes", "--file", str(f_short)]),
            store=store,
            env=sub_a_env,
        ) == oc_steer.EXIT_CLI_REFUSED
        assert "target_deleted" in capsys.readouterr().err

        # 2. manager_fork stays strictly non-Manager (SE-SO-09 (iii)) against primary AND manager_sub targets.
        for target_arg in ("role:primary", "cc-pri-420", "cc-sub-420-a"):
            assert oc_steer.manager_admission(room, "cc-fork-420-1", target_arg, kind="writes")[0:2] == (
                False, "non_manager_rules"
            )
            assert oc_steer.manager_admission(room, "cc-fork-420-1", target_arg, kind="rules")[0:2] == (
                False, "non_manager_rules"
            )
            assert oc_steer.manager_admission(
                room, "cc-fork-420-1", target_arg, kind="asks", text_len=oc_steer.MANAGER_CAP + 1
            )[0:2] == (False, "too_long")
            assert oc_steer.manager_admission(
                room, "cc-fork-420-1", target_arg, kind="asks", text_len=oc_steer.MANAGER_CAP
            ) == (True, None, None, None, "deliver", False)
        assert oc_steer.manager_admission(room, "cc-fork-420-1", "cc-pri-419", kind="asks")[0:2] == (
            False, "no_longer_current"
        )
        assert oc_steer.manager_admission(room, "cc-fork-420-1", "cc-sub-420-c-closed", kind="asks")[0:2] == (
            False, "target_deleted"
        )

        # Live CLI: manager_fork and worker targeting --manager 420-a must go through manager_admission.
        for caller_env, caller_sid in ((fork_env, "cc-fork-420-1"), (worker_env, "ses_worker_sub_1")):
            capsys.readouterr()
            assert oc_steer.run(
                oc_steer.build_parser().parse_args(["--manager", "420-a", "--writes", "--file", str(f_short)]),
                store=store,
                env=caller_env,
            ) == oc_steer.EXIT_CLI_REFUSED
            assert "non_manager_rules" in capsys.readouterr().err

            capsys.readouterr()
            assert oc_steer.run(
                oc_steer.build_parser().parse_args(["--manager", "420-a", "--asks", "--file", str(f_long)]),
                store=store,
                env=caller_env,
            ) == oc_steer.EXIT_CLI_REFUSED
            assert "too_long" in capsys.readouterr().err

            rc_ask = oc_steer.run(
                oc_steer.build_parser().parse_args(
                    ["--manager", "420-a", "--asks", "--key", f"ask-sub-{caller_sid}", "--file", str(f_short)]
                ),
                store=store,
                env=caller_env,
            )
            assert rc_ask == 0
            assert room.message_by_key(f"steer:{caller_sid}:ask-sub-{caller_sid}")["data"]["to"] == "cc-sub-420-a"

        # 3. job:oc-tripwire still refused on manager_sub targets (current primary only).
        assert oc_steer.manager_admission(
            room, "job:oc-tripwire", "cc-sub-420-a", kind="asks", text_len=10, attested_actor=True
        )[0:2] == (False, "no_longer_current")
    finally:
        store.close()


def test_no_reply_notice_to_manager_records_in_desk_without_waking_stopped_sender(tmp_path, monkeypatch):
    """[ap:H6RANV] §7: message intent, not sender lifecycle, determines the answer obligation."""
    import math
    import time

    import oc_client
    import oc_room
    from engine.desk import Desk
    from engine.msg import worker as msg_worker
    from engine.state import sessions

    store = _open_store(tmp_path)
    try:
        opt_env = _seed_session(store, "ses_opt_onceover")
        pri_env = _seed_session(
            store, "cc-pri-461", engine="claude", role="manager",
            seat="role:primary", seat_number=461, holds_seat=1,
        )
        inbox_env = _seed_session(store, "ses_notice_inbox", role="inbox", seat="role:inbox", holds_seat=1)
        desk_env = _seed_session(store, "ses_notice_desk", role="desk", seat="role:desk", holds_seat=1)
        room = Room.over(store)
        desk = Desk(store)
        body_file = _write_text(tmp_path, "notice.md", "The once-over is complete; no answer is needed.")
        first, _ = Mail(store).send(
            key="notice-proof-input", kind="steer", to="ses_opt_onceover",
            body="Run the once-over.", env=pri_env,
        )

        def mark_passed(mid, holder, seq):
            # Delivery is fixture setup; every send, relay, run and ruling uses its production owner.
            with store.write("state") as tx:
                tx.execute(
                    "UPDATE messages SET state = 'passed', passed_to = ?, passed_seq = ?, "
                    "passed_at = 1100.0 WHERE id = ?", (holder, seq, mid),
                )

        mark_passed(first["id"], "ses_opt_onceover", 1)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET close_on_done = 1 WHERE id = 'ses_opt_onceover'")

        rows = {}
        for key, selector in (("onceover-1", []), ("onceover-pri", ["primary"])):
            before = time.time()
            rc = oc_steer.run(
                oc_steer.build_parser().parse_args(
                    ["--manager", *selector, "--notice", "--key", key, "--file", str(body_file)]
                ), store=store, env=opt_env,
            )
            after = time.time()
            assert rc == 0
            row = room.message_by_key(f"steer:ses_opt_onceover:{key}")["data"]
            rows[key] = row
            assert row["kind"] == "notice" and row["delivery"] == "steer"
            assert row["body"].startswith("session ses_opt_onceover writes: ")
            assert row["body"].endswith("(from session ses_opt_onceover, not Dan)")
            if selector:
                assert row["to"] == "role:primary" and row["wake"] == "now"
            else:
                assert row["to"] == "role:inbox"
                due = float(row["wake"].removeprefix("at:"))
                assert math.floor(before / 300) * 300 + 300 <= due <= math.floor(after / 300) * 300 + 300

        notice = rows["onceover-1"]
        # The otherwise identical genuine question remains answerable after a clean stop.
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "--asks", "--key", "onceover-question", "--file", str(body_file)]
            ), store=store, env=opt_env,
        ) == 0
        ask = room.message_by_key("steer:ses_opt_onceover:onceover-question")["data"]
        assert ask["kind"] == "ask"
        sessions.stop(store, caller="ses_opt_onceover", covers=first["id"], kind="done", close=True, env=opt_env)
        stopped = room.session("ses_opt_onceover", live=False)["data"]
        assert stopped["live_state"] == "stopped" and stopped["stop_kind"] == "done"
        assert stopped["purge_state"] is None

        assert "Answer this ask by running:" not in msg_worker.compose_delivered_text(notice, notice)
        assert "Answer this ask by running:" in msg_worker.compose_delivered_text(ask, ask)
        unanswered = oc_room._mail_asks_unanswered(room, {"to": "role:inbox"}, {"limit": 100, "cursor": None})
        assert unanswered["ok"]
        assert notice["id"] not in {r["id"] for r in unanswered["items"]}
        assert ask["id"] in {r["id"] for r in unanswered["items"]}
        obligation = room.ask_obligation(notice["id"])
        assert not obligation["ok"] and obligation["code"] == "invalid_argument"
        assert "not_an_ask" in obligation["message"]

        mark_passed(notice["id"], "ses_notice_inbox", 1)
        mark_passed(ask["id"], "ses_notice_inbox", 2)
        relay = desk.record_inbox_relay(
            "role:desk", [notice["id"], ask["id"]], key="rel-1", env=inbox_env,
        )
        mark_passed(relay["relay_message_id"], "ses_notice_desk", 1)
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_notice_run"})
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))
        run_id = "DK-20261221-000461"
        started = desk.start_run(
            "ses_notice_desk", [relay["relay_message_id"]], run_id=run_id,
            engine="opencode", requested_model="openai/gpt-6-sol", env=desk_env,
            catalog={"models": {"openai/gpt-6-sol": {"family": "openai"}}, "rules": {}},
        )
        run_env = {"OPENCODE_SESSION_ID": started["desk_session"]}

        def payload(mid):
            return {
                "item": f"M-{mid}", "outcome": "decided", "title": "Once-over recorded",
                "question": "What should happen next?", "waiting": {"what": "nothing", "critical": False},
                "gate1": {"hard_to_reverse": False, "surprising_without_context": False,
                          "real_tradeoff": False, "why": "Routine visibility report."},
                "undoable": True, "ruling": "Recorded the completed once-over.",
                "notes": [{"n": 1, "basis": "fact", "load_bearing": True,
                           "q": "What did the sender report?", "a": "The once-over is complete.",
                           "pointer": f"room:mail:M-{mid}"}],
            }

        notice_payload = payload(notice["id"])
        with pytest.raises(StateRefused) as exc:
            desk.commit_ruling(run_id, notice["id"], notice_payload, deliver="answer", env=run_env)
        assert exc.value.code == "not_an_ask"
        count = store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"]
        ruling, sent, created = desk.commit_ruling(
            run_id, notice["id"], notice_payload, deliver="recorded", answer_found=None, env=run_env,
        )
        assert created is True and sent is None
        assert all(ruling[field] is None for field in ("answer_message_id", "found_answer_id", "ruling_message_id"))
        retry, retry_sent, retry_created = desk.commit_ruling(
            run_id, notice["id"], notice_payload, deliver="recorded", answer_found=None, env=run_env,
        )
        assert retry["id"] == ruling["id"] and retry_created is False and retry_sent is None
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == count
        assert room.session("ses_opt_onceover", live=False)["data"]["live_state"] == "stopped"
        assert room.messages(to="ses_opt_onceover", state="waiting")["items"] == []

        # [ap:40QKKD] rev 5 §5.2: an unpurged stopped asker still must receive its answer.
        with pytest.raises(StateRefused) as exc:
            desk.commit_ruling(run_id, ask["id"], payload(ask["id"]), deliver="recorded", env=run_env)
        assert exc.value.code == "answer_not_found"
        _, answer, answer_created = desk.commit_ruling(
            run_id, ask["id"], payload(ask["id"]), deliver="answer", env=run_env,
        )
        assert answer_created is True and answer["kind"] == "answer"
        assert answer["to"] == "ses_opt_onceover" and answer["reply_to"] == ask["id"]
        assert answer["state"] == "waiting" and answer["wake"] == "now"
    finally:
        store.close()


@pytest.mark.parametrize("target", ["role:primary", "ses_notice_sub"])
def test_notice_admission_keeps_non_manager_caps_and_ruling_refusals(tmp_path, target):
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_notice_primary", role="manager", seat="role:primary", holds_seat=1)
        _seed_session(store, "ses_notice_sub", role="manager_sub", parent="ses_notice_primary")
        _seed_session(store, "ses_notice_worker")
        room = Room.over(store)
        assert oc_steer.manager_admission(
            room, "ses_notice_worker", target, kind="notice", text_len=oc_steer.MANAGER_CAP,
        ) == (True, None, None, None, "deliver", False)
        assert oc_steer.manager_admission(
            room, "ses_notice_worker", target, kind="notice", text_len=oc_steer.MANAGER_CAP + 1,
        )[:2] == (False, "too_long")
        for kind in ("rules", "writes"):
            assert oc_steer.manager_admission(
                room, "ses_notice_worker", target, kind=kind, text_len=20,
            )[:2] == (False, "non_manager_rules")
        assert oc_steer.manager_admission(
            room, "ses_notice_primary", target, kind="notice", text_len=9000,
        )[0] is True
    finally:
        store.close()


def test_notice_cli_preserves_routes_caps_and_rules_only_options(tmp_path, capsys):
    store = _open_store(tmp_path)
    try:
        env = _seed_session(store, "ses_notice_cli")
        _seed_session(store, "ses_notice_cli_primary", role="manager", seat="role:primary", holds_seat=1)
        _seed_session(store, "ses_notice_cli_sub", role="manager_sub", parent="ses_notice_cli_primary")
        f = _write_text(tmp_path, "cli-notice.md", "A one-way report.")
        for route in (["--manager"], ["--manager", "desk"], ["--manager", "primary"], ["--sid", "ses_notice_cli_sub"]):
            assert oc_steer.run(
                oc_steer.build_parser().parse_args([*route, "--notice", "--file", str(f)]), store=store, env=env,
            ) == 0
        for flag in ("--rules", "--writes"):
            assert oc_steer.run(
                oc_steer.build_parser().parse_args(["--manager", "primary", flag, "--file", str(f)]),
                store=store, env=env,
            ) == oc_steer.EXIT_CLI_REFUSED
            assert "non_manager_rules" in capsys.readouterr().err
        f.write_text("x" * 1501, encoding="utf-8")
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "primary", "--notice", "--file", str(f)]),
            store=store, env=env,
        ) == oc_steer.EXIT_CLI_REFUSED
        assert "too_long" in capsys.readouterr().err
        for flag in ("--under", "--follow-up"):
            assert oc_steer.run(
                oc_steer.build_parser().parse_args(
                    ["--manager", "primary", "--notice", flag, "[ap:NOTICE]", "--file", str(f)]
                ), store=store, env=env,
            ) == oc_steer.EXIT_CLI_REFUSED
            assert f"{flag} requires --rules" in capsys.readouterr().err
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE seat = 'role:primary'")
        for route in ([], ["inbox"], ["desk"]):
            assert oc_steer.run(
                oc_steer.build_parser().parse_args(["--manager", *route, "--notice", "--file", str(f)]),
                store=store, env=env,
            ) == 0
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(["--manager", "primary", "--notice", "--file", str(f)]),
            store=store, env=env,
        ) == oc_steer.EXIT_ATTENTION
        assert "no_primary_holder" in capsys.readouterr().err
    finally:
        store.close()


def test_tripwire_notice_uses_existing_attestation_target_and_cap(tmp_path, monkeypatch, capsys):
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_tripwire_notice_primary", role="manager", seat="role:primary", holds_seat=1)
        _seed_session(store, "ses_tripwire_notice_sub", role="manager_sub")
        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-tripwire.service", acts=["notice"])
        f = _write_text(tmp_path, "tripwire-notice.md", "x" * oc_steer.TRIPWIRE_CAP)
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "primary", "--tripwire", "--notice", "--key", "tw-notice", "--file", str(f)]
            ), store=store, env={},
        ) == 0
        row = Room.over(store).message_by_key("steer:job:oc-tripwire:tw-notice")["data"]
        assert row["kind"] == "notice" and row["to"] == "role:primary"
        assert row["body"].startswith("Sentinel tripwire writes: ")
        f.write_text("x" * (oc_steer.TRIPWIRE_CAP + 1), encoding="utf-8")
        assert oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "primary", "--tripwire", "--notice", "--file", str(f)]
            ), store=store, env={},
        ) == oc_steer.EXIT_CLI_REFUSED
        assert "too_long" in capsys.readouterr().err
        f.write_text("A short alert.", encoding="utf-8")
        for route in (["--manager"], ["--manager", "desk"], ["--sid", "ses_tripwire_notice_sub"]):
            assert oc_steer.run(
                oc_steer.build_parser().parse_args([*route, "--tripwire", "--notice", "--file", str(f)]),
                store=store, env={},
            ) == oc_steer.EXIT_CLI_REFUSED
        assert oc_steer.manager_admission(
            Room.over(store), "job:oc-tripwire", "role:primary", kind="notice",
            text_len=20, attested_actor=False,
        )[:2] == (False, "no_session_row")
    finally:
        store.close()


def test_no_reply_callers_use_notice_and_keep_genuine_questions():
    import oc_optimizer
    import oc_standing

    root = Path(__file__).resolve().parents[1]
    for rel in ("agents/memory/fleet-optimizer.md", "agents/memory/engine-daily.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "oc.sh steer --manager --notice" in text
        assert "oc.sh steer --manager --asks" not in text
    prompt = oc_optimizer.compose_prompt(
        program="[ap:NOTICE]", records={}, since=None, until=1000, digest_path="digest.json",
        previous=None, allocator=None, closed=[], note=None, mode="clock",
    )
    assert "oc.sh steer --manager --notice" in prompt
    assert "oc.sh steer --manager --asks" not in prompt
    assert "--notice" in oc_standing.CHECK_IN_BODY
    reference = (root / "docs/REFERENCE.md").read_text(encoding="utf-8")
    assert "oc.sh steer --manager --tripwire --notice --file F" in reference
    doctrine = (root / "agents/memory/desk.md").read_text(encoding="utf-8")
    assert "kind='notice'" in doctrine and "omit `--answer-found`" in doctrine
    assert "oc.sh steer --manager --asks" in oc_steer.RELAY_CLOSE


def test_p23_answer_routes_by_recorded_seat_and_carries_across_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P23 ([ap:40QKKD] rev 8 §11): seated answers route to recorded sessions.seat, carry across handoffs with footer, honor stand-down & sealed returns."""
    from engine.msg.worker import pass_one
    from engine.operations.store import stand_down_standing_seat
    from engine.state import seat_write_modules, sessions as state_sessions

    store = _open_store(tmp_path)
    try:
        mail = Mail(store, clock=lambda: 1200.0)
        _seed_program(store, "[ap:P23H]", lifecycle="open")
        _seed_program(store, "[ap:P23SEAL]", lifecycle="sealed")
        pri_env = _seed_session(store, "ses_pri", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
        inbox_env = _seed_session(store, "ses_inb", role="inbox", seat="role:inbox", seat_number=1, holds_seat=1)
        desk_env = _seed_session(store, "ses_dsk", role="desk", seat="role:desk", seat_number=1, holds_seat=1)
        alloc_env = _seed_session(store, "ses_alc", role="allocator", seat="role:allocator", seat_number=1, holds_seat=1)
        c2_env = _seed_session(store, "ses_c2", role="conductor", program="[ap:P23H]")
        _seed_session(store, "ses_c3", role="conductor", program="[ap:P23H]")
        with store.write(seat_write_modules()) as tx:
            boot_c2 = state_sessions.seat(
                tx,
                seat="program:[ap:P23H]",
                session="ses_c2",
                expect_holder=None,
                number=1,
                first_input={"key": "p23h:c2:boot", "kind": "steer", "sender": "ses_pri", "body": "boot c2", "delivery": "steer"},
                caller="ses_pri",
                env=pri_env,
                now=1195.0,
            )
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'ses_c2', passed_seq = 1, passed_at = 1196.0 WHERE id = ?",
                (boot_c2["seat_input"],),
            )
            tx.execute("UPDATE sessions SET covered_seq = 1 WHERE id = 'ses_c2'")
        sealed_c_env = _seed_session(store, "ses_c_seal", role="conductor", program="[ap:P23SEAL]", seat="program:[ap:P23SEAL]", seat_number=1, holds_seat=1)
        worker_env = _seed_session(store, "ses_unseated_w", role="worker")

        # 1. Active Conductor ask -> answer commits with to='program:[ap:P23H]', delivers uncovered to ses_c2,
        #    then handoff to ses_c3 carries the answer with 'Answer to ask M-<id>' footer preserved.
        ask_h, _ = mail.send(kind="ask", body="Need ruling", key="p23h:ask", to="role:primary", env=c2_env)
        ans_h, created_h = mail.send(kind="answer", reply_to=ask_h["id"], body="Proceed", env=pri_env)
        assert created_h is True
        assert ans_h["to"] == "program:[ap:P23H]"
        assert ans_h["key"] == f"answer:{ask_h['id']}"

        delivered_bodies: list[str] = []

        def _capture_oc_prompt(sid: str, text: str, delivery: Any = None, *, id: Any = None) -> tuple[int, dict[str, Any]]:
            delivered_bodies.append(f"{sid}::{text}")
            return 200, {"id": id or f"nat-{len(delivered_bodies)}"}

        p1 = pass_one(
            store, ans_h["id"], halt_lock_path=tmp_path / "no-halt.lock", opencode_prompt=_capture_oc_prompt,
            read_proc=lambda *_a, **_kw: "alive",
            capture_self_witness=lambda _c: {"pid": 100, "pid_start": 1, "boot_id": "b1"},
            catalog={"models": {}, "rules": {}}, clock=lambda: 1205.0,
        )
        assert p1["outcome"] == "passed", p1
        assert Room.over(store).message(ans_h["id"])["data"]["passed_to"] == "ses_c2"

        with store.write(seat_write_modules()) as tx:
            swap = state_sessions.seat(
                tx,
                seat="program:[ap:P23H]",
                session="ses_c3",
                expect_holder="ses_c2",
                first_input={"key": "p23h:c3:boot", "kind": "steer", "sender": "ses_pri", "body": "boot c3", "delivery": "steer"},
                caller="ses_pri",
                env=pri_env,
                handoff_close_outgoing=True,
                now=1210.0,
            )
        carried_answers = [c for c in swap["carries"] if c["carry_of"] == ans_h["id"]]
        assert len(carried_answers) == 1
        carry_row = carried_answers[0]
        assert carry_row["to"] == "program:[ap:P23H]"

        # Pass ses_c3's boot seat_input first (FIFO seat_input gate), then pass carried answer.
        p_boot = pass_one(
            store, swap["seat_input"], halt_lock_path=tmp_path / "no-halt.lock", opencode_prompt=_capture_oc_prompt,
            read_proc=lambda *_a, **_kw: "alive",
            capture_self_witness=lambda _c: {"pid": 100, "pid_start": 1, "boot_id": "b1"},
            catalog={"models": {}, "rules": {}}, clock=lambda: 1212.0,
        )
        assert p_boot["outcome"] == "passed", p_boot
        p2 = pass_one(
            store, carry_row["id"], halt_lock_path=tmp_path / "no-halt.lock", opencode_prompt=_capture_oc_prompt,
            read_proc=lambda *_a, **_kw: "alive",
            capture_self_witness=lambda _c: {"pid": 100, "pid_start": 1, "boot_id": "b1"},
            catalog={"models": {}, "rules": {}}, clock=lambda: 1215.0,
        )
        assert p2["outcome"] == "passed", p2
        assert Room.over(store).message(carry_row["id"])["data"]["passed_to"] == "ses_c3"
        assert any(
            line.startswith("ses_c3::") and f"Answer to ask M-{ask_h['id']} (kind=answer · reply_to=M-{ask_h['id']})" in line
            for line in delivered_bodies
        )

        # 2. Standing-seat asks route to role:inbox|desk|allocator and honor Room.stood_down.
        for label, s_env, expected_seat in (
            ("inbox", inbox_env, "role:inbox"),
            ("desk", desk_env, "role:desk"),
            ("alloc", alloc_env, "role:allocator"),
        ):
            q, _ = mail.send(kind="ask", body=f"q {label}", key=f"p23h:st:{label}", to="role:primary", env=s_env)
            a, _ = mail.send(kind="answer", reply_to=q["id"], body=f"a {label}", env=pri_env)
            assert a["to"] == expected_seat

        # Stand down role:inbox -> answer addressed to role:inbox is held stood_down.
        stand_down_standing_seat(store, seat="role:inbox", expected_holder="ses_inb", caller="ses_pri", env=pri_env, now=1220.0)
        q_sd, _ = mail.send(kind="ask", body="q sd", key="p23h:st:sd", to="role:primary", env=inbox_env)
        a_sd, _ = mail.send(kind="answer", reply_to=q_sd["id"], body="a sd", env=pri_env)
        assert a_sd["to"] == "role:inbox"
        p_sd = pass_one(
            store, a_sd["id"], halt_lock_path=tmp_path / "no-halt.lock", opencode_prompt=_capture_oc_prompt,
            read_proc=lambda *_a, **_kw: "alive",
            capture_self_witness=lambda _c: {"pid": 100, "pid_start": 1, "boot_id": "b1"},
            catalog={"models": {}, "rules": {}}, clock=lambda: 1225.0,
        )
        assert p_sd["outcome"] == "not_admitted" and p_sd["reason"] == "stood_down"

        # 3. Primary ask routes answer to role:primary.
        q_pri, _ = mail.send(kind="ask", body="q pri", key="p23h:pri", to="role:allocator", env=pri_env)
        a_pri, _ = mail.send(kind="answer", reply_to=q_pri["id"], body="a pri", env=alloc_env)
        assert a_pri["to"] == "role:primary"

        # 4. Sealed-program ask returns returned_why='sealed' (never misroutes to role:primary).
        q_seal, _ = mail.send(kind="ask", body="q seal", key="p23h:seal", to="role:primary", env=sealed_c_env)
        a_seal, _ = mail.send(kind="answer", reply_to=q_seal["id"], body="a seal", env=pri_env)
        assert a_seal["to"] == "program:[ap:P23SEAL]"
        assert a_seal["state"] == "returned"
        assert a_seal["returned_why"] == "sealed"

        # 5. Unseated worker ask keeps exact to == sender; job:* ask still refuses no_reply_address.
        q_w, _ = mail.send(kind="ask", body="q w", key="p23h:w", to="role:primary", env=worker_env)
        a_w, _ = mail.send(kind="answer", reply_to=q_w["id"], body="a w", env=pri_env)
        assert a_w["to"] == "ses_unseated_w"

        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-tripwire.service", acts=["notice"])
        q_job, _ = mail.send(
            kind="ask", body="q job", key="p23h:job", to="role:primary", attested_actor=True, act="notice", env={}
        )
        with pytest.raises(StateRefused) as err_job:
            mail.send(kind="answer", reply_to=q_job["id"], body="a job", env=pri_env)
        assert err_job.value.code == "no_reply_address"
    finally:
        store.close()


def test_steer_asks_record_stays_unfrozen_and_room_answer_appends_uncontested(
    tmp_path: Path,
) -> None:
    """Defect B ([ap:MTAN2E] rev 2): steer --asks --record never freezes at send; room answer appends uncontested."""
    import oc_room

    store = _open_store(tmp_path)
    try:
        mgr_env = _seed_session(
            store,
            "ses_mgr_askrec",
            engine="opencode",
            role="manager",
            seat="role:primary",
            seat_number=468,
            holds_seat=1,
            socket="[ap:MGRSCK]",
        )
        caller_env = _seed_session(store, "ses_worker_askrec", engine="opencode", role="worker", socket="[ap:WRKSCK]")
        ask_file = _write_text(tmp_path, "ask.md", "Can we proceed with step 19?")
        write_file = _write_text(tmp_path, "write.md", "Status update for inbox.")
        notice_file = _write_text(tmp_path, "notice.md", "Heads-up notice to primary.")
        ans1_file = _write_text(tmp_path, "ans1.md", "Yes, proceed with step 19.")
        ans2_file = _write_text(tmp_path, "ans2.md", "Confirmed again after revision.")

        captures: list[tuple[str, str, str]] = []
        frozen_handles: set[str] = set()
        freeze_calls: list[tuple[str, str, str]] = []
        appends: list[tuple[str, str]] = []
        handles = iter(["[ap:RECASK]", "[ap:RECWRT]", "[ap:RECNTC]"])

        def fake_capture(parent: str, title: str, body: str) -> str:
            ap = next(handles)
            captures.append((ap, parent, title))
            return ap

        def fake_freeze(record_ap: str, basis_ref: str, by: str) -> None:
            frozen_handles.add(record_ap)
            freeze_calls.append((record_ap, basis_ref, by))

        class _FakeWF:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def call(self, family: str, verb: str, params: dict) -> dict:
                assert (family, verb) == ("node", "append_note")
                handle = params["node_handle"]
                if handle in frozen_handles:
                    return {"success": False, "error": "target_frozen"}
                appends.append((handle, params["text"]))
                return {"success": True}

        # 1. --asks --record must NOT freeze; --writes --record and --notice --record MUST freeze.
        rc_ask = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "primary", "--asks", "--record", "--socket", "[ap:EX0001]", "--key", "ask-rec-1", "--file", str(ask_file)]
            ),
            store=store,
            env=caller_env,
            capture=fake_capture,
            freeze=fake_freeze,
        )
        rc_write = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "inbox", "--writes", "--record", "--socket", "[ap:EX0001]", "--key", "wrt-rec-1", "--file", str(write_file)]
            ),
            store=store,
            env=caller_env,
            capture=fake_capture,
            freeze=fake_freeze,
        )
        rc_notice = oc_steer.run(
            oc_steer.build_parser().parse_args(
                ["--manager", "primary", "--notice", "--record", "--socket", "[ap:EX0001]", "--key", "ntc-rec-1", "--file", str(notice_file)]
            ),
            store=store,
            env=caller_env,
            capture=fake_capture,
            freeze=fake_freeze,
        )
        assert (rc_ask, rc_write, rc_notice) == (0, 0, 0)

        room = Room.over(store)
        ask_row = room.message_by_key("steer:ses_worker_askrec:ask-rec-1")["data"]
        wrt_row = room.message_by_key("steer:ses_worker_askrec:wrt-rec-1")["data"]
        ntc_row = room.message_by_key("steer:ses_worker_askrec:ntc-rec-1")["data"]
        assert ask_row["kind"] == "ask" and ask_row["record"] == "[ap:RECASK]"
        assert wrt_row["kind"] == "steer" and wrt_row["record"] == "[ap:RECWRT]"
        assert ntc_row["kind"] == "notice" and ntc_row["record"] == "[ap:RECNTC]"

        assert "[ap:RECASK]" not in frozen_handles
        assert freeze_calls == [
            ("[ap:RECWRT]", f"M-{wrt_row['id']}", "ses_worker_askrec"),
            ("[ap:RECNTC]", f"M-{ntc_row['id']}", "ses_worker_askrec"),
        ]

        # 2. oc_room._mail_answer appends initial and follow-up answers cleanly with zero target_frozen refusal.
        ans1 = oc_room._mail_answer(
            room, {"target": f"M-{ask_row['id']}", "file": str(ans1_file)}, env=mgr_env, wf_factory=_FakeWF
        )
        assert ans1["ok"] is True
        assert ans1["data"]["display"] == {"record": "[ap:RECASK]", "appended": True}
        assert "[ap:RECASK]" not in frozen_handles

        ans2 = oc_room._mail_answer(
            room, {"target": f"M-{ask_row['id']}", "file": str(ans2_file)}, env=mgr_env, wf_factory=_FakeWF
        )
        assert ans2["ok"] is True
        assert ans2["data"]["display"] == {"record": "[ap:RECASK]", "appended": True}
        assert len(appends) == 2
        assert appends[0][0] == "[ap:RECASK]" and f"## Answer (M-{ans1['data']['id']})" in appends[0][1]
        assert appends[1][0] == "[ap:RECASK]" and f"## Answer (M-{ans2['data']['id']})" in appends[1][1]
    finally:
        store.close()
