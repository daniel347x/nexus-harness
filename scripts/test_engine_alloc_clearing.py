"""Contract tests for Unit 6 checkpoint 6c: breaking step 4 clearing, dropped look tables, and schema floors.

Covers U6-P5 (retired import/admission gate) and U6-P6 (breaking step 4 clearing all kept rows, dropping
the 6 look tables, removing all DDL defaults and inert columns, creating alloc_global_closures and F3's
alloc_session_background, and raising alloc's writer/reader floors to 4) strictly against private
Store.memory() / tmp_path stores.
"""
from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from engine.alloc.schema import ALLOC_TABLES, SCHEMA, SCHEMA_NAME, ensure
from engine.alloc.store import Allocator
from engine.state.schema import ensure as ensure_state
from engine.store import SCHEMA_CODE_VERSIONS, StaleBuildError, Store

SCRIPTS = Path(__file__).resolve().parent

DROPPED_LOOK_TABLES = (
    "alloc_look_state",
    "alloc_actuations",
    "alloc_price_runs",
    "alloc_price_cells",
    "alloc_artifacts",
    "alloc_notices",
)

KEPT_STEP_4_TABLES = (
    "alloc_program_policy",
    "alloc_global_closures",
    "alloc_queue",
    "alloc_holds",
    "alloc_hold_blockers",
    "alloc_spikes",
    "alloc_spike_programs",
    "alloc_spike_families",
    "alloc_ladders",
    "alloc_ladder_rungs",
    "alloc_directives",
    "alloc_directive_seats",
    "alloc_session_background",
)


def _alloc_tables(store: Store) -> set[str]:
    return {
        row["name"]
        for row in store.read("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'alloc_%'")
    }


def _populate_v3_store(store: Store) -> None:
    """Apply legacy steps 1..3 and insert rows across every pre-C7 kept and look table."""
    assert store.schema(SCHEMA_NAME, SCHEMA[:3]) == 3
    now = 1_700_000_000.0
    sha = "a" * 64
    with store.write("alloc") as tx:
        tx.execute(
            "INSERT INTO alloc_program_policy(program, source, updated_by, updated_at) "
            "VALUES ('[ap:PRE001]', 'seed', 'legacy', ?)",
            (now,),
        )
        tx.execute(
            "INSERT INTO alloc_look_state(scope, look_at) VALUES ('*', ?)",
            (now,),
        )
        tx.execute(
            "INSERT INTO alloc_queue(queue_key, program, updated_at, updated_by, source) "
            "VALUES ('q-pre', '[ap:PRE001]', ?, 'legacy', 'seed')",
            (now,),
        )
        tx.execute(
            "INSERT INTO alloc_holds("
            "hold_id, queue_key, program, state, owner_kind, held_at, release_kind, updated_at, updated_by"
            ") VALUES ('h-pre', 'q-pre', '[ap:PRE001]', 'active', 'manager', ?, 'manual', ?, 'legacy')",
            (now, now),
        )
        tx.execute(
            "INSERT INTO alloc_hold_blockers(hold_id, blocker_program) VALUES ('h-pre', '[ap:BLK001]')"
        )
        tx.execute(
            "INSERT INTO alloc_spikes("
            "spike_id, label, starts_at, release_by, pace, state, updated_at, updated_by"
            ") VALUES ('spk-pre', 'old', ?, ?, 0.5, 'pending', ?, 'legacy')",
            (now, now + 3600.0, now),
        )
        tx.execute(
            "INSERT INTO alloc_spike_programs(spike_id, program) VALUES ('spk-pre', '[ap:PRE001]')"
        )
        tx.execute(
            "INSERT INTO alloc_spike_families(spike_id, family) VALUES ('spk-pre', 'claude')"
        )
        tx.execute(
            "INSERT INTO alloc_ladders("
            "ladder_id, scope_kind, scope_key, ladder_name, updated_at, updated_by, source"
            ") VALUES ('lad-pre', 'global', '*', 'worker', ?, 'legacy', 'seed')",
            (now,),
        )
        tx.execute(
            "INSERT INTO alloc_ladder_rungs(ladder_id, tier, ordinal, agent) "
            "VALUES ('lad-pre', 'company_facing', 0, 'legacy-agent')"
        )
        tx.execute(
            "INSERT INTO alloc_directives("
            "directive_id, payload_sha256, look_id, program, verb, disposition, created_at, created_by"
            ") VALUES ('dir-pre', ?, 'look-1', '[ap:PRE001]', 'run', 'effective', ?, 'legacy')",
            (sha, now),
        )
        tx.execute(
            "INSERT INTO alloc_directive_seats(directive_id, role_or_ladder, rank_order, agent) "
            "VALUES ('dir-pre', 'worker', 0, 'legacy-agent')"
        )
        tx.execute(
            "INSERT INTO alloc_price_runs(run_id, basis_fingerprint, created_at) VALUES ('pr-1', 'fp', ?)",
            (now,),
        )
        tx.execute(
            "INSERT INTO alloc_price_cells("
            "cell_id, run_id, program, ladder, role, agent, window_id, evidence_label"
            ") VALUES ('pc-1', 'pr-1', '[ap:PRE001]', 'worker', 'worker', 'legacy-agent', 'w1', 'prior')"
        )
        tx.execute(
            "INSERT INTO alloc_artifacts("
            "artifact_id, look_id, artifact_kind, path, sha256, size_bytes, created_at"
            ") VALUES ('art-1', 'look-1', 'look_snapshot', '/tmp/x', ?, 10, ?)",
            (sha, now),
        )
        tx.execute(
            "INSERT INTO alloc_notices("
            "notice_id, look_id, scope, code, signature_sha256, first_seen_at, last_seen_at, headline"
            ") VALUES ('not-1', 'look-1', 'cockpit_note', 'other', ?, ?, ?, 'old')",
            (sha, now, now),
        )


def test_clearing_step_empties_the_tables(tmp_path: Path):
    """Populating a v3 store and running ensure(store) executes step 4, emptying every kept table at v4."""
    path = tmp_path / "engine.sqlite3"
    with Store.open(path) as store:
        _populate_v3_store(store)
        assert store.read("SELECT COUNT(*) AS n FROM alloc_program_policy")[0]["n"] == 1
        assert store.read("SELECT COUNT(*) AS n FROM alloc_queue")[0]["n"] == 1
        assert store.read("SELECT COUNT(*) AS n FROM alloc_holds")[0]["n"] == 1
        assert store.read("SELECT COUNT(*) AS n FROM alloc_directives")[0]["n"] == 1
        assert store.read("SELECT version FROM engine_schema WHERE name='alloc'")[0]["version"] == 3

        ensure(store)

        row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name='alloc'"
        )[0]
        assert (row["version"], row["min_writer_version"], row["min_reader_version"]) == (4, 4, 4)
        for table in KEPT_STEP_4_TABLES:
            assert store.read(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"] == 0, f"{table} was not emptied"


def test_look_tables_dropped():
    """Step 4 drops all 6 look tables and leaves strictly the 13 kept tables (incl. global closures & session bg)."""
    store = Store.memory()
    try:
        _populate_v3_store(store)
        pre_tables = _alloc_tables(store)
        for dropped in DROPPED_LOOK_TABLES:
            assert dropped in pre_tables, f"pre-step-4 store should carry {dropped}"
        ensure(store)
        tables = _alloc_tables(store)
        for dropped in DROPPED_LOOK_TABLES:
            assert dropped not in tables, f"dropped look table still exists: {dropped}"
        assert tables == set(KEPT_STEP_4_TABLES)
        assert set(ALLOC_TABLES) == set(KEPT_STEP_4_TABLES)
    finally:
        store.close()


def test_directive_carries_message_id():
    """Step-4 alloc_directives carries directive_version, message_id (no FK), line_summary/message_body flags, and no look cols."""
    store = Store.memory()
    try:
        ensure(store)
        cols = {row["name"]: dict(row) for row in store.read("PRAGMA table_info(alloc_directives)")}
        for required in (
            "directive_id",
            "directive_version",
            "payload_sha256",
            "program",
            "verb",
            "disposition",
            "supersedes_directive_id",
            "message_id",
            "has_line_summary",
            "line_summary",
            "has_message_body",
            "message_body",
            "closed_families_json",
        ):
            assert required in cols, f"missing column {required}"
        for dropped in ("look_id", "rendered_text"):
            assert dropped not in cols, f"dropped column still present: {dropped}"
        assert cols["directive_version"]["notnull"] == 1
        assert cols["message_id"]["notnull"] == 1
        assert cols["closed_families_json"]["notnull"] == 0

        fks = store.read("PRAGMA foreign_key_list(alloc_directives)")
        assert all(fk["table"] != "msg_messages" for fk in fks)
        assert all(fk["from"] != "message_id" for fk in fks)

        sha = "b" * 64
        with store.write("alloc") as tx:
            tx.execute(
                "INSERT INTO alloc_directives("
                "directive_id, directive_version, payload_sha256, program, verb, disposition, "
                "supersedes_directive_id, message_id, has_lines, lines, lines_held_by_dan, "
                "has_audit_level, audit_level, has_seats, has_closed_families, closed_families_json, "
                "has_wait, wait_until, wait_reason, wait_account, why, "
                "has_line_summary, line_summary, has_message_body, message_body, created_at, created_by"
                ") VALUES ("
                "'d-1', 1, ?, '[ap:DIR001]', 'run', 'effective', NULL, 'M-42', 0, NULL, 0, "
                "0, NULL, 0, 0, NULL, 0, NULL, '', '', 'steady', 0, NULL, 0, NULL, 100.0, 'cc-alloc'"
                ")",
                (sha,),
            )

        for bad_disposition in ("proposed", "withdrawn"):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("alloc") as tx:
                    tx.execute(
                        "INSERT INTO alloc_directives("
                        "directive_id, directive_version, payload_sha256, program, verb, disposition, "
                        "supersedes_directive_id, message_id, has_lines, lines, lines_held_by_dan, "
                        "has_audit_level, audit_level, has_seats, has_closed_families, closed_families_json, "
                        "has_wait, wait_until, wait_reason, wait_account, why, "
                        "has_line_summary, line_summary, has_message_body, message_body, created_at, created_by"
                        ") VALUES ("
                        "'d-bad', 2, ?, '[ap:DIR001]', 'run', ?, NULL, 'M-43', 0, NULL, 0, "
                        "0, NULL, 0, 0, NULL, 0, NULL, '', '', 'bad', 0, NULL, 0, NULL, 101.0, 'cc-alloc'"
                        ")",
                        (sha, bad_disposition),
                    )

        # Blank message_body with has_message_body=1 is rejected by CHECK.
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("alloc") as tx:
                tx.execute(
                    "INSERT INTO alloc_directives("
                    "directive_id, directive_version, payload_sha256, program, verb, disposition, "
                    "supersedes_directive_id, message_id, has_lines, lines, lines_held_by_dan, "
                    "has_audit_level, audit_level, has_seats, has_closed_families, closed_families_json, "
                    "has_wait, wait_until, wait_reason, wait_account, why, "
                    "has_line_summary, line_summary, has_message_body, message_body, created_at, created_by"
                    ") VALUES ("
                    "'d-blank', 3, ?, '[ap:DIR001]', 'run', 'superseded', NULL, 'M-44', 0, NULL, 0, "
                    "0, NULL, 0, 0, NULL, 0, NULL, '', '', 'blank', 0, NULL, 1, '   ', 102.0, 'cc-alloc'"
                    ")",
                    (sha,),
                )
    finally:
        store.close()


def test_old_build_refused(tmp_path: Path):
    """Step 4 commits writer/reader floors (4, 4); an older code version (< floor) raises StaleBuildError."""
    assert SCHEMA_CODE_VERSIONS["alloc"] == (4, "kept")
    path = tmp_path / "engine.sqlite3"
    with Store.open(path) as store:
        ensure(store)
        row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name='alloc'"
        )[0]
        assert (row["version"], row["min_writer_version"], row["min_reader_version"]) == (4, 4, 4)

        # A simulated older 3-step schema build calling Store.schema against floor 4 is refused.
        with pytest.raises(StaleBuildError) as schema_exc:
            store.schema(SCHEMA_NAME, SCHEMA[:3])
        assert schema_exc.value.schema_name == "alloc"
        assert schema_exc.value.disk_floor == 4
        assert schema_exc.value.code_version == 3

    # Verify Store.open, Store.write('alloc'), and Store.reader/check_reader_floors all enforce alloc's
    # floors when disk floors exceed this build's literal code version (4), with zero SCHEMA_CODE_VERSIONS patches.
    raw = sqlite3.connect(path)
    raw.execute("UPDATE engine_schema SET version=5, min_writer_version=5, min_reader_version=5 WHERE name='alloc'")
    raw.commit()
    raw.close()

    with pytest.raises(StaleBuildError) as open_exc:
        Store.open(path)
    assert open_exc.value.schema_name == "alloc" and open_exc.value.disk_floor == 5

    with pytest.raises(StaleBuildError) as reader_exc:
        Store.reader(path, raise_on_stale=True)
    assert reader_exc.value.schema_name == "alloc" and reader_exc.value.floor_kind == "reader"

    with Store.reader(path, raise_on_stale=False) as reader:
        assert isinstance(reader.reader_stale_error, StaleBuildError)
        with pytest.raises(StaleBuildError) as live_exc:
            reader.check_reader_floors()
        assert live_exc.value.schema_name == "alloc"

    # Writer opened before a floor bump refuses inside Store.write('alloc') with StaleBuildError.
    wpath = tmp_path / "queued-alloc.sqlite3"
    writer = Store.open(wpath)
    try:
        ensure(writer)
        bump = sqlite3.connect(wpath)
        bump.execute("UPDATE engine_schema SET version=5, min_writer_version=5, min_reader_version=5 WHERE name='alloc'")
        bump.commit()
        bump.close()
        with pytest.raises(StaleBuildError) as write_exc:
            with writer.write("alloc") as tx:
                tx.execute(
                    "INSERT INTO alloc_global_closures(id, closed_families, version, updated_by, updated_at) "
                    "VALUES (1, NULL, 1, 'cc-1', 1.0)"
                )
        assert write_exc.value.schema_name == "alloc"
    finally:
        writer.close()


def test_no_ddl_defaults_dead_queue_cols_or_company_facing_tier():
    """All 13 kept tables have zero DDL DEFAULTs; step-4 columns and CHECK/FK constraints match U6-P6 + F3."""
    store = Store.memory()
    try:
        ensure_state(store)
        ensure(store)

        ddl_defaults = []
        for table in KEPT_STEP_4_TABLES:
            for col in store.read(f"PRAGMA table_info({table})"):
                if col["dflt_value"] is not None:
                    ddl_defaults.append((table, col["name"], col["dflt_value"]))
        assert ddl_defaults == [], f"Unexpected DDL DEFAULTs: {ddl_defaults}"

        # alloc_queue: lines_fixed boolean, demand_lines, share; zero dead look cols / pinned_directive_id / source.
        q_cols = {col["name"] for col in store.read("PRAGMA table_info(alloc_queue)")}
        assert {"lines_fixed", "demand_lines", "share"} <= q_cols
        for dead in (
            "pinned_until", "pinned_directive_id", "stand_since", "last_steer_at",
            "line_change_at", "start_attempted", "started_root", "line_credit_initialized",
            "window_ledger_json", "demand_exposure_json", "source",
        ):
            assert dead not in q_cols, f"dead alloc_queue column still present: {dead}"

        with pytest.raises(sqlite3.IntegrityError):
            with store.write("alloc") as tx:
                tx.execute(
                    "INSERT INTO alloc_queue("
                    "queue_key, program, words, note, class, care, state, unlined, lines_fixed, "
                    "audit_final, start_cmd_json, sort_order, version, updated_at, updated_by"
                    ") VALUES ('q-bad-lf', '[ap:QBAD01]', '', '', 'important', 'flexible', 'active', 0, 2, "
                    "0, '[]', 0, 1, 1.0, 'cc-1')"
                )

        # alloc_holds: owner_seat + created_by; zero owner_kind.
        h_cols = {col["name"] for col in store.read("PRAGMA table_info(alloc_holds)")}
        assert {"owner_seat", "created_by"} <= h_cols
        assert "owner_kind" not in h_cols

        # alloc_spikes: started_at + started_by paired CHECK; zero 'started' state or first_spend_at.
        s_cols = {col["name"] for col in store.read("PRAGMA table_info(alloc_spikes)")}
        assert {"started_at", "started_by"} <= s_cols
        assert "first_spend_at" not in s_cols

        with pytest.raises(sqlite3.IntegrityError):
            with store.write("alloc") as tx:
                tx.execute(
                    "INSERT INTO alloc_spikes("
                    "spike_id, label, starts_at, release_by, pace, state, started_at, started_by, "
                    "note, version, updated_at, updated_by"
                    ") VALUES ('spk-half', 'x', 10.0, 20.0, 0.5, 'pending', 12.0, NULL, '', 1, 10.0, 'cc-1')"
                )
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("alloc") as tx:
                tx.execute(
                    "INSERT INTO alloc_spikes("
                    "spike_id, label, starts_at, release_by, pace, state, note, version, updated_at, updated_by"
                    ") VALUES ('spk-st', 'x', 10.0, 20.0, 0.5, 'started', '', 1, 10.0, 'cc-1')"
                )

        # alloc_ladders & alloc_ladder_rungs: zero no_chinese/source/cash_route_ok and company_facing refused.
        l_cols = {col["name"] for col in store.read("PRAGMA table_info(alloc_ladders)")}
        assert "no_chinese" not in l_cols and "source" not in l_cols
        r_cols = {col["name"] for col in store.read("PRAGMA table_info(alloc_ladder_rungs)")}
        assert "cash_route_ok" not in r_cols

        with store.write("alloc") as tx:
            tx.execute(
                "INSERT INTO alloc_ladders("
                "ladder_id, scope_kind, scope_key, ladder_name, roles_json, enabled, pinned, "
                "version, updated_at, updated_by"
                ") VALUES ('lad-1', 'global', '*', 'worker', '[]', 1, 0, 1, 1.0, 'cc-1')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("alloc") as tx:
                tx.execute(
                    "INSERT INTO alloc_ladder_rungs("
                    "ladder_id, tier, ordinal, agent, model, effort, account, route_pool, banned"
                    ") VALUES ('lad-1', 'company_facing', 0, 'ag-1', 'm', 'high', '', '', 0)"
                )

        # alloc_session_background: REFERENCES sessions(id) + closed classification CHECK.
        bg_fks = store.read("PRAGMA foreign_key_list(alloc_session_background)")
        assert any(fk["table"] == "sessions" and fk["from"] == "session_id" and fk["to"] == "id" for fk in bg_fks)

        with pytest.raises(sqlite3.IntegrityError):
            with store.write("alloc") as tx:
                tx.execute(
                    "INSERT INTO alloc_session_background(session_id, classification) "
                    "VALUES ('cc-missing', 'background')"
                )

        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done) "
                "VALUES ('cc-bg-1', 'claude', 'worker', 0, 0, 0)"
            )
        with store.write("alloc") as tx:
            tx.execute(
                "INSERT INTO alloc_session_background(session_id, classification) "
                "VALUES ('cc-bg-1', 'background')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("alloc") as tx:
                tx.execute(
                    "UPDATE alloc_session_background SET classification = 'invalid' WHERE session_id = 'cc-bg-1'"
                )
    finally:
        store.close()


def test_kept_mutators_write_no_alloc_look_state_or_engine_events():
    """Store and render carry zero admission-gate, alloc_look_state, or tx.event references; kept mutators work right after ensure."""
    for rel in ("engine/alloc/store.py", "engine/alloc/render.py"):
        text = (SCRIPTS / rel).read_text(encoding="utf-8")
        for forbidden in (
            "_admitted",
            "_require_admitted",
            "w6_cutover_import_required",
            "alloc_look_state",
            "tx.event(",
        ):
            assert forbidden not in text, f"{rel} still contains {forbidden!r}"

    store = Store.memory()
    try:
        alloc = Allocator(store)
        alloc.create_queue_entry(
            row={
                "queue_key": "[ap:MUT001]",
                "program": "[ap:MUT001]",
                "words": "test program",
                "note": "",
                "class": "important",
                "care": "strict",
                "state": "active",
                "unlined": 0,
                "audit_final": 0,
                "start_cmd_json": [],
                "sort_order": 0,
            }
        )
        alloc.set_queue_entry(queue_key="[ap:MUT001]", row={"class": "critical"}, expected_version=1)
        alloc.create_hold(
            row={
                "hold_id": "hold-mut-1",
                "queue_key": "[ap:MUT001]",
                "program": "[ap:MUT001]",
                "state": "active",
                "owner_seat": "role:primary",
                "created_by": "cc-mgr-1",
                "held_at": 100.0,
                "release_kind": "manual",
                "reason_text": "paused",
            }
        )
        alloc.set_hold(hold_id="hold-mut-1", row={"reason_text": "still paused"}, expected_version=1)
        alloc.lift_hold(hold_id="hold-mut-1", reason="done", expected_version=2, updated_by="cc-mgr-1")
        alloc.create_spike(
            row={
                "spike_id": "spk-mut-1",
                "label": "burst",
                "starts_at": 100.0,
                "release_by": 200.0,
                "pace": 0.5,
                "state": "pending",
                "note": "",
            },
            programs=["[ap:MUT001]"],
            families=["claude"],
        )
        alloc.set_spike(spike_id="spk-mut-1", state="expired", expected_version=1)
        alloc.create_ladder(
            row={
                "ladder_id": "global:core",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "core",
                "roles_json": ["implementer"],
                "enabled": 1,
                "pinned": 0,
            }
        )
        alloc.set_ladder(ladder_id="global:core", row={"pinned": 1}, expected_version=1)
        alloc.set_ladder_rungs(
            ladder_id="global:core",
            rungs=[
                {
                    "ladder_id": "global:core",
                    "tier": "preferred",
                    "ordinal": 0,
                    "agent": "quick-neon-xhigh",
                    "model": "antigravity/gemini-4-neon",
                    "effort": "xhigh",
                    "account": "",
                    "route_pool": "neon",
                    "banned": 0,
                }
            ],
            expected_version=2,
        )
        alloc.remove_ladder(ladder_id="global:core", expected_version=3)
        alloc.remove_queue_entry(queue_key="[ap:MUT001]", expected_version=2)

        assert "alloc_look_state" not in _alloc_tables(store)
        assert store.read("SELECT name FROM sqlite_master WHERE type='table' AND name='engine_events'") == []
    finally:
        store.close()
