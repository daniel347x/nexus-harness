"""Neon history enters the ordinary ledger and shared ownership classifier without native content."""
import json
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_usage_neon as neon
import usage_db_neon as ingest
from usage_db_prices import seed_prices, price_calls
from usage_db_sources import classify_sessions
from usage_db_store import connect, update_session_bounds

NOW = 1_800_000_000
PROG = "[ap:AAAAAA]"


def put(db, kind, host, key, body):
    db.execute("INSERT OR REPLACE INTO agy_records VALUES (?,?,?,?)", (kind, host, key, json.dumps(body)))
    db.commit()


def model_call(step=1, stamp=NOW - 100, **changes):
    return {"type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "step_index": step,
            "model": "gemini-4-neon-xhigh", "created_at": stamp, "input_tokens": 100,
            "cache_read_tokens": 900, "output_tokens": 20, **changes}


@pytest.fixture
def sources(tmp_path):
    host_path = tmp_path / "host.sqlite3"
    host = sqlite3.connect(host_path)
    host.execute("CREATE TABLE agy_records (kind TEXT, host_uuid TEXT, record_key TEXT, body TEXT,"
                 " PRIMARY KEY(kind,host_uuid,record_key))")
    native_path = tmp_path / "transcript_full.jsonl"
    native_path.write_text(json.dumps(model_call()) + "\n" + json.dumps(model_call(2, NOW - 10)) + "\n")
    record = {"execution_id": "agy-host", "native_session_id": "native", "model": "gemini-4-neon",
              "effort": "xhigh", "agent": "quick-neon-xhigh", "program": PROG, "socket": "[ap:BBBBBB]",
              "parent": "ses_parent", "first_launched_at": NOW - 200,
              "labels": {"title": "[ap:AAAAAA]-003 ▸ ⚡ quick worker · [ap:BBBBBB] · implementer · Native work",
                         "kind": "worker", "stamp_v": "1", "row": "IMPL.primary",
                         "row_by": "default", "launcher": "oc_seat.quick", "program": PROG,
                         "socket": "[ap:BBBBBB]"}}
    put(host, "execution", "host", "", record)
    put(host, "receipt", "host", "input", {"write_intent": True, "status": "responded"})
    put(host, "source", "host", "1", {"native_session_id": "native", "path": str(native_path)})
    first = model_call()
    put(host, "native", "host", "1:0:100:hash", {
        "native_session_id": "native", "normalized": {k: first[k] for k in ("type", "source", "step_index", "model")},
        **{k: first[k] for k in ("status", "created_at", "input_tokens", "cache_read_tokens", "output_tokens")}})
    ledger = connect(tmp_path / "usage.sqlite")
    opencode = sqlite3.connect(":memory:")
    opencode.row_factory = sqlite3.Row
    opencode.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, agent TEXT, model TEXT,"
                     " metadata TEXT, time_created INTEGER, time_updated INTEGER, fork_session_id TEXT, fork_boundary TEXT)")
    yield host_path, host, native_path, record, ledger, opencode, tmp_path / "cache"
    opencode.close()
    ledger.close()
    host.close()


def load(sources, since=NOW - 20, until=NOW):
    host_path, _, _, _, ledger, opencode, cache = sources
    receipt, sessions = ingest.ingest_neon(ledger, host_path, since, until, cache_dir=cache)
    classify_sessions(ledger, opencode, {}, sessions)
    update_session_bounds(ledger)
    return receipt


def test_backfill_normalizes_counts_and_reuses_shared_role_and_program_ownership(sources):
    receipt = load(sources)
    ledger = sources[4]
    assert receipt["status"] == "ok" and receipt["calls"] == 2
    # Deliberately older than the ordinary build lookback: retained native history is backfilled.
    assert receipt["requested_since"] == NOW - 20
    calls = list(ledger.execute("SELECT * FROM calls ORDER BY timestamp"))
    assert len(calls) == 2 and calls[0]["id"] == "antigravity:native:1"
    assert calls[0]["input_uncached"] == 100 and calls[0]["cache_read"] == 900
    assert calls[0]["output"] == 20 and calls[0]["reasoning"] is None and calls[0]["cache_write"] == 0
    assert calls[0]["context_tokens"] == 1000 and calls[0]["billing_account"] is None
    session = dict(ledger.execute("SELECT * FROM sessions WHERE id='agy-host'").fetchone())
    assert session["program_root"] == PROG and session["seat_role"] == "implementer"
    assert session["socket"] == "[ap:BBBBBB]" and session["parent_session"] == "ses_parent"
    assert session["backend"] == "antigravity" and session["stamp_row"] == "IMPL.primary"
    assert session["first_call"] == NOW - 100 and session["last_call"] == NOW - 10
    seed_prices(ledger, catalog={})
    price_calls(ledger)
    assert ledger.execute("SELECT sum(api_proxy_usd) FROM calls").fetchone()[0] == pytest.approx(
        2 * (100 * 3 + 900 * .15 + 20 * 15) / 1_000_000)


def test_repeated_builds_are_idempotent_and_keep_the_native_call_identity(sources):
    load(sources)
    second = load(sources)
    assert second["changed_calls"] == 0 and sources[4].execute("SELECT count(*) FROM calls").fetchone()[0] == 2
    assert second["cache_hits"] == 1


def test_exclusive_cutoff_does_not_publish_later_calls(sources):
    load(sources, until=NOW - 10)
    assert sources[4].execute("SELECT count(*) FROM calls").fetchone()[0] == 1
    load(sources)
    assert sources[4].execute("SELECT count(*) FROM calls").fetchone()[0] == 2


def test_missing_transcript_recovers_known_host_rows_and_reports_partial_coverage(sources):
    sources[2].unlink()
    receipt = load(sources)
    assert receipt["status"] == "partial" and receipt["host_only_invocations"] == 1
    assert receipt["source_errors"] and sources[4].execute("SELECT count(*) FROM calls").fetchone()[0] == 1
    # The strict quota reader still refuses this incomplete history.
    with pytest.raises((OSError, neon.api.ProviderError)):
        neon.read_history(path=sources[0], cache_dir=sources[6])


def test_a_source_count_conflict_skips_only_the_ambiguous_call_and_is_visible(sources):
    data = model_call(input_tokens=101)
    sources[2].write_text(json.dumps(data) + "\n" + json.dumps(model_call(2, NOW - 10)) + "\n")
    receipt = load(sources)
    assert receipt["status"] == "partial" and receipt["conflicting_invocations"] == 1
    assert sources[4].execute("SELECT id FROM calls").fetchall()[0][0] == "antigravity:native:2"
    assert sources[4].execute("SELECT count(*) FROM calls").fetchone()[0] == 1


def test_native_content_is_not_copied_to_the_ledger(sources):
    sources[2].write_text(json.dumps(model_call(content="UNIQUE PRIVATE NATIVE CONTENT")) + "\n")
    load(sources)
    dump = "\n".join(sources[4].iterdump())
    assert "UNIQUE PRIVATE NATIVE CONTENT" not in dump
    assert sources[4].execute("SELECT count(*) FROM tool_calls").fetchone()[0] == 0
    assert sources[4].execute("SELECT count(*) FROM turns").fetchone()[0] == 0


def test_a_helper_inherits_its_program_from_the_known_parent_through_the_same_classifier(sources):
    host_path, host, _, record, ledger, opencode, cache = sources
    record["program"] = None
    record["labels"].update(kind="helper", program=None, row="IMPL.primary",
                            title="Native helper with no program title")
    put(host, "execution", "host", "", record)
    opencode.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,?)",
                     ("ses_parent", None, "Parent", "quick-sol61-xhigh", None,
                      json.dumps({"program": PROG, "quick": True}), 0, 0, None, None))
    receipt = load(sources)
    session = ledger.execute("SELECT program_root,seat_role FROM sessions WHERE id='agy-host'").fetchone()
    assert receipt["status"] == "ok" and tuple(session) == (PROG, "helper")


def test_an_absent_native_source_does_not_break_other_build_sources(tmp_path):
    db = connect(tmp_path / "usage.sqlite")
    receipt, sessions = ingest.ingest_neon(db, tmp_path / "missing-host.sqlite3", 0, NOW)
    assert receipt["status"] == "unavailable" and sessions == []
    assert not (tmp_path / "missing-host.sqlite3").exists()
    db.close()


def test_checkpoints_are_separate_unknown_price_records_and_do_not_enter_the_meter(sources):
    from usage_db_report import aggregate
    checkpoint = model_call(8, NOW - 5, type="CHECKPOINT", source="SYSTEM", model=None,
                            input_tokens=15, cache_read_tokens=500, output_tokens=4)
    with sources[2].open("a") as stream:
        stream.write(json.dumps(checkpoint) + "\n")
    receipt = load(sources)
    assert receipt["planner_calls"] == 2 and receipt["checkpoint_records"] == 1 and receipt["calls"] == 3
    row = dict(sources[4].execute("SELECT * FROM calls WHERE finish='checkpoint'").fetchone())
    assert row["model"] is None and row["thinking_level"] is None and row["api_proxy_usd"] is None
    assert (row["input_uncached"], row["cache_read"], row["output"]) == (15, 500, 4)
    seed_prices(sources[4], catalog={})
    price_calls(sources[4])
    all_rows = [dict(r) for r in sources[4].execute("SELECT * FROM calls")]
    unknown = next(r for r in aggregate(all_rows, axes=("model",)) if r["model"] == "unknown")
    assert unknown["api_proxy_usd"] is None and unknown["api_proxy_priced_calls"] == 0
    meter = neon._read_neon(path=sources[0], cache_dir=sources[6], now=NOW)
    assert meter["ok"] and meter["provider_data"]["totals"]["5h"]["calls"] == 2


def test_checkpoint_recovery_is_not_specific_to_one_conversation_or_one_step(sources):
    for step in (10, 20):
        with sources[2].open("a") as stream:
            stream.write(json.dumps(model_call(step, NOW - 5, type="CHECKPOINT", source="SYSTEM", model=None)) + "\n")
    receipt = load(sources)
    assert receipt["checkpoint_records"] == 2 and receipt["planner_calls"] == 2
    assert sources[4].execute("SELECT count(*) FROM calls WHERE finish='checkpoint' AND model IS NULL").fetchone()[0] == 2


def test_errored_planner_call_ingests_identifiably_and_tokenless_error_message_is_ignored(sources):
    errored = model_call(76, NOW - 5, status="ERROR", input_tokens=3198, cache_read_tokens=163359, output_tokens=18684,
                         error="PRIVATE ERROR PROSE")
    err_msg = {"type": "ERROR_MESSAGE", "source": "SYSTEM", "status": "DONE", "step_index": 77,
               "created_at": NOW - 4, "error": "PRIVATE SYSTEM ERROR"}
    with sources[2].open("a") as stream:
        stream.write(json.dumps(errored) + "\n")
        stream.write(json.dumps(err_msg) + "\n")
    receipt = load(sources)
    assert receipt["status"] == "ok" and receipt["calls"] == 3
    assert receipt["planner_calls"] == 3 and receipt["errored_calls"] == 1 and receipt["checkpoint_records"] == 0
    ledger = sources[4]
    err_row = dict(ledger.execute("SELECT * FROM calls WHERE id='antigravity:native:76'").fetchone())
    assert err_row["finish"] == "error" and err_row["error_code"] == "native_error" and err_row["usage_known"] == 1
    assert err_row["model"] == "gemini-4-neon" and err_row["thinking_level"] == "xhigh"
    assert (err_row["input_uncached"], err_row["cache_read"], err_row["output"]) == (3198, 163359, 18684)
    done_row = dict(ledger.execute("SELECT * FROM calls WHERE id='antigravity:native:1'").fetchone())
    assert done_row["finish"] is None and done_row["error_code"] is None
    seed_prices(ledger, catalog={})
    price_calls(ledger)
    priced = ledger.execute("SELECT api_proxy_usd FROM calls WHERE id='antigravity:native:76'").fetchone()[0]
    assert priced == pytest.approx((3198 * 3 + 163359 * 0.15 + 18684 * 15) / 1_000_000)
    dump = "\n".join(ledger.iterdump())
    assert "PRIVATE ERROR PROSE" not in dump and "PRIVATE SYSTEM ERROR" not in dump


def test_token_bearing_error_message_is_rejected_by_ledger_and_meter(sources):
    with sources[2].open("a") as stream:
        stream.write(json.dumps({"type": "ERROR_MESSAGE", "source": "SYSTEM", "status": "DONE",
                                 "step_index": 77, "created_at": NOW - 4, "output_tokens": 5}) + "\n")
    receipt = load(sources)
    assert receipt["status"] == "partial" and receipt["source_errors"]
    with pytest.raises(neon.api.ProviderError, match="token-bearing error message"):
        neon.read_history(path=sources[0], cache_dir=sources[6])


def test_high_effort_manager_calls_backfill_into_the_ledger_at_the_neon_price(sources):
    """CF-27 ([ap:NK72WF]): a Neon Manager at effort high is a known model, not a partial source."""
    host_path, host, native_path, record, ledger, _, cache = sources
    record.update(effort="high", agent="manager")
    put(host, "execution", "host", "", record)
    first = model_call(model="gemini-4-neon-high")
    native_path.write_text(json.dumps(first) + "\n" + json.dumps(model_call(2, NOW - 10, model="gemini-4-neon-high")) + "\n")
    put(host, "native", "host", "1:0:100:hash", {
        "native_session_id": "native", "normalized": {k: first[k] for k in ("type", "source", "step_index", "model")},
        **{k: first[k] for k in ("status", "created_at", "input_tokens", "cache_read_tokens", "output_tokens")}})
    receipt = load(sources)
    assert receipt["status"] == "ok" and receipt["calls"] == 2 and receipt["source_errors"] == []
    rows = [dict(row) for row in ledger.execute("SELECT * FROM calls ORDER BY timestamp")]
    assert {row["model"] for row in rows} == {"gemini-4-neon"}
    assert {row["thinking_level"] for row in rows} == {"high"}
    seed_prices(ledger, catalog={})
    price_calls(ledger)
    assert ledger.execute("SELECT sum(api_proxy_usd) FROM calls").fetchone()[0] == pytest.approx(
        2 * (100 * 3 + 900 * .15 + 20 * 15) / 1_000_000)
    meter = neon._read_neon(path=host_path, cache_dir=cache, now=NOW)
    assert meter["ok"] and meter["provider_data"]["totals"]["weekly"]["calls"] == 2
