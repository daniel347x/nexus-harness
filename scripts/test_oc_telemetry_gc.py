"""Disposable telemetry GC, isolated from every live database and cache."""
import fcntl
import gzip
import json
import os
from pathlib import Path
import sqlite3

import pytest

import oc_telemetry as T

NOW = 1_800_000_000.0
DAY = 86400


@pytest.fixture
def cache(tmp_path, monkeypatch):
    directory = tmp_path / "cache"
    directory.mkdir()
    monkeypatch.setattr(T, "CACHE_DIR", directory)
    monkeypatch.setattr(T, "OC_DB", tmp_path / "oc.db")
    monkeypatch.setattr(T, "HOST_DB", tmp_path / "host.db")
    monkeypatch.setattr(T, "transcript_path", lambda sid: None)
    monkeypatch.setattr(T.time, "time", lambda: NOW)
    with sqlite3.connect(T.OC_DB) as con:
        con.execute("create table session_v2(id text primary key, time_archived integer)")
        con.executemany("insert into session_v2 values (?,?)", [("ses_live", None), ("ses_archived", 123)])
    with sqlite3.connect(T.HOST_DB) as con:
        con.execute("create table sessions(sid text primary key, record text)")
        for sid, extra in [("live", {}), ("archived", {"archived": {"key": "claude:cc-archived"}})]:
            con.execute("insert into sessions values (?,?)", (sid, json.dumps({"native_uuid": sid, **extra})))

    def write(sid, age=2 * DAY, version=None, legacy=False):
        path = T.cache_path(sid)
        body = {"v": T.EXTRACT_VERSION if version is None else version, "steps": ["x" * 1000]}
        if legacy:
            body = {"steps": ["x" * 1000], "v": body["v"]}
        with gzip.open(path, "wt") as out:
            json.dump(body, out, separators=(",", ":"))
        os.utime(path, (NOW - age, NOW - age))
        return path
    return write


def test_sweep_removes_only_disposable_entries_and_is_silent(cache, capsys):
    keep = [cache("ses_live"), cache("cc-live"), cache("cc-live-claude-phases"),
            cache("fresh-old", age=30, version=1), cache("future", version=T.EXTRACT_VERSION + 1)]
    remove = [cache("old-version", version=1), cache("legacy-version", version=1, legacy=True),
              cache("ses_removed"), cache("ses_archived"), cache("cc-removed"),
              cache("cc-archived-claude-phases"), cache("idle", age=8 * DAY)]
    untouched = T.CACHE_DIR / "operation-receipt.json"
    untouched.write_text("valuable")
    temp = T.CACHE_DIR / ".tmp_inflight.gz"
    temp.write_bytes(b"unfinished")
    os.utime(temp, (NOW, NOW))
    result = T.cache_sweep(now=NOW)
    assert result["removed"] == len(remove)
    assert all(path.exists() for path in keep)
    assert not any(path.exists() for path in remove)
    assert (untouched.read_text(), temp.read_bytes()) == ("valuable", b"unfinished")
    assert capsys.readouterr() == ("", "")


def test_throttle_is_persistent_version_aware_and_does_not_accumulate_stamps(cache):
    T.cache_sweep(now=NOW)
    late = cache("late-old", version=1)
    assert T.cache_sweep(now=NOW + 1)["removed"] == 0
    assert late.exists()
    assert T.cache_sweep(now=NOW + T.CACHE_SWEEP_SECONDS)["removed"] == 1
    stamp = (T.CACHE_DIR / ".sweep.lock").read_text().split()
    assert len(stamp) == 2
    assert T.cache_sweep(force=True, now=NOW + 2 * T.CACHE_SWEEP_SECONDS)["removed"] == 0
    assert len((T.CACHE_DIR / ".sweep.lock").read_text().split()) == 2


def test_recent_hit_touches_open_inode_and_is_spared(cache):
    old = cache("ses_live", age=8 * DAY)
    assert T.cache_get("ses_live")["steps"]
    assert old.stat().st_mtime == NOW
    assert T.cache_sweep(now=NOW)["removed"] == 0


def test_failed_use_clock_touch_does_not_turn_a_readable_cache_into_a_miss(cache, monkeypatch):
    cache("ses_live")
    monkeypatch.setattr(T.os, "utime", lambda *a, **kw: (_ for _ in ()).throw(PermissionError()))
    assert T.cache_get("ses_live")["steps"]


def test_abandoned_temps_expire_but_an_inflight_writer_is_spared(cache):
    temp = T.CACHE_DIR / ".tmp_abandoned.gz"
    temp.write_bytes(b"partial gzip")
    os.utime(temp, (NOW - 8 * DAY, NOW - 8 * DAY))
    with T.cache_lock():
        assert T.cache_sweep(force=True, now=NOW)["removed"] == 0
    assert temp.exists()
    assert T.cache_sweep(force=True, now=NOW)["removed"] == 1
    assert not temp.exists()


@pytest.mark.parametrize("stamp", [b"17 interrupted", b"17 999999999999", b"\xff\xff"])
def test_damaged_or_future_throttle_stamp_is_healed(cache, stamp):
    path = cache("idle", age=8 * DAY)
    (T.CACHE_DIR / ".sweep.lock").write_bytes(stamp)
    assert T.cache_sweep(now=NOW)["removed"] == 1
    assert not path.exists()


def test_inflight_reads_and_writes_do_not_wait_for_the_sweep(cache):
    old = cache("old", age=8 * DAY)
    with T.cache_lock():
        assert T.cache_sweep(force=True, now=NOW)["removed"] == 0
    assert old.exists()
    assert T.cache_sweep(force=True, now=NOW)["removed"] == 1
    with (T.CACHE_DIR / ".sweep.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert T.cache_sweep(force=True, now=NOW)["removed"] == 0


def test_replaced_or_touched_entry_is_rechecked_before_unlink(cache, monkeypatch):
    path = cache("old", version=1)

    def replaced(candidate):
        assert candidate == path
        T.cache_put("old", {"steps": ["replacement"]})
        return 1

    monkeypatch.setattr(T, "cache_version", replaced)
    assert T.cache_sweep(now=NOW)["removed"] == 0
    assert T.cache_get("old")["steps"] == ["replacement"]


def test_unknown_source_inventory_does_not_mean_removed(cache):
    path = cache("ses_live")
    T.OC_DB.write_bytes(b"not sqlite")
    T.HOST_DB.write_bytes(b"not sqlite")
    assert T.cache_sweep(now=NOW)["removed"] == 0
    assert path.exists()


@pytest.mark.parametrize("raw", ["null", "[]", '"scalar"'])
def test_bad_host_metadata_is_unknown_not_a_housekeeping_crash(cache, raw):
    with sqlite3.connect(T.HOST_DB) as con:
        con.execute("insert into sessions values ('broken', ?)", (raw,))
    keep = cache("cc-live")
    old = cache("idle", age=8 * DAY)
    assert T.cache_sweep(now=NOW)["removed"] == 1
    assert keep.exists() and not old.exists()


def test_native_transcript_without_host_record_is_still_a_source(cache, monkeypatch):
    path = cache("cc-native")
    monkeypatch.setattr(T, "transcript_path", lambda sid: Path("native.jsonl"))
    assert T.cache_sweep(now=NOW)["removed"] == 0
    assert path.exists()


@pytest.mark.parametrize("failure", [OSError("write failed"), TypeError("cannot serialize")])
def test_cache_put_cleans_failed_temps_and_keeps_existing_parse(cache, monkeypatch, failure):
    path = cache("ses_live")
    before = path.read_bytes()
    if isinstance(failure, OSError):
        monkeypatch.setattr(T.os, "replace", lambda *args: (_ for _ in ()).throw(failure))
        T.cache_put("ses_live", {"steps": []})
    else:
        with pytest.raises(TypeError):
            T.cache_put("ses_live", {"steps": {object()}})
    assert path.read_bytes() == before
    assert not list(T.CACHE_DIR.glob(".tmp_*"))


def test_current_version_is_first_even_when_republishing_a_legacy_state(cache):
    T.cache_put("ses_live", {"steps": [], "v": 1})
    with gzip.open(T.cache_path("ses_live"), "rb") as out:
        assert out.read().startswith(f'{{"v":{T.EXTRACT_VERSION},'.encode())


def test_cli_sweep_alone_is_silent_and_no_cache_leaves_cache_alone(cache, monkeypatch, capsys):
    old = cache("old", age=8 * DAY)
    assert T.main(["--sweep-cache"]) == 0
    assert not old.exists()
    assert capsys.readouterr() == ("", "")
    monkeypatch.setattr(T, "cache_sweep", lambda **kw: pytest.fail("--no-cache collected the cache"))
    assert T.main(["--sid", "anything", "--role", "RECON", "--no-cache"]) == 2
