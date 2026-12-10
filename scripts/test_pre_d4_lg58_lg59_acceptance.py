"""Immutable pre-D-4 acceptance for LG-58 and LG-59, derived from [ap:8TLR6K] and [ap:T8V6FT].

Only disposable ext4 Git repositories, Store files and memory configurations are used.
Flock ownership and contention are real: spawned children, independent open descriptions,
nonblocking probes and Linux's lock table, not replacements for production functions.
Observation deadlines below belong only to the test harness, never to production locks.
"""
from __future__ import annotations

import ast
from contextlib import contextmanager, ExitStack, suppress
from dataclasses import asdict
import fcntl
import importlib
import inspect
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import subprocess
import time
import traceback

import pytest

from engine.desk import Desk, import_legacy
from engine.store import Store
from memory import config, formats, search
from oc_export_git import Repo
from test_engine_guards import store_file_openers

migrate = importlib.import_module("engine.desk.migrate")
SCRIPTS = Path(__file__).resolve().parent
PROGRAM = "[ap:PROG01]"
CUSTOM_BAR = [1, 2, 3]
RULING = "DR-20261209-058"
NOW = 1_796_817_600_000
OBSERVATION_SECONDS = 30
# Explicit empty scratch cohorts exercise both normal preflights without inspecting live services.
CLEAR_COHORTS = {"active_seats": [], "manager_seats": [], "units": [], "pids": []}


def _git(repo, *args):
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _cfg(tmp_path):
    nexus = tmp_path / "nexus-data"
    nexus.mkdir()
    overlay = tmp_path / "memory-settings.json"
    overlay.write_text(json.dumps({
        "nexus_data": str(nexus),
        "state_dir": str(tmp_path / "memory-state"),
        "engine_store_path": str(tmp_path / "authority" / "desk-test.sqlite3"),
    }), encoding="utf-8")
    return config.load(path=SCRIPTS.parent / "config/memory.json", user_path=overlay)


def _yaml_modes(path, *, bar):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(formats.write_modes({
        "default": {"bar": list(bar), "grill": "auto"},
        "programs": {PROGRAM: {"bar": list(bar), "grill": "auto"}},
    }), encoding="utf-8")


@pytest.fixture
def legacy(tmp_path):
    """One real historical ruling and custom program mode, ready for an offline import."""
    cfg = _cfg(tmp_path)
    repo, state = Path(cfg["nexus_data"]), Path(cfg["state_dir"])
    _git(repo, "init", "-q")
    for key, value in (
        ("user.name", "Acceptance Fixture"),
        ("user.email", "acceptance@example.invalid"),
        ("commit.gpgsign", "false"),
        ("core.hooksPath", "/dev/null"),
        ("gc.auto", "0"),
    ):
        _git(repo, "config", key, value)
    ruling = {
        "id": RULING, "outcome": "settled", "state": "active",
        "item": {"ref": "B0058.1", "program": PROGRAM},
        "written": {"at": "2026-12-09T12:00:00Z", "by": "acceptance-fixture",
                    "run": "DK-20261209-120000", "desk": "Desk-058"},
        "title": "Preserve the custom bar", "question": "Keep the stored program bar?",
        "ruling": "Keep all three stored levels.", "bar": CUSTOM_BAR,
        "bar_met": True, "undoable": True, "notes": [], "rests_on": [],
    }
    path = repo / "memory/rulings/2026/12/09" / (RULING + ".md")
    path.parent.mkdir(parents=True)
    path.write_text(formats.render_ruling(ruling), encoding="utf-8")
    _yaml_modes(repo / "memory/desk-modes.yaml", bar=CUSTOM_BAR)
    _git(repo, "add", "memory")
    _git(repo, "commit", "-qm", "Seed acceptance ruling and custom modes")
    state.mkdir()
    with Store.open(cfg["engine_store_path"]) as store:
        Desk(store)
    return cfg


@pytest.fixture
def mode_cfg(tmp_path):
    """A live Desk authority with an override, deliberately not at Store's default path."""
    cfg = _cfg(tmp_path)
    with Desk.open(cfg["engine_store_path"]) as desk:
        desk.set_mode(PROGRAM, bar=CUSTOM_BAR, grill_mode="auto")
        with desk.store.write("desk") as tx:
            tx.execute("UPDATE desk_counters SET value=1, text_value='live' WHERE key='cutover_state'")
    # Match D-3's l45_files opening seam, including the cfg key and read-only ownership.
    with Desk.reader(cfg.get("engine_store_path")) as desk:
        desk.require_live()
        assert desk.get_modes()["programs"][PROGRAM]["bar"] == CUSTOM_BAR
    return cfg


def _lock_paths(cfg):
    repo = Repo(Path(cfg["nexus_data"]))
    state = Path(cfg["state_dir"])
    return (repo.run_lock_path, repo.writer_lock_path,
            state / "ingest.lock", state / "requests/requests.lock")


@contextmanager
def _held(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield handle


def _assert_exclusive(path):
    with path.open("a") as probe:
        with pytest.raises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _assert_released(paths):
    for path in paths:
        with path.open("a") as probe:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _lock_worker(pipe, cfg, exceptional_exit):
    try:
        repo = Repo(Path(cfg["nexus_data"]))
        pipe.send(("ready", None))
        try:
            with migrate._locks(repo, Path(cfg["state_dir"])):
                pipe.send(("entered", None))
                assert pipe.recv() == "leave"
                if exceptional_exit:
                    raise LookupError("Acceptance exception inside the four-lock region")
        except LookupError:
            if not exceptional_exit:
                raise
            pipe.send(("exited", "exception"))
        else:
            pipe.send(("exited", "normal"))
        # Keep both Repo and the process alive: process exit must not hide a leaked lock.
        assert pipe.recv() in ("finish", "leave")
    except BaseException:
        pipe.send(("error", traceback.format_exc()))
        raise
    finally:
        pipe.close()


def _import_worker(pipe, cfg):
    try:
        with Store.open(cfg["engine_store_path"]) as store:
            pipe.send(("ready", None))
            summary = import_legacy(
                store, cfg, flip=True, preflight_checks=CLEAR_COHORTS, now_ms=NOW)
            pipe.send(("imported", asdict(summary)))
    except BaseException:
        pipe.send(("error", traceback.format_exc()))
        raise
    finally:
        pipe.close()


def _receive(pipe, kind):
    assert pipe.poll(OBSERVATION_SECONDS), f"Child did not report {kind}; possible test deadlock"
    received, payload = pipe.recv()
    assert received == kind, f"Expected {kind}, received {received}: {payload}"
    return payload


@contextmanager
def _child(target, *args):
    # Spawn does not inherit the parent's held flock descriptions or SQLite connection.
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=target, args=(child, *args))
    process.start()
    child.close()
    try:
        _receive(parent, "ready")
        yield process, parent
    finally:
        if process.is_alive():
            with suppress(BrokenPipeError, EOFError, OSError):
                # Unwind either the inside-region wait or the post-exit lifetime wait on a failed test.
                parent.send("leave")
                parent.send("leave")
        process.join(timeout=3)
        if process.is_alive():
            process.terminate()  # Only this test's disposable child, including after an assertion failure.
            process.join(timeout=OBSERVATION_SECONDS)
        parent.close()
        assert not process.is_alive(), "Acceptance child did not stop during cleanup"
        process.close()


def _inode(path):
    stat = path.stat()
    return os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino


def _kernel_flocks(pid, *, waiting):
    found = set()
    for line in Path("/proc/locks").read_text(encoding="ascii").splitlines():
        fields = line.split()[1:]
        blocked = bool(fields and fields[0] == "->")
        if blocked:
            fields = fields[1:]
        if (len(fields) >= 5 and fields[:3] == ["FLOCK", "ADVISORY", "WRITE"]
                and fields[3] == str(pid) and blocked == waiting):
            major, minor, inode = fields[4].split(":")
            found.add((int(major, 16), int(minor, 16), int(inode)))
    return found


def _await_blocked(process, pipe, path, *, previous=()):
    """Require a kernel waiter on this exact inode, not merely a child that has not been scheduled."""
    expected = _inode(path)
    old = {_inode(p) for p in previous}
    deadline = time.monotonic() + OBSERVATION_SECONDS
    while time.monotonic() < deadline:
        waiting = _kernel_flocks(process.pid, waiting=True)
        if expected in waiting:
            assert not pipe.poll(), f"Child advanced while externally held {path.name} was still locked"
            return
        assert not waiting - old, (
            f"Expected first outstanding lock {path.name}, but child is blocked on another inode: {waiting}")
        if pipe.poll():
            kind, payload = pipe.recv()
            pytest.fail(f"Child reported {kind} before waiting on externally held {path.name}: {payload}")
        assert process.is_alive(), f"Child exited before waiting on {path.name}"
        time.sleep(0.01)
    pytest.fail(f"No kernel flock waiter appeared on {path.name}; possible test deadlock")


# @beacon[
#   id=pre-d4-lg58-lg59@test_lg58_locks_hold_run_lock_exclusively_and_release,
#   slice_labels=opc-desk-rulings,opc-engine,
#   kind=ast,
#   comment=Real spawned _locks ownership rejects independent nonblocking probes on all four files; normal and exceptional exits release them while the Repo owner and child remain alive.,
# ]
@pytest.mark.exclusive
@pytest.mark.parametrize("exceptional_exit", [False, True], ids=["normal", "exception"])
def test_lg58_locks_hold_run_lock_exclusively_and_release(legacy, exceptional_exit):
    paths = _lock_paths(legacy)
    with _child(_lock_worker, legacy, exceptional_exit) as (process, pipe):
        _receive(pipe, "entered")
        for path in paths:
            _assert_exclusive(path)
        pipe.send("leave")
        assert _receive(pipe, "exited") == ("exception" if exceptional_exit else "normal")
        assert process.is_alive()
        _assert_released(paths)
        pipe.send("finish")
        process.join(timeout=OBSERVATION_SECONDS)
        assert process.exitcode == 0


@pytest.mark.exclusive
def test_lg58_run_lock_blocks_until_external_release(legacy):
    paths = _lock_paths(legacy)
    with _held(paths[0]) as external:
        with _child(_lock_worker, legacy, False) as (process, pipe):
            _await_blocked(process, pipe, paths[0])
            fcntl.flock(external, fcntl.LOCK_UN)
            _receive(pipe, "entered")
            _assert_exclusive(paths[0])
            pipe.send("leave")
            assert _receive(pipe, "exited") == "normal"
            assert process.is_alive()
            _assert_released(paths)
            pipe.send("finish")
            process.join(timeout=OBSERVATION_SECONDS)
            assert process.exitcode == 0


# @beacon[
#   id=pre-d4-lg58-lg59@test_lg58_real_four_lock_acquisition_order,
#   slice_labels=opc-desk-rulings,opc-engine,
#   kind=ast,
#   comment=Staged external flock holders prove run then writer then ingest then requests acquisition with every prefix retained; release is probed before the Repo owner or child exits.,
# ]
@pytest.mark.exclusive
def test_lg58_real_four_lock_acquisition_order(legacy):
    paths = _lock_paths(legacy)
    with ExitStack() as stack:
        external = [stack.enter_context(_held(path)) for path in paths]
        with _child(_lock_worker, legacy, False) as (process, pipe):
            for index, path in enumerate(paths):
                _await_blocked(process, pipe, path, previous=paths[:index])
                owned = _kernel_flocks(process.pid, waiting=False)
                assert {_inode(p) for p in paths[:index]} <= owned
                fcntl.flock(external[index], fcntl.LOCK_UN)
            _receive(pipe, "entered")
            for path in paths:
                _assert_exclusive(path)
            pipe.send("leave")
            assert _receive(pipe, "exited") == "normal"
            assert process.is_alive()
            _assert_released(paths)
            pipe.send("finish")
            process.join(timeout=OBSERVATION_SECONDS)
            assert process.exitcode == 0


def _assert_imported(cfg, summary, pinned_head):
    repo = Path(cfg["nexus_data"])
    assert summary["phase"] == "live" and summary["dry_run"] is False
    assert (summary["imported_rulings"], summary["import_errors"], summary["total_md"]) == (1, 0, 1)
    assert summary["pinned_head"] == pinned_head
    assert summary["archive_commit"] == _git(repo, "rev-parse", "HEAD")
    with Desk.reader(cfg.get("engine_store_path")) as desk:
        assert desk.cutover_status() == (1, "live")
        assert desk.ruling_by_id(RULING)["ruling"] == "Keep all three stored levels."
        assert desk.get_modes()["programs"][PROGRAM]["bar"] == CUSTOM_BAR
    assert not (repo / "memory/desk-modes.yaml").exists()
    assert (repo / "memory/archive/desk-modes-pre-db.yaml").is_file()
    assert (repo / "memory/archive/rulings-pre-db/2026/12/09" / (RULING + ".md")).is_file()
    assert _git(repo, "status", "--porcelain") == ""
    _assert_released(_lock_paths(cfg))


@pytest.mark.exclusive
def test_lg58_import_legacy_waits_for_external_run_lock(legacy):
    paths = _lock_paths(legacy)
    pinned_head = _git(Path(legacy["nexus_data"]), "rev-parse", "HEAD")
    with _held(paths[0]) as external:
        with _child(_import_worker, legacy) as (process, pipe):
            _await_blocked(process, pipe, paths[0])
            assert _git(Path(legacy["nexus_data"]), "rev-parse", "HEAD") == pinned_head
            with Desk.reader(legacy.get("engine_store_path")) as desk:
                assert desk.cutover_status() == (0, "pre_cutover")
                assert desk.history() == []
            fcntl.flock(external, fcntl.LOCK_UN)
            summary = _receive(pipe, "imported")
            process.join(timeout=OBSERVATION_SECONDS)
            assert process.exitcode == 0
    _assert_imported(legacy, summary, pinned_head)


@pytest.mark.exclusive
def test_lg58_import_legacy_happy_path_does_not_deadlock(legacy):
    pinned_head = _git(Path(legacy["nexus_data"]), "rev-parse", "HEAD")
    with _child(_import_worker, legacy) as (process, pipe):
        summary = _receive(pipe, "imported")
        process.join(timeout=OBSERVATION_SECONDS)
        assert process.exitcode == 0
    _assert_imported(legacy, summary, pinned_head)


# @beacon[
#   id=pre-d4-lg58-lg59@test_lg59_program_bar_preserves_custom_mode_without_yaml,
#   slice_labels=opc-desk-rulings,opc-memory,
#   kind=ast,
#   comment=Real Desk rows keep the exact custom program bar when legacy YAML was never present or has been deleted or archived; config selects the same reader path as D-3.,
# ]
@pytest.mark.parametrize("yaml_state", ["absent", "deleted", "archived"])
def test_lg59_program_bar_preserves_custom_mode_without_yaml(mode_cfg, yaml_state):
    path = Path(mode_cfg["nexus_data"]) / "memory/desk-modes.yaml"
    if yaml_state != "absent":
        _yaml_modes(path, bar=[1])
        if yaml_state == "deleted":
            path.unlink()
        else:
            archive = path.parent / "archive/desk-modes-pre-db.yaml"
            archive.parent.mkdir()
            path.replace(archive)
            assert archive.is_file()
    assert not path.exists()
    assert search.program_bar(mode_cfg, PROGRAM) == CUSTOM_BAR


@pytest.mark.parametrize("stored_bar", [CUSTOM_BAR, [1, 3]], ids=["three-levels", "noncontiguous"])
def test_lg59_program_without_override_uses_stored_default_bar(mode_cfg, stored_bar):
    with Desk.open(mode_cfg["engine_store_path"]) as desk:
        desk.set_mode("default", bar=stored_bar, grill_mode="auto")
    with Desk.reader(mode_cfg.get("engine_store_path")) as desk:
        modes = desk.get_modes()
        assert "[ap:OTHER]" not in modes["programs"]
        assert modes["default"]["bar"] == stored_bar
    assert not (Path(mode_cfg["nexus_data"]) / "memory/desk-modes.yaml").exists()
    assert search.program_bar(mode_cfg, "[ap:OTHER]") == stored_bar


def test_lg59_decide_query_levels_propagate_exact_stored_bar(mode_cfg):
    assert not (Path(mode_cfg["nexus_data"]) / "memory/desk-modes.yaml").exists()
    query = search.Query(question="Use the stored decision bar?", for_="decide",
                         program=PROGRAM, no_vectors=True)
    levels, bar = search.query_levels(query, mode_cfg)
    assert bar == CUSTOM_BAR
    assert levels == sorted(set(CUSTOM_BAR + [4]))


def test_lg59_stale_yaml_never_overrides_desk_modes(mode_cfg):
    path = Path(mode_cfg["nexus_data"]) / "memory/desk-modes.yaml"
    _yaml_modes(path, bar=[1])
    assert formats.read_modes(path.read_text(encoding="utf-8"))["programs"][PROGRAM]["bar"] == [1]
    assert search.program_bar(mode_cfg, PROGRAM) == CUSTOM_BAR


def test_lg59_program_bar_has_no_legacy_yaml_reader():
    function = ast.parse(inspect.getsource(search.program_bar)).body[0]
    # Documentation may name the retired file; executable literals and parser calls may not.
    body = function.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    nodes = [node for statement in body for node in ast.walk(statement)]
    paths = [node.value for node in nodes if isinstance(node, ast.Constant)
             and isinstance(node.value, str) and "desk-modes.yaml" in node.value]
    readers = [node for node in nodes if isinstance(node, ast.Call)
               and ((isinstance(node.func, ast.Name) and node.func.id == "read_modes")
                    or (isinstance(node.func, ast.Attribute) and node.func.attr == "read_modes"))]
    assert paths == [] and readers == [], "program_bar still reaches the retired YAML authority"


def test_lg59_search_and_acceptance_file_obey_guard3(tmp_path):
    """Run the existing Guard 3 scanner unchanged over the exact two relevant source files."""
    root = tmp_path / "guard3"
    memory = root / "scripts/memory"
    memory.mkdir(parents=True)
    shutil.copy2(search.__file__, memory / "search.py")
    shutil.copy2(__file__, root / "scripts" / Path(__file__).name)
    assert store_file_openers(root, root / "scripts/engine") == []
