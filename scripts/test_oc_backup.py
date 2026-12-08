"""oc_backup: the guards of plan [ap:UT4IK9] §5.4, the ladder, the groups and restore, on a fake home in tmp_path."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_backup as ob

T0 = datetime(2026, 11, 24, 10, 15, tzinfo=timezone.utc)
REAL_CONFIG = json.loads(ob.CONFIG_PATH.read_text(encoding="utf-8"))


def make_db(path, rows=50, wal=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    if wal:
        db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY, body TEXT)")
    db.executemany("INSERT INTO t(body) VALUES (?)", [(f"row {i} " + "x" * 200,) for i in range(rows)])
    db.commit()
    return db  # kept open, so the WAL stays (as with a live program)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def outside_the_syncback_window(monkeypatch):
    """Freeze receipt/status UTC at T0 and Library moves at 05:20 local, outside SyncBack.

    Snapshot times and assertion offsets use T0, so wall time must never age the fixture past verify's limit.
    """
    monkeypatch.setattr(ob, "utc_now", lambda: T0)
    monkeypatch.setattr(ob, "_local_now", lambda: datetime(2026, 11, 24, 5, 20).astimezone())


@pytest.fixture(autouse=True)
def fixture_backup_units(monkeypatch):
    """Status tests never inspect this machine's live backup services."""
    capture = ob._run_capture

    def read(argv, *args, **kwargs):
        if argv[:2] == ["systemctl", "show"]:
            return 0, b"", b""
        return capture(argv, *args, **kwargs)

    monkeypatch.setattr(ob, "_run_capture", read)


@pytest.fixture
def env(tmp_path):
    home, root, state = tmp_path / "home", tmp_path / "backup", tmp_path / "state"
    write(home / ".config/opencode-companion/claude-accounts.json", '{"accounts": ["a"]}')
    write(home / ".config/opencode-companion/subscriptions.json", '{"schemaVersion": 1, "accounts": []}')
    write(home / ".config/opencode/opencode.json", '{"model": "x"}')
    write(home / ".claude.json", '{"projects": {}}')
    write(home / ".claude/settings.json", '{"cleanupPeriodDays": 3650}')
    write(home / ".local/state/opencode-companion/telemetry/a.json", "{}")
    write(home / ".bashrc", "# shell\n")
    for i in range(30):
        write(home / f".claude/projects/p{i % 3}/s{i}.jsonl", "".join(f'{{"n": {n}}}\n' for n in range(20)))
    write(home / ".local/state/opencode-companion/claude-headless/1111/g000001/stdout.bin", "stream\n")
    write(home / ".local/state/opencode-companion/claude-headless/1111/owner.lock", "")
    dbs = [make_db(home / ".local/share/opencode/opencode.db"),
           make_db(home / ".local/state/opencode-companion/history/archive.sqlite3"),
           make_db(home / ".local/state/opencode-companion/chatgpt-switch.sqlite3", rows=5),
           make_db(home / ".local/state/opencode-companion/usage.sqlite", rows=80),
           make_db(home / ".local/state/opencode-companion/claude-headless/host.sqlite3", rows=120)]
    # Groups A-F on this fake home; never the real Library (the lenv fixture adds G-J and a fake Library).
    cfg = {key: value for key, value in REAL_CONFIG.items() if key != "library_root"}
    cfg.pop("library_repository", None)  # ordinary fixtures never read the real nexus-data source
    cfg.update(home=str(home), local_root=str(root), state_dir=str(state),
               groups={g: v for g, v in json.loads(json.dumps(REAL_CONFIG["groups"])).items() if g in "ABCDEF"})
    cfg["groups"]["C"]["full_shards"] = 2
    path = tmp_path / "backup.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    cfg = ob.load_config(path)
    ob.init(cfg)
    yield SimpleNamespace(home=home, root=root, state=state, cfg=cfg, tmp=tmp_path, dbs=dbs)
    for db in dbs:
        db.close()


def run(env, tier, minutes, expect=0):
    code, entry = ob.run_snapshot(env.cfg, tier, now=T0 + timedelta(minutes=minutes))
    assert code == expect, entry
    return entry


def receipt(env, name):
    return json.loads((env.root / "snapshots" / name / "receipt.json").read_text(encoding="utf-8"))


def tar_names(path):
    with tarfile.open(path, "r:gz") as tar:
        return tar.getnames()


# ---------------------------------------------------------------- §5.4.1-3: the roots, the marker, the one delete

def test_prune_refuses_empty_relative_outside_symlink_and_wrong_marker(env):
    zones = ob.zones(env.cfg)
    zone = zones["snapshots"]
    for bad in (None, "", " ", ".", "..", "/"):
        with pytest.raises(ob.GuardError):
            ob.guarded_delete(bad, zone, env.cfg)
    with pytest.raises(ob.GuardError):
        ob.guarded_delete("snapshots/20261124T0000Z-15m", zone, env.cfg)
    outside = env.tmp / "elsewhere" / "20261124T0000Z-15m"
    write(outside / "receipt.json", "{}")
    with pytest.raises(ob.GuardError):
        ob.guarded_delete(outside, zone, env.cfg)
    escape = zone.container / "20261124T0015Z-15m"
    escape.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ob.GuardError):
        ob.guarded_delete(escape, zone, env.cfg)
    with pytest.raises(ob.GuardError):  # the root itself
        ob.guarded_delete(env.root, zone, env.cfg)
    foreign = zone.container / "20261124T0030Z-15m"
    write(foreign / "receipt.json", "{}")
    write(foreign / "notes.txt", "not ours")
    with pytest.raises(ob.GuardError):
        ob.guarded_delete(foreign, zone, env.cfg)
    nested = zone.container / "20261124T0045Z-15m"
    (nested / "sub").mkdir(parents=True)
    with pytest.raises(ob.GuardError):
        ob.guarded_delete(nested, zone, env.cfg)
    misnamed = zone.container / "keep-me"
    write(misnamed / "receipt.json", "{}")
    with pytest.raises(ob.GuardError):
        ob.guarded_delete(misnamed, zone, env.cfg)
    assert (outside / "receipt.json").exists() and (foreign / "notes.txt").exists() and misnamed.exists()
    ours = zone.container / "20261124T0100Z-15m"
    write(ours / "receipt.json", "{}")
    write(ours / "A.tar.gz", "x")
    assert ob.guarded_delete(ours, zone, env.cfg) and not ours.exists()
    marker = env.root / ob.MARKER
    marker.write_text(json.dumps({"id": "someone-else"}), encoding="utf-8")
    ours.mkdir()
    with pytest.raises(ob.GuardError, match="names"):
        ob.guarded_delete(ours, zone, env.cfg)
    marker.rename(env.tmp / "marker-aside.json")
    with pytest.raises(ob.GuardError, match="missing"):
        ob.guarded_delete(ours, zone, env.cfg)
    assert ours.exists()


def test_a_root_is_never_slash_home_a_drive_or_inside_home(env, tmp_path):
    for bad in ("/", "/home", "/mnt/e", "/mnt/c/", env.cfg["home"], str(env.home / ".config"), "", "relative/x"):
        with pytest.raises(ob.GuardError):
            ob.check_root(bad, ob.LOCAL_ID, env.cfg)
    with pytest.raises(ob.GuardError, match="missing"):
        ob.check_root(str(tmp_path / "nowhere"), ob.LOCAL_ID, env.cfg)
    assert ob.check_root(str(env.root), ob.LOCAL_ID, env.cfg) == Path(os.path.realpath(env.root))


def test_init_refuses_an_unmarked_folder_that_is_not_empty(env, tmp_path):
    other = tmp_path / "other"
    write(other / "precious.txt", "keep")
    cfg = dict(env.cfg, local_root=str(other))
    with pytest.raises(ob.GuardError, match="no marker"):
        ob.init(cfg)
    assert not (other / ob.MARKER).exists()


def test_a_run_without_the_marker_fails_and_writes_nothing(env):
    (env.root / ob.MARKER).rename(env.tmp / "aside.json")
    code, entry = ob.run_snapshot(env.cfg, "daily", now=T0)
    assert code == ob.EXIT_FAILED and "missing" in entry["error"]
    assert list((env.root / "snapshots").iterdir()) == []


# ---------------------------------------------------------------- the groups, end to end

def test_daily_base_then_15m_delta_and_restore(env):
    entry = run(env, "daily", 0)
    base = entry["snapshot"]
    got = receipt(env, base)
    assert {g: got["groups"][g]["status"] for g in "ABCD"} == dict.fromkeys("ABCD", "ok")
    assert got["groups"]["C"]["mode"] == "full" and len(got["groups"]["C"]["packed"]) == 2
    assert got["groups"]["C"]["tree_files"] == 32 and got["groups"]["D"]["mode"] == "packed"
    names = tar_names(env.root / "snapshots" / base / "A.tar.gz")
    assert ".claude.json" in names and ".local/state/opencode-companion/chatgpt-switch.sqlite3" in names
    assert not any(n.endswith(("-wal", "-shm")) for n in names), "a database's WAL is never copied raw"
    assert not any("claude-headless" in n or ".claude/projects" in n for n in names)
    c_names = [n for f in got["groups"]["C"]["packed"] for n in tar_names(env.root / "snapshots" / base / f["file"])]
    assert not any("host.sqlite3" in n for n in c_names)
    with open(env.home / ".claude/projects/p0/s0.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"n": "appended"}\n')
    write(env.home / ".claude/projects/p1/new.jsonl", '{"whole": 1}\n{"torn": ')
    later = run(env, "15m", 15)["snapshot"]
    got = receipt(env, later)
    c = got["groups"]["C"]
    assert c["mode"] == "delta" and c["base"] == base and c["files"] == 2 and c["tree_files"] == 33
    assert got["groups"]["D"]["mode"] == "unchanged" and got["groups"]["D"]["held_in"] == base
    assert set(got["depends_on"]) == {base}
    side = env.tmp / "restore-c"
    done = ob.restore_group(env.cfg, "C", later, str(side))
    assert done["files"] == 33
    assert (side / ".claude/projects/p0/s0.jsonl").read_text().endswith('{"n": "appended"}\n')
    assert (side / ".claude/projects/p1/new.jsonl").read_text() == '{"whole": 1}\n'
    assert done["torn_lines_dropped"] == [[".claude/projects/p1/new.jsonl", len('{"torn": ')]]
    assert (side / ".claude/projects/p2/s29.jsonl").exists()
    db_side = env.tmp / "restore-d"
    done = ob.restore_group(env.cfg, "D", later, str(db_side))
    assert done["quick_check"] == "ok" and done["from_snapshot"] == base
    with pytest.raises(ob.GuardError):
        ob.restore_group(env.cfg, "D", later, str(db_side))  # never into an existing folder


def test_history_database_is_copied_again_only_when_it_changed(env):
    base = run(env, "daily", 0)["snapshot"]
    first = run(env, "15m", 15)["snapshot"]
    assert receipt(env, first)["groups"]["D"]["mode"] == "unchanged"
    env.dbs[1].execute("INSERT INTO t(body) VALUES ('new conversation')")
    env.dbs[1].commit()
    second = run(env, "15m", 30)["snapshot"]
    d = receipt(env, second)["groups"]["D"]
    assert d["mode"] == "packed" and d["held_in"] == second
    third = run(env, "15m", 45)["snapshot"]
    assert receipt(env, third)["groups"]["D"]["held_in"] == second
    assert set(receipt(env, third)["depends_on"]) == {base, second}
    assert (env.root / "snapshots" / second / "D.sqlite3.gz").exists()
    assert not (env.root / "snapshots" / third / "D.sqlite3.gz").exists()


def test_every_database_snapshot_passes_quick_check_and_a_bad_one_is_refused(env):
    zones = ob.zones(env.cfg)
    good = ob.sqlite_snapshot(env.home / ".local/share/opencode/opencode.db", "B", env.cfg, zones["stage"])
    assert good["quick_check"] == "ok"
    with sqlite3.connect(good["staged"]) as copy:
        assert copy.execute("SELECT count(*) FROM t").fetchone()[0] == 50  # rows still in the WAL are in the copy
    ob.guarded_delete(good["staged"], zones["stage"], env.cfg)
    bad = env.tmp / "bad.db"
    make_db(bad, rows=2000, wal=False).close()
    with open(bad, "r+b") as handle:  # scribble over a few b-tree pages in the middle
        handle.seek(4096 * 5)
        handle.write(os.urandom(4096 * 3))
    with pytest.raises(ob.SnapshotError):
        ob.sqlite_snapshot(bad, "B", env.cfg, zones["stage"])
    assert [p.name for p in zones["stage"].container.iterdir()] == [ob.MARKER], "a refused copy leaves nothing"


def test_sources_are_only_read(env):
    def fingerprint():
        out = {}
        for path in sorted(env.home.rglob("*")):
            if path.is_file() and not path.name.endswith("-shm"):
                out[str(path)] = (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
        return out
    before = fingerprint()
    run(env, "daily", 0)
    run(env, "15m", 15)
    assert fingerprint() == before


def test_symlinks_are_stored_never_followed(env):
    secret = write(env.tmp / "outside" / "secret.txt", "not part of the home")
    (env.home / ".claude-third").mkdir()
    (env.home / ".claude-third/projects").symlink_to(env.home / ".claude/projects")
    (env.home / ".claude-third/leak").symlink_to(secret)
    name = run(env, "daily", 0)["snapshot"]
    with tarfile.open(env.root / "snapshots" / name / "A.tar.gz", "r:gz") as tar:
        links = {m.name: m for m in tar.getmembers() if m.name.startswith(".claude-third/")}
    assert links[".claude-third/leak"].issym() and links[".claude-third/projects"].issym()
    assert not any(m.isfile() for m in links.values())


def test_rewritten_whole_json_keeps_the_last_good_copy_then_fails_twice(env):
    run(env, "daily", 0)
    good = (env.home / ".claude.json").read_bytes()
    write(env.home / ".claude.json", '{"half": ')
    entry = run(env, "15m", 15)
    assert entry["outcome"] == "ok" and entry["warnings"] and entry["thinning"]["skipped"]
    got = receipt(env, entry["snapshot"])
    assert got["items"]["A:.claude.json"] == "kept_last_good"
    with tarfile.open(env.root / "snapshots" / entry["snapshot"] / "A.tar.gz", "r:gz") as tar:
        assert tar.extractfile(".claude.json").read() == good
    entry = run(env, "15m", 30, expect=ob.EXIT_FAILED)
    assert any("A:.claude.json" in f and "twice" in f for f in entry["failures"])
    write(env.home / ".claude.json", '{"fixed": true}')
    assert run(env, "15m", 45)["outcome"] == "ok"


# ---------------------------------------------------------------- §5.4.5: the shrink guard

def test_shrink_guard_latches_keeps_everything_until_ack(env):
    run(env, "daily", 0)
    for step in range(1, 13):
        run(env, "15m", 15 * step)
    aside = env.tmp / "aside"
    aside.mkdir()
    for i in range(18):  # 18 of 32 files of group C vanish (moved aside, not deleted)
        os.rename(env.home / f".claude/projects/p{i % 3}/s{i}.jsonl", aside / f"s{i}.jsonl")
    entry = run(env, "15m", 15 * 13, expect=ob.EXIT_ALARM)
    assert entry["alarms"] and entry["thinning"]["removed"] == [] and (env.root / "receipts/ALARM.json").exists()
    for step in range(14, 17):  # still latched: every snapshot is kept, whatever the ladder says
        entry = run(env, "15m", 15 * step, expect=ob.EXIT_ALARM)
        assert entry["thinning"]["removed"] == []
    plan = ob.plan_thinning(ob.list_snapshots(env.root), env.cfg, tz=timezone.utc)
    assert plan["remove"], "the ladder would thin, but the latch stops it"
    report = ob.status_report(env.cfg, now=T0 + timedelta(minutes=15 * 16 + 1))
    assert report["state"] == "red" and any("alarm" in p for p in report["problems"])
    assert ob.main(["--config", env.cfg["_path"], "prune", "--apply"]) == ob.EXIT_FAILED  # refused while latched
    assert ob.ack_alarm(env.cfg) == 0 and not (env.root / "receipts/ALARM.json").exists()
    entry = run(env, "15m", 15 * 17)
    assert entry["outcome"] == "ok" and entry["thinning"]["removed"]


@pytest.mark.parametrize("source", [".config/opencode", ".config/opencode-companion/subscriptions.json"])
def test_a_missing_required_source_raises_the_alarm(env, source):
    run(env, "daily", 0)
    os.rename(env.home / source, env.tmp / "source-aside")
    entry = run(env, "15m", 15, expect=ob.EXIT_ALARM)
    assert any(a["kind"] == "missing" and a["source"] == source for a in entry["alarms"])


def test_shrink_rules_ignore_small_byte_drops_and_catch_an_emptied_source():
    cfg = {"shrink": REAL_CONFIG["shrink"]}
    prev = {"groups": {"A": {"status": "ok", "measure": {"files": 1000, "bytes": 170_000_000},
                             "measure_by_source": {".config": {"files": 150}, ".claude": {"files": 400}}},
                       "B": {"status": "ok", "measure": {"bytes": 41_000_000}}}}
    small = {"groups": {"A": {"status": "ok", "measure": {"files": 990, "bytes": 119_000_000},
                              "measure_by_source": {".config": {"files": 150}, ".claude": {"files": 395}}},
                        "B": {"status": "ok", "measure": {"bytes": 40_000_000}}}}
    assert ob.shrink_alarms(small, prev, cfg) == []
    wiped = json.loads(json.dumps(small))
    wiped["groups"]["A"]["measure_by_source"][".config"] = {"files": 3}
    wiped["groups"]["B"]["measure"]["bytes"] = 100_000
    kinds = sorted((a["group"], a.get("source", "")) for a in ob.shrink_alarms(wiped, prev, cfg))
    assert kinds == [("A", ".config"), ("B", "")]


# ---------------------------------------------------------------- §5.4.4: the ladder and its floors

def snaps_every_15_minutes(days, start=datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)):
    out = []
    moment = start
    while moment < start + timedelta(days=days):
        tier = "daily" if (moment.hour, moment.minute) == (5, 15) else "15m"
        out.append({"name": f"{moment:%Y%m%dT%H%MZ}-{tier}", "at": moment, "tier": tier, "receipt": {"depends_on": []},
                    "path": None})
        moment += timedelta(minutes=15)
    return out


def test_ladder_keeps_8_12_8_and_the_dailies():
    snaps = snaps_every_15_minutes(20)
    cfg = {"ladder": REAL_CONFIG["ladder"], "max_removals_per_run": 10_000}
    plan = ob.plan_thinning(snaps, cfg, tz=timezone.utc)
    kept = [s for s in snaps if s["name"] in plan["keep"]]
    reasons = [r for s in kept for r in plan["keep"][s["name"]]]
    assert sum(r.startswith("15-minute") for r in reasons) == 8
    assert sum(r.startswith("hourly") for r in reasons) == 12
    assert sum(r.startswith("6-hourly") for r in reasons) == 8
    assert sum(r.startswith("daily") for r in reasons) == 14
    assert sum(r.startswith("weekly") for r in reasons) == 3  # Nov 1-20, 2026: three weeks from Sunday the 1st
    assert sum(r.startswith("monthly") for r in reasons) == 1
    assert len(kept) < 50
    assert len(plan["remove"]) == len(snaps) - len(kept)
    hourly = [s for s in kept if any(r.startswith("hourly") for r in plan["keep"][s["name"]])]
    assert all(s["at"].minute == 0 for s in hourly)


def test_floors_cap_dependencies_and_unknown_kinds():
    snaps = snaps_every_15_minutes(0.08)  # 8 runs: no 15-minute snapshot may go
    cfg = {"ladder": REAL_CONFIG["ladder"], "max_removals_per_run": 4}
    assert ob.plan_thinning(snaps, cfg, tz=timezone.utc)["remove"] == []
    snaps = snaps_every_15_minutes(3)
    snaps[-1]["receipt"]["depends_on"] = [snaps[0]["name"]]
    snaps[1]["tier"] = "6h"
    snaps[2]["receipt"] = None
    plan = ob.plan_thinning(snaps, cfg, tz=timezone.utc)
    assert any("needed by" in r for r in plan["keep"][snaps[0]["name"]])
    assert snaps[1]["name"] in plan["keep"] and snaps[2]["name"] in plan["keep"]
    assert len(plan["remove"]) == 4 and plan["deferred"]
    assert [r["name"] for r in plan["remove"]] == sorted(r["name"] for r in plan["remove"])  # oldest first


def test_thinning_removes_only_through_the_guard(env):
    run(env, "daily", 0)
    removed = []
    for step in range(1, 14):
        removed += run(env, "15m", 15 * step)["thinning"]["removed"]
    assert removed, "thirteen runs in three hours leave some outside the ladder"
    names = [p.name for p in (env.root / "snapshots").iterdir()]
    plan = ob.plan_thinning(ob.list_snapshots(env.root), env.cfg)
    assert plan["remove"] == [] and len(names) == len(plan["keep"])
    assert receipt(env, sorted(names)[0])["tier"] == "daily", "the base every delta needs is kept"


# ---------------------------------------------------------------- the lock, leftovers, the Library window

def test_a_15m_run_skips_while_another_holds_the_lock_and_fails_when_it_is_stuck(env):
    with ob.run_lock(env.cfg, 0, "daily") as lock:
        assert lock["busy"] is False
        entry = run(env, "15m", 0)
        assert entry["outcome"] == "skipped"
        lock_file = env.state / "run.lock"
        stuck = {"pid": 1, "tier": "daily", "started_at": "2020-01-01T00:00:00Z"}
        fd = os.open(lock_file, os.O_RDWR)
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps(stuck).encode(), 0)
        os.close(fd)
        code, entry = ob.run_snapshot(env.cfg, "15m", now=T0)
        assert code == ob.EXIT_FAILED and "held the lock" in entry["error"]
    assert list((env.root / "snapshots").iterdir()) == []


def test_crashed_runs_leftovers_are_cleaned_through_the_guard(env):
    zones = ob.zones(env.cfg)
    crashed = zones["tmp"].container / ".tmp-20261124T0400Z-15m-999"
    write(crashed / "A.tar.gz", "partial")
    foreign = zones["tmp"].container / ".tmp-20261124T0401Z-15m-998"
    write(foreign / "unexpected.bin", "?")
    staged = write(zones["stage"].container / "B-999-0123abcd.sqlite3", "old copy")
    entry = run(env, "daily", 0)
    assert not crashed.exists() and not staged.exists()
    assert foreign.exists() and any("unexpected.bin" in p for p in entry["problems"])


def test_the_library_job_refuses_the_syncback_window():
    # Local wall-clock times (SyncBack runs at 09:00 local), whatever zone the test process runs in.
    for hh, mm in ((8, 45), (9, 0), (9, 14)):
        with pytest.raises(ob.GuardError):
            ob.refuse_in_syncback_window(datetime(2026, 11, 24, hh, mm).astimezone())
    for hh, mm in ((8, 44), (9, 15), (5, 15)):
        ob.refuse_in_syncback_window(datetime(2026, 11, 24, hh, mm).astimezone())


# ---------------------------------------------------------------- status and the units

def test_status_is_ok_after_runs_and_red_when_stale(env):
    run(env, "daily", 0)
    run(env, "6h", 5)
    run(env, "15m", 15)
    finished = json.loads((env.root / "receipts/last-success.json").read_text())["finished_at"]
    now = datetime.strptime(finished, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert now == T0, "receipt timestamps use the fixture clock, not the date the tests run"
    default_report = ob.status_report(env.cfg)
    assert default_report["checked_at"] == finished and default_report["state"] == "ok", default_report["problems"]
    report = ob.status_report(env.cfg, now=now + timedelta(minutes=5))
    assert report["state"] == "ok", report["problems"]
    assert set(report["groups"]) == set("ABCDEF") and report["snapshots"]["count"] == 4
    assert report["groups"]["F"]["stale_limit_minutes"] == 420 and report["groups"]["A"]["stale_limit_minutes"] == 45
    assert "OK" in ob.render_status(report)
    late = ob.status_report(env.cfg, now=now + timedelta(minutes=50))
    assert late["state"] == "red" and any("no good run" in p for p in late["problems"])


def test_units_render_with_no_placeholder_left(env):
    rendered = ob.render_units(env.cfg)
    assert set(rendered) == set(ob.UNITS)
    service = rendered["wsl-backup-15m.service"]
    assert f"User={env.cfg['user']}" in service and "backup run --tier 15m" in service and "@" not in service
    assert "IOSchedulingClass=idle" in service
    assert "OnCalendar=*:0/15" in rendered["wsl-backup-15m.timer"]
    assert "OnCalendar=*-*-* 00/6:20:00" in rendered["wsl-backup-6h.timer"]
    assert "backup run --tier 6h" in rendered["wsl-backup-6h.service"] and "TimeoutStartSec=5400" in rendered["wsl-backup-6h.service"]
    assert "Persistent=true" in rendered["wsl-backup-daily.timer"]
    canonical = ob.stable_entry("scripts/oc.sh", origin=ob.__file__)
    for name, text in rendered.items():
        assert "/var/lib/opencode-companion/runtime" not in text
        if name.endswith(".service"):
            assert f'ExecStart=/bin/bash "{canonical}"' in text


def test_render_units_from_a_snapshot_names_the_canonical_checkout(env, tmp_path, monkeypatch):
    commit = "e" * 40
    checkout = tmp_path / "canonical"
    (checkout / "scripts").mkdir(parents=True)
    snap = tmp_path / "runtime" / "opencode-companion" / commit
    snap.mkdir(parents=True)
    (snap / ".published-source.json").write_text(json.dumps({
        "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
        "commit": commit, "tree": "f" * 40, "root": str(snap), "checkout": str(checkout)}), encoding="utf-8")
    monkeypatch.setattr(ob, "__file__", str(snap / "scripts" / "oc_backup.py"))
    rendered = ob.render_units(env.cfg)
    for name, text in rendered.items():
        assert str(snap) not in text and "/var/lib/opencode-companion/runtime" not in text
        if name.endswith(".service"):
            assert f'ExecStart=/bin/bash "{checkout}/scripts/oc.sh"' in text


def test_the_real_config_loads_and_names_both_roots():
    cfg = ob.load_config()
    assert cfg["local_root"] == "/mnt/e/WSL-Backup" and cfg["library_credentials"] == "none"
    assert cfg["library_root"].endswith("ManagerLibrary/system-backup")
    assert list(cfg["groups"]) == list("ABCDEFGHIJKLM")
    assert cfg["groups"]["L"] == {"title": cfg["groups"]["L"]["title"], "kind": "tree", "root_key": "library_dir",
                                  "sources": ["engine"], "level": 6, "tiers": ["daily"]}   # no path written for it
    assert [ob.group_tiers(cfg["groups"][g]) for g in "AEF"] == [["15m", "daily"], ["6h"], ["6h"]]
    assert cfg["groups"]["E"]["retention"] == {"6h": 4, "daily": 7}
    assert cfg["groups"]["F"]["retention"] == {"6h": 4, "daily": 7, "weekly": 4}
    assert cfg["groups"]["F"]["source"].endswith("claude-headless/host.sqlite3")
    assert cfg["groups"]["K"]["tiers"] == ["daily"]
    assert cfg["groups"]["K"]["retention"] == {"newest": 1, "daily": 14, "weekly": 4}
    assert cfg["groups"]["K"]["allow_ignored"] == {} and cfg["groups"]["K"]["second_root"] is None
    assert cfg["groups"]["M"]["source"] == ".cache/opencode-companion/memory/index.sqlite3"
    assert ob.group_tiers(cfg["groups"]["M"]) == ["daily"]
    assert cfg["groups"]["M"]["retention"] == {"newest": 1}
    assert cfg["groups"]["M"]["library"] == {"daily": "memory", "newest": 3}
    assert cfg["library_repository"] == {"source": "/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data",
                                         "newest": 3, "level": 6}
    assert cfg["busy_fail_minutes"]["daily"] == 60 and cfg["busy_fail_minutes"]["library"] == 180
    assert {Path(path).name for path in cfg["groups"]["I"]["windows_startup_links"]} == {
        "AHK - MoveAllWindowsToCurrentMonitor.lnk",
        "AHK - NotesDirQuickOpen.lnk",
        "AHK - WindowSwitcher.lnk",
        "AHK - WindowSwitcherChrome.lnk",
        "CopyQGuard (Ctrl+Alt+Shift+D clipboard sentinel).lnk",
    }


def test_windows_watchdog_busy_limits_match_real_config():
    cfg = ob.load_config()
    watchdog = (Path(ob.__file__).resolve().parent / "windows" / "wsl_backup_watchdog.ps1").read_text(encoding="utf-8")
    match = re.search(r"\$limits\s*=\s*@\{([^}]+)\}", watchdog)
    assert match, "expected $limits hashtable in wsl_backup_watchdog.ps1"
    limits = {k: int(v) for k, v in re.findall(r"'([^']+)'\s*=\s*(\d+)", match.group(1))}
    assert limits == {tier: int(ob._busy_limit(cfg, tier)) for tier in ("1h", "6h", "daily", "library", "verify")}
    assert limits["library"] == 180


# ---------------------------------------------------------------- L: the engine's Library folder (spec [ap:VXED27] §21)

@pytest.fixture
def l_env(env, tmp_path, monkeypatch):
    """env plus group L exactly as config/backup.json has it, over a temporary Manager Library that a temporary copy
    of the Library's one settings file names (OC_SESSION_HISTORY_CONFIG): the engine's diary and shape for one program,
    and a decoy `engine` under the backup's own Library destination (system-backup, library_root), which L never reads."""
    library = tmp_path / "ManagerLibrary"
    write(library / "engine/programs/DEMO01/events.jsonl", '{"t":1.0,"k":"seat.started","id":1}\n'
                                                           '{"t":2.0,"k":"seat.ended","id":2}\n')
    write(library / "engine/programs/DEMO01/shape.json", '{"program": "[ap:DEMO01]", "legs": []}')
    write(library / "system-backup/engine/decoy.json", '{"decoy": true}')
    settings = write(tmp_path / "session-history.json", json.dumps({"library_dir": str(library)}))
    monkeypatch.setenv("OC_SESSION_HISTORY_CONFIG", str(settings))
    cfg = {k: v for k, v in env.cfg.items() if k != "_path"}
    cfg["groups"] = dict(cfg["groups"], L=json.loads(json.dumps(REAL_CONFIG["groups"]["L"])))
    path = tmp_path / "backup-l.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    env.cfg, env.library, env.settings = ob.load_config(path), library, settings
    return env


def test_l_copies_the_engines_library_folder_daily_from_the_library_its_one_setting_names(l_env, tmp_path):
    """Group L reads its root from the Library's one setting (library_dir, through root_key; the engine's writer reads
    the same one), never from the backup's own library_root: the daily base packs the engine's diary and shape as
    L.tar.gz, a 15-minute run leaves it out, verify reads it back, restore brings it back, and the one delete takes a
    daily folder that holds it (L.tar.gz is one of the tool's own names)."""
    gcfg = l_env.cfg["groups"]["L"]
    assert ob.group_root(l_env.cfg, gcfg) == l_env.library
    daily = run(l_env, "daily", 0)["snapshot"]
    got = receipt(l_env, daily)["groups"]["L"]
    assert got["status"] == "ok" and got["files"] == 2
    names = tar_names(l_env.root / "snapshots" / daily / "L.tar.gz")
    assert {"engine/programs/DEMO01/events.jsonl", "engine/programs/DEMO01/shape.json"} <= set(names)
    assert not any("decoy" in n for n in names)                          # the backup's own destination, never L's
    assert "L" not in receipt(l_env, run(l_env, "15m", 15)["snapshot"])["groups"]   # daily only
    checked = verify(l_env, minutes=20, snapshot=daily)
    assert checked["outcome"] == "ok", checked
    restored = tmp_path / "restore-l"
    assert ob.restore_group(l_env.cfg, "L", daily, str(restored))["files"] == 2
    assert (restored / "engine/programs/DEMO01/events.jsonl").read_text(encoding="utf-8") == \
        (l_env.library / "engine/programs/DEMO01/events.jsonl").read_text(encoding="utf-8")
    assert ob.guarded_delete(l_env.root / "snapshots" / daily, ob.zones(l_env.cfg)["snapshots"], l_env.cfg)
    assert ob.SNAPSHOT_FILE_RE.fullmatch("L.tar.gz") and ob.STAGE_FILE_RE.fullmatch("L-12-0123abcd.sqlite3")
    assert not ob.SNAPSHOT_FILE_RE.fullmatch("M.tar.gz") and not ob.SNAPSHOT_FILE_RE.fullmatch("K.tar.gz")


def test_a_root_key_the_library_settings_cannot_resolve_fails_group_l_alone_loudly(l_env, tmp_path):
    """A root_key that names no absolute folder of the Library's settings fails L alone, with the key named, in the
    run's receipt, its line and status; every other group is still copied. A root_key beside a root, or not a name,
    is refused when the config loads."""
    for key in ("no_such_setting", "view_window_days"):                  # missing; a setting that is no folder
        with pytest.raises(ob.GuardError, match=f"root_key '{key}'"):
            ob.group_root(l_env.cfg, {"root_key": key})
    l_env.cfg["groups"]["L"]["root_key"] = "no_such_setting"
    entry = run(l_env, "daily", 0)
    got = receipt(l_env, entry["snapshot"])["groups"]
    assert got["L"]["status"] == "failed" and "root_key 'no_such_setting'" in got["L"]["error"]
    assert all(got[g]["status"] == "ok" for g in got if g != "L")
    assert any(w.startswith("L: GuardError: root_key 'no_such_setting'") for w in entry["warnings"])
    report = ob.status_report(l_env.cfg, now=T0 + timedelta(minutes=5))
    assert "group L has no good copy" in report["problems"] and report["state"] == "red"
    for bad in ({"root_key": "library_dir", "root": "/mnt/e/x"}, {"root_key": ""}, {"root_key": 7}):
        cfg = {k: v for k, v in l_env.cfg.items() if k != "_path"}
        cfg["groups"] = dict(cfg["groups"], L=dict(REAL_CONFIG["groups"]["L"], **bad))
        path = tmp_path / "backup-bad.json"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        with pytest.raises(ob.GuardError, match="group L: root_key"):
            ob.load_config(path)


# ---------------------------------------------------------------- leg 3: E and F every 6 hours

def test_a_6h_run_copies_e_and_f_each_into_its_own_folder(env):
    entry = run(env, "6h", 5)
    assert entry["snapshots"] == ["20261124T1020Z-6h-usage", "20261124T1020Z-6h-host"]
    usage, host = (receipt(env, name) for name in entry["snapshots"])
    assert set(usage["groups"]) == {"E"} and set(host["groups"]) == {"F"}
    assert host["groups"]["F"]["quick_check"] == "ok" and host["groups"]["F"]["mode"] == "packed"
    assert host["groups"]["F"]["raw_sha256"] is None, "only D needs the raw checksum"
    files = sorted(p.name for p in (env.root / "snapshots" / entry["snapshots"][1]).iterdir())
    assert files == ["F.sqlite3.gz", "receipt.json"]
    side = env.tmp / "restore-f"
    done = ob.restore_group(env.cfg, "F", entry["snapshots"][1], str(side))
    assert done["quick_check"] == "ok"
    with sqlite3.connect(done["path"]) as copy:
        assert copy.execute("SELECT count(*) FROM t").fetchone()[0] == 120
    assert not any((env.root / "snapshots" / n / "A.tar.gz").exists() for n in entry["snapshots"])
    daily = run(env, "daily", 60)
    assert set(receipt(env, daily["snapshot"])["groups"]) == set("ABCD"), "E and F are 6-hourly only"


def test_a_15m_run_compares_each_group_with_its_own_last_copy_across_6h_folders(env):
    base = run(env, "daily", 0)["snapshot"]
    run(env, "6h", 5)
    after = receipt(env, run(env, "15m", 15)["snapshot"])
    assert after["groups"]["D"]["mode"] == "unchanged" and after["groups"]["D"]["held_in"] == base
    assert after["groups"]["C"]["mode"] == "delta" and after["groups"]["C"]["base"] == base
    write(env.home / ".claude.json", '{"half": ')
    assert run(env, "15m", 30)["warnings"]
    run(env, "6h", 35)  # a 6-hour folder in between does not reset A's "twice in a row"
    entry = run(env, "15m", 45, expect=ob.EXIT_FAILED)
    assert any("A:.claude.json" in f for f in entry["failures"])
    write(env.home / ".claude.json", '{"fixed": true}')
    run(env, "15m", 60)
    run(env, "6h", 65)
    aside = env.tmp / "aside"
    aside.mkdir()
    for i in range(18):
        os.rename(env.home / f".claude/projects/p{i % 3}/s{i}.jsonl", aside / f"s{i}.jsonl")
    entry = run(env, "15m", 75, expect=ob.EXIT_ALARM)  # the shrink guard still sees C's previous copy
    assert any(a["group"] == "C" for a in entry["alarms"])


def six_hourly(days, labels=("usage", "host"), start=datetime(2026, 10, 1, 0, 20, tzinfo=timezone.utc)):
    out, moment = [], start
    groups = {"usage": "E", "host": "F"}
    while moment < start + timedelta(days=days):
        for label in labels:
            out.append({"name": f"{moment:%Y%m%dT%H%MZ}-6h-{label}", "at": moment, "tier": "6h", "label": label,
                        "receipt": {"groups": {groups[label]: {"status": "ok"}}, "depends_on": []}, "path": None})
        moment += timedelta(hours=6)
    return out


def test_6h_retention_is_per_group_e_4_and_7_f_4_7_and_4():
    cfg = {"ladder": REAL_CONFIG["ladder"], "max_removals_per_run": 10_000, "groups": REAL_CONFIG["groups"]}
    snaps = six_hourly(40)
    plan = ob.plan_thinning(snaps, cfg, tz=timezone.utc)
    reasons = {label: [r for s in snaps if s["label"] == label for r in plan["keep"].get(s["name"], [])]
               for label in ("usage", "host")}
    count = lambda label, prefix: sum(r.startswith(prefix) for r in reasons[label])
    assert (count("usage", "E 6-hourly"), count("usage", "E daily"), count("usage", "E weekly")) == (4, 7, 0)
    assert (count("host", "F 6-hourly"), count("host", "F daily"), count("host", "F weekly")) == (4, 7, 4)
    kept = {label: sum(1 for s in snaps if s["label"] == label and s["name"] in plan["keep"]) for label in reasons}
    assert kept["usage"] == 10 and kept["host"] == 13  # today's 4 + 6 earlier days; F also 3 earlier weeks
    assert all(s["at"].hour == 0 for s in snaps if any(r.startswith(("E daily", "F daily", "F weekly"))
                                                         for r in plan["keep"].get(s["name"], [])))
    assert len(plan["remove"]) == len(snaps) - sum(kept.values())
    few = six_hourly(1)  # 4 copies each: the floor keeps them all
    assert ob.plan_thinning(few, cfg, tz=timezone.utc)["remove"] == []
    failed = six_hourly(3, labels=("host",))
    for snap in failed[-2:]:
        snap["receipt"]["groups"]["F"]["status"] = "failed"
    plan = ob.plan_thinning(failed, cfg, tz=timezone.utc)
    newest_good = [s["name"] for s in failed[:-2]][-4:]
    assert all(any(r.startswith("F 6-hourly") for r in plan["keep"][n]) for n in newest_good), \
        "a failed run's folder never pushes a good copy out of the newest four"
    stray = six_hourly(1, labels=("usage",))
    stray[0]["label"] = "elsewhere"
    assert stray[0]["name"] in ob.plan_thinning(stray, cfg, tz=timezone.utc)["keep"]


def test_a_15m_run_inside_a_6h_run_is_an_expected_skip_and_status_stays_green(env):
    run(env, "daily", 0)
    run(env, "6h", 5)
    run(env, "15m", 15)
    lock_file = env.state / "run.lock"
    now = ob.utc_now()
    with ob.run_lock(env.cfg, 0, "6h") as lock:
        assert lock["busy"] is False
        started = (now - timedelta(minutes=50)).strftime("%Y-%m-%dT%H:%M:%SZ")
        fd = os.open(lock_file, os.O_RDWR)
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({"pid": 1, "tier": "6h", "started_at": started}).encode(), 0)
        os.close(fd)
        code, entry = ob.run_snapshot(env.cfg, "15m", now=now)
        assert code == 0 and entry["outcome"] == "skipped" and entry["expected"] and "expected" in entry["reason"]
        stuck = (now - timedelta(minutes=130)).strftime("%Y-%m-%dT%H:%M:%SZ")
        fd = os.open(lock_file, os.O_RDWR)
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({"pid": 1, "tier": "6h", "started_at": stuck}).encode(), 0)
        os.close(fd)
        code, entry = ob.run_snapshot(env.cfg, "15m", now=now)
        assert code == ob.EXIT_FAILED and "limit 120" in entry["error"]
    receipts = env.root / "receipts"
    ob.write_json_atomic(receipts / "last-run.json", {"outcome": "skipped"})
    finished = json.loads((receipts / "last-success.json").read_text())["finished_at"]
    done = datetime.strptime(finished, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    ob.write_json_atomic(receipts / "current-run.json",
                         {"state": "running", "tier": "6h", "started_at": (done + timedelta(minutes=5))
                          .strftime("%Y-%m-%dT%H:%M:%SZ")})
    busy = ob.status_report(env.cfg, now=done + timedelta(minutes=60))  # 60 min since the last good run
    assert busy["state"] == "ok", busy["problems"]
    assert busy["in_progress"]["tier"] == "6h" and "in progress" in ob.render_status(busy)
    late = ob.status_report(env.cfg, now=done + timedelta(minutes=130))
    assert late["state"] == "red" and any("has not finished" in p for p in late["problems"])
    ob.write_json_atomic(receipts / "current-run.json", {"state": "finished", "tier": "6h"})
    idle = ob.status_report(env.cfg, now=done + timedelta(minutes=60))
    assert idle["state"] == "red" and any("no good run" in p for p in idle["problems"])


def test_a_run_writes_the_current_run_mark_and_clears_it(env):
    run(env, "6h", 5)
    current = json.loads((env.root / "receipts/current-run.json").read_text())
    assert current["state"] == "finished" and current["tier"] == "6h"


def test_staging_refuses_a_copy_the_linux_disk_cannot_hold(env):
    cfg = dict(env.cfg, stage_reserve_bytes=10 ** 18)
    code, entry = ob.run_snapshot(cfg, "6h", now=T0)
    assert code == ob.EXIT_FAILED and len(entry["failures"]) == 2, "no room is a failure at once"
    assert all("GB free" in f for f in entry["failures"])
    assert [p.name for p in (env.state / "stage").iterdir()] == [ob.MARKER], "nothing was staged"
    report = ob.status_report(cfg)
    assert report["state"] == "red" and any("group F has no good copy" in p for p in report["problems"])


def test_a_big_file_is_compressed_in_parallel_into_one_readable_gzip(tmp_path):
    source = tmp_path / "big.bin"
    source.write_bytes(b"".join(os.urandom(256) + b"text " * 400 for _ in range(2500)))  # ~5.6 MB
    cfg = {"gzip_workers": 3, "parallel_gzip_min_bytes": 1 << 20, "gzip_chunk_bytes": 1 << 20}
    out = ob.gzip_file(source, tmp_path / "big.bin.gz", 1, cfg)
    raw = (tmp_path / "big.bin.gz").read_bytes()
    assert raw.count(b"\x1f\x8b\x08") >= 6, "one gzip member per piece"
    assert gzip.decompress(raw) == source.read_bytes()
    assert out["sha256"] == hashlib.sha256(raw).hexdigest() and out["bytes"] == len(raw)
    with pytest.raises(FileExistsError):
        ob.gzip_file(source, tmp_path / "big.bin.gz", 1, cfg)  # never overwrites


# ---------------------------------------------------------------- leg 4: G, H, I, J and the Library

SECRETS = {
    "claude": "sk-ant-oat01-planted-access-0001",
    "service": "svcpassword-planted-0002-xyz",
    "opencode_json": "ocjsonbearer-planted-0003-abc",
    "mcp": "mcpbearer-planted-0004-defg",
    "credential": "sk-or-v1-planted-credential-0005",
    "broker": "brokertoken-planted-0006-ghij",
    "tunnel": "tunnelsecret-planted-0007-klmn",
    "account": "account-access-planted-0008-op",
}
PEM_LINES = ["b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAAB", "AAAAMwAAAAtzc2gtZWQyNTUxOQAAACBplanted0009",
             "QyNTUxOQAAACBplantedprivatekeylastline0010"]


def git(cwd, *args):
    import subprocess
    return subprocess.run(["/usr/bin/git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args], cwd=cwd,
                          check=True, capture_output=True).stdout


@pytest.fixture
def lenv(env, tmp_path, monkeypatch):
    """env plus groups G-J on fake Windows, /etc and repository folders, a fake Library with neighbours, and a
    secret planted in every source."""
    s = SECRETS
    home = env.home
    write(home / ".claude/.credentials.json", json.dumps({"claudeAiOauth": {"accessToken": s["claude"],
                                                                             "refreshToken": "refresh-planted-0099"}}))
    write(home / ".config/opencode/service.json", json.dumps({"port": 4096, "password": s["service"]}))
    write(home / ".config/opencode/opencode.json", json.dumps({"mcp": {"workflowy": {"headers": {
        "Authorization": "Bearer " + s["opencode_json"]}}}}))
    write(home / ".ssh/id_test", "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "\n".join(PEM_LINES) +
          "\n-----END OPENSSH PRIVATE KEY-----\n")
    write(home / ".claude/projects/p0/leak.jsonl", json.dumps({"tool_output": f"{s['claude']} {s['service']} "
                                                                              f"{s['credential']} {s['broker']}"}) + "\n")
    write(home / ".local/state/opencode-companion/claude-headless/1111/g000001/mcp.json",
          json.dumps({"mcpServers": {"workflowy": {"headers": {"Authorization": "Bearer " + s["mcp"]}}}}))
    db = env.dbs[0]
    db.executescript("""
        CREATE TABLE credential (id TEXT, integration_id TEXT, value TEXT);
        CREATE TABLE account (id TEXT, access_token TEXT, refresh_token TEXT);
        CREATE TABLE control_account (email TEXT, access_token TEXT, refresh_token TEXT);
        CREATE TABLE account_state (id INTEGER, active_account_id TEXT);
        CREATE TABLE kv (key TEXT, value TEXT);""")
    db.execute("INSERT INTO credential VALUES ('c1', 'openrouter', ?)", (json.dumps({"type": "api", "key": s["credential"]}),))
    db.execute("INSERT INTO account VALUES ('a1', ?, 'refresh-acct-planted-0011')", (s["account"],))
    db.execute("INSERT INTO account_state VALUES (1, 'a1')")
    db.execute("INSERT INTO kv VALUES ('printed', ?)", (f"an agent printed {s['credential']} here",))
    db.execute("INSERT INTO t(body) VALUES (?)", (f"and {s['service']} in a message",))
    db.commit()
    host = env.dbs[4]  # a launch snapshot that copied the daemon's bearer token, long enough to overflow a page
    host.execute("INSERT INTO t(body) VALUES (?)", ("x" * 4070 + f'"Authorization": "Bearer {s["broker"]}"' + "y" * 9000,))
    host.commit()
    daemon = tmp_path / "winlocal" / "workflowy-mcp"
    write(daemon / "archive_folder.json", '{"archive_folder": "E:\\\\x"}')
    write(daemon / "broker_token", s["broker"] + "\n")
    write(daemon / "nexus_backups/20261104-174109- TEST export one-0b024e.json",
          json.dumps({"nodes": [{"nm": "subtree", "no": "a key " + s["credential"]}]}))
    write(daemon / "nexus_backups/20261110-042156- TEST export two-54e36d.json", json.dumps({"nodes": [{"nm": "two"}]}))
    snapshot = write(daemon / "nodes_export_cache/20261124-020924-1_pid1_nodes_export_snapshot.json",
                     json.dumps({"nodes": [{"id": i, "nm": f"node {i}", "no": "x" * 50} for i in range(200)] +
                                [{"id": "k", "nm": "keys", "no": "pasted " + s["service"]}]}))
    write(daemon / "cartographer_jobs/.coherence/b2c63e70/manifest.json",
          json.dumps({"base_snapshot_path": str(snapshot), "updated_at": "2026-11-24T07:09:24Z"}))
    write(daemon / "cartographer_jobs/.invocations/job-1.json", "{}")
    etc = tmp_path / "etc"
    write(etc / "cloudflared/config.yml", "tunnel: 7a4c91e2\ncredentials-file: /etc/cloudflared/7a4c91e2.json\n")
    write(etc / "cloudflared/7a4c91e2.json", json.dumps({"AccountTag": "acct", "TunnelSecret": s["tunnel"]}))
    rootonly = write(etc / "sudoers.d/90-test", "daniel347x ALL=(ALL) NOPASSWD: ALL\n")
    rootonly.chmod(0)
    write(etc / "wsl.conf", "[boot]\nsystemd=true\n")
    sudo_calls = []
    monkeypatch.setattr(ob, "_sudo_read", lambda path: sudo_calls.append(str(path)) or
                        b"daniel347x ALL=(ALL) NOPASSWD: ALL\n")
    repo_local = write(tmp_path / "__repos/opencode-companion/scripts/.oc_config.json", '{"manager": 323}')
    checkout = home / "ssh-mcp"
    write(checkout / "a.txt", "one\n")
    git(checkout, "init", "-q")
    git(checkout, "add", "a.txt")
    git(checkout, "commit", "-q", "-m", "one")
    write(checkout / "a.txt", f"one\nchanged with {s['tunnel']}\n")
    write(checkout / "untracked.txt", "new file\n")
    version = home / ".local/share/claude/versions/2.1.330"
    version.parent.mkdir(parents=True)
    version.write_bytes(os.urandom(50_000))
    known_good = home / ".local/state/opencode-companion/claude-code-known-good/2.1.330"
    known_good.parent.mkdir(parents=True)
    os.link(version, known_good)
    library = tmp_path / "ManagerLibrary"
    for neighbour in ("history", "usage-db", "workflowy", "app-marks"):
        write(library / neighbour / "keep.json", f'{{"{neighbour}": true}}')
    groups = json.loads(json.dumps(REAL_CONFIG["groups"]))
    cfg = {k: v for k, v in env.cfg.items() if k != "_path"}
    cfg["groups"] = dict(cfg["groups"])
    cfg["groups"]["G"] = dict(groups["G"], root=str(daemon))
    cfg["groups"]["H"] = dict(groups["H"], root=str(daemon))
    cfg["groups"]["I"] = dict(groups["I"], commands={"echo-version": ["/bin/echo", "v1.2.3"]}, path=["/usr/bin", "/bin"],
                               etc=[str(etc / "cloudflared/config.yml"), str(etc / "cloudflared/7a4c91e2.json"),
                                    str(rootonly), str(etc / "wsl.conf")], repo_local=[str(repo_local)],
                               windows_startup_links=[], checkouts=["ssh-mcp", "oc-worktrees/*"],
                               library={"omit": ["*etc/cloudflared/*.json"]})
    cfg["groups"]["J"] = groups["J"]
    cfg.update(library_root=str(library / "system-backup"), scan_workers=2)
    path = tmp_path / "backup-lenv.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    cfg = ob.load_config(path)
    ob.init(cfg)
    fields = dict(vars(env))
    fields.update(cfg=cfg, daemon=daemon, etc=etc, library=library, lib=library / "system-backup", snapshot=snapshot,
                  sudo_calls=sudo_calls, checkout=checkout)
    yield SimpleNamespace(**fields)
    rootonly.chmod(0o600)
    (daemon / "cartographer_jobs").chmod(0o755)


def library_run(env, minutes, expect=0, **kwargs):
    code, entry = ob.run_library(env.cfg, now=T0 + timedelta(minutes=minutes), **kwargs)
    assert code == expect, entry
    return entry


@pytest.fixture
def menv(lenv):
    """The Library fixture plus M's real daily-only configuration and a live WAL index."""
    lenv.cfg["groups"]["M"] = json.loads(json.dumps(REAL_CONFIG["groups"]["M"]))
    db = make_db(lenv.home / lenv.cfg["groups"]["M"]["source"], rows=200)
    lenv.dbs.append(db)
    return lenv


def test_memory_index_is_daily_only_wal_complete_and_restores(menv):
    prepare(menv)
    run(menv, "15m", 7)
    snaps = ob.list_snapshots(menv.root)
    holders = [s for s in snaps if "M" in s["receipt"]["groups"]]
    assert [s["name"] for s in holders] == ["20261124T1015Z-daily-memory"]
    item = holders[0]["receipt"]["groups"]["M"]
    assert item["quick_check"] == "ok" and item["bytes"] > 0
    assert item["packed"][0]["file"] == "M.sqlite3.gz"
    side = menv.tmp / "restore-memory"
    restored = ob.restore_group(menv.cfg, "M", holders[0]["name"], str(side))
    assert restored["quick_check"] == "ok"
    with sqlite3.connect(restored["path"]) as db:
        assert db.execute("SELECT count(*) FROM t").fetchone()[0] == 200
    assert not Path(restored["path"] + "-wal").exists()
    assert sorted(p.name for p in (menv.state / "stage").iterdir()) == [ob.MARKER]


def test_memory_library_dry_run_builds_checks_and_moves_nothing(menv):
    prepare(menv)
    entry = library_run(menv, 10, dry_run=True)
    memory = entry["items"]["20261124T1025Z-daily-memory"]["M"]
    assert memory["status"] == "ok" and memory["clean"] and memory["bytes"] > 0
    assert entry["moved"] == []
    assert not list((menv.lib / "memory").glob("*"))
    assert not list((menv.root / ob.LIBRARY_STAGE).iterdir())
    assert sorted(p.name for p in (menv.state / "stage").iterdir()) == [ob.MARKER]


def test_memory_library_keeps_three_good_copies_and_one_local_through_guard(menv, monkeypatch):
    prepare(menv)
    deletes, real_delete = [], ob.guarded_delete

    def tracked(path, zone, cfg):
        deletes.append((Path(path).name, zone.name))
        return real_delete(path, zone, cfg)

    monkeypatch.setattr(ob, "guarded_delete", tracked)
    for day in range(5):
        if day:
            run(menv, "daily", day * 1440)
        library_run(menv, day * 1440 + 10)
    memory = ob._library_sets(menv.lib / "memory", ob.LIBRARY_MEMORY_RE)
    assert [s["name"] for s in memory] == [f"202611{d}T1025Z-daily-memory" for d in (26, 27, 28)]
    local = [s for s in ob.list_snapshots(menv.root) if s["label"] == "memory"]
    assert [s["name"] for s in local] == ["20261128T1015Z-daily-memory"]
    assert ("20261124T1025Z-daily-memory", "library-memory") in deletes
    assert ("20261124T1015Z-daily-memory", "snapshots") in deletes
    assert len(list((menv.lib / "daily").iterdir())) == 5, "the other daily sets keep their existing rotation"
    assert all("M" not in s["receipt"]["items"] for s in ob._library_sets(menv.lib / "daily", ob.LIBRARY_DAILY_RE))
    report = ob.library_status(menv.cfg, T0)
    assert report["memory"]["count"] == 3 and report["memory"]["newest"] == memory[-1]["name"]
    assert report["bytes"] >= sum(p.stat().st_size for s in memory for p in s["path"].iterdir())
    checked = verify(menv)
    assert checked["checks"]["M"]["quick_check"] == "ok"
    assert checked["checks"]["Library daily memory"]["quick_check"] == "ok"
    (memory[-1]["path"] / "M.sqlite3.gz").write_bytes(b"broken gzip")
    checked = verify(menv, 31, expect=ob.EXIT_FAILED)
    assert checked["checks"]["Library daily memory"]["status"] == "failed"


def test_memory_retention_preserves_good_copies_after_failures_and_unreadable_receipts():
    memory = [{"name": f"202611{d:02d}T1025Z-daily-memory", "at": T0 + timedelta(days=d), "label": "memory",
               "receipt": {"items": {"M": {"status": "ok" if d < 6 else "failed"}}}} for d in range(1, 8)]
    memory.append(dict(memory[-1], name="20261201T1025Z-daily-memory", receipt=None))
    cfg = {"groups": REAL_CONFIG["groups"], "max_removals_per_run": 100}
    plan = ob.plan_library_thinning([], [], cfg, memory=memory)
    assert set(plan["keep"]) == {memory[i]["name"] for i in (2, 3, 4, 7)}
    assert all(i["zone"] == "library-memory" for i in plan["remove"])


def test_memory_shrink_alarm_preserves_local_and_library_copies_until_ack(menv):
    prepare(menv)
    library_run(menv, 10)
    menv.cfg["shrink"]["db_min_bytes"] = 1
    # Start with a large database, then simulate a pruned or rebuilt index.
    db = menv.dbs[-1]
    db.execute("INSERT INTO t(body) VALUES (?)", ("x" * 2_000_000,))
    db.commit()
    run(menv, "daily", 1440)
    library_run(menv, 1450)
    db.execute("DELETE FROM t")
    db.commit()
    db.execute("VACUUM")
    entry = run(menv, "daily", 2880, expect=ob.EXIT_ALARM)
    assert any(a["group"] == "M" and a["kind"] == "shrink" for a in entry["alarms"])
    entry = library_run(menv, 2890)
    assert entry["thinning"]["skipped"] == "an alarm is latched"
    assert len([s for s in ob.list_snapshots(menv.root) if s["label"] == "memory"]) == 2
    assert ob.ack_alarm(menv.cfg) == 0


def test_memory_status_and_verify_notice_a_missing_library_copy(menv):
    prepare(menv)
    report = ob.library_status(menv.cfg, T0)
    assert report["memory"]["newest"] is None
    assert any("no daily memory index" in p for p in report["problems"])
    library_run(menv, 10)
    report = ob.library_status(menv.cfg, T0)
    assert report["memory"]["count"] == 1
    assert not any("memory index" in p for p in report["problems"])
    assert not ob.library_due(menv.cfg, T0 + timedelta(minutes=20))
    assert any("memory index" in p for p in ob.library_status(menv.cfg, T0 + timedelta(hours=27))["problems"])
    folder = next((menv.lib / "memory").iterdir())
    ob.guarded_delete(folder, ob.zones(menv.cfg, library=True)["library-memory"], menv.cfg)
    assert ob.library_due(menv.cfg, T0 + timedelta(minutes=20)), "catch up M even if today's daily set already landed"
    entry = verify(menv, expect=ob.EXIT_FAILED)
    assert entry["checks"]["Library daily memory"]["status"] == "failed"


@pytest.fixture
def renv(lenv):
    """A live Library source with memory records and a complete ordinary Git store, independent of local K."""
    repo = lenv.tmp / "repositories/nexus-data"
    write(repo / ".gitignore", "*.local\nignored/\n")
    write(repo / "memory/claims/the-desk.md", "a claim\n")
    write(repo / "memory/rulings/ruling.md", "a ruling\n")
    write(repo / "memory/horizon.md", "the horizon\n")
    write(repo / "memory/desk-modes.yaml", "mode: normal\n")
    write(repo / "programs/records.json", '{"records": []}\n')
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Repository data")
    lenv.cfg["library_repository"] = {"source": str(repo), "newest": 3, "level": 6}
    return SimpleNamespace(**vars(lenv), repository=repo)


def repository_receipt(env, entry):
    name = next(name for name in entry["items"] if name.endswith("-daily-nexus"))
    return env.lib / "nexus-data" / name, entry["items"][name]["K"]


def test_library_repository_restores_all_refs_index_and_working_data_without_source_writes(renv):
    repo = renv.repository
    git(repo, "branch", "unpublished")
    git(repo, "tag", "retained-tag")
    git(repo, "update-ref", "refs/decisions/retained", "HEAD")
    write(repo / "memory/claims/the-desk.md", "a stashed claim\n")
    git(repo, "stash", "push", "-qm", "Keep the old claim")
    write(repo / "memory/claims/the-desk.md", "a staged claim\n")
    git(repo, "add", "memory/claims/the-desk.md")
    write(repo / "memory/claims/the-desk.md", "the current working claim\n")
    git(repo, "rm", "--cached", "memory/rulings/ruling.md")  # staged deletion with the working file still present
    write(repo / "object-to-keep", "an unreachable object is still repository data\n")
    unreachable = git(repo, "hash-object", "-w", "object-to-keep").strip().decode()
    (repo / "object-to-keep").unlink()
    (repo / "programs/records.json").unlink()
    write(repo / "memory/rulings/new.md", "an uncommitted ruling\n")
    write(repo / "ignored/important.local", "ignored data is still repository data\n")
    write(repo / "node_modules/record.local", "no ordinary K exclusion applies to this Library item\n")
    (repo / "binary.local").write_bytes(b"\0\1\xff")
    (repo / "memory/rulings/alias").symlink_to("new.md")
    refs = git(repo, "show-ref")
    before = tree_fingerprint(repo)
    prepare(renv)
    folder, item = repository_receipt(renv, library_run(renv, 10))
    assert item["status"] == "ok" and item["fsck"] == "ok"
    assert item["credentials"] == "Git recovery bytes preserved intact"
    assert not item["repositories"][str(repo)]["capture"]["source_changed"]
    dest = renv.tmp / "restored-repository"
    dest.mkdir()
    restored = ob.restore_git_group(folder, item, dest, str(repo))
    assert str(repo) in restored
    admin = f"--git-dir={dest / 'git'}"
    assert git(dest, admin, "show-ref") == refs
    assert git(dest, admin, "stash", "list") == git(repo, "stash", "list")
    assert git(dest, admin, "cat-file", "blob", ":memory/claims/the-desk.md") == b"a staged claim\n"
    assert git(dest, admin, "cat-file", "blob", unreachable) == b"an unreachable object is still repository data\n"
    assert list((dest / "git/objects/pack").glob("*.pack")), "only the private copy is repacked"
    manifest = json.loads((dest / "index.json").read_text())
    record = manifest["worktrees"][0]
    checkout = dest / "checkout"
    checkout.mkdir()
    git(dest, admin, f"--work-tree={checkout}", "checkout-index", "--all")
    import shutil
    shutil.copytree(dest / record["overlay"], checkout, dirs_exist_ok=True, symlinks=True)
    for relative in record["removed"]:
        (checkout / relative).unlink(missing_ok=True)
    assert (checkout / "memory/claims/the-desk.md").read_text() == "the current working claim\n"
    assert (checkout / "memory/rulings/new.md").read_text() == "an uncommitted ruling\n"
    assert (checkout / "memory/rulings/ruling.md").read_text() == "a ruling\n"
    assert (checkout / "memory/rulings/alias").readlink() == Path("new.md")
    assert (checkout / "memory/horizon.md").read_text() == "the horizon\n"
    assert (checkout / "memory/desk-modes.yaml").read_text() == "mode: normal\n"
    assert (checkout / "ignored/important.local").read_text() == "ignored data is still repository data\n"
    assert (checkout / "node_modules/record.local").exists()
    assert (checkout / "binary.local").read_bytes() == b"\0\1\xff"
    assert not (checkout / "programs/records.json").exists()
    assert tree_fingerprint(repo) == before, "no source repack, cleanup, index refresh or working-file mutation"
    checked = verify(renv)
    assert checked["checks"]["Library daily repository"]["fsck"] == "ok"


def test_library_repository_dry_run_uses_the_same_capture_and_leaves_no_copy(renv):
    prepare(renv)
    entry = library_run(renv, 10, dry_run=True)
    _, item = repository_receipt(renv, entry)
    assert item["status"] == "ok" and item["fsck"] == "ok" and item["packed"]
    assert entry["moved"] == [] and not list((renv.lib / "nexus-data").glob("*"))
    assert not list((renv.root / ob.LIBRARY_STAGE).iterdir())
    assert staged_left(renv) == []


def test_library_repository_retention_keeps_three_good_copies_and_uses_guard(renv, monkeypatch):
    prepare(renv)
    deleted, real_delete = [], ob.guarded_delete
    def tracked(path, zone, cfg):
        deleted.append((Path(path).name, zone.name))
        return real_delete(path, zone, cfg)
    monkeypatch.setattr(ob, "guarded_delete", tracked)
    for day in range(5):
        library_run(renv, day * 1440 + 10)
    sets = ob._library_sets(renv.lib / "nexus-data", ob.LIBRARY_REPOSITORY_RE)
    assert [s["name"] for s in sets] == [f"202611{d}T1025Z-daily-nexus" for d in (26, 27, 28)]
    assert ("20261124T1025Z-daily-nexus", "library-repository") in deleted
    assert len(list((renv.lib / "daily").iterdir())) == 5
    unreadable = dict(sets[0], name="20261101T1025Z-daily-nexus", receipt=None)
    failed = dict(sets[0], name="20261130T1025Z-daily-nexus", receipt={"items": {"K": {"status": "failed"}}})
    plan = ob.plan_library_thinning([], [], renv.cfg, repository=[unreadable, *sets, failed])
    assert unreadable["name"] in plan["keep"]
    assert {s["name"] for s in sets} <= set(plan["keep"])
    assert plan["remove"] == [{"name": failed["name"], "zone": "library-repository"}]


def test_library_repository_reports_concurrent_source_changes_and_keeps_a_coherent_copy(renv, monkeypatch):
    repo = renv.repository
    prepare(renv)
    old_head = git(repo, "rev-parse", "HEAD")
    capture = ob._git_checkout_members
    def advance_source(*args):
        write(repo / "memory/claims/the-desk.md", "a concurrent new claim\n")
        git(repo, "add", "memory/claims/the-desk.md")
        git(repo, "commit", "-qm", "Concurrent source commit")
        return capture(*args)
    monkeypatch.setattr(ob, "_git_checkout_members", advance_source)
    folder, item = repository_receipt(renv, library_run(renv, 10))
    assert item["repositories"][str(repo)]["capture"]["source_changed"]
    assert "source changed during capture" in item["note"].lower()
    dest = renv.tmp / "concurrent-recovery"
    dest.mkdir()
    ob.restore_git_group(folder, item, dest, str(repo))
    assert git(dest, f"--git-dir={dest / 'git'}", "rev-parse", "HEAD") == old_head
    assert (dest / "changes/0/memory/claims/the-desk.md").read_text() == "a concurrent new claim\n"
    assert item["fsck"] == "ok"


def test_library_repository_missing_source_does_not_publish_or_rotate_old_copies(renv):
    prepare(renv)
    folder, _ = repository_receipt(renv, library_run(renv, 10))
    renv.repository.rename(renv.tmp / "repository-aside")
    entry = library_run(renv, 1450, expect=ob.EXIT_FAILED)
    assert any("repository" in failure for failure in entry["failures"])
    assert entry["thinning"]["skipped"] == "this run was not clean"
    assert folder.is_dir() and len(list((renv.lib / "nexus-data").iterdir())) == 1


def test_library_repository_status_catch_up_and_verify_detect_missing_or_corrupt_copy(renv):
    prepare(renv)
    settings = renv.cfg.pop("library_repository")
    library_run(renv, 10)
    renv.cfg["library_repository"] = settings
    assert ob.library_due(renv.cfg, T0 + timedelta(minutes=20)), "new repository coverage catches up today"
    assert any("nexus-data" in p for p in ob.library_status(renv.cfg, T0)["problems"])
    folder, item = repository_receipt(renv, library_run(renv, 20))
    assert not ob.library_due(renv.cfg, T0 + timedelta(minutes=30))
    assert ob.library_status(renv.cfg, T0)["repository"]["newest"] == folder.name
    assert any("nexus-data" in p for p in ob.library_status(renv.cfg, T0 + timedelta(hours=27))["problems"])
    assert verify(renv)["checks"]["Library daily repository"]["fsck"] == "ok"
    (folder / item["packed"][0]["file"]).write_bytes(b"broken recovery archive")
    checked = verify(renv, 31, expect=ob.EXIT_FAILED)
    assert checked["checks"]["Library daily repository"]["status"] == "failed"


def every_library_byte(lib):
    """Each Library file's bytes, decompressed when gzipped (a tar.gz decompresses to its members' bytes)."""
    for path in sorted(lib.rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            yield path, gzip.decompress(data) if path.name.endswith(".gz") else data


def tree_fingerprint(*roots):
    out = {}
    for root in roots:
        for path in sorted(Path(root).rglob("*")):
            if path.is_file() and not path.name.endswith("-shm") and os.access(path, os.R_OK):
                out[str(path)] = (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
    return out


def prepare(env):
    run(env, "daily", 0)
    run(env, "1h", 3)
    run(env, "6h", 5)


def test_the_library_set_carries_no_credential_and_lands_whole_under_new_names(lenv):
    neighbours = tree_fingerprint(*(lenv.library / n for n in ("history", "usage-db", "workflowy", "app-marks")))
    prepare(lenv)
    entry = library_run(lenv, 10)
    assert entry["outcome"] == "ok" and entry["secrets"]["known"] >= len(SECRETS)
    names = sorted(p.relative_to(lenv.lib).as_posix() for p in lenv.lib.rglob("*") if p.is_dir())
    assert names == ["daily", "daily/20261124T1025Z-library", "exports", "exports/20261124T1025Z-exports", "weekly",
                     "weekly/20261124T1025Z-weekly-host", "weekly/20261124T1025Z-weekly-transcripts"]
    daily = lenv.lib / "daily/20261124T1025Z-library"
    assert sorted(p.name for p in daily.iterdir()) == ["A.tar.gz", "B.sqlite3.gz", "C-manifest.json.gz", "C.tar.gz",
                                                       "G.json.gz", "H.tar.gz", "I.tar.gz", "receipt.json"]
    for path, data in every_library_byte(lenv.lib):  # the exact-value search over every Library byte
        for label, value in SECRETS.items():
            assert value.encode() not in data, f"{label} reached {path}"
        for line in PEM_LINES:
            assert line.encode() not in data, f"the private key reached {path}"
    a = tar_names(daily / "A.tar.gz")
    assert ".claude/.credentials.json" not in a and ".config/opencode/service.json" not in a and ".ssh/id_test" not in a
    assert ".config/opencode/opencode.json" in a and ".claude.json" in a  # kept, its bearer header masked
    assert tar_names(daily / "H.tar.gz") == ["archive_folder.json"]  # no broker_token; exports go on their own
    i = tar_names(daily / "I.tar.gz")
    assert not any(n.endswith("cloudflared/7a4c91e2.json") for n in i) and any(n.endswith("cloudflared/config.yml") for n in i)
    assert any(n.endswith("sudoers.d/90-test") for n in i) and lenv.sudo_calls, "a root-only file is read through sudo"
    weekly_c = lenv.lib / "weekly/20261124T1025Z-weekly-transcripts"
    c_members = [n for f in sorted(weekly_c.glob("C-*.tar.gz")) for n in tar_names(f)]
    assert any(n.endswith("g000001/mcp.json") for n in c_members), "mcp.json goes in, its token masked"
    receipt_items = json.loads((daily / "receipt.json").read_text())["items"]
    assert receipt_items["B"]["emptied"] == {"credential": 1, "account": 1, "control_account": 0, "account_state": 1}
    assert all(i["status"] == "ok" for i in receipt_items.values())
    side = lenv.tmp / "b-from-library.sqlite3"
    side.write_bytes(gzip.decompress((daily / "B.sqlite3.gz").read_bytes()))
    with sqlite3.connect(side) as copy:
        assert copy.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert [copy.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in
                ("credential", "account", "control_account", "account_state")] == [0, 0, 0, 0]
        assert copy.execute("SELECT count(*) FROM t").fetchone()[0] == 51, "only secrets were masked, no row lost"
    host = lenv.lib / "weekly/20261124T1025Z-weekly-host"
    f = json.loads((host / "receipt.json").read_text())["items"]["F"]
    assert f["scrubbed"] and f["clean"] and f["found"] == 0 and sum(f["found_before_scrub"]["sql"]["t"].values()) == 1
    side_f = lenv.tmp / "f-from-library.sqlite3"
    side_f.write_bytes(gzip.decompress((host / "F.sqlite3.gz").read_bytes()))
    with sqlite3.connect(side_f) as copy:
        assert copy.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert copy.execute("SELECT count(*) FROM t").fetchone()[0] == 121, "the scrub masked, it removed nothing"
    exports = json.loads((lenv.lib / "exports/20261124T1025Z-exports/receipt.json").read_text())["items"]["H"]
    assert exports["new"] == 2
    assert tree_fingerprint(*(lenv.library / n for n in ("history", "usage-db", "workflowy", "app-marks"))) == neighbours
    assert [p.name for p in (lenv.root / ob.LIBRARY_STAGE).iterdir()] == [], "nothing is left in staging"
    assert [p.name for p in (lenv.state / "stage").iterdir()] == [ob.MARKER]
    later = library_run(lenv, 24 * 60 + 10)  # the next day: the changed files only, no export twice
    nxt = lenv.lib / "daily/20261125T1025Z-library"
    assert later["outcome"] == "ok" and nxt.is_dir() and not (lenv.lib / "exports/20261125T1025Z-exports").exists()
    assert json.loads((nxt / "receipt.json").read_text())["items"]["C"]["changed"] == 0


def test_library_dry_run_builds_and_checks_but_moves_nothing(lenv):
    prepare(lenv)
    entry = library_run(lenv, 10, dry_run=True)
    assert entry["outcome"] == "ok" and entry["moved"] == [] and len(entry["sets"]) == 4
    assert [p for p in lenv.lib.rglob("*") if p.is_file() and p.name != ob.MARKER] == []
    assert [p.name for p in (lenv.root / ob.LIBRARY_STAGE).iterdir()] == []
    assert not (lenv.root / "receipts/library-last-run.json").exists()


def test_the_library_never_overwrites_and_refuses_without_its_marker(lenv):
    prepare(lenv)
    taken = write(lenv.lib / "daily/20261124T1025Z-library/receipt.json", '{"someone": "else"}')
    before = taken.read_bytes()
    entry = library_run(lenv, 10, expect=ob.EXIT_FAILED)
    assert "already exists" in entry["error"] and taken.read_bytes() == before
    assert sorted(p.name for p in taken.parent.iterdir()) == ["receipt.json"]
    (lenv.lib / ob.MARKER).rename(lenv.tmp / "library-marker-aside.json")
    snapshot_before = tree_fingerprint(lenv.lib)
    entry = library_run(lenv, 20, expect=ob.EXIT_FAILED)
    assert "missing" in entry["error"] and tree_fingerprint(lenv.lib) == snapshot_before
    report = ob.status_report(lenv.cfg)
    assert report["state"] == "red" and any(p.startswith("Library:") for p in report["problems"])


def test_the_library_refuses_syncback_s_window_at_the_start_and_before_each_move_in(lenv, monkeypatch):
    prepare(lenv)
    inside = datetime(2026, 11, 24, 8, 50).astimezone().astimezone(timezone.utc)
    code, entry = ob.run_library(lenv.cfg, now=inside)
    assert code == 0 and entry["outcome"] == "refused" and entry["expected"]
    assert not list((lenv.lib / "daily").iterdir())
    monkeypatch.setattr(ob, "_local_now", lambda: datetime(2026, 11, 24, 8, 46).astimezone())
    entry = library_run(lenv, 10)  # started at 05:25, but the move-in lands at 08:46
    assert entry["outcome"] == "refused" and entry["moved"] == [] and "window" in entry["reason"]
    assert not [p for p in lenv.lib.rglob("*") if p.is_file() and p.name != ob.MARKER]
    report = ob.status_report(lenv.cfg)
    assert any("no daily set" in p for p in report["problems"]), "a day without a Library copy still shows"
    last = json.loads((lenv.root / "receipts/library-last-run.json").read_text())
    assert last["outcome"] == "refused" and not (lenv.root / "receipts/library-last-failure.json").exists()
    monkeypatch.setattr(ob, "_local_now", lambda: datetime(2026, 11, 24, 9, 20).astimezone())
    assert ob.library_due(lenv.cfg, datetime(2026, 11, 24, 9, 20).astimezone())  # the hourly catch-up takes it
    assert not ob.library_due(lenv.cfg, datetime(2026, 11, 24, 9, 0).astimezone())
    code, entry = ob.run_snapshot(lenv.cfg, "1h", now=T0 + timedelta(minutes=250), library="catch-up")
    assert code == 0 and entry["library"]["outcome"] == "ok"
    assert not ob.library_due(lenv.cfg, datetime(2026, 11, 24, 10, 5).astimezone())


def library_sets(days, start=datetime(2026, 10, 1, 10, 25, tzinfo=timezone.utc)):
    daily = [{"name": f"{start + timedelta(days=d):%Y%m%dT%H%MZ}-library", "at": start + timedelta(days=d),
              "label": None, "receipt": {"items": {}}, "path": None} for d in range(days)]
    weekly = [{"name": f"{start + timedelta(days=d):%Y%m%dT%H%MZ}-weekly-{label}", "at": start + timedelta(days=d),
               "label": label, "receipt": {"items": {}}, "path": None}
              for d in range(0, days, 7) for label in ("host", "transcripts")]
    return daily, weekly


def test_library_rotation_keeps_14_daily_the_first_of_each_month_and_4_weekly():
    daily, weekly = library_sets(60)  # 1 Oct - 29 Nov
    plan = ob.plan_library_thinning(daily, weekly, {"library_retention": {"daily": 14, "weekly": 4},
                                                    "max_removals_per_run": 10_000}, tz=timezone.utc)
    kept = [s["name"] for s in daily + weekly if s["name"] in plan["keep"]]
    kept_daily = [n for n in kept if n.endswith("-library")]
    assert len(kept_daily) == 14 + 2  # the newest 14 days, plus the 1st of October and of November (outside them)
    assert {"20261001T1025Z-library", "20261101T1025Z-library"} <= set(kept_daily)
    assert sum(n.endswith("-weekly-host") for n in kept) == 4 and sum(n.endswith("-weekly-transcripts") for n in kept) == 4
    assert len(plan["remove"]) == len(daily) + len(weekly) - len(kept)
    few, few_weekly = library_sets(14)
    assert ob.plan_library_thinning(few, few_weekly[:2], {}, tz=timezone.utc)["remove"] == []  # the floors
    capped = ob.plan_library_thinning(daily, weekly, {}, tz=timezone.utc)
    assert len(capped["remove"]) == 4 and capped["deferred"]
    unreadable = [dict(s, receipt=None) if i == 3 else s for i, s in enumerate(daily)]
    assert daily[3]["name"] in ob.plan_library_thinning(unreadable, weekly, {}, tz=timezone.utc)["keep"]


def test_library_rotation_deletes_only_through_the_guard_and_a_refused_delete_is_retried(lenv, monkeypatch):
    prepare(lenv)
    for day in range(20):  # twenty old daily sets of the tool's own, in October
        folder = lenv.lib / "daily" / f"{datetime(2026, 10, 2, 10, 25) + timedelta(days=day):%Y%m%dT%H%MZ}-library"
        write(folder / "receipt.json", json.dumps({"finished_at": "2026-10-02T10:30:00Z"}))
        write(folder / "A.tar.gz", "x")
    foreign = write(lenv.lib / "daily/not-ours/notes.txt", "keep")
    real_unlink = os.unlink

    def busy(path, *a, **k):  # SyncBack holds the first file the rotation touches
        if str(path).endswith("20261003T1025Z-library/A.tar.gz"):
            raise PermissionError(13, "the file is open in another program")
        return real_unlink(path, *a, **k)

    monkeypatch.setattr(ob.os, "unlink", busy)
    entry = library_run(lenv, 10)
    assert entry["outcome"] == "ok" and len(entry["thinning"]["removed"]) == 3
    assert any("retried at the next run" in p for p in entry["problems"])
    monkeypatch.setattr(ob.os, "unlink", real_unlink)
    entry = library_run(lenv, 70, weekly=False)
    assert "20261003T1025Z-library" in entry["thinning"]["removed"]
    assert foreign.exists() and (lenv.lib / "daily/20261002T1025Z-library").exists(), "the first of October stays"


def test_g_copies_the_snapshot_the_manifest_names_and_a_vanished_one_is_a_warning(lenv):
    (lenv.daemon / "cartographer_jobs").chmod(0o311)  # listing it would fail: only .coherence/*/manifest.json is read
    entry = run(lenv, "1h", 0)
    assert entry["snapshots"] == ["20261124T1015Z-1h-nodes"]
    folder = lenv.root / "snapshots/20261124T1015Z-1h-nodes"
    assert gzip.decompress((folder / "G.json.gz").read_bytes()) == lenv.snapshot.read_bytes()
    assert receipt(lenv, folder.name)["groups"]["G"]["nodes"] == 201
    side = lenv.tmp / "restore-g"
    assert ob.restore_group(lenv.cfg, "G", folder.name, str(side))["parses"]
    manifest = lenv.daemon / "cartographer_jobs/.coherence/b2c63e70/manifest.json"
    manifest.write_text(json.dumps({"base_snapshot_path": str(lenv.snapshot.with_name("gone.json"))}))
    entry = run(lenv, "1h", 60)
    assert entry["warnings"] and entry["thinning"]["skipped"] and "vanished" in entry["warnings"][0]
    entry = run(lenv, "1h", 120, expect=ob.EXIT_FAILED)
    assert any("twice in a row" in f for f in entry["failures"])
    assert ob.windows_to_wsl(r"C:\Users\userx\AppData\Local\workflowy-mcp\nodes_export_cache\x.json") == \
        "/mnt/c/Users/userx/AppData/Local/workflowy-mcp/nodes_export_cache/x.json"


def test_g_keeps_24_hourly_14_daily_and_8_weekly():
    snaps, moment = [], datetime(2026, 9, 1, 0, 5, tzinfo=timezone.utc)
    while moment < datetime(2026, 11, 24, tzinfo=timezone.utc):
        snaps.append({"name": f"{moment:%Y%m%dT%H%MZ}-1h-nodes", "at": moment, "tier": "1h", "label": "nodes",
                      "receipt": {"groups": {"G": {"status": "ok"}}, "depends_on": []}, "path": None})
        moment += timedelta(hours=1)
    plan = ob.plan_thinning(snaps, {"groups": REAL_CONFIG["groups"], "max_removals_per_run": 10 ** 6}, tz=timezone.utc)
    reasons = [r for s in snaps for r in plan["keep"].get(s["name"], [])]
    assert (sum(r.startswith("G hourly") for r in reasons), sum(r.startswith("G daily") for r in reasons),
            sum(r.startswith("G weekly") for r in reasons)) == (24, 14, 8)


def test_j_is_copied_once_per_new_version_and_keeps_2(lenv):
    entry = run(lenv, "daily", 0)
    assert entry["snapshots"] == ["20261124T1015Z-daily", "20261124T1015Z-daily-claude"]
    with tarfile.open(lenv.root / "snapshots/20261124T1015Z-daily-claude/J.tar.gz", "r:gz") as tar:
        members = {m.name: m for m in tar.getmembers() if not m.isdir()}
    assert members[".local/share/claude/versions/2.1.330"].isfile()
    assert members[".local/state/opencode-companion/claude-code-known-good/2.1.330"].islnk(), "one copy, one link"
    entry = run(lenv, "daily", 24 * 60)
    assert entry["snapshots"] == ["20261125T1015Z-daily"], "unchanged: no second copy"
    j = receipt(lenv, "20261125T1015Z-daily")["groups"]["J"]
    assert j["mode"] == "unchanged" and j["copy_in"] == "20261124T1015Z-daily-claude"
    assert "20261124T1015Z-daily-claude" not in receipt(lenv, "20261125T1015Z-daily")["depends_on"]
    side = lenv.tmp / "restore-j"
    assert ob.restore_group(lenv.cfg, "J", "20261125T1015Z-daily", str(side))["files"] == 1
    assert os.path.samefile(side / ".local/share/claude/versions/2.1.330",
                            side / ".local/state/opencode-companion/claude-code-known-good/2.1.330")
    for day, version in ((2, "2.1.331"), (3, "2.1.332")):
        (lenv.home / f".local/share/claude/versions/{version}").write_bytes(os.urandom(1000))
        run(lenv, "daily", day * 24 * 60)
    plan = ob.plan_thinning(ob.list_snapshots(lenv.root), dict(lenv.cfg, max_removals_per_run=100))
    claude = [n for n in sorted(plan["keep"]) if n.endswith("-daily-claude")]
    assert claude == ["20261126T1015Z-daily-claude", "20261127T1015Z-daily-claude"]


def test_i_records_manifests_etc_repo_local_files_and_uncommitted_patches(lenv):
    index_before = (lenv.checkout / ".git/index").stat().st_mtime_ns
    entry = run(lenv, "daily", 0)
    got = receipt(lenv, entry["snapshots"][0])["groups"]["I"]
    assert got["status"] == "ok" and all(v == "ok" for v in got["items"].values()), got
    with tarfile.open(lenv.root / "snapshots" / entry["snapshots"][0] / "I.tar.gz", "r:gz") as tar:
        names = tar.getnames()
        assert tar.extractfile("manifests/echo-version.txt").read().endswith(b"v1.2.3\n")
        assert b"changed with" in tar.extractfile("checkouts/ssh-mcp/diff.patch").read()
        assert tar.extractfile("checkouts/ssh-mcp/untracked/untracked.txt").read() == b"new file\n"
    assert "repo-local/opencode-companion/scripts/.oc_config.json" in names and "index.json" in names
    assert (lenv.checkout / ".git/index").stat().st_mtime_ns == index_before, "git --no-optional-locks wrote nothing"


def test_i_copies_only_named_windows_startup_links_into_the_daily_and_library_sets(lenv):
    startup = lenv.tmp / "Start Menu/Programs/Startup"
    startup.mkdir(parents=True)
    link = startup / "AHK - WindowSwitcher.lnk"
    payload = b"L\x00\x00\x00fake shortcut\xff"
    link.write_bytes(payload)
    write(startup / "Unrelated.lnk", "do not copy")
    missing = startup / "CopyQGuard (Ctrl+Alt+Shift+D clipboard sentinel).lnk"
    lenv.cfg["groups"]["I"]["windows_startup_links"] = [str(link), str(missing)]
    before = tree_fingerprint(startup)
    prepare(lenv)
    library_run(lenv, 10)
    snapshot = lenv.root / "snapshots/20261124T1015Z-daily"
    library = lenv.lib / "daily/20261124T1025Z-library"
    member = f"windows-startup/{link.name}"
    for folder in (snapshot, library):
        with tarfile.open(folder / "I.tar.gz", "r:gz") as tar:
            assert [name for name in tar.getnames() if name.startswith("windows-startup/")] == [member]
            assert tar.extractfile(member).read() == payload
    assert f"{missing} is absent" in receipt(lenv, snapshot.name)["groups"]["I"]["notes"]
    side = lenv.tmp / "restore-links"
    ob.restore_group(lenv.cfg, "I", snapshot.name, str(side))
    assert (side / member).read_bytes() == payload
    assert tree_fingerprint(startup) == before


def test_every_source_is_only_read_the_daemon_folder_included(lenv):
    roots = (lenv.home, lenv.daemon, lenv.etc, lenv.tmp / "__repos")
    before = tree_fingerprint(*roots)
    prepare(lenv)
    library_run(lenv, 10)
    assert tree_fingerprint(*roots) == before


def test_library_credentials_clear_carries_the_same_items_as_they_are(lenv):
    cfg = dict(lenv.cfg, library_credentials="clear")
    lenv.cfg = cfg
    prepare(lenv)
    entry = library_run(lenv, 10)
    assert entry["outcome"] == "ok" and entry["credentials"] == "clear"
    daily = lenv.lib / "daily/20261124T1025Z-library"
    assert ".claude/.credentials.json" in tar_names(daily / "A.tar.gz")
    assert "broker_token" in tar_names(daily / "H.tar.gz")
    assert SECRETS["credential"].encode() in gzip.decompress((daily / "B.sqlite3.gz").read_bytes())


def test_status_shows_the_library_and_new_groups_and_goes_red_a_day_later(lenv):
    prepare(lenv)
    run(lenv, "15m", 15)
    library_run(lenv, 16)
    finished = json.loads((lenv.root / "receipts/last-success.json").read_text())["finished_at"]
    now = datetime.strptime(finished, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) + timedelta(minutes=5)
    report = ob.status_report(lenv.cfg, now=now)
    assert report["state"] == "ok", report["problems"]
    assert set(report["groups"]) == set("ABCDEFGHIJ")
    assert report["groups"]["G"]["stale_limit_minutes"] == 150 and report["groups"]["H"]["stale_limit_minutes"] == 1560
    lib = report["library"]
    assert lib["daily"]["count"] == 1 and lib["weekly"]["host"]["count"] == 1 and lib["exports"]["files"] == 2
    assert "Library" in ob.render_status(report)
    late = ob.status_report(lenv.cfg, now=now + timedelta(hours=27))
    assert any("no daily set" in p for p in late["problems"])


def test_units_render_the_hourly_unit_and_the_split_daily_library_units(env):
    rendered = ob.render_units(env.cfg)
    assert "OnCalendar=*-*-* *:05:00" in rendered["wsl-backup-1h.timer"]
    assert "backup run --tier 1h --library-catch-up" in rendered["wsl-backup-1h.service"]
    daily = rendered["wsl-backup-daily.service"]
    assert "OnSuccess=wsl-backup-library.service" in daily
    assert "backup run --tier daily" in daily and "--library" not in daily
    assert "TimeoutStartSec=3600" in daily and "Nice=10" in daily and "IOSchedulingClass=idle" in daily
    assert "ProtectSystem=full" in daily
    library = rendered["wsl-backup-library.service"]
    assert "wsl-backup-library.service" in ob.UNITS
    assert "wsl-backup-library.service" not in ob.TIMERS and "wsl-backup-library.timer" not in ob.UNITS
    assert "wsl-backup-library.timer" not in ob.TIMERS
    assert "backup library" in library and "TimeoutStartSec=10800" in library
    assert "Nice=10" in library and "IOSchedulingClass=idle" in library and "ProtectSystem=full" in library
    assert f"User={env.cfg['user']}" in library and f"Group={env.cfg['user']}" in library
    assert f"Environment=HOME={env.cfg['home']}" in library
    assert not any("@" in text for text in rendered.values())
    sudoers = (ob.HERE / "sudoers" / "91-wsl-backup").read_text()
    rule = [line for line in sudoers.splitlines() if line and not line.startswith("#")]
    assert len(rule) == 1 and "*" not in rule[0] and rule[0].count("/usr/bin/cat /etc/") == 2


def test_new_tier_and_set_names_are_only_the_tool_s_own():
    assert ob.SNAPSHOT_RE.fullmatch("20261124T1005Z-1h-nodes") and ob.TMP_RE.fullmatch(".tmp-20261124T1025Z-library-12")
    assert ob.LIBRARY_DAILY_RE.fullmatch("20261124T1025Z-library")
    assert ob.LIBRARY_WEEKLY_RE.fullmatch("20261124T1025Z-weekly-host")
    for bad in ("history", "usage-db", "20261124T1025Z-library-x", "workflowy", "20261124T1025Z-weekly-other"):
        assert not ob.LIBRARY_DAILY_RE.fullmatch(bad) and not ob.LIBRARY_WEEKLY_RE.fullmatch(bad)


def test_a_reference_an_example_or_an_e_mail_address_is_no_secret():
    found = ob.SecretSet()
    found.mine(json.dumps({"headers": {"Authorization": "Bearer {file:/mnt/c/x/broker_token}"},
                           "api_key": "${API_KEY_FROM_ENV}", "token": "your-token-goes-here-please",
                           "login": "someone@example.invalid", "password": "a-real-looking-secret-0012"}).encode(), "t")
    assert list(found.values) == [b"a-real-looking-secret-0012"]


# ---------------------------------------------------------------- leg 5: verify, its receipt and its status

def verify(env, minutes=30, expect=0, snapshot=None):
    code, entry = ob.verify_backup(env.cfg, snapshot, now=T0 + timedelta(minutes=minutes))
    assert code == expect, entry
    return entry


def staged_left(env):
    return sorted(p.name for p in (env.state / "stage").iterdir() if p.name != ob.MARKER)


def rewrite_packed(env, snap, file_name, data):
    """Replace one packed file by other bytes and record their checksum in the receipt: a copy that was quietly
    corrupt when it was written (the checksum alone cannot see it)."""
    path = env.root / "snapshots" / snap / file_name
    path.unlink()  # inside the test's own tmp_path
    path.write_bytes(data)
    rec = receipt(env, snap)
    for group in rec["groups"].values():
        for packed in group.get("packed") or []:
            if packed["file"] == file_name:
                packed["sha256"] = hashlib.sha256(data).hexdigest()
                packed["bytes"] = len(data)
    (env.root / "snapshots" / snap / "receipt.json").write_text(json.dumps(rec), encoding="utf-8")


def retar(path, change):
    """The members of a tar.gz, each passed through change(name, bytes) -> bytes, as new tar.gz bytes."""
    out = io.BytesIO()
    with tarfile.open(path, "r:gz") as src, tarfile.open(fileobj=out, mode="w:gz") as dst:
        for member in src:
            data = src.extractfile(member).read() if member.isfile() else None
            if data is not None:
                data = change(member.name, data)
                member.size = len(data)
            dst.addfile(member, io.BytesIO(data) if data is not None else None)
    return out.getvalue()


def three_runs(env):
    run(env, "daily", 0)
    run(env, "6h", 5)
    return run(env, "15m", 15)


@pytest.fixture
def gitenv(env):
    parent = env.tmp / "repositories"
    repo = parent / "project"
    write(repo / ".gitignore", "*.local\n")
    write(repo / "edit.txt", "base\n")
    write(repo / "delete.txt", "base\n")
    write(repo / "unchanged.txt", "base\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Base")
    env.cfg["groups"]["K"] = dict(REAL_CONFIG["groups"]["K"], roots=[str(parent)], exclude_worktree_roots=[])
    return SimpleNamespace(**vars(env), repo=repo, parent=parent)


def git_copy(env, minutes=0, expect=0):
    result = run(env, "daily", minutes, expect=expect)
    snap = next(s for s in result["snapshots"] if s.endswith("-daily-git"))
    return snap, receipt(env, snap)["groups"]["K"]


def test_git_restores_refs_stashes_index_and_working_bytes_without_junk(gitenv):
    env = gitenv
    repo = env.repo
    for msg in ("first stash", "second stash"):
        write(repo / "edit.txt", msg)
        git(repo, "stash", "push", "-qm", msg)
    git(repo, "branch", "never-pushed")
    git(repo, "pack-refs", "--all")
    linked = env.tmp / "linked-elsewhere"
    scratch = env.parent / "oc-scratch" / "linked-junk"
    git(repo, "worktree", "add", "-qb", "other", str(linked))
    git(repo, "worktree", "add", "-qb", "scratch", str(scratch))
    write(scratch / "do-not-copy.txt", "disposable")
    write(repo / "edit.txt", "staged\n")
    git(repo, "add", "edit.txt")
    write(repo / "edit.txt", "working\n")
    (repo / "delete.txt").unlink()
    work_file = linked / "binary\nname.bin"
    work_file.write_bytes(b"\0\1\xff")
    (linked / "outer-link").symlink_to(repo / "unchanged.txt")
    write(repo / "wanted.local", "explicitly wanted")
    write(repo / "private.local", "not wanted")
    write(linked / "wanted.local", "not wanted outside the named checkout")
    write(repo / "node_modules/dependency.txt", "generated")
    write(repo / "tmp/junk.txt", "generated")
    write(repo / ".git/index.lock", "transaction in progress")
    write(repo / ".git/+OC-SENTINEL-DO-NOT-DELETE", "unrelated marker")
    env.cfg["groups"]["K"]["allow_ignored"] = {str(repo): ["wanted.local", "unchanged.txt"]}

    before = tree_fingerprint(repo, linked, scratch)
    snap, group = git_copy(env)
    assert group["repositories"][str(repo)]["dirty"] == 2 and len(group["packed"]) == 1
    assert group["repositories"][str(repo)]["worktrees"] == 3
    assert "K" not in receipt(env, snap.removesuffix("-git"))["groups"]
    assert verify(env, snapshot=snap)["checks"]["K"]["fsck"] == "ok"
    assert staged_left(env) == []
    dest = env.tmp / "side-restore"
    ob.restore_group(env.cfg, "K", snap, dest, repository=repo.name)
    admin = f"--git-dir={dest / 'git'}"
    assert git(dest, admin, "show-ref") == git(repo, "show-ref")
    assert git(dest, admin, "stash", "list") == git(repo, "stash", "list") != b""
    assert git(dest, admin, "cat-file", "blob", ":edit.txt") == b"staged\n"
    assert (dest / "git/logs/refs/stash").read_bytes() == (repo / ".git/logs/refs/stash").read_bytes()
    records = {r["path"]: r for r in json.loads((dest / "index.json").read_text())["worktrees"]}
    assert records[str(repo)]["removed"] == ["delete.txt"]
    assert records[str(scratch)]["state"] == "excluded"
    main = dest / records[str(repo)]["overlay"]
    side = dest / records[str(linked)]["overlay"]
    assert (main / "edit.txt").read_bytes() == b"working\n"
    assert (main / "wanted.local").read_text() == "explicitly wanted"
    assert sorted(p.name for p in main.iterdir()) == ["edit.txt", "wanted.local"]
    assert (side / work_file.name).read_bytes() == b"\0\1\xff"
    assert (side / "outer-link").readlink() == repo / "unchanged.txt"
    assert (dest / "git" / records[str(linked)]["admin"] / "index").is_file()
    assert not (dest / "git/index.lock").exists() and not (dest / "git/+OC-SENTINEL-DO-NOT-DELETE").exists()
    assert tree_fingerprint(repo, linked, scratch) == before


def test_git_does_not_run_clean_filters_and_retries_until_refs_settle(gitenv, monkeypatch):
    env = gitenv
    repo = env.repo
    write(repo / ".gitattributes", "*.txt filter=canary\n")
    marker = env.tmp / "clean-filter-ran"
    git(repo, "config", "filter.canary.clean", f"touch '{marker}'; cat")
    git(repo, "config", "filter.canary.required", "true")
    write(repo / "edit.txt", "updated working bytes\n")
    stage = ob._stage_git_members
    captures = 0

    def move_after_staging(members, workspace):
        nonlocal captures
        result = stage(members, workspace)
        if any(m["rel"] == "git/HEAD" for m in members):
            captures += 1
            if captures <= 2:
                git(repo, "branch", f"new-during-copy-{captures}")
        return result

    monkeypatch.setattr(ob, "_stage_git_members", move_after_staging)
    monkeypatch.setattr(ob, "GIT_RETRY_DELAYS", (0, 0, 0))
    snap, group = git_copy(env)
    assert captures == 3 and group["repositories"][str(repo)]["attempts"] == 3
    assert not marker.exists()
    dest = env.tmp / "after-change"
    ob.restore_group(env.cfg, "K", snap, dest, repository=repo.name)
    assert (dest / "git/refs/heads/new-during-copy-2").read_bytes() == git(repo, "rev-parse", "HEAD")
    assert (dest / "changes/0/edit.txt").read_bytes() == b"updated working bytes\n"


def test_git_working_overlay_uses_the_captured_index_during_a_live_commit(gitenv, monkeypatch):
    env = gitenv
    repo = env.repo
    old_head = git(repo, "rev-parse", "HEAD")
    capture = ob._git_checkout_members

    def advance_live_index_and_head(*args):
        write(repo / "edit.txt", "written and committed after the Git store was captured\n")
        git(repo, "add", "edit.txt")
        git(repo, "commit", "-qm", "Concurrent commit")
        return capture(*args)

    monkeypatch.setattr(ob, "_git_checkout_members", advance_live_index_and_head)
    snap, group = git_copy(env)
    assert group["repositories"][str(repo)]["attempts"] == 1
    dest = env.tmp / "restored-captured-index"
    ob.restore_group(env.cfg, "K", snap, dest, repository=repo.name)
    admin = f"--git-dir={dest / 'git'}"
    assert git(dest, admin, "rev-parse", "HEAD") == old_head != git(repo, "rev-parse", "HEAD")
    assert git(dest, admin, "cat-file", "blob", ":edit.txt") == b"base\n"
    assert (dest / "changes/0/edit.txt").read_bytes() == (repo / "edit.txt").read_bytes()


def test_git_admin_index_refresh_does_not_invalidate_stable_refs(gitenv, monkeypatch):
    env = gitenv
    linked = env.tmp / "refresh-tree"
    git(env.repo, "worktree", "add", "-qb", "refresh", str(linked))
    index = env.repo / ".git/worktrees/refresh-tree/index"
    stage = ob._stage_git_members

    def refresh_only_the_index(members, workspace):
        if any(m["rel"] == "git/HEAD" for m in members):
            # Git's index refresh atomically replaces a file without changing refs or staged content.
            index.with_suffix(".tmp").write_bytes(index.read_bytes())
            index.with_suffix(".tmp").replace(index)
        return stage(members, workspace)

    monkeypatch.setattr(ob, "_stage_git_members", refresh_only_the_index)
    snap, group = git_copy(env)
    assert group["repositories"][str(env.repo)]["attempts"] == 1
    assert verify(env, snapshot=snap)["checks"]["K"]["fsck"] == "ok"


def test_git_retries_when_a_linked_index_needs_a_new_object(gitenv, monkeypatch):
    env = gitenv
    linked = env.tmp / "stage-tree"
    git(env.repo, "worktree", "add", "-qb", "staging", str(linked))
    stage = ob._stage_git_members
    planted = False

    def stage_after_object_copy(members, workspace):
        nonlocal planted
        staged = stage(members, workspace)
        if not planted and any(m["rel"] == "git/objects" for m in members):
            planted = True
            write(linked / "edit.txt", "staged after the Git object copy\n")
            git(linked, "add", "edit.txt")
        return staged

    monkeypatch.setattr(ob, "_stage_git_members", stage_after_object_copy)
    monkeypatch.setattr(ob, "GIT_RETRY_DELAYS", (0, 0, 0))
    snap, group = git_copy(env)
    assert group["repositories"][str(env.repo)]["attempts"] == 2
    assert verify(env, snapshot=snap)["checks"]["K"]["fsck"] == "ok"


def test_git_misses_are_per_repo_and_alert_only_after_consecutive_runs(gitenv, monkeypatch):
    env = gitenv
    repo = env.repo
    ready = env.parent / "ready"
    write(ready / "note.txt", "healthy at the first run\n")
    git(ready, "init", "-q", "-b", "main")
    git(ready, "add", ".")
    git(ready, "commit", "-qm", "Healthy repository")
    second = env.tmp / "second-disk"
    env.cfg["groups"]["K"].update(retention={"newest": 1}, second_root=str(second))
    ob.init(env.cfg)
    first, _ = git_copy(env)
    run(env, "6h", 5)
    stage = ob._stage_git_members
    capture = ob._pack_git_repository
    moving = True
    edits, calls = 0, []
    day = 24 * 60

    def keep_moving(members, workspace):
        nonlocal edits
        staged = stage(members, workspace)
        if moving and any(m["rel"] == "git/HEAD" and m.get("path") == str(repo / ".git/HEAD") for m in members):
            edits += 1
            git(repo, "branch", f"busy-branch-{edits}")
        return staged

    def record_attempt(cfg, gcfg, source, *args):
        calls.append(source.name)
        return capture(cfg, gcfg, source, *args)

    monkeypatch.setattr(ob, "_stage_git_members", keep_moving)
    monkeypatch.setattr(ob, "_pack_git_repository", record_attempt)
    monkeypatch.setattr(ob, "GIT_RETRY_DELAYS", (0, 0, 0))
    write(ready / "note.txt", "working bytes on the first missed day\n")
    first_miss = run(env, "daily", day)
    assert calls == [repo.name, ready.name, repo.name, repo.name]
    assert not first_miss["failures"] and any("K: project missed on one run" in note for note in first_miss["warnings"])
    partial = next(s for s in first_miss["snapshots"] if s.endswith("-daily-git"))
    record = receipt(env, partial)["groups"]["K"]
    assert record["mode"] == "partial" and set(record["repositories"]) == {str(ready)}
    assert record["missed_repositories"][str(repo)]["consecutive"] == 1
    report = ob.status_report(env.cfg)
    assert report["state"] == "ok" and "warning: K: project" in ob.render_status(report)
    assert report["groups"]["K"]["missed_repositories"][str(repo)]["last_good"] == first
    assert all((root / "snapshots" / first).exists() for root in (env.root, second))
    copies = verify(env, snapshot=partial)["checks"]
    assert copies["K"]["repositories"] == 1 and copies["K"]["fsck"] == "ok"
    out = env.tmp / "restore-partial"
    restored = ob.restore_group(env.cfg, "K", partial, out)
    assert set(restored["repositories"]) == {str(ready)} and restored["missed_repositories"] == [str(repo)]
    assert (out / "K-1/changes/0/note.txt").read_bytes().startswith(b"working bytes")

    second_miss = run(env, "daily", 2 * day, expect=ob.EXIT_FAILED)
    newest = next(s for s in second_miss["snapshots"] if s.endswith("-daily-git"))
    assert receipt(env, newest)["groups"]["K"]["missed_repositories"][str(repo)]["consecutive"] == 2
    run(env, "15m", 2 * day + 15)
    report = ob.status_report(env.cfg)
    assert report["last_run"]["outcome"] == "ok" and report["state"] == "red"
    assert len(report["problems"]) == 1 and "project missed on 2 consecutive runs" in report["problems"][0]
    assert all((root / "snapshots" / first).exists() for root in (env.root, second))
    older = env.tmp / "restore-held"
    ob.restore_group(env.cfg, "K", first, older, repository=repo.name)
    assert (older / "git/HEAD").read_bytes() == (repo / ".git/HEAD").read_bytes()
    checks = verify(env)["checks"]
    assert checks[f"K held {first}"]["repositories"] == 1 and checks[f"K held {first}"]["fsck"] == "ok"

    moving = False
    recovered, group = git_copy(env, 3 * day)
    assert group["mode"] == "full" and recovered != newest
    assert ob.status_report(env.cfg)["state"] == "ok"


def test_git_verify_runs_fsck_even_if_the_archive_checksum_matches(gitenv):
    env = gitenv
    snap, group = git_copy(env)
    filename = group["packed"][0]["file"]
    oid = git(env.repo, "rev-parse", "HEAD").decode().strip()
    member = f"git/objects/{oid[:2]}/{oid[2:]}"
    archive = env.root / "snapshots" / snap / filename
    rewrite_packed(env, snap, filename, retar(archive, lambda n, b: b"!" + b[1:] if n == member else b))
    checks = verify(env, expect=ob.EXIT_FAILED, snapshot=snap)["checks"]
    assert checks["checksums"]["status"] == "ok"
    assert checks["K"]["status"] == "failed" and "git fsck" in checks["K"]["error"]
    assert staged_left(env) == []


def test_git_disappearance_latches_the_existing_alarm_and_keeps_the_copy(gitenv):
    env = gitenv
    first, _ = git_copy(env)
    env.repo.rename(env.tmp / "removed-from-source")
    later, _ = git_copy(env, 24 * 60, expect=ob.EXIT_ALARM)
    alarms = receipt(env, later)["alarms"]
    assert any(a["kind"] == "missing" and a["source"] == str(env.repo) for a in alarms)
    assert (env.root / "snapshots" / first / "K-0.tar.gz").is_file()


def test_git_versions_keep_four_weeklies_and_fourteen_dailies(gitenv):
    rows = []
    for days in range(70):
        at = T0 + timedelta(days=days)
        rows.append({"name": at.strftime(ob.STAMP) + "-daily-git", "tier": "daily", "at": at, "label": "git",
                     "receipt": {"groups": {"K": {"status": "ok"}}}})
    plan = ob.plan_thinning(rows, gitenv.cfg, tz=timezone.utc)
    assert all(row["name"] in plan["keep"] for row in rows[-14:])
    assert sum(any("K weekly" in why for why in reasons) for reasons in plan["keep"].values()) == 4
    assert len(plan["keep"]) <= 18 and plan["remove"]


def test_git_second_disk_has_its_own_snapshots_and_restores_without_the_local_root(gitenv):
    env = gitenv
    cfg = env.cfg["groups"]["K"]
    second = env.tmp / "second-disk"
    assert cfg["second_root"] is None and not second.exists()
    cfg.update(second_root=str(second), retention={"newest": 1, "daily": 1})
    ob.init(env.cfg)
    first, _ = git_copy(env)
    assert (second / "snapshots" / first / "K-0.tar.gz").is_file()
    write(env.repo / "edit.txt", "independent recovery\n")
    latest, _ = git_copy(env, 24 * 60)
    assert not (second / "snapshots" / first).exists()
    second_archive = second / "snapshots" / latest / "K-0.tar.gz"
    assert sha(second_archive) == sha(env.root / "snapshots" / latest / second_archive.name)
    run(env, "6h", 24 * 60 + 5)
    report = ob.status_report(env.cfg)
    assert report["state"] == "ok", report["problems"]
    assert report["groups"]["K"]["repositories"] == 1 and report["git_second_disk"]["snapshot"] == latest
    assert verify(env)["checks"]["K"]["fsck"] == "ok"
    env.root.rename(env.tmp / "unavailable-primary")
    dest = env.tmp / "from-second"
    ob.restore_group(env.cfg, "K", latest, dest, repository="project", second_disk=True)
    assert (dest / "changes/0/edit.txt").read_bytes() == b"independent recovery\n"


def test_verify_proves_every_kind_of_copy_and_writes_its_receipt(env):
    three_runs(env)
    entry = verify(env)
    assert entry["outcome"] == "ok" and entry["failures"] == [], entry["failures"]
    checks = entry["checks"]
    assert {"A", "B", "C", "C base", "D", "E", "F", "checksums", "C deltas"} <= set(checks)
    assert all(checks[k]["status"] == "ok" for k in checks), checks
    assert checks["B"]["quick_check"] == "ok" and checks["F"]["quick_check"] == "ok"
    assert checks["C base"]["files"] == checks["C base"]["tree_files"] == 32, "the base holds every file"
    assert checks["C base"]["lines"] == 600 and checks["A"]["json"] >= 3 and checks["C deltas"]["checked"] == 2
    assert checks["checksums"]["files"] == sum(len(g.get("packed") or []) for s in ob.list_snapshots(env.root)
                                               for g in s["receipt"]["groups"].values())
    assert checks["D"]["snapshot"] == "20261124T1015Z-daily", "an unchanged copy is read where it lives"
    receipts = env.root / "receipts"
    assert json.loads((receipts / "verify-last-success.json").read_text())["verify"] == entry["verify"]
    assert not (receipts / "verify-last-failure.json").exists()
    assert staged_left(env) == [], "every staged database was removed"
    one = verify(env, 31, snapshot="20261124T1030Z-15m")
    assert one["scope"] == "20261124T1030Z-15m" and set(one["checks"]) >= {"A", "B", "C", "C base", "D"}
    assert (receipts / "verify-one-last-run.json").exists()


def test_verify_catches_a_corrupted_packed_file(env):
    three_runs(env)
    path = env.root / "snapshots/20261124T1030Z-15m/A.tar.gz"
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    path.write_bytes(bytes(data))
    entry = verify(env, expect=ob.EXIT_FAILED)
    assert entry["checks"]["checksums"]["status"] == "failed" and "A.tar.gz: mismatch" in entry["checks"]["checksums"]["error"]
    assert entry["checks"]["A"]["status"] == "failed"
    assert json.loads((env.root / "receipts/verify-last-failure.json").read_text())["verify"] == entry["verify"]
    assert staged_left(env) == []


def test_verify_catches_a_database_that_fails_quick_check(env):
    three_runs(env)
    snap = "20261124T1030Z-15m"
    db = bytearray(gzip.decompress((env.root / "snapshots" / snap / "B.sqlite3.gz").read_bytes()))
    page = 4096
    db[page + 8:page * 2] = b"\xa5" * (page - 8)  # scribble over the table's b-tree page
    rewrite_packed(env, snap, "B.sqlite3.gz", gzip.compress(bytes(db)))
    entry = verify(env, expect=ob.EXIT_FAILED)
    b = entry["checks"]["B"]
    assert b["status"] == "failed" and ("quick_check" in b["error"] or "malformed" in b["error"]), b
    assert staged_left(env) == [], "the failed copy was removed through the guard too"


def test_verify_catches_json_that_does_not_parse_unless_the_live_file_is_the_same(env):
    three_runs(env)
    snap, rel = "20261124T1030Z-15m", ".claude/settings.json"
    path = env.root / "snapshots" / snap / "A.tar.gz"
    original = path.read_bytes()
    garbled = lambda name, data: (b"{" * len(data)) if name == rel else data  # same size: only the parse fails
    rewrite_packed(env, snap, "A.tar.gz", retar(path, garbled))
    entry = verify(env, expect=ob.EXIT_FAILED)
    assert entry["checks"]["A"]["status"] == "failed" and f"{rel} does not parse" in entry["checks"]["A"]["error"]
    (env.home / rel).write_bytes(b"{" * len((env.home / rel).read_bytes()))  # the source itself is unparsable
    entry = verify(env, 31)
    assert entry["outcome"] == "ok" and any("nor does the live file" in w for w in entry["warnings"])
    rewrite_packed(env, snap, "A.tar.gz", original)


def test_verify_catches_a_missing_c_base(env):
    three_runs(env)
    base = env.root / "snapshots/20261124T1015Z-daily"
    os.rename(base, env.tmp / "moved-away-daily")  # inside the test's own tmp_path
    entry = verify(env, expect=ob.EXIT_FAILED)
    assert entry["checks"]["C deltas"]["status"] == "failed" and "base 20261124T1015Z-daily is missing" in \
        entry["checks"]["C deltas"]["error"]


def test_verify_skips_a_file_held_open_once_and_fails_the_second_time(env, monkeypatch):
    three_runs(env)
    real = ob.sha256_file

    def held(path):
        if str(path).endswith("E.sqlite3.gz"):
            raise PermissionError(13, "held open by another program")
        return real(path)

    monkeypatch.setattr(ob, "sha256_file", held)
    first = verify(env)
    assert first["outcome"] == "ok" and any("could not" in w or "unreadable now" in w for w in first["warnings"])
    second = verify(env, 31, expect=ob.EXIT_FAILED)
    assert any("twice in a row" in f for f in second["failures"])


def test_verify_takes_the_lock_and_a_15m_run_it_displaces_is_an_expected_skip(env):
    three_runs(env)
    now = ob.utc_now()
    with ob.run_lock(env.cfg, 0, "verify") as lock:
        assert lock["busy"] is False
        code, entry = ob.run_snapshot(env.cfg, "15m", now=now)
        assert code == 0 and entry["outcome"] == "skipped" and entry["expected"], entry
        code, entry = ob.verify_backup(dict(env.cfg, daily_lock_wait_seconds=0), now=now)
        assert code == 0 and entry["outcome"] == "skipped", "a verify waits for the lock, never runs beside a run"
    receipts = env.root / "receipts"
    done = datetime.strptime(json.loads((receipts / "last-success.json").read_text())["finished_at"],
                             "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    ob.write_json_atomic(receipts / "last-run.json", {"outcome": "skipped"})
    ob.write_json_atomic(receipts / "current-run.json", {"state": "running", "tier": "verify",
                                                         "started_at": (done + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")})
    busy = ob.status_report(env.cfg, now=done + timedelta(minutes=60))
    assert busy["state"] == "ok" and busy["in_progress"]["tier"] == "verify", busy["problems"]
    late = ob.status_report(env.cfg, now=done + timedelta(minutes=100))
    assert late["state"] == "red" and any("has not finished" in p for p in late["problems"])


def test_status_turns_red_on_a_failed_or_overdue_verify(env):
    three_runs(env)
    finished = json.loads((env.root / "receipts/last-success.json").read_text())["finished_at"]
    now = datetime.strptime(finished, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) + timedelta(minutes=5)
    young = ob.status_report(env.cfg, now=now)
    assert young["state"] == "ok" and young["verify"]["last_ok"] is None, "a backup younger than 8 days is not overdue"
    old = ob.status_report(env.cfg, now=T0 + timedelta(days=9))
    assert any("no verify has ever passed" in p for p in old["verify"]["problems"])
    verify(env)
    report = ob.status_report(env.cfg, now=now)
    assert report["state"] == "ok" and report["verify"]["last_ok"]["outcome"] == "ok" and "verify" in ob.render_status(report)
    overdue = ob.status_report(env.cfg, now=ob.utc_now() + timedelta(days=8, hours=1))
    assert any("no verify has passed for" in p for p in overdue["verify"]["problems"])
    path = env.root / "snapshots/20261124T1030Z-15m/B.sqlite3.gz"
    path.write_bytes(path.read_bytes()[:-10])
    verify(env, 32, expect=ob.EXIT_FAILED)
    red = ob.status_report(env.cfg, now=now)
    assert red["state"] == "red" and any(p.startswith("verify ") and "failed" in p for p in red["problems"])


def backup_unit_read(monkeypatch, result, *, memory="64058990592", unit="daily"):
    """A killed unit can leave a good base receipt from before its Library step."""
    calls = []
    output = (
        f"Id=wsl-backup-{unit}.service\nLoadState=loaded\nActiveState=failed\nResult={result}\n"
        "ExecMainStartTimestamp=Tue 2026-11-24 10:14:00 UTC\n"
        "ExecMainExitTimestamp=Tue 2026-11-24 10:16:00 UTC\n"
        "ExecMainStartTimestampMonotonic=1000000\nExecMainExitTimestampMonotonic=121000000\n"
        f"MemoryPeak={memory}\n"
    )

    def read(argv, env, cwd, timeout):
        calls.append(argv)
        assert argv[:2] == ["systemctl", "show"] and timeout > 0
        assert env["LC_ALL"] == "C" and env["TZ"] == "UTC"
        return 0, output.encode(), b""

    monkeypatch.setattr(ob, "_run_capture", read)
    return calls


@pytest.mark.parametrize("result", ["timeout", "exit-code", "success"])
def test_status_reads_each_unit_result_beside_good_receipts(env, monkeypatch, result):
    three_runs(env)
    calls = backup_unit_read(monkeypatch, result)
    report = ob.status_report(env.cfg, now=T0 + timedelta(minutes=5))
    assert report["state"] == ("ok" if result == "success" else "red"), report["problems"]
    unit = report["units"]["wsl-backup-daily.service"]
    assert unit["result"] == result and unit["started_at"] == "2026-11-24T10:14:00Z"
    assert unit["duration_seconds"] == 120 and unit["memory_peak_bytes"] == 64058990592
    assert unit["recovered_at"] is None
    assert len(calls) == 1
    assert all(name in calls[0] for name in ob.UNITS if name.endswith(".service"))
    assert any("wsl-backup-daily.service" in p and result in p for p in report["problems"]) == (result != "success")


def test_failed_unit_clears_only_after_a_new_good_run_of_its_tier(env, monkeypatch):
    three_runs(env)
    backup_unit_read(monkeypatch, "timeout")
    now = T0 + timedelta(minutes=10)
    receipts = env.root / "receipts"
    # A fresh 15-minute success must not hide yesterday's failed daily unit.
    ob.record_run(env.root, {"outcome": "ok", "tier": "15m", "started_at": ob.iso(T0 + timedelta(minutes=5)),
                             "finished_at": ob.iso(T0 + timedelta(minutes=6))})
    assert ob.status_report(env.cfg, now=now)["state"] == "red"
    ob.record_run(env.root, {"outcome": "skipped", "tier": "daily", "started_at": ob.iso(T0 + timedelta(minutes=7)),
                             "finished_at": ob.iso(T0 + timedelta(minutes=8))})
    assert ob.status_report(env.cfg, now=now)["state"] == "red"
    # A manual daily success clears systemd's older failure without reset-failed.
    recovered = ob.iso(T0 + timedelta(minutes=9))
    ob.record_run(env.root, {"outcome": "ok", "tier": "daily", "started_at": ob.iso(T0 + timedelta(minutes=8)),
                             "finished_at": recovered})
    # Even when a newer tier has replaced last-success.json, the tier's good run remains in runs.jsonl.
    ob.record_run(env.root, {"outcome": "ok", "tier": "15m", "started_at": recovered, "finished_at": recovered})
    report = ob.status_report(env.cfg, now=now)
    assert report["state"] == "ok", report["problems"]
    assert report["units"]["wsl-backup-daily.service"]["recovered_at"] == recovered
    assert (receipts / "runs.jsonl").is_file()


def test_status_reports_a_unit_matched_explicitly_and_by_glob_only_once(env, monkeypatch):
    three_runs(env)
    backup_unit_read(monkeypatch, "timeout")
    read = ob._run_capture

    def duplicate(*args):
        code, output, error = read(*args)
        return code, output + b"\n" + output, error

    monkeypatch.setattr(ob, "_run_capture", duplicate)
    report = ob.status_report(env.cfg, now=T0 + timedelta(minutes=5))
    assert len(report["problems"]) == 1 and report["state"] == "red"
    assert list(report["units"]) == ["wsl-backup-daily.service"]


@pytest.mark.parametrize("memory", ["", "[not set]", "infinity", "18446744073709551615"])
def test_unit_memory_peak_unknown_never_turns_status_red(env, monkeypatch, memory):
    three_runs(env)
    backup_unit_read(monkeypatch, "success", memory=memory)
    report = ob.status_report(env.cfg, now=T0 + timedelta(minutes=5))
    assert report["state"] == "ok", report["problems"]
    assert report["units"]["wsl-backup-daily.service"]["memory_peak_bytes"] is None


def test_units_render_the_weekly_verify(env):
    rendered = ob.render_units(env.cfg)
    assert "OnCalendar=Sun *-*-* 05:45:00" in rendered["wsl-backup-weekly.timer"]
    assert "Persistent=true" in rendered["wsl-backup-weekly.timer"]
    service = rendered["wsl-backup-weekly.service"]
    assert "backup verify" in service and "TimeoutStartSec=5400" in service and "@" not in service
    assert "wsl-backup-weekly.timer" in ob.TIMERS


def test_units_install_writes_library_service_and_enables_timers_only(env, tmp_path, monkeypatch):
    unit_dir = tmp_path / "systemd"
    unit_dir.mkdir()
    monkeypatch.setattr(ob, "UNIT_DIR", unit_dir)
    sudo_calls, capture_calls, run_calls = [], [], []
    monkeypatch.setattr(ob.history_capture_units, "install_capture_units", lambda: capture_calls.append(True))

    def fake_sudo(*command, input_text=None):
        sudo_calls.append((command, input_text))
        if command[0] == "tee":
            Path(command[1]).write_text(input_text, encoding="utf-8")
        return ""

    def fake_run(argv, **kwargs):
        run_calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="Result=success\n", stderr="")

    monkeypatch.setattr(ob, "_sudo", fake_sudo)
    monkeypatch.setattr(ob.subprocess, "run", fake_run)
    assert ob.units(env.cfg, install=True) == 0
    assert capture_calls == [True]
    written = {Path(cmd[1]).name for cmd, _ in sudo_calls if cmd[0] == "tee"}
    assert "wsl-backup-daily.service" in written and "wsl-backup-library.service" in written
    assert written == set(ob.UNITS)
    assert ("systemctl", "daemon-reload") in [cmd for cmd, _ in sudo_calls]
    enables = [cmd for cmd, _ in sudo_calls if cmd[:3] == ("systemctl", "enable", "--now")]
    assert enables == [("systemctl", "enable", "--now", *ob.TIMERS)]
    shown = [argv[2] for argv in run_calls if argv[:2] == ["systemctl", "show"]]
    assert "wsl-backup-library.service" in shown and "wsl-backup-daily.service" in shown


def test_standalone_library_command_uses_lock_and_three_hour_busy_window(lenv, monkeypatch):
    prepare(lenv)
    run(lenv, "15m", 7)
    assert ob.main(["--config", lenv.cfg["_path"], "library"]) == 0
    last_ok = json.loads((lenv.root / "receipts/library-last-success.json").read_text(encoding="utf-8"))
    assert last_ok["outcome"] == "ok" and last_ok["job"] == "library"
    current = json.loads((lenv.root / "receipts/current-run.json").read_text(encoding="utf-8"))
    assert current["state"] == "finished" and current["tier"] == "library"
    assert not any(p.name.startswith("K-") for p in lenv.lib.rglob("*"))
    # While wsl-backup-library.service holds the lock inside its 3-hour window, 15m skips cleanly and status stays ok.
    lock_file = lenv.state / "run.lock"
    now = T0 + timedelta(minutes=130)
    with ob.run_lock(lenv.cfg, 0, "library") as lock:
        assert lock["busy"] is False
        started = (now - timedelta(minutes=120)).strftime("%Y-%m-%dT%H:%M:%SZ")
        fd = os.open(lock_file, os.O_RDWR)
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({"pid": 1, "tier": "library", "started_at": started}).encode(), 0)
        os.close(fd)
        monkeypatch.setattr(ob, "utc_now", lambda: now)
        code, entry = ob.run_snapshot(lenv.cfg, "15m", now=now)
        assert code == 0 and entry["outcome"] == "skipped" and entry["expected"]
        stuck = (now - timedelta(minutes=190)).strftime("%Y-%m-%dT%H:%M:%SZ")
        fd = os.open(lock_file, os.O_RDWR)
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({"pid": 1, "tier": "library", "started_at": stuck}).encode(), 0)
        os.close(fd)
        code, entry = ob.run_snapshot(lenv.cfg, "15m", now=now)
        assert code == ob.EXIT_FAILED and "limit 180" in entry["error"]
    receipts = lenv.root / "receipts"
    ob.write_json_atomic(receipts / "last-run.json", {"outcome": "skipped"})
    finished = json.loads((receipts / "last-success.json").read_text(encoding="utf-8"))["finished_at"]
    done = datetime.strptime(finished, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    ob.write_json_atomic(receipts / "current-run.json",
                         {"state": "running", "tier": "library", "started_at": ob.iso(done + timedelta(minutes=5))})
    busy = ob.status_report(lenv.cfg, now=done + timedelta(minutes=125))
    assert busy["state"] == "ok", busy["problems"]
    assert busy["in_progress"]["tier"] == "library"
    late = ob.status_report(lenv.cfg, now=done + timedelta(minutes=195))
    assert late["state"] == "red" and any("has not finished" in p and "limit 180" in p for p in late["problems"])


@pytest.mark.parametrize("result", ["timeout", "exit-code", "success"])
def test_status_reads_library_unit_result_beside_good_receipts(env, monkeypatch, result):
    three_runs(env)
    calls = backup_unit_read(monkeypatch, result, unit="library")
    report = ob.status_report(env.cfg, now=T0 + timedelta(minutes=5))
    assert report["state"] == ("ok" if result == "success" else "red"), report["problems"]
    unit = report["units"]["wsl-backup-library.service"]
    assert unit["result"] == result and unit["started_at"] == "2026-11-24T10:14:00Z"
    assert unit["duration_seconds"] == 120 and unit["memory_peak_bytes"] == 64058990592
    assert unit["recovered_at"] is None
    assert "wsl-backup-library.service" in calls[0]
    assert any("wsl-backup-library.service" in p and result in p for p in report["problems"]) == (result != "success")


def test_failed_library_unit_clears_only_after_newer_good_library_receipt(env, monkeypatch):
    three_runs(env)
    backup_unit_read(monkeypatch, "timeout", unit="library")
    now = T0 + timedelta(minutes=10)
    # Earlier Library success, or newer daily/15m runs, or skipped/refused Library runs do not clear the failure.
    ob.record_run(env.root, {"job": "library", "outcome": "ok", "started_at": ob.iso(T0 - timedelta(hours=2)),
                             "finished_at": ob.iso(T0 - timedelta(hours=1))}, "library-")
    ob.record_run(env.root, {"outcome": "ok", "tier": "daily", "started_at": ob.iso(T0 + timedelta(minutes=2)),
                             "finished_at": ob.iso(T0 + timedelta(minutes=4))})
    ob.record_run(env.root, {"job": "library", "outcome": "refused", "started_at": ob.iso(T0 + timedelta(minutes=5)),
                             "finished_at": ob.iso(T0 + timedelta(minutes=6))}, "library-")
    assert ob.status_report(env.cfg, now=now)["state"] == "red"
    # A newer good Library receipt clears the timed-out wsl-backup-library.service without reset-failed.
    recovered = ob.iso(T0 + timedelta(minutes=9))
    ob.record_run(env.root, {"job": "library", "outcome": "ok", "started_at": ob.iso(T0 + timedelta(minutes=7)),
                             "finished_at": recovered}, "library-")
    report = ob.status_report(env.cfg, now=now)
    assert report["state"] == "ok", report["problems"]
    assert report["units"]["wsl-backup-library.service"]["recovered_at"] == recovered
    # Even if library-last-success.json is missing, the runs.jsonl entry carrying job=library still clears it.
    (env.root / "receipts/library-last-success.json").unlink()
    report_from_log = ob.status_report(env.cfg, now=now)
    assert report_from_log["state"] == "ok", report_from_log["problems"]
    assert report_from_log["units"]["wsl-backup-library.service"]["recovered_at"] == recovered


def test_never_run_library_unit_stays_green(env, monkeypatch):
    three_runs(env)
    output = (
        "Id=wsl-backup-library.service\nLoadState=loaded\nActiveState=inactive\nResult=success\n"
        "ExecMainStartTimestamp=\nExecMainExitTimestamp=\n"
        "ExecMainStartTimestampMonotonic=0\nExecMainExitTimestampMonotonic=0\n"
        "MemoryPeak=[not set]\n"
    )
    monkeypatch.setattr(ob, "_run_capture", lambda *args, **kwargs: (0, output.encode(), b""))
    report = ob.status_report(env.cfg, now=T0 + timedelta(minutes=5))
    assert report["state"] == "ok", report["problems"]
    unit = report["units"]["wsl-backup-library.service"]
    assert unit == {"result": "success", "started_at": None, "duration_seconds": None,
                    "memory_peak_bytes": None, "recovered_at": None}


def test_verify_reads_the_library_sets_and_catches_a_bad_export(lenv):
    prepare(lenv)
    run(lenv, "15m", 7)
    library_run(lenv, 10)
    entry = verify(lenv, 20)
    checks = entry["checks"]
    assert entry["outcome"] == "ok", entry["failures"]
    for key in ("Library daily A", "Library daily B", "Library daily C", "Library daily G", "Library daily H",
                "Library daily I", "Library weekly transcripts", "Library weekly host", "Library exports", "G", "H",
                "I", "J"):
        assert checks[key]["status"] == "ok", (key, checks.get(key))
    assert checks["Library exports"]["files"] == 2 and checks["Library weekly host"]["quick_check"] == "ok"
    assert checks["G"]["nodes"] == 201
    assert staged_left(lenv) == []
    export = next((lenv.lib / "exports").glob("*/*.json.gz"))
    export.chmod(0o644)
    export.write_bytes(gzip.compress(b'{"nodes": [truncated'))
    entry = verify(lenv, 21, expect=ob.EXIT_FAILED)
    assert entry["checks"]["Library exports"]["status"] == "failed"


# ---------------------------------------------------------------- leg 5: restore --in-place, and every group restores

def hold_open(path):
    """A separate process holding path open: a fake owner."""
    import subprocess
    import sys
    proc = subprocess.Popen([sys.executable, "-c", "import sys, time; f = open(sys.argv[1], 'rb'); print('ok', "
                             "flush=True); time.sleep(120)", str(path)], stdout=subprocess.PIPE)
    assert proc.stdout.readline().strip() == b"ok"
    return proc


def in_place_cfg(env, **rules):
    """The env config with fake owners only (the real ones, port 4096 or History's timer, run on this machine)."""
    cfg = json.loads(json.dumps(env.cfg))
    for group in "BDEF":
        cfg["groups"][group]["restore"] = dict(rules, stop="the fake owner")
    return cfg


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_restore_in_place_refuses_while_a_fake_owner_holds_the_file_or_answers_on_its_port(env):
    import socket
    run(env, "daily", 0)
    target = env.home / ".local/share/opencode/opencode.db"
    before = tree_fingerprint(target.parent)
    owner = hold_open(f"{target}-wal")
    try:
        with pytest.raises(ob.GuardError, match="holds opencode.db-wal open.*Stop the fake owner first"):
            ob.restore_in_place(in_place_cfg(env), "B", "20261124T1015Z-daily")
    finally:
        owner.kill()
        owner.wait()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        with pytest.raises(ob.GuardError, match=f"answers on 127.0.0.1:{port}"):
            ob.restore_in_place(in_place_cfg(env, ports=[port]), "B", "20261124T1015Z-daily")
    assert tree_fingerprint(target.parent) == before, "nothing moved"
    assert staged_left(env) == []


def test_restore_in_place_refuses_while_a_lock_is_held_or_a_unit_runs_or_cannot_be_read(env, monkeypatch):
    import fcntl
    run(env, "daily", 0)
    run(env, "6h", 5)
    rel = ".local/state/opencode-companion/transcription-pane/history-run.lock"
    lock = write(env.home / rel, "")
    with open(lock) as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(ob.GuardError, match="history-run.lock is held"):
            ob.restore_in_place(in_place_cfg(env, locks=[rel]), "D", "20261124T1015Z-daily")
    monkeypatch.setattr(ob, "_unit_active", lambda unit, user=False: True)
    with pytest.raises(ob.GuardError, match="usage-db-sample.timer is active"):
        ob.restore_in_place(in_place_cfg(env, user_units=["usage-db-sample.timer"]), "E", "20261124T1020Z-6h-usage")
    monkeypatch.setattr(ob, "_unit_active", lambda unit, user=False: None)
    with pytest.raises(ob.GuardError, match="cannot tell whether usage-db-sample.timer runs"):
        ob.restore_in_place(in_place_cfg(env, user_units=["usage-db-sample.timer"]), "E", "20261124T1020Z-6h-usage")
    with pytest.raises(ob.GuardError, match="side folder"):
        ob.restore_in_place(in_place_cfg(env), "A", "20261124T1015Z-daily")


def test_restore_in_place_moves_aside_never_deletes_and_leaves_no_old_wal(env, monkeypatch):
    run(env, "daily", 0)
    target = env.home / ".local/share/opencode/opencode.db"
    env.dbs[0].execute("INSERT INTO t(body) VALUES ('written after the backup')")
    env.dbs[0].commit()
    assert Path(f"{target}-wal").exists() and Path(f"{target}-shm").exists()
    before = {name: sha(target.parent / name) for name in ("opencode.db", "opencode.db-wal")}
    monkeypatch.setattr(ob, "utc_now", lambda: datetime(2026, 11, 24, 12, 0, 0, tzinfo=timezone.utc))
    done = ob.restore_in_place(in_place_cfg(env), "B", "20261124T1015Z-daily")
    stamp = "before-restore-20261124T120000Z"
    assert done["moved_aside"] == {"opencode.db": f"opencode.db.{stamp}", "opencode.db-wal": f"opencode.db.{stamp}-wal",
                                   "opencode.db-shm": f"opencode.db.{stamp}-shm"}
    assert done["quick_check"] == done["quick_check_in_place"] == "ok" and done["beside"] == []
    assert not Path(f"{target}-wal").exists() and not Path(f"{target}-shm").exists(), "no old -wal/-shm beside it"
    with sqlite3.connect(f"file:{target}?mode=ro", uri=True) as restored:
        assert restored.execute("SELECT count(*) FROM t").fetchone()[0] == 50, "the snapshot's rows"
    assert sha(target.parent / f"opencode.db.{stamp}") == before["opencode.db"], "the old database is kept, unchanged"
    assert sha(target.parent / f"opencode.db.{stamp}-wal") == before["opencode.db-wal"]
    with sqlite3.connect(f"file:{target.parent / f'opencode.db.{stamp}'}?mode=ro", uri=True) as old:
        assert old.execute("SELECT count(*) FROM t").fetchone()[0] == 51, "with its WAL, nothing of it is lost"
    assert oct(target.stat().st_mode & 0o777) == oct((target.parent / f"opencode.db.{stamp}").stat().st_mode & 0o777)
    assert staged_left(env) == []
    now_there = sha(target)
    with pytest.raises(ob.GuardError, match="already exists: nothing was moved"):
        ob.restore_in_place(in_place_cfg(env), "B", "20261124T1015Z-daily")  # the same second: the aside name exists
    assert sha(target) == now_there and staged_left(env) == []


def test_h_and_i_restore_into_a_side_folder(lenv):
    run(lenv, "daily", 0)
    side_h, side_i = lenv.tmp / "restore-h", lenv.tmp / "restore-i"
    assert ob.restore_group(lenv.cfg, "H", "20261124T1015Z-daily", str(side_h))["files"] == 4
    assert (side_h / "archive_folder.json").read_bytes() == (lenv.daemon / "archive_folder.json").read_bytes()
    assert sorted(p.name for p in (side_h / "nexus_backups").iterdir()) == \
        sorted(p.name for p in (lenv.daemon / "nexus_backups").iterdir())
    ob.restore_group(lenv.cfg, "I", "20261124T1015Z-daily", str(side_i))
    assert json.loads((side_i / "index.json").read_text())["group"] == "I"
    assert (side_i / "manifests/echo-version.txt").read_bytes().endswith(b"v1.2.3\n")


def test_the_scrub_is_best_effort_a_finding_or_a_failed_scrub_never_stops_the_library_copy(lenv, monkeypatch):
    prepare(lenv)
    run(lenv, "15m", 7)
    monkeypatch.setattr(ob, "_scrub", lambda data, needles, mask=True: (data, {}))  # a scrub that masks nothing

    def cannot_scrub(*args, **kwargs):
        raise ob.NoRoomError("VACUUM INTO needs more room")

    monkeypatch.setattr(ob, "library_scrub_sqlite", cannot_scrub)
    entry = library_run(lenv, 10)
    assert entry["outcome"] == "ok" and entry["failures"] == [], entry["failures"]
    assert "20261124T1025Z-library" in entry["moved"] and "20261124T1025Z-weekly-host" in entry["moved"]
    items = json.loads((lenv.lib / "daily/20261124T1025Z-library/receipt.json").read_text())["items"]
    assert all(i["status"] == "ok" for i in items.values()) and items["A"]["found"] > 0
    assert "carried as it is" in items["B"]["note"] and any("still found" in n for n in entry["notes"])
    report = ob.status_report(lenv.cfg, now=ob.utc_now())
    assert not any("Library" in p for p in report["problems"]), report["problems"]
    checked = verify(lenv, 20)
    assert checked["outcome"] == "ok" and checked["checks"]["Library daily B"]["status"] == "ok", checked["failures"]
