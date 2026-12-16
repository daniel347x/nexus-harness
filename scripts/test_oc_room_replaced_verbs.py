"""Destination 2 oc_room.py replaced-verb tests (P1 + U2-P7 + U2-P10 + U2-P17 + U2-P18 locked IDs)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import oc_room
from engine.alloc import schema as alloc_schema
from engine.desk import schema as desk_schema
from engine.prog import cards as prog_cards
from engine.purge import schema as purge_schema
from engine.state import schema as state_schema
from engine.store import Store


def _make_store(tmp_path: Path, name: str = "room.sqlite3", *, with_alloc: bool = True, with_cards: bool = True):
    db_path = tmp_path / name
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        purge_schema.ensure(store)
        desk_schema.ensure(store)
        if with_alloc:
            alloc_schema.ensure(store)
        if with_cards:
            prog_cards.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:PRG100]', NULL, 'Test Program', 'open', '[]', 100.0, 'engine')"
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_mgr_1', 'opencode', 'manager', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 'role:primary', 1, 1, 0, 'freestanding', 0, 100.0
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_alloc_1', 'opencode', 'allocator', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 'role:allocator', 1, 1, 0, 'freestanding', 0, 100.0
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_worker_1', 'opencode', 'worker', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, '[ap:PRG100]', NULL, NULL, 0, 0, 'program', 1, 101.0
                )"""
            )
    return db_path


def test_relay_and_boom_run_lines_print_process():
    for process_value in ("alive", "gone", "not known"):
        relay_answer = {
            "ok": True,
            "as_of": 1700000000.0,
            "coverage": {"relay": "ok"},
            "stale": [],
            "data": {
                "series": "[ap:REL001]",
                "state": "running",
                "owner_process": process_value,
                "stop_generation": "v1",
            },
        }
        relay_lines = oc_room.present(relay_answer, "relay").splitlines()
        assert relay_lines, "relay printer produced no lines"
        assert f"owner {process_value}" in relay_lines[0]
        assert "not live" not in relay_lines[0] and "owner live" not in relay_lines[0]

        boom_run_answer = {
            "ok": True,
            "as_of": 1700000000.0,
            "coverage": {"prog": "ok"},
            "stale": [],
            "data": {
                "run_id": "run-1",
                "program": "[ap:BOOM01]",
                "state": "gathering",
                "publication_state": "pending",
                "owner_process": process_value,
                "waiter_process_counts": {"alive": 2, "gone": 1, "not known": 3},
                "gatherer_state": "running",
                "writer_state": "none",
                "config_model": "m",
                "config_effort": "high",
            },
        }
        boom_lines = oc_room.present(boom_run_answer, "boom-run").splitlines()
        assert boom_lines, "boom-run printer produced no lines"
        assert f"owner {process_value} · waiters alive 2 · gone 1 · not known 3" in boom_lines[0]
        assert "not live" not in boom_lines[0] and "owner live" not in boom_lines[0]

    boom_missing = {
        "ok": True,
        "as_of": 1700000000.0,
        "coverage": {"prog": "ok"},
        "stale": [],
        "data": {
            "run_id": "run-2",
            "program": "[ap:BOOM01]",
            "state": "gathering",
            "publication_state": "pending",
            "owner_process": "not known",
        },
    }
    missing_lines = oc_room.present(boom_missing, "boom-run").splitlines()
    assert "owner not known · waiters alive ? · gone ? · not known ?" in missing_lines[0]


def test_no_actor_argument_or_default(tmp_path: Path, capsys):
    src = Path(oc_room.__file__).read_text(encoding="utf-8")
    for forbidden in ('or "operator"', 'or "Dan"', 'or "cli"', "--actor", "--authority", "--owner-kind", "--by"):
        assert forbidden not in src, f"forbidden self-declaration or default found: {forbidden}"

    db_path = _make_store(tmp_path)
    msg_file = tmp_path / "msg.txt"
    msg_file.write_text("hello", encoding="utf-8")

    # Self-declaration flags refused by parser (exit 2).
    for argv in (
        ["send", "--to", "role:primary", "--kind", "notice", "--file", str(msg_file), "--actor", "manager"],
        ["send", "--to", "role:primary", "--kind", "notice", "--file", str(msg_file), "--authority", "dan"],
        ["send", "--to", "role:primary", "--kind", "notice", "--file", str(msg_file), "--sender", "manager"],
        ["pause", "[ap:PRG100]", "--by", "Dan"],
        ["seal", "[ap:PRG100]", "--by", "oc_room"],
        ["reopen", "[ap:PRG100]", "--by", "oc_room"],
        ["withdraw", "M-1", "--by", "manager"],
        ["allocator", "holds", "set", "[ap:PRG100]", "--release-kind", "manual", "--owner-kind", "dan"],
    ):
        rc = oc_room.main([*argv, "--db", str(db_path), "--json"], env={})
        out = json.loads(capsys.readouterr().out)
        assert rc == 2 and out["error"]["code"] == "invalid_argument"

    # Unauthenticated write acts refuse no_identity (exit 3), never falling back to a default actor.
    for argv in (
        ["send", "--to", "role:primary", "--kind", "notice", "--file", str(msg_file)],
        ["pause", "[ap:PRG100]"],
        ["seal", "[ap:PRG100]"],
        ["reopen", "[ap:PRG100]"],
        ["close", "ses_worker_1"],
        ["card", "set", "[ap:PRG100]", "--purpose-text", "x"],
    ):
        rc = oc_room.main([*argv, "--db", str(db_path), "--json"], env={})
        out = json.loads(capsys.readouterr().out)
        assert rc == 3 and out["ok"] is False and out["error"]["code"] == "no_identity"


def test_cut_arguments_refused(tmp_path: Path, capsys):
    db_path = _make_store(tmp_path)
    for argv in (
        ["program", "[ap:PRG100]", "--sessions"],
        ["program", "[ap:PRG100]", "--include-history"],
        ["program", "[ap:PRG100]", "--running"],
        ["program", "[ap:PRG100]", "--baton"],
        ["programs", "--status", "running"],
        ["card", "list", "--kind", "full"],
        ["card", "set", "[ap:PRG100]", "--kind", "full"],
        ["seal", "[ap:PRG100]", "--preview"],
        ["seal", "[ap:PRG100]", "--outcome", "completed"],
        ["close", "ses_worker_1", "--mode", "force"],
        ["boom", "[ap:PRG100]", "--include-questions"],
        ["allocator", "ladders", "set", "impl", "--company-facing", "quick-haiku55-high"],
        ["allocator", "ladders", "set", "impl", "--no-chinese"],
        ["allocator", "directive", "commit", "[ap:PRG100]", "--verb", "run", "--expect-version", "0", "--why", "w", "--dry-run"],
    ):
        rc = oc_room.main([*argv, "--db", str(db_path), "--json"], env={"OPENCODE_SESSION_ID": "ses_mgr_1"})
        out = json.loads(capsys.readouterr().out)
        assert rc == 2 and out["error"]["code"] == "invalid_argument", (argv, rc, out)


def test_absent_table_refuses_unknown_coverage(tmp_path: Path, capsys):
    src = Path(oc_room.__file__).read_text(encoding="utf-8")
    assert "sqlite_master" not in src and "_has_table" not in src and "_alloc_table" not in src

    # Store with ONLY state schema (alloc_queue and prog_cards tables absent).
    db_path = _make_store(tmp_path, name="state_only.sqlite3", with_alloc=False, with_cards=False)
    for argv in (
        ["allocator", "queue", "list"],
        ["allocator", "export-mirrors", "--dry-run"],
        ["cards"],
        ["marks"],
    ):
        rc = oc_room.main([*argv, "--db", str(db_path), "--json"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 5 and out["ok"] is False and out["error"]["code"] == "unknown_coverage", (argv, rc, out)


def test_program_meta_writes_declared_columns_only(tmp_path: Path, capsys):
    db_path = _make_store(tmp_path)
    env = {"OPENCODE_SESSION_ID": "ses_mgr_1"}

    # Mutually exclusive flags refused.
    rc_both = oc_room.main(
        ["program-meta", "set", "[ap:PRG100]", "--kind", "full", "--exclusions", "deepseek", "--db", str(db_path), "--json"],
        env=env,
    )
    assert rc_both == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

    # Legacy Meta flags refused.
    rc_legacy = oc_room.main(
        ["program-meta", "set", "[ap:PRG100]", "--sensitivity-class", "standard", "--db", str(db_path), "--json"],
        env=env,
    )
    assert rc_legacy == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

    # Each declared column writes cleanly alone.
    assert oc_room.main(["program-meta", "set", "[ap:PRG100]", "--kind", "full", "--db", str(db_path), "--json"], env=env) == 0
    assert json.loads(capsys.readouterr().out)["data"]["kind"] == "full"

    assert oc_room.main(
        ["program-meta", "set", "[ap:PRG100]", "--exclusions", "rule:no_chinese,deepseek", "--db", str(db_path), "--json"],
        env=env,
    ) == 0
    assert json.loads(capsys.readouterr().out)["data"]["excluded_families"] == ["rule:no_chinese", "deepseek"]

    assert oc_room.main(
        ["program-meta", "set", "[ap:PRG100]", "--export-opt-out", "true", "--db", str(db_path), "--json"],
        env=env,
    ) == 0
    assert json.loads(capsys.readouterr().out)["data"]["export_opt_out"] == 1


def test_deleted_verbs_gone(tmp_path: Path, capsys):
    db_path = _make_store(tmp_path)
    deleted = (
        ["me"],
        ["resolve", "role:primary"],
        ["holder", "[ap:PRG100]"],
        ["tenures", "[ap:PRG100]"],
        ["socket", "[ap:SCK100]"],
        ["turns", "ses_mgr_1"],
        ["changes"],
        ["health"],
        ["closes"],
        ["typed-migrate", "--dry-run"],
        ["tenure", "bind", "role:primary", "ses_mgr_1"],
        ["hand-over", "primary", "--to", "ses_mgr_1"],
        ["bookkeeping", "journals", "[ap:PRG100]"],
        ["mail-census"],
        ["mail-import-cutover", "--dry-run"],
        ["mail-cutover-status"],
        ["active-refs"],
        ["bookkeeping-rows", "[ap:PRG100]"],
        ["ledger", "[ap:PRG100]"],
        ["prog", "seals"],
        ["prog", "seal-queue"],
        ["prog", "migrate", "--dry-run"],
        ["mark", "import-legacy", "--dry-run"],
        ["mark", "parity"],
        ["cards", "migrate", "--dry-run"],
        ["fork", "import-inflight", "--dry-run"],
        ["policy", "set", "[ap:PRG100]"],
        ["allocator", "set", "[ap:PRG100]"],
        ["allocator", "import-legacy"],
        ["allocator", "import-w6"],
        ["allocator", "report"],
        ["allocator", "actuation", "list"],
        ["allocator", "price-run", "list"],
        ["allocator", "replay"],
        ["allocator", "reclaim-artifacts"],
        ["allocator", "spikes", "mark-started", "sp1"],
        ["allocator", "directive", "withdraw", "dir1"],
    )
    for argv in deleted:
        rc = oc_room.main([*argv, "--db", str(db_path), "--json"], env={"OPENCODE_SESSION_ID": "ses_mgr_1"})
        out = json.loads(capsys.readouterr().out)
        assert rc == 2 and out["error"]["code"] == "invalid_argument", (argv, rc, out)


def test_hold_decide_batch_leg_verbs_gone(tmp_path: Path, capsys):
    db_path = _make_store(tmp_path)
    for argv in (
        ["hold", "ses_worker_1", "--ref", "r1"],
        ["release-hold", "ses_worker_1", "--ref", "r1"],
        ["holds", "[ap:PRG100]"],
        ["decisions"],
        ["decision", "D-1"],
        ["decide", "open", "--asker", "a", "--decider", "dan"],
        ["batch", "settle"],
        ["leg", "land", "[ap:SCK100]", "--status", "done", "--outcome", "done"],
        ["leg", "reopen", "[ap:SCK100]", "--expected-seq", "1"],
    ):
        rc = oc_room.main([*argv, "--db", str(db_path), "--json"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 2 and out["error"]["code"] == "invalid_argument", (argv, rc, out)


def test_answer_narrowed_to_message_and_file(tmp_path: Path, capsys):
    db_path = _make_store(tmp_path)
    ask_file = tmp_path / "ask.txt"
    ask_file.write_text("Question?", encoding="utf-8")
    ans_file = tmp_path / "ans.txt"
    ans_file.write_text("Answer body.", encoding="utf-8")

    # Retired flags on answer refused (exit 2).
    for extra in (
        ["--decision", "take"],
        ["--authority", "dan"],
        ["--actor", "manager"],
        ["--sender-class", "standing_role"],
        ["--author-kind", "agent_steer"],
        ["--key", "k1"],
    ):
        rc = oc_room.main(["answer", "M-1", "--file", str(ans_file), *extra, "--db", str(db_path), "--json"])
        assert rc == 2 and json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

    # Send an ask carrying a record AP, then answer it with a failing fake Workflowy client:
    # the answer MUST commit and return ok: True while logging display failure loudly to stderr.
    rc_ask = oc_room.main(
        [
            "send", "--to", "role:primary", "--kind", "ask", "--about", "[ap:REC123]",
            "--key", "ask-k1", "--file", str(ask_file), "--db", str(db_path), "--json",
        ],
        env={"OPENCODE_SESSION_ID": "ses_worker_1"},
    )
    assert rc_ask == 0
    ask_id = json.loads(capsys.readouterr().out)["data"]["id"]

    class _FailingWF:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def call(self, *a, **kw):
            raise RuntimeError("workflowy offline")

    rc_ans = oc_room.main(
        ["answer", f"M-{ask_id}", "--file", str(ans_file), "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
        wf_factory=_FailingWF,
    )
    captured = capsys.readouterr()
    assert rc_ans == 0
    ans_payload = json.loads(captured.out)
    assert ans_payload["ok"] is True
    assert ans_payload["data"]["key"] == f"answer:{ask_id}"
    assert ans_payload["data"]["display"]["appended"] is False
    assert "workflowy offline" in captured.err

    # Rerun returns the stored row unchanged (idempotent key answer:<root>).
    class _OkWF:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def call(self, family, verb, params):
            return {"success": True, "params": params}

    rc_rerun = oc_room.main(
        ["answer", f"M-{ask_id}", "--file", str(ans_file), "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
        wf_factory=_OkWF,
    )
    assert rc_rerun == 0
    rerun_payload = json.loads(capsys.readouterr().out)
    assert rerun_payload["data"]["id"] == ans_payload["data"]["id"]
    assert rerun_payload["data"]["created"] is False
    assert rerun_payload["data"]["display"]["appended"] is True


def test_session_json_for_the_context_plugin(tmp_path: Path, capsys):
    db_path = _make_store(tmp_path)
    rc = oc_room.main(["session", "ses_worker_1", "--json", "--index-only", "--db", str(db_path)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    data = payload["data"]
    for key in (
        "id", "engine", "role", "row", "program", "socket", "parent", "model",
        "generation", "login", "login_dir", "process", "turn", "context_tokens",
        "context_window", "context_at", "shows", "close_requested_at", "stop_kind",
        "stopped_at", "covered_seq",
    ):
        assert key in data, f"missing key {key!r}"
    assert data["id"] == "ses_worker_1"
    assert data["row"] is None
    assert data["login"] is None
    assert data["context_tokens"] is None


def test_allocator_verbs_map_to_their_acts(tmp_path: Path, capsys):
    db_path = _make_store(tmp_path)
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr_1"}
    alloc_env = {"OPENCODE_SESSION_ID": "ses_alloc_1"}

    # Queue set / get / list
    rc_q = oc_room.main(
        [
            "allocator", "queue", "set", "[ap:PRG100]", "--class", "important", "--care", "careful",
            "--words", "Test", "--db", str(db_path), "--json",
        ],
        env=mgr_env,
    )
    assert rc_q == 0
    assert json.loads(capsys.readouterr().out)["items"][0]["program"] == "[ap:PRG100]"

    # Holds set / check / lift (owner_seat derived from I-3 seat, no --owner-kind)
    rc_h = oc_room.main(
        [
            "allocator", "holds", "set", "[ap:PRG100]", "--release-kind", "manual",
            "--reason", "waiting", "--db", str(db_path), "--json",
        ],
        env=mgr_env,
    )
    assert rc_h == 0
    holds_items = json.loads(capsys.readouterr().out)["items"]
    assert holds_items[0]["owner_seat"] == "role:primary"
    hold_id = holds_items[0]["hold_id"]

    rc_chk = oc_room.main(["allocator", "holds", "check", "[ap:PRG100]", "--db", str(db_path), "--json"])
    assert rc_chk == 0 and json.loads(capsys.readouterr().out)["data"]["held"] is True

    rc_lift = oc_room.main(
        ["allocator", "holds", "lift", hold_id, "--reason", "ready", "--db", str(db_path), "--json"],
        env=mgr_env,
    )
    assert rc_lift == 0 and json.loads(capsys.readouterr().out)["data"]["state"] == "lifted"

    # Spikes set / list / expire
    rc_sp = oc_room.main(
        [
            "allocator", "spikes", "set", "sp-1", "--label", "burst", "--from", "1000", "--release-by", "2000",
            "--pace", "0.8", "--on", "claude", "--db", str(db_path), "--json",
        ],
        env=alloc_env,
    )
    assert rc_sp == 0 and json.loads(capsys.readouterr().out)["items"][0]["spike_id"] == "sp-1"

    rc_exp = oc_room.main(["allocator", "spikes", "expire", "sp-1", "--db", str(db_path), "--json"], env=alloc_env)
    assert rc_exp == 0 and json.loads(capsys.readouterr().out)["data"]["state"] == "expired"

    # Ladders set / resolve / remove (no --company-facing)
    rc_lad = oc_room.main(
        [
            "allocator", "ladders", "set", "impl", "--scope", "global", "--roles", "implementer",
            "--preferred", "quick-sol61-high", "--db", str(db_path), "--json",
        ],
        env=mgr_env,
    )
    assert rc_lad == 0 and json.loads(capsys.readouterr().out)["items"][0]["ladder_name"] == "impl"

    rc_res = oc_room.main(["allocator", "ladders", "resolve", "--db", str(db_path), "--json"])
    assert rc_res == 0 and json.loads(capsys.readouterr().out)["ok"] is True

    rc_rm_lad = oc_room.main(["allocator", "ladders", "remove", "impl", "--scope", "global", "--db", str(db_path), "--json"], env=mgr_env)
    assert rc_rm_lad == 0 and json.loads(capsys.readouterr().out)["data"]["removed"] == 1

    # Directive commit delegates to allocator_actuation.send_steer (I-3 fenced; no second admission logic)
    rc_dir = oc_room.main(
        [
            "allocator", "directive", "commit", "[ap:PRG100]", "--verb", "run", "--expect-version", "0",
            "--lines-cap", "2", "--why", "clear to run", "--db", str(db_path), "--json",
        ],
        env=alloc_env,
    )
    assert rc_dir == 0
    dir_data = json.loads(capsys.readouterr().out)["data"]
    assert dir_data["directive_version"] == 1 and dir_data["program"] == "[ap:PRG100]"

    rc_alloc_read = oc_room.main(["allocator", "[ap:PRG100]", "--db", str(db_path), "--json"])
    assert rc_alloc_read == 0 and json.loads(capsys.readouterr().out)["data"]["lines_cap"] == 2

    # Unauthenticated directive commit refuses with exit 3.
    rc_unauth = oc_room.main(
        [
            "allocator", "directive", "commit", "[ap:PRG100]", "--verb", "pause", "--expect-version", "1",
            "--why", "no auth", "--db", str(db_path), "--json",
        ],
        env={},
    )
    assert rc_unauth == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "no_identity"

    # Queue remove
    rc_qrm = oc_room.main(["allocator", "queue", "remove", "[ap:PRG100]", "--db", str(db_path), "--json"], env=mgr_env)
    assert rc_qrm == 0 and json.loads(capsys.readouterr().out)["data"]["removed"] == 1
