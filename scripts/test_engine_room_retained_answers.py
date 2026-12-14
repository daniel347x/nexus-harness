"""P1.1 tests for Room's retained Boom and relay three-value process projections."""
from __future__ import annotations

from pathlib import Path
import time

from engine.prog.boom import BOOM_SCHEMA, MIGRATED_KEY as BOOM_MIGRATED_KEY, SCHEMA_NAME as BOOM_SCHEMA_NAME
from engine.relay.schema import RELAY_SCHEMA, SCHEMA_NAME as RELAY_SCHEMA_NAME
from engine.relay.store import MIGRATED_KEY as RELAY_MIGRATED_KEY
from engine.room import Room, _project_boom_run
from engine.state import process as state_process
from engine.store import Store


def _stat_line(pid: int, state: str, start_ticks: int, comm: str = "worker") -> str:
    after = [state] + ["0"] * 18 + [str(start_ticks)] + ["0"] * 10
    return f"{pid} ({comm}) " + " ".join(after) + "\n"


def _seed_boom_run(store: Store, *, run_id: str, program_uuid: str, program: str,
                   owner_pid, owner_start, owner_boot_id, waiters=(), is_standing: int = 1) -> None:
    now = time.time()
    with store.write("prog") as tx:
        tx.execute(
            "INSERT OR IGNORE INTO prog_boom_programs(program_uuid, program, updated_at) VALUES (?, ?, ?)",
            (program_uuid, program, now))
        tx.execute(
            "INSERT INTO prog_boom_runs("
            "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, state, "
            "config_model, config_effort, config_policy, owner_pid, owner_start, owner_boot_id, "
            "started_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, 'summary', 'full', 'gathering', 'm', 'high', 'p', ?, ?, ?, ?, ?)",
            (run_id, program_uuid, program, f"acct-{run_id}", is_standing, f"sha-{run_id}",
             owner_pid, owner_start, owner_boot_id, now, now))
        for pid, start_token, boot in waiters:
            tx.execute(
                "INSERT INTO prog_boom_waiters(run_id, pid, start_token, boot_id, registered_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, pid, start_token, boot, now))


def _seed_relay(store: Store, *, series_ap: str, program_ap: str,
                owner_pid, owner_start, owner_boot_id) -> None:
    now = time.time()
    with store.write("relay") as tx:
        tx.execute(
            "INSERT INTO relay_series("
            "series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, worktree_path, state, "
            "owner_pid, owner_start, owner_boot_id, started_at, updated_at"
            ") VALUES (?, ?, '[ap:PRMPT1]', 'sha256', '/tmp/wt', 'running', ?, ?, ?, ?, ?)",
            (series_ap, program_ap, owner_pid, owner_start, owner_boot_id, now, now))


def test_boom_and_relay_process_three_values(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    boot_path = proc / "sys" / "kernel" / "random" / "boot_id"
    boot_path.parent.mkdir(parents=True, exist_ok=True)
    boot_path.write_text("boot-room\n", encoding="utf-8")

    def write_stat(pid: int, text: str) -> None:
        p = proc / str(pid) / "stat"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    # pid 1001: live; pid 1002: zombie (gone); pid 1003: malformed stat (not known); pid 1004: absent (gone).
    write_stat(1001, _stat_line(1001, "S", 50001))
    write_stat(1002, _stat_line(1002, "Z", 50002))
    write_stat(1003, "1003 (corrupt) S 1 2\n")

    monkeypatch.setattr(state_process, "PROC", proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_path)

    store = Store.open(tmp_path / "engine.sqlite3")
    try:
        store.schema(BOOM_SCHEMA_NAME, BOOM_SCHEMA)
        store.schema(RELAY_SCHEMA_NAME, RELAY_SCHEMA)
        with store.write("prog") as tx:
            tx.execute("INSERT INTO prog_boom_meta(key, value, updated_at) VALUES (?, '1', 1.0)", (BOOM_MIGRATED_KEY,))
        with store.write("relay") as tx:
            tx.execute("INSERT INTO relay_meta(key, value) VALUES (?, '1')", (RELAY_MIGRATED_KEY,))

        prog_uuid = "11111111-2222-3333-4444-555555555555"
        prog_ap = "[ap:BOOM01]"
        # Run 1: alive owner (SQLite TEXT start token), plus 5 waiters covering alive, gone (absent/zombie),
        # and not known (malformed stat + non-integer TEXT start token).
        _seed_boom_run(
            store, run_id="run-alive", program_uuid=prog_uuid, program=prog_ap,
            owner_pid=1001, owner_start="50001", owner_boot_id="boot-room",
            waiters=[
                (1001, "50001", "boot-room"),      # alive
                (1002, "50002", "boot-room"),      # gone (zombie)
                (1004, "50004", "boot-room"),      # gone (absent)
                (1003, "50003", "boot-room"),      # not known (unparseable stat)
                (1001, "not-a-tick", "boot-room"), # not known (invalid TEXT start_token)
            ],
            is_standing=1,
        )
        # Run 2: gone owner (different boot).
        _seed_boom_run(
            store, run_id="run-gone", program_uuid=prog_uuid, program=prog_ap,
            owner_pid=1001, owner_start="50001", owner_boot_id="boot-old",
            is_standing=0,
        )
        # Run 3: missing boot_id owner -> not known (never gone).
        _seed_boom_run(
            store, run_id="run-noboot", program_uuid=prog_uuid, program=prog_ap,
            owner_pid=1001, owner_start="50001", owner_boot_id=None,
            is_standing=0,
        )
        # Run 4: no pid recorded -> not known.
        _seed_boom_run(
            store, run_id="run-nopid", program_uuid=prog_uuid, program=prog_ap,
            owner_pid=None, owner_start=None, owner_boot_id=None,
            is_standing=0,
        )

        # Relay series covering alive, gone, and missing boot_id (not known).
        _seed_relay(store, series_ap="[ap:REL001]", program_ap=prog_ap,
                    owner_pid=1001, owner_start="50001", owner_boot_id="boot-room")
        _seed_relay(store, series_ap="[ap:REL002]", program_ap=prog_ap,
                    owner_pid=1004, owner_start="50004", owner_boot_id="boot-room")
        _seed_relay(store, series_ap="[ap:REL003]", program_ap=prog_ap,
                    owner_pid=1001, owner_start="50001", owner_boot_id=None)

        room = Room.over(store)

        # Room.boom_run checks
        r_alive = room.boom_run("run-alive")["data"]
        assert r_alive["owner_process"] == "alive"
        assert r_alive["waiter_process_counts"] == {"alive": 1, "gone": 2, "not known": 2}
        assert sum(r_alive["waiter_process_counts"].values()) == 5
        assert "owner_alive" not in r_alive and "live_waiter_count" not in r_alive

        r_gone = room.boom_run("run-gone")["data"]
        assert r_gone["owner_process"] == "gone"
        assert r_gone["waiter_process_counts"] == {"alive": 0, "gone": 0, "not known": 0}
        assert "owner_alive" not in r_gone and "live_waiter_count" not in r_gone

        r_noboot = room.boom_run("run-noboot")["data"]
        assert r_noboot["owner_process"] == "not known"
        assert "owner_alive" not in r_noboot and "live_waiter_count" not in r_noboot

        r_nopid = room.boom_run("run-nopid")["data"]
        assert r_nopid["owner_process"] == "not known"
        assert "owner_alive" not in r_nopid and "live_waiter_count" not in r_nopid

        # Room.boom & Room.boom_runs use the same three-value projection
        boom_ans = room.boom(prog_ap, include_runs=True)["data"]
        assert boom_ans["latest_run"]["owner_process"] == "alive"
        assert "owner_alive" not in boom_ans["latest_run"]
        assert "live_waiter_count" not in boom_ans["latest_run"]
        assert all("owner_process" in item and "owner_alive" not in item for item in boom_ans["runs"])

        runs_ans = room.boom_runs(prog_ap)["items"]
        assert len(runs_ans) == 4
        assert all("owner_process" in item and "waiter_process_counts" in item
                   and "owner_alive" not in item and "live_waiter_count" not in item
                   for item in runs_ans)

        # Direct _project_boom_run waiter with missing boot_id -> counted under "not known", never dropped.
        raw_run = store.read("SELECT * FROM prog_boom_runs WHERE run_id = 'run-alive'")[0]
        projected = _project_boom_run(
            raw_run,
            waiters=[
                {"pid": 1001, "start_token": "50001", "boot_id": "boot-room"},
                {"pid": 1001, "start_token": "50001", "boot_id": None},
            ],
        )
        assert projected["waiter_process_counts"] == {"alive": 1, "gone": 0, "not known": 1}
        assert "owner_alive" not in projected and "live_waiter_count" not in projected

        # Room.relay_status checks
        rel_alive = room.relay_status("[ap:REL001]")["data"]
        assert rel_alive["owner_process"] == "alive" and "owner_alive" not in rel_alive
        rel_gone = room.relay_status("[ap:REL002]")["data"]
        assert rel_gone["owner_process"] == "gone" and "owner_alive" not in rel_gone
        rel_noboot = room.relay_status("[ap:REL003]")["data"]
        assert rel_noboot["owner_process"] == "not known" and "owner_alive" not in rel_noboot
    finally:
        store.close()
