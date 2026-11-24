"""oc_backup: the guards of plan [ap:UT4IK9] §5.4, the ladder, the groups and restore, on a fake home in tmp_path."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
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


@pytest.fixture
def env(tmp_path):
    home, root, state = tmp_path / "home", tmp_path / "backup", tmp_path / "state"
    write(home / ".config/opencode-companion/claude-accounts.json", '{"accounts": ["a"]}')
    write(home / ".config/opencode/opencode.json", '{"model": "x"}')
    write(home / ".claude.json", '{"projects": {}}')
    write(home / ".claude/settings.json", '{"cleanupPeriodDays": 3650}')
    write(home / ".local/state/opencode-companion/telemetry/a.json", "{}")
    write(home / ".bashrc", "# shell\n")
    for i in range(30):
        write(home / f".claude/projects/p{i % 3}/s{i}.jsonl", "".join(f'{{"n": {n}}}\n' for n in range(20)))
    write(home / ".local/state/opencode-companion/claude-headless/1111/g000001/stdout.bin", "stream\n")
    write(home / ".local/state/opencode-companion/claude-headless/host.sqlite3", "not copied by group C")
    dbs = [make_db(home / ".local/share/opencode/opencode.db"),
           make_db(home / ".local/state/opencode-companion/history/archive.sqlite3"),
           make_db(home / ".local/state/opencode-companion/chatgpt-switch.sqlite3", rows=5)]
    cfg = {key: value for key, value in REAL_CONFIG.items()}
    cfg.update(home=str(home), local_root=str(root), state_dir=str(state), groups=json.loads(json.dumps(REAL_CONFIG["groups"])))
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
    assert got["groups"]["C"]["tree_files"] == 31 and got["groups"]["D"]["mode"] == "packed"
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
    assert c["mode"] == "delta" and c["base"] == base and c["files"] == 2 and c["tree_files"] == 32
    assert got["groups"]["D"]["mode"] == "unchanged" and got["groups"]["D"]["held_in"] == base
    assert set(got["depends_on"]) == {base}
    side = env.tmp / "restore-c"
    done = ob.restore_group(env.cfg, "C", later, str(side))
    assert done["files"] == 32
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
    for i in range(18):  # 18 of 31 files of group C vanish (moved aside, not deleted)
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


def test_a_missing_required_source_raises_the_alarm(env):
    run(env, "daily", 0)
    os.rename(env.home / ".config/opencode", env.tmp / "opencode-aside")
    entry = run(env, "15m", 15, expect=ob.EXIT_ALARM)
    assert any(a["kind"] == "missing" and a["source"] == ".config/opencode" for a in entry["alarms"])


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
    zone = timezone(timedelta(hours=-5))
    for hh, mm in ((8, 45), (9, 0), (9, 14)):
        with pytest.raises(ob.GuardError):
            ob.refuse_in_syncback_window(datetime(2026, 11, 24, hh, mm, tzinfo=zone).astimezone())
    for hh, mm in ((8, 44), (9, 15), (5, 15)):
        ob.refuse_in_syncback_window(datetime(2026, 11, 24, hh, mm, tzinfo=zone).astimezone())


# ---------------------------------------------------------------- status and the units

def test_status_is_ok_after_runs_and_red_when_stale(env):
    run(env, "daily", 0)
    run(env, "15m", 15)
    finished = json.loads((env.root / "receipts/last-success.json").read_text())["finished_at"]
    now = datetime.strptime(finished, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    report = ob.status_report(env.cfg, now=now + timedelta(minutes=5))
    assert report["state"] == "ok", report["problems"]
    assert set(report["groups"]) == set("ABCD") and report["snapshots"]["count"] == 2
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
    assert "Persistent=true" in rendered["wsl-backup-daily.timer"]


def test_the_real_config_loads_and_names_both_roots():
    cfg = ob.load_config()
    assert cfg["local_root"] == "/mnt/e/WSL-Backup" and cfg["library_credentials"] == "none"
    assert cfg["library_root"].endswith("ManagerLibrary/system-backup")
    assert list(cfg["groups"]) == ["A", "B", "C", "D"]
