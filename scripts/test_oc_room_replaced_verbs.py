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
from engine.room import Room
from engine.state import StateRefused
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
        # Lifecycle §2.2: the projection replaces the retired close flag.
        "context_window", "context_at", "shows", "live_state", "last_activity_at",
        "stop_act_generation", "ended_by_act", "purge_state", "stop_kind",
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


_RESOLVE_CLEARED_FIELDS = (
    "passed_to", "native_id", "generation", "claim_pid", "claim_start", "claim_boot",
    "rang_on", "marked_at", "refused_at", "refused_why", "replied_at", "reply_error",
)


def _seed_resolve_message(db_path, *, state="not known", engine="opencode", sealed=False):
    """A real stored uncertain attempt, with every field the core resend must clear populated."""
    with Store.open(db_path, create=False) as store:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions "
                "(id, engine, role, program, generation, row, holds_seat, covered_seq, close_on_done) "
                "VALUES ('resolve_target', ?, 'worker', '[ap:PRG100]', 1, ?, 0, 0, 0)",
                (engine, "RESEARCH.explain" if engine == "claude" else None),
            )
            if sealed:
                tx.execute("UPDATE programs SET lifecycle = 'sealed' WHERE id = '[ap:PRG100]'")
            facts = {
                "key": "resolve-attempt", "kind": "ask", "sender": "ses_worker_1",
                "to": "program:[ap:PRG100]", "body": "An uncertain message.", "wake": "now",
                "delivery": "steer", "created_at": 100.0, "state": state, "claims": 3,
                "passed_to": "resolve_target", "native_id": "native-1", "generation": 1,
                "claim_pid": 123, "claim_start": 456, "claim_boot": "private-boot",
                "rang_on": "time", "marked_at": 101.0, "refused_at": 102.0,
                "refused_why": "Earlier refusal", "replied_at": 103.0, "reply_error": "Lost reply",
            }
            columns = ", ".join(f'"{key}"' for key in facts)
            params = ", ".join("?" for _ in facts)
            mid = tx.execute(
                f"INSERT INTO messages ({columns}) VALUES ({params})", tuple(facts.values())
            ).lastrowid
        return mid, dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0])


@pytest.mark.parametrize("caller", ["ses_worker_1", "ses_mgr_1"])
@pytest.mark.parametrize("option", [False, True])
def test_mail_resolve_drop_as_sender_or_primary(tmp_path, capsys, caller, option):
    db_path = _make_store(tmp_path, name="engine.sqlite3")
    mid, _ = _seed_resolve_message(db_path)
    action = ["--action", "drop"] if option else ["drop"]
    assert oc_room.main(
        ["mail", "resolve", f"M-{mid}", *action, "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": caller},
    ) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] is True and answer["error"] is None
    assert answer["data"] == {
        "mail_id": f"M-{mid}", "id": mid, "action": "drop",
        "state": "returned", "returned_why": "dropped",
    }
    with Store.open(db_path, create=False) as store:
        row = dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0])
    assert row["state"] == "returned" and row["returned_why"] == "dropped"
    assert row["claims"] == 3


@pytest.mark.parametrize("option", [False, True])
@pytest.mark.parametrize("sealed", [False, True])
def test_mail_resolve_resend_clears_attempt_preserves_claims(tmp_path, capsys, option, sealed):
    db_path = _make_store(tmp_path, name="engine.sqlite3")
    mid, _ = _seed_resolve_message(db_path, sealed=sealed)
    action = ["--action", "resend"] if option else ["resend"]
    assert oc_room.main(
        ["mail", "resolve", f"M-{mid}", *action, "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_worker_1"},
    ) == 0
    answer = json.loads(capsys.readouterr().out)
    expected_state, why = ("returned", "sealed") if sealed else ("waiting", None)
    assert answer["ok"] is True and answer["error"] is None
    assert answer["data"] == {
        "mail_id": f"M-{mid}", "id": mid, "action": "resend",
        "state": expected_state, "returned_why": why,
    }
    with Store.open(db_path, create=False) as store:
        row = dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0])
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1
    assert row["state"] == expected_state and row["returned_why"] == why
    assert row["claims"] == 3 and row["body"] == "An uncertain message."
    assert all(row[field] is None for field in _RESOLVE_CLEARED_FIELDS)


@pytest.mark.parametrize(
    "case, code",
    [
        ("outsider", "no_authority"), ("waiting", "invalid_state"),
        ("missing", "not_found"), ("anonymous", "no_identity"),
    ],
)
@pytest.mark.parametrize("as_json", [False, True])
def test_mail_resolve_core_refusals_leave_row_untouched(tmp_path, capsys, case, code, as_json):
    db_path = _make_store(tmp_path, name="engine.sqlite3")
    mid, before = _seed_resolve_message(db_path, state="waiting" if case == "waiting" else "not known")
    env = {} if case == "anonymous" else {
        "OPENCODE_SESSION_ID": "ses_alloc_1" if case == "outsider" else "ses_worker_1"
    }
    target = "M-99999" if case == "missing" else f"M-{mid}"
    argv = ["mail", "resolve", target, "resend", "--db", str(db_path)]
    assert oc_room.main([*argv, *(["--json"] if as_json else [])], env=env) != 0
    output = capsys.readouterr()
    if as_json:
        answer = json.loads(output.out)
        assert answer["ok"] is False and answer["error"]["code"] == code
    else:
        assert output.out.startswith(f"{code}: ")
    with Store.open(db_path, create=False) as store:
        assert dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0]) == before


@pytest.mark.parametrize(
    "engine, code",
    [("antigravity", "generation_held_neon_not_known"), ("claude", "generation_held_to_subscription_room")],
)
@pytest.mark.parametrize("action", ["drop", "resend"])
def test_mail_resolve_keeps_real_generation_gates(tmp_path, capsys, engine, code, action):
    db_path = _make_store(tmp_path, name="engine.sqlite3")
    mid, before = _seed_resolve_message(db_path, engine=engine)
    argv = ["mail", "resolve", f"M-{mid}", action, "--db", str(db_path), "--json"]
    env = {"OPENCODE_SESSION_ID": "ses_worker_1"}
    assert oc_room.main(argv, env=env) != 0
    assert json.loads(capsys.readouterr().out)["error"]["code"] == code
    with Store.open(db_path, create=False) as store:
        assert dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0]) == before
        # Model a completed resume: the core compares generations, not elapsed time or delivery history.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET generation = 2 WHERE id = 'resolve_target'")
    assert oc_room.main(argv, env=env) == 0
    assert json.loads(capsys.readouterr().out)["data"]["state"] == (
        "returned" if action == "drop" else "waiting"
    )


@pytest.mark.parametrize(
    "operands",
    [
        ["resolve"], ["resolve", "M-1"], ["resolve", "--action", "drop"],
        ["resolve", "M-1", "bad"], ["resolve", "M-1", "--action", "bad"],
        ["resolve", "M-1", "drop", "--action", "resend"],
        ["resolve", "M-1", "drop", "extra"], ["resolve", "M-0", "drop"],
        ["pending", "M-1"], ["asks", "extra"], ["M-1", "extra"],
        ["pending", "--action", "drop"], ["--key", "resolve-attempt", "--action", "drop"],
        ["resolve", "M-1", "drop", "--as", "primary"],
    ],
)
def test_mail_resolve_grammar_refuses_without_mutation(tmp_path, capsys, operands):
    db_path = _make_store(tmp_path, name="engine.sqlite3")
    mid, before = _seed_resolve_message(db_path)
    assert oc_room.main(
        ["mail", *operands, "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_worker_1"},
    ) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"
    with Store.open(db_path, create=False) as store:
        assert dict(store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0]) == before


def test_mail_resolve_public_answer_text_and_existing_reads(tmp_path, capsys):
    db_path = _make_store(tmp_path, name="engine.sqlite3")
    mid, _ = _seed_resolve_message(db_path)
    env = {"OPENCODE_SESSION_ID": "ses_worker_1"}
    with Store.open(db_path, create=False) as store:
        room = Room.over(store, clock=lambda: 1234.0)
        answer = oc_room.resolve_mail(room, f"M-{mid}", "resend", env=env)
        assert answer == room._answer(data={
            "mail_id": f"M-{mid}", "id": mid, "action": "resend",
            "state": "waiting", "returned_why": None,
        })
        with pytest.raises(StateRefused) as refused:
            oc_room.resolve_mail(room, mid, "bad", env=env)
        assert refused.value.code == "invalid_argument"

    for operands in (["pending"], ["asks"], [f"M-{mid}"], ["--key", "resolve-attempt"]):
        assert oc_room.main(["mail", *operands, "--db", str(db_path), "--json"], env=env) == 0
        result = json.loads(capsys.readouterr().out)
        rows = result.get("items") if result.get("items") is not None else [result["data"]]
        assert len(rows) == 1 and rows[0]["id"] == mid and rows[0]["state"] == "waiting"

    with Store.open(db_path, create=False) as store:
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'not known' WHERE id = ?", (mid,))
    assert oc_room.main(
        ["mail", "resolve", f"M-{mid}", "drop", "--db", str(db_path)], env=env
    ) == 0
    assert capsys.readouterr().out.strip() == f"M-{mid} · drop · returned · returned why dropped"
