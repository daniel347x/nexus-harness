"""Usage truth rev 5, work order 1: production-owner proofs, entirely in private fixtures."""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import pytest

from claude_headless.host import Host
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused, schema, sessions
from engine.store import Store
from engine.supervision import schema as supervision_schema
import oc_meter_check
import oc_subscriptions
import usage_db_claude
import usage_db_neon
import usage_db_sources
import usage_db_store
from test_usage_db_billing import _assistant_msg, _transport_for, _BillingRoomDouble


SID = "cc-11111111-1111-4111-8111-111111111111"
BILLING = ("billing_account", "billing_evidence", "billing_provider",
           "billing_account_label", "billing_account_kind")


@pytest.fixture
def host_world(tmp_path):
    store = Store.memory()
    schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions
               (id, engine, generation, effort, requested_model, model, role, started_at,
                holds_seat, covered_seq, close_on_done)
               VALUES (?, 'claude', 1, 'medium', 'anthropic/claude-opus-5-5',
                       'anthropic/claude-opus-5-5', 'worker', 100, 0, 0, 0)""",
            (SID,),
        )
    host = Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=store)
    try:
        yield host, store, Room.over(store)
    finally:
        if host.host_lock is not None:
            os.close(host.host_lock)
            host.host_lock = None
        host.store.db.close()
        store.close()


def _effort_dispatch(host, run_control, *, method="apply_effort", execution_id=SID):
    host.sessions[SID.removeprefix("cc-")] = SimpleNamespace(
        execution_id=SID, generation=1, run_control=run_control,
    )
    return asyncio.run(host.dispatch({
        "method": method, "params": {"execution_id": execution_id, "generation": 1, "effort": "high"},
    }))


@pytest.mark.parametrize("execution_id", [SID, SID.removeprefix("cc-")])
def test_proof_1_success_is_recorded_through_host_dispatch(host_world, execution_id):
    host, _, room = host_world

    async def native(method, request):
        assert method == "apply_effort" and request == {"effort": "high"}
        return {"status": "success", "response": {"native": "kept"}}

    reply = _effort_dispatch(host, native, execution_id=execution_id)
    assert reply == {"status": "success", "response": {"native": "kept"}}
    assert room.session(SID, live=False)["data"]["effort"] == "high"


@pytest.mark.parametrize("transition", ["stopped", "purged", "stale"])
def test_proof_1_effort_reply_keeps_stopped_generation_and_refuses_purged_or_stale(host_world, transition):
    host, store, room = host_world
    sent = []

    async def native(method, request):
        sent.append((method, request))
        await asyncio.sleep(0)
        # Lifecycle join ruling M-26534: stopping does not invalidate an accepted
        # native effort fact; deletion and the exact generation still fence it.
        with store.write("state") as tx:
            sessions.mark_stopped(tx, session=SID, cause="gone", actor="job:oc-lifecycle", now=200)
            if transition == "stale":
                tx.execute("UPDATE sessions SET generation = 2 WHERE id = ?", (SID,))
        if transition == "purged":
            with store.write("purge") as tx:
                tx.execute(
                    "INSERT INTO purges(target, engine, state, members_json) VALUES (?, 'claude', 'purged', '[]')",
                    (SID,),
                )
        return {"status": "success", "response": {"native": "kept"}}

    reply = _effort_dispatch(host, native)
    assert sent == [("apply_effort", {"effort": "high"})]
    row = room.session(SID, live=False)["data"]
    assert row["live_state"] == "stopped"
    assert reply["status"] == "success" and reply["response"] == {"native": "kept"}
    if transition == "stopped":
        assert row["effort"] == "high"
        assert "requested_effort_refusal" not in reply
    else:
        assert row["effort"] == "medium"
        expected = "session_deleted" if transition == "purged" else "requested_effort_conflict"
        assert reply["requested_effort_refusal"]["code"] == expected


def test_effort_act_propagates_unknown_purge_coverage(host_world):
    _, store, _ = host_world
    store.schema("purge", purge_schema.PURGE_SCHEMA, min_writer_version=1, min_reader_version=2)
    with pytest.raises(StateRefused) as caught:
        sessions.record_requested_effort(store, SID, 1, "high")
    assert caught.value.code == "unknown_coverage"


@pytest.mark.parametrize("status", ["error", "cancelled", None])
def test_effort_non_success_does_not_record(host_world, status):
    host, _, room = host_world

    async def native(*_):
        return {"status": status}

    assert _effort_dispatch(host, native) == {"status": status}
    assert room.session(SID, live=False)["data"]["effort"] == "medium"


def test_native_exit_does_not_record(host_world):
    host, _, room = host_world

    async def native(*_):
        raise RuntimeError("native process exited")

    with pytest.raises(RuntimeError, match="native process exited"):
        _effort_dispatch(host, native)
    assert room.session(SID, live=False)["data"]["effort"] == "medium"


def test_other_successful_control_does_not_record(host_world):
    host, _, room = host_world

    async def native(*_):
        return {"status": "success"}

    _effort_dispatch(host, native, method="get_settings")
    assert room.session(SID, live=False)["data"]["effort"] == "medium"


def test_effort_act_validates_and_fences_generation_and_engine(host_world):
    _, store, room = host_world
    with pytest.raises(StateRefused) as invalid:
        sessions.record_requested_effort(store, SID, 1, "turbo")
    assert invalid.value.code == "invalid_argument"
    with pytest.raises(StateRefused) as stale:
        sessions.record_requested_effort(store, SID, 2, "high")
    assert stale.value.code == "requested_effort_conflict"
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET engine='opencode' WHERE id=?", (SID,))
    with pytest.raises(StateRefused):
        sessions.record_requested_effort(store, SID, 1, "high")
    assert room.session(SID, live=False)["data"]["effort"] == "medium"


def test_proof_2_requested_choice_survives_neon_settlement_reread(tmp_path):
    store = Store.memory()
    schema.ensure(store)
    purge_schema.ensure(store)  # Lifecycle §2.2 and M-26560: Room.session reads the real purge fact.
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    transcript = tmp_path / "transcript_full.jsonl"
    transcript.write_text(json.dumps({
        "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "step_index": 1,
        "model": "gemini-4-neon-xhigh", "created_at": 100, "input_tokens": 10,
        "cache_read_tokens": 20, "output_tokens": 5,
    }) + "\n")
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, generation, role, started_at, requested_model, model, effort,
                    transcript_path, engine_session_id, holds_seat, covered_seq, close_on_done)
                   VALUES ('agy-proof', 'antigravity', 1, 'worker', 100,
                           'antigravity/gemini-4-neon', 'anthropic/readback-a', 'high', ?, 'native-proof', 0, 0, 0)""",
                (str(transcript),),
            )
        with db:
            db.execute("INSERT INTO ingest_sessions(session_id,engine,discovered_at) VALUES ('agy-proof','antigravity',100)")
        room = Room.over(store)
        assert usage_db_sources.classify_sessions(db, room)["errors"] == []
        expected = ("antigravity", "gemini-4-neon", "high", "antigravity/gemini-4-neon")
        query = "SELECT provider,model,thinking_level,requested_model FROM sessions WHERE id='agy-proof'"
        assert tuple(db.execute(query).fetchone()) == expected
        assert usage_db_neon.ingest_neon(db, room)["errors"] == []
        assert tuple(db.execute(query).fetchone()) == expected
        assert tuple(db.execute("SELECT model,thinking_level FROM calls").fetchone()) == ("gemini-4-neon", "xhigh")
        assert all(db.execute(f"SELECT {key} FROM calls").fetchone()[0] is None for key in BILLING)
    finally:
        db.close()
        store.close()


def test_unrecorded_request_and_effort_stay_null(tmp_path):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    try:
        db.execute("INSERT INTO sessions(id) VALUES ('s')")
        room = SimpleNamespace(session=lambda *_a, **_kw: {
            "ok": True, "data": {"engine": "claude", "model": "anthropic/readback", "effort": None},
        })
        usage_db_sources.classify_sessions(db, room)
        assert tuple(db.execute("SELECT provider,model,thinking_level FROM sessions").fetchone()) == (None, None, None)
        room = SimpleNamespace(session=lambda *_a, **_kw: {
            "ok": True, "data": {"engine": "opencode", "requested_model": "openai/gpt-6.1-sol#xhigh", "effort": None},
        })
        usage_db_sources.classify_sessions(db, room)
        assert db.execute("SELECT thinking_level FROM sessions").fetchone()[0] is None
    finally:
        db.close()


@pytest.mark.parametrize("historical", [False, True], ids=["new", "recorded"])
def test_proof_3_opencode_ingest_omits_payer_and_preserves_history(tmp_path, historical):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    messages = {"ses-proof": [_assistant_msg("m-proof", 0, "openai", "gpt-6.1-sol")]}
    messages["ses-proof"][0].pop("finish")
    messages["ses-proof"][0]["time"].pop("completed")
    room = _BillingRoomDouble({"ses-proof": [{
        "wire_account_kind": "chatgpt_account_id", "wire_account_id": "current-login",
    }]})
    try:
        with db:
            db.execute("INSERT INTO ingest_sessions(session_id,engine,discovered_at) VALUES ('ses-proof','opencode',100)")
        request = _transport_for(messages)
        assert usage_db_sources.ingest_opencode(db, room, request=request)["errors"] == []
        if historical:
            with db:
                db.execute(
                    """UPDATE calls SET billing_account='recorded-login', billing_provider='chatgpt',
                       billing_account_label='recorded-login', billing_account_kind='multi_login',
                       billing_evidence='recorded evidence' WHERE id='opencode:m-proof'"""
                )
        messages["ses-proof"][0]["tokens"]["output"] = 99
        assert usage_db_sources.ingest_opencode(db, room, request=request)["errors"] == []
        row = db.execute("SELECT * FROM calls WHERE id='opencode:m-proof'").fetchone()
        assert row["output"] == 99
        expected = ("recorded-login", "recorded evidence", "chatgpt", "recorded-login", "multi_login")
        assert tuple(row[key] for key in BILLING) == (expected if historical else (None,) * 5)
    finally:
        db.close()


@pytest.mark.parametrize("historical", [False, True], ids=["new", "recorded"])
def test_proof_4_claude_file_reupsert_omits_payer_and_preserves_history(tmp_path, historical):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    transcript = tmp_path / "transcript.jsonl"
    record = {
        "type": "assistant", "uuid": "record-1", "timestamp": "2026-12-20T12:00:00Z",
        "message": {"id": "msg-proof", "model": "claude-opus-5-5", "content": [],
                    "usage": {"input_tokens": 10, "output_tokens": 20}},
    }
    transcript.write_text(json.dumps(record) + "\n")
    room = SimpleNamespace(
        session=lambda *_a, **_kw: {"ok": True, "data": {
            "transcript_path": str(transcript), "login": "current-login",
        }},
        proxy_exchanges=lambda *_: {"ok": True, "items": [{"wire_account_id": "wire-login"}]},
    )
    try:
        with db:
            db.execute("INSERT INTO ingest_sessions(session_id,engine,discovered_at) VALUES ('cc-proof','claude',100)")
        assert usage_db_claude.ingest_claude(db, room)["errors"] == []
        call_id = db.execute("SELECT id FROM calls").fetchone()[0]
        if historical:
            with db:
                db.execute(
                    """UPDATE calls SET billing_account='recorded-login', billing_provider='claude',
                       billing_account_label='recorded-login', billing_account_kind='multi_login',
                       billing_evidence='recorded evidence' WHERE id=?""",
                    (call_id,),
                )
        record["uuid"] = "record-2"
        record["message"]["usage"]["output_tokens"] = 99
        with transcript.open("a") as out:
            out.write(json.dumps(record) + "\n")
        assert usage_db_claude.ingest_claude(db, room)["errors"] == []
        row = db.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
        assert row["output"] == 99 and db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 1
        expected = ("recorded-login", "recorded evidence", "claude", "recorded-login", "multi_login")
        assert tuple(row[key] for key in BILLING) == (expected if historical else (None,) * 5)
    finally:
        db.close()


def _account(provider="chatgpt", *, enabled=True):
    return oc_subscriptions.Account(provider, "test", provider + ":test", enabled, None, (), {}, "file")


def _coverage(db, account, *, metered=True):
    cap = {"read_usage": metered, "quota_kind": "windows" if metered else "none",
           "model_families": ["openai/"]}
    return oc_meter_check.check_coverage(
        db, [account], since=100, until=200, capabilities={account.id: cap},
    )


@pytest.fixture
def meter_db(tmp_path):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    with db:
        db.executemany(
            """INSERT INTO calls
               (id,session_id,timestamp,provider,model,usage_known,billing_account,api_proxy_usd)
               VALUES (?,?,?,'openai','gpt-6.1-sol',?,?,?)""",
            [("before", "s", 99, 1, None, None), ("known", "s", 100, 1, "old-login", None),
             ("unknown", "s", 199, None, None, None), ("after", "s", 200, 1, None, None)],
        )
    try:
        yield db
    finally:
        db.close()


def test_proof_5_covered_route_still_reports_both_price_predicates(meter_db):
    with meter_db:
        meter_db.execute("UPDATE calls SET billing_account='test'")
    report = _coverage(meter_db, _account())
    assert report["calls"] == 2 and report["covered_calls"] == 2
    assert {gap["kind"] for gap in report["gaps"]} == {"missing_price", "unknown_usage"}
    for gap in report["gaps"]:
        assert gap["calls"] == 1 and gap["priced_usd"] is None
        assert gap["billing_account"] is None and json.loads(gap["key"])[4] is None
    assert {gap["kind"]: gap["first_call"] for gap in report["gaps"]} == {
        "missing_price": 100, "unknown_usage": 199,
    }


def test_coverage_grouping_ignores_different_recorded_payers(meter_db):
    report = _coverage(meter_db, _account(), metered=False)
    route_gaps = [gap for gap in report["gaps"] if gap["kind"] == "no_meter"]
    assert len(route_gaps) == 1 and route_gaps[0]["calls"] == 2
    assert all(gap["billing_account"] is None for gap in report["gaps"])


@pytest.mark.parametrize("account", [_account(enabled=False), _account("ledger")], ids=["disabled", "ledger"])
def test_proof_5_disabled_and_ledger_are_not_candidates(meter_db, account):
    report = _coverage(meter_db, account)
    assert report["covered_calls"] == 0
    assert {gap["kind"] for gap in report["gaps"]} == {
        "unregistered_route", "missing_price", "unknown_usage",
    }
    assert all(gap["account"] is None for gap in report["gaps"])


def test_proof_5_meterless_candidate_and_null_price_sum(meter_db):
    report = _coverage(meter_db, _account(), metered=False)
    assert {gap["kind"] for gap in report["gaps"]} == {"no_meter", "missing_price", "unknown_usage"}
    assert all(gap["priced_usd"] is None for gap in report["gaps"])
    with meter_db:
        meter_db.execute(
            """INSERT INTO calls(id,session_id,timestamp,provider,model,api_proxy_usd,usage_known)
               VALUES ('priced','s',150,'openai','gpt-6.1-sol',1.25,1)"""
        )
    report = _coverage(meter_db, _account(), metered=False)
    no_meter = next(gap for gap in report["gaps"] if gap["kind"] == "no_meter")
    assert no_meter["priced_usd"] == 1.25 and no_meter["calls"] == 3
