"""Offline Neon reader checks: exact local sources, disjoint counts, cache and honest unknowns."""
import json
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_usage_neon as neon

NOW = 1_800_000_000.0
NATIVE = "native-conversation"
HOST = "host-execution"


def row(step=1, at=NOW - 3600, fresh=1_000_000, cached=2_000_000, output=100_000):
    return {"type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "step_index": step,
            "model": "gemini-4-neon-xhigh", "created_at": at,
            "input_tokens": fresh, "cache_read_tokens": cached, "output_tokens": output}


def put(db, kind, key, body, host=HOST):
    db.execute("INSERT OR REPLACE INTO agy_records VALUES (?,?,?,?)", (kind, host, key, json.dumps(body)))
    db.commit()


@pytest.fixture
def source(tmp_path, monkeypatch):
    path = tmp_path / "host.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE agy_records (kind TEXT, host_uuid TEXT, record_key TEXT, body TEXT,"
               " PRIMARY KEY(kind,host_uuid,record_key))")
    transcript = tmp_path / "transcript_full.jsonl"
    transcript.write_text(json.dumps(row()) + "\n")
    put(db, "execution", "", {"native_session_id": NATIVE, "native_tier": {"name": "Google AI Ultra"}})
    put(db, "receipt", "input", {"write_intent": True, "status": "responded"})
    put(db, "source", "1", {"native_session_id": NATIVE, "path": str(transcript)})
    native = row()
    put(db, "native", "1:0:100:hash", {
        "native_session_id": NATIVE, "normalized": {key: native[key] for key in
                                                  ("type", "source", "step_index", "model")},
        **{key: native[key] for key in ("status", "created_at", "input_tokens",
                                      "cache_read_tokens", "output_tokens")}})
    monkeypatch.setattr(neon, "HOST_DB", path)
    yield db, transcript, tmp_path / "cache"
    db.close()


def read(source, **kwargs):
    return neon.neon_usage(now=NOW, cache_dir=source[2], **kwargs)


def test_native_counts_are_priced_once_and_every_assumption_is_named(source):
    reading = read(source)
    assert reading["ok"] and reading["estimated"] and not reading["stale"]
    assert reading["account"]["identity"] is None
    assert reading["provider_data"]["totals"]["5h"]["api_value_usd"] == pytest.approx(4.8)
    assert reading["windows"][0]["percent_used"] == pytest.approx(4.8 / 330 * 100)
    assert reading["windows"][1]["percent_used"] == pytest.approx(4.8 / 1139 * 100)
    assert reading["provider_data"]["native_invocations"] == reading["provider_data"]["host_invocations"] == 1
    text = "\n".join(neon.render_neon(reading))
    for phrase in ("estimated", "reset times are assumed", "account identity unknown", "read low", "read high"):
        assert phrase in text
    assert "1,139" in text and "330" in text


def test_duplicate_generations_and_host_corroboration_never_add_spend(source):
    db, _, _ = source
    body = json.loads(db.execute("SELECT body FROM agy_records WHERE kind='native'").fetchone()[0])
    body["generation"] = 2
    put(db, "native", "2:0:100:another-hash", body)
    assert read(source)["provider_data"]["totals"]["weekly"]["calls"] == 1


def test_later_native_calls_survive_a_stalled_host_prefix(source):
    db, transcript, _ = source
    put(db, "source", "1", {"native_session_id": NATIVE, "path": str(transcript),
                           "ok": False, "reason": "native record is not complete"})
    with transcript.open("a") as stream:
        stream.write(json.dumps({"type": "GENERIC", "source": "MODEL", "status": "RUNNING"}) + "\n")
        stream.write(json.dumps(row(step=3)) + "\n")
    reading = read(source)
    assert reading["ok"]
    assert reading["provider_data"]["native_invocations"] == 2
    assert reading["provider_data"]["host_invocations"] == 1


def test_native_system_messages_and_compaction_are_not_added_as_planner_spend(source):
    _, transcript, _ = source
    with transcript.open("a") as stream:
        stream.write(json.dumps({"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "status": "DONE"}) + "\n")
        stream.write(json.dumps(row(step=9) | {"type": "CHECKPOINT", "source": "SYSTEM", "model": None}) + "\n")
    reading = read(source)
    assert reading["ok"] and reading["provider_data"]["totals"]["5h"]["calls"] == 1
    assert any("compaction" in note and "not calibrated" in note for note in reading["notes"])


def test_unchanged_files_use_the_scalar_cache_but_no_transcript_content_is_saved(source, monkeypatch):
    _, transcript, cache = source
    data = row()
    data["content"] = "PRIVATE TRANSCRIPT CONTENT MUST NOT LEAVE THIS FILE"
    transcript.write_text(json.dumps(data) + "\n")
    assert read(source)["ok"]
    original = Path.open

    def no_second_transcript_parse(self, *args, **kwargs):
        assert self != transcript
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_second_transcript_parse)
    reading = read(source)
    assert reading["ok"] and reading["provider_data"]["cache_hits"] == 1
    assert "PRIVATE TRANSCRIPT CONTENT" not in (cache / "neon-native-scalars.json").read_text()


def test_a_file_change_reparses_the_file(source):
    _, transcript, _ = source
    assert read(source)["ok"]
    with transcript.open("a") as stream:
        stream.write(json.dumps(row(step=2)) + "\n")
    reading = read(source)
    assert reading["ok"] and reading["provider_data"]["cache_hits"] == 0
    assert reading["provider_data"]["totals"]["5h"]["calls"] == 2


def test_an_unfinished_tail_is_pending_not_unknown(source):
    _, transcript, _ = source
    with transcript.open("ab") as stream:
        stream.write(b'{"type": "PLANNER_RESPONSE", "output_tokens":')
    assert read(source)["ok"]
    assert read(source)["provider_data"]["totals"]["5h"]["calls"] == 1


@pytest.mark.parametrize("mutation", [
    {"input_tokens": None}, {"cache_read_tokens": -1}, {"output_tokens": True},
    {"model": "some-other-model"}, {"source": None}, {"created_at": "not a clock"},
    {"step_index": None}, {"status": "CANCELLED"}, {"status": "INVALID"}, {"status": None},
    {"status": "ERROR", "model": "some-other-model"}, {"status": "ERROR", "output_tokens": None},
    {"type": "NEW_MODEL_RESPONSE"}, {"partial": True},
])
def test_malformed_completed_invocations_are_unknown_not_zero(source, mutation):
    _, transcript, _ = source
    transcript.write_text(json.dumps(row() | mutation) + "\n")
    reading = read(source)
    assert not reading["ok"] and reading["status"] == "unavailable"
    assert reading["windows"] == [] and "unknown" in reading["error"]


def test_a_complete_malformed_line_is_unknown(source):
    _, transcript, _ = source
    with transcript.open("a") as stream:
        stream.write("{not json}\n")
    assert not read(source)["ok"]


def test_failed_read_after_success_never_reuses_the_old_number_as_fresh(source):
    _, transcript, _ = source
    assert read(source)["ok"]
    transcript.unlink()
    reading = read(source)
    assert not reading["ok"] and reading["status"] == "unavailable" and reading["windows"] == []
    assert reading["observed_at"] is None


def test_unknown_source_shape_and_missing_database_do_not_create_a_database(source, tmp_path, monkeypatch):
    db, _, _ = source
    db.execute("DELETE FROM agy_records WHERE kind='source'")
    db.commit()
    assert not read(source)["ok"]
    absent = tmp_path / "absent.sqlite3"
    monkeypatch.setattr(neon, "HOST_DB", absent)
    assert not read(source)["ok"] and not absent.exists()


def test_unsubmitted_launches_need_no_transcript_and_do_not_add_spend(source):
    put(source[0], "execution", "", {"native_session_id": "never-submitted"}, host="unsubmitted")
    assert read(source)["ok"]


def test_conflicting_host_counts_are_unknown(source):
    db, _, _ = source
    body = json.loads(db.execute("SELECT body FROM agy_records WHERE kind='native'").fetchone()[0])
    body["input_tokens"] += 1
    put(db, "native", "changed", body)
    assert not read(source)["ok"]


def test_no_completed_calls_in_the_current_window_never_means_cold(source):
    assert not neon.neon_usage(now=NOW + 5 * 3600, cache_dir=source[2])["ok"]


def test_empty_history_never_means_cold(source):
    db, transcript, _ = source
    db.execute("DELETE FROM agy_records WHERE kind='native'")
    db.commit()
    transcript.write_text("")
    assert not read(source)["ok"]


def test_first_use_windows_reopen_only_on_a_completed_positive_cost_call():
    calls = [neon._call(row(at=NOW - 10 * 3600), NATIVE),
             neon._call(row(step=2, at=NOW - 4 * 3600), NATIVE)]
    parsed = neon.parse_neon(calls, NOW)
    assert parsed["windows"][0]["resets_at"] == NOW + 3600
    assert parsed["provider_data"]["totals"]["5h"]["calls"] == 1
    assert parsed["provider_data"]["totals"]["weekly"]["calls"] == 2


def test_zero_cost_calls_do_not_open_an_allowance_window():
    call = neon._call(row(fresh=0, cached=0, output=0), NATIVE)
    with pytest.raises(neon.api.ProviderError, match="room is unknown"):
        neon.parse_neon([call], NOW)


def test_neon_entry_point_never_uses_an_api_key_or_a_network_reader(source, monkeypatch):
    monkeypatch.setattr(neon.api, "active_api_key", lambda *a, **kw: pytest.fail("No credential read"))
    assert read(source, fetch=lambda *a, **kw: pytest.fail("No network read"))["ok"]


def test_neon_is_available_in_ordinary_usage_through_the_existing_provider_seam():
    assert "neon" in neon.api.active_providers()


def manual_reading(taken_at=NOW - 100):
    return {"bucket": "Gemini Models", "taken_at": taken_at, "taken_by": "Synthetic Manager by hand",
            "source_record": "[ap:VTIDRM]", "windows": {
                "5h": {"remaining_fraction": .9, "resets_at": NOW + 3600},
                "weekly": {"remaining_fraction": .98, "resets_at": NOW + 6 * 86400}}}


def test_one_manual_reading_fits_allowances_and_uses_its_real_resets(source):
    fitted = neon.import_manual_reading(manual_reading(), cache_dir=source[2])
    assert fitted["observations"] == 1
    assert fitted["windows"]["5h"]["allowance_usd"] == pytest.approx(48)
    assert fitted["windows"]["weekly"]["allowance_usd"] == pytest.approx(240)
    reading = read(source)
    assert reading["ok"] and reading["estimated"]
    assert reading["windows"][0]["percent_used"] == pytest.approx(10)
    assert reading["windows"][0]["resets_at"] == NOW + 3600
    assert reading["provider_data"]["manual_reading_age_seconds"] == 100
    assert reading["provider_data"]["assumed_resets"] is False
    text = "\n".join(neon.render_neon(reading))
    assert "n=1" in text and "recorded reset" in text and "$330" not in text


def test_the_manual_fraction_keeps_its_age_while_the_local_estimate_remains_an_estimate(source):
    neon.import_manual_reading(manual_reading(NOW - 3600), cache_dir=source[2])
    reading = read(source)
    assert reading["ok"] and reading["estimated"]
    assert reading["provider_data"]["manual_reading_stale"] is True
    assert reading["provider_data"]["manual_reading_age_seconds"] == 3600
    assert any("quota observation is stale" in note for note in reading["notes"])


def test_the_real_window_excludes_earlier_calls_not_just_the_first_host_use():
    calls = [neon._call(row(at=NOW - 4.5 * 3600), NATIVE), neon._call(row(step=2), NATIVE)]
    fitted = neon.calibrate_reading(manual_reading(), calls)
    assert fitted["windows"]["5h"]["calls"] == 1 and fitted["windows"]["weekly"]["calls"] == 2
    assert fitted["windows"]["5h"]["api_value_usd"] == pytest.approx(4.8)


def test_unreadable_calibration_never_silently_reverts_to_the_provisional_allowance(source):
    neon.import_manual_reading(manual_reading(), cache_dir=source[2])
    (source[2] / neon.CALIBRATION_FILE).write_text("{not json}")
    reading = read(source)
    assert not reading["ok"] and reading["windows"] == []


@pytest.mark.parametrize("change", [
    {"bucket": "Claude and GPT models"}, {"taken_at": None}, {"taken_by": None},
    {"windows": {"5h": {"remaining_fraction": 1, "resets_at": NOW + 3600}}},
])
def test_a_manual_reading_must_identify_the_right_bucket_and_a_usable_anchor(change):
    with pytest.raises(neon.api.ProviderError):
        neon.calibrate_reading(manual_reading() | change, [neon._call(row(), NATIVE)])


def test_resets_after_the_recorded_period_are_labelled_inferred():
    initial = neon._call(row(), NATIVE)
    fitted = neon.calibrate_reading(manual_reading(), [initial])
    later = NOW + 6 * 86400 + 600
    call = neon._call(row(step=2, at=later - 100), NATIVE)
    reading = neon.parse_neon([initial, call], later, fitted)
    assert reading["provider_data"]["assumed_resets"] is True
    assert all("inferred" in value for value in reading["provider_data"]["reset_sources"].values())


def test_calls_within_bounded_future_skew_are_pending_not_unknown(source):
    _, transcript, _ = source
    with transcript.open("a") as stream:
        stream.write(json.dumps(row(step=2, at=NOW + 45)) + "\n")
    reading = read(source)
    assert reading["ok"], reading.get("error")
    assert not reading["stale"]
    assert reading["windows"][0]["used"] == pytest.approx(4.8)
    assert reading["provider_data"]["totals"]["5h"]["calls"] == 1
    assert reading["provider_data"]["totals"]["weekly"]["calls"] == 1
    assert reading["provider_data"]["pending_future_calls"] == 1
    assert reading["provider_data"]["pending_future_skew_limit_seconds"] == neon.MAX_FUTURE_SKEW
    assert reading["provider_data"]["pending_future_max_skew_seconds"] == pytest.approx(45.0)
    assert any("pending" in note and "skew bound" in note for note in reading["notes"])
    # Exact upper bound is still pending, never unknown; once the clock catches up, all calls count.
    with transcript.open("a") as stream:
        stream.write(json.dumps(row(step=3, at=NOW + neon.MAX_FUTURE_SKEW)) + "\n")
    at_bound = read(source)
    assert at_bound["ok"] and at_bound["provider_data"]["pending_future_calls"] == 2
    assert at_bound["provider_data"]["totals"]["5h"]["calls"] == 1
    assert at_bound["provider_data"]["pending_future_max_skew_seconds"] == pytest.approx(neon.MAX_FUTURE_SKEW)
    caught_up = neon.neon_usage(now=NOW + neon.MAX_FUTURE_SKEW, cache_dir=source[2])
    assert caught_up["ok"] and caught_up["provider_data"]["pending_future_calls"] == 0
    assert caught_up["provider_data"]["totals"]["5h"]["calls"] == 3
    assert "pending_future_max_skew_seconds" not in caught_up["provider_data"]


def test_calibrated_reading_preserves_pending_future_call_diagnostics(source):
    _, transcript, cache = source
    neon.import_manual_reading(manual_reading(), cache_dir=cache)
    with transcript.open("a") as stream:
        stream.write(json.dumps(row(step=2, at=NOW + 30)) + "\n")
    reading = read(source)
    assert reading["ok"] and reading["estimated"]
    assert reading["windows"][0]["percent_used"] == pytest.approx(10)
    assert reading["provider_data"]["pending_future_calls"] == 1
    assert any("pending" in note and "skew bound" in note for note in reading["notes"])


def test_call_beyond_future_skew_bound_stays_unknown(source):
    _, transcript, _ = source
    assert read(source)["ok"]
    with transcript.open("a") as stream:
        stream.write(json.dumps(row(step=2, at=NOW + neon.MAX_FUTURE_SKEW + 1)) + "\n")
    reading = read(source)
    assert not reading["ok"] and reading["status"] == "unavailable"
    assert reading["windows"] == [] and reading["observed_at"] is None
    assert "future" in reading["error"]


def test_only_pending_future_calls_in_current_window_never_becomes_cold():
    call = neon._call(row(at=NOW + 15), NATIVE)
    with pytest.raises(neon.api.ProviderError, match="room is unknown"):
        neon.parse_neon([call], NOW)


def test_manual_calibration_after_reading_clock_stays_unknown():
    initial = neon._call(row(at=NOW - 3600), NATIVE)
    fitted = neon.calibrate_reading(manual_reading(NOW - 100), [initial])
    fitted["observed_at"] = NOW + 10
    with pytest.raises(neon.api.ProviderError, match="after this reading's clock"):
        neon.parse_neon([initial], NOW, fitted)


def test_default_now_captures_clock_after_read_history(source, monkeypatch):
    _, transcript, cache = source
    real_read_history = neon.read_history
    clock = [NOW]

    def read_history_with_live_call(**kwargs):
        with transcript.open("a") as stream:
            stream.write(json.dumps(row(step=2, at=NOW + 1.5)) + "\n")
        clock[0] = NOW + 2.0
        return real_read_history(**kwargs)

    monkeypatch.setattr(neon, "read_history", read_history_with_live_call)
    monkeypatch.setattr(neon.time, "time", lambda: clock[0])
    reading = neon.neon_usage(cache_dir=cache)
    assert reading["ok"] and reading["observed_at"] == NOW + 2.0
    assert reading["provider_data"]["totals"]["5h"]["calls"] == 2
    assert reading["provider_data"]["pending_future_calls"] == 0


def test_errored_planner_call_and_tokenless_error_message_count_as_debit(source):
    _, transcript, cache = source
    errored = {
        "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "ERROR", "step_index": 76,
        "model": "gemini-4-neon-xhigh", "created_at": NOW - 600,
        "input_tokens": 3198, "cache_read_tokens": 163359, "output_tokens": 18684,
        "error": "PRIVATE ERROR PROSE MUST NOT BE CACHED",
    }
    err_msg = {
        "type": "ERROR_MESSAGE", "source": "SYSTEM", "status": "DONE", "step_index": 77,
        "created_at": NOW - 595, "error": "PRIVATE SYSTEM ERROR MUST NOT BE CACHED",
    }
    with transcript.open("a") as stream:
        stream.write(json.dumps(errored) + "\n")
        stream.write(json.dumps(err_msg) + "\n")
    reading = read(source)
    assert reading["ok"] and reading["estimated"] and not reading["stale"]
    expected_err_usd = (3198 * 3.0 + 163359 * 0.15 + 18684 * 15.0) / 1_000_000
    assert reading["provider_data"]["errored_calls"] == 1
    assert reading["provider_data"]["totals"]["5h"]["calls"] == 2
    assert reading["provider_data"]["totals"]["weekly"]["calls"] == 2
    assert reading["provider_data"]["totals"]["5h"]["api_value_usd"] == pytest.approx(4.8 + expected_err_usd)
    assert reading["provider_data"]["totals"]["5h"]["tokens"] == [1_003_198, 2_163_359, 118_684]
    cached_read = read(source)
    assert cached_read["ok"] and cached_read["provider_data"]["cache_hits"] == 1
    assert cached_read["provider_data"]["errored_calls"] == 1
    cache_text = (cache / "neon-native-scalars.json").read_text()
    assert "PRIVATE ERROR PROSE" not in cache_text and "PRIVATE SYSTEM ERROR" not in cache_text


@pytest.mark.parametrize("token_field", [
    {"input_tokens": 10}, {"cache_read_tokens": 100}, {"output_tokens": 1}, {"input_tokens": 0},
])
def test_token_bearing_error_message_stays_unknown(source, token_field):
    _, transcript, _ = source
    err_msg = {
        "type": "ERROR_MESSAGE", "source": "SYSTEM", "status": "DONE", "step_index": 77,
        "created_at": NOW - 10, **token_field,
    }
    with transcript.open("a") as stream:
        stream.write(json.dumps(err_msg) + "\n")
    reading = read(source)
    assert not reading["ok"] and reading["status"] == "unavailable"
    assert reading["windows"] == [] and "token-bearing error message" in reading["error"]


def test_error_message_with_non_system_source_and_errored_checkpoint_stay_unknown(source):
    _, transcript, _ = source
    with transcript.open("a") as stream:
        stream.write(json.dumps({"type": "ERROR_MESSAGE", "source": "MODEL", "status": "DONE",
                                 "step_index": 77, "created_at": NOW - 10}) + "\n")
    reading = read(source)
    assert not reading["ok"] and reading["status"] == "unavailable" and reading["windows"] == []
    checkpoint_err = row(step=9) | {"type": "CHECKPOINT", "source": "SYSTEM", "status": "ERROR", "model": None}
    with pytest.raises(neon.api.ProviderError, match="unknown completion or model"):
        neon._call(checkpoint_err, NATIVE, include_checkpoints=True)


def test_errored_planner_host_corroboration_and_status_conflict(source):
    db, transcript, _ = source
    errored = row(step=76, at=NOW - 600, fresh=3198, cached=163359, output=18684) | {"status": "ERROR"}
    with transcript.open("a") as stream:
        stream.write(json.dumps(errored) + "\n")
    put(db, "native", "1:100:200:err", {
        "native_session_id": NATIVE,
        "normalized": {k: errored[k] for k in ("type", "source", "step_index", "model")},
        **{k: errored[k] for k in ("status", "created_at", "input_tokens", "cache_read_tokens", "output_tokens")},
    })
    reading = read(source)
    assert reading["ok"] and reading["provider_data"]["errored_calls"] == 1
    assert reading["provider_data"]["host_invocations"] == reading["provider_data"]["native_invocations"] == 2
    # Status mismatch between host record (DONE) and transcript (ERROR) for the same step stays unknown.
    put(db, "native", "1:100:200:err", {
        "native_session_id": NATIVE,
        "normalized": {k: errored[k] for k in ("type", "source", "step_index", "model")},
        **{k: errored[k] for k in ("created_at", "input_tokens", "cache_read_tokens", "output_tokens")},
        "status": "DONE",
    })
    assert not read(source)["ok"]
