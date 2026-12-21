"""Unit 6 6f (U6-P12): rebuilt allocator_actuation (format_steer, send_steer) and oc_allocator CLI actuate steer."""
from __future__ import annotations

import io
import json
from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import allocator_actuation  # noqa: E402
from engine.alloc import Allocator, ConflictError  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_allocator  # noqa: E402

PROGRAM = "[ap:MDQ6N8]"


def _seed_store(store: Store) -> None:
    state_schema.ensure(store)
    # Lifecycle [ap:40QKKD] rev 5 §2.2: Room.session projects purge_state (one PK read on purges),
    # so the real purge schema belongs beside the state schema in this private store.
    purge_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT INTO programs (id, kind, title, lifecycle, excluded_families)
            VALUES (?, 'full', 'seat allocator', 'open', '[]')
            """,
            (PROGRAM,),
        )
        for sid, role, seat in (
            ("ses_alloc", "allocator", "role:allocator"),
            ("ses_primary", "manager", "role:primary"),
            ("ses_cond", "conductor", f"program:{PROGRAM}"),
        ):
            tx.execute(
                """
                INSERT INTO sessions
                    (id, engine, program, role, seat, holds_seat, generation, covered_seq, close_on_done)
                VALUES (?, 'opencode', ?, ?, ?, 1, 1, 0, 0)
                """,
                (sid, PROGRAM if role == "conductor" else None, role, seat),
            )


def _decision(**extra) -> dict:
    return {"action": "throttle", "lines": 2, "why": "Its third of ChatGPT carries two lines.", **extra}


@pytest.mark.parametrize(
    "action,lines,expected_verb",
    [
        ("run", None, "run"),
        ("start", None, "run"),
        ("resume", None, "run"),
        ("throttle", 3, "run"),
        ("hold", 2, "run"),
        ("pause", None, "pause"),
        ("stop", None, "stop"),
        ("halt", None, "halt"),
    ],
)
def test_format_steer_supports_all_four_verbs_and_aliases(action, lines, expected_verb):
    d: dict = {"action": action, "why": "Dan's queue gives this program its turn."}
    if lines is not None:
        d["lines"] = lines
    text = allocator_actuation.format_steer({"program": PROGRAM, "name": "seat allocator"}, d)
    heading = {"run": "Run", "pause": "Pause", "halt": "Halt", "stop": "Stop"}[expected_verb]
    assert text.startswith(f"🎛️ Allocator → {PROGRAM} · {heading}\n")
    assert "why: Dan's queue gives this program its turn." in text
    assert (f"lines: {lines}" in text) == (lines is not None)
    assert ("lines: held by Dan" in text) == (action == "hold")


def test_format_steer_seats_audit_until_closed_families_and_detail():
    d = _decision(
        seats={
            "implementers": [
                {"lines": 2, "seat": "gpt-6.1-sol-fast@xhigh"},
                {"lines": 1, "agent": "kimi-k3.1@max"},
            ]
        },
        conductor="opus-5.5@high",
        audit_level="standard",
        until="next quota window",
        closed_families=["kimi"],
        detail="Stage 6f check",
    )
    text = allocator_actuation.format_steer(PROGRAM, d)
    assert "lines: 2" in text
    assert "audit: standard" in text
    assert "closed families: kimi" in text
    assert "wait: next quota window" in text
    assert "Stage 6f check" in text
    assert "  - implementers ×2 → gpt-6.1-sol-fast@xhigh" in text
    assert "  - implementers ×1 → kimi-k3.1@max" in text
    assert "  - conductor ×1 → opus-5.5@high" in text


def test_format_steer_drops_retired_test_banner_and_sensitive():
    d = _decision(test=True, sensitive={"pieces": ["U07"]})
    text = allocator_actuation.format_steer(PROGRAM, d)
    assert "TEST: no action needed" not in text
    assert "sensitive" not in text


@pytest.mark.parametrize(
    "bad",
    [
        {"action": "kill", "why": "Not a steer action."},
        {"action": "throttle", "lines": -1, "why": "Malformed lines."},
        {"action": "hold", "lines": True, "why": "Malformed lines."},
        {"action": "resume"},
        {"action": "pause", "why": "   "},
        {"action": "pause", "why": "Bad audit.", "audit_level": "extreme"},
    ],
)
def test_malformed_decisions_fail_before_store_open(monkeypatch, bad):
    def fail_open(*_args, **_kwargs):
        raise AssertionError("Allocator.open must not run on malformed decision")

    monkeypatch.setattr(Allocator, "open", classmethod(fail_open))
    with pytest.raises((ValueError, KeyError)):
        allocator_actuation.send_steer(PROGRAM, bad, expected_version=0)


def test_send_steer_commits_atomically_and_preserves_omitted_message_body():
    store = Store.memory()
    try:
        _seed_store(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        result = allocator_actuation.send_steer(
            PROGRAM,
            _decision(closed_families=["kimi"], line_summary="two lines"),
            expected_version=0,
            store=store,
            env=env,
            now=1000.0,
        )
        assert result["exit_code"] == 0
        assert result["program"] == PROGRAM
        assert result["directive_id"] == f"directive:{PROGRAM}:1"
        assert result["directive_version"] == 1
        assert result["mail_id"] == f"M-{result['message_id']}"
        assert result["message"].startswith(f"🎛️ Allocator → {PROGRAM} · Run\n")
        assert result["policy"]["lines_cap"] == 2
        assert result["policy"]["closed_families"] == ["kimi"]
        assert result["policy"]["line_summary"] == "two lines"
        assert result["policy"]["updated_by"] == "ses_alloc"
        assert "delivery_state" not in result
        assert "policy_state" not in result
        assert "test" not in result
        assert "record" not in result

        # Omitted message_body MUST remain has_message_body=0, message_body=None in alloc_directives.
        drow = dict(store.read("SELECT * FROM alloc_directives WHERE directive_id=?", (result["directive_id"],))[0])
        assert drow["has_message_body"] == 0
        assert drow["message_body"] is None
        assert drow["created_by"] == "ses_alloc"

        msg = Room.over(store).message(result["message_id"])["data"]
        assert msg["state"] == "waiting"
        assert msg["sender"] == "ses_alloc"
        assert msg["body"] == result["message"]
    finally:
        store.close()


def test_send_steer_explicit_message_body_and_blank_refusal():
    store = Store.memory()
    try:
        _seed_store(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        with pytest.raises(StateRefused) as err:
            allocator_actuation.send_steer(
                PROGRAM,
                {"action": "pause", "why": "Hold.", "message_body": "   "},
                expected_version=0,
                store=store,
                env=env,
            )
        assert err.value.code == "invalid_argument"
        assert store.read("SELECT * FROM alloc_directives") == []

        result = allocator_actuation.send_steer(
            PROGRAM,
            {"action": "halt", "why": "Emergency.", "message_body": "Stop immediately."},
            expected_version=0,
            store=store,
            env=env,
            now=1100.0,
        )
        assert result["policy"]["state"] == "halted"
        assert result["message"] == "Stop immediately."
        assert result["directive"]["has_message_body"] == 1
        assert result["directive"]["message_body"] == "Stop immediately."
        assert result["directive"]["has_line_summary"] == 0
        assert result["directive"]["line_summary"] is None
    finally:
        store.close()


def test_send_steer_refuses_not_holder_stale_version_and_lines_fixed():
    store = Store.memory()
    try:
        _seed_store(store)
        alloc = Allocator(store)
        primary_env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc_env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        # Conductor refused not_holder.
        with pytest.raises(StateRefused) as err:
            allocator_actuation.send_steer(
                PROGRAM,
                {"action": "pause", "why": "Not allowed."},
                expected_version=0,
                store=store,
                env={"OPENCODE_SESSION_ID": "ses_cond"},
            )
        assert err.value.code == "not_holder"

        # Seed lines_fixed=2 and v1.
        alloc.create_queue_entry(
            row={"queue_key": PROGRAM, "program": PROGRAM, "class": "important", "care": "strict", "lines_fixed": 2},
            env=primary_env,
            now=1200.0,
        )
        allocator_actuation.send_steer(
            PROGRAM,
            {"action": "run", "lines": 2, "why": "Initial."},
            expected_version=0,
            store=store,
            env=primary_env,
            now=1201.0,
        )

        # Stale version refused.
        with pytest.raises(ConflictError) as err:
            allocator_actuation.send_steer(
                PROGRAM,
                {"action": "pause", "why": "Stale."},
                expected_version=0,
                store=store,
                env=alloc_env,
            )
        assert "stale_directive" in str(err.value)
        assert "current_version=1" in str(err.value)

        # Non-primary lines change refused lines_fixed.
        with pytest.raises(StateRefused) as err:
            allocator_actuation.send_steer(
                PROGRAM,
                {"action": "throttle", "lines": 1, "why": "Try shrink."},
                expected_version=1,
                store=store,
                env=alloc_env,
            )
        assert err.value.code == "lines_fixed"
    finally:
        store.close()


def test_oc_allocator_cli_actuate_steer_file_stdin_errors_and_deleted_verbs(tmp_path, monkeypatch, capsys):
    # Private tmp_path store is isolated by scripts/conftest.py (_private_engine_store).
    with Store.open(create=True) as store:
        _seed_store(store)

    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_alloc")
    monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID", raising=False)
    monkeypatch.delenv("AGY_CONTEXT_EXECUTION_ID", raising=False)

    # 1. File-based --decision with --expected-version 0.
    decision_path = tmp_path / "decision.json"
    decision_path.write_text(json.dumps(_decision()), encoding="utf-8")
    rc = oc_allocator.main(["actuate", "steer", PROGRAM, "--decision", str(decision_path), "--expected-version", "0"])
    assert rc == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["directive_version"] == 1
    assert out1["policy"]["lines_cap"] == 2
    assert "delivery_state" not in out1

    # 2. Stdin --decision - with --expected-version 1 (verb: halt).
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"action": "halt", "why": "Stop now."})))
    rc2 = oc_allocator.main(["actuate", "steer", PROGRAM, "--decision", "-", "--expected-version", "1"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["directive_version"] == 2
    assert out2["policy"]["state"] == "halted"

    # 3. Stale expected-version emits structured JSON error and exits 2.
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"action": "pause", "why": "Late."})))
    rc3 = oc_allocator.main(["actuate", "steer", PROGRAM, "--decision", "-", "--expected-version", "1"])
    assert rc3 == 2
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["status"] == "error"
    assert "stale_directive" in err_payload["error"]
    assert "current_version=2" in err_payload["error"]

    # 4. Deleted flags and verbs are rejected by argparse (SystemExit != 0).
    for deleted_argv in (
        ["actuate", "steer", PROGRAM, "--decision", str(decision_path), "--expected-version", "2", "--test"],
        ["actuate", "steer", PROGRAM, "--decision", str(decision_path)],
        ["actuate", "lines", PROGRAM],
        ["actuate", "start", PROGRAM],
        ["pools"],
        ["check"],
        ["solve"],
    ):
        with pytest.raises(SystemExit) as ex:
            oc_allocator.main(deleted_argv)
        assert ex.value.code != 0

    # 5. Deleted legacy functions remain absent from allocator_actuation.
    for deleted_name in ("_invoke", "_steer_receipt", "count_lines", "count_lines_from_running", "dry_run_start"):
        assert not hasattr(allocator_actuation, deleted_name)


def test_send_steer_rejects_zero_and_invalid_seat_lines_without_writing():
    """WO-5 (a): supplied seat lines: 0 (or bool/negative/non-int) refuses loudly and writes nothing."""
    store = Store.memory()
    try:
        _seed_store(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        for bad_lines in (0, -1, False, True, None, "0", 1.5):
            decision = {
                "action": "run",
                "why": "Check strict seat slot_count.",
                "seats": {"implementers": [{"agent": "quick-sol61-high", "lines": bad_lines}]},
            }
            with pytest.raises(ValueError, match="slot_count|integer >= 1"):
                allocator_actuation.send_steer(PROGRAM, decision, expected_version=0, store=store, env=env)

            # Direct _directive_seats call also refuses without silently coercing to 1.
            with pytest.raises(ValueError, match="slot_count|integer >= 1"):
                allocator_actuation._directive_seats(
                    {"seats": {"implementers": [{"agent": "quick-sol61-high", "lines": bad_lines}]}}
                )

        assert store.read("SELECT * FROM alloc_directives") == []
        assert store.read("SELECT * FROM alloc_directive_seats") == []
        assert store.read("SELECT * FROM alloc_program_policy") == []
        assert store.read("SELECT * FROM messages") == []

        # Explicitly omitted seat "lines" key uses contracted single-slot semantics (slot_count=1).
        ok = allocator_actuation.send_steer(
            PROGRAM,
            {
                "action": "run",
                "why": "Single slot when lines key omitted.",
                "seats": {"implementers": [{"agent": "quick-sol61-high"}]},
            },
            expected_version=0,
            store=store,
            env=env,
            now=2000.0,
        )
        assert ok["directive_version"] == 1
        seat_rows = store.read(
            "SELECT role_or_ladder, agent, slot_count FROM alloc_directive_seats WHERE directive_id=?",
            (ok["directive_id"],),
        )
        assert [dict(r) for r in seat_rows] == [
            {"role_or_ladder": "implementers", "agent": "quick-sol61-high", "slot_count": 1}
        ]
    finally:
        store.close()


def test_send_steer_explicit_empty_seats_clears_role_seats_while_omitted_preserves():
    """WO-5 (b)/(c): explicit seats={} clears committed role_seats to {}; omitted seats preserves prior role_seats."""
    store = Store.memory()
    try:
        _seed_store(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        # v1: commit initial role_seats.
        r1 = allocator_actuation.send_steer(
            PROGRAM,
            {
                "action": "run",
                "lines": 2,
                "why": "Assign implementer cast.",
                "seats": {"implementers": [{"agent": "quick-sol61-high", "lines": 2}]},
            },
            expected_version=0,
            store=store,
            env=env,
            now=2100.0,
        )
        assert r1["directive"]["has_seats"] == 1
        assert r1["policy"]["role_seats"] == {"implementers": "quick-sol61-high"}

        # v2: omit "seats" -> has_seats=0 and prior role_seats preserved.
        r2 = allocator_actuation.send_steer(
            PROGRAM,
            {"action": "pause", "why": "Pause without changing seats."},
            expected_version=1,
            store=store,
            env=env,
            now=2101.0,
        )
        assert r2["directive"]["has_seats"] == 0
        assert r2["policy"]["role_seats"] == {"implementers": "quick-sol61-high"}
        assert Room.over(store).allocator(PROGRAM)["data"]["role_seats"] == {"implementers": "quick-sol61-high"}

        # v3: explicit "seats": {} -> has_seats=1, seats=(), clears role_seats to {}.
        r3 = allocator_actuation.send_steer(
            PROGRAM,
            {"action": "run", "why": "Clear cast.", "seats": {}},
            expected_version=2,
            store=store,
            env=env,
            now=2102.0,
        )
        assert r3["directive"]["has_seats"] == 1
        assert r3["policy"]["role_seats"] == {}
        assert Room.over(store).allocator(PROGRAM)["data"]["role_seats"] == {}
        assert store.read("SELECT * FROM alloc_directive_seats WHERE directive_id=?", (r3["directive_id"],)) == []
    finally:
        store.close()
