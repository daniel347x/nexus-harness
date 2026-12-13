"""Sibling notice obligations on the one real Mail authority, including interrupted dispatch recovery."""
import asyncio
import json
from contextlib import nullcontext
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import oc_history as history
import oc_meter_check as meter
import oc_memory_cap as memory
import memory_cap_exec as cap
from test_memory_cap import receipt, kernel_event, CALL
from test_oc_meter_check import ledger, call, report
from test_w2b_steer_ask_dr015 import cli_world


def delivery_route(w, monkeypatch, *, crash=False):
    import oc_steer
    import oc_managers
    import oc_archive_schedule
    calls = []
    async def directory(**kwargs):
        return {}
    async def route(args, text, target, *, who, state):
        calls.append(args.mail_key)
        rc = await oc_steer._enqueue_mail(args, recipient="role:primary", text=text, who=who, when="now",
            identity={"sender": "engine", "authority": "system", "sender_actor": "engine",
                      "sender_class": "system", "author_kind": "system_notice"},
            on_dispatch=None if crash else args.on_dispatch)
        if crash:
            raise RuntimeError("Interrupted after Mail commit")
        return rc
    monkeypatch.setattr(oc_managers, "manager_state", directory)
    monkeypatch.setattr(oc_managers, "read_own", lambda *a: {})
    monkeypatch.setattr(oc_archive_schedule, "local_duty", lambda state: state)
    monkeypatch.setattr(oc_steer, "run_manager", route)
    return calls


@pytest.mark.parametrize("terminal", ["returned", "withdrawn"])
def test_meter_crash_until_refresh_and_terminal_rearm(ledger, tmp_path, monkeypatch, terminal):
    db, db_path = ledger
    call(db)
    state_path = tmp_path / "meter.json"
    with cli_world(tmp_path / "mail", monkeypatch) as w:
        calls = delivery_route(w, monkeypatch, crash=True)
        meter.notify(report(db), db_path, path=state_path)
        original_key = meter.read_state(state_path)["pending"]["mail_key"]
        assert calls == [original_key]
        assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == 1
        meter.notify(report(db, until=101), db_path, path=state_path)
        saved = meter.read_state(state_path)
        assert saved["pending"]["phase"] == "sending"
        assert saved["pending"]["mail_key"] == original_key
        assert calls == [original_key], "key recovery must not call the sender again after until changes"
        msg = w.store.read("SELECT id FROM msg_messages WHERE key=?", (original_key,))[0][0]
        w.mail.settle(msg, attempt_id=None, state=terminal, why="No admission")
        calls = delivery_route(w, monkeypatch)
        meter.notify(report(db, until=102), db_path, path=state_path)
        saved = meter.read_state(state_path)
        assert saved["pending"]["phase"] == "sending"
        assert calls and calls[0] != original_key
        latest = w.store.read("SELECT id FROM msg_messages ORDER BY id DESC LIMIT 1")[0][0]
        w.mail.settle(latest, attempt_id=None, state="delivered")
        meter.notify(report(db, until=103), db_path, path=state_path)
        assert meter.read_state(state_path)["last_notice"]["phase"] == "admitted"
        assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == 2


@pytest.mark.parametrize("state", ["pending", "held", "uncertain", "delivering", "delivered", "returned", "withdrawn"])
def test_memory_mail_outcomes_and_retry_sequence(receipt, tmp_path, monkeypatch, state):
    config, _, path, _ = receipt
    memory.record_event(config, kernel_event(path, config.parent))
    with cli_world(tmp_path / "mail", monkeypatch) as w:
        calls = delivery_route(w, monkeypatch)
        assert asyncio.run(memory.deliver(config, CALL)) == 1
        assert cap.read_notice(config, CALL) == "sending"
        msg = w.store.read("SELECT id FROM msg_messages")[0][0]
        with w.store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state=? WHERE id=?", (state, msg))
        assert asyncio.run(memory.deliver(config, CALL)) == (0 if state == "delivered" else 1)
        assert len(calls) == 1
        phase = cap.read_notice(config, CALL)
        assert phase == ("admitted" if state == "delivered" else
                         "pending" if state in ("returned", "withdrawn") else "sending")
        if phase == "pending":
            assert asyncio.run(memory.deliver(config, CALL)) == 1
            assert len(calls) == 2 and calls[1].endswith(":2")


def test_memory_recovers_lost_dispatch_and_missing_committed_id_never_resends(receipt, tmp_path, monkeypatch):
    config, _, path, _ = receipt
    memory.record_event(config, kernel_event(path, config.parent))
    with cli_world(tmp_path / "mail", monkeypatch) as w:
        calls = delivery_route(w, monkeypatch, crash=True)
        with pytest.raises(RuntimeError, match="Interrupted"):
            asyncio.run(memory.deliver(config, CALL))
        assert cap.read_notice(config, CALL) == "pending"
        mid = w.store.read("SELECT id FROM msg_messages")[0][0]
        w.mail.settle(mid, attempt_id=None, state="delivered")
        assert asyncio.run(memory.deliver(config, CALL)) == 0
        assert len(calls) == 1
        memory.transition(config, CALL, "sending", {"backend": "mail", "mail_id": 999999})
        assert asyncio.run(memory.deliver(config, CALL)) == 1
        assert cap.read_notice(config, CALL) == "sending" and len(calls) == 1


def test_history_pending_delivered_and_terminal_retry_use_stable_mail_identity(tmp_path, monkeypatch):
    plan = {"programs": [], "summary": {}, "eligible": []}
    monkeypatch.setattr(history, "print_trim_plan", lambda plan: print("Eligibility date: a fixture"))
    with cli_world(tmp_path / "mail", monkeypatch) as w:
        calls = delivery_route(w, monkeypatch, crash=True)
        with pytest.raises(RuntimeError, match="Interrupted"):
            history._send_keep_plan(plan, delivery={"attempt_seq": 1, "mail_id": None})
        current = {"attempt_seq": 1, "mail_id": None}
        assert history._send_keep_plan(plan, delivery=current) == "pending"
        assert current["mail_id"] and len(calls) == 1
        w.mail.settle(current["mail_id"], attempt_id=None, state="returned")
        calls = delivery_route(w, monkeypatch)
        assert history._send_keep_plan(plan, delivery=current) == "pending"
        assert calls == ["history:keep-plan:2"] and current["attempt_seq"] == 2
        w.mail.settle(current["mail_id"], attempt_id=None, state="delivered")
        assert history._send_keep_plan(plan, delivery=current) == "delivered"
        assert len(calls) == 1


@pytest.mark.parametrize("outcome", ["pending", "delivered", "failed"])
def test_history_sweep_persists_in_final_transaction_and_pending_is_healthy(tmp_path, monkeypatch, outcome):
    import history_trim
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
    cfg = SimpleNamespace(trim_enabled=True, sweep_idle_hours=1, archive_path=tmp_path / "history" / "archive.sqlite3")
    monkeypatch.setattr(history, "history_lock", lambda *a, **k: nullcontext())
    monkeypatch.setattr(history, "tripwire_halt", lambda: None)
    monkeypatch.setattr(history, "_clean_original_temps", lambda *a: None)
    monkeypatch.setattr(history, "archive", lambda *a, **k: {"archived": 0, "unchanged": 0, "failed": 0})
    monkeypatch.setattr(history, "finish_archive_run", lambda *a, **k: None)
    monkeypatch.setattr(history_trim, "run", lambda *a, **k: {"plan": {}, "deleted": [], "failures": []})
    monkeypatch.setattr(history, "history_log", lambda *a: None)
    def send(plan, *, delivery):
        assert not con.in_transaction
        delivery.update(mail_id=42, attempt_seq=3)
        return outcome
    monkeypatch.setattr(history, "_send_keep_plan", send)
    result = history.sweep(con, cfg, sources=object(), telemetry=object())
    assert result["keep_plan"] == outcome and result["failed"] == (1 if outcome == "failed" else 0)
    assert (history.meta_get(con, "keep_rule_card_at") is not None) == (outcome == "delivered")
    assert history.meta_get(con, "keep_rule_card_mail_id") == (None if outcome == "delivered" else "42")
    assert history.meta_get(con, "keep_rule_card_attempt_seq") == "3"
    assert json.loads((cfg.archive_path.parent / "trim-status.json").read_text())["ok"] == (outcome != "failed")
    con.close()
