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


# ------------------------------------------------------------------ Unit 2 checkpoint 2b retained-subsystem tests


def test_no_no_chinese_projected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from engine.alloc.schema import SCHEMA as ALLOC_SCHEMA, SCHEMA_NAME as ALLOC_SCHEMA_NAME

    proc = tmp_path / "proc"
    boot_path = proc / "sys" / "kernel" / "random" / "boot_id"
    boot_path.parent.mkdir(parents=True, exist_ok=True)
    boot_path.write_text("boot-nc\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_path)

    store = Store.memory()
    try:
        store.schema(ALLOC_SCHEMA_NAME, ALLOC_SCHEMA)
        store.schema(BOOM_SCHEMA_NAME, BOOM_SCHEMA)
        now = time.time()
        with store.write("alloc") as tx:
            tx.execute(
                "INSERT INTO alloc_ladders("
                "ladder_id, scope_kind, scope_key, ladder_name, roles_json, enabled, pinned, no_chinese, "
                "version, updated_at, updated_by, source"
                ") VALUES ('lad-1', 'global', '*', 'implementer', '[\"worker\"]', 1, 0, 1, 1, ?, 'mgr', 'seed')",
                (now,),
            )
            tx.executemany(
                "INSERT INTO alloc_ladder_rungs("
                "ladder_id, tier, ordinal, agent, model, effort, account, route_pool, cash_route_ok, banned"
                ") VALUES ('lad-1', ?, ?, ?, 'm', 'high', '', '', ?, ?)",
                [
                    ("preferred", 0, "ag-pref", 1, 0),
                    ("preferred", 1, "ag-banned", 0, 1),
                    ("acceptable", 0, "ag-acc", 0, 0),
                    ("last_resort", 0, "ag-last", 1, 0),
                    ("company_facing", 0, "ag-cf", 0, 0),
                ],
            )
        prog_uuid = "22222222-3333-4444-5555-666666666666"
        prog_ap = "[ap:BNC001]"
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_boom_programs(program_uuid, program, updated_at) VALUES (?, ?, ?)",
                (prog_uuid, prog_ap, now),
            )
            tx.execute(
                "INSERT INTO prog_boom_runs("
                "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, state, "
                "config_model, config_effort, config_policy, no_chinese, started_at, updated_at"
                ") VALUES ('run-nc', ?, ?, 'standing', 1, 'sha-nc', 'summary', 'full', 'ready', "
                "'m', 'high', 'p', 1, ?, ?)",
                (prog_uuid, prog_ap, now, now),
            )

        room = Room.over(store)

        # Raw allocator_ladders: no_chinese stripped and company_facing rungs excluded.
        raw_ladders = room.allocator_ladders(resolved=False)
        assert raw_ladders["ok"] is True
        assert len(raw_ladders["items"]) == 1
        lad = raw_ladders["items"][0]
        assert "no_chinese" not in lad
        assert all(r["tier"] != "company_facing" for r in lad["rungs"])
        assert [r["agent"] for r in lad["rungs"]] == ["ag-acc", "ag-last", "ag-pref", "ag-banned"]

        # Resolved allocator_ladders: strict 3 tiers, banned skipped, no company_facing, no cash_routes, no no_chinese.
        res_ladders = room.allocator_ladders(resolved=True)
        assert res_ladders["ok"] is True
        assert "cash_routes" not in res_ladders["data"]
        entry = res_ladders["data"]["ladders"]["implementer"]
        assert set(entry.keys()) == {"ladder_name", "roles", "preferred", "acceptable", "last_resort"}
        assert entry["preferred"] == ["ag-pref"]
        assert entry["acceptable"] == ["ag-acc"]
        assert entry["last_resort"] == ["ag-last"]
        assert "no_chinese" not in entry and "company_facing" not in entry

        # Boom projections strip no_chinese across boom_run, boom, boom_runs, and _project_boom_run.
        r1 = room.boom_run("run-nc")["data"]
        assert "no_chinese" not in r1
        b1 = room.boom(prog_ap, include_runs=True)["data"]
        assert "no_chinese" not in b1["latest_run"]
        assert all("no_chinese" not in item for item in b1["runs"])
        assert all("no_chinese" not in item for item in room.boom_runs(prog_ap)["items"])
        raw_row = store.read("SELECT * FROM prog_boom_runs WHERE run_id = 'run-nc'")[0]
        assert "no_chinese" not in _project_boom_run(raw_row)
    finally:
        store.close()


def test_cards_read_prog_cards_only():
    from engine.prog.cards import CARDS_SCHEMA, SCHEMA_NAME as CARDS_SCHEMA_NAME
    from engine.prog.reports import REPORTS_SCHEMA, SCHEMA_NAME as REPORTS_SCHEMA_NAME
    from engine.state.schema import ensure as ensure_state

    store = Store.memory()
    try:
        ensure_state(store)
        store.schema(CARDS_SCHEMA_NAME, CARDS_SCHEMA)
        store.schema(REPORTS_SCHEMA_NAME, REPORTS_SCHEMA)
        now = time.time()

        # Core programs: CRD001 is 'full', CRD002 has NULL kind, CRD003 has NO program row.
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:CRD001]', 'full', 'open')")
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:CRD002]', NULL, 'open')")

        # prog_cards intentionally stores stale kind='quick' on CRD001 to prove delegation to Room.program_kind.
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_cards(program, kind, purpose_text, updated_at) "
                "VALUES ('[ap:CRD001]', 'quick', 'Full program card', ?)",
                (now + 3,),
            )
            tx.execute(
                "INSERT INTO prog_cards(program, kind, purpose_text, updated_at) "
                "VALUES ('[ap:CRD002]', 'full', 'Null kind card', ?)",
                (now + 2,),
            )
            tx.execute(
                "INSERT INTO prog_cards(program, kind, purpose_text, updated_at) "
                "VALUES ('[ap:CRD003]', 'quick', 'No program row card', ?)",
                (now + 1,),
            )
            tx.execute(
                "INSERT INTO prog_owed(program, owed_id, action_kind, text, state, urgency, created_at, updated_at) "
                "VALUES ('[ap:CRD001]', 'ow-1', 'decision', 'Pick option', 'open', 'immediate', ?, ?)",
                (now, now),
            )
            tx.execute(
                "INSERT INTO prog_owed_owners(program, owed_id, actor) VALUES ('[ap:CRD001]', 'ow-1', 'dan')"
            )
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, created_at) "
                "VALUES ('[ap:RPT001]', 'Summary', '[ap:CRD001]', 'stop', 'open', ?)",
                (now,),
            )
            tx.execute(
                "INSERT INTO prog_report_links(report_ap, target_ap, link_kind) "
                "VALUES ('[ap:RPT001]', '[ap:CRD002]', 'also_program')"
            )
            tx.execute(
                "INSERT INTO prog_report_briefs(report_ap, seq, opened_at, brief_text) "
                "VALUES ('[ap:RPT001]', 1, ?, 'Brief body')",
                (now,),
            )

        room = Room.over(store)

        # program_cards delegates kind strictly to Room.program_kind (ignoring stale prog_cards.kind).
        all_cards = room.program_cards()
        assert all_cards["ok"] is True
        by_prog = {c["program"]: c for c in all_cards["items"]}
        assert by_prog["[ap:CRD001]"]["kind"] == "full"
        assert by_prog["[ap:CRD002]"]["kind"] is None
        assert by_prog["[ap:CRD003]"]["kind"] is None

        # Filtering by kind='full' matches CRD001 (NOT CRD002 whose stale prog_cards.kind was 'full').
        full_only = room.program_cards(kind="full")
        assert [c["program"] for c in full_only["items"]] == ["[ap:CRD001]"]
        assert room.program_cards(kind="quick")["items"] == []

        # Room.cards routes strictly to program_cards (zero desk_cards routing).
        assert [c["program"] for c in room.cards(kind="full")["items"]] == ["[ap:CRD001]"]
        assert [c["program"] for c in room.cards(program="[ap:CRD001]")["items"]] == ["[ap:CRD001]"]
        assert room.cards(cursor="any")["code"] == "invalid_argument"
        assert room.cards(program="[ap:CRD001]", programs=["[ap:CRD001]"])["code"] == "invalid_argument"

        # Room.card hydrates owed (via prog_owed_owners) and reports with report_kind='not_recorded'.
        card = room.card("[ap:CRD001]")
        assert card["ok"] is True
        assert card["data"]["kind"] == "full"
        assert card["data"]["owed"]["items"][0]["owners"] == ["dan"]
        assert card["data"]["reports"][0]["report_ap"] == "[ap:RPT001]"
        assert card["data"]["reports"][0]["report_kind"] == "not_recorded"

        # Room.report and Room.reports project report_kind='not_recorded' when absent/null.
        rpt = room.report("[ap:RPT001]")
        assert rpt["ok"] is True and rpt["data"]["report_kind"] == "not_recorded"
        assert rpt["data"]["briefs"][0]["brief_text"] == "Brief body"
        also_rpts = room.reports(home_program="[ap:CRD002]", include_also=True, include_briefs=True)
        assert len(also_rpts["items"]) == 1 and also_rpts["items"][0]["report_kind"] == "not_recorded"
    finally:
        store.close()


def test_allocator_requires_program_and_null_fields():
    import pytest
    from engine.alloc.schema import SCHEMA as ALLOC_SCHEMA, SCHEMA_NAME as ALLOC_SCHEMA_NAME

    store = Store.memory()
    try:
        store.schema(ALLOC_SCHEMA_NAME, ALLOC_SCHEMA)
        now = time.time()
        with store.write("alloc") as tx:
            tx.execute(
                "INSERT INTO alloc_program_policy("
                "program, state, closed_families, role_seats, extra_seats, line_summary, lines_cap, "
                "source, updated_by, updated_at, version"
                ") VALUES ('[ap:ALC001]', 'active', '[\"deepseek\"]', '{\"worker\": 2}', '[\"legacy\"]', "
                "NULL, NULL, 'seed', 'mgr', ?, 3)",
                (now,),
            )

        room = Room.over(store)

        with pytest.raises(TypeError):
            room.allocator()  # type: ignore[call-arg]
        assert room.allocator("not-an-ap")["code"] == "invalid_argument"
        assert room.allocator("[ap:NOPE99]")["code"] == "not_found"

        res = room.allocator("[ap:alc001]")
        assert res["ok"] is True
        data = res["data"]
        assert set(data.keys()) == {
            "program", "state", "closed_families", "role_seats",
            "lines_cap", "line_summary", "updated_by", "updated_at", "version",
        }
        assert data["program"] == "[ap:ALC001]"
        assert data["closed_families"] == ["deepseek"]
        assert data["role_seats"] == {"worker": 2}
        assert data["lines_cap"] is None
        assert data["line_summary"] is None
        for stripped in ("extra_seats", "source", "neon_validation_closed", "look_at"):
            assert stripped not in data
    finally:
        store.close()


def test_allocator_holds_owner_seat_created_by():
    from engine.alloc.schema import SCHEMA as ALLOC_SCHEMA, SCHEMA_NAME as ALLOC_SCHEMA_NAME

    store = Store.memory()
    try:
        store.schema(ALLOC_SCHEMA_NAME, ALLOC_SCHEMA)
        now = time.time()
        with store.write("alloc") as tx:
            tx.execute(
                "INSERT INTO alloc_queue(queue_key, program, updated_at, updated_by, source) "
                "VALUES ('q-1', '[ap:HLD001]', ?, 'mgr', 'seed')",
                (now,),
            )
            tx.execute(
                "INSERT INTO alloc_holds("
                "hold_id, queue_key, program, state, owner_kind, held_at, release_kind, "
                "reason_text, updated_at, updated_by"
                ") VALUES ('h-1', 'q-1', '[ap:HLD001]', 'active', 'manager', ?, 'manual', 'wait', ?, 'mgr')",
                (now, now),
            )
            tx.execute(
                "INSERT INTO alloc_hold_blockers(hold_id, blocker_program) VALUES ('h-1', '[ap:BLK001]')"
            )

        room = Room.over(store)
        res = room.allocator_holds(program="[ap:HLD001]")
        assert res["ok"] is True and len(res["items"]) == 1
        item = res["items"][0]
        assert "owner_kind" not in item
        assert item["owner_seat"] is None
        assert item["created_by"] is None
        assert item["blockers"] == ["[ap:BLK001]"]

        # When U6-P6's owner_seat / created_by columns exist, project stored values verbatim while stripping owner_kind.
        with store.write("alloc") as tx:
            tx.execute("ALTER TABLE alloc_holds ADD COLUMN owner_seat TEXT")
            tx.execute("ALTER TABLE alloc_holds ADD COLUMN created_by TEXT")
            tx.execute(
                "UPDATE alloc_holds SET owner_seat = 'role:primary', created_by = 'sess-mgr-1' WHERE hold_id = 'h-1'"
            )
        res2 = room.allocator_holds(program="[ap:HLD001]")
        assert res2["ok"] is True
        item2 = res2["items"][0]
        assert "owner_kind" not in item2
        assert item2["owner_seat"] == "role:primary"
        assert item2["created_by"] == "sess-mgr-1"
    finally:
        store.close()


def test_marks_absent_table_unknown_coverage_no_zero_revision():
    from engine.mark.schema import SCHEMA as MARK_SCHEMA, SCHEMA_NAME as MARK_SCHEMA_NAME

    # Absent mark_* tables refuse unknown_coverage naming the table (zero PRAGMA table_info or migration probes).
    bare = Store.memory()
    try:
        bare_room = Room.over(bare)
        for call in (
            lambda: bare_room.marks(),
            lambda: bare_room.mark_revisions(),
            lambda: bare_room.notes(),
            lambda: bare_room.note("program", "[ap:TST001]"),
            lambda: bare_room.note_versions("program", "[ap:TST001]"),
            lambda: bare_room.views(),
            lambda: bare_room.view("vw_12345678"),
            lambda: bare_room.mark_history(),
        ):
            res = call()
            assert res["ok"] is False and res["code"] == "unknown_coverage"
            assert "no such table: mark_" in res["message"]
    finally:
        bare.close()

    # Installed mark_* tables without migrated_at or rev:* rows: absent revisions refuse not_found (NEVER 0 / "0").
    store = Store.memory()
    try:
        store.schema(MARK_SCHEMA_NAME, MARK_SCHEMA)
        room = Room.over(store)

        assert room.mark_revisions()["code"] == "not_found"
        assert room.mark_revisions(kinds=["stars"])["code"] == "not_found"
        assert room.mark_revisions(shard="s1")["code"] == "not_found"

        # note_versions with absent rev:program returns snapshotRevision=None (never "0").
        nv = room.note_versions("program", "[ap:TST001]")
        assert nv["ok"] is True and nv["data"]["snapshotRevision"] is None

        with store.write("mark") as tx:
            tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('rev:stars', '7', 1.0)")

        only_stars = room.mark_revisions()
        assert only_stars["ok"] is True and only_stars["data"]["revisions"] == {"stars": 7}
        assert room.mark_revisions(kinds=["stars"])["data"]["revisions"] == {"stars": 7}
        assert room.mark_revisions(kinds=["stars", "turn"])["code"] == "not_found"
        assert room.mark_revisions(kinds=["stars"], shard="s1")["code"] == "not_found"
    finally:
        store.close()


def test_marks_accepts_tx_snapshot():
    from engine.mark.schema import SCHEMA as MARK_SCHEMA, SCHEMA_NAME as MARK_SCHEMA_NAME

    store = Store.memory()
    try:
        store.schema(MARK_SCHEMA_NAME, MARK_SCHEMA)
        now = time.time()
        with store.write("mark") as tx:
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at) "
                "VALUES ('session:s-committed', 'star', '', '{}', ?)",
                (now,),
            )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at) "
                "VALUES ('session:s-committed', 'keep', '', '{}', ?, ?)",
                (now, now + 1),
            )
        room = Room.over(store)

        # In-transaction read sees uncommitted rows on the same BEGIN IMMEDIATE tx without nesting.
        with store.write("mark") as tx:
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at) "
                "VALUES ('session:s-uncommitted', 'keep', '', '{}', ?)",
                (now + 2,),
            )
            in_tx = room.marks(subject="session:s-uncommitted", kind="keep", tx=tx)
            assert in_tx["ok"] is True and len(in_tx["items"]) == 1
            assert in_tx["items"][0]["subject"] == "session:s-uncommitted"
            assert in_tx["items"][0]["kind"] == "keep"

        # Also accepts an explicit ReadSnapshot.
        with store.read_snapshot() as snap:
            snap_res = room.marks(subject="session:s-committed", include_cleared=False, tx=snap)
            assert snap_res["ok"] is True
            assert [item["kind"] for item in snap_res["items"]] == ["star"]
    finally:
        store.close()


def test_absent_retained_table_refuses_unknown_coverage_no_has_table(tmp_path: Path):
    from engine.desk.schema import DESK_SCHEMA, SCHEMA_NAME as DESK_SCHEMA_NAME

    bare = Store.memory()
    try:
        room = Room.over(bare)
        calls = [
            lambda: room.allocator("[ap:TST001]"),
            lambda: room.allocator_queue(),
            lambda: room.allocator_holds(),
            lambda: room.allocator_spikes(),
            lambda: room.allocator_ladders(),
            lambda: room.allocator_directives(),
            lambda: room.rulings(),
            lambda: room.marks(),
            lambda: room.mark_revisions(),
            lambda: room.notes(),
            lambda: room.note("program", "[ap:TST001]"),
            lambda: room.note_versions("program", "[ap:TST001]"),
            lambda: room.views(),
            lambda: room.view("vw_12345678"),
            lambda: room.mark_history(),
            lambda: room.resolve_boom_program("[ap:TST001]"),
            lambda: room.boom("[ap:TST001]"),
            lambda: room.boom_run("run-1"),
            lambda: room.boom_runs("[ap:TST001]"),
            lambda: room.boom_answer("[ap:TST001]", "run-1"),
            lambda: room.relay_series(),
            lambda: room.relay_status("[ap:REL001]"),
            lambda: room.relay_legs("[ap:REL001]"),
            lambda: room.relay_audit("[ap:REL001]"),
            lambda: room.relay_roots("s-1"),
            lambda: room.relay_pieces("[ap:REL001]"),
            lambda: room.relay_standing_lines("[ap:REL001]"),
            lambda: room.relay_handups("[ap:REL001]"),
            lambda: room.relay_evaluations("[ap:REL001]"),
            lambda: room.relay_piece_checks("[ap:REL001]"),
            lambda: room.relay_test_runs("[ap:REL001]"),
            lambda: room.relay_snapshot("[ap:REL001]"),
            lambda: room.fork_report("s-fork-1"),
            lambda: room.fork_reports(),
            lambda: room.prog_records("[ap:TST001]"),
            lambda: room.card("[ap:TST001]"),
            lambda: room.program_cards(),
            lambda: room.cards(),
            lambda: room.owed(),
            lambda: room.report("[ap:RPT001]"),
            lambda: room.reports(),
        ]
        for call in calls:
            res = call()
            assert res["ok"] is False, f"expected unknown_coverage, got {res}"
            assert res["code"] == "unknown_coverage", f"expected unknown_coverage, got {res}"
            assert "no such table:" in res["message"], res
    finally:
        bare.close()

    # Read-only Store.reader() hydrates desk_rulings directly without Desk(store) ensure() or msg_* queries.
    desk_db = tmp_path / "desk_ro.sqlite3"
    with Store.open(desk_db) as writer:
        writer.schema(DESK_SCHEMA_NAME, DESK_SCHEMA)
        with writer.write("desk") as tx:
            tx.execute("INSERT INTO desk_runs(run_id, state, started_at_ms) VALUES ('dr-1', 'finished', 1000)")
            tx.execute(
                "INSERT INTO desk_rulings("
                "ruling_id, run_id, item_ref, program_ap, outcome, state, written_at_ms, written_day, "
                "updated_seq, updated_at_ms"
                ") VALUES ('R-1', 'dr-1', 'item-1', '[ap:DSK001]', 'settled', 'active', 2000, '2026-12-14', 1, 2000)"
            )
            tx.execute(
                "INSERT INTO desk_ruling_bodies(ruling_id, title, question, ruling_text) "
                "VALUES ('R-1', 'Title', 'Q?', 'Settled.')"
            )
    ro_room = Room.open(desk_db)
    try:
        res = ro_room.rulings(program="[ap:DSK001]")
        assert res["ok"] is True and len(res["items"]) == 1
        assert res["items"][0]["id"] == "R-1"
        assert res["items"][0]["title"] == "Title"
        assert res["items"][0]["ruling"] == "Settled."
    finally:
        ro_room.store.close()


def test_boom_drops_meta_fallback_and_permanent_questions(tmp_path: Path):
    import hashlib
    import pytest

    store = Store.memory()
    try:
        # Install BOOM_SCHEMA WITHOUT prog_boom_meta['migrated_v2_at'] (proves zero migration gate on reads).
        store.schema(BOOM_SCHEMA_NAME, BOOM_SCHEMA)
        now = time.time()
        prog_uuid = "33333333-4444-5555-6666-777777777777"
        prog_ap = "[ap:BM0001]"

        blob = tmp_path / "standing_body.md"
        blob.write_text("# Verified Standing Body\n", encoding="utf-8")
        blob_sha = hashlib.sha256(blob.read_bytes()).hexdigest()

        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_boom_programs(program_uuid, program, updated_at) VALUES (?, ?, ?)",
                (prog_uuid, prog_ap, now),
            )
            tx.execute(
                "INSERT INTO prog_boom_aliases(alias_norm, program_uuid, alias_raw, registered_at) "
                "VALUES ('my-alias', ?, 'my-alias', ?)",
                (prog_uuid, now),
            )
            tx.execute(
                "INSERT INTO prog_boom_runs("
                "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, state, "
                "config_model, config_effort, config_policy, started_at, updated_at"
                ") VALUES ('run-b1', ?, ?, 'standing', 1, 'req-sha', 'summary', 'full', 'ready', "
                "'m', 'high', 'p', ?, ?)",
                (prog_uuid, prog_ap, now, now),
            )
            tx.execute(
                "INSERT INTO prog_boom_accounts("
                "program_uuid, program, account_key, is_standing, record_id, published_run_id, "
                "body_path, body_sha256"
                ") VALUES (?, ?, 'standing', 1, 'rec-b1', 'run-b1', ?, ?)",
                (prog_uuid, prog_ap, str(blob), blob_sha),
            )

        room = Room.over(store)

        # include_questions parameter is deleted from Room.boom.
        with pytest.raises(TypeError):
            room.boom(prog_ap, include_questions=True)  # type: ignore[call-arg]

        # Resolve strictly from prog_boom_aliases / prog_boom_programs (no meta_programs fallback).
        res_alias = room.resolve_boom_program("my-alias")
        assert res_alias["ok"] is True and res_alias["data"]["program_uuid"] == prog_uuid
        assert room.resolve_boom_program("[ap:NOPE99]")["code"] == "not_found"

        # Room.boom(body=True) and Room.boom_answer verify SHA-256 off-snapshot without require_migrated.
        bm = room.boom(prog_ap, body=True)
        assert bm["ok"] is True
        assert bm["data"]["body"] == "# Verified Standing Body\n"
        assert "questions" not in bm["data"] and "permanent_questions" not in bm["data"]

        ans = room.boom_answer(prog_ap, "rec-b1")
        assert ans["ok"] is True and ans["data"]["body"] == "# Verified Standing Body\n"

        # Tampered blob returns typed blob_corrupt; missing blob returns blob_missing.
        blob.write_text("# Tampered\n", encoding="utf-8")
        assert room.boom_answer(prog_ap, "rec-b1")["code"] == "blob_corrupt"
        blob.unlink()
        assert room.boom_answer(prog_ap, "rec-b1")["code"] == "blob_missing"
    finally:
        store.close()


def test_relay_roots_no_whole_table_scan():
    from engine.state.schema import ensure as ensure_state

    store = Store.memory()
    try:
        ensure_state(store)
        store.schema(RELAY_SCHEMA_NAME, RELAY_SCHEMA)
        now = time.time()

        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done) "
                "VALUES ('leg-s1', 'claude', 'worker', 0, 0, 0)"
            )
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_series("
                "series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, worktree_path, scratch_path, "
                "state, started_at, updated_at"
                ") VALUES ('[ap:RLR001]', '[ap:PRG001]', '[ap:PRM001]', 'sha1', '/wt/one', '/scr/one', "
                "'running', ?, ?)",
                (now, now),
            )
            tx.execute(
                "INSERT INTO relay_series("
                "series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, worktree_path, scratch_path, "
                "state, started_at, updated_at"
                ") VALUES ('[ap:RLR002]', '[ap:PRG001]', '[ap:PRM002]', 'sha2', '/wt/two', '/scr/two', "
                "'running', ?, ?)",
                (now, now),
            )
            tx.execute(
                "INSERT INTO relay_legs("
                "series_ap, leg_num, phase, role, socket_ap, session_id, own_sessions_json, status, started_at"
                ") VALUES ('[ap:RLR001]', 1, 'build', 'implementer', '[ap:SOC001]', 'leg-s1', "
                "'[\"leg-s1\", \"only-in-own-json\"]', 'running', ?)",
                (now,),
            )
            tx.execute(
                "INSERT INTO relay_legs("
                "series_ap, leg_num, phase, role, socket_ap, session_id, own_sessions_json, status, started_at"
                ") VALUES ('[ap:RLR001]', 2, 'build', 'implementer', '[ap:SOC002]', 'leg-ambig', '[]', 'running', ?)",
                (now,),
            )
            tx.execute(
                "INSERT INTO relay_legs("
                "series_ap, leg_num, phase, role, socket_ap, session_id, own_sessions_json, status, started_at"
                ") VALUES ('[ap:RLR002]', 1, 'build', 'implementer', '[ap:SOC003]', 'leg-ambig', '[]', 'running', ?)",
                (now,),
            )

        room = Room.over(store)

        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            direct = room.relay_roots("leg-s1")
        finally:
            store.db.set_trace_callback(None)

        assert direct["ok"] is True
        assert direct["data"] == {
            "found": True,
            "series_ap": "[ap:RLR001]",
            "worktree": "/wt/one",
            "scratch": "/scr/one",
        }
        assert direct["items"] == [
            {"series_ap": "[ap:RLR001]", "worktree": "/wt/one", "scratch": "/scr/one"}
        ]

        # Sequence chain resolves nearest rowed id via session_chain -> exact relay_legs lookup.
        chained = room.relay_roots(["unrowed-child", "leg-s1"])
        assert chained["ok"] is True and chained["data"]["found"] is True
        assert chained["data"]["series_ap"] == "[ap:RLR001]"

        # Unrowed chain returns found=False, items=[].
        miss_chain = room.relay_roots(["unrowed-a", "unrowed-b"])
        assert miss_chain["ok"] is True
        assert miss_chain["data"] == {"found": False, "reason": "not_found"}
        assert miss_chain["items"] == []

        # Session present ONLY inside own_sessions_json is NOT matched (zero JSON/whole-table scan).
        json_only = room.relay_roots("only-in-own-json")
        assert json_only["ok"] is True
        assert json_only["data"] == {"found": False, "reason": "not_found"}
        assert json_only["items"] == []

        # Ambiguous match returns both items and data={found: False, reason: 'ambiguous'}.
        ambig = room.relay_roots("leg-ambig")
        assert ambig["ok"] is True
        assert ambig["data"] == {"found": False, "reason": "ambiguous"}
        assert [item["series_ap"] for item in ambig["items"]] == ["[ap:RLR001]", "[ap:RLR002]"]

        # Verify SQLite plan uses relay_legs_session_idx with zero SCAN relay_legs and zero own_sessions_json.
        relay_sqls = [
            s for s in traced
            if s.lstrip().upper().startswith("SELECT") and "relay_legs" in s
        ]
        assert len(relay_sqls) == 1
        assert "own_sessions_json" not in relay_sqls[0]
        plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + relay_sqls[0])]
        assert any("USING INDEX relay_legs_session_idx" in p for p in plans), plans
        assert not any("SCAN l" in p or "SCAN relay_legs" in p for p in plans), plans
    finally:
        store.close()

