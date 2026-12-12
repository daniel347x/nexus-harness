"""Immutable L7WER9 rev 6 section 9, P2, including Tower B1 and B2.

The migration adapter supplies real Store/Meta and a disk-backed external records
feed through whichever declared internal argument the implementation uses.
Publication is the explicitly injectable deployment fact. The old-writer predicate
itself is never replaced: it reads real child /proc entries or the named Stage 5
/proc fixture. No fixture precomputes a migration answer.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys

import pytest

from engine.meta import index, records
from engine.store import Store
import test_w6_engine_once_islands as H
from test_w6_engine_once_islands import db
import test_w6_prog_records_typed as G

BASE = "fa0fcedf717fa08b0027567ab4cc3edc8453a757"
PROGRAM_COLS = {"sensitivity_class", "job_ap", "card_node_uuid", "working_notes_uuid", "skyview_ap",
                "brief_ap", "project_map_ap", "source_commit"}
SESSION_COLS = {"has_card1", "job_root_ap", "worktree_path", "repo_root", "seat_role_id",
                "record_dock_uuid", "assignment_purpose"}


def ensure_all(store):
    prog = H.prog_for(store, migrated=False)
    records.ensure(store)
    index.ensure(store)
    return prog


def test_meta_programs_8_cols_no_profile_legacy_policy_triggers_and_durable_truth(db):
    prog = ensure_all(db)
    assert PROGRAM_COLS <= H.columns(db, "meta_programs")
    assert "profile" not in H.columns(db, "meta_programs")
    assert not {"meta_program_truth", "meta_leg_landings", "meta_records", "meta_retypes"} & set(index.TABLES)
    with db.write("meta") as tx:
        tx.execute("INSERT INTO meta_program_truth(handle,core,kind,sensitivity_class,job_ap,updated_at) "
                   "VALUES (?,?,?,?,?,?)", (H.SIGNAL, "SWSMP1", "full", "company_restricted", "[ap:JOB001]", H.T))
        tx.execute("INSERT INTO meta_leg_landings(socket,status,outcome,landing_source,result_execution_id,"
                   "result_input_uuid,updated_at) VALUES (?,?,?,?,?,?,?)",
                   (H.SOCKET, "done", "done", "typed_api", H.E, H.I, H.T))
        index.put_program(tx, {"handle": H.SIGNAL, "core": "SWSMP1", "kind": "quick", "version": 1})
    row = H.one(db, "SELECT * FROM meta_programs WHERE handle=?", (H.SIGNAL,))
    assert (row["sensitivity_class"], row["job_ap"], row["kind"]) == (
        "company_restricted", "[ap:JOB001]", "full")
    prog.mark_engine_typed_migrated(at=H.T)
    for sql, args in (
        ("UPDATE meta_programs SET policy_json='{}' WHERE handle=?", (H.SIGNAL,)),
        ("INSERT INTO meta_programs(handle,policy_source) VALUES (?,?)", ("[ap:BAD001]", "root_policy")),
        ("UPDATE meta_programs SET sensitivity_class='other' WHERE handle=?", (H.SIGNAL,)),
    ):
        with pytest.raises(sqlite3.IntegrityError):
            with db.write("meta") as tx:
                tx.execute(sql, args)
    durable = {table: H.one(db, f"SELECT * FROM {table}") for table in ("meta_program_truth", "meta_leg_landings")}
    gate = prog.engine_typed_migrated_at(db)
    index.drop(db)
    for table, expected in durable.items():
        assert H.one(db, f"SELECT * FROM {table}") == expected
    assert prog.engine_typed_migrated_at(db) == gate
    index.ensure(db)
    with db.write("meta") as tx:
        index.put_program(tx, {"handle": H.SIGNAL, "core": "SWSMP1", "kind": "quick", "version": 2})
        index.put_leg(tx, {"socket": H.SOCKET, "status": "running"})
    assert H.one(db, "SELECT * FROM meta_programs")["sensitivity_class"] == "company_restricted"
    assert H.one(db, "SELECT * FROM meta_legs")["status"] == "done"


def test_meta_sessions_7_cols_and_has_card1_backfill(tmp_path):
    assert len(index.SCHEMA) >= 11, "P2 appends meta.index Step 11 after W4-E Step 10"
    with Store.open(tmp_path / "sessions.sqlite3") as db:
        H.prog_for(db, migrated=False)
        records.ensure(db)
        db.schema(index.SCHEMA_NAME, index.SCHEMA[:10])
        with db.write("meta") as tx:
            for backend, sid, facts in (("opencode", H.E, {"card1": {}}),
                                        ("claude", "cc-00000000-0000-4000-8000-000000000001", {}),
                                        ("antigravity", "agy-00000000-0000-4000-8000-000000000002",
                                         {"card1": None})):
                tx.execute("INSERT INTO meta_sessions(id,backend,facts) VALUES (?,?,?)",
                           (sid, backend, json.dumps(facts)))
        index.ensure(db)
        assert SESSION_COLS <= H.columns(db, "meta_sessions")
        assert {r["backend"]: r["has_card1"] for r in db.read("SELECT * FROM meta_sessions")} == {
            "opencode": 1, "claude": 0, "antigravity": 0}
        for field, value in (("has_card1", 2), ("assignment_purpose", "bogus"), ("job_root_ap", "not-an-ap")):
            with pytest.raises(sqlite3.IntegrityError):
                with db.write("meta") as tx:
                    tx.execute(f"UPDATE meta_sessions SET {field}=?", (value,))
        names = {r["name"] for r in db.read("PRAGMA index_list(meta_sessions)")}
        assert {"meta_sessions_has_card1", "meta_sessions_purpose"} <= names


def test_meta_legs_reuses_status_migrates_legacy_values_no_leg_status_and_meta_records_typed(tmp_path):
    assert len(index.SCHEMA) >= 11
    with Store.open(tmp_path / "legs.sqlite3") as db:
        H.prog_for(db, migrated=False)
        db.schema(index.SCHEMA_NAME, index.SCHEMA[:10])
        with db.write("meta") as tx:
            tx.execute("INSERT INTO meta_legs(socket,status) VALUES (?,?)", (H.SOCKET, "Historical free-form heading"))
        records.ensure(db)
        index.ensure(db)
        leg = H.one(db, "SELECT * FROM meta_legs")
        assert leg["status"] is None and leg["landing_heading_text"] == "Historical free-form heading"
        assert {"outcome", "landing_source", "landing_seq", "landing_heading_line", "landing_heading_text",
                "human_ap", "result_execution_id", "result_input_uuid"} <= H.columns(db, "meta_legs")
        for table in ("meta_legs", "meta_leg_landings"):
            assert "leg_status" not in H.columns(db, table)
        assert {"lane", "parent_unit_ap", "leg_ordinal", "owner_tenure_number", "consolidation_kind",
                "closure_state", "closure_policy", "settled_by_ap", "human_ap", "refs_json"} <= H.columns(
            db, "meta_records")
        with pytest.raises(sqlite3.IntegrityError):
            with db.write("meta") as tx:
                tx.execute("UPDATE meta_legs SET status='another free-form heading'")
        with db.write("meta") as tx:
            records.put(tx, [{"ap": H.SOCKET, "kind": "socket", "source": "birth", "rule": "explicit",
                              "typed_at": H.T, "list_version": 1, "program": H.P,
                              "lane": "program", "refs_json": "[]"}])
        for field, value in (("lane", "invented"), ("leg_ordinal", -1), ("owner_tenure_number", 0),
                             ("closure_state", "invented"), ("refs_json", "{}"), ("refs_json", "not JSON")):
            with pytest.raises(sqlite3.IntegrityError):
                with db.write("meta") as tx:
                    tx.execute(f"UPDATE meta_records SET {field}=?", (value,))
        before = H.logical_dump(db)
        with pytest.raises((ValueError, RuntimeError)):
            with db.write("meta") as tx:
                records.put(tx, [{"ap": "[ap:BAD001]", "kind": "not_in_the_kind_vocabulary",
                                  "source": "birth", "rule": "explicit", "typed_at": H.T, "list_version": 1}])
        assert H.logical_dump(db) == before


def test_meta_cursors_keeps_state_health_typed_bookmarks_no_cursor_state_and_singleton_meta_index_meta(tmp_path):
    assert len(index.SCHEMA) >= 11
    with Store.open(tmp_path / "cursors.sqlite3") as db:
        H.prog_for(db, migrated=False)
        records.ensure(db)
        db.schema(index.SCHEMA_NAME, index.SCHEMA[:10])
        legacy = {"sessions.version": "7", "index.identity": "old-index", "listing.programs": "3",
                  "listing.sessions": "4", "holds": '["A hold snapshot"]', "seatbases": '{"base": "kept"}'}
        with db.write("meta") as tx:
            for feed, cursor in legacy.items():
                tx.execute("INSERT OR REPLACE INTO meta_cursors(feed,cursor,state) VALUES (?,?,'ok')", (feed, cursor))
            H.adapt(H.need(index, "set_program_summary_cursor"), tx=tx, event_id=9, schema_version=1,
                    coverage_fingerprint="fixture", now=H.T)
        index.ensure(db)
        assert {"state", "store_identity", "cursor_kind", "cursor_int", "cursor_path", "cursor_offset"} <= H.columns(
            db, "meta_cursors")
        assert "cursor_state" not in H.columns(db, "meta_cursors")
        assert not db.read("SELECT feed FROM meta_cursors WHERE feed IN "
                           "('sessions.version','index.identity','listing.programs','listing.sessions',"
                           "'holds','seatbases','program_summaries')")
        singleton = H.one(db, "SELECT * FROM meta_index_meta")
        assert (singleton["id"], singleton["index_identity"], singleton["sessions_version"],
                singleton["listing_programs_rev"], singleton["listing_sessions_rev"],
                singleton["summaries_event_id"]) == (1, "old-index", 7, 3, 4, 9)
        assert json.loads(singleton["holds_snapshot_json"]) == ["A hold snapshot"]
        assert json.loads(singleton["seatbases_json"]) == {"base": "kept"}
        with db.write("meta") as tx:
            H.adapt(index.set_cursor, tx=tx, feed="records", cursor=42, cursor_kind="int", cursor_int=42,
                    store_identity="records-source", now=H.T)
            H.adapt(index.set_cursor, tx=tx, feed="history.facts", cursor=json.dumps(["facts.jsonl", 17]),
                    cursor_kind="path", cursor_path="facts.jsonl", cursor_offset=17,
                    store_identity="history-source", now=H.T)
            index.advance(tx, index.LISTING_PROGRAMS)
        bookmark = H.one(db, "SELECT * FROM meta_cursors WHERE feed='records'")
        assert (bookmark["state"], bookmark["store_identity"], bookmark["cursor_kind"], bookmark["cursor_int"]) == (
            "ok", "records-source", "int", 42)
        path = H.one(db, "SELECT * FROM meta_cursors WHERE feed='history.facts'")
        assert (path["cursor_path"], path["cursor_offset"]) == ("facts.jsonl", 17)
        assert H.one(db, "SELECT * FROM meta_index_meta")["listing_programs_rev"] == 4


class Migration:
    """Signature adapter for the open internal migrator seam, not a second migrator."""
    def __init__(self, store, wf, monkeypatch, proc_root):
        self.module = H.load("engine.meta.typed_migrate")
        self.store, self.wf = store, wf
        self.meta, self.records = G.install_external(monkeypatch, store, wf)
        self.proc_root = Path(proc_root)
        self.proc_root.mkdir(exist_ok=True)
        self.required_ancestor = subprocess.run(
            ["git", "-C", str(H.ROOT), "rev-parse", "HEAD"], check=True, capture_output=True,
            text=True, timeout=30).stdout.strip()
        self.published = True
        self.checks = []
        name = next((n for n in ("active_old_writers", "_active_old_writers") if hasattr(self.module, n)), None)
        assert name, "The complete admitted-launch cohort predicate must exist"
        original = getattr(self.module, name)
        original = getattr(original, "_w6_original", original)

        def real_cohort(*args, **kwargs):
            return H.adapt(original, proc_root=str(self.proc_root), required_ancestor=self.required_ancestor)

        real_cohort._w6_original = original
        monkeypatch.setattr(self.module, name, real_cohort)
        self.cohort = real_cohort

        def publication(*args, **kwargs):
            self.checks.append("published")
            if not self.published:
                raise self.module.TypedMigrationOldWriterActive("Published head is still pre-W6.")
            return True

        publication_name = next((n for n in (
            "assert_published_head_descends_from_current_code", "_assert_published_head_descends_from_current_code")
            if hasattr(self.module, n)), None)
        assert publication_name, "The deployment monotonicity fact must be injectable"
        monkeypatch.setattr(self.module, publication_name, publication)
        if hasattr(self.module, "Workflowy"):
            monkeypatch.setattr(self.module, "Workflowy", lambda *a, **kw: wf)

    def call(self, name, plan=None):
        return G.run(H.adapt(H.need(self.module, name), store=self.store, meta=self.meta,
                            records=self.records, records_feed=self.records, feed=self.records,
                            wf=self.wf, workflowy=self.wf, source=self.records,
                            plan=plan, snapshot=plan, proc_root=str(self.proc_root),
                            required_ancestor=self.required_ancestor, now=H.T, at=H.T, clock=lambda: H.T))

    def plan(self):
        return self.call("plan_typed_migration")

    def apply(self, plan=None):
        return self.call("apply_typed_migration", self.plan() if plan is None else plan)

    def verify(self):
        return self.call("verify_typed_migration")

    def adopt(self):
        return self.call("adopt_late_external_writes")


def migration_world(db, tmp_path, monkeypatch, *, full=False):
    ensure_all(db)
    wf = G.documents(tmp_path, full=full)
    H.seed_program(db, kind="full" if full else "quick", root_id=G.node_uuid(H.P))
    H.seed_program(db, H.SIGNAL, root_id=G.node_uuid(H.SIGNAL))
    return Migration(db, wf, monkeypatch, tmp_path / "proc")


def test_typed_migrate_fail_closed_active_vs_sealed_malformed(db, tmp_path, monkeypatch):
    m = migration_world(db, tmp_path, monkeypatch)
    m.wf.change(H.P, m.wf.note(H.P) + "\n```yaml\nprogram_pause: [unterminated\n```\n")
    before = H.logical_dump(db)
    with pytest.raises(m.module.TypedMigrationRefused):
        m.apply()
    assert H.logical_dump(db) == before
    # An inactive historical root is warned about rather than blocking active work.
    with db.write("meta") as tx:
        tx.execute("UPDATE meta_programs SET status='sealed' WHERE handle=?", (H.P,))
    result = H.data(m.apply())
    assert "skipped_sealed_malformed" in json.dumps(result)
    assert "legacy_yaml_malformed" in json.dumps(result)
    assert H.one(db, "SELECT * FROM meta_program_truth WHERE handle=?", (H.SIGNAL,))[
        "sensitivity_class"] == "company_restricted"


def test_typed_migrate_seeds_sample_swarm_and_idempotent(db, tmp_path, monkeypatch):
    m = migration_world(db, tmp_path, monkeypatch)
    # The mandatory fail-closed seed cannot be replaced with a silent standard
    # default if the external Sample Swarm source cannot be read.
    m.wf.reload()
    signal_node = m.wf.nodes.pop(H.SIGNAL)
    m.wf.flush()
    before = H.logical_dump(db)
    with pytest.raises(m.module.TypedMigrationRefused):
        m.apply()
    assert H.logical_dump(db) == before
    m.wf.nodes[H.SIGNAL] = signal_node
    m.wf.flush()
    before = H.logical_dump(db)
    plan = m.plan()
    assert H.logical_dump(db) == before
    m.published = False
    with pytest.raises(m.module.TypedMigrationOldWriterActive):
        m.apply(plan)
    assert H.logical_dump(db) == before
    m.published = True
    m.apply(plan)
    prog = H.load("engine.prog.store").ProgRecords
    assert prog.engine_typed_migrated_at(db) is not None
    assert prog.engine_typed_verified_at(db) is None
    assert prog.program_config(db, H.P) is not None and prog.program_config(db, H.SIGNAL) is not None
    assert H.one(db, "SELECT * FROM meta_program_truth WHERE handle=?", (H.SIGNAL,))[
        "sensitivity_class"] == "company_restricted"
    digests = prog.cutover_digests(db)
    assert set(digests) >= {H.P, H.SIGNAL}
    assert type(digests[H.P]["policy_cutover_version"]) is int
    assert digests[H.P]["pause_cutover_version"] is None
    committed = H.logical_dump(db)
    assert H.data(m.apply())["already_migrated"] is True
    assert H.logical_dump(db) == committed
    assert H.data(m.verify())["verified"] is True and prog.engine_typed_verified_at(db) is not None


def old_pause_main():
    """Child bootstrap: execute the exact pinned old oc_pause, with private external IO."""
    import inspect
    from engine.room import Room
    import oc_meta
    import oc_pause
    import oc_seal
    import oc_history_settings
    args = sys.argv[1:]
    if args[:2] == ["-X", "utf8"]:
        args = args[2:]
    script, args = args[0], args[1:]
    spec = importlib.util.spec_from_file_location("w6_pinned_old_pause", script)
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    parsed = old.parser().parse_args(args)
    engine_path = os.environ["W6_ENGINE_FILE"]
    wf = G.FileWorkflowy(os.environ["W6_EXTERNAL_FILE"])
    oc_seal.client = lambda: wf
    oc_seal.quiescence = lambda *a, **kw: (True, ["Fixture hosts are quiet."], [])
    orig_registry_history = oc_seal.registry_history
    if list(inspect.signature(orig_registry_history).parameters)[1:2] == ["program"]:
        async def compat_registry_history(client, target):
            if not (isinstance(target, str) and target.startswith("[ap:") and target.endswith("]")):
                return await orig_registry_history(client, parsed.program)
            return await orig_registry_history(client, target)
        oc_seal.registry_history = compat_registry_history
    old.clock = lambda: H.T + 1

    def isolated_room(cls, path=None):
        own = Store.reader(path or engine_path)
        return Room.over(own, meta=H.meta_for(own, G.FileRecords(wf), now=H.T + 1), clock=lambda: H.T + 1)

    Room.open = classmethod(isolated_room)
    with Store.open(engine_path) as store:
        meta = H.meta_for(store, G.FileRecords(wf), now=H.T + 1)
        oc_meta.open_meta = lambda **kw: meta
        # These are native read observations; the old production act, OS lock and
        # exact-text Workflowy write path remain intact.
        raise SystemExit(asyncio.run(old.run(parsed)))


@contextmanager
def suspended_launcher(tmp_path, stage, wf, db):
    """Materialize the real shells privately; stop immediately before their exec seam."""
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "--quiet", "--shared", "--no-checkout", str(H.ROOT), str(checkout)],
                   check=True, capture_output=True, timeout=60)
    subprocess.run(["git", "-C", str(checkout), "update-ref", "refs/remotes/origin/main", BASE],
                   check=True, capture_output=True, timeout=30)
    scripts = checkout / "scripts"
    scripts.mkdir()
    runtime = tmp_path / "runtime"
    target = runtime / "opencode-companion" / BASE
    bound = target / "scripts"
    bound.mkdir(parents=True)
    (target / ".published-source.json").write_text(json.dumps({"schema": 1, "commit": BASE}), encoding="utf-8")
    source = (H.ROOT / "scripts/source_entry.sh").read_text(encoding="utf-8")
    source = source.replace('"/var/lib/opencode-companion/runtime"', json.dumps(str(runtime)))
    oc = (H.ROOT / "scripts/oc.sh").read_text(encoding="utf-8")
    stop = 'printf "W6 stopped before exec\\n"; kill -STOP $$\n'
    if stage == 2:
        source = source.replace('exec /bin/bash "$_TARGET/$_ENTRY" "$@"',
                                stop + 'exec /bin/bash "$_TARGET/$_ENTRY" "$@"')
    else:
        oc = oc.replace('exec "$PY" -X utf8 "$_OC_SCRIPT" "$@"',
                        stop + 'exec "$PY" -X utf8 "$_OC_SCRIPT" "$@"')
    (scripts / "source_entry.sh").write_text(source, encoding="utf-8")
    (bound / "oc.sh").write_text(oc, encoding="utf-8")
    pinned = subprocess.run(["git", "-C", str(H.ROOT), "show", BASE + ":scripts/oc_pause.py"],
                            check=True, capture_output=True, text=True, timeout=30).stdout
    (bound / "oc_pause.py").write_text(pinned, encoding="utf-8")
    bootstrap = tmp_path / "bootstrap.py"
    bootstrap.write_text(f"import sys\nsys.path.insert(0, {str(H.ROOT / 'scripts')!r})\n"
                         "from test_w6_meta_schema_migrate import old_pause_main\nold_pause_main()\n",
                         encoding="utf-8")
    python = tmp_path / "private-python"
    python.write_text(f"#!/bin/bash\nexec {sys.executable!r} {str(bootstrap)!r} \"$@\"\n", encoding="utf-8")
    python.chmod(0o700)
    (bound / "_oc_wsl_env.sh").write_text(f"PY={str(python)!r}\n", encoding="utf-8")
    env = {**os.environ, "W6_EXTERNAL_FILE": str(wf.path), "W6_ENGINE_FILE": str(db.path)}
    argv = (["bash", str(scripts / "source_entry.sh"), "scripts/oc.sh", "--"] if stage == 2
            else ["bash", str(bound / "oc.sh")])
    child = subprocess.Popen([*argv, "pause", H.P, "--by", "Dan", "--json"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        assert select.select([child.stdout], [], [], 30)[0], "Launcher never reached its fixture exec seam"
        assert child.stdout.readline().strip() == "W6 stopped before exec"
        _, status = os.waitpid(child.pid, os.WUNTRACED)
        assert os.WIFSTOPPED(status)
        cmdline = Path(f"/proc/{child.pid}/cmdline").read_bytes()
        assert b"oc_pause.py" not in cmdline, "This proof must cover a shell with no Python writer running"
        yield child
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=30)


@pytest.mark.exclusive
def test_typed_migrate_admitted_shell_cohort_blocks_cutover_and_preserves_pause(tmp_path, monkeypatch):
    from engine.room import Room
    for stage in (2, 3):
        folder = tmp_path / f"stage-{stage}"
        folder.mkdir()
        with Store.open(folder / "engine.sqlite3") as db:
            m = migration_world(db, folder, monkeypatch)
            with suspended_launcher(folder, stage, m.wf, db) as shell:
                (m.proc_root / str(shell.pid)).symlink_to(Path("/proc") / str(shell.pid), target_is_directory=True)
                assert m.cohort(), "The real predicate missed the admitted old shell"
                before = H.logical_dump(db)
                with pytest.raises(m.module.TypedMigrationOldWriterActive):
                    m.apply()
                assert H.logical_dump(db) == before
                with pytest.raises(m.module.TypedMigrationOldWriterActive):
                    m.verify()
                assert H.logical_dump(db) == before
                os.kill(shell.pid, signal.SIGCONT)
                stdout, stderr = shell.communicate(timeout=60)
                assert shell.returncode == 0, stdout + stderr
                (m.proc_root / str(shell.pid)).unlink()
            assert "program_pause:" in m.wf.note(H.P), "The accepted old pause must really reach external storage"
            m.apply()
            assert H.data(m.verify())["verified"] is True
            answer = Room.over(db, meta=m.meta, clock=lambda: H.T + 2).program(H.P)
            assert answer["data"]["paused"] is True
    # Stages 1, 4 and 5 are /proc fixtures: never start a real Manager App.
    folder = tmp_path / "stage-5"
    folder.mkdir()
    with Store.open(folder / "engine.sqlite3") as db:
        m = migration_world(db, folder, monkeypatch)
        fixtures = (
            ["bash", "/checkout/scripts/oc.sh", "oc_pause.py", H.P],
            ["python3", "/checkout/scripts/oc_pause.py", H.P],
            ["python3", "/old/runtime/opencode-companion/" + BASE + "/transcription-pane/server.py"],
        )
        for argv in fixtures:
            pid = m.proc_root / "99123"
            pid.mkdir()
            (pid / "cmdline").write_bytes(b"\0".join(part.encode() for part in argv) + b"\0")
            (pid / "cwd").symlink_to(folder, target_is_directory=True)
            (pid / "status").write_text(
                f"Name:\tpython3\nUid:\t{os.getuid()}\t{os.getuid()}\t{os.getuid()}\t{os.getuid()}\n")
            assert m.cohort(), "The predicate missed an admitted writer fixture"
            before = H.logical_dump(db)
            with pytest.raises(m.module.TypedMigrationOldWriterActive):
                m.apply()
            with pytest.raises(m.module.TypedMigrationOldWriterActive):
                m.verify()
            assert H.logical_dump(db) == before
            assert H.load("engine.prog.store").ProgRecords.engine_typed_verified_at(db) is None
            for child in pid.iterdir():
                child.unlink()
            pid.rmdir()
        m.apply()
        assert H.data(m.verify())["verified"] is True


def append_pause(wf):
    wf.change(H.P, wf.note(H.P) + '\n```yaml\nprogram_pause:\n'
              '  paused_at: "2027-01-15T08:00:00Z"\n  by: Dan\n  via: cli\n'
              '  why: An accepted external pause.\n  ref: null\n'
              '  unpaused_at: null\n  unpaused_by: null\n  unpaused_via: null\n```\n')


def test_typed_migrate_external_source_freshness_and_late_old_writer_both_sides(db, tmp_path, monkeypatch):
    import oc_policy
    from engine.room import Room
    m = migration_world(db, tmp_path, monkeypatch, full=True)
    prog = H.load("engine.prog.store").ProgRecords(db, clock=lambda: H.T)
    original = H.one(db, "SELECT version FROM meta_programs WHERE handle=?", (H.P,))["version"]
    plan = m.plan()
    append_pause(m.wf)
    m.wf.change(G.STATE, m.wf.note(G.STATE).replace(G.STAGE, G.STAGE_A))
    assert H.one(db, "SELECT version FROM meta_programs WHERE handle=?", (H.P,))["version"] == original
    before = H.logical_dump(db)
    with pytest.raises(m.module.TypedMigrationStaleSnapshot):
        m.apply(plan)
    assert H.logical_dump(db) == before
    m.apply()
    assert H.data(prog.pause(db, H.P))["body"]["why"] == "An accepted external pause."
    assert H.data(prog.program_config(db, H.P))["body"]["stage_config_handle"] == G.STAGE_A
    # Side 2 is strictly post-COMMIT and pre-verify; no SQLite version is changed
    # by the accepted external pause and ConductorState selection.
    baseline = prog.cutover_digests(db)[H.P]
    assert type(baseline["pause_cutover_version"]) is int
    assert type(baseline["policy_cutover_version"]) is int
    m.wf.change(H.P, m.wf.note(H.P).replace("An accepted external pause.", "A later accepted external pause."))
    m.wf.change(G.STATE, m.wf.note(G.STATE).replace(G.STAGE_A, G.STAGE))
    external = m.wf.path.read_bytes()
    with pytest.raises(sqlite3.IntegrityError):
        with db.write("meta") as tx:
            tx.execute("UPDATE meta_programs SET policy_json='{}',stage_config_handle=? WHERE handle=?",
                       (G.STAGE, H.P))
    monkeypatch.setattr(Room, "holds", lambda self, *a, **kw: {"data": {"ok": True}})
    conflict = H.need(H.load("oc_records_check"), "MirrorDriftConflict")
    before = H.logical_dump(db)
    with pytest.raises(conflict):
        G.run(oc_policy.adopt_stage_configuration(db, m.wf, H.P, G.STAGE_A, caller=H.E))
    assert H.logical_dump(db) == before and m.wf.path.read_bytes() == external
    assert G.pause_cli("--by", "Dan", "--json") == 6
    assert H.logical_dump(db) == before and m.wf.path.read_bytes() == external
    assert G.sync_cli() == 6
    assert H.logical_dump(db) == before and m.wf.path.read_bytes() == external
    check = H.data(m.verify())
    assert check["verified"] is False and check["late_external_writes"]
    assert prog.engine_typed_verified_at(db) is None
    # The operator-facing exit code is also a contract, independent of the
    # internal verification result shape. Both factories open separate handles
    # so the real CLI's finally block cannot close this test's Store.
    import oc_room
    with monkeypatch.context() as cli_patch:
        def command_room(cls, *args, **kwargs):
            own = Store.open(db.path)
            return Room.over(own, meta=H.meta_for(own, G.FileRecords(m.wf)), clock=lambda: H.T)
        cli_patch.setattr(Room, "open", classmethod(command_room))
        cli_patch.setattr(Room, "open_commands", classmethod(command_room))
        assert G.run(oc_room.main(["typed-migrate", "--verify", "--json"])) == 5
    m.adopt()
    assert H.data(prog.pause(db, H.P))["body"]["why"] == "A later accepted external pause."
    assert H.data(prog.program_config(db, H.P))["body"]["stage_config_handle"] == G.STAGE
    latest = prog.cutover_digests(db)[H.P]
    assert latest["pause_cutover_version"] == H.data(prog.pause(db, H.P))["version"]
    assert latest["policy_cutover_version"] == H.data(prog.program_config(db, H.P))["version"]
    assert {r["kind"] for r in db.events()} >= {"prog.pause_changed", "prog.config_changed"}
    assert H.data(m.verify())["verified"] is True and prog.engine_typed_verified_at(db) is not None
    # Make updated_at equal to cutover on purpose: only integer version CAS can
    # distinguish the genuinely new SQLite act from an unchanged baseline.
    prog.set_pause(H.P, by="Dan", via="cli", paused_at=H.T + 50,
                   expected_version=latest["pause_cutover_version"])
    with db.write("prog") as tx:
        tx.execute("UPDATE prog_records SET updated_at=? WHERE program=? AND kind='pause'", (H.T, H.P))
    m.wf.change(H.P, m.wf.note(H.P).replace("A later accepted external pause.", "A competing external pause."))
    before = H.logical_dump(db)
    with pytest.raises(m.module.TypedMigrationConflict):
        m.adopt()
    assert H.logical_dump(db) == before
