"""Immutable W6A-P2: read generations, cutover, mirrors and quiet progress.

Only external observations are replaced. SQLite snapshots, file locks, the
legacy writer process and CLI dispatch are real. Test waits are harness bounds,
not product latency requirements.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import fcntl
import inspect
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import urllib.request

import pytest

from test_w6_alloc_p1_store import (
    BASE, NOW, P, Q, R, OLD_DDL, api, call, database, fingerprint, hold, insert,
    need, queue, rows,
)


def finish(value):
    return asyncio.run(value) if inspect.isawaitable(value) else value


def unwrap(answer):
    assert isinstance(answer, dict)
    assert answer.get("ok", True), answer
    return answer.get("data") if answer.get("data") is not None else answer


def items(answer, key=None):
    data = unwrap(answer)
    if isinstance(data, list):
        return data
    if key and key in data:
        return data[key]
    return answer.get("items", data.get("items", []))


def cli(store, *argv):
    from engine.room import Room
    import oc_room
    parsed = oc_room.parser().parse_args(["allocator", *argv, "--json"])
    return oc_room.dispatch(Room.over(store), parsed)


def queue_note(programs=(P,)):
    return "```yaml\nallocator_queue:\n" + (
        "".join(f'  - program: "{p}"\n    words: "Program {p}"\n'
                '    class: important\n    care: flexible\n    note: "Manager-Session-401"\n'
                for p in programs) if programs else "  []\n") + "```\n"


LADDERS = """```yaml
seat_ladders:
  implementers:
    roles: [implementer, quick worker]
    preferred: [sol61-xhigh]
    acceptable: [ds41go-flash]
    last_resort: []
    company_facing: [sol61-xhigh]
```
"""


def legacy_files(tmp_path):
    q, l, c = (tmp_path / name for name in ("queue.md", "ladders.md", "crunch.json"))
    q.write_text(queue_note())
    l.write_text(LADDERS)
    c.write_text(json.dumps({"seat_ladders": {
        "implementers": {"preferred": ["ds41ollama-flash"], "acceptable": [], "last_resort": []}}}))
    return q, l, c


def import_notes(store, q, l, c, **kw):
    return call(api("engine.alloc.migrate"), "import_w6", store=store,
                queue_note=q, ladders_note=l, crunch_path=c, **kw)


class Mirror:
    def __init__(self, store, *, fail=False):
        self.store, self.fail, self.notes = store, fail, []

    async def edit_note(self, handle, *args, **kwargs):
        assert not self.store.db.in_transaction, "Mirror HTTP ran inside a SQLite transaction"
        if self.fail:
            raise OSError("Workflowy mirror is offline")
        text = kwargs.get("note", kwargs.get("text", args[-1] if args else ""))
        self.notes.append((handle, text))
        return {"success": True}

    async def call(self, family, verb, params):
        assert verb == "edit"
        return await self.edit_note(params["node_handle"], note=params["note"])


def test_core_read_survives_W1_F2_and_extended_reads_never_migrate(tmp_path, monkeypatch):
    from engine.room import Room
    from engine.store import Store
    import oc_seat_posture
    monkeypatch.setattr(oc_seat_posture, "neon_validation_closed", lambda: None)
    path = tmp_path / "engine.sqlite3"
    # Establish the genuine two-table schema without constructing a W6 writer.
    with Store.open(path) as store:
        store.schema("alloc", (OLD_DDL,))
        with store.write("alloc") as tx:
            tx.execute("INSERT INTO alloc_program_policy(program,source,updated_by,updated_at) "
                       "VALUES (?,'seed','fixture',?)", (P, NOW))
    with Store.reader(path) as store:
        room = Room.over(store)
        assert need(api(), "present_core")(store)
        assert not need(api(), "present_extended")(store)
        before = {r["name"] for r in store.read("SELECT name FROM sqlite_master")}
        assert room.allocator(P)["ok"] is True
        for method in ("allocator_queue", "allocator_holds", "allocator_spikes", "allocator_ladders",
                       "allocator_directives", "allocator_actuations", "allocator_loop_state",
                       "allocator_price_runs", "allocator_artifacts", "allocator_notices", "allocator_report"):
            try:
                result = need(room, method)()
            except api().CoverageError:
                continue
            assert result["ok"] is False, (method, result)
        assert {r["name"] for r in store.read("SELECT name FROM sqlite_master")} == before


def test_unimported_extended_writes_and_mirrors_refuse_but_fresh_DB_auto_admits(tmp_path):
    import oc_room
    with database(tmp_path / "old.sqlite3", old=True) as (store, writer):
        assert rows(store, "alloc_look_state", "WHERE scope='*'")[0]["imported_w6_at"] is None
        before = fingerprint(store)
        result = cli(store, "queue", "set", P, "--class", "critical")
        assert oc_room.exit_code(result) == 5
        assert "w6_cutover_import_required" in json.dumps(result)
        mirror = Mirror(store)
        with pytest.raises(api().CoverageError, match="w6_cutover_import_required"):
            finish(need(api("engine.alloc.render"), "sync_queue_mirror")(store, mirror))
        assert fingerprint(store) == before and mirror.notes == []
        # Keeper must be harmless throughout the restart-before-import interval.
        call(writer, "reconcile_step", now=NOW, sealed_programs={P}, card_resumes={}, mail_states={})
        call(writer, "prune_step", now=NOW, after=None, limit=50)
        assert fingerprint(store) == before
    with database(tmp_path / "fresh.sqlite3") as (store, _):
        assert rows(store, "alloc_look_state", "WHERE scope='*'")[0]["imported_w6_at"] is not None
        assert oc_room.exit_code(cli(store, "queue", "set", P, "--class", "critical")) == 0


@pytest.mark.parametrize("method,kwargs", [
    ("allocator_queue", {"program": P}), ("allocator_holds", {"program": P}),
    ("allocator_spikes", {"family": "go"}), ("allocator_ladders", {"program": P}),
    ("allocator_directives", {"program": P}), ("allocator_actuations", {"program": P}),
    ("allocator_price_runs", {"run_id": "absent"}), ("allocator_artifacts", {"look_id": "absent"}),
    ("allocator_notices", {"scope": "cockpit_note"}),
])
def test_ordinary_absence_is_successful_empty_not_coverage_failure(tmp_path, method, kwargs):
    from engine.room import Room
    from engine.store import Store
    with database(tmp_path / "engine.sqlite3"):
        pass
    with Store.reader(tmp_path / "engine.sqlite3") as store:
        trace = []
        store.db.set_trace_callback(trace.append)
        result = need(Room.over(store), method)(**kwargs)
        assert result.get("ok", True), result
        assert items(result) == []
        assert not any(s.lstrip().upper().startswith(("CREATE ", "ALTER ", "INSERT ", "UPDATE ", "DELETE "))
                       for s in trace)


def test_report_is_one_WAL_generation_under_interleaved_commit(tmp_path, monkeypatch):
    import sqlite3
    from engine.room import Room
    from engine.store import Store
    path = tmp_path / "engine.sqlite3"
    with database(path) as (writer_store, _):
        queue(writer_store, note="Old generation")
        with Store.reader(path) as reader, Store.open(path) as other:
            changed = []
            def interleave(cursor, values):
                result = sqlite3.Row(cursor, values)
                columns = {description[0] for description in cursor.description}
                if not changed and columns & {"queue_key", "scope", "look_version", "budget_revision"}:
                    changed.append(True)
                    with other.write("alloc") as tx:
                        tx.execute("UPDATE alloc_queue SET note='New generation',version=version+1")
                        tx.execute("UPDATE alloc_look_state SET budget_revision=budget_revision+1 WHERE scope='*'")
                return result
            # SQLite calls the row factory after the read snapshot exists.
            # This also covers direct reader-connection queries and a single
            # joined query, without requiring Room's private query spelling.
            reader.db.row_factory = interleave
            report = unwrap(need(Room.over(reader), "allocator_report")())
            assert changed, "The race hook must run, not merely check a sequential report"
            assert report["schema"] == "allocator_report/1"
            generation = report["generation"]
            text = json.dumps(report)
            assert ("Old generation" in text, "New generation" in text) in ((True, False), (False, True))
            old = "Old generation" in text
            assert generation["queue_versions"][P] == (1 if old else 2)
            assert generation["budget_revision"] == (0 if old else 1)
            assert set(generation) >= {"look_version", "ladders_revision", "budget_revision",
                                       "queue_versions", "hold_versions", "policy_versions"}


@pytest.mark.parametrize("kind", ["queue", "ladders"])
def test_delayed_mirror_takes_real_flock_and_rereads_latest_commit(tmp_path, monkeypatch, kind):
    from engine.store import Store
    render = api("engine.alloc.render")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = tmp_path / "engine.sqlite3"
    with database(path) as (store, _):
        queue(store, note="Old mirror content")
        insert(store, "alloc_ladders", ladder_id="global:*:implementers", scope_kind="global", scope_key="*",
               ladder_name="implementers", updated_at=NOW, updated_by="fixture", source="dan")
        entered, release = threading.Event(), threading.Event()
        actual = fcntl.flock
        lock_calls = []
        def delayed(fd, operation):
            assert not store.db.in_transaction
            lock_calls.append(operation)
            if operation & fcntl.LOCK_EX and not entered.is_set():
                entered.set()
                assert release.wait(15), "The test writer did not release the mirror"
            return actual(fd, operation)
        monkeypatch.setattr(fcntl, "flock", delayed)
        mirror = Mirror(store)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(lambda: finish(need(render, f"sync_{kind}_mirror")(store, mirror)))
            try:
                assert entered.wait(15), "Mirror did not acquire its per-page flock"
                with Store.open(path) as other:
                    with other.write("alloc") as tx:
                        tx.execute("UPDATE alloc_queue SET note='Newest mirror content',version=version+1")
                        tx.execute("UPDATE alloc_ladders SET ladder_name='Newest ladder',version=version+1")
            finally:
                release.set()
            pending.result(timeout=15)
        assert lock_calls and mirror.notes
        text = str(mirror.notes[-1][1])
        assert ("Newest mirror content" if kind == "queue" else "Newest ladder") in text
        assert "mirror_generation" in text


def test_import_dry_run_idempotence_anti_clobber_and_field_map(tmp_path):
    q, l, c = legacy_files(tmp_path)
    source = queue_note().replace("class: important", "class: ordinary").replace("care: flexible", "care: Novel CARE")
    with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
        before = fingerprint(store)
        preview = import_notes(store, source, l.read_text(), c, dry_run=True)
        assert not preview.get("errors"), preview
        assert fingerprint(store) == before
        applied = import_notes(store, source, l.read_text(), c, dry_run=False)
        assert not applied.get("errors"), applied
        row = rows(store, "alloc_queue")[0]
        assert (row["class"], row["care"], row["state"]) == ("important", "novel care", "active")
        assert rows(store, "alloc_look_state", "WHERE scope='*'")[0]["imported_w6_at"] is not None
        assert rows(store, "alloc_ladders", "WHERE scope_kind='crunch_overlay' AND scope_key='boom'")
        before = fingerprint(store)
        import_notes(store, source, l.read_text(), c, dry_run=False)
        assert fingerprint(store) == before
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_queue SET note='Newer Dan edit',version=version+1,updated_at=?",
                       (NOW + 100000,))
        report = import_notes(store, source, l.read_text(), c, dry_run=False)
        assert rows(store, "alloc_queue")[0]["note"] == "Newer Dan edit"
        assert "skipped_newer_in_db" in json.dumps(report)


@pytest.mark.parametrize("klass,care,expected_class,expected_care,warned", [
    ("ordinary", "flexible", "important", "flexible", False),
    ("not a class", "open", "important", "open", True),
    ("critical", "", "critical", "flexible", False),
    ("background", " CAREFUL ", "background", "careful", False),
    ("important", " New Care ", "important", "new care", True),
])
def test_import_class_coercion_and_care_preservation_are_not_the_same_rule(
        tmp_path, klass, care, expected_class, expected_care, warned):
    _, l, c = legacy_files(tmp_path)
    note = ("```yaml\nallocator_queue:\n"
            f"  - program: \"{P}\"\n    class: {json.dumps(klass)}\n    care: {json.dumps(care)}\n```\n")
    with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
        report = import_notes(store, note, l.read_text(), c, dry_run=False)
        assert not report.get("errors"), report
        row = rows(store, "alloc_queue")[0]
        assert (row["class"], row["care"], row["state"]) == (expected_class, expected_care, "active")
        if warned:
            assert report.get("warnings"), "Unknown class or care must remain visible as an importer warning"


@pytest.mark.parametrize("release,kind", [
    ("dan", "manual"), ("resume", "resume"),
    (f"sealed {Q} {R}", "sealed"), ("at 2026-12-12T00:00:00Z", "at"),
])
def test_import_release_rules_are_typed_and_blockers_are_normalized(tmp_path, release, kind):
    _, l, c = legacy_files(tmp_path)
    note = (f'```yaml\nallocator_queue:\n  - program: "{P}"\n'
            f'    hold: "Wait for the named event."\n    release: "{release}"\n'
            '    held_at: "2026-12-11T00:00:00Z"\n```\n')
    with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
        report = import_notes(store, note, l.read_text(), c, dry_run=False)
        assert not report.get("errors"), report
        row = rows(store, "alloc_holds")[0]
        assert row["release_kind"] == kind
        assert (row["release_at"] is not None) is (kind == "at")
        if kind == "manual":
            assert row["owner_kind"] == "dan"
        if kind == "sealed":
            assert {r["blocker_program"] for r in rows(store, "alloc_hold_blockers")} == {Q, R}


@pytest.mark.parametrize("broken", [
    "```yaml\nallocator_queue: [broken\n```",
    '```yaml\nallocator_queue:\n  - program: "[ap:PROG01]"\nspikes:\n'
    '  - {from: "2026-12-11T00:00:00Z", release_by: "2026-12-12T00:00:00Z", pace: 1.1}\n```',
])
def test_import_malformed_active_yaml_is_zero_writes(tmp_path, broken):
    _, l, c = legacy_files(tmp_path)
    with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
        before = fingerprint(store)
        try:
            report = import_notes(store, broken, l.read_text(), c, dry_run=False)
        except (api().CoverageError, ValueError):
            pass
        else:
            assert report.get("errors"), report
        assert fingerprint(store) == before


def test_import_restores_state_overlap_and_pre_backfill_look_actions(tmp_path):
    q, l, c = legacy_files(tmp_path)
    state = tmp_path / "legacy"
    (state / "looks").mkdir(parents=True)
    (state / "state.json").write_text(json.dumps({
        "mode": "acting", "last_look_at": NOW-20,
        "spend_cursor": {"at": NOW-20, "started_at": NOW-100, "seen": {"old-call": NOW-30}},
        "programs": {P: {"window_ledger": {"window-1": {"spent": 3}},
                         "demand_exposure": [[NOW-30, 1]], "start_attempted": True}},
    }))
    action = {"id": "legacy-start", "kind": "start", "key": P, "program": P, "at": NOW-20,
              "attempted": True, "arguments": ["quick", P], "result": {"exit_code": 0},
              "receipt": {"delivery_state": "unknown"}, "after": {"lines": 1}}
    (state / "looks" / "old.json").write_text(json.dumps({"look": NOW-20, "actions": [action]}))
    (state / "looks" / "old.problem.json").write_text('{"schema":"seat-allocation-problem/2"}')
    with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
        result = import_notes(store, q.read_text(), l.read_text(), c, dry_run=False, state_dir=state)
        assert not result.get("errors"), result
        look = rows(store, "alloc_look_state", "WHERE scope='*'")[0]
        assert look["spend_started_at"] == NOW-100
        assert json.loads(look["spend_seen_json"]) == {"old-call": NOW-30}
        assert rows(store, "alloc_actuations", "WHERE kind='start'")
        assert rows(store, "alloc_artifacts", "WHERE artifact_kind='problem_input'")
        assert json.loads(rows(store, "alloc_queue")[0]["window_ledger_json"])["window-1"]["spent"] == 3


def test_crunch_git_revision_is_required_when_current_file_has_no_ladders(tmp_path, monkeypatch):
    q, l, _ = legacy_files(tmp_path)
    empty = tmp_path / "no-crunch.json"
    empty.write_text("{}")
    with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
        try:
            answer = cli(store, "import-w6", "--apply", "--allow-offline-test",
                         "--queue-file", str(q), "--ladders-file", str(l), "--crunch-file", str(empty))
        except api().CoverageError:
            pass
        else:
            from oc_room import exit_code
            assert exit_code(answer) == 5
        assert rows(store, "alloc_queue") == []
        answer = cli(store, "import-w6", "--apply", "--allow-offline-test", "--queue-file", str(q),
                     "--ladders-file", str(l), "--crunch-git-rev", BASE)
        assert unwrap(answer)
        assert rows(store, "alloc_ladders", "WHERE scope_kind='crunch_overlay' AND scope_key='boom'")


def resident_observations(monkeypatch):
    """Only service/HTTP observations are fake; the importer scans real /proc."""
    import oc_engine
    current = subprocess.run(["git", "-C", str(Path(__file__).resolve().parents[1]), "rev-parse", "HEAD"],
                             capture_output=True, text=True, check=True, timeout=10).stdout.strip()
    monkeypatch.setattr(oc_engine, "keeper_source", lambda *a, **kw: {"commit": current})
    payload = json.dumps({"companion_source": {"commit": current}}).encode()
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(payload))
    actual = subprocess.run
    def commands(argv, *args, **kwargs):
        if isinstance(argv, (list, tuple)) and argv and str(argv[0]) == "systemctl":
            return subprocess.CompletedProcess(argv, 3, "inactive\n", "")
        return actual(argv, *args, **kwargs)
    monkeypatch.setattr(subprocess, "run", commands)


def old_card_done_writer(tmp_path, page):
    """A live pre-cutover removal worker with the published-source argv witness.

    The transport is a file, not live Workflowy. The worker publishes B only
    after receiving the parent's byte, so A -> B is deterministic.
    """
    code = ("import pathlib,sys; sys.stdout.write('ready\\n'); sys.stdout.flush(); "
            "sys.stdin.read(1); pathlib.Path(sys.argv[2]).write_text(sys.argv[3])")
    argv_path = f"/var/lib/opencode-companion/runtime/opencode-companion/{BASE}/scripts/oc_allocator_queue.py"
    child = subprocess.Popen([sys.executable, "-c", code, argv_path, str(page), queue_note(())],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True)
    assert child.stdout.readline().strip() == "ready"
    return child


def test_cutover_A_B_C_race_blocks_live_old_writer_before_any_page_read(tmp_path, monkeypatch):
    import oc_room
    q, l, c = legacy_files(tmp_path)
    resident_observations(monkeypatch)
    old = old_card_done_writer(tmp_path, q)
    try:
        with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
            before = fingerprint(store)
            blocked = cli(store, "import-w6", "--apply", "--queue-file", str(q),
                          "--ladders-file", str(l), "--crunch-file", str(c))
            assert oc_room.exit_code(blocked) == 5
            assert str(old.pid) in json.dumps(blocked), "Every blocking legacy PID must be named"
            assert fingerprint(store) == before and q.read_text() == queue_note()
            old.stdin.write("x")
            old.stdin.flush()
            assert old.wait(timeout=15) == 0
            assert q.read_text() == queue_note(())  # B: the acknowledged removal.
            imported = cli(store, "import-w6", "--apply", "--queue-file", str(q),
                           "--ladders-file", str(l), "--crunch-file", str(c))
            assert oc_room.exit_code(imported) == 0, imported
            assert not rows(store, "alloc_queue", "WHERE program=? AND state!='removed'", (P,))
            mirror = Mirror(store)
            finish(need(api("engine.alloc.render"), "sync_queue_mirror")(store, mirror))
            assert P not in str(mirror.notes[-1][1])
    finally:
        if old.poll() is None:
            old.kill()
        old.wait(timeout=15)


def test_protection_removed_cutover_counterexample_reproduces_lost_removal(tmp_path):
    q, l, c = legacy_files(tmp_path)
    old = old_card_done_writer(tmp_path, q)
    try:
        with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
            # Deliberately bypass CLI drain: import A before the old actor exits.
            import_notes(store, q.read_text(), l.read_text(), c, dry_run=False)
            old.stdin.write("x")
            old.stdin.flush()
            assert old.wait(timeout=15) == 0
            assert P not in q.read_text()  # B really removed P.
            mirror = Mirror(store)
            finish(need(api("engine.alloc.render"), "sync_queue_mirror")(store, mirror))
            assert P in str(mirror.notes[-1][1])  # C restores P: the exact forbidden harm.
    finally:
        if old.poll() is None:
            old.kill()
        old.wait(timeout=15)


def test_export_mirrors_round_trips_the_live_input_fields(tmp_path):
    q, l, c = legacy_files(tmp_path)
    with database(tmp_path / "engine.sqlite3") as (store, _):
        import_notes(store, q.read_text(), l.read_text(), c, dry_run=False)
        hold(store, release_kind="sealed", reason_text="Wait for both blockers")
        for blocker in (Q, R):
            insert(store, "alloc_hold_blockers", hold_id="hold-1", blocker_program=blocker)
        mirror = Mirror(store)
        render = api("engine.alloc.render")
        finish(need(render, "sync_queue_mirror")(store, mirror))
        finish(need(render, "sync_ladders_mirror")(store, mirror))
        assert len(mirror.notes) == 2
        with database(tmp_path / "restored.sqlite3") as (restored, _):
            import_notes(restored, mirror.notes[0][1], mirror.notes[1][1], c, dry_run=False)
            keys = ("program", "words", "note", "class", "care", "unlined")
            assert [tuple(r[k] for k in keys) for r in rows(restored, "alloc_queue")] == [
                tuple(r[k] for k in keys) for r in rows(store, "alloc_queue")]
            assert {r["blocker_program"] for r in rows(restored, "alloc_hold_blockers")} == {Q, R}


def test_keeper_startup_alloc_step_retention_and_detached_reclaim(tmp_path, monkeypatch):
    from engine.keeper import Keeper
    from engine.store import Store
    with Store.open(tmp_path / "engine.sqlite3") as store:
        keeper = Keeper(store, boot_at=NOW, clock=lambda: NOW)
        assert set(api().ALLOC_TABLES) <= {r["name"] for r in store.read("SELECT name FROM sqlite_master")}
        assert any(getattr(s, "name", getattr(s, "key", "")) == "alloc:retention" for s in keeper._hk_slots)
        queue(store)
        hold(store, release_kind="at", release_at=NOW)
        call(keeper, "_alloc_step", now=NOW)
        assert rows(store, "alloc_holds")[0]["state"] == "released"
        # The source assertion complements runtime reconciliation: no file
        # unlinks in a pass, and reclaim is a detached launcher, not a wait.
        import engine.keeper as module
        source = Path(module.__file__).read_text()
        assert "reclaim-artifacts" in source and "start_new_session=True" in source.replace(" ", "")
        assert "alloc:retention" in source and "prune_step" in source


def test_engine_policy_and_admission_use_SQLite_with_Workflowy_forbidden(tmp_path, monkeypatch):
    import oc_common
    import oc_seat_posture as posture
    from engine.seats import policy
    from engine.switchboard import admission
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.delenv("OC_STATUS_PAGE", raising=False)
    def forbidden(*a, **kw):
        raise AssertionError("Engine allocator inputs must not read Workflowy")
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", forbidden)
    monkeypatch.setattr(oc_common, "Workflowy", forbidden)
    monkeypatch.setattr(posture, "neon_validation_closed", lambda: None)
    monkeypatch.setattr(posture, "read_bands", lambda: ({"chatgpt": "cold"}, NOW, None))
    monkeypatch.setattr(admission, "_running", lambda *a: 0)  # Explicitly retained external observation.
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store, **{"class": "critical"})
        writer.set_policy(P, lines_cap=2, source="seed", updated_by="fixture")
        insert(store, "alloc_ladders", ladder_id="global:*:implementers", scope_kind="global", scope_key="*",
               ladder_name="implementers", roles_json='["implementer"]',
               updated_at=NOW, updated_by="fixture", source="dan")
        policy._CRITICAL.update(at=None, cores=None)
        assert "PROG01" in policy.critical_programs(now=NOW)
        ok, why = admission.read({"program": P, "agent": "quick-sol61-xhigh", "command": []})
        assert ok, why
