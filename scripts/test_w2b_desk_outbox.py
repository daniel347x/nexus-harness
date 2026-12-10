"""Immutable W2-B P2 acceptance: the Desk and Mail share one atomic outbox."""
from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

import engine.desk as engine_desk
from engine.desk import Desk
from engine.msg import Mail
from engine.store import Store, StoreError
from test_w2b_mail_gate_lock_order import (
    PROGRAM, SCRIPTS, T0, invoke, live, mailbox, require_feature, row, send,
)


RUN = "DK-20261210-110000"
REF = "B0843.1"


def desk(world):
    for name in ("message_key", "delivery_valid", "project_delivery_state", "mirror_mail"):
        require_feature(engine_desk, name, f"P2 must export engine.desk.{name}")
    live(world)
    if "mail" in inspect.signature(Desk).parameters:
        result = Desk(world.store, mail=world.mail)
    else:
        result = Desk(world.store)
        result.mail = world.mail
    world.mail.desk_mirror = engine_desk.mirror_mail
    with world.store.write("desk") as tx:
        tx.execute("UPDATE desk_counters SET value=1,text_value='live' WHERE key='cutover_state'")
    result.create_run(RUN, "Desk-111", "B0843",
                      [{"ref": REF, "inbox_n": 843, "program": PROGRAM,
                        "sender": "A local Conductor", "reply_address": f"program:{PROGRAM}", "accepted": True}],
                      state="running", now_ms=round(T0 * 1000))
    return result


def payload(outcome="settled", **changes):
    return dict(outcome=outcome, title="A local ruling", question="Which owner writes the state?",
                ruling="Use one schema and one API.", notes=[], rests_on=[], **changes)


def delivery(*, when=None):
    return {"target_address": f"program:{PROGRAM}", "fallback_program": PROGRAM,
            "message_text": "The Desk ruled: use one schema and one API.",
            **({"when": when} if when is not None else {})}


def commit(d, outcome="settled", *, when=None):
    return d.commit_ruling(RUN, REF, payload(outcome),
                           delivery=delivery(when=when) if outcome != "to-dan" else None,
                           now_ms=round(T0 * 1000))


@pytest.mark.parametrize("when", [None, "idle"], ids=["default now", "explicit idle"])
@pytest.mark.parametrize("operation", ["commit ruling", "finish run"])
def test_ruling_and_finish_commit_the_domain_and_mail_in_one_outbox(tmp_path, monkeypatch, operation, when):
    with mailbox(tmp_path, monkeypatch) as w:
        d = desk(w)
        if when == "idle":
            import oc_desk
            verb = "rule" if operation == "commit ruling" else "finish"
            cli = [verb, "--run", RUN, "--when", "idle"]
            if verb == "rule":
                cli += ["--file", str(tmp_path / "a-local-draft.json")]
            assert oc_desk.build_parser().parse_args(cli).when == "idle"
        if operation == "finish run":
            commit(d, "to-dan")
        observed = []
        original = Mail.send

        def enqueue(instance, **kwargs):
            tx = kwargs.get("tx")
            assert tx is not None and tx.modules == frozenset(("desk", "msg"))
            assert tx.store.db.in_transaction
            result = original(instance, **kwargs)
            # An independent reader cannot see either half before commit.
            with Store.reader(w.path) as reader:
                assert not reader.read("SELECT id FROM msg_messages WHERE id=?", (result["id"],))
            observed.append((kwargs.copy(), result))
            return result

        monkeypatch.setattr(Mail, "send", enqueue)
        if operation == "commit ruling":
            ruling, _, created = commit(d, when=when)
            assert created
            about = ruling["id"]
        else:
            notice = {"message_text": "A card for Dan awaits.", **({"when": when} if when else {})}
            finished, _ = d.finish_run(RUN, card_notice_payload=notice, now_ms=round(T0 * 1000))
            assert finished["state"] == "finished"
            about = f"run:{RUN}"
        assert len(observed) == 1, "P2 must enqueue exactly the new domain message"
        fields, message = observed[0]
        actual = row(w.store, message["id"])
        assert actual["kind"] == "ruling" and actual["when"] == (when or "now")
        assert actual["about"] == about and actual["wake_landed"] == 0
        assert actual["key"].startswith("desk:") and fields["tx"].modules == frozenset(("desk", "msg"))
        source = w.store.read("SELECT * FROM desk_runs WHERE run_id=?", (RUN,))[0]
        if operation == "commit ruling":
            assert w.store.read("SELECT ruling_id FROM desk_run_items WHERE run_id=? AND item_ref=?",
                                (RUN, REF))[0][0] == actual["about"]
        else:
            assert source["state"] == "finished"
        assert not w.native.calls


@pytest.mark.parametrize("operation", ["commit ruling", "finish run"])
@pytest.mark.parametrize("failure", ["before enqueue", "after enqueue"])
def test_desk_outbox_failure_has_no_orphan_ruling_run_or_message(tmp_path, monkeypatch, operation, failure):
    with mailbox(tmp_path, monkeypatch) as w:
        d = desk(w)
        if operation == "finish run":
            commit(d, "to-dan")
        before = {table: [tuple(r) for r in w.store.read(f"SELECT * FROM {table}")] for table in (
            "desk_runs", "desk_rulings", "desk_run_items", "desk_seq_log", "msg_messages")}
        original = Mail.send

        def fail(instance, **kwargs):
            tx = kwargs.get("tx")
            assert tx is not None and tx.modules == frozenset(("desk", "msg"))
            if failure == "after enqueue":
                original(instance, **kwargs)
            raise StoreError("A local Desk outbox failure")

        monkeypatch.setattr(Mail, "send", fail)
        with pytest.raises(StoreError, match="A local Desk outbox failure"):
            if operation == "commit ruling":
                commit(d)
            else:
                d.finish_run(RUN, card_notice_payload={"message_text": "A card for Dan awaits."},
                             now_ms=round(T0 * 1000))
        assert {table: [tuple(r) for r in w.store.read(f"SELECT * FROM {table}")] for table in before} == before


@pytest.mark.parametrize("message,attempt,expected", [
    ({"state": "pending"}, None, "pending"),
    ({"state": "delivering"}, {"state": "sending", "write_started_at": None}, "claimed"),
    ({"state": "delivering"}, {"state": "sending", "write_started_at": T0}, "dispatched"),
    ({"state": "delivered", "consumed_state": "consumed"}, {"state": "admitted"}, "delivered"),
    ({"state": "delivered", "consumed_state": "unknown"}, {"state": "admitted"}, "queued"),
    ({"state": "delivered", "consumed_state": "not_consumed"}, {"state": "admitted"}, "queued"),
    ({"state": "delivered", "why": "log_only"}, None, "logged"),
    ({"state": "uncertain"}, {"state": "uncertain"}, "uncertain"),
    ({"state": "withdrawn"}, None, "superseded"),
    ({"state": "held"}, None, "held"),
    ({"state": "returned"}, None, "returned"),
], ids=["pending", "pre-mark claim", "post-mark dispatch", "positive consumption", "unknown consumption",
        "non-consumption", "log only", "uncertain", "withdrawn", "held", "returned"])
def test_project_delivery_state_uses_delivery_and_positive_consumption(message, attempt, expected):
    project = require_feature(engine_desk, "project_delivery_state", "P2 is missing the sole delivery state projector")
    fields = {"kind": "ruling", "consumed_state": "unknown", "disposition": None, **message}
    assert project(fields, attempt) == expected


@pytest.mark.parametrize("outcome,state,expected", [
    (outcome, state, state in (("active",) if outcome == "to-manager" else ("active", "confirmed")))
    for outcome in ("settled", "to-manager")
    for state in ("active", "confirmed", "answered", "overruled", "wiped")
])
def test_delivery_valid_keeps_ruling_to_manager_distinct_from_program(
    tmp_path, monkeypatch, outcome, state, expected
):
    with mailbox(tmp_path, monkeypatch) as w:
        d = desk(w)
        ruling, _, _ = commit(d, outcome)
        with w.store.write("desk") as tx:
            tx.execute("UPDATE desk_rulings SET state=? WHERE ruling_id=?", (state, ruling["id"]))
            assert engine_desk.delivery_valid(tx, ruling["id"]) is expected
            assert engine_desk.delivery_valid(tx, "DR-19990101-404") is False
            assert engine_desk.delivery_valid(tx, "not a structured Desk identity") is False


@pytest.mark.parametrize("finished,shown,expected", [(False, True, False), (True, False, False), (True, True, True)])
def test_delivery_valid_card_notice_requires_finished_run_and_live_cards(
    tmp_path, monkeypatch, finished, shown, expected
):
    with mailbox(tmp_path, monkeypatch) as w:
        d = desk(w)
        ruling, _, _ = commit(d, "to-dan")
        with w.store.write("desk") as tx:
            tx.execute("UPDATE desk_runs SET state=? WHERE run_id=?", ("finished" if finished else "running", RUN))
            tx.execute("UPDATE desk_rulings SET state=? WHERE ruling_id=?",
                       ("active" if shown else "answered", ruling["id"]))
            assert engine_desk.delivery_valid(tx, f"run:{RUN}") is expected


@pytest.mark.parametrize("state", ["held", "returned", "delivered"])
def test_desk_mirror_converts_seconds_to_milliseconds_and_advances_sequence(tmp_path, monkeypatch, state):
    with mailbox(tmp_path, monkeypatch) as w:
        d = desk(w)
        ruling, _, _ = commit(d)
        m = dict(w.store.read("SELECT * FROM msg_messages WHERE about=?", (ruling["id"],))[0])
        before_seq = w.store.read("SELECT value FROM desk_counters WHERE key='ruling_seq'")[0][0]
        w.clock.now += 0.1236
        w.mail.settle(m["id"], attempt_id=None, state=state, extra_modules=("desk",),
                      consumed_state="consumed" if state == "delivered" else None)
        hot = w.store.read("SELECT * FROM desk_rulings WHERE ruling_id=?", (ruling["id"],))[0]
        assert hot["delivery_state"] == state
        assert hot["updated_at_ms"] == round(w.clock.now * 1000)
        assert hot["updated_seq"] > before_seq
        assert w.store.read("SELECT chain_hash FROM desk_seq_log WHERE seq=?", (hot["updated_seq"],))
        assert d.ruling_by_id(ruling["id"])["sent"]["state"] == state


def test_desk_cli_rule_is_tempfail_until_mail_is_live(tmp_path, monkeypatch):
    import oc_desk
    with mailbox(tmp_path, monkeypatch) as w:
        d = desk(w)
        with w.store.write("msg") as tx:
            tx.execute("UPDATE msg_counters SET value=0,text_value='pre_cutover' WHERE key='cutover_state'")
        draft = tmp_path / "draft.json"
        draft.write_text(json.dumps({"item": REF, **payload()}), encoding="utf-8")
        cfg = {"engine_store_path": str(w.path), "state_dir": str(tmp_path / "desk"),
               "nexus_data": str(tmp_path / "no-nexus")}
        monkeypatch.setattr(oc_desk.config, "load", lambda *args, **kwargs: cfg)
        # main owns the CLI error mapping, rather than a test translating an exception.
        code = invoke(lambda: oc_desk.main(["rule", "--run", RUN, "--file", str(draft)]))
        assert code == 75, "P2 must fail closed on Mail pre-cutover, not run the legacy delivery seam"
        assert not w.store.read("SELECT * FROM desk_rulings")
        assert not w.store.read("SELECT * FROM msg_messages")


def test_desk_wake_cli_enqueues_not_before_without_a_shell_file(tmp_path, monkeypatch):
    import oc_desk
    assert "wake" in oc_desk.build_parser().format_help(), "P2 must expose desk wake --at"
    with mailbox(tmp_path, monkeypatch) as w:
        desk(w)
        cfg = {"engine_store_path": str(w.path), "state_dir": str(tmp_path / "desk"),
               "nexus_data": str(tmp_path / "no-nexus")}
        monkeypatch.setattr(oc_desk.config, "load", lambda *args, **kwargs: cfg)
        body = tmp_path / "wake.txt"
        body.write_text("Review this retained Desk reminder.", encoding="utf-8")
        code = invoke(lambda: oc_desk.main(
            ["wake", PROGRAM, "--at", "2027-01-15T09:00:00Z", "--file", str(body)]))
        assert code == 0
        rows = w.store.read("SELECT * FROM msg_messages WHERE kind='wake'")
        assert len(rows) == 1 and rows[0]["not_before"] == T0 + 3600
        assert rows[0]["recipient"] == f"program:{PROGRAM}"
        assert not list((tmp_path / "desk").rglob("*.sh"))


def test_desk_history_and_open_cards_keep_the_exact_json_shapes(tmp_path, monkeypatch, capsys):
    import oc_desk
    with mailbox(tmp_path, monkeypatch) as w:
        d = desk(w)
        ruling, _, _ = commit(d, "to-dan")
        cfg = {"nexus_data": str(tmp_path / "no-nexus")}
        args = oc_desk.build_parser().parse_args(["history", "--since", "0", "--json"])
        assert oc_desk.cmd_history(args, cfg, desk=d) == 0
        history = json.loads(capsys.readouterr().out)
        assert set(history) == {"schemaVersion", "since", "count", "rulings", "unreadable"}
        assert (history["schemaVersion"], history["since"], history["count"], history["unreadable"]) == (1, "0", 1, [])
        record = history["rulings"][0]
        assert set(record) == {
            "id", "state", "outcome", "level", "title", "question", "ruling", "recommend", "waiting", "gate1",
            "grill", "see_also", "item", "written", "bar", "notes", "rests_on", "fate", "sent",
        }
        assert record["id"] == ruling["id"] and record["outcome"] == "to-dan"
        assert set(record["written"]) == {"by", "desk", "run", "at"}
        assert set(record["sent"]) == {"at", "to", "label", "via", "state"}
        assert set(record["fate"]) == {"answered_by", "confirmed_by", "overruled_by", "wiped", "note"}
        args = oc_desk.build_parser().parse_args(["cards", "--open", "--json"])
        assert oc_desk.cmd_cards(args, cfg, desk=d) == 0
        assert json.loads(capsys.readouterr().out) == [record]


def test_p2_retires_delivery_owners_without_deleting_later_unit_tables():
    import oc_desk
    from engine.desk import sweep
    assert not (SCRIPTS / "engine" / "desk" / "delivery.py").exists(), "P2 must delete DeliverySeam's source file"
    assert not hasattr(oc_desk, "cmd_deliver") and not hasattr(Desk, "resolve_legacy_delivery")
    source = Path(sweep.__file__).read_text(encoding="utf-8")
    assert "DeliverySeam" not in source and "resolve_legacy_delivery" not in source
    assert "offer" in source and "explain" in source, "P2 must retain offer-transfer and explain-run sweep work"
