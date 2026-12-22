"""H4SQYT rev 2: real Mail owners, private stores, explicit controls and lossless batch outcomes."""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest

from engine import identity
from engine.msg import worker
from engine.msg.store import Mail
from engine.room import Room
from engine.state import StateRefused, cutover, messages, sessions
from engine.store import Store

OP = "11111111-1111-4111-8111-111111111111"
OP2 = "22222222-2222-4222-8222-222222222222"
WITNESS = {"pid": 4242, "pid_start": 12345, "boot_id": "test-boot"}
NOW = 2000.0


def _owner(store, now=1000.0):
    from engine.msg.away import ManagerAway
    return ManagerAway(store, clock=lambda: now)


def _session(store, sid, *, primary=False, engine="opencode", first=True):
    generation = None if engine == "opencode" else 1
    secret = "test-binding"
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions(id, engine, role, holds_seat, seat, covered_seq, close_on_done, "
            "generation, binding_sha256, pid, pid_start, boot_id, model, requested_model) "
            "VALUES (?, ?, 'manager', ?, ?, 0, 0, ?, ?, ?, ?, ?, 'openai/gpt-6.1-sol', 'openai/gpt-6.1-sol')",
            (sid, engine, int(primary), "role:primary" if primary else None, generation,
             hashlib.sha256(secret.encode()).hexdigest() if generation else None,
             5000 if generation else None, 6000 if generation else None, "test-boot" if generation else None),
        )
        row, _ = messages.insert_message(
            tx, key=f"first:{sid}", kind="steer", sender="engine", to=sid, body="First input",
            delivery="steer", wake="now", now=100,
        )
        if first:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to=?, passed_seq=1, passed_at=100, generation=?, "
                "native_id=?, replied_at=101 WHERE id=?",
                (sid, generation, f"native-first:{sid}", row["id"]),
            )
            tx.execute("UPDATE sessions SET covered_seq=1 WHERE id=?", (sid,))
        tx.execute("UPDATE sessions SET seat_input=? WHERE id=?", (row["id"], sid))
    if engine == "opencode":
        return {"OPENCODE_SESSION_ID": sid}
    prefix = "CC" if engine == "claude" else "AGY"
    return {f"{prefix}_CONTEXT_EXECUTION_ID": sid, f"{prefix}_CONTEXT_GENERATION": "1",
            f"{prefix}_CONTEXT_BINDING": secret}


@pytest.fixture
def store():
    with Store.memory() as store:
        for _name, ensure in cutover.KEPT_SCHEMA_ENSURERS:
            ensure(store)
        _session(store, "ses-primary", primary=True)
        _session(store, "ses-sender")
        yield store


def _insert(store, key, *, to="role:primary", kind="steer", wake="now", supersedes=None, body=None):
    with store.write("state") as tx:
        row, _ = messages.insert_message(
            tx, key=key, kind=kind, sender="ses-sender", to=to, body=body or f"Body for {key}",
            delivery="steer", wake=wake, supersedes=supersedes, now=500,
        )
    return row


def _row(store, mid):
    return dict(store.read("SELECT * FROM messages WHERE id=?", (mid,))[0])


def _claim(store, mid, *, now=NOW):
    with store.write("state") as tx:
        return worker.check_claim_predicates(
            tx, _row(store, mid), now=now, read_proc=lambda *a, **kw: "alive", catalog={},
        )


def _hold(store, operation=OP):
    return _owner(store).set_hold(operation, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})


def _release(store, operation=OP):
    return _owner(store, NOW).begin_catch_up(
        operation, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
    )


def _report(store, operation=OP):
    return _owner(store, NOW).insert_report(
        operation, "[ap:REPORT1]", "Organized digest with the original M ids and verbatim packet.",
        caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
    )[0]


def _pass(store, mid, tmp_path, *, prompt=None):
    return worker.pass_one(
        store, mid, halt_lock_path=tmp_path / "absent-halt.lock", clock=lambda: NOW,
        capture_self_witness=lambda *_: WITNESS, read_proc=lambda *a, **kw: "alive",
        opencode_prompt=prompt or (lambda *a, **kw: (200, {})), catalog={},
    )


def _marked(store, mid, *, recipient="ses-primary", replied=False, error=False):
    with store.write("state") as tx:
        tx.execute(
            "UPDATE messages SET state='passing', passed_to=?, native_id=?, generation="
            "(SELECT generation FROM sessions WHERE id=?), claims=1, claim_pid=?, claim_start=?, claim_boot=?, "
            "marked_at=1900, replied_at=?, reply_error=? WHERE id=?",
            (recipient, f"native:{mid}", recipient, WITNESS["pid"], WITNESS["pid_start"], WITNESS["boot_id"],
             1950 if replied else None, "Recorded error reply" if error else None, mid),
        )


def test_control_revisions_are_canonical_internal_and_currentness_ignores_state(store):
    owner = _owner(store)
    assert Room.over(store).manager_away()["data"]["mode"] == "not_holding"
    control = _hold(store)
    assert (control["revision"], control["mode"], control["operation"], control["away_since"]) == (1, "holding", OP, 1000)
    row = _row(store, control["id"])
    assert (row["key"], row["kind"], row["sender"], row["to"], row["wake"], row["delivery"], row["state"]) == (
        "away:1", "away", "ses-primary", "role:primary", "now", "steer", "waiting",
    )
    assert row["body"] == json.dumps(
        {"v": 1, "revision": 1, "operation": OP, "mode": "holding", "away_since": 1000.0},
        sort_keys=True, separators=(",", ":"),
    )
    before = store.read("SELECT COUNT(*) FROM messages")[0][0]
    assert owner.set_hold(OP2, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})["id"] == control["id"]
    assert store.read("SELECT COUNT(*) FROM messages")[0][0] == before
    with store.write("state") as tx:
        messages.withdraw_waiting(tx, id=control["id"], caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})
        assert owner.current(tx)["mode"] == "holding"
    assert _release(store)["mode"] == "not_holding"
    rows = store.read("SELECT * FROM messages WHERE key GLOB 'away:*' ORDER BY id")
    assert len(rows) == 2 and rows[1]["supersedes"] == control["id"]
    assert json.loads(rows[1]["body"])["away_since"] is None


def test_acts_use_existing_primary_and_unit_attestation(store, monkeypatch, tmp_path):
    owner = _owner(store)
    with pytest.raises(StateRefused) as caught:
        owner.set_hold(OP, caller="ses-sender", env={"OPENCODE_SESSION_ID": "ses-sender"})
    assert caught.value.code == "no_authority"
    config = tmp_path / "ownership.toml"
    config.write_text(identity.DEFAULT_OWNERSHIP_CONFIG.read_text() + """
[[non_session_actors]]
id = "job:test-away"
kind = "job"
unit = "test-away.service"
acts = ["away_control"]
""")
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", config)
    monkeypatch.setattr(identity, "attested_unit", lambda **kw: ("job", "test-away"))
    row = owner.set_hold(OP, attested_actor=True, env={})
    assert row["sender"] == "job:test-away"
    config.write_text(config.read_text().replace('acts = ["away_control"]', 'acts = ["mail"]'))
    with pytest.raises(StateRefused) as caught:
        owner.begin_catch_up(OP, attested_actor=True, env={})
    assert caught.value.code == "act_not_listed"


@pytest.mark.parametrize("key,kind", [
    ("away:123", "away"), ("away-batch:test", "away"), ("catch-up:test", "notice"),
    ("emergency:spoof:one", "notice"), ("ordinary-away", "away"),
])
def test_reserved_families_and_away_kind_refuse_public_insert(store, key, kind):
    with pytest.raises(StateRefused) as caught:
        _insert(store, key, kind=kind)
    assert caught.value.code == "reserved_key_family"
    assert store.read("SELECT id FROM messages WHERE key=?", (key,)) == []


@pytest.mark.parametrize("kind", ["steer", "ask", "notice"])
def test_emergency_mint_is_attributed_idempotent_and_bypasses_only_away(store, kind):
    _hold(store)
    ordinary = _insert(store, "held-routine")
    mail = Mail(store, clock=lambda: NOW)
    kwargs = dict(kind=kind, key="declared", to="role:primary", body="An explicit emergency",
                  emergency=True, env={"OPENCODE_SESSION_ID": "ses-sender"})
    emergency, created = mail.send(**kwargs)
    repeated, created_again = mail.send(**kwargs)
    assert created and not created_again and repeated["id"] == emergency["id"]
    assert emergency["key"] == "emergency:ses-sender:declared" and emergency["wake"] == "now"
    assert _claim(store, ordinary["id"])[1] == "manager_away"
    assert _claim(store, emergency["id"])[0]
    # [ap:40QKKD] rev 5 §2.1/§4.1/§5.1: close_requested_at is retired (stopped OpenCode wakes);
    # only a purged recipient refuses claim with session_deleted, which emergency still respects.
    with store.write("purge") as tx:
        tx.execute(
            "INSERT INTO purges(target, engine, state, members_json) "
            "VALUES ('ses-primary', 'opencode', 'purged', '[]')"
        )
    assert _claim(store, emergency["id"])[1] == "session_deleted"


@pytest.mark.parametrize("kind,wake", [("answer", None), ("ring", "at:2500"), ("notice", "at:2500")])
def test_emergency_rejects_other_kinds_and_non_now_wakes(store, kind, wake):
    with pytest.raises(StateRefused) as caught:
        messages.send_message(
            _NoInsertTx(), kind=kind, key="invalid", to="role:primary", body="Invalid declaration",
            emergency=True, wake=wake, sender="ses-sender", env={"OPENCODE_SESSION_ID": "ses-sender"},
        )
    assert caught.value.code == "invalid_argument"


class _NoInsertTx:
    def execute(self, *args, **kwargs):
        raise AssertionError("Malformed emergency must not insert")


def test_internal_rows_are_excluded_from_claim_fifo_due_and_room_pending_views(store):
    control = _hold(store)
    ordinary = _insert(store, "held")
    assert _claim(store, control["id"])[1] == "away_internal"
    with store.write("state") as tx:
        assert [r["id"] for r in messages.due_waiting_messages(tx, ["role:primary"], now=NOW)] == [ordinary["id"]]
        assert messages.due_waiting_messages(tx, ["role:primary"], now=NOW, exclude_away_held=True) == []
        assert sessions.recovery_work(tx, "ses-primary", now=NOW)["status"] == "none"
    pending = Room.over(store).messages(to="role:primary", state="waiting")["items"]
    assert [row["id"] for row in pending] == [ordinary["id"]]
    emergency, _ = Mail(store).send(
        kind="notice", key="after-internal", to="role:primary", body="Bypass", emergency=True,
        env={"OPENCODE_SESSION_ID": "ses-sender"},
    )
    assert _claim(store, emergency["id"])[0]


def test_release_fences_exact_due_population_and_preserves_future_wakes_and_later_arrivals(store):
    _hold(store)
    due = _insert(store, "due")
    exact = _insert(store, "exact-current", to="ses-primary", kind="ask")
    future = _insert(store, "future", wake="at:3000")
    not_covered = _insert(store, "unmet-covered", kind="ring", to="ses-primary", wake=f"covered:{exact['id']}")
    old = _insert(store, "superseded")
    replacement = _insert(store, "replacement", supersedes=old["id"])
    _session(store, "ses-former")
    former = _insert(store, "former", to="ses-former")
    emergency, _ = Mail(store).send(
        kind="notice", key="bypass-release", to="role:primary", body="Bypass", emergency=True,
        env={"OPENCODE_SESSION_ID": "ses-sender"},
    )
    through = store.read("SELECT MAX(id) FROM messages")[0][0]
    control = _release(store)
    assert control["mode"] == "catching_up" and control["away_since"] == 1000
    batch = Room.over(store).manager_away_batch(OP)["data"]
    assert batch["descriptor"]["through"] == through
    assert batch["descriptor"]["members"] == [due["id"], exact["id"], replacement["id"]]
    later = _insert(store, "arrived-later")
    status = Room.over(store).manager_away()["data"]
    assert status["member_count"] == 3 and status["arrived_since_release"] == 1
    assert status["report"] is None
    for row in (future, not_covered, former, emergency, later):
        assert row["id"] not in batch["descriptor"]["members"]
        assert _row(store, row["id"])["wake"] == row["wake"]
    before = store.read("SELECT COUNT(*) FROM messages")[0][0]
    assert _release(store)["id"] == control["id"]
    assert store.read("SELECT COUNT(*) FROM messages")[0][0] == before
    assert _owner(store).set_hold(OP, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})["id"] == control["id"]
    assert not hasattr(_owner(store), "retry")


def test_reserved_mint_is_required_even_for_an_existing_internal_key(store):
    control = _hold(store)
    with pytest.raises(StateRefused) as caught:
        _insert(store, control["key"], kind="away")
    assert caught.value.code == "reserved_key_family"


def test_emergency_key_is_the_one_canonical_attributed_builder():
    assert messages.emergency_key("ses-sender", "caller:key") == "emergency:ses-sender:caller:key"
    assert messages.emergency_key("engine", "not-known:12:3") == "emergency:engine:not-known:12:3"


def test_empty_release_preserves_future_mail_and_creates_no_descriptor(store, tmp_path):
    _hold(store)
    future = _insert(store, "only-future", wake="at:3000")
    assert _release(store)["mode"] == "not_holding"
    assert store.read("SELECT id FROM messages WHERE key GLOB 'away-batch:*'") == []
    assert _claim(store, future["id"])[1] == "wake_not_due"
    assert _claim(store, future["id"], now=4000)[0]


def test_later_arrivals_follow_report_without_an_automatic_next_batch(store, tmp_path):
    _hold(store)
    member = _insert(store, "before-release")
    _release(store)
    report = _report(store)
    later = _insert(store, "after-release")
    assert _claim(store, later["id"])[1] == "manager_away"
    assert _pass(store, report["id"], tmp_path)["outcome"] == "passed"
    assert _row(store, member["id"])["state"] == "passed"
    assert _row(store, later["id"])["state"] == "waiting"
    assert _claim(store, later["id"])[0]
    assert len(store.read("SELECT id FROM messages WHERE key GLOB 'away-batch:*'")) == 1
    _hold(store, OP2)
    with store.write("state") as tx:
        assert _owner(store).complete(tx, OP, now=NOW) is None
        assert _owner(store).current(tx)["operation"] == OP2


@pytest.mark.parametrize("route", ["live", "opencode_settle", "neon_reply", "neon_error_reply"])
def test_all_three_passed_routes_settle_one_batch_without_copying_native_witnesses(store, tmp_path, route):
    if route.startswith("neon"):
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat=0 WHERE id='ses-primary'")
        _session(store, "agy-primary", primary=True, engine="antigravity")
        actor = "agy-primary"
        env = {"AGY_CONTEXT_EXECUTION_ID": actor, "AGY_CONTEXT_GENERATION": "1", "AGY_CONTEXT_BINDING": "test-binding"}
        _owner(store).set_hold(OP, caller=actor, env=env)
    else:
        actor, env = "ses-primary", {"OPENCODE_SESSION_ID": "ses-primary"}
        _hold(store)
    first = _insert(store, "member-one", kind="ask", to=actor)
    second = _insert(store, "member-two", kind="ring", to=actor, wake="at:1000")
    _owner(store, NOW).begin_catch_up(OP, caller=actor, env=env)
    report = _owner(store).insert_report(OP, "[ap:REPORT1]", "Report for both original M ids.", caller=actor, env=env)[0]
    before = {row["id"]: _row(store, row["id"]) for row in (first, second)}
    if route == "live":
        assert _pass(store, report["id"], tmp_path)["outcome"] == "passed"
    elif route == "opencode_settle":
        _marked(store, report["id"])
        assert worker.settle_one(
            store, report["id"], clock=lambda: NOW, read_proc=lambda *a, **kw: "gone",
            opencode_inbox=lambda sid: [{"id": f"native:{report['id']}"}],
        )["outcome"] == "passed"
    else:
        _marked(store, report["id"], recipient=actor, replied=True, error=route == "neon_error_reply")
        result = Mail(store, clock=lambda: NOW).step(
            halt_lock_path=tmp_path / "absent-halt.lock", read_proc=lambda *a, **kw: "gone",
            launch_unit=lambda cmd: None, catalog={},
        )
        assert any(item["id"] == report["id"] and item["outcome"] == "passed" for item in result["settled"])
    rows = [_row(store, mid) for mid in (first["id"], second["id"], report["id"])]
    assert all(row["state"] == "passed" and row["passed_to"] == actor for row in rows)
    assert [row["passed_seq"] for row in rows] == [2, 3, 4]
    for row in rows[:2]:
        for key, value in before[row["id"]].items():
            if key not in ("state", "passed_to", "passed_at", "passed_seq"):
                assert row[key] == value, key
        assert all(row[key] is None for key in (
            "native_id", "generation", "claim_pid", "claim_start", "claim_boot", "marked_at", "rang_on", "replied_at", "reply_error",
        ))
    assert Room.over(store).manager_away()["data"]["mode"] == "not_holding"
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET covered_seq=4, stop_kind='done' WHERE id=?", (actor,))
        assert messages.evaluate_wake(tx, {"kind": "ring", "wake": f"covered:{first['id']}"}, now=NOW)[0]


def test_report_outcome_lost_cas_and_statement_failure_do_not_partly_pass_batch(store):
    _hold(store)
    member = _insert(store, "atomic-member")
    _release(store)
    report = _report(store)
    _marked(store, report["id"])
    with store.write("state") as tx:
        assert worker._record_passed(
            tx, row=report, passed_to="ses-primary", cas=("state='passing' AND claim_pid=?", (-1,)), now=NOW,
        ) is None
    assert _row(store, member["id"])["state"] == "waiting"
    original_execute = worker._next_passed_seq
    calls = 0
    def fail_report(tx, sid):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("Injected outcome failure")
        return original_execute(tx, sid)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(worker, "_next_passed_seq", fail_report)
        with pytest.raises(RuntimeError, match="Injected"):
            with store.write("state") as tx:
                worker._record_passed(
                    tx, row=report, passed_to="ses-primary", cas=("state='passing' AND claim_pid=?", (WITNESS["pid"],)), now=NOW,
                )
    assert _row(store, member["id"])["state"] == "waiting"
    assert _row(store, report["id"])["state"] == "passing"
    assert Room.over(store).manager_away()["data"]["mode"] == "catching_up"


def test_handover_aliases_wait_for_report_carry_and_exact_old_targets_are_not_readdressed(store, tmp_path):
    _hold(store)
    seat_member = _insert(store, "seat-member")
    exact_old = _insert(store, "exact-old", to="ses-primary")
    _release(store)
    report = _report(store)
    assert _pass(store, report["id"], tmp_path)["outcome"] == "passed"
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET holds_seat=0 WHERE id='ses-primary'")
    _session(store, "ses-new", primary=True)
    with store.write("state") as tx:
        alias = messages.carry(tx, seat_member["id"], now=NOW)[0]
        report_alias = messages.carry(tx, report["id"], now=NOW)[0]
    assert _claim(store, alias["id"])[1] == "batch_alias_pending"
    assert _claim(store, report_alias["id"])[0]
    assert _pass(store, report_alias["id"], tmp_path)["outcome"] == "passed"
    assert _row(store, alias["id"])["passed_to"] == "ses-new"
    assert _row(store, alias["id"])["passed_seq"] < _row(store, report_alias["id"])["passed_seq"]
    assert _row(store, exact_old["id"])["to"] == "ses-primary"
    assert _row(store, exact_old["id"])["passed_to"] == "ses-primary"
    with store.write("state") as tx:
        again = messages.carry(tx, alias["id"], now=NOW)[0]
    assert _claim(store, again["id"])[1] == "batch_alias_pending"
    assert Room.over(store).manager_away()["data"]["pending_batch_aliases"] == 1


def test_holder_change_during_report_delivery_passes_report_alone_then_carry_settles_batch(store, tmp_path):
    _hold(store)
    member = _insert(store, "moving-seat-member")
    exact_old = _insert(store, "moving-exact-member", to="ses-primary")
    _release(store)
    report = _report(store)
    def handover(*args, **kwargs):
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat=0 WHERE id='ses-primary'")
        _session(store, "ses-new", primary=True, first=False)
        return 200, {}
    outcome = _pass(store, report["id"], tmp_path, prompt=handover)
    assert outcome["outcome"] == "passed" and outcome["carry_id"]
    assert _row(store, member["id"])["state"] == "waiting"
    first_input = store.read("SELECT seat_input FROM sessions WHERE id='ses-new'")[0][0]
    assert _claim(store, first_input)[0]
    assert _claim(store, outcome["carry_id"])[1] == "first_input_gate"
    assert _pass(store, first_input, tmp_path)["outcome"] == "passed"
    assert _pass(store, outcome["carry_id"], tmp_path)["outcome"] == "passed"
    assert _row(store, member["id"])["passed_to"] == "ses-new"
    assert _row(store, exact_old["id"])["state"] == "waiting"
    batch = Room.over(store).manager_away_batch(OP)["data"]
    old_member = next(row for row in batch["members"] if row["id"] == exact_old["id"])
    assert old_member["disposition"] == "deferred_exact_session"
    assert Room.over(store).manager_away()["data"]["mode"] == "not_holding"


def test_refusal_uncertainty_notice_and_resolution_keep_named_progress_paths(store, tmp_path):
    _hold(store)
    member = _insert(store, "pending-member")
    _release(store)
    report = _report(store)
    result = _pass(store, report["id"], tmp_path, prompt=lambda *a, **kw: (400, {}))
    assert result["outcome"] == "refused" and _row(store, report["id"])["state"] == "waiting"
    result = _pass(store, report["id"], tmp_path, prompt=lambda *a, **kw: (500, {}))
    assert result["outcome"] == "not known"
    notice = store.read("SELECT * FROM messages WHERE key GLOB 'emergency:engine:not-known:*'")[0]
    assert _claim(store, notice["id"])[0]
    with pytest.raises(StateRefused) as caught:
        with store.write("state") as tx:
            messages.resolve_not_known(tx, id=report["id"], action="drop", caller="ses-primary",
                                       env={"OPENCODE_SESSION_ID": "ses-primary"}, now=NOW)
    assert caught.value.code == "catch_up_report_pending"
    with store.write("state") as tx:
        messages.resolve_not_known(tx, id=report["id"], action="resend", caller="ses-primary",
                                   env={"OPENCODE_SESSION_ID": "ses-primary"}, now=NOW)
    assert _row(store, report["id"])["state"] == "waiting"
    assert _row(store, member["id"])["state"] == "waiting"


def test_passed_transition_is_owned_once_and_all_three_routes_call_it(store):
    _owner(store)
    folder = Path(worker.__file__).parent
    trees = [ast.parse((folder / name).read_text()) for name in ("worker.py", "store.py")]
    owners = []
    for tree in trees:
        for node in ast.walk(tree):
            if (isinstance(node, ast.FunctionDef) and node.name in ("_record_passed", "pass_one", "settle_one", "_settle_neon")
                    and not (node.args.args and node.args.args[0].arg == "self")):
                sql = [child.value for child in ast.walk(node) if isinstance(child, ast.Constant) and isinstance(child.value, str)
                       and "UPDATE messages" in child.value and "state = 'passed'" in child.value]
                if sql:
                    owners.append(node.name)
                if node.name != "_record_passed":
                    assert any(isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
                               and child.func.id == "_record_passed" for child in ast.walk(node))
    assert owners == ["_record_passed"]


def test_restore_keeps_completed_away_records_waiting_without_uncertainty_notices(store, tmp_path):
    """GKF-1(a): restore changes uncertain delivery rows, never message-backed away state."""
    _hold(store)
    _insert(store, "restore-batch-member")
    _release(store)
    report = _report(store)
    assert _pass(store, report["id"], tmp_path)["outcome"] == "passed"
    descriptor = Room.over(store).manager_away_batch(OP)["data"]["descriptor"]
    with store.write("state") as tx:
        current = _owner(store).current(tx)
    internal = {
        row["id"]: dict(row)
        for row in store.read("SELECT * FROM messages WHERE kind='away'")
    }
    routine = _insert(store, "restore-ordinary-waiting", to="ses-sender")

    with store.write("state") as tx:
        assert messages.mark_restored(tx, now=NOW + 100) == 1

    for mid in (descriptor["id"], current["id"]):
        restored = _row(store, mid)
        assert restored["state"] == "waiting"
        assert restored["body"] == internal[mid]["body"]
        assert store.read("SELECT id FROM messages WHERE key GLOB ?", (f"restored:{mid}:*",)) == []
    assert {
        row["id"]: dict(row)
        for row in store.read("SELECT * FROM messages WHERE kind='away'")
    } == internal
    assert _row(store, routine["id"])["state"] == "not known"
    assert store.read("SELECT id FROM messages WHERE key GLOB ?", (f"restored:{routine['id']}:*",))
    assert Room.over(store).manager_away()["data"]["mode"] == "not_holding"


def test_withdrawn_away_descriptor_keeps_body_and_is_not_a_retention_candidate(store, tmp_path, monkeypatch):
    """GKF-1(b): hand withdrawal cannot erase membership or stall later primary Mail."""
    _hold(store)
    _insert(store, "withdraw-batch-member")
    _release(store)
    report = _report(store)
    assert _pass(store, report["id"], tmp_path)["outcome"] == "passed"
    descriptor = Room.over(store).manager_away_batch(OP)["data"]["descriptor"]
    body = _row(store, descriptor["id"])["body"]
    ordinary = _insert(store, "ordinary-returned-body")
    with store.write("state") as tx:
        for mid in (descriptor["id"], ordinary["id"]):
            assert messages.withdraw_waiting(
                tx, id=mid, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
            )
    monkeypatch.setattr(identity, "attested_unit", lambda **kw: ("job", "oc-engine-retention"))
    with store.write("state") as tx:
        assert messages.drop_body(tx, id=descriptor["id"], env={}, now=NOW + 45 * 86400) is False
    assert _row(store, descriptor["id"])["body"] == body
    assert _row(store, descriptor["id"])["body_dropped_at"] is None
    candidates = {row["id"] for row in Room.over(store).droppable_bodies(limit=100)["items"]}
    assert descriptor["id"] not in candidates
    assert ordinary["id"] in candidates
    with store.write("state") as tx:
        assert messages.drop_body(tx, id=ordinary["id"], env={}, now=NOW + 45 * 86400) is True
    later = _insert(store, "routine-after-withdraw-and-retention")
    assert _claim(store, later["id"])[0]
    _hold(store, OP2)
    assert _claim(store, later["id"])[1] == "manager_away"


def test_retry_revision_and_room_projection_then_report_completes_latest_control(store):
    """Proof A: one attested retry advances the carrier, not the immutable batch."""
    owner = _owner(store, NOW + 10)
    room = Room.over(store)
    initial = room.manager_away()["data"]
    for key in ("revision", "control_id", "control_sender", "control_created_at", "record"):
        assert initial[key] is None
    _hold(store)
    first = _insert(store, "retry-member-one")
    second = _insert(store, "retry-member-two")
    released = _release(store)
    descriptor = dict(store.read("SELECT * FROM messages WHERE key=?", (f"away-batch:{OP}",))[0])
    before = room.manager_away()["data"]
    assert (before["mode"], before["revision"], before["control_id"],
            before["control_sender"], before["control_created_at"]) == (
        "catching_up", 2, released["id"], "ses-primary", NOW,
    )

    retried = owner.retry_catch_up(
        OP, expected_revision=2, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
    )
    assert (retried["key"], retried["kind"], retried["supersedes"], retried["sender"],
            retried["to"], retried["state"], retried["wake"], retried["delivery"]) == (
        "away:3", "away", released["id"], "ses-primary", "role:primary", "waiting", "now", "steer",
    )
    assert json.loads(retried["body"]) == {
        "v": 1, "revision": 3, "operation": OP, "mode": "catching_up", "away_since": 1000.0, "retry": OP,
    }
    after = room.manager_away()["data"]
    revision_keys = {"revision", "control_id", "control_sender", "control_created_at", "record"}
    assert {key: value for key, value in after.items() if key not in revision_keys} == {
        key: value for key, value in before.items() if key not in revision_keys
    }
    assert after["record"] == {**before["record"], "revision": 3}
    with store.read_snapshot() as snap:
        from engine.room import _SnapshotTx
        assert room.manager_away(tx=_SnapshotTx(snap))["data"] == after
    assert (after["revision"], after["control_id"], after["control_created_at"]) == (3, retried["id"], NOW + 10)
    assert _row(store, descriptor["id"]) == descriptor

    count = store.read("SELECT COUNT(*) FROM messages")[0][0]
    with pytest.raises(StateRefused) as caught:
        owner.retry_catch_up(OP, 2, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})
    assert caught.value.code == "away_moved"
    assert caught.value.message == "away control is at revision 3, not 2"
    assert store.read("SELECT COUNT(*) FROM messages")[0][0] == count

    report = _report(store)
    with pytest.raises(StateRefused) as caught:
        owner.retry_catch_up(OP, 3, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})
    assert caught.value.code == "report_already_exists"
    assert caught.value.message == "catch-up report already exists; Mail owns its delivery"
    _marked(store, report["id"])
    with store.write("state") as tx:
        assert worker._record_passed(
            tx, row=report, passed_to="ses-primary",
            cas=("state='passing' AND claim_pid=?", (WITNESS["pid"],)), now=NOW + 20,
        ) is not None
    rows = [_row(store, row["id"]) for row in (first, second, report)]
    assert all(row["state"] == "passed" for row in rows)
    assert [row["passed_seq"] for row in rows] == [2, 3, 4]
    final = room.manager_away()["data"]
    assert (final["mode"], final["revision"], final["control_sender"],
            final["control_created_at"], final["away_since"], final["record"]) == (
        "not_holding", 4, "engine", NOW + 20, None, None,
    )
    assert _row(store, final["control_id"])["supersedes"] == retried["id"]
    assert _row(store, descriptor["id"]) == descriptor
    assert not hasattr(owner, "retry")


@pytest.mark.parametrize("mode", ["never_held", "holding", "not_holding"])
def test_retry_refuses_wrong_mode_without_writing(store, mode):
    if mode != "never_held":
        _hold(store)
    if mode == "not_holding":
        _release(store)
    before = [dict(row) for row in store.read("SELECT * FROM messages ORDER BY id")]
    with pytest.raises(StateRefused) as caught:
        _owner(store).retry_catch_up(OP, 1, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})
    assert (caught.value.code, caught.value.message) == ("not_catching_up", "there is no active catch-up")
    assert [dict(row) for row in store.read("SELECT * FROM messages ORDER BY id")] == before


@pytest.mark.parametrize("operation,revision", [
    ("not a UUID", 2), (OP, True), (OP, False), (OP, 0), (OP, -1), (OP, 2.0), (OP, "2"), (OP, None),
])
def test_retry_argument_checks_precede_transaction(store, monkeypatch, operation, revision):
    def forbidden_write(*args, **kwargs):
        raise AssertionError("Invalid arguments must be checked before opening a transaction")
    monkeypatch.setattr(store, "write", forbidden_write)
    with pytest.raises(StateRefused) as caught:
        _owner(store).retry_catch_up(operation, revision)
    assert caught.value.code == "invalid_argument"
    if operation == OP:
        assert caught.value.message == "expected_revision must be a positive integer"


def test_retry_admission_operation_descriptor_and_unit_authority(store, monkeypatch, tmp_path):
    _hold(store)
    _insert(store, "retry-authority-member")
    _release(store)
    owner = _owner(store)

    def refused(operation, revision, code, **kwargs):
        before = [dict(row) for row in store.read("SELECT * FROM messages ORDER BY id")]
        with pytest.raises(StateRefused) as caught:
            owner.retry_catch_up(operation, revision, **kwargs)
        assert caught.value.code == code
        assert [dict(row) for row in store.read("SELECT * FROM messages ORDER BY id")] == before

    refused(OP2, 2, "no_authority", caller="ses-sender", env={"OPENCODE_SESSION_ID": "ses-sender"})
    refused(OP2, 2, "not_catching_up", caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})
    config = tmp_path / "retry-ownership.toml"
    config.write_text(identity.DEFAULT_OWNERSHIP_CONFIG.read_text() + """
[[non_session_actors]]
id = "job:test-away-retry"
kind = "job"
unit = "test-away-retry.service"
acts = ["mail"]
""")
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", config)
    monkeypatch.setattr(identity, "attested_unit", lambda **kw: ("job", "test-away-retry"))
    refused(OP, 2, "act_not_listed", attested_actor=True, env={})
    config.write_text(config.read_text().replace('acts = ["mail"]', 'acts = ["away_control"]'))
    assert owner.retry_catch_up(OP, 2, attested_actor=True, env={})["sender"] == "job:test-away-retry"
    with store.write("state") as tx:
        tx.execute("DELETE FROM messages WHERE key=?", (f"away-batch:{OP}",))
    refused(OP, 3, "not_catching_up", caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})


@pytest.mark.parametrize("state", ["waiting", "passing", "passed", "not known", "returned"])
def test_retry_report_in_any_state_precedes_revision_cas(store, state):
    _hold(store)
    _insert(store, "retry-report-member")
    _release(store)
    report = _report(store)
    with store.write("state") as tx:
        tx.execute("UPDATE messages SET state=? WHERE id=?", (state, report["id"]))
    before = [dict(row) for row in store.read("SELECT * FROM messages ORDER BY id")]
    with pytest.raises(StateRefused) as caught:
        _owner(store).retry_catch_up(OP, 1, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})
    assert caught.value.code == "report_already_exists"
    assert [dict(row) for row in store.read("SELECT * FROM messages ORDER BY id")] == before


def _write_away_ownership_config(tmp_path: Path, name: str = "away-door-ownership.toml") -> Path:
    base = identity.DEFAULT_OWNERSHIP_CONFIG.read_text()
    target = 'id = "app:oc-manager-app"\nkind = "app"\nunit = "oc-manager-app.service"\nacts = ['
    assert target in base
    updated = base.replace(
        target,
        'id = "app:oc-manager-app"\nkind = "app"\nunit = "oc-manager-app.service"\nacts = ["away_control", ',
        1,
    ) + """
[[non_session_actors]]
id = "job:test-away"
kind = "job"
unit = "test-away.service"
acts = ["away_control"]
"""
    config = tmp_path / name
    config.write_text(updated)
    return config


def test_app_away_acts_carry_actual_request_door_and_preserve_x14_and_non_app_doors(store, monkeypatch, tmp_path):
    """App-attested ManagerAway acts carry the explicit request door into F4 X14; non-App callers stay door=None."""
    config = _write_away_ownership_config(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", config)
    monkeypatch.setattr(identity, "attested_unit", lambda **kw: ("app", "oc-manager-app"))
    owner = _owner(store, NOW)
    room = Room.over(store)

    def assert_invalid_door(fn):
        before = [dict(row) for row in store.read("SELECT * FROM messages ORDER BY id")]
        for bad_door in (None, "", "tailscale:dan", "cloudflare_access:"):
            with pytest.raises(StateRefused) as caught:
                fn(bad_door)
            assert caught.value.code == "invalid_door"
            assert [dict(row) for row in store.read("SELECT * FROM messages ORDER BY id")] == before

    # 1. Invalid/missing doors refuse via unchanged F4 X14 before any row is written; valid Dan door 1 succeeds.
    assert_invalid_door(lambda d: owner.set_hold(OP, attested_actor=True, env={}, door=d))
    held = owner.set_hold(OP, attested_actor=True, env={}, door="cloudflare_access:dan@example.com")
    assert held["sender"] == "app:oc-manager-app"
    assert held["door"] == "cloudflare_access:dan@example.com"
    assert room.message(held["id"])["data"]["door"] == "cloudflare_access:dan@example.com"

    # Empty release refuses invalid/missing door without writing, then carries actual door on not_holding.
    assert_invalid_door(lambda d: owner.begin_catch_up(OP, attested_actor=True, env={}, door=d))
    empty_rel = owner.begin_catch_up(OP, attested_actor=True, env={}, door="loopback")
    assert empty_rel["mode"] == "not_holding" and empty_rel["door"] == "loopback"
    assert room.message(empty_rel["id"])["data"]["door"] == "loopback"
    assert store.read("SELECT id FROM messages WHERE key GLOB 'away-batch:*'") == []

    # 2. Non-empty release carries actual door onto BOTH away-batch:<op> descriptor and catching_up control;
    #    invalid door rolls back the entire transaction (zero descriptor, zero control).
    held2 = owner.set_hold(OP2, attested_actor=True, env={}, door="cloudflare_access:dan@example.com")
    assert held2["revision"] == 3 and held2["door"] == "cloudflare_access:dan@example.com"
    _insert(store, "app-door-member")
    assert_invalid_door(lambda d: owner.begin_catch_up(OP2, attested_actor=True, env={}, door=d))
    assert store.read("SELECT id FROM messages WHERE key=?", (f"away-batch:{OP2}",)) == []
    released = owner.begin_catch_up(OP2, attested_actor=True, env={}, door="paired:cred-1")
    assert released["mode"] == "catching_up" and released["revision"] == 4
    assert released["door"] == "paired:cred-1"
    descriptor = _row(store, store.read("SELECT id FROM messages WHERE key=?", (f"away-batch:{OP2}",))[0]["id"])
    assert descriptor["sender"] == "app:oc-manager-app" and descriptor["door"] == "paired:cred-1"
    assert room.message(descriptor["id"])["data"]["door"] == "paired:cred-1"
    assert room.message(released["id"])["data"]["door"] == "paired:cred-1"

    # 3. retry_catch_up carries actual door onto the new catching_up revision without touching the descriptor.
    assert_invalid_door(lambda d: owner.retry_catch_up(OP2, 4, attested_actor=True, env={}, door=d))
    retried = owner.retry_catch_up(OP2, 4, attested_actor=True, env={}, door="loopback")
    assert retried["revision"] == 5 and retried["door"] == "loopback"
    assert room.message(retried["id"])["data"]["door"] == "loopback"
    assert _row(store, descriptor["id"])["door"] == "paired:cred-1"

    # 4. insert_report shares _admit and carries actual door for app callers while refusing invalid doors.
    assert_invalid_door(lambda d: owner.insert_report(OP2, "[ap:REPDOOR]", "Report", attested_actor=True, env={}, door=d))
    report, created = owner.insert_report(
        OP2, "[ap:REPDOOR]", "Report body", attested_actor=True, env={}, door="loopback",
    )
    assert created and report["sender"] == "app:oc-manager-app"
    assert report["door"] == "loopback" and report["author_kind"] == "app_notice"
    assert room.message(report["id"])["data"]["door"] == "loopback"

    # 5. Engine-internal complete writes sender='engine' with door=None.
    _marked(store, report["id"])
    with store.write("state") as tx:
        assert worker._record_passed(
            tx, row=report, passed_to="ses-primary",
            cas=("state='passing' AND claim_pid=?", (WITNESS["pid"],)), now=NOW + 10,
        ) is not None
    done = room.manager_away()["data"]
    assert done["mode"] == "not_holding" and done["control_sender"] == "engine"
    assert _row(store, done["control_id"])["door"] is None

    # 6. Non-App callers (role:primary session and job:* attested unit) keep door=None, even if a stray door is passed.
    op_session = "33333333-3333-4333-8333-333333333333"
    s_env = {"OPENCODE_SESSION_ID": "ses-primary"}
    s_hold = owner.set_hold(op_session, caller="ses-primary", env=s_env, door="cloudflare_access:dan@example.com")
    assert s_hold["sender"] == "ses-primary" and s_hold["door"] is None
    _insert(store, "session-non-app-member")
    s_rel = owner.begin_catch_up(op_session, caller="ses-primary", env=s_env, door="paired:cred-1")
    assert s_rel["door"] is None
    assert _row(store, store.read("SELECT id FROM messages WHERE key=?", (f"away-batch:{op_session}",))[0]["id"])["door"] is None
    s_retry = owner.retry_catch_up(op_session, s_rel["revision"], caller="ses-primary", env=s_env, door="loopback")
    assert s_retry["door"] is None
    s_rep, _ = owner.insert_report(op_session, "[ap:REPSES]", "Session report", caller="ses-primary", env=s_env, door="loopback")
    assert s_rep["door"] is None
    _marked(store, s_rep["id"])
    with store.write("state") as tx:
        worker._record_passed(
            tx, row=s_rep, passed_to="ses-primary",
            cas=("state='passing' AND claim_pid=?", (WITNESS["pid"],)), now=NOW + 20,
        )

    op_job = "44444444-4444-4444-8444-444444444444"
    monkeypatch.setattr(identity, "attested_unit", lambda **kw: ("job", "test-away"))
    j_hold = owner.set_hold(op_job, attested_actor=True, env={}, door="cloudflare_access:dan@example.com")
    assert j_hold["sender"] == "job:test-away" and j_hold["door"] is None
    _insert(store, "job-non-app-member")
    j_rel = owner.begin_catch_up(op_job, attested_actor=True, env={}, door="paired:cred-1")
    assert j_rel["door"] is None
    assert _row(store, store.read("SELECT id FROM messages WHERE key=?", (f"away-batch:{op_job}",))[0]["id"])["door"] is None
    j_retry = owner.retry_catch_up(op_job, j_rel["revision"], attested_actor=True, env={}, door="loopback")
    assert j_retry["door"] is None
    j_rep, _ = owner.insert_report(op_job, "[ap:REPJOB]", "Job report", attested_actor=True, env={}, door="loopback")
    assert j_rep["door"] is None


def test_held_count_excludes_future_wakes_until_due_and_superseded_rows(store):
    _hold(store)
    _insert(store, "count-due-now")
    future = _insert(store, "count-future-ring", kind="ring", wake="at:3000")
    worker_input = _insert(store, "count-worker-input", to="ses-sender")
    _insert(store, "count-unmet-covered", kind="ring", wake=f"covered:{worker_input['id']}")
    old = _insert(store, "count-superseded-old")
    _insert(store, "count-superseded-replacement", supersedes=old["id"])
    Mail(store, clock=lambda: NOW).send(
        kind="notice", key="count-bypass", to="role:primary", body="Bypass",
        emergency=True, env={"OPENCODE_SESSION_ID": "ses-sender"},
    )

    assert Room.over(store, clock=lambda: NOW).manager_away()["data"]["held_count"] == 2
    assert Room.over(store, clock=lambda: 2999.9).manager_away()["data"]["held_count"] == 2
    assert Room.over(store, clock=lambda: 3000.0).manager_away()["data"]["held_count"] == 3

    _insert(store, "count-future-ring-v2", kind="ring", wake="at:4000", supersedes=future["id"])
    assert Room.over(store, clock=lambda: 3500.0).manager_away()["data"]["held_count"] == 2
    assert Room.over(store, clock=lambda: 4000.0).manager_away()["data"]["held_count"] == 3


def test_held_count_matches_release_member_count_and_arrived_since_release_uses_same_rule(store):
    _hold(store)
    due = _insert(store, "match-due")
    exact = _insert(store, "match-exact", to="ses-primary", kind="ask")
    due_ring = _insert(store, "match-due-ring", kind="ring", wake="at:1500")
    _insert(store, "match-future-ring", kind="ring", wake="at:3000")
    _insert(store, "match-unmet-covered", kind="ring", to="ses-primary", wake=f"covered:{exact['id']}")
    old = _insert(store, "match-old")
    replacement = _insert(store, "match-replacement", supersedes=old["id"])
    _session(store, "ses-former")
    _insert(store, "match-former", to="ses-former")
    Mail(store, clock=lambda: NOW).send(
        kind="notice", key="match-emergency", to="role:primary", body="Bypass",
        emergency=True, env={"OPENCODE_SESSION_ID": "ses-sender"},
    )

    before_release = Room.over(store, clock=lambda: NOW).manager_away()["data"]
    assert before_release["mode"] == "holding"
    assert before_release["held_count"] == 4

    control = _release(store)
    assert control["mode"] == "catching_up"
    batch = Room.over(store, clock=lambda: NOW).manager_away_batch(OP)["data"]
    after_release = Room.over(store, clock=lambda: NOW).manager_away()["data"]
    assert batch["descriptor"]["members"] == [due["id"], exact["id"], due_ring["id"], replacement["id"]]
    assert before_release["held_count"] == after_release["member_count"] == len(batch["descriptor"]["members"]) == 4
    assert after_release["held_count"] == 0
    assert after_release["arrived_since_release"] == 0

    _insert(store, "later-future", kind="ring", wake="at:3500")
    later_old = _insert(store, "later-old")
    _insert(store, "later-replacement", supersedes=later_old["id"])

    during = Room.over(store, clock=lambda: NOW).manager_away()["data"]
    assert during["held_count"] == 1
    assert during["arrived_since_release"] == 1

    mid = Room.over(store, clock=lambda: 3200.0).manager_away()["data"]
    assert mid["held_count"] == 2
    assert mid["arrived_since_release"] == 1

    later = Room.over(store, clock=lambda: 3500.0).manager_away()["data"]
    assert later["held_count"] == 3
    assert later["arrived_since_release"] == 2


def test_held_count_is_zero_when_only_future_or_superseded_rows_exist(store):
    _hold(store)
    _insert(store, "only-future-count", kind="ring", wake="at:3000")
    old = _insert(store, "only-superseded-old")
    _insert(store, "only-superseded-rep", kind="ring", wake="at:3100", supersedes=old["id"])

    before_release = Room.over(store, clock=lambda: NOW).manager_away()["data"]
    assert before_release["mode"] == "holding"
    assert before_release["held_count"] == 0
    assert _release(store)["mode"] == "not_holding"
    assert store.read("SELECT id FROM messages WHERE key GLOB 'away-batch:*'") == []


def test_is_held_now_guards_non_waiting_away_and_superseded_carry(store):
    from engine.msg.away import ManagerAway

    control = _hold(store)
    live = _insert(store, "guard-live")
    carried_root = _insert(store, "guard-carried-root")
    with store.write("state") as tx:
        tx.execute("UPDATE messages SET state='passed', passed_to='ses-primary', passed_seq=2 WHERE id=?", (carried_root["id"],))
        carried_alias, _ = messages.carry(tx, carried_root["id"], now=NOW)
    assert Room.over(store, clock=lambda: NOW).manager_away()["data"]["held_count"] == 2
    with store.write("state") as tx:
        assert ManagerAway.is_held_now(tx, _row(store, control["id"]), now=NOW) is False
        assert ManagerAway.is_held_now(tx, _row(store, carried_root["id"]), now=NOW) is False
        assert ManagerAway.is_held_now(tx, _row(store, live["id"]), now=NOW) is True
        assert ManagerAway.is_held_now(tx, _row(store, carried_alias["id"]), now=NOW) is True

    _insert(store, "guard-carried-replacement", wake="at:3000", supersedes=carried_root["id"])
    with store.write("state") as tx:
        assert ManagerAway.is_held_now(tx, _row(store, carried_alias["id"]), now=NOW) is False
        assert Room.over(store, clock=lambda: NOW).manager_away(tx=tx)["data"]["held_count"] == 1
    assert Room.over(store, clock=lambda: NOW).manager_away()["data"]["held_count"] == 1


# ------------------------------------------------------------------------------------ rev 13 tests


def _dan_report(store, operation=OP, body="Dan's Simple English report."):
    return _owner(store, NOW).insert_dan_report(
        operation, body, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"},
    )


def test_dan_report_passes_alone_and_ends_the_hold(store, tmp_path):
    from engine.msg.away import ManagerAway

    _hold(store)
    m_seat = _insert(store, "rev13-seat-member", to="role:primary")
    m_exact = _insert(store, "rev13-exact-member", to="ses-primary")
    _release(store)
    arr_seat = _insert(store, "rev13-arrival-seat", to="role:primary")
    arr_exact = _insert(store, "rev13-arrival-exact", to="ses-primary")

    dan_msg, created = _dan_report(store, OP, "Nothing needs you right now.")
    assert created is True
    assert dan_msg["key"] == f"catch-up:{OP}:dan"
    assert dan_msg["kind"] == "notice" and dan_msg["ref"] is None
    assert _claim(store, dan_msg["id"])[0]
    assert _claim(store, arr_seat["id"])[1] == "manager_away"
    assert _claim(store, arr_exact["id"])[1] == "manager_away"

    assert _pass(store, dan_msg["id"], tmp_path)["outcome"] == "passed"
    dan_passed = _row(store, dan_msg["id"])
    status = Room.over(store).manager_away()["data"]
    assert status["mode"] == "not_holding"
    assert status["record"] is not None
    assert status["record"]["operation"] == OP
    assert status["record"]["dan_report"] == {"id": dan_msg["id"], "state": "passed"}

    for mid in (m_seat["id"], m_exact["id"]):
        row = _row(store, mid)
        assert row["state"] == "waiting"
        with store.write("state") as tx:
            assert ManagerAway.delivery_hold(tx, row) == "batch_alias_pending"

    # Arrivals are admitted even though the older members still wait.
    assert _claim(store, arr_seat["id"])[0]
    assert _claim(store, arr_exact["id"])[0]
    assert _pass(store, arr_seat["id"], tmp_path)["outcome"] == "passed"
    assert _pass(store, arr_exact["id"], tmp_path)["outcome"] == "passed"

    reply = _insert(store, "rev13-dan-reply", to="role:primary", body="Thanks, look at X.")
    assert _claim(store, reply["id"])[0]
    assert _pass(store, reply["id"], tmp_path)["outcome"] == "passed"
    reply_seq = _row(store, reply["id"])["passed_seq"]

    # Covering Dan's report or his reply covers neither waiting member.
    with store.write("state") as tx:
        for seq in (dan_passed["passed_seq"], reply_seq):
            tx.execute("UPDATE sessions SET covered_seq=?, stop_kind='done' WHERE id='ses-primary'", (seq,))
            assert not messages.evaluate_wake(tx, {"kind": "ring", "wake": f"covered:{m_seat['id']}"}, now=NOW)[0]
            assert not messages.evaluate_wake(tx, {"kind": "ring", "wake": f"covered:{m_exact['id']}"}, now=NOW)[0]

    # Now the record's message passes: members in descriptor order, record last, all sequences > reply_seq.
    rec_msg = _report(store, OP)
    assert _pass(store, rec_msg["id"], tmp_path)["outcome"] == "passed"
    s1, s2, sr = (_row(store, mid)["passed_seq"] for mid in (m_seat["id"], m_exact["id"], rec_msg["id"]))
    assert reply_seq < s1 < s2 < sr
    assert Room.over(store).manager_away()["data"]["record"] is None

    # Covering the record covers both members.
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET covered_seq=?, stop_kind='done' WHERE id='ses-primary'", (sr,))
        assert messages.evaluate_wake(tx, {"kind": "ring", "wake": f"covered:{m_seat['id']}"}, now=NOW)[0]
        assert messages.evaluate_wake(tx, {"kind": "ring", "wake": f"covered:{m_exact['id']}"}, now=NOW)[0]


def test_held_row_never_blocks_and_open_rows_keep_their_order(store, tmp_path):
    _hold(store)
    _insert(store, "fifo-member")
    _release(store)
    dan_msg, _ = _dan_report(store, OP)
    assert _pass(store, dan_msg["id"], tmp_path)["outcome"] == "passed"

    first_open = _insert(store, "fifo-open-1")
    second_open = _insert(store, "fifo-open-2")
    assert _claim(store, first_open["id"])[0]
    assert _claim(store, second_open["id"])[1] == "not_oldest_due"
    assert _pass(store, first_open["id"], tmp_path)["outcome"] == "passed"
    assert _claim(store, second_open["id"])[0]

    # Emergency and catch-up rows still bypass during a hold; other recipients keep strict FIFO.
    _hold(store, OP2)
    held_new = _insert(store, "fifo-held-op2")
    assert _claim(store, held_new["id"])[1] == "manager_away"
    emg, _ = Mail(store, clock=lambda: NOW).send(
        kind="notice", key="fifo-emg", to="role:primary", body="Emergency",
        emergency=True, env={"OPENCODE_SESSION_ID": "ses-sender"},
    )
    rec = _report(store, OP)
    assert _claim(store, emg["id"])[0]
    assert _claim(store, rec["id"])[1] == "not_oldest_due"
    assert _pass(store, emg["id"], tmp_path)["outcome"] == "passed"
    assert _claim(store, rec["id"])[0]

    other1 = _insert(store, "other-fifo-1", to="ses-sender")
    other2 = _insert(store, "other-fifo-2", to="ses-sender")
    assert _claim(store, other1["id"])[0]
    assert _claim(store, other2["id"])[1] == "not_oldest_due"


def test_dan_report_is_one_row_per_release(store, tmp_path):
    _hold(store)
    _insert(store, "one-row-member")
    _release(store)
    first, c1 = _dan_report(store, OP, "Original Dan body")
    assert c1 is True
    second, c2 = _dan_report(store, OP, "Changed Dan body")
    assert c2 is False and second["id"] == first["id"] and second["body"] == "Original Dan body"
    _owner(store, NOW + 5).retry_catch_up(OP, 2, caller="ses-primary", env={"OPENCODE_SESSION_ID": "ses-primary"})
    third, c3 = _dan_report(store, OP, "Post-retry Dan body")
    assert c3 is False and third["id"] == first["id"] and third["body"] == "Original Dan body"
    assert _pass(store, first["id"], tmp_path)["outcome"] == "passed"
    fourth, c4 = _dan_report(store, OP, "Post-pass Dan body")
    assert c4 is False and fourth["id"] == first["id"] and fourth["body"] == "Original Dan body"


def test_hold_works_while_a_release_is_pending(store, tmp_path):
    owner = _owner(store, NOW)
    env = {"OPENCODE_SESSION_ID": "ses-primary"}
    _hold(store, OP)
    m1 = _insert(store, "hold-pending-m1")
    rel1 = _release(store, OP)
    assert rel1["mode"] == "catching_up"

    # Repeating the current operation writes nothing in catching_up.
    count = store.read("SELECT COUNT(*) FROM messages")[0][0]
    assert owner.set_hold(OP, caller="ses-primary", env=env)["id"] == rel1["id"]
    assert store.read("SELECT COUNT(*) FROM messages")[0][0] == count

    # A new operation starts a new hold even while OP is catching_up.
    hold2 = owner.set_hold(OP2, caller="ses-primary", env=env)
    assert hold2["mode"] == "holding" and hold2["operation"] == OP2 and hold2["revision"] == rel1["revision"] + 1

    # Both messages of OP still pass, OP's member settles with the record, and OP2 stays holding.
    dan1, _ = _dan_report(store, OP)
    assert _pass(store, dan1["id"], tmp_path)["outcome"] == "passed"
    assert Room.over(store).manager_away()["data"]["mode"] == "holding"
    assert Room.over(store).manager_away()["data"]["operation"] == OP2
    rec1 = _report(store, OP)
    assert _pass(store, rec1["id"], tmp_path)["outcome"] == "passed"
    assert _row(store, m1["id"])["state"] == "passed"
    assert Room.over(store).manager_away()["data"]["mode"] == "holding"
    assert Room.over(store).manager_away()["data"]["operation"] == OP2

    # Repeating OP2 while holding or after it ends (not_holding) writes nothing.
    count = store.read("SELECT COUNT(*) FROM messages")[0][0]
    assert owner.set_hold(OP2, caller="ses-primary", env=env)["id"] == hold2["id"]
    assert store.read("SELECT COUNT(*) FROM messages")[0][0] == count
    rel2 = _release(store, OP2)
    assert rel2["mode"] == "not_holding"
    count = store.read("SELECT COUNT(*) FROM messages")[0][0]
    assert owner.set_hold(OP2, caller="ses-primary", env=env)["id"] == rel2["id"]
    assert store.read("SELECT COUNT(*) FROM messages")[0][0] == count

    # Hold in not_holding while an earlier release is pending starts a new hold.
    op3 = "33333333-3333-4333-8333-333333333333"
    op4 = "44444444-4444-4444-8444-444444444444"
    owner.set_hold(op3, caller="ses-primary", env=env)
    _insert(store, "hold-pending-m3")
    _release(store, op3)
    dan3, _ = _dan_report(store, op3)
    assert _pass(store, dan3["id"], tmp_path)["outcome"] == "passed"
    assert Room.over(store).manager_away()["data"]["mode"] == "not_holding"
    hold4 = owner.set_hold(op4, caller="ses-primary", env=env)
    assert hold4["mode"] == "holding" and hold4["operation"] == op4


def test_second_release_keeps_the_batches_apart(store, tmp_path):
    owner = _owner(store, NOW)
    env = {"OPENCODE_SESSION_ID": "ses-primary"}

    # Order A: settle batch 2 first, then batch 1.
    _hold(store, OP)
    m1 = _insert(store, "batch1-m1")
    _release(store, OP)
    owner.set_hold(OP2, caller="ses-primary", env=env)
    m2 = _insert(store, "batch2-m2")
    _release(store, OP2)

    b1 = Room.over(store).manager_away_batch(OP)["data"]["descriptor"]["members"]
    b2 = Room.over(store).manager_away_batch(OP2)["data"]["descriptor"]["members"]
    assert b1 == [m1["id"]] and b2 == [m2["id"]]

    rec2 = _report(store, OP2)
    assert _pass(store, rec2["id"], tmp_path)["outcome"] == "passed"
    assert _row(store, m2["id"])["state"] == "passed"
    assert _row(store, m1["id"])["state"] == "waiting"

    rec1 = _report(store, OP)
    assert _pass(store, rec1["id"], tmp_path)["outcome"] == "passed"
    assert _row(store, m1["id"])["state"] == "passed"

    # Order B: settle older batch first, then newer batch.
    op3 = "33333333-3333-4333-8333-333333333333"
    op4 = "44444444-4444-4444-8444-444444444444"
    owner.set_hold(op3, caller="ses-primary", env=env)
    m3 = _insert(store, "batch3-m3")
    _release(store, op3)
    owner.set_hold(op4, caller="ses-primary", env=env)
    m4 = _insert(store, "batch4-m4")
    _release(store, op4)

    rec3 = _report(store, op3)
    assert _pass(store, rec3["id"], tmp_path)["outcome"] == "passed"
    assert _row(store, m3["id"])["state"] == "passed"
    assert _row(store, m4["id"])["state"] == "waiting"
    rec4 = _report(store, op4)
    assert _pass(store, rec4["id"], tmp_path)["outcome"] == "passed"
    assert _row(store, m4["id"])["state"] == "passed"


def test_pending_record_reads_two_stored_rows(store, tmp_path):
    from engine.msg.away import ManagerAway

    env = {"OPENCODE_SESSION_ID": "ses-primary"}
    with store.read_snapshot() as snap:
        from engine.room import _SnapshotTx
        assert ManagerAway.pending_record(_SnapshotTx(snap)) is None

    # Empty release leaves nothing pending.
    _hold(store, OP)
    _release(store, OP)
    with store.write("state") as tx:
        assert ManagerAway.pending_record(tx) is None

    # First pending release OP2 at rev 4 (away_since=1000, control_created_at=NOW).
    _owner(store, 1000.0).set_hold(OP2, caller="ses-primary", env=env)
    m1 = _insert(store, "pend-m1")
    rel1 = _owner(store, NOW).begin_catch_up(OP2, caller="ses-primary", env=env)
    with store.write("state") as tx:
        p = ManagerAway.pending_record(tx)
        assert p == {
            "operation": OP2, "revision": rel1["revision"], "through": m1["id"],
            "member_count": 1, "away_since": 1000.0, "control_created_at": NOW, "dan_report": None,
        }

    # End-of-hold control (Dan's report passes) changes no revision, updates dan_report.
    dan1, _ = _dan_report(store, OP2)
    assert _pass(store, dan1["id"], tmp_path)["outcome"] == "passed"
    with store.write("state") as tx:
        p = ManagerAway.pending_record(tx)
        assert p["operation"] == OP2 and p["revision"] == rel1["revision"]
        assert p["dan_report"] == {"id": dan1["id"], "state": "passed"}

    # Second pending release OP3: newest Release wins by default; explicit operation still selects OP2.
    op3 = "33333333-3333-4333-8333-333333333333"
    _owner(store, 2100.0).set_hold(op3, caller="ses-primary", env=env)
    _insert(store, "pend-m2")
    rel2 = _owner(store, 2200.0).begin_catch_up(op3, caller="ses-primary", env=env)
    with store.write("state") as tx:
        assert ManagerAway.pending_record(tx)["operation"] == op3
        assert ManagerAway.pending_record(tx)["revision"] == rel2["revision"]
        assert ManagerAway.pending_record(tx, operation=OP2)["revision"] == rel1["revision"]

    # Retry on OP2 advances only OP2's revision so OP2 now leads; away_since/control_created_at stay from rel1.
    retry_op2 = _owner(store, 2300.0).retry_catch_up(OP2, rel2["revision"], caller="ses-primary", env=env)
    with store.write("state") as tx:
        top = ManagerAway.pending_record(tx)
        assert top["operation"] == OP2 and top["revision"] == retry_op2["revision"]
        assert top["away_since"] == 1000.0 and top["control_created_at"] == NOW
        assert ManagerAway.pending_record(tx, operation=op3)["revision"] == rel2["revision"]

    # Rev 12 style retry row (no retry key, mode='catching_up', operation=op3) advances op3's revision.
    with store.write("state") as tx:
        cur = ManagerAway.current(tx)
        old_style = ManagerAway._control(tx, cur, op3, "catching_up", 2100.0, "ses-primary", 2400.0)
        assert "retry" not in json.loads(old_style["body"])
        assert ManagerAway.pending_record(tx)["operation"] == op3
        assert ManagerAway.pending_record(tx)["revision"] == old_style["revision"]
        assert ManagerAway.pending_record(tx, operation=op3)["control_created_at"] == 2200.0

    # Once catch-up:<op> exists in any Mail state, that release is no longer pending.
    rec_op3 = _report(store, op3)
    for st in ("waiting", "passing", "passed", "not known", "returned"):
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state=? WHERE id=?", (st, rec_op3["id"]))
            assert ManagerAway.pending_record(tx, operation=op3) is None
            assert ManagerAway.pending_record(tx)["operation"] == OP2
    _report(store, OP2)
    with store.write("state") as tx:
        assert ManagerAway.pending_record(tx) is None


def test_retry_names_its_release_and_changes_no_mode(store, tmp_path):
    from engine.msg.away import ManagerAway

    env = {"OPENCODE_SESSION_ID": "ses-primary"}
    owner = _owner(store, NOW + 10)
    _hold(store, OP)
    _insert(store, "retry-modes-m1")
    rel1 = _release(store, OP)

    # 1. Retry in catching_up.
    r1 = owner.retry_catch_up(OP, rel1["revision"], caller="ses-primary", env=env)
    assert json.loads(r1["body"]) == {
        "v": 1, "revision": 3, "operation": OP, "mode": "catching_up", "away_since": 1000.0, "retry": OP,
    }

    # 2. Retry in not_holding (after Dan's report ended the hold).
    dan1, _ = _dan_report(store, OP)
    assert _pass(store, dan1["id"], tmp_path)["outcome"] == "passed"
    cur_nh = Room.over(store).manager_away()["data"]
    assert cur_nh["mode"] == "not_holding"
    r2 = owner.retry_catch_up(OP, cur_nh["revision"], caller="ses-primary", env=env)
    assert json.loads(r2["body"]) == {
        "v": 1, "revision": cur_nh["revision"] + 1, "operation": OP,
        "mode": "not_holding", "away_since": None, "retry": OP,
    }

    # 3. Retry OP while holding OP2.
    h2 = _owner(store, 2500.0).set_hold(OP2, caller="ses-primary", env=env)
    r3 = owner.retry_catch_up(OP, h2["revision"], caller="ses-primary", env=env)
    assert json.loads(r3["body"]) == {
        "v": 1, "revision": h2["revision"] + 1, "operation": OP2,
        "mode": "holding", "away_since": 2500.0, "retry": OP,
    }
    assert Room.over(store).manager_away()["data"]["mode"] == "holding"
    assert Room.over(store).manager_away()["data"]["operation"] == OP2

    # 4. Retry OP while catching_up on OP2; only OP's pending revision advances.
    _insert(store, "retry-modes-m2")
    rel2 = _owner(store, 2600.0).begin_catch_up(OP2, caller="ses-primary", env=env)
    r4 = owner.retry_catch_up(OP, rel2["revision"], caller="ses-primary", env=env)
    assert json.loads(r4["body"]) == {
        "v": 1, "revision": rel2["revision"] + 1, "operation": OP2,
        "mode": "catching_up", "away_since": 2500.0, "retry": OP,
    }
    with store.write("state") as tx:
        assert ManagerAway.pending_record(tx, operation=OP)["revision"] == r4["revision"]
        assert ManagerAway.pending_record(tx, operation=OP2)["revision"] == rel2["revision"]

    # Refusals: stale rev -> away_moved; unknown op -> not_catching_up; report present -> report_already_exists.
    with pytest.raises(StateRefused) as caught:
        owner.retry_catch_up(OP, rel2["revision"], caller="ses-primary", env=env)
    assert caught.value.code == "away_moved"
    with pytest.raises(StateRefused) as caught:
        owner.retry_catch_up("99999999-9999-4999-8999-999999999999", r4["revision"], caller="ses-primary", env=env)
    assert caught.value.code == "not_catching_up"
    _report(store, OP)
    with pytest.raises(StateRefused) as caught:
        owner.retry_catch_up(OP, r4["revision"], caller="ses-primary", env=env)
    assert caught.value.code == "report_already_exists"


def test_neither_message_can_be_dropped_while_a_member_waits(store, tmp_path):
    env = {"OPENCODE_SESSION_ID": "ses-primary"}
    _hold(store, OP)
    member = _insert(store, "drop-guard-member")
    _release(store, OP)
    dan_msg, _ = _dan_report(store, OP)

    # 1. Dan's message not known before passing (mode catching_up): drop refused, resend works.
    with store.write("state") as tx:
        tx.execute("UPDATE messages SET state='not known', passed_to='ses-primary' WHERE id=?", (dan_msg["id"],))
        with pytest.raises(StateRefused) as caught:
            messages.resolve_not_known(tx, id=dan_msg["id"], action="drop", caller="ses-primary", env=env, now=NOW)
        assert caught.value.code == "catch_up_report_pending"
        assert messages.resolve_not_known(tx, id=dan_msg["id"], action="resend", caller="ses-primary", env=env, now=NOW)["state"] == "waiting"

    # 2. Record message not known BEFORE Dan's report passes: drop refused.
    rec_msg = _report(store, OP)
    with store.write("state") as tx:
        tx.execute("UPDATE messages SET state='not known', passed_to='ses-primary' WHERE id=?", (rec_msg["id"],))
        with pytest.raises(StateRefused) as caught:
            messages.resolve_not_known(tx, id=rec_msg["id"], action="drop", caller="ses-primary", env=env, now=NOW)
        assert caught.value.code == "catch_up_report_pending"
        messages.resolve_not_known(tx, id=rec_msg["id"], action="resend", caller="ses-primary", env=env, now=NOW)

    # 3. Dan's report passes -> mode is now not_holding, member STILL waits. Record drop MUST still refuse!
    assert _pass(store, dan_msg["id"], tmp_path)["outcome"] == "passed"
    assert Room.over(store).manager_away()["data"]["mode"] == "not_holding"
    with store.write("state") as tx:
        tx.execute("UPDATE messages SET state='not known', passed_to='ses-primary' WHERE id=?", (rec_msg["id"],))
        with pytest.raises(StateRefused) as caught:
            messages.resolve_not_known(tx, id=rec_msg["id"], action="drop", caller="ses-primary", env=env, now=NOW)
        assert caught.value.code == "catch_up_report_pending"
        assert messages.resolve_not_known(tx, id=rec_msg["id"], action="resend", caller="ses-primary", env=env, now=NOW)["state"] == "waiting"

    # 4. Handover: rec_msg passed to outgoing holder while member still waits, carried copy is not known -> drop refused, resend works.
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET holds_seat=0 WHERE id='ses-primary'")
        tx.execute("UPDATE messages SET state='passed', passed_to='ses-primary', passed_seq=99 WHERE id=?", (rec_msg["id"],))
    env_new = _session(store, "ses-new", primary=True)
    with store.write("state") as tx:
        carried_rec, _ = messages.carry(tx, rec_msg["id"], now=NOW)
        tx.execute("UPDATE messages SET state='not known', passed_to='ses-new' WHERE id=?", (carried_rec["id"],))
        with pytest.raises(StateRefused) as caught:
            messages.resolve_not_known(tx, id=carried_rec["id"], action="drop", caller="ses-new", env=env_new, now=NOW)
        assert caught.value.code == "catch_up_report_pending"
        assert messages.resolve_not_known(tx, id=carried_rec["id"], action="resend", caller="ses-new", env=env_new, now=NOW)["state"] == "waiting"

    # 5. Once the batch settles, a later carried copy can be dropped as before.
    assert _pass(store, carried_rec["id"], tmp_path)["outcome"] == "passed"
    assert _row(store, member["id"])["state"] == "passed"
    with store.write("state") as tx:
        carried_again, _ = messages.carry(tx, carried_rec["id"], now=NOW)
        tx.execute("UPDATE messages SET state='not known', passed_to='ses-new' WHERE id=?", (carried_again["id"],))
        dropped = messages.resolve_not_known(tx, id=carried_again["id"], action="drop", caller="ses-new", env=env_new, now=NOW)
        assert dropped["state"] == "returned" and dropped["returned_why"] == "dropped"


def test_release_before_a_message_leaves_it_out(store, tmp_path):
    env = {"OPENCODE_SESSION_ID": "ses-primary"}
    _hold(store, OP)
    held_member = _insert(store, "before-member")
    dan_send = _insert(store, "before-dan-send")
    rel = _owner(store, NOW).begin_catch_up(OP, before=dan_send["id"], caller="ses-primary", env=env)
    assert rel["mode"] == "catching_up"
    batch = Room.over(store).manager_away_batch(OP)["data"]
    assert batch["descriptor"]["through"] == dan_send["id"] - 1
    assert batch["descriptor"]["members"] == [held_member["id"]]
    assert dan_send["id"] not in batch["descriptor"]["members"]
    # Dan's Send passes once Dan's report ends the hold.
    dan_rep, _ = _dan_report(store, OP)
    assert _pass(store, dan_rep["id"], tmp_path)["outcome"] == "passed"
    assert _pass(store, dan_send["id"], tmp_path)["outcome"] == "passed"

    # With nothing else held before Dan's Send, the release is empty and his Send is claimable at once.
    _owner(store, NOW).set_hold(OP2, caller="ses-primary", env=env)
    dan_only = _insert(store, "before-dan-only")
    rel2 = _owner(store, NOW).begin_catch_up(OP2, before=dan_only["id"], caller="ses-primary", env=env)
    assert rel2["mode"] == "not_holding"
    assert store.read("SELECT id FROM messages WHERE key=?", (f"away-batch:{OP2}",)) == []
    assert _claim(store, dan_only["id"])[0]
