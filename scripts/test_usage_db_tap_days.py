"""Dated proxy tap files: fixture-only rotation, cursors and scheduled deletion."""
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))

import usage_db_sources as sources
from usage_db_store import connect
from stream_observation import ObservationStore
from test_oc_stream_observation import exchange

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc).timestamp()
TODAY = date(2026, 12, 7)


def put(path, ident, *, at=NOW, newline=True):
    path.write_text(json.dumps({
        "time": datetime.fromtimestamp(at, timezone.utc).isoformat(),
        "session": "unmatched", "response_id": ident, "model": "openai/gpt-6.1-sol",
    }) + ("\n" if newline else ""), encoding="utf-8")
    return path


def test_tap_files_lists_dated_day_files_in_order_and_names_undated_ones_for_warning(tmp_path):
    old = put(tmp_path / "openai-usage-2026-12-05.jsonl", "old")
    new = put(tmp_path / "openai-usage-2026-12-07.jsonl", "new")
    legacy = put(tmp_path / "openai-usage.jsonl", "legacy")
    os.utime(legacy, (NOW - 86400, NOW - 86400))
    put(tmp_path / "unrelated.jsonl", "unrelated")
    assert sources.tap_files(tmp_path) == [old, new]
    assert sources.tap_files(old) == [old]
    assert sources.tap_files(legacy) == []          # the undated transition file is never a dated tap
    assert sources.undated_tap_files(tmp_path) == [legacy, tmp_path / "unrelated.jsonl"]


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
        sources.ingest_tap(db, tmp_path, NOW - 60, NOW + 60)
        assert db.execute("SELECT count(*) FROM tap_observations").fetchone()[0] == 2
        assert sources._tap_cursor_get(db, day1)["offset"] < day1.stat().st_size
        assert sources._tap_cursor_get(db, day2)["offset"] == day2.stat().st_size
        with day1.open("a") as stream:
            stream.write("\n")
        receipt = sources.ingest_tap(db, tmp_path, NOW - 60, NOW + 60)
        assert receipt["observations"] == 1
        assert db.execute("SELECT count(*) FROM tap_observations").fetchone()[0] == 3
        assert sources._tap_cursor_get(db, day1)["offset"] == day1.stat().st_size


def test_a_closed_day_leaves_only_when_drained_and_a_partial_tail_or_undated_file_stays(tmp_path):
    closed = put(tmp_path / "openai-usage-2026-11-30.jsonl", "closed", at=NOW - 7 * 86400)
    today = put(tmp_path / "openai-usage-2026-12-07.jsonl", "today")
    partial = put(tmp_path / "openai-usage-2026-11-28.jsonl", "partial", newline=False)
    legacy = put(tmp_path / "openai-usage.jsonl", "legacy")
    with connect(tmp_path / "ledger.sqlite") as db:
        sources.ingest_tap(db, tmp_path, 0, NOW + 1)
        db.commit()  # deletion follows a durable ingest, not an uncommitted offset
        removed = sources.retire_tap_files(db, tmp_path, today_utc=TODAY)
        assert removed == [closed.name]
        assert not closed.exists()
        assert all(p.exists() for p in (today, partial, legacy))
        assert sources.undated_tap_files(tmp_path) == [legacy]


def test_a_file_with_unread_appended_bytes_is_not_retired(tmp_path):
    path = put(tmp_path / "openai-usage-2026-11-30.jsonl", "one", at=NOW - 7 * 86400)
    with connect(tmp_path / "ledger.sqlite") as db:
        sources.ingest_tap(db, tmp_path, 0, NOW + 1)
        db.commit()
        put(path, "two", at=NOW - 7 * 86400)   # a rewritten file the committed cursor never read
        with path.open("a") as stream:
            stream.write(json.dumps({"time": datetime.fromtimestamp(NOW - 6 * 86400, timezone.utc).isoformat(),
                                     "session": "unmatched", "response_id": "three"}) + "\n")
        assert sources.retire_tap_files(db, tmp_path, today_utc=TODAY) == []
        assert path.exists()


def test_a_rolled_back_ingest_cannot_authorize_tap_deletion(tmp_path):
    path = put(tmp_path / "openai-usage-2026-11-30.jsonl", "not-durable")
    db = connect(tmp_path / "ledger.sqlite")
    try:
        db.commit()
        sources.ingest_tap(db, tmp_path, 0, NOW + 1)
        db.rollback()
        assert sources.retire_tap_files(db, tmp_path, today_utc=TODAY) == []
        assert path.exists()
        sources.ingest_tap(db, tmp_path, 0, NOW + 1)
        db.commit()
        assert sources.retire_tap_files(db, tmp_path, today_utc=TODAY) == [path.name]
    finally:
        db.close()


def test_all_tap_consumers_use_the_shared_file_inventory():
    root = Path(__file__).resolve().parents[1]
    for path in ("scripts/oc_cache_check.py", "scripts/oc_feature_smoke.py",
                 "scripts/lifecycle_probes/opencode_probe.py", "scripts/oc_archive.py"):
        assert "tap_files(" in (root / path).read_text(encoding="utf-8"), path
