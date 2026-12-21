"""L3 proofs for the locked session lifecycle contract, [ap:40QKKD] rev 3.

P6 exercises usage migration and real incremental ingest after a Core resume.
P9b exercises deleted-sender Desk forms and automatic retention selection.
P10a exercises seal through its production transaction and engine-stop seam.
P12b exercises History's waiting-ring fact after F5 retires its own pointer.

All stores, transcripts, settings and process witnesses are private. Fixture SQL
creates records; assertions call the production Store, Room, Desk, History,
usage and seal owners. No Core SQL or Room result is mocked. Native engine
stops and Workflowy writes are inert boundary collaborators.
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import closing
import json
from pathlib import Path
import re
from typing import Any

import pytest

from engine import identity
from engine.alloc import schema as alloc_schema
from engine.desk import Desk, schema as desk_schema
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import (
    StateRefused,
    messages,
    park_write_modules,
    resume_write_modules,
    schema as state_schema,
    sessions,
)
from engine.store import Store
from engine.supervision import schema as supervision_schema
import history_trim
import oc_history
import oc_history_settings
import oc_seal
import usage_db_neon
import usage_db_sources
import usage_db_store


NOW = 1_800_000_000.0
DAY = 86_400.0
PRIMARY = "ses_l3_primary"
RUNNER = "ses_l3_desk_run"
PROGRAM = "[ap:L3PROG]"
BOOT = "l3-private-boot"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Bind real F5 retirement and F8 seal fillers without native launch adapters."""
    ownership = tmp_path / "ownership.toml"
    ownership.write_text(
        """
[[extension_fillers]]
piece = "F5"
factory = "engine.supervision.hooks:build_f5_fillers"
interfaces = ["X1", "X2", "X3", "X5", "X7", "X13", "X19", "X20", "X22"]
store_modules = ["supervision"]

[[extension_fillers]]
piece = "F8"
factory = "engine.operations.fillers:build_f8_fillers"
interfaces = ["X1", "X5", "X7", "X21"]
store_modules = ["operations"]

[[extension_fillers]]
piece = "F6"
factory = "engine.desk.fillers:build_f6_fillers"
interfaces = ["X8", "X14", "X18"]
store_modules = ["desk"]

[[message_key_families]]
piece = "F5"
prefixes = ["deadline:", "base-gone:"]

[[extension_fillers]]
piece = "F4"
factory = "engine.app.fillers:build_f4_fillers"
interfaces = ["X14"]
store_modules = []
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", ownership)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    from engine.state import process

    private_proc = tmp_path / "proc"
    private_proc.mkdir()
    boot_path = tmp_path / "boot_id"
    boot_path.write_text(BOOT + "\n", encoding="utf-8")
    monkeypatch.setattr(process, "PROC", private_proc)
    monkeypatch.setattr(process, "BOOT_ID_PATH", boot_path)
    # The fixture has no reason to read the live OpenCode service.
    import oc_client

    def no_native_read(*_args, **_kwargs):
        pytest.fail("An L3 proof attempted an undeclared native engine read.")

    monkeypatch.setattr(oc_client, "oc_get", no_native_read)
    with closing(Store.open(tmp_path / "engine.sqlite3", create=True)) as store:
        for ensure in (
            state_schema.ensure,
            alloc_schema.ensure,
            desk_schema.ensure,
            login_schema.ensure,
            mark_schema.ensure,
            operations_schema.ensure,
            purge_schema.ensure,
            supervision_schema.ensure,
        ):
            ensure(store)
        _seed_session(store, PRIMARY, role="manager", seat="role:primary", holds_seat=1)
        yield store, Room.over(store)


def _seed_session(store: Store, sid: str, **changes: Any) -> None:
    row = {
        "id": sid,
        "engine": "opencode",
        "role": "worker",
        "parent": PRIMARY if sid != PRIMARY else None,
        "program_kind": "freestanding",
        "generation": 3,
        "drained_generation": 3,
        "started_at": NOW - 10 * DAY,
        "live_state": "running",
        "last_activity_at": NOW - 5 * DAY,
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
        "cwd": str(ROOT),
        "effort": "high",
        "model": "google/gemini-4-neon",
        "requested_model": "google/gemini-4-neon",
        "boot_id": BOOT,
        "pid": 999_991,
        "pid_start": 12_345,
    }
    row.update(changes)
    names = ", ".join(row)
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({names}) VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )


def _purge(store: Store, sid: str, state: str, *, notice_key: str | None = None) -> None:
    with store.write("purge") as tx:
        row = tx.execute("SELECT engine, engine_session_id FROM sessions WHERE id = ?", (sid,)).fetchone()
        tx.execute(
            "INSERT INTO purges "
            "(target, engine, engine_session_id, state, plan_count, plan_notice_key, members_json) "
            "VALUES (?, ?, ?, ?, 0, ?, ?)",
            (sid, row["engine"], row["engine_session_id"], state, notice_key,
             "[]" if state in ("deleting", "purged") else None),
        )


def _settings(tmp_path: Path, retention_days: Any = None):
    config = {
        "view_window_days": 7,
        "view_wide_window_days": 30,
        "retention_days": retention_days,
        "export_grain": "month",
        "export_dir": str(tmp_path / "exports"),
        "originals_dir": str(tmp_path / "originals"),
        "archive_path": str(tmp_path / "archive.sqlite3"),
        "library_dir": str(tmp_path / "library"),
        "lock_dir": str(tmp_path / "locks"),
        "measure_dir": str(tmp_path / "measure"),
        "measure_keep": 30,
        "trim_plans_keep": 3,
        "seals_dock": "28738ef5-af91-48e5-a70c-8ac757727068",
    }
    path = tmp_path / "session-history.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return oc_history_settings.load(path=path)


def _sweep(store: Store, room: Room, settings, **kwargs):
    return history_trim.sweep_purges(
        store=store,
        room=room,
        settings=settings,
        con=object(),
        sources=object(),
        exports=object(),
        caller=PRIMARY,
        env={"OPENCODE_SESSION_ID": PRIMARY},
        now=NOW,
        _lock_held=True,
        **kwargs,
    )


def _message(store: Store, *, key: str, to: str, kind: str = "steer",
             sender: str = PRIMARY, state: str = "waiting",
             passed_to: str | None = None, passed_seq: int | None = None,
             wake: str = "now") -> int:
    with store.write("state") as tx:
        return int(tx.execute(
            'INSERT INTO messages '
            '(key, kind, sender, "to", body, wake, delivery, state, created_at, '
            'claims, passed_to, passed_seq, generation, passed_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (key, kind, sender, to, "Private lifecycle proof input.", wake,
             "steer", state, NOW - 10,
             1 if state == "passed" else 0, passed_to, passed_seq,
             3 if state == "passed" else None, NOW - 9 if state == "passed" else None),
        ).lastrowid)


def _resume_neon(store: Store, sid: str) -> dict:
    with store.write(resume_write_modules()) as tx:
        return sessions.next_generation(
            tx,
            session=sid,
            expected_generation=3,
            boot_id=BOOT,
            binding_sha256="b" * 64,
            now=NOW,
        )


def _planner(step: int) -> dict:
    return {
        "type": "PLANNER_RESPONSE",
        "source": "MODEL",
        "status": "DONE",
        "step_index": step,
        "model": "gemini-4-neon-xhigh",
        "created_at": NOW - 100 + step,
        "input_tokens": 100,
        "cache_read_tokens": 900,
        "output_tokens": 20,
    }


def test_p6_usage_v9_reopens_only_unpurged_rows_and_ingests_after_real_resume(world, tmp_path):
    store, room = world
    sid = "agy_l3_migrated"
    transcript = tmp_path / "transcript_full.jsonl"
    transcript.write_text(json.dumps(_planner(1)) + "\n", encoding="utf-8")
    _seed_session(
        store, sid, engine="antigravity", engine_session_id="l3-native",
        transcript_path=str(transcript), live_state="stopped", stop_act_generation=3,
    )
    _seed_session(store, "cc_l3_purged", engine="claude", live_state="stopped")
    _purge(store, "cc_l3_purged", "purged")
    with closing(usage_db_store.connect(tmp_path / "usage.sqlite")) as db:
        with db:
            db.execute(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at, transcript_path) "
                "VALUES (?, 'antigravity', 1.0, ?)", (sid, str(transcript)),
            )
        first = usage_db_neon.ingest_neon(db, room)
        assert first["errors"] == [] and first["calls"] == 1
        old_call = dict(db.execute("SELECT * FROM calls").fetchone())
        # The v8 and v9 schemas have the same columns. Seed the actual v8 terminal
        # state and version, including the already-recorded incremental read mark.
        with db:
            db.execute(
                "UPDATE ingest_sessions SET settled_at=20.0, settlement_reason='close_and_gone' "
                "WHERE session_id=?", (sid,),
            )
            db.execute(
                "INSERT INTO ingest_sessions "
                "(session_id, engine, discovered_at, settled_at, settlement_reason) "
                "VALUES ('cc_l3_purged', 'claude', 1.0, 20.0, 'close_and_gone')",
            )
            db.execute("PRAGMA user_version = 8")

        usage_db_store.migrate_v9(db, room)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 9
        assert usage_db_store.SCHEMA_VERSION == 9
        reopened = db.execute(
            "SELECT settled_at, settlement_reason, parked_settled_generation "
            "FROM ingest_sessions WHERE session_id=?", (sid,),
        ).fetchone()
        assert tuple(reopened) == (None, None, 3)
        terminal = db.execute(
            "SELECT settled_at, settlement_reason, parked_settled_generation "
            "FROM ingest_sessions WHERE session_id='cc_l3_purged'",
        ).fetchone()
        assert tuple(terminal) == (20.0, "close_and_gone", None)
        assert dict(db.execute("SELECT * FROM calls").fetchone()) == old_call
        assert usage_db_store.migrate_v9(db, room)["migrated"] is False

        with transcript.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_planner(2)) + "\n")
        same_generation = usage_db_neon.ingest_neon(db, room)
        assert same_generation["parked_skipped"] == [sid]
        assert same_generation["calls"] == 0
        resumed = _resume_neon(store, sid)
        assert resumed["generation"] == 4
        assert room.session(sid, live=False)["data"]["live_state"] == "running"
        after_resume = usage_db_neon.ingest_neon(db, room)
        assert after_resume["errors"] == [] and after_resume["calls"] == 1
        assert {r[0] for r in db.execute("SELECT id FROM calls")} == {
            "antigravity:l3-native:1", "antigravity:l3-native:2",
        }
        assert usage_db_neon.ingest_neon(db, room)["calls"] == 0


def test_usage_settlement_is_per_generation_until_purge_for_every_stop_cause(world, tmp_path):
    store, room = world
    expected_marks = {}
    with closing(usage_db_store.connect(tmp_path / "usage.sqlite")) as db:
        for engine in ("claude", "antigravity"):
            for cause in ("act", "gone"):
                sid = f"{engine}_l3_{cause}"
                _seed_session(
                    store, sid, engine=engine, live_state="stopped",
                    stop_act_generation=3 if cause == "act" else None,
                )
                expected_marks[sid] = 3
        _seed_session(store, "cc_l3_alive", engine="claude", live_state="stopped", stop_act_generation=3,
                      pid=123, pid_start=456)
        from engine.state import process

        pid_dir = process.PROC / "123"
        pid_dir.mkdir()
        (pid_dir / "stat").write_text("123 (private proof) S " + "0 " * 18 + "456 0\n", encoding="utf-8")
        _seed_session(store, "cc_l3_running_gone", engine="claude")
        _seed_session(store, "ses_l3_stopped_unpurged", live_state="stopped")
        expected_marks.update({
            "cc_l3_alive": None, "cc_l3_running_gone": None, "ses_l3_stopped_unpurged": None,
        })
        for engine in ("opencode", "claude", "antigravity"):
            sid = f"{engine}_l3_deleted"
            _seed_session(store, sid, engine=engine, live_state="stopped")
            _purge(store, sid, "purged")
        all_sessions = [*expected_marks, *(f"{e}_l3_deleted" for e in ("opencode", "claude", "antigravity"))]
        with db:
            for sid in all_sessions:
                data = room.session(sid, live=False)["data"]
                db.execute(
                    "INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES (?, ?, 1.0)",
                    (sid, data["engine"]),
                )
                usage_db_store.upsert_call(db, {
                    "id": sid + ":open", "session_id": sid, "timestamp": NOW - DAY,
                    "provider": "proof", "source": data["engine"], "is_final": 0, "order_closed": 0,
                })
        reads = []
        result = usage_db_sources.settle_sessions(
            db, room, now=NOW, final_read=lambda sid, engine, data: reads.append(sid),
        )
        assert result["errors"] == []
        assert set(reads) == {sid for sid, generation in expected_marks.items() if generation == 3}
        assert result["by_reason"] == {"purged": 3}
        for sid, mark in expected_marks.items():
            row = db.execute(
                "SELECT settled_at, settlement_reason, parked_settled_generation "
                "FROM ingest_sessions WHERE session_id=?", (sid,),
            ).fetchone()
            assert tuple(row) == (None, None, mark)
            assert db.execute("SELECT is_final FROM calls WHERE session_id=?", (sid,)).fetchone()[0] == 0
        reads.clear()
        again = usage_db_sources.settle_sessions(
            db, room, now=NOW + 1, final_read=lambda sid, engine, data: reads.append(sid),
        )
        assert again["errors"] == [] and reads == []
        for engine in ("opencode", "claude", "antigravity"):
            sid = f"{engine}_l3_deleted"
            assert tuple(db.execute(
                "SELECT settled_at, settlement_reason FROM ingest_sessions WHERE session_id=?", (sid,),
            ).fetchone()) == (NOW, "purged")
            assert db.execute("SELECT is_final FROM calls WHERE session_id=?", (sid,)).fetchone()[0] == 1


def _desk_ask(store: Store, sender: str) -> tuple[Desk, int, str]:
    _seed_session(store, RUNNER, role="desk-run")
    _seed_session(store, "ses_l3_desk", role="standing", seat="role:desk", holds_seat=1)
    root = _message(
        store, key="l3:ask", kind="ask", sender=sender, to="role:desk",
        state="passed", passed_to="ses_l3_desk", passed_seq=1,
    )
    m1 = _message(
        store, key="l3:desk-input", to=RUNNER, state="passed",
        passed_to=RUNNER, passed_seq=1,
    )
    run = "DK-20270115-000001"
    with store.write("desk") as tx:
        tx.execute(
            "INSERT INTO desk_runs "
            "(run_id, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
            "VALUES (?, ?, 'ses_l3_desk', 'open', ?, ?, 0)", (run, RUNNER, m1, NOW - 5),
        )
        tx.execute(
            "INSERT INTO desk_run_items (run_id, root_message_id, source_message_id, state) "
            "VALUES (?, ?, ?, 'open')", (run, root, root),
        )
    return Desk(store, ensure_schema=False), root, run


def _ruling(root: int) -> dict:
    return {
        "item": f"M-{root}",
        "outcome": "decided",
        "title": "Lifecycle proof ruling",
        "question": "Can this sender receive its answer?",
        "ruling": "Use the recorded deletion fact, not a stopped-session refusal.",
        "undoable": True,
        "gate1": {
            "hard_to_reverse": False,
            "surprising_without_context": False,
            "real_tradeoff": False,
            "why": "This is the locked contract.",
        },
        "notes": [],
    }


@pytest.mark.parametrize("purge_state", [None, "pending", "planned", "deleting"])
def test_desk_answer_accepts_a_stopped_unpurged_sender(world, purge_state):
    store, room = world
    sid = "ses_l3_stopped_asker"
    _seed_session(store, sid, live_state="stopped")
    if purge_state is not None:
        _purge(store, sid, purge_state, notice_key="l3:old-plan" if purge_state == "planned" else None)
    desk, root, run = _desk_ask(store, sid)
    ruling, answer, created = desk.commit_ruling(
        run, root, _ruling(root), deliver="answer",
        caller=RUNNER, env={"OPENCODE_SESSION_ID": RUNNER}, now=NOW,
    )
    assert created is True
    assert answer["kind"] == "answer" and answer["to"] == sid and answer["state"] == "waiting"
    assert ruling["answer_message_id"] == answer["id"]
    retry, retried_answer, retried_created = desk.commit_ruling(
        run, root, _ruling(root), deliver="answer",
        caller=RUNNER, env={"OPENCODE_SESSION_ID": RUNNER}, now=NOW + 1,
    )
    assert retried_created is False and retry["id"] == ruling["id"]
    assert retried_answer["id"] == answer["id"]
    assert room.session(sid, live=False)["data"]["live_state"] == "stopped"


def test_p9b_desk_refuses_only_deleted_sender_and_records_without_a_fake_answer(world):
    store, room = world
    sid = "ses_l3_deleted_asker"
    _seed_session(store, sid, live_state="stopped")
    _purge(store, sid, "purged")
    desk, root, run = _desk_ask(store, sid)
    before = len(store.read("SELECT id FROM messages"))
    with pytest.raises(StateRefused) as refused:
        desk.commit_ruling(
            run, root, _ruling(root), deliver="answer",
            caller=RUNNER, env={"OPENCODE_SESSION_ID": RUNNER}, now=NOW,
        )
    assert refused.value.code == "ask_sender_deleted"
    assert store.read("SELECT ruling_id FROM desk_rulings") == []
    ruling, answer, created = desk.commit_ruling(
        run, root, _ruling(root), deliver="recorded",
        caller=RUNNER, env={"OPENCODE_SESSION_ID": RUNNER}, now=NOW,
    )
    assert created is True and answer is None
    assert ruling["answer_message_id"] is None and ruling["found_answer_id"] is None
    assert ruling["sender_deleted"] is True
    retry, answer, created = desk.commit_ruling(
        run, root, _ruling(root), deliver="recorded",
        caller=RUNNER, env={"OPENCODE_SESSION_ID": RUNNER}, now=NOW + 1,
    )
    assert created is False and answer is None and retry["sender_deleted"] is True
    assert len(store.read("SELECT id FROM messages")) == before
    assert room.ask_obligation(root)["data"]["obligation_state"] == "recorded_sender_deleted"


def test_p9b_unset_retention_plans_nothing_and_chooses_no_default(world, tmp_path):
    store, room = world
    _seed_session(store, "ses_l3_old", live_state="stopped", last_activity_at=NOW - 100 * DAY)
    settings = _settings(tmp_path)
    assert settings.retention_days is None
    result = _sweep(store, room, settings)
    assert result["planned"] == [] and result["purged"] == []
    assert "retention_days_not_set" in json.dumps(result)
    assert store.read("SELECT target FROM purges") == []
    assert room.session("ses_l3_old", live=False)["data"]["live_state"] == "stopped"


@pytest.mark.parametrize("invalid", [0, -1, True, "7", float("inf"), float("nan")])
def test_retention_accepts_only_a_positive_finite_number(tmp_path, invalid):
    with pytest.raises(ValueError, match="retention_days"):
        _settings(tmp_path, invalid)


def test_retention_step_zero_selects_stopped_rows_by_activity_age(world, tmp_path):
    store, room = world
    candidates = {
        "ses_l3_old": ("stopped", NOW - 3 * DAY),
        "ses_l3_boundary": ("stopped", NOW - 2 * DAY),
        "ses_l3_recent": ("stopped", NOW - 2 * DAY + 1),
        "ses_l3_unknown": ("stopped", None),
        "ses_l3_running": ("running", NOW - 10 * DAY),
    }
    for n, (sid, (state, activity)) in enumerate(candidates.items()):
        # A held seat stops planning at Fact 2, after Step 0 has selected and
        # inserted candidates. No archive or engine collaborator is involved.
        _seed_session(store, sid, live_state=state, last_activity_at=activity,
                      seat=f"program:[ap:L{n:05}]", holds_seat=1)
    settings = _settings(tmp_path, 2)
    result = _sweep(store, room, settings)
    assert result["planned"] == [] and result["failures"] == []
    assert {row["target"] for row in store.read("SELECT target FROM purges")} == {
        "ses_l3_old", "ses_l3_boundary",
    }
    before = [(r["target"], r["plan_count"]) for r in store.read("SELECT * FROM purges ORDER BY target")]
    _sweep(store, room, settings)
    assert [(r["target"], r["plan_count"]) for r in store.read("SELECT * FROM purges ORDER BY target")] == before


def test_planned_purge_withdraws_after_a_real_resume_without_unlink(world, tmp_path):
    store, room = world
    sid = "agy_l3_planned"
    sentinel = tmp_path / "native-transcript.jsonl"
    sentinel.write_text("Private native content must remain.\n", encoding="utf-8")
    _seed_session(
        store, sid, engine="antigravity", engine_session_id="l3-planned-native",
        live_state="stopped", stop_act_generation=3, transcript_path=str(sentinel),
    )
    plan_key = "purge-plan:l3-existing"
    _message(store, key=plan_key, to=PRIMARY, state="passed", passed_to=PRIMARY, passed_seq=1)
    _purge(store, sid, "planned", notice_key=plan_key)
    with store.write("state") as tx:
        sent, _created = messages.send_message(
            tx, kind="steer", key="l3:wake-planned", to=sid, body="Resume this stopped session.",
            sender=PRIMARY, env={"OPENCODE_SESSION_ID": PRIMARY}, delivery="steer", now=NOW,
        )
    assert sent["state"] == "waiting"
    assert _resume_neon(store, sid)["generation"] == 4
    result = _sweep(store, room, _settings(tmp_path, 2))
    assert result["failures"] == [] and result["purged"] == []
    assert [row["target"] for row in result["withdrawn"]] == [sid]
    assert room.purge(sid)["data"]["state"] == "withdrawn"
    assert sentinel.read_text(encoding="utf-8") == "Private native content must remain.\n"


def test_neon_capture_inventory_pages_all_stopped_rows_and_unions_active_purges(world):
    store, room = world
    _seed_session(store, "agy_l3_running", engine="antigravity")
    # More than one default Room page, with no retired park or close facts.
    for n in range(205):
        _seed_session(store, f"agy_l3_stopped_{n:03}", engine="antigravity", live_state="stopped")
    _seed_session(store, "agy_l3_pending", engine="antigravity", live_state="stopped")
    _purge(store, "agy_l3_pending", "pending")
    inventory = oc_history._neon_inventory_from_room(room)
    assert len(inventory) == 207
    assert {sid for sid, _row in inventory} == {
        "agy_l3_running", "agy_l3_pending", *(f"agy_l3_stopped_{n:03}" for n in range(205)),
    }


def test_p12b_f5_act_stop_retires_its_base_ring_so_history_fact_three_passes(world):
    store, room = world
    sid = "ses_l3_warm_base"
    _seed_session(store, sid, role="base")
    ring = _message(store, key="base-gone:l3-base", kind="ring", to=PRIMARY, wake=f"gone:{sid}")
    with store.write("supervision") as tx:
        tx.execute(
            "INSERT INTO session_supervision (session, deadline_n, base_gone_id) VALUES (?, 0, ?)",
            (sid, ring),
        )
    assert room.trim_facts(sid)["data"]["has_waiting_ring"] is True
    with store.write(park_write_modules()) as tx:
        sessions.mark_stopped(
            tx, session=sid, cause="act", actor=PRIMARY,
            env={"OPENCODE_SESSION_ID": PRIMARY}, now=NOW,
        )
    assert room.message(ring)["data"]["returned_why"] == "retired"
    facts = room.trim_facts(sid)
    assert facts["ok"] is True
    assert facts["data"]["live_state"] == "stopped"
    assert facts["data"]["has_waiting_ring"] is False
    assert history_trim._eval_facts_1_to_5(facts["data"]) is None


class _PrivateWorkflowy:
    async def call(self, family: str, verb: str, params: dict):
        if family == "anchor" and verb == "point.capture":
            return json.dumps({"success": True, "detail": {"ap_id": "[ap:L3SEAL]"}})
        return json.dumps({"success": True})


def test_seal_preview_lists_running_and_stopped_program_members(world):
    store, room = world
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs (id, kind, title, lifecycle, started_at) "
            "VALUES (?, 'full', 'Private lifecycle preview', 'open', ?)", (PROGRAM, NOW - DAY),
        )
    _seed_session(store, "ses_l3_preview_running", program=PROGRAM, program_kind="program")
    _seed_session(
        store, "cc_l3_preview_stopped", engine="claude", live_state="stopped",
        program=PROGRAM, program_kind="program",
    )
    _seed_session(store, "ses_l3_unrelated_stopped", live_state="stopped")
    preview = asyncio.run(oc_seal.seal(program=PROGRAM, dry_run=True, store=store, room=room))
    rendered = json.dumps(preview)
    assert "ses_l3_preview_running" in rendered
    assert "cc_l3_preview_stopped" in rendered
    assert "ses_l3_unrelated_stopped" not in rendered
    assert room.program(PROGRAM, live=False)["data"]["lifecycle"] == "open"


def test_p10a_seal_stops_running_members_and_returns_program_and_member_mail(world):
    store, room = world
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs (id, kind, title, lifecycle, stance, started_at, excluded_families) "
            "VALUES (?, 'full', 'Private lifecycle program', 'open', 'done', ?, '[]')",
            (PROGRAM, NOW - DAY),
        )
    for sid, engine, state in (
        ("ses_l3_member", "opencode", "running"),
        ("agy_l3_member", "antigravity", "running"),
        ("cc_l3_member", "claude", "stopped"),
    ):
        _seed_session(store, sid, engine=engine, program=PROGRAM, program_kind="program", live_state=state)
    mids = [
        _message(store, key="l3:program-mail", to=f"program:{PROGRAM}"),
        _message(store, key="l3:member-mail", to="agy_l3_member"),
    ]
    stopped = []
    result = asyncio.run(oc_seal.seal(
        program=PROGRAM, caller=PRIMARY, env={"OPENCODE_SESSION_ID": PRIMARY},
        store=store, room=room, wf=_PrivateWorkflowy(),
        engine_stop=lambda sid, generation: stopped.append((sid, generation)),
    ))
    assert result["sealed"] is True
    assert room.program(PROGRAM, live=False)["data"]["lifecycle"] == "sealed"
    assert set(stopped) == {("ses_l3_member", 3), ("agy_l3_member", 3)}
    assert set(result["returned"]) == {f"M-{mid}" for mid in mids}
    for sid in ("ses_l3_member", "agy_l3_member", "cc_l3_member"):
        assert room.session(sid, live=False)["data"]["live_state"] == "stopped"
    for mid in mids:
        assert room.message(mid)["data"]["returned_why"] == "sealed"


L3_PYTHON_FILES = (
    "engine/desk/store.py", "engine/desk/fillers.py", "oc_desk.py",
    "history_trim.py", "oc_history.py", "oc_history_settings.py",
    "usage_db_sources.py", "usage_db_store.py", "oc_usage_db.py",
    "oc_seal.py", "oc_archive_daily.py", "oc_archive_sealed.py", "oc_base_warm.py",
    "memory/manager_turns.py", "oc_claude_usage.py", "oc_claude_view.py", "oc_common.py",
    "oc_human.py", "oc_managers.py", "oc_peek.py", "oc_preflight.py", "oc_program_titles.py",
    "oc_running.py", "oc_running_accounts.py", "oc_runon_alert.py", "oc_search.py", "oc_sessions.py",
    "oc_telemetry.py", "oc_tripwire.py", "oc_view.py", "oc_view_find.py", "oc_view_now.py",
    "oc_view_reports.py", "oc_view_research.py", "oc_vitals.py", "opencode_server.py",
    "session_display.py", "claude_version.py",
)
RETIRED_READS = {
    "active_sessions", "open_sessions", "parked_sessions", "session_is_closed", "idle_park_reader",
    "row_is_closed", "request_close", "park_session", "close_session",
}
RETIRED_FIELDS = {
    "parked_reason", "parked_generation", "parked_at", "idle_at",
    "close_requested_at", "close_requested_by",
}


@pytest.mark.parametrize("relative_path", L3_PYTHON_FILES)
def test_l3_consumers_do_not_read_retired_session_facts(relative_path):
    """Check executable accesses, not prose history or the kept usage-generation mark."""
    path = ROOT / "scripts" / relative_path
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    violations = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr in RETIRED_READS:
                violations.append((node.lineno, fn.attr))
            if isinstance(fn, ast.Attribute) and fn.attr in ("get", "pop", "setdefault"):
                if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value in RETIRED_FIELDS:
                    violations.append((node.lineno, node.args[0].value))
            if isinstance(fn, ast.Attribute) and fn.attr in ("execute", "executemany", "read", "_sql_read"):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        for field in RETIRED_FIELDS:
                            if re.search(r"\b" + field + r"\b", arg.value):
                                violations.append((node.lineno, field))
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            key = node.slice
            if isinstance(key, ast.Constant) and key.value in RETIRED_FIELDS:
                violations.append((node.lineno, key.value))
    assert violations == [], f"{relative_path} still reads retired facts: {violations}"
