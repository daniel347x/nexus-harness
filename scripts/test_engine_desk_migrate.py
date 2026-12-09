"""Offline import acceptance on private Git, local JSON and ext4 Store fixtures only."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from engine.desk import Desk, CutoverBlocked, import_legacy, is_old_standing_role
from engine.store import Store
from memory import formats
from test_engine_desk import ruling_payload, NOW, RUN, SESSION

migrate = importlib.import_module("engine.desk.migrate")
CLEAR = {"active_seats": [], "manager_seats": [], "units": [], "pids": []}


def git(path, *args):
    done = subprocess.run(["git", "-C", str(path), "-c", "gc.auto=0", *args], capture_output=True, text=True,
                          timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def legacy(tmp_path, ruling_payload):
    repo, state = tmp_path / "legacy-git", tmp_path / "state"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.name", "Fixture Writer")
    git(repo, "config", "user.email", "fixture@example.invalid")
    p = deepcopy(ruling_payload)
    p["id"] = "DR-20261202-001"
    p["sent"].update(to="program:[ap:TE5SN4]", state="delivered", receipt="Delivered before import.")
    ruling_path = repo / "memory/rulings/2026/12/02" / (p["id"] + ".md")
    ruling_path.parent.mkdir(parents=True)
    ruling_path.write_text(formats.render_ruling(p), encoding="utf-8")
    mode_path = repo / "memory/desk-modes.yaml"
    mode_path.write_text(formats.write_modes({"default": {"bar": [1, 2], "grill": "auto"},
                                              "programs": {}}), encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Seed fixture rulings")
    state.mkdir()
    write(state / "counters.json", {"desk": 19, "DR-20261202": 8})
    bundle = {"format": "desk-run/1", "run": RUN, "desk": "Desk-001", "state": "finished",
              "desk_session": SESSION, "started_at": p["written"]["at"], "finished_at": p["written"]["at"],
              "items": [{"ref": "B0001.1", "ruling": p["id"], "accepted": True, "sent": "delivered"}]}
    write(state / "desk/runs" / RUN / "run.json", bundle)
    write(state / "desk/runs" / RUN / "batch.json", {"items": [{"ref": "B0001.1", "program": "[ap:TE5SN4]"}]})
    (state / "requests/active").mkdir(parents=True)
    (state / "requests/done").mkdir()
    with Desk.open(tmp_path / "desk-test.sqlite3") as desk:
        yield desk, {"nexus_data": str(repo), "state_dir": str(state)}, p, ruling_path


def request(p, *, outer="committed", route="direct", receipt=None, dispatch=None, claim=None):
    return {"id": "request-1", "seq": 1, "kind": "rule", "state": outer,
        "payload": {"run": RUN, "item_ref": "B0001.1", "ruling_id": p["id"], "desk": "Desk-001",
                    "composed_message": "The full ruling.", "outcome": p["outcome"]},
        "delivery": {"argv": ["role:allocator" if route == "standing" else "program:[ap:TE5SN4]", "--desk", "001"],
                     "claim": claim, "dispatched": dispatch, "receipt": receipt}}


def snapshot_files(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}


def snapshot_db(desk):
    tables = [r[0] for r in desk.store.read("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'desk_%'")]
    return {t: [tuple(r) for r in desk.store.read("SELECT * FROM " + t + " ORDER BY rowid")] for t in tables}


def test_read_only_dry_run_and_nonflip_staging_move_no_requests_or_git(legacy):
    desk, cfg, p, path = legacy
    state, repo = Path(cfg["state_dir"]), Path(cfg["nexus_data"])
    rec = request(p)
    write(state / "requests/active/001-request-1.json", rec)
    before_files, before_db, head = snapshot_files(state), snapshot_db(desk), git(repo, "rev-parse", "HEAD")
    dry = import_legacy(desk.store, cfg, dry_run=True, preflight_checks=CLEAR, now_ms=NOW)
    assert dry.imported_rulings == dry.total_md == 1 and dry.dry_run
    assert snapshot_db(desk) == before_db and snapshot_files(state) == before_files
    staged = import_legacy(desk.store, cfg, flip=False, check_preconditions=False, now_ms=NOW)
    assert staged.imported_rulings == 1
    assert desk.cutover_status() == (0, "pre_cutover")
    assert desk.store.read("SELECT value,text_value FROM desk_counters WHERE key='cutover_phase'")[0][:] == (0, "pre_cutover")
    assert snapshot_files(state) == before_files and git(repo, "rev-parse", "HEAD") == head and path.exists()
    row = desk.store.read("SELECT * FROM desk_deliveries")[0]
    assert row["state"] == "pending" and row["legacy_imported"] == 0 and row["s10_request_id"] == "request-1"


@pytest.mark.parametrize("outer,route,receipt,dispatch,claim,state,expected_legacy,diagnostic", [
    ("committed", "direct", None, None, None, "pending", 0, False),
    ("committed", "standing", None, None, None, "pending", 0, False),
    ("committed", "direct", None, {"message_id": "m"}, None, "uncertain", 1, True),
    ("committed", "direct", None, None, {"pid": 99999999}, "uncertain", 1, True),
    ("delivering", "standing", None, None, None, "uncertain", 1, True),
    ("delivering", "direct", None, None, {"pid": 99999999, "start_time": "dead"}, "pending", 0, False),
    ("delivering", "direct", None, {"conversation": SESSION, "backend": "claude", "message_id": "m",
                                    "message_sha256": "bound"}, None, "uncertain", 1, True),
    ("uncertain", "direct", {"state": "uncertain", "output": "Unknown."}, None, None, "uncertain", 1, True),
    ("uncertain", "standing", {"state": "uncertain"}, {"message_id": "m"}, None, "uncertain", 1, True),
    ("delivered", "direct", {"state": "delivered", "output": "Delivered."}, None, None, "delivered", 1, False),
    ("delivered", "direct", {"state": "queued"}, None, None, "queued", 1, False),
    ("delivered", "direct", {"state": "logged"}, None, None, "logged", 1, False),
    ("delivered", "direct", {"state": "failed", "output": "Not sent."}, None, None, "failed", 0, False),
    ("delivered", "standing", {"state": "failed", "output": "REFUSED: Unheld before send."}, None, None, "failed", 0, False),
    ("delivered", "standing", {"state": "failed", "output": "No proof."}, None, None, "uncertain", 1, True),
    ("delivered", "direct", {"state": "failed"}, {"message_id": "m"}, None, "uncertain", 1, True),
    ("delivered", "direct", None, None, None, "uncertain", 1, True),
    ("delivered", "direct", {"state": "unknown"}, None, None, "uncertain", 1, True),
    ("delivered", "direct", {"state": "uncertain"}, None, None, "uncertain", 1, True),
])
def test_all_s10_route_receipt_branches(legacy, outer, route, receipt, dispatch, claim, state, expected_legacy, diagnostic):
    desk, cfg, p, _ = legacy
    rec = request(p, outer=outer, route=route, receipt=receipt, dispatch=dispatch, claim=claim)
    write(Path(cfg["state_dir"]) / "requests/active/001-request-1.json", rec)
    import_legacy(desk.store, cfg, check_preconditions=False, now_ms=NOW)
    row = desk.store.read("SELECT * FROM desk_deliveries")[0]
    assert (row["state"], row["legacy_imported"]) == (state, expected_legacy)
    assert row["delivery_native_state"] == (receipt or {}).get("state")
    assert row["dispatched_message_id"] == (dispatch or {}).get("message_id")
    assert bool(desk.store.read("SELECT * FROM desk_import_errors WHERE source_path LIKE 'requests/%'")) == diagnostic
    if state == "failed":
        assert row["retry_count"] == 0 and row["next_retry_at_ms"] == NOW


def test_pending_and_preconditions_have_zero_data_mutation(legacy):
    desk, cfg, p, _ = legacy
    state = Path(cfg["state_dir"])
    before_db, before_files = snapshot_db(desk), snapshot_files(state)
    with pytest.raises(CutoverBlocked, match="active_seats"):
        import_legacy(desk.store, cfg, flip=True, preflight_checks={**CLEAR, "active_seats": ["desk-fixture"]})
    assert snapshot_db(desk) == before_db and snapshot_files(state) == before_files
    write(state / "requests/active/001-request-1.json", request(p, outer="pending"))
    before_files = snapshot_files(state)
    with pytest.raises(CutoverBlocked, match="Pending"):
        import_legacy(desk.store, cfg, flip=True, preflight_checks=CLEAR)
    assert snapshot_db(desk) == before_db and snapshot_files(state) == before_files


def test_final_generation_rebuild_eliminates_stale_native_staging_and_live_rerun_is_immutable(legacy):
    desk, cfg, p, path = legacy
    repo, state = Path(cfg["nexus_data"]), Path(cfg["state_dir"])
    active = state / "requests/active/001-request-1.json"
    write(active, request(p))
    store_id = desk.seq_witness(0)[0]
    import_legacy(desk.store, cfg, check_preconditions=False, now_ms=NOW)
    staged_witness = desk.seq_witness(1)
    assert desk.store.read("SELECT state FROM desk_deliveries")[0][0] == "pending"
    rec = json.loads(active.read_text())
    rec["state"], rec["delivery"]["receipt"] = "done", {"state": "delivered", "output": "Delivered at T1."}
    write(state / "requests/done" / active.name, rec)
    active.unlink()
    p["sent"].update(state="delivered", receipt="Delivered at T1.")
    path.write_text(formats.render_ruling(p), encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Final legacy receipt at T1")
    non_desk = state / "requests/active/002-claim.json"
    write(non_desk, {"id": "claim-request", "kind": "claim", "state": "pending"})
    result = import_legacy(desk.store, cfg, flip=True, preflight_checks=CLEAR, now_ms=NOW+2)
    assert result.phase == "live" and desk.cutover_status() == (1, "live")
    d = desk.store.read("SELECT * FROM desk_deliveries")[0]
    assert d["state"] == "delivered" and d["legacy_imported"] == 1 and d["s10_request_id"] is None
    assert desk.seq_witness(0)[0] == store_id and desk.seq_witness(1)[2] != staged_witness[2]
    assert non_desk.exists() and not path.exists()
    assert (repo / "memory/archive/rulings-pre-db/2026/12/02" / (p["id"] + ".md")).exists()
    before_db, before_files, head = snapshot_db(desk), snapshot_files(state), git(repo, "rev-parse", "HEAD")
    assert import_legacy(desk.store, cfg, flip=True, preflight_checks={"units": ["active"]}).already_live
    assert snapshot_db(desk) == before_db and snapshot_files(state) == before_files and git(repo, "rev-parse", "HEAD") == head
    from engine.desk import DeliverySeam
    DeliverySeam(desk, steer_fn=lambda *a, **k: pytest.fail("Stale staged request was duplicated.")).deliver(d["delivery_key"])


def test_malformed_files_duplicate_wiped_history_orphans_counters_and_census(legacy):
    desk, cfg, p, path = legacy
    repo, state = Path(cfg["nexus_data"]), Path(cfg["state_dir"])
    bad = path.with_name("DR-20261202-003.md")
    bad.write_text("# Malformed ruling without YAML\n", encoding="utf-8")
    wiped = deepcopy(p)
    wiped.update(id="DR-20261202-002", state="wiped")
    path.with_name(wiped["id"] + ".md").write_text(formats.render_ruling(wiped), encoding="utf-8")
    orphan = deepcopy(p)
    orphan["id"] = "DR-20261202-004"
    orphan["written"]["run"] = "DK-orphan"
    orphan["outcome"] = "to-dan"
    path.with_name(orphan["id"] + ".md").write_text(formats.render_ruling(orphan), encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Add malformed and historical fixture rows")
    result = import_legacy(desk.store, cfg, check_preconditions=False, now_ms=NOW)
    assert (result.imported_rulings, result.import_errors, result.total_md) == (3, 1, 4)
    assert len(desk.open_cards()) == 1
    assert desk.store.read("SELECT state FROM desk_runs WHERE run_id='DK-orphan'")[0][0] == "imported_orphan"
    assert desk.allocate_desk_label(now_ms=NOW) == "Desk-020"
    assert desk.store.read("SELECT value FROM desk_counters WHERE key='DR-20261202'")[0][0] == 8
    assert len(desk.store.read("SELECT * FROM desk_rulings WHERE run_id=? AND item_ref='B0001.1'", (RUN,))) == 2
    assert desk.store.read("SELECT ruling_id FROM desk_run_items WHERE run_id=?", (RUN,))[0][0] == p["id"]


def test_old_role_detection_and_ambiguous_syntax():
    p = {"id": "DR-20261202-001", "outcome": "settled"}
    assert is_old_standing_role(request(p, route="standing"))
    rec = request(p)
    rec["delivery"]["argv"] = ["--manager", "allocator"]
    assert is_old_standing_role(rec)
    rec["delivery"]["argv"] = ["--unknown-option"]
    assert is_old_standing_role(rec)
    rec["payload"]["to"] = "role:allocator"
    assert is_old_standing_role(rec)
    rec = request(p)
    class RoleResolver:
        def resolve(self, target):
            from types import SimpleNamespace
            return SimpleNamespace(kind="role")
    assert is_old_standing_role(rec, seats=RoleResolver())


def test_ineffective_pre_effect_request_is_superseded(legacy):
    desk, cfg, p, path = legacy
    p["state"] = "answered"
    path.write_text(formats.render_ruling(p), encoding="utf-8")
    repo = Path(cfg["nexus_data"])
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Close legacy ruling")
    write(Path(cfg["state_dir"]) / "requests/active/001-request-1.json", request(p))
    import_legacy(desk.store, cfg, check_preconditions=False, now_ms=NOW)
    row = desk.store.read("SELECT * FROM desk_deliveries")[0]
    assert row["state"] == "superseded" and row["legacy_imported"] == 0


def test_real_explain_shape_and_uncertain_notice_are_not_lost(legacy):
    desk, cfg, p, path = legacy
    p["outcome"] = "to-dan"
    path.write_text(formats.render_ruling(p), encoding="utf-8")
    repo, state = Path(cfg["nexus_data"]), Path(cfg["state_dir"])
    git(repo, "add", ".")
    git(repo, "commit", "-m", "An active card")
    run_path = state / "desk/runs" / RUN / "run.json"
    run = json.loads(run_path.read_text())
    run["explain"] = {"enrolled_at": p["written"]["at"]}
    run["card_notice"] = {"state": "uncertain", "output": "Interrupted native Send."}
    write(run_path, run)
    import_legacy(desk.store, cfg, flip=True, preflight_checks=CLEAR, now_ms=NOW)
    row = desk.store.read("SELECT * FROM desk_runs WHERE run_id=?", (RUN,))[0]
    assert row["explain_enrolled_at_ms"] is not None and row["explain_done_at_ms"] is None
    notice = desk.store.read("SELECT * FROM desk_deliveries WHERE kind='card_notice'")[0]
    assert notice["state"] == "uncertain" and notice["legacy_imported"] == 1
    assert len(desk.store.read("SELECT * FROM seats_item_keys")) == 1


def test_unimportable_active_card_blocks_flip_census_without_a_git_move(legacy):
    desk, cfg, p, path = legacy
    p.update(outcome="to-dan", attention=9)
    path.write_text(formats.render_ruling(p), encoding="utf-8")
    repo = Path(cfg["nexus_data"])
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Malformed active card")
    head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(CutoverBlocked, match="cannot be omitted"):
        import_legacy(desk.store, cfg, flip=True, preflight_checks=CLEAR, now_ms=NOW)
    assert path.exists() and git(repo, "rev-parse", "HEAD") == head
    assert desk.cutover_status() == (0, "importing")
    assert desk.store.read("SELECT text_value FROM desk_counters WHERE key='cutover_phase'")[0][0] == "phase2_staging"


def test_lock_order_and_self_pid_exclusion(legacy, monkeypatch):
    desk, cfg, _, _ = legacy
    from oc_export_git import Repo
    from memory import gitwriter
    order = []
    for method, label in (("run_lock", "run"), ("lock", "writer"), ("run_unlock", "release run"), ("unlock", "release writer")):
        original = getattr(Repo, method)
        def traced(self, *a, _original=original, _label=label, **kw):
            order.append(_label)
            return _original(self, *a, **kw)
        monkeypatch.setattr(Repo, method, traced)
    original_flock = migrate.fcntl.flock
    def traced_flock(handle, *a):
        if str(getattr(handle, "name", "")).endswith("ingest.lock"):
            order.append("ingest")
        return original_flock(handle, *a)
    monkeypatch.setattr(migrate.fcntl, "flock", traced_flock)
    original_requests = gitwriter.requests_lock
    @contextmanager
    def request_lock(*a):
        order.append("requests")
        with original_requests(*a):
            yield
        order.append("release requests")
    monkeypatch.setattr(gitwriter, "requests_lock", request_lock)
    import_legacy(desk.store, cfg, flip=True, preflight_checks=CLEAR, now_ms=NOW)
    assert order.index("run") < order.index("writer") < order.index("ingest") < order.index("requests")
    assert order.index("release requests") < order.index("release writer") < order.index("release run")
    # Popen's argv really contains the script name, while our own PID is excluded by identity.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)", "oc_desk.py"])
    try:
        assert any(row["pid"] == child.pid for row in migrate._proc_census())
        monkeypatch.setattr(migrate.os, "getpid", lambda: child.pid)
        assert all(row["pid"] != child.pid for row in migrate._proc_census())
    finally:
        child.terminate()
        child.wait(timeout=10)


@pytest.mark.exclusive
@pytest.mark.parametrize("point", ["archive", "phase4"])
def test_real_process_exit_import_restart_preserves_obligations(legacy, point, monkeypatch):
    desk, cfg, p, _ = legacy
    state = Path(cfg["state_dir"])
    for i in (1, 2):
        # Separate requests for the same ruling are deliberately projected to its one canonical delivery.
        rec = request(p)
        rec["id"] = f"request-{i}"
        write(state / f"requests/active/00{i}-request-{i}.json", rec)
    code = """
import importlib, json, os, sys
from engine.desk import Desk
m = importlib.import_module('engine.desk.migrate')
path, cfg, point = sys.argv[1], json.loads(sys.argv[2]), sys.argv[3]
if point == 'archive':
    old = m._archive
    def crash(*a):
        old(*a)
        os._exit(1)
    m._archive = crash
else:
    old = m._move_requests
    def crash(state, manifest, run_id):
        old(state, manifest[:1], run_id)
        os._exit(1)
    m._move_requests = crash
with Desk.open(path) as desk:
    m.import_legacy(desk.store, cfg, flip=True, check_preconditions=False, now_ms=1796211000000)
"""
    child = subprocess.Popen([sys.executable, "-c", code, str(desk.store.path), json.dumps(cfg), point],
                             env={**os.environ, "PYTHONPATH": str(Path(__file__).parent)})
    assert child.wait(timeout=60) == 1
    before = desk.seq_witness(0)
    archive_commit = git(Path(cfg["nexus_data"]), "rev-parse", "HEAD")
    phase = desk.store.read("SELECT text_value FROM desk_counters WHERE key='cutover_phase'")[0][0]
    if point == "phase4":
        assert phase == "phase4_moving"
        monkeypatch.setattr(migrate, "_generation", lambda *a: pytest.fail("Phase 4 rebuilt obligations."))
    else:
        assert phase == "phase2_staging"
        repo = Path(cfg["nexus_data"])
        (repo / "unrelated.md").write_text("A non-Desk commit after the archive.\n", encoding="utf-8")
        git(repo, "add", "unrelated.md")
        git(repo, "commit", "-m", "An unrelated fixture commit")
    result = import_legacy(desk.store, cfg, flip=True, preflight_checks=CLEAR, now_ms=NOW+1)
    assert result.phase == "live" and not list((state / "requests/active").glob("*.json"))
    assert result.archive_commit == archive_commit
    assert len(list((state / "requests/done").glob("*.json"))) == 2
    assert desk.store.read("SELECT state FROM desk_deliveries")[0][0] == "pending"
    if point == "phase4":
        assert desk.seq_witness(0) == before
