"""The daily S8 pass judges all operation states on synthetic state and Library roots."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import tarfile
import threading

import pytest

import conductor_bookkeeping as B
import oc_history_settings
import oc_seal_ledger
import oc_step


NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


@pytest.fixture
def stores(tmp_path, monkeypatch):
    home, library = tmp_path / "home", tmp_path / "library"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    config = tmp_path / "history.json"
    config.write_text(json.dumps({"library_dir": str(library), "lock_dir": str(tmp_path / "locks")}))
    monkeypatch.setenv("OC_SESSION_HISTORY_CONFIG", str(config))
    from engine.store import Store
    import engine.prog as prog
    with Store.open() as engine:
        prog.ensure(engine)
        prog.ProgRecords(engine).mark_migrated()
    ledger = tmp_path / "engine" / "engine.sqlite3"   # where the seal records live now; never a Library file
    root = home / ".local/state/opencode-companion/conductor-bookkeeping"
    root.mkdir(parents=True)
    return root, library, ledger


def seed(root, key, *, core="PROG01", outcome="completed", age=1, whole=True):
    identity = ["uuid-" + core, "instruction-" + key, key]
    program = "[ap:" + core + "]"
    directory = root / core / B._digest(identity)
    directory.mkdir(parents=True, exist_ok=True)
    plan = {"kind": "step", "program": program,
            "context": {"root": {"id": identity[0], "ap_id": program}},
            "page": "[ap:PAGE01]", "instruction": identity[1], "operation": key}
    if whole:
        plan["context"]["tree"] = {"nodes": [{"note": "The repeated context. " * 1000}]}
        plan["input"] = {"run": {"id": key}, "note": "The exact submitted text.\n"}
        plan["state"] = {"note": "More discarded context."}
    saved = {"identity": identity, "input_sha256": B._digest("The exact submitted text.\n"),
             "submitted": "The exact submitted text.\n", "plan": plan}
    (directory / "input.json").write_text(json.dumps(saved))
    data = {"schema_version": 1, "kind": "step", "program": program,
            "identity": identity, "operation": key, "instruction": "[ap:PAGE01]",
            "input_sha256": saved["input_sha256"], "outcome": outcome,
            "steps": {}, "effects": {}, "produce": {}, "next": "The stored final receipt.",
            "journal": str(directory / "journal.json")}
    if outcome == "completed":
        data["finished_at"] = stamp(NOW - timedelta(days=age))
    (directory / "journal.json").write_text(json.dumps(data))
    (directory / "process.log").write_text("The exact process output.\n")
    (directory / "execution.lock").touch()
    return directory


def seal(core="PROG01", *, age=1):
    """Write one seal record through the ledger the pack reads (the engine store)."""
    oc_seal_ledger.append(core, int((NOW - timedelta(days=age)).timestamp() * 1000), "[ap:SEAL01]", "oc_seal")


def pack(root, library, **kwargs):
    return B.pack_finished(directory=root, library_directory=library, now=NOW, **kwargs)


def contents(path):
    with tarfile.open(path, "r:gz") as archive:
        return {member.name: archive.extractfile(member).read()
                for member in archive.getmembers() if member.isfile()}


def test_activation_cuts_finished_whole_inputs_and_preserves_returns_byte_for_byte(stores):
    root, library, _ledger = stores
    done = seed(root, "finished", age=1)
    pending = seed(root, "pending", outcome="still running")
    returns = done.parent / "returns.jsonl"
    original = b'{"return_id":"one","handled_at":"2026-12-19T12:00:00Z"}\n{"partial":'
    returns.write_bytes(original)
    result = pack(root, library)
    assert result["ok"] and result["cut"] == 1 and result["packed"] == 0
    assert "tree" not in json.loads((done / "input.json").read_text())["plan"]["context"]
    assert "tree" in json.loads((pending / "input.json").read_text())["plan"]["context"]
    assert returns.read_bytes() == original and not list(library.rglob("*.tar.gz"))
    status = json.loads((root / "pack-status.json").read_text())
    assert set(status) == {"at", "ok", "cut", "packed", "abandoned", "held_unreadable_seal",
                           "skipped_locked", "error"}
    assert status["at"] == stamp(NOW) and status["ok"]


def test_pack_reads_back_all_members_then_removes_and_extends_one_program_month(stores):
    root, library, _ledger = stores
    first = seed(root, "first", age=15, whole=False)
    expected = {first.name + "/" + path.name: path.read_bytes() for path in first.iterdir()}
    projection = first.parent / "returns.jsonl"
    projection.write_bytes(b'{"return_id":"kept whole"}\n')
    result = pack(root, library)
    assert result["ok"] and result["packed"] == 1 and not first.exists()
    archives = list(library.rglob("*.tar.gz"))
    assert len(archives) == 1 and contents(archives[0]) == expected
    second = seed(root, "second", age=16, whole=False)
    expected.update({second.name + "/" + path.name: path.read_bytes() for path in second.iterdir()})
    again = pack(root, library)
    assert again["packed"] == 1 and not second.exists()
    assert list(library.rglob("*.tar.gz")) == archives
    assert contents(archives[0]) == expected and projection.read_bytes() == b'{"return_id":"kept whole"}\n'


def test_locked_operation_is_not_cut_or_packed_and_next_run_takes_it(stores):
    root, library, _ledger = stores
    operation = seed(root, "locked", age=15)
    original = (operation / "input.json").read_bytes()
    with (operation / "execution.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        skipped = pack(root, library)
        assert skipped["ok"] and skipped["skipped_locked"] == 1
        assert skipped["cut"] == skipped["packed"] == 0 and operation.exists()
        assert (operation / "input.json").read_bytes() == original
    result = pack(root, library)
    assert result["cut"] == result["packed"] == 1 and not operation.exists()


@pytest.mark.parametrize("age, packed", [(1, 0), (14, 1), (15, 1)])
def test_unfinished_sealed_operation_is_abandoned_cut_and_aged_from_seal(stores, age, packed):
    root, library, _ledger = stores
    seal(age=age)
    operation = seed(root, "unfinished", outcome="unknown")
    result = pack(root, library)
    assert result["ok"] and result["cut"] == result["abandoned"] == 1
    assert result["packed"] == packed
    if packed:
        saved = contents(next(library.rglob("*.tar.gz")))
        journal = json.loads(saved[operation.name + "/journal.json"])
        accepted = json.loads(saved[operation.name + "/input.json"])
        assert not operation.exists()
    else:
        journal = json.loads((operation / "journal.json").read_text())
        accepted = json.loads((operation / "input.json").read_text())
    assert journal["outcome"] == "abandoned"
    assert journal["abandoned_at"] == stamp(NOW - timedelta(days=age))
    assert "tree" not in accepted["plan"]["context"]


@pytest.mark.parametrize("failure", ["owner raises", "unreadable file", "malformed file"])
def test_unreadable_seal_state_keeps_unfinished_input_and_is_counted(stores, monkeypatch, tmp_path, failure):
    root, library, ledger = stores
    operation = seed(root, "unfinished", outcome="failed")
    finished = seed(root, "finished")
    original = (operation / "input.json").read_bytes()
    if failure == "owner raises":
        def unavailable():
            raise OSError("The seal ledger is unavailable.")
        monkeypatch.setattr(oc_seal_ledger, "read", unavailable)
    elif failure == "unreadable file":
        monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "missing-engine"))
    else:
        ledger.write_bytes(b"not a sqlite database\n")
    result = pack(root, library)
    assert result["held_unreadable_seal"] == 1 and not result["ok"] and result["error"]
    assert result["cut"] == 1 and result["packed"] == result["abandoned"] == 0
    assert (operation / "input.json").read_bytes() == original
    assert json.loads((operation / "journal.json").read_text())["outcome"] == "failed"
    assert "tree" not in json.loads((finished / "input.json").read_text())["plan"]["context"]


def test_prune_pack_keeps_projection_until_last_operation_and_uses_same_month_file(stores):
    root, library, _ledger = stores
    seal()
    first = seed(root, "first", age=1)
    locked = seed(root, "locked", age=1)
    projection = first.parent / "returns.jsonl"
    original = b'{"return_id":"the complete program projection"}\n'
    projection.write_bytes(original)
    daily = pack(root, library)
    assert daily["packed"] == 0
    daily_status = (root / "pack-status.json").read_bytes()
    with (locked / "execution.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = pack(root, library, program="[ap:PROG01]", trimmed=True)
    assert result["packed"] == 1 and result["skipped_locked"] == 1
    assert not first.exists() and locked.exists() and projection.read_bytes() == original
    result = pack(root, library, program="[ap:PROG01]", trimmed=True)
    assert result["packed"] == 1 and not locked.exists() and not projection.exists()
    archives = list(library.rglob("*.tar.gz"))
    assert len(archives) == 1 and contents(archives[0])["returns.jsonl"] == original
    assert (root / "pack-status.json").read_bytes() == daily_status


def test_unsealed_program_keeps_returns_whole_even_when_history_trims_it(stores):
    root, library, _ledger = stores
    operation = seed(root, "trimmed", age=1)
    projection = operation.parent / "returns.jsonl"
    original = b'{"return_id":"an unsealed program keeps every original line"}\n'
    projection.write_bytes(original)
    result = pack(root, library, program="[ap:PROG01]", trimmed=True)
    assert result["ok"] and result["packed"] == 1 and not operation.exists()
    assert projection.read_bytes() == original
    assert "returns.jsonl" not in contents(next(library.rglob("*.tar.gz")))


def test_a_crash_before_final_publication_keeps_the_full_resume_input(stores):
    root, library, _ledger = stores
    unfinished = seed(root, "publication not finished")
    path = unfinished / "journal.json"
    data = json.loads(path.read_text())
    data["finished_at"] = None
    path.write_text(json.dumps(data))
    original = (unfinished / "input.json").read_bytes()
    done = seed(root, "published")
    result = pack(root, library)
    assert result["ok"] and result["cut"] == 1 and result["packed"] == 0
    assert (unfinished / "input.json").read_bytes() == original
    assert "tree" not in json.loads((done / "input.json").read_text())["plan"]["context"]


def test_readback_failure_keeps_sources_and_records_failed_daily_pass(stores, monkeypatch):
    root, library, _ledger = stores
    operation = seed(root, "unverified", age=15, whole=False)
    original = {path.name: path.read_bytes() for path in operation.iterdir()}

    def fail(*args, **kwargs):
        raise OSError("The Library pack failed its full readback.")

    monkeypatch.setattr(B, "_verify_pack", fail, raising=False)
    result = pack(root, library)
    assert not result["ok"] and result["packed"] == 0 and result["error"]
    assert operation.exists() and {path.name: path.read_bytes() for path in operation.iterdir()} == original
    assert not json.loads((root / "pack-status.json").read_text())["ok"]


def test_program_pack_lock_serializes_daily_and_prune_without_an_abort(stores):
    root, library, _ledger = stores
    operation = seed(root, "serialized", age=15, whole=False)
    entered = threading.Event()

    def run():
        entered.set()
        return pack(root, library)

    with (operation.parent / "pack.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with ThreadPoolExecutor() as pool:
            future = pool.submit(run)
            assert entered.wait(2)
            try:
                assert not future.done() and operation.exists()
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
            result = future.result(timeout=10)
    assert result["ok"] and result["packed"] == 1 and not operation.exists()


def test_legacy_finish_clock_survives_activation_and_dry_run_writes_nothing(stores):
    root, library, _ledger = stores
    operation = seed(root, "legacy", age=15)
    journal = operation / "journal.json"
    data = json.loads(journal.read_text())
    data.pop("finished_at")
    journal.write_text(json.dumps(data))
    finished = (NOW - timedelta(days=15)).timestamp()
    os.utime(journal, (finished, finished))
    before = {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    dry = pack(root, library, dry_run=True)
    assert dry["cut"] == dry["packed"] == 1 and dry["dry_run"]
    assert {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()} == before
    assert not list(library.rglob("*.tar.gz"))
    applied = pack(root, library)
    assert applied["cut"] == applied["packed"] == 1 and not operation.exists()
    saved = contents(next(library.rglob("*.tar.gz")))
    assert json.loads(saved[operation.name + "/journal.json"])["finished_at"] == stamp(NOW - timedelta(days=15))


def test_pack_cli_needs_no_page_or_workflowy_and_dry_run_keeps_fixture_bytes(stores, monkeypatch, capsys):
    root, library, _ledger = stores
    operation = seed(root, "cli", age=15)
    before = (operation / "input.json").read_bytes()

    def forbidden(*args, **kwargs):
        raise AssertionError("The pack must not create a Workflowy runtime.")

    monkeypatch.setattr(oc_step, "BookkeepingRuntime", forbidden)
    monkeypatch.setattr(oc_step, "pack_finished",
                        lambda **kwargs: B.pack_finished(now=NOW, **kwargs), raising=False)
    assert oc_step.main(["--pack", "--dry-run", "--json"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["dry_run"] and preview["cut"] == preview["packed"] == 1
    assert (operation / "input.json").read_bytes() == before and not (root / "pack-status.json").exists()
    assert oc_step.main(["--pack", "--json"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["ok"] and applied["packed"] == 1 and not operation.exists()


def test_history_prune_calls_the_pack_only_for_a_fully_trimmed_program(stores, monkeypatch):
    from types import SimpleNamespace
    import oc_history as H
    import oc_sessions

    root, library, _ledger = stores
    settings = oc_history_settings.load()
    con = H.open_archive(":memory:")
    session = {"key": "opencode:ses_fixture", "backend": "opencode", "id": "ses_fixture",
               "kind": "session", "parent_key": None, "program_core": "PROG01",
               "eligible": True, "removes": ["opencode:ses_fixture"]}
    plan = {"programs": [{"core": "PROG01", "sessions": [session]}], "freestanding": [],
            "eligible": [session["key"]], "host": {"forget": True},
            "program_facts": {}, "originals": {"dir": str(library)}}
    monkeypatch.setattr(H, "trim_plan", lambda **kwargs: plan)
    monkeypatch.setattr(H, "write_trim_plan", lambda *args: "/fixture/trim-plan.json")
    monkeypatch.setattr(H, "ExportIndex", lambda *args: object())
    monkeypatch.setattr(H, "write_originals", lambda *args, **kwargs: [])
    monkeypatch.setattr(H, "verified", lambda *args, **kwargs: (True, None))
    monkeypatch.setattr(H, "_moved_since_verified", lambda *args: None)
    monkeypatch.setattr(H, "export_archive", lambda *args: {"exported": [], "failures": []})
    monkeypatch.setattr(H, "history_log", lambda *args: None)
    monkeypatch.setattr(oc_sessions, "_delete", lambda ids: (ids, []))
    calls = []
    monkeypatch.setattr(B, "pack_finished", lambda **kwargs: calls.append(kwargs) or {"ok": True}, raising=False)
    # The executor's already verified native deletion stamps this fixture row.
    data = {name: 0 if "INTEGER" in sql else "" for name, sql in H.SESSION_TYPES if "NOT NULL" in sql}
    data.update(key=session["key"], unit_key="program:PROG01", backend="opencode", id="ses_fixture",
                kind="session", program_core="PROG01", title="Fixture", created_at=1, last_at=1,
                archived_at=1, archive_version=1, witness="{}", body_sha256="fixture")
    con.execute("INSERT INTO sessions(" + ",".join(data) + ") VALUES(" + ",".join("?" for _ in data) + ")",
                list(data.values()))
    con.commit()
    try:
        H.prune(con, settings, sources=SimpleNamespace(), host=object(), pins={}, print_report=False)
        assert len(calls) == 1 and calls[0]["program"] == "[ap:PROG01]" and calls[0]["trimmed"]
        assert calls[0]["library_directory"] == settings.library_dir
    finally:
        con.close()


def test_pack_seals_reads_the_engine_store_with_no_ledger_file(stores):
    """W4-B: the pack reads prog_records through the ledger API, never program-seals.jsonl."""
    root, library, _ledger = stores
    seal()
    packed, error = B._pack_seals(oc_history_settings.load())
    assert error is None and "PROG01" in packed
    assert not Path(oc_history_settings.load().mark_path("seals")).exists()


def test_pack_seals_fails_closed_before_the_cutover_gate_and_reports_later_errors(stores, monkeypatch, tmp_path):
    from engine.store import ProgNotMigrated, Store
    import engine.prog as prog
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "pending-engine"))
    with Store.open() as engine:
        prog.ensure(engine)
    with pytest.raises(ProgNotMigrated):
        B._pack_seals(oc_history_settings.load())

    def broken():
        raise OSError("An injected post-cutover ledger read failure")
    monkeypatch.setattr(oc_seal_ledger, "read", broken)
    assert B._pack_seals(oc_history_settings.load()) == (
        None, "An injected post-cutover ledger read failure")
