"""Daily proxy tap files: fixture-only rotation, cursors and scheduled deletion."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))

import usage_db_sources as sources
from usage_db_store import connect, state_get
from stream_observation import ObservationStore
from test_oc_stream_observation import exchange

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc).timestamp()


def put(path, ident, *, at=NOW, newline=True):
    path.write_text(json.dumps({
        "time": datetime.fromtimestamp(at, timezone.utc).isoformat(),
        "session": "unmatched", "response_id": ident, "model": "openai/gpt-6.1-sol",
    }) + ("\n" if newline else ""), encoding="utf-8")
    return path


def test_tap_files_lists_day_files_and_the_transition_file_newest_first(tmp_path):
    old = put(tmp_path / "openai-usage-2026-12-05.jsonl", "old")
    new = put(tmp_path / "openai-usage-2026-12-07.jsonl", "new")
    legacy = put(tmp_path / "openai-usage.jsonl", "legacy")
    os.utime(legacy, (NOW - 86400, NOW - 86400))
    put(tmp_path / "unrelated.jsonl", "unrelated")
    assert sources.tap_files(tmp_path / "openai-usage-*.jsonl") == [new, legacy, old]
    assert sources.tap_files(tmp_path) == [new, legacy, old]
    assert sources.tap_files(old) == [old]


def test_proxy_rotates_by_utc_write_date_not_request_date(tmp_path):
    before = datetime(2026, 12, 7, 23, 59, 59, tzinfo=timezone.utc).timestamp() * 1000
    clock = [before]
    usage = tmp_path / "usage"
    observation = ObservationStore(tmp_path / "proxy", usage_dir=usage, clock=lambda: clock[0])
    exchange(observation, at=before - 5000)
    clock[0] = before + 2000
    exchange(observation, at=before - 1000)
    paths = sorted(usage.glob("openai-usage-*.jsonl"))
    assert [p.name for p in paths] == ["openai-usage-2026-12-07.jsonl", "openai-usage-2026-12-08.jsonl"]
    assert not (usage / "openai-usage.jsonl").exists()
    # The row's original request clock is retained even though its file is the
    # next day's file; ingestion must not infer the row's time from its filename.
    assert json.loads(paths[1].read_text())["time"].startswith("2026-12-07")


def test_ingest_drains_every_day_from_its_own_offset_including_a_midnight_tail(tmp_path):
    day1 = put(tmp_path / "openai-usage-2026-12-06.jsonl", "one", at=NOW - 86400)
    day2 = put(tmp_path / "openai-usage-2026-12-07.jsonl", "two")
    with day1.open("a") as stream:
        stream.write(json.dumps({"time": datetime.fromtimestamp(NOW - 1, timezone.utc).isoformat(),
                                 "session": "unmatched", "response_id": "tail"}))
    with connect(tmp_path / "ledger.sqlite") as db:
        sources.ingest_tap(db, tmp_path / "openai-usage-*.jsonl", NOW - 60, NOW + 60)
        assert db.execute("SELECT count(*) FROM tap_observations").fetchone()[0] == 2
        assert state_get(db, "tap:" + str(day1))["offset"] < day1.stat().st_size
        assert state_get(db, "tap:" + str(day2))["offset"] == day2.stat().st_size
        with day1.open("a") as stream:
            stream.write("\n")
        receipt = sources.ingest_tap(db, tmp_path / "openai-usage-*.jsonl", NOW - 60, NOW + 60)
        assert receipt["observations"] == 1
        assert db.execute("SELECT count(*) FROM tap_observations").fetchone()[0] == 3
        assert state_get(db, "tap:" + str(day1))["offset"] == day1.stat().st_size


def test_a_day_file_leaves_only_when_old_drained_and_unchanged_for_24_hours(tmp_path):
    eligible = put(tmp_path / "openai-usage-2026-11-30.jsonl", "eligible", at=NOW - 7 * 86400)
    young = put(tmp_path / "openai-usage-2026-12-01.jsonl", "young", at=NOW - 6 * 86400)
    changing = put(tmp_path / "openai-usage-2026-11-29.jsonl", "changing", at=NOW - 8 * 86400)
    partial = put(tmp_path / "openai-usage-2026-11-28.jsonl", "partial", newline=False)
    legacy = put(tmp_path / "openai-usage.jsonl", "legacy")
    for path in (eligible, young, partial, legacy):
        os.utime(path, (NOW - 86400, NOW - 86400))
    os.utime(changing, (NOW - 86399, NOW - 86399))
    pattern = tmp_path / "openai-usage-*.jsonl"
    with connect(tmp_path / "ledger.sqlite") as db:
        sources.ingest_tap(db, pattern, 0, NOW + 1)
        db.commit()  # deletion follows a durable ingest, not an uncommitted offset
        removed = sources.retire_tap_files(db, pattern, now=NOW)
        assert removed == [str(eligible)]
        assert not eligible.exists()
        assert all(p.exists() for p in (young, changing, partial, legacy))


def test_a_rolled_back_ingest_cannot_authorize_tap_deletion(tmp_path):
    path = put(tmp_path / "openai-usage-2026-11-30.jsonl", "not-durable")
    os.utime(path, (NOW - 86400, NOW - 86400))
    pattern = tmp_path / "openai-usage-*.jsonl"
    db = connect(tmp_path / "ledger.sqlite")
    try:
        db.commit()
        sources.ingest_tap(db, pattern, 0, NOW + 1)
        db.rollback()
        assert sources.retire_tap_files(db, pattern, now=NOW) == []
        assert path.exists()
        sources.ingest_tap(db, pattern, 0, NOW + 1)
        db.commit()
        assert sources.retire_tap_files(db, pattern, now=NOW) == [str(path)]
    finally:
        db.close()


def test_all_tap_consumers_use_the_shared_file_inventory():
    root = Path(__file__).resolve().parents[1]
    for path in ("scripts/oc_cache_check.py", "scripts/oc_feature_smoke.py",
                 "scripts/lifecycle_probes/opencode_probe.py", "scripts/oc_archive.py"):
        assert "tap_files(" in (root / path).read_text(encoding="utf-8"), path


def test_explicit_activation_retirement_drains_and_commits_the_single_file(tmp_path):
    legacy = put(tmp_path / "openai-usage.jsonl", "single")
    with connect(tmp_path / "ledger.sqlite") as db:
        result = sources.retire_legacy_tap(db, tmp_path / "openai-usage-*.jsonl")
        assert result["retired"] is True and not legacy.exists()
        assert db.execute("SELECT count(*) FROM tap_observations").fetchone()[0] == 1
        assert not db.in_transaction


def test_single_file_with_a_partial_tail_stays_until_the_next_retirement(tmp_path):
    legacy = put(tmp_path / "openai-usage.jsonl", "partial", newline=False)
    with connect(tmp_path / "ledger.sqlite") as db:
        result = sources.retire_legacy_tap(db, tmp_path / "openai-usage-*.jsonl")
        assert result["retired"] is False and legacy.exists()
        with legacy.open("a") as stream:
            stream.write("\n")
        assert sources.retire_legacy_tap(db, tmp_path / "openai-usage-*.jsonl")["retired"] is True
        assert not legacy.exists()
