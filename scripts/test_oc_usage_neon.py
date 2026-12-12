"""Offline Neon reader checks: exact local sources, disjoint counts, cache and honest unknowns."""
import hashlib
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
TAIL_WINDOW = 65536


def row(step=1, at=NOW - 3600, fresh=1_000_000, cached=2_000_000, output=100_000):
    return {"type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "step_index": step,
            "model": "gemini-4-neon-xhigh", "created_at": at,
            "input_tokens": fresh, "cache_read_tokens": cached, "output_tokens": output}


def put(db, kind, key, body, host=HOST):
    db.execute("INSERT OR REPLACE INTO agy_records VALUES (?,?,?,?)", (kind, host, key, json.dumps(body)))
    db.commit()


def source_body(path, *, generation=1, native=NATIVE, frontier=None, **extra):
    """One host source row carrying the exact complete-line prefix witnesses its observer records."""
    raw = Path(path).read_bytes()
    frontier = len(raw) if frontier is None else frontier
    prefix = raw[:frontier]
    stat = Path(path).stat()
    return {"generation": generation, "native_session_id": native, "path": str(path),
            "offset": frontier, "prefix_sha256": hashlib.sha256(prefix).hexdigest(),
            "tail_sha256": hashlib.sha256(prefix[-TAIL_WINDOW:]).hexdigest(),
            "file_identity": [stat.st_dev, stat.st_ino], **extra}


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
    put(db, "source", "1", source_body(transcript))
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
    db, transcript, _ = source
    body = json.loads(db.execute("SELECT body FROM agy_records WHERE kind='native'").fetchone()[0])
    body["generation"] = 2
    put(db, "source", "2", source_body(transcript, generation=2))
    put(db, "native", "2:0:100:another-hash", body)
    assert read(source)["provider_data"]["totals"]["weekly"]["calls"] == 1


def test_later_native_calls_survive_a_stalled_host_prefix(source):
    db, transcript, _ = source
    committed = len(transcript.read_bytes())
    put(db, "source", "1", source_body(transcript, frontier=committed, ok=False,
                                       reason="native record is not complete"))
    with transcript.open("a") as stream:
        stream.write(json.dumps({"type": "GENERIC", "source": "MODEL", "status": "RUNNING"}) + "\n")
        stream.write(json.dumps(row(step=3)) + "\n")
    reading = read(source)
    assert reading["ok"]
    assert reading["provider_data"]["native_invocations"] == 2
    assert reading["provider_data"]["host_invocations"] == 0


def test_native_system_messages_and_compaction_are_not_added_as_planner_spend(source):
    _, transcript, _ = source
    with transcript.open("a") as stream:
        stream.write(json.dumps({"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "status": "DONE"}) + "\n")
        stream.write(json.dumps(row(step=9) | {"type": "CHECKPOINT", "source": "SYSTEM", "model": None}) + "\n")
    reading = read(source)
    assert reading["ok"] and reading["provider_data"]["totals"]["5h"]["calls"] == 1
    assert any("compaction" in note and "not calibrated" in note for note in reading["notes"])


def test_unchanged_files_use_the_scalar_cache_but_no_transcript_content_is_saved(source, monkeypatch):
    db, transcript, cache = source
    data = row()
    data["content"] = "PRIVATE TRANSCRIPT CONTENT MUST NOT LEAVE THIS FILE"
    transcript.write_text(json.dumps(data) + "\n")
    put(db, "source", "1", source_body(transcript))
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


def test_transcript_growth_decodes_only_the_verified_suffix(source, monkeypatch):
    _, transcript, _ = source
    files = {}
    first, _ = neon._transcript(transcript, NATIVE, files)
    files[str(transcript)] = first
    with transcript.open("a") as stream:
        stream.write(json.dumps(row(step=2)) + "\n")
    decoded = []
    original = neon.json.loads

    def counted(raw, *args, **kwargs):
        decoded.append(raw)
        return original(raw, *args, **kwargs)

    monkeypatch.setattr(neon.json, "loads", counted)
    second, hit = neon._transcript(transcript, NATIVE, files)
    assert not hit and [call["step"] for call in second["calls"]] == [1, 2]
    assert len(decoded) == 1


def test_transcript_prefix_rewrite_with_growth_replays_and_pending_tail_completes(source):
    _, transcript, _ = source
    first, _ = neon._transcript(transcript, NATIVE, {})
    changed = row(fresh=5)
    transcript.write_text(json.dumps(changed) + "\n" + json.dumps(row(step=2))[:30])
    second, _ = neon._transcript(transcript, NATIVE, {str(transcript): first})
    assert second["calls"][0]["tokens"][0] == 5
    with transcript.open("a") as stream:
        stream.write(json.dumps(row(step=2))[30:] + "\n")
    third, _ = neon._transcript(transcript, NATIVE, {str(transcript): second})
    assert [call["step"] for call in third["calls"]] == [1, 2]
    assert third["calls"][0]["tokens"][0] == 5


def test_transcript_truncation_and_replacement_do_not_reuse_old_counts(source):
    _, transcript, _ = source
    transcript.write_text(json.dumps(row()) + "\n" + json.dumps(row(step=2)) + "\n")
    first, _ = neon._transcript(transcript, NATIVE, {})
    transcript.write_text(json.dumps(row(fresh=7)) + "\n")
    second, _ = neon._transcript(transcript, NATIVE, {str(transcript): first})
    assert len(second["calls"]) == 1 and second["calls"][0]["tokens"][0] == 7
    replacement = transcript.with_suffix(".replacement")
    replacement.write_text(json.dumps(row(step=3)) + "\n" + json.dumps(row(step=4)) + "\n")
    replacement.replace(transcript)
    third, _ = neon._transcript(transcript, NATIVE, {str(transcript): second})
    assert [call["step"] for call in third["calls"]] == [3, 4]


def test_native_rows_project_source_metadata_and_memoize_the_committed_prefix(source, monkeypatch):
    db, transcript, _ = source
    reads = []
    real = neon.agy_transcript.read_transcript

    def counted(*args, **kwargs):
        reads.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(neon.agy_transcript, "read_transcript", counted)
    put(db, "source", "1", source_body(transcript))
    trace = []
    db.set_trace_callback(trace.append)
    first = neon._native_rows(db, neon.HOST_DB, False)
    assert first and first[0][4]["tokens"][0] == 1_000_000
    assert reads and not any("kind='native'" in sql for sql in trace)
    assert neon._native_rows(db, neon.HOST_DB, False) == first
    assert len(reads) == 1  # unchanged file identity and committed frontier: no second decode
    with transcript.open("a") as stream:
        stream.write(json.dumps(row(step=2, fresh=17)) + "\n")
    assert neon._native_rows(db, neon.HOST_DB, False) == first  # a new frontier is not yet committed
    assert len(reads) == 2  # actual size/mtime changed, so the adapter re-reads the committed prefix
    put(db, "source", "1", source_body(transcript))
    updated = neon._native_rows(db, neon.HOST_DB, False)
    assert [call["tokens"][0] for _, _, _, _, call, _ in updated] == [1_000_000, 17]
    assert len(reads) == 3


def test_native_rows_recheck_only_the_source_whose_frontier_changed(source, monkeypatch):
    db, transcript, _ = source
    put(db, "execution", "", {"native_session_id": "other-native", "native_tier": {"name": "Google AI Ultra"}},
        host="other")
    second = transcript.with_name("other.jsonl")
    second.write_text(json.dumps(row(step=3)) + "\n")
    put(db, "source", "1", source_body(second, native="other-native"), host="other")
    reads = []
    real = neon.agy_transcript.read_transcript

    def counted(*args, **kwargs):
        reads.append(args[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(neon.agy_transcript, "read_transcript", counted)
    assert len(neon._native_rows(db, neon.HOST_DB, False)) == 2
    with second.open("a") as stream:
        stream.write(json.dumps(row(step=4)) + "\n")
    put(db, "source", "1", source_body(second, native="other-native"), host="other")
    assert len(neon._native_rows(db, neon.HOST_DB, False)) == 3
    assert reads.count(transcript) == 1 and reads.count(second) == 2


def test_native_rows_preserve_checkpoint_modes_and_execution_identity_checks(source):
    db, transcript, _ = source
    checkpoint = row(step=2) | {"type": "CHECKPOINT", "source": "SYSTEM", "model": None}
    with transcript.open("a") as stream:
        stream.write(json.dumps(checkpoint) + "\n")
    assert len(neon.read_calls(neon.HOST_DB, {})[0]) == 1
    assert len(neon.read_calls(neon.HOST_DB, {}, include_checkpoints=True)[0]) == 2
    assert len(neon.read_calls(neon.HOST_DB, {})[0]) == 1
    put(db, "source", "1", source_body(transcript, native="different"))
    with pytest.raises(neon.api.ProviderError):
        neon.read_calls(neon.HOST_DB, {})


def test_native_rows_fail_closed_on_a_same_length_prefix_rewrite(source, monkeypatch):
    db, transcript, _ = source
    first = neon._native_rows(db, neon.HOST_DB, False)
    assert first[0][4]["tokens"][0] == 1_000_000
    reads = []
    real = neon.agy_transcript.read_transcript

    def counted(*args, **kwargs):
        reads.append(args[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(neon.agy_transcript, "read_transcript", counted)
    changed = row(fresh=2_000_000)
    assert len(json.dumps(changed)) == len(json.dumps(row()))
    transcript.write_text(json.dumps(changed) + "\n")
    rows = neon._native_rows(db, neon.HOST_DB, False)
    assert reads and rows and rows[0][5] and "prefix checksum changed" in rows[0][5]
    assert rows[0][4] is None


def test_native_rows_fail_closed_on_a_prefix_tamper_outside_the_tail_window(source):
    db, transcript, _ = source
    big = row(step=5, fresh=17) | {"content": "x" * (neon.agy_transcript.TAIL_WINDOW + 4096)}
    transcript.write_text(json.dumps(big) + "\n")
    put(db, "source", "1", source_body(transcript))
    raw = transcript.read_bytes()
    assert len(raw) > neon.agy_transcript.TAIL_WINDOW
    transcript.write_bytes(raw.replace(b'"DONE"', b'"DONX"', 1))  # valid JSON; outside the tail window
    rows = neon._native_rows(db, neon.HOST_DB, False)
    assert rows and rows[0][4] is None and "prefix checksum changed" in rows[0][5]


def test_native_rows_fail_closed_on_a_legacy_tail_tamper(source):
    db, transcript, _ = source
    big = row(step=5, fresh=17) | {"content": "x" * (neon.agy_transcript.TAIL_WINDOW + 4096)}
    transcript.write_text(json.dumps(big) + "\n")
    legacy = source_body(transcript)
    legacy["prefix_sha256"] = None  # a legacy >64 KiB source keeps only its committed tail witness
    put(db, "source", "1", legacy)
    raw = bytearray(transcript.read_bytes())
    at = raw.rfind(b"x")  # last byte of the padded content string, inside the 64 KiB tail window
    raw[at] = ord("y")
    transcript.write_bytes(bytes(raw))
    rows = neon._native_rows(db, neon.HOST_DB, False)
    assert rows and rows[0][4] is None and "tail checksum changed" in rows[0][5]


def test_native_rows_qualify_a_hashless_legacy_prefix_as_unknown(source):
    db, transcript, _ = source
    row_body = source_body(transcript)
    row_body["prefix_sha256"] = None
    row_body["tail_sha256"] = None
    put(db, "source", "1", row_body)
    rows = neon._native_rows(db, neon.HOST_DB, False)
    assert rows and rows[0][4] is None and "no verification witness" in rows[0][5]
    with pytest.raises(neon.api.ProviderError, match="no verification witness"):
        neon.read_calls(neon.HOST_DB, {})


def test_native_rows_surface_a_truncated_frontier_in_strict_and_partial_reads(source):
    db, transcript, _ = source
    put(db, "source", "1", source_body(transcript, frontier=transcript.stat().st_size + 1))
    with pytest.raises(neon.api.ProviderError, match="prefix is unavailable"):
        neon.read_calls(neon.HOST_DB, {})
    calls, evidence = neon.read_calls(neon.HOST_DB, {}, partial=True)
    assert len(calls) == 1 and evidence["source_errors"]


def test_unchanged_history_does_not_rewrite_the_existing_scalar_cache(source, monkeypatch):
    neon.read_history(cache_dir=source[2])
    monkeypatch.setattr(neon.api, "_save", lambda *a, **kw: pytest.fail("Unchanged scalars need no write"))
    calls, evidence = neon.read_history(cache_dir=source[2])
    assert len(calls) == 1 and evidence["cache_hits"] == 1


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


def test_conflicting_source_identities_are_unknown(source):
    db, transcript, _ = source
    put(db, "source", "2", source_body(transcript, generation=2, native="other-native"))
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


def test_errored_planner_host_corroboration_and_source_identity_conflict(source):
    db, transcript, _ = source
    errored = row(step=76, at=NOW - 600, fresh=3198, cached=163359, output=18684) | {"status": "ERROR"}
    with transcript.open("a") as stream:
        stream.write(json.dumps(errored) + "\n")
    put(db, "source", "1", source_body(transcript))
    reading = read(source)
    assert reading["ok"] and reading["provider_data"]["errored_calls"] == 1
    assert reading["provider_data"]["host_invocations"] == reading["provider_data"]["native_invocations"] == 2
    # A source row that names a different native conversation than its execution stays unknown.
    put(db, "source", "1", source_body(transcript, native="other-native"))
    assert not read(source)["ok"]


# --- P2 [ap:DSXMTG] §5.3a & §6 H4.2: total source-row classifier & generation-independent completeness ---


def _legal_observed_complete(path="/abs/transcript_full.jsonl", *, generation=1, native=NATIVE):
    row = {
        "ok": True, "prefix_ok": True, "pending": False,
        "generation": generation, "offset": 4096, "last_step": 12,
        "native_session_id": native, "path": str(path),
        "reason": "continuous complete native prefix",
    }
    return _with_real_witnesses(row)


def _legal_observed_pending(path="/abs/transcript_full.jsonl", *, generation=1, native=NATIVE):
    row = {
        "ok": False, "prefix_ok": True, "pending": True,
        "generation": generation, "offset": 2048, "last_step": 7,
        "native_session_id": native, "path": str(path),
        "reason": "native record is pending: RUNNING at step 8",
    }
    return _with_real_witnesses(row)


def _with_real_witnesses(row):
    """Replace synthetic offsets/hashes with exact witnesses whenever the fixture file exists."""
    path = Path(row["path"])
    if path.is_file():
        raw = path.read_bytes()
        stat = path.stat()
        row.update(offset=len(raw), prefix_sha256=hashlib.sha256(raw).hexdigest(),
                   tail_sha256=hashlib.sha256(raw[-TAIL_WINDOW:]).hexdigest(),
                   file_identity=[stat.st_dev, stat.st_ino])
    return row


def _legal_awaiting_attach(*, generation=2, native=NATIVE, prior_gen=1):
    """Exact row shape written by agy_lifecycle.reconcile_history_on_attach L393."""
    return {
        "ok": False, "prefix_ok": True, "pending": False,
        "generation": generation, "offset": 0, "prefix_sha256": "e3b0c442",
        "tail_sha256": "e3b0c442", "last_step": -1,
        "native_session_id": native,
        "attached_from_generation": prior_gen, "attached_via": "resume",
        "attached_prior_offset": 0, "attached_prior_last_step": -1,
        "reason": "no prior hook transcript reference recorded; awaiting first new-generation hook",
    }


def _legal_default_source(*, generation=1, native=NATIVE):
    """Exact row shape returned by agy_context.Transcript.source() L576."""
    return {
        "ok": False, "reason": "no hook-supplied native transcript has been observed",
        "generation": generation, "offset": 0, "prefix_sha256": "e3b0c442",
        "tail_sha256": "e3b0c442", "last_step": -1,
        "native_session_id": native,
    }


def _seed_host(db, host, native, transcript, *, gen=1, receipt_gen=1, native_gen=1):
    put(db, "execution", "", {"native_session_id": native, "native_tier": {"name": "Google AI Ultra"}}, host=host)
    if receipt_gen is not False:
        rcpt = {"write_intent": True, "status": "responded"}
        if receipt_gen is not None:
            rcpt["generation"] = receipt_gen
        put(db, "receipt", f"r-{gen}", rcpt, host=host)
    if gen is not None:
        put(db, "source", str(gen), _legal_observed_complete(transcript, generation=gen, native=native), host=host)
    if native_gen is not False:
        item = row()
        body = {
            "native_session_id": native,
            "normalized": {k: item[k] for k in ("type", "source", "step_index", "model")},
            **{k: item[k] for k in ("status", "created_at", "input_tokens", "cache_read_tokens", "output_tokens")},
        }
        if native_gen is not None:
            body["generation"] = native_gen
        put(db, "native", f"{native_gen or 1}:0:100:{host}", body, host=host)


# (a) Total classifier unit tests over all concrete holes and legal shapes.
@pytest.mark.parametrize("bad_row,exec_native", [
    (None, NATIVE),
    ([], NATIVE),
    ("not-a-dict", NATIVE),
    (123, NATIVE),
    (_legal_observed_complete(), None),
    (_legal_observed_complete(), ""),
    (_legal_observed_complete(), 42),
    (_legal_observed_complete() | {"generation": None}, NATIVE),
    (_legal_observed_complete() | {"generation": 0}, NATIVE),
    (_legal_observed_complete() | {"generation": -1}, NATIVE),
    (_legal_observed_complete() | {"generation": "1"}, NATIVE),
    (_legal_observed_complete() | {"generation": True}, NATIVE),
    (_legal_observed_complete() | {"generation": False}, NATIVE),
    (_legal_observed_complete() | {"generation": 1.0}, NATIVE),
    ({k: v for k, v in _legal_observed_complete().items() if k != "generation"}, NATIVE),
    (_legal_observed_complete() | {"native_session_id": "other-native"}, NATIVE),
    (_legal_awaiting_attach() | {"native_session_id": "other-native"}, NATIVE),
    (_legal_awaiting_attach() | {"native_session_id": False}, NATIVE),
    (_legal_awaiting_attach() | {"native_session_id": 0}, NATIVE),
    # Absolute path with missing / empty native_session_id
    (_legal_observed_complete() | {"native_session_id": None}, NATIVE),
    (_legal_observed_complete() | {"native_session_id": ""}, NATIVE),
    ({k: v for k, v in _legal_observed_complete().items() if k != "native_session_id"}, NATIVE),
    # Invalid path forms
    (_legal_observed_complete() | {"path": "relative/transcript_full.jsonl"}, NATIVE),
    (_legal_observed_complete() | {"path": 123}, NATIVE),
    (_legal_observed_complete() | {"path": False}, NATIVE),
    (_legal_observed_complete() | {"path": ["/abs/x"]}, NATIVE),
    # Pathless row claiming committed bytes or steps (even with prefix_ok=False)
    ({"generation": 2, "native_session_id": NATIVE, "offset": 1, "last_step": -1, "ok": False, "prefix_ok": False}, NATIVE),
    ({"generation": 2, "native_session_id": NATIVE, "path": "", "offset": 0, "last_step": 0, "ok": False, "prefix_ok": False}, NATIVE),
    ({"generation": 2, "native_session_id": NATIVE, "path": None, "offset": 512, "last_step": 3, "ok": False}, NATIVE),
    # Invalid offset or last_step types / bounds (including bool subclass of int!)
    (_legal_observed_complete() | {"offset": -1}, NATIVE),
    (_legal_observed_complete() | {"offset": True}, NATIVE),
    (_legal_observed_complete() | {"offset": False}, NATIVE),
    (_legal_observed_complete() | {"offset": None}, NATIVE),
    (_legal_observed_complete() | {"offset": "0"}, NATIVE),
    (_legal_observed_complete() | {"last_step": -2}, NATIVE),
    (_legal_observed_complete() | {"last_step": True}, NATIVE),
    (_legal_observed_complete() | {"last_step": False}, NATIVE),
    (_legal_observed_complete() | {"last_step": None}, NATIVE),
    (_legal_observed_complete() | {"last_step": "-1"}, NATIVE),
    # Step 5 catch-all: pathless ok=True or pathless missing offset/last_step without unavailable flags
    ({"generation": 2, "native_session_id": NATIVE, "ok": True, "offset": 0, "last_step": -1}, NATIVE),
    ({"generation": 2, "native_session_id": NATIVE, "ok": False, "prefix_ok": True}, NATIVE),
    ({"generation": 2, "native_session_id": NATIVE, "ok": None, "offset": 0, "last_step": -1}, NATIVE),
])
def test_h4_2_a_classify_source_corrupt_holes(bad_row, exec_native):
    from claude_headless.agy_context import SourceStatus, classify_source

    status = classify_source(bad_row, execution_native=exec_native)
    assert isinstance(status, SourceStatus)
    assert status.cohort == "corrupt"
    assert status.reason


def test_h4_2_a_classify_source_unavailable_precedes_observed_and_legal_cohorts():
    from claude_headless.agy_context import classify_source

    # Pathful Transcript.unavailable after an earlier observation MUST classify unavailable, NEVER observed.
    pathful_prefix_false = {
        "generation": 1, "native_session_id": NATIVE, "path": "/abs/transcript_full.jsonl",
        "ok": False, "pending": False, "prefix_ok": False,
        "offset": 1024, "last_step": 10, "reason": "native record has an unsupported completion status",
    }
    st = classify_source(pathful_prefix_false, execution_native=NATIVE)
    assert st.cohort == "unavailable"
    assert st.path == "/abs/transcript_full.jsonl"
    assert st.generation == 1
    assert st.continuity_lost is False

    pathful_continuity_lost = pathful_prefix_false | {
        "continuity_lost": True, "reason": "native complete prefix has a step gap",
    }
    st_lost = classify_source(pathful_continuity_lost, execution_native=NATIVE)
    assert st_lost.cohort == "unavailable"
    assert st_lost.path == "/abs/transcript_full.jsonl"
    assert st_lost.continuity_lost is True

    # Even ok=True + prefix_ok=True with continuity_lost=True classifies unavailable (Step 2 before Step 3).
    st_ok_lost = classify_source(_legal_observed_complete() | {"continuity_lost": True}, execution_native=NATIVE)
    assert st_ok_lost.cohort == "unavailable" and st_ok_lost.continuity_lost is True

    # Pathless unavailable (Desk-429 attach row with prefix_ok=False and absent last_step) -> unavailable.
    pathless_unav = {
        "ok": False, "reason": "native record has an unsupported completion status",
        "generation": 2, "offset": 0, "prefix_sha256": "e3b0c442",
        "native_session_id": NATIVE, "pending": False, "prefix_ok": False,
    }
    st_pathless_unav = classify_source(pathless_unav, execution_native=NATIVE)
    assert st_pathless_unav.cohort == "unavailable"
    assert st_pathless_unav.path is None
    assert st_pathless_unav.generation == 2
    assert st_pathless_unav.continuity_lost is False

    # Legal Transcript.observe complete and pending rows -> observed.
    st_complete = classify_source(_legal_observed_complete(), execution_native=NATIVE)
    assert st_complete.cohort == "observed"
    assert st_complete.path == "/abs/transcript_full.jsonl"
    assert st_complete.generation == 1
    assert st_complete.continuity_lost is False

    st_pending = classify_source(_legal_observed_pending(), execution_native=NATIVE)
    assert st_pending.cohort == "observed"
    assert st_pending.path == "/abs/transcript_full.jsonl"
    assert st_pending.continuity_lost is False

    # Legal reconcile_history_on_attach L393 and default Transcript.source() L576 -> awaiting_hook.
    st_attach = classify_source(_legal_awaiting_attach(), execution_native=NATIVE)
    assert st_attach.cohort == "awaiting_hook"
    assert st_attach.path is None
    assert st_attach.generation == 2
    assert st_attach.continuity_lost is False

    st_default = classify_source(_legal_default_source(), execution_native=NATIVE)
    assert st_default.cohort == "awaiting_hook"
    assert st_default.path is None
    assert st_default.generation == 1
    assert st_default.continuity_lost is False

    # Default Transcript.source() with native_session_id=None on row before native id set -> awaiting_hook.
    st_default_nonat = classify_source(_legal_default_source(native=None), execution_native=NATIVE)
    assert st_default_nonat.cohort == "awaiting_hook"


# (b) Desk-429 regression: zero-work pathless attaches on superseded/closed generations pass cleanly.
def test_h4_2_b_desk_429_zero_work_pathless_attaches_pass_strict(source, tmp_path):
    db, _, cache = source

    # 8c6228dc shape: gen 1 observed + zero-work pathless gen 2 awaiting_hook (no gen 2 receipt/native).
    t1 = tmp_path / "t_8c6228dc.jsonl"
    t1.write_text(json.dumps(row(step=1)) + "\n")
    _seed_host(db, "8c6228dc", "nat-8c6228dc", t1, gen=1, receipt_gen=1, native_gen=1)
    put(db, "source", "2", _legal_awaiting_attach(generation=2, native="nat-8c6228dc", prior_gen=1), host="8c6228dc")

    # d9b7c8d3 shape: gen 1 observed + zero-work pathless gen 2 awaiting_hook + gen 3 pathless unavailable.
    t2 = tmp_path / "t_d9b7c8d3.jsonl"
    t2.write_text(json.dumps(row(step=1)) + "\n")
    _seed_host(db, "d9b7c8d3", "nat-d9b7c8d3", t2, gen=1, receipt_gen=1, native_gen=1)
    put(db, "source", "2", _legal_awaiting_attach(generation=2, native="nat-d9b7c8d3", prior_gen=1), host="d9b7c8d3")
    put(db, "source", "3", {
        "ok": False, "prefix_ok": False, "pending": False,
        "generation": 3, "offset": 0, "native_session_id": "nat-d9b7c8d3",
        "reason": "native record has an unsupported completion status",
    }, host="d9b7c8d3")

    # Live Desk-429 exact multi-gen shape: gen 1 pathful prefix_ok=False + gen 2 pathless prefix_ok=False + gen 3 observed.
    t3 = tmp_path / "t_live_desk429.jsonl"
    t3.write_text(json.dumps(row(step=1)) + "\n")
    _seed_host(db, "live-429", "nat-live-429", t3, gen=None, receipt_gen=1, native_gen=1)
    put(db, "receipt", "r-2", {"generation": 2, "write_intent": True, "status": "uncertain"}, host="live-429")
    put(db, "source", "1", {
        "ok": False, "prefix_ok": False, "pending": False, "generation": 1,
        "offset": 8265, "last_step": 4, "native_session_id": "nat-live-429", "path": str(t3),
        "reason": "native record has an unsupported completion status",
    }, host="live-429")
    put(db, "source", "2", {
        "ok": False, "prefix_ok": False, "pending": False, "generation": 2,
        "offset": 0, "native_session_id": "nat-live-429",
        "reason": "native record has an unsupported completion status",
    }, host="live-429")
    put(db, "source", "3", _legal_observed_pending(t3, generation=3, native="nat-live-429"), host="live-429")

    calls, evidence = neon.read_calls(neon.HOST_DB, {})
    assert len(calls) == 4
    assert evidence["host_invocations"] == 4
    reading = read(source)
    assert reading["ok"], reading.get("error")


# (c) Q4 superseded-continuity_lost regression: MUST raise ProviderError even with zero missing native rows.
def test_h4_2_c_superseded_continuity_lost_on_submitted_generation_raises(source, tmp_path):
    db, _, _ = source
    t = tmp_path / "t_q4.jsonl"
    t.write_text(json.dumps(row(step=1)) + "\n")
    # Gen 1 observed -> gen 2 submitted input + continuity_lost=True (zero missing native rows) -> gen 3 resumed & observed.
    _seed_host(db, "q4-host", "nat-q4", t, gen=1, receipt_gen=1, native_gen=1)
    put(db, "execution", "", {
        "native_session_id": "nat-q4", "generation": 3, "native_tier": {"name": "Google AI Ultra"},
    }, host="q4-host")
    put(db, "receipt", "r-2", {"generation": 2, "write_intent": True, "status": "responded"}, host="q4-host")
    put(db, "source", "2", {
        "ok": False, "prefix_ok": False, "pending": False, "continuity_lost": True,
        "generation": 2, "offset": 4096, "last_step": 1,
        "native_session_id": "nat-q4", "path": str(t),
        "reason": "native complete prefix has a step gap",
    }, host="q4-host")
    put(db, "source", "3", _legal_observed_complete(t, generation=3, native="nat-q4"), host="q4-host")

    with pytest.raises(neon.api.ProviderError, match="continuity was lost"):
        neon.read_calls(neon.HOST_DB, {})
    assert not read(source)["ok"]


def test_h4_2_c_intermediate_continuity_lost_breaks_later_observed_witness(source, tmp_path):
    db, _, _ = source
    t = tmp_path / "t_q4_mid.jsonl"
    t.write_text(json.dumps(row(step=1)) + "\n")
    # Gen 2 submitted input (awaiting_hook) -> gen 3 continuity_lost=True -> gen 4 observed: gen 4 cannot witness gen 2.
    _seed_host(db, "q4-mid", "nat-q4-mid", t, gen=1, receipt_gen=1, native_gen=1)
    put(db, "receipt", "r-2", {"generation": 2, "write_intent": True, "status": "uncertain"}, host="q4-mid")
    put(db, "source", "2", _legal_awaiting_attach(generation=2, native="nat-q4-mid", prior_gen=1), host="q4-mid")
    put(db, "source", "3", {
        "ok": False, "prefix_ok": False, "pending": False, "continuity_lost": True,
        "generation": 3, "offset": 0, "last_step": -1, "native_session_id": "nat-q4-mid",
        "reason": "native transcript file was replaced before attach",
    }, host="q4-mid")
    put(db, "source", "4", _legal_observed_complete(t, generation=4, native="nat-q4-mid"), host="q4-mid")

    with pytest.raises(neon.api.ProviderError, match="no intact post-input transcript observation"):
        neon.read_calls(neon.HOST_DB, {})


def test_h4_2_c_legacy_gen_none_receipt_fails_when_any_generation_lost_continuity(source):
    db, transcript, _ = source
    # Fixture receipt has no generation (gen is None); adding continuity_lost on gen 2 must fail closed.
    put(db, "source", "2", {
        "ok": False, "prefix_ok": False, "pending": False, "continuity_lost": True,
        "generation": 2, "offset": 0, "last_step": -1, "native_session_id": NATIVE,
        "reason": "native transcript file was replaced before attach",
    })
    with pytest.raises(neon.api.ProviderError, match="continuity was lost"):
        neon.read_calls(neon.HOST_DB, {})


# (d) Submitted generation with awaiting_hook and no later g' >= 2 observed raises ProviderError.
def test_h4_2_d_submitted_awaiting_hook_without_later_observed_raises(source, tmp_path):
    db, _, _ = source
    t = tmp_path / "t_d.jsonl"
    t.write_text(json.dumps(row(step=1)) + "\n")
    _seed_host(db, "host-d", "nat-d", t, gen=1, receipt_gen=1, native_gen=1)
    put(db, "receipt", "r-2", {"generation": 2, "write_intent": True, "status": "accepted"}, host="host-d")
    put(db, "source", "2", _legal_awaiting_attach(generation=2, native="nat-d", prior_gen=1), host="host-d")

    with pytest.raises(neon.api.ProviderError, match="no intact post-input transcript observation"):
        neon.read_calls(neon.HOST_DB, {})
    assert not read(source)["ok"]


def test_h4_2_d_not_admitted_receipt_with_awaiting_hook_is_not_submitted(source, tmp_path):
    db, _, _ = source
    t = tmp_path / "t_d_not_adm.jsonl"
    t.write_text(json.dumps(row(step=1)) + "\n")
    _seed_host(db, "host-d-na", "nat-d-na", t, gen=1, receipt_gen=1, native_gen=1)
    put(db, "receipt", "r-2", {"generation": 2, "write_intent": True, "status": "not admitted"}, host="host-d-na")
    put(db, "source", "2", _legal_awaiting_attach(generation=2, native="nat-d-na", prior_gen=1), host="host-d-na")

    calls, _ = neon.read_calls(neon.HOST_DB, {})
    assert len(calls) == 2


# (e) Submitted generation with transient unavailable (continuity_lost=False) covered by later observed passes.
@pytest.mark.parametrize("pathful", [False, True], ids=["pathless-unav", "pathful-unav"])
def test_h4_2_e_submitted_transient_unavailable_covered_by_later_observed_passes(source, tmp_path, pathful):
    db, _, _ = source
    t = tmp_path / f"t_e_{pathful}.jsonl"
    t.write_text(json.dumps(row(step=1)) + "\n")
    _seed_host(db, "host-e", "nat-e", t, gen=1, receipt_gen=1, native_gen=1)
    put(db, "receipt", "r-2", {"generation": 2, "write_intent": True, "status": "responded"}, host="host-e")
    unav = {
        "ok": False, "prefix_ok": False, "pending": False, "continuity_lost": False,
        "generation": 2, "offset": 100 if pathful else 0, "last_step": 1 if pathful else -1,
        "native_session_id": "nat-e", "reason": "native transcript unavailable: PermissionError",
    }
    if pathful:
        unav["path"] = str(t)
    put(db, "source", "2", unav, host="host-e")
    put(db, "source", "3", _legal_observed_complete(t, generation=3, native="nat-e"), host="host-e")

    calls, _ = neon.read_calls(neon.HOST_DB, {})
    assert len(calls) == 2
    assert read(source)["ok"]


# (f) Corrupt source row raises ProviderError on any generation (even zero-work executions) + N11 spy check.
@pytest.mark.parametrize("corrupt_body", [
    {"generation": 2, "native_session_id": "nat-f", "offset": 50, "last_step": -1, "ok": False},
    {"generation": 2, "native_session_id": "nat-f", "path": "relative/path.jsonl"},
    {"generation": 2, "native_session_id": None, "path": "/abs/transcript_full.jsonl"},
    {"generation": 0, "native_session_id": "nat-f", "path": "/abs/transcript_full.jsonl"},
    {"generation": 2, "native_session_id": "nat-f", "ok": True, "offset": 0, "last_step": -1},
])
def test_h4_2_f_corrupt_source_row_always_raises(source, corrupt_body):
    db, _, _ = source
    # Zero receipts and zero native rows on host-f — corrupt MUST still fail closed.
    put(db, "execution", "", {"native_session_id": "nat-f"}, host="host-f")
    put(db, "source", "2", corrupt_body, host="host-f")

    with pytest.raises(neon.api.ProviderError, match="corrupt"):
        neon.read_calls(neon.HOST_DB, {})
    assert not read(source)["ok"]


def test_h4_2_n11_read_calls_delegates_every_source_row_to_classify_source(source, monkeypatch):
    from claude_headless import agy_context

    db, transcript, _ = source
    put(db, "source", "2", _legal_awaiting_attach(generation=2, native=NATIVE, prior_gen=1))
    seen = []
    real_classify = agy_context.classify_source

    def spy_classify(row_arg, *, execution_native):
        result = real_classify(row_arg, execution_native=execution_native)
        seen.append((row_arg.get("generation"), execution_native, result.cohort))
        return result

    monkeypatch.setattr(agy_context, "classify_source", spy_classify)
    calls, _ = neon.read_calls(neon.HOST_DB, {})
    assert len(calls) == 1
    assert sorted(seen) == [(1, NATIVE, "observed"), (2, NATIVE, "awaiting_hook")]


# --- CF-27 ([ap:NK72WF]): the native transcript names a planner invocation by model and thinking level ---

# The levels the Manager App offers a Neon Manager (claude_launch.AGY_EFFORTS) and the native thought_level
# menu advertises. `gemini-4-neon-high` is what live Manager executions emit at effort high.
ACTIVE_EFFORTS = ("low", "medium", "high", "xhigh")


def at_level(level, **changes):
    """A completed planner invocation whose native model names the given thinking level."""
    return row(**changes) | {"model": f"gemini-4-neon-{level}"}


def _retain(db, invocation, key):
    """One retained host invocation row that corroborates a transcript row."""
    put(db, "native", key, {
        "native_session_id": NATIVE, "normalized": {k: invocation[k] for k in
                                                    ("type", "source", "step_index", "model")},
        **{k: invocation[k] for k in ("status", "created_at", "input_tokens",
                                      "cache_read_tokens", "output_tokens")}})


@pytest.mark.parametrize("status", ["DONE", "ERROR"])
@pytest.mark.parametrize("level", ACTIVE_EFFORTS)
def test_every_active_neon_effort_level_is_a_known_model_priced_like_the_rest(level, status):
    call = neon._call(at_level(level) | {"status": status}, NATIVE)
    assert call["model"] == f"gemini-4-neon-{level}" and call["tokens"] == [1_000_000, 2_000_000, 100_000]
    parsed = neon.parse_neon([call], NOW)
    assert parsed["provider_data"]["totals"]["5h"]["api_value_usd"] == pytest.approx(4.8)
    assert parsed["provider_data"]["errored_calls"] == (status == "ERROR")


@pytest.mark.parametrize("model", [
    "gemini-4-neon-max", "gemini-4-neon-ultracode", "gemini-4-neon-", "gemini-4-neonhigh",
    "gemini-4-neon-HIGH", "gemini-4-neon-xhigh-xhigh", "gemini-4-carbon-xhigh", "some-other-model", None,
])
def test_any_model_outside_the_neon_effort_levels_stays_unknown(model):
    invocation = row() | {"model": model}
    with pytest.raises(neon.api.ProviderError, match="unknown completion or model"):
        neon._call(invocation, NATIVE)
    with pytest.raises(neon.api.ProviderError, match="unknown completion or model"):
        neon._call(invocation | {"status": "ERROR"}, NATIVE)


def test_every_level_a_neon_seat_can_be_started_at_is_a_known_model():
    """CF-27 was two launch definitions and this list drifting apart: each (model, effort) the native quick
    registry or the Manager App's New Manager form can start must be a name the transcript will report."""
    repo = Path(__file__).resolve().parent.parent
    registry = json.loads((repo / "config" / "native-quick-workers.json").read_text())
    startable = {(entry["model"], entry["effort"]) for entry in registry.values()
                 if entry.get("backend") == "antigravity"}
    sys.path.append(str(repo / "transcription-pane"))
    import claude_launch
    startable |= {(model, effort) for model in claude_launch.AGY_MODELS for effort in claude_launch.AGY_EFFORTS}
    unknown = {f"{model}-{effort}" for model, effort in startable} - neon.MODELS
    assert not unknown, f"Neon can be started at a level the usage accounting does not know: {sorted(unknown)}"
    assert startable  # the guard reads real definitions, never an empty set


def test_high_effort_manager_invocations_are_priced_by_the_strict_pooled_meter(source):
    """Live Managers run gemini-4-neon at effort high; the pooled meter must not call their calls unknown."""
    db, transcript, _ = source
    invocations = [at_level("high", at=NOW - 600),
                   at_level("high", step=2, at=NOW - 300, fresh=2_000, cached=30_000, output=1_500)]
    transcript.write_text("".join(json.dumps(invocation) + "\n" for invocation in invocations))
    put(db, "source", "1", source_body(transcript))
    db.execute("DELETE FROM agy_records WHERE kind='native'")
    for index, invocation in enumerate(invocations):
        _retain(db, invocation, f"1:{index}:100:hash")
    reading = read(source)
    assert reading["ok"] and reading["estimated"], reading.get("error")
    data = reading["provider_data"]
    assert data["native_invocations"] == data["host_invocations"] == 2
    second = (2_000 * 3 + 30_000 * .15 + 1_500 * 15) / 1_000_000
    assert data["totals"]["5h"]["api_value_usd"] == pytest.approx(4.8 + second)
    assert data["totals"]["weekly"]["tokens"] == [1_002_000, 2_030_000, 101_500]
    assert not reading.get("error")


def test_one_pooled_history_prices_a_high_effort_manager_beside_an_xhigh_worker(source, tmp_path):
    db, _, _ = source
    transcript = tmp_path / "manager-high.jsonl"
    transcript.write_text(json.dumps(at_level("high", step=1, at=NOW - 1200)) + "\n")
    put(db, "execution", "", {"native_session_id": "native-manager", "native_tier": {"name": "Google AI Ultra"},
                              "model": "gemini-4-neon", "effort": "high", "agent": "manager"}, host="manager-high")
    put(db, "receipt", "input", {"write_intent": True, "status": "responded"}, host="manager-high")
    put(db, "source", "1", source_body(transcript, native="native-manager"), host="manager-high")
    reading = read(source)
    assert reading["ok"], reading.get("error")
    assert reading["provider_data"]["totals"]["weekly"]["calls"] == 2
    assert reading["provider_data"]["totals"]["weekly"]["api_value_usd"] == pytest.approx(9.6)
    neon.import_manual_reading(manual_reading(), cache_dir=source[2])
    calibrated = read(source)
    assert calibrated["ok"] and calibrated["windows"][1]["percent_used"] == pytest.approx(2)


def test_manual_calibration_counts_every_active_effort_level():
    calls = [neon._call(at_level(level, step=index + 1), NATIVE) for index, level in enumerate(ACTIVE_EFFORTS)]
    fitted = neon.calibrate_reading(manual_reading(), calls)
    for window in ("5h", "weekly"):
        assert fitted["windows"][window]["calls"] == len(ACTIVE_EFFORTS)
        assert fitted["windows"][window]["api_value_usd"] == pytest.approx(4.8 * len(ACTIVE_EFFORTS))
