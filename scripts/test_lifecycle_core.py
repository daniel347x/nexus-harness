"""WO-1 production-seam proofs for the locked lifecycle contract, rev 3.

Every database is private and in memory. SQL below creates fixtures; the acts
under test are the production migration, Room, Core and Operations interfaces.
"""
from __future__ import annotations

import hashlib

import pytest

from engine.alloc import schema as alloc_schema
from engine.login import schema as login_schema
from engine.operations import schema as operations_schema
from engine.operations.store import stand_down_standing_seat
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import (
    StateRefused,
    messages,
    park_write_modules,
    programs,
    resume_write_modules,
    schema,
    seal_write_modules,
    sessions,
)
from engine.store import Store
from engine.supervision import schema as supervision_schema
from test_engine_login_f1 import _ok_preflight, _write_cfg
from test_engine_state_writers import _setup_cgroup


def _store(*, floor_13: bool = False) -> Store:
    store = Store.memory()
    if floor_13:
        store.schema("state", schema.STATE_SCHEMA[:13], min_reader_version=13, min_writer_version=13)
    else:
        schema.ensure(store)
    for owner in (alloc_schema, login_schema, operations_schema, purge_schema, supervision_schema):
        owner.ensure(store)
    return store


def _seed(tx, sid: str, *, current: bool = True, **facts) -> None:
    row = dict(
        id=sid, engine="claude", role="worker", generation=1,
        boot_id="lifecycle-test-boot", binding_sha256=hashlib.sha256(b"test-binding").hexdigest(),
        model="anthropic/claude-opus-4-6", requested_model="anthropic/claude-opus-4-6",
        holds_seat=0, covered_seq=0, close_on_done=0, started_at=10.0,
        drained_generation=1, cwd="/tmp", effort="high",
    )
    if current:
        row.update(live_state="running", last_activity_at=10.0)
    row.update(facts)
    if row["engine"] == "opencode":
        for key in ("generation", "boot_id", "binding_sha256", "model", "drained_generation", "cwd", "effort"):
            row[key] = None
    tx.execute(
        f"INSERT INTO sessions ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
        tuple(row.values()),
    )


def _message(tx, key: str, to: str, *, kind: str = "steer", wake: str = "now", **facts) -> int:
    row = dict(key=key, kind=kind, sender="ses-primary", to=to, body="Lifecycle proof input.",
               wake=wake, delivery="steer", created_at=20.0, state="waiting", claims=0)
    row.update(facts)
    columns = ", ".join(f'"{key}"' for key in row)
    return tx.execute(
        f"INSERT INTO messages ({columns}) VALUES ({', '.join('?' for _ in row)})",
        tuple(row.values()),
    ).lastrowid


def _primary(tx, *, current: bool = True) -> None:
    _seed(tx, "ses-primary", current=current, engine="opencode", role="manager",
          seat="role:primary", seat_number=1, holds_seat=1)


@pytest.mark.parametrize("live_state", ["running", "stopped"])
@pytest.mark.parametrize("acted", [False, True])
def test_p4c_wake_uses_recorded_cause_not_live_state(live_state, acted):
    with _store() as store:
        with store.write("state") as tx:
            _seed(tx, "cc-subject", live_state=live_state, stop_act_generation=1 if acted else None)
            mid = _message(tx, "proof:input", "cc-subject", state="passed",
                           passed_to="cc-subject", passed_seq=1, generation=1, passed_at=20.0)
            for wake in ("gone:cc-subject", f"covered:{mid}"):
                due, reason, _ = messages.evaluate_wake(
                    tx, {"kind": "ring", "wake": wake}, now=30.0, read_proc=lambda *_: "gone",
                )
                assert due is not acted
                assert reason == (None if acted else "gone")
            tx.execute("UPDATE sessions SET covered_seq = 1, stop_kind = 'partial' WHERE id = 'cc-subject'")
            assert messages.evaluate_wake(
                tx, {"kind": "ring", "wake": f"covered:{mid}"}, now=30.0,
                read_proc=lambda *_: "gone",
            )[:2] == (True, "covered:partial")


def test_p5_migrated_carrier_store_preserves_messages_and_resumes_parked_claude(tmp_path):
    with _store(floor_13=True) as store:
        with store.write("state") as tx:
            _primary(tx, current=False)
            _seed(tx, "cc-active", current=False, idle_at=11.0)
            _seed(tx, "cc-idle", current=False, parked_reason="idle", parked_generation=1, parked_at=40.0)
            _seed(tx, "cc-everyday", current=False, parked_reason="everyday", parked_generation=1, parked_at=50.0)
            _seed(tx, "cc-flagged", current=False, close_requested_at=60.0, close_requested_by="ses-primary")
            _seed(tx, "cc-purged", current=False, close_requested_at=70.0)
            away_id = _message(tx, "away:fixture", "ses-primary", kind="away", body=None)
            mid = _message(tx, "proof:kept", "cc-idle")
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, state, members_json) VALUES ('cc-purged', 'claude', 'purged', '[]')"
            )
        old_messages = [tuple(row) for row in store.read("SELECT * FROM messages ORDER BY id")]
        old_indexes = [tuple(row) for row in store.read(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'messages' ORDER BY name"
        )]
        inbound = lambda: sorted(
            (table, tuple(fk))
            for table in ("session_supervision", "unit_notices", "backup_deadlines")
            for fk in store.read(f"PRAGMA foreign_key_list({table})") if fk["table"] == "messages"
        )
        old_foreign_keys = inbound()
        assert len(old_foreign_keys) == 4
        assert schema.ensure(store) == 20
        floors = store.read("SELECT min_reader_version, min_writer_version FROM engine_schema WHERE name = 'state'")[0]
        assert tuple(floors) == (19, 20)
        assert [tuple(row) for row in store.read("SELECT * FROM messages ORDER BY id")] == old_messages
        assert [tuple(row) for row in store.read(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'messages' ORDER BY name"
        )] == old_indexes
        assert len(old_indexes) == 12
        assert inbound() == old_foreign_keys
        rows = {row["id"]: dict(row) for row in store.read("SELECT * FROM sessions ORDER BY id")}
        for row in rows.values():
            for retired in ("parked_reason", "parked_generation", "parked_at", "idle_at",
                            "close_requested_at", "close_requested_by"):
                assert row[retired] is None
        assert rows["cc-active"]["live_state"] == "running"
        for sid, stamp in (("cc-idle", 40.0), ("cc-everyday", 50.0), ("cc-flagged", 60.0), ("cc-purged", 70.0)):
            assert rows[sid]["live_state"] == "stopped"
            assert rows[sid]["stop_act_generation"] == 1
            assert rows[sid]["last_activity_at"] == stamp
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET returned_why = 'session_deleted', rang_on = 'deleted' WHERE id = ?", (mid,))
            assert tx.execute("SELECT kind FROM messages WHERE id = ?", (away_id,)).fetchone()[0] == "away"
        room = Room.over(store)
        overlap = room.sessions_overlapping(55.0, 65.0)
        assert overlap["ok"], overlap
        assert "cc-flagged" in {row["id"] for row in overlap["items"]}
        for predicate, expected in (
            ("live_state = 'running' AND started_at <= 100", "idx_sessions_open_started_at"),
            ("live_state = 'stopped' AND last_activity_at >= 20", "idx_sessions_stopped_activity"),
        ):
            plan = " ".join(str(tuple(row)) for row in store.read(f"EXPLAIN QUERY PLAN SELECT * FROM sessions WHERE {predicate}"))
            assert expected in plan
            assert "SCAN sessions" not in plan
        with store.write("state") as tx:
            sent, created = messages.send_message(
                tx, kind="steer", key="proof:after-migration", to="cc-idle", body="Resume this migrated session.",
                sender="ses-primary", delivery="steer", env={}, now=75.0,
            )
            assert created and sent["state"] == "waiting"
        with store.write(resume_write_modules()) as tx:
            answer = sessions.next_generation(
                tx, session="cc-idle", expected_generation=1, boot_id="lifecycle-test-boot",
                binding_sha256=hashlib.sha256(b"next-binding").hexdigest(),
                preflight=_ok_preflight(_write_cfg(tmp_path)), now=80.0,
            )
        assert answer["generation"] == 2
        resumed = room.session("cc-idle", live=False)
        assert resumed["ok"], resumed
        assert resumed["data"]["live_state"] == "running"
        assert resumed["data"]["stop_act_generation"] is None


@pytest.mark.parametrize("purge_state", ["planned", "purged"])
def test_p9a_only_purged_refuses_generation_and_releases_uncovered_body(tmp_path, monkeypatch, purge_state):
    _setup_cgroup(tmp_path, monkeypatch, "oc-engine-retention")
    with _store() as store:
        with store.write("state") as tx:
            _seed(tx, "cc-target", live_state="stopped", stop_act_generation=1)
            mid = _message(tx, "proof:owed", "cc-target", state="passed",
                           passed_to="cc-target", passed_seq=1, generation=1, passed_at=20.0)
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, state, plan_notice_key, members_json) VALUES (?, 'claude', ?, ?, '[]')",
                ("cc-target", purge_state, "purge-proof"),
            )
        with store.write("state") as tx:
            assert messages.drop_body(tx, id=mid, env={}, now=30.0) is (purge_state == "purged")
        args = dict(session="cc-target", expected_generation=1, boot_id="lifecycle-test-boot",
                    binding_sha256=hashlib.sha256(b"next-binding").hexdigest(),
                    preflight=_ok_preflight(_write_cfg(tmp_path)), now=40.0)
        if purge_state == "purged":
            with pytest.raises(StateRefused) as caught:
                with store.write(resume_write_modules()) as tx:
                    sessions.next_generation(tx, **args)
            assert caught.value.code == "session_deleted"
        else:
            with store.write(resume_write_modules()) as tx:
                assert sessions.next_generation(tx, **args)["generation"] == 2


def test_p11a_standing_stand_down_preserves_tenure_and_holds_only_seat_mail():
    with _store() as store:
        with store.write("state") as tx:
            _primary(tx)
            _seed(tx, "cc-inbox", seat="role:inbox", seat_number=2, holds_seat=1)
            _message(tx, "proof:seat-ask", "role:inbox", kind="ask")
            _message(tx, "proof:seat-ring", "role:inbox", kind="ring")
        stand_down_standing_seat(
            store, seat="role:inbox", expected_holder="cc-inbox", caller="ses-primary", env={}, now=30.0,
        )
        room = Room.over(store)
        subject = room.session("cc-inbox", live=False)["data"]
        assert subject["live_state"] == "stopped"
        assert subject["ended_by_act"] is True
        assert subject["holds_seat"] is True
        assert room.stood_down(subject) is True
        with store.write("state") as tx:
            assert sessions.recovery_work(tx, "cc-inbox", now=40.0)["status"] == "none"
        assert "cc-inbox" not in {row["id"] for row in room.wake_candidates()["items"]}
        with store.write("state") as tx:
            _message(tx, "proof:direct", "cc-inbox")
            assert sessions.recovery_work(tx, "cc-inbox", now=40.0)["status"] == "due"
        assert "cc-inbox" in {row["id"] for row in room.wake_candidates()["items"]}
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'cc-inbox'")
            _seed(tx, "cc-inbox-next", seat="role:inbox", seat_number=3, holds_seat=1)
        assert room.stood_down(room.session("cc-inbox-next", live=False)["data"]) is False


def test_p12a_act_stop_and_seal_retire_only_f5_owned_pointers(tmp_path, monkeypatch):
    with _store() as store:
        with store.write("state") as tx:
            _primary(tx)
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:LP001]', 'full', 'open')")
            for sid, role in (
                ("cc-base", "base"),
                ("cc-worker-explicit", "worker"),
                ("cc-worker-rule-c", "worker"),
                ("cc-crashed", "base"),
                ("cc-live", "base"),
            ):
                _seed(tx, sid, role=role, program="[ap:LP001]")
            base = _message(tx, "base-gone:cc-base:1", "role:inbox", kind="ring", wake="gone:cc-base")
            deadline_explicit = _message(tx, "deadline:cc-worker-explicit:1", "role:inbox", kind="ring", wake="at:9999")
            deadline_rule_c = _message(tx, "deadline:cc-worker-rule-c:1", "role:inbox", kind="ring", wake="at:9999")
            crashed = _message(tx, "base-gone:cc-crashed:1", "role:inbox", kind="ring", wake="gone:cc-crashed")
            live = _message(tx, "base-gone:cc-live:1", "role:inbox", kind="ring", wake="gone:cc-live")
            _message(tx, "proof:worker-explicit-owed", "cc-worker-explicit", state="passed",
                     passed_to="cc-worker-explicit", passed_seq=1, passed_at=20.0, generation=1)
            _message(tx, "proof:worker-rule-c-owed", "cc-worker-rule-c", state="passed",
                     passed_to="cc-worker-rule-c", passed_seq=1, passed_at=20.0, generation=1)
        with store.write("supervision") as tx:
            for sid, head, pointer in (
                ("cc-base", base, "base_gone_id"),
                ("cc-worker-explicit", deadline_explicit, "deadline_id"),
                ("cc-worker-rule-c", deadline_rule_c, "deadline_id"),
                ("cc-crashed", crashed, "base_gone_id"),
                ("cc-live", live, "base_gone_id"),
            ):
                tx.execute(
                    f"INSERT INTO session_supervision(session, deadline_n, {pointer}) VALUES (?, ?, ?)",
                    (sid, 1 if pointer == "deadline_id" else 0, head),
                )
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(tx, session="cc-base", cause="act", by="ses-primary", env={}, now=30.0)
            sessions.mark_stopped(tx, session="cc-worker-explicit", cause="act", by="ses-primary", env={}, now=30.0)
        _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(tx, session="cc-worker-rule-c", cause="act", actor="job:oc-lifecycle", env={}, now=30.0)
        with store.write("state") as tx:
            sessions.mark_stopped(tx, session="cc-crashed", cause="gone", actor="job:oc-lifecycle", now=30.0)
        states = {row["id"]: (row["state"], row["returned_why"]) for row in store.read("SELECT * FROM messages")}
        assert states[base] == ("returned", "retired")
        assert states[deadline_explicit] == ("returned", "retired")
        assert states[deadline_rule_c] == ("waiting", None)
        assert states[crashed] == ("waiting", None)
        with store.write(seal_write_modules()) as tx:
            programs.seal(tx, id="[ap:LP001]", caller="ses-primary", env={}, now=40.0)
        states = {row["id"]: (row["state"], row["returned_why"]) for row in store.read("SELECT * FROM messages")}
        assert states[base] == ("returned", "retired")
        assert states[deadline_explicit] == ("returned", "retired")
        assert states[deadline_rule_c] == ("returned", "sealed")
        assert states[crashed] == ("returned", "sealed")
        assert states[live] == ("returned", "sealed")
        assert Room.over(store).session("cc-live", live=False)["data"]["live_state"] == "stopped"


def test_p12a_act_stop_retires_deadline_when_no_work_owed_and_keeps_it_when_owed(tmp_path, monkeypatch):
    """Rev 8 §11 (P24): explicit close retires deadline_id even when owed; job:oc-lifecycle Rule C keeps it iff owed."""
    with _store() as store:
        with store.write("state") as tx:
            _primary(tx)
            _seed(tx, "cc-unowed-explicit", role="worker")
            _seed(tx, "cc-unowed-rule-c", role="worker")
            _seed(tx, "cc-owed-explicit", role="worker")
            _seed(tx, "cc-owed-rule-c", role="worker")
            _seed(tx, "cc-gone-unowed", role="worker")
            dl_unowed_exp = _message(tx, "deadline:cc-unowed-explicit:1", "role:inbox", kind="ring", wake="at:9999")
            dl_unowed_rc = _message(tx, "deadline:cc-unowed-rule-c:1", "role:inbox", kind="ring", wake="at:9999")
            dl_owed_exp = _message(tx, "deadline:cc-owed-explicit:1", "role:inbox", kind="ring", wake="at:9999")
            dl_owed_rc = _message(tx, "deadline:cc-owed-rule-c:1", "role:inbox", kind="ring", wake="at:9999")
            dl_gone = _message(tx, "deadline:cc-gone-unowed:1", "role:inbox", kind="ring", wake="at:9999")
            for sid in ("cc-owed-explicit", "cc-owed-rule-c"):
                _message(
                    tx,
                    f"proof:owed-input:{sid}",
                    sid,
                    state="passed",
                    passed_to=sid,
                    passed_seq=1,
                    passed_at=20.0,
                    generation=1,
                )
        with store.write("supervision") as tx:
            for sid, head in (
                ("cc-unowed-explicit", dl_unowed_exp),
                ("cc-unowed-rule-c", dl_unowed_rc),
                ("cc-owed-explicit", dl_owed_exp),
                ("cc-owed-rule-c", dl_owed_rc),
                ("cc-gone-unowed", dl_gone),
            ):
                tx.execute(
                    "INSERT INTO session_supervision(session, deadline_n, deadline_id) VALUES (?, 1, ?)",
                    (sid, head),
                )
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(tx, session="cc-unowed-explicit", cause="act", by="ses-primary", env={}, now=30.0)
            sessions.mark_stopped(tx, session="cc-owed-explicit", cause="act", by="ses-primary", env={}, now=30.0)
        _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(tx, session="cc-unowed-rule-c", cause="act", actor="job:oc-lifecycle", env={}, now=30.0)
            sessions.mark_stopped(tx, session="cc-owed-rule-c", cause="act", actor="job:oc-lifecycle", env={}, now=30.0)
        with store.write("state") as tx:
            sessions.mark_stopped(tx, session="cc-gone-unowed", cause="gone", actor="job:oc-lifecycle", now=30.0)
        states = {row["id"]: (row["state"], row["returned_why"]) for row in store.read("SELECT * FROM messages")}
        assert states[dl_unowed_exp] == ("returned", "retired")
        assert states[dl_unowed_rc] == ("returned", "retired")
        assert states[dl_owed_exp] == ("returned", "retired")
        assert states[dl_owed_rc] == ("waiting", None)
        assert states[dl_gone] == ("waiting", None)


def test_p24_explicit_close_retires_deadline_while_rule_c_keeps_single_shot_and_crash_intact(tmp_path, monkeypatch):
    """P24 ([ap:40QKKD] rev 8 §11): explicit close retires deadline_id even when owes_work is true (including after Rule C)."""
    with _store() as store:
        with store.write("state") as tx:
            _primary(tx)
            for sid in ("w-explicit", "w-explicit-app", "w-rule-c", "w-crashed"):
                _seed(tx, sid, role="worker")
                _message(
                    tx,
                    f"p24:work:{sid}",
                    sid,
                    state="passed",
                    passed_to=sid,
                    passed_seq=1,
                    passed_at=20.0,
                    generation=1,
                )
            d_exp = _message(tx, "deadline:w-explicit:1", "role:inbox", kind="ring", wake="at:9999")
            d_app = _message(tx, "deadline:w-explicit-app:1", "role:inbox", kind="ring", wake="at:9999")
            d_rc = _message(tx, "deadline:w-rule-c:1", "role:inbox", kind="ring", wake="at:9999")
            d_crash = _message(tx, "deadline:w-crashed:1", "role:inbox", kind="ring", wake="at:9999")
        with store.write("supervision") as tx:
            for sid, head in (
                ("w-explicit", d_exp),
                ("w-explicit-app", d_app),
                ("w-rule-c", d_rc),
                ("w-crashed", d_crash),
            ):
                tx.execute(
                    "INSERT INTO session_supervision(session, deadline_n, deadline_id) VALUES (?, 1, ?)",
                    (sid, head),
                )

        def expected_act(tx, result, sid, actor, at, changed):
            receipt = Room.over(store).stop_receipt(result["stop_id"], tx=tx)["data"]
            assert (receipt["session_id"], receipt["actor"], receipt["recorded_at"], receipt["finish_mode"]) == (
                sid, actor, at, "immediate",
            )
            return {
                "session": sid, "changed": changed, "status": "stopped" if changed else "already_stopped",
                "explicit_closed": None, "explicit_close_recorded": False,
                "stop_id": receipt["stop_id"], "finish_mode": "immediate", "stop_receipt": receipt,
            }

        # 1. Explicit close retires deadline_id despite owed work; a repeat adds only its new receipt.
        with store.write(park_write_modules()) as tx:
            assert sessions.owes_work(tx, "w-explicit") is True
            res1 = sessions.mark_stopped(tx, session="w-explicit", cause="act", by="ses-primary", env={}, now=30.0)
            assert res1 == expected_act(tx, res1, "w-explicit", "ses-primary", 30.0, True)
            changes_before = tx.execute("SELECT total_changes()").fetchone()[0]
            session_before = dict(tx.execute("SELECT * FROM sessions WHERE id = 'w-explicit'").fetchone())
            res2 = sessions.mark_stopped(tx, session="w-explicit", cause="act", by="ses-primary", env={}, now=31.0)
            assert res2 == expected_act(tx, res2, "w-explicit", "ses-primary", 31.0, False)
            assert res2["stop_id"] != res1["stop_id"]
            assert tx.execute("SELECT total_changes()").fetchone()[0] == changes_before + 1
            assert dict(tx.execute("SELECT * FROM sessions WHERE id = 'w-explicit'").fetchone()) == session_before

        # 2. Explicit close via attested App Close also retires deadline_id immediately despite owes_work == True.
        _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
        with store.write(park_write_modules()) as tx:
            res_app = sessions.mark_stopped(
                tx, session="w-explicit-app", cause="act", actor="app:oc-manager-app", door="app:close", env={}, now=30.0
            )
            assert res_app == expected_act(tx, res_app, "w-explicit-app", "app:oc-manager-app", 30.0, True)

        # 3. Rule C idle stop via attested job:oc-lifecycle keeps single-shot deadline_id waiting while owes_work == True.
        _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")
        with store.write(park_write_modules()) as tx:
            assert sessions.owes_work(tx, "w-rule-c") is True
            res_rc = sessions.mark_stopped(tx, session="w-rule-c", cause="act", actor="job:oc-lifecycle", env={}, now=35.0)
            assert res_rc == expected_act(tx, res_rc, "w-rule-c", "job:oc-lifecycle", 35.0, True)

        # 4. Crash reconciliation (cause='gone') keeps deadline_id waiting.
        with store.write("state") as tx:
            sessions.mark_stopped(tx, session="w-crashed", cause="gone", actor="job:oc-lifecycle", now=35.0)

        states = {row["id"]: (row["state"], row["returned_why"]) for row in store.read("SELECT * FROM messages")}
        assert states[d_exp] == ("returned", "retired")
        assert states[d_app] == ("returned", "retired")
        assert states[d_rc] == ("waiting", None)
        assert states[d_crash] == ("waiting", None)

        # 5. Later explicit close on already-Rule-C-stopped w-rule-c returns already_stopped AND retires waiting deadline_id,
        #    and a subsequent repeat adds only its new receipt.
        with store.write(park_write_modules()) as tx:
            res_after = sessions.mark_stopped(tx, session="w-rule-c", cause="act", by="ses-primary", env={}, now=40.0)
            assert res_after == expected_act(tx, res_after, "w-rule-c", "ses-primary", 40.0, False)
            changes_after = tx.execute("SELECT total_changes()").fetchone()[0]
            res_repeat = sessions.mark_stopped(tx, session="w-rule-c", cause="act", by="ses-primary", env={}, now=41.0)
            assert res_repeat == expected_act(tx, res_repeat, "w-rule-c", "ses-primary", 41.0, False)
            assert res_repeat["stop_id"] != res_after["stop_id"]
            assert tx.execute("SELECT total_changes()").fetchone()[0] == changes_after + 1

        states2 = {row["id"]: (row["state"], row["returned_why"]) for row in store.read("SELECT * FROM messages")}
        assert states2[d_rc] == ("returned", "retired")
        assert states2[d_crash] == ("waiting", None)


def test_stop_act_opencode_core_cause_and_admitting_mark_running():
    """Defect A ([ap:MTAN2E] rev 2): OpenCode stop_act_generation=0 survives reconcile and clears on admitting mark_running."""
    with _store() as store:
        with store.write("state") as tx:
            _primary(tx)
            _seed(tx, "ses-act", engine="opencode", role="worker", last_activity_at=10.0)
            _seed(tx, "ses-gone", engine="opencode", role="worker", last_activity_at=10.0)
            _seed(tx, "ses-from-stopped", engine="opencode", role="worker", last_activity_at=10.0)
            _seed(tx, "ses-ordinary", engine="opencode", role="worker", last_activity_at=10.0)

        # 1. cause='act' writes stop_act_generation=0; cause='gone' leaves it NULL.
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(tx, session="ses-act", cause="act", by="ses-primary", env={}, now=20.0)
            sessions.mark_stopped(tx, session="ses-from-stopped", cause="act", by="ses-primary", env={}, now=20.0)
        with store.write("state") as tx:
            sessions.mark_stopped(tx, session="ses-gone", cause="gone", actor="job:oc-lifecycle", now=20.0)

        room = Room.over(store)
        d_act = room.session("ses-act", live=False)["data"]
        d_gone = room.session("ses-gone", live=False)["data"]
        assert (d_act["live_state"], d_act["stop_act_generation"], d_act["ended_by_act"]) == ("stopped", 0, True)
        assert (d_gone["live_state"], d_gone["stop_act_generation"], d_gone["ended_by_act"]) == ("stopped", None, False)

        # 2. mark_running(reconcile=True) preserves stop_act_generation=0 and ended_by_act=True.
        with store.write("state") as tx:
            rec = sessions.mark_running(tx, session="ses-act", actor="job:oc-lifecycle", reconcile=True, now=25.0)
        assert rec == {"session": "ses-act", "changed": True}
        d_rec = room.session("ses-act", live=False)["data"]
        assert (d_rec["live_state"], d_rec["stop_act_generation"], d_rec["ended_by_act"]) == ("running", 0, True)

        # 3. Admitting mark_running(reconcile=False) clears stop_act_generation=NULL from reconciled-running AND from stopped.
        with store.write(resume_write_modules()) as tx:
            admit_rec = sessions.mark_running(tx, session="ses-act", actor="engine", reconcile=False, now=30.0)
            admit_stp = sessions.mark_running(tx, session="ses-from-stopped", actor="engine", reconcile=False, now=31.0)
            admit_ord = sessions.mark_running(tx, session="ses-ordinary", actor="engine", reconcile=False, now=32.0)
        assert admit_rec == {"session": "ses-act", "changed": True}
        assert admit_stp == {"session": "ses-from-stopped", "changed": True}
        assert admit_ord == {"session": "ses-ordinary", "changed": False}
        d_cleared = room.session("ses-act", live=False)["data"]
        d_stp_cleared = room.session("ses-from-stopped", live=False)["data"]
        assert (d_cleared["live_state"], d_cleared["stop_act_generation"], d_cleared["ended_by_act"]) == ("running", None, False)
        assert d_cleared["last_activity_at"] == 30.0
        assert (d_stp_cleared["live_state"], d_stp_cleared["stop_act_generation"], d_stp_cleared["ended_by_act"]) == ("running", None, False)
        assert d_stp_cleared["last_activity_at"] == 31.0


def test_stop_act_opencode_explicit_seat_resume_admits_reconciled_running_only():
    """Defect A ([ap:MTAN2E] rev 2): oc_seat.resume_session admits reconciled-running ended_by_act OpenCode rows only."""
    import oc_backend
    import oc_seat

    with _store() as store:
        with store.write("state") as tx:
            _primary(tx)
            _seed(tx, "ses-reconciled-act", engine="opencode", role="worker", last_activity_at=10.0)
            _seed(tx, "ses-ordinary-running", engine="opencode", role="worker", last_activity_at=10.0)
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(tx, session="ses-reconciled-act", cause="act", by="ses-primary", env={}, now=20.0)
        with store.write("state") as tx:
            sessions.mark_running(tx, session="ses-reconciled-act", actor="job:oc-lifecycle", reconcile=True, now=25.0)

        room = Room.over(store)
        pri_env = {"OPENCODE_SESSION_ID": "ses-primary"}

        resumed = oc_seat.resume_session("ses-reconciled-act", store=store, room=room, env=pri_env)
        assert resumed["session"] == "ses-reconciled-act"
        assert resumed["engine"] == "opencode"
        assert resumed["live_state"] == "running"
        assert resumed["changed"] is True
        after = room.session("ses-reconciled-act", live=False)["data"]
        assert (after["live_state"], after["stop_act_generation"], after["ended_by_act"]) == ("running", None, False)

        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.resume_session("ses-ordinary-running", store=store, room=room, env=pri_env)
        assert exc.value.code == "not_offered"


def test_step_19_opencode_stop_act_backfill_and_floors_19_19(tmp_path, monkeypatch):
    """Defect A ([ap:MTAN2E] rev 2): state step 19 backfills stopped OpenCode rows to 0 and commits floors 19/19."""
    from engine import store as store_module
    from engine.store import StaleBuildError

    db_path = tmp_path / "step19_upgrade.sqlite3"
    with Store.open(db_path, create=True) as store:
        # Build genuine v18 store (Part C explicit_closed + stop-path session_stop_receipts, floors 18/17).
        assert store.schema("state", schema.STATE_SCHEMA[:18], min_writer_version=18, min_reader_version=17) == 18
        for owner in (alloc_schema, login_schema, operations_schema, purge_schema, supervision_schema):
            owner.ensure(store)
        with store.write("state") as tx:
            _primary(tx)
            _seed(tx, "ses-oc-stopped-closed", engine="opencode", live_state="stopped", stop_act_generation=None, explicit_closed=1)
            _seed(tx, "ses-oc-stopped-plain", engine="opencode", live_state="stopped", stop_act_generation=None)
            _seed(tx, "ses-oc-running", engine="opencode", live_state="running", stop_act_generation=None)
            _seed(tx, "cc-stopped-act", engine="claude", generation=2, live_state="stopped", stop_act_generation=2)
            _seed(tx, "cc-stopped-crash", engine="claude", generation=2, live_state="stopped", stop_act_generation=None)
            _seed(tx, "agy-stopped-act", engine="antigravity", generation=3, live_state="stopped", stop_act_generation=3)
            _seed(tx, "cc-running", engine="claude", generation=1, live_state="running", stop_act_generation=None)
            _seed(tx, "agy-running", engine="antigravity", generation=1, live_state="running", stop_act_generation=None)
            tx.execute(
                """INSERT INTO session_stop_receipts (
                    stop_id, session_id, engine, generation, intent_kind, actor, entry_point,
                    recorded_at, finish_mode
                ) VALUES ('stop-v18-keep', 'ses-oc-stopped-closed', 'opencode', NULL,
                          'core_act', 'ses-primary', 'oc_seat.stop_session', 50.0, 'immediate')"""
            )
        cols_before = [tuple(r) for r in store.read("PRAGMA table_xinfo(sessions)")]
        prog_before = [tuple(r) for r in store.read("PRAGMA table_xinfo(programs)")]
        idx_before = [tuple(r) for r in store.read(
            "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'index' ORDER BY name"
        )]

        assert schema.ensure(store) == 20
        assert tuple(store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = 'state'"
        )[0]) == (20, 20, 19)
        assert store.read("PRAGMA foreign_keys")[0][0] == 1
        assert store.read("PRAGMA integrity_check")[0][0] == "ok"
        assert [tuple(r) for r in store.read("PRAGMA table_xinfo(sessions)")] == cols_before
        prog_after = [tuple(r) for r in store.read("PRAGMA table_xinfo(programs)")]
        assert len(prog_after) == 23
        assert prog_after[:-1] == prog_before
        assert prog_after[-1] == (22, "folder_name", "TEXT", 0, None, 0, 0)
        assert [tuple(r) for r in store.read(
            "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'index' ORDER BY name"
        )] == sorted(idx_before + [(
            "idx_programs_folder_name",
            "programs",
            "CREATE UNIQUE INDEX idx_programs_folder_name ON programs(folder_name) WHERE folder_name IS NOT NULL",
        )])
        receipts = store.read("SELECT stop_id, session_id FROM session_stop_receipts")
        assert [(r["stop_id"], r["session_id"]) for r in receipts] == [("stop-v18-keep", "ses-oc-stopped-closed")]

        rows = {
            r["id"]: (r["live_state"], r["stop_act_generation"], r["explicit_closed"])
            for r in store.read("SELECT id, live_state, stop_act_generation, explicit_closed FROM sessions")
        }
        assert rows["ses-oc-stopped-closed"] == ("stopped", 0, 1)
        assert rows["ses-oc-stopped-plain"] == ("stopped", 0, None)
        assert rows["ses-oc-running"] == ("running", None, None)
        assert rows["cc-stopped-act"] == ("stopped", 2, None)
        assert rows["cc-stopped-crash"] == ("stopped", None, None)
        assert rows["agy-stopped-act"] == ("stopped", 3, None)
        assert rows["cc-running"] == ("running", None, None)
        assert rows["agy-running"] == ("running", None, None)

        room = Room.over(store)
        assert room.session("ses-oc-stopped-closed", live=False)["data"]["ended_by_act"] is True
        assert room.session("ses-oc-stopped-plain", live=False)["data"]["ended_by_act"] is True
        assert room.session("ses-oc-running", live=False)["data"]["ended_by_act"] is False

        changes = store.read("SELECT total_changes()")[0][0]
        assert schema.ensure(store) == 20
        assert store.read("SELECT total_changes()")[0][0] == changes

    # Pinned v18 reader and writer are both refused by floors 19/19.
    monkeypatch.setitem(store_module.SCHEMA_CODE_VERSIONS, "state", (18, "kept"))
    with pytest.raises(StaleBuildError) as reader_exc:
        Store.reader(db_path, raise_on_stale=True)
    assert (reader_exc.value.schema_name, reader_exc.value.disk_floor, reader_exc.value.code_version, reader_exc.value.floor_kind) == (
        "state", 19, 18, "reader",
    )
    with pytest.raises(StaleBuildError) as writer_exc:
        Store.open(db_path)
    assert (writer_exc.value.schema_name, writer_exc.value.disk_floor, writer_exc.value.code_version) == (
        "state", 20, 18,
    )
