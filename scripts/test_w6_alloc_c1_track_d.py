"""Chain 1 r1 Track 1d: WO-1 CLI, WO-3, WO-4 CLI+queue, WO-6 CLI and the 1a+1b WO-10 round trip.

Real SQLite, the real ``oc_room``/``oc_allocator_queue``/``Allocator``/``Room``/``oc_allocator_loop``
paths and real file locks; only external Workflowy HTTP and the cutover drain observations are doubles.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from test_w6_alloc_p1_store import (
    NOW, P, Q, R, api, call, database, hold, insert, live_mail, need, queue, rows,
)
from test_w6_alloc_p2_room_cli import LADDERS, Mirror, finish, legacy_files, queue_note, unwrap

pytestmark = pytest.mark.exclusive

HERE = Path(__file__).resolve()
SCRIPTS = HERE.parent


def _iso(ts):
    """One UTC instant in the CLI's ISO spelling."""
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


# --------------------------------------------------------------------------- CLI seams


def cli(store, *argv):
    """Dispatch one ``room allocator`` command over a Room bound to this store."""
    from engine.room import Room
    import oc_room
    parsed = oc_room.parser().parse_args(["allocator", *argv, "--json"])
    return oc_room.dispatch(Room.over(store), parsed)


def cli_exit(monkeypatch, path, *argv):
    """Run one full CLI invocation whose stores are fresh connections to ``path``; → its exit code."""
    import oc_room
    from engine.room import Room
    from engine.store import Store

    def opened(cls, *args, **kwargs):
        return Room.over(Store.open(path))

    monkeypatch.setattr(Room, "open_commands", classmethod(opened))
    monkeypatch.setattr(Room, "open", classmethod(opened))
    return oc_room.main([*argv, "--json"])


class LivePages:
    """The two live pages and the one-way mirror channel as one async double."""

    def __init__(self, queue_text, ladders_text, *, fail_push=False):
        self.notes = {"[ap:153CP4]": queue_text, "[ap:UM3CSW]": ladders_text}
        self.fail_push = fail_push
        self.pushed = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, handle):
        return (handle, self.notes[handle])

    async def edit_note(self, handle, *args, **kwargs):
        if self.fail_push:
            raise OSError("Workflowy mirror is offline")
        self.pushed.append((handle, kwargs.get("note", kwargs.get("text"))))
        return {"success": True}


class DownHTTP:
    """A transport that cannot be opened at all."""

    def __init__(self, *a, **k):
        raise AssertionError("no live Workflowy read belongs on this path")

    async def __aenter__(self):
        raise OSError("Workflowy is offline")

    async def __aexit__(self, *exc):
        return False


class NoHTTP:
    """Any instantiation is a failure: the hermetic path may never open a client."""

    def __init__(self, *a, **k):
        raise AssertionError("explicit files must never read live Workflowy")


class PushMirror(Mirror):
    """A mirror double that fails the test if its HTTP push runs inside SQLite."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, *a, **kw):
        raise AssertionError("a mirror push never reads the page back")


def imported_at(path):
    from engine.store import Store
    with Store.reader(path) as reader:
        found = reader.read("SELECT imported_w6_at FROM alloc_look_state WHERE scope='*'")
    return found[0]["imported_w6_at"] if found else None


def generation_of(text, kind):
    marker = "mirror_generation:"
    for line in str(text).splitlines():
        if marker in line:
            return int(line.split(marker, 1)[1].strip())
    raise AssertionError(f"no {marker} line in the {kind} mirror:\n{text}")


# --------------------------------------------------------------------------- WO-1 · import-w6 CLI


def test_import_w6_omitted_flags_reads_live_pages_and_publishes_mirrors(tmp_path, monkeypatch):
    import engine.alloc.migrate as migrate
    import oc_common
    import oc_room

    state_dir = tmp_path / "allocator-state"
    state_dir.mkdir()
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(state_dir))
    resolved = {}
    monkeypatch.setattr(migrate, "default_state_dir", lambda: resolved.setdefault("dir", state_dir))
    monkeypatch.setattr(migrate, "check_cutover_drain", lambda *a, **k: [])
    wf = LivePages(queue_note(), LADDERS)
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *a, **k: wf)

    with database(tmp_path / "engine.sqlite3") as (store, _):
        answer = cli(store, "import-w6", "--apply", "--no-crunch-overlay")
        assert oc_room.exit_code(answer) == 0, answer
        data = answer["data"]
        assert data["dry_run"] is False and data["errors"] == []
        assert data["imported_w6_at"] is not None
        assert resolved["dir"] == state_dir
        assert rows(store, "alloc_queue", "WHERE program=?", (P,))
        assert data["mirrors"]["queue"]["mirror_synced"] is True
        assert data["mirrors"]["ladders"]["mirror_synced"] is True
        assert data["mirrors"]["queue"]["handle"] == "[ap:153CP4]"
        assert data["mirrors"]["ladders"]["handle"] == "[ap:UM3CSW]"
        assert isinstance(data["mirrors"]["queue"]["mirror_generation"], int)
        assert isinstance(data["mirrors"]["ladders"]["mirror_generation"], int)
    assert {handle for handle, _ in wf.pushed} == {"[ap:153CP4]", "[ap:UM3CSW]"}


def test_import_w6_live_read_failure_is_fail_closed_with_zero_writes(tmp_path, monkeypatch):
    import engine.alloc.migrate as migrate
    import oc_common
    import oc_room

    monkeypatch.setattr(migrate, "check_cutover_drain", lambda *a, **k: [])

    class Broken:
        async def __aenter__(self):
            raise OSError("Workflowy is offline")

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *a, **k: Broken())
    path = tmp_path / "engine.sqlite3"
    with database(path, old=True) as (store, _):
        before = rows(store, "alloc_queue")
        answer = cli(store, "import-w6", "--apply", "--no-crunch-overlay")
        assert oc_room.exit_code(answer) == 5, answer
        assert "live Workflowy read failed" in json.dumps(answer)
        assert rows(store, "alloc_queue") == before
    assert imported_at(path) is None


def test_import_w6_explicit_files_never_touch_workflowy_or_the_default_state_dir(tmp_path, monkeypatch):
    import engine.alloc.migrate as migrate
    import oc_common
    import oc_room

    q, l, c = legacy_files(tmp_path)
    monkeypatch.setattr(migrate, "check_cutover_drain", lambda *a, **k: [])
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", NoHTTP)
    monkeypatch.setattr(migrate, "default_state_dir",
                        lambda: pytest.fail("explicit files must not resolve the live state directory"))
    with database(tmp_path / "engine.sqlite3") as (store, _):
        answer = cli(store, "import-w6", "--apply", "--queue-file", str(q),
                     "--ladders-file", str(l), "--crunch-file", str(c))
        assert oc_room.exit_code(answer) == 0, answer
        data = answer["data"]
        assert data["imported_w6_at"] is not None
        assert "mirrors" not in data, "an explicit-file import is hermetic and publishes no mirror"
        assert rows(store, "alloc_queue", "WHERE program=?", (P,))


def test_import_w6_mirror_failure_keeps_the_committed_cutover_and_says_so(tmp_path, monkeypatch):
    import engine.alloc.migrate as migrate
    import oc_common
    import oc_room

    monkeypatch.setattr(migrate, "check_cutover_drain", lambda *a, **k: [])
    wf = LivePages(queue_note(), LADDERS, fail_push=True)
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *a, **k: wf)
    path = tmp_path / "engine.sqlite3"
    with database(path) as (store, _):
        answer = cli(store, "import-w6", "--apply", "--no-crunch-overlay")
        assert oc_room.exit_code(answer) == 0, answer
        data = answer["data"]
        assert data["imported_w6_at"] is not None
        assert data["mirrors"]["queue"]["mirror_synced"] is False
        assert "offline" in data["mirrors"]["queue"]["error"]
        assert rows(store, "alloc_queue", "WHERE program=?", (P,))
    assert imported_at(path) is not None


# --------------------------------------------------------------------------- WO-3 · six CLI fixes


def test_omitted_expect_version_is_UNSET_and_explicit_cas_still_refuses(tmp_path):
    import oc_room
    from engine.alloc import UNSET, ConflictError
    assert UNSET is not None

    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store)
        assert oc_room.exit_code(cli(store, "queue", "set", P, "--words", "Dan's own words")) == 0
        assert rows(store, "alloc_queue")[0]["words"] == "Dan's own words"
        with pytest.raises(ConflictError):
            cli(store, "queue", "set", P, "--words", "never", "--expect-version", "99")
        assert rows(store, "alloc_queue")[0]["words"] == "Dan's own words"

        first = cli(store, "holds", "set", P, "--hold", "wait for the card")
        assert oc_room.exit_code(first) == 0, first
        lifted = cli(store, "holds", "lift", P)
        assert oc_room.exit_code(lifted) == 0, lifted
        assert rows(store, "alloc_holds")[0]["state"] == "lifted"

        created = cli(store, "ladders", "set", "impl", "--preferred", "quick-a")
        assert oc_room.exit_code(created) == 0, created
        updated = cli(store, "ladders", "set", "impl", "--no-chinese")
        assert oc_room.exit_code(updated) == 0, updated
        with pytest.raises(ConflictError):
            cli(store, "ladders", "set", "impl", "--preferred", "quick-b", "--expect-version", "99")

        started = cli(store, "spikes", "set", "spike-1", "--from", _iso(NOW), "--release-by", _iso(NOW + 100),
                      "--for", P)
        assert oc_room.exit_code(started) == 0, started
        assert oc_room.exit_code(cli(store, "spikes", "mark-started", "spike-1")) == 0
        expired = cli(store, "spikes", "set", "spike-2", "--from", _iso(NOW), "--release-by", _iso(NOW + 100),
                      "--for", P)
        assert oc_room.exit_code(expired) == 0, expired
        assert oc_room.exit_code(cli(store, "spikes", "expire", "spike-2")) == 0
        assert rows(store, "alloc_spikes", "WHERE spike_id='spike-2'")[0]["state"] == "expired"


def test_queue_start_cmd_round_trips_as_a_json_array(tmp_path):
    import oc_room

    with database(tmp_path / "engine.sqlite3") as (store, _):
        answer = cli(store, "queue", "set", P, "--start-cmd=quick", "--start-cmd=--agent",
                     "--start-cmd=quick-sol61-xhigh")
        assert oc_room.exit_code(answer) == 0, answer
        row = rows(store, "alloc_queue")[0]
        assert json.loads(row["start_cmd_json"]) == ["quick", "--agent", "quick-sol61-xhigh"]
        assert rows(store, "alloc_queue", "WHERE json_type(start_cmd_json)='array'")
        assert not rows(store, "alloc_queue", "WHERE json_type(start_cmd_json)!='array'")


def test_second_hold_after_lift_gets_a_fresh_id_and_a_second_active_hold_is_refused(tmp_path):
    import oc_room

    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store)
        assert oc_room.exit_code(cli(store, "holds", "set", P, "--hold", "the first hold")) == 0
        first_id = rows(store, "alloc_holds")[0]["hold_id"]
        # A second active hold is refused by the partial unique index; nothing changes.
        with pytest.raises(sqlite3.IntegrityError):
            cli(store, "holds", "set", P, "--hold", "the second hold")
        assert [row["state"] for row in rows(store, "alloc_holds")] == ["active"]
        assert oc_room.exit_code(cli(store, "holds", "lift", P)) == 0
        assert oc_room.exit_code(cli(store, "holds", "set", P, "--hold", "the second hold")) == 0
        active = rows(store, "alloc_holds", "WHERE state='active'")
        assert len(active) == 1
        assert active[0]["hold_id"] != first_id
        assert active[0]["hold_id"].startswith(f"hold:{P}:")


def test_header_only_ladders_set_preserves_omitted_flags_and_rungs(tmp_path):
    import oc_room

    with database(tmp_path / "engine.sqlite3") as (store, _):
        created = cli(store, "ladders", "set", "impl", "--roles", "implementer", "--roles", "quick worker",
                      "--preferred", "quick-a", "--acceptable", "quick-b", "--company-facing", "sol61-xhigh")
        assert oc_room.exit_code(created) == 0, created
        before = rows(store, "alloc_ladders")[0]
        assert json.loads(before["roles_json"]) == ["implementer", "quick worker"]
        assert before["no_chinese"] == 0 and before["enabled"] == 1
        assert {row["tier"] for row in rows(store, "alloc_ladder_rungs")} == {
            "preferred", "acceptable", "company_facing"}

        header = cli(store, "ladders", "set", "impl", "--no-chinese")
        assert oc_room.exit_code(header) == 0, header
        row = rows(store, "alloc_ladders")[0]
        assert json.loads(row["roles_json"]) == ["implementer", "quick worker"]
        assert row["no_chinese"] == 1 and row["enabled"] == 1
        assert {rung["agent"] for rung in rows(store, "alloc_ladder_rungs")} == {
            "quick-a", "quick-b", "sol61-xhigh"}

        rungs = cli(store, "ladders", "set", "impl", "--preferred", "new-agent")
        assert oc_room.exit_code(rungs) == 0, rungs
        row = rows(store, "alloc_ladders")[0]
        assert json.loads(row["roles_json"]) == ["implementer", "quick worker"]
        assert row["no_chinese"] == 1 and row["enabled"] == 1
        assert [(rung["tier"], rung["agent"]) for rung in rows(store, "alloc_ladder_rungs")] == [
            ("preferred", "new-agent")]


def test_directive_commit_honours_close_seat_audit_and_wait_flags(tmp_path):
    import oc_room

    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store)
        live_mail(store)
        answer = cli(store, "directive", "commit", P, "--verb", "run",
                     "--close", "claude", "--close", "chatgpt",
                     "--seat", "implementer=quick-sol61-xhigh",
                     "--seat", "implementer=quick-ds41go-flash",
                     "--seat", "auditor=quick-neon-xhigh",
                     "--audit-level", "thorough",
                     "--wait-until", "2026-12-12T00:00:00Z", "--wait-reason", "reset",
                     "--wait-account", "claude:main")
        assert oc_room.exit_code(answer) == 0, answer
        directive = rows(store, "alloc_directives")[0]
        assert json.loads(directive["closed_families_json"]) == ["chatgpt", "claude"]
        assert directive["has_closed_families"] == 1 and directive["has_seats"] == 1
        assert directive["audit_level"] == "thorough" and directive["has_audit_level"] == 1
        assert directive["has_wait"] == 1 and directive["wait_reason"] == "reset"
        assert directive["wait_account"] == "claude:main"
        assert directive["wait_until"] == pytest.approx(1797033600.0)   # 2026-12-12T00:00:00Z
        seats = [(row["role_or_ladder"], row["rank_order"], row["agent"]) for row in
                 rows(store, "alloc_directive_seats", "ORDER BY role_or_ladder, rank_order")]
        assert seats == [("auditor", 0, "quick-neon-xhigh"),
                         ("implementer", 0, "quick-sol61-xhigh"),
                         ("implementer", 1, "quick-ds41go-flash")]
        policy = rows(store, "alloc_program_policy", "WHERE program=?", (P,))[0]
        assert json.loads(policy["closed_families"]) == ["chatgpt", "claude"]
        assert json.loads(policy["role_seats"]) == {"implementer": "quick-sol61-xhigh",
                                                    "auditor": "quick-neon-xhigh"}
        body = directive["rendered_text"]
        for expected in ("closed families: chatgpt, claude", "audit: thorough", "wait: reset", "seats:",
                         "implementer ×1 → quick-sol61-xhigh"):
            assert expected in body, (expected, body)
        assert [row["rank_order"] for row in rows(
            store, "alloc_directive_seats", "WHERE role_or_ladder='implementer' ORDER BY rank_order")] == [0, 1]


def test_actuation_resolve_refuses_a_bare_worker_and_admits_manager_and_dan(tmp_path, monkeypatch):
    import conductor_fence
    import oc_room

    monkeypatch.setattr(conductor_fence, "conductor_hold_refusal", lambda *a, **k: None)
    argv = ("allocator", "actuation", "resolve", "actuation-1", "--outcome", "never-started",
            "--reason", "checked by hand", "--override-uncertainty")

    def seed(store):
        insert(store, "alloc_actuations", actuation_id="actuation-1", look_id="look-1", slot=0, kind="start",
               subject=P, mode="live", submission_state="uncertain", application_state="pending", at=NOW)

    # A conductor/worker session env var with no standing role is refused fail-closed.
    worker_path = tmp_path / "worker.sqlite3"
    with database(worker_path) as (store, _):
        seed(store)
        monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_worker_unvetted")
        assert cli_exit(monkeypatch, worker_path, *argv) == 5
        assert rows(store, "alloc_actuations")[0]["submission_state"] == "uncertain"

    # The Manager on duty (a standing primary tenure) is admitted.
    manager_path = tmp_path / "manager.sqlite3"
    with database(manager_path) as (store, _):
        seed(store)
        with store.write("seats") as tx:
            tx.execute("CREATE TABLE IF NOT EXISTS seats_tenures (number INTEGER, role TEXT, session TEXT, "
                       "ended_at REAL, state TEXT, scope TEXT)")
            tx.execute("INSERT INTO seats_tenures(number,role,session,ended_at,state,scope) "
                       "VALUES (1,'primary','ses_manager_on_duty',NULL,'open','')")
        monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_manager_on_duty")
        assert cli_exit(monkeypatch, manager_path, *argv) == 0
        assert rows(store, "alloc_actuations")[0]["resolution_basis"] == "operator_uncertainty_override"

    # Dan names no session at all and is admitted.
    dan_path = tmp_path / "dan.sqlite3"
    with database(dan_path) as (store, _):
        seed(store)
        for name in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
            monkeypatch.delenv(name, raising=False)
        assert cli_exit(monkeypatch, dan_path, *argv) == 0
        assert rows(store, "alloc_actuations")[0]["submission_state"] == "failed"


# --------------------------------------------------------------------------- WO-4 · fences


def _preflight_refusal(*args, **kwargs):
    return "Retired Conductor: the successor holds this program."


@pytest.mark.parametrize("argv,seed", [
    (("allocator", "queue", "set", P, "--class", "background"), lambda store: queue(store)),
    (("allocator", "queue", "remove", P), lambda store: queue(store)),
    (("allocator", "holds", "set", P, "--hold", "wait"), lambda store: queue(store)),
    (("allocator", "holds", "lift", P), lambda store: (queue(store), hold(store))),
    (("allocator", "ladders", "set", "impl", "--scope", f"program:{P}", "--preferred", "quick-a"),
     lambda store: None),
    (("allocator", "spikes", "set", "spike-1", "--from", _iso(NOW), "--release-by", _iso(NOW + 100),
      "--for", P), lambda store: None),
    (("allocator", "spikes", "expire", "spike-1"), lambda store: (
        insert(store, "alloc_spikes", spike_id="spike-1", label="spike", starts_at=NOW, release_by=NOW + 100,
               pace=0.5, updated_at=NOW, updated_by="fixture"),
        insert(store, "alloc_spike_programs", spike_id="spike-1", program=P))),
])
def test_room_preflight_fence_exits_five_before_any_write(tmp_path, monkeypatch, argv, seed):
    import conductor_fence
    import oc_room

    seen = []
    monkeypatch.setattr(conductor_fence, "conductor_hold_refusal",
                        lambda program, *a, **k: (seen.append(str(program)), _preflight_refusal())[1])
    path = tmp_path / "engine.sqlite3"
    with database(path) as (store, _):
        seed(store)
        before = {table: rows(store, table) for table in ("alloc_queue", "alloc_holds", "alloc_ladders",
                                                          "alloc_spikes", "alloc_look_state")}
        assert cli_exit(monkeypatch, path, *argv) == 5
        assert P in seen
        for table, snapshot in before.items():
            assert rows(store, table) == snapshot


@pytest.mark.parametrize("argv,seed", [
    (("allocator", "queue", "set", P, "--class", "background"), lambda store: queue(store)),
    (("allocator", "holds", "set", P, "--hold", "wait"), lambda store: queue(store)),
    (("allocator", "holds", "lift", P), lambda store: (queue(store), hold(store))),
    (("allocator", "ladders", "set", "impl", "--scope", f"program:{P}", "--preferred", "quick-a"),
     lambda store: None),
    (("allocator", "spikes", "set", "spike-1", "--from", _iso(NOW), "--release-by", _iso(NOW + 100),
      "--for", P), lambda store: None),
    (("allocator", "spikes", "expire", "spike-1"), lambda store: (
        insert(store, "alloc_spikes", spike_id="spike-1", label="spike", starts_at=NOW, release_by=NOW + 100,
               pace=0.5, updated_at=NOW, updated_by="fixture"),
        insert(store, "alloc_spike_programs", spike_id="spike-1", program=P))),
    (("allocator", "directive", "commit", P, "--verb", "run"), lambda store: (queue(store), live_mail(store))),
])
def test_room_inside_transaction_handoff_refusal_exits_five_with_zero_writes(tmp_path, monkeypatch, argv, seed):
    import conductor_fence
    import oc_room

    # The pre-flight passes; the caller is a Conductor whose tenure vanished before BEGIN IMMEDIATE.
    monkeypatch.setattr(conductor_fence, "conductor_hold_refusal", lambda *a, **k: None)
    monkeypatch.setattr(oc_room, "_conductor_session", lambda room: "ses_handed_over")
    path = tmp_path / "engine.sqlite3"
    with database(path) as (store, _):
        seed(store)
        before = {table: rows(store, table) for table in ("alloc_queue", "alloc_holds", "alloc_ladders",
                                                          "alloc_spikes", "alloc_directives",
                                                          "alloc_actuations", "alloc_program_policy")}
        assert cli_exit(monkeypatch, path, *argv) == 5
        for table, snapshot in before.items():
            assert rows(store, table) == snapshot


class QueueMirror:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def edit_note(self, *a, **kw):
        raise AssertionError("a refused write never mirrors")


@pytest.mark.parametrize("argv,seed", [
    (("set", P, "--class", "background"), lambda store: queue(store)),
    (("hold", P, "--why", "wait"), lambda store: queue(store)),
    (("lift", P, "--why", "done"), lambda store: (queue(store), hold(store))),
    (("remove", P), lambda store: queue(store)),
    (("spike", "add", "--for", P, "--from", _iso(NOW), "--pace", "0.5", "--release-by", _iso(NOW + 100),
      "--why", "spike"), lambda store: None),
    (("spike", "remove", "1"), lambda store: (
        insert(store, "alloc_spikes", spike_id="spike-1", label="spike", starts_at=NOW, release_by=NOW + 100,
               pace=0.5, updated_at=NOW, updated_by="fixture"),
        insert(store, "alloc_spike_programs", spike_id="spike-1", program=P))),
])
def test_queue_inside_transaction_handoff_refusal_reaches_exit_five(tmp_path, monkeypatch, argv, seed):
    import conductor_fence
    import oc_allocator_queue as adapter

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setattr(conductor_fence, "conductor_hold_refusal", lambda *a, **k: None)
    monkeypatch.setattr(adapter, "_calling_conductor_session", lambda room: "ses_handed_over")
    monkeypatch.setattr(adapter, "WorkflowyHTTP", lambda *a, **k: QueueMirror())
    path = tmp_path / "engine.sqlite3"
    with database(path) as (store, _):
        seed(store)
        before = {table: rows(store, table) for table in ("alloc_queue", "alloc_holds", "alloc_spikes")}
        assert adapter.main(list(argv)) == 5
        for table, snapshot in before.items():
            assert rows(store, table) == snapshot


def test_queue_preflight_fence_exits_five_before_any_store_opens(tmp_path, monkeypatch):
    import conductor_fence
    import oc_allocator_queue as adapter

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setattr(conductor_fence, "conductor_hold_refusal",
                        lambda *a, **k: "Retired Conductor: the successor holds this program.")
    monkeypatch.setattr(adapter, "WorkflowyHTTP", lambda *a, **k: QueueMirror())
    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store)
        before = rows(store, "alloc_queue")
        assert adapter.main(["set", P, "--class", "background"]) == 5
        assert rows(store, "alloc_queue") == before


def test_queue_adapter_signatures_are_preserved():
    import inspect
    import oc_allocator_queue as queue_adapter
    expected = {
        "event": ("program", "args", "kwargs"),
        "queue_flags": ("parser", "keep"),
        "card_done": ("program",),
        "lifecycle": ("wf", "program", "args", "words", "ensure", "resume", "remove", "fact", "page",
                      "show_rules"),
        "edit": ("wf", "program", "changes", "page", "key", "remove", "before", "after", "raw_entry",
                 "out", "stamp_hold", "resume_only"),
    }
    for name, parameters in expected.items():
        assert tuple(inspect.signature(getattr(queue_adapter, name)).parameters) == parameters


# --------------------------------------------------------------------------- WO-6 · export-mirrors


def test_export_mirrors_refuses_an_unimported_store(tmp_path, monkeypatch):
    import oc_common
    import oc_room

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", NoHTTP)
    with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
        for argv in (("export-mirrors", "--dry-run"), ("export-mirrors",)):
            answer = cli(store, *argv)
            assert oc_room.exit_code(answer) == 5, answer
            assert "w6_cutover_import_required" in json.dumps(answer)


def test_export_mirrors_pushes_both_pages_with_matching_generations(tmp_path, monkeypatch):
    import oc_common
    import oc_room

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state-home"))
    with database(tmp_path / "engine.sqlite3") as (store, _):
        mirror = PushMirror(store)
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *a, **k: mirror)
        queue(store)
        insert(store, "alloc_ladders", ladder_id="global:*:impl", scope_kind="global", scope_key="*",
               ladder_name="impl", roles_json='["implementer"]', updated_at=NOW, updated_by="fixture",
               source="dan")
        answer = cli(store, "export-mirrors", "--page", "both")
        assert oc_room.exit_code(answer) == 0, answer
        data = answer["data"]
        assert data["pages"] == ["queue", "ladders"]
        assert data["pushed"]["queue"]["mirror_synced"] is True
        assert data["pushed"]["ladders"]["mirror_synced"] is True
        assert data["pushed"]["queue"]["handle"] == "[ap:153CP4]"
        assert data["pushed"]["ladders"]["handle"] == "[ap:UM3CSW]"
    pushed = {handle: text for handle, text in mirror.notes}
    assert set(pushed) == {"[ap:153CP4]", "[ap:UM3CSW]"}
    assert data["pushed"]["queue"]["mirror_generation"] == generation_of(pushed["[ap:153CP4]"], "queue")
    assert data["pushed"]["ladders"]["mirror_generation"] == generation_of(pushed["[ap:UM3CSW]"], "ladders")


# --------------------------------------------------------------------------- WO-10 · actuation + two looks


def test_commit_directive_and_notify_persists_all_eight_actuation_fields(tmp_path):
    from engine.alloc import ActuationRecord, DirectiveRecord

    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store)
        writer.mail = live_mail(store)
        actuation = ActuationRecord(actuation_id="actuation-eight", look_id="look-eight", slot=3,
                                    kind="steer", subject=P, mode="live", line_changed=1, seat_changed=1,
                                    credit_at_change={"window-1": 1.25},
                                    line_credit_at_change={"window-1": 0.5},
                                    decision_kind="line_increase", decision_sequence=7, batch_sequence=2,
                                    detail={"why": "Dan asked for two lines.", "loop_mode": "acting"}, at=NOW)
        directive = DirectiveRecord(program=P, verb="run", look_id="look-eight", has_lines=1, lines=2,
                                    why="Dan asked for two lines.", created_at=NOW, created_by="fixture")
        _, _, _, _ = writer.commit_directive_and_notify(
            program=P, directive=directive, actuation=actuation, directive_id="directive-eight",
            actuation_id="actuation-eight", look_id="look-eight", slot=3, message_body="Run two lines.",
            message_key="w6-eight", source="allocator_loop", updated_by="fixture", now=NOW)
        row = rows(store, "alloc_actuations", "WHERE actuation_id='actuation-eight'")[0]
        assert (row["line_changed"], row["seat_changed"]) == (1, 1)
        assert json.loads(row["credit_at_change_json"]) == {"window-1": 1.25}
        assert json.loads(row["line_credit_at_change_json"]) == {"window-1": 0.5}
        assert (row["decision_kind"], row["decision_sequence"], row["batch_sequence"]) == (
            "line_increase", 7, 2)
        assert json.loads(row["detail_json"]) == {"why": "Dan asked for two lines.", "loop_mode": "acting"}
        from engine.room import Room
        items = unwrap(need(Room.over(store), "allocator_actuations")(program=P))["items"]
        listed = next(item for item in items if item["actuation_id"] == "actuation-eight")
        assert listed["line_changed"] == 1 and listed["credit_at_change"] == {"window-1": 1.25}
        assert listed["detail"]["loop_mode"] == "acting"


CHILD = r'''
import json
import os
from pathlib import Path
import sys

path, now_text, scripts, directory, expected_text = (
    sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
now = float(now_text)
expected = json.loads(expected_text)
sys.path.insert(0, scripts)
os.environ.setdefault("OC_ENGINE_DIR", directory)

from engine.store import Store
from engine.room import Room
import oc_allocator_loop as loop

def assert_ledger(row, label):
    assert row["stand_since"] == expected["stand_since"], (label, "stand_since", row)
    assert row["last_steer_at"] == expected["last_steer_at"], (label, "last_steer_at", row)
    assert row["line_change_at"] == expected["line_change_at"], (label, "line_change_at", row)
    assert row["line_credit_initialized"] == 1, (label, "line_credit_initialized", row)
    assert row["window_ledger"] == expected["window_ledger"], (label, "window_ledger", row)

with Store.reader(path) as reader:
    room = Room.over(reader)
    listed = room.allocator_loop_state()
    assert listed.get("ok", True), listed
    row = listed["data"]["programs"]["[ap:PROG01]"]
    assert_ledger(row, "Room.allocator_loop_state")
    loaded = loop._load_loop_state(reader)
    restored = loaded["programs"]["[ap:PROG01]"]
    assert restored["since"] == expected["stand_since"], restored
    assert restored["last_steer_at"] == expected["last_steer_at"], restored
    assert restored["line_change_at"] == expected["line_change_at"], restored
    assert restored["line_credit_initialized"] is True, restored
    assert restored["window_ledger"] == expected["window_ledger"], restored
    steer = [item for item in room.allocator_actuations(program="[ap:PROG01]")["data"]["items"]
             if item["kind"] == "steer"]
    assert len(steer) == 1, steer
    first = steer[0]
    assert first["line_changed"] == 1, first
    assert isinstance(first["credit_at_change"], dict), first
    assert isinstance(first["line_credit_at_change"], dict), first
    assert first["detail"]["why"], first
    assert first["detail"]["loop_mode"] == "acting", first

from test_w6_alloc_p5_loop_cockpit import look_inputs
from test_w6_alloc_p1_store import live_mail
from engine.alloc import Allocator

f, _fallback = look_inputs("steer", now=now)
store = Store.open(path)
allocator = Allocator(store)
allocator.mail = live_mail(store)

# Steady look: the ledger's allocation stands and this look requests no change of it.
loop.change_for = lambda row, p, now: None
loop._launch = lambda *a, **k: {"exit_code": 0, "stdout": "{}", "stderr": "", "error": None}
f["prices"].pop("spend", None)
f["prices"]["priced_cells"] = [
    {"id": "already-charged", "timestamp": now - 1000, "program": "[ap:PROG01]", "cost": 3,
     "pool": "zai:main", "unit": "credits", "role": "implementer"},
]
loaded = loop._load_loop_state(store)
loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"], loaded,
                  Path(directory) / "artifacts", now, allocator=allocator)
store.close()

with Store.reader(path) as reader:
    room = Room.over(reader)
    again = room.allocator_loop_state()["data"]["programs"]["[ap:PROG01]"]
    assert_ledger(again, "after Look 2")
    restart = loop._load_loop_state(reader)["programs"]["[ap:PROG01]"]
    assert restart["since"] == expected["stand_since"], restart
    assert restart["last_steer_at"] == expected["last_steer_at"], restart
    assert restart["line_change_at"] == expected["line_change_at"], restart
    assert restart["line_credit_initialized"] is True, restart
    assert restart["window_ledger"] == expected["window_ledger"], restart
    assert len([item for item in room.allocator_actuations(program="[ap:PROG01]")["data"]["items"]
               if item["kind"] == "steer"]) == 1, "Look 2 must not steer"
print(json.dumps({"ok": True}))
'''


def test_two_look_fresh_process_round_trip_preserves_dwell_credit_and_ledger(tmp_path, monkeypatch):
    import oc_allocator_loop as loop
    from test_w6_alloc_p1_store import live_mail
    from test_w6_alloc_p5_loop_cockpit import look_inputs, state_from_room

    directory = tmp_path / "engine-dir"
    directory.mkdir()
    path = directory / "engine.sqlite3"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state-home"))
    f, _fallback = look_inputs("steer")
    with database(path) as (store, writer):
        allocated = f["programs"]["programs"][0]
        queue(store, words=allocated["words"])
        writer.set_policy(P, lines_cap=1, source="seed", updated_by="fixture", now=NOW - 900)
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_look_state SET loop_mode='acting',acting_on_json='[\"*\"]',"
                       "spend_cursor_at=?,spend_started_at=NULL,spend_seen_json=?,look_at=? WHERE scope='*'",
                       (NOW - 900, json.dumps({"already-charged": NOW - 1000}), NOW - 900))
        writer.mail = live_mail(store)
        state = state_from_room(store)
        state["programs"][P].update(
            since=NOW - 3000, last_steer_at=NOW - 7200, line_change_at=NOW - 1200,
            line_credit_initialized=True, window_ledger={"window-1": {"spent": 3}},
            credit_hours={"window-1": 1.25}, line_credit_hours={"window-1": 0.5})

        def decision(problem, previous, **kwargs):
            result = loop.greedy_fill(problem)
            for row in result["programs"]:
                row.update(state="running", lines=2, wait=None, why="The deterministic acceptance choice.")
            return result

        monkeypatch.setattr(loop, "decide", decision)
        monkeypatch.setattr(loop, "_launch", lambda *a, **k: {"exit_code": 0, "stdout": "{}", "stderr": "",
                                                             "error": None})
        f["prices"].pop("spend", None)
        f["prices"]["priced_cells"] = [
            {"id": "already-charged", "timestamp": NOW - 1000, "program": P, "cost": 3,
             "pool": "zai:main", "unit": "credits", "role": "implementer"},
        ]
        loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"], state,
                          directory / "artifacts", NOW, allocator=writer)
        live = rows(store, "alloc_queue", "WHERE program=?", (P,))[0]
        assert live["last_steer_at"] == NOW and live["line_change_at"] == NOW
        assert live["line_credit_initialized"] == 1
        assert json.loads(live["window_ledger_json"]) == {"window-1": {"spent": 3}}
        steer = rows(store, "alloc_actuations", "WHERE kind='steer'")
        assert len(steer) == 1 and steer[0]["line_changed"] == 1
        persisted = {"stand_since": live["stand_since"], "last_steer_at": live["last_steer_at"],
                     "line_change_at": live["line_change_at"],
                     "line_credit_initialized": live["line_credit_initialized"],
                     "window_ledger": json.loads(live["window_ledger_json"])}

    child = subprocess.run(
        [sys.executable, "-c", CHILD, str(path), str(NOW), str(SCRIPTS), str(directory),
         json.dumps(persisted)],
        env={**os.environ, "PYTHONPATH": str(SCRIPTS), "PYTHONDONTWRITEBYTECODE": "1",
             "XDG_STATE_HOME": str(tmp_path / "state-home"), "OC_ENGINE_DIR": str(directory)},
        capture_output=True, text=True, timeout=180)
    assert child.returncode == 0, (child.stdout, child.stderr)
    assert json.loads(child.stdout.strip().splitlines()[-1])["ok"] is True


# --------------------------------------------------------------------------- WO-C2-1 · actuation replay


def _commit_recorded_steer(writer, store, *, ident, line_changed, seat_changed, credit_at_change,
                           line_credit_at_change, at, lines=None, seats=(), audit_level=None):
    """One steer's directive and actuation committed through the real writer as a live act."""
    from engine.alloc import ActuationRecord, DirectiveRecord
    look_id = "look-" + ident
    directive = DirectiveRecord(program=P, verb="run", look_id=look_id,
                                has_lines=1 if lines is not None else 0, lines=lines,
                                has_audit_level=1 if audit_level else 0, audit_level=audit_level,
                                has_seats=1 if seats else 0, why="The recorded steering decision.",
                                created_at=at, created_by="fixture")
    actuation = ActuationRecord(actuation_id=ident, look_id=look_id, slot=0, kind="steer", subject=P,
                                mode="live", line_changed=1 if line_changed else 0,
                                seat_changed=1 if seat_changed else 0,
                                credit_at_change=dict(credit_at_change),
                                line_credit_at_change=dict(line_credit_at_change),
                                detail={"why": "The recorded steering decision.", "loop_mode": "acting"},
                                at=at)
    writer.mail = live_mail(store)
    return writer.commit_directive_and_notify(
        program=P, directive=directive, seats=tuple(seats), actuation=actuation, directive_id=ident,
        actuation_id=ident, look_id=look_id, slot=0, message_body="The recorded steering decision.",
        message_key="w6-c2-" + ident, source="allocator_loop", updated_by="fixture", now=at)


def test_seat_only_steer_replay_keeps_the_credit_baseline_and_the_overrun(tmp_path):
    """A steer recorded as no line change never moves the credit basis it was measured against."""
    import oc_allocator_loop as loop
    from engine.alloc import DirectiveSeat
    from test_w6_alloc_p5_loop_cockpit import look_inputs

    directory = tmp_path / "engine-dir"
    directory.mkdir()
    steered_at, baseline_at, stand_since = NOW - 900, NOW - 2400, NOW - 3000
    f, _ = look_inputs("steer")
    windows = [window["id"] for window in f["windows"]]
    accounts = [window["account"] for window in f["windows"]]
    zero = {wid: 0.0 for wid in windows}
    credit_at_change = {wid: -8.0 for wid in windows}
    line_credit_at_change = {wid: -2.0 for wid in windows}

    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store, words=f["programs"]["programs"][0]["words"], lines_fixed=1, stand_since=stand_since,
              last_steer_at=steered_at, line_change_at=baseline_at, line_credit_initialized=1)
        _commit_recorded_steer(
            writer, store, ident="steer-seat-only", line_changed=0, seat_changed=0,
            credit_at_change=credit_at_change, line_credit_at_change=line_credit_at_change,
            seats=(DirectiveSeat(role_or_ladder="auditor", rank_order=0, agent="quick-neon-xhigh",
                                 slot_count=1),), audit_level="thorough", at=steered_at)
        history = loop.attempted_actions(str(directory), allocator=writer)

        # Look 2 in the process that made the steer: its own credit basis is already in hand.
        live = loop._load_loop_state(store)
        saved = live["programs"][P]
        saved.update(state="running", lines=1, running_accounts=accounts,
                     credit_hours=dict(credit_at_change), credit_units=dict(credit_at_change),
                     credit_rates={wid: 1.0 for wid in windows},
                     credit_at_last_change=dict(zero),
                     line_credit_hours=dict(line_credit_at_change),
                     line_credit_at_last_change=dict(zero), line_credit_initialized=True,
                     overhead_seats={wid: ["claude-opus-5-5@max"] for wid in windows},
                     since=stand_since, last_steer_at=NOW - 7200, line_change_at=baseline_at)
        loop.reconcile_actions(live, history)
        assert saved["credit_at_last_change"] == zero
        assert saved["line_credit_at_last_change"] == zero
        assert saved["line_change_at"] == baseline_at
        assert saved["since"] == stand_since, "a steer recorded as no seat change never restarts the stand"
        problem = loop.build_problem(f["windows"], f["programs"], f["prices"], live, f["now"])
        loop.apply_rules(problem, live)
        decision = next(row for row in problem["programs"] if row["key"] == P)
        assert decision["rule"]["overhead_overruns"], (
            "the Conductor overrun stands: a non-line steer resets no credit basis")

        # A fresh process: the loaded state carries no credit basis, and the replay invents none.
        fresh = loop._load_loop_state(store)
        loaded = fresh["programs"][P]
        assert loaded["lines"] == 1
        loop.reconcile_actions(fresh, history)
        assert "credit_at_last_change" not in loaded
        assert "line_credit_at_last_change" not in loaded
        assert loaded["line_change_at"] == baseline_at
        assert loaded["since"] == stand_since


def test_line_changing_steer_replay_restores_the_credit_baseline_in_a_fresh_load(tmp_path):
    """The recorded change basis comes back even when the serving lines already match it."""
    import oc_allocator_loop as loop

    directory = tmp_path / "engine-dir"
    directory.mkdir()
    at = NOW - 900
    credit = {"chatgpt:personal/weekly": 1.25}
    line_credit = {"chatgpt:personal/weekly": 0.5}
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store, words="A real W6 acceptance program", lines_fixed=2, stand_since=NOW - 3000,
              last_steer_at=at, line_change_at=at, line_credit_initialized=1)
        _commit_recorded_steer(writer, store, ident="steer-two-lines", lines=2, line_changed=1,
                               seat_changed=1, credit_at_change=credit, line_credit_at_change=line_credit,
                               at=at)
        history = loop.attempted_actions(str(directory), allocator=writer)

        fresh = loop._load_loop_state(store)
        saved = fresh["programs"][P]
        assert saved["lines"] == 2, "the serving lines already equal the directive's after"
        loop.reconcile_actions(fresh, history)
        assert saved["credit_at_last_change"] == credit
        assert saved["line_credit_at_last_change"] == line_credit
        assert saved["line_change_at"] == at
        assert saved["since"] == at

        # An older line-changing action never clobbers a strictly newer baseline already in hand.
        newer = loop._load_loop_state(store)
        held = newer["programs"][P]
        held.update(credit_at_last_change={"chatgpt:personal/weekly": 9.0},
                    line_credit_at_last_change={"chatgpt:personal/weekly": 8.0}, line_change_at=at + 300)
        loop.reconcile_actions(newer, history)
        assert held["credit_at_last_change"] == {"chatgpt:personal/weekly": 9.0}
        assert held["line_credit_at_last_change"] == {"chatgpt:personal/weekly": 8.0}
        assert held["line_change_at"] == at + 300


def test_synthetic_steer_without_a_lines_field_keeps_the_credit_baseline():
    """The in-memory fallback never treats an omitted 'lines' as a line change, and still sees one."""
    import oc_allocator_loop as loop

    state = loop.initial_state()
    state["programs"][P] = {"lines": 2, "credit_at_last_change": {"window-1": 1.0},
                            "line_credit_at_last_change": {"window-1": 0.5}, "line_change_at": 100.0,
                            "since": 50.0, "last_steer_at": 0}
    loop.reconcile_actions(state, [{"id": "steer-without-lines", "kind": "steer", "key": P, "at": 200.0,
                                    "after": {}, "credit_at_change": {"window-1": 9.0},
                                    "line_credit_at_change": {"window-1": 9.0}}])
    saved = state["programs"][P]
    assert saved["credit_at_last_change"] == {"window-1": 1.0}
    assert saved["line_credit_at_last_change"] == {"window-1": 0.5}
    assert saved["line_change_at"] == 100.0
    assert saved["since"] == 50.0
    loop.reconcile_actions(state, [{"id": "steer-with-lines", "kind": "steer", "key": P, "at": 300.0,
                                    "after": {"lines": 3}, "credit_at_change": {"window-1": 4.0},
                                    "line_credit_at_change": {"window-1": 2.0}}])
    assert saved["credit_at_last_change"] == {"window-1": 4.0}
    assert saved["line_credit_at_last_change"] == {"window-1": 2.0}
    assert saved["line_change_at"] == 300.0
