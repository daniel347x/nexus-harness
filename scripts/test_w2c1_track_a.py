"""W2-C Chain 1 Track A: the live-cutover and worker-handoff closure, contract 8VYPIQ rev 2.

These are Track A's own regression checks (WO-1 · pre-write validation and consumer fencing, WO-2 · the real
production census and apply gates, WO-3 · real Desk wake fidelity, WO-4 · uncertain-attempt scheduling and Strand
native ids, WO-6A · the Cohort-1 half of the Desk history contract). Every external observation is injected through
the same seams the immutable acceptance files use: `unit_reader(scope)`, `resident_reader()`,
`runtime_inventories`, `caller_witnesses`, a synthetic process root and a doubled Door. No production module is
faked, and nothing here touches a live service, the live store or a native endpoint.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import importlib
import json
import os
import re
import shlex

import pytest

from engine.door import Native
from engine.msg import Mail, MailWorker
from engine.room import Room
from test_w2c_census_witness import (
    TARGET, census_kwargs, closed_census, cutover_api, cutover_world, data, flip_kwargs, flip_pair,
    process, proc_fence, seed_callers,
)
from test_w2c_cohort_import_flip import write_json
from test_w2c_store_retirement import (
    PROGRAM, RETIRED, SESSIONS, T0, InterruptedCutover, rows, seed_delivery, snapshot,
)


class RecordingDoor:
    """The native boundary, doubled: every mint, send and look is counted and nothing leaves the process."""

    def __init__(self):
        self.minted = 0
        self.sent = 0
        self.looks = 0
        self.receipts = {}

    def mint_id(self, session):
        self.minted += 1
        return f"msg_minted_{self.minted}"

    def once_per_id(self, session):
        return session.startswith("ses_")

    def send_prepared(self, session, body, *, message_id, when, stamp=None, mail_meta=None, resume=False):
        self.sent += 1
        result = Native("delivered", "An in-process receipt", body, consumed_state="unknown")
        self.receipts[message_id] = result
        return result

    def look(self, session, message_id):
        self.looks += 1
        return self.receipts.get(message_id)


def blocked_exception():
    return importlib.import_module("engine.msg").CutoverBlocked


def message_map(store):
    return {row["key"]: row for row in rows(store, "SELECT * FROM msg_messages ORDER BY id")}


def attempts_of(store, message_id):
    return rows(store, "SELECT * FROM msg_attempts WHERE message = ? ORDER BY n", (message_id,))


def ledger(entries, wakes):
    return {"version": 1, "entries": entries, "wakes": wakes}


def strand_entry(*, at, noted, session, status, wake):
    return {"at": at, "noted": noted, "cause": "lost_job", "session": session, "status": status, "wake": wake}


def assert_blocked_with_no_changes(api, world, exception):
    """One import attempt that must raise before any write, leaving the whole store byte-identical."""
    before, changes = snapshot(world.store), world.store.db.total_changes
    with pytest.raises(exception):
        api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world))
    assert snapshot(world.store) == before
    assert world.store.db.total_changes == changes
    assert flip_pair(world.store) == (0, "pre_cutover")
    assert not world.timers_disabled


# ---------------------------------------------------------------------------- WO-1 · validation and fencing

def test_wo1_prewrite_validation_zero_changes_on_bad_strand_ask_or_wake(tmp_path, monkeypatch):
    api = cutover_api()
    exception = blocked_exception()
    with cutover_world(tmp_path, monkeypatch, "bad-strand") as world:
        # A non-pending (already woken) entry with no clock is still a ledger entry the flip must refuse.
        write_json(world.dirs["strands_dir"] / "ledger.json", ledger(
            {"job-null-at": strand_entry(at=None, noted=T0 - 10, session=SESSIONS["opencode"],
                                         status="woken", wake="msg_done")},
            {"msg_done": {"text": "An already delivered notice.", "status": "delivered"}}))
        assert_blocked_with_no_changes(api, world, exception)

    with cutover_world(tmp_path, monkeypatch, "bad-session") as world:
        write_json(world.dirs["strands_dir"] / "ledger.json", ledger(
            {"job-no-session": strand_entry(at=T0 - 10, noted=T0 - 9, session="",
                                            status="found", wake="msg_live")},
            {"msg_live": {"text": "A pending notice.", "status": "pending"}}))
        assert_blocked_with_no_changes(api, world, exception)

    with cutover_world(tmp_path, monkeypatch, "bad-ask") as world:
        write_json(world.dirs["ask_dir"] / "bad.json", {
            "mid": "msg_bad_ask", "sid": SESSIONS["claude"], "question": "An unanswered question.",
            "sent_at": "not a clock", "state": "delivered"})
        assert_blocked_with_no_changes(api, world, exception)

    with cutover_world(tmp_path, monkeypatch, "bad-target") as world:
        # No steer line, no program on the timer, no AP core in the stem, no handle in the body: no target.
        (world.dirs["desk_wakes_dir"] / "targetless.txt").write_text(
            "A wake whose body names no handle at all.", encoding="utf-8")
        world.units.scopes["user"]["timers"] = [{
            "unit": "desk-wake-targetless.timer", "active": "inactive", "sub": "dead", "enabled": True,
            "next_elapse": T0 + 3600, "last_elapse": None}]
        assert_blocked_with_no_changes(api, world, exception)

    with cutover_world(tmp_path, monkeypatch, "bad-schedule") as world:
        (world.dirs["desk_wakes_dir"] / "W2C001-bare.txt").write_text(
            "A wake that names its program but never its deadline.", encoding="utf-8")
        world.units.scopes["user"]["timers"] = [{
            "unit": "desk-wake-W2C001-bare.timer", "active": "inactive", "sub": "dead", "enabled": True,
            "next_elapse": None, "on_calendar": None, "last_elapse": None, "program": PROGRAM}]
        assert_blocked_with_no_changes(api, world, exception)


def test_wo1_consumers_fenced_during_interrupted_cutover_and_unblocked_on_fresh_or_live(tmp_path, monkeypatch):
    api = cutover_api()
    with cutover_world(tmp_path, monkeypatch, "fenced") as world:
        world.mail.send(key="fenced-pending", kind="steer", sender=f"session:{SESSIONS['claude']}",
                        recipient=f"program:{PROGRAM}", program=PROGRAM,
                        body="A due row that must not move while the import is unfinished.",
                        authority="manager", sender_actor="manager", sender_class="standing_role",
                        author_kind="agent_steer")
        original = world.store._run
        reached = []

        def interrupted_drop(sql, args=()):
            words = sql.upper().replace('"', "").split()
            if words[:2] == ["DROP", "TABLE"] and any(
                    re.search(rf"\b{table}\b", sql, re.IGNORECASE) for table in RETIRED):
                reached.append(True)
                raise InterruptedCutover("Track A: the flip did not commit")
            return original(sql, args)

        with monkeypatch.context() as patch:
            patch.setattr(world.store, "_run", interrupted_drop)
            with pytest.raises(InterruptedCutover):
                api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world))
        assert reached
        assert world.mail.cutover_in_progress() is True

        from test_w2a_worker_crash import Facts
        door = RecordingDoor()
        mail = Mail(world.store, world.seats, meta=Facts("opencode", sid=SESSIONS["opencode"], store=world.store),
                    door=door, clock=world.clock)
        worker = MailWorker(world.store, "opencode", mail=mail, door=door, clock=world.clock)
        before, changes = snapshot(world.store), world.store.db.total_changes
        assert mail.step()["fenced"] == "cutover_in_progress" and mail.step()["launched"] == []
        assert worker.take() is None
        assert worker.look({"id": 1})["outcome"] == "fenced"
        assert worker.deliver({"id": 1})["outcome"] == "fenced"
        pass_report = worker.run_once()
        assert pass_report["fenced"] == "cutover_in_progress"
        assert (pass_report["looked"], pass_report["taken"], pass_report["delivered"]) == (0, 0, 0)
        assert door.sent == door.minted == door.looks == 0
        assert snapshot(world.store) == before
        assert world.store.db.total_changes == changes

        # The retry commits the atomic live flip; every consumer proceeds again.
        with world.store.write("msg") as tx:
            tx.execute("DELETE FROM msg_messages WHERE key = 'fenced-pending'")
        result = data(api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world)))
        assert result["phase"] == "live" and flip_pair(world.store) == (1, "live")
        assert world.mail.cutover_in_progress() is False
        assert "fenced" not in world.mail.step()
        assert "fenced" not in worker.run_once()

    with cutover_world(tmp_path, monkeypatch, "fresh") as world:
        # A fresh store carries only cutover_state=(0,'pre_cutover'): no phase row, so never fenced.
        assert world.mail.cutover_in_progress() is False
        assert "fenced" not in world.mail.step()


# ---------------------------------------------------------------------------- WO-2 · the production census and gates

def test_wo2_default_3_runtime_fail_closed_room_pagination_closed_callers_witness_fields_and_timers(
        tmp_path, monkeypatch):
    api = cutover_api()
    with cutover_world(tmp_path, monkeypatch, "census-gates") as world:
        seed_callers(world)
        closed_census(api, world)

        # 1) A runtime inventory that is missing or unreadable is never an empty one.
        body = data(api.run_cutover_census(
            world.store, **{**census_kwargs(world), "runtime_inventories": {}}))
        assert body["ok"] is False
        assert {blocker.get("runtime") for blocker in body["blockers"]} >= set(SESSIONS)
        broken = {runtime: {"ok": False, "live": [], "resumable": []} for runtime in SESSIONS}
        body = data(api.run_cutover_census(
            world.store, **{**census_kwargs(world), "runtime_inventories": broken}))
        assert body["ok"] is False
        assert {blocker.get("runtime") for blocker in body["blockers"]} >= set(SESSIONS)
        assert data(api.run_cutover_census(
            world.store, **{**census_kwargs(world), "runtime_inventories": None}))["ok"] is False

        # 2) A dormant `closed` caller is still a caller: without its witness the census blocks.
        saved = world.witnesses.pop(SESSIONS["antigravity"])
        body = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert any(row["session"] == SESSIONS["antigravity"] for row in body["callers_untransitioned"])
        world.witnesses[SESSIONS["antigravity"]] = saved

        # 3) A witness must carry the generation and input id the inventory supplies.
        generation = world.witnesses[SESSIONS["claude"]].pop("generation")
        body = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert any("generation" in row["reason"] for row in body["callers_untransitioned"])
        world.witnesses[SESSIONS["claude"]]["generation"] = generation
        input_id = world.witnesses[SESSIONS["claude"]].pop("input_id")
        body = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert any("input_id" in row["reason"] for row in body["callers_untransitioned"])
        world.witnesses[SESSIONS["claude"]]["input_id"] = input_id
        closed_census(api, world)

        # 4) Program Core is read to its last page, and a caller only there is still required.
        late = "cc-99999999-2222-4333-8444-555555555555"

        def paged_sessions(self, *, limit=20, cursor=None, **kwargs):
            if cursor is None:
                return {"ok": True, "items": [{"id": SESSIONS["claude"], "state": "open"}],
                        "has_more": True, "next_cursor": "page-2", "coverage": {}}
            return {"ok": True, "items": [{"id": late, "state": "open"}],
                    "has_more": False, "next_cursor": None, "coverage": {}}

        def empty_programs(self, *, limit=20, cursor=None, **kwargs):
            return {"ok": True, "items": [], "has_more": False, "next_cursor": None, "coverage": {}}

        with monkeypatch.context() as patch:
            patch.setattr(Room, "sessions", paged_sessions)
            patch.setattr(Room, "programs", empty_programs)
            body = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert any(row["session"] == late for row in body["callers_untransitioned"])

        def stalled_sessions(self, *, limit=20, cursor=None, **kwargs):
            return {"ok": True, "items": [], "has_more": True, "next_cursor": "same", "coverage": {}}

        with monkeypatch.context() as patch:
            patch.setattr(Room, "sessions", stalled_sessions)
            patch.setattr(Room, "programs", empty_programs)
            body = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert any(blocker.get("error") == "pagination cursor stalled" for blocker in body["blockers"])

        def silent_sessions(self, *, limit=20, cursor=None, **kwargs):
            return {"ok": True, "items": [], "has_more": False, "next_cursor": None,
                    "coverage": {"opencode": {"state": "silent"}}}

        with monkeypatch.context() as patch:
            patch.setattr(Room, "sessions", silent_sessions)
            patch.setattr(Room, "programs", empty_programs)
            body = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert any(blocker.get("kind") == "program_core_unreadable" for blocker in body["blockers"])

        # 5) An active Engine send-driver timer is a live sender, in both unit and timer listings.
        world.units.scopes["system"]["timers"] = [
            {"unit": "oc-strands.timer", "active": "waiting", "sub": "waiting"},
            {"unit": "oc-desk-sweep.timer", "active": "active", "sub": "waiting"},
        ]
        body = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert {"oc-strands.timer", "oc-desk-sweep.timer"} <= set(body["units_blocking"])
        world.units.scopes["system"]["timers"] = []
        world.units.scopes["user"]["units"] = [
            {"unit": "oc-archive-daily.timer", "active": "active", "sub": "waiting"},
        ]
        body = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert "oc-archive-daily.timer" in body["units_blocking"]
        world.units.scopes["user"]["units"] = []
        closed_census(api, world)

        parsed = api._parse_timer_lines(
            "Fri 2027-01-15 08:00:00 UTC  9h left  Thu 2027-01-15 07:00:00 UTC  1s ago  "
            "oc-strands.timer  oc-strands.service\n")
        assert parsed[0]["unit"] == "oc-strands.timer"
        assert parsed[0]["next_elapse"] == datetime(2027, 1, 15, 8, tzinfo=timezone.utc).timestamp()


def test_wo2_attested_replacement_keeper_reconciled_and_rogue_keeper_blocked(tmp_path, monkeypatch):
    api = cutover_api()
    keeper = ["/usr/bin/python3",
              f"/var/lib/opencode-companion/runtime/opencode-companion/{TARGET}/scripts/oc_engine.py"]
    older = ["/usr/bin/python3",
             f"/var/lib/opencode-companion/runtime/opencode-companion/{'0' * 40}/scripts/oc_engine.py"]
    with cutover_world(tmp_path, monkeypatch, "keeper") as world:
        residents = deepcopy(world.residents)
        residents["oc-engine.service"] = {"loaded_commit": TARGET, "commit": TARGET, "installed": True,
                                          "main_pid": 41100, "start_ticks": 100}
        world.residents = residents
        attested = process(world, 41100, comm="python3", argv=keeper, ppid=1,
                           cgroup="/system.slice/oc-engine.service", start_ticks=100)
        with proc_fence(monkeypatch, world, [attested]) as descriptor_reads:
            body = data(closed_census(api, world))
        assert descriptor_reads == []
        assert body["proc_blocking"] == []
        assert data(api.run_cutover_census(world.store, **census_kwargs(world)))["ok"] is True

        process(world, 41101, comm="python3", argv=older, ppid=1,
                cgroup="/system.slice/oc-engine-old.service", start_ticks=101)
        body = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert body["ok"] is False and 41101 in {row["pid"] for row in body["proc_blocking"]}

        process(world, 41102, comm="python3", argv=["/usr/bin/python3", "/opt/scratch/oc_engine.py"],
                ppid=1, cgroup="/system.slice/oc-engine-scratch.service", start_ticks=102)
        body = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert 41102 in {row["pid"] for row in body["proc_blocking"]}
        assert 41100 not in {row["pid"] for row in body["proc_blocking"]}


def test_wo2_installed_mail_services_and_apply_gates(tmp_path, monkeypatch):
    api = cutover_api()
    exception = blocked_exception()
    launcher = api._canonical_launcher()
    unit_dir = tmp_path / "installed-units"
    unit_dir.mkdir()
    for name in api.REQUIRED_MAIL_SERVICES:
        (unit_dir / name).write_text(
            "[Service]\nExecStart=/bin/bash " + launcher + " mail_worker --runtime claude\n", encoding="utf-8")
    with cutover_world(tmp_path, monkeypatch, "units") as world:
        records = api._default_resident_reader(world.store, systemd_unit_dir=unit_dir)
        for name in api.REQUIRED_MAIL_SERVICES:
            assert records[name]["installed"] is True
            assert records[name]["launcher"] == launcher
            assert records[name]["unit_path"] == str(unit_dir / name)
        # The real ``scripts/systemd`` templates do not satisfy the attestation: the installed units must.
        (unit_dir / "oc-mail-claude.service").write_text(
            "[Service]\nExecStart=/bin/bash /tmp/older/scripts/oc.sh mail_worker --runtime claude\n",
            encoding="utf-8")
        (unit_dir / "oc-mail-opencode.service").unlink()
        records = api._default_resident_reader(world.store, systemd_unit_dir=unit_dir)
        _, blockers = api._attest_residents(lambda: records, TARGET)
        kinds = {(row["kind"], row.get("resident")) for row in blockers}
        assert ("mail_service_launcher", "oc-mail-claude.service") in kinds
        assert ("mail_service_missing", "oc-mail-opencode.service") in kinds
        _, blockers = api._attest_residents(lambda: {}, TARGET)
        assert {row["resident"] for row in blockers if row["kind"] == "mail_service_missing"} == set(
            api.REQUIRED_MAIL_SERVICES)

        import oc_room
        before, changes = snapshot(world.store), world.store.db.total_changes
        assert oc_room.main(["mail-import-cutover", "--apply", "--json"]) == 4
        assert snapshot(world.store) == before and world.store.db.total_changes == changes
        with pytest.raises(exception):
            api.import_and_flip(world.store, dry_run=False,
                                **{**flip_kwargs(api, world), "target_commit": None})
        assert snapshot(world.store) == before and world.store.db.total_changes == changes

        clean = closed_census(api, world)
        base = {**flip_kwargs(api, world), "census_report": clean}
        for proof in ({"passed": True},
                      {"passed": True, "deployed_version": "2.4.5", "captured_at": None, "receipt": "r"},
                      {"passed": True, "deployed_version": "", "captured_at": T0, "receipt": "r"},
                      {"passed": True, "deployed_version": "2.4.5", "captured_at": T0, "receipt": ""}):
            with pytest.raises(exception):
                api.import_and_flip(world.store, dry_run=False, **{**base, "opencode_proof": proof})
        assert snapshot(world.store) == before and world.store.db.total_changes == changes

        # A new sender after an earlier clean report is caught by the live census under the cutover locks.
        process(world, 41200, comm="python3",
                argv=["python3", "/old/scripts/oc_steer.py", "--queue", PROGRAM], ppid=1)
        with pytest.raises(exception):
            api.import_and_flip(world.store, dry_run=False, **base)
        assert snapshot(world.store) == before and world.store.db.total_changes == changes
        assert flip_pair(world.store) == (0, "pre_cutover")


# ---------------------------------------------------------------------------- WO-3 · real wake fidelity

def test_wo3_real_wake_deadline_script_steer_target_and_paused_enabled_timer(tmp_path, monkeypatch):
    api = cutover_api()
    deadline = datetime(2027, 1, 15, 8, tzinfo=timezone.utc).timestamp()
    with cutover_world(tmp_path, monkeypatch, "wakes") as world:
        parsed = api._parse_timer_lines("\n".join((
            "Fri 2027-01-15 08:00:00 UTC  9h left  Thu 2027-01-15 07:00:00 UTC  1s ago  "
            "desk-wake-W2C001-future.timer  desk-wake-W2C001-future.service",
            "n/a  n/a  Thu 2027-01-14 07:00:00 UTC  1 day ago  "
            "desk-wake-W2C001-elapsed.timer  desk-wake-W2C001-elapsed.service",
        )))
        by_unit = {row["unit"]: row for row in parsed}
        future = by_unit["desk-wake-W2C001-future.timer"]
        assert future["next_elapse"] == deadline
        assert future["on_calendar"] == "Fri 2027-01-15 08:00:00 UTC"
        assert api._is_armed_wake_timer(future) is True
        elapsed = by_unit["desk-wake-W2C001-elapsed.timer"]
        assert elapsed["next_elapse"] is None and elapsed["on_calendar"] is None
        assert api._is_armed_wake_timer({**elapsed, "enabled": False, "last_elapse": T0 - 86400}) is False

        # The executable steer line wins over comment prose and over the .txt body's own handle.
        stem = "W2C001-targeted"
        script = world.dirs["desk_wakes_dir"] / f"{stem}.sh"
        body = script.with_suffix(".txt")
        body.write_text("Body prose naming [ap:FYTPUR] must not choose the target.", encoding="utf-8")
        script.write_text(
            "#!/bin/bash\n"
            "# A historical comment naming [ap:FYTPUR] is prose, not a command.\n"
            f"bash {shlex.quote(world.launcher)} steer \"[ap:X0TAAY]\" --file {shlex.quote(str(body))}\n",
            encoding="utf-8")
        resolved = api._resolve_wake_entry(
            {"unit": f"desk-wake-{stem}.timer", "active": "active", "next_elapse": deadline,
             "script": str(script)}, world.dirs["desk_wakes_dir"])
        assert resolved["recipient"] == "program:[ap:X0TAAY]"
        assert resolved["program"] == "[ap:X0TAAY]"
        assert resolved["body"] == body.read_text(encoding="utf-8")
        assert resolved["deadline"] == deadline

        # A paused but enabled, never-fired timer stays armed, and its unit file supplies the schedule.
        units_dir = tmp_path / "user-units"
        units_dir.mkdir()
        (units_dir / f"desk-wake-{stem}.timer").write_text(
            "[Timer]\nOnCalendar=2027-01-15 08:00:00 UTC\n", encoding="utf-8")
        paused = {"unit": f"desk-wake-{stem}.timer", "active": "inactive", "sub": "dead",
                  "enabled": True, "next_elapse": None, "on_calendar": None}
        assert api._is_armed_wake_timer(paused) is True
        resolved = api._resolve_wake_entry(paused, world.dirs["desk_wakes_dir"], user_unit_dir=units_dir)
        assert resolved["deadline"] == deadline
        assert api._is_armed_wake_timer({**paused, "last_elapse": T0 - 60}) is False

        # A wake whose schedule cannot be read fails closed; it never collapses to the clock.
        with pytest.raises(blocked_exception()):
            api._resolve_wake_entry({**paused, "unit": "desk-wake-W2C001-unscheduled.timer"},
                                    world.dirs["desk_wakes_dir"], user_unit_dir=units_dir)


# ---------------------------------------------------------------------------- WO-4 · uncertain looks and native ids

def test_wo4_uncertain_attempts_scheduled_and_strand_native_id_preserved(tmp_path, monkeypatch):
    api = cutover_api()
    exception = blocked_exception()
    with cutover_world(tmp_path, monkeypatch, "scheduled") as world:
        write_json(world.dirs["strands_dir"] / "ledger.json", ledger(
            {"job-uncertain": strand_entry(at=int((T0 - 30) * 1000), noted=int((T0 - 20) * 1000),
                                           session=SESSIONS["opencode"], status="pending", wake="msg_uncertain")},
            {"msg_uncertain": {"text": "A notice that may already have reached OpenCode.",
                               "sent": T0 - 20, "status": "pending",
                               "session": SESSIONS["opencode"], "keys": ["job-uncertain"]}}))
        seed_delivery(world.store, "legacy-bound", state="pending", legacy=1, bound=True)
        data(api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world)))
        messages = message_map(world.store)
        cohort1 = messages["desk:delivery:legacy-bound"]
        cohort5 = messages[f"legacy:strand:{SESSIONS['opencode']}:msg_uncertain"]
        for message in (cohort1, cohort5):
            attempt = attempts_of(world.store, message["id"])
            assert len(attempt) == 1 and attempt[0]["state"] == "uncertain"
            assert attempt[0]["next_look_at"] is not None and attempt[0]["unknown_since"] is not None
        due = {row["key"] for row in rows(
            world.store,
            "SELECT m.key AS key FROM msg_attempts a JOIN msg_messages m ON m.id = a.message "
            "WHERE a.next_look_at IS NOT NULL AND a.next_look_at <= ?", (T0,))}
        assert {"desk:delivery:legacy-bound",
                f"legacy:strand:{SESSIONS['opencode']}:msg_uncertain"} <= due
        assert "opencode" in world.mail.step(T0)["launched"]

        door = RecordingDoor()
        worker = MailWorker(world.store, "opencode", mail=world.mail, door=door, clock=world.clock)
        report = worker.run_once(now=T0)
        assert report["looked"] == 2 and report["taken"] == 0
        assert door.looks == 2 and door.sent == door.minted == 0
        for message in (cohort1, cohort5):
            assert rows(world.store, "SELECT state, legacy FROM msg_messages WHERE id = ?",
                        (message["id"],))[0] == {"state": "uncertain", "legacy": 1}

    with cutover_world(tmp_path, monkeypatch, "native-id") as world:
        seed_callers(world, dormant_neon=False)
        door = RecordingDoor()
        mail = Mail(world.store, world.seats, meta=world.meta, door=door, clock=world.clock)
        pinned = mail.send(key="pinned-native", kind="steer", sender=f"session:{SESSIONS['claude']}",
                           recipient=f"program:{PROGRAM}", program=PROGRAM,
                           body="A migrated pending Strand notice keeps its own native id.",
                           authority="manager", sender_actor="manager", sender_class="standing_role",
                           author_kind="agent_steer")
        with world.store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET native_message_id = 'msg_fixture' WHERE id = ?", (pinned["id"],))
        worker = MailWorker(world.store, "claude", mail=mail, door=door, clock=world.clock)
        attempt = worker.take()
        assert attempt is not None and attempt["native_message_id"] == "msg_fixture"
        assert door.minted == 0
        # That custody settles elsewhere before the next take, so only the fresh row is eligible.
        with world.store.write("msg") as tx:
            tx.execute("UPDATE msg_attempts SET state = 'abandoned' WHERE id = ?", (attempt["id"],))
            tx.execute("UPDATE msg_messages SET state = 'delivered', settled_at = ? WHERE id = ?",
                       (T0, pinned["id"]))
        fresh = mail.send(key="fresh-native", kind="steer", sender=f"session:{SESSIONS['claude']}",
                          recipient=f"program:{PROGRAM}", program=PROGRAM,
                          body="An ordinary new message still mints its own native id.",
                          authority="manager", sender_actor="manager", sender_class="standing_role",
                          author_kind="agent_steer")
        assert fresh["id"] != pinned["id"]
        second = worker.take()
        assert second is not None and second["message"] == fresh["id"]
        assert second["native_message_id"] != "msg_fixture" and door.minted == 1

        # A bad Strand clock still fails closed before any write.
        write_json(world.dirs["strands_dir"] / "ledger.json", ledger(
            {"job-bad": strand_entry(at=None, noted=T0, session=SESSIONS["opencode"],
                                     status="found", wake="msg_bad")},
            {"msg_bad": {"text": "A pending notice.", "status": "pending"}}))
        before, changes = snapshot(world.store), world.store.db.total_changes
        with pytest.raises(exception):
            api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world))
        assert snapshot(world.store) == before and world.store.db.total_changes == changes


# ---------------------------------------------------------------------------- WO-6A · the Cohort-1 history contract

def test_wo6_cohort1_updated_at_fallback_and_legacy_sent_metadata(tmp_path, monkeypatch):
    api = cutover_api()
    with cutover_world(tmp_path, monkeypatch, "desk-sent") as world:
        seeded = seed_delivery(world.store, "sent-metadata", state="delivered", bound=True)
        updated_ms = int(seeded.created * 1000) + 3000
        with world.store.write("desk") as tx:
            tx.execute("UPDATE desk_deliveries SET settled_at_ms = NULL, voice_label = ?, receipt_text = ?, "
                       "updated_at_ms = ? WHERE delivery_key = ?",
                       ("Desk-311", "delivered ok", updated_ms, seeded.key))
        result = data(api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world)))
        assert result["cohorts"]["desk_deliveries"]["imported"] == 1
        message = message_map(world.store)[f"desk:{seeded.key}"]
        assert message["state"] == "delivered"
        assert message["delivered_at"] == updated_ms / 1000.0
        assert message["settled_at"] == updated_ms / 1000.0
        assert message["recipient"] == f"session:{SESSIONS['opencode']}"
        extra = json.loads(rows(world.store, "SELECT extra_json FROM desk_ruling_bodies WHERE ruling_id = ?",
                                (seeded.ruling,))[0]["extra_json"])
        assert extra["sent"]["label"] == "Desk-311"
        assert extra["sent"]["receipt"] == "delivered ok"
